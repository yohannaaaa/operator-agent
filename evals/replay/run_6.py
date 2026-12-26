"""Practice run 6 again, with its delays at a tenth, in a market that does one thing at a time. The mail comes when start_session has answered.

  .venv/bin/python evals/replay/run_6.py old:cd1d8be new:HEAD > docs/reports/figures/run-6-timing.jsonl

Each version is taken from git and played three times. The answers of the models are fixed; only the waiting is measured. The delays: 20 seconds for a
question to a person, 7 for a text read by a model, 2 for a mail read or written. pytest finds the part below in the copy of each version."""
import json
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

if __name__ == "__main__":
    root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root / "evals"))
    import commits
    for word in sys.argv[1:]:
        code, commit = word.split(":")
        commit = subprocess.run(["git", "rev-parse", "--short=7", commits.now(commit)], cwd=root, capture_output=True, text=True, check=True).stdout.strip()
        with tempfile.TemporaryDirectory(prefix="replay-") as d:
            subprocess.run(f"git archive {commit} | tar x -C '{d}'", shell=True, cwd=root, check=True)
            (Path(d) / "tests" / "test_replay.py").write_text(Path(__file__).read_text())
            tries = [subprocess.Popen([sys.executable, "-m", "pytest", "-q", "-s", "-p", "no:cacheprovider", "tests/test_replay.py"], cwd=d, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for _ in range(3)]
            for t in tries:
                line = next(x for x in t.communicate(timeout=60)[0].splitlines() if "REPLAY " in x)
                print(json.dumps({"code": code, "commit": commits.then(commit), **json.loads(line.split("REPLAY ", 1)[1])}), flush=True)
    raise SystemExit

from test_practice_world import *  # noqa: E402, F403
from test_sales import DONE, WANTS  # noqa: E402
def test_timing(db, tmp_path):
    root = tmp_path / "registry"; shutil.copytree(config.ROOT / "registry", root)
    world, one = Recorded(), threading.Lock()
    class Serial:
        def __getattr__(self, n): return getattr(world, n)
        def tools(self, *a): return world.tools(*a)
        def __call__(self, url, token, tool, args, timeout_s=None):
            with one:
                time.sleep(2.0 if tool == "ask_person" else 0.02)
                marks.append((round(time.monotonic() - t0, 1), tool, str(args.get("question", ""))[:50]))
                return world(url, token, tool, args) if timeout_s is None else world(url, token, tool, args, timeout_s=timeout_s)
    marks = []
    def reader(text): time.sleep(0.7); return reads_the_texts(text)
    def conv(text): time.sleep(0.2); return DONE
    models = ScriptedModels(brief_reader=reader, reply_reader=lambda t: time.sleep(0.2) or WANTS, conversation=conv, outreach=ANSWER,
        discovery={"done": False, "topic": "x", "question": "Who decides on a refund?"}, answer_reader={"verdict": "unclear", "quote": "A general remark."})
    router = Router(db, WorldGateway(db, Serial(), backoff_s=0.01), models, root, retry_s=0.05, inline_s=4.5)
    door = FrontDoor(db, stop_drain_s=2, router=router); router.start(); t0 = time.monotonic()
    door.start_session({**start_args(), **SEEN["session"]}); t_start = time.monotonic() - t0
    mail = time.monotonic() - t0; a = door.deliver(seen_event("p1-mail")); ans = time.monotonic() - t0
    until(lambda: any(t == "teamchat_request_approval" for _, t, _ in marks), 20) if until.__code__.co_argcount > 1 else time.sleep(12)
    req = next((m for m, t, _ in marks if t == "teamchat_request_approval"), None)
    ask = next((m for m, t, _ in marks if t == "ask_person"), None)
    print("REPLAY", json.dumps(dict(session_open_s=round(t_start*10), mail_to_request_s=req and round((req - mail)*10), first_answer_after_start_s=ask and round(ask*10), answer=a["status"], answered_after_s=round((ans - mail) * 10))))
    router.close()
