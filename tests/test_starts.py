"""The owner's three decisions of 26 December 2026: how an order says when it starts, one coherent letter, and a no that is warm and useful."""

import json
import re

import pytest
from fake_market import ScriptedModels  # noqa: F401
from test_answers import body, consults
from test_flow import ANSWER, READ, run, until  # noqa: F401 (run is a fixture)
from test_practice_world import SEEN, practice, seen_event  # noqa: F401 (practice is a fixture)
from test_sales import CALL, DONE, HI, ORDER, PLAIN, deal, own_approvals, says  # noqa: F401 (deal is a fixture)

from operator_agent import policy, registry, starts
from operator_agent.mcp_client import McpError
from operator_agent.people import named_in

RULE = {"text": "Check with our Ops Lead (owner_ops) and Finance Controller (owner_finance) before committing pilot start dates."}


# ---- the value of the field ------------------------------------------------------------------------
@pytest.mark.parametrize("words,value,said", [
    ("week-2", "week-2", "in week 2"), ("in week 3, please", "week 3", "in week 3"), ("starting next Monday", "next Monday", "next Monday"),
    ("on 12 January 2027", "12 January 2027", "on 12 January 2027"), ("2027-01-12", "2027-01-12", "on 2027-01-12"), ("March", "March", "in March"),
    ("as soon as possible", "as soon as possible", "as soon as possible"), ("now", "now", "now"),
    ("not before week 5", "not before week 5", "not before week 5"), ("week 2 or week 3", "week 2 or week 3", "in week 2 or week 3")])
def test_the_start_is_a_plain_value_and_a_limit_is_not_lost(words, value, said):
    assert (starts.clean(words), starts.spoken_start(value)) == (value, said)


@pytest.mark.parametrize("rule,who,note", [
    (RULE["text"], "our Ops and Finance team", "start pending Ops/Finance confirmation"),
    ("Ask the Head of Delivery before any start date.", "our Delivery team", "start pending Delivery confirmation"),
    ("Check with me before committing start dates.", "the owner", "start pending owner confirmation")])
def test_who_has_to_confirm_comes_from_the_rule(rule, who, note):
    assert starts.note({"text": rule}) == note and starts.told("week-2", "open", {"text": rule}).endswith(f"by {who}.")


# ---- the people the rule names: there, or not --------------------------------------------------------
def with_staff(world, *ids):
    names = {"owner_ops": "Ops Lead", "owner_finance": "Finance Controller"}
    world.instead["view"] = lambda args: {"personas": [*SEEN["answers"]["view"]["personas"], *({"id": i, "display_name": f"X · {names[i]}, Z", "role": i} for i in ids)]}


def answers(world, **by):
    def answer(args):
        if isinstance(by.get(args["persona_id"]), Exception):
            raise by[args["persona_id"]]
        return {"reply": by.get(args["persona_id"], "A general remark.")}
    world.instead["ask_person"] = answer


READS = {"verdict": "unclear", "quote": "A general remark."}


@pytest.mark.rule("R24")
def test_when_they_are_there_and_agree_the_date_is_committed(deal):
    door, world, db = deal
    with_staff(world, "owner_ops", "owner_finance")
    answers(world, owner_ops="Yes.", owner_finance="Yes.")
    door.deliver(seen_event("p1-mail"))
    order = world.made("crm_submit_delivery_order")[0]
    assert {a["persona_id"] for a in consults(world)} == {"owner_ops", "owner_finance"}  # the owner is not asked as well
    assert order["start_week"] == "week-2" and "pending" not in order["request_text"].lower()
    assert "It starts in week 2." in body(world) and "pending" not in body(world)


@pytest.mark.rule("R24")
@pytest.mark.parametrize("finance", ["A general remark.", "", McpError("down", status=500)])
def test_somebody_who_gives_no_clear_answer_holds_nothing(deal, finance):
    door, world, db = deal
    with_staff(world, "owner_ops", "owner_finance")
    answers(world, owner_ops="Yes.", owner_finance=finance)
    says(door, answer_reader=READS)
    assert door.deliver(seen_event("p1-mail"))["status"] == "handled"
    order = world.made("crm_submit_delivery_order")[0]
    assert order["start_week"] == "week-2" and order["request_text"].endswith("Start pending Ops/Finance confirmation.")
    assert len(world.made("calendar_book_call")) == len(world.made("world_channel_send")) == 1 and world.made("teamchat_request_approval") == []


@pytest.mark.rule("R24")
def test_after_a_plain_no_the_customer_is_asked_for_another_week(deal):
    door, world, db = deal
    with_staff(world, "owner_ops", "owner_finance")
    answers(world, owner_ops="Yes.", owner_finance="No.")
    other = {**PLAIN, "body": "We cannot start in week 2. Which other week suits you?"}
    says(door, answer_reader=READS, conversation=lambda text: other if "we cannot start" in text else DONE)
    assert door.deliver(seen_event("p1-mail"))["status"] == "handled"
    assert world.made("crm_submit_delivery_order") == [] and "Which other week suits you?" in body(world)


@pytest.mark.rule("R24")
def test_when_nobody_of_them_is_there_the_owner_is_asked_once_and_the_order_says_what_is_open(deal):
    door, world, db = deal
    says(door, answer_reader=READS)
    answers(world)
    door.deliver(seen_event("p1-mail"))
    order = world.made("crm_submit_delivery_order")[0]
    assert [a["persona_id"] for a in consults(world)] == ["p_owner"] and world.made("teamchat_request_approval") == []
    assert order["start_week"] == "week-2" and order["request_text"] == "A pilot of Verified Change Delivery. Start pending Ops/Finance confirmation."
    assert body(world).count("pending confirmation by our Ops and Finance team") == 1
    door.deliver(seen_event("p-tick"))
    told = " ".join(json.dumps(a) for a in world.made("teamchat_post"))
    assert "start pending Ops/Finance confirmation" in told and len(consults(world)) == 1


@pytest.mark.rule("R24")
def test_one_there_and_one_not_the_owner_stands_in_for_the_missing_one(deal):
    door, world, db = deal
    with_staff(world, "owner_ops")
    answers(world, owner_ops="Yes.")
    says(door, answer_reader=READS)
    door.deliver(seen_event("p1-mail"))
    assert {a["persona_id"] for a in consults(world)} == {"owner_ops", "p_owner"}
    assert "Start pending" in world.made("crm_submit_delivery_order")[0]["request_text"]


@pytest.mark.rule("R24")
def test_a_plain_no_of_the_owner_is_no_open_question(deal):
    door, world, db = deal
    answers(world, p_owner="No.")
    door.deliver(seen_event("p1-mail"))
    assert world.made("crm_submit_delivery_order") == [] and any("p_owner: No." in t for t in door.router.executor.models.contexts("conversation")[1:])


def test_a_role_without_an_id_that_nobody_has_is_noticed():
    ops = [{"id": "x1", "name": "Ann", "title": "Ops Lead"}]
    assert starts.roles("Check with our Ops Lead and Finance Controller first.") == ["Ops Lead", "Finance Controller"]
    assert [bool(named_in(r, ops)[0]) for r in ("Ops Lead", "Finance Controller")] == [True, False]


# ---- one coherent letter ---------------------------------------------------------------------------
OPEN = "You asked to start in week 2; that date is pending confirmation by our Ops and Finance team."
LINES = f"Your call is booked for day 3 at 10:00.\n\nYour order for Verified Change Delivery is placed at $4,000. {OPEN}"


@pytest.mark.parametrize("wrote,rest,asks", [
    ("Hi Owen,\n\nI have booked that call for you.\n\nWould you like to start the pilot on day 1 or day 3?", "", ""),  # practice run 5
    ("Your call is booked for p-d3-1000. The pilot is ordered at {{price:product-a/pilot}}. You asked for week-2; we still have to confirm it.", "", ""),
    ("Thank you. The start in week 2 is pending.", "Thank you.\n\n", ""),
    ("Thank you, good to hear. Shall we talk then? Who else should join the call?", "Thank you, good to hear.\n\n", "\n\nWho else should join the call?"),
    ("Thank you.\n\nWhat do you build? Which tools do you use?", "Thank you.\n\n", "\n\nWhich tools do you use?")])
def test_the_letter_says_each_thing_once_in_one_order(deal, wrote, rest, asks):
    door, world, db = deal
    says(door, conversation={**DONE, "body": wrote}, answer_reader=READS)
    answers(world)
    door.deliver(seen_event("p1-mail"))
    assert body(world) == HI + rest + LINES + asks and len(door.router.executor.models.contexts("conversation")) == 1


def test_an_answer_without_an_order_asks_one_question_too(run):  # noqa: F811
    r = run(conversation={**ANSWER, "body": "Good to hear. How do you test now? When would you like to start?"})
    r.mail("Tell me more.")
    assert until(lambda: r.market.sent) and r.market.sent[0]["text"].endswith("Good to hear. When would you like to start?")


def test_a_wrong_price_in_a_sentence_that_ours_replaces_still_stops_the_draft(deal):
    door, world, db = deal
    says(door, conversation=[{**DONE, "body": "Your order is placed at $2,800."}, DONE], answer_reader=READS)
    answers(world)
    door.deliver(seen_event("p1-mail"))
    assert len(door.router.executor.models.contexts("conversation")) == 2 and "$2,800" not in body(world)


@pytest.mark.parametrize("text,stopped", [("Would you like to start the pilot on day 1 or day 3?", True), ("We can begin the work p-d1-1000.", True),
                                          ("Shall we start with a call on day 1?", False), ("In which week would you like to start?", False)])
def test_a_time_for_a_call_is_no_start_of_a_pilot(deal, text, stopped):
    door, world, db = deal
    says(door, conversation=[{**PLAIN, "body": text}, PLAIN], answer_reader=READS)
    door.deliver(seen_event("p1-mail"))
    seen = door.router.executor.models.contexts("conversation")
    assert (len(seen) == 2 and "gives a time for a call as the start" in seen[1]) if stopped else len(seen) == 1


# ---- a no that is warm and useful --------------------------------------------------------------------
NO = {**PLAIN, "next": "send_and_hand_to_owner", "reason": "They need air-gapped on-prem.", "body": "We do not support air-gapped on-prem. The owner will take it from here."}


def test_a_no_answers_the_question_says_what_we_do_support_and_that_the_owner_follows_up(deal):
    door, world, db = deal
    says(door, reply_reader={**READ, "questions": ["Do you support air-gapped on-prem?"]},
         conversation=[NO, {**NO, "body": "We do not support air-gapped on-prem. {{claim:product-a/ci_gate}}"}])
    door.deliver(seen_event("p3-airgap"))
    seen = door.router.executor.models.contexts("conversation")
    assert len(seen) == 2 and "the one thing we do support" in seen[1]
    text = body(world)
    order = [text.index(x) for x in ("Hi Victor,", "Thank you for asking.", "We do not support air-gapped on-prem.", "Every pull request passes", "The owner will follow up with you")]
    assert order == sorted(order) and text.lower().count("owner") == 1
    assert world.made("world_channel_send")[0]["evidence_refs"] == ["ev-ci-gate"]


def test_a_no_still_leaves_when_the_second_draft_names_nothing_either(deal):
    door, world, db = deal
    says(door, reply_reader=READ, conversation=NO)
    door.deliver(seen_event("p3-airgap"))
    assert "We do not support air-gapped on-prem." in body(world) and len(door.router.executor.models.contexts("conversation")) == 2


def test_without_a_claim_that_may_be_sent_none_is_asked_for():
    reg = registry.load()
    reg.product = {p["id"]: {**p, "status": "live", "claims": []} for p in reg.product.values()}
    assert policy.names_no_support({"body": "We do not do that."}, reg) is None


@pytest.mark.parametrize("text,theirs,handed,want", [
    ("Hi Ada,\n\nWe do not do that.", "Can you?", True, "Hi Ada,\n\nThank you for asking.\n\nWe do not do that.\n\nThe owner will follow up with you on this."),
    ("Thanks for writing. We do not do that.", "Can you?", False, "Thanks for writing. We do not do that."), ("We do not do that.", "Do it.", False, "We do not do that."),
    ("Thank you. We do not do that. The owner will follow up tomorrow.", "?", True, "Thank you. We do not do that. The owner will follow up tomorrow.")])
def test_what_a_no_always_has(text, theirs, handed, want):
    assert policy.kindly(text, theirs, handed) == want


@pytest.mark.rule("R24")
@pytest.mark.parametrize("there,asked", [(("owner_ops",), {"owner_ops", "p_owner"}), (("owner_ops", "owner_finance"), {"owner_ops", "owner_finance"}), ((), {"p_owner"})])
def test_a_colleague_named_by_role_only_is_missed_when_not_there(deal, there, asked):
    door, world, db = deal
    with_staff(world, *there)
    rule = {"id": "B09", "text": "Check with our Ops Lead and Finance Controller before committing pilot start dates."}
    assert set(door.router.flow.deals._whom_to_ask("run-1", rule)) == asked


# ---- practice run 6 --------------------------------------------------------------------------------
def test_a_question_about_the_booked_call_and_a_bare_claim_do_not_leave(deal):
    door, world, db = deal
    says(door, conversation={**DONE, "body": "Hi Owen,\n\n{{claim:product-a/ci_gate}}\n\nWould Tuesday at 10:00 work for our call?"}, answer_reader=READS)
    answers(world)
    door.deliver(seen_event("p1-mail"))
    assert body(world) == HI + LINES and world.made("world_channel_send")[0]["evidence_refs"] == []


def test_a_claim_stays_when_they_asked_something_beside_the_order(deal):
    door, world, db = deal
    says(door, conversation={**DONE, "body": "{{claim:product-a/ci_gate}}"}, answer_reader=READS)
    answers(world)
    mail = seen_event("p1-mail")
    door.deliver({**mail, "payload": {**mail["payload"], "body": mail["payload"]["body"] + " Do you run tests?"}})
    assert "Every pull request passes" in body(world)


@pytest.mark.parametrize("text,stopped", [("Would Tuesday at 10:00 work for a call?", True), ("Shall we talk at 3 pm?", True), ("Shall we talk on day 1 at 10:00?", False),
                                          ("The work on Friday releases is what we check.", False), ("We look forward to it.", False)])
def test_a_time_that_nobody_gave_is_not_offered(deal, text, stopped):
    door, world, db = deal
    says(door, conversation=[{**PLAIN, "body": text}, PLAIN], answer_reader=READS)
    door.deliver(seen_event("p1-mail"))
    assert (len(door.router.executor.models.contexts("conversation")) == 2) is stopped


def test_a_bare_piece_of_evidence_is_led_in(deal):
    door, world, db = deal
    says(door, conversation={**DONE, "actions": [], "body": "Yes, we do. {{claim:product-a/ci_gate}}"})
    mail = seen_event("p1-mail")
    door.deliver({**mail, "payload": {**mail["payload"], "body": "Do you run tests on every change?"}})
    assert "What we do have today is this: " in body(world)
