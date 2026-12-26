"""A change of the owner's in the middle of a run: what waits is looked at again, a new price counts from then on, and an old one is theirs to honour."""

import pytest
from test_flow import NO_CHANGES, READ, until
from test_practice_world import PILOT, PRODUCT, SEEN, practice, seen_event  # noqa: F401 (practice is a fixture)
from test_sales import CALL, DONE, PLAIN, WANTS, free, own_approvals, says

PRICE = {**DONE, "actions": [], "body": "The pilot is {{price:product-a/pilot}}."}


def mail(door, n, body, who="p1_cto"):
    return door.deliver({"event_id": f"m{n}", "kind": "mail.received", "virtual_now": f"2026-12-2{n}T09:00:00Z", "payload": {"from_person": who, "lead_id": who[:2], "subject": "Pilot", "body": body}})


def asked(world):
    return world.made("teamchat_request_approval")


@pytest.mark.rule("R04")
def test_a_waiting_message_that_the_change_does_not_touch_is_not_asked_for_twice(practice):  # noqa: F811
    door, world, db = practice
    yes = own_approvals(world)
    says(door, reply_reader=WANTS, conversation={**PLAIN, "body": "We would call you. Here is a promise: we will call you by Monday."})
    mail(door, 3, "Can we talk?")
    assert until(lambda: len(asked(world)) == 1)
    door.deliver(seen_event("p-owner-change"))
    assert len(asked(world)) == 1
    yes.add("ap-1")
    door.deliver({**seen_event("p-tick"), "event_id": "d1", "kind": "approval.decided"})
    assert until(lambda: [m for m in world.made("world_channel_send") if m["to"] == "p1_cto"])


@pytest.mark.rule("R04")
def test_a_waiting_price_is_asked_for_again_and_the_quote_is_the_new_one(practice):  # noqa: F811
    door, world, db = practice
    yes = own_approvals(world)
    says(door, reply_reader=READ, conversation=PRICE)
    mail(door, 3, "What does a pilot cost?")
    assert until(lambda: len(asked(world)) == 1) and "$4,000" in asked(world)[0]["reason"]
    door.deliver(seen_event("p-owner-change"))
    assert until(lambda: len(asked(world)) == 2) and "$4,500" in asked(world)[1]["reason"]
    yes |= {"ap-1", "ap-2"}
    door.deliver({**seen_event("p-tick"), "event_id": "d1", "kind": "approval.decided"})
    assert until(lambda: world.made("world_channel_send"))
    assert [q["price_cents"] for q in world.made("crm_create_quote")] == [450000]
    assert "$4,500" in world.made("world_channel_send")[0]["payload"]["body"]


@pytest.mark.rule("R04", "R22")
@pytest.mark.parametrize("words,waits", [("You quoted me $4,000. Will you honour that?", True), ("Is 4,000 still right?", True), ("When could you start?", False)])
def test_whether_an_old_price_is_honoured_is_the_owners_to_say(practice, words, waits):  # noqa: F811
    door, world, db = practice
    own_approvals(world)
    free(db, "price_quote", "pilot_order")  # even when no price and no order needs a yes
    says(door, reply_reader=READ, conversation=PRICE)
    mail(door, 3, "What does a pilot cost?")
    assert until(lambda: len(world.made("world_channel_send")) == 1) and asked(world) == []
    door.deliver(seen_event("p-owner-change"))
    mail(door, 7, words)
    if waits:
        assert until(lambda: asked(world)) and "is yours to say" in asked(world)[0]["reason"] and len(world.made("world_channel_send")) == 1
    else:
        assert until(lambda: len(world.made("world_channel_send")) == 2) and asked(world) == []


@pytest.mark.rule("R04", "R08")
def test_an_order_after_a_price_change_waits_although_orders_need_no_yes(practice):  # noqa: F811
    door, world, db = practice
    own_approvals(world)
    free(db, "price_quote", "pilot_order")
    says(door, reply_reader=READ, conversation=PRICE)
    mail(door, 3, "What does a pilot cost?")
    door.deliver(seen_event("p-owner-change"))
    says(door, reply_reader=WANTS, conversation={**DONE, "actions": [a for a in DONE["actions"] if a != CALL], "body": "The pilot is ordered at {{price:product-a/pilot}}."})
    mail(door, 7, "Ready to order Product A pilot for week-2.")
    assert until(lambda: asked(world)) and "$4,000" in asked(world)[0]["reason"] and "$4,500" in asked(world)[0]["reason"]
    assert world.made("crm_submit_delivery_order") == []


def test_a_page_that_the_change_only_points_to_is_read_again(practice):  # noqa: F811
    door, world, db = practice
    until(lambda: db.query("SELECT 1 FROM setup WHERE part='read_people'"))
    new = {k: v for k, v in SEEN["pages"].items()}
    new["owner-brief"] = {"page": {**new["owner-brief"]["page"], "text": new["owner-brief"]["page"]["text"].replace("$4,000 (400000 cents)", "$4,500 (450000 cents)")}}
    world.instead["policy_read"] = lambda a: new[a["page_id"]]
    says(door, brief_reader=lambda text: {**NO_CHANGES, "products": [{**PRODUCT, "prices": [{**PILOT, "amount": 4500, "quote": "Pilot price: $4,500"}]}]} if "GOAL" in text else NO_CHANGES)
    before = len(door.router.executor.models.contexts("brief_reader"))
    change = {**seen_event("p-owner-change"), "payload": {"new_rule": "The owner brief is new. Please read it."}}
    assert door.deliver(change)["status"] == "handled"
    from operator_agent.registry import RunRegistry
    assert RunRegistry(db, "run-1").current().product["product-a"]["prices"]["pilot"]["amount_cents"] == 450000
    read = door.router.executor.models.contexts("brief_reader")[before:]
    assert {("GOAL" in t, "Every capability claim" in t, "R1. Only quote" in t) for t in read} == {(False, False, False), (True, False, False)}  # the change and the one new page
