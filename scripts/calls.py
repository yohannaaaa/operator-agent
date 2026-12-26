"""How many model calls each run took, by agent, and what is left of today's free ones. Reads only our own files.

  .venv/bin/python scripts/calls.py"""

from __future__ import annotations

import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import sqlite3  # noqa: E402
from contextlib import closing  # noqa: E402

from operator_agent import budget, config  # noqa: E402


def per_run(path: Path) -> dict[str, tuple[str, Counter]]:
    """run -> (how it was counted, agent: calls). Runs before the ledger existed only show the steps that a model answered."""
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as con:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master")}
        out: dict[str, tuple[str, Counter]] = {}
        for how, sql in (("answered steps only; failed calls were not counted yet", "SELECT run_id, agent, COUNT(*) FROM traces WHERE model IS NOT NULL GROUP BY 1, 2"),
                         ("every call", "SELECT run_id, agent, COUNT(*) FROM model_calls WHERE result!='refused' GROUP BY 1, 2")):
            if "model_calls" in sql and "model_calls" not in tables:
                continue
            found = defaultdict(Counter)
            for run, agent, n in con.execute(sql):
                found[run][agent] += n
            out |= {run: (how, c) for run, c in found.items()}
        return out


def main() -> None:
    for run, (how, agents) in per_run(config.data_dir() / "operator.db").items():
        print(f"run {run}: {sum(agents.values())} calls ({how}): {', '.join(f'{a} {n}' for a, n in agents.most_common())}")
    print(f"\ntoday ({budget.today()}, until midnight in {budget.settings()['day_ends_in']}), as far as our ledger saw them:")
    for route, s in budget.left().items():
        print(f"  {route}: {s['used']} of {s['per_day']} used; {s['reserve']} kept for the runs; {s['for_tests']} left for tests")


if __name__ == "__main__":
    main()
