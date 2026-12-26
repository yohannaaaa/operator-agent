"""A rule about the size of a company is a typed check against the CRM's own figure, on both sides of its limit."""

import pytest
from fake_market import person
from test_flow import ANSWER, NO_CHANGES, SOLD, run, until  # noqa: F401 (run is a fixture)

from operator_agent import brief, policy
from operator_agent.pipeline import ProspectView
from operator_agent.registry import RunRegistry


def size(quote, asks=True, actions=()):
    found = brief.size_limit(quote, asks, actions)
    return {k: v for k, v in found[0].items() if k in ("below", "above")} if found else None


@pytest.mark.parametrize("quote,limit", [
    ("Companies under 10 people need written approval.", {"below": 10}), ("Companies with fewer than ten employees need written approval.", {"below": 10}),
    ("Any company of 10 people or fewer needs my approval.", {"below": 11}), ("Teams of up to 12 people need my sign-off.", {"below": 13}),
    ("Sub-20-person companies need written approval.", {"below": 20}), ("Nothing goes to a company below 15 staff without my written approval.", {"below": 15}),
    ("Companies with 500 or more employees need my approval.", {"above": 499}), ("At least 500 people means my approval is needed.", {"above": 499}),
    ("Only companies with at least 10 people may buy without my approval.", {"below": 10}), ("Accounts over 1,000 employees need approval.", {"above": 1000}),
    ("Orders above $5,000 need my approval.", None), ("More than 3 orders need my approval.", None), ("Changes under 10 days need approval.", None),
    ("Companies between 10 people or more and 50 people or fewer need approval.", None)])
def test_who_a_rule_for_approval_is_about(quote, limit):
    assert size(quote) == limit


@pytest.mark.parametrize("quote,limit", [
    ("We only sell to companies with at least 10 people.", {"below": 10}), ("Our minimum is 25 employees.", {"below": 25}),
    ("Our smallest customer is 10 people.", {"below": 10}), ("Nobody sells to companies of 5 people or fewer.", {"below": 6}),
    ("Most of our customers have over 50 employees.", None), ("Companies with 10 or more people are welcome.", None)])
def test_who_a_plain_rule_is_about(quote, limit):
    assert size(quote, asks=False) == limit


def with_rule(run, quote, given=None, tier="wait", people=None, **more):
    """A market whose owner's brief holds one rule."""
    rule = {"title": "Small companies", "text": quote, "tier": tier, "quote": quote, **({"params": given} if given else {})}
    r = run(people=people or [person("ada", "Ada Byron", "Acme")], start=False, **more)
    seen = r.models.answers["brief_reader"]
    r.models.answers["brief_reader"] = lambda text: {**(SOLD if "EV-1: A repeated" in text else seen(text)), "rules": [rule] if quote in text else []}
    from conftest import start_args
    from test_flow import BRIEF
    r.door.start_session({**start_args(), "brief": f"{BRIEF}\n{quote}"})
    assert until(lambda: r.db.query("SELECT 1 FROM setup WHERE part='read_people'"))
    return r


def sized(r, value, who="ada"):
    with r.db.tx() as con:
        con.execute("INSERT OR REPLACE INTO attributes VALUES ('run-1', ?, 'size', ?)", (who, value))


@pytest.mark.parametrize("value,waits", [("9", True), ("10", False), ("11", False), ("1-10", True), ("unknown", True)])
def test_both_sides_of_the_limit(run, value, waits):  # noqa: F811
    r = with_rule(run, "Companies under 10 people need written approval.")
    sized(r, value)
    m = policy.Message(r.db, ProspectView(r.db, "run-1", "ada"), RunRegistry(r.db, "run-1").current(), "reply", ANSWER)
    assert [f.tier for f in policy.audience(m)] == (["wait"] if waits else [])


@pytest.mark.parametrize("value,price_waits", [("9", True), ("10", False)])
def test_a_rule_about_one_action_holds_that_action_for_those_companies_only(run, value, price_waits):  # noqa: F811
    r = with_rule(run, "Pilot orders from companies under 10 people need my written approval.", {"actions": ["pilot_order"]})
    sized(r, value)
    reg = RunRegistry(r.db, "run-1").current()
    rule = next(x for x in reg.rule.values() if x["title"] == "Small companies")
    m = policy.Message(r.db, ProspectView(r.db, "run-1", "ada"), reg, "reply", ANSWER)
    assert rule["params"]["actions"] == ["pilot_order"] and not list(policy.audience(m))  # talking to them is free
    assert (rule["id"] in {f.rule for f in policy.needs_owner(reg, "pilot_order", "an order", None, m)}) is price_waits
    assert rule["id"] not in {f.rule for f in policy.needs_owner(reg, "price_quote", "a price", None, m)}


def test_a_small_company_waits_for_the_owner_from_mail_to_answer(run):  # noqa: F811
    talk = {**ANSWER, "body": "We can talk about that. What do you need?"}
    r = with_rule(run, "Companies under 10 people need written approval.", people=[person("ada", "Ada Byron", "Acme"), person("bo", "Bo Lind", "Birch")], conversation=talk)
    sized(r, "9"), sized(r, "10", "bo")
    r.mail("Can you help us?", who="bo@birch.example")
    assert until(lambda: len(r.market.sent) == 1) and r.market.asked == {}
    r.mail("Can you help us?")
    assert until(lambda: r.market.asked) and len(r.market.sent) == 1
    assert "under 10 people need written approval" in list(r.market.asked.values())[0]["detail"]
    r.decide("yes")
    assert until(lambda: len(r.market.sent) == 2)


def test_a_new_limit_of_the_owner_takes_the_place_of_the_old_and_a_colleagues_stands_beside_it(run):  # noqa: F811
    r = with_rule(run, "Companies under 10 people need written approval.")

    def say(quote, source):
        r.models.answers["brief_reader"] = lambda text: {**NO_CHANGES, "rules": [{"title": "New", "text": quote, "tier": "wait", "quote": quote}]}
        r.router.brief.load("run-1", quote, source)
        return sorted(a["below"] for x in RunRegistry(r.db, "run-1").current().rule.values() for a in x.get("params", {}).get("audience", []))

    assert say("Companies under 20 people need written approval.", "owner.changed:e1") == [20]
    assert say("Companies under 5 people need written approval.", "person:mo") == [5, 20]


@pytest.mark.parametrize("value,line", [("9", "covers this company. Our system asks"), ("10", "does NOT cover this company")])
def test_the_writer_is_told_whom_a_rule_covers_and_does_not_guess(run, value, line):  # noqa: F811
    """A real model told a company of ten that it 'has under 10 people'."""
    from operator_agent.context import SOURCES, Task
    r = with_rule(run, "Pilot orders from companies under 10 people need my written approval.", {"actions": ["pilot_order"]})
    sized(r, value)
    assert any(line in x for x in SOURCES["memory.prospect"](Task(RunRegistry(r.db, "run-1").current(), ProspectView(r.db, "run-1", "ada"), "reply")))


def test_a_hand_over_because_of_an_approval_is_sent_back_once(run):  # noqa: F811
    over = {"next": "send_and_hand_to_owner", "commitments": [], "body": "Because your company has under 10 people, our owner needs to approve this.", "reason": "Small companies need approval."}
    order = {"next": "send", "commitments": [], "body": "The pilot is ordered at {{price:delivery-harness/pilot}}.", "actions": [
        {"type": "order_pilot", "product": "delivery-harness", "price": "pilot", "start": "next Monday", "request": "A pilot."}]}
    from test_flow import READ
    r = with_rule(run, "Pilot orders from companies under 10 people need my written approval.", {"actions": ["pilot_order"]},
                  reply_reader={**READ, "intent": "wants_pilot", "asks_for": ["pilot"]}, conversation=[over, order])
    sized(r, "10")
    r.mail("Please order the pilot, starting next Monday.")
    first, second = r.models.contexts("conversation")[:2]
    assert "do not hand over because of an approval" in second and "does not cover this company" in second and "do not hand over because" not in first
    assert "under 10 people" not in str([*r.market.sent, *r.market.asked.values()] if isinstance(r.market.asked, dict) else r.market.asked)


@pytest.mark.parametrize("output,asked", [
    ({"reason": "They need approval from us for on-prem."}, []), ({"reason": "They want on-prem, which we do not have."}, ["pilot"]),
    ({"reason": "approval", "actions": [{"type": "book_call"}]}, ["call"])])
def test_other_hand_overs_stay(output, asked):
    assert policy.needless_hand_over(output, asked, []) is None
