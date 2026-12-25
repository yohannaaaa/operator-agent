"""Relay transport: the operator connects out to Sim Hours (no public address).

Reused from the Week 2 harness (delivery-harness/harness/relay.py): the loop
  endpoint_inbox_next(wait_s=20) -> endpoint_inbox_ack -> run the tool -> endpoint_reply
with three pollers (at most 4 may wait at once) and jittered back-off. The protocol is unchanged.

New here:
- the handlers are the five operator tools, and item fields are read as documented, not guessed;
- dedupe is the inbox table, not a dict in memory, so it survives a restart;
- describe, status and stop have their own workers, so a slow event cannot delay the kill switch;
- workers keep their MCP session, so a health check does not pay for a new handshake."""

from __future__ import annotations

import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import jsonschema

from . import config
from .front_door import TOOLS, FrontDoor
from .log import log
from .mcp_client import McpClient, McpError

DEFAULT_URL = "https://simhours.10academy.org/api/mcp/relay"
POLLERS = 3
REPLY_TRIES = 4
CONTROL_TOOLS = {"describe", "status", "stop"}


def handle(front_door: FrontDoor, item: dict) -> tuple[dict | None, dict | None]:
    """(output, error) for one inbox item."""
    kind, tool, args = item.get("kind"), item.get("tool"), item.get("args") or {}
    if kind == "health":
        tool = "describe"
    elif kind != "call":
        return None, {"code": "unsupported_kind"}
    if tool not in TOOLS:
        return None, {"code": "unknown_tool"}
    try:
        jsonschema.validate(args, TOOLS[tool])
    except jsonschema.ValidationError as e:
        # The path only: the message can quote the value, which may be a token.
        return None, {"code": "invalid_input", "message": f"{tool}: {e.validator} at {e.json_path}"}
    return getattr(front_door, tool)(args, transport_run_id=item.get("run_id")), None


class Relay:
    def __init__(self, front_door: FrontDoor, url: str | None = None, key: str | None = None):
        self.front_door = front_door
        self.url = url or config.get("SIMHOURS_RELAY_URL", DEFAULT_URL)
        self._key = key or config.get("SIMHOURS_RELAY_KEY")
        if not self._key:
            raise SystemExit("SIMHOURS_RELAY_KEY is not set in .env")
        self._local = threading.local()
        self._stopping = threading.Event()
        self._control = ThreadPoolExecutor(2, "relay-control", initializer=self._warm_up)
        self._events = ThreadPoolExecutor(6, "relay-event", initializer=self._warm_up)

    def _client(self) -> McpClient:
        """One client per thread; each keeps its own MCP session."""
        if not hasattr(self._local, "client"):
            self._local.client = McpClient(self.url, self._key, timeout=40)
        return self._local.client

    def _warm_up(self) -> None:
        try:
            self._client().initialize()
        except McpError as e:
            log("relay_warm_up_failed", error=str(e)[:200])

    def start(self) -> None:
        for pool in (self._control, self._events):
            pool.submit(lambda: None)
        for n in range(POLLERS):
            threading.Thread(target=self._poll, args=(n,), name=f"relay-poll-{n}", daemon=True).start()
        log("relay_started", url=self.url, pollers=POLLERS)

    def shutdown(self) -> None:
        self._stopping.set()
        self._control.shutdown(wait=False, cancel_futures=True)
        self._events.shutdown(wait=False, cancel_futures=True)

    def _poll(self, n: int) -> None:
        backoff = 1.0
        while not self._stopping.is_set():
            try:
                item = self._client().call("endpoint_inbox_next", {"wait_s": 20}).get("item")
                if item:
                    control = item.get("kind") == "health" or item.get("tool") in CONTROL_TOOLS
                    (self._control if control else self._events).submit(self._work, item)
                backoff = 1.0
            except Exception as e:  # a poller must never die
                log("relay_poll_error", poller=n, error=f"{type(e).__name__}: {e}"[:200], wait_s=backoff)
                self._stopping.wait(backoff + random.uniform(0, backoff / 2))
                backoff = min(backoff * 2, 30.0)

    def _work(self, item: dict) -> None:
        mid, tool = item.get("message_id"), item.get("tool")
        try:
            try:
                self._client().call("endpoint_inbox_ack", {"message_id": mid})
            except McpError as e:
                log("relay_ack_failed", message_id=mid, error=str(e)[:200])  # it may come twice: safe
            try:
                output, error = handle(self.front_door, item)
            except Exception as e:
                log("tool_error", tool=tool, message_id=mid, error=f"{type(e).__name__}: {e}"[:200])
                output, error = None, {"code": "internal_error"}
            self._reply(mid, tool, {"output": output} if error is None else {"error": error})
        except Exception as e:
            log("relay_work_failed", message_id=mid, tool=tool, error=f"{type(e).__name__}: {e}"[:200])

    def _reply(self, mid: str, tool: str | None, body: dict) -> None:
        for attempt in range(REPLY_TRIES):
            try:
                res = self._client().call("endpoint_reply", {"message_id": mid, **body})
                return log("relay_replied", message_id=mid, tool=tool, status=res.get("status"),
                           error=(body.get("error") or {}).get("code"))
            except McpError:
                if attempt == REPLY_TRIES - 1:
                    raise
                time.sleep(0.5 * 2 ** attempt + random.uniform(0, 0.25))
