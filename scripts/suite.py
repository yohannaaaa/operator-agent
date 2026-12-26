"""Runs every test file, eight at a time (SUITE_WORKERS), each in a process of its own:  .venv/bin/python scripts/suite.py [<name>]
The output goes to data/logs/suite-<name>/, and the counts to docs/reports/figures/<name>-suite.json, from where a report takes them."""

import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def passed(texts: list[str]) -> int:
    return sum(int(n) for t in texts for n in re.findall(r"(\d+) passed", t))


def main() -> int:
    name = sys.argv[1] if len(sys.argv) > 1 else "last"
    logs = ROOT / "data" / "logs" / f"suite-{name}"
    logs.mkdir(parents=True, exist_ok=True)
    pytest = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--tb=short"]

    def one(file: Path) -> str:
        try:
            out = subprocess.run([*pytest, str(file)], cwd=ROOT, capture_output=True, text=True, timeout=100)
            text = out.stdout + out.stderr
        except subprocess.TimeoutExpired as e:
            text = f"{(e.stdout or b'').decode()}\nERROR {file.name} did not end"
        (logs / f"{file.stem}.txt").write_text(text)
        return text

    documents = ROOT / "tests" / "test_documents.py"  # comes last: it compares a report with the count that this script writes
    with ThreadPoolExecutor(int(os.environ.get("SUITE_WORKERS", 8))) as pool:
        texts = list(pool.map(one, sorted(f for f in (ROOT / "tests").glob("test_*.py") if f != documents)))
    there = subprocess.run([*pytest, "--collect-only", "tests"], cwd=ROOT, capture_output=True, text=True).stdout
    last = len(re.findall(r"^tests/test_documents\.py::", there, re.M))
    count = {"tests": int(re.search(r"(\d+) tests collected", there)[1]), "passed": passed(texts) + last,
             "commit": subprocess.run(["git", "describe", "--always", "--dirty=+changes"], cwd=ROOT, capture_output=True, text=True).stdout.strip()}

    def write() -> None:
        if name != "last":
            (ROOT / "docs" / "reports" / "figures" / f"{name}-suite.json").write_text(json.dumps(count) + "\n")
            subprocess.run([sys.executable, ROOT / "scripts" / "report_figures.py"], cwd=ROOT, check=True)

    write()
    texts.append(one(documents))
    if (really := passed(texts)) != count["passed"]:
        count["passed"] = really
        write()
    for line in (x for t in texts for x in t.splitlines() if re.match(r"(E  |FAILED|ERROR)", x)):
        print(line[:300])
    print(count)
    return count["tests"] != count["passed"]


if __name__ == "__main__":
    raise SystemExit(main())
