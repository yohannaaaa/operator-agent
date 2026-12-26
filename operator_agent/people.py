"""Who can be asked something, from the world's own list of people. An id is only ever taken from that list: when a rule names somebody
who is not in it, by id, name or role, nobody is made up and the owner is asked."""

from __future__ import annotations

import re

from .db import Database
from .gateway import WorldGateway

SAME = {"operations": "ops", "operational": "ops", "operation": "ops", "financial": "finance", "engineering": "eng", "engineer": "eng", "director": "head", "manager": "lead",
        "development": "dev", "developer": "dev", "legal": "legal", "vice": "vp"}
SAYS_NOTHING = {"owner", "practice", "persona", "person", "p", "team", "staff", "the", "a", "of", "and", "our", "s"}
TOO_GENERAL = {"colleague", "internal", "employee", "lead", "head", "member", "user", "vp", "chief", "officer", "manager", "founder"}  # alone, such a word names nobody
LIKE_AN_ID = re.compile(r"\b[a-z]+(?:[_-][a-z0-9]+)*_[a-z0-9_]+\b")


def _words(text: str) -> list[str]:
    return [SAME.get(w, w) for w in re.findall(r"[a-z]+", (text or "").lower()) if w not in SAYS_NOTHING]


def staff(db: Database, gateway: WorldGateway, run_id: str) -> list[dict]:
    """The owner and their colleagues: whom the world marks so, and whoever is listed at the owner's own company. Never a prospect."""
    out = {str(p["id"]): dict(p) for p in gateway.read(run_id, "list_team")}
    listed = [] if "list_prospects" in gateway.unavailable(run_id) else gateway.read(run_id, "list_prospects")
    known = {str(p["id"]): p for p in listed}
    owner = db.query("SELECT person FROM owner_person WHERE run_id=?", (run_id,))
    home = str((known.get(owner[0][0]) or {}).get("company") or "").strip().lower() if owner else ""
    for i, p in known.items():
        if i in out:
            out[i] |= {"name": p.get("name"), "title": p.get("role")}
        elif home and str(p.get("company") or "").strip().lower() == home:
            out[i] = {"id": i, "name": p.get("name"), "title": p.get("role")}
    prospects = {r[0] for r in db.query("SELECT id FROM prospects WHERE run_id=?", (run_id,))}
    return [p for i, p in out.items() if i not in prospects]


def named_in(text: str, people: list[dict]) -> tuple[list[str], list[str]]:
    """(the ids of those a text names, the names that look like an id and fit nobody)."""
    words, found, fits = _words(text), [], set()

    def stands(key: list[str], where: list[str]) -> bool:
        n = len(key)
        return bool(set(key) - TOO_GENERAL) and any(set(key) <= set(where[i:i + n]) for i in range(len(where) - n + 1))

    ids = set(LIKE_AN_ID.findall(text))
    for p in people:
        pid, name = str(p["id"]), p.get("name") or ""
        by_id = re.search(rf"(?<![\w-]){re.escape(pid)}(?![\w-])", text)
        by_name = name and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text, re.I)
        keys = [_words(p.get(k)) for k in ("title", "role", "id")]
        if by_id or by_name or any(stands(k, words) for k in keys):
            found.append(pid)
            fits |= {i for i in ids if i == pid or any(stands(k, _words(i)) or stands(_words(i), k) for k in keys)}
    return found, sorted(ids - fits)
