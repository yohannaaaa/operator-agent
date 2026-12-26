"""Lessons between runs: look at what a run showed, check a lesson, and promote it when the evals are at least as good with it.

  .venv/bin/python scripts/lessons.py look [<run id>]     what changed in a run and why: wrong forecasts, changes of plan, the owner's edits, what the rules held
  .venv/bin/python scripts/lessons.py check               every lesson against the rules for lessons and everybody we have met
  .venv/bin/python scripts/lessons.py promote <id>        compares evals/results/<version>/free.jsonl with <version>+<id>/free.jsonl

To make the second file: evals/run_evals.py --brain free --lesson <id> --keep. Fixed answers cannot show what advice does, so only results with the
real free models count. A person writes and reviews the text; this script never writes one."""

from __future__ import annotations

import json
import sqlite3
import sys
from datetime import date
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "evals")]
from operator_agent import config, lessons  # noqa: E402


def database() -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{config.data_dir() / 'operator.db'}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def names() -> list[str]:
    try:
        found = {w for r in database().execute("SELECT id, name, company FROM prospects") for w in (r["id"], r["name"], r["company"], *r["name"].split())}
    except sqlite3.OperationalError:
        found = set()
    return sorted(n for n in found if n)


def entries() -> dict[str, tuple[Path, dict]]:
    return {(e := yaml.safe_load(p.read_text()))["id"]: (p, e) for p in sorted((ROOT / "registry" / "lessons").glob("*.yaml"))}


def look(run: str | None) -> None:
    con = database()
    run = run or con.execute("SELECT run_id FROM sessions ORDER BY seq DESC LIMIT 1").fetchone()[0]
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master")}
    for title, table, sql in (("Wrong forecasts", "forecasts", "SELECT kind, change FROM forecasts WHERE run_id=? AND change IS NOT NULL"),
                              ("Changes of plan", "adaptations", "SELECT what, before, after, because FROM adaptations WHERE run_id=? ORDER BY seq"),
                              ("The owner's edits and refusals", "examples", "SELECT about, kind, theirs FROM examples WHERE run_id=? ORDER BY id"),
                              ("What the rules did", "traces", "SELECT action, COUNT(*) AS times, MIN(reason) AS example FROM traces WHERE run_id=? AND agent='policy' GROUP BY action")):
        rows = con.execute(sql, (run,)).fetchall() if table in tables else []
        print(f"\n{title}: {len(rows)}")
        for r in rows:
            print("  - " + " | ".join(f"{k}: {str(r[k])[:140]}" for k in r.keys()))


def check() -> int:
    bad, met = 0, names()
    for i, (_, e) in entries().items():
        found = lessons.problems(e["text"], met) + [f"no report {s['report']}" for s in e["sources"] if not (ROOT / s["report"]).exists()]
        if len({s["run"] for s in e["sources"]}) < 2:
            found.append("it comes from a single run")
        print(f"{i} ({e['status']}): {'; '.join(found) or 'ok'}")
        bad += bool(found)
    return bad


def results(version: str) -> dict[str, list[bool]]:
    out: dict[str, list[bool]] = {}
    path = ROOT / "evals" / "results" / version / "free.jsonl"
    for line in path.read_text().splitlines() if path.exists() else []:
        r = json.loads(line)
        out.setdefault(r["case"], []).append(bool(r["passed"]))
    return out


def promote(i: str) -> str:
    from run_evals import cases, version
    path, entry = entries()[i]
    if check():
        return "not promoted: a lesson does not fit the rules for lessons"
    before = version("now")[0]
    after = f"{before}+{i}"
    every = {c["id"] for _, c in cases()}
    a, b = results(before), results(after)
    worse = lessons.compare(a, b, every)
    if worse:
        return "not promoted: " + "; ".join(worse[:5]) + (f" and {len(worse) - 5} more" if len(worse) > 5 else "")
    entry |= {"status": "promoted", "version": entry["version"] + 1, "evals": {"before": before, "after": after, "cases": len(every), "tries": min(len(t) for t in b.values())}}
    entry["lineage"] = {**entry["lineage"], "changed_at": date.today().isoformat(), "reason": "the evals pass at least as well with it"}
    path.write_text(yaml.safe_dump(entry, sort_keys=False, allow_unicode=True, width=150))
    return f"promoted: {i}"


if __name__ == "__main__":
    what, more = (sys.argv[1:2] or ["check"])[0], sys.argv[2:]
    if what == "look":
        look(more[0] if more else None)
    elif what == "promote" and more:
        print(promote(more[0]))
    else:
        sys.exit(check())
