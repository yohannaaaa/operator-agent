"""Relay transport: the operator connects out to Sim Hours (no public address).

Reused from the Week 2 harness (delivery-harness/harness/relay.py): the loop
  endpoint_inbox_next(wait_s=20) -> endpoint_inbox_ack -> run the tool -> endpoint_reply
with three pollers (at most 4 may wait at once) and jittered back-off. The protocol is unchanged.

New here:
- the handlers are the five operator tools, and item fields are read as documented, not guessed;
- dedupe is the inbox table, not a dict in memory, so it survives a restart;
- only `deliver` goes to a worker. The poller answers every other tool itself, on the connection it
  has just used: one round trip, and a slow event cannot delay the kill switch;
- every thread opens its MCP session at start, and each reply logs how long its steps took."""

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
REPLY_MARGIN_S = 4.0  # kept of an item's time for the way back and one new try; a reply takes about 0.6 s
WORKERS = 24  # deliveries that wait for their answer at the same time: a burst from everybody in a market
WARM = 6      # of these have their connection from the start; the others open one when they are needed


def handle(front_door: FrontDoor, item: dict, waited_s: float = 0.0, left_s: float | None = None) -> tuple[dict | None, dict | None]:
    """(output, error) for one inbox item. `left_s`: how long its reply is still of use; an item that lay waiting has less than a fresh one."""
    kind, tool, args = item.get("kind"), item.get("tool"), item.get("args") or {}
    if kind == "health":
        tool = "describe"
    elif kind == "webhook":
        return front_door.webhook(item), None
    elif kind != "call":
        return None, {"code": "unsupported_kind"}
    if tool not in TOOLS:
        return None, {"code": "unknown_tool"}
    try:
        jsonschema.validate(args, TOOLS[tool])
    except jsonschema.ValidationError as e:
        # The path only: the message can quote the value, which may be a token.
        return None, {"code": "invalid_input", "message": f"{tool}: {e.validator} at {e.json_path}"}
    more = {"waited_s": waited_s} if tool == "deliver" and waited_s > 0.5 else {}
    if tool == "deliver" and left_s is not None:
        more["left_s"] = left_s - REPLY_MARGIN_S
    return getattr(front_door, tool)(args, transport_run_id=item.get("run_id"), **more), None


def storable(value):
    """Sim Hours cannot store a decimal number and empties a reply that has one: a whole one becomes an integer, any other a string."""
    if isinstance(value, float):
        return int(value) if value.is_integer() else str(value)
    if isinstance(value, dict):
        return {str(k): storable(v) for k, v in value.items()}
    return [storable(v) for v in value] if isinstance(value, (list, tuple)) else value


class Timing:
    """Milliseconds per step of one item, each from the end of the step before it. `ack` is only there
    for items that go to a worker; their `handler` includes the wait for a free one. `left_at_poll` is
    the time to the deadline when we got the item, by our clock."""

    def __init__(self, item: dict | None):
        self._start = self._last = time.monotonic()
        self.ms: dict[str, int] = {}
        self._deadline = None
        deadline = (item or {}).get("deadline_ms")
        if type(deadline) in (int, float):
            self.ms["left_at_poll"] = round(deadline - time.time() * 1000)
            self._deadline = self._start + self.ms["left_at_poll"] / 1000

    def left_s(self) -> float | None:
        return None if self._deadline is None else self._deadline - time.monotonic()

    def mark(self, step: str) -> None:
        now = time.monotonic()
        self.ms[step] = round((now - self._last) * 1000)
        self.ms["total"] = round((now - self._start) * 1000)
        self._last = now


class Relay:
    def __init__(self, front_door: FrontDoor, url: str | None = None, key: str | None = None):
        self.front_door = front_door
        self.url = url or config.get("SIMHOURS_RELAY_URL", DEFAULT_URL)
        self._key = key or config.get("SIMHOURS_RELAY_KEY")
        if not self._key:
            raise SystemExit("SIMHOURS_RELAY_KEY is not set in .env")
        self._local = threading.local()
        self._stopping = threading.Event()
        self._events = ThreadPoolExecutor(WORKERS, "relay-event")

    def _client(self) -> McpClient:
        """One client per thread; each keeps its own MCP session."""
        if not hasattr(self._local, "client"):
            self._local.client = McpClient(self.url, self._key, timeout=40, resend=True)
        return self._local.client

    def _warm_up(self, all_here: threading.Barrier) -> None:
        try:
            self._client().initialize()
        except McpError as e:
            log("relay_warm_up_failed", error=str(e)[:200])
        try:
            all_here.wait(60)  # holds this thread, so the pool has to create the next one
        except threading.BrokenBarrierError:
            pass

    def start(self) -> None:
        all_here = threading.Barrier(WARM)
        for _ in range(WARM):
            self._events.submit(self._warm_up, all_here)
        for n in range(POLLERS):
            threading.Thread(target=self._poll, args=(n,), name=f"relay-poll-{n}", daemon=True).start()
        log("relay_started", url=self.url, pollers=POLLERS)

    def shutdown(self) -> None:
        self._stopping.set()
        self._events.shutdown(wait=False, cancel_futures=True)

    def _poll(self, n: int) -> None:
        backoff = 1.0
        while not self._stopping.is_set():
            try:
                item = self._client().call("endpoint_inbox_next", {"wait_s": 20}).get("item")
                timing = Timing(item)
                if item and item.get("tool") == "deliver":
                    self._ack(item)
                    timing.mark("ack")
                    self._events.submit(self._work, item, timing)
                elif item:
                    self._work(item, timing)  # the reply settles the item, so no acknowledgement is needed
                backoff = 1.0
            except Exception as e:  # a poller must never die
                log("relay_poll_error", poller=n, error=f"{type(e).__name__}: {e}"[:200], wait_s=backoff)
                self._stopping.wait(backoff + random.uniform(0, backoff / 2))
                backoff = min(backoff * 2, 30.0)

    def _ack(self, item: dict) -> None:
        try:
            self._client().call("endpoint_inbox_ack", {"message_id": item.get("message_id")})
        except McpError as e:  # it may come again: safe
            log("relay_ack_failed", message_id=item.get("message_id"), error=str(e)[:200])

    def _work(self, item: dict, timing: Timing) -> None:
        mid, tool = item.get("message_id"), item.get("tool")
        try:
            try:
                output, error = handle(self.front_door, item, time.monotonic() - timing._start, timing.left_s())
            except Exception as e:
                log("tool_error", tool=tool, message_id=mid, error=f"{type(e).__name__}: {e}"[:200])
                output, error = None, {"code": "internal_error"}
            timing.mark("handler")
            self._reply(mid, tool, timing, {"output": storable(output)} if error is None else {"error": error})
        except Exception as e:
            log("relay_work_failed", message_id=mid, tool=tool, error=f"{type(e).__name__}: {e}"[:200])

    def _reply(self, mid: str, tool: str | None, timing: Timing, body: dict) -> None:
        for attempt in range(REPLY_TRIES):
            try:
                res = self._client().call("endpoint_reply", {"message_id": mid, **body})
                timing.mark("reply")
                return log("relay_replied", message_id=mid, tool=tool, status=res.get("status"), ms=timing.ms,
                           error=body.get("error"))
            except McpError:
                if attempt == REPLY_TRIES - 1:
                    raise
                time.sleep(0.5 * 2 ** attempt + random.uniform(0, 0.25))
