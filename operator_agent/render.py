"""Turns a draft into the text that is sent.

Models write placeholders: {{price:<product>/<key>}} and {{claim:<product>/<id>}}. The value is
filled in from the registry when the message is sent, so an old price cannot leave after a change."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime

from . import evidence
from .registry import Registry

PLACEHOLDER = re.compile(r"\{\{\s*(price|claim):([a-z0-9-]+)/([a-z0-9_-]+)\s*\}\}")
SYMBOLS = {"EUR": "€", "USD": "$", "GBP": "£"}


class RenderError(Exception):
    """The draft names something that is not for sale, not backed or not filled in."""

    def __init__(self, rule: str, msg: str):
        super().__init__(msg)
        self.rule = rule


def money(price: dict) -> str:
    whole, cents = divmod(price["amount_cents"], 100)
    amount = f"{whole:,}" + (f".{cents:02d}" if cents else "")
    symbol = SYMBOLS.get(price["currency"])
    return f"{symbol}{amount}" if symbol else f"{amount} {price['currency']}"


DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def spoken(slot: str) -> str:
    """A calendar's name for a time, in words a person can read. What we cannot read is not guessed."""
    try:
        t = datetime.fromisoformat(slot.replace("Z", "+00:00"))
        if len(slot) > 10:
            return f"{DAYS[t.weekday()]} {t.day} {t:%B} at {t:%H:%M}" + (f" ({t.tzname()})" if t.tzinfo else "")
    except ValueError:
        pass
    parts = [p for p in re.split(r"[-_ :/T]+", slot.lower()) if p]
    clock = re.search(r"(?<!\d)([01]?\d|2[0-3]):?([0-5]\d)(?!\d)\s*$", slot)
    if clock:
        at = f"at {int(clock[1]):02d}:{clock[2]}"
        week = next((f" of week {m[1]}" for p in parts if (m := re.fullmatch(r"w(?:eek)?(\d+)", p))), "")
        day = next((d for d in DAYS for p in parts if len(p) >= 3 and d.lower().startswith(p)), None)
        number = next((m[1] for p in parts if (m := re.fullmatch(r"d(?:ay)?(\d+)", p))), None)
        if day or number:
            return f"{day or f'day {number}'}{week} {at}"
    if " " in slot.strip() and not re.search(r"[_#]", slot):
        return slot.strip()
    return "the time in your calendar invitation"


def _word(name: str) -> str:
    return rf"(?<![\w-]){re.escape(name)}(?![\w-])"


def for_people(text: str, slots: list[str], reg: Registry) -> str:
    """Our own names for times and products, in words. Names of evidence entries go where the world wants them (gateway)."""
    for slot in sorted(set(slots), key=len, reverse=True):
        text = re.sub(rf"\b(?:for|on|at)\s+{_word(slot)}", lambda m: f"for {spoken(slot)}" if spoken(slot) != slot else m[0], text)
        text = re.sub(_word(slot), lambda m: spoken(slot), text)
    for p in reg.product.values():
        if re.search(r"[-_]", p["id"]) and p["name"].lower() != p["id"].lower():
            text = re.sub(_word(p["id"]), lambda m: p["name"], text)
    return text


GREETING = re.compile(r"\s*(?:hi|hello|hey|dear|good (?:morning|afternoon|evening|day))\b", re.I)


def greeted(body: str, name: str) -> str:
    """A person is greeted by name. A model often forgets it."""
    first = next((w for w in name.split() if not re.fullmatch(r"(?:dr|mr|mrs|ms|mx|prof)\.?", w, re.I)), name)
    return body if GREETING.match(body) or re.match(rf"\s*{re.escape(first)}\b\s*,", body, re.I) else f"Hi {first},\n\n{body.lstrip()}"


def without(body: str, unwanted) -> str:
    """The text without the sentences for which `unwanted` is true. Lines and paragraphs stay as they are."""
    lines = [" ".join(s for s in re.split(r"(?<=[.!?])\s+", line) if s.strip() and not unwanted(s)) for line in body.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def refs(text: str, kind: str) -> list[tuple[str, str]]:
    return [(p, k) for what, p, k in PLACEHOLDER.findall(text) if what == kind]


def without_placeholders(text: str) -> str:
    return PLACEHOLDER.sub(" ", text)


def raw_text(draft: dict, reg: Registry) -> tuple[str, str]:
    """(subject, body) with placeholders: a template with its slots filled, or the model's own text."""
    if not draft.get("template_id"):
        return draft.get("subject") or "", draft.get("body") or ""
    template = reg.template.get(draft["template_id"])
    if template is None:
        raise RenderError("R09", f"unknown template {draft['template_id']}")
    subject, body = template["subject"], template["body"]
    for slot in template["slots"]:
        value = (draft.get("slots") or {}).get(slot)
        if not value:
            raise RenderError("R09", f"the slot {slot} is empty")
        subject, body = subject.replace(f"[{slot}]", value), body.replace(f"[{slot}]", value)
    return subject, body


def template_text(template: dict) -> str:
    """A fingerprint of everything in a template that the owner says yes to."""
    parts = [template["kind"], template["subject"], template["body"], template["slots"], template.get("promises", [])]
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def is_approved(template: dict) -> bool:
    return template.get("approved_text") == template_text(template)


def commitments(draft: dict, reg: Registry) -> list[dict]:
    """What the message promises: declared by the model, and by the template it uses."""
    template = reg.template.get(draft.get("template_id") or "", {})
    return [*draft.get("commitments", []), *({"text": p} for p in template.get("promises", []))]


def citations(text: str, reg: Registry, shown: str = "") -> list[str]:
    """The evidence catalogue entries behind the claims in a text, and those that `shown`, the text as it is
    read, names itself."""
    claims = {(p["id"], c["id"]): c.get("citation") for p in reg.product.values() for c in p["claims"]}
    named = {c for c in claims.values() if c and re.search(rf"(?<![\w-]){re.escape(c)}(?![\w-])", shown, re.I)}
    return sorted(named | {claims[ref] for ref in refs(text, "claim") if claims.get(ref)})


def render(text: str, reg: Registry, ordered: dict[tuple[str, str], int] | None = None, cite: bool = True) -> str:
    """`ordered`: prices in cents at which this person has already ordered. Those stay theirs. `cite`: name the evidence
    entry in the text; off when the world takes it in a field of its own."""
    def value(match: re.Match) -> str:
        kind, product_id, key = match.groups()
        product = reg.product.get(product_id)
        if product is None or product["status"] != "live":
            raise RenderError("R04" if kind == "price" else "R06", f"{product_id} is not for sale")
        if kind == "price":
            if key not in product["prices"]:
                raise RenderError("R04", f"{product_id} has no price {key}")
            return money({**product["prices"][key], **({"amount_cents": ordered[product_id, key]} if (product_id, key) in (ordered or {}) else {})})
        why = evidence.problem(product, key)
        if why:
            raise RenderError("R06", why)
        claim = next(c for c in product["claims"] if c["id"] == key)
        return claim["text"] + (f" (evidence: {claim['citation']})" if cite and claim.get("citation") else "")

    out = PLACEHOLDER.sub(value, text)
    if "{{" in out or "}}" in out:
        raise RenderError("R04", "an unknown placeholder was left in the text")
    return re.sub(r"(?<!\.)\. ?\.(?!\.)", ".", out) if out != text else out  # a claim is a whole sentence, and the model put a full stop after it
