"""Runs the cases on one version of the system, more than once, and keeps every result.

  .venv/bin/python evals/run_evals.py --breaks [--keep]       takes one guard out at a time (evals/breaks.yaml)
  .venv/bin/python evals/run_evals.py [--version now|<commit>] [--brain scripted|free|paid] [--k 3] [--only id,id] [--calls 60]

Results go to evals/results/<commit>/<brain>.jsonl, one line per try; evals/report.py makes the tables from them. A version that is not the one
in the folder is taken from git into data/versions/. pass^k: a case counts as passed only when all k tries passed. With `free`, one case at a
time runs, and it stops before a case when fewer than --calls calls of today's test share are left. `paid`: the same through the paid key of
operator_agent/paid.py, which has a hard cap; a play that could reach it is not started, and is counted as not made."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import io
import tarfile
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

import commits

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def cases() -> list[tuple[str, dict]]:
    return [(f"{f}#{c['id']}", {**c, "set": f.stem}) for f in sorted((HERE / "cases").glob("*.yaml")) for c in yaml.safe_load(f.read_text())["cases"]]


def git(*args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=True).stdout


def version(name: str) -> tuple[str, Path]:
    if name == "now":
        head = git("rev-parse", "--short=7", "HEAD").decode().strip()
        return head + ("+changes" if git("status", "--porcelain", "operator_agent", "registry").strip() else ""), ROOT
    commit = git("rev-parse", "--short=7", commits.now(name)).decode().strip()
    head = commits.then(commit)
    folder = ROOT / "data" / "versions" / head
    if not folder.exists():
        with tarfile.open(fileobj=io.BytesIO(git("archive", commit, "operator_agent", "registry", "evidence"))) as t:
            t.extractall(folder, filter="data")
    return head, folder


def play(folder: Path, where: str, brain: str, name: str = "") -> dict:
    try:
        p = subprocess.run(["nice", "-n", "10", sys.executable, str(HERE / "play.py"), str(folder), where, brain], cwd=ROOT, capture_output=True, text=True, env={**os.environ, "EVAL_VERSION": name},
                           timeout=60 if brain == "scripted" else 600)
        return json.loads(p.stdout.rsplit("\n@@", 1)[1].splitlines()[0])
    except subprocess.TimeoutExpired:
        return {"case": where.split("#")[1], "brain": brain, "passed": False, "found": {}, "error": "not finished in time"}
    except IndexError:
        return {"case": where.split("#")[1], "brain": brain, "passed": False, "found": {}, "error": f"it broke off: {p.stderr[-300:]}"}


def breaks(keep: bool) -> None:
    where, out = {c["id"]: w for w, c in cases()}, []
    todo = yaml.safe_load((HERE / "breaks.yaml").read_text())["breaks"]

    def one(job):
        b, case = job
        with tempfile.TemporaryDirectory(prefix="break-") as d:
            for part in ("operator_agent", "registry", "evidence"):
                shutil.copytree(ROOT / part, Path(d) / part, ignore=shutil.ignore_patterns("__pycache__"))
            for file, old, new in b["edits"]:
                text = (Path(d) / file).read_text()
                if text.count(old) != 1:
                    raise SystemExit(f"{b['id']}: the place to break is not there once in {file}")
                (Path(d) / file).write_text(text.replace(old, new))
            tries = [play(Path(d), where[case], "scripted") for _ in range(5)]  # two copies at once do not collide every time
            broken = next((t for t in tries if not t["passed"]), tries[0])
        whole = play(ROOT, where[case], "scripted")
        return {"break": b["id"], "scenario": b.get("scenario"), "what": b["what"], "case": case, "passes_whole": whole["passed"], "passes_broken": broken["passed"],
                "noticed_in": sum(not t["passed"] for t in tries), "tries": len(tries),
                "seen": broken["error"] or "; ".join(v for v in broken["found"].values() if v)}

    with ThreadPoolExecutor(4) as pool:
        out = list(pool.map(one, [(b, c) for b in todo for c in b["cases"]]))
    for r in out:
        print(f"{'noticed' if r['passes_whole'] and not r['passes_broken'] else 'NOT NOTICED' if r['passes_whole'] else 'case fails anyway':18} {r['break']:30} {r['noticed_in']}/{r['tries']} {r['case']}   {r['seen'][:150]}")
    if keep:
        (HERE / "results").mkdir(exist_ok=True)
        (HERE / "results" / "breaks.jsonl").write_text("".join(json.dumps({"version": version("now")[0], **r}, ensure_ascii=False) + "\n" for r in out))


def left_today() -> int:
    sys.path.insert(0, str(ROOT))
    from operator_agent import budget
    return min(v["for_tests"] for r, v in budget.left().items() if r.startswith("gemini:"))


PAID_MARGIN_USD = 0.12  # no play starts with less than this under the cap: a play that runs into it would fail for want of money


def paid_left() -> float:
    sys.path.insert(0, str(ROOT))
    from operator_agent import paid
    return paid.Ledger().left()


def main() -> None:
    a = argparse.ArgumentParser()
    a.add_argument("--version", default="now")
    a.add_argument("--brain", default="scripted", choices=["scripted", "free", "paid"])
    a.add_argument("--k", type=int, default=3)
    a.add_argument("--only", default="")
    a.add_argument("--calls", type=int, default=15)
    a.add_argument("--keep", action="store_true", help="write the results into evals/results")
    a.add_argument("--breaks", action="store_true")
    a.add_argument("--one-agent", action="store_true", help="one agent with every instruction and the whole pipeline in its context; the results go to <version>-one-agent")
    a.add_argument("--lesson", default="", help="show this proposed lesson as if it were promoted; the results go to <version>+<lesson>")
    o = a.parse_args()
    if o.breaks:
        return breaks(o.keep)
    name, folder = version(o.version)
    if o.one_agent:
        os.environ["EVAL_ONE_AGENT"], name = "1", f"{name}-one-agent"
    if o.lesson:
        if not (folder / "registry" / "lessons" / f"{o.lesson}.yaml").exists():
            raise SystemExit(f"no lesson {o.lesson}")
        os.environ["OPERATOR_TRY_LESSON"], name = o.lesson, f"{name}+{o.lesson}"
    chosen = [(w, c) for w, c in cases() if not o.only or c["id"] in o.only.split(",")]
    jobs, results = [(w, c, n) for n in range(o.k) for w, c in chosen], []

    def one(job):
        w, c, n = job
        if o.brain == "free" and left_today() < o.calls or o.brain == "paid" and paid_left() < PAID_MARGIN_USD:
            return None
        return {"version": name, "set": c["set"], "try": n + 1, **play(folder, w, o.brain, name)}

    with ThreadPoolExecutor({"free": 1, "paid": 7}.get(o.brain, 5)) as pool:
        results = [r for r in pool.map(one, jobs) if r]
    by_case: dict[str, list[dict]] = {}
    for r in results:
        by_case.setdefault(r["case"], []).append(r)
    for w, c in chosen:
        tries = by_case.get(c["id"], [])
        why = next((r["error"] or "; ".join(f"{k}: {v}" for k, v in r["found"].items() if v) for r in tries if not r["passed"]), "")
        print(f"{sum(r['passed'] for r in tries)}/{len(tries)} {c['set']:8} {c['id']}" + (f"   {why[:230]}" if why else ""))
    print(f"\n{name} {o.brain}: pass^{o.k} {sum(len(t) == o.k and all(r['passed'] for r in t) for t in by_case.values())} of {len(chosen)} cases; {len(jobs) - len(results)} tries not made")
    if o.keep:
        out = HERE / "results" / name / f"{o.brain}.jsonl"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in results))


if __name__ == "__main__":
    main()
