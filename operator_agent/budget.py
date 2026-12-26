"""Counts the free model calls of the day and keeps a share of them for the runs.

The limits belong to the key, so every process that uses it writes to one small ledger, data/model_calls.db: the server,
the rehearsals, the evals and our own sales week. The server's calls are for a run and are never held back here. All
others stop where the reserve in registry/budget.yaml begins. A call counts from the moment it is sent, unless the
provider refused it."""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from . import config

RUN, TEST = "run", "test"


@lru_cache
def settings() -> dict:
    return yaml.safe_load((config.ROOT / "registry" / "budget.yaml").read_text())


def purpose() -> str:
    """Only the server says 'run' (server.py). Whoever says nothing is a test."""
    return RUN if os.environ.get("OPERATOR_CALLS_FOR") == RUN else TEST


def today() -> str:
    return datetime.now(timezone.utc).astimezone(ZoneInfo(settings()["day_ends_in"])).date().isoformat()


def _open() -> sqlite3.Connection:
    path = Path(os.environ.get("OPERATOR_CALLS_DB", config.ROOT / "data" / "model_calls.db"))
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=10, isolation_level=None)
    con.execute("CREATE TABLE IF NOT EXISTS calls (id INTEGER PRIMARY KEY, at TEXT NOT NULL, day TEXT NOT NULL, route TEXT NOT NULL,"
                " purpose TEXT NOT NULL, refused INTEGER NOT NULL DEFAULT 0)")
    return con


def used(route: str) -> int:
    with closing(_open()) as con:
        return con.execute("SELECT COUNT(*) FROM calls WHERE day=? AND route=? AND refused=0", (today(), route)).fetchone()[0]


def begin(route: str) -> int | None:
    """Note a call before it is sent. None: this one may not be made, because what is left is for the runs."""
    limit = settings()["routes"].get(route)
    with closing(_open()) as con:
        con.execute("BEGIN IMMEDIATE")  # two processes cannot both take the last free one
        n = con.execute("SELECT COUNT(*) FROM calls WHERE day=? AND route=? AND refused=0", (today(), route)).fetchone()[0]
        if purpose() == TEST and limit and n >= limit["per_day"] - limit["reserve"]:
            con.execute("ROLLBACK")
            return None
        row = con.execute("INSERT INTO calls (at, day, route, purpose) VALUES (?,?,?,?)",
                          (datetime.now(timezone.utc).isoformat(timespec="seconds"), today(), route, purpose())).lastrowid
        con.execute("COMMIT")
        return row


def refused(row: int) -> None:
    with closing(_open()) as con:
        con.execute("UPDATE calls SET refused=1 WHERE id=?", (row,))


def left() -> dict[str, dict]:
    return {r: {"used": used(r), **s, "for_tests": max(0, s["per_day"] - s["reserve"] - used(r))} for r, s in settings()["routes"].items()}
