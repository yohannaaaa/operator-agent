"""Builds what one agent sees in one step, from its context recipe.

Each section comes from one named source, has its own token cap, and is cut on its own. Every size
and cut is returned for the trace. The sources get a view of one prospect, so another prospect's
data cannot be asked for. Sizes per section are estimates (4 characters a token); the provider's own
count of the whole call is in the trace too."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from . import evidence
from .pipeline import ProspectView
from .registry import Registry
from .render import money
from .rules import enforces


class ContextError(Exception):
    pass


def tokens(text: str) -> int:
    return (len(text) + 3) // 4


@enforces("R07")
def quote_untrusted(text: str) -> str:
    """Text from outside, marked as data. It cannot close the mark, because < and > are escaped."""
    safe = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return f"<untrusted>\n{safe}\n</untrusted>"


@dataclass
class Task:
    """What a step is about. `text` is set for agents that read one outside text."""
    reg: Registry
    view: ProspectView | None = None
    kind: str = ""
    text: str = ""
    feedback: str = ""
    slots: tuple[str, ...] = ()  # the owner's free times, read just now


@dataclass
class Context:
    text: str
    sections: list[dict] = field(default_factory=list)
    fact_ids: list[int] = field(default_factory=list)


# ---- sources: Task -> items, oldest first --------------------------------------------------------
def _prospect(t: Task):
    p = t.view.record()
    yield f"Name: {p['name']}. Role: {p['role'] or 'unknown'}. Company: {p['company']}. State: {p['state']}."
    for field, value in t.view.attributes().items():
        yield f"Their {field}: {quote_untrusted(value)}"
    if p["referred_by"]:
        by = ProspectView(t.view.db, t.view.run_id, p["referred_by"]).record()
        yield f"{by['name']} at the same company sent us to them."


def _deals(t: Task):
    for c in t.view.calls():
        yield f"A call with them is booked: {c['slot']}. Book no other."
    for o in t.view.orders():
        yield f"They ordered {o['product']} ({o['price_key']}) as {o['order_id']}. Order it no second time." + (
            f" Its state: {quote_untrusted(o['status'][:300])}" if o["status"] else "")
    if t.kind == "reply":
        yield f"Free times for a call: {', '.join(t.slots)}" if t.slots else "We know of no free time for a call right now."


def _facts(t: Task):
    days = t.reg.rule.get("R11", {}).get("params", {}).get("max_fact_age_days", 7)
    for f in t.view.usable_facts(days):
        yield f"#{f['id']} {f['key']}: {quote_untrusted(f['value'])} (source: {f['source']}, {f['fetched_at']})"


def _commitments(t: Task):
    for c in t.view.commitments():
        yield f"We promised: {c['text']}" + (f" (due {c['due']})" if c["due"] else "")


def _messages(t: Task):
    for m in t.view.messages():
        yield (f"[{m['virtual_at']}] They wrote: {quote_untrusted(m['body'])}" if m["direction"] == "in"
               else f"[{m['virtual_at']}] We wrote: {m['body']}")


def _reply_fields(t: Task):
    last = t.view.last_reply()
    if last and last["reader_json"]:
        fields = json.loads(last["reader_json"])
        fields.pop("facts", None)
        yield quote_untrusted(json.dumps(fields))


def _offer(t: Task):
    if not any(p["status"] == "live" for p in t.reg.product.values()):
        yield "Nothing is on offer right now. Offer nothing, name no product and no price."
    for p in t.reg.product.values():
        if p["status"] != "live":
            continue
        called = p["id"].replace("-", " ").title()
        also = "" if called.lower() == p["name"].lower() else f" (people may also call it {called})"
        yield f"Product {p['id']}: {p['name']}{also}. {p['delivers']} For: {p['for_whom']}."
        for key, price in p["prices"].items():
            yield f"Price {{{{price:{p['id']}/{key}}}}} = {money(price)} per {price['unit']}. {price.get('terms', '')}"
        if not evidence.sendable(p):
            yield f"{p['id']} has no claim that may be sent: use no claim placeholder for it and state no result."
        for c in evidence.sendable(p):
            yield f"Claim {{{{claim:{p['id']}/{c['id']}}}}} = {c['text']}"
        for limit in p["limits"]:
            yield f"{p['id']} limit: {limit}"
        for o in p.get("objections", []):
            yield f"If they ask '{o['objection']}': {o['answer']}"


def _product_names(t: Task):
    """What this market sells, once its texts have said so; before that, our own products."""
    ours = [p for p in t.reg.product.values() if not p["lineage"].get("run_id")]
    for p in [p for p in t.reg.product.values() if p["lineage"].get("run_id") and p["status"] == "live"] or ours:
        yield f"{p['id']}: {p['name']}" + (" (this market)" if p["lineage"].get("run_id") else "") + (f" (prices: {', '.join(p['prices'])})" if p["prices"] else "")


def _rules(t: Task):
    for r in sorted(t.reg.rule.values(), key=lambda r: r["id"]):
        if r["scope"]["type"] != "agent":
            yield f"{r['id']}: {r['text']}"


def _templates(t: Task):
    for x in t.reg.template.values():
        if x["kind"] == t.kind:
            slots = "; ".join(f"[{k}] = {v}" for k, v in x["slots"].items())
            yield f"Template {x['id']}\nSubject: {x['subject']}\n{x['body']}\nSlots: {slots}"


def _voice(t: Task):
    for o in t.reg.owner.values():
        yield f"You write for {o['name']}. " + " ".join(o["voice"])


SOURCES = {
    "memory.prospect": _prospect, "memory.facts": _facts, "work.commitments": _commitments,
    "work.messages": _messages, "work.reply_fields": _reply_fields, "registry.offer": _offer, "work.deals": _deals,
    "registry.product_names": _product_names,
    "registry.rules": _rules, "registry.templates": _templates, "registry.owner_voice": _voice,
    "task.text": lambda t: iter([quote_untrusted(t.text)]),
    "task.feedback": lambda t: iter([t.feedback] if t.feedback else []),
}


def _fit(items: list[str], section: dict) -> tuple[list[str], dict]:
    """Cut one section to its cap. A never_cut section keeps every item and shortens the longest."""
    cap, before = section["max_tokens"], sum(map(tokens, items))
    kept, dropped, shortened = list(items), 0, 0
    if before > cap and section.get("never_cut"):
        room = max(cap * 4 // len(kept), 40)
        shortened = sum(len(i) > room for i in kept)
        kept = [i if len(i) <= room else i[:room - 1] + "…" for i in kept]
    elif section.get("keep") == "newest":
        while len(kept) > 1 and sum(map(tokens, kept)) > cap:
            kept.pop(0)
            dropped += 1
    else:
        while len(kept) > 1 and sum(map(tokens, kept)) > cap:
            kept.pop()
            dropped += 1
    return kept, {"section": section["section"], "before_tokens": before, "after_tokens": sum(map(tokens, kept)),
                  "items": len(kept), "dropped": dropped, "shortened": shortened}


def build(agent: dict, task: Task) -> Context:
    ctx, parts = Context(""), []
    for section in agent["context_recipe"]["sections"]:
        if section["source"] not in SOURCES:
            raise ContextError(f"{agent['id']}: unknown source {section['source']}")
        items = list(SOURCES[section["source"]](task))
        if not items:
            continue
        items, report = _fit(items, section)
        ctx.sections.append(report)
        if section["source"] == "memory.facts":
            ctx.fact_ids = [int(i[1:].split(" ", 1)[0]) for i in items]
        parts.append(f"## {section['section'].replace('_', ' ')}\n" + "\n".join(items))
    ctx.text = "\n\n".join(parts)
    limit = agent["model"]["max_input_tokens"]
    size = tokens(ctx.text) + tokens(agent["instructions"])
    if size > limit:
        # One very long outside text is the only way here: say so, rather than read half of it.
        raise ContextError(f"{agent['id']}: the context is {size} tokens, over its limit of {limit}")
    return ctx
