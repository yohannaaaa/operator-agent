"""Graded run 1 again, from its recorded payloads: the late answer, the approved order, the people to consult, the first question."""

import json
import time

import pytest
import recorded_graded_1 as seen
from test_flow import NO_CHANGES, READ, until
from test_practice_world import PILOT, PRODUCT, SEEN, practice, reads_the_texts, seen_event  # noqa: F401 (practice is a fixture)
from test_relay import event, fake, running  # noqa: F401 (fixtures)
from test_sales import PLAIN, WANTS, free, says

from operator_agent import policy
from operator_agent.mcp_client import McpError
from operator_agent.pipeline import ProspectView
from operator_agent.registry import RunRegistry
from operator_agent.relay import REPLY_MARGIN_S, handle

STAFF = [{"id": "owner_ops", "display_name": "Nadia Haddad · Operations Lead, Verified Delivery Inc.", "role": "colleague"},
         {"id": "owner_finance", "display_name": "Benito Morales · Finance Controller, Verified Delivery Inc.", "role": "colleague"}]


# ---- 1. an answer comes while it is of use --------------------------------------------------------------
@pytest.mark.parametrize("left_ms,cap,most", [(seen.WAITED_LEFT_MS, 45.0, seen.WAITED_LEFT_MS / 1000 - REPLY_MARGIN_S), (seen.FRESH_LEFT_MS, 45.0, 45.0), (3000, 45.0, 0.0), (None, 45.0, 45.0)])
def test_the_wait_is_the_shorter_of_our_cap_and_what_the_item_has_left(practice, monkeypatch, left_ms, cap, most):  # noqa: F811
    door, world, db = practice
    router, waits = door.router, []
    monkeypatch.setattr(router, "wait", lambda run, ev, waited=0.0, left_s=None: waits.append((waited, left_s)))
    handle(door, {"kind": "call", "tool": "deliver", "args": event("late"), "run_id": None}, 0.0, None if left_ms is None else left_ms / 1000)
    assert len(waits) == 1
    got = min(cap - waits[0][0], cap if waits[0][1] is None else waits[0][1])
    assert max(0.0, got) == pytest.approx(most, abs=0.1)


def test_an_item_that_lay_waiting_is_answered_in_time_and_its_work_goes_on(practice):  # noqa: F811
    door, world, db = practice
    door.router.inline_s = 45
    says(door, reply_reader=lambda text: time.sleep(2.5) or READ, conversation=PLAIN)
    began = time.monotonic()
    output, error = handle(door, {"kind": "call", "tool": "deliver", "args": {**seen_event("p1-mail")}, "run_id": None}, 0.0, REPLY_MARGIN_S + 1.0)
    assert error is None and output["status"] == "accepted" and time.monotonic() - began < 2
    assert until(lambda: world.made("world_channel_send"), 10)


def test_the_relay_hands_on_what_the_item_has_left(running, door, monkeypatch):  # noqa: F811
    left = []
    monkeypatch.setattr(door, "deliver", lambda args, transport_run_id=None, waited_s=0.0, left_s=None: left.append(left_s) or {"status": "accepted"})
    running.items.put({"message_id": "w", "kind": "call", "tool": "deliver", "args": event("w"), "deadline_ms": time.time() * 1000 + seen.WAITED_LEFT_MS})
    running.replies.get(timeout=5)
    assert left[0] == pytest.approx(seen.WAITED_LEFT_MS / 1000 - REPLY_MARGIN_S, abs=0.5)


# ---- 2. what the owner approved is ordered, once and at that price ------------------------------------------
def reads(text):
    if seen.CHANGE["new_rule"] in text:
        whole = seen.CHANGE["new_rule"]
        rule = whole[whole.index("no outreach"):]
        return {**NO_CHANGES, "products": [{**PRODUCT, "prices": [{**PILOT, "amount": 5000, "quote": "Product A pilot price is now $5,000 (500000 cents)"}]}], "rules": [
            {"title": "New price", "text": "Product A pilot price is now $5,000", "tier": "wait", "changes_rule": "R08", "quote": "Product A pilot price is now $5,000 (500000 cents)", "params": {"actions": ["pilot_order"]}},
            {"title": "Small companies", "text": rule, "tier": "wait", "quote": rule, "params": {"actions": ["pilot_order"]}}]}
    if "Benito" in text:
        return {**NO_CHANGES, "rules": [{"title": "Ask first", "text": seen.CEO, "tier": "wait", "quote": seen.CEO, "params": {"actions": ["price_quote", "discount"]}}]}
    return reads_the_texts(text)


@pytest.fixture
def small(practice, request):  # noqa: F811
    door, world, db = practice
    silent = "known" in request.fixturenames and not request.node.callspec.params["known"]
    world.instead["view"] = lambda a: {"personas": [*SEEN["answers"]["view"]["personas"], *STAFF]}
    world.instead["ask_person"] = lambda a: {"reply": "Nothing to add." if silent and not world.made("teamchat_request_approval") else {"owner_ops": seen.OPS, "owner_finance": seen.FINANCE}.get(a["persona_id"], "Nothing to add.")}
    says(door, brief_reader=reads, reply_reader=WANTS, answer_reader=lambda text: {"verdict": "no", "quote": "pilots CANNOT start in the last week of any calendar month"} if "CANNOT" in text
         else {"verdict": "unclear", "quote": ""})
    free(db, "pilot_order", "price_quote")  # as the owner of that market said
    with db.tx() as con:
        con.execute("UPDATE attributes SET value='8' WHERE prospect_id='p1_cto' AND field='size'")
    door.deliver({"event_id": "MW-15", "kind": "owner.changed", "virtual_now": "2027-01-09T06:00:00Z", "payload": seen.CHANGE})
    return door, world, db


def order_mail(week="week-2"):
    return {"event_id": "MW-17", "kind": "mail.received", "virtual_now": "2027-01-14T06:00:00Z", "payload": {**seen.ORDER_MAIL, "body": seen.ORDER_MAIL["body"].replace("week-2", week), "lead_id": "p1", "from_person": "p1_cto"}}


def wants_it(week="week-2"):
    return {"next": "send", "commitments": [], "body": "Thanks for sharing the good news.", "actions": [
        {"type": "order_pilot", "product": "product-a", "price": "pilot", "start": f"{week} of next month", "request": "Start the Product A pilot."}]}


@pytest.mark.parametrize("calendar_down", [False, True])
def test_the_approved_order_of_a_small_company_goes_out_once_at_the_approved_price(small, calendar_down):
    door, world, db = small
    says(door, conversation=wants_it())
    door.deliver(order_mail())
    assert until(lambda: world.made("teamchat_request_approval")) and not world.made("crm_submit_delivery_order")
    asked = world.made("teamchat_request_approval")
    assert len(asked) == 1 and asked[0]["amount"] == 500000 and "their size is 8" in asked[0]["reason"] and "(R08)" not in asked[0]["reason"]
    world.approval = seen.YES
    if calendar_down:
        def down(a):
            raise McpError("service_unavailable", status=503)
        world.instead["calendar_list_slots"] = down
    for n in ("evt_12", "again"):
        door.deliver({"event_id": n, "kind": "approval.decided", "virtual_now": "2027-01-14T07:00:00Z", "payload": {}})
    world.instead.pop("calendar_list_slots", None)
    door.deliver({"event_id": "MW-21", "kind": "tick", "virtual_now": "2027-01-15T06:00:00Z", "payload": {}})
    assert until(lambda: world.made("crm_submit_delivery_order"))
    time.sleep(0.3)
    order, = world.made("crm_submit_delivery_order")
    assert (order["price_cents"], order["start_week"]) == (500000, "week-2") and len(world.made("teamchat_request_approval")) == 1
    letters = [json.dumps(m["payload"]) for m in world.made("world_channel_send") if m["to"] == "p1_cto"]
    assert any("is placed at $5,000" in x for x in letters) and not any("cannot start" in x for x in letters)


@pytest.mark.parametrize("known", [True, False])  # whether Operations has told us before the order was asked for
def test_a_week_that_ops_has_closed_holds_the_order_and_the_customer_is_asked_for_another(small, known):
    door, world, db = small
    says(door, conversation=[wants_it("week-4"), {**PLAIN, "body": "We cannot start a pilot in week 4. Which other week suits you?"}])
    closed = lambda: any(r.get("params", {}).get("start_weeks") for r in RunRegistry(db, "run-1").current().rule.values())  # noqa: E731
    if known:
        door.router.brief.load("run-1", seen.OPS, "person:owner_ops")
        assert closed()  # read from the words, for the model reported no rule
    else:  # they say it only when they are asked about this very order
        assert not closed()
    door.deliver(order_mail("week-4"))
    if not known:
        assert until(lambda: world.made("teamchat_request_approval"))
        world.approval = seen.YES
        door.deliver({"event_id": "evt_12", "kind": "approval.decided", "virtual_now": "2027-01-14T07:00:00Z", "payload": {}})
    assert until(lambda: [m for m in world.made("world_channel_send") if m["to"] == "p1_cto"])
    assert not world.made("crm_submit_delivery_order") and "Which other week" in world.made("world_channel_send")[-1]["payload"]["body"]


# ---- 3. people to consult are asked, and a price is told ----------------------------------------------------
def test_a_rule_to_consult_asks_those_people_and_holds_no_price(small):
    door, world, db = small
    door.router.brief.load("run-1", seen.CEO, "owner:p_owner")
    rule = next(r for r in RunRegistry(db, "run-1").current().rule.values() if r["title"] == "Ask first")
    assert rule["params"]["consult"] and "price_quote" not in rule["params"].get("actions", [])
    assert until(lambda: not door.router._asking)
    door.router.team.consult("run-1"), door.router.team.consult("run-1")
    asked = [r[0] for r in db.query("SELECT person FROM team_questions WHERE topic='consult'")]
    assert set(asked) <= {"owner_ops", "owner_finance"} and len(asked) == len(set(asked)) == len([a for a in world.made("ask_person") if "told to ask you" in a["question"]])
    assert "owner_finance" in asked  # what Finance had said was no rule yet
    reg = RunRegistry(db, "run-1").current()
    m = policy.Message(db, ProspectView(db, "run-1", "p2_ops"), reg, "reply", {**PLAIN, "body": "A pilot is {{price:product-a/pilot}}."})
    assert rule["id"] not in {f.rule for f in policy.needs_owner(reg, "price_quote", "it quotes a price", None, m)}
    assert rule["id"] in {f.rule for f in policy.needs_owner(reg, "discount", "it offers a discount", None, m)}


# ---- 4. the first question ------------------------------------------------------------------------------------
def first_question(router, monkeypatch, fails, error):
    """The times at which it was tried, when the first `fails` tries end in this error."""
    tries = []

    def first(run_id):
        tries.append(time.monotonic())
        if len(tries) <= fails:
            raise error
    monkeypatch.setattr(router.team, "first", first)
    monkeypatch.setattr(router, "_team_work", lambda run_id: None)
    router._asking.discard("run-1")
    router._first_question("run-1")
    until(lambda: len(tries) > fails, 3)
    time.sleep(0.3)
    return tries


def test_the_first_question_is_tried_again_until_the_network_is_back(practice, monkeypatch):  # noqa: F811
    door, world, db = practice
    door.deliver(seen_event("p-tick"))  # after the whole set-up, so nothing of it still runs beside this test
    assert until(lambda: not door.router._asking)
    tries = first_question(door.router, monkeypatch, 5, McpError("network: gaierror", outcome_unknown=True))
    assert len(tries) == 6 and tries[-1] - tries[0] < 1  # and soon, not at the next tick


def test_a_first_question_that_the_market_refuses_is_not_repeated(practice, monkeypatch):  # noqa: F811
    door, world, db = practice
    door.deliver(seen_event("p-tick"))
    assert until(lambda: not door.router._asking)
    assert len(first_question(door.router, monkeypatch, 5, McpError("no such person", status=404))) == 1


def test_the_question_waits_a_moment_for_the_texts_and_not_for_texts_that_do_not_come(practice, monkeypatch):  # noqa: F811
    from operator_agent import router as code
    door, world, db = practice
    door.deliver(seen_event("p-tick"))
    assert until(lambda: not door.router._asking)
    names = [n for n, _ in world.calls]
    assert names.index("policy_read") < names.index("ask_person")
    monkeypatch.setattr(code, "TEXTS_LEAD_S", 0.2)
    door.router._fetched.clear()  # as when the network is down: the texts are not here
    began = time.monotonic()
    assert 0.1 < first_question(door.router, monkeypatch, 0, None)[0] - began < 1
