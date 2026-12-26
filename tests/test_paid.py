"""The paid key: it stops before its cap, books the worst case first, and the operator cannot reach it."""

import io
import json
import re
import threading
import urllib.error
from pathlib import Path

import pytest

from operator_agent import paid
from operator_agent import models

SCHEMA = {"type": "object", "properties": {"a": {"type": "integer"}}, "required": ["a"], "additionalProperties": False}
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def shop(tmp_path, monkeypatch):
    monkeypatch.setenv(paid.KEY, "x")
    monkeypatch.setattr(paid.time, "sleep", lambda s: None)
    answers, sent = [], []

    def urlopen(req, timeout):
        sent.append(json.loads(req.data))
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(answer, Exception):
            raise answer
        return io.BytesIO(json.dumps(answer).encode())
    monkeypatch.setattr(paid.urllib.request, "urlopen", urlopen)
    ledger = paid.Ledger(tmp_path / "paid.db")
    return paid.PaidModels(models, "test", ledger), ledger, answers, sent


def good(cost=0.001, text='{"a": 1}'):
    return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 5, **({} if cost is None else {"cost": cost})}}


def test_a_call_is_recorded_with_model_tokens_and_cost(shop):
    brain, ledger, answers, sent = shop
    answers.append(good())
    answer, used = brain.complete([], "s", "u", SCHEMA, agent="lead")
    row, = ledger.rows()
    assert answer == {"a": 1} and used.cost_usd == 0.001 == row["usd"] and (row["tokens_in"], row["tokens_out"], row["agent"], row["model"]) == (10, 5, "lead", paid.MODEL)
    assert sent[0]["provider"]["max_price"] == {"prompt": 0.3, "completion": 2.5}


def test_the_cap_is_never_passed_by_many_at_once(shop, monkeypatch):
    brain, ledger, answers, sent = shop
    monkeypatch.setattr(paid, "MAX_PAID_USD", 0.05)
    monkeypatch.setattr(paid, "RESERVE_USD", 0.0)
    answers.append(good(cost=0.009))
    failed = []

    def ask():
        for _ in range(5):
            try:
                brain.complete([], "s", "u", SCHEMA)
            except models.ModelError as e:
                failed.append(str(e))
    threads = [threading.Thread(target=ask) for _ in range(6)]
    [t.start() for t in threads], [t.join() for t in threads]
    assert 0 < ledger.spent() <= 0.05 and failed and "cap" in failed[0]
    before = len(sent)
    with pytest.raises(models.ModelError):
        monkeypatch.setattr(paid, "MAX_PAID_USD", 0.0)
        brain.complete([], "s", "u", SCHEMA)
    assert len(sent) == before  # nothing was sent


def test_an_unknown_price_keeps_the_whole_booking_and_a_refusal_costs_nothing(shop):
    brain, ledger, answers, _ = shop
    answers += [urllib.error.HTTPError("u", 429, "", {}, io.BytesIO(b"")), TimeoutError(), good(cost=None)]
    brain.complete([], "s", "u", SCHEMA)
    refused, lost, unknown = ledger.rows()
    most = paid.OUTPUT_TOKENS * paid.USD_OUT
    assert refused["usd"] == 0 and lost["usd"] > most and unknown["usd"] > most and not unknown["settled"]


def test_an_answer_that_does_not_fit_is_asked_again_once_and_paid_for(shop):
    brain, ledger, answers, _ = shop
    answers += [good(text="{}"), good(text="{}"), good()]
    with pytest.raises(models.ModelError):
        brain.complete([], "s", "u", SCHEMA)
    assert ledger.spent() == pytest.approx(0.002)


@pytest.mark.rule("R14")
def test_no_registry_entry_and_no_program_but_the_server_reaches_the_paid_key(monkeypatch):
    assert paid.MAX_PAID_USD == 2.50
    for f in [*(ROOT / "operator_agent").rglob("*.py"), *(ROOT / "registry").rglob("*.yaml")]:
        assert f.name in ("paid.py", "server.py") or not re.search(r"PAID_API_KEY|PaidModels\(|openrouter-paid", f.read_text()), f
    assert models.Models().stand_in is None
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    with pytest.raises(models.ModelError):
        models.check_free(f"openrouter-paid:{paid.MODEL}")
    with pytest.raises(models.ModelError):
        models.check_free(f"openrouter:{paid.MODEL}")


def test_evals_and_the_sales_week_leave_the_reserve(shop, monkeypatch):
    brain, ledger, answers, sent = shop
    answers.append(good(cost=2.19))
    brain.complete([], "s", "u", SCHEMA)
    with pytest.raises(models.ModelError, match="kept for a run"):
        brain.complete([], "s", "u", SCHEMA)
    assert len(sent) == 1 and round(paid.MAX_PAID_USD - ledger.spent(), 2) >= paid.RESERVE_USD == 0.30


def test_the_ledger_names_the_agent_of_the_sales_week(shop):
    from market.agent import Named
    from operator_agent import registry
    brain, ledger, answers, sent = shop
    agents = registry.load().agent
    answers.append(good())
    for a in agents.values():
        Named(brain, agents).complete([], a["instructions"].strip() + "\n\nmore", "u", SCHEMA)
    assert [r["agent"] for r in ledger.rows()] == list(agents)
