"""Turns a draft into the text that is sent.

Models write placeholders: {{price:<product>/<key>}} and {{claim:<product>/<id>}}. The value is
filled in from the registry when the message is sent, so an old price cannot leave after a change."""

from __future__ import annotations

import hashlib
import json
import re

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


def render(text: str, reg: Registry, ordered: dict[tuple[str, str], int] | None = None) -> str:
    """`ordered`: prices in cents at which this person has already ordered. Those stay theirs."""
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
        return claim["text"] + (f" (evidence: {claim['citation']})" if claim.get("citation") else "")

    out = PLACEHOLDER.sub(value, text)
    if "{{" in out or "}}" in out:
        raise RenderError("R04", "an unknown placeholder was left in the text")
    return out
