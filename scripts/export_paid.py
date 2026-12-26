"""Copies the ledger of paid calls (data/paid_calls.db, not in git) into results/paid-calls.json, from which RESULTS.md is written.

  .venv/bin/python scripts/export_paid.py"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from operator_agent.paid import MAX_PAID_USD, Ledger  # noqa: E402

if __name__ == "__main__":
    calls = Ledger().rows()
    (ROOT / "results" / "paid-calls.json").write_text(json.dumps({"cap_usd": MAX_PAID_USD, "calls": calls}, indent=1) + "\n")
    print(f"{len(calls)} calls, ${sum(c['usd'] for c in calls):.4f}")
