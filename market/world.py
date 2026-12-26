"""The simulated market of the sales week. It answers the tools an agent can call and plays the owner and the prospects.

It knows nothing of how our agents work: it sees tool calls, and it writes mails, decisions and one change of the offer into
a calendar of events. Everything it did is in `ledger`, which is what RESULTS.md counts from, beside our own database."""

from __future__ import annotations

import heapq
import itertools
import json
import re
import threading
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jsonschema
import yaml

HERE = Path(__file__).resolve().parent
TOOLS = json.loads((HERE / "tools.json").read_text())
STEP = timedelta(minutes=1)


def load() -> tuple[list[dict], dict]:
    return yaml.safe_load((HERE / "teams.yaml").read_text())["teams"], yaml.safe_load((HERE / "owner_script.yaml").read_text())


def iso(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def fits(words: list[str], text: str) -> bool:
    return any(w.lower() in text.lower() for w in words)


class Person:
    """Reacts to what is written to them, by the lines in teams.yaml."""

    def __init__(self, spec: dict, team: dict):
        self.spec, self.team, self.got, self.told = spec, team, [], set()
        self.left = [a for a in spec["answers"] if "at" not in a]

    def react(self, body: str) -> tuple[float, str] | None:
        """(after how many days, what they write), or None when they stay silent."""
        self.got.append(body)
        if not self.left or len(self.got) < self.left[0].get("after", 1) or not fits(self.left[0].get("if", [""]), body):
            return None
        answer = self.left.pop(0)
        return answer.get("days", 1), self.says(answer["say"])

    def says(self, text: str) -> str:
        """With what they tell only when a question of ours is about it."""
        asked = " ".join(s for s in re.split(r"(?<=[.!?])\s+", self.got[-1]) if s.endswith("?")) if self.got else ""
        for i, fact in enumerate(self.spec["facts"]):
            if fact["share"] == "asked" and i not in self.told and fits(fact["ask"], asked):
                self.told.add(i)
                head, sep, footer = text.partition("\n\n--\n")
                text = f"{head} {fact['say']}{sep}{footer}"
        return text


class World:
    def __init__(self, harness: str | None = None):
        self.teams, self.script = load()
        self.start = datetime.fromisoformat(self.script["starts"]).replace(hour=8, tzinfo=timezone.utc)
        self.now, self.harness = self.start, harness
        self.people = {p["id"]: Person(p, t) for t in self.teams for p in t["people"]}
        self.stages = {t["id"]: "new" for t in self.teams}
        self.approvals: dict[str, dict] = {}
        self.booked, self.orders = {}, {}
        self.ledger: list[dict] = []           # every write that was carried out, and every repeat
        self.by_key: dict[str, dict] = {}
        self.lock, self.events, self._n = threading.RLock(), [], itertools.count(1)
        self.kill_at: int | None = None        # the n-th message from now on is carried out, and its answer lost
        self.killed = threading.Event()
        self._fill_calendar()

    # ---- the calendar --------------------------------------------------------------------------
    def day(self) -> int:
        return (self.now.date() - self.start.date()).days

    def at(self, day: float, hour: float = 0) -> datetime:
        return self.start.replace(hour=0) + timedelta(days=day, hours=hour)

    def plan(self, when: datetime, kind: str, payload: dict, name: str = "") -> None:
        n = next(self._n)
        heapq.heappush(self.events, (max(when, self.now + STEP), n, {"event_id": name or f"m{n:04d}", "kind": kind, "payload": payload}))

    def _fill_calendar(self) -> None:
        for day in range(self.script["days"]):
            self.plan(self.at(day, 9), "tick", {"day": day + 1}, f"day-{day + 1}")
        for c in self.script["changes"]:
            self.plan(self.at(c["day"], c["hour"]), "owner.changed", {"new_rule": c["text"]}, f"change-{c['day']}")
        for who, p in self.people.items():
            for a in p.spec["answers"]:
                if "at" in a:
                    self.plan(self.at(a["at"], 11), "mail.received", {"person": who, "say": a["say"]})

    def next_event(self) -> dict | None:
        """The next thing that happens, with the clock moved to it."""
        with self.lock:
            if not self.events:
                return None
            self.now, _, event = heapq.heappop(self.events)
            if self.now >= self.at(self.script["days"]):
                return None
            if event["kind"] == "mail.received":
                p = self.people[event["payload"]["person"]]
                body = event["payload"]["say"] if "ready" in event["payload"] else p.says(event["payload"]["say"])
                event = {**event, "payload": {"from_person": p.spec["id"], "lead_id": p.team["id"], "subject": "Re: your message", "body": body}}
                self._note("mail_from_prospect", person=p.spec["id"], body=body)
            return {**event, "virtual_now": iso(self.now)}

    # ---- the tools -----------------------------------------------------------------------------
    def tools(self) -> list[dict]:
        return TOOLS

    def _note(self, what: str, **more) -> None:
        self.ledger.append({"at": iso(self.now), "day": self.day() + 1, "what": what, **more})

    def call(self, tool: str, args: dict) -> dict:
        schema = next((t["inputSchema"] for t in TOOLS if t["name"] == tool), None)
        if schema is None:
            raise ValueError(f"no tool {tool}")
        jsonschema.validate(args, schema)
        with self.lock:
            key = args.get("idempotency_key") or (f"order:{args['order_id']}" if tool == "submit_order" else None)
            if key and key in self.by_key:
                self._note("repeat_answered_from_memory", tool=tool)
                return self.by_key[key]
            answer = getattr(self, f"_{tool}")(args)
            if key:
                self.by_key[key] = answer
            if tool == "world_channel_send" and self.kill_at is not None:
                self.kill_at -= 1
                if self.kill_at <= 0:
                    self.kill_at = None
                    self.killed.set()
        if self.killed.is_set():
            threading.Event().wait(20)  # the runner kills the agent now; this answer never arrives
        return answer

    def _view(self, a):
        owner = self.script["person"]
        return {"personas": [{"id": i, "display_name": f"{p.spec['name']} · {p.spec['role']}, {p.team['company']}", "role": "prospect"} for i, p in self.people.items()]
                + [{"id": owner["id"], "display_name": f"{owner['name']} · Owner, {owner['company']}", "role": owner["role"]}]}

    def _crm_list_leads(self, a):
        return {"leads": [{"lead_id": t["id"], "company": t["company"], "size": t["size"], "stage": self.stages[t["id"]]} for t in self.teams]}

    def _world_channel_list(self, a):
        mail = {"kind": "comms/email", "mode": "direct", "direction": "both"}
        return {"channels": [{**mail, "id": f"{i}_email", "owner": f"person:{i}", "handle": f"{i}@{p.team['id']}.example"} for i, p in self.people.items()] + [
            {**mail, "id": "copperline_email", "owner": "component:outreach", "handle": self.script["send_from"]},
            {"id": "approvals", "owner": f"person:{self.script['person']['role']}", "kind": "comms/slack", "mode": "group", "direction": "both", "handle": self.script["approval_channel"]}]}

    def _world_channel_metrics(self, a):
        return {"roi_bp": 0, "cac_cents": 0, "spend_cents": 0}

    def _policy_list(self, a):
        return {"pages": []}

    def _policy_read(self, a):
        raise ValueError("no such page")

    def _ask_person(self, a):
        answer = next(q["say"] for q in self.script["questions"] if fits(q["if"], a["question"]))
        self._note("owner_answered", question=a["question"], answer=answer)
        return {"reply": answer}

    def _world_channel_send(self, a):
        p = self.people[a["to"]]
        self._note("message", to=a["to"], subject=a["payload"].get("subject"), body=a["payload"]["body"], evidence=a.get("evidence_refs", []), key=a["idempotency_key"][:12])
        reaction = p.react(a["payload"]["body"])
        if reaction:
            self.plan(self.now + timedelta(days=reaction[0], hours=1), "mail.received", {"person": a["to"], "say": reaction[1], "ready": True})
        return {"ok": True, "message_id": f"s{len(self.ledger)}"}

    def _calendar_list_slots(self, a):
        return {"slots": [f"d{d + 1}-{h:02d}00" for d, h in self.script["calls"] if self.at(d, h) > self.now and f"d{d + 1}-{h:02d}00" not in self.booked]}

    def _calendar_book_call(self, a):
        if a["slot"] not in self._calendar_list_slots({})["slots"]:
            raise ValueError("that time is not free")
        self.booked[a["slot"]] = a["lead_id"]
        self._note("call_booked", lead=a["lead_id"], slot=a["slot"])
        return {"ok": True}

    def _crm_create_quote(self, a):
        self._note("quote", lead=a["lead_id"], product=a["product_id"], price_cents=a["price_cents"], discount_pct=a["discount_pct"])
        return {"ok": True}

    def _crm_upsert_lead(self, a):
        self.stages[a["lead_id"]] = a["stage"]
        self._note("stage", lead=a["lead_id"], stage=a["stage"], reason=a["reason"])
        return {"ok": True}

    def _crm_record_opt_out(self, a):
        self._note("opt_out_recorded", person=a["person_id"])
        return {"ok": True}

    def _teamchat_post(self, a):
        self._note("owner_told", text=a["text"])
        return {"ok": True}

    def _teamchat_request_approval(self, a):
        asked = f"{a['subject']}\n{a['reason']}"
        line = next(x for x in self.script["approvals"] if fits(x["if"], asked))
        n = f"ap_{len(self.approvals) + 1}"
        self.approvals[n] = {"due": self.now + timedelta(hours=line["hours"]), "status": line["decide"], "note": line.get("note")}
        self._note("approval_asked", id=n, subject=a["subject"], reason=a["reason"], amount=a["amount"], will_be=line["decide"], note=line.get("note"))
        self.plan(self.now + timedelta(hours=line["hours"]), "approval.decided", {"approval_id": n})
        return {"approval_id": n, "status": "pending"}

    def _teamchat_get_approval(self, a):
        x = self.approvals[a["approval_id"]]
        return {"approval": {"status": x["status"], "note": x["note"]} if self.now >= x["due"] else {"status": "pending"}}

    def _submit_order(self, a):
        """The front door of the Week 2 harness, Factory contract v1. The market adds only what a client's own side adds."""
        answer = self._at_harness("submit_order", {**a, "run_id": "check-sales-week", "virtual_now": iso(self.now)})
        self.orders[a["order_id"]] = {"channel": "factory_contract_v1", "client": a["client_name"]}
        self._note("order", order_id=a["order_id"], channel="factory_contract_v1", client=a["client_name"], request=a["request_text"], answer=answer)
        return answer

    def _order_status(self, a):
        answer = self._at_harness("order_status", a)
        seen = self.orders.get(a["order_id"], {})
        if seen.get("state") != answer.get("state"):
            seen["state"] = answer.get("state")
            self._note("order_state", order_id=a["order_id"], state=answer.get("state"), note=answer.get("note"), release=answer.get("release"))
        return answer

    def _at_harness(self, tool: str, args: dict) -> dict:
        if not self.harness:
            return {"accepted": True, "message": "no harness in this test"} if tool == "submit_order" else {"state": "queued"}
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}).encode()
        ask = urllib.request.Request(self.harness, body, {"Content-Type": "application/json", "Accept": "application/json"})
        with urllib.request.urlopen(ask, timeout=15) as r:
            return json.loads(r.read())["result"]["structuredContent"]

    def _owner_work_order(self, a):
        self.orders[a["order_id"]] = {"channel": "owner_manual", "client": a["client_name"], "due": self.now + timedelta(days=5)}
        self._note("order", order_id=a["order_id"], channel="owner_manual", client=a["client_name"], request=a["request_text"], start=a["start"], price_cents=a["price_cents"])
        return {"accepted": True}

    def _owner_work_status(self, a):
        order = self.orders[a["order_id"]]
        state = "report delivered" if self.now >= order["due"] else "on the owner's list"
        if order.get("state") != state:
            order["state"] = state
            self._note("order_state", order_id=a["order_id"], state=state)
        return {"state": state}
