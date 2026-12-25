"""Asks the owner's people the discovery questions (registry/discovery/), once and early, and turns
their answers into rules with their source. brief.py decides what an answer may change: a rule may be
added or made stricter, nothing may be loosened."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

from .brief import BriefLoader
from .db import Database
from .gateway import WorldGateway
from .registry import RunRegistry

MAX_QUESTION = 480  # characters in one question to a person


def batches(questions: list[str], most: int) -> list[str]:
    out = [[]]
    for q in questions:
        if out[-1] and (len(out[-1]) == most or len(" ".join([*out[-1], q])) > MAX_QUESTION):
            out.append([])
        out[-1].append(q)
    return [" ".join(b) for b in out]


class Team:
    def __init__(self, db: Database, gateway: WorldGateway, loader: BriefLoader):
        self.db, self.gateway, self.loader = db, gateway, loader
        self._learning = threading.Lock()

    def missing(self, run_id: str) -> list[tuple[str, str, str]]:
        """(answer id, person, question) for every question that has no answer yet."""
        if {"list_team", "ask_person"} & set(self.gateway.unavailable(run_id)):
            return []
        asked = {r[0] for r in self.db.query("SELECT id FROM team_messages WHERE run_id=?", (run_id,))}
        out = []
        for entry in RunRegistry(self.db, run_id).current().discovery.values():
            if entry["audience"] == "owner_people":
                texts = batches([q["ask"] for q in entry["questions"]], entry.get("max_questions_per_message", 99))
                out += [(f"{entry['id']}-{n}:{p['id']}", str(p["id"]), text)
                        for p in self.gateway.read(run_id, "list_team") for n, text in enumerate(texts)]
        return [q for q in out if q[0] not in asked]

    def open(self, run_id: str) -> bool:
        """Is there a question to ask, or an answer not yet turned into rules?"""
        return bool(self.db.query("SELECT 1 FROM team_messages WHERE run_id=? AND done=0", (run_id,))
                    or self.missing(run_id))

    def ask(self, run_id: str) -> None:
        def one(question: tuple[str, str, str]) -> None:
            key, person, text = question
            answer = self.gateway.read(run_id, "ask_person", person=person, question=text)["answer"]
            with self.db.tx() as con:
                con.execute("INSERT OR IGNORE INTO team_messages (run_id, id, person, body) VALUES (?,?,?,?)",
                            (run_id, key, person, str(answer or "")))

        with ThreadPoolExecutor(3, "team") as pool:
            list(pool.map(one, self.missing(run_id)))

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
            if m["body"].strip():
                changed += self.loader.load(run_id, m["body"], self._source(run_id, m))
            with self.db.tx() as con:
                con.execute("UPDATE team_messages SET done=1 WHERE run_id=? AND id=?", (run_id, m["id"]))
        return changed
