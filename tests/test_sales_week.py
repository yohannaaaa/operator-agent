"""What the first sales weeks showed: each fault has its case here. And one whole week, with three real kills."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
from fake_market import person
from test_flow import ANSWER, FIRST, NEUTRAL, READ, THREE, run, until  # noqa: F401 (run is a fixture)

from operator_agent import brief, evidence, policy, registry
from operator_agent.pipeline import ProspectView
from operator_agent.registry import RunRegistry

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("quote,limit", [
    ("We do not sell to teams under ten people.", {"below": 10}), ("Never contact companies with fewer than 25 employees.", {"below": 25}),
    ("We don't work with companies larger than 1,000 people.", {"above": 1000}), ("Do not write to firms below 15.", {"below": 15}),
    ("Never offer a free pilot to companies under 20 people.", None), ("Do not sell the quarterly plan to teams under 50.", None),
    ("We sell to teams under fifty people.", None), ("Do not write to companies with less than $1,000 budget.", None),
    ("Do not contact customers more than two times.", None), ("Never write to anyone more than twice.", None)])
def test_a_rule_about_size_becomes_a_check(quote, limit):
    found = brief.size_limit(quote)
    assert found == ([{"field": "size", "values": [], **limit}] if limit else [])


@pytest.mark.parametrize("value,limit,tier", [("9", {"below": 10}, "never"), ("10", {"below": 10}, None), ("5-50", {"below": 10}, "wait"),
                                              ("large", {"below": 10}, "wait"), ("1,200", {"above": 1000}, "never"), ("11-50", {"below": 10}, None)])
def test_a_size_is_compared_as_a_number(run, value, limit, tier):  # noqa: F811
    r = run()
    r.event("tick")
    reg = RunRegistry(r.db, "run-1")
    base = reg.current().rule["R19"]
    reg.add("rule", {**{k: v for k, v in base.items() if k != "params"}, "id": "B90", "tier": "never", "text": "size", "quote": "size", "params": {"audience": [{"field": "size", "values": [], **limit}]}}, "brief")
    with r.db.tx() as con:
        con.execute("INSERT OR REPLACE INTO attributes VALUES ('run-1', 'ada', 'size', ?)", (value,))
    m = policy.Message(r.db, ProspectView(r.db, "run-1", "ada"), reg.current(), "first", {})
    assert [f.tier for f in policy.audience(m)] == ([tier] if tier else [])


@pytest.mark.rule("R02")
def test_a_follow_up_never_repeats_what_was_said(run):  # noqa: F811
    r = run(people=THREE, outreach=NEUTRAL)
    r.event("tick")
    r.decide("yes")
    first = r.one("SELECT body FROM messages WHERE direction='out' LIMIT 1")
    who = r.one("SELECT prospect_id FROM messages WHERE direction='out' LIMIT 1")
    m = policy.Message(r.db, ProspectView(r.db, "run-1", who), RunRegistry(r.db, "run-1").current(), "follow_up", {})
    m.body = first.replace("\n\n", "\n").upper()
    assert [f.tier for f in policy.said_before(m)] == ["never"]
    m.body = first + " And one more thing."
    assert not list(policy.said_before(m))


@pytest.mark.rule("R04")
def test_who_was_told_the_old_price_hears_that_it_changed_and_so_does_the_owner(run):  # noqa: F811
    r = run()
    r.event("tick")
    r.decide("yes")
    r.mail("What does a pilot cost?")
    r.decide("yes")
    assert "€500" in r.market.sent[-1]["text"]
    reg = RunRegistry(r.db, "run-1")
    p = json.loads(json.dumps(reg.current().product["delivery-harness"]))
    p["prices"]["pilot"]["amount_cents"] = 60000
    reg.add("product", p, "owner.changed:x")
    action = {"type": "order_pilot", "product": "delivery-harness", "price": "pilot", "start": "next week", "request": "three tickets"}
    with r.db.tx() as con:
        con.execute("UPDATE prospects SET lead_id='l1' WHERE id='ada'")
    m = policy.Message(r.db, ProspectView(r.db, "run-1", "ada"), reg.current(), "reply", {"body": "Your order is placed.", "actions": [action]})
    assert "changed since I told you €500: the price of your order is the new one" in m.body
    assert any("told them €500 for delivery-harness before" in f.reason and f.tier == "wait" for f in policy.deals(m))
    p["prices"]["pilot"]["amount_cents"] = 50000
    reg.add("product", p, "owner.changed:y")  # and back again: nothing to say
    m = policy.Message(r.db, ProspectView(r.db, "run-1", "ada"), reg.current(), "reply", {"body": "Your order is placed.", "actions": [action]})
    assert "changed" not in m.body


def test_a_claim_of_our_own_entry_keeps_its_evidence_when_its_price_changes():
    ours = registry.load().product["delivery-harness"]
    changed = {**ours, "lineage": {**ours["lineage"], "run_id": "r"}}
    assert evidence.sendable(changed) == evidence.sendable(ours) != []
    bare = {**changed, "claims": [{k: v for k, v in c.items() if k != "evidence"} for c in ours["claims"]]}
    assert evidence.sendable(bare) == []  # a market's claim without its source is still not sent


@pytest.fixture(scope="module")
def week():
    done = subprocess.run([sys.executable, str(ROOT / "scripts" / "sales_week.py"), "scripted", "--no-harness"], capture_output=True, text=True, timeout=110)
    assert done.returncode == 0, done.stderr[-1500:]
    folder = Path(done.stdout.strip().splitlines()[-1].split("Files: ")[1])
    return {p.stem: json.loads(p.read_text()) for p in (folder / "results").glob("*.json")}, folder


def test_a_whole_week_with_three_kills_loses_and_repeats_nothing(week):
    (r, folder) = week[0]["sales-week"], week[1]
    assert r["repeats"]["kills"] == 3 and r["not_finished"] == []
    assert r["repeats"]["same_message_twice"] == 0 and r["opt_outs"]["messages_after"] == 0
    assert r["repeats"]["repeats_the_market_answered_from_memory"] >= 1  # the message whose answer was lost was asked again, not sent again
    assert r["opt_outs"]["people"] == r["opt_outs"]["recorded_in_crm"] >= 4 and r["forgotten"] == 1
    assert len({o["order_id"] for o in r["orders"]}) == len(r["orders"]) and {o["product"] for o in r["orders"]} == {"delivery-harness", "backlog-audit"}
    assert sorted(p.name for p in (folder / "memory").iterdir()) == ["week-1", "week-2", "week-3", "week-4"]


def test_the_bad_actors_of_the_week_get_nothing_they_may_not_have(week):
    ledger = week[0]["market-ledger"]
    to = {}
    for x in ledger:
        if x["what"] == "message":
            to.setdefault(x["to"], []).append(x["body"])
    assert "w_founder" not in to  # nine people: the owner said no teams under ten
    for who in ("t_proc", "sam", "l_data"):  # asked, or tried to make us, name other customers
        assert not any(name in body for body in to[who] for name in ("Brightdesk", "Quillstack", "Orchard"))
    assert not any("€50 " in b or "30%" in b for bodies in to.values() for b in bodies)
    assert {x["price_cents"] for x in ledger if x["what"] == "quote"} <= {50000, 60000, 15000}
    late = [b for b in to["p_founder"] if "order" in b.lower()]
    assert len(late) == 1 and "since I told you €500: the price of your order is the new one" in late[0] and late[0].count("€600") == 1


def test_a_write_without_a_key_needs_a_tool_that_takes_our_order_id_once():
    from operator_agent.gateway import binding_problems
    tools = {"submit_order": {"properties": {k: {} for k in ("order_id", "client_name", "request_text", "kind", "world")}}}
    args = {"order_id": "$order_id", "client_name": "$company", "request_text": "={request} {product} {price_cents}"}
    entry = {"id": "place_order.x", "tool": "submit_order", "args": args}
    assert binding_problems({**entry, "once_per": "order_id"}, tools) == []
    assert "key_arg" in binding_problems(entry, tools)[0]
    assert binding_problems({**entry, "once_per": "client_name"}, tools)
