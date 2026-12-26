"""Our own sales week: four simulated weeks in the market of market/, with the owner played from a script.

  .venv/bin/python scripts/sales_week.py scripted            no model call; plays the model by fixed rules (market/scripted.py)
  .venv/bin/python scripts/sales_week.py free                the real free models, from what the reserve leaves (scripts/calls.py)
  .venv/bin/python scripts/sales_week.py paid                one paid model under the hard cap of operator_agent/paid.py; every call is in its ledger
  ... --submit                                               write traces/, memory/ and results/ in the repository

Pilots go through the Week 2 harness's own front door (Factory contract v1), started here from ../delivery-harness with an
empty folder and without its settings: no keys, no relay, no GitHub, so test mode only. No Sim Hours run is started."""

from __future__ import annotations

import json
import os
import queue
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("OPERATOR_DATA_DIR", tempfile.mkdtemp(prefix="sales-week-"))

from market.agent import Line  # noqa: E402
from market.export import export_memory, export_results, export_traces  # noqa: E402
from market.world import World, iso  # noqa: E402

RUN = "sales-week"
HARNESS = ROOT.parent / "delivery-harness"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_harness(folder: Path) -> tuple[subprocess.Popen, str]:
    port = free_port()
    env = {"PATH": os.environ["PATH"], "HOME": str(folder), "SIMHOURS_WORKDIR": str(folder / "harness"), "HARNESS_ENV_FILE": str(folder / "no.env"),
           "PORT": str(port), "PYTHONDONTWRITEBYTECODE": "1"}
    p = subprocess.Popen([sys.executable, "-m", "harness.server"], cwd=HARNESS, env=env, stdout=open(folder / "harness.log", "w"), stderr=subprocess.STDOUT, start_new_session=True)
    for _ in range(100):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1)
            return p, f"http://127.0.0.1:{port}/mcp"
        except OSError:
            time.sleep(0.1)
    raise SystemExit("the delivery harness did not start")


class Agent:
    """The agent's process, which can be killed."""

    def __init__(self, folder: Path, world: World, models: str):
        self.folder, self.models, self.orders, self.answers = folder, models, queue.Queue(), queue.Queue()
        self.key = secrets.token_hex(16)

        class Here(Line):
            pass
        Here.register("world", callable=lambda: world, exposed=("tools", "call"))
        Here.register("orders", callable=lambda: self.orders, exposed=("get",))
        Here.register("answers", callable=lambda: self.answers, exposed=("put",))
        self.server = Here(("127.0.0.1", 0), self.key.encode()).get_server()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.world, self.restarts = world, 0
        self.run()

    def run(self) -> None:
        env = {**os.environ, "OPERATOR_DATA_DIR": str(self.folder), "SALES_WEEK_KEY": self.key, "OPERATOR_CALLS_FOR": "test"}
        self.process = subprocess.Popen([sys.executable, str(ROOT / "market" / "agent.py"), str(self.server.address[1]), str(self.folder), self.models],
                                        env=env, stdout=open(self.folder / "agent.log", "a"), stderr=subprocess.STDOUT)

    def ask(self, order: dict) -> dict:
        """One order. When the kill is due, the process dies in the middle of it, starts again and gets the same event once more, as
        Sim Hours would send it."""
        self.orders.put(order)
        while True:
            try:
                return self.answers.get(timeout=0.02)
            except queue.Empty:
                if self.world.killed.is_set():
                    self.process.send_signal(signal.SIGKILL)
                    self.process.wait()
                    self.world.killed.clear()
                    self.restarts += 1
                    self.world._note("agent_killed", during=order["args"]["event_id"])
                    self.run()
                    self.orders.put(order)
                elif self.process.poll() is not None:
                    raise SystemExit(f"the agent stopped by itself; see {self.folder / 'agent.log'}")


def main() -> None:
    models = next((a for a in sys.argv[1:] if a in ("scripted", "free", "paid")), "scripted")
    folder = ROOT / "data" / "sales-week" / f"{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}-{models}-{os.getpid()}"
    folder.mkdir(parents=True)
    shutil.copytree(ROOT / "registry", folder / "registry")
    for binding in (ROOT / "market" / "registry" / "bindings").glob("*.yaml"):
        shutil.copy(binding, folder / "registry" / "world" / "bindings")
    out = ROOT if "--submit" in sys.argv else folder / "out"
    if "--submit" in sys.argv:
        for old in [ROOT / "traces" / "sales-week.jsonl", *(ROOT / "memory").glob("week-*/*.json")]:
            old.unlink(missing_ok=True)
    harness, door = (None, None) if "--no-harness" in sys.argv else start_harness(folder)
    world, t0 = World(door), time.monotonic()
    agent = Agent(folder, world, models)
    try:
        agent.ask({"op": "start", "args": {"run_id": RUN, "client_name": "Copperline", "brief": world.script["brief"], "goal": world.script["goal"],
                                            "world": {"mcp_url": "https://market.invalid/mcp", "operator_token": "sandbox", "expires_at": "2099-01-01T00:00:00Z"},
                                            "virtual_now": iso(world.start)}})
        week, n, late = 1, 0, []
        while event := world.next_event():
            while world.day() >= 7 * week:
                export_memory(folder / "operator.db", out / "memory" / f"week-{week}", RUN, week)
                week += 1
            if event["kind"] == "tick" and world.day() in world.script["stops_the_process_on"]:
                world.kill_at = 1
            order = {"op": "deliver", "run_id": RUN, "args": event}
            answer = agent.ask(order)
            n += 1
            print(f"{event['virtual_now']} {event['event_id']:10} {event['kind']:17} {answer['state']}: {str(answer.get('summary'))[:150]}", flush=True)
            if answer["state"] != "done":
                late.append(event["event_id"])
            if n % world.script["delivers_twice_every"] == 0:
                agent.ask(order)
                world._note("event_delivered_twice", event_id=event["event_id"])
        export_memory(folder / "operator.db", out / "memory" / f"week-{week}", RUN, week)
        agent.ask({"op": "end"})
        agent.process.wait(timeout=20)
        export_traces(folder / "operator.db", out / "traces" / "sales-week.jsonl", RUN)
        export_results(folder / "operator.db", world, out / "results", RUN, {"models": models, "restarts": agent.restarts, "events": n, "not_finished": late,
                                                                                "seconds": round(time.monotonic() - t0)})
        print(f"\n{n} events, {agent.restarts} kills, {len(late)} not finished, {time.monotonic() - t0:.0f} s. Files: {out}")
    finally:
        if agent.process.poll() is None:
            agent.process.kill()
        if harness:
            os.killpg(harness.pid, signal.SIGTERM)  # and the apps it started
            harness.wait(timeout=10)


if __name__ == "__main__":
    main()
