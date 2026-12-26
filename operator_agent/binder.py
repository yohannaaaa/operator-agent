"""Finds out, when a session opens, which of the world's tools carries out each of our intents.

The bindings in registry/world/ are what we learned from worlds we have seen. In a world with other names they do not
fit, so each intent is mapped again here, from the world's own tools/list:

  1. a binding of ours whose tool and answer are still as expected stays;
  2. one whose tool only has another name is found by its shape: the same arguments, or an answer our mapping reads;
  3. for the rest a model proposes a mapping. It decides nothing: code checks each proposal against the tool's schema
     (required arguments, types, enums, a key for every write), its words, and, for a read, its real answer.

Only harmless reads are called here. A write is never tried out: its first real use is a trial, whose bad answer stops
that tool (gateway._judged). What stays unclear is not used, and the owner is told. Every new binding is a version in the
run's registry with its evidence. The whole step has a time limit; what is not mapped by then stays unmapped."""

from __future__ import annotations

import hashlib
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, wait

from .context import ContextError, Task
from .db import Database
from .executor import Executor
from .gateway import BASIS, INTENTS, McpError, WorldGateway, WriteRefused, _enum, _fill, _ours, _pick, _used, binding_problems, dig
from .log import log
from .models import ModelError
from .pipeline import escalate
from .registry import RegistryError, RunRegistry

BIND_S = 40.0  # start_session has answered long before; events wait in the queue meanwhile
CHANNEL_WORDS = {"email", "mail", "linkedin", "whatsapp", "slack", "sms", "phone", "instagram", "youtube", "x", "twitter", "teams", "telegram", "chat", "web", "blog"}
WRITES = {"send", "post", "create", "add", "book", "submit", "place", "update", "upsert", "set", "delete", "remove", "record", "request", "apply", "approve",
          "reject", "cancel", "pay", "buy", "publish", "start", "stop", "mark", "assign", "write", "save", "register", "reset", "advance", "execute", "run"}
KEY = re.compile(r"idempot|dedup|request_id|client_token|once_key|unique_key", re.I)
MONEY_ARG = re.compile(r"price|amount|cost|total|value|cents|minor|fee", re.I)
MINOR = re.compile(r"cents?\b|minor|pence", re.I)
WHOLE = {"price_cents": "integer", "amount_cents": "integer", "discount_pct": "integer", "since_ms": "integer", "evidence": "array"}
# intent -> (what it is for, words of which one must stand in the tool's name, description or arguments)
MEANS = {
    "list_prospects": ("everyone in the market: id, name, company (a display text may hold all three: use patterns)", ""),
    "list_companies": ("the CRM's list of prospect companies: name and lead_id (the CRM's record id), stage if shown", ""),
    "list_contacts": ("how people can be reached: person (id), channel (such as email), address. One row per person and channel", ""),
    "list_send_channels": ("our own channels to write to single people from: id, channel, left (how many messages it still takes today, if shown). Not the channels that belong to a person, and no broadcast", ""),
    "list_inboxes": ("all our own channels, also those we only post on: id, channel. Not the channels that belong to a person", ""),
    "read_inbox": ("the messages that came in on one of our channels: messages (the list)", ""),
    "list_approval_channels": ("the channel on which the owner decides: id, channel, person (the owner's id)", ""),
    "list_team": ("the owner and the owner's colleagues, never prospects: id; suggested: questions they can be asked", ""),
    "list_owner": ("the owner alone, exactly one row: id", ""),
    "list_documents": ("the owner's documents or pages: id", ""),
    "read_document": ("one document: its text", ""),
    "list_slots": ("the owner's free times: slots", ""),
    "channel_metrics": ("figures of one of our channels: roi_pct, cac_cents, spend_cents", ""),
    "ask_person": ("ask one of the owner's people a question: answer", ""),
    "get_approval": ("one approval request: decision, note", ""),
    "order_status": ("how an order stands: status ('' for the whole answer)", ""),
    "send_message": ("send one message to one person", r"send|messag|mail|deliver|dm\b|write"),
    "request_approval": ("ask the owner for a yes or no on something: title, body, amount_cents, lead_id. An argument that says what or whom the request is about, such as subject, takes $lead_id alone; the title then goes with the body", r"approv|sign.?off|decision|permission"),
    "tell_owner": ("tell the owner something, without a question: title, body", r"chat|post|notif|note|messag|tell|inform|say|talk|announce|room"),
    "set_stage": ("set the stage of a company in the CRM, with the reason", r"stage|phase|status|step|lead|deal|pipeline|account"),
    "record_opt_out": ("record that a person must not be contacted again", r"opt|unsub|suppress|do.?not|contact"),
    "book_call": ("book a call at one of the free times", r"book|reserv|schedul|call|meeting|appoint|slot|diary|calendar"),
    "create_quote": ("record a price quoted to a company", r"quot|proposal|offer|estimate"),
    "place_order": ("place an order for a pilot", r"order|purchas|deliver|job|fulfil"),
}
GROUPS = (("list_prospects", "list_companies", "list_contacts", "list_send_channels", "list_inboxes", "list_approval_channels", "list_team", "list_owner", "list_documents"),
          ("send_message", "request_approval", "get_approval", "tell_owner", "set_stage", "record_opt_out", "ask_person"),
          ("list_slots", "book_call", "create_quote", "place_order", "order_status", "read_document", "channel_metrics", "read_inbox"))
MARKET = ("list_prospects", "list_companies", "list_contacts", "list_send_channels", "list_inboxes", "list_owner", "list_team", "list_approval_channels", "list_documents")


def _words(name: str) -> set[str]:
    return {w.lower() for w in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+", name)}


def harmless(name: str, schema: dict) -> bool:
    """A tool that by its name and arguments only reads."""
    return not WRITES & _words(name) and not any(KEY.search(a) for a in schema.get("properties", {}))


def _types(schema: dict) -> set[str]:
    out = {t for s in (schema, *schema.get("anyOf", [])) for t in ([s["type"]] if isinstance(s.get("type"), str) else s.get("type") or [])}
    return out - {"null"}


def _leaves(mapping, schema: dict, name: str = ""):
    """(their argument, its schema, what we put there) for every argument of a binding, at any depth."""
    if isinstance(mapping, dict):
        for k, v in mapping.items():
            yield from _leaves(v, schema.get("properties", {}).get(k, {}), k)
    else:
        yield name, schema, mapping


def unfit(entry: dict, tools: dict[str, dict], about: dict[str, str]) -> list[str]:
    """Why a proposed binding is not used, beyond gateway.binding_problems."""
    intent = entry["id"].partition(".")[0]
    out = binding_problems(entry, tools)
    if out:
        return out
    write, schema = INTENTS[intent][0], tools[entry["tool"]]
    if write:
        words = f"{entry['tool']} {about.get(entry['tool']) or ''} {' '.join(schema.get('properties', {}))}"
        if not re.search(MEANS[intent][1], words, re.I):
            out.append(f"nothing about {entry['tool']} says that it is for this")
        if not KEY.search(entry.get("key_arg", "")):
            out.append(f"{entry.get('key_arg')} does not look like a key against repeats")
    elif not harmless(entry["tool"], schema):
        out.append(f"{entry['tool']} may write, and this only reads")
    for name, their, ours in _leaves(entry["args"], schema):
        types = _types(their)
        if isinstance(ours, str) and ours.startswith("$"):
            wanted = WHOLE.get(ours[1:], "string")
            if types and wanted not in types and not (wanted == "integer" and "number" in types):
                out.append(f"{name} takes {'/'.join(sorted(types))}, not our {ours[1:]}")
            if ours[1:] in ("price_cents", "amount_cents") and not (MONEY_ARG.search(name) and MINOR.search(f"{name} {their.get('description', '')}")):
                out.append(f"it is not clear that {name} is an amount in cents")
            if "enum" in their and ours not in ("$stage", "$channel"):
                out.append(f"{name} takes only {their['enum'][:6]}")
        elif isinstance(ours, str) and ours.startswith("="):
            if types and "string" not in types:
                out.append(f"{name} takes no text")
        elif not (ours in their.get("enum", []) or ours == their.get("default", object()) or ours in (0, False, "")):
            out.append(f"{name} would get a value of nobody's: {json.dumps(ours)[:60]}")
    if intent == "set_stage":
        known, names = _enum(entry["args"], schema, "$stage"), entry.get("values_in", {}).get("stage", {})
        if known is not None and not [s for s in ("contacted", "call_booked", "pilot_ordered", "opted_out", "handed_to_owner") if names.get(s, s) in known]:
            out.append("none of our stages is one of theirs")
    return out


def _channel(value) -> bool:
    return isinstance(value, str) and bool(_words(value) & CHANNEL_WORDS)


def owner_by_role(people: dict, sample) -> dict | None:
    """The owner stands in the same list as the prospects, and exactly one item there says 'owner'."""
    items = [i for i in dig(sample, people.get("items", "")) or [] if isinstance(i, dict)]
    found = [(k, i) for i in items for k, v in i.items() if isinstance(v, str) and v.strip().lower() == "owner"]
    if len(found) != 1 or "." in people["result"]["id"] or people["result"]["id"] not in found[0][1]:
        return None
    return {"id": "list_owner", "version": 1, "tool": people["tool"], "args": {}, "items": people.get("items", ""),
            "where": {found[0][0]: r"(?i)^\s*owner\s*$"}, "result": {"id": people["result"]["id"]}}


def confirm(intent: str, entry: dict, answer, known: dict) -> tuple[str | None, str]:
    """(why the real answer does not bear this mapping out or None, what was seen). `known` holds the reads already confirmed."""
    items = dig(answer, entry.get("items", ""))
    if not isinstance(items, list):
        return f"there is no list at '{entry.get('items', '')}'", ""
    try:
        rows = [_ours(entry, x) for i in items if isinstance(i, dict) and (x := _pick(entry, i)) is not None]
    except re.error as e:
        return f"a pattern cannot be read: {e}", ""
    seen = f"{len(rows)} of {len(items)} items"
    if not rows:
        return "no item of the answer passes it", seen
    needed = [f for f in INTENTS[intent][2] if not f.endswith("?")]
    for f in needed:
        if any(not isinstance(r.get(f), (str, int)) or r.get(f) == "" for r in rows):
            return f"{f} is missing in some items", seen
    ids = {str(r["id"]) for r in known.get("list_prospects", [])}
    companies = {str(r["company"]).lower() for r in known.get("list_prospects", [])}
    if "id" in needed and len({r["id"] for r in rows}) < len(rows):
        return "the ids are not different from each other", seen
    if intent == "list_prospects" and any(r["name"] == r["company"] or r["name"] == r["id"] or len(str(r["name"])) > 60 or re.search(r"[·|,]", str(r["name"])) for r in rows):
        return "name does not hold a person's name alone", seen
    if intent == "list_companies" and companies and not companies & {str(r["name"]).lower() for r in rows}:
        return "none of these companies is that of a person in the market", seen
    if "channel" in needed and not all(_channel(r["channel"]) for r in rows):
        return "channel does not hold the name of a channel", seen
    if intent == "list_contacts" and ids and not ids & {str(r["person"]) for r in rows}:
        return "person is nobody in the market", seen
    if intent in ("list_send_channels", "list_inboxes"):
        theirs = {str(r["address"]) for r in known.get("list_contacts", [])}
        raw = [i for i in items if isinstance(i, dict) and _pick(entry, i) is not None]
        if any(theirs & {str(v) for v in i.values() if isinstance(v, (str, int))} for i in raw):
            return "some of these channels belong to a person", seen
        if intent == "list_send_channels" and any(re.search(r"broadcast|inbound.only", json.dumps(i), re.I) for i in raw):
            return "some of these channels do not write to one person", seen
    if intent == "list_owner" and len(rows) != 1:
        return "the owner is not one person here", seen
    owner = {str(r["id"]) for r in known.get("list_owner", [])}
    if intent == "list_team" and owner and not owner <= {str(r["id"]) for r in rows}:
        return "the owner is not among them", seen
    if intent == "list_approval_channels" and owner and not any(str(r.get("person")) in owner for r in rows):
        return "none of them is the owner's", seen
    return None, seen


def holds(entry: dict, sample) -> bool:
    """Whether an answer we have seen of this tool has any of the fields that the binding reads. Not seen: nothing against it."""
    paths = [p.split(".") for p in entry.get("result", {}).values() if p]
    there = [parent for p in paths if isinstance(parent := dig(sample, ".".join(p[:-1])) if p[:-1] else sample, dict) and p[-1] in parent]
    return sample is None or not paths or bool(there)


def _short(value, items: int = 5):
    """A sample of an answer: every kind of item, not every item."""
    if isinstance(value, dict):
        return {k: _short(v, items) for k, v in list(value.items())[:20]}
    if isinstance(value, list):
        kinds: dict[str, list] = {}
        said = lambda v, k: v[k].partition(":")[0] if isinstance(v.get(k), str) else None  # noqa: E731
        rows = [v for v in value if isinstance(v, dict)]
        # A field whose few values come back in many items, such as a role or a mode, tells the kinds of items apart.
        marks = [k for k in (rows[0] if rows else {}) if 1 < len({said(v, k) for v in rows}) <= max(2, len(rows) // 2)]
        for v in value:
            kinds.setdefault(json.dumps([said(v, k) for k in marks] if isinstance(v, dict) else None), []).append(v)
        picked = [v for n in range(2) for group in kinds.values() for v in group[n:n + 1]][:max(items, 9)]
        return [_short(v, 1) for v in picked]
    return value[:160] if isinstance(value, str) else value


def described(name: str, schema: dict, about: str | None) -> str:
    def one(k: str, s: dict) -> str:
        enum = next((x["enum"] for x in (s, *s.get("anyOf", [])) if "enum" in x), None)
        return (k + ("*" if k in schema.get("required", []) else "") + ":" + ("|".join(map(str, enum[:14])) if enum else "/".join(sorted(_types(s))) or "any")
                + (f" ({s['description'][:60]})" if s.get("description") else ""))
    return f"{name}({', '.join(one(k, s) for k, s in schema.get('properties', {}).items())})" + (f": {about[:200]}" if about else "")


class Binder:
    def __init__(self, db: Database, gateway: WorldGateway, executor: Executor, limit_s: float = BIND_S):
        self.db, self.gateway, self.executor, self.limit_s = db, gateway, executor, limit_s

    def bind(self, run_id: str) -> dict[str, str]:
        """Map what does not fit. Returns intent -> how it was mapped, for the intents that got a new binding."""
        self._until = time.monotonic() + self.limit_s
        tools = self.gateway._tools(run_id)
        about = {r["name"]: r["description"] for r in self.db.query("SELECT name, description FROM world_tools WHERE run_id=?", (run_id,))}
        ours, missing = RunRegistry(self.db, run_id).current().binding, set(self.gateway.unavailable(run_id))
        # In a world we know only the lists we use are looked at; in another one, every tool that only reads.
        samples = self._samples(run_id, tools if missing else {t: tools[t] for i in MARKET if (t := ours[i]["tool"]) in tools})
        known, new, open_ = {}, {}, {}
        for intent in MARKET:  # in this order: each is checked against the ones before it
            entry = ours.get(intent)
            if intent not in missing and entry["tool"] in samples:
                why, seen = confirm(intent, entry, samples[entry["tool"]], known)
                if why is None or dig(samples[entry["tool"]], entry["items"]) == []:  # nothing there yet is no fault of ours
                    known[intent] = self._rows(entry, samples[entry["tool"]])
                    continue
                open_[intent] = why
                if not missing:
                    samples = self._samples(run_id, tools)
            elif intent not in missing:
                continue  # it needs an argument, or could not be read now: it is used as it is
            fits = [(t, seen) for t, answer in samples.items() if entry
                    for why, seen in [confirm(intent, {**entry, "tool": t}, answer, known)] if why is None]
            if len(fits) == 1:
                new[intent] = ({**entry, "tool": fits[0][0]}, "shape", f"read: {fits[0][1]}")
                known[intent] = self._rows(new[intent][0], samples[fits[0][0]])
        for intent in missing - set(MARKET):
            entry = ours.get(intent)
            if not entry or entry["tool"] in tools:
                continue
            spare = {t: len(set(tools[t].get("properties", {})) - set(entry["args"])) for t in tools
                     if not unfit({**entry, "tool": t}, tools, about) and holds(entry, samples.get(t))}
            fits = [t for t, n in spare.items() if n == min(spare.values())]  # the one with the fewest arguments that we know nothing of
            if len(fits) == 1:
                new[intent] = ({**entry, "tool": fits[0]}, "shape", "the same arguments")
        left = (missing | set(open_)) - set(new)
        problems: dict[str, str] = {}
        for again in (False, True):  # the second time with what was wrong
            if not left or not tools or time.monotonic() > self._until - 3:
                break
            for entry in self._proposed(run_id, left, tools, about, samples, problems, again):
                intent = entry["id"]
                why = "; ".join(unfit(entry, tools, about))
                seen = "its schema"
                if not why and entry["tool"] in samples and intent in MARKET:
                    why, seen = confirm(intent, entry, samples[entry["tool"]], known)
                elif not why and intent not in MARKET and not INTENTS[intent][0] and not holds(entry, samples.get(entry["tool"])):
                    why = f"none of its result fields is in the answer of {entry['tool']}"
                elif not why and intent in MARKET:
                    why = "its answer could not be read"
                if why:
                    problems[intent] = why
                    continue
                new[intent] = (entry, "model", f"read: {seen}" if intent in MARKET else seen)
                if intent in MARKET:
                    known[intent] = self._rows(entry, samples[entry["tool"]])
            left -= set(new)
        people = new.get("list_prospects", (ours.get("list_prospects"),))[0] if "list_prospects" in known else None
        if "list_owner" in left and people and people["tool"] in samples and (owner := owner_by_role(people, samples[people["tool"]])):
            new["list_owner"] = (owner, "shape", "the only one there with the role of owner")
            known["list_owner"] = self._rows(owner, samples[owner["tool"]])
        if "list_team" in left and "list_team" not in new and "list_owner" in known:
            # Who else belongs to the owner is not clear: then the owner alone is asked.
            owner = new["list_owner"][0] if "list_owner" in new else ours["list_owner"]
            new["list_team"] = ({**owner, "id": "list_team"}, "shape", "the owner alone, because the others are not clear")
        done = {i: how for i, (entry, how, seen) in new.items() if self._keep(run_id, entry, how, seen, tools)}
        self._try_reads(run_id, done, known)
        still = set(self.gateway.unavailable(run_id))
        for intent in sorted(set(open_) - set(done)):
            escalate(self.db, run_id, f"tool:{intent}", f"its answer is not as expected: {open_[intent]}. It is used with care", kind="notice")
        log("bound", run_id=run_id, new=done, not_mapped={i: problems.get(i, "no tool found") for i in sorted(still)},
            seconds=round(self.limit_s - (self._until - time.monotonic()), 1))
        important = [i for i in sorted(still) if tools and (INTENTS[i][0] or i in MARKET)]
        if important:
            what = "; ".join(f"{MEANS[i][0].split(':')[0]} ({problems.get(i, 'no tool of this market is clearly for it')})" for i in important)
            escalate(self.db, run_id, "tools", f"We cannot do these here, and do not guess: {what}. Which tool is meant?"[:900], kind="notice")
        return done

    def _rows(self, entry: dict, answer) -> list[dict]:
        return [_ours(entry, x) for i in dig(answer, entry["items"]) if isinstance(i, dict) and (x := _pick(entry, i)) is not None]

    def _samples(self, run_id: str, tools: dict[str, dict]) -> dict:
        """The answers of the tools that only read and need no argument."""
        url, token = self.gateway._door(run_id)
        names = [t for t, s in tools.items() if harmless(t, s) and not s.get("required")][:15]

        def read(name: str):
            try:
                return name, self.gateway._retry(lambda: self.gateway._transport(url, token, name, {}))
            except McpError as e:
                log("not_read", run_id=run_id, tool=name, error=str(e)[:150])
                return name, None

        return {n: a for n, a in self._in_time([lambda n=n: read(n) for n in names]) if a is not None}

    def _in_time(self, jobs: list) -> list:
        """What is ready within the time limit. A straggler ends by its own time-out and is not waited for."""
        if not jobs:
            return []
        pool = ThreadPoolExecutor(min(6, len(jobs)), "bind")
        futures = [pool.submit(j) for j in jobs]
        done, _ = wait(futures, timeout=max(0.1, self._until - time.monotonic()))
        pool.shutdown(wait=False, cancel_futures=True)
        return [f.result() for f in futures if f in done and not f.exception()]

    def _proposed(self, run_id: str, left: set[str], tools: dict, about: dict, samples: dict, problems: dict, again: bool) -> list[dict]:
        reg = RunRegistry(self.db, run_id).current()
        listed = [described(t, s, about.get(t)) for t, s in sorted(tools.items())]

        def ask(group: tuple) -> list[dict]:
            wanted = [i for i in group if i in left]
            text = [f"{i} ({'write' if INTENTS[i][0] else 'read'}): {MEANS[i][0]}. Our fields for its arguments: {', '.join('$' + f for f in sorted(INTENTS[i][1])) or 'none'}."
                    f" Fields of its result: {', '.join(sorted(INTENTS[i][2])) or 'none'}." + (f" Your last proposal failed: {problems[i]}" if i in problems else " You gave none before: look once more, in the real answers too." if again else "") for i in wanted]
            shown = [f"{t} answers: {json.dumps(_short(a), ensure_ascii=False)[:5000]}" for t, a in samples.items()] if set(wanted) & set(MARKET) else []
            try:
                answer, _ = self.executor.run(run_id, reg.agent["binder"], Task(reg, text="\n".join(text), lines={"world.tools": listed, "world.samples": shown}), "session.started")
            except (ModelError, ContextError) as e:
                log("not_proposed", run_id=run_id, intents=wanted, error=str(e)[:200])
                return []
            return [clean(b) for b in answer["bindings"] if b["id"] in wanted]

        groups = [g for g in GROUPS if set(g) & left]
        found = [b for part in self._in_time([lambda g=g: ask(g) for g in groups]) for b in part]
        return sorted(found, key=lambda b: MARKET.index(b["id"]) if b["id"] in MARKET else 99)

    def _keep(self, run_id: str, entry: dict, how: str, seen: str, tools: dict) -> bool:
        schema = hashlib.sha256(json.dumps(tools[entry["tool"]], sort_keys=True).encode()).hexdigest()[:16]
        entry = {**{k: v for k, v in entry.items() if k not in ("lineage", "evidence")}, "evidence": {"by": how, "seen": seen, "schema": schema}}
        try:
            RunRegistry(self.db, run_id).add("binding", entry, "tools/list")
            return True
        except RegistryError as e:
            log("binding_not_kept", run_id=run_id, intent=entry["id"], error=str(e)[:200])
            return False

    def _try_reads(self, run_id: str, done: dict[str, str], known: dict) -> None:
        """New reads that need an argument, tried with one we know. A read that fails here is noted, not repaired."""
        first = lambda intent: next((r["id"] for r in known.get(intent, [])), None)  # noqa: E731
        for intent, fields in (("read_document", {"document_id": first("list_documents")}), ("list_slots", {"owner": first("list_owner")}), ("read_inbox", {"from_channel": first("list_inboxes"), "since_ms": 0}),
                               ("channel_metrics", {"from_channel": first("list_send_channels")})):
            if intent not in done or None in fields.values() or time.monotonic() > self._until:
                continue
            try:
                answer = self.gateway.read(run_id, intent, **fields)
                log("read_tried", run_id=run_id, intent=intent, found=[k for k, v in answer.items() if v is not None])
            except (McpError, WriteRefused) as e:
                log("read_tried", run_id=run_id, intent=intent, error=str(e)[:150])


def clean(b: dict) -> dict:
    """A proposal in the form of a binding entry: what is empty is left out."""
    def bare(value):  # "$start?" is our field start, which may be missing
        return {k: bare(v) for k, v in value.items()} if isinstance(value, dict) else re.sub(r"^(\$\w+)\?$", r"\1", value) if isinstance(value, str) else value

    out = {"id": b["id"], "version": 1, "tool": b["tool"], "args": bare(b.get("args") or {})}
    for k in ("key_arg", "items", "where", "patterns", "result", "values", "values_in"):
        if b.get(k):
            out[k] = b[k]
    if b["id"] in MARKET:  # these read lists; "" is the answer itself
        out.setdefault("items", "")
    else:
        out.pop("items", None), out.pop("where", None)
        # A field we need and the model did not place is looked for in the real answer (gateway._found).
        needed = {f: f for f in INTENTS[b["id"]][2] if not f.endswith("?")}
        if needed or out.get("result"):
            out["result"] = needed | {k.rstrip("?"): v for k, v in (out.get("result") or {}).items()}
        if BASIS.search(str((out.get("result") or {}).get("roi_pct"))):
            out["scale"] = {"roi_pct": 0.01}
    for name, pattern in (out.get("patterns") or {}).items():  # the group syntax of other languages
        out["patterns"][name] = re.sub(r"\(\?<(?=[a-zA-Z])", "(?P<", str(pattern))
    return out
