"""When the free calls of the day are refused in a run, a capped paid model stands in; before that, and past the cap, it does not."""

import io
import json
import urllib.error

import pytest

from operator_agent import models, paid

GEMINI, SLOW = ["gemini:one", "gemini:two"], "openrouter:slow:free"
ROUTES = [*GEMINI, SLOW]
SCHEMA = {"type": "object", "required": ["a"]}


@pytest.fixture
def play(monkeypatch, tmp_path):
    for k in ("GEMINI_API_KEY", "OPENROUTER_API_KEY", paid.KEY):
        monkeypatch.setenv(k, f"{k}-x")
    monkeypatch.setenv("MAX_PAID_USD", "0")
    monkeypatch.setattr(models.Models, "_last_resort", staticmethod(lambda r: r[0] == "openrouter"))
    asked, says = [], {"paid": "ok", "slow:free": "ok"}

    def urlopen(req, timeout):
        key = req.headers["Authorization"].removeprefix("Bearer ")
        name = "paid" if key.startswith(paid.KEY) else json.loads(req.data)["model"]
        asked.append(name)
        how = says.get(name, "ok")
        if how in ("day", "minute"):
            quota = "GenerateRequestsPerDay" if how == "day" else "GenerateRequestsPerMinute"
            body = json.dumps({"error": {"details": [{"violations": [{"quotaId": quota}]}, {"retryDelay": "60s" if how == "day" else "0.01s"}]}}).encode()
            raise urllib.error.HTTPError("https://x.invalid", 429, "", {}, io.BytesIO(body))
        if how == "broken":
            raise urllib.error.HTTPError("https://x.invalid", 402, "", {}, io.BytesIO(b""))
        return io.BytesIO(json.dumps({"choices": [{"message": {"content": '{"a": 1}'}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 9, "completion_tokens": 3, "cost": 0.001}}).encode())

    monkeypatch.setattr(models.urllib.request, "urlopen", urlopen)
    ledger = paid.Ledger(tmp_path / "paid.db")
    m = models.Models(paid.PaidModels(models, paid.RUN, ledger, tries=2, limit_s=5))
    return m, says, asked, ledger


def test_it_stands_in_when_both_are_refused_for_the_day_and_before_the_slow_one(play):
    m, says, asked, ledger = play
    says |= {"one": "day", "two": "day"}
    answer, used = m.complete(ROUTES, "s", "u", SCHEMA)
    assert answer == {"a": 1} and used.model == f"openrouter-paid:{paid.MODEL}" and used.cost_usd == 0.001 and asked == ["one", "two", "paid"]
    assert used.calls[-1] == (used.model, "answered")
    m.complete(ROUTES, "s", "u", SCHEMA)
    assert asked[3:] == ["paid"] and [r["purpose"] for r in ledger.rows()] == ["run", "run"]


def test_while_a_free_one_answers_nothing_is_paid(play):
    m, says, asked, ledger = play
    m.complete(ROUTES, "s", "u", SCHEMA)
    says["one"] = "day"
    assert m.complete(ROUTES, "s", "u", SCHEMA)[1].model == "gemini:two" and ledger.rows() == []


def test_a_full_minute_is_no_reason_to_pay(play, monkeypatch):
    m, says, asked, ledger = play
    monkeypatch.setattr(models, "FIRST_PAUSE_S", 0.02)
    monkeypatch.setattr(models, "QUEUE_LIMIT_S", 0.3)
    says |= {"one": "minute", "two": "minute"}
    with pytest.raises(models.ModelError):
        m.complete(GEMINI, "s", "u", SCHEMA)
    assert "paid" not in asked and ledger.rows() == []


def test_when_one_is_out_and_the_other_has_a_long_queue_it_stands_in(play):
    m, says, asked, ledger = play
    says["one"] = "day"
    m.pace.busy("gemini:two", models.SOONER_S + 20)
    assert m.complete(ROUTES, "s", "u", SCHEMA)[1].cost_usd == 0.001 and asked == ["one", "paid"]


@pytest.mark.parametrize("why", ["cap", "broken"])
def test_past_the_cap_or_broken_the_slow_free_one_is_still_asked(play, monkeypatch, why):
    m, says, asked, ledger = play
    says |= {"one": "day", "two": "day"}
    if why == "cap":
        monkeypatch.setattr(paid, "MAX_PAID_USD", 0.0)
    else:
        says["paid"] = "broken"
    assert m.complete(ROUTES, "s", "u", SCHEMA)[1].model == SLOW and ledger.spent() == 0
    assert asked.count("paid") == (why == "broken")


def test_a_run_may_use_the_reserve_and_never_more_than_the_cap(play):
    m, says, asked, ledger = play
    says |= {"one": "day", "two": "day"}
    ledger.settle(ledger.begin(0.0, "test", None), paid.MAX_PAID_USD - paid.RESERVE_USD, 0, 0, "answered")
    assert m.complete(ROUTES, "s", "u", SCHEMA)[1].cost_usd == 0.001
    ledger.settle(ledger.begin(0.0, paid.RUN, None), paid.RESERVE_USD - 0.002, 0, 0, "answered")
    assert m.complete(ROUTES, "s", "u", SCHEMA)[1].model == SLOW and ledger.spent() <= paid.MAX_PAID_USD


def test_without_it_the_models_are_as_before(play):
    m, says, asked, ledger = play
    m.stand_in = None
    says |= {"one": "day", "two": "day"}
    assert m.complete(ROUTES, "s", "u", SCHEMA)[1].model == SLOW and "paid" not in asked
