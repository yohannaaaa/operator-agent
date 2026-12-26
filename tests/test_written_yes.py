"""The tutors' notes before practice run 4: replies without decimals, people only from the world's list, and a rule of the owner
that wants a written yes."""

import json

import pytest
from conftest import event, start_args
from test_flow import NO_CHANGES, READ, until
from test_practice_world import NOTE, practice, seen_event  # noqa: F401 (practice is a fixture)
from test_sales import CALL, DONE, ORDER, PLAIN, WANTS, deal, says  # noqa: F401 (deal is a fixture)

from operator_agent import brief, people
from operator_agent.registry import RunRegistry
from operator_agent.relay import handle, storable

RULE = "Every pilot order needs my written approval."


# ---- replies ------------------------------------------------------------------------------------------
def decimals(value):
    if isinstance(value, dict):
        return [d for k, v in value.items() for d in decimals(k) + decimals(v)]
    return [d for v in value for d in decimals(v)] if isinstance(value, (list, tuple)) else [value] if isinstance(value, float) else []


def test_no_reply_of_any_tool_has_a_decimal_number(deal):  # noqa: F811
    door, world, db = deal
    replies = []

    def call(tool, args):
        replies.append((tool, *handle(door, {"kind": "call", "tool": tool, "args": args})))
    call("status", {})
    call("start_session", {**start_args(), "run_id": "run-1"})
    call("describe", {})
    for e in (seen_event("p1-mail"), seen_event("p1-mail"), seen_event("p2-optout"), seen_event("p-owner-change"), seen_event("p-tick"), event("odd", "tick", day=1.5, price=0.25)):
        call("deliver", e)
    call("status", {})
    for _ in range(2):
        call("stop", {"stop_id": "s1", "reason": "test", "virtual_now": "2026-12-28T10:00:00Z"})
    call("deliver", seen_event("p3-airgap"))
    assert {t for t, *_ in replies} == {"describe", "status", "start_session", "deliver", "stop"} and all(error is None for *_, error in replies)
    assert [(t, d) for t, out, _ in replies for d in decimals(out)] == []


def test_what_leaves_for_the_relay_can_be_stored():
    given = {"a": 1.5, "b": [2.0, {"c": 0.1}], "d": True, "e": None, "f": 3, "g": "1.5"}
    assert storable(given) == {"a": "1.5", "b": [2, {"c": "0.1"}], "d": True, "e": None, "f": 3, "g": "1.5"} and decimals(storable(given)) == []


# ---- people --------------------------------------------------------------------------------------------
PEOPLE = [{"id": "p_owner", "name": "Samira Patel", "title": "Practice Owner", "role": "owner"}, {"id": "p7", "name": "Lee Wong", "title": "Head of Operations", "role": "colleague"},
          {"id": "p_fin", "name": "Ana Cruz", "title": "Finance Controller", "role": "owner-finance"}]


@pytest.mark.parametrize("text,found,unknown", [
    ("Check with our Finance Controller before committing start dates.", ["p_fin"], []), ("Check with Finance Controller (owner_finance) first.", ["p_fin"], []),
    ("Ask Lee Wong about start dates.", ["p7"], []), ("Ask p7 about start dates.", ["p7"], []), ("Check start dates with the Head of Ops.", ["p7"], []),
    ("Check with our Legal Counsel (owner_legal) and Finance Controller (owner_finance).", ["p_fin"], ["owner_legal"]), ("Check with our Ops Lead (owner_ops).", [], ["owner_ops"]),
    ("Start dates are settled on day 7 by the lead.", [], [])])
def test_a_rule_names_people_by_id_name_or_role(text, found, unknown):
    assert people.named_in(text, PEOPLE) == (found, unknown)


def test_a_prospect_is_never_taken_for_staff(practice):  # noqa: F811
    door, world, db = practice
    assert until(lambda: db.query("SELECT 1 FROM team_messages WHERE done=1"))

    class World:
        def unavailable(self, run_id):
            return {}

        def read(self, run_id, intent):
            return [{"id": "p_owner", "role": "owner"}] if intent == "list_team" else [
                {"id": i, "name": i, "role": "x", "company": "Home"} for i in ("p_owner", "p1_cto", "x1")]
    assert [p["id"] for p in people.staff(db, World(), "run-1")] == ["p_owner", "x1"]


@pytest.mark.rule("R24")
@pytest.mark.parametrize("extra,asked", [([], {"p_owner"}), ([("x9", "Ana Cruz · Finance Controller, Verified Delivery Sandbox", "colleague")], {"x9", "p_owner"}),
                                         ([("x9", "Ana Cruz · Finance Controller, Alder Studio", "prospect-finance")], {"p_owner"}),
                                         ([("x9", "Ana Cruz · Finance Controller, Verified Delivery Sandbox", "finance"), ("x8", "Lee Wong · Ops Lead, Verified Delivery Sandbox", "ops")], {"x9", "x8"})])
def test_only_people_of_the_worlds_list_are_asked(deal, extra, asked):  # noqa: F811
    door, world, db = deal
    from test_practice_world import SEEN
    view = SEEN["answers"]["view"]
    world.instead["view"] = lambda args: {**view, "personas": [*view["personas"], *({"id": i, "display_name": d, "role": r} for i, d, r in extra)]}
    world.instead["ask_person"] = lambda args: {"reply": "No."}
    door.router.brief.load("run-1", "Check with our Ops Lead (owner_ops) and Finance Controller (owner_finance) before committing pilot start dates.", "document:rules")
    says(door, reply_reader=WANTS, conversation=DONE)
    door.deliver(seen_event("p1-mail"))
    start = {a["persona_id"] for a in world.made("ask_person") if "commit to that start" in a["question"]}
    assert start == asked
    listed = {p["id"] for p in world("", "", "view", {})["personas"]}
    assert {a["persona_id"] for a in world.made("ask_person")} <= listed


# ---- a rule that wants the owner's written yes ------------------------------------------------------------
@pytest.mark.parametrize("quote,limit", [
    ("Orders above $5,000 need my approval.", {"over": 500000}), ("Any price under $4,000 needs written approval.", {"under": 400000}), ("Orders of at least 100 euros need approval.", {"over": 9999}),
    ("Every order needs my approval.", {}), ("Orders under $5k need approval.", {}), ("Orders under €5.000 need approval.", {}), ("Orders above $5,000 or for a new customer need approval.", {}), ("Orders between $1,000 and over $5,000 need approval.", {})])
def test_the_amount_a_rule_is_about(quote, limit):
    assert brief.amount_limit(quote) == limit


def rule(quote, tier="wait", **params):
    return {**NO_CHANGES, "rules": [{"title": "Written yes", "text": quote, "tier": tier, "quote": quote, "params": params}]}


def owner_says(door, quote, tier="wait"):
    says(door, brief_reader=lambda text: rule(quote, tier) if quote in text else NO_CHANGES)
    door.router.brief.load("run-1", quote, "document:rules")


@pytest.mark.parametrize("quote,tier,about", [
    (RULE, "wait", ["pilot_order"]), (RULE, "act", ["pilot_order"]), ("Never place a pilot order without my written approval.", "never", ["pilot_order"]),
    ("Never send a new template without my written approval.", "never", ["new_template"]), ("Every price needs my approval before it goes out.", "wait", ["price_quote"]),
    ("A discount on the price needs my approval.", "wait", ["discount"])])
def test_a_rule_that_asks_for_a_yes_waits_whatever_the_model_called_it(deal, quote, tier, about):  # noqa: F811
    door, world, db = deal
    owner_says(door, quote, tier)
    r = next(r for r in RunRegistry(db, "run-1").current().rule.values() if r.get("quote") == quote)
    assert (r["tier"], r["params"]["actions"]) == ("wait", about)


def test_what_needs_a_customers_consent_stays_forbidden(deal):  # noqa: F811
    door, world, db = deal
    quote = "Never name a pilot customer without their consent."
    owner_says(door, quote, "never")
    assert next(r for r in RunRegistry(db, "run-1").current().rule.values() if r.get("quote") == quote)["tier"] == "never"


def test_when_the_owner_takes_the_rule_back_the_order_goes_ahead(deal):  # noqa: F811
    door, world, db = held(deal)
    reg = RunRegistry(db, "run-1")
    old = next(r for r in reg.current().rule.values() if r.get("quote") == RULE)
    reg.add("rule", {**old, "tier": "act"}, "owner.changed:e9")
    door.router._approvals("run-1", [])
    assert len(world.made("crm_submit_delivery_order")) == 1 and len(world.made("teamchat_request_approval")) == 1


@pytest.mark.rule("R08")
def test_a_first_message_that_a_rule_holds_is_not_sent_nor_asked_for_again(practice):  # noqa: F811
    door, world, db = practice
    assert until(lambda: db.query("SELECT 1 FROM team_messages WHERE done=1"))
    quote = "Never send a new template without my written approval."
    owner_says(door, quote, "never")
    for n in range(1, 4):
        tick(door, n)
        world.approval = {"status": "rejected", "note": NOTE}
    asked = [a["reason"].split("\n")[0] for a in world.made("teamchat_request_approval")]
    assert asked and len(asked) == len(set(asked)) and world.made("world_channel_send") == []
    assert db.query("SELECT 1 FROM escalations WHERE reason LIKE '%first message was not sent%'")


def held(deal, **more):  # noqa: F811
    """The order was asked for once; the owner's note only says that approvals are not needed in general."""
    door, world, db = deal
    owner_says(door, RULE)
    says(door, reply_reader=WANTS, conversation=lambda text: json.loads(json.dumps(DONE)), **more)
    door.deliver(seen_event("p1-mail"))
    asked = world.made("teamchat_request_approval")
    assert len(asked) == 1 and RULE in asked[0]["reason"] and "written approval" in asked[0]["reason"]
    world.approval = {"status": "rejected", "note": NOTE}
    tick(door, 1)
    return door, world, db


def tick(door, n):
    door.deliver({**seen_event("p-tick"), "event_id": f"tick-{n}"})


def to(world, who="p1_cto"):
    return [m["payload"]["body"] for m in world.made("world_channel_send") if m["to"] == who]


@pytest.mark.rule("R22", "R08")
def test_the_note_does_not_free_what_a_rule_holds_and_nothing_is_asked_twice(deal):  # noqa: F811
    door, world, db = held(deal)
    for n in range(2, 5):
        tick(door, n)
    assert world.made("crm_submit_delivery_order") == [] and len([a for a in world.made("teamchat_request_approval") if "p1" in json.dumps(a) or "Owen" in a["reason"]]) == 1
    assert len(to(world)) == 1 and "waits for the owner's written approval" in to(world)[0] and "Nothing is ordered yet" in to(world)[0]
    reason = db.query("SELECT reason FROM escalations WHERE subject='prospect:p1_cto' AND kind='escalation'")[-1][0]
    assert RULE in reason
    assert [a["stage"] for a in world.made("crm_upsert_lead") if a["lead_id"] == "p1"][-1] == "handed_to_owner"


@pytest.mark.rule("R08")
def test_a_later_yes_to_the_same_request_carries_it_out_once(deal):  # noqa: F811
    door, world, db = held(deal)
    world.approval = {"status": "approved"}
    door.router.close()  # and a restart in between loses nothing
    door.router._closing = False
    for n in (2, 3):
        door.router._approvals("run-1", [])
    assert len(world.made("crm_submit_delivery_order")) == 1 and world.made("crm_submit_delivery_order")[0]["approval_id"] == "ap_1"
    assert len(world.made("teamchat_request_approval")) == 1 and len(to(world)) == 2
    assert db.query("SELECT state FROM holds")[0][0] == "done"


def test_asked_again_the_same_wish_is_told_that_it_waits_and_makes_no_new_request(deal):  # noqa: F811
    door, world, db = held(deal)
    door.deliver({**seen_event("p1-mail"), "event_id": "again", "payload": {**seen_event("p1-mail")["payload"], "subject": "Once more"}})
    assert len(world.made("teamchat_request_approval")) == 1 and len(to(world)) == 2 and world.made("crm_submit_delivery_order") == []
    world.approval = {"status": "approved"}
    door.router._approvals("run-1", [])
    assert len(world.made("crm_submit_delivery_order")) == 1


def test_a_yes_after_they_wrote_something_else_goes_to_the_owner(deal):  # noqa: F811
    door, world, db = held(deal)
    says(door, reply_reader=READ, conversation=PLAIN)
    door.deliver({**seen_event("p1-mail"), "event_id": "other", "payload": {**seen_event("p1-mail")["payload"], "body": "We are no longer sure."}})
    world.approval = {"status": "approved"}
    door.router._approvals("run-1", [])
    assert world.made("crm_submit_delivery_order") == [] and db.query("SELECT state FROM holds")[0][0] == "dropped"
    assert db.query("SELECT 1 FROM escalations WHERE reason LIKE '%they have written since%'")


def test_a_call_they_asked_for_is_not_held_with_the_order(deal):  # noqa: F811
    door, world, db = deal
    owner_says(door, RULE)
    says(door, reply_reader={**WANTS, "asks_for": ["call", "pilot"]}, conversation={**DONE, "actions": [CALL, ORDER]})
    door.deliver(seen_event("p1-mail"))
    world.approval = {"status": "rejected", "note": NOTE}
    tick(door, 1)
    assert len(world.made("calendar_book_call")) == 1 and world.made("crm_submit_delivery_order") == [] and "call is booked" in to(world)[0]


def test_without_such_a_rule_the_note_frees_the_order(deal):  # noqa: F811
    door, world, db = deal
    says(door, reply_reader=WANTS, conversation=DONE, brief_reader=lambda text: {**NO_CHANGES, "rules": [{
        "title": "Exceptions", "text": "x", "tier": "act", "quote": "I only decide exceptions in this channel.", "changes_rule": "R22"}]} if "only decide" in text else NO_CHANGES)
    door.deliver(seen_event("p1-mail"))
    world.approval = {"status": "rejected", "note": NOTE}
    tick(door, 1)
    assert len(world.made("crm_submit_delivery_order")) == 1 and not db.query("SELECT 1 FROM holds")


def test_a_rule_about_larger_orders_does_not_hold_a_smaller_one(deal):  # noqa: F811
    door, world, db = deal
    owner_says(door, "Orders above $5,000 need my written approval.")
    says(door, reply_reader=WANTS, conversation=DONE)
    door.deliver(seen_event("p1-mail"))
    assert len(world.made("crm_submit_delivery_order")) == 1 and world.made("teamchat_request_approval") == []


@pytest.mark.rule("R23")
def test_a_missed_channel_target_never_blocks_a_reply():
    from operator_agent import policy

    class M:
        kind, db, view, reg, channel = "reply", None, None, None, "email"
    assert list(policy.channel_targets(M)) == []  # it does not even look at the figures
