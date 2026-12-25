"""Model calls. Free routes only.

The request shape is reused from the Week 2 harness (delivery-harness/harness/models.py). New: the
free-only check, answers validated against a JSON schema, and a time limit on every call.

A route is 'provider:model'. MAX_PAID_USD must be 0 and any route that is not free is refused, so
paid spending is impossible from this file. One limit we cannot see from here: a Gemini key whose
Google project has billing turned on is charged by Google. Use a key from a free-tier project."""

from __future__ import annotations

import json
import random
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass

import jsonschema

from . import config
from .log import log
from .rules import enforces

PROVIDERS = {
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
}
CALL_LIMIT_S = 30.0
FIRST_PAUSE_S = 2.0  # after a refusal by a busy free tier; doubled each time
_calls = ThreadPoolExecutor(12, "model")  # an abandoned call keeps its thread until its socket times out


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


def _busy(e: urllib.error.HTTPError) -> tuple[str, float]:
    """(which quota is used up, the seconds they ask us to wait) from a refusal, as far as it says so."""
    try:
        text = e.read(20_000).decode("utf-8", "replace")
    except (OSError, ValueError, AttributeError):
        text = ""
    quotas = sorted(set(re.findall(r'"quotaId"\s*:\s*"([\w-]+)"', text)))
    waits = re.findall(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', text)
    return " ".join(quotas)[:200], max(map(float, waits), default=0.0)


class Models:
    def complete(self, routes: list[str], system: str, user: str, schema: dict) -> tuple[dict, Usage]:
        """CALL_LIMIT_S for the first route and, if that gives no valid answer, the same for the second. Then ModelError: the router puts it on the owner's list and tries the event again later."""
        errors, t0, tokens_in, tokens_out = [], time.monotonic(), 0, 0
        for provider, model in [check_free(r) for r in routes][:2]:
            try:
                text, used_in, used_out = self._within_limit(provider, model, system, user)
                tokens_in, tokens_out = tokens_in + used_in, tokens_out + used_out
                answer = parse_json(text)
                jsonschema.validate(answer, schema)
            except urllib.error.HTTPError as e:
                errors.append(f"{provider}:{model} HTTP {e.code} {e.reason if e.code == 429 else ''}".strip())
            except (TimeoutError, FutureTimeout):
                errors.append(f"{provider}:{model} gave no answer in {CALL_LIMIT_S:g} s")
            except jsonschema.ValidationError as e:
                errors.append(f"{provider}:{model} wrong shape at {e.json_path}")
            except (OSError, ValueError, KeyError, IndexError) as e:
                errors.append(f"{provider}:{model} {type(e).__name__}")
            else:
                return answer, Usage(f"{provider}:{model}", tokens_in, tokens_out, round(time.monotonic() - t0, 2))
            log("model_failed", error=errors[-1])
        raise ModelError("; ".join(errors))

    def _within_limit(self, *call) -> tuple[str, int, int]:
        """The limit is on the whole call. A socket time-out alone restarts with every byte received. A
        refusal because the free tier is busy is no answer: it is tried again while there is time left."""
        deadline, pause = time.monotonic() + CALL_LIMIT_S, FIRST_PAUSE_S
        while True:
            try:
                return _calls.submit(self._call, *call).result(timeout=max(0.01, deadline - time.monotonic()))
            except urllib.error.HTTPError as e:
                if e.code not in (429, 503):
                    raise
                quota, asked = _busy(e)
                wait = max(pause, asked) * random.uniform(1, 1.2)
                if "PerDay" in quota or time.monotonic() + wait >= deadline:
                    raise urllib.error.HTTPError(e.url, e.code, quota, e.headers, None) from None
                time.sleep(wait)
                pause *= 2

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
        with urllib.request.urlopen(req, timeout=CALL_LIMIT_S) as r:
            res = json.loads(r.read())
        usage = res.get("usage") or {}
        return (res["choices"][0]["message"]["content"] or "", usage.get("prompt_tokens", 0),
                usage.get("completion_tokens", 0))
