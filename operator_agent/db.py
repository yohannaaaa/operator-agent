"""The one SQLite database (WAL). Step 1 tables: sessions, inbox, stop flag, outbox.

Rows carry run_id, so one file holds several runs and each run can be exported on its own.
`synchronous=FULL`: a stop or an event we answered survives a crash of the machine."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA_VERSION = 1

SCHEMA = """
-- One row per run. A session is the unit of stopping: every world write re-reads this row.
CREATE TABLE IF NOT EXISTS sessions (
  seq              INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id           TEXT NOT NULL UNIQUE,
  transport_run_id TEXT,                 -- the run id the relay puts on its items, if any
  client_name      TEXT,
  brief            TEXT,
  goal_json        TEXT,
  products_json    TEXT,
  owner_brief_id   TEXT,
  world_url        TEXT NOT NULL,
  token_expires_at TEXT,
  deadline_at      TEXT,
  virtual_now      TEXT,
  superseded       INTEGER NOT NULL DEFAULT 0 CHECK (superseded IN (0, 1)),
  stopped          INTEGER NOT NULL DEFAULT 0 CHECK (stopped IN (0, 1)),   -- the stop flag
  stop_reason      TEXT,
  stopped_at       TEXT,
  created_at       TEXT NOT NULL
);

-- World tokens, apart from everything that is exported. Never export or log this table.
CREATE TABLE IF NOT EXISTS session_secrets (
  run_id         TEXT PRIMARY KEY REFERENCES sessions(run_id),
  operator_token TEXT NOT NULL
);

-- Every call that must be idempotent. The primary key is the dedupe.
-- run_id is '' when no session matched. Event ids are only unique within a run.
CREATE TABLE IF NOT EXISTS inbox (
  source       TEXT NOT NULL CHECK (source IN ('start_session', 'deliver', 'stop')),
  run_id       TEXT NOT NULL,
  dedupe_key   TEXT NOT NULL,            -- run_id, event_id or stop_id
  kind         TEXT,
  virtual_now  TEXT,
  payload_json TEXT,                     -- never set for start_session (it holds the token)
  answer_json  TEXT,                     -- the first answer; NULL only while a stop is draining
  state        TEXT NOT NULL CHECK (state IN ('queued', 'done')),
  received_at  TEXT NOT NULL,
  PRIMARY KEY (source, run_id, dedupe_key)
);
CREATE INDEX IF NOT EXISTS inbox_queued ON inbox (run_id, state);

-- Every write to the world. The key is built by the gateway.
CREATE TABLE IF NOT EXISTS outbox (
  idempotency_key TEXT PRIMARY KEY,
  run_id          TEXT NOT NULL REFERENCES sessions(run_id),
  subject         TEXT NOT NULL,         -- prospect:<id> or pilot:<id>
  action          TEXT NOT NULL,
  occurrence      TEXT NOT NULL,         -- which one, in business terms: 'followup-2', an approval id
  tool            TEXT NOT NULL,
  args_json       TEXT NOT NULL,
  state           TEXT NOT NULL CHECK (state IN ('pending', 'in_flight', 'uncertain', 'sent', 'failed')),
  attempts        INTEGER NOT NULL DEFAULT 0,
  result_json     TEXT,
  error           TEXT,
  created_at      TEXT NOT NULL,
  updated_at      TEXT NOT NULL,
  UNIQUE (run_id, subject, action, occurrence)
);
CREATE INDEX IF NOT EXISTS outbox_open ON outbox (run_id, state);
"""


class Database:
    def __init__(self, path: Path | str):
        self.path = str(path)
        con = self._connect()
        try:
            con.execute("PRAGMA journal_mode=WAL")
            found = con.execute("PRAGMA user_version").fetchone()[0]
            if found not in (0, SCHEMA_VERSION):
                raise RuntimeError(f"database schema is version {found}, the code needs {SCHEMA_VERSION}")
            con.executescript(SCHEMA)
            con.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        finally:
            con.close()

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA synchronous=FULL")
        con.execute("PRAGMA foreign_keys=ON")
        return con

    @contextmanager
    def tx(self):
        """One write transaction. IMMEDIATE takes the write lock first, so check-then-write is atomic."""
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            try:
                yield con
            except BaseException:
                con.execute("ROLLBACK")
                raise
            con.execute("COMMIT")
        finally:
            con.close()

    def query(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        con = self._connect()
        try:
            return con.execute(sql, params).fetchall()
        finally:
            con.close()
