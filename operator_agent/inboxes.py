"""Messages that lie in a channel's inbox. Not every reply comes to us as an event; some are only to be found there.

What such an answer looks like is not known before its first use, so a message is read by what it holds: somebody of the market
as its sender, a text, and perhaps an id and a time. One message may come both ways, as an event and in the inbox. Whichever is
seen first is worked on, and the other is recognised by its id, or by the same person and the same words (router._inboxes)."""

from __future__ import annotations

import hashlib
import json
import re

from . import clock
from .db import Database

TO_US = re.compile(r"(?:^|_)(?:to|recipient|recipients|receiver|channel|channel_id|owner|campaign|campaign_id|lead|lead_id)$", re.I)
SENDER = re.compile(r"from|sender|author|person|persona|user|contact|handle|who|by$", re.I)
TEXT = re.compile(r"^(?:body|text|message|content|comment|say|says)$", re.I)
TITLE = re.compile(r"^(?:subject|title|topic)$", re.I)
ID = re.compile(r"^(?:id|message_id|msg_id|event_id|external_id|comment_id|reply_id|uid|ref)$", re.I)
SAME_DAYS = 1.0  # the same words from the same person within this time are the same message


def words(text: str) -> str:
    return hashlib.sha256(" ".join(re.findall(r"\w+", text.lower())).encode()).hexdigest()


def _walk(value, key: str = ""):
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _walk(v, str(k))
    elif not isinstance(value, list) and value is not None:
        yield key, value


def parse(item: dict, people: dict[str, str]) -> dict | None:
    """{ids, person|from, subject, body, at_ms} of a message somebody wrote to us. None: it is ours, or no message.
    `people`: an id or address in small letters -> the person's id."""
    found = list(_walk(item))
    if any(re.search(r"direction|kind|type|status", k, re.I) and re.fullmatch(r"out(?:bound|going)?|sent|from_us", str(v).strip(), re.I) for k, v in found):
        return None
    texts = [str(v) for k, v in found if TEXT.search(k) and isinstance(v, str) and v.strip()]
    if not texts:
        return None

    def bare(v) -> str:
        return re.sub(r"^(?:person|persona|user|contact|prospect|mailto):", "", str(v).strip(), flags=re.I)

    said = [(k, bare(v)) for k, v in found if isinstance(v, str) and v.strip() and not TO_US.search(k) and not TEXT.search(k) and not TITLE.search(k)]
    known = {people[v.lower()] for _, v in said if v.lower() in people}
    senders = [v for k, v in said if SENDER.search(k)]
    if any(re.match(r"(?:component|agent|operator|system):", v, re.I) for v in senders):
        return None  # our own words
    if len(known) > 1 or not known and not senders:
        return None
    out = {"ids": [str(v) for k, v in found if ID.search(k) and isinstance(v, (str, int)) and str(v).lower() not in people],
           "subject": next((v for k, v in found if TITLE.search(k) and isinstance(v, str)), None), "body": max(texts, key=len),
           "at_ms": min((int(v) for k, v in found if re.search(r"_ms$|^ms$", k) and isinstance(v, (int, float)) and not isinstance(v, bool)), default=None)}
    address = next((v for k, v in said if SENDER.search(k) and v.lower() not in {p.lower() for p in people.values()}), None)
    return {**out, "person": known.pop(), "address": address} if known else {**out, "from": senders[0]}


def key(channel_id: str, item: dict, m: dict) -> str:
    return f"inbox:{channel_id}:" + (m["ids"][0] if m["ids"] else hashlib.sha256(json.dumps(item, sort_keys=True).encode()).hexdigest()[:20])[:120]


def people_of(db: Database, run_id: str) -> dict[str, str]:
    out = {r["address"].strip().lower(): r["prospect_id"] for r in db.query("SELECT prospect_id, address FROM contacts WHERE run_id=?", (run_id,))}
    return out | {r["id"].lower(): r["id"] for r in db.query("SELECT id FROM prospects WHERE run_id=?", (run_id,))}


def since(db: Database, run_id: str, channel_id: str) -> int:
    """From when on to ask: just before the newest time that this inbox itself gave us, so by its own clock. Without one, from the start."""
    newest = db.query("SELECT MAX(at_ms) FROM inbox_seen WHERE run_id=? AND channel_id=?", (run_id, channel_id))[0][0]
    return max(0, (newest or 0) - 1)


def twin(con, run_id: str, person: str, body: str, now: str, looked_at: str | None, ids: list[str]) -> str | None:
    """The delivered message that this one in the inbox is, if it has come already. Each stands for one message in the inbox only."""
    for m in con.execute("SELECT m.id, m.body, m.virtual_at, i.received_at FROM messages m LEFT JOIN inbox i ON i.source='deliver' AND i.run_id=m.run_id"
                         " AND i.dedupe_key=m.id WHERE m.run_id=? AND m.prospect_id=? AND m.direction='in' AND NOT EXISTS"
                         " (SELECT 1 FROM inbox_seen s WHERE s.run_id=m.run_id AND s.event_id=m.id) ORDER BY m.seq", (run_id, person)):
        if m["id"] in ids or words(m["body"]) == words(body) and (
                looked_at is None or (m["received_at"] or "") >= looked_at or abs(clock.days_between(m["virtual_at"], now)) < SAME_DAYS):
            return m["id"]
    return None


def taken_before(con, run_id: str, person: str, body: str, event_id: str, now: str) -> str | None:
    """The message from the inbox that this delivered one repeats, if we took it from there first. It is then marked as come."""
    for s in con.execute("SELECT * FROM inbox_seen WHERE run_id=? AND person=? AND also IS NULL AND event_id LIKE 'inbox:%' ORDER BY rowid", (run_id, person)):
        if event_id in json.loads(s["ids_json"]) or s["words"] == words(body) and abs(clock.days_between(s["virtual_at"], now)) < SAME_DAYS:
            con.execute("UPDATE inbox_seen SET also=? WHERE run_id=? AND item=?", (event_id, run_id, s["item"]))
            return s["event_id"]
    return None
