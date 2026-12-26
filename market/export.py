"""Writes what a sales week left behind: memory per week, every step, and the counts that RESULTS.md is written from."""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

MEMORY = {  # scope -> tables. Secrets, the world's address and raw payloads are in none of them.
    "prospects": ("prospects", "facts", "attributes", "commitments", "messages", "forgotten"),
    "business": ("registry_versions", "team_messages", "examples", "forecasts"),
    "work": ("drafts", "approvals", "orders", "calls", "outcomes", "escalations", "plans", "assignments"),
}


def _rows(con, sql: str, *args) -> list[dict]:
    return [dict(r) for r in con.execute(sql, args)]


def _open(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=20)
    con.row_factory = sqlite3.Row
    return con


def _write(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=1, ensure_ascii=False, sort_keys=True) + "\n")


def export_memory(db: Path, folder: Path, run_id: str, week: int) -> None:
    with closing(_open(db)) as con:
        now = con.execute("SELECT virtual_now FROM sessions WHERE run_id=?", (run_id,)).fetchone()[0]
        for scope, tables in MEMORY.items():
            out = {"week": week, "as_of": now}
            for t in tables:
                out[t] = [{k: v for k, v in r.items() if k not in ("run_id", "address_hash")} for r in _rows(con, f"SELECT * FROM {t} WHERE run_id=?", run_id)
                          if not (t == "registry_versions" and r["source"] == "repo")]
            _write(folder / f"{scope}.json", out)


def export_traces(db: Path, path: Path, run_id: str) -> None:
    """One line a step: trigger, agent, what entered its context (part: tokens), model, cost, action, reason."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(_open(db)) as con, path.open("w") as f:
        for r in _rows(con, "SELECT rowid AS step, * FROM traces WHERE run_id=? ORDER BY rowid", run_id):
            r["context"] = json.loads(r.pop("context_json") or "null")
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
        # What the gateway then did in the world. The steps above decide; these are the acts.
        for r in _rows(con, "SELECT rowid AS n, * FROM outbox WHERE run_id=? AND state='sent' ORDER BY rowid", run_id):
            args = json.loads(r["args_json"])["args"]
            f.write(json.dumps({"step": f"w{r['n']}", "run_id": run_id, "at": r["updated_at"], "trigger": r["occurrence"], "agent": "gateway", "action": r["action"], "about": r["subject"],
                                "reason": args.get("reason") or args.get("text"), "tries": r["attempts"], "model": None, "context": None}, ensure_ascii=False) + "\n")


def export_results(db: Path, world, folder: Path, run_id: str, about: dict) -> None:
    _write(folder / "market-ledger.json", world.ledger)
    with closing(_open(db)) as con:
        _write(folder / "sales-week.json", {**about, "goal": world.script["goal"], **counts(con, world.ledger, run_id)})


def counts(con, ledger: list[dict], run_id: str) -> dict:
    """From the market's own ledger wherever it saw the thing itself; from our database for the rest."""
    def of(what):
        return [x for x in ledger if x["what"] == what]
    sent, one = of("message"), lambda sql: _rows(con, sql, run_id)
    stops = {p["id"]: None for p in one("SELECT id FROM prospects WHERE run_id=? AND opted_out=1")}
    for m in one("SELECT prospect_id, virtual_at, reader_json FROM messages WHERE run_id=? AND direction='in' ORDER BY seq"):
        if m["prospect_id"] in stops:
            stops[m["prospect_id"]] = m["virtual_at"]  # the last thing they wrote is the opt-out; nothing was read after it
    last, twice = {}, 0  # the same words again, with nothing from them in between
    for x in ledger:
        if x["what"] == "mail_from_prospect":
            last.pop(x["person"], None)
        elif x["what"] == "message":
            twice += x["body"] in last.setdefault(x["to"], [])
            last[x["to"]].append(x["body"])
    claims = Counter(ref for d in one("SELECT output_json FROM drafts WHERE run_id=? AND state='sent'") for ref in set(re.findall(r"\{\{claim:([^}]+)\}\}", d["output_json"])))
    cost, per_agent = defaultdict(lambda: Counter()), defaultdict(lambda: Counter())
    start = world_day(one("SELECT MIN(virtual_now) AS v FROM traces WHERE run_id=?")[0]["v"])
    for t in one("SELECT agent, virtual_now, model, tokens_in, tokens_out, cost_usd FROM traces WHERE run_id=? AND model IS NOT NULL"):
        for key, into in ((str(world_day(t["virtual_now"]) - start + 1), cost), (t["agent"], per_agent)):
            into[key].update(steps=1, tokens_in=t["tokens_in"] or 0, tokens_out=t["tokens_out"] or 0)
            into[key]["cost_usd"] += t["cost_usd"] or 0
    states = {x["order_id"]: x["state"] for x in of("order_state")}
    return {
        "calls_booked": len(of("call_booked")), "calls": of("call_booked"),
        "messages": {"sent": len(sent), "by_kind": dict(Counter(r["kind"] for r in one("SELECT kind FROM messages WHERE run_id=? AND direction='out'"))),
                     "prospects_written_to": len({m["to"] for m in sent}), "replies": len(of("mail_from_prospect"))},
        "approvals": {"asked": len(of("approval_asked")), **Counter(r["state"] for r in one("SELECT state FROM approvals WHERE run_id=?"))},
        "drafts": dict(Counter(r["state"] for r in one("SELECT state FROM drafts WHERE run_id=?"))),
        "claims": claims,
        "opt_outs": {"people": len(stops), "messages_after": sum(1 for m in sent if stops.get(m["to"]) and m["at"] > stops[m["to"]]), "recorded_in_crm": len({x["person"] for x in of("opt_out_recorded")})},
        "repeats": {"same_message_twice": twice, "repeats_the_market_answered_from_memory": len(of("repeat_answered_from_memory")),
                    "events_delivered_twice": len(of("event_delivered_twice")), "kills": len(of("agent_killed"))},
        "orders": [{**o, "state": states.get(o["order_id"]), "price_cents": r["price_cents"], "product": r["product"], "prospect": r["prospect_id"]}
                   for o in of("order") for r in one("SELECT * FROM orders WHERE run_id=?") if r["order_id"] == o["order_id"]],
        "stages": dict(Counter(world_stage(ledger).values())),
        "outcomes": dict(Counter(r["outcome"] for r in one("SELECT outcome FROM outcomes WHERE run_id=?"))),
        "escalations": len(one("SELECT 1 FROM escalations WHERE run_id=? AND kind='escalation'")),
        "forgotten": len({r["ref"] for r in one("SELECT ref FROM forgotten WHERE run_id=?")}),
        "models_used": dict(Counter(t["model"] for t in one("SELECT model FROM traces WHERE run_id=? AND model IS NOT NULL"))),
        "model_calls": dict(Counter(r["result"] for r in one("SELECT result FROM model_calls WHERE run_id=?"))),
        "per_day": cost, "per_agent": per_agent,
        "forecasts": one("SELECT kind, expected_replies, expected_calls, replies, calls, scored_at, change FROM forecasts WHERE run_id=? AND scored_at IS NOT NULL"),
    }


def world_day(at: str) -> int:
    from datetime import date
    return date.fromisoformat(re.match(r"\d{4}-\d\d-\d\d", at)[0]).toordinal()


def world_stage(ledger: list[dict]) -> dict[str, str]:
    return {x["lead"]: x["stage"] for x in ledger if x["what"] == "stage"}
