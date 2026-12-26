"""The one SQLite database (WAL).

Rows carry run_id, so one file holds several runs and each run can be exported on its own.
`synchronous=FULL`: a stop or an event we answered survives a crash of the machine."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA_VERSION = 13  # 6 to 13 only add tables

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
  answer_json  TEXT,                     -- the first answer; NULL while a stop drains or an event is worked on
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

-- What the world answered to the first message in a payload format (send_check.py). 'bad' holds all sending in it.
CREATE TABLE IF NOT EXISTS send_checks (
  run_id  TEXT NOT NULL REFERENCES sessions(run_id),
  format  TEXT NOT NULL,
  verdict TEXT NOT NULL CHECK (verdict IN ('good', 'bad')),
  problem TEXT,
  answer  TEXT NOT NULL,
  at      TEXT NOT NULL,
  PRIMARY KEY (run_id, format)
);

-- The registries as this run sees them. The newest version of an entry counts; none is overwritten.
CREATE TABLE IF NOT EXISTS registry_versions (
  run_id     TEXT NOT NULL REFERENCES sessions(run_id),
  kind       TEXT NOT NULL,
  entry_id   TEXT NOT NULL,
  version    INTEGER NOT NULL,
  body_json  TEXT NOT NULL,
  source     TEXT NOT NULL,              -- repo, brief, owner.changed, owner:<id>, approval:<id>, person:<id>
  created_at TEXT NOT NULL,
  PRIMARY KEY (run_id, kind, entry_id, version)
);

-- The world's own tools/list, as read when the session opened.
CREATE TABLE IF NOT EXISTS world_tools (
  run_id      TEXT NOT NULL REFERENCES sessions(run_id),
  name        TEXT NOT NULL,
  description TEXT,
  schema_json TEXT NOT NULL,
  PRIMARY KEY (run_id, name)
);

-- The pipeline: one home for a prospect's state and opt-out.
CREATE TABLE IF NOT EXISTS prospects (
  run_id       TEXT NOT NULL REFERENCES sessions(run_id),
  id           TEXT NOT NULL,
  name         TEXT NOT NULL,
  company      TEXT NOT NULL,
  role         TEXT,
  lead_id      TEXT,                     -- the CRM's record for the company
  state        TEXT NOT NULL DEFAULT 'new' CHECK (state IN
    ('new', 'contacted', 'in_conversation', 'call_booked', 'declined', 'opted_out', 'handed_to_owner', 'pilot_ordered')),
  opted_out    INTEGER NOT NULL DEFAULT 0 CHECK (opted_out IN (0, 1)),
  opted_out_at TEXT,
  referred_by  TEXT,                     -- the prospect at this company who sent us here
  PRIMARY KEY (run_id, id)
);

-- Where a person can be reached. One person has one row here per channel, and one address is one person.
CREATE TABLE IF NOT EXISTS contacts (
  run_id      TEXT NOT NULL,
  prospect_id TEXT NOT NULL,
  channel     TEXT NOT NULL,
  address     TEXT NOT NULL,
  PRIMARY KEY (run_id, prospect_id, channel),
  FOREIGN KEY (run_id, prospect_id) REFERENCES prospects(run_id, id)
);
CREATE UNIQUE INDEX IF NOT EXISTS contact_address ON contacts (run_id, channel, lower(address));

-- The owner, as the world marks them, and their own approval channel. No row: nobody counts as the owner.
CREATE TABLE IF NOT EXISTS owner_person (
  run_id           TEXT PRIMARY KEY REFERENCES sessions(run_id),
  person           TEXT NOT NULL,
  approval_channel TEXT
);

-- Our own channels in the world: the one we send from per channel, and the one for approvals.
CREATE TABLE IF NOT EXISTS our_channels (
  run_id  TEXT NOT NULL REFERENCES sessions(run_id),
  use     TEXT NOT NULL CHECK (use IN ('send', 'approvals')),
  channel TEXT NOT NULL,
  id      TEXT NOT NULL,
  PRIMARY KEY (run_id, use, channel)
);

-- What the CRM says about a prospect's company: industry, region and so on.
CREATE TABLE IF NOT EXISTS attributes (
  run_id      TEXT NOT NULL,
  prospect_id TEXT NOT NULL,
  field       TEXT NOT NULL,
  value       TEXT NOT NULL,
  PRIMARY KEY (run_id, prospect_id, field),
  FOREIGN KEY (run_id, prospect_id) REFERENCES prospects(run_id, id)
);

CREATE TABLE IF NOT EXISTS messages (
  run_id      TEXT NOT NULL,
  id          TEXT NOT NULL,             -- event id for a reply, draft id for one of ours
  prospect_id TEXT NOT NULL,
  direction   TEXT NOT NULL CHECK (direction IN ('in', 'out')),
  kind        TEXT NOT NULL,             -- reply, first or follow_up
  channel     TEXT NOT NULL DEFAULT 'email',
  subject     TEXT,
  body        TEXT NOT NULL,
  virtual_at  TEXT NOT NULL,
  seq         INTEGER PRIMARY KEY AUTOINCREMENT,
  reader_json TEXT,                      -- typed fields from the reply reader; NULL: not read yet
  UNIQUE (run_id, id),
  FOREIGN KEY (run_id, prospect_id) REFERENCES prospects(run_id, id)
);

-- What came of a message somebody wrote to us. Without a row, an open task or a waiting approval, the
-- message is unanswered, and the next tick takes it up again (pipeline.unanswered).
CREATE TABLE IF NOT EXISTS outcomes (
  run_id      TEXT NOT NULL,
  message_id  TEXT NOT NULL,
  prospect_id TEXT NOT NULL,
  outcome     TEXT NOT NULL CHECK (outcome IN ('replied', 'handed_over', 'no_reply_needed', 'superseded')),
  reason      TEXT,
  at          TEXT NOT NULL,
  PRIMARY KEY (run_id, message_id)
);

-- Orders we placed. The order id is built from the prospect and the product, so one pilot is one order.
CREATE TABLE IF NOT EXISTS orders (
  run_id      TEXT NOT NULL,
  order_id    TEXT NOT NULL,
  prospect_id TEXT NOT NULL,
  product     TEXT NOT NULL,
  price_key   TEXT NOT NULL,
  price_cents INTEGER NOT NULL,          -- as in force at the first attempt; it is what the world was sent
  placed      INTEGER NOT NULL DEFAULT 0,
  status      TEXT,                      -- the delivery channel's last answer, as it gave it
  placed_at   TEXT NOT NULL,
  PRIMARY KEY (run_id, order_id)
);

-- Each change in the state of an order, and whether the customer has heard of it.
CREATE TABLE IF NOT EXISTS order_updates (
  run_id   TEXT NOT NULL,
  order_id TEXT NOT NULL,
  n        INTEGER NOT NULL,
  state    TEXT NOT NULL,                -- the world's own word for it
  told     INTEGER NOT NULL DEFAULT 0,   -- 1: the customer has it; 2: not told, because it is old by now or not for them
  at       TEXT NOT NULL,
  PRIMARY KEY (run_id, order_id, n)
);

-- What we do differently since a forecast was wrong, with the forecast and the outcome that caused it (lead.py).
CREATE TABLE IF NOT EXISTS adaptations (
  run_id     TEXT NOT NULL REFERENCES sessions(run_id),
  trigger    TEXT NOT NULL,              -- with kind: the forecast that caused it
  kind       TEXT NOT NULL,
  what       TEXT NOT NULL,              -- channel_order or extra_days
  before     TEXT NOT NULL,
  after      TEXT NOT NULL,
  because    TEXT NOT NULL,              -- expected and real figures, in words
  counts     TEXT NOT NULL,              -- replies by channel and kind of message at that time
  virtual_at TEXT NOT NULL,
  seq        INTEGER PRIMARY KEY AUTOINCREMENT,
  UNIQUE (run_id, trigger, kind, what)
);

CREATE TABLE IF NOT EXISTS calls (
  run_id      TEXT NOT NULL,
  prospect_id TEXT NOT NULL,
  slot        TEXT NOT NULL,
  booked_at   TEXT NOT NULL,
  PRIMARY KEY (run_id, prospect_id)
);

CREATE TABLE IF NOT EXISTS facts (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id      TEXT NOT NULL,
  prospect_id TEXT NOT NULL,
  key         TEXT NOT NULL,
  value       TEXT NOT NULL,
  source      TEXT NOT NULL,             -- who said it, or where it was read
  source_ref  TEXT,                      -- message id
  fetched_at  TEXT NOT NULL,             -- virtual time
  replaced_by INTEGER REFERENCES facts(id),
  conflicted  INTEGER NOT NULL DEFAULT 0,
  FOREIGN KEY (run_id, prospect_id) REFERENCES prospects(run_id, id)
);

CREATE TABLE IF NOT EXISTS commitments (
  run_id      TEXT NOT NULL,
  prospect_id TEXT NOT NULL,
  message_id  TEXT NOT NULL,             -- the message that made the promise
  n           INTEGER NOT NULL,
  text        TEXT NOT NULL,
  due         TEXT,
  state       TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'kept', 'dropped')),
  PRIMARY KEY (run_id, message_id, n)
);

CREATE TABLE IF NOT EXISTS drafts (
  id            TEXT PRIMARY KEY,        -- <run>:<prospect>:<occurrence>:<try>
  run_id        TEXT NOT NULL,
  prospect_id   TEXT NOT NULL,
  occurrence    TEXT NOT NULL,           -- first, follow_up-1, reply-<event id>
  kind          TEXT NOT NULL,
  agent         TEXT NOT NULL,
  channel       TEXT NOT NULL DEFAULT 'email',
  reply_to      TEXT,                    -- the newest reply when it was written
  output_json   TEXT NOT NULL,           -- what the model proposed, with placeholders
  fact_ids_json TEXT NOT NULL,           -- facts that were in its context
  state         TEXT NOT NULL DEFAULT 'drafted' CHECK (state IN
    ('drafted', 'waiting', 'sent', 'blocked', 'rejected', 'superseded', 'handed_to_owner')),
  verdict_json  TEXT,
  created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS approvals (
  id          TEXT PRIMARY KEY,          -- <draft id>:<n>
  run_id      TEXT NOT NULL,
  draft_id    TEXT NOT NULL REFERENCES drafts(id),
  world_id    TEXT,                      -- the id the world gave it
  rules_json  TEXT NOT NULL,             -- the rules this approval covers
  fingerprint TEXT NOT NULL,             -- the exact text and registry versions it covers
  state       TEXT NOT NULL DEFAULT 'requested' CHECK (state IN ('requested', 'approved', 'rejected')),
  note        TEXT
);

-- What the owner has to look at (escalation) or only hear about (notice).
CREATE TABLE IF NOT EXISTS escalations (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id     TEXT NOT NULL,
  subject    TEXT NOT NULL,
  kind       TEXT NOT NULL DEFAULT 'escalation' CHECK (kind IN ('escalation', 'notice')),
  rule_id    TEXT,
  reason     TEXT NOT NULL,
  told       INTEGER NOT NULL DEFAULT 0,  -- 1: passed on through the world; 2: settled before it was
  created_at TEXT NOT NULL,
  UNIQUE (run_id, subject, reason)
);

-- What the owner's people wrote in the team chat.
CREATE TABLE IF NOT EXISTS team_messages (
  run_id TEXT NOT NULL REFERENCES sessions(run_id),
  id     TEXT NOT NULL,
  person TEXT NOT NULL,
  body   TEXT NOT NULL,
  done   INTEGER NOT NULL DEFAULT 0,     -- 1: read, and its rules added
  PRIMARY KEY (run_id, id)
);

-- What each of them was asked, one short question at a time (team.py). The answer has the same id.
CREATE TABLE IF NOT EXISTS team_questions (
  run_id   TEXT NOT NULL REFERENCES sessions(run_id),
  id       TEXT NOT NULL,
  person   TEXT NOT NULL,
  n        INTEGER NOT NULL,
  topic    TEXT NOT NULL,
  question TEXT NOT NULL,
  built_by TEXT NOT NULL,                -- world (its own suggestion), discovery (the agent) or entry (registry/discovery)
  PRIMARY KEY (run_id, id)
);

-- What colleagues said when a rule wanted them asked before we commit to something, such as a start date.
CREATE TABLE IF NOT EXISTS consults (
  run_id      TEXT NOT NULL REFERENCES sessions(run_id),
  prospect_id TEXT NOT NULL,
  topic       TEXT NOT NULL,             -- start:<product>:<their words>
  person      TEXT NOT NULL,
  question    TEXT NOT NULL,
  answer      TEXT NOT NULL,
  verdict     TEXT NOT NULL CHECK (verdict IN ('yes', 'no', 'unclear')),
  at          TEXT NOT NULL,
  PRIMARY KEY (run_id, prospect_id, topic, person)
);

-- What the world's own figures say about a channel of ours, read before the channel is used.
CREATE TABLE IF NOT EXISTS channel_metrics (
  run_id      TEXT NOT NULL REFERENCES sessions(run_id),
  channel     TEXT NOT NULL,
  roi_pct     REAL,
  cac_cents   REAL,
  spend_cents REAL,
  at          TEXT NOT NULL,
  PRIMARY KEY (run_id, channel)
);

-- What the owner changed or refused, kept as an example for the next message of that kind (learning.py).
CREATE TABLE IF NOT EXISTS examples (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id     TEXT NOT NULL REFERENCES sessions(run_id),
  about      TEXT NOT NULL,              -- a template id, or 'reply'
  kind       TEXT NOT NULL CHECK (kind IN ('edit', 'rejection')),
  ours       TEXT NOT NULL,              -- without the names of the person and the company
  theirs     TEXT NOT NULL,              -- the owner's text, or their words beside the no
  source     TEXT NOT NULL,              -- approval:<id>
  at         TEXT NOT NULL,
  UNIQUE (run_id, source)
);

-- The lead agent's plan for a tick, the work it handed out, and what it expected (lead.py).
CREATE TABLE IF NOT EXISTS plans (
  run_id     TEXT NOT NULL REFERENCES sessions(run_id),
  trigger    TEXT NOT NULL,
  made_by    TEXT NOT NULL CHECK (made_by IN ('lead', 'default')),
  goal_state TEXT NOT NULL,              -- the figures it was made from
  at_risk    INTEGER NOT NULL,
  reason     TEXT NOT NULL,
  virtual_at TEXT NOT NULL,
  PRIMARY KEY (run_id, trigger)
);
CREATE TABLE IF NOT EXISTS assignments (
  run_id      TEXT NOT NULL REFERENCES sessions(run_id),
  trigger     TEXT NOT NULL,
  task        TEXT NOT NULL,             -- first:<prospect> or follow_up-<n>:<prospect>
  prospect_id TEXT NOT NULL,
  specialist  TEXT NOT NULL,
  decision    TEXT NOT NULL CHECK (decision IN ('now', 'hold')),
  rank        INTEGER NOT NULL,
  reason      TEXT NOT NULL,
  PRIMARY KEY (run_id, trigger, task)
);
CREATE TABLE IF NOT EXISTS forecasts (
  run_id           TEXT NOT NULL REFERENCES sessions(run_id),
  trigger          TEXT NOT NULL,
  kind             TEXT NOT NULL,        -- first or follow_up
  people_json      TEXT NOT NULL,
  expected_replies REAL NOT NULL,
  expected_calls   REAL NOT NULL,
  made_by          TEXT NOT NULL,
  made_at          TEXT NOT NULL,        -- virtual time
  due_at           TEXT NOT NULL,
  replies          INTEGER,              -- what happened; NULL: not scored yet
  calls            INTEGER,
  scored_at        TEXT,
  change           TEXT,                 -- what is done differently after a wrong forecast
  PRIMARY KEY (run_id, trigger, kind)
);

-- The parts of opening a session that are finished.
CREATE TABLE IF NOT EXISTS setup (
  run_id  TEXT NOT NULL REFERENCES sessions(run_id),
  part    TEXT NOT NULL,
  done_at TEXT NOT NULL,
  PRIMARY KEY (run_id, part)
);

-- Every model call that was tried, also those that gave nothing: what a run costs of the day's free calls.
CREATE TABLE IF NOT EXISTS model_calls (
  id      INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id  TEXT NOT NULL,
  agent   TEXT NOT NULL,
  trigger TEXT NOT NULL,
  route   TEXT NOT NULL,
  result  TEXT NOT NULL,                 -- answered, not usable, refused, too slow, failed
  at      TEXT NOT NULL
);

-- What was forgotten on request (memory.py): that it was, never what it said.
-- What a rule of the owner keeps waiting for their written yes, after they said that they give none in general.
CREATE TABLE IF NOT EXISTS holds (
  approval_id TEXT PRIMARY KEY,          -- the one request that was made; it is looked at again, never made again
  run_id      TEXT NOT NULL,
  prospect_id TEXT NOT NULL,
  occurrence  TEXT NOT NULL,
  channel     TEXT NOT NULL,
  reply_to    TEXT,                      -- the newest mail of theirs that asks for it
  output_json TEXT NOT NULL,             -- the message and its actions, as they go out after a yes
  terms_json  TEXT NOT NULL,             -- what the yes is about: orders, amounts, discount
  state       TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'approved', 'done', 'dropped')),
  at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS forgotten (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id       TEXT NOT NULL,
  scope        TEXT NOT NULL CHECK (scope IN ('person', 'fact', 'business')),
  ref          TEXT NOT NULL,            -- a person's id, <person>/<fact key>, or <kind>/<entry id>
  address_hash TEXT,                     -- so that an address of theirs is recognised, without keeping it
  source       TEXT NOT NULL,            -- who asked: prospect:<id>, or the owner
  virtual_at   TEXT NOT NULL,
  at           TEXT NOT NULL,
  upto         INTEGER NOT NULL          -- the newest message at that time: what older ones said does not come back
);

-- Every message seen in a channel's inbox, and the event as which it was worked on (inboxes.py).
CREATE TABLE IF NOT EXISTS inbox_seen (
  run_id     TEXT NOT NULL REFERENCES sessions(run_id),
  item       TEXT NOT NULL,              -- inbox:<channel id>:<its own id>
  channel_id TEXT NOT NULL,
  person     TEXT NOT NULL,
  words      TEXT NOT NULL,              -- a hash of the text
  ids_json   TEXT NOT NULL,
  at_ms      INTEGER,                    -- by the inbox's own clock
  virtual_at TEXT NOT NULL,
  event_id   TEXT NOT NULL,              -- the delivered event it is, or its own name when it came only here
  also       TEXT,                       -- a later event that brought the same message
  PRIMARY KEY (run_id, item)
);
-- When we last looked into an inbox.
CREATE TABLE IF NOT EXISTS inbox_looks (
  run_id     TEXT NOT NULL REFERENCES sessions(run_id),
  channel_id TEXT NOT NULL,
  at         TEXT NOT NULL,
  PRIMARY KEY (run_id, channel_id)
);

CREATE TABLE IF NOT EXISTS event_failures (
  run_id   TEXT NOT NULL,
  event_id TEXT NOT NULL,
  attempts INTEGER NOT NULL,
  error    TEXT,
  PRIMARY KEY (run_id, event_id)
);

-- Only one worker acts on a prospect at a time.
CREATE TABLE IF NOT EXISTS leases (
  thread     TEXT PRIMARY KEY,
  holder     TEXT NOT NULL,
  expires_at REAL NOT NULL
);

-- One row per step.
CREATE TABLE IF NOT EXISTS traces (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id       TEXT NOT NULL,
  at           TEXT NOT NULL,
  virtual_now  TEXT,
  trigger      TEXT NOT NULL,
  thread       TEXT,
  agent        TEXT NOT NULL,
  action       TEXT NOT NULL,
  reason       TEXT,
  context_json TEXT,                     -- section sizes and cuts, never the text of another prospect
  model        TEXT,
  tokens_in    INTEGER,
  tokens_out   INTEGER,
  cost_usd     REAL NOT NULL DEFAULT 0,
  seconds      REAL
);
"""


# Version 1 has none of these tables, so it only needs SCHEMA. Version 2 kept one email per prospect.
FROM_VERSION_2 = """
BEGIN IMMEDIATE;
CREATE TABLE contacts (run_id TEXT NOT NULL, prospect_id TEXT NOT NULL, channel TEXT NOT NULL, address TEXT NOT NULL,
  PRIMARY KEY (run_id, prospect_id, channel), FOREIGN KEY (run_id, prospect_id) REFERENCES prospects(run_id, id));
INSERT OR IGNORE INTO contacts SELECT run_id, id, 'email', email FROM prospects;
ALTER TABLE prospects DROP COLUMN email;
ALTER TABLE messages ADD COLUMN channel TEXT NOT NULL DEFAULT 'email';
ALTER TABLE drafts ADD COLUMN channel TEXT NOT NULL DEFAULT 'email';
PRAGMA user_version=3;
COMMIT;
"""


class Database:
    def __init__(self, path: Path | str):
        self.path = str(path)
        con = self._connect()
        try:
            con.execute("PRAGMA journal_mode=WAL")
            found = con.execute("PRAGMA user_version").fetchone()[0]
            if found > SCHEMA_VERSION:
                raise RuntimeError(f"database schema is version {found}, the code needs {SCHEMA_VERSION}")
            if found == 2:
                con.executescript(FROM_VERSION_2)
            if 2 <= found < 5:
                con.execute("ALTER TABLE prospects ADD COLUMN lead_id TEXT")
                con.execute("PRAGMA user_version=5")
            con.executescript(SCHEMA)
            con.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        finally:
            con.close()

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.path, timeout=15, isolation_level=None)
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
