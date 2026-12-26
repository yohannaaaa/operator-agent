"""Forgets on request.

What was said is deleted; that it was forgotten, who asked and when, stays (table `forgotten`). Three scopes:

  person    everything about one person: messages, facts, promises, drafts, and what the logs of the run repeat of it.
            Their id and the wish not to be written to stay, or the next look at the market would start all over with them.
  fact      one thing we noted about a person, in every version, also where it stands in the messages.
  business  an answer or a rule that one of the owner's people gave us. Only the owner can ask for this, and never for a
            floor rule: what the repository says comes back into force.

What was already sent to the world, or lies in its CRM, is not ours to delete: the owner is told so."""

from __future__ import annotations

import json
import re

from . import pipeline
from .db import Database
from .log import log, now_iso
from .pipeline import address_hash, is_forgotten
from .rules import FLOOR, enforces

GONE = "[forgotten]"
_ME = r"(?:me|us|my (?:data|details|information|record|messages|e-?mails?|address|name)|(?:the |all |any )*(?:data|details|information|records?|everything|what) (?:that )?you (?:have|hold|keep|know|store)(?: (?:on|about|of) (?:me|us))?)"
FORGET_ME = re.compile(rf"\b(?:forget|delete|erase|wipe|remove)\b(?: all| everything)?(?: of| about)? (?:the |all )*{_ME}\b(?! (?:from|off) (?:your|the|this) (?:mailing |e-?mail |contact )?list)|"
                       r"\bright to (?:be forgotten|erasure)\b|\b(?:droit à l['’]oubli|supprime[zr]? (?:toutes )?mes données|lösch(?:en|t)? (?:sie )?(?:bitte )?(?:alle )?meine daten|"
                       r"borra(?:r|d)? (?:todos )?mis datos|verwijder (?:al )?mijn gegevens)\b", re.I)


def asks_to_be_forgotten(text: str) -> bool:
    """A request, not a question about what we would do, and not a no: what is deleted does not come back."""
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
        found = FORGET_ME.search(sentence)
        before, rest = (sentence[:found.start()], sentence[found.end():]) if found else ("", "")
        if not found or re.search(r"\b(?:not|never|don['’]?t|n['’]t)\b[^,;:]*$", before, re.I) or re.search(r"\b(?:if|when|unless|once|after)\b", f"{before} {rest}", re.I):
            continue
        if not sentence.rstrip().endswith("?") or re.match(r"\W*(?:(?:and|also|so|please|hi|hello)\W+)*(?:can|could|would|will) you\b", sentence, re.I):
            return True
    return False


def _note(con, run_id: str, scope: str, ref: str, source: str, hashed: str | None = None) -> None:
    at = con.execute("SELECT virtual_now FROM sessions WHERE run_id=?", (run_id,)).fetchone()
    newest = con.execute("SELECT COALESCE(MAX(seq), 0) FROM messages WHERE run_id=?", (run_id,)).fetchone()[0]
    con.execute("INSERT INTO forgotten (run_id, scope, ref, address_hash, source, virtual_at, at, upto) VALUES (?,?,?,?,?,?,?,?)",
                (run_id, scope, ref, hashed, source, at and at[0] or now_iso(), now_iso(), newest))


@enforces("R01")
def forget_person(db: Database, run_id: str, person: str, source: str) -> bool:
    """Delete what we know of them. They are opted out with it: we may never write to somebody we were told to forget."""
    with db.tx() as con:
        if is_forgotten(con, run_id, person):
            return False
        p = con.execute("SELECT * FROM prospects WHERE run_id=? AND id=?", (run_id, person)).fetchone()
        if p is None:
            return False
    pipeline.ProspectView(db, run_id, person).opt_out()  # first: from here on nothing goes out to them
    with db.tx() as con:
        me = (run_id, person)
        contacts = con.execute("SELECT channel, address FROM contacts WHERE run_id=? AND prospect_id=?", me).fetchall()
        for c in contacts or [None]:
            _note(con, run_id, "person", person, source, c and address_hash(run_id, c["channel"], c["address"]))
        _note(con, run_id, "person", person, source, address_hash(run_id, "name", f"{p['name']}|{p['company']}"))
        drafts = [r[0] for r in con.execute("SELECT id FROM drafts WHERE run_id=? AND prospect_id=?", me)]
        events = [r[0] for r in con.execute("SELECT id FROM messages WHERE run_id=? AND prospect_id=? AND direction='in'", me)]
        for table in ("facts", "commitments", "attributes", "contacts", "consults", "holds"):  # a booked call and an order stay: they are the business's own record, and name nobody
            if table == "facts":
                con.execute("UPDATE facts SET replaced_by=NULL WHERE run_id=? AND prospect_id=?", me)
            con.execute(f"DELETE FROM {table} WHERE run_id=? AND prospect_id=?", me)
        con.execute("UPDATE messages SET subject=NULL, body=?, reader_json=NULL WHERE run_id=? AND prospect_id=?", (GONE, *me))
        con.execute("UPDATE outcomes SET reason=? WHERE run_id=? AND prospect_id=?", (GONE, *me))
        con.execute("UPDATE drafts SET output_json=?, verdict_json=NULL, fact_ids_json='[]' WHERE run_id=? AND prospect_id=?", (json.dumps({"forgotten": True}), *me))
        con.executemany("UPDATE approvals SET note=NULL WHERE draft_id=?", [(d,) for d in drafts])
        con.executemany("UPDATE inbox SET payload_json='{\"forgotten\": true}' WHERE source='deliver' AND run_id=? AND dedupe_key=?", [(run_id, e) for e in events])
        con.execute("UPDATE inbox_seen SET words='' WHERE run_id=? AND person=?", me)
        # The key stays, so that a repeat is still the same action. What the action said goes. Unfinished ones are refused by the opt-out.
        con.execute("UPDATE outbox SET args_json=json_object('args', json_object(), 'request', json_object('forgotten', 1)), result_json=CASE WHEN result_json IS NULL THEN NULL ELSE '{}' END,"
                    " state=CASE WHEN state='sent' THEN 'sent' ELSE 'failed' END WHERE run_id=? AND subject IN (?, ?) AND action != 'record_opt_out'", (run_id, f"prospect:{person}", person))
        con.execute("UPDATE escalations SET reason=?||' '||id WHERE run_id=? AND subject=?", (GONE, run_id, f"prospect:{person}"))
        con.execute("UPDATE traces SET reason=NULL WHERE run_id=? AND substr(thread, 1, ?)=?", (run_id, len(f"{run_id}:{person}:"), f"{run_id}:{person}:"))
        con.executemany("UPDATE traces SET reason=NULL WHERE run_id=? AND trigger=?", [(run_id, e) for e in events])
        con.execute("UPDATE assignments SET reason=? WHERE run_id=? AND prospect_id=?", (GONE, *me))
        con.execute("UPDATE prospects SET referred_by=NULL WHERE run_id=? AND referred_by=?", me)
        con.execute("UPDATE prospects SET name=?, role=NULL WHERE run_id=? AND id=?", (GONE, *me))
        for words in {p["name"], *(c["address"] for c in contacts)}:  # what others' records, the owner's answers or examples say of them
            for table, column in (("team_messages", "body"), ("team_questions", "question"), ("examples", "ours"), ("examples", "theirs"), ("escalations", "reason"), ("facts", "value"),
                                  ("outbox", "args_json"), ("traces", "reason"), ("assignments", "reason")):
                con.execute(f"UPDATE OR IGNORE {table} SET {column}=replace({column}, ?, ?) WHERE run_id=? AND instr({column}, ?)>0", (words, GONE, run_id, words))
        for table in ("checkpoints", "writes"):  # LangGraph's own copy of each message under way
            if con.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
                start = f"{run_id}:{person}:"
                con.execute(f"DELETE FROM {table} WHERE substr(thread_id, 1, ?)=?", (len(start), start))
    log("forgotten", run_id=run_id, scope="person", ref=person, source=source)
    return True


def forget_fact(db: Database, run_id: str, person: str, key: str, source: str) -> bool:
    """Delete one noted thing. Read again from an older message it does not come back; said anew it may."""
    with db.tx() as con:
        rows = con.execute("SELECT * FROM facts WHERE run_id=? AND prospect_id=? AND key=?", (run_id, person, key)).fetchall()
        if not rows:
            return False
        _note(con, run_id, "fact", f"{person}/{key}", source)
        con.execute("UPDATE facts SET replaced_by=NULL WHERE run_id=? AND prospect_id=? AND key=?", (run_id, person, key))
        con.execute("DELETE FROM facts WHERE run_id=? AND prospect_id=? AND key=?", (run_id, person, key))
        for value in {r["value"].strip() for r in rows if len(r["value"].strip()) > 1}:
            word = re.compile(rf"(?<!\w){re.escape(value)}(?!\w)", re.I)
            for m in con.execute("SELECT seq, subject, body, reader_json FROM messages WHERE run_id=? AND prospect_id=?", (run_id, person)).fetchall():
                read = json.loads(m["reader_json"]) if m["reader_json"] else None
                if read:
                    read["facts"] = [f for f in read.get("facts", []) if f.get("key") != key]
                con.execute("UPDATE messages SET subject=?, body=?, reader_json=? WHERE seq=?",
                            (word.sub(GONE, m["subject"]) if m["subject"] else None, word.sub(GONE, m["body"]), word.sub(GONE, json.dumps(read)) if read else None, m["seq"]))
    log("forgotten", run_id=run_id, scope="fact", ref=f"{person}/{key}", source=source)
    return True


def forget_business(db: Database, run_id: str, kind: str, entry_id: str, source: str) -> bool:
    """Delete what this run learned under one entry. Only on the owner's word: without a rule more would be allowed."""
    owner = db.query("SELECT person FROM owner_person WHERE run_id=?", (run_id,))
    if not (owner and source == f"owner:{owner[0][0]}"):
        raise PermissionError("only the owner can have a rule or an entry forgotten")
    if kind == "rule" and entry_id in FLOOR:
        raise PermissionError(f"{entry_id} is a floor rule")
    with db.tx() as con:
        rows = con.execute("SELECT source, body_json FROM registry_versions WHERE run_id=? AND kind=? AND entry_id=? AND source!='repo'", (run_id, kind, entry_id)).fetchall()
        if not rows:
            return False
        _note(con, run_id, "business", f"{kind}/{entry_id}", source)
        con.execute("DELETE FROM registry_versions WHERE run_id=? AND kind=? AND entry_id=? AND source!='repo'", (run_id, kind, entry_id))
        for r in rows:  # and the sentence it was made from
            quote = json.loads(r["body_json"]).get("quote")
            if quote:
                con.execute("UPDATE team_messages SET body=replace(body, ?, ?), done=1 WHERE run_id=?", (quote, GONE, run_id))
    log("forgotten", run_id=run_id, scope="business", ref=f"{kind}/{entry_id}", source=source)
    return True
