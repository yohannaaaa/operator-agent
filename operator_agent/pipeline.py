"""Reads and writes of the pipeline tables: prospects, messages, facts, commitments, drafts.

A `ProspectView` is bound to one prospect of one run and is all that prospect-facing agents are built
from. It has no way to ask for another prospect."""

from __future__ import annotations

import json
import threading
import time
import uuid
from contextlib import contextmanager

from . import clock
from .db import Database
from .log import log, now_iso
from .rules import enforces

LEASE_S = 300.0


def add_prospects(db: Database, run_id: str, people: list[dict]) -> int:
    """Add people we do not have yet. A known person keeps their state and opt-out."""
    with db.tx() as con:
        return sum(con.execute(
            "INSERT OR IGNORE INTO prospects (run_id, id, name, email, company, role) VALUES (?,?,?,?,?,?)",
            (run_id, str(p["id"]), p["name"], p["email"], p["company"], p.get("role"))).rowcount
            for p in people if all(p.get(k) for k in ("id", "name", "email", "company")))


def escalate(db: Database, run_id: str, subject: str, reason: str, rule_id: str | None = None,
             kind: str = "escalation") -> None:
    with db.tx() as con:
        new = con.execute("INSERT OR IGNORE INTO escalations (run_id, subject, kind, rule_id, reason, created_at)"
                          " VALUES (?,?,?,?,?,?)", (run_id, subject, kind, rule_id, reason, now_iso())).rowcount
    if new:
        log(kind, run_id=run_id, subject=subject, rule=rule_id, reason=reason[:200])


def virtual_now(db: Database, run_id: str) -> str:
    return db.query("SELECT virtual_now FROM sessions WHERE run_id=?", (run_id,))[0][0] or now_iso()


@contextmanager
def lease(db: Database, thread: str, wait_s: float = 120.0):
    """Hold a prospect (or the set-up) for one worker. Expires, so a crash cannot lock it for ever."""
    holder, deadline = f"{threading.get_ident()}-{uuid.uuid4()}", time.monotonic() + wait_s
    while True:
        with db.tx() as con:
            con.execute("DELETE FROM leases WHERE thread=? AND expires_at<?", (thread, time.time()))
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

    def messages(self) -> list[dict]:
        return self._rows("SELECT * FROM messages WHERE run_id=? AND prospect_id=? ORDER BY seq")

    def last_reply(self) -> dict | None:
        replies = [m for m in self.messages() if m["direction"] == "in"]
        return replies[-1] if replies else None

    def commitments(self) -> list[dict]:
        return self._rows("SELECT * FROM commitments WHERE run_id=? AND prospect_id=? AND state='open'"
                          " ORDER BY message_id, n")

    @enforces("R11", "R12")
    def usable_facts(self, max_age_days: float) -> list[dict]:
        """Current facts that are fresh in virtual time and that nobody contradicts."""
        rows = self._rows("SELECT * FROM facts WHERE run_id=? AND prospect_id=? AND replaced_by IS NULL"
                          " AND conflicted=0 ORDER BY id")
        return [f for f in rows if clock.days_between(f["fetched_at"], self.now) <= max_age_days]

    def set_state(self, state: str) -> None:
        with self.db.tx() as con:
            con.execute("UPDATE prospects SET state=? WHERE run_id=? AND id=? AND opted_out=0",
                        (state, self.run_id, self.id))

    def opt_out(self) -> None:
        with self.db.tx() as con:
            con.execute("UPDATE prospects SET opted_out=1, state='opted_out', opted_out_at=? WHERE run_id=? AND id=?"
                        " AND opted_out=0", (self.now, self.run_id, self.id))
            _supersede(con, self.run_id, self.id)
        log("opted_out", run_id=self.run_id, prospect=self.id)

    def add_reply(self, event_id: str, subject: str | None, body: str) -> None:
        """Store a reply. Whatever was drafted before it is out of date."""
        with self.db.tx() as con:
            new = con.execute("INSERT OR IGNORE INTO messages (run_id, id, prospect_id, direction, kind, subject,"
                              " body, virtual_at) VALUES (?,?,?,'in','reply',?,?,?)",
                              (self.run_id, event_id, self.id, subject, body, self.now)).rowcount
            if new:
                _supersede(con, self.run_id, self.id)
                con.execute("UPDATE prospects SET state='in_conversation' WHERE run_id=? AND id=?"
                            " AND state IN ('new', 'contacted')", (self.run_id, self.id))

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
            con.execute("INSERT OR IGNORE INTO messages (run_id, id, prospect_id, direction, kind, subject, body,"
                        " virtual_at) VALUES (?,?,?,'out',?,?,?,?)",
                        (self.run_id, draft["id"], self.id, draft["kind"], subject, body, self.now))
            for n, c in enumerate(commitments):
                con.execute("INSERT OR IGNORE INTO commitments (run_id, prospect_id, message_id, n, text, due)"
                            " VALUES (?,?,?,?,?,?)", (self.run_id, self.id, draft["id"], n, c["text"], c.get("due")))
            con.execute("UPDATE drafts SET state='sent' WHERE id=?", (draft["id"],))
            con.execute("UPDATE prospects SET state='contacted' WHERE run_id=? AND id=? AND state='new'",
                        (self.run_id, self.id))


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
