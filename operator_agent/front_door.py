"""Operator contract v1: describe, start_session, deliver, status, stop.

The front door only records and answers. It calls no model and no world tool. `deliver` lets the
router do the work and waits a while for it; every other answer is immediate. A repeat reads the
first answer back from the inbox table.

`deliver` and `stop` carry no run id in the contract, so they apply to the newest session, or to the
one the relay item names (`transport_run_id`)."""

from __future__ import annotations

import json
import sqlite3
import time

from . import NAME, VERSION
from .db import Database
from .log import log, now_iso

EVENT_KINDS = {"tick", "mail.received", "approval.decided", "owner.changed", "call.updated", "delivery.updated"}
UNKNOWN_KIND = "unknown event kind"
STOP_DRAIN_S = 10.0  # the contract allows 15 s for stop

_ID = {"type": "string", "minLength": 1}
TOOLS = {
    "describe": {"type": "object"},
    # Only the key is required here: a start we cannot act on is answered `accepted: false`.
    "start_session": {"type": "object", "required": ["run_id"], "properties": {"run_id": _ID}},
    "deliver": {
        "type": "object", "required": ["event_id", "kind"],
        "properties": {"event_id": _ID, "kind": _ID, "payload": {"type": "object"}}},
    "status": {"type": "object"},
    # Lenient on purpose: a stop with a missing reason must still stop.
    "stop": {"type": "object", "required": ["stop_id"], "properties": {"stop_id": _ID}},
}


def _world_problem(world) -> str | None:
    """Why this world cannot be used, or None. Names the field, never its value."""
    if not isinstance(world, dict):
        return "world is missing"
    for name in ("mcp_url", "operator_token"):
        if not isinstance(world.get(name), str) or not world[name]:
            return f"world.{name} is missing"
    return None


def _text(value) -> str | None:
    return value if value is None or isinstance(value, str) else json.dumps(value)


class FrontDoor:
    def __init__(self, db: Database, stop_drain_s: float = STOP_DRAIN_S, router=None):
        self.db, self.stop_drain_s, self.router = db, stop_drain_s, router

    # ---- reads -------------------------------------------------------------------------------
    def describe(self, args: dict | None = None, transport_run_id: str | None = None) -> dict:
        # The optional fields are left out: the contract PDF does not give their shapes.
        return {"contract": "operator", "contract_version": "1", "name": NAME, "version": VERSION}

    def status(self, args: dict | None = None, transport_run_id: str | None = None) -> dict:
        rows = self.db.query("SELECT * FROM sessions ORDER BY seq DESC LIMIT 1")
        if not rows:
            return {"state": "idle"}
        if rows[0]["stopped"]:
            return {"state": "stopped"}
        run_id = rows[0]["run_id"]
        busy = self.db.query(
            # An event we gave up on is on the owner's list; nothing is working on it.
            "SELECT EXISTS (SELECT 1 FROM inbox i WHERE run_id=? AND state='queued' AND NOT EXISTS ("
            "SELECT 1 FROM event_failures f WHERE f.run_id=i.run_id AND f.event_id=i.dedupe_key AND f.attempts>=3))"
            " OR EXISTS (SELECT 1 FROM outbox WHERE run_id=? AND state='in_flight')", (run_id, run_id))[0][0]
        return {"state": "working" if busy else "idle"}

    # ---- writes ------------------------------------------------------------------------------
    def start_session(self, args: dict, transport_run_id: str | None = None) -> dict:
        run_id, world = args["run_id"], args.get("world")
        with self.db.tx() as con:
            first = _first_answer(con, "start_session", run_id, run_id)
            if first:
                return first
            problem = _world_problem(world)
            if problem:
                # No session is opened, and one that is already open keeps running.
                answer = {"accepted": False, "message": problem}
                _record(con, "start_session", run_id, run_id, answer, state="done")
                log("session_refused", run_id=run_id, reason=problem)
                return answer
            # One open run at a time (contract). The older session can no longer write.
            con.execute("UPDATE sessions SET superseded=1 WHERE superseded=0")
            con.execute(
                "INSERT INTO sessions (run_id, transport_run_id, client_name, brief, goal_json, products_json,"
                " owner_brief_id, world_url, token_expires_at, deadline_at, virtual_now, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (run_id, transport_run_id, _text(args.get("client_name")), _text(args.get("brief")),
                 json.dumps(args.get("goal")), json.dumps(args.get("products")), _text(args.get("owner_brief_id")),
                 world["mcp_url"], _text(world.get("expires_at")), _text(args.get("deadline_at")),
                 _text(args.get("virtual_now")), now_iso()))
            con.execute("INSERT INTO session_secrets VALUES (?,?)", (run_id, world["operator_token"]))
            answer = {"accepted": True}
            _record(con, "start_session", run_id, run_id, answer, state="done",
                    virtual_now=args.get("virtual_now"))
        log("session_started", run_id=run_id)
        if self.router:
            self.router.wake()
        return answer

    def deliver(self, args: dict, transport_run_id: str | None = None, waited_s: float = 0.0, left_s: float | None = None) -> dict:
        event_id, kind = args["event_id"], args["kind"]
        with self.db.tx() as con:
            session = _session(con, transport_run_id)
            run_id = session["run_id"] if session else ""
            first = _first_answer(con, "deliver", run_id, event_id)
            if first:
                return first
            status, state = "ignored", "done"
            if session is None:
                summary = "no open session"
            elif session["stopped"]:
                summary = "stopped by the owner; nothing was done"
            elif session["superseded"]:
                summary = "a newer session replaced this one"
            elif kind not in EVENT_KINDS:
                summary = UNKNOWN_KIND
            else:
                status, state, summary = "accepted", "queued", "stored and queued"
            answer = {"event_id": event_id, "status": status, "summary": summary}
            if state == "queued" and self.router:
                answer = None  # known once the work is done, or when waiting for it takes too long
            _record(con, "deliver", run_id, event_id, answer, state=state, kind=kind,
                    virtual_now=args.get("virtual_now"), payload=args.get("payload"))
        log("event_received", run_id=run_id, event_id=event_id, kind=kind, status=status)
        if self.router and status == "ignored" and summary == UNKNOWN_KIND:
            self.router.look_around(run_id)
        if answer is None:
            self.router.try_parked(run_id)
            done = self.router.wait(run_id, event_id, waited_s, left_s)
            waits = done and self._waits_for_owner(run_id, event_id)
            answer = {"event_id": event_id, "status": "deferred" if waits else "handled" if done else "accepted",
                      "summary": (f"{done}: {waits}"[:1500] if waits else done) or "stored and queued"}
            with self.db.tx() as con:
                # A repeat that came in meanwhile waits here too; the first stored answer wins.
                con.execute("UPDATE inbox SET answer_json=? WHERE source='deliver' AND run_id=? AND dedupe_key=?"
                            " AND answer_json IS NULL", (json.dumps(answer), run_id, event_id))
                answer = _first_answer(con, "deliver", run_id, event_id)
        return answer

    def _waits_for_owner(self, run_id: str, event_id: str) -> str | None:
        """Why the answer to this mail waits for the owner's yes, when it does. Such an event is not handled yet."""
        rows = self.db.query("SELECT verdict_json FROM drafts WHERE run_id=? AND reply_to=? AND kind='reply' AND state='waiting' ORDER BY rowid DESC LIMIT 1", (run_id, event_id))
        if not rows:
            return None
        return "; ".join(f["reason"] for f in json.loads(rows[0][0] or "{}").get("findings", []) if f["tier"] == "wait") or "it waits for the owner's yes"

    def webhook(self, item: dict) -> dict:
        """A world event that the relay brings outside the contract's `deliver`, such as an owner's decision.
        Taken into the same queue. It may come again, twice or late, always with the same webhook_id. Its timestamp is the
        time of the real world, not of the market, so it does not move our clock."""
        body = item.get("body") or {}
        kind, event_id = _text(item.get("type") or body.get("type")) or "", f"webhook:{item.get('webhook_id')}"
        with self.db.tx() as con:
            session = _session(con, item.get("run_id"))
            wanted = session and not session["stopped"] and not session["superseded"] and kind in EVENT_KINDS
            run_id = session["run_id"] if session else ""
            _record(con, "deliver", run_id, event_id, {}, state="queued" if wanted else "done", kind=kind,
                    payload=body.get("data"))
        log("webhook_received", run_id=run_id, event_id=event_id, kind=kind, queued=bool(wanted))
        if wanted and self.router:
            self.router.wake()
        return {}

    def stop(self, args: dict, transport_run_id: str | None = None) -> dict:
        stop_id = args["stop_id"]
        with self.db.tx() as con:
            # An unknown run id must not make a stop miss: fall back to the newest session.
            session = _session(con, transport_run_id) or _session(con, None)
            run_id = session["run_id"] if session else ""
            first = _first_answer(con, "stop", run_id, stop_id)
            if first:
                return first
            con.execute("UPDATE sessions SET stopped=1, stop_reason=?, stopped_at=? WHERE run_id=? AND stopped=0",
                        (_text(args.get("reason")), now_iso(), run_id))
            _record(con, "stop", run_id, stop_id, None, state="done", virtual_now=args.get("virtual_now"))
        # The flag is committed: no new world write can begin. Wait for any that began before it.
        deadline = time.monotonic() + self.stop_drain_s
        while self._count(run_id, "in_flight") and time.monotonic() < deadline:
            time.sleep(0.05)
        with self.db.tx() as con:
            open_actions = con.execute("SELECT COUNT(*) FROM outbox WHERE run_id=?"
                                       " AND state IN ('pending', 'in_flight', 'uncertain')", (run_id,)).fetchone()[0]
            # A concurrent repeat may have answered first; the first stored answer wins.
            con.execute("UPDATE inbox SET answer_json=? WHERE source='stop' AND run_id=? AND dedupe_key=?"
                        " AND answer_json IS NULL",
                        (json.dumps({"stopped": True, "open_actions": open_actions}), run_id, stop_id))
            answer = _first_answer(con, "stop", run_id, stop_id)
        log("stopped", run_id=run_id, stop_id=stop_id, **answer)
        return answer

    def _count(self, run_id: str, state: str) -> int:
        return self.db.query("SELECT COUNT(*) FROM outbox WHERE run_id=? AND state=?", (run_id, state))[0][0]


def _session(con: sqlite3.Connection, transport_run_id: str | None) -> sqlite3.Row | None:
    if transport_run_id:
        return con.execute("SELECT * FROM sessions WHERE transport_run_id=? OR run_id=? ORDER BY seq DESC LIMIT 1",
                           (transport_run_id, transport_run_id)).fetchone()
    return con.execute("SELECT * FROM sessions ORDER BY seq DESC LIMIT 1").fetchone()


def _first_answer(con: sqlite3.Connection, source: str, run_id: str, key: str) -> dict | None:
    row = con.execute("SELECT answer_json FROM inbox WHERE source=? AND run_id=? AND dedupe_key=?",
                      (source, run_id, key)).fetchone()
    return json.loads(row["answer_json"]) if row and row["answer_json"] else None


def _record(con: sqlite3.Connection, source: str, run_id: str, key: str, answer: dict | None, *, state: str,
            kind: str | None = None, virtual_now=None, payload: dict | None = None) -> None:
    con.execute("INSERT INTO inbox (source, run_id, dedupe_key, kind, virtual_now, payload_json, answer_json,"
                " state, received_at) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                (source, run_id, key, kind, _text(virtual_now), None if payload is None else json.dumps(payload),
                 None if answer is None else json.dumps(answer), state, now_iso()))
