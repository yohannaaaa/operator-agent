"""Model calls. Free routes only.

The request shape is reused from the Week 2 harness (delivery-harness/harness/models.py). New: the
free-only check, answers validated against a JSON schema, and bounded patience.

A route is 'provider:model'. MAX_PAID_USD must be 0 and any route that is not free is refused, so
paid spending is impossible from this file. One limit we cannot see from here: a Gemini key whose
Google project has billing turned on is charged by Google. Use a key from a free-tier project."""

from __future__ import annotations

import json
import random
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

import jsonschema

from . import config
from .log import log
from .rules import enforces

PROVIDERS = {
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
}
PATIENCE_S = 120.0  # how long one step may wait for busy free tiers
CALL_TIMEOUT_S = 40.0
_slots = threading.Semaphore(4)


class ModelError(Exception):
    """No route gave a valid answer."""


@dataclass
class Usage:
    model: str
    tokens_in: int
    tokens_out: int
    seconds: float
    cost_usd: float = 0.0


@enforces("R14")
def check_free(route: str) -> tuple[str, str]:
    provider, _, model = route.partition(":")
    if float(config.get("MAX_PAID_USD", "0")) != 0:
        raise ModelError("MAX_PAID_USD must be 0")
    if provider not in PROVIDERS or not model or (provider == "openrouter" and not model.endswith(":free")):
        raise ModelError(f"{route} is not a free route")
    if not config.get(PROVIDERS[provider][1]):
        raise ModelError(f"{PROVIDERS[provider][1]} is not set")
    return provider, model


def parse_json(text: str) -> dict:
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    text = fenced.group(1) if fenced else text
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON object in the answer")
    return json.loads(text[start:end + 1])


class Models:
    def complete(self, routes: list[str], system: str, user: str, schema: dict) -> tuple[dict, Usage]:
        """The first valid answer. Busy routes are tried again, with back-off, until PATIENCE_S."""
        checked, errors = [check_free(r) for r in routes], []
        t0, wait, tokens_in, tokens_out = time.monotonic(), 2.0, 0, 0
        while True:
            busy = False
            for provider, model in checked:
                prompt = user
                for _ in range(2):  # one more try when the answer has the wrong shape
                    try:
                        text, used_in, used_out = self._call(provider, model, system, prompt)
                    except urllib.error.HTTPError as e:
                        busy = busy or e.code == 429 or e.code >= 500
                        errors.append(f"{provider}:{model} HTTP {e.code}")
                        break
                    except (OSError, ValueError, KeyError, IndexError) as e:
                        busy = True
                        errors.append(f"{provider}:{model} {type(e).__name__}")
                        break
                    tokens_in, tokens_out = tokens_in + used_in, tokens_out + used_out
                    try:
                        answer = parse_json(text)
                        jsonschema.validate(answer, schema)
                    except (ValueError, jsonschema.ValidationError) as e:
                        why = e.message if isinstance(e, jsonschema.ValidationError) else str(e)
                        errors.append(f"{provider}:{model} wrong shape")
                        prompt = f"{user}\n\nYour last answer was not valid: {why[:300]}\nAnswer again with only the JSON object."
                        continue
                    return answer, Usage(f"{provider}:{model}", tokens_in, tokens_out, round(time.monotonic() - t0, 2))
            if not busy or time.monotonic() - t0 + wait > PATIENCE_S:
                raise ModelError("; ".join(errors[-6:]))
            log("models_busy", wait_s=round(wait, 1), last=errors[-1])
            time.sleep(wait * random.uniform(1, 1.3))
            wait = min(wait * 2, 30.0)

    def _call(self, provider: str, model: str, system: str, user: str) -> tuple[str, int, int]:
        base, key_name = PROVIDERS[provider]
        body = {"model": model, "temperature": 0.2, "max_tokens": 6000,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        if provider == "gemini":
            body["response_format"] = {"type": "json_object"}
        req = urllib.request.Request(
            base + "/chat/completions", data=json.dumps(body).encode(), method="POST",
            headers={"Content-Type": "application/json", "User-Agent": "operator-agent",
                     "Authorization": f"Bearer {config.get(key_name)}"})
        with _slots, urllib.request.urlopen(req, timeout=CALL_TIMEOUT_S) as r:
            res = json.loads(r.read())
        usage = res.get("usage") or {}
        return (res["choices"][0]["message"]["content"] or "", usage.get("prompt_tokens", 0),
                usage.get("completion_tokens", 0))
