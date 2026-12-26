"""Model calls. Every route is a free one; the server alone may add one paid stand-in (paid.py), for when the free calls of the day are refused.

The request shape is reused from the Week 2 harness (delivery-harness/harness/models.py). New: the
free-only check, answers validated against a JSON schema, and a time limit on every call.

A route is 'provider:model'. MAX_PAID_USD must be 0 and any route that is not free is refused, so
no registry entry can choose a paid model. The stand-in has a hard cap of its own. One limit we cannot see from here: a Gemini key whose
Google project has billing turned on is charged by Google. Use a key from a free-tier project."""

from __future__ import annotations

import json
import random
import re
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field

import jsonschema

from . import budget, config
from .log import log
from .rules import enforces

PROVIDERS = {
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
}
CALL_LIMIT_S = 30.0
OUTPUT_TOKENS = 6000
MORE_OUTPUT_TOKENS = 16000  # for the call after an answer that was cut off
CUT_OFF = {"length", "max_tokens"}         # OpenAI's word and Gemini's
ENDED_WELL = {"stop", "end_turn", "eos", ""}  # "": a provider that does not say; the schema still decides
SOONER_S = 3.0  # a route may keep us waiting this long before the next one goes first
ELSEWHERE_S = 8.0  # after a refusal another route may keep us waiting this long before the same one is asked again
QUEUE_LIMIT_S = 240.0  # a call that is refused again and again is given back to the router after this, which tries it anew
FIRST_PAUSE_S = 2.0  # after a refusal by a busy free tier; doubled each time
_calls = ThreadPoolExecutor(40, "model")  # an abandoned call keeps its thread until its socket times out


class ModelError(Exception):
    """No route gave a valid answer. `calls`: what was tried, as (route, what came of it)."""

    def __init__(self, msg: str = "", calls: list[tuple[str, str]] | None = None):
        super().__init__(msg)
        self.calls = calls or []


class Pace:
    """Keeps the calls to each route within its limit a minute. Whoever asks gets the next free moment, in the order of asking, and is
    never refused for being one too many. While a route is taken, everybody else goes on: only the one who asked waits."""

    def __init__(self, window_s: float = 60.0):
        self.window_s, self._given, self._not_before, self._told, self._lock = window_s, {}, {}, {}, threading.Lock()

    def _next(self, route: str, now: float) -> float:
        most = min((n for n in ((budget.settings()["routes"].get(route) or {}).get("per_minute"), self._told.get(route)) if n), default=None)
        given = self._given.setdefault(route, deque())
        while given and given[0] <= now - self.window_s:
            given.popleft()
        free = max(now, self._not_before.get(route, 0.0))
        return max(free, given[-most] + self.window_s) if most and len(given) >= most else free

    def wait_for(self, route: str) -> float:
        """How long a call to this route would have to wait now."""
        with self._lock:
            now = time.monotonic()
            return self._next(route, now) - now

    def take(self, route: str) -> None:
        while True:
            with self._lock:
                now = time.monotonic()
                at = self._next(route, now)
                self._given[route].append(at)
            if at - now > 1:
                log("model_queue", route=route, wait_s=round(at - now, 1))
            time.sleep(max(0.0, at - now))
            with self._lock:
                if self._not_before.get(route, 0.0) <= time.monotonic():
                    return
                self._given[route].remove(at)  # the provider refused somebody while we waited, so this turn is no turn

    def told(self, route: str, most: int) -> None:
        """The provider's own limit a minute, from its refusal. It counts when it is lower than ours; one less leaves room for other programs."""
        with self._lock:
            self._told[route] = max(1, most - 1)

    def busy(self, route: str, wait_s: float) -> None:
        """The provider itself says that it is too much: nobody asks this route before then."""
        with self._lock:
            self._not_before[route] = max(self._not_before.get(route, 0.0), time.monotonic() + wait_s)


class NoneLeft(Exception):
    """The calls that are left today are kept for the runs (budget.py)."""


@dataclass
class Usage:
    model: str
    tokens_in: int
    tokens_out: int
    seconds: float
    cost_usd: float = 0.0
    calls: list[tuple[str, str]] = field(default_factory=list)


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


def _busy(e: urllib.error.HTTPError) -> tuple[str, float, int | None]:
    """(which quota is used up, the seconds they ask us to wait, how many requests they take a minute) from a refusal, as far as it says so."""
    try:
        text = e.read(20_000).decode("utf-8", "replace")
    except (OSError, ValueError, AttributeError):
        text = ""
    quotas = sorted(set(re.findall(r'"quotaId"\s*:\s*"([\w-]+)"', text)))
    waits = re.findall(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', text)
    if not quotas and re.search(r"per[-_ ]day", text, re.I):  # another provider's words
        quotas = ["PerDay"]
    # Each violation is one flat object that names its quota and the value of it.
    most = [int(n[1]) for v in re.findall(r"\{[^{}]*\}", text) if re.search(r'"quotaId"\s*:\s*"\w*RequestsPerMinute', v) and (n := re.search(r'"quotaValue"\s*:\s*"?(\d+)', v))]
    return " ".join(quotas)[:200], max(map(float, waits), default=0.0), min(most, default=None)


class Full(Exception):
    """The provider takes no call now: our minute is full (429), or its model is overloaded for a moment (503), which says nothing about our limit."""

    def __init__(self, what: str, wait_s: float, overloaded: bool):
        super().__init__(what)
        self.wait_s, self.overloaded = wait_s, overloaded


class BadAnswer(Exception):
    """The call succeeded and its answer cannot be used. `cut`: it stopped at the output limit."""

    def __init__(self, msg: str, cut: bool = False):
        super().__init__(msg)
        self.cut = cut


def check_answer(text: str, finish: str | None, schema: dict) -> dict:
    """The answer, or BadAnswer. The finish reason comes first: half an answer can still be valid JSON."""
    ended = str(finish or "").lower()
    if ended in CUT_OFF:
        raise BadAnswer("it was cut off at the output limit", cut=True)
    if ended not in ENDED_WELL:
        raise BadAnswer(f"it ended with '{ended}'")
    try:
        answer = parse_json(text)
    except ValueError as e:
        raise BadAnswer(f"it is not one JSON object: {e}") from e
    # A field beside the ones we asked for is left out, never used: it is no reason to ask again. Only at the top: inside an action it may change what is meant.
    if schema.get("additionalProperties") is False and isinstance(answer, dict) and (extra := answer.keys() - schema.get("properties", {}).keys()):
        log("fields_left_out", fields=sorted(k[:40] for k in extra if re.fullmatch(r"[a-z_]+", k)), count=len(extra))
        answer = {k: v for k, v in answer.items() if k not in extra}
    wrong = jsonschema.Draft202012Validator(schema).iter_errors(answer)
    # Named by the schema's own words. The answer's words may be a prospect's, and this goes into a prompt.
    problems = [f"{e.json_path[:80]} must fit {e.validator} {json.dumps(e.validator_value)[:160]}"
                for e in sorted(wrong, key=lambda e: e.json_path)[:5]]
    if problems:
        raise BadAnswer("it does not fit the schema: " + "; ".join(problems))
    return answer


class Models:
    def __init__(self, stand_in=None):
        self.stand_in = stand_in  # paid.PaidModels, or nothing
        self.pace = Pace()
        self._out: dict[tuple[str, str], float] = {}  # a route whose free calls of the day are used up -> when to ask it again

    def _usable(self, routes: list[str]) -> list[tuple[str, str]]:
        """The routes to use now, in order. One that is out for the day is left alone until its provider's own time, and one
        without a key is not there; the next takes its place. A route that is not free is refused, wherever it stands."""
        now, known = time.monotonic(), []
        for n, r in enumerate(routes):
            if n and r.partition(":")[0] in PROVIDERS and not config.get(PROVIDERS[r.partition(":")[0]][1]):
                continue
            known.append(check_free(r))
        left = [r for r in known if self._out.get(r, 0) <= now]
        waits = {r: self.pace.wait_for(f"{r[0]}:{r[1]}") for r in left}
        # In their own order, unless the first is full for now and another could answer clearly sooner. A last resort is not sooner: it is slow.
        return sorted(left, key=lambda r: (self._last_resort(r), max(0.0, waits[r] - SOONER_S)))

    @staticmethod
    def _last_resort(route: tuple[str, str]) -> bool:
        return bool((budget.settings()["routes"].get(":".join(route)) or {}).get("last_resort"))

    def _needs_stand_in(self, routes: list[str], left: list[tuple[str, str]]) -> bool:
        """A free route was refused for the day, and no other of the free ones that answer in time is there soon. A full minute alone is no reason."""
        now = time.monotonic()
        mine = [tuple(r.split(":", 1)) for r in routes]
        out = [r for r in mine if self._out.get(r, 0) > now and not self._last_resort(r)]
        return bool(self.stand_in and out) and all(self._last_resort(r) or self.pace.wait_for(":".join(r)) > SOONER_S for r in left)

    def complete(self, routes: list[str], system: str, user: str, schema: dict) -> tuple[dict, Usage]:
        """At most two routes, two calls each, not counting a route that is out for the day; CALL_LIMIT_S a call. A second call always changes something:
        more room after a cut-off answer, the fault named after a malformed one. No answer at all goes
        straight to the other route. A refusal because the minute is full is no try: the call goes back into the queue, on whichever route is free
        first, for at most QUEUE_LIMIT_S in all. Then ModelError: the router parks the task and tries it again."""
        errors, calls, t0, used, room, fault = [], [], time.monotonic(), [0, 0], OUTPUT_TOKENS, ""
        tries, given_up, refused_by, stood_in = 0, set(), None, False
        while tries < 2:
            left = [r for r in self._usable(routes) if r not in given_up]
            if not stood_in and self._needs_stand_in(routes, left):
                stood_in = True
                try:
                    answer, u = self.stand_in.complete(routes, system, user + fault, schema)
                    return answer, Usage(u.model, used[0] + u.tokens_in, used[1] + u.tokens_out, round(time.monotonic() - t0, 2), u.cost_usd, calls + u.calls)
                except ModelError as e:
                    calls += e.calls
                    errors.append(f"paid stand-in: {e}"[:300])
                    log("model_failed", error=errors[-1])
                    continue
            if not left:
                break
            if left[0] == refused_by and len(left) > 1 and not self._last_resort(left[1]) and self.pace.wait_for(":".join(left[1])) < ELSEWHERE_S:
                left.pop(0)  # it is too busy just now: the other one, rather than the same again
            provider, model = left[0]
            tries += 1
            for _ in range(2):
                try:
                    text, finish, *tokens = self._within_limit(provider, model, system, user + fault, room)
                    used = [a + b for a, b in zip(used, tokens)]
                    answer = check_answer(text, finish, schema)
                    calls.append((f"{provider}:{model}", "answered"))
                    return answer, Usage(f"{provider}:{model}", *used, round(time.monotonic() - t0, 2), calls=calls)
                except NoneLeft:
                    errors.append(f"{provider}:{model} what is left today is kept for the runs (PerDay)")
                    tries -= 1
                    given_up.add((provider, model))
                    break
                except Full as e:
                    tries, refused_by = tries - 1, (provider, model)
                    calls.append((f"{provider}:{model}", "refused"))
                    self.pace.busy(f"{provider}:{model}", max(e.wait_s, FIRST_PAUSE_S * (1 if e.overloaded else 2)) * random.uniform(1, 1.2))
                    if time.monotonic() - t0 > QUEUE_LIMIT_S:
                        errors.append(f"{provider}:{model} HTTP {e}")
                        tries = 2
                    break
                except BadAnswer as e:
                    calls.append((f"{provider}:{model}", "not usable"))
                    errors.append(f"{provider}:{model} {e}"[:300])
                    log("model_failed", error=errors[-1])
                    if e.cut:
                        room = MORE_OUTPUT_TOKENS
                    else:
                        fault = f"\n\n## your last answer could not be used\n{e}\nAnswer again with one complete JSON object that fits the schema."
                    continue
                except urllib.error.HTTPError as e:
                    errors.append(f"{provider}:{model} HTTP {e.code} {e.reason if e.code == 429 else ''}".strip())
                    tries -= (provider, model) in self._out  # it took no time, so it does not count
                    calls.append((f"{provider}:{model}", "refused" if e.code == 429 else "failed"))
                except (TimeoutError, FutureTimeout):
                    errors.append(f"{provider}:{model} gave no answer in {CALL_LIMIT_S:g} s")
                    calls.append((f"{provider}:{model}", "too slow"))
                except (OSError, ValueError, KeyError, IndexError) as e:
                    errors.append(f"{provider}:{model} {type(e).__name__}")
                    calls.append((f"{provider}:{model}", "failed"))
                log("model_failed", error=errors[-1])
                given_up.add((provider, model))
                break
            else:
                given_up.add((provider, model))  # two answers that could not be used
        raise ModelError("; ".join(errors) or "the free calls of the day are used up on every route (PerDay)", calls)

    def _within_limit(self, *call) -> tuple[str, str | None, int, int]:
        """The limit is on the whole call. A socket time-out alone restarts with every byte received."""
        route = f"{call[0]}:{call[1]}"
        self.pace.take(route)  # waiting for our turn is no fault of the call, so its time starts after it
        row = budget.begin(route)
        if row is None:
            raise NoneLeft
        try:
            return _calls.submit(self._call, *call).result(timeout=CALL_LIMIT_S)
        except urllib.error.HTTPError as e:
            if e.code not in (429, 503):
                raise
            budget.refused(row)
            quota, asked, most = _busy(e)
            if "PerDay" in quota:
                self._out[call[:2]] = time.monotonic() + (asked or 1800.0)
                raise urllib.error.HTTPError(e.url, e.code, quota, e.headers, None) from None
            if most:
                self.pace.told(route, most)
            log("model_refused", route=route, code=e.code, quota=quota, asked_wait_s=asked, most_a_minute=most)
            raise Full(f"{e.code} {quota}".strip(), asked, e.code == 503) from None

    def _call(self, provider: str, model: str, system: str, user: str, max_tokens: int) -> tuple[str, str | None, int, int]:
        """(text, finish reason, tokens in, tokens out)"""
        base, key_name = PROVIDERS[provider]
        body = {"model": model, "temperature": 0.2, "max_tokens": max_tokens,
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
        choice = res["choices"][0]
        return ((choice.get("message") or {}).get("content") or "", choice.get("finish_reason"), usage.get("prompt_tokens", 0),
                usage.get("completion_tokens", 0))
