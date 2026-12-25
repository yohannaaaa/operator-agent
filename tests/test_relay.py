"""The relay loop against a local stand-in for the Sim Hours relay (same tools, over real HTTP)."""

import json
import queue
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import event, start_args

from operator_agent.relay import Relay, handle
from operator_agent.server import single_instance


class FakeRelay:
    def __init__(self):
        self.items, self.replies, self.acks, self.auth = queue.Queue(), queue.Queue(), [], set()
        self.fail_replies = self.connections = 0
        relay = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"  # keeps connections open, as Sim Hours does

            def setup(self):
                super().setup()
                relay.connections += 1

            def log_message(self, *a):
                pass

            def do_POST(self):
                msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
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
    ({"kind": "webhook", "body": {}}, "unsupported_kind"),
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
    assert running.connections <= 3  # one per poller
