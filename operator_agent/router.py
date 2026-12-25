"""Decides which agent an event wakes, and does the work outside the front door's threads.

One dispatcher takes the queued events of the open session in order. It does the quick, certain part
itself (store the reply, stop at an opt-out, set old drafts aside); the slow part, which needs a
model, goes to a small pool. The queue is the inbox table, so a restart goes on with what is left.

An event we cannot act on is never called handled: it stays queued, with the reason in
event_failures, and the owner is told."""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import brief, clock, crm, pipeline, policy
from .context import ContextError, Task
from .db import Database
from .executor import Executor
from .gateway import McpError, Unavailable, WorldGateway, WriteFailed, WriteRefused, dig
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
FIRST_TOUCHES_AT_ONCE = 3


class CannotHandle(Exception):
    """Trying again will not help."""


class Router:
    def __init__(self, db: Database, gateway: WorldGateway, models, registry_root: Path | None = None,
                 retry_s: float = RETRY_S, inline_s: float = INLINE_S):
        self.db, self.gateway, self.root, self.retry_s = db, gateway, registry_root, retry_s
        self.inline_s = inline_s
        self.executor = Executor(db, models)
        self.flow = MessageFlow(db, gateway, self.executor)
        self.brief = brief.BriefLoader(db, self.executor)
        self.team = Team(db, gateway, self.brief)
        self._pool = ThreadPoolExecutor(4, thread_name_prefix="event")
        self._changed = threading.Condition()
        self._busy: set[tuple[str, str]] = set()
        self._not_before: dict[tuple[str, str], float] = {}
        self._summaries: dict[tuple[str, str], str] = {}
        self._asking: set[str] = set()          # runs whose owner's people are being asked
        self._waiting_for_team: dict[str, bool] = {}
        self._asking_lock = threading.Lock()
        self._closing = False

    # ---- running -----------------------------------------------------------------------------
    def start(self) -> None:
        for row in self.db.query("SELECT run_id FROM sessions WHERE stopped=0 AND superseded=0 AND EXISTS ("
                                 "SELECT 1 FROM setup WHERE setup.run_id=sessions.run_id)"):
            self._adopt_bindings(row["run_id"])
        threading.Thread(target=self._loop, name="dispatcher", daemon=True).start()

    def close(self) -> None:
        self._closing = True
        self.wake()
        self._pool.shutdown(wait=True)

    def wake(self) -> None:
        with self._changed:
            self._changed.notify_all()

    def wait(self, run_id: str, event_id: str) -> str | None:
        """The summary once the event is handled, or None when it is not done in time."""
        deadline = time.monotonic() + self.inline_s
        self.wake()
        with self._changed:
            while time.monotonic() < deadline and not self._closing:
                if (run_id, event_id) in self._summaries:
                    return self._summaries.pop((run_id, event_id))
                row = self.db.query("SELECT i.state, s.stopped, COALESCE(f.attempts, 0) AS attempts FROM inbox i"
                                    " JOIN sessions s USING (run_id) LEFT JOIN event_failures f ON f.run_id=i.run_id"
                                    " AND f.event_id=i.dedupe_key WHERE i.source='deliver' AND i.run_id=?"
                                    " AND i.dedupe_key=?", (run_id, event_id))[0]
                if row["state"] == "done":
                    return "handled"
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
            try:
                work = self._take_in(run_id, row["dedupe_key"], row["kind"], json.loads(row["payload_json"] or "{}"))
            except Exception as e:
                self._failed(key, e)
                continue
            self._busy.add(key)
            self._pool.submit(self._work, key, work)

    def _work(self, key: tuple[str, str], work) -> None:
        try:
            summary = work()
            with self.db.tx() as con:
                con.execute("UPDATE inbox SET state='done' WHERE source='deliver' AND run_id=? AND dedupe_key=?", key)
            log("event_handled", run_id=key[0], event_id=key[1])
            self._report(key[0])
            with self._changed:
                self._summaries[key] = summary[:300]
        except Exception as e:
            self._failed(key, e)
        finally:
            self._busy.discard(key)
            self.wake()

    def _failed(self, key: tuple[str, str], e: Exception) -> None:
        if isinstance(e, WriteRefused) and self.db.query("SELECT 1 FROM sessions WHERE run_id=? AND (stopped=1"
                                                         " OR superseded=1)", (key[0],)):
            return
        # Waiting for an owner change to load is not a fault of this event, so it uses up no attempt.
        step = MAX_ATTEMPTS if isinstance(e, CannotHandle) else 0 if isinstance(e, WriteRefused) else 1
        error = f"{type(e).__name__}: {e}"[:300]
        with self.db.tx() as con:
            con.execute("INSERT INTO event_failures VALUES (?,?,?,?) ON CONFLICT DO UPDATE SET"
                        " attempts=attempts+excluded.attempts, error=excluded.error", (*key, step, error))
            attempts = con.execute("SELECT attempts FROM event_failures WHERE run_id=? AND event_id=?", key).fetchone()[0]
        # A free tier counts requests by the minute, so a busy model gets more time.
        busy = isinstance(e, ModelError)
        self._not_before[key] = time.monotonic() + self.retry_s * max(attempts, 1) * (5 if busy else 1)
        if busy:
            escalate(self.db, key[0], f"event:{key[1]}", f"no free model answered; it is tried again: {e}"[:300])
        log("event_failed", run_id=key[0], event_id=key[1], attempts=attempts, error=error)
        if attempts >= MAX_ATTEMPTS:
            escalate(self.db, key[0], f"event:{key[1]}", f"this event was not handled: {error}")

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
        for intent, why in self.gateway.unavailable(run_id).items():
            escalate(self.db, run_id, f"tool:{intent}", f"cannot be used in this run: {why}")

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
            for doc in sorted(self.gateway.read(run_id, "list_documents"), key=lambda d: d["id"] != first):
                name = f"document:{doc['id']}"
                if name in done:
                    continue
                text = self.gateway.read(run_id, "read_document", document_id=doc["id"])["text"]
                if isinstance(text, str) and text.strip():
                    self._load_text(run_id, text, name)
                else:
                    escalate(self.db, run_id, name, "this document has no text")
                self._part_done(run_id, name)
        self.brief.close_offer(run_id)

    def _ask_team(self, run_id: str) -> None:
        """Ask the owner's people in the background: an answer takes them 20 seconds or more. First messages
        wait for it (_start_first), replies do not. What fails is asked again at the next tick."""
        try:
            if run_id in self._asking or not self.team.open(run_id):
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
            self._check_audiences(run_id)
        except (McpError, ModelError, ContextError, WriteFailed, WriteRefused, RuntimeError) as e:
            log("team_failed", run_id=run_id, error=f"{type(e).__name__}: {e}"[:300])
        finally:
            with self._asking_lock:
                self._asking.discard(run_id)
                waiting = self._waiting_for_team.pop(run_id, None)
        try:
            if waiting:
                log("first_messages", run_id=run_id, result=self._start_first(run_id, "team"))
                self._report(run_id)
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
            return lambda: self._tick(run_id, event_id)
        if kind == "approval.decided":
            return lambda: f"{self._approvals(run_id)}; {self._start_first(run_id, event_id)}"
        if kind == "mail.received":
            return self._take_in_mail(run_id, event_id, payload)
        if kind == "owner.changed":
            return lambda: self._owner_changed(run_id, event_id, payload)
        raise CannotHandle(f"{kind} is not built yet")

    def _owner_changed(self, run_id: str, event_id: str, payload: dict) -> str:
        """Load it as new versions. Until this is done the gateway sends nothing (gateway.send_refusal)."""
        entry = RunRegistry(self.db, run_id).current().event.get("owner.changed")
        if entry is None:
            raise CannotHandle("owner.changed has no event binding")
        text = dig(payload, entry["fields"]["body"])
        text = text if isinstance(text, str) else "\n".join(f"{k}: {v}" for k, v in (text or {}).items())
        if not text.strip():
            raise CannotHandle("the owner's change has no text where the binding says")
        changed = self.brief.load(run_id, text, f"owner.changed:{event_id}")
        if not changed:
            raise RuntimeError("nothing in the owner's change could be loaded")
        return f"owner change loaded: {changed} entries"

    def _take_in_mail(self, run_id: str, event_id: str, payload: dict):
        entry = RunRegistry(self.db, run_id).current().event.get("mail.received")
        if entry is None:
            raise CannotHandle("mail.received has no event binding")
        mail = {name: dig(payload, path) for name, path in entry["fields"].items()}
        sender, body = str(mail.get("person") or mail.get("from") or "").strip(), mail["body"]
        channel = str(mail.get("channel") or "email").strip().lower()
        if not sender or not isinstance(body, str) or not body.strip():
            raise CannotHandle("the mail has no sender or no text where the binding says")
        who = self._sender(run_id, mail, channel)
        if who is None:
            self._read_people(run_id)
            who = self._sender(run_id, mail, channel)
        if who is None:
            if asks_to_stop(body):
                self._stop_by_name(run_id, str(mail.get("name") or ""))
            raise CannotHandle(f"the sender ({channel}) is nobody in the market")
        view = ProspectView(self.db, run_id, who)
        view.add_reply(event_id, mail.get("subject"), body, channel)
        if asks_to_stop(body):
            view.opt_out()
            return lambda: "asked us to stop; we will not write again"
        return lambda: self._answer(view, event_id)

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
        message = next(m for m in view.messages() if m["id"] == event_id)
        if message["reader_json"] is None:
            reg = RunRegistry(self.db, view.run_id).current()
            fields, _ = self.executor.run(view.run_id, reg.agent["reply-reader"],
                                          Task(reg, text=own_words(message["body"]) or message["body"]), event_id)
            for f in fields["facts"]:
                view.add_fact(f["key"], f["value"], view.subject, event_id)
            if fields["opt_out"]:
                view.opt_out()
            view.refer(fields.get("referred_to"))
            view.set_reader_fields(event_id, fields)
        else:
            fields = json.loads(message["reader_json"])
        if view.record()["opted_out"]:
            return "asked us to stop; we will not write again"
        if fields["intent"] == "decline":
            view.set_state("declined")
        if view.last_reply()["id"] != event_id:
            return "read; a newer reply is answered instead"
        return "reply read; " + self.flow.run(view.run_id, view.id, "reply", message["channel"],
                                             f"reply-{event_id}", event_id, event_id)

    def _tick(self, run_id: str, event_id: str) -> str:
        self._read_people(run_id)
        self._ask_team(run_id)
        self._approvals(run_id)
        return self._start_first(run_id, event_id)

    def _start_first(self, run_id: str, event_id: str) -> str:
        """First messages to everyone who may have one. While no first template is approved, one message
        goes to the owner; the others wait for that yes, so the owner is not asked the same thing for each."""
        with self._asking_lock:
            if run_id in self._asking:
                self._waiting_for_team[run_id] = True
                return "first messages wait for the answers of the owner's people"
        reg, companies, chosen = RunRegistry(self.db, run_id).current(), set(), []
        order = reg.rule.get("R20", {}).get("params", {}).get("channel_order", ["email"])
        usable = [c for c in order if self.gateway.can_send(run_id, c)]
        for p in self.db.query("SELECT id, company FROM prospects WHERE run_id=? AND state='new' AND opted_out=0"
                               " ORDER BY rowid", (run_id,)):
            view = ProspectView(self.db, run_id, p["id"])
            channel = next((c for c in usable if c in view.contacts()), None)
            if channel and p["company"] not in companies and policy.may_start(self.db, view, reg):
                companies.add(p["company"])
                chosen.append((p["id"], channel))
        if not any(t["kind"] == "first" and is_approved(t) for t in reg.template.values()):
            asked = self.db.query("SELECT 1 FROM drafts WHERE run_id=? AND kind='first' AND state IN"
                                  " ('drafted', 'waiting')", (run_id,))
            chosen = [] if asked else chosen[:1]
        if not chosen:
            return "nothing to start"
        with ThreadPoolExecutor(FIRST_TOUCHES_AT_ONCE) as pool:
            results = list(pool.map(lambda c: self.flow.run(run_id, c[0], "first", c[1], "first", event_id), chosen))
        return "; ".join(f"{results.count(r)}x {r}" for r in dict.fromkeys(results))

    def _approvals(self, run_id: str) -> str:
        """Ask the world about every open approval. What an event says about a decision is not used."""
        counts = {"approved": 0, "rejected": 0}
        for row in self.db.query("SELECT * FROM approvals WHERE run_id=? AND state='requested'"
                                 " AND world_id IS NOT NULL", (run_id,)):
            answer = self.gateway.read(run_id, "get_approval", approval_id=row["world_id"])
            if answer["decision"] in counts:
                counts[answer["decision"]] += 1
                with self.db.tx() as con:
                    con.execute("UPDATE approvals SET state=?, note=? WHERE id=?",
                                (answer["decision"], answer.get("note"), row["id"]))
                    self.team.keep_note(con, run_id, row["world_id"], answer.get("note"))
        # Before anything goes on: a note may also say what needs the owner's yes at all.
        self.team.learn(run_id)
        # Also those a crash left decided but not acted on.
        done = [self.flow.resume(row["id"]) for row in self.db.query(
            "SELECT a.id FROM approvals a JOIN drafts d ON d.id=a.draft_id WHERE a.run_id=? AND a.state!='requested'"
            " AND d.state='waiting'", (run_id,))]
        return f"{counts['approved']} approved, {counts['rejected']} rejected" + (f"; {'; '.join(done)}" if done else "")

    def _report(self, run_id: str) -> None:
        """Bring the CRM up to date and pass on what the owner has to know. It never fails an event: what
        did not get through is sent after the next one, under the same key."""
        try:
            with pipeline.lease(self.db, f"{run_id}:report"):
                crm.sync(self.db, self.gateway, run_id)
                if "tell_owner" not in self.gateway.unavailable(run_id):
                    self._tell_owner(run_id)
        except (WriteRefused, WriteFailed, McpError, TimeoutError) as e:
            log("report_failed", run_id=run_id, error=f"{type(e).__name__}: {e}"[:300])

    def _tell_owner(self, run_id: str) -> None:
        # Which tools have no binding, and how rules are checked, is for our own list only.
        for row in self.db.query("SELECT * FROM escalations WHERE run_id=? AND told=0 AND subject NOT LIKE 'tool:%'"
                                 " AND subject NOT LIKE 'rule:%' ORDER BY id", (run_id,)):
            self.gateway.write(run_id, row["subject"], "tell_owner", f"escalation-{row['id']}",
                               title=f"{row['kind'].capitalize()}: {row['subject']}", body=row["reason"][:1500])
            with self.db.tx() as con:
                con.execute("UPDATE escalations SET told=1 WHERE id=?", (row["id"],))
