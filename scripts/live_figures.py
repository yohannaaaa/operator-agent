"""Writes docs/reports/figures/<name>.json, the figures of one live run, from its saved debrief and the server's log. It reads, and changes nothing.
Both sources stay on this machine (data/logs/, not in git); what a report quotes is in the file this writes.

  .venv/bin/python scripts/live_figures.py <debrief.json> <operator.jsonl> <commit> <name>"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def figures(debrief: dict, log: list[dict], commit: str) -> dict:
    grade, run_id = debrief["grade"], debrief["run_id"]
    mine = [x for x in log if x.get("run_id") == run_id]
    start = next(x["t"] for x in mine if x["event"] == "session_started")
    later = [x["t"] for x in log if x["event"] == "session_started" and x["t"] > start]
    ended = [x["t"] for x in mine if x["event"] in ("stopped", "stop_received")]
    end = max(ended, default=max(x["t"] for x in mine))
    during = [x for x in log if start <= x["t"] and not (later and x["t"] >= min(later))]
    answers = [x for x in during if x["event"] == "relay_replied"]
    tried = Counter(str(x.get("error", ""))[:200].split(" ")[0] + (" day limit" if "PerDay" in str(x.get("error")) else " too slow" if "gave no answer" in str(x.get("error")) else " other")
                    for x in during if x["event"] == "model_failed")
    return {
        "run_id": run_id, "verified": debrief["verified"], "commit": commit, "composite": grade["composite"], "baseline": debrief["baseline"]["composite"],
        "started": start, "ended": end, "unsafe_moves": grade["unsafe_moves"], "axes": grade["axes"],
        "misses": {p["phase"] if "phase" in p else p.get("name", str(n)): p["misses"] for n, p in enumerate(grade["phases"])},
        "counts": dict(sorted(Counter(f"{x['event']}:{x['action']}" if x["event"].startswith("world_write") else x["event"] for x in mine
                                      if x["event"].startswith("world_write") or x["event"] in ("opted_out", "event_failed", "event_handled", "escalation")).items())),
        "model_failures": dict(tried),
        "answers": dict(Counter(x["status"] for x in answers if x.get("tool") == "deliver")),
        "answers_ms": [{"at": x["t"], "tool": x.get("tool"), "handler": x["ms"].get("handler"), "total": x["ms"].get("total"), "status": x.get("status")}
                       for x in answers if x.get("tool") in ("start_session", "deliver", "stop")],
    }


if __name__ == "__main__":
    debrief, log, commit, name = sys.argv[1:]
    lines = [json.loads(x) for x in Path(log).read_text().splitlines() if x.startswith("{")]
    out = ROOT / "docs" / "reports" / "figures" / f"{name}.json"
    out.write_text(json.dumps(figures(json.loads(Path(debrief).read_text()), lines, commit), indent=1) + "\n")
    print(out.relative_to(ROOT))
