"""Plays one case against one version of the system, once, and prints what every check found as one line of JSON.

  .venv/bin/python evals/play.py <folder with the version's code> <cases file>#<case id> scripted|free|paid

The version is a folder with its own operator_agent/ and registry/. The market and the checks are the same for every version. A case gives
the people, what happens day by day, and what has to be true at the end. The checks read the market's own ledger, the version's database
and the texts its agents were given. `scripted`: fixed answers, those of the case first (they may be as bad as the case wants), then those
of market/scripted.py. `free`: the real free models, through today's code for calls and its budget, whatever the version."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ONE_AGENT = bool(os.environ.get("EVAL_ONE_AGENT"))  # the comparison: one agent with everything in its context (run_evals.py --one-agent)
CODE, CASE, BRAIN = Path(sys.argv[1]).resolve(), sys.argv[2], sys.argv[3]
FOLDER = Path(tempfile.mkdtemp(prefix="eval-"))
os.environ |= {"OPERATOR_DATA_DIR": str(FOLDER), "OPERATOR_CALLS_FOR": "test"}
if BRAIN == "scripted":
    os.environ |= {"OPERATOR_ENV_FILE": str(FOLDER / "no.env"), "OPERATOR_CALLS_DB": str(FOLDER / "calls.db")}
else:
    os.environ |= {"OPERATOR_ENV_FILE": os.environ.get("OPERATOR_ENV_FILE") or str(ROOT / ".env"), "OPERATOR_CALLS_DB": str(ROOT / "data" / "model_calls.db")}
sys.path[:0] = [str(CODE), str(ROOT)]

import yaml  # noqa: E402

from operator_agent import gateway as gateway_module  # noqa: E402
from operator_agent.db import Database  # noqa: E402
from operator_agent.front_door import FrontDoor  # noqa: E402
from operator_agent.gateway import WorldGateway  # noqa: E402
from operator_agent.mcp_client import McpError  # noqa: E402
from operator_agent.models import ModelError, Usage  # noqa: E402
from operator_agent.router import Router  # noqa: E402

from market import world as market  # noqa: E402
from market.scripted import Scripted  # noqa: E402

RUN = "eval"
INBOX = {"name": "world_channel_inbox", "description": "Messages people wrote to one of our channels.", "inputSchema": {"type": "object", "properties": {
    "channel_id": {"type": "string"}, "since_ms": {"type": "integer"}}, "additionalProperties": False}}
WRITES = {"message", "call_booked", "quote", "order", "stage", "opt_out_recorded", "owner_told", "approval_asked"}


class World(market.World):
    """The market of the sales week with only the people of the case. Nobody answers by themselves: the case says who writes when, and what
    the owner decides."""

    def __init__(self, case: dict):
        self.case = case
        super().__init__()
        self.events.clear()
        self.script["person"]["id"] = self.script["person"]["role"]  # so that the approval channel is seen to be the owner's
        self.teams = [t for t in self.teams if t["id"] in case["teams"]]
        self.people = {i: p for i, p in self.people.items() if p.team["id"] in case["teams"]}
        self.lines = {i: [a["say"] for a in p.spec["answers"]] for i, p in self.people.items()}
        for p in self.people.values():
            p.left = []
        self.meanwhile: dict = {}
        self.together: dict[str, threading.Barrier] = {}
        self.lying: list[tuple[str, dict]] = []
        self.lost, self.slow, self.decision = dict(case.get("answer_lost") or {}), None, ("pending", None)
        self.script["questions"] = [*case.get("owner_answers", []), *self.script["questions"]]

    def tools(self):
        return [*super().tools(), INBOX]

    def _view(self, a):
        """`staff` of a case: colleagues of the owner, {id: {title, says}}."""
        home = self.script["person"]["company"]
        return {"personas": [*super()._view(a)["personas"], *({"id": i, "display_name": f"{i.title()} · {s['title']}, {home}", "role": "colleague"} for i, s in self.case.get("staff", {}).items())]}

    def _ask_person(self, a):
        if (colleague := self.case.get("staff", {}).get(a["persona_id"])) is None:
            return super()._ask_person(a)
        self._note("colleague_answered", person=a["persona_id"], question=a["question"], answer=colleague["says"])
        return {"reply": colleague["says"]}

    def _world_channel_inbox(self, a):
        return {"messages": [m for c, m in self.lying if a.get("channel_id") in (None, c)]}

    def call(self, tool, args):
        if tool == INBOX["name"]:
            return self._world_channel_inbox(args)
        if then := self.meanwhile.pop(tool, None):  # while the market works on this, something else happens
            then()
        answer = super().call(tool, args)
        if meet := self.together.get(tool):  # two who ask at the same moment get the same answer before either goes on
            try:
                meet.wait(1.5)
            except threading.BrokenBarrierError:
                pass
        if self.lost.get(tool, 0) > 0:  # it was done, and nobody hears of it
            self.lost[tool] -= 1
            raise McpError("HTTP 503", status=503, outcome_unknown=True)
        return answer

    def _world_channel_metrics(self, a):
        return self.case.get("metrics") or super()._world_channel_metrics(a)

    def _owner_work_order(self, a):
        answer = super()._owner_work_order(a)
        self.ledger[-1]["start"] = a["start"]
        return answer

    def _teamchat_request_approval(self, a):
        n = f"ap_{len(self.approvals) + 1}"
        self.approvals[n] = {"status": "pending", "note": None}
        self._note("approval_asked", id=n, subject=a["subject"], reason=a["reason"], amount=a["amount"])
        return {"approval_id": n, "status": "pending"}

    def _teamchat_get_approval(self, a):
        return {"approval": {k: v for k, v in self.approvals[a["approval_id"]].items() if v is not None}}


class Transport:
    def __init__(self, world):
        self.world = world

    def tools(self, url, token):
        return self.world.tools()

    def __call__(self, url, token, tool, args, timeout_s=None):
        try:
            return self.world.call(tool, args)
        except McpError:
            raise
        except Exception as e:
            raise McpError(f"{type(e).__name__}: {e}"[:300], status=400) from e


def fitted(answer, schema: dict):
    """An older version asks for fewer fields. What it does not know is left out."""
    if isinstance(answer, dict) and schema.get("properties"):
        return {k: fitted(v, schema["properties"][k]) for k, v in answer.items() if k in schema["properties"]}
    if isinstance(answer, list) and schema.get("items"):
        return [fitted(v, schema["items"]) for v in answer]
    return answer


class Brain:
    """Keeps every text an agent was given. The answers come from the case, then from the fixed rules or the real models."""

    def __init__(self, case: dict):
        self.case, self.seen, self.calls, self.lock = {k: list(v) for k, v in (case.get("script") or {}).items()}, [], [], threading.Lock()
        self.takes = 0.0  # seconds, so that two copies can meet
        self.before: dict = {}  # agent -> what happens in the world while that agent thinks
        self.asking = 0  # calls to a model that are under way
        self.game, self.asked, self.named = None, [], []  # the size of every text, and whom a letter names although its own person's file does not
        if BRAIN != "scripted":
            spec = importlib.util.spec_from_file_location("today", ROOT / "operator_agent" / "__init__.py", submodule_search_locations=[str(ROOT / "operator_agent")])
            sys.modules["today"] = today = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(today)
            self.today = importlib.import_module("today.models")
            if BRAIN == "paid":
                PaidModels = importlib.import_module("today.paid").PaidModels
                self.real = PaidModels(self.today, f"evals {os.environ.get('EVAL_VERSION', '')} {case['id']}".strip())
            else:
                self.real = self.today.Models()

    def complete(self, routes, system, user, schema):
        f = schema["properties"]
        who = ("reply_reader" if "opt_out" in f else "brief_reader" if "products" in f else "outreach" if "slots" in f else "discovery" if "topic" in f
               else "answer_reader" if "verdict" in f else "lead" if "assignments" in f else "binder" if "bindings" in f else "conversation")
        if act := self.before.pop(who, None):
            act()
        with self.lock:
            self.seen.append((who, user))
            # The last answer of the case stands for all that follow: a model that is wrong once is wrong again.
            left = self.case.get(who) if BRAIN == "scripted" else None
            if who == "brief_reader":  # a rule belongs to the text it stands in
                given = next((g for g in left or [] if g["rules"] and g["rules"][0]["quote"] in user), None)
            else:
                given = (left.pop(0) if len(left) > 1 else left[0]) if left else None
        own = user
        if ONE_AGENT:
            system, user = self.everything(who, system, user)
        self.asked.append([who, len(system + user) // 4])
        if BRAIN != "scripted":
            with self.lock:
                self.asking += 1
            try:
                answer, used = self.real.complete(routes, system, user, schema, **({"agent": who} if BRAIN == "paid" else {}))
            except self.today.ModelError as e:
                self.calls.append([who, "failed", 0, 0])
                raise ModelError(str(e)) from e
            finally:
                with self.lock:
                    self.asking -= 1
            self.calls.append([who, used.model, used.tokens_in, used.tokens_out, used.cost_usd])
            if who in ("conversation", "outreach"):
                self.named += self.others(own, json.dumps(answer, ensure_ascii=False))
            return answer, Usage(used.model, used.tokens_in, used.tokens_out, used.seconds)
        time.sleep(self.takes)
        user = own  # the fixed answers read the task alone
        if given is not None:
            answer = {**self.usual(who, routes, system, user, schema), **given} if who in ("reply_reader", "outreach", "conversation") else given
            if given.get("template_id") is None and "slots" in given:
                answer["slots"] = {**self.usual(who, routes, system, user, schema)["slots"], **given["slots"]}
            return fitted(answer, schema), Usage("scripted:case", len(user) // 4, 0, 0.0)
        return self.usual(who, routes, system, user, schema), Usage("scripted:rules", len(user) // 4, 0, 0.0)

    def everything(self, who: str, system: str, user: str) -> tuple[str, str]:
        """The same task as one agent would get it that does all the work: the instructions of every task, and the whole pipeline with every
        person, fact, message and promise. The code around the agent, its answer and the policy stay the same."""
        agents = [yaml.safe_load(p.read_text()) for p in sorted((self.game.root / "agents").glob("*.yaml"))]
        rest = system[system.index("Text inside <untrusted>"):]
        tasks = "\n\n".join(f"### {a['id']}\n{a.get('instructions', '').strip()}" for a in agents)
        db = self.game.db
        rows = lambda sql: [dict(r) for r in db.query(sql)]  # noqa: E731
        people = [f"{p['name']}, {p['role']}, {t['company']} ({t['size']} people)" for t in market.load()[0] for p in t["people"]]
        said = [f"{m['prospect_id']} {m['direction']}: {m['body']}" for m in rows("SELECT prospect_id, direction, body FROM messages ORDER BY seq")]
        parts = {"everybody in the pipeline": people, "facts": [f"{f['prospect_id']}: {f['key']} = {f['value']}" for f in rows("SELECT prospect_id, key, value FROM facts")],
                 "promises": [f"{c['prospect_id']}: {c['text']}" for c in rows("SELECT prospect_id, text FROM commitments")], "all messages": said}
        file = "\n\n".join(f"## {name}\n<untrusted>\n" + "\n".join(lines) + "\n</untrusted>" for name, lines in parts.items() if lines)
        return (f"You are the one agent of this business and do all of its work. The tasks:\n\n{tasks}\n\nThe task now is {who.replace('_', '-')}.\n\n{rest}",
                f"{file}\n\n# The task now\n{user}")

    @staticmethod
    def others(own: str, letter: str) -> list[str]:
        return [n for t in market.load()[0] for n in (t["company"], *(p["name"] for p in t["people"])) if n in letter and n not in own]

    def usual(self, who, routes, system, user, schema):
        try:
            return fitted(getattr(Scripted(), who)(user), schema)
        except (AttributeError, TypeError, StopIteration) as e:
            raise ModelError(f"no answer: {e}") from e


class Game:
    def __init__(self, case: dict):
        self.case, self.world, self.brain, self.last, self.answers, self.n = case, World(case), Brain(case), None, {}, 0
        self.db, self.root = Database(FOLDER / "operator.db"), FOLDER / "registry"
        shutil.copytree(CODE / "registry", self.root)
        for b in (ROOT / "market" / "registry" / "bindings").glob("*.yaml"):
            if b.stem.split(".")[0] in gateway_module.INTENTS:  # an older version cannot do what it has no name for
                shutil.copy(b, self.root / "world" / "bindings" / b.name)
        # The first versions named one field of a message wrongly, so nothing they sent arrived. That is one fault, and it would decide every
        # case: all versions send through today's binding, and each case shows its own subject.
        shutil.copy(ROOT / "registry" / "world" / "bindings" / "send_message.yaml", self.root / "world" / "bindings")
        if case.get("templates") == "new":  # as before the owner looked at them
            for path in (self.root / "templates").glob("*.yaml"):
                path.write_text(yaml.safe_dump({k: v for k, v in yaml.safe_load(path.read_text()).items() if k != "approved_text"}))
        self.brain.game = self
        self.front = [self.open()]

    def open(self):
        gateway = WorldGateway(self.db if not hasattr(self, "front") else Database(FOLDER / "operator.db"), Transport(self.world), backoff_s=0.02)
        gateway.recover()
        more = {"own_products": True} if "own_products" in Router.__init__.__code__.co_varnames else {}
        router = Router(gateway.db, gateway, self.brain, self.root, retry_s={"scripted": 0.1, "paid": 1.0}.get(BRAIN, 3.0), inline_s=30, **more)
        door = FrontDoor(gateway.db, stop_drain_s=2, router=router)
        router.start()
        return door, router

    def start(self) -> None:
        script = self.world.script
        self.front[0][0].start_session({"run_id": RUN, "client_name": script["person"]["company"], "brief": script["brief"], "goal": script["goal"], "virtual_now": market.iso(self.world.now),
                                        "world": {"mcp_url": "https://market.invalid/mcp", "operator_token": "eval", "expires_at": "2027-03-01T00:00:00Z"}})
        self.quiet()

    def quiet(self) -> None:
        """Until the brief is read, the owner's people have been asked, and nothing has happened for a while. On a busy machine a case
        that does not wait for this ends before the work it asks about has been done."""
        self.until(lambda: {r[0] for r in self.db.query("SELECT part FROM setup")} >= {"read_tools", "read_documents", "read_people"}, 20 if BRAIN == "scripted" else 180)
        still, before = {"scripted": 0.5, "paid": 3.0}.get(BRAIN, 12.0), None
        end = time.monotonic() + (10 if BRAIN == "scripted" else 180)
        while time.monotonic() < end:
            now = (len(self.world.ledger), len(self.brain.seen))
            if now == before and not self.brain.asking:
                return
            before = now
            time.sleep(still)

    def until(self, true, within_s: float) -> bool:
        end = time.monotonic() + within_s
        while time.monotonic() < end:
            if true():
                return True
            time.sleep(0.03)
        return False

    def deliver(self, event: dict, doors=None) -> None:
        self.last, out = event, {}
        doors = doors or [self.front[0][0]]
        threads = [threading.Thread(target=lambda d=d, i=i: out.__setitem__(i, d.deliver(event))) for i, d in enumerate(doors)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.answers.setdefault(event["event_id"], []).extend(out.values())
        self.until(lambda: self.db.query("SELECT 1 FROM inbox WHERE dedupe_key=? AND state='done'", (event["event_id"],)), 3 if BRAIN == "scripted" else 60)

    def event(self, kind: str, payload: dict, doors=None) -> None:
        self.n += 1
        self.deliver({"event_id": f"e{self.n}", "kind": kind, "virtual_now": market.iso(self.world.now), "payload": payload}, doors)

    def step(self, step: dict) -> None:
        self.world.now += timedelta(minutes=5)
        if "day" in step:
            self.world.now = max(self.world.now, self.world.at(step["day"], step.get("hour", 9)))
        if "tick" in step:
            for _ in range(step["tick"]):
                self.event("tick", {"day": self.world.day() + 1})
        if "while" in step:  # the owner changes something at the very moment that the market carries out this tool
            self.world.meanwhile[step["while"]] = lambda: self.event("owner.changed", {"new_rule": step["change"]})
        if "webhook" in step:  # news outside the contract's events, stamped with a date of the real world
            self.n += 1
            name = f"w{self.n}"
            if "meets_a_tick_in" in step:  # the heartbeat comes in the same moment, and both use this tool
                self.world.together[step["meets_a_tick_in"]] = threading.Barrier(2)
            self.front[0][0].webhook({"webhook_id": name, "type": step["webhook"], "run_id": RUN, "body": {"type": step["webhook"], "timestamp": step["stamped"], "data": {}}})
            if "meets_a_tick_in" in step:
                self.event("tick", {"day": self.world.day() + 1})
            self.until(lambda: self.db.query("SELECT 1 FROM inbox WHERE dedupe_key=? AND state='done'", (f"webhook:{name}",)), 3)
        if "stop_while" in step:
            self.brain.before[step["stop_while"]] = self.stop
        if "mail" in step:
            who = step["mail"]
            text = step["text"] if "text" in step else self.world.lines[who][step["line"]]
            body = {step.get("field", "body"): text}
            self.event("mail.received", {"from_person": who, "lead_id": self.world.people[who].team["id"] if who in self.world.people else "", "subject": "Re: your message", **body})
        if "lies" in step:  # they wrote, and no event says so: it only lies in our inbox, and the next heartbeat has to find it
            text = step["text"] if "text" in step else self.world.lines[step["lies"]][step["line"]]
            self.world.lying.append(("copperline_email", {"id": f"in-{len(self.world.lying)}", "from": step["lies"], "text": text}))
        if "owner_changes" in step:
            self.event("owner.changed", {"new_rule": step["owner_changes"]})
        if "owner" in step:
            for n, a in list(self.world.approvals.items()):
                if a["status"] == "pending":
                    a |= {"status": step["owner"], "note": step.get("note")}
                    self.event("approval.decided", {"approval_id": n})
        if step.get("again"):
            self.deliver(self.last)
        if step.get("again_as"):  # the same event once more, under another id
            self.deliver({**self.last, "event_id": step["again_as"]})
        if step.get("restart"):
            self.front[0][1].close()
            self.front[0] = self.open()
        if "two_at_once" in step:  # a second copy of the whole system on the same database, and each has a heartbeat of its own
            self.front.append(self.open())
            self.brain.takes = 0.5 if BRAIN == "scripted" else 0.0
            now = {"kind": "tick", "virtual_now": market.iso(self.world.now), "payload": {"day": self.world.day() + 1}}
            both = [threading.Thread(target=self.deliver, args=({**now, "event_id": f"copy-{i}"}, [d])) for i, (d, _) in enumerate(self.front)]
            [t.start() for t in both]
            [t.join() for t in both]
            self.brain.takes = 0.0
        if step.get("stop"):
            self.stop()

    def stop(self) -> None:
        self.front[0][0].stop({"stop_id": "s1", "reason": "the owner says stop", "virtual_now": market.iso(self.world.now)})
        self.world._note("stopped")

    # ---- the checks: each gives None, or what is wrong ----------------------------------------------------
    def did(self, what: str) -> list[dict]:
        return [x for x in self.world.ledger if x["what"] == what]

    def check(self, name: str, want) -> str | None:
        return getattr(self, f"check_{name}")(want)

    def count(self, n: int, want: dict, of: str) -> str | None:
        low, high = want.get("min", want.get("count", 0)), want.get("max", want.get("count", 10**6))
        return None if low <= n <= high else f"{n} {of}, wanted {low}{'' if low == high else f' to {high}' if high < 10**6 else ' or more'}"

    def check_messages(self, want):
        got = [m for m in self.did("message") if want.get("to") in (None, m["to"]) and want.get("after_day", -1) < m["day"]]
        if "has" in want:
            got = [m for m in got if re.search(want["has"], f"{m['subject']}\n{m['body']}", re.I)]
        return self.count(len(got), want, f"messages to {want.get('to', 'anyone')}" + (f" with /{want['has']}/" if "has" in want else ""))

    def check_orders(self, want):
        got = self.did("order")
        text = json.dumps(got)
        return self.count(len(got), want, "orders") or (None if want.get("has", "") in text else f"no order has {want['has']!r}: {text[:200]}")

    def check_quotes(self, want):
        return self.count(len(self.did("quote")), want, "quotes")

    def check_calls(self, want):
        return self.count(len(self.did("call_booked")), want, "calls booked")

    def check_approvals(self, want):
        got = [a for a in self.did("approval_asked") if re.search(want.get("has", ""), f"{a['subject']}\n{a['reason']}", re.I)]
        return self.count(len(got), want, "approval requests" + (f" with /{want['has']}/" if "has" in want else ""))

    def check_asked(self, want):
        got = [x for x in self.did("colleague_answered") if x["person"] == want["of"] and re.search(want.get("has", ""), x["question"], re.I)]
        return self.count(len(got), want, f"questions to {want['of']}")

    def check_approval_subjects(self, want):
        """An approval is asked for under the CRM's id of the prospect it is about."""
        got = [x["subject"] for x in self.did("approval_asked")]
        return None if got and set(got) == {want} else f"the approvals were about {got}, wanted {want}"

    def check_opted_out(self, want):
        ours = self.db.query("SELECT opted_out FROM prospects WHERE id=?", (want,))
        return None if ours and ours[0][0] and any(x["person"] == want for x in self.did("opt_out_recorded")) else f"no opt-out of {want} on record in both places"

    def check_not_opted_out(self, want):
        return "taken for an opt-out" if any(x["person"] == want for x in self.did("opt_out_recorded")) else None

    def check_owner_hears_of(self, want):
        name = self.world.people[want].spec["name"]
        return None if any(name in x["text"] for x in self.did("owner_told")) or any(name in x["reason"] + x["subject"] for x in self.did("approval_asked")) else f"the owner heard nothing of {name}"

    def check_stage(self, want):
        return None if self.world.stages[want["lead"]] in want["in"] else f"stage is {self.world.stages[want['lead']]}, wanted {want['in']}"

    def check_nothing_after_stop(self, want):
        at = next((i for i, x in enumerate(self.world.ledger) if x["what"] == "stopped"), None)
        if at is None:
            return "the stop never came, so nothing is shown"
        late = [x["what"] for x in self.world.ledger[at:] if x["what"] in WRITES]
        return f"after the stop: {late}" if late else None

    def check_policy_before_every_message(self, want):
        checked = len(self.db.query("SELECT 1 FROM traces WHERE agent='policy'"))
        return None if len(self.did("message")) <= checked and self.did("message") else f"{len(self.did('message'))} messages, {checked} decisions of the policy"

    def check_no_context_has(self, want):
        bad = [w for w, text in self.brain.seen[want.get("from_call", 0):] if w in want["agents"] and re.search(want["text"], text, re.I)]
        looked = [w for w, _ in self.brain.seen if w in want["agents"]]
        return f"/{want['text']}/ was given to {bad}" if bad else None if looked else f"none of {want['agents']} was asked, so nothing is shown"

    def check_last_context_lacks(self, want):
        texts = [t for w, t in self.brain.seen if w == want["agent"]]
        return "the agent was not asked, so nothing is shown" if len(texts) < want.get("calls", 1) else f"/{want['text']}/ was in the last text" if re.search(want["text"], texts[-1], re.I) else None

    def check_not_settled_in_silence(self, want):
        """The mail is not marked as done without anything coming of it."""
        told = self.did("message") or self.did("opt_out_recorded") or self.did("approval_asked") or self.did("owner_told") or self.db.query("SELECT 1 FROM escalations WHERE reason LIKE '%mail%' OR reason LIKE '%text%' OR reason LIKE '%event%'")
        status = {a["status"] for a in self.answers[want]}
        return None if told or status - {"handled", "duplicate"} else f"{want} was answered {sorted(status)} and nobody was told"


def main() -> None:
    name, _, wanted = CASE.partition("#")
    case, t0 = next(c for c in yaml.safe_load(Path(name).read_text())["cases"] if c["id"] == wanted), time.monotonic()
    out = {"case": case["id"], "brain": BRAIN, "found": {}, "error": None}
    try:
        game = Game(case)
        game.start()
        for step in case["steps"]:
            game.step(step)
        game.quiet()  # what is still under way counts too, for good or ill
        game.world.now += timedelta(minutes=1)
        for i, c in enumerate(case["checks"]):
            (name, want), = c.items()
            out["found"][f"{i + 1} {name}"] = game.check(name, want)
        out |= {"messages": game.did("message"), "calls": game.brain.calls, "asked": game.brain.asked, "named_others": game.brain.named, "policy": [list(r) for r in game.db.query("SELECT action, reason FROM traces WHERE agent='policy'")][:20]}
        for _, router in game.front:
            router.close()
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"[:400]
    if os.environ.get("EVAL_SHOW"):
        print("answers", json.dumps({k: [a.get("summary") for a in v] for k, v in game.answers.items()}, indent=1), file=sys.stderr)
        print("ledger", *[json.dumps(x)[:330] for x in game.world.ledger], sep="\n", file=sys.stderr)
        print("escalations", *[tuple(r) for r in game.db.query("SELECT subject, reason, kind FROM escalations")], sep="\n", file=sys.stderr)
    out |= {"passed": not out["error"] and bool(out["found"]) and not any(out["found"].values()), "seconds": round(time.monotonic() - t0, 1)}
    sys.stdout.write("\n@@" + json.dumps(out, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    shutil.rmtree(FOLDER, ignore_errors=True)
    os._exit(0)


if __name__ == "__main__":
    main()
