"""The only code that writes to the world.

Step 1 holds the parts every later wrapper goes through: the stop check, the outbox and the
idempotency key. Typed wrappers per tool, backoff and read-back come in step 2.

Stop guarantee. `send` checks the stop flag and marks the row in_flight in one transaction, and
`stop` sets the flag in another. SQLite orders them, so after the flag is committed no new write can
begin (impossible by construction). A write that began before the flag may still be on the wire: stop
waits for it (front_door.STOP_DRAIN_S), which lowers that risk but cannot recall a sent request."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Callable

from .db import Database
from .log import log, now_iso
from .mcp_client import McpError
from .rules import enforces


# (world url, token, tool, args, idempotency key) -> result
Transport = Callable[[str, str, str, dict, str], dict]


class WriteRefused(Exception):
    """The gateway refused before anything left the process."""


class WriteFailed(Exception):
    """The world refused the write, or its outcome is unknown (`uncertain`)."""

    def __init__(self, msg: str, uncertain: bool):
        super().__init__(msg)
        self.uncertain = uncertain


def mcp_transport(url: str, token: str, tool: str, args: dict, key: str) -> dict:
    # Where the key goes in each tool's arguments is read from tools/list in step 2. Until then
    # refuse, rather than guess a field name or send a write without its key.
    raise McpError(f"{tool}: the real world transport is not built yet (step 2)")


def idempotency_key(run_id: str, subject: str, action: str, occurrence: str) -> str:
    return hashlib.sha256(json.dumps([run_id, subject, action, occurrence]).encode()).hexdigest()


@enforces("R10")
def refusal(session: sqlite3.Row | None) -> str | None:
    """Why this session may not write to the world, or None."""
    if session is None:
        return "no such session"
    if session["stopped"]:
        return "the kill switch is engaged"
    if session["superseded"]:
        return "a newer session replaced this one"
    return None


class WorldGateway:
    def __init__(self, db: Database, transport: Transport = mcp_transport):
        self.db, self._transport = db, transport

    def enqueue(self, run_id: str, subject: str, action: str, occurrence: str, tool: str, args: dict) -> str:
        """Record the intended write and return its key. The same business action is one row: a
        second enqueue changes nothing, and the first arguments stand. This is local, so it is
        allowed while stopped; the row waits as an open action."""
        key, now = idempotency_key(run_id, subject, action, occurrence), now_iso()
        with self.db.tx() as con:
            con.execute(
                "INSERT INTO outbox (idempotency_key, run_id, subject, action, occurrence, tool, args_json,"
                " state, created_at, updated_at) VALUES (?,?,?,?,?,?,?,'pending',?,?)"
                " ON CONFLICT DO NOTHING",
                (key, run_id, subject, action, occurrence, tool, json.dumps(args), now, now))
        return key

    def send(self, key: str) -> dict:
        """Make the write once. A row already sent returns its first result."""
        with self.db.tx() as con:
            row = con.execute("SELECT * FROM outbox WHERE idempotency_key=?", (key,)).fetchone()
            if row is None:
                raise WriteRefused("no such outbox row")
            if row["state"] == "sent":
                return json.loads(row["result_json"])
            session = con.execute("SELECT * FROM sessions WHERE run_id=?", (row["run_id"],)).fetchone()
            why = refusal(session)
            if why is None and row["state"] in ("in_flight", "failed"):
                why = f"the row is {row['state']}"
            if why is None:
                secret = con.execute("SELECT operator_token FROM session_secrets WHERE run_id=?",
                                     (row["run_id"],)).fetchone()
                con.execute("UPDATE outbox SET state='in_flight', attempts=attempts+1, updated_at=?"
                            " WHERE idempotency_key=?", (now_iso(), key))
        if why:
            log("world_write_refused", run_id=row["run_id"], action=row["action"], reason=why)
            raise WriteRefused(why)
        try:
            result = self._transport(session["world_url"], secret["operator_token"], row["tool"],
                                     json.loads(row["args_json"]), key)
        except McpError as e:
            state = "uncertain" if e.outcome_unknown else "failed"
            self._finish(key, state, error=str(e)[:300])
            log("world_write_failed", run_id=row["run_id"], action=row["action"], state=state, status=e.status)
            raise WriteFailed(str(e), uncertain=e.outcome_unknown) from e
        except BaseException as e:
            self._finish(key, "uncertain", error=type(e).__name__)
            raise
        self._finish(key, "sent", result=result)
        log("world_write_sent", run_id=row["run_id"], action=row["action"], key=key[:12])
        return result

    def _finish(self, key: str, state: str, result: dict | None = None, error: str | None = None) -> None:
        with self.db.tx() as con:
            con.execute("UPDATE outbox SET state=?, result_json=?, error=?, updated_at=? WHERE idempotency_key=?",
                        (state, None if result is None else json.dumps(result), error, now_iso(), key))

    def recover(self) -> int:
        """At start-up: a row left in_flight belonged to a process that died, so its outcome is unknown."""
        with self.db.tx() as con:
            return con.execute("UPDATE outbox SET state='uncertain', updated_at=? WHERE state='in_flight'",
                               (now_iso(),)).rowcount
