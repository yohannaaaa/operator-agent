"""The operator agent as a process of its own, for the sales week. The runner (scripts/sales_week.py) hands it one event after
the other and may kill it at any moment; started again on the same folder it goes on from its database."""

from __future__ import annotations

import os
import sys
import time
from multiprocessing.managers import BaseManager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from operator_agent.db import Database  # noqa: E402
from operator_agent.front_door import FrontDoor  # noqa: E402
from operator_agent.gateway import WorldGateway  # noqa: E402
from operator_agent.mcp_client import McpError  # noqa: E402
from operator_agent.router import MAX_ATTEMPTS, Router  # noqa: E402


class Line(BaseManager):
    """The line to the runner's process, on this machine only."""


for name in ("world", "orders", "answers"):
    Line.register(name)


class Transport:
    """Stands where the MCP client stands."""

    def __init__(self, world):
        self.world = world

    def tools(self, url, token):
        return self.world.tools()

    def __call__(self, url, token, tool, args, timeout_s=None):
        try:
            return self.world.call(tool, args)
        except (EOFError, OSError) as e:
            raise McpError(f"the market did not answer: {e}", outcome_unknown=True) from e
        except Exception as e:
            raise McpError(f"{type(e).__name__}: {e}"[:300], status=400) from e


class Named:
    """Tells the ledger of paid calls which agent asks: the one whose instructions open the text."""

    def __init__(self, models, agents: dict):
        self.models, self.agents = models, agents

    def complete(self, routes, system, user, schema):
        who = next((k for k, a in self.agents.items() if system.startswith(a["instructions"].strip())), None)
        return self.models.complete(routes, system, user, schema, agent=who)


def settled(db: Database, run_id: str, event_id: str, within_s: float) -> str:
    """Wait until an event is handled, or parked for a later one."""
    t0 = time.monotonic()
    while time.monotonic() - t0 < within_s:
        rows = db.query("SELECT state FROM inbox WHERE run_id=? AND dedupe_key=? AND source='deliver'", (run_id, event_id))
        if rows and rows[0][0] == "done":
            return rows[0][0]
        if db.query("SELECT 1 FROM event_failures WHERE run_id=? AND event_id=? AND attempts>=?", (run_id, event_id, MAX_ATTEMPTS)):
            return "parked: it is taken up again with the next event"
        time.sleep(0.05)
    return "not finished in time"


def main() -> None:
    port, folder, models = int(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
    line = Line(("127.0.0.1", port), os.environ["SALES_WEEK_KEY"].encode())
    line.connect()
    if models == "paid":
        from operator_agent import models as m
        from operator_agent import registry
        from operator_agent.paid import PaidModels
        brain, wait = Named(PaidModels(m, "sales week"), registry.load(folder / "registry").agent), 600.0
    elif models == "free":
        from operator_agent.models import Models
        brain, wait = Models(), 600.0
    else:
        from market.scripted import Scripted
        brain, wait = Scripted(), 8.0
    db = Database(folder / "operator.db")
    gateway = WorldGateway(db, Transport(line.world()), backoff_s=0.05)
    gateway.recover()
    router = Router(db, gateway, brain, folder / "registry", retry_s=0.2 if models == "scripted" else 5.0, inline_s=45, own_products=True)
    door = FrontDoor(db, stop_drain_s=2, router=router)
    router.start()
    orders, answers = line.orders(), line.answers()
    while (order := orders.get())["op"] != "end":
        if order["op"] == "start":
            answer, t0 = door.start_session(order["args"]), time.monotonic()
            # A day of this market passes in seconds. A real model takes as long over the questions to the owner, which would cost the week its first days.
            while models != "scripted" and time.monotonic() - t0 < 180 and router.asking(order["args"]["run_id"]):
                time.sleep(0.2)
            answers.put(answer)
        else:
            answer = door.deliver(order["args"])
            answers.put({**answer, "state": settled(db, order["run_id"], order["args"]["event_id"], wait)})
    router.close()
    answers.put({"ended": True})


if __name__ == "__main__":
    main()
