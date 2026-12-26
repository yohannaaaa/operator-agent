"""Can the real free model map a market it has not seen? The recorded practice world under other names (tests/renamed.py),
nothing is sent anywhere. Two passes side by side; the table at the end says what was mapped right, wrong or left out.

  .venv/bin/python scripts/try_binding.py 2>&1 | tee data/logs/try_binding.txt     (needs GEMINI_API_KEY in .env)"""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
FOLDER = tempfile.mkdtemp(prefix="binding-")

from conftest import start_args  # noqa: E402
from renamed import TOOL, Renamed  # noqa: E402
from test_binder import translated  # noqa: E402
from test_practice_world import SEEN  # noqa: E402

os.environ["OPERATOR_DATA_DIR"] = FOLDER

from operator_agent import registry  # noqa: E402
from operator_agent.binder import MARKET, Binder  # noqa: E402
from operator_agent.db import Database  # noqa: E402
from operator_agent.executor import Executor  # noqa: E402
from operator_agent.front_door import FrontDoor  # noqa: E402
from operator_agent.gateway import INTENTS, WorldGateway  # noqa: E402
from operator_agent.models import Models  # noqa: E402
from operator_agent.registry import RunRegistry  # noqa: E402

PASSES = 2  # a pass makes up to six calls, and the free tier allows fifteen a minute
SAID: list[str] = []


class Heard(Models):
    def complete(self, *args, **kw):
        out = super().complete(*args, **kw)
        SAID.append(str(out)[:3500])
        return out


def rows(gateway: WorldGateway, entry: dict) -> list:
    """What a reading binding finds, to compare another way of reading the same thing with the one we know."""
    answer = gateway._transport("", "", entry["tool"], {})
    return sorted(str({k: v for k, v in r.items() if k in ("id", "person", "lead_id", "channel", "address")}) for r in Binder._rows(None, entry, answer))


def theirs(intent: str) -> dict:
    return translated(intent)


def one(n: int) -> dict:
    db, world = Database(Path(FOLDER) / f"{n}.db"), Renamed()
    FrontDoor(db).start_session({**start_args(), **SEEN["session"]})
    RunRegistry(db, "run-1").open()
    gateway = WorldGateway(db, world)
    gateway.read_tools("run-1")
    t0 = time.monotonic()
    Binder(db, gateway, Executor(db, Heard())).bind("run-1")
    took, right = time.monotonic() - t0, registry.load().binding
    now, missing = RunRegistry(db, "run-1").current().binding, gateway.unavailable("run-1")
    out = {i: "left out" if i in missing else "right tool" if now[i]["tool"] == TOOL[right[i]["tool"]] else "same rows" if i in MARKET and rows(gateway, now[i]) == rows(gateway, theirs(i)) else f"WRONG: {now[i]['tool']}" for i in INTENTS}
    return {"result": out, "seconds": took, "why": {r[0] for r in db.query("SELECT reason FROM escalations WHERE subject='tools'")},
            "bindings": {i: {k: v for k, v in now[i].items() if k not in ("lineage", "version", "evidence")} for i in INTENTS if i not in missing}}


def main() -> None:
    noise = io.StringIO()
    with contextlib.redirect_stdout(noise), ThreadPoolExecutor(PASSES) as pool:
        passes = list(pool.map(one, range(PASSES)))
    print(noise.getvalue()[-6000:])
    print("\nwhat the model said:\n" + "\n".join(SAID) + "\n\nwhat was kept in pass 1:")
    for i, b in passes[0]["bindings"].items():
        print("  ", i, {k: v for k, v in b.items() if k != "id"})
    print(f"\n{'intent':24}" + "".join(f"pass {n + 1:<12}" for n in range(PASSES)))
    for i in INTENTS:
        print(f"{i:24}" + "".join(f"{p['result'][i]:17}" for p in passes))
    for n, p in enumerate(passes):
        print(f"pass {n + 1}: {p['seconds']:.1f} s; {'; '.join(p['why'])}")


if __name__ == "__main__":
    main()
