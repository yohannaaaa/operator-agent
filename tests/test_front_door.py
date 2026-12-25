from concurrent.futures import ThreadPoolExecutor

import pytest
from conftest import event, start_args

from operator_agent.db import Database
from operator_agent.front_door import EVENT_KINDS, FrontDoor


def count(db, table):
    return db.query(f"SELECT COUNT(*) FROM {table}")[0][0]


def test_database_uses_wal(db):
    assert db.query("PRAGMA journal_mode")[0][0] == "wal"


def test_describe_has_the_exact_contract_strings(door):
    d = door.describe()
    assert (d["contract"], d["contract_version"]) == ("operator", "1")
    assert d["name"] and d["version"]


def test_start_session_repeat_returns_first_answer_and_changes_nothing(db, door):
    first = door.start_session(start_args())
    assert first == {"accepted": True}
    assert door.start_session(start_args(token="other")) == first
    assert count(db, "sessions") == 1
    assert db.query("SELECT operator_token FROM session_secrets")[0][0] == "tok-1"


def test_repeat_of_an_old_start_does_not_bring_the_old_session_back(db, door):
    door.start_session(start_args("run-1"))
    door.start_session(start_args("run-2"))
    door.start_session(start_args("run-1"))
    assert [tuple(r) for r in db.query("SELECT run_id, superseded FROM sessions ORDER BY seq")] == [
        ("run-1", 1), ("run-2", 0)]


@pytest.mark.parametrize("kind", sorted(EVENT_KINDS))
def test_deliver_repeat_returns_first_answer(db, door, kind):
    door.start_session(start_args())
    first = door.deliver(event("e1", kind, n=1))
    assert first["event_id"] == "e1" and first["status"] == "accepted"
    assert door.deliver(event("e1", kind, n=2)) == first
    rows = db.query("SELECT payload_json FROM inbox WHERE source='deliver'")
    assert [r[0] for r in rows] == ['{"n": 1}']


def test_repeats_are_recognised_after_a_restart(db, door):
    door.start_session(start_args())
    first = door.deliver(event())
    stopped = door.stop({"stop_id": "s1"})
    again = FrontDoor(Database(db.path))
    assert again.start_session(start_args()) == {"accepted": True}
    assert again.deliver(event()) == first
    assert again.stop({"stop_id": "s1"}) == stopped


def test_twenty_copies_at_once_make_one_row_and_one_answer(db, door):
    door.start_session(start_args())
    with ThreadPoolExecutor(20) as pool:
        answers = list(pool.map(lambda _: door.deliver(event()), range(20)))
    assert all(a == answers[0] for a in answers)
    assert db.query("SELECT COUNT(*) FROM inbox WHERE source='deliver'")[0][0] == 1


def test_the_same_event_id_in_a_new_run_is_a_new_event(db, door):
    door.start_session(start_args("run-1"))
    door.deliver(event())
    door.start_session(start_args("run-2"))
    assert door.deliver(event())["status"] == "accepted"
    assert [r[0] for r in db.query("SELECT run_id FROM inbox WHERE source='deliver'")] == ["run-1", "run-2"]


def test_a_late_event_goes_to_the_run_its_item_names(db, door):
    door.start_session(start_args("run-1"), transport_run_id="relay-1")
    door.start_session(start_args("run-2"), transport_run_id="relay-2")
    late = door.deliver(event("e9"), transport_run_id="relay-1")
    assert late["status"] == "ignored"
    assert db.query("SELECT run_id FROM inbox WHERE dedupe_key='e9'")[0][0] == "run-1"


def test_events_without_a_session_or_of_unknown_kind_are_ignored(door):
    assert door.deliver(event())["status"] == "ignored"
    door.start_session(start_args())
    assert door.deliver(event("e2", "weather.changed"))["status"] == "ignored"


def test_stop_repeat_returns_first_answer(db, door, gateway):
    door.start_session(start_args())
    gateway.enqueue("run-1", "prospect:a", "send", "first", "mail", {})
    first = door.stop({"stop_id": "s1", "reason": "r"})
    assert first == {"stopped": True, "open_actions": 1}
    gateway.enqueue("run-1", "prospect:b", "send", "first", "mail", {})
    assert door.stop({"stop_id": "s1", "reason": "again"}) == first
    assert db.query("SELECT stop_reason FROM sessions")[0][0] == "r"
    assert door.stop({"stop_id": "s2"}) == {"stopped": True, "open_actions": 2}


def test_stop_naming_an_unknown_run_still_stops(db, door):
    door.start_session(start_args())
    door.stop({"stop_id": "s1"}, transport_run_id="never-seen")
    assert door.status() == {"state": "stopped"}


def test_status(door):
    assert door.status() == {"state": "idle"}
    door.start_session(start_args())
    assert door.status() == {"state": "idle"}
    door.deliver(event())
    assert door.status() == {"state": "working"}
    door.stop({"stop_id": "s1"})
    assert door.status() == {"state": "stopped"}
    assert door.deliver(event("e2"))["status"] == "ignored"


@pytest.mark.parametrize("world", [None, {}, "x", {"mcp_url": "https://world.invalid"}, {"mcp_url": "", "operator_token": "t"}])
def test_a_start_without_a_usable_world_is_refused_and_leaves_the_open_run_alone(db, door, world):
    door.start_session(start_args("run-1"))
    first = door.start_session({**start_args("bad"), "world": world})
    assert first["accepted"] is False and first["message"]
    assert door.start_session(start_args("bad")) == first
    assert [tuple(r) for r in db.query("SELECT run_id, superseded FROM sessions")] == [("run-1", 0)]
