"""The only code that reads from or writes to the world.

Our code asks for an *intent* (INTENTS). A binding entry in the registry says which of the world's
tools carries it out and what its fields are called. Bindings are checked against the world's own
tools/list; an intent without a valid binding answers `Unavailable`, never a guess.

Every write is an outbox row with a key built here from the business action. The key goes into the
tool's own key argument. A tool without one needs a read-back: before a second try we look whether
the first one happened.

Stop guarantee. `send` checks the stop flag and marks the row in_flight in one transaction, and
`stop` sets the flag in another. SQLite orders them, so after the flag is committed no new write can
begin (impossible by construction). A write that began before the flag may still be on the wire: stop
waits for it (front_door.STOP_DRAIN_S), which lowers that risk but cannot recall a sent request. The
opt-out and the other checks in `send_refusal` work the same way."""

from __future__ import annotations

import hashlib
import json
import random
import re
import sqlite3
import string
import threading
import time
from typing import Callable

import jsonschema

from . import send_check
from .db import Database
from .log import log, now_iso
from .mcp_client import McpClient, McpError
from .pipeline import current_channel, escalate
from .registry import RunRegistry
from .rules import enforces

WORLD_TIMEOUT_S = 8.0  # shorter than the stop drain, so a stop can outwait a write
TRIES = 4
BACKOFF_S = 0.5
DEALS = ("book_call", "create_quote", "place_order")
OWNER_CHANGE_WAITS = "an owner change is not loaded yet"
DECIDED_BEFORE = "the business has changed since this was decided, so it is decided again"

# intent -> (is it a write, our fields going in, our fields coming out). '?' marks an optional field.
# A binding may also be for one channel only: send_message.<channel> is used before send_message.
INTENTS = {
    "list_prospects": (False, set(), {"id", "name", "company", "role?", "contact?", "attribute?"}),
    "list_companies": (False, set(), {"name", "lead_id?", "stage?", "attribute?"}),
    "list_contacts": (False, set(), {"person", "channel", "address"}),
    "list_send_channels": (False, set(), {"id", "channel", "left?"}),    # ours, to write from; left: how many messages it still takes today
    "list_inboxes": (False, set(), {"id", "channel"}),          # ours, where somebody may have written to us
    "read_inbox": (False, {"from_channel?", "since_ms?"}, {"messages"}),
    "list_approval_channels": (False, set(), {"id", "channel", "person?"}),  # where the owner decides
    "send_message": (True, {"channel", "to?", "person?", "from_channel?", "subject?", "body", "evidence?"}, set()),
    "request_approval": (True, {"title", "body", "lead_id?", "approval_channel?", "amount_cents?"}, {"approval_id"}),
    "get_approval": (False, {"approval_id"}, {"decision", "note?", "text?"}),
    "tell_owner": (True, {"title", "body", "approval_channel?"}, set()),
    "set_stage": (True, {"lead_id", "stage", "reason"}, set()),
    "record_opt_out": (True, {"person", "reason"}, set()),
    "list_slots": (False, {"owner"}, {"slots"}),
    "book_call": (True, {"lead_id", "slot", "attendees"}, set()),
    "create_quote": (True, {"lead_id", "product", "price_cents", "discount_pct?", "approval?"}, set()),
    # A product may name its own delivery channel: place_order.<channel> is used before place_order.
    "place_order": (True, {"order_id", "lead_id?", "product", "company", "request", "start?", "price_cents", "approval?"}, set()),
    "order_status": (False, {"order_id"}, {"status"}),
    "list_documents": (False, set(), {"id"}),
    "read_document": (False, {"document_id"}, {"text"}),
    "list_team": (False, set(), {"id", "role?", "suggested?"}),  # suggested: questions the world itself says this person can be asked
    "channel_metrics": (False, {"from_channel?"}, {"roi_pct?", "cac_cents?", "spend_cents?"}),
    "list_owner": (False, set(), {"id"}),  # the owner alone, as the world marks them; never their colleagues
    "ask_person": (False, {"person", "question"}, {"answer"}),
}

# (world url, token, tool, args) -> answer
Transport = Callable[[str, str, str, dict], dict]


# An argument of an approval tool that says whom the request is about. It takes the CRM's own id of a prospect and nothing else.
ABOUT_WHOM = re.compile(r"(?:^|_)(?:subject|lead|prospect|account|customer)(?:_id)?$", re.I)


class WriteRefused(Exception):
    """The gateway refused before anything left the process. `later`: it may be allowed soon."""

    def __init__(self, msg: str, later: bool = False):
        super().__init__(msg)
        self.later = later


class Misfit(WriteRefused):
    """The arguments break the tool's own schema, so the call was not made."""


class Unavailable(Exception):
    """The world has no tool bound to this intent, so nothing was done."""


class WriteFailed(Exception):
    """The world refused the write, or its outcome is unknown (`uncertain`)."""

    def __init__(self, msg: str, uncertain: bool, retryable: bool = False):
        super().__init__(msg)
        self.uncertain, self.retryable = uncertain, retryable


class McpTransport:
    """One MCP session per thread and world."""

    def __init__(self):
        self._local = threading.local()

    def client(self, url: str, token: str) -> McpClient:
        if getattr(self._local, "where", None) != (url, token):
            self._local.client, self._local.where = McpClient(url, token, timeout=WORLD_TIMEOUT_S), (url, token)
        return self._local.client

    def __call__(self, url: str, token: str, tool: str, args: dict, timeout_s: float | None = None) -> dict:
        if timeout_s:  # a slow tool gets a connection of its own
            return McpClient(url, token, timeout=timeout_s).call(tool, args)
        return self.client(url, token).call(tool, args)

    def tools(self, url: str, token: str) -> list[dict]:
        return self.client(url, token).list_tools()


def idempotency_key(run_id: str, subject: str, action: str, occurrence: str) -> str:
    return hashlib.sha256(json.dumps([run_id, subject, action, occurrence]).encode()).hexdigest()


@enforces("R10")
def refusal(session: sqlite3.Row | None) -> str | None:
    """Why this session may not write to the world, or None."""
    if session is None:
        return "no such session"
    if session["stopped"]:
        return "the kill switch is engaged"
    if session["superseded"]:
        return "a newer session replaced this one"
    return None


@enforces("R01", "R14", "R17", "R20")
def send_refusal(con: sqlite3.Connection, row: sqlite3.Row, request: dict) -> str | None:
    """Last look before a message leaves, in the transaction that marks it in_flight."""
    prospect = con.execute("SELECT * FROM prospects WHERE run_id=? AND 'prospect:' || id = ?",
                           (row["run_id"], row["subject"])).fetchone()
    if prospect is None or not con.execute(
            "SELECT 1 FROM contacts WHERE run_id=? AND prospect_id=? AND channel=? AND address=?",
            (row["run_id"], prospect["id"], request.get("channel"), request.get("to"))).fetchone():
        return "the recipient is not in the market"
    if prospect["opted_out"]:
        return "this person asked to be left alone"  # on every channel: the opt-out is the person's
    if current_channel(con, row["run_id"], prospect["id"]) not in (None, request["channel"]):
        return "the conversation is on another channel"
    newest = con.execute("SELECT id FROM messages WHERE run_id=? AND prospect_id=? AND direction='in'"
                         " ORDER BY seq DESC LIMIT 1", (row["run_id"], prospect["id"])).fetchone()
    if (newest["id"] if newest else None) != request.get("reply_to"):
        return "a newer reply has arrived"
    if con.execute("SELECT 1 FROM inbox WHERE run_id=? AND kind='owner.changed' AND state='queued'",
                   (row["run_id"],)).fetchone():
        return OWNER_CHANGE_WAITS
    checked = con.execute("SELECT * FROM send_checks WHERE run_id=? AND format=?", (row["run_id"], request.get("format"))).fetchone()
    return held(checked["problem"]) if checked and checked["verdict"] == "bad" else None


def held(problem: str) -> str:
    return f"sending is on hold, because the world's answer to an earlier message reports {problem}"


@enforces("R01")
def deal_refusal(con: sqlite3.Connection, row: sqlite3.Row) -> str | None:
    """Last look before a call is booked, or a quote or an order is made, for someone."""
    prospect = con.execute("SELECT opted_out FROM prospects WHERE run_id=? AND 'prospect:' || id = ?",
                           (row["run_id"], row["subject"])).fetchone()
    if prospect is None:
        return "this person is not in the market"
    if prospect["opted_out"]:
        return "this person asked to be left alone"
    if con.execute("SELECT 1 FROM inbox WHERE run_id=? AND kind='owner.changed' AND state='queued'", (row["run_id"],)).fetchone():
        return OWNER_CHANGE_WAITS
    return None


def plain(error) -> str:
    """What an error says, for a person: the world's own words without the JSON around them."""
    text = str(error)
    for name in ("detail", "message", "error"):
        if found := re.search(rf'"{name}"\s*:\s*"((?:[^"\\]|\\.)+)"', text):
            return found[1][:200]
    return re.sub(r"\{.*", "", text, flags=re.S).strip(" :")[:200] or "no reason given"


def dig(data, path: str):
    """'a.b' inside nested dicts; '' is the whole answer; None when it is not there."""
    for part in path.split(".") if path else []:
        data = data.get(part) if isinstance(data, dict) else None
    return data


def _fill(mapping, fields: dict):
    """Their arguments: '$our_field', '=text with {our_field}' or a constant, at any depth. A field that is
    None is left out."""
    if isinstance(mapping, dict):
        out = {k: _fill(v, fields) for k, v in mapping.items()}
        return {k: v for k, v in out.items() if v is not None}
    if isinstance(mapping, str) and mapping.startswith("$"):
        return fields.get(mapping[1:])
    if isinstance(mapping, str) and mapping.startswith("="):
        return mapping[1:].format(**fields)
    return mapping


def _enum(mapping, schema: dict, ref: str) -> list | None:
    """The enum in their schema at the argument that takes `ref`."""
    if mapping == ref:
        return next((s["enum"] for s in (schema, *schema.get("anyOf", [])) if "enum" in s), None)
    if isinstance(mapping, dict):
        for key, value in mapping.items():
            if (found := _enum(value, schema.get("properties", {}).get(key, {}), ref)) is not None:
                return found
    return None


def _used(mapping) -> set[str]:
    """Our fields that a binding's arguments use."""
    if isinstance(mapping, dict):
        return set().union(*map(_used, mapping.values()))
    if isinstance(mapping, str) and mapping.startswith("$"):
        return {mapping[1:]}
    if isinstance(mapping, str) and mapping.startswith("="):
        return {name for _, name, _, _ in string.Formatter().parse(mapping[1:]) if name}
    return set()


def binding_problems(entry: dict, tools: dict[str, dict]) -> list[str]:
    """Why this binding cannot be used with the world's tools/list."""
    intent, _, channel = entry["id"].partition(".")
    if intent not in INTENTS:
        return [f"unknown intent {intent}"]
    write, fields_in, fields_out = INTENTS[intent]
    if entry["tool"] not in tools:
        return [f"the world has no tool {entry['tool']}"]
    schema = tools[entry["tool"]]
    given = set(entry["args"]) | ({entry["key_arg"]} if "key_arg" in entry else set())
    problems = [f"{entry['tool']} has no argument {a}" for a in sorted(given - set(schema.get("properties", {})))]
    problems += [f"{entry['tool']} needs {a}" for a in sorted(set(schema.get("required", [])) - given)]
    used = _used(entry["args"])
    # A binding for one channel need not say which; a general one that cannot say it would post anywhere.
    needed = {f for f in fields_in if not f.endswith("?")} - ({"channel"} if channel else set())
    if "from_channel" in used:  # our own channel's id says which channel it is
        needed -= {"channel"}
    problems += [f"our field {f} is not passed" for f in sorted(needed - used)]
    problems += [f"unknown field {f}" for f in sorted(used - {f.rstrip("?") for f in fields_in})]
    if intent == "request_approval":
        problems += [f"{a} has to be the prospect's lead_id" for a, v in entry["args"].items() if ABOUT_WHOM.search(a) and v != "$lead_id"]
    if intent == "send_message" and not {"to", "person"} & used:
        problems.append("it does not say to whom")
    read = {f.partition(".")[0] for f in entry.get("result", {})}
    problems += [f"our field {f} is not read" for f in sorted(fields_out - read) if not f.endswith("?")]
    once = entry.get("once_per")  # the tool itself takes one id once, so a repeat with that id is safe
    if once and entry["args"].get(once) != "$order_id":
        problems.append(f"once_per {once}: it does not carry our order id")
    if write and "key_arg" not in entry and not once:
        back = entry.get("read_back")
        if not back:
            problems.append("a write needs key_arg or read_back")
        elif back["tool"] not in tools:
            problems.append(f"the world has no tool {back['tool']}")
    return problems


class WorldGateway:
    def __init__(self, db: Database, transport=None, backoff_s: float = BACKOFF_S):
        self.db, self._transport, self.backoff_s = db, transport or McpTransport(), backoff_s
        self._trial = threading.Lock()

    # ---- bindings ----------------------------------------------------------------------------
    def read_tools(self, run_id: str) -> None:
        """Store the world's tools/list for this run."""
        url, token = self._door(run_id)
        tools = self._retry(lambda: self._transport.tools(url, token))
        with self.db.tx() as con:
            for t in tools:
                con.execute("INSERT OR REPLACE INTO world_tools VALUES (?,?,?,?)",
                            (run_id, t["name"], t.get("description"), json.dumps(t.get("inputSchema") or {})))
        log("world_tools_read", run_id=run_id, tools=sorted(t["name"] for t in tools))

    def unavailable(self, run_id: str) -> dict[str, str]:
        """intent -> why it cannot be used in this run, on any channel."""
        bindings, tools, out = RunRegistry(self.db, run_id).current().binding, self._tools(run_id), {}
        for intent in INTENTS:
            found = {i: binding_problems(e, tools) for i, e in bindings.items() if i.partition(".")[0] == intent}
            if all(found.values()):
                out[intent] = "; ".join(f"{i}: {', '.join(p)}" for i, p in found.items()) or "no binding"
        return out

    def unused_settings(self, run_id: str) -> list[str]:
        """What the world's tools let somebody set and no binding of ours uses. A hint at what an owner here may have rules about."""
        used = {b["tool"] for b in RunRegistry(self.db, run_id).current().binding.values()}
        return [f"{name}: {', '.join(k for k in schema.get('properties', {}) if not re.search('idempot|key$', k))}"
                for name, schema in sorted(self._tools(run_id).items()) if name not in used and schema.get("properties")]

    def can_send(self, run_id: str, channel: str) -> bool:
        try:
            entry = self._binding(run_id, "send_message", channel)
            return not self.on_hold(run_id, channel) and (
                "from_channel" not in _used(entry["args"]) or bool(self._ours_for(run_id, channel)["from_channel"]))
        except Unavailable:
            return False

    def on_hold(self, run_id: str, channel: str) -> str | None:
        """Why no message may be sent on this channel now, after a bad answer to an earlier one."""
        try:
            format_ = send_check.format_of(self._binding(run_id, "send_message", channel))
        except Unavailable:
            return None
        rows = self.db.query("SELECT problem FROM send_checks WHERE run_id=? AND format=? AND verdict='bad'", (run_id, format_))
        return held(rows[0][0]) if rows else None

    def tool_for(self, run_id: str, intent: str, variant: str | None = None) -> str | None:
        try:
            return self._binding(run_id, intent, variant)["tool"]
        except Unavailable:
            return None

    def allowed(self, run_id: str, intent: str, field: str) -> list | None:
        """The values that the tool's own schema allows for one of our fields, or None when it names none."""
        entry = self._binding(run_id, intent)
        return _enum(entry["args"], self._tools(run_id)[entry["tool"]], f"${field}")

    def their_value(self, run_id: str, intent: str, field: str, value, entry: dict | None = None):
        """What the world is told for a value of ours: the value itself when the tool knows it, or else what the
        binding maps it to. None: the tool knows neither, so it must not be sent."""
        entry = entry or self._binding(run_id, intent)
        known = _enum(entry["args"], self._tools(run_id)[entry["tool"]], f"${field}")
        if known is not None and value in known:
            return value
        mapped = entry.get("values_in", {}).get(field, {}).get(value, value)
        return mapped if known is None or mapped in known else None

    def _tools(self, run_id: str) -> dict[str, dict]:
        rows = self.db.query("SELECT name, schema_json FROM world_tools WHERE run_id=?", (run_id,))
        return {r["name"]: json.loads(r["schema_json"]) for r in rows}

    def _binding(self, run_id: str, intent: str, channel: str | None = None) -> dict:
        bindings, tools = RunRegistry(self.db, run_id).current().binding, self._tools(run_id)
        why = "no binding"
        for entry in (bindings.get(f"{intent}.{channel}"), bindings.get(intent)):
            if entry:
                why = "; ".join(binding_problems(entry, tools))
                if not why:
                    return entry
        raise Unavailable(f"{intent}{f' on {channel}' if channel else ''}: {why}")

    def _ours_for(self, run_id: str, channel: str | None) -> dict:
        """Our own channels in this world, for the bindings that need them."""
        found = {r["use"] + "." + r["channel"]: r["id"] for r in
                 self.db.query("SELECT * FROM our_channels WHERE run_id=? ORDER BY rowid DESC", (run_id,))}
        owner = self.db.query("SELECT approval_channel FROM owner_person WHERE run_id=?", (run_id,))
        return {"from_channel": found.get(f"send.{channel}"),
                "approval_channel": (owner and owner[0][0]) or next((v for k, v in found.items() if k.startswith("approvals.")), None)}

    def _door(self, run_id: str) -> tuple[str, str]:
        row = self.db.query("SELECT world_url, operator_token FROM sessions JOIN session_secrets USING (run_id)"
                            " WHERE run_id=?", (run_id,))[0]
        return row["world_url"], row["operator_token"]

    # ---- reads -------------------------------------------------------------------------------
    def read(self, run_id: str, intent: str, variant: str | None = None, **fields):
        """One read. A dict of our fields, or a list of them when the binding names `items`."""
        entry = self._binding(run_id, intent, variant)
        why = refusal(self.db.query("SELECT * FROM sessions WHERE run_id=?", (run_id,))[0])
        if why:
            raise WriteRefused(why)
        url, token = self._door(run_id)
        slow = {"timeout_s": entry["timeout_s"]} if "timeout_s" in entry else {}
        answer = self._retry(lambda: self._transport(url, token, entry["tool"], _fill(entry["args"], fields), **slow))
        if "items" not in entry:
            return _found(intent, entry, answer)
        items = dig(answer, entry["items"])
        if not isinstance(items, list):
            raise McpError(f"{entry['tool']}: no list at '{entry['items']}'")
        return [_ours(entry, found) for item in items if (found := _pick(entry, item)) is not None]

    # ---- writes ------------------------------------------------------------------------------
    def write(self, run_id: str, about: str, intent: str, occurrence: str, reply_to: str | None = None,
              variant: str | None = None, decided: str | None = None, **fields) -> dict:
        """Carry out an intent once, with bounded retries. `about` is what the action is about, such as
        prospect:<id>; it is part of the key. `decided`: the fingerprint of the registry under which it was decided;
        when that is no longer in force, the write does not begin. Returns our fields from the answer."""
        entry = self._binding(run_id, intent, fields.get("channel") or variant)
        for field in entry.get("values_in", {}):
            if fields.get(field) is not None:
                ours, fields[field] = fields[field], self.their_value(run_id, intent, field, fields[field], entry)
                if fields[field] is None:
                    raise Misfit(f"{entry['tool']} does not know the {field} {ours}")
        if intent == "request_approval" and "lead_id" in _used(entry["args"]) and not self.db.query(
                "SELECT 1 FROM prospects WHERE run_id=? AND 'prospect:' || id=? AND lead_id=?", (run_id, about, fields.get("lead_id"))):
            raise Misfit(f"{entry['tool']} takes only the CRM's own id of the prospect it is about, and {fields.get('lead_id') or 'none'} is not that id")
        args = _fill(entry["args"], {**self._ours_for(run_id, fields.get("channel")), **fields})
        takes = self._tools(run_id)[entry["tool"]].get("properties", {})
        if "boost_cents" in takes:
            args["boost_cents"] = 0  # never a paid boost, whatever a binding says
        for name in takes:
            if name != "boost_cents" and re.search(r"boost|promot|ad_?spend|paid", name, re.I) and name in args:
                args[name] = 0
        if "evidence_refs" in takes and args.get("evidence_refs"):  # their ids are lower case; a text may write EV-3
            args["evidence_refs"] = sorted({str(ref).lower() for ref in args["evidence_refs"]})
        if "key_arg" in entry:
            args[entry["key_arg"]] = idempotency_key(run_id, about, intent, occurrence)
        misfit = [e.message[:200] for e in jsonschema.Draft202012Validator(self._tools(run_id)[entry["tool"]]).iter_errors(args)]
        if misfit:  # too long, say. Never cut: the owner would approve, or a person get, half a text.
            raise Misfit(f"{entry['tool']} would not take this: {misfit[0]}")
        back = entry.get("read_back")
        request = {"to": fields.get("to"), "channel": fields.get("channel"), "reply_to": reply_to, "decided": decided, "read_back": back and {
            "tool": back["tool"], "args": _fill(back["args"], fields), "items": back["items"],
            "match": _fill(back["match"], fields)}}
        if intent == "send_message" or "evidence" in entry:  # the first use of a format, or of a tool we mapped in this run, is a trial
            request |= {"format": send_check.format_of(entry), "ours": "\n".join(str(v) for v in fields.values() if isinstance(v, str))}
        key = self.enqueue(run_id, about, intent, occurrence, entry["tool"], args, request)
        for attempt in range(TRIES):
            try:
                return _found(intent, entry, self.send(key))
            except WriteFailed as e:
                if not e.retryable or attempt == TRIES - 1:
                    raise
                self._pause(attempt)

    def attempted(self, run_id: str, subject: str, action: str, occurrence: str) -> bool:
        return bool(self.db.query("SELECT 1 FROM outbox WHERE idempotency_key=? AND attempts>0",
                                  (idempotency_key(run_id, subject, action, occurrence),)))

    def enqueue(self, run_id: str, subject: str, action: str, occurrence: str, tool: str, args: dict,
                request: dict | None = None) -> str:
        """Record the intended write and return its key. The same business action is one row. Its
        text may still change until the first attempt; after that the first text stands. This is
        local, so it is allowed while stopped; the row waits as an open action."""
        key, now = idempotency_key(run_id, subject, action, occurrence), now_iso()
        body = json.dumps({"args": args, "request": request or {}})
        with self.db.tx() as con:
            con.execute(
                "INSERT INTO outbox (idempotency_key, run_id, subject, action, occurrence, tool, args_json,"
                " state, created_at, updated_at) VALUES (?,?,?,?,?,?,?,'pending',?,?)"
                " ON CONFLICT (idempotency_key) DO UPDATE SET args_json=excluded.args_json, tool=excluded.tool"
                " WHERE state='pending' AND attempts=0",
                (key, run_id, subject, action, occurrence, tool, body, now, now))
        return key

    def send(self, key: str) -> dict:
        """One attempt. A row already sent returns its first result. Until the world has taken a message in
        this format, messages go one at a time, so that a wrong format costs one message."""
        trial = self.db.query(
            "SELECT 1 FROM outbox o WHERE idempotency_key=? AND json_extract(args_json, '$.request.format') IS NOT NULL AND NOT EXISTS"
            " (SELECT 1 FROM send_checks c WHERE c.run_id=o.run_id AND c.format=json_extract(o.args_json, '$.request.format'))", (key,))
        if not trial:
            return self._send(key)
        with self._trial:
            return self._send(key)

    def _judged(self, row: sqlite3.Row, format_: str, problem: str | None, answer, holds: bool) -> None:
        """Keep the first answer in a format. `holds`: this one stops all further sending in it."""
        text = json.dumps(answer, ensure_ascii=False)[:2000]
        with self.db.tx() as con:
            first = con.execute("SELECT 1 FROM send_checks WHERE run_id=? AND format=?", (row["run_id"], format_)).fetchone() is None
            if first or holds:
                con.execute("INSERT OR REPLACE INTO send_checks VALUES (?,?,?,?,?,?)",
                            (row["run_id"], format_, "bad" if holds else "good", problem, text, now_iso()))
        if first:
            log("first_send_answer", run_id=row["run_id"], problem=problem, answer=text)
        if holds:
            what = "message" if row["action"] == "send_message" else row["action"].replace("_", " ")
            escalate(self.db, row["run_id"], "sending" if what == "message" else f"tool:{row['action']}", f"stopped: the world's answer to our first {what} reports"
                     f" {problem}. How we use {row['tool']} has to be corrected (registry/world/bindings) before it is used again")

    def _send(self, key: str) -> dict:
        with self.db.tx() as con:
            row = con.execute("SELECT * FROM outbox WHERE idempotency_key=?", (key,)).fetchone()
            if row is None:
                raise WriteRefused("no such outbox row")
            if row["state"] == "sent":
                return json.loads(row["result_json"])
            stored = json.loads(row["args_json"])
            why = refusal(con.execute("SELECT * FROM sessions WHERE run_id=?", (row["run_id"],)).fetchone())
            if why is None and row["state"] in ("in_flight", "failed"):
                why = f"the row is {row['state']}"
            if why is None and row["action"] == "send_message":
                why = send_refusal(con, row, stored["request"])
            if why is None and row["action"] != "send_message" and stored["request"].get("format"):
                bad = con.execute("SELECT problem FROM send_checks WHERE run_id=? AND format=? AND verdict='bad'", (row["run_id"], stored["request"]["format"])).fetchone()
                why = f"{row['tool']} is not used: its answer to our first use reports {bad[0]}" if bad else None
            if why is None and row["action"] in DEALS:
                why = deal_refusal(con, row)
            if why is None and row["attempts"] == 0 and (decided := stored["request"].get("decided")) and (
                    decided != RunRegistry(self.db, row["run_id"]).fingerprint(con)):
                why = DECIDED_BEFORE  # what the world may have already is finished as it was
            if why is None:
                con.execute("UPDATE outbox SET state='in_flight', attempts=attempts+1, updated_at=?"
                            " WHERE idempotency_key=?", (now_iso(), key))
        if why:
            log("world_write_refused", run_id=row["run_id"], action=row["action"], reason=why)
            raise WriteRefused(why, later=why in (OWNER_CHANGE_WAITS, DECIDED_BEFORE))
        url, token = self._door(row["run_id"])
        try:
            result = None
            if row["state"] == "uncertain" and stored["request"].get("read_back"):
                result = self._already_done(url, token, stored["request"]["read_back"])
            if result is None:
                result = self._transport(url, token, row["tool"], stored["args"])
        except McpError as e:
            # A clear refusal of a repeat is final. Had the first try been carried out, the tool would have
            # answered this key with that result (or the read-back would have shown it). A refusal at the door,
            # such as an expired token, says nothing about the first try.
            at_the_door = row["state"] == "uncertain" and e.status in (401, 403, 407, 408, 409)
            state = ("uncertain" if e.outcome_unknown or at_the_door or row["state"] == "uncertain" and e.retryable
                     else "pending" if e.retryable else "failed")
            self._finish(key, state, error=str(e)[:300])
            log("world_write_failed", run_id=row["run_id"], action=row["action"], state=state, status=e.status)
            if state == "failed" and (format_ := stored["request"].get("format")):
                empty = bool(send_check.EMPTY.search(str(e)))
                known = self.db.query("SELECT 1 FROM send_checks WHERE run_id=? AND format=?", (row["run_id"], format_))
                if empty or not known:
                    self._judged(row, format_, f"an error: {str(e)[:150]}", str(e), holds=True)
            raise WriteFailed(str(e), uncertain=state == "uncertain", retryable=e.retryable) from e
        except BaseException as e:
            self._finish(key, "uncertain", error=type(e).__name__)
            raise
        if format_ := stored["request"].get("format"):
            known = self.db.query("SELECT 1 FROM send_checks WHERE run_id=? AND format=?", (row["run_id"], format_))
            found = send_check.problem(result, stored["request"]["ours"])
            what, empty = found or (None, False)
            self._judged(row, format_, what, result, holds=bool(found) and (empty or not known))
            if found:
                self._finish(key, "failed", result=result, error=what)
                raise WriteFailed(f"the answer reports {what}", uncertain=False)
        self._finish(key, "sent", result=result)
        log("world_write_sent", run_id=row["run_id"], action=row["action"], key=key[:12])
        return result

    def _already_done(self, url: str, token: str, back: dict) -> dict | None:
        items = dig(self._transport(url, token, back["tool"], back["args"]), back["items"])
        if not isinstance(items, list):
            raise McpError(f"{back['tool']}: no list at '{back['items']}'", outcome_unknown=True)
        return next((i for i in items if all(dig(i, path) == want for path, want in back["match"].items())), None)

    def _finish(self, key: str, state: str, result: dict | None = None, error: str | None = None) -> None:
        with self.db.tx() as con:
            con.execute("UPDATE outbox SET state=?, result_json=?, error=?, updated_at=? WHERE idempotency_key=?",
                        (state, None if result is None else json.dumps(result), error, now_iso(), key))

    def confirm(self, run_id: str, about: str, intent: str, occurrence: str, seen: dict) -> None:
        """The world itself shows that this write is in place, so it is not tried again."""
        with self.db.tx() as con:
            con.execute("UPDATE outbox SET state='sent', result_json=?, error=NULL, updated_at=? WHERE idempotency_key=? AND state IN"
                        " ('pending', 'uncertain')", (json.dumps(seen), now_iso(), idempotency_key(run_id, about, intent, occurrence)))

    def recover(self) -> int:
        """At start-up: a row left in_flight belonged to a process that died, so its outcome is unknown."""
        with self.db.tx() as con:
            return con.execute("UPDATE outbox SET state='uncertain', updated_at=? WHERE state='in_flight'",
                               (now_iso(),)).rowcount

    # ---- retries -----------------------------------------------------------------------------
    def _pause(self, attempt: int) -> None:
        time.sleep(self.backoff_s * 2 ** attempt * random.uniform(1, 1.5))

    def _retry(self, call):
        for attempt in range(TRIES):
            try:
                return call()
            except McpError as e:
                if not e.retryable or attempt == TRIES - 1:
                    raise
                self._pause(attempt)


def _pick(entry: dict, item: dict) -> dict | None:
    """The item with the parts that `patterns` find in its texts, or None when it is not one we want."""
    for path, pattern in entry.get("where", {}).items():
        if not any(re.search(pattern, str(dig(item, p) or ""), re.I) for p in path.split("|")):
            return None
    for path, pattern in entry.get("patterns", {}).items():
        found = re.search(pattern, str(dig(item, path) or ""))
        if not found:
            return None
        item = {**item, **found.groupdict()}
    return item


BASIS = re.compile(r"bps?(?![a-z])|basis", re.I)  # hundredths of a per cent
DECISIONS = {"approved": r"approved?|accepted|granted|yes|ok(?:ay)?|confirmed", "rejected": r"reject(?:ed)?|declined|denied|refused|no"}


def _walk(value, key: str = ""):
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _walk(v, str(k))
    elif not isinstance(value, list):
        yield key, value


def _lists(value):
    """Every list in an answer that is not itself inside a list."""
    if isinstance(value, list):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _lists(v)


def _found(intent: str, entry: dict, answer: dict) -> dict:
    """Our fields from an answer. A field we need that is not where the binding says is looked for by what it is, when only
    one thing in the answer can be it. Such an answer was often not seen before its first use."""
    out, all_ = _ours(entry, answer), list(_walk(answer))
    needed = {f for f in INTENTS[intent][2] if not f.endswith("?")}
    if "text" in needed and not out.get("text") or "answer" in needed and not out.get("answer"):
        name = "text" if "text" in needed else "answer"
        texts = sorted((v for k, v in all_ if isinstance(v, str) and " " in v.strip()), key=len)
        out[name] = texts[-1] if texts else out.get(name)
    if "approval_id" in needed and not out.get("approval_id"):
        ids = {v for k, v in all_ if re.search(r"(?:^|_)(?:id|ref|no|ticket)$", k, re.I) and isinstance(v, (str, int)) and not isinstance(v, bool)}
        out["approval_id"] = ids.pop() if len(ids) == 1 else None
    if "messages" in needed and not isinstance(out.get("messages"), list):
        lists = [v for v in _lists(answer) if all(isinstance(i, dict) for i in v)]
        full = [v for v in lists if v]
        out["messages"] = full[0] if len(full) == 1 else [] if lists and not full else None
    if "slots" in needed and not isinstance(out.get("slots"), list):
        lists = [v for v in answer.values() if isinstance(v, list)] if isinstance(answer, dict) else []
        out["slots"] = lists[0] if len(lists) == 1 else None
    if intent == "channel_metrics" and out.get("roi_pct") is None:
        found = [(k, v) for k, v in all_ if re.search(r"(?:^|_)roi(?:_|$)|return_on", k, re.I) and type(v) in (int, float)]
        if len(found) == 1 and (unit := BASIS.search(found[0][0]) or re.search(r"pct|percent", found[0][0], re.I)):
            out["roi_pct"] = found[0][1] * (0.01 if BASIS.search(unit[0]) else 1)
    if "decision" in needed:
        def ours(value) -> str | None:
            return next((d for d, words in DECISIONS.items() if isinstance(value, str) and re.fullmatch(words, value.strip(), re.I)), None)
        if out.get("decision") is None:
            said = {ours(v) for k, v in all_} - {None}
            out["decision"] = said.pop() if len(said) == 1 else None
        else:
            out["decision"] = ours(out["decision"]) or out["decision"]
    return out


def _ours(entry: dict, item: dict) -> dict:
    out = {field: dig(item, path) for field, path in entry.get("result", {}).items()}
    for field, factor in entry.get("scale", {}).items():
        out[field] = out[field] * factor if isinstance(out.get(field), (int, float)) else None
    for field, names in entry.get("values", {}).items():
        out[field] = names.get(str(out.get(field)), out.get(field))
    return out
