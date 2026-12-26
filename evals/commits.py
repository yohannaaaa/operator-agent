"""Finds a commit by the name it had when a report or a result was written. The commits were renamed on 26 December (docs/commit-map.tsv)."""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ROWS = [line.split("\t") for line in (ROOT / "docs" / "commit-map.tsv").read_text().splitlines() if not line.startswith("#")]


def now(name: str) -> str:
    """What git calls it today."""
    return next((new for old, new, *_ in ROWS if name[:7] == old), name)


def then(name: str) -> str:
    """What results call it: the name of the day it was played."""
    return next((old for old, new, *_ in ROWS if name[:7] == new), name)


def when(name: str) -> int:
    """The time of the commit, 0 if there is none of that name."""
    for old, _, at, *_ in ROWS:
        if name == old:
            return int(at)
    return int(subprocess.run(["git", "show", "-s", "--format=%ct", name], cwd=ROOT, capture_output=True, text=True).stdout.strip() or 0)
