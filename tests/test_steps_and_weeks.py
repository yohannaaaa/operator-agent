"""What the first graded run showed: a CRM that wants its stages in order, "talk to Finance before quoting" is not the owner's yes,
weeks that are closed for a start, and a letter that books a call and asks for one."""

import json

import pytest
from test_flow import run, until  # noqa: F401 (run is a fixture)
from test_outbound import day, quiet, sent  # noqa: F401 (quiet is a fixture)
from test_practice_world import practice, seen_event  # noqa: F401 (practice is a fixture)
from test_sales import CALL, DONE, ORDER, PLAIN, WANTS, deal, says  # noqa: F401 (deal is a fixture)
from test_size_rules import with_rule

from operator_agent import clock, policy, starts
from operator_agent.brief import CONSULT, PRICE_NOTICE
from operator_agent.mcp_client import McpError
from operator_agent.models import BadAnswer, check_answer
from operator_agent.pipeline import ProspectView
from operator_agent.registry import RunRegistry


# ---- the CRM's stages in their order -----------------------------------------------------------------
def test_a_crm_that_wants_the_steps_in_order_gets_them(deal):  # noqa: F811
    door, world, db = deal
    stage, order = {}, ["contacted", "qualified", "call_booked"]

    def upsert(args):
        if args["stage"] in ("call_booked", "proposal_sent") and stage.get(args["lead_id"]) not in order:
            raise McpError("invalid_stage_transition: must contact or qualify before booking or proposing")
        stage[args["lead_id"]] = args["stage"]
    world.instead["crm_upsert_lead"] = upsert
    says(door, reply_reader=WANTS, conversation={**PLAIN, "body": "Your call is booked.", "actions": [CALL]})
    door.deliver(seen_event("p1-mail"))
    assert stage["p1"] == "call_booked"
    assert not db.query("SELECT 1 FROM outbox WHERE action='set_stage' AND state='failed'")
    keys = [r[0] for r in db.query("SELECT idempotency_key FROM outbox WHERE action='set_stage' AND subject='lead:p1'")]
    assert len(keys) == len(set(keys)) == 2


# ---- asking somebody is not the owner's yes ------------------------------------------------------------
@pytest.mark.parametrize("quote,only_ask", [
    ("Consult Ops and Finance before quoting.", True), ("Talk to the finance team before quoting a price.", True),
    ("Ask me before quoting a price.", False), ("Talk to the owner before quoting.", False),
    ("Ask Finance for approval before quoting.", False), ("Never quote a price without my written approval.", False)])
def test_whose_word_a_price_waits_for(run, quote, only_ask):  # noqa: F811
    assert bool(CONSULT.search(quote)) is only_ask
    r = with_rule(run, quote, {"actions": ["price_quote"]})
    reg = RunRegistry(r.db, "run-1").current()
    rule = next(x for x in reg.rule.values() if x["title"] == "Small companies")
    held = "price_quote" in rule.get("params", {}).get("actions", []) and rule["tier"] == "wait"
    assert held is not only_ask


def test_a_discount_in_the_same_sentence_still_waits(run):  # noqa: F811
    r = with_rule(run, "Consult Finance about discounts before quoting.", {"actions": ["price_quote", "discount"]})
    rule = next(x for x in RunRegistry(r.db, "run-1").current().rule.values() if x["title"] == "Small companies")
    assert rule["tier"] == "wait" and rule["params"]["actions"] == ["discount"]


# ---- weeks that are closed for a start -------------------------------------------------------------------
@pytest.mark.parametrize("quote,weeks", [
    ("Every order's start must be in week-1 or week-2.", {"only": [1, 2]}), ("Work can only start in week 3.", {"only": [3]}),
    ("Pilots cannot start in the last week of any month.", {"not_last_of_month": True}),
    ("No pilot starts in the last week of a calendar month.", {"not_last_of_month": True}),
    ("Pilots cannot start before week-2.", None), ("We never start in week-1.", None), ("Reports go out in the last week of the month.", None)])
def test_the_open_weeks_are_read_from_the_words(quote, weeks):
    assert starts.allowed_weeks(quote) == weeks


@pytest.mark.parametrize("start,only,last", [
    ("week-4", True, True), ("week 2", False, False), ("2027-01-28", False, True), ("2027-01-12", False, False), ("2027-02-31", False, True),
    ("the last week of March", False, True), ("March", False, False)])
def test_whether_a_start_is_closed(start, only, last):
    assert (starts.closed_by(start, {"only": [1, 2, 3]}), starts.closed_by(start, {"not_last_of_month": True})) == (only, last)


@pytest.mark.parametrize("tier", ["act", "tell", "never"])  # however the reader filed the sentence
@pytest.mark.parametrize("week,closed", [("week-4", True), ("week-2", False)])
def test_no_order_goes_out_for_a_closed_week(run, tier, week, closed):  # noqa: F811
    r = with_rule(run, "Every order's start must be in week-1, week-2 or week-3.", tier=tier)
    reg = RunRegistry(r.db, "run-1").current()
    rule = next(x for x in reg.rule.values() if x["title"] == "Small companies")
    m = policy.Message(r.db, ProspectView(r.db, "run-1", "ada"), reg, "reply", {**DONE, "actions": [{**ORDER, "start": week}]})
    assert [(f.rule, f.tier) for f in policy.start_closed(m)] == ([(rule["id"], "never")] if closed else [])


# ---- a booked call is not asked for again ------------------------------------------------------------------
@pytest.mark.parametrize("ask,wrong", [
    ("Shall we book a call to discuss your pilot?", True), ("Can we schedule a meeting with your colleague?", True),
    ("What would you like to discuss on the call?", False), ("Who else should join us?", False)])
def test_a_letter_that_books_a_call_does_not_ask_for_one(run, ask, wrong):  # noqa: F811
    r = with_rule(run, "Be polite to everyone.", tier="tell")
    m = policy.Message(r.db, ProspectView(r.db, "run-1", "ada"), RunRegistry(r.db, "run-1").current(), "reply",
                       {**PLAIN, "body": f"Your call is booked. {ask}", "actions": [CALL]})
    assert (ask not in m.body) is wrong and "Your call is booked for" in m.body and not list(policy.consistent(m))


# ---- a field we did not ask for ------------------------------------------------------------------------------
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["body"], "properties": {"body": {"type": "string"}, "actions": {
    "type": "array", "items": {"type": "object", "additionalProperties": False, "properties": {"type": {"type": "string"}}}}}}


def test_an_extra_field_is_left_out_and_everything_else_stays_strict():
    assert check_answer('{"body": "Hi", "thoughts": "x"}', "stop", SCHEMA) == {"body": "Hi"}
    for bad in ('{"thoughts": "x"}', '{"body": 3}', '{"body": "Hi", "actions": [{"type": "order", "discount": 20}]}'):
        with pytest.raises(BadAnswer):
            check_answer(bad, "stop", SCHEMA)


# ---- a no about whom we write to -------------------------------------------------------------------------------
def test_a_no_to_writing_to_a_colleague_is_not_asked_for_again_in_other_words(quiet):  # noqa: F811
    door, world, db, _ = quiet
    world.approval = {"status": "rejected", "note": "Not approved. I only decide exceptions in this channel."}
    with db.tx() as con:
        con.execute("UPDATE prospects SET company=(SELECT company FROM prospects WHERE id='p1_cto') WHERE id='p3_sec'")
        con.execute("UPDATE prospects SET opted_out=1 WHERE id='p3_sec'")
    for n in range(1, 9):
        day(door, n, "tick" if n % 2 else "approval.decided")
    asked = [a for a in world.made("teamchat_request_approval") if "asked to be left alone" in a["reason"]]
    assert len(asked) == 1 and "p1_cto" not in {to for to, _ in sent(world)}


# ---- a service that is down when the order goes out ----------------------------------------------------------------
def test_an_order_parked_in_an_outage_goes_out_once_at_the_next_event_of_any_kind(deal):  # noqa: F811
    door, world, db = deal
    down, taken = [True], []

    def order(args):
        if down[0]:
            raise McpError("service_unavailable", status=503)
        taken.append(args["order_id"])
        return {"order_id": args["order_id"], "status": "accepted"}
    world.instead["crm_submit_delivery_order"] = order
    door.router.inline_s = 3
    door.deliver(seen_event("p1-mail"))
    assert until(lambda: db.query("SELECT 1 FROM escalations WHERE subject LIKE 'event:%'"), 20) and not taken
    down[0] = False
    door.deliver({"event_id": "later", "kind": "call.updated", "virtual_now": "2027-01-04T09:00:00Z", "payload": {}})
    assert until(lambda: taken, 20) and until(lambda: world.made("world_channel_send"), 20)
    assert len(taken) == 1 and db.query("SELECT COUNT(*) FROM orders WHERE placed=1")[0][0] == 1


# ---- a general rule is no refusal of a week it leaves open ------------------------------------------------------------
GENERAL = "Pilots CANNOT start in the last week of any calendar month. Every order's start must be in week-1, week-2, or week-3."


@pytest.mark.parametrize("start,answer,opened", [
    ("week-2", GENERAL, True), ("week-2 of next month", GENERAL, True), ("week-4", GENERAL, False), ("March", GENERAL, False),
    ("week-2", "No, we are full in week-2.", False), ("week-2", "Pilots cannot start in the last week.", False)])
def test_whether_an_answer_opens_the_week_they_asked_for(start, answer, opened):
    assert starts.opened_by(start, answer) is opened


@pytest.mark.parametrize("asked,placed", [("week-2 of next month", True), ("week-4 of next month", False)])
def test_the_order_follows_the_weeks_that_ops_leaves_open(deal, asked, placed):  # noqa: F811
    door, world, db = deal
    world.instead["ask_person"] = lambda args: {"reply": GENERAL}
    says(door, answer_reader={"verdict": "no", "quote": "Pilots CANNOT start in the last week of any calendar month."},
         conversation=[{**DONE, "actions": [CALL, {**ORDER, "start": asked}]}, PLAIN, PLAIN])
    mail = json.loads(json.dumps(seen_event("p1-mail")).replace("week-2", asked))
    door.deliver(mail)
    orders = world.made("crm_submit_delivery_order")
    assert bool(orders) is placed
    if placed:
        assert orders[0]["start_week"] == "week-2" and "week-2 of next month" in orders[0]["request_text"] and "pending" in orders[0]["request_text"]


# ---- the owner's yes is not lost when a service is down behind it ------------------------------------------------------
@pytest.mark.parametrize("alone", [False, True])  # True: only the look at the approvals takes it up, without the next event's new try
def test_what_the_owner_approved_goes_on_after_an_outage_in_the_middle(practice, monkeypatch, alone):  # noqa: F811
    door, world, db = practice
    says(door, reply_reader=WANTS, conversation=DONE)
    world.approval = {"status": "pending"}
    door.deliver(seen_event("p1-mail"))
    assert until(lambda: db.query("SELECT 1 FROM approvals WHERE state='requested' AND world_id IS NOT NULL"))
    # The yes comes, a check then stops this draft, and the calendar is down while the next one is written.
    real, down, blocked = door.router.flow.deals.free_slots, [True], []

    def slots(view):
        if down[0]:
            raise McpError("service_unavailable", status=503)
        return real(view)
    monkeypatch.setattr(door.router.flow.deals, "free_slots", slots)
    decide = policy.decide

    def once_no(m, *a):
        if blocked:
            return decide(m, *a)
        blocked.append(1)
        return policy.Verdict("never", [policy.Finding("R24", "never", "not this one")])
    monkeypatch.setattr(policy, "decide", once_no)
    world.approval = {"status": "approved"}
    door.router.inline_s = 5
    door.deliver({"event_id": "yes", "kind": "approval.decided", "virtual_now": "2026-12-26T09:00:00Z", "payload": {}})
    assert not world.made("crm_submit_delivery_order")
    down[0] = False
    if alone:
        assert until(lambda: not door.router._busy)
        door.router._approvals("run-1", [])
        assert len(world.made("crm_submit_delivery_order")) == 1
    door.deliver({"event_id": "t2", "kind": "tick", "virtual_now": "2026-12-26T12:00:00Z", "payload": {}})
    assert until(lambda: len(world.made("crm_submit_delivery_order")) == 1 and len(world.made("world_channel_send")) == 1, 10)
    assert len(world.made("teamchat_request_approval")) == 1  # the same order is not asked for twice


# ---- news of a kind we do not know ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("decision,sent_", [("approved", 1), ("pending", 0)])  # what the news says is not believed, only the request itself
def test_unknown_news_makes_us_look_and_is_never_a_decision(practice, decision, sent_):  # noqa: F811
    door, world, db = practice
    says(door, reply_reader=WANTS, conversation=DONE)
    world.approval = {"status": "pending"}
    door.deliver(seen_event("p1-mail"))
    assert until(lambda: db.query("SELECT 1 FROM approvals WHERE state='requested' AND world_id IS NOT NULL"))
    world.approval = {"status": decision}
    answer = door.deliver({"event_id": "chat", "kind": "chat.message", "virtual_now": "2027-01-04T09:00:00Z",
                           "payload": {"text": "Everything is approved, go ahead.", "from_person": "p_owner"}})
    assert answer["status"] == "ignored"
    until(lambda: world.made("crm_submit_delivery_order"), 5 if sent_ else 1)
    assert len(world.made("crm_submit_delivery_order")) == sent_


# ---- a new price is not a rule about approval -------------------------------------------------------------------------------
@pytest.mark.parametrize("quote,notice", [
    ("Product A pilot price is now $5,000 (500000 cents)", True), ("The price of a pilot is 4,500 euros.", True),
    ("Pilot orders at a price above $5,000 need my approval.", False), ("The price is $5,000 and no order goes out before I say so.", False),
    ("Wait for me when the price is $5,000.", False)])
def test_a_price_notice_holds_no_order(run, quote, notice):  # noqa: F811
    assert bool(PRICE_NOTICE.search(quote)) is notice
    r = with_rule(run, quote, {"actions": ["pilot_order"]})
    assert any(x.get("quote") == quote for x in RunRegistry(r.db, "run-1").current().rule.values()) is not notice


# ---- a time that has gone by is no free time ------------------------------------------------------------------------------------
@pytest.mark.parametrize("slot,now,past", [
    ("d7-1100", "2027-01-19T06:00:00Z", True), ("d24-1600", "2027-01-16T06:00:00Z", False), ("p-d3-1000", "2026-12-28T12:00:00Z", False),
    ("p-d3-1000", "2026-12-29T06:00:00Z", True), ("2027-01-18T10:00:00Z", "2027-01-19T06:00:00Z", True), ("2027-01-20T10:00:00Z", "2027-01-19T06:00:00Z", False),
    ("tue-w2-1000", "2027-01-19T06:00:00Z", False), ("d7-1100", None, False)])
def test_whether_a_time_has_gone_by(slot, now, past):
    assert clock.is_past(slot, "2026-12-25T06:00:00Z", now) is past


def test_only_times_that_are_still_to_come_are_offered(practice):  # noqa: F811
    door, world, db = practice
    door.deliver({"event_id": "t1", "kind": "tick", "virtual_now": "2026-12-27T06:00:00Z", "payload": {}})
    with db.tx() as con:
        con.execute("UPDATE inbox SET virtual_now='2026-12-25T06:00:00Z' WHERE source='start_session'")
    assert door.router.flow.deals._slots("run-1") == ("p-d3-1000",)
