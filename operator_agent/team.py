"""Finds out from the owner's people the rules that nobody wrote down.

Each is asked one short question at a time. After an answer that taught us something the next one is built on it: the
discovery agent reads what we know, what was asked and what was answered, and code checks its question (one matter, short, not asked
before, no prospect in it). Otherwise the entry in registry/discovery/ gives the next, which needs no model. Every answer is
turned into rules with their source before the next question. brief.py decides what an answer may change: a rule may
be added or made stricter, nothing may be loosened."""

from __future__ import annotations

import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from .brief import BriefLoader
from .context import ContextError, Task
from .db import Database
from .gateway import WorldGateway
from .log import log
from .models import ModelError
from .people import named_in, staff
from .pipeline import unanswered
from .registry import RunRegistry

MAX_QUESTION = 200   # characters
MAX_WORDS = 28
MOST_PER_PERSON = 6  # when the entry does not say
PATIENCE_S = 60      # how long one question lets the people who wait for an answer go first
CONSULT_QUESTION = "We are told to ask you before we quote. Which rules of yours must a quote or an order keep to?"
SAME = 0.6           # share of the telling words that two questions have in common


def _telling(text: str) -> set[str]:
    return {w.rstrip("s") for w in re.findall(r"[a-z]{4,}", text.lower())} - {
        "what", "when", "which", "there", "have", "that", "this", "with", "your", "about", "before", "must", "should", "would", "could", "any", "from", "does"}


def same_question(a: str, b: str) -> bool:
    x, y = _telling(a), _telling(b)
    return " ".join(a.lower().split()) == " ".join(b.lower().split()) or bool(x and y) and len(x & y) / min(len(x), len(y)) >= SAME


def problem(question: str, before: list[str], names: list[str]) -> str | None:
    """Why this question is not asked, or None."""
    if not question.strip() or question.count("?") != 1 or len(question) > MAX_QUESTION or len(question.split()) > MAX_WORDS:
        return "it is not one short question"
    if any(re.search(rf"(?<!\w){re.escape(n)}(?!\w)", question, re.I) for n in names if n):
        return "it names a prospect"
    if any(same_question(question, b) for b in before):
        return "it was asked before"
    return None


def says_the_same(answers: list[str], times: int) -> bool:
    """Whether the last of these is one that this person has now given `times` times. Then they have told us what they have to tell."""
    said = [" ".join(re.findall(r"\w+", (a or "").lower())) for a in answers]
    return bool(said) and bool(said[-1]) and said.count(said[-1]) >= times


class Team:
    def __init__(self, db: Database, gateway: WorldGateway, loader: BriefLoader):
        self.db, self.gateway, self.loader = db, gateway, loader
        self._learning = threading.Lock()
        self.closing = threading.Event()

    def _entry(self, run_id: str) -> dict | None:
        return next((e for e in RunRegistry(self.db, run_id).current().discovery.values() if e["audience"] == "owner_people"), None)

    def _asked(self, run_id: str, person: str | None = None) -> list[dict]:
        return [dict(r) for r in self.db.query(
            "SELECT q.*, m.body AS answer FROM team_questions q LEFT JOIN team_messages m USING (run_id, id) WHERE q.run_id=?"
            " AND (? IS NULL OR q.person=?) ORDER BY q.rowid", (run_id, person, person))]

    def _people(self, run_id: str) -> list[dict]:
        """Whoever still has a question to answer."""
        entry = self._entry(run_id)
        if not entry or {"list_team", "ask_person"} & set(self.gateway.unavailable(run_id)):
            return []
        most, out = entry.get("max_questions_per_person", MOST_PER_PERSON), []
        for p in staff(self.db, self.gateway, run_id):
            asked = self._asked(run_id, str(p["id"]))
            if any(q["answer"] is None and q["topic"] != "done" for q in asked) or not any(q["topic"] == "done" for q in asked) and len(asked) < most:
                out.append(p)
        return out

    def open(self, run_id: str) -> bool:
        """Is there a question to ask, or an answer not yet turned into rules?"""
        return bool(self.db.query("SELECT 1 FROM team_messages WHERE run_id=? AND done=0", (run_id,)) or self._people(run_id) or self._to_consult(run_id))

    def ask(self, run_id: str) -> None:
        entry = self._entry(run_id)
        with ThreadPoolExecutor(3, "team") as pool:
            list(pool.map(lambda p: self._interview(run_id, entry, p), self._people(run_id)))

    def first(self, run_id: str) -> None:
        """The first question, while the session is still being opened. It is one the world or our entry gives, so it needs none of the market's
        texts. What the answer teaches is learned when those are read (ask)."""
        entry = self._entry(run_id)
        if not entry or {"list_team", "ask_person"} & set(self.gateway.unavailable(run_id)):
            return
        for p in self.gateway.read(run_id, "list_team")[:1]:
            if self._asked(run_id, str(p["id"])):
                return
            self._put(self._next(run_id, entry, p, []))

    def _to_consult(self, run_id: str) -> list[str]:
        """A rule may say whom to ask before we quote or sell. Of the people it names: those who have told us no rule of theirs and were not asked for one."""
        rules = RunRegistry(self.db, run_id).current().rule.values()
        texts = [r["quote"] for r in rules if r.get("params", {}).get("consult")]
        if not texts or {"list_team", "ask_person"} & set(self.gateway.unavailable(run_id)):
            return []
        told = {r.get("source", "").partition(":")[2] for r in rules} | {q["person"] for q in self._asked(run_id) if q["topic"] == "consult" and q["answer"] is not None}
        return [p for p in named_in(" ".join(texts), staff(self.db, self.gateway, run_id))[0] if p not in told]

    def consult(self, run_id: str) -> None:
        """Each of them is asked once, in general: what a customer wrote is not passed on."""
        for person in self._to_consult(run_id):
            self._customers_first(run_id)
            self._put({"run_id": run_id, "id": f"consult:{person}", "person": person, "n": len(self._asked(run_id, person)), "topic": "consult", "question": CONSULT_QUESTION, "built_by": "entry"})
        self.learn(run_id)

    def _put(self, question: dict) -> None:
        """Ask it, and keep the question before and the answer after."""
        run_id, person = question["run_id"], question["person"]
        with self.db.tx() as con:
            con.execute("INSERT OR IGNORE INTO team_questions VALUES (?,?,?,?,?,?,?)", tuple(question[k] for k in ("run_id", "id", "person", "n", "topic", "question", "built_by")))
            if question["topic"] == "done":
                con.execute("INSERT OR IGNORE INTO team_messages (run_id, id, person, body, done) VALUES (?,?,?,'',1)", (run_id, question["id"], person))
                return
        answer = self.gateway.read(run_id, "ask_person", person=person, question=question["question"])["answer"]
        with self.db.tx() as con:
            con.execute("INSERT OR IGNORE INTO team_messages (run_id, id, person, body) VALUES (?,?,?,?)", (run_id, question["id"], person, str(answer or "")))

    def _interview(self, run_id: str, entry: dict, p: dict) -> None:
        person = str(p["id"])
        # An answer from before (the first question, or a restart) is learned first: the next question is built on it.
        told = self.learn(run_id) if self.db.query("SELECT 1 FROM team_messages WHERE run_id=? AND person=? AND done=0", (run_id, person)) else 0
        while True:
            asked = self._asked(run_id, person)
            if any(q["topic"] == "done" for q in asked) and all(q["answer"] is not None or q["topic"] == "done" for q in asked):
                return
            question = next((q for q in asked if q["answer"] is None), None)  # a crash or a fault left it open
            if question is None:
                if len(asked) >= entry.get("max_questions_per_person", MOST_PER_PERSON):
                    return
                question = self._next(run_id, entry, p, asked, told)
            if question["topic"] != "done":
                self._customers_first(run_id)
            self._put(question)
            if question["topic"] == "done":
                return
            told = self.learn(run_id)  # so that the next question starts from what this answer told us

    def _customers_first(self, run_id: str) -> None:
        """A question can keep the world busy for many seconds, and whatever a waiting person needs from it then waits as well. So it is asked
        when nobody waits, or after a while in any case: in a busy market somebody always waits."""
        until = time.monotonic() + PATIENCE_S
        while not self.closing.is_set() and self._somebody_waits(run_id) and time.monotonic() < until and not self.db.query("SELECT 1 FROM sessions WHERE run_id=? AND stopped=1", (run_id,)):
            self.closing.wait(0.2)
        if self.closing.is_set():
            raise RuntimeError("we are closing; the question stays open and is asked after the restart")

    def _somebody_waits(self, run_id: str) -> bool:
        """A mail without an answer, or news that somebody's answer or order depends on and that is still being worked on."""
        return bool(unanswered(self.db, run_id) or self.db.query(
            "SELECT 1 FROM inbox WHERE run_id=? AND state='queued' AND kind IN ('mail.received', 'inbox.message', 'approval.decided', 'owner.changed')", (run_id,)))

    def _next(self, run_id: str, entry: dict, p: dict, asked: list[dict], told: int = 0) -> dict:
        person, before, names = str(p["id"]), [q["question"] for q in asked], self._names(run_id)
        row = {"run_id": run_id, "id": f"{entry['id']}-{len(asked)}:{person}", "person": person, "n": len(asked)}
        if says_the_same([q["answer"] for q in asked], entry.get("same_answers_end_it", 3)):
            return {**row, "topic": "done", "question": "", "built_by": "entry"}
        # What the world itself says this person can be asked comes first: it was put there to be asked.
        for text in p.get("suggested") or []:
            if isinstance(text, str) and text.count("?") == 1 and len(text) <= MAX_QUESTION and not any(same_question(text, b) for b in before):
                return {**row, "topic": "suggested", "question": text, "built_by": "world"}
        # A model makes a question only when the last answer told us something to go on from. Else the next of our own is as good.
        if not told:
            if ours := self._ours(run_id, entry, person, before, names):
                return {**row, **ours}
            return {**row, "topic": "done", "question": "", "built_by": "entry"}
        try:
            made = self._made(run_id, person, asked)
            if made["done"] and len(asked) >= 2:
                return {**row, "topic": "done", "question": "", "built_by": "discovery"}
            text = " ".join((made.get("question") or "").split())
            why = problem(text, before, names)
            if why is None:
                return {**row, "topic": (made.get("topic") or "other")[:60], "question": text, "built_by": "discovery"}
            log("question_not_used", run_id=run_id, why=why)
        except (ModelError, ContextError) as e:
            log("no_question_made", run_id=run_id, error=str(e)[:200])
        return {**row, **(self._ours(run_id, entry, person, before, names) or {"topic": "done", "question": "", "built_by": "entry"})}

    def _ours(self, run_id: str, entry: dict, person: str, before: list[str], names: list[str]) -> dict | None:
        """The next question of the entry that this person can answer and that no text of this market has answered yet."""
        reg = RunRegistry(self.db, run_id).current()
        stated = [f"{r['text']} {r['quote']}" for r in reg.rule.values() if r.get("quote")] + [x for p in reg.product.values() if p["lineage"].get("run_id") for x in p["limits"]]
        owner = self.db.query("SELECT person FROM owner_person WHERE run_id=?", (run_id,))
        role = "owner" if owner and owner[0][0] == person else "colleague"
        for q in entry["questions"]:
            known = q.get("known_when") and any(re.search(q["known_when"], t) for t in stated)
            if not known and (q.get("of", role) == role or not owner) and problem(q["ask"], before, names) is None:
                return {"topic": q["records"], "question": q["ask"], "built_by": "entry"}
        return None

    def _names(self, run_id: str) -> list[str]:
        return [n for r in self.db.query("SELECT name, company FROM prospects WHERE run_id=?", (run_id,)) for n in r]

    def _made(self, run_id: str, person: str, asked: list[dict]) -> dict:
        reg = RunRegistry(self.db, run_id).current()
        talk = [f"{'To them' if q['person'] == person else 'To a colleague'}: {q['question']} Answer: {json.dumps((q['answer'] or 'none')[:500])}"
                for q in self._asked(run_id) if q["topic"] != "done"]
        lines = {"work.team_talk": talk, "world.settings": self.gateway.unused_settings(run_id)}
        made, _ = self.loader.executor.run(run_id, reg.agent["discovery"], Task(reg, lines=lines), f"ask:{person}")
        return made

    def keep_note(self, con, run_id: str, approval: str, note: str | None) -> None:
        """What the owner wrote beside a decision, on their own approval channel, is a statement of theirs."""
        owner = con.execute("SELECT person FROM owner_person WHERE run_id=? AND approval_channel IS NOT NULL",
                            (run_id,)).fetchone()
        if owner and note and note.strip() and not con.execute(
                "SELECT 1 FROM team_messages WHERE run_id=? AND person=? AND body=?", (run_id, owner[0], note)).fetchone():
            con.execute("INSERT OR IGNORE INTO team_messages (run_id, id, person, body) VALUES (?,?,?,?)",
                        (run_id, f"approval:{approval}", owner[0], note))

    def _source(self, run_id: str, message) -> str:
        """owner:<id> only for the person whom the world marks as the owner, whatever the text says."""
        owner = self.db.query("SELECT person FROM owner_person WHERE run_id=?", (run_id,))
        return f"{'owner' if owner and owner[0][0] == message['person'] else 'person'}:{message['person']}"

    def learn(self, run_id: str) -> int:
        """Turn new answers into rules. Returns how many changed."""
        with self._learning:
            return self._learn(run_id)

    def _learn(self, run_id: str) -> int:
        changed = 0
        for m in self.db.query("SELECT * FROM team_messages WHERE run_id=? AND done=0 ORDER BY rowid", (run_id,)):
            known = self.db.query("SELECT 1 FROM team_messages WHERE run_id=? AND person=? AND body=? AND done=1", (run_id, m["person"], m["body"]))
            if m["body"].strip() and not known:  # the same words from the same person say nothing new
                changed += self.loader.load(run_id, m["body"], self._source(run_id, m))
            with self.db.tx() as con:
                con.execute("UPDATE team_messages SET done=1 WHERE run_id=? AND id=?", (run_id, m["id"]))
        return changed
