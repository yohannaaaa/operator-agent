"""Free calls are counted for the whole key, and a share of them is kept for the runs."""

import io
import urllib.error

import pytest

from operator_agent import budget, registry
from operator_agent.executor import Executor
from operator_agent.context import Task
from operator_agent.models import ModelError, Models

ROUTE = "gemini:gemini-3.5-flash-lite"
SCHEMA = {"type": "object", "required": ["a"]}


@pytest.fixture
def small(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "not-a-key")
    monkeypatch.setenv("MAX_PAID_USD", "0")
    monkeypatch.setattr(budget, "settings", lambda: {"day_ends_in": "America/Los_Angeles", "routes": {"gemini:a": {"per_day": 5, "reserve": 3}, "gemini:b": {"per_day": 5, "reserve": 4}}})
    tried = []
    monkeypatch.setattr(Models, "_call", lambda self, provider, model, *rest: tried.append(model) or ('{"a": 1}', "stop", 1, 1))
    return tried


def test_a_test_stops_at_the_reserve_and_a_run_does_not(small, monkeypatch):
    m = Models()
    for _ in range(3):
        m.complete(["gemini:a", "gemini:b"], "s", "u", SCHEMA)
    assert small == ["a", "a", "b"]  # two and one were free for tests
    with pytest.raises(ModelError, match="kept for the runs"):
        m.complete(["gemini:a", "gemini:b"], "s", "u", SCHEMA)
    assert len(small) == 3
    monkeypatch.setenv("OPERATOR_CALLS_FOR", "run")
    m.complete(["gemini:a", "gemini:b"], "s", "u", SCHEMA)
    assert small[-1] == "a" and budget.used("gemini:a") == 3


def test_yesterdays_calls_and_refused_ones_do_not_count(small, monkeypatch):
    assert budget.begin("gemini:a") and budget.used("gemini:a") == 1
    monkeypatch.setattr(budget, "today", lambda: "2099-01-01")
    assert budget.used("gemini:a") == 0

    def busy(self, *call):
        raise urllib.error.HTTPError("https://x.invalid", 429, "", {}, io.BytesIO(b"per-day"))
    monkeypatch.setattr(Models, "_call", busy)
    with pytest.raises(ModelError) as e:
        Models().complete(["gemini:a"], "s", "u", SCHEMA)
    assert budget.used("gemini:a") == 0 and e.value.calls == [("gemini:a", "refused")]


def test_a_refused_call_leaves_its_place_to_the_next(small):
    for _ in range(4):
        budget.refused(budget.begin("gemini:a"))
    assert budget.begin("gemini:a") and budget.begin("gemini:a") and budget.begin("gemini:a") is None


def test_every_call_of_a_run_is_counted_with_its_agent(small, db, door, monkeypatch):
    from conftest import start_args
    door.start_session(start_args())
    answers = iter(["no json", '{"verdict": "yes", "quote": "x"}'])
    monkeypatch.setattr(Models, "_call", lambda self, *c: (next(answers), "stop", 1, 1))
    reg = registry.load()
    Executor(db, Models()).run("run-1", {**reg.agent["answer-reader"], "model": {**reg.agent["answer-reader"]["model"], "primary": "gemini:a", "fallbacks": []}}, Task(reg, text="x"), "t")
    assert [tuple(r) for r in db.query("SELECT run_id, agent, trigger, route, result FROM model_calls")] == [
        ("run-1", "answer-reader", "t", "gemini:a", "not usable"), ("run-1", "answer-reader", "t", "gemini:a", "answered")]


def test_the_agents_are_spread_over_both_models_and_every_route_has_a_limit():
    agents = registry.load().agent.values()
    primary = {a["model"]["primary"] for a in agents}
    assert primary == {"gemini:gemini-3.5-flash-lite", "gemini:gemini-2.5-flash"}
    assert {r for a in agents for r in (a["model"]["primary"], *a["model"]["fallbacks"])} <= set(budget.settings()["routes"])
    assert all(0 < s["reserve"] < s["per_day"] for s in budget.settings()["routes"].values())


def test_only_the_server_makes_calls_for_a_run(monkeypatch):
    monkeypatch.delenv("OPERATOR_CALLS_FOR", raising=False)
    assert budget.purpose() == "test"
    monkeypatch.setenv("OPERATOR_CALLS_FOR", "anything")
    assert budget.purpose() == "test"
