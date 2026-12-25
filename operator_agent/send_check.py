"""What the world says about a message we sent.

The world's tools/list does not say what goes inside a message's payload. So the first message of a run in
one payload format is a trial: it goes out alone, its answer is recorded, and when that reports an error or an
empty body, nothing more is sent in that format (gateway.send). A corrected binding is a new format and gets a
trial of its own. An answer in words we do not know passes: this lowers the risk, it does not remove it."""

from __future__ import annotations

import hashlib
import json
import re

FAILED = {"error", "failed", "failure", "rejected", "refused", "blocked", "invalid", "bounced", "undelivered", "dropped"}
_NAME = r"(?:body|text|content|payload)"
EMPTY = re.compile(rf"\b(?:empty|missing|blank|no)\b[^.]{{0,30}}\b{_NAME}\b|\b{_NAME}\b[^.]{{0,30}}\b(?:empty|missing|blank|required)\b", re.I)


def format_of(binding: dict) -> str:
    """The same for every message a binding sends; another one when its tool or its fields change."""
    return hashlib.sha256(json.dumps([binding["tool"], binding["args"]], sort_keys=True).encode()).hexdigest()[:16]


def _walk(value, key: str = ""):
    yield key, value
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _walk(v, str(k).lower())
    elif isinstance(value, list):
        for v in value:
            yield from _walk(v, key)


def problem(answer: dict, ours: str = "") -> tuple[str, bool] | None:
    """(what the answer reports, is it an empty body), or None. `ours` is what we wrote, which an answer may
    repeat: our own words are not a report."""
    said = list(_walk(answer))
    for key, value in said:
        if (key in ("body", "text", "payload", "content") and value in ("", {}) or key == "body" and value is None
                or key in ("body_chars", "body_length", "text_length", "chars") and type(value) is int and value == 0):
            return f"an empty body: '{key}' is {json.dumps(value)}", True
        if isinstance(value, str) and value not in ours and EMPTY.search(value) and not (ours and ours in value):
            return f"an empty body: {value[:150]}", True
    for key, value in said:
        if (key in ("error", "errors") and value or key in ("ok", "success", "accepted", "sent") and value is False
                or key in ("status", "state", "outcome", "result") and isinstance(value, str) and value.lower() in FAILED):
            return f"an error: '{key}' is {json.dumps(value)[:150]}", False
    return None
