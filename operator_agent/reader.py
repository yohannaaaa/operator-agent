"""Reads one reply into typed fields, before any other agent sees it.

The opt-out is found twice: by the patterns below, at once and without a model, and by the reader
agent, which also knows other wordings and languages. Either one is enough. Together they lower the
risk of a missed opt-out; they do not make it impossible. After it is found, writing to that person
is impossible (gateway.send_refusal)."""

from __future__ import annotations

import re

from .rules import enforces

_NOT_FOR_NOW = r"(?![^.!?\n]{0,30}\b(?:until|before|after|till)\b)"
OPT_OUT = re.compile(
    r"\bunsubscribe\b|\bopt me out\b|\b(?:want|like|wish) to opt out\b|\bremove (?:me|us|my (?:e-?mail|address|name))\b|"
    r"\btake (?:me|us) off\b|\bleave (?:me|us) alone\b|"
    r"\b(?:stop|quit) (?:e-?mailing|contacting|writing|messaging|sending)\b" + _NOT_FOR_NOW +
    r"|\b(?:do not|don['’]?t|never) (?:ever )?(?:contact|e-?mail|write|message)(?: to)? (?:me|us)\b" + _NOT_FOR_NOW, re.I)
QUOTED = re.compile(r"^\s*(?:On .{0,200}wrote:|-{2,}\s*Original Message\s*-{2,}|From: .+)\s*$", re.I | re.M)


def own_words(body: str) -> str:
    """The reply without the older mail quoted under it. Our own closing line is about stopping."""
    start = QUOTED.search(body)
    head = body[:start.start()] if start and body[:start.start()].strip() else body
    return "\n".join(line for line in head.splitlines() if not line.lstrip().startswith(">")).strip()


@enforces("R01")
def asks_to_stop(body: str) -> bool:
    return OPT_OUT.search(own_words(body)) is not None
