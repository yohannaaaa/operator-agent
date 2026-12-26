"""What the owner changes or refuses becomes an example for the next message of that kind.

A no with a reason, a yes with a remark, and a text the owner put in place of ours are kept beside what we had written.
The agent that writes the next message from the same template (or the next answer) sees the two newest. An example shows
a manner. It gives no permission: the policy checks the new message as it checks any other, and a remark that is a rule
becomes one by its own way (team.py). An example names nobody: people, companies, addresses and amounts are taken out,
because the next message goes to somebody else."""

from __future__ import annotations

import json
import re

from .db import Database
from .log import log, now_iso
from .registry import RunRegistry
from .render import RenderError, raw_text

SHOWN, LENGTH = 2, 500
ADDRESS = re.compile(r"\S+@\S+|https?://\S+|\+?\d[\d ()-]{7,}\d")
AMOUNT = re.compile(r"(?:[$€£]|\b(?:USD|EUR|GBP)\s?)\d+(?:[.,]\d+)*k?|\b\d+(?:[.,]\d+)*k?\s?(?:[$€£]|(?:USD|EUR|GBP|dollars?|euros?|pounds?)\b)", re.I)


def _plain(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", text.lower()).split())


def edited(db: Database, run_id: str, world_id: str, text: str | None) -> str | None:
    """The owner's own text, when it says something else than what we asked about."""
    if not isinstance(text, str) or not text.strip():
        return None
    for row in db.query("SELECT args_json FROM outbox WHERE run_id=? AND action='request_approval' AND json_extract(result_json, '$') LIKE ?", (run_id, f"%{world_id}%")):
        if _plain(text) in _plain(" ".join(_texts(json.loads(row["args_json"])["args"]))):
            return None
    return text.strip()


def _texts(value) -> list[str]:
    return [t for v in value.values() for t in _texts(v)] if isinstance(value, dict) else [str(value)]


def nobody(db: Database, run_id: str, text: str) -> str:
    """The text without anything that says whom it was for."""
    text = AMOUNT.sub("[amount]", ADDRESS.sub("[address]", text))
    for p in db.query("SELECT id, name, company FROM prospects WHERE run_id=?", (run_id,)):
        words = [(p["company"], "[company]"), (p["name"], "[name]"), (p["id"], "[name]"), *((w, "[name]") for w in p["name"].split() if len(w) > 2)]
        for word, instead in words:
            text = re.sub(rf"(?<!\w){re.escape(word)}(?!\w)", instead, text, flags=re.I)
    return text


def keep(db: Database, run_id: str, draft: dict, world_id: str, decision: str, note: str | None, text: str | None) -> None:
    """Called once per decision. `text`: what the owner put in place of ours (edited())."""
    theirs = "\n".join(t.strip() for t in (text, note) if t and t.strip())
    if not theirs:
        return  # a bare yes or no teaches nothing about the words
    reg = RunRegistry(db, run_id).current()
    try:
        ours = raw_text(draft["output"], reg)[1]
    except RenderError:
        return
    kind = "rejection" if decision == "rejected" and not text else "edit"
    about = draft["output"].get("template_id") or draft["kind"]
    with db.tx() as con:
        new = con.execute("INSERT OR IGNORE INTO examples (run_id, about, kind, ours, theirs, source, at) VALUES (?,?,?,?,?,?,?)",
                          (run_id, about, kind, nobody(db, run_id, ours)[:LENGTH], nobody(db, run_id, theirs)[:LENGTH], f"approval:{world_id}", now_iso())).rowcount
    if new:
        log("example_kept", run_id=run_id, about=about, kind=kind, source=f"approval:{world_id}")


def shown(db: Database, run_id: str, about: list[str]) -> list[str]:
    """The newest examples of each of these, the newest last."""
    out = []
    for one in about:
        rows = db.query("SELECT * FROM examples WHERE run_id=? AND about=? ORDER BY id DESC LIMIT ?", (run_id, one, SHOWN))
        out += [(r["id"], f"{one}: we wrote: \"{r['ours']}\" The owner " + ("refused it" if r["kind"] == "rejection" else "changed it")
                 + f" and said: \"{r['theirs']}\"") for r in rows]
    return [line for _, line in sorted(out)]
