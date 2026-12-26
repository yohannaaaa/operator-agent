"""A busy hour: calls wait for their turn and are not dropped, nobody holds up anybody else, and `deliver` answers in time."""

import io
import json
import threading
import time
import urllib.error

import pytest
from fake_market import person
from test_flow import ANSWER, READ, run, until  # noqa: F401 (run is a fixture)

from operator_agent import budget, models
from operator_agent.models import Models, Pace
from operator_agent.pipeline import unanswered

SCHEMA = {"type": "object", "required": ["a"]}


@pytest.fixture
def paced(monkeypatch):
    """Two routes with 5 and 3 calls a 'minute' of 0.6 seconds."""
    monkeypatch.setenv("GEMINI_API_KEY", "not-a-key")
    monkeypatch.setenv("MAX_PAID_USD", "0")
    monkeypatch.setattr(budget, "settings", lambda: {"day_ends_in": "America/Los_Angeles", "routes": {
        "gemini:a": {"per_minute": 5, "per_day": 500, "reserve": 0}, "gemini:b": {"per_minute": 3, "per_day": 500, "reserve": 0}}})
    monkeypatch.setattr(models, "SOONER_S", 0.05)
    made = []
    monkeypatch.setattr(Models, "_call", lambda self, provider, model, *rest: made.append((model, time.monotonic())) or ('{"a": 1}', "stop", 1, 1))
    m = Models()
    m.pace = Pace(window_s=0.6)
    return m, made


def test_a_burst_is_spread_over_the_minute_and_nothing_is_dropped(paced):
    m, made = paced
    done = []
    threads = [threading.Thread(target=lambda: done.append(m.complete(["gemini:a", "gemini:b"], "s", "u", SCHEMA)[0])) for _ in range(24)]
    [t.start() for t in threads], [t.join(20) for t in threads]
    assert len(done) == 24 and {name for name, _ in made} == {"a", "b"}  # the second route takes its share
    for route, most in (("a", 5), ("b", 3)):
        times = sorted(at for name, at in made if name == route)
        assert all(later - first > 0.5 for first, later in zip(times, times[most:]))


def test_one_that_waits_holds_up_nobody_on_another_route(paced):
    m, made = paced
    for _ in range(5):
        m.pace.take("gemini:a")
    m.pace.busy("gemini:a", 5)
    t0 = time.monotonic()
    m.complete(["gemini:a", "gemini:b"], "s", "u", SCHEMA)
    assert made[-1][0] == "b" and time.monotonic() - t0 < 0.3


def test_every_free_route_has_a_limit_a_minute():
    assert all(0 < r["per_minute"] <= 20 for r in budget.settings()["routes"].values())


def test_waiting_in_the_queue_is_not_counted_as_a_slow_call(paced, monkeypatch):
    m, _ = paced
    monkeypatch.setattr(models, "CALL_LIMIT_S", 0.2)
    m.pace.busy("gemini:a", 0.5)
    assert m.complete(["gemini:a"], "s", "u", SCHEMA)[0] == {"a": 1}


def test_eighteen_people_write_at_once(run):  # noqa: F811
    """Each call takes a while and only four go at a time, as with a paced route. Everybody gets one answer, a stop is kept at once, and no delivery is late."""
    people = [person(f"p{n}", f"Person{n} Lastname{n}", f"Firm{n}") for n in range(18)]
    turn = threading.Semaphore(4)

    def slowly(answer):
        def give(text):
            with turn:
                time.sleep(0.15)
            return answer
        return give

    r = run(people=people, reply_reader=slowly(READ), conversation=slowly({**ANSWER, "body": "Thank you for asking. What do you need most?"}))
    assert until(lambda: r.db.query("SELECT 1 FROM setup WHERE part='read_people'") and not r.router._asking)
    r.router.inline_s = 0.6
    took, lock = [], threading.Lock()

    def write(n, k):
        t0 = time.monotonic()
        body = "Stop writing to me." if n == 7 else f"Question {k} of mine?"
        answer = r.door.deliver({"event_id": f"b{n}-{k}", "kind": "mail.received", "virtual_now": "2026-12-28T10:00:00Z",
                                 "payload": {"mail": {"sender": f"p{n}@firm{n}.example", "title": "Hi", "text": body, "via": "email", "name": ""}}})
        with lock:
            took.append((time.monotonic() - t0, answer["status"]))

    threads = [threading.Thread(target=write, args=(n, k)) for n in range(18) for k in ((1, 2) if n % 6 == 0 else (1,))]  # three of them write twice
    [t.start() for t in threads]
    time.sleep(0.5)
    assert r.db.query("SELECT opted_out FROM prospects WHERE id='p7'")[0][0] == 1  # not behind anybody
    [t.join(20) for t in threads]
    assert len(took) == 21 and max(s for s, _ in took) < 5 and {a for _, a in took} <= {"handled", "accepted"}
    assert until(lambda: not r.db.query("SELECT 1 FROM inbox WHERE state='queued'"))
    assert unanswered(r.db, "run-1") == []
    sent = [m["recipient"] for m in r.market.sent]
    assert set(sent) == {f"p{n}@firm{n}.example" for n in range(18) if n != 7} and all(sent.count(f"p{n}@firm{n}.example") <= 2 for n in (0, 6, 12))


def test_a_delivery_that_waited_for_a_worker_still_answers_in_time(run):  # noqa: F811
    r = run(conversation=lambda text: time.sleep(1.5) or ANSWER)
    assert until(lambda: r.db.query("SELECT 1 FROM setup WHERE part='read_people'") and not r.router._asking)
    t0 = time.monotonic()
    answer = r.door.deliver({"event_id": "late", "kind": "mail.received", "virtual_now": "2026-12-28T10:00:00Z",
                             "payload": {"mail": {"sender": "ada@acme.example", "title": "Hi", "text": "Hello?", "via": "email", "name": ""}}}, waited_s=r.inline_s)
    assert answer["status"] == "accepted" and time.monotonic() - t0 < 1


def refused(per_minute=None, wait="0.01s"):
    violation = {"quotaId": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier", **({"quotaValue": str(per_minute)} if per_minute else {})}
    body = json.dumps({"error": {"details": [{"violations": [violation]}, {"retryDelay": wait}]}}).encode()
    return urllib.error.HTTPError("https://x.invalid", 429, "Too Many Requests", {}, io.BytesIO(body))


def test_a_full_minute_is_no_failed_try_and_the_providers_own_limit_is_learned(paced, monkeypatch):
    m, _ = paced
    left, answered = {"a": 3, "b": 3}, []

    def fake(self, provider, model, *rest):
        if left[model]:
            left[model] -= 1
            raise refused(per_minute=3)
        answered.append(model)
        return '{"a": 1}', "stop", 1, 1
    monkeypatch.setattr(Models, "_call", fake)
    monkeypatch.setattr(models, "FIRST_PAUSE_S", 0.01)
    assert m.complete(["gemini:a", "gemini:b"], "s", "u", SCHEMA)[0] == {"a": 1}
    assert sum(left.values()) <= 3 and m.pace._told["gemini:a"] == 2  # refused at least three times, and still answered
    t0 = time.monotonic()
    [m.pace.take("gemini:a") for _ in range(5)]
    assert time.monotonic() - t0 > 0.5  # by our own figure five would have gone at once


def test_the_last_resort_waits_until_no_other_route_is_left(paced, monkeypatch):
    m, made = paced
    routes = {**budget.settings()["routes"], "gemini:b": {"per_minute": 3, "per_day": 500, "reserve": 0, "last_resort": True}}
    monkeypatch.setattr(budget, "settings", lambda: {"day_ends_in": "America/Los_Angeles", "routes": routes})
    m.pace.busy("gemini:a", 0.4)
    m.complete(["gemini:a", "gemini:b"], "s", "u", SCHEMA)
    assert [name for name, _ in made] == ["a"]
    m._out["gemini", "a"] = time.monotonic() + 60  # out for the day
    m.complete(["gemini:a", "gemini:b"], "s", "u", SCHEMA)
    assert made[-1][0] == "b"


def test_a_call_that_is_always_refused_is_given_back_in_the_end(paced, monkeypatch):
    m, _ = paced
    monkeypatch.setattr(models, "QUEUE_LIMIT_S", 0.3)
    monkeypatch.setattr(models, "FIRST_PAUSE_S", 0.01)
    monkeypatch.setattr(Models, "_call", lambda *a: (_ for _ in ()).throw(refused()))
    with pytest.raises(models.ModelError, match="PerMinute"):
        m.complete(["gemini:a", "gemini:b"], "s", "u", SCHEMA)


def test_an_overloaded_model_is_left_for_the_other_one_and_stops_nobody_else_for_long(paced, monkeypatch):
    m, made = paced

    def fake(self, provider, model, *rest):
        made.append((model, time.monotonic()))
        if model == "a":
            raise urllib.error.HTTPError("https://x.invalid", 503, "", {}, io.BytesIO(b'{"error": {"status": "UNAVAILABLE"}}'))
        return '{"a": 1}', "stop", 1, 1
    monkeypatch.setattr(Models, "_call", fake)
    monkeypatch.setattr(models, "FIRST_PAUSE_S", 0.02)
    for _ in range(3):
        assert m.complete(["gemini:a", "gemini:b"], "s", "u", SCHEMA)[0] == {"a": 1}
    assert [name for name, _ in made] == ["a", "b"] * 3
    assert m.pace.wait_for("gemini:a") < 0.05 and "gemini:a" not in m.pace._told
