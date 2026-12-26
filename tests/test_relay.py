"""The relay loop against a local stand-in for the Sim Hours relay (same tools, over real HTTP)."""

import json
import queue
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import event, start_args

from operator_agent import config
from operator_agent.mcp_client import McpClient, McpError
from operator_agent.relay import WORKERS, Relay, handle
from operator_agent.server import single_instance


class FakeRelay:
    def __init__(self):
        self.items, self.replies, self.acks, self.auth = queue.Queue(), queue.Queue(), [], set()
        self.fail_replies = self.connections = 0
        self.connect_s = self.trip_s = 0.0
        relay = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"  # keeps connections open, as Sim Hours does

            def setup(self):
                super().setup()
                relay.connections += 1
                time.sleep(relay.connect_s)

            def log_message(self, *a):
                pass

            def do_POST(self):
                msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                time.sleep(relay.trip_s)
                relay.auth.add(self.headers["Authorization"])
                try:
                    result = relay.answer(msg)
                except ConnectionError:
                    self.send_response(503)
                    self.send_header("Content-Length", "0")
                    return self.end_headers()
                body = b"" if result is None else json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/relay"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def answer(self, msg):
        if msg["method"] == "initialize":
            return {"protocolVersion": "2025-06-18"}
        if msg["method"] != "tools/call":
            return None
        name, args = msg["params"]["name"], msg["params"]["arguments"]
        if name == "endpoint_inbox_next":
            try:
                out = {"item": self.items.get(timeout=0.2)}
            except queue.Empty:
                out = {"item": None}
        elif name == "endpoint_inbox_ack":
            self.acks.append(args["message_id"])
            out = {"acked": True}
        elif name == "endpoint_reply":
            if self.fail_replies:
                self.fail_replies -= 1
                raise ConnectionError
            self.replies.put(args)
            out = {"status": "accepted"}
        return {"structuredContent": out}

    def ask(self, mid, tool, args, kind="call"):
        self.items.put({"message_id": mid, "run_id": None, "kind": kind, "tool": tool, "args": args})
        return self.replies.get(timeout=10)


@pytest.fixture
def fake():
    f = FakeRelay()
    yield f
    f.server.shutdown()
    f.server.server_close()  # refuse late calls at once, or leftover workers wait out their timeout


@pytest.fixture
def running(fake, door):
    relay = Relay(door, fake.url, "relay-key")
    relay.start()
    yield fake
    relay.shutdown()


def test_all_five_tools_over_the_relay(running):
    health = running.ask("m1", "describe", {}, kind="health")
    assert health["output"]["contract"] == "operator"
    assert running.ask("m2", "start_session", start_args())["output"] == {"accepted": True}
    assert running.ask("m3", "deliver", event())["output"]["status"] == "accepted"
    assert running.ask("m4", "status", {})["output"] == {"state": "working"}
    assert running.ask("m5", "stop", {"stop_id": "s1", "reason": "r"})["output"] == {"stopped": True, "open_actions": 0}
    assert running.acks == ["m3"]  # only the event goes to a worker
    assert running.auth == {"Bearer relay-key"}


def test_a_decimal_number_never_leaves_in_a_reply(running, door, monkeypatch):
    monkeypatch.setattr(door, "deliver", lambda *a, **k: {"event_id": "e", "status": "handled", "summary": "ok", "cost": 0.5, "n": [2.0]})
    assert running.ask("m", "deliver", event())["output"] == {"event_id": "e", "status": "handled", "summary": "ok", "cost": "0.5", "n": [2]}


def test_an_item_handed_out_again_gets_the_same_answer(running):
    running.ask("m1", "start_session", start_args())
    first = running.ask("m2", "deliver", event())
    assert running.ask("m2", "deliver", event()) == first
    assert running.ask("m3", "deliver", event())["output"] == first["output"]


def test_a_failed_reply_is_sent_again(running):
    running.fail_replies = 2
    assert running.ask("m1", "status", {})["output"] == {"state": "idle"}


def test_slow_events_do_not_hold_up_the_kill_switch(running, door, monkeypatch):
    running.ask("m0", "start_session", start_args())
    release = threading.Event()
    monkeypatch.setattr(door, "deliver", lambda *a, **k: release.wait(10) and {})
    for n in range(12):
        running.items.put({"message_id": f"e{n}", "kind": "call", "tool": "deliver", "args": event(f"e{n}")})
    t0 = time.monotonic()
    assert running.ask("s", "stop", {"stop_id": "s1"})["output"]["stopped"] is True
    assert time.monotonic() - t0 < 5
    release.set()


@pytest.mark.parametrize("item,code", [
    ({"kind": "call", "tool": "list_prospects", "args": {}}, "unknown_tool"),
    ({"kind": "probe", "request": {}}, "unsupported_kind"),
    ({"kind": "call", "tool": "deliver", "args": {"kind": "tick"}}, "invalid_input"),
])
def test_bad_items_get_an_error(door, item, code):
    assert handle(door, item)[1]["code"] == code


def test_the_world_token_is_never_logged_or_echoed(door, tmp_path, capfd):
    bad = start_args(token="SECRET-TOKEN")
    bad["world"]["mcp_url"] = 5
    out = handle(door, {"kind": "call", "tool": "start_session", "args": bad})
    out += handle(door, {"kind": "call", "tool": "start_session", "args": start_args(token="SECRET-TOKEN")})
    logged = (tmp_path / "data/logs/operator.jsonl").read_text()
    assert "SECRET-TOKEN" not in json.dumps(out) + logged + capfd.readouterr().out


def test_a_second_server_refuses_to_start():
    lock = single_instance()
    with pytest.raises(SystemExit):
        single_instance()
    lock.close()


def test_placeholder_arguments_get_answers_not_tool_errors(door):
    """Any caller may fill objects with {}; every tool must still answer in the contract's shape."""
    calls = [("start_session", {"run_id": "x", "goal": {}, "world": {}}), ("describe", {}), ("status", {}),
             ("deliver", {"event_id": "x", "kind": "x", "payload": {}}), ("stop", {"stop_id": "x"})]
    for tool, args in calls:
        output, error = handle(door, {"kind": "call", "tool": tool, "args": args})
        assert error is None and output, tool


def test_quick_answers_reuse_the_open_connections(running):
    """Opening a TLS connection per call made describe miss its 5 s deadline."""
    for n in range(10):
        running.ask(f"m{n}", "describe", {}, kind="health")
    assert running.connections <= 3 + WORKERS  # one per thread


def replies_logged():
    lines = (config.data_dir() / "logs/operator.jsonl").read_text().splitlines()
    return [e for e in map(json.loads, lines) if e["event"] == "relay_replied"]


def test_describe_is_well_inside_its_deadline_on_a_slow_network(fake, door):
    """1.5 s to open a connection, 0.3 s a trip. Measured on 25 December: 0.4 to 3 s, and 0.2 s."""
    fake.connect_s, fake.trip_s = 1.5, 0.3
    relay = Relay(door, fake.url, "relay-key")
    relay.start()
    try:
        fake.ask("warm", "describe", {}, kind="health")
        for n in range(5):
            t0 = time.monotonic()
            assert fake.ask(f"m{n}", "describe", {}, kind="health")["output"]["contract"] == "operator"
            assert time.monotonic() - t0 < 2
    finally:
        relay.shutdown()


def test_every_thread_is_warm_before_its_first_item(running):
    """All sessions exist soon after start, so a burst of events opens no connection."""
    deadline = time.monotonic() + 5
    while running.connections < 3 + WORKERS and time.monotonic() < deadline:
        time.sleep(0.02)
    for n in range(WORKERS):
        running.items.put({"message_id": f"b{n}", "kind": "call", "tool": "deliver", "args": event(f"b{n}")})
    for _ in range(WORKERS):
        running.replies.get(timeout=5)
    assert running.connections == 3 + WORKERS


def test_each_reply_logs_its_steps(running):
    running.items.put({"message_id": "d", "kind": "call", "tool": "deliver", "args": event(),
                       "deadline_ms": time.time() * 1000 + 60000})
    running.replies.get(timeout=5)
    running.ask("h", "describe", {}, kind="health")
    time.sleep(0.2)
    ms = {e["message_id"]: e["ms"] for e in replies_logged()}
    assert set(ms["d"]) == {"left_at_poll", "ack", "handler", "reply", "total"}
    assert set(ms["h"]) == {"handler", "reply", "total"}
    assert 55000 < ms["d"]["left_at_poll"] <= 60000


def test_a_dropped_idle_connection_is_replaced(fake):
    client = McpClient(fake.url, "relay-key", resend=True)
    client.initialize()
    client._conn.sock.shutdown(socket.SHUT_RDWR)
    assert client.call("endpoint_inbox_ack", {"message_id": "m"}) == {"acked": True}


def test_a_world_call_is_never_sent_again_by_the_client(fake):
    client = McpClient(fake.url, "world-token")
    client.initialize()
    client._conn.sock.shutdown(socket.SHUT_RDWR)
    with pytest.raises(McpError) as e:
        client.call("endpoint_inbox_ack", {"message_id": "m"})
    assert e.value.outcome_unknown and fake.acks == []
