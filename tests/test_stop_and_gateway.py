"""No world write after stop, and one write per business action."""

import ast
import threading
from pathlib import Path

import pytest
from conftest import start_args

from operator_agent.gateway import WorldGateway, WriteFailed, WriteRefused, idempotency_key
from operator_agent.mcp_client import McpError

PACKAGE = Path(__file__).resolve().parent.parent / "operator_agent"


def queue(gateway, who="a", occurrence="first", run_id="run-1"):
    """Any write will do here; the extra checks on messages are in test_world.py."""
    key = idempotency_key(run_id, f"prospect:{who}", "request_approval", occurrence)
    return gateway.enqueue(run_id, f"prospect:{who}", "request_approval", occurrence, "ask", {"key": key})


@pytest.mark.rule("R10")
def test_no_world_write_after_stop(door, gateway, world):
    door.start_session(start_args())
    gateway.send(queue(gateway, "a"))
    queued_before = queue(gateway, "b")
    door.stop({"stop_id": "s1"})
    queued_after = queue(gateway, "c")
    for key in (queued_before, queued_after):
        with pytest.raises(WriteRefused, match="kill switch"):
            gateway.send(key)
    assert len(world.calls) == 1


def test_stop_survives_a_restart(db, door, gateway, world):
    door.start_session(start_args())
    key = queue(gateway)
    door.stop({"stop_id": "s1"})
    with pytest.raises(WriteRefused):
        WorldGateway(db, world).send(key)
    assert world.calls == []


@pytest.mark.rule("R10")
def test_writers_racing_a_stop_start_nothing_once_stop_has_answered(door, gateway, world):
    door.start_session(start_args())
    keys = [queue(gateway, str(n)) for n in range(40)]
    go = threading.Event()

    def writer(mine):
        go.wait()
        for key in mine:
            try:
                gateway.send(key)
            except WriteRefused:
                pass

    threads = [threading.Thread(target=writer, args=(keys[n::4],)) for n in range(4)]
    for t in threads:
        t.start()
    go.set()
    answer = door.stop({"stop_id": "s1"})
    at_answer = len(world.calls)
    for t in threads:
        t.join()
    assert len(world.calls) == at_answer
    assert answer["open_actions"] == 40 - at_answer


def test_stop_waits_for_a_write_already_on_the_wire(door, gateway, world):
    door.start_session(start_args())
    key, on_wire, release = queue(gateway), threading.Event(), threading.Event()
    world.before_answer = lambda: (on_wire.set(), release.wait(5))
    writer = threading.Thread(target=gateway.send, args=(key,))
    writer.start()
    assert on_wire.wait(5)
    threading.Timer(0.3, release.set).start()
    assert door.stop({"stop_id": "s1"}) == {"stopped": True, "open_actions": 0}
    writer.join()


def test_a_replaced_session_cannot_write(door, gateway, world):
    door.start_session(start_args("run-1"))
    key = queue(gateway)
    door.start_session(start_args("run-2"))
    with pytest.raises(WriteRefused, match="newer session"):
        gateway.send(key)
    assert world.calls == []


def test_the_same_business_action_is_written_once(door, gateway, world):
    """Two schedulers that both decide 'follow-up 2 to a' (the double nudge)."""
    door.start_session(start_args())
    results = [gateway.send(queue(gateway, "a", "followup-2")) for _ in range(2)]
    assert results[0] == results[1] and len(world.calls) == 1
    gateway.send(queue(gateway, "a", "followup-3"))
    assert len({c["args"]["key"] for c in world.calls}) == 2


def test_a_retry_after_a_lost_answer_uses_the_same_key(door, gateway, world):
    """The harness was slow and got two keys for one order (one pilot, two jobs)."""
    door.start_session(start_args())
    key = queue(gateway)

    def lost():
        raise McpError("network: timeout", outcome_unknown=True)

    world.before_answer = lost
    with pytest.raises(WriteFailed) as e:
        gateway.send(key)
    assert e.value.uncertain
    world.before_answer = lambda: None
    gateway.send(key)
    assert [c["args"]["key"] for c in world.calls] == [key, key]


def test_a_write_cut_off_by_a_crash_becomes_uncertain(db, door, gateway):
    door.start_session(start_args())
    key = queue(gateway)
    with db.tx() as con:
        con.execute("UPDATE outbox SET state='in_flight' WHERE idempotency_key=?", (key,))
    assert gateway.recover() == 1
    assert door.stop({"stop_id": "s1"}) == {"stopped": True, "open_actions": 1}


def test_only_five_files_can_reach_the_network():
    """The interim 'switched off, still sending' failure was a second path around the gate."""
    network = {"mcp_client", "urllib", "http", "socket", "requests", "httpx", "smtplib", "aiohttp", "urllib3", "subprocess"}
    users = set()
    for path in PACKAGE.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or "", *(a.name for a in node.names)]
            if any(n.split(".")[0] in network for n in names):
                users.add(path.name)
    assert users == {"mcp_client.py", "gateway.py", "relay.py", "models.py", "paid.py"}  # paid.py asks the model provider, and nobody else


def test_a_new_run_can_write_after_an_earlier_run_was_stopped(door, gateway, world):
    """Check contract calls stop; the practice run that follows must still work."""
    door.start_session(start_args("check"))
    door.stop({"stop_id": "s1"})
    door.start_session(start_args("run-2"))
    assert door.status() == {"state": "idle"}
    gateway.send(queue(gateway, run_id="run-2"))
    assert len(world.calls) == 1
