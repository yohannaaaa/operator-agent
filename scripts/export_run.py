"""Writes the steps of one live run from our database to traces/<name>.jsonl. Nothing is changed in the database.

  .venv/bin/python scripts/export_run.py <run id> <name>"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from market.export import export_traces  # noqa: E402

if __name__ == "__main__":
    out = ROOT / "traces" / f"{sys.argv[2]}.jsonl"
    export_traces(ROOT / "data" / "operator.db", out, sys.argv[1])
    lines = len(out.read_text().splitlines())
    if not lines:
        out.unlink()
        sys.exit("this run has no steps in our database")
    print(f"{out.relative_to(ROOT)}: {lines} steps")
