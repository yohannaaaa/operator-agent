"""Asks the owner's people the discovery questions (registry/discovery/) over the team chat, once per
person and early, and turns what they answer into rules with their source. brief.py decides what an
answer may change: a rule may be added or made stricter, nothing may be loosened."""

from __future__ import annotations

from .brief import BriefLoader
from .db import Database
from .gateway import WorldGateway
from .registry import RunRegistry


class Team:
    def __init__(self, db: Database, gateway: WorldGateway, loader: BriefLoader):
        self.db, self.gateway, self.loader = db, gateway, loader

    def ask(self, run_id: str) -> None:
        """A repeat asks nobody twice: the outbox knows the question."""
        if {"list_team", "ask_team"} & set(self.gateway.unavailable(run_id)):
            return
        reg = RunRegistry(self.db, run_id).current()
        for entry in (d for d in reg.discovery.values() if d["audience"] == "owner_people"):
            questions = entry["questions"]
            size = entry.get("max_questions_per_message", len(questions))
            for person in self.gateway.read(run_id, "list_team"):
                for n in range(0, len(questions), size):
                    lines = "\n".join(f"- {q['ask']}" for q in questions[n:n + size])
                    self.gateway.write(run_id, f"team:{person['id']}", "ask_team", f"{entry['id']}-{n}", to=str(person["id"]),
                                       body=f"Before we write to customers, some questions about how we sell:\n{lines}")

    def listen(self, run_id: str) -> int:
        """Read new answers. Returns how many rules they changed."""
        if {"list_team", "read_team_chat"} & set(self.gateway.unavailable(run_id)):
            return 0
        team = {str(p["id"]) for p in self.gateway.read(run_id, "list_team")}
        chat = self.gateway.read(run_id, "read_team_chat")
        with self.db.tx() as con:
            for m in chat:
                if str(m["from"]) in team and str(m["body"] or "").strip():
                    con.execute("INSERT OR IGNORE INTO team_messages (run_id, id, person, body) VALUES (?,?,?,?)",
                                (run_id, str(m["id"]), str(m["from"]), m["body"]))
        changed = 0
        for m in self.db.query("SELECT * FROM team_messages WHERE run_id=? AND done=0 ORDER BY rowid", (run_id,)):
            changed += self.loader.load(run_id, m["body"], f"person:{m['person']}")
            with self.db.tx() as con:
                con.execute("UPDATE team_messages SET done=1 WHERE run_id=? AND id=?", (run_id, m["id"]))
        return changed
