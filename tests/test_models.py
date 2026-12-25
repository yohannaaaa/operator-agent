"""The time limit on model calls, and the one retry on the other free route."""

import io
import json
import time
import urllib.error

import pytest

from operator_agent import models
from operator_agent.models import ModelError, Models

ROUTES = ["gemini:one", "gemini:two", "gemini:three"]
SCHEMA = {"type": "object", "required": ["a"]}


@pytest.fixture
def call(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "not-a-key")
    monkeypatch.setenv("MAX_PAID_USD", "0")
    monkeypatch.setattr(models, "CALL_LIMIT_S", 0.2)
    tried = []

    def use(answers):
        def fake(self, provider, model, system, user):
            tried.append(model)
            answer = answers[model]
            if answer == "slow":
                time.sleep(0.6)
            return answer, 1, 1
        monkeypatch.setattr(Models, "_call", fake)
        return Models().complete(ROUTES, "s", "u", SCHEMA)

    return use, tried


@pytest.mark.parametrize("first", ["slow", "no json", '{"b": 1}'])
def test_the_other_route_takes_over(call, first):
    use, tried = call
    t0 = time.monotonic()
    answer, usage = use({"one": first, "two": '{"a": 1}'})
    assert answer == {"a": 1} and usage.model == "gemini:two" and tried == ["one", "two"]
    assert time.monotonic() - t0 < 0.5


def test_after_two_routes_it_gives_up(call):
    use, tried = call
    t0 = time.monotonic()
    with pytest.raises(ModelError, match="gave no answer in"):
        use({"one": "slow", "two": "slow", "three": '{"a": 1}'})
    assert tried == ["one", "two"] and time.monotonic() - t0 < 0.55


def test_the_real_limit_is_thirty_seconds():
    assert models.CALL_LIMIT_S == 30


def busy(quota, delay):
    body = json.dumps({"error": {"details": [{"violations": [{"quotaId": quota}]}, {"retryDelay": delay}]}}).encode()
    return urllib.error.HTTPError("https://x.invalid", 429, "Too Many Requests", {}, io.BytesIO(body))


@pytest.mark.parametrize("quota,delay,tried_before_two", [("PerMinute", "0.01s", 3), ("PerMinute", "9s", 1), ("RequestsPerDay", "0.01s", 1)])
def test_a_busy_free_tier_is_waited_for_only_inside_the_limit(call, monkeypatch, quota, delay, tried_before_two):
    use, tried = call
    monkeypatch.setattr(models, "FIRST_PAUSE_S", 0.01)

    def fake(self, provider, model, system, user):
        tried.append(model)
        if model == "one" and tried.count("one") < 3:
            raise busy(quota, delay)
        return '{"a": 1}', 1, 1

    monkeypatch.setattr(Models, "_call", fake)
    Models().complete(ROUTES, "s", "u", SCHEMA)
    assert tried.count("one") == tried_before_two and ("two" in tried) == (tried_before_two == 1)
