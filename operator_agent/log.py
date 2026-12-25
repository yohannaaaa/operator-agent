"""Operational log: one JSON line per event in data/logs/operator.jsonl.

Callers pass ids and outcomes only, never tool arguments: those can hold tokens and mail."""

from __future__ import annotations

import json
import threading
import time

from . import config

_lock = threading.Lock()


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def log(event: str, **fields) -> None:
    line = json.dumps({"t": now_iso(), "event": event, **fields}, sort_keys=True)
    path = config.data_dir() / "logs" / "operator.jsonl"
    with _lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as f:
            f.write(line + "\n")
        print(line[:400], flush=True)
