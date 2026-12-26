"""The paid key. Three may use it: our own evals, our own sales week and, by the owner's word of 26 Dec 2026, a run in Sim Hours, there only when the
provider has refused a free Gemini route for the day (models.Models). Every route in the registry stays a free one; none can name this key.

MAX_PAID_USD is the hard cap over all time, in this file. Before a call is sent, the most it can cost is booked in one ledger that all processes and
all worktrees share; when that would pass the cap, the call is not made. Afterwards the booking is replaced by what the provider says it charged. A call
whose price we never heard keeps the full booking. The provider is told the highest price per token we accept, so a dearer one cannot be chosen.
RESERVE_USD of the cap can be used by a run only.

One model stands in for both free ones of the runs: OpenRouter sells gemini-3.5-flash-lite, and does not sell gemini-2.5-flash."""

from __future__ import annotations

import json
import os
import random
import sqlite3
import subprocess
import time
import urllib.error
import urllib.request
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from . import config

ROOT = Path(__file__).resolve().parent.parent
MAX_PAID_USD = 2.50
RESERVE_USD = 0.30  # of the cap: the last cents that evals and the sales week leave for a run in Sim Hours, by the owner's word of 26 Dec
MODEL = "google/gemini-3.5-flash-lite"
USD_IN, USD_OUT = 0.30e-6, 2.50e-6  # a token, from OpenRouter's public list on 26 Dec 2026
KEY = "OPENROUTER_PAID_API_KEY"
URL = "https://openrouter.ai/api/v1/chat/completions"
OUTPUT_TOKENS = 4000
TRIES = 4
RUN = "run"  # the purpose of a call for a run in Sim Hours


class CapReached(Exception):
    """The next call could pass the cap, so it is not made."""


def ledger_path() -> Path:
    if os.environ.get("OPERATOR_PAID_DB"):
        return Path(os.environ["OPERATOR_PAID_DB"])
    common = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
    return Path(common).parent / "data" / "paid_calls.db"


class Ledger:
    def __init__(self, path: Path | None = None):
        self.path = path or ledger_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._open()) as con:
            con.execute("CREATE TABLE IF NOT EXISTS calls (id INTEGER PRIMARY KEY, at TEXT NOT NULL, purpose TEXT NOT NULL, agent TEXT, model TEXT NOT NULL,"
                        " tokens_in INTEGER, tokens_out INTEGER, usd REAL NOT NULL, settled INTEGER NOT NULL DEFAULT 0, result TEXT)")

    def _open(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=30, isolation_level=None)

    def left(self) -> float:
        """What evals and the sales week may still spend."""
        return MAX_PAID_USD - RESERVE_USD - self.spent()

    def begin(self, most_usd: float, purpose: str, agent: str | None) -> int:
        with closing(self._open()) as con:
            con.execute("BEGIN IMMEDIATE")  # two processes cannot both take the last cents
            spent = con.execute("SELECT COALESCE(SUM(usd), 0) FROM calls").fetchone()[0]
            kept = 0.0 if purpose == RUN else RESERVE_USD
            if spent + most_usd > MAX_PAID_USD - kept:
                con.execute("ROLLBACK")
                raise CapReached(f"${spent:.4f} of ${MAX_PAID_USD:.2f} is spent or booked, and ${kept:.2f} is kept for a run")
            row = con.execute("INSERT INTO calls (at, purpose, agent, model, usd) VALUES (?,?,?,?,?)",
                              (datetime.now(timezone.utc).isoformat(timespec="seconds"), purpose, agent, MODEL, most_usd)).lastrowid
            con.execute("COMMIT")
            return row

    def settle(self, row: int, usd: float | None, tokens_in: int, tokens_out: int, result: str) -> None:
        with closing(self._open()) as con:
            con.execute("UPDATE calls SET usd=COALESCE(?, usd), settled=?, tokens_in=?, tokens_out=?, result=? WHERE id=?", (usd, usd is not None, tokens_in, tokens_out, result, row))

    def rows(self) -> list[dict]:
        with closing(self._open()) as con:
            con.row_factory = sqlite3.Row
            return [dict(r) for r in con.execute("SELECT * FROM calls ORDER BY id")]

    def spent(self) -> float:
        return sum(r["usd"] for r in self.rows())


class PaidModels:
    """Takes the place of operator_agent.models.Models. `m` is that module: its schema check and its answer types are used, so a paid answer is
    held to the same rules as a free one."""

    def __init__(self, m, purpose: str, ledger: Ledger | None = None, tries: int = TRIES, limit_s: float = 60.0):
        self.m, self.purpose, self.ledger, self.tries, self.limit_s = m, purpose, ledger or Ledger(), tries, limit_s

    def complete(self, routes: list[str], system: str, user: str, schema: dict, agent: str | None = None):
        fault, calls, errors, t0, used, usd = "", [], [], time.monotonic(), [0, 0], 0.0
        route = f"openrouter-paid:{MODEL}"
        for n in range(self.tries):
            try:
                text, finish, tokens_in, tokens_out, cost = self.m._calls.submit(self._call, system, user + fault, agent).result(timeout=self.limit_s)
                used, usd = [used[0] + tokens_in, used[1] + tokens_out], usd + cost
                answer = self.m.check_answer(text, finish, schema)
                calls.append((route, "answered"))
                return answer, self.m.Usage(route, *used, round(time.monotonic() - t0, 2), usd, calls)
            except CapReached as e:
                raise self.m.ModelError(f"the cap on paid calls: {e}", calls) from None
            except self.m.BadAnswer as e:
                calls.append((route, "not usable"))
                errors.append(str(e)[:300])
                fault = f"\n\n## your last answer could not be used\n{e}\nAnswer again with one complete JSON object that fits the schema."
                if sum(r == "not usable" for _, r in calls) == 2:
                    break
            except urllib.error.HTTPError as e:
                calls.append((route, "refused" if e.code == 429 else "failed"))
                errors.append(f"HTTP {e.code}")
                if e.code not in (408, 429, 500, 502, 503, 504):
                    break
                time.sleep(2 ** n * random.uniform(1, 1.5))
            except (OSError, ValueError, KeyError, IndexError) as e:
                calls.append((route, "failed"))
                errors.append(type(e).__name__)
        raise self.m.ModelError("; ".join(errors), calls)

    def _call(self, system: str, user: str, agent: str | None) -> tuple[str, str | None, int, int, float]:
        if not (key := config.get(KEY)):
            raise self.m.ModelError(f"{KEY} is not set")
        most = (len((system + user).encode()) + 200) * USD_IN + OUTPUT_TOKENS * USD_OUT  # a token is at least one byte
        row = self.ledger.begin(most, self.purpose, agent)
        body = {"model": MODEL, "temperature": 0.2, "max_tokens": OUTPUT_TOKENS, "response_format": {"type": "json_object"}, "usage": {"include": True},
                "provider": {"max_price": {"prompt": USD_IN * 1e6, "completion": USD_OUT * 1e6}},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        req = urllib.request.Request(URL, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": "operator-agent", "Authorization": f"Bearer {key}"})
        try:
            with urllib.request.urlopen(req, timeout=self.limit_s) as r:
                res = json.loads(r.read())
        except urllib.error.HTTPError as e:
            self.ledger.settle(row, 0.0, 0, 0, f"HTTP {e.code}")  # refused: nothing was made and nothing is charged
            raise
        u = res.get("usage") or {}
        cost = u.get("cost")
        self.ledger.settle(row, cost, u.get("prompt_tokens", 0), u.get("completion_tokens", 0), "answered" if res.get("choices") else "no answer")
        if "choices" not in res:
            raise ValueError("no answer")
        choice = res["choices"][0]
        return ((choice.get("message") or {}).get("content") or "", choice.get("finish_reason"), u.get("prompt_tokens", 0), u.get("completion_tokens", 0), most if cost is None else cost)
