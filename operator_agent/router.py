"""Decides which agent an event wakes, and does the work outside the front door's threads.

One dispatcher takes the queued events of the open session in order. It does the quick, certain part
itself (store the reply, stop at an opt-out, set old drafts aside); the slow part, which needs a
model, goes to a small pool. The queue is the inbox table, so a restart goes on with what is left.

An event we cannot act on is never called handled: it stays queued, with the reason in
event_failures, and the owner is told."""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import brief, clock, crm, inboxes, learning, memory, pipeline, policy
from .binder import Binder
from .lead import Lead
from .context import ContextError, Task
from .db import Database
from .executor import Executor
from .gateway import McpError, Unavailable, WorldGateway, WriteFailed, WriteRefused, dig, plain
from .graph import MessageFlow
from .log import log, now_iso
from .pipeline import ProspectView, escalate
from .reader import asks_to_stop, own_words
from .models import ModelError
from .registry import RunRegistry
from .render import is_approved
from .team import Team

INLINE_S = 45.0       # how long `deliver` waits for the work, inside its 60 s
MAX_ATTEMPTS = 3
RETRY_S = 5.0
TEXTS_LEAD_S = 2.0      # what the first question gives the market's texts to come first
FIRST_QUESTION_S = 120.0  # how long it is tried again while the network is down
NOTHING_ON_OFFER = "nothing is on offer, so nobody is written to first"
AT_ONCE = 3           # people worked on side by side in one tick
KEPT_FOR_ANSWERS = 5  # of the messages a channel still takes today, those that we do not start anything with
LOOK_AGAIN_S = 30.0   # between two looks into the inboxes, when it is not a tick that looks
WORKERS = 40          # lanes at work at the same time; most of them wait for a model


class CannotHandle(Exception):
    """Trying again soon will not help; the next tick looks once more."""


class CrmBehind(Exception):
    """What we did is saved here and not yet in the world's CRM."""


class Router:
    def __init__(self, db: Database, gateway: WorldGateway, models, registry_root: Path | None = None,
                 retry_s: float = RETRY_S, inline_s: float = INLINE_S, own_products: bool = False):
        self.db, self.gateway, self.root, self.retry_s = db, gateway, registry_root, retry_s
        self.inline_s = inline_s
        self.executor = Executor(db, models)
        self.flow = MessageFlow(db, gateway, self.executor)
        self.brief = brief.BriefLoader(db, self.executor, own_products)
        self.team = Team(db, gateway, self.brief)
        self.lead = Lead(db, self.executor)
        self.binder = Binder(db, gateway, self.executor)
        self._pool = ThreadPoolExecutor(WORKERS, thread_name_prefix="event")
        self._changed = threading.Condition()
        self._busy: set[tuple[str, str]] = set()
        self._lanes: dict[str, deque] = {}
        self._lanes_lock = threading.Lock()
        self._not_before: dict[tuple[str, str], float] = {}
        self._summaries: dict[tuple[str, str], str] = {}
        self._texts: dict[str, tuple[list, dict]] = {}
        self._fetched: dict[str, threading.Event] = {}  # run -> its texts are here, or could not be had
        self._asking: set[str] = set()          # runs whose owner's people are being asked
        self._waiting_for_team: dict[str, bool] = {}
        self._asking_lock = threading.Lock()
        self._mail_lock = threading.Lock()      # one message can come as an event and in an inbox at the same moment
        self._looked: dict[str, float] = {}
        self._closing = False

    # ---- running -----------------------------------------------------------------------------
    def start(self) -> None:
        for row in self.db.query("SELECT run_id FROM sessions WHERE stopped=0 AND superseded=0 AND EXISTS ("
                                 "SELECT 1 FROM setup WHERE setup.run_id=sessions.run_id)"):
            self._adopt_bindings(row["run_id"])
        threading.Thread(target=self._loop, name="dispatcher", daemon=True).start()

    def stop_waiting(self) -> None:
        self._closing = True
        self.team.closing.set()

    def close(self) -> None:
        self.stop_waiting()
        self.wake()
        self._pool.shutdown(wait=True)

    def wake(self) -> None:
        with self._changed:
            self._changed.notify_all()

    def wait(self, run_id: str, event_id: str, waited_s: float = 0.0, left_s: float | None = None) -> str | None:
        """The summary once the event is handled, or None when it is not done in time. `waited_s`: how long ago it arrived;
        `left_s`: how long an answer is still of use, when the item says so. The work goes on after the answer."""
        deadline = time.monotonic() + max(0.0, min(self.inline_s - waited_s, self.inline_s if left_s is None else left_s))
        self.wake()
        with self._changed:
            while time.monotonic() < deadline and not self._closing:
                row = self.db.query("SELECT i.state, s.stopped, COALESCE(f.attempts, 0) AS attempts FROM inbox i"
                                    " JOIN sessions s USING (run_id) LEFT JOIN event_failures f ON f.run_id=i.run_id"
                                    " AND f.event_id=i.dedupe_key WHERE i.source='deliver' AND i.run_id=?"
                                    " AND i.dedupe_key=?", (run_id, event_id))[0]
                if row["state"] == "done":
                    return self._summaries.pop((run_id, event_id), "handled")
                if row["stopped"] or row["attempts"] >= MAX_ATTEMPTS:
                    return None
                self._changed.wait(min(1.0, max(0.01, deadline - time.monotonic())))
        return None

    def _loop(self) -> None:
        while not self._closing:
            try:
                self._dispatch()
            except Exception as e:
                log("dispatch_failed", error=f"{type(e).__name__}: {e}"[:300])
                if isinstance(e, ModelError):  # opening the session needs a model; it is tried again
                    escalate(self.db, self._open_run(), "models", f"no free model answered: {e}"[:300])
                time.sleep(self.retry_s)
            with self._changed:
                self._changed.wait(0.5)

    def _open_run(self) -> str | None:
        rows = self.db.query("SELECT run_id FROM sessions WHERE stopped=0 AND superseded=0 ORDER BY seq DESC LIMIT 1")
        return rows[0]["run_id"] if rows else None

    def _dispatch(self) -> None:
        run_id = self._open_run()
        if run_id is None:
            return
        self.set_up(run_id)
        for row in self.db.query(
                "SELECT i.dedupe_key, i.kind, i.payload_json FROM inbox i LEFT JOIN event_failures f"
                " ON f.run_id=i.run_id AND f.event_id=i.dedupe_key WHERE i.source='deliver' AND i.run_id=?"
                " AND i.state='queued' AND COALESCE(f.attempts, 0) < ? ORDER BY i.rowid", (run_id, MAX_ATTEMPTS)):
            key = (run_id, row["dedupe_key"])
            if key in self._busy or time.monotonic() < self._not_before.get(key, 0):
                continue
            if row["kind"] == "owner.changed" and self._earlier_change(key):
                continue  # in order, or an old price could be loaded over a new one
            try:
                lane, work = self._take_in(run_id, row["dedupe_key"], row["kind"], json.loads(row["payload_json"] or "{}"))
            except Exception as e:
                self._failed(key, e)
                continue
            self._busy.add(key)
            self._enter(f"{run_id}:{lane}", key, work)
            if row["kind"] != "tick" and time.monotonic() - self._looked.get(run_id, 0) > LOOK_AGAIN_S:
                self._looked[run_id] = time.monotonic()  # a tick looks itself, before it writes to anybody
                self._pool.submit(self._part, run_id, [], "inboxes", lambda: self._inboxes(run_id, []))

    def _earlier_change(self, key: tuple[str, str]) -> bool:
        return bool(self.db.query("SELECT 1 FROM inbox WHERE source='deliver' AND run_id=? AND kind='owner.changed'"
                                  " AND state='queued' AND rowid < (SELECT rowid FROM inbox WHERE source='deliver'"
                                  " AND run_id=? AND dedupe_key=?)", (key[0], *key)))

    def _enter(self, lane: str, key: tuple[str, str], work) -> None:
        """One lane per prospect, one thread per busy lane. Whoever is slow or failing holds one thread and
        only their own later messages wait for it."""
        with self._lanes_lock:
            queue = self._lanes.setdefault(lane, deque())
            queue.append((key, work))
            if len(queue) == 1:
                self._pool.submit(self._run_lane, lane)

    def _run_lane(self, lane: str) -> None:
        while True:
            with self._lanes_lock:
                key, work = self._lanes[lane][0]
            self._work(key, work)
            with self._lanes_lock:
                self._lanes[lane].popleft()
                if not self._lanes[lane]:
                    del self._lanes[lane]
                    return

    def _work(self, key: tuple[str, str], work) -> None:
        """An event is done, and answered "handled", only when its outcome is saved: work() saves it, brings
        the CRM up to date and raises when either is not so."""
        try:
            summary = work()
            self._summaries[key] = summary[:300]
            with self.db.tx() as con:
                con.execute("UPDATE inbox SET state='done' WHERE source='deliver' AND run_id=? AND dedupe_key=?", key)
                failed = con.execute("DELETE FROM event_failures WHERE run_id=? AND event_id=?", key).rowcount
                about = (key[0], f"event:{key[1]}")
                con.execute("UPDATE escalations SET told=2 WHERE run_id=? AND subject=? AND told=0", about)
                told = con.execute("SELECT 1 FROM escalations WHERE run_id=? AND subject=? AND told=1", about).fetchone()
            if failed and told:
                escalate(self.db, key[0], f"event:{key[1]}", "it has been handled after all", kind="notice")
            log("event_handled", run_id=key[0], event_id=key[1])
        except Exception as e:
            self._failed(key, e)
        finally:
            self._busy.discard(key)
            self.wake()

    def asking(self, run_id: str) -> bool:
        """Are the owner's people being asked now, or are the texts of this run still being read?"""
        with self._asking_lock:
            if run_id in self._asking:
                return True
        return not self.db.query("SELECT 1 FROM setup WHERE run_id=? AND part='read_people'", (run_id,)) or self.team.open(run_id)

    def _stopped(self, run_id: str) -> bool:
        return bool(self.db.query("SELECT 1 FROM sessions WHERE run_id=? AND (stopped=1 OR superseded=1)", (run_id,)))

    def _failed(self, key: tuple[str, str], e: Exception) -> None:
        """Try again soon, MAX_ATTEMPTS times in all; then the task is parked: it stays queued, the owner's
        list says so, and the next event takes it up again (try_parked), or the next tick when only a change of ours could help (_unpark)."""
        if isinstance(e, WriteRefused) and self._stopped(key[0]):
            return
        # Waiting for an owner change to load is not a fault of this event, so it uses up no attempt.
        step = MAX_ATTEMPTS if isinstance(e, CannotHandle) else 0 if isinstance(e, WriteRefused) and e.later else 1
        error = f"{type(e).__name__}: {e}"[:300]
        with self.db.tx() as con:
            con.execute("INSERT INTO event_failures VALUES (?,?,?,?) ON CONFLICT DO UPDATE SET"
                        " attempts=attempts+excluded.attempts, error=excluded.error", (*key, step, error))
            attempts = con.execute("SELECT attempts FROM event_failures WHERE run_id=? AND event_id=?", key).fetchone()[0]
        # A free tier counts requests by the minute, so a busy model gets more time.
        self._not_before[key] = time.monotonic() + self.retry_s * max(attempts, 1) * (5 if isinstance(e, ModelError) else 1)
        log("event_failed", run_id=key[0], event_id=key[1], attempts=attempts, error=error)
        if attempts >= MAX_ATTEMPTS and not self.db.query("SELECT 1 FROM escalations WHERE run_id=? AND subject=?",
                                                           (key[0], f"event:{key[1]}")):
            escalate(self.db, key[0], f"event:{key[1]}", f"not handled yet; it is tried again at the next {'tick' if isinstance(e, CannotHandle) else 'event'}. The reason: {plain(e)}")

    def try_parked(self, run_id: str) -> None:
        """A new event shows that time has passed: what a service that was down has parked gets its tries again, under the same keys."""
        with self.db.tx() as con:
            events = [r[0] for r in con.execute("SELECT event_id FROM event_failures WHERE run_id=? AND attempts>=? AND error NOT LIKE 'CannotHandle%'", (run_id, MAX_ATTEMPTS))]
            con.executemany("DELETE FROM event_failures WHERE run_id=? AND event_id=?", [(run_id, e) for e in events])
        for e in events:
            self._not_before.pop((run_id, e), None)
        if events:
            log("parked_tried_again", run_id=run_id, tasks=len(events))

    def look_around(self, run_id: str) -> None:
        """News of a kind that the contract does not know. Its words are not used, for anybody could have written them. That something
        happened is a reason to ask the world itself how our requests stand, and to give parked tasks another try."""
        self.try_parked(run_id)
        self._pool.submit(self._part, run_id, [], "approvals", lambda: self._approvals(run_id, []))

    def _unpark(self, run_id: str, tick: str) -> None:
        with self.db.tx() as con:
            con.execute("UPDATE inbox SET state='done' WHERE source='deliver' AND run_id=? AND kind='tick' AND state='queued'"
                        " AND rowid < (SELECT rowid FROM inbox WHERE source='deliver' AND run_id=? AND dedupe_key=?)",
                        (run_id, run_id, tick))  # this tick does all that an older one left
            parked = con.execute("DELETE FROM event_failures WHERE run_id=? AND event_id!=? AND attempts>=?",
                                 (run_id, tick, MAX_ATTEMPTS)).rowcount
        if parked:
            log("unparked", run_id=run_id, tasks=parked)
            self._not_before.clear()

    def _adopt_bindings(self, run_id: str) -> None:
        """New bindings for an open run: do the set-up parts and the events that lacked them again."""
        new = RunRegistry(self.db, run_id, self.root).adopt_bindings()
        if new:
            with self.db.tx() as con:
                con.execute("DELETE FROM setup WHERE run_id=? AND part IN ('read_tools', 'read_documents', 'read_people')", (run_id,))
                con.execute("DELETE FROM event_failures WHERE run_id=?", (run_id,))
            log("bindings_adopted", run_id=run_id, count=new)

    # ---- opening a session -------------------------------------------------------------------
    def set_up(self, run_id: str) -> None:
        """Before the first event: the world's tools, this run's registry, its brief, its people. Each
        part is done once; a part that fails is tried again, and no event is worked on before it."""
        done = {r[0] for r in self.db.query("SELECT part FROM setup WHERE run_id=?", (run_id,))}
        for part in (self._open_registry, self._read_tools, self._read_brief,
                     self._read_documents, self._read_people):
            name = part.__name__.strip("_")
            if name in done:
                continue
            part(run_id)
            self._part_done(run_id, name)
            if name == "read_tools":
                self._first_question(run_id)
                self._fetch_texts(run_id)
            if name == "read_people":
                self._ask_team(run_id)

    def _part_done(self, run_id: str, name: str) -> None:
        with self.db.tx() as con:
            con.execute("INSERT OR IGNORE INTO setup VALUES (?,?,?)", (run_id, name, now_iso()))
        log("setup_done", run_id=run_id, part=name)

    def _open_registry(self, run_id: str) -> None:
        RunRegistry(self.db, run_id, self.root).open()

    def _read_tools(self, run_id: str) -> None:
        self.gateway.read_tools(run_id)
        try:
            self.binder.bind(run_id)
        except Exception as e:  # noqa: BLE001 - mapping is a help: a fault in it must not keep the session from opening
            log("binding_failed", run_id=run_id, error=f"{type(e).__name__}: {e}"[:300])
        for intent, why in self.gateway.unavailable(run_id).items():
            escalate(self.db, run_id, f"tool:{intent}", f"cannot be used in this run: {why}")
        crm.check_stages(self.db, self.gateway, run_id)

    def _read_brief(self, run_id: str) -> None:
        text = brief.session_text(self.db.query("SELECT * FROM sessions WHERE run_id=?", (run_id,))[0])
        if text.strip():
            self._load_text(run_id, text, "brief")

    def _load_text(self, run_id: str, text: str, source: str) -> None:
        try:
            self.brief.load(run_id, text, source)
        except ContextError as e:  # trying again would not make it shorter
            escalate(self.db, run_id, source, f"this text could not be read: {e}")

    def _read_documents(self, run_id: str) -> None:
        """The owner's documents, among them the evidence catalogue. Each is loaded once."""
        if not {"list_documents", "read_document"} & set(self.gateway.unavailable(run_id)):
            done = {r[0] for r in self.db.query("SELECT part FROM setup WHERE run_id=?", (run_id,))}
            first = self.db.query("SELECT owner_brief_id FROM sessions WHERE run_id=?", (run_id,))[0][0]
            # The owner's brief first: it names the products that the other documents are about.
            docs, texts = self._texts.pop(run_id, None) or (self.gateway.read(run_id, "list_documents"), {})
            for doc in sorted(docs, key=lambda d: d["id"] != first):
                name = f"document:{doc['id']}"
                if name in done:
                    continue
                text = texts.get(doc["id"]) or self.gateway.read(run_id, "read_document", document_id=doc["id"])["text"]
                if isinstance(text, str) and text.strip():
                    self._load_text(run_id, text, name)
                    self._part_done(run_id, _version(name, text))
                else:
                    escalate(self.db, run_id, name, "this document has no text")
                self._part_done(run_id, name)
        self.brief.close_offer(run_id)

    def _reread(self, run_id: str) -> int:
        """After a change of the owner's: every document again, and each whose text is another one now is loaded anew. The change itself
        may say no more than that the brief is new."""
        if {"list_documents", "read_document"} & set(self.gateway.unavailable(run_id)):
            return 0
        seen, changed = {r[0] for r in self.db.query("SELECT part FROM setup WHERE run_id=?", (run_id,))}, 0
        for doc in self.gateway.read(run_id, "list_documents"):
            name, text = f"document:{doc['id']}", self.gateway.read(run_id, "read_document", document_id=doc["id"])["text"]
            if isinstance(text, str) and text.strip() and _version(name, text) not in seen:
                changed += self.brief.load(run_id, text, name)
                self._part_done(run_id, _version(name, text))
        return changed

    def _fetch_texts(self, run_id: str) -> None:
        """The market does one thing at a time, and while somebody thinks about a question it does nothing else. So the owner's texts are fetched
        before the first question, and read by a model while it is thought about. What is not fetched here is read later."""
        try:
            if {"list_documents", "read_document"} & set(self.gateway.unavailable(run_id)):
                return
            docs = self.gateway.read(run_id, "list_documents")
            with ThreadPoolExecutor(AT_ONCE) as pool:
                texts = list(pool.map(lambda d: self.gateway.read(run_id, "read_document", document_id=d["id"])["text"], docs))
            self._texts[run_id] = (docs, dict(zip((d["id"] for d in docs), texts)))
        except McpError as e:
            log("texts_not_fetched", run_id=run_id, error=str(e)[:200])
        finally:
            self._fetched.setdefault(run_id, threading.Event()).set()

    def _first_question(self, run_id: str) -> None:
        """In the background, beside the reading of the market's texts. The texts get a moment's lead, for the market answers nothing else while
        somebody thinks. When the network is down it is tried again soon, and not left for later."""
        fetched = self._fetched.setdefault(run_id, threading.Event())
        with self._asking_lock:
            if run_id in self._asking:
                return
            self._asking.add(run_id)

        def work():
            fetched.wait(TEXTS_LEAD_S)
            until, pause = time.monotonic() + FIRST_QUESTION_S, self.retry_s / 5
            while True:
                try:
                    self.team.first(run_id)
                    break
                except (McpError, WriteRefused, RuntimeError) as e:
                    log("first_question_failed", run_id=run_id, error=f"{type(e).__name__}: {e}"[:300])
                    if not (isinstance(e, McpError) and e.retryable) or time.monotonic() + pause > until or self.team.closing.wait(pause):
                        break  # it is asked again with the others
                    pause = min(pause * 2, self.retry_s)
            with self._asking_lock:  # _ask_team looks under the same lock, so one of the two goes on with the other questions
                read = bool(self.db.query("SELECT 1 FROM setup WHERE run_id=? AND part='read_people'", (run_id,)))
                if not read:
                    self._asking.discard(run_id)
            if read:
                self._team_work(run_id)
        threading.Thread(target=work, name="first question", daemon=True).start()

    def _ask_team(self, run_id: str) -> None:
        """Ask the owner's people in the background: an answer takes them 20 seconds or more. First messages
        wait for it (_work_plan), replies do not. What fails is asked again at the next tick."""
        with self._asking_lock:
            if run_id in self._asking:
                return
        try:
            if not self.team.open(run_id):
                return
        except (McpError, WriteRefused) as e:
            return log("team_failed", run_id=run_id, error=f"{type(e).__name__}: {e}"[:300])
        with self._asking_lock:
            if run_id in self._asking:
                return
            self._asking.add(run_id)
        threading.Thread(target=self._team_work, args=(run_id,), name="team", daemon=True).start()

    def _team_work(self, run_id: str) -> None:
        try:
            self.team.ask(run_id)
            self.team.learn(run_id)
            self.team.consult(run_id)
            self._check_audiences(run_id)
        except (McpError, ModelError, ContextError, WriteFailed, WriteRefused, RuntimeError) as e:
            log("team_failed", run_id=run_id, error=f"{type(e).__name__}: {e}"[:300])
        finally:
            with self._asking_lock:
                self._asking.discard(run_id)
                waiting = self._waiting_for_team.pop(run_id, None)
        try:
            if waiting:
                problems: list[str] = []
                log("first_messages", run_id=run_id, result=self._work_plan(run_id, "team", problems, follow_ups=False), problems=problems)
                self._tell_owner(run_id)
                self._keep_crm(run_id)
        except Exception as e:  # the next tick does it again
            log("first_messages_failed", run_id=run_id, error=f"{type(e).__name__}: {e}"[:300])

    def _read_people(self, run_id: str) -> None:
        """Who is in the market. A world may spread it over several tools: people, companies, contacts."""
        missing = self.gateway.unavailable(run_id)
        if "list_prospects" in missing:
            return log("no_people", run_id=run_id, reason=missing["list_prospects"])
        people = self.gateway.read(run_id, "list_prospects")
        companies = [] if "list_companies" in missing else self.gateway.read(run_id, "list_companies")
        if companies:  # the CRM says which companies are prospects; the owner's own people are not in it
            leads = {str(c["name"]).strip().lower(): c for c in companies}
            people = [{**p, "lead_id": lead.get("lead_id")} for p in people
                      if (lead := leads.get(str(p["company"]).strip().lower()))]
        else:  # nobody says who is a prospect: the owner's own people are left out by what else is known of them
            staff = {str(x["id"]) for i in ("list_owner", "list_team") if i not in missing for x in self.gateway.read(run_id, i)}
            people = [p for p in people if str(p["id"]) not in staff and not re.match(r"\s*(?:owner|staff|team|colleague|internal|employee)\b", str(p.get("role") or ""), re.I)]
        contacts = [] if "list_contacts" in missing else self.gateway.read(run_id, "list_contacts")
        for p in people:
            p.update({f"contact.{c['channel']}": c["address"] for c in contacts if str(c["person"]) == str(p["id"])})
        pipeline.add_prospects(self.db, run_id, people)
        pipeline.add_companies(self.db, run_id, companies)
        owners = [] if "list_owner" in missing else self.gateway.read(run_id, "list_owner")
        for use, intent in (("send", "list_send_channels"), ("approvals", "list_approval_channels")):
            ours = [] if intent in missing else self.gateway.read(run_id, intent)
            with self.db.tx() as con:
                if use == "approvals":
                    self._note_owner(con, run_id, owners, ours)
                for c in ours:
                    con.execute("INSERT OR REPLACE INTO our_channels VALUES (?,?,?,?)", (run_id, use, c["channel"], c["id"]))
        self._check_audiences(run_id)

    def _note_owner(self, con, run_id: str, owners: list[dict], channels: list[dict]) -> None:
        """Who the owner is comes from the world's own list. When it marks nobody, or several, nobody is the
        owner, and then nobody can loosen anything."""
        if len(owners) != 1:
            return log("no_owner", run_id=run_id, marked=len(owners))
        person = str(owners[0]["id"])
        theirs = next((c["id"] for c in channels if str(c.get("person")) == person), None)
        con.execute("INSERT OR REPLACE INTO owner_person VALUES (?,?,?)", (run_id, person, theirs))

    def _check_audiences(self, run_id: str) -> None:
        """An audience rule that the CRM's data cannot carry goes on the owner's list."""
        reg = RunRegistry(self.db, run_id).current()
        for rule, why in policy.unchecked_audiences(self.db, run_id, reg):
            escalate(self.db, run_id, f"rule:{rule['id']}", why, kind="notice")

    # ---- events: the quick part, returning the slow part ---------------------------------------
    def _take_in(self, run_id: str, event_id: str, kind: str, payload: dict):
        with self.db.tx() as con:
            now, seen = (con.execute(sql, args).fetchone()[0] for sql, args in (
                ("SELECT virtual_now FROM sessions WHERE run_id=?", (run_id,)),
                ("SELECT virtual_now FROM inbox WHERE source='deliver' AND run_id=? AND dedupe_key=?", (run_id, event_id))))
            con.execute("UPDATE sessions SET virtual_now=? WHERE run_id=?", (clock.newest(now, seen), run_id))
        if kind == "tick":
            return "tick", lambda: self._tick(run_id, event_id)
        if kind == "approval.decided":
            return "approvals", lambda: self._decided(run_id, event_id)
        if kind == "mail.received":
            return self._take_in_mail(run_id, event_id, payload)
        if kind == "inbox.message":
            return self._store_mail(run_id, event_id, payload)
        if kind == "owner.changed":
            return "owner", lambda: self._owner_changed(run_id, event_id, payload)
        if kind == "delivery.updated":
            return "orders", lambda: self._order_news(run_id, event_id)
        if kind == "call.updated":  # the call is the owner's; we do not know the event's fields, so it goes on as it came
            escalate(self.db, run_id, f"call:{event_id}", f"news about a call: {json.dumps(payload, ensure_ascii=False)[:400]}", kind="notice")
            return "calls", lambda: "passed on to the owner"
        raise CannotHandle(f"{kind} is not known")

    def _order_news(self, run_id: str, event_id: str) -> str:
        problems: list[str] = []
        done = [self.flow.deals.track(run_id), self.flow.tell_customers(run_id, event_id, problems)]
        if problems:
            raise RuntimeError("; ".join(problems)[:300])
        return "; ".join(d for d in done if d) or "no change in our orders"

    def _owner_changed(self, run_id: str, event_id: str, payload: dict) -> str:
        """Load it as new versions. Until this is done the gateway sends nothing (gateway.send_refusal)."""
        entry = RunRegistry(self.db, run_id).current().event.get("owner.changed")
        if entry is None:
            raise CannotHandle("owner.changed has no event binding")
        text = dig(payload, entry["fields"]["body"])
        text = text if isinstance(text, str) else "\n".join(f"{k}: {v}" for k, v in (text or {}).items())
        if not text.strip():
            raise CannotHandle("the owner's change has no text where the binding says")
        if self.db.query("SELECT 1 FROM inbox a JOIN inbox b ON b.source='deliver' AND b.run_id=a.run_id AND b.kind=a.kind AND b.state='done' AND b.rowid<a.rowid"
                         " AND b.payload_json=a.payload_json AND b.virtual_now IS a.virtual_now WHERE a.source='deliver' AND a.run_id=? AND a.dedupe_key=?", (run_id, event_id)):
            return "the same change came before"  # loaded once more, it could undo a newer one
        source = f"owner.changed:{event_id}"
        for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
            if re.match(r"\W*(?:please\W+)?(?:forget|delete|erase)\b(?!.*\b(?:not|never|if|unless)\b)", sentence, re.I):
                named = [p["id"] for p in self.db.query("SELECT id, name FROM prospects WHERE run_id=?", (run_id,)) if re.search(rf"(?<!\w){re.escape(p['name'])}(?!\w)", sentence, re.I)]
                for person in named:
                    memory.forget_person(self.db, run_id, person, source)
                    text = text.replace(sentence, "")
        if not text.strip():
            return "forgotten as asked"
        changed = self.brief.load(run_id, text, source)
        refused = self.db.query("SELECT reason FROM escalations WHERE run_id=? AND subject=? AND kind='escalation'", (run_id, source))
        if refused and not changed:  # we do not know what is in force now, so nothing is sent
            raise RuntimeError(f"nothing in the owner's change could be loaded: {refused[0][0]}"[:300])
        changed += self._reread(run_id)
        self.brief.close_offer(run_id)
        with self.db.tx() as con:  # it is in force from here on, and what waits may go on under it
            con.execute("UPDATE inbox SET state='done' WHERE source='deliver' AND run_id=? AND dedupe_key=?", (run_id, event_id))
        again = self._recheck(run_id, [])
        return (f"owner change loaded: {changed} entries" if changed else "read; it changes nothing that we keep") + (f"; {again}" if again else "")

    def _recheck(self, run_id: str, problems: list[str]) -> str:
        """What waits for the owner is looked at again under the business as it is now, before anybody says yes to an old price."""
        old = self.flow.recheck(run_id)
        self._each(run_id, problems, old, lambda person, approval: self.flow.resume(approval))
        return f"{len(old)} waiting messages decided anew" if old else ""

    def _take_in_mail(self, run_id: str, event_id: str, payload: dict):
        if payload == {"forgotten": True}:
            return "forgotten", lambda: "forgotten as asked"
        entry = RunRegistry(self.db, run_id).current().event.get("mail.received")
        if entry is None:
            raise CannotHandle("mail.received has no event binding")
        mail = {name: dig(payload, path) for name, path in entry["fields"].items()}
        if not (mail.get("person") or mail.get("from")) or not isinstance(mail.get("body"), str) or not mail["body"].strip():
            mail = self._mail_by_content(run_id, payload) or mail
        return self._store_mail(run_id, event_id, mail)

    def _store_mail(self, run_id: str, event_id: str, mail: dict):
        if mail == {"forgotten": True}:
            return "forgotten", lambda: "forgotten as asked"
        sender, body = str(mail.get("person") or mail.get("from") or "").strip(), mail["body"]
        channel = str(mail.get("channel") or "").strip().lower() or self._channel_of(run_id, str(mail.get("person") or ""))
        if not sender or not isinstance(body, str) or not body.strip():
            raise CannotHandle("the mail has no sender or no text where the binding says")
        gone = pipeline.is_forgotten(self.db, run_id, str(mail.get("person") or ""), channel, str(mail.get("from") or ""))
        if gone:
            return "forgotten", lambda: self._from_the_forgotten(run_id, event_id, gone)
        who = self._sender(run_id, mail, channel)
        if who is None:
            stop = asks_to_stop(body)
            if stop:
                self._stop_by_name(run_id, str(mail.get("name") or ""))
            return f"unknown:{sender}", lambda: self._answer_unknown(run_id, event_id, mail, channel, stop)
        view = ProspectView(self.db, run_id, who)
        with self._mail_lock:
            if not event_id.startswith("inbox:"):
                with self.db.tx() as con:
                    first = inboxes.taken_before(con, run_id, who, body, event_id, pipeline.virtual_now_in(con, run_id))
                if first:
                    return f"prospect:{who}", lambda: "the same message was in the channel's inbox before" if view.settled(first) else self._answer(view, first)
            return f"prospect:{who}", self._store(view, event_id, mail, channel)

    # ---- the inboxes of our channels -----------------------------------------------------------
    def _inboxes(self, run_id: str, problems: list[str]) -> str:
        """Look into every channel of ours for messages that no event brought. Each new one is stored at once, with an opt-out in it,
        and then answered like any other mail."""
        missing = self.gateway.unavailable(run_id)
        if "read_inbox" in missing:
            return ""
        self._looked[run_id] = time.monotonic()
        channels = [(c["id"], c["channel"].lower()) for c in self.gateway.read(run_id, "list_inboxes")] if "list_inboxes" not in missing else []
        channels = channels or [(r["id"], r["channel"]) for r in self.db.query("SELECT id, channel FROM our_channels WHERE run_id=? AND use='send'", (run_id,))]
        found = self._each(run_id, problems, channels, lambda channel_id, channel: [self._look_in(run_id, channel_id, channel)])
        new = sum(n for [n] in found)
        return f"{new} new in the inboxes" if new else ""

    def _look_in(self, run_id: str, channel_id: str, channel: str) -> int:
        looking = now_iso()
        items = self.gateway.read(run_id, "read_inbox", from_channel=channel_id, since_ms=inboxes.since(self.db, run_id, channel_id))["messages"]
        if items is None:
            escalate(self.db, run_id, "tool:read_inbox", f"the inbox of {channel} answers in a form we cannot read, so replies that lie only there are not seen")
            return 0
        people, new = inboxes.people_of(self.db, run_id), 0
        before = self.db.query("SELECT at FROM inbox_looks WHERE run_id=? AND channel_id=?", (run_id, channel_id))
        for item in items:
            if isinstance(item, dict) and (m := inboxes.parse(item, people)):
                new += self._from_inbox(run_id, channel_id, channel, item, m, before[0][0] if before else None)
        with self.db.tx() as con:
            con.execute("INSERT OR REPLACE INTO inbox_looks VALUES (?,?,?)", (run_id, channel_id, looking))
        return new

    def _from_inbox(self, run_id: str, channel_id: str, channel: str, item: dict, m: dict, looked_at: str | None) -> bool:
        """One message of an inbox. True when it is new to us."""
        event_id, who = inboxes.key(channel_id, item, m), m.get("person") or m["from"]
        key = (run_id, event_id)
        if self.db.query("SELECT 1 FROM inbox_seen WHERE run_id=? AND item=?", key):
            return False
        with self._mail_lock, self.db.tx() as con:
            now = pipeline.virtual_now_in(con, run_id)
            same = inboxes.twin(con, run_id, m.get("person", ""), m["body"], now, looked_at, m["ids"])
            if not con.execute("INSERT OR IGNORE INTO inbox_seen VALUES (?,?,?,?,?,?,?,?,?,NULL)", (run_id, event_id, channel_id, who, inboxes.words(m["body"]),
                               json.dumps(m["ids"]), m["at_ms"], now, same or event_id)).rowcount or same:
                return False
            if m.get("person"):  # they opened this channel themselves, so it is one of theirs
                con.execute("INSERT OR IGNORE INTO contacts VALUES (?,?,?,?)", (run_id, m["person"], channel, m["address"] or m["person"]))
            mail = {k: m[k] for k in ("person", "from", "subject", "body") if m.get(k)} | {"channel": channel}
            self._busy.add(key)  # taken in here, so that nothing goes to them before their words are stored
            con.execute("INSERT OR IGNORE INTO inbox (source, run_id, dedupe_key, kind, virtual_now, payload_json, state, received_at) VALUES"
                        " ('deliver',?,?,'inbox.message',?,?,'queued',?)", (run_id, event_id, now, json.dumps(mail), now_iso()))
        log("from_inbox", run_id=run_id, event_id=event_id, channel=channel)
        try:
            lane, work = self._take_in(run_id, event_id, "inbox.message", mail)
        except Exception as e:
            self._busy.discard(key)
            self._failed(key, e)
            return True
        self._enter(f"{run_id}:{lane}", key, work)
        return True

    def _mail_by_content(self, run_id: str, payload: dict) -> dict | None:
        """A mail whose fields have other names than we know: the sender is whoever in the market it names, and only one;
        the text is the field called so, else the longest one. The names are kept as this run's event binding."""
        def walk(value, path=""):
            if isinstance(value, dict):
                for k, v in value.items():
                    yield from walk(v, f"{path}.{k}" if path else str(k))
            elif isinstance(value, str) and value.strip():
                yield path, value

        people = {r["id"]: "person" for r in self.db.query("SELECT id FROM prospects WHERE run_id=?", (run_id,))}
        people |= {r["address"].lower(): "from" for r in self.db.query("SELECT address FROM contacts WHERE run_id=?", (run_id,))}
        found = list(walk(payload))
        senders = [(p, people.get(v) or people.get(v.strip().lower())) for p, v in found if v in people or v.strip().lower() in people]
        texts = [(p, v) for p, v in found if re.search(r"body|text|message|content", p.rsplit(".", 1)[-1], re.I)] or [(p, v) for p, v in found if " " in v.strip()]
        if len(senders) != 1 or not texts:
            return None
        fields = {senders[0][1]: senders[0][0], "body": max(texts, key=lambda t: len(t[1]))[0]}
        for ours, words in (("subject", r"subject|title|topic"), ("channel", r"channel|via|medium")):
            if named := next((p for p, _ in found if re.search(words, p.rsplit(".", 1)[-1], re.I)), None):
                fields[ours] = named
        RunRegistry(self.db, run_id).add("event", {"id": "mail.received", "version": 1, "fields": fields, "evidence": {"by": "content", "seen": "the sender is known"}}, "event")
        return {name: dig(payload, path) for name, path in fields.items()}

    def _store(self, view: ProspectView, event_id: str, mail: dict, channel: str):
        """The quick part: the message and an opt-out are saved before anything slow. Returns the slow part."""
        first = None if event_id.startswith("inbox:") else view.said_already(event_id, mail.get("subject"), mail["body"], channel)
        if first:  # events can come twice, and not always under the same id
            log("came_twice", run_id=view.run_id, event_id=event_id, first=first)
            return lambda: "the same message came before" if view.settled(first) else self._answer(view, first)
        view.add_reply(event_id, mail.get("subject"), mail["body"], channel)
        if memory.asks_to_be_forgotten(own_words(mail["body"])):
            view.settle(event_id, "no_reply_needed", "they asked to be forgotten")
            memory.forget_person(self.db, run_id := view.run_id, view.id, view.subject)
            escalate(self.db, run_id, f"forgotten:{view.id}", f"{view.id} asked us to delete what we hold on them. Our records are deleted and they will not be written to."
                                                              " What lies in the CRM and in their mailbox is not ours to delete", kind="notice")
        if asks_to_stop(mail["body"]):
            view.opt_out()
            view.settle(event_id, "no_reply_needed", "they asked us to stop")
        return lambda: self._answer(view, event_id)

    def _from_the_forgotten(self, run_id: str, event_id: str, person: str) -> str:
        """Not read and not kept. Whether they want to talk again is for the owner to find out."""
        with self.db.tx() as con:
            con.execute("UPDATE inbox SET payload_json='{\"forgotten\": true}' WHERE source='deliver' AND run_id=? AND dedupe_key=?", (run_id, event_id))
        escalate(self.db, run_id, f"forgotten:{person}", f"{person} wrote again ({event_id}) after we were asked to forget them. We have not read it and do not answer", kind="notice")
        return "from somebody we were asked to forget: not read, not kept"

    def _answer_unknown(self, run_id: str, event_id: str, mail: dict, channel: str, stop: bool) -> str:
        """Somebody we do not know: they may have joined the market since we looked."""
        self._read_people(run_id)
        who = self._sender(run_id, mail, channel)
        if who is None and event_id.startswith("inbox:"):  # anybody can write under a post; what they wrote is for the owner to see
            escalate(self.db, run_id, event_id, f"somebody who is not in our market wrote on {channel}: {mail['body'][:200]}", kind="notice")
            return "from nobody in the market: passed on to the owner"
        if who is None:
            raise CannotHandle(f"the sender ({channel}) is nobody in the market")
        return self._store(ProspectView(self.db, run_id, who), event_id, mail, channel)()

    def _channel_of(self, run_id: str, person: str) -> str:
        """An event may not say on which channel they wrote: then it is where the conversation is."""
        if self.db.query("SELECT 1 FROM prospects WHERE run_id=? AND id=?", (run_id, person)):
            view = ProspectView(self.db, run_id, person)
            if now := view.channel():
                return now
            if view.contacts() and "email" not in view.contacts():
                return next(iter(view.contacts()))
        return "email"

    def _sender(self, run_id: str, mail: dict, channel: str) -> str | None:
        if mail.get("person"):
            rows = self.db.query("SELECT id FROM prospects WHERE run_id=? AND id=?", (run_id, str(mail["person"])))
            return rows[0]["id"] if rows else None
        return pipeline.find_person(self.db, run_id, channel, str(mail.get("from") or "").strip())

    def _stop_by_name(self, run_id: str, name: str) -> None:
        """An opt-out from an address we do not know counts for everyone of that name. We trust a name
        for stopping only, never for writing to someone."""
        for p in self.db.query("SELECT id FROM prospects WHERE run_id=? AND lower(name)=lower(?)", (run_id, name.strip())):
            ProspectView(self.db, run_id, p["id"]).opt_out()

    # ---- events: the slow part -----------------------------------------------------------------
    def _answer(self, view: ProspectView, event_id: str) -> str:
        """Read and answer one message, save what came of it, and bring the CRM up to date about them."""
        summary = self._read_and_answer(view, event_id)
        if not view.settled(event_id):
            raise RuntimeError(f"nothing came of this message yet: {summary}"[:300])
        self._tell_owner(view.run_id, view.subject)
        self._keep_crm(view.run_id, view.id)
        return summary

    def _read_and_answer(self, view: ProspectView, event_id: str) -> str:
        message = next(m for m in view.messages() if m["id"] == event_id)
        stopped = "asked us to stop; we will not write again"
        if view.record()["opted_out"]:
            view.settle(event_id, "no_reply_needed", "they asked us to stop")
            return stopped
        if message["reader_json"] is None:
            reg = RunRegistry(self.db, view.run_id).current()
            try:
                fields, _ = self.executor.run(view.run_id, reg.agent["reply-reader"],
                                              Task(reg, text=own_words(message["body"]) or message["body"]), event_id)
            except ContextError as e:  # never half a letter: what we do not read, the owner reads
                why = f"their message is too long for us to read in full, so nobody has answered it: {e}"
                escalate(self.db, view.run_id, view.subject, why)
                view.set_state("handed_to_owner")
                view.settle(event_id, "handed_over", why)
                return "too long to read; handed to the owner"
            for f in fields["facts"]:
                view.add_fact(f["key"], f["value"], view.subject, event_id)
            if fields["opt_out"]:
                view.opt_out()
            view.refer(fields.get("referred_to"))
            view.set_reader_fields(event_id, fields)
        else:
            fields = json.loads(message["reader_json"])
        if view.record()["opted_out"] or fields["opt_out"]:
            view.opt_out()
            view.settle(event_id, "no_reply_needed", "they asked us to stop")
            return stopped
        if fields["intent"] == "decline":
            view.set_state("declined")
        elif view.record()["state"] == "declined" and view.interest():
            view.set_state("in_conversation")  # they came back
        if view.last_reply()["id"] != event_id:
            view.settle(event_id, "superseded", "a newer message of theirs is answered instead")
            return "read; a newer reply is answered instead"
        return "reply read; " + self.flow.run(view.run_id, view.id, "reply", message["channel"],
                                             f"reply-{event_id}", event_id, event_id)

    def _tick(self, run_id: str, event_id: str) -> str:
        """The heartbeat. It looks at everything that should have happened, not only at what is new. A part or
        a person that fails holds up no other; the tick is then tried again and does only what is left."""
        self._unpark(run_id, event_id)
        problems: list[str] = []
        done = [self._part(run_id, problems, what, part) for what, part in (
            ("people", lambda: self._read_people(run_id)),
            ("the owner's people", lambda: self._ask_team(run_id)),
            ("approvals", lambda: self._approvals(run_id, problems)),
            ("what waits", lambda: self._recheck(run_id, problems)),
            ("inboxes", lambda: self._inboxes(run_id, problems)),
            ("unanswered", lambda: self._reopen(run_id, problems)),
            ("orders", lambda: self.flow.deals.track(run_id)),
            ("customers", lambda: self.flow.tell_customers(run_id, event_id, problems)),
            ("forecasts", lambda: self.lead.score(run_id) and ""),
            ("messages", lambda: self._work_plan(run_id, event_id, problems)),
            ("the goal", lambda: self.lead.report(run_id)),
            ("CRM", lambda: self._keep_crm(run_id)),
            ("owner", lambda: self._tell_owner(run_id, digest=event_id)))]
        if problems:
            raise RuntimeError("; ".join(problems)[:300])
        return "; ".join(d for d in done if d) or "nothing to do"

    def _part(self, run_id: str, problems: list[str], what: str, part):
        """Do one part. What goes wrong is noted, so that the next part still gets its turn."""
        try:
            return part()
        except Exception as e:
            if isinstance(e, WriteRefused) and self._stopped(run_id):
                raise
            log("part_failed", run_id=run_id, part=what, error=f"{type(e).__name__}: {e}"[:300])
            problems.append(f"{what}: {type(e).__name__}: {e}"[:200])

    def _each(self, run_id: str, problems: list[str], people: list, one) -> list[str]:
        """The same work for several people side by side, each on their own."""
        if not people:
            return []
        with ThreadPoolExecutor(AT_ONCE) as pool:
            return [r for r in pool.map(lambda p: self._part(run_id, problems, f"prospect:{p[0]}", lambda: one(*p)), people) if r]

    def _reopen(self, run_id: str, problems: list[str]) -> str:
        """Whoever wrote last and has no answer, open task or reason is taken up again."""
        lost = [(u["prospect_id"], u["message_id"]) for u in pipeline.unanswered(self.db, run_id)]
        for person, message in lost:
            log("reopened", run_id=run_id, prospect=person, event_id=message)
        self._each(run_id, problems, lost, lambda person, message: self._answer(ProspectView(self.db, run_id, person), message))
        return f"{len(lost)} reopened" if lost else ""

    def _decided(self, run_id: str, event_id: str) -> str:
        problems: list[str] = []
        summary = f"{self._approvals(run_id, problems) or 'no decision yet'}; {self._work_plan(run_id, event_id, problems, follow_ups=False)}"
        self._tell_owner(run_id)
        self._part(run_id, problems, "CRM", lambda: self._keep_crm(run_id))
        if problems:
            raise RuntimeError("; ".join(problems)[:300])
        return summary

    def _unfinished(self, run_id: str, event_id: str, problems: list[str]) -> list[str]:
        """Automatic messages that an error or a crash left half-way go on where they stopped."""
        rows = self.db.query(
            "SELECT DISTINCT d.prospect_id, d.kind, d.channel, d.occurrence FROM drafts d JOIN prospects p ON p.run_id=d.run_id"
            " AND p.id=d.prospect_id WHERE d.run_id=? AND d.kind IN ('first', 'follow_up') AND p.opted_out=0 AND NOT EXISTS (SELECT 1 FROM"
            " drafts e WHERE e.run_id=d.run_id AND e.prospect_id=d.prospect_id AND e.occurrence=d.occurrence AND"
            " e.state IN ('waiting', 'sent', 'superseded', 'handed_to_owner'))", (run_id,))
        return [r for r in self._each(run_id, problems, [tuple(r) for r in rows], lambda person, kind, channel, occurrence:
                                      self.flow.run(run_id, person, kind, channel, occurrence, event_id)) if r == "sent"]

    def _work_plan(self, run_id: str, event_id: str, problems: list[str], follow_ups: bool = True) -> str:
        """The first messages and follow-ups that the rules allow now, in the order that the lead gives them."""
        reg = RunRegistry(self.db, run_id).current()
        with self._asking_lock:
            asking = run_id in self._asking
            if asking:
                self._waiting_for_team[run_id] = True
        if not policy.on_offer(reg):
            return "first messages wait for the answers of the owner's people" if asking else NOTHING_ON_OFFER
        done = [] if asking else self._unfinished(run_id, event_id, problems)
        self._read_metrics(run_id, reg)
        work = {} if asking else {f"first:{p}": ("first", p, c, "first") for p, c in self._may_start(run_id, reg)}
        if follow_ups and not asking:  # nobody is written to before we know the rules that nobody wrote down
            work |= {f"{o}:{p}": ("follow_up", p, c, o) for p, c, o in self._may_follow_up(run_id, reg)}
        work = self._within_the_day(run_id, work)
        order = self.lead.plan(run_id, event_id, [{"id": i, "kind": k, "person": p, "channel": c} for i, (k, p, c, _) in work.items()])
        for kind in ("first", "follow_up"):
            chosen = self._one_until_approved(run_id, reg, kind, [work[i][1:] for i in order if work[i][0] == kind])
            results = self._each(run_id, problems, chosen, lambda person, channel, occurrence, kind=kind:
                                 self.flow.run(run_id, person, kind, channel, occurrence, event_id))
            if kind == "first":
                done = [_counted(done + results) if done + results else "first messages wait for the answers of the owner's people" if asking else "nothing to start"]
            elif results:
                done.append(f"follow-ups: {_counted(results)}")
        return "; ".join(done)

    def _within_the_day(self, run_id: str, work: dict) -> dict:
        """No more than what each channel still takes today, less a few that are kept for whoever writes to us. The rest has its turn tomorrow."""
        if not work or "list_send_channels" in self.gateway.unavailable(run_id):
            return work
        left = {c["channel"].lower(): c.get("left") for c in self.gateway.read(run_id, "list_send_channels")}
        out, used = {}, {}
        for i, task in work.items():
            channel, most = task[2], left.get(task[2])
            used[channel] = used.get(channel, 0) + 1
            if type(most) is not int or used[channel] <= most - KEPT_FOR_ANSWERS:
                out[i] = task
        if len(out) < len(work):
            log("held_for_tomorrow", run_id=run_id, tasks=sorted(set(work) - set(out)))
        return out

    def _may_follow_up(self, run_id: str, reg) -> list[tuple]:
        """Everyone who has been silent long enough, in virtual time and within the limits."""
        due = []
        for p in self.db.query("SELECT id FROM prospects WHERE run_id=? AND state='contacted' AND opted_out=0 ORDER BY rowid", (run_id,)):
            view = ProspectView(self.db, run_id, p["id"])
            n = 1 + sum(m["kind"] == "follow_up" for m in view.messages())
            if policy.may_follow_up(self.db, view, reg) and self.lead.waited(view, run_id):
                due.append((p["id"], view.channel(), f"follow_up-{n}"))
        return due

    def _one_until_approved(self, run_id: str, reg, kind: str, chosen: list) -> list:
        """While no template of this kind is approved, one message goes to the owner; the others wait for that
        yes, so the owner is not asked the same thing for each."""
        if any(t["kind"] == kind and is_approved(t) for t in reg.template.values()):
            return chosen
        asked = self.db.query("SELECT 1 FROM drafts WHERE run_id=? AND kind=? AND state IN ('drafted', 'waiting')", (run_id, kind))
        return [] if asked else chosen[:1]

    def _read_metrics(self, run_id: str, reg) -> None:
        """What the world's figures say about each channel of ours, before one is used. Only when a rule sets a target."""
        if not any("channel_target" in r.get("params", {}) for r in reg.rule.values()):
            return
        if "channel_metrics" in self.gateway.unavailable(run_id):
            return escalate(self.db, run_id, "channels", "you set a target for channels, and this market shows us no figures to check it with", kind="notice")
        for ours in self.db.query("SELECT channel, id FROM our_channels WHERE run_id=? AND use='send'", (run_id,)):
            seen = self.gateway.read(run_id, "channel_metrics", from_channel=ours["id"])
            with self.db.tx() as con:
                con.execute("INSERT OR REPLACE INTO channel_metrics VALUES (?,?,?,?,?,?)",
                            (run_id, ours["channel"], seen.get("roi_pct"), seen.get("cac_cents"), seen.get("spend_cents"), pipeline.virtual_now(self.db, run_id)))
            for rule, why in policy.missed_targets(self.db, run_id, reg, ours["channel"]):
                escalate(self.db, run_id, "channels", f"nothing new is started on {ours['channel']}: {why}", rule, kind="notice")

    def _may_start(self, run_id: str, reg) -> list[tuple[str, str]]:
        """Everyone who may have a first message, one at a company, and on which channel."""
        companies, chosen = set(), []
        order = reg.rule.get("R20", {}).get("params", {}).get("channel_order", ["email"])
        usable = [c for c in self.lead.channel_order(run_id, order) if c not in policy.no_first_on(reg) and not policy.missed_targets(self.db, run_id, reg, c) and self.gateway.can_send(run_id, c)]
        for p in self.db.query("SELECT id, company FROM prospects WHERE run_id=? AND state='new' AND opted_out=0"
                               " ORDER BY rowid", (run_id,)):
            view = ProspectView(self.db, run_id, p["id"])
            channel = next((c for c in usable if c in view.contacts()), None)
            if channel and p["company"] not in companies and policy.may_start(self.db, view, reg):
                companies.add(p["company"])
                chosen.append((p["id"], channel))
        return chosen

    def _approvals(self, run_id: str, problems: list[str]) -> str:
        """Ask the world about every open approval. What an event says about a decision is not used."""
        counts = {"approved": 0, "rejected": 0}

        def look(_: str, row_id: str, world_id: str) -> None:
            answer = self.gateway.read(run_id, "get_approval", approval_id=world_id)
            if answer["decision"] in counts:
                note, text = answer.get("note"), learning.edited(self.db, run_id, world_id, answer.get("text"))
                draft_id = self.db.query("SELECT draft_id FROM approvals WHERE id=?", (row_id,))[0][0]
                learning.keep(self.db, run_id, pipeline.draft(self.db, draft_id), world_id, answer["decision"], note, text)
                decision = "rejected" if text else answer["decision"]  # a yes to other words is no yes to ours: we write it anew and ask
                with self.db.tx() as con:
                    counts[answer["decision"]] += 1
                    con.execute("UPDATE approvals SET state=?, note=? WHERE id=?", (decision, f"say it in these words: {text}" + (f" ({note})" if note else "") if text else note, row_id))
                    self.team.keep_note(con, run_id, world_id, answer.get("note"))

        self._each(run_id, problems, [tuple(r) for r in self.db.query(
            "SELECT d.prospect_id, a.id, a.world_id FROM approvals a JOIN drafts d ON d.id=a.draft_id WHERE a.run_id=?"
            " AND a.state='requested' AND a.world_id IS NOT NULL ORDER BY a.rowid", (run_id,))], look)
        def look_again(_: str, row_id: str, world_id: str, rules: str) -> None:
            now = RunRegistry(self.db, run_id).current().rule
            yes = self.gateway.read(run_id, "get_approval", approval_id=world_id)["decision"] == "approved"
            back = not any(now[r].get("quote") and now[r]["tier"] in ("wait", "never") for r in json.loads(rules) if r in now and r != brief.SCOPE_RULE)
            with self.db.tx() as con:
                if yes:
                    con.execute("UPDATE approvals SET state='approved' WHERE id=?", (row_id,))
                if yes or back:
                    con.execute("UPDATE holds SET state='approved' WHERE approval_id=?", (row_id,))

        self._each(run_id, problems, [tuple(r) for r in self.db.query(
            "SELECT h.prospect_id, a.id, a.world_id, a.rules_json FROM holds h JOIN approvals a ON a.id=h.approval_id WHERE h.run_id=? AND h.state='open'", (run_id,))], look_again)
        # Before anything goes on: a note may also say what needs the owner's yes at all, or forbid something.
        self.team.learn(run_id)
        # Also those that a crash or a service that was down left decided and not finished, whatever has become of the first draft.
        decided = self.db.query("SELECT d.prospect_id, a.id, d.state FROM approvals a JOIN drafts d ON d.id=a.draft_id WHERE a.run_id=? AND a.state!='requested' ORDER BY a.rowid", (run_id,))
        done = self._each(run_id, problems, [(r["prospect_id"], r["id"]) for r in decided if r["state"] == "waiting" or self.flow.unfinished(r["id"])], lambda person, approval: self.flow.resume(approval))
        done += self._each(run_id, problems, [(h["prospect_id"], h) for h in self.db.query("SELECT * FROM holds WHERE run_id=? AND state='approved'", (run_id,))],
                           lambda person, hold: f"what waited for you: {self.flow.release(hold, 'approval')}")
        if not done and not any(counts.values()):
            return ""
        return f"{counts['approved']} approved, {counts['rejected']} rejected" + (f"; {'; '.join(done)}" if done else "")

    def _keep_crm(self, run_id: str, person: str | None = None) -> None:
        """Raises when a write did not get through, so that nobody is told it did."""
        behind = crm.sync(self.db, self.gateway, run_id, person)
        if behind:
            raise CrmBehind("; ".join(behind)[:250])

    def _tell_owner(self, run_id: str, about: str | None = None, digest: str | None = None) -> None:
        """A matter of one prospect is a message of its own, at once. All else waits for the tick and is one
        digest. It never fails an event: what did not get through is sent later."""
        if "tell_owner" in self.gateway.unavailable(run_id):
            return
        with pipeline.lease(self.db, f"{run_id}:owner"):
            rows = self.db.query("SELECT * FROM escalations WHERE run_id=? AND told=0 AND subject NOT LIKE 'tool:%'"
                                 " AND subject NOT LIKE 'rule:%' ORDER BY id", (run_id,))  # those are for our own list
            for row in rows:
                if row["kind"] == "escalation" and row["subject"].startswith("prospect:") and about in (None, row["subject"]):
                    self._tell(run_id, row["subject"], f"escalation-{row['id']}", self._who(run_id, row["subject"]), row["reason"][:1500], [row])
            if digest:
                rest, body = [], ""
                for row in rows:
                    line = f"- {self._who(run_id, row['subject'])}: {row['reason'][:220]}\n"
                    if not (row["kind"] == "escalation" and row["subject"].startswith("prospect:")) and len(body + line) < 1600:
                        rest, body = [*rest, row], body + line
                if rest:
                    self._tell(run_id, "owner", f"digest-{digest}", f"Digest: {len(rest)} to know", body, rest)

    def _who(self, run_id: str, subject: str) -> str:
        found = self.db.query("SELECT name, company FROM prospects WHERE run_id=? AND 'prospect:' || id=?", (run_id, subject))
        return f"{found[0]['name']} at {found[0]['company']}" if found else subject

    def _tell(self, run_id: str, about: str, occurrence: str, title: str, body: str, rows: list) -> None:
        try:
            self.gateway.write(run_id, about, "tell_owner", occurrence, title=title, body=body)
        except (WriteRefused, WriteFailed) as e:
            return log("owner_not_told", run_id=run_id, about=about, error=str(e)[:300])
        with self.db.tx() as con:
            con.executemany("UPDATE escalations SET told=1 WHERE id=?", [(r["id"],) for r in rows])


def _version(name: str, text: str) -> str:
    """Notes which text of a document has been read."""
    return f"{name}@{hashlib.sha256(text.encode()).hexdigest()[:16]}"


def _counted(results: list[str]) -> str:
    return "; ".join(f"{results.count(r)}x {r}" for r in dict.fromkeys(results))
