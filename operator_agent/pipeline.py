"""Reads and writes of the pipeline tables: prospects, messages, facts, commitments, drafts.

A `ProspectView` is bound to one prospect of one run and is all that prospect-facing agents are built
from. It has no way to ask for another prospect."""

from __future__ import annotations

import hashlib
import json
import re
import os
import threading
import time
import uuid
from contextlib import contextmanager

from . import clock
from .db import Database
from .log import log, now_iso
from .render import money
from .rules import enforces

LEASE_S = 300.0


def address_hash(run_id: str, channel: str, address: str) -> str:
    return hashlib.sha256(json.dumps([run_id, channel, address.strip().lower()]).encode()).hexdigest()


def is_forgotten(con, run_id: str, person: str | None = None, channel: str = "", address: str = "") -> str | None:
    """The id of the person we were asked to forget, by their id or by an address of theirs."""
    ask = con.query if isinstance(con, Database) else lambda sql, p: con.execute(sql, p).fetchall()
    hit = ask("SELECT ref FROM forgotten WHERE run_id=? AND scope='person' AND (ref=? OR (address_hash IS NOT NULL AND address_hash=?))",
              (run_id, person or "", address_hash(run_id, channel, address) if address else ""))
    return hit[0][0] if hit else None


def fact_may_return(con, run_id: str, person: str, key: str, source_ref: str | None) -> bool:
    """False for a fact that was forgotten and that an older message would bring back."""
    gone = con.execute("SELECT MAX(upto) FROM forgotten WHERE run_id=? AND scope='fact' AND ref=?", (run_id, f"{person}/{key}")).fetchone()[0]
    if gone is None:
        return True
    said = con.execute("SELECT seq FROM messages WHERE run_id=? AND id=?", (run_id, source_ref or "")).fetchone()
    return said is not None and said[0] > gone


def add_prospects(db: Database, run_id: str, people: list[dict]) -> int:
    """Add people we do not have yet; `contact.<channel>` fields are their addresses. Someone listed
    again, under another id or on another channel, is the same person when an address, or the name and
    company, is the same. A known person keeps their state and opt-out."""
    added = 0
    with db.tx() as con:
        for p in people:
            contacts = {k.removeprefix("contact."): str(v).strip() for k, v in p.items()
                        if k.startswith("contact.") and v}
            if not all(p.get(k) for k in ("id", "name", "company")):
                continue
            if (is_forgotten(con, run_id, str(p["id"])) or is_forgotten(con, run_id, channel="name", address=f"{p['name']}|{p['company']}")
                    or any(is_forgotten(con, run_id, channel=c, address=a) for c, a in contacts.items())):
                continue  # the market still lists them; we do not learn them again
            known = con.execute("SELECT id FROM prospects WHERE run_id=? AND (id=? OR (lower(name)=lower(?) AND"
                                " lower(company)=lower(?)))", (run_id, str(p["id"]), p["name"], p["company"])).fetchone()
            who = known["id"] if known else next(filter(None, (
                _person_at(con, run_id, c, a) for c, a in contacts.items())), None)
            if who is None:
                who, added = str(p["id"]), added + 1
                con.execute("INSERT INTO prospects (run_id, id, name, company, role) VALUES (?,?,?,?,?)",
                            (run_id, who, p["name"], p["company"], p.get("role")))
            con.execute("UPDATE prospects SET lead_id=COALESCE(?, lead_id) WHERE run_id=? AND id=?",
                        (p.get("lead_id"), run_id, who))
            for channel, address in contacts.items():
                con.execute("INSERT OR IGNORE INTO contacts VALUES (?,?,?,?)", (run_id, who, channel, address))
            _set_attributes(con, run_id, who, p)
    return added


def _set_attributes(con, run_id: str, prospect_id: str, item: dict) -> None:
    for k, v in item.items():
        if k.startswith("attribute.") and v not in (None, ""):
            con.execute("INSERT OR REPLACE INTO attributes VALUES (?,?,?,?)",
                        (run_id, prospect_id, k.removeprefix("attribute."), str(v)))


def add_companies(db: Database, run_id: str, companies: list[dict]) -> None:
    """For a CRM that keeps the industry with the company and not with the person."""
    with db.tx() as con:
        for c in companies:
            for p in con.execute("SELECT id FROM prospects WHERE run_id=? AND lower(company)=lower(?)",
                                 (run_id, c["name"])).fetchall():
                if is_forgotten(con, run_id, p["id"]):
                    continue
                _set_attributes(con, run_id, p["id"], c)


def _person_at(con, run_id: str, channel: str, address: str) -> str | None:
    row = con.execute("SELECT prospect_id FROM contacts WHERE run_id=? AND channel=? AND lower(address)=lower(?)",
                      (run_id, channel, address)).fetchone()
    return row and row[0]


def find_person(db: Database, run_id: str, channel: str, address: str) -> str | None:
    with db.tx() as con:
        return _person_at(con, run_id, channel, address)


def current_channel(con, run_id: str, prospect_id: str) -> str | None:
    """Where the conversation is: the channel of their newest message, or else of our newest."""
    row = con.execute("SELECT channel FROM messages WHERE run_id=? AND prospect_id=? ORDER BY direction='in' DESC,"
                      " seq DESC LIMIT 1", (run_id, prospect_id)).fetchone()
    return row and row[0]


def escalate(db: Database, run_id: str, subject: str, reason: str, rule_id: str | None = None,
             kind: str = "escalation") -> None:
    with db.tx() as con:
        new = con.execute("INSERT OR IGNORE INTO escalations (run_id, subject, kind, rule_id, reason, created_at)"
                          " VALUES (?,?,?,?,?,?)", (run_id, subject, kind, rule_id, reason, now_iso())).rowcount
    if new:
        log(kind, run_id=run_id, subject=subject, rule=rule_id, reason=reason[:200])


def virtual_now(db: Database, run_id: str) -> str:
    return db.query("SELECT virtual_now FROM sessions WHERE run_id=?", (run_id,))[0][0] or now_iso()


def virtual_now_in(con, run_id: str) -> str:
    return con.execute("SELECT virtual_now FROM sessions WHERE run_id=?", (run_id,)).fetchone()[0] or now_iso()


def unanswered(db: Database, run_id: str) -> list[dict]:
    """People who wrote last and got nothing: no outcome, no queued task, no approval the owner is looking
    at. Empty is the promise this system makes; the heartbeat (router._tick) takes up whoever is in it."""
    return [dict(r) for r in db.query(
        "SELECT m.prospect_id, m.id AS message_id FROM messages m WHERE m.run_id=? AND m.direction='in'"
        " AND NOT EXISTS (SELECT 1 FROM messages l WHERE l.run_id=m.run_id AND l.prospect_id=m.prospect_id AND l.seq>m.seq AND l.kind!='update')"
        " AND NOT EXISTS (SELECT 1 FROM outcomes o WHERE o.run_id=m.run_id AND o.message_id=m.id)"
        " AND NOT EXISTS (SELECT 1 FROM inbox i WHERE i.source='deliver' AND i.run_id=m.run_id AND i.dedupe_key=m.id"
        " AND i.state='queued')"
        " AND NOT EXISTS (SELECT 1 FROM drafts d JOIN approvals a ON a.draft_id=d.id WHERE d.run_id=m.run_id"
        " AND d.reply_to=m.id AND d.kind='reply' AND d.state='waiting' AND a.state='requested' AND a.world_id IS NOT NULL)"
        " ORDER BY m.seq", (run_id,))]


def _is_dead(holder: str) -> bool:
    """Whether the process that took this lease, on this machine, is gone. When in doubt it is not."""
    pid = re.match(r"pid(\d+):", holder)
    if not pid:
        return False
    try:
        os.kill(int(pid[1]), 0)
    except ProcessLookupError:
        return True
    except OSError:
        pass
    return False


@contextmanager
def lease(db: Database, thread: str, wait_s: float = 120.0):
    """Hold a prospect (or the set-up) for one worker. It expires, and one that a dead process held is free at once, so
    that a restart goes on without waiting."""
    holder, deadline = f"pid{os.getpid()}:{threading.get_ident()}-{uuid.uuid4()}", time.monotonic() + wait_s
    while True:
        with db.tx() as con:
            con.execute("DELETE FROM leases WHERE thread=? AND expires_at<?", (thread, time.time()))
            held = con.execute("SELECT holder FROM leases WHERE thread=?", (thread,)).fetchone()
            if held and _is_dead(held[0]):
                con.execute("DELETE FROM leases WHERE thread=? AND holder=?", (thread, held[0]))
            if con.execute("INSERT OR IGNORE INTO leases VALUES (?,?,?)",
                           (thread, holder, time.time() + LEASE_S)).rowcount:
                break
        if time.monotonic() > deadline:
            raise TimeoutError(f"{thread} is busy")
        time.sleep(0.05)
    try:
        yield
    finally:
        with db.tx() as con:
            con.execute("DELETE FROM leases WHERE thread=? AND holder=?", (thread, holder))


class ProspectView:
    def __init__(self, db: Database, run_id: str, prospect_id: str):
        self.db, self.run_id, self.id = db, run_id, prospect_id

    def _rows(self, sql: str, *params) -> list[dict]:
        return [dict(r) for r in self.db.query(sql, (self.run_id, self.id, *params))]

    @property
    def subject(self) -> str:
        return f"prospect:{self.id}"

    @property
    def now(self) -> str:
        return virtual_now(self.db, self.run_id)

    def record(self) -> dict:
        return self._rows("SELECT * FROM prospects WHERE run_id=? AND id=?")[0]

    def contacts(self) -> dict[str, str]:
        """channel -> address"""
        return {r["channel"]: r["address"] for r in self._rows("SELECT * FROM contacts WHERE run_id=? AND prospect_id=?")}

    def attributes(self) -> dict[str, str]:
        return {r["field"]: r["value"] for r in self._rows("SELECT * FROM attributes WHERE run_id=? AND prospect_id=?")}

    def channel(self) -> str | None:
        with self.db.tx() as con:
            return current_channel(con, self.run_id, self.id)

    def messages(self) -> list[dict]:
        return self._rows("SELECT * FROM messages WHERE run_id=? AND prospect_id=? ORDER BY seq")

    def last_reply(self) -> dict | None:
        replies = [m for m in self.messages() if m["direction"] == "in"]
        return replies[-1] if replies else None

    def commitments(self) -> list[dict]:
        return self._rows("SELECT * FROM commitments WHERE run_id=? AND prospect_id=? AND state='open'"
                          " ORDER BY message_id, n")

    def calls(self) -> list[dict]:
        return self._rows("SELECT * FROM calls WHERE run_id=? AND prospect_id=?")

    def orders(self) -> list[dict]:
        return self._rows("SELECT * FROM orders WHERE run_id=? AND prospect_id=? AND placed=1 ORDER BY rowid")

    def ordered_prices(self) -> dict[tuple[str, str], int]:
        return {(o["product"], o["price_key"]): o["price_cents"] for o in self.orders()}

    def told_price(self, product: str, key: str, now: dict) -> int | None:
        """The amount that our newest message naming this price showed them. Looked up among every amount the price has had in this run."""
        had = {now["amount_cents"]} | {json.loads(r["body_json"])["prices"].get(key, now)["amount_cents"] for r in self.db.query(
            "SELECT body_json FROM registry_versions WHERE run_id=? AND kind='product' AND entry_id=?", (self.run_id, product))}
        for m in self._rows("SELECT m.body, d.output_json FROM messages m JOIN drafts d ON d.id=m.id WHERE m.run_id=? AND m.prospect_id=? AND m.direction='out' ORDER BY m.seq DESC"):
            if f"price:{product}/{key}}}" in m["output_json"]:
                shown = [c for c in sorted(had) if re.search(rf"(?<![\d.,]){re.escape(money({**now, 'amount_cents': c}))}(?![\d]|[.,]\d)", m["body"])]
                return shown[0] if len(shown) == 1 else None
        return None

    def asked_for(self) -> set[str]:
        """What the reader found that they asked for, in any of their messages."""
        read = [json.loads(m["reader_json"]) for m in self.messages() if m["reader_json"]]
        wants = {"wants_call": "call", "wants_pilot": "pilot", "wants_discount": "discount"}
        return {a for f in read for a in [*f.get("asks_for", []), wants.get(f["intent"])] if a}

    def start_cleared(self, action: dict) -> bool:
        """Everybody who had to be asked about this start date said yes (deals.consult)."""
        rows = self._rows("SELECT verdict FROM consults WHERE run_id=? AND prospect_id=? AND topic=?", start_topic(action))
        return bool(rows) and all(r["verdict"] == "yes" for r in rows)

    def start_state(self, action: dict) -> str:
        """agreed: everybody who was asked said yes. held: somebody the rule names is there and has not agreed, or anybody said no. open:
        there is nobody of those the rule names, and the owner gave no clear answer."""
        if self.start_cleared(action):
            return "agreed"
        rows = self._rows("SELECT person, verdict FROM consults WHERE run_id=? AND prospect_id=? AND topic=?", start_topic(action))
        owner = {r[0] for r in self.db.query("SELECT person FROM owner_person WHERE run_id=?", (self.run_id,))}
        return "held" if any(r["verdict"] == "no" or r["verdict"] != "yes" and r["person"] not in owner for r in rows) else "open"

    def asked_about(self, action: dict) -> list:
        return self._rows("SELECT person, answer, verdict FROM consults WHERE run_id=? AND prospect_id=? AND topic=? ORDER BY rowid", start_topic(action))

    def interest(self) -> set[str]:
        """What shows a need or an interest of their own: they said so, or asked for a call, a price or a pilot. A
        question alone is none, nor is a mail that tries to steer us. What came before a "no" does not count."""
        out: set[str] = set()
        wants = {"interested": "interested", "wants_call": "call", "wants_pilot": "pilot", "wants_discount": "discount"}
        for f in [json.loads(m["reader_json"]) for m in self.messages() if m["reader_json"]]:
            if f["intent"] == "decline":
                out = set()
            elif not f["injected_instruction_suspected"]:
                out |= {a for a in [*f.get("asks_for", []), wants.get(f["intent"])] if a}
        return out

    def record_call(self, slot: str) -> None:
        with self.db.tx() as con:
            con.execute("INSERT OR IGNORE INTO calls VALUES (?,?,?,?)", (self.run_id, self.id, slot, self.now))
        self.set_state("call_booked")

    def reserve_order(self, order_id: str, product: str, price_key: str, price_cents: int) -> None:
        with self.db.tx() as con:
            con.execute("INSERT OR REPLACE INTO orders (run_id, order_id, prospect_id, product, price_key, price_cents, placed_at)"
                        " VALUES (?,?,?,?,?,?,?)", (self.run_id, order_id, self.id, product, price_key, price_cents, self.now))

    def record_order(self, order_id: str) -> dict:
        with self.db.tx() as con:
            con.execute("UPDATE orders SET placed=1 WHERE run_id=? AND order_id=?", (self.run_id, order_id))
        self.set_state("pilot_ordered")
        return next(o for o in self.orders() if o["order_id"] == order_id)

    @enforces("R11", "R12")
    def usable_facts(self, max_age_days: float) -> list[dict]:
        """Current facts that are fresh in virtual time and that nobody contradicts."""
        rows = self._rows("SELECT * FROM facts WHERE run_id=? AND prospect_id=? AND replaced_by IS NULL"
                          " AND conflicted=0 ORDER BY id")
        return [f for f in rows if clock.days_between(f["fetched_at"], self.now) <= max_age_days]

    def set_state(self, state: str, waits: bool = False) -> None:
        """waits: an order of theirs waits for the owner, which counts for more than the call that is booked."""
        with self.db.tx() as con:
            # A booked call or an order is a fact; a later question that goes to the owner does not undo it.
            con.execute("UPDATE prospects SET state=? WHERE run_id=? AND id=? AND opted_out=0 AND NOT"
                        " ((state='pilot_ordered' OR state='call_booked' AND NOT ?) AND ? IN ('handed_to_owner', 'declined'))"
                        " AND NOT (state='pilot_ordered' AND ?='call_booked')", (state, self.run_id, self.id, waits, state, state))

    def opt_out(self) -> None:
        with self.db.tx() as con:
            con.execute("UPDATE prospects SET opted_out=1, state='opted_out', opted_out_at=? WHERE run_id=? AND id=?"
                        " AND opted_out=0", (self.now, self.run_id, self.id))
            _supersede(con, self.run_id, self.id)
        log("opted_out", run_id=self.run_id, prospect=self.id)

    def add_reply(self, event_id: str, subject: str | None, body: str, channel: str = "email") -> None:
        """Store a reply. Whatever was drafted before it is out of date."""
        with self.db.tx() as con:
            new = con.execute("INSERT OR IGNORE INTO messages (run_id, id, prospect_id, direction, kind, channel,"
                              " subject, body, virtual_at) VALUES (?,?,?,'in','reply',?,?,?,?)",
                              (self.run_id, event_id, self.id, channel, subject, body, self.now)).rowcount
            if new:
                _supersede(con, self.run_id, self.id)
                con.execute("UPDATE prospects SET state='in_conversation' WHERE run_id=? AND id=?"
                            " AND state IN ('new', 'contacted')", (self.run_id, self.id))

    def said_already(self, event_id: str, subject: str | None, body: str, channel: str) -> str | None:
        """The message that this event repeats under another id: the same person, channel, subject and words. A few words, such as
        "yes", are only taken for the same within the hour; anybody may say them again the same day."""
        def plain(text: str | None) -> list[str]:
            return re.findall(r"\w+", (text or "").lower())

        near = 1.0 if len(plain(body)) >= 4 else 1 / 24
        for m in self.messages():
            if m["direction"] == "in" and m["id"] != event_id and m["channel"] == channel and plain(m["body"]) == plain(body) and plain(m["subject"]) == plain(subject) \
                    and abs(clock.days_between(m["virtual_at"], self.now)) < near:
                return m["id"]
        return None

    def settle(self, message_id: str, outcome: str, reason: str) -> None:
        """What came of their message. The first outcome stands."""
        with self.db.tx() as con:
            _settle(con, self.run_id, message_id, self.id, outcome, reason)

    def settled(self, message_id: str) -> bool:
        """It has an outcome, or its answer lies with the owner for a yes."""
        return bool(self._rows("SELECT 1 FROM outcomes WHERE run_id=? AND prospect_id=? AND message_id=?", message_id)
                    or self._rows("SELECT 1 FROM drafts d JOIN approvals a ON a.draft_id=d.id WHERE d.run_id=? AND"
                                  " d.prospect_id=? AND d.reply_to=? AND d.kind='reply' AND d.state='waiting'"
                                  " AND a.world_id IS NOT NULL", message_id))

    def refer(self, name: str | None) -> None:
        """They named a colleague to write to instead. Only people already in the market count."""
        with self.db.tx() as con:
            con.execute("UPDATE prospects SET referred_by=? WHERE run_id=? AND id!=? AND lower(name)=lower(?)"
                        " AND company=(SELECT company FROM prospects WHERE run_id=? AND id=?)",
                        (self.id, self.run_id, self.id, (name or "").strip(), self.run_id, self.id))

    def set_reader_fields(self, event_id: str, fields: dict) -> None:
        with self.db.tx() as con:
            con.execute("UPDATE messages SET reader_json=? WHERE run_id=? AND id=?",
                        (json.dumps(fields), self.run_id, event_id))

    def add_fact(self, key: str, value: str, source: str, source_ref: str | None = None) -> None:
        """The same person replaces their own fact. A different value from someone else marks both
        conflicted until one source settles it."""
        with self.db.tx() as con:
            if not fact_may_return(con, self.run_id, self.id, key, source_ref):
                return
            old = con.execute("SELECT * FROM facts WHERE run_id=? AND prospect_id=? AND key=? AND replaced_by IS NULL",
                              (self.run_id, self.id, key)).fetchall()
            if any(f["source"] == source and f["value"] == value and f["source_ref"] == source_ref for f in old):
                return
            others = [f for f in old if f["source"] != source and f["value"].strip().lower() != value.strip().lower()]
            new = con.execute("INSERT INTO facts (run_id, prospect_id, key, value, source, source_ref, fetched_at,"
                              " conflicted) VALUES (?,?,?,?,?,?,?,?)",
                              (self.run_id, self.id, key, value, source, source_ref, self.now, bool(others))).lastrowid
            for f in old:
                if f["source"] == source:
                    con.execute("UPDATE facts SET replaced_by=? WHERE id=?", (new, f["id"]))
            # Settled when every remaining source agrees; otherwise all of them are in conflict.
            con.execute("UPDATE facts SET conflicted=? WHERE run_id=? AND prospect_id=? AND key=?"
                        " AND replaced_by IS NULL", (bool(others), self.run_id, self.id, key))

    def record_sent(self, draft: dict, subject: str, body: str, commitments: list[dict]) -> None:
        """What the executor writes after a message left. A repeat changes nothing."""
        with self.db.tx() as con:
            con.execute("INSERT OR IGNORE INTO messages (run_id, id, prospect_id, direction, kind, channel,"
                        " subject, body, virtual_at) VALUES (?,?,?,'out',?,?,?,?,?)",
                        (self.run_id, draft["id"], self.id, draft["kind"], draft["channel"], subject, body, self.now))
            for n, c in enumerate(commitments):
                con.execute("INSERT OR IGNORE INTO commitments (run_id, prospect_id, message_id, n, text, due)"
                            " VALUES (?,?,?,?,?,?)", (self.run_id, self.id, draft["id"], n, c["text"], c.get("due")))
            con.execute("UPDATE drafts SET state='sent' WHERE id=?", (draft["id"],))
            if draft["kind"] == "reply" and draft["reply_to"]:
                over = draft.get("output", {}).get("next") == "send_and_hand_to_owner"
                _settle(con, self.run_id, draft["reply_to"], self.id, "handed_over" if over else "replied",
                        f"answered by message {draft['id']}" + (f", and handed over: {draft['output']['reason']}" if over else ""))
            con.execute("UPDATE prospects SET state='contacted' WHERE run_id=? AND id=? AND state='new'",
                        (self.run_id, self.id))


def start_topic(action: dict) -> str:
    return f"start:{action['product']}:{(action.get('start') or '').strip().lower()}"


def _settle(con, run_id: str, message_id: str, prospect_id: str, outcome: str, reason: str) -> None:
    con.execute("INSERT OR IGNORE INTO outcomes VALUES (?,?,?,?,?,?)",
                (run_id, message_id, prospect_id, outcome, reason[:1000], now_iso()))


def _supersede(con, run_id: str, prospect_id: str) -> None:
    con.execute("UPDATE drafts SET state='superseded' WHERE run_id=? AND prospect_id=? AND state IN"
                " ('drafted', 'waiting')", (run_id, prospect_id))


def draft(db: Database, draft_id: str) -> dict | None:
    rows = db.query("SELECT * FROM drafts WHERE id=?", (draft_id,))
    return {**dict(rows[0]), "output": json.loads(rows[0]["output_json"])} if rows else None


def set_draft(db: Database, draft_id: str, state: str, verdict: dict | None = None) -> None:
    """A superseded draft stays superseded."""
    with db.tx() as con:
        con.execute("UPDATE drafts SET state=?, verdict_json=COALESCE(?, verdict_json) WHERE id=?"
                    " AND state != 'superseded'", (state, verdict and json.dumps(verdict), draft_id))
