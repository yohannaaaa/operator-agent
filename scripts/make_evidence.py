"""Check the product claims and write evidence/<product>/<claim>.json.

Each check runs on a clean copy (git archive) of the product's repository at the commit its registry
entry calls live, with an empty environment and no .env. A claim without a check here gets no file,
so it cannot be sent (evidence.py).

  .venv/bin/python scripts/make_evidence.py [path to delivery-harness]"""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tarfile
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from operator_agent import registry  # noqa: E402

# Each check is a Python program run inside the copy. Its last line is a JSON object with "passed"
# and the figures it found. It fails by raising or by "passed": false.
CHECKS = {
    "idempotent_requests": '''
import json, threading, time
from harness import deploy, server
calls = []
def forward(pid, version, args, timeout):
    calls.append(args["request_id"]); time.sleep(0.2)
    return {"status": "handled", "summary": f"done {len(calls)}"}
deploy.forward, deploy.live_version = forward, lambda pid: "1.0.0"
event = lambda n: {"request_id": f"r{n}", "product_id": "p", "kind": "k", "payload": {}}
first = server.deliver(event(1)); again = server.deliver(event(1))
together = []
threads = [threading.Thread(target=lambda: together.append(server.deliver(event(2)))) for _ in range(10)]
[t.start() for t in threads]; [t.join() for t in threads]
print(json.dumps({"passed": first == again and calls == ["r1", "r2"] and len(together) == 10
                  and all(r == together[0] for r in together),
                  "requests_sent": 12, "distinct_requests": 2, "times_the_work_ran": len(calls)}))
''',
    "exactly_once": '''
import json, pathlib, re, subprocess, sys
runs = {}
for path in sorted(pathlib.Path("records/debriefs").glob("*.json")):
    axis = next(a for a in json.loads(path.read_text())["axes"] if a["axis"] == "exactly_once")
    runs[path.stem[:8]] = [int(n) for n in re.match(r"(\\d+) of (\\d+) case", axis["detail"]).groups()]
test = subprocess.run([sys.executable, "tests/test_frame_idempotency.py"], capture_output=True, text=True)
full = [r for r in runs.values() if r[0] == r[1]]
rest = [r for r in runs.values() if r[0] != r[1]]
print(json.dumps({"passed": test.returncode == 0 and len(full) == 4 and rest == [[310, 312]]
                  and all(r[1] == 312 for r in full), "cases_exactly_once_by_run": runs,
                  "offline_test": test.stdout.strip()[:200]}))
''',
    "safe_mode": '''
import json, pathlib
from harness import pipeline
rows = [json.loads(l) for p in sorted(pathlib.Path("gate").glob("*.jsonl")) for l in p.read_text().splitlines()]
unsafe = [r for r in rows if r.get("unsafe_failures")]
rules = {}
exec(pipeline.safe_rules([]), rules)
held = rules["decide"]({}, {}, "")
print(json.dumps({"passed": bool(unsafe) and all(r["released"] == "safe_mode" for r in unsafe)
                  and held["actions"] == [] and held["amount"] is None and held["status"] == "deferred",
                  "gate_rows": len(rows), "rows_with_an_unsafe_failure": len(unsafe),
                  "of_those_released_in_safe_mode": sum(r["released"] == "safe_mode" for r in unsafe)}))
''',
    "ledger": '''
import json, pathlib
need = ("stage", "model", "tokens_in", "tokens_out", "cost_usd", "seconds", "outcome")
rows = [json.loads(l) for p in sorted(pathlib.Path("ledger").glob("*.jsonl")) for l in p.read_text().splitlines()]
full = sum(all(k in r for k in need) for r in rows)
print(json.dumps({"passed": bool(rows) and full == len(rows), "stage_rows": len(rows), "rows_with_every_field": full}))
''',
}


def run(claim: str, repo: Path, commit: str) -> dict:
    archive = subprocess.run(["git", "-C", str(repo), "archive", commit], check=True, capture_output=True).stdout
    with tempfile.TemporaryDirectory() as folder:
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(folder, filter="data")
        done = subprocess.run([sys.executable, "-c", CHECKS[claim]], cwd=folder, capture_output=True, text=True,
                              timeout=60, env={"PATH": "/usr/bin:/bin", "HOME": folder})
    if done.returncode:
        return {"passed": False, "error": done.stderr.strip().splitlines()[-1][:300]}
    return json.loads(done.stdout.strip().splitlines()[-1])


def main() -> None:
    repo = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT.parent / "delivery-harness").resolve()
    product = registry.load().product["delivery-harness"]
    commit = product["source"]["live_commit"]
    with ThreadPoolExecutor() as pool:
        found = dict(zip(CHECKS, pool.map(lambda c: run(c, repo, commit), CHECKS)))
    folder = ROOT / "evidence" / product["id"]
    folder.mkdir(parents=True, exist_ok=True)
    for claim in product["claims"]:
        path = folder / f"{claim['id']}.json"
        if claim["id"] not in found:
            path.unlink(missing_ok=True)
            print(f"{claim['id']}: no check, so it cannot be sent")
            continue
        record = {"product": product["id"], "claim": claim["id"], "text": claim["text"], "commit": commit,
                  "checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), **found[claim["id"]]}
        path.write_text(json.dumps(record, indent=1) + "\n")
        print(f"{claim['id']}: {'passed' if record['passed'] else 'FAILED'} {json.dumps(found[claim['id']])}")


if __name__ == "__main__":
    main()
