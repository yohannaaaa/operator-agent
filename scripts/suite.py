"""Runs every test file, eight at a time, each in a process of its own:  .venv/bin/python scripts/suite.py [<name>]
The output goes to data/logs/suite-<name>/, and the counts to docs/reports/data/<name>-suite.json, from where a report takes them."""

import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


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

    with ThreadPoolExecutor(8) as pool:
        texts = list(pool.map(one, sorted((ROOT / "tests").glob("test_*.py"))))
    there = subprocess.run([*pytest, "--collect-only", "tests"], cwd=ROOT, capture_output=True, text=True).stdout
    count = {"tests": int(re.search(r"(\d+) tests collected", there)[1]), "passed": sum(int(n) for t in texts for n in re.findall(r"(\d+) passed", t)),
             "commit": subprocess.run(["git", "describe", "--always", "--dirty=+changes"], cwd=ROOT, capture_output=True, text=True).stdout.strip()}
    for line in (x for t in texts for x in t.splitlines() if re.match(r"(E  |FAILED|ERROR)", x)):
        print(line[:300])
    if name != "last":
        (ROOT / "docs" / "reports" / "data").mkdir(exist_ok=True)
        (ROOT / "docs" / "reports" / "data" / f"{name}-suite.json").write_text(json.dumps(count) + "\n")
    print(count)
    return count["tests"] != count["passed"]


if __name__ == "__main__":
    raise SystemExit(main())
