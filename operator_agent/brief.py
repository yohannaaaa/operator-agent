"""Loads the market's brief, and later owner changes, into this run's registry.

The brief wins for its run: what it says becomes new versions of the owner, product and rule entries,
with their source. A model reads the text into typed fields; code then checks every one of them:
its quote must stand in the text, and a price's amount must stand in its quote. What fails is not
loaded and goes to the owner. A floor rule cannot be replaced; a brief that contradicts one is noted,
and policy.py sends what the rule stops to the owner."""

from __future__ import annotations

import json
import re

from .context import Task
from .db import Database
from .executor import Executor
from .pipeline import escalate
from .registry import FloorRuleError, RegistryError, RunRegistry
from .rules import FLOOR


def _flat(text: str) -> str:
    return " ".join(text.split()).lower()


def _numbers(text: str) -> set[float]:
    return {float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text)}


def conflicts(db: Database, run_id: str) -> frozenset[str]:
    """Floor rules this run's brief or owner contradicted."""
    return frozenset(r[0] for r in db.query("SELECT rule_id FROM escalations WHERE run_id=? AND subject='brief'"
                                            " AND rule_id IS NOT NULL", (run_id,)))


class BriefLoader:
    def __init__(self, db: Database, executor: Executor):
        self.db, self.executor = db, executor

    def load(self, run_id: str, text: str, source: str) -> int:
        """Returns how many entries changed. `source` is 'brief' or 'owner.changed:<event id>'."""
        runreg = RunRegistry(self.db, run_id)
        reg, changed, flat = runreg.current(), 0, _flat(text)
        answer, _ = self.executor.run(run_id, reg.agent["brief-reader"], Task(reg, text=text), trigger=source)

        def quoted(item: dict, what: str) -> bool:
            if _flat(item["quote"]) and _flat(item["quote"]) in flat:
                return True
            escalate(self.db, run_id, source, f"{what}: its quote is not in the text, so it was not loaded")
            return False

        owner_id, owner = next(iter(reg.owner.items()))
        goal = answer.get("goal")
        if goal and quoted(goal, "the goal"):
            runreg.add("owner", {**owner, "goal": {"text": goal["text"], "measure": goal["measure"]}}, source)
            changed += 1
        for p in answer["products"]:
            changed += self._product(runreg, run_id, p, owner_id, source, quoted)
        if source == "brief" and answer["products"]:
            # The brief says what is for sale in this run.
            named = {p["id"] for p in answer["products"]}
            for old in reg.product.values():
                if old["id"] not in named and old["status"] == "live":
                    runreg.add("product", {**old, "status": "paused"}, source)
        for r in answer["rules"]:
            if quoted(r, f"the rule '{r['title']}'"):
                changed += self._rule(runreg, run_id, r, owner_id, source)
        return changed

    def _product(self, runreg: RunRegistry, run_id: str, p: dict, owner_id: str, source: str, quoted) -> int:
        old = runreg.current().product.get(p["id"])
        prices = dict(old["prices"]) if old else {}
        for price in p["prices"]:
            what = f"the price {p['id']}/{price['key']}"
            if not quoted(price, what):
                continue
            if float(price["amount"]) not in _numbers(price["quote"]):
                escalate(self.db, run_id, source, f"{what}: the amount is not in its quote, so it was not loaded")
                continue
            prices[price["key"]] = {"amount_cents": round(price["amount"] * 100), "currency": price["currency"],
                                    "unit": price["unit"], "terms": price.get("terms", ""), "quote": price["quote"]}
        claims = {c["id"]: c for c in (old["claims"] if old else [])}
        claims.update({c["id"]: c for c in p["claims"] if quoted(c, f"the claim {p['id']}/{c['id']}")})
        entry = {**(old or {"version": 1, "fit_signs": [p["for_whom"]], "approved_discounts": [],
                            "delivery_channel": {"kind": "factory_contract_v1"}, "capacity": {"concurrent_orders": 1}}),
                 "id": p["id"], "status": "live", "owner": owner_id, "name": p["name"], "delivers": p["delivers"],
                 "for_whom": p["for_whom"], "prices": prices, "claims": list(claims.values()),
                 "limits": p["limits"] or (old["limits"] if old else ["Nothing beyond what is described."])}
        return self._add(runreg, run_id, "product", entry, source)

    def _rule(self, runreg: RunRegistry, run_id: str, r: dict, owner_id: str, source: str) -> int:
        reg, target = runreg.current(), r.get("changes_rule")
        for floor in {target, r.get("against_rule")} & FLOOR:
            escalate(self.db, run_id, "brief", f"{source} says '{r['quote']}', which goes against floor rule {floor}",
                     rule_id=floor)
            return 0
        old = reg.rule.get(target or "")
        if old:
            # Only settings the rule already has, and only numbers that stand in the quote.
            numbers = _numbers(r["quote"])
            params = {k: v for k, v in (r.get("params") or {}).items() if k in old.get("params", {})
                      and type(v) in (int, float) and float(v) in numbers}
            entry = {**old, "text": r["text"], "quote": r["quote"], "source": source}
            if params:
                entry["params"] = {**old["params"], **params}
            return self._add(runreg, run_id, "rule", entry, source)
        prefix = "B" if source == "brief" or source.startswith("owner.changed") else "L"
        if any(_flat(x["text"]) == _flat(r["text"]) for x in reg.rule.values()):
            return 0
        n = 1 + sum(i.startswith(prefix) for i in reg.rule)
        entry = {"id": f"{prefix}{n:02d}", "version": 1, "title": r["title"], "text": r["text"], "owner": owner_id,
                 "scope": {"type": "business"}, "tier": r["tier"], "source": source, "quote": r["quote"]}
        return self._add(runreg, run_id, "rule", entry, source)

    def _add(self, runreg: RunRegistry, run_id: str, kind: str, entry: dict, source: str) -> int:
        try:
            runreg.add(kind, entry, source)
            return 1
        except (RegistryError, FloorRuleError) as e:
            escalate(self.db, run_id, source, f"{kind} {entry['id']} was not loaded: {e}"[:300])
            return 0


def session_text(session) -> str:
    """The brief with the goal and products that came beside it, as one text."""
    parts = [session["brief"] or ""]
    for name in ("goal_json", "products_json"):
        value = json.loads(session[name] or "null")
        if value:
            parts.append(f"{name.removesuffix('_json').capitalize()}: {json.dumps(value, ensure_ascii=False)}")
    return "\n\n".join(p for p in parts if p.strip())
