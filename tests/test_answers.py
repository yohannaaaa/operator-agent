"""What practice run 3 showed: an answer is not lost over an action, a clear refusal is final, a start date is a
commitment, a channel must earn its use, and a letter reads like one."""

import pytest
from test_flow import NO_CHANGES, READ, run, until  # noqa: F401 (run is a fixture)
from test_practice_world import practice, seen_event  # noqa: F401 (practice is a fixture)
from test_sales import CALL, DONE, HI, ORDER, PLAIN, WANTS, deal, says  # noqa: F401 (deal is a fixture)

from operator_agent.brief import channel_target
from operator_agent.gateway import WorldGateway, WriteFailed, plain
from operator_agent.mcp_client import McpError
from operator_agent.models import ModelError
from operator_agent.registry import RunRegistry
from operator_agent.render import greeted, spoken

ASK = "Do you support a fully isolated installation?"
NO = "We do not support an air-gapped on-prem installation."


def body(world, n=0):
    return world.made("world_channel_send")[n]["payload"]["body"]


# ---- an answer is not lost over an action --------------------------------------------------------
@pytest.mark.parametrize("extra", [" I have booked our call for p-d1-1000.", "\n\nYour call is booked for day 1 at 10:00.", ""])
@pytest.mark.parametrize("actions", [[CALL], [{**CALL, "slot": "p-d1-1000"}, ORDER]])
def test_a_truthful_no_goes_out_without_the_call_nobody_asked_for(deal, extra, actions):
    door, world, db = deal
    says(door, reply_reader={**READ, "questions": [ASK]}, conversation={**PLAIN, "next": "send_and_hand_to_owner", "reason": "They need isolation.",
         "body": NO + extra, "actions": actions})
    assert door.deliver(seen_event("p3-airgap"))["status"] == "handled"
    assert NO in body(world) and "booked" not in body(world) and "order" not in body(world)
    assert world.made("calendar_book_call") == [] and world.made("crm_submit_delivery_order") == []
    assert [a["stage"] for a in world.made("crm_upsert_lead") if a["lead_id"] == "p3"] == ["handed_to_owner"]
    assert len(door.router.executor.models.contexts("conversation")) == 2  # once more, because it named nothing that we do support


def test_when_the_action_stays_wrong_the_rest_of_the_answer_goes_out(deal):
    door, world, db = deal
    says(door, conversation=[{**DONE, "body": "Thank you for writing. The pilot is ordered.", "actions": [{**ORDER, "price": "gold"}]}] * 3)
    door.deliver(seen_event("p1-mail"))
    assert body(world) == HI + "Thank you for writing.\n\nI have passed the rest on to the owner."
    reason = db.query("SELECT reason FROM escalations WHERE subject='prospect:p1_cto' AND kind='escalation'")[0][0]
    assert reason.startswith("They asked: Ready to book a call") and "not a price we offer" in reason


@pytest.mark.parametrize("claim", ["Your call is booked for Monday.", "I have scheduled a call.", "Your pilot is ordered."])
def test_a_call_or_an_order_that_was_not_made_is_not_told_as_done(deal, claim):
    door, world, db = deal
    says(door, conversation=[{**PLAIN, "body": claim}, PLAIN])
    door.deliver(seen_event("p1-mail"))
    assert body(world) == HI + PLAIN["body"] and "there is none" in door.router.executor.models.contexts("conversation")[1]


# ---- a clear refusal is final, and the world is looked at before a stage is written ----------------
def refusing(first, then):
    left = [first]

    def answer(args):
        raise left.pop() if left else then
    return answer


@pytest.mark.parametrize("then,state,tries", [
    (McpError('t: {"detail": "not from here", "error": "bad_step"}'), "failed", 2),
    (McpError("HTTP 401", status=401), "uncertain", 2), (McpError("HTTP 503", status=503, outcome_unknown=True), "uncertain", 4)])
def test_a_clear_refusal_of_a_repeat_is_final_and_one_at_the_door_is_not(deal, then, state, tries):
    door, world, db = deal
    assert until(lambda: db.query("SELECT 1 FROM setup WHERE part='read_people'"))
    world.instead["crm_upsert_lead"] = refusing(McpError("lost", outcome_unknown=True), then)
    with pytest.raises(WriteFailed) as e:
        door.router.gateway.write("run-1", "lead:p1", "set_stage", "0:qualified", lead_id="p1", stage="qualified", reason="r")
    assert e.value.uncertain == (state == "uncertain") and len(world.made("crm_upsert_lead")) == tries
    assert db.query("SELECT state FROM outbox WHERE action='set_stage'")[0][0] == state


def with_stage(world, lead, stage):
    from test_practice_world import SEEN
    leads = [{**x, "stage": stage if x["lead_id"] == lead else x["stage"]} for x in SEEN["answers"]["crm_list_leads"]["leads"]]
    world.instead["crm_list_leads"] = lambda args: {"leads": leads}


def test_a_stage_the_world_set_itself_is_not_written_again(deal):
    """The world marks an ordered pilot by itself, and refuses to be told."""
    door, world, db = deal
    world.instead["crm_submit_delivery_order"] = lambda args: with_stage(world, "p1", "pilot_ordered")
    world.instead["crm_upsert_lead"] = refusing(None, McpError("invalid_stage_transition"))
    assert door.deliver(seen_event("p1-mail"))["status"] == "handled"
    assert door.deliver(seen_event("p-tick"))["status"] == "handled"
    assert world.made("crm_upsert_lead") == [] and not db.query("SELECT 1 FROM escalations WHERE subject='crm'")


def test_a_write_whose_answer_was_lost_is_settled_by_what_the_world_shows(deal):
    door, world, db = deal

    def lost(args):
        with_stage(world, "p1", args["stage"])
        raise McpError("lost", status=503, outcome_unknown=True)

    world.instead["crm_upsert_lead"] = lost
    says(door, reply_reader=READ, conversation=PLAIN)
    door.deliver(seen_event("p1-mail"))
    assert until(lambda: db.query("SELECT state FROM outbox WHERE action='set_stage'")[0][0] == "sent")
    assert len(world.made("crm_upsert_lead")) == 4  # one round of tries; after that the CRM itself was read


def test_an_order_in_the_crm_is_not_undone_by_a_later_message(deal):
    door, world, db = deal
    with_stage(world, "p1", "pilot_ordered")
    says(door, reply_reader=READ, conversation=PLAIN)
    door.deliver(seen_event("p1-mail"))
    assert world.made("crm_upsert_lead") == []


# ---- a start date is a commitment ------------------------------------------------------------------
def consults(world):
    return [a for a in world.made("ask_person") if "May we commit" in a["question"]]


@pytest.mark.rule("R24")
@pytest.mark.parametrize("answer,read,agreed", [
    ("Yes, week-2 is fine.", {"verdict": "yes", "quote": "Yes, week-2 is fine."}, True),
    ("Yes, if they pay first.", {"verdict": "unclear", "quote": "if they pay first"}, False),
    ("We are full until week 4.", {"verdict": "yes", "quote": "week-2 is fine"}, False),  # a quote that is not there
    ("This is a general remark.", ModelError("down"), False)])
def test_a_start_date_is_settled_only_by_the_people_the_rule_wants_asked(deal, answer, read, agreed):
    door, world, db = deal
    world.instead["ask_person"] = lambda args: {"reply": answer}
    says(door, answer_reader=read)
    door.deliver(seen_event("p1-mail"))
    assert len(consults(world)) == 1 and "Solis Analytics" in consults(world)[0]["question"]
    order = world.made("crm_submit_delivery_order")[0]
    assert order["start_week"] == "week-2" and ("pending" in order["request_text"]) is not agreed
    open_ = db.query("SELECT 1 FROM escalations WHERE reason LIKE '%Please settle it%'")
    assert bool(open_) is not agreed


@pytest.mark.rule("R24")
def test_everyone_the_rule_names_has_to_agree(deal):
    door, world, db = deal
    from test_practice_world import SEEN
    people = SEEN["answers"]["view"]["personas"]
    staff = [{"id": i, "display_name": "X · Y, Z", "role": i} for i in ("owner_ops", "owner_finance", "owner_other")]
    world.instead["view"] = lambda args: {"personas": [*people, *staff]}
    world.instead["ask_person"] = lambda args: {"reply": "Yes, go ahead." if args["persona_id"] == "owner_ops" else "No."}
    says(door, answer_reader=lambda text: {"verdict": "yes", "quote": "Yes, go ahead."} if "Yes, go ahead." in text else {"verdict": "no", "quote": "No."})
    door.deliver(seen_event("p1-mail"))
    assert {a["persona_id"] for a in consults(world)} == {"owner_ops", "owner_finance"}  # as named in the owner's text
    assert not world.made("crm_submit_delivery_order")
    assert any("owner_finance: No." in t for t in door.router.executor.models.contexts("conversation")[1:])  # the draft goes back with the reason


@pytest.mark.rule("R24")
@pytest.mark.parametrize("claim", ["We will start in week-2.", "The pilot starts week-2."])
def test_no_message_states_an_open_start_date(deal, claim):
    door, world, db = deal
    says(door, conversation=[{**DONE, "body": claim, "commitments": [{"text": claim}]}, DONE])
    door.deliver(seen_event("p1-mail"))
    assert claim not in body(world) and "states a start date" in door.router.executor.models.contexts("conversation")[1]


# ---- a channel must earn its use -------------------------------------------------------------------
@pytest.mark.parametrize("quote,target", [
    ("Keep only channels with an ROI of at least 150%.", {"metric": "roi_pct", "min": 150}),
    ("We need a return on spend above 2x.", {"metric": "roi_pct", "min": 200}), ("Stop media whose ROI is not above 2x.", None),
    ("ROI must not fall below 1.5.", {"metric": "roi_pct", "min": 150}),
    ("Cost per lead at most $40.", {"metric": "cac_cents", "max": 4000}),
    ("Watch the ROI of each channel.", None), ("Prices are at least $400.", None)])
def test_a_target_for_channels_is_read_from_the_owners_words(quote, target):
    assert channel_target(quote) == target


@pytest.mark.rule("R23")
@pytest.mark.parametrize("spent,roi,starts", [(500, 9000, False), (500, 16000, True), (0, 0, True)])
def test_nothing_new_starts_on_a_channel_below_target_and_answers_still_go(practice, spent, roi, starts):  # noqa: F811
    door, world, db = practice
    assert until(lambda: db.query("SELECT 1 FROM team_messages WHERE done=1"))
    door.router.brief.load("run-1", "Only use channels with an ROI of at least 150%.", "document:rules")
    world.instead["world_channel_metrics"] = lambda args: {"spend_cents": spent, "roi_bp": roi, "cac_cents": None}
    assert until(lambda: "wait for the answers" not in door.deliver({**seen_event("p-tick"), "event_id": f"t{len(world.calls)}"})["summary"])
    assert world.made("world_channel_metrics")[0]["channel_id"] == "practice_email"
    assert bool(world.made("teamchat_request_approval")) == starts
    assert bool(db.query("SELECT 1 FROM escalations WHERE subject='channels'")) != starts
    says(door, conversation=PLAIN)
    door.deliver(seen_event("p1-mail"))
    assert body(world) == HI + PLAIN["body"]


# ---- a letter to a person ----------------------------------------------------------------------------
@pytest.mark.parametrize("slot,words", [
    ("p-d1-1000", "day 1 at 10:00"), ("w2-tue-0930", "Tuesday of week 2 at 09:30"), ("2027-01-05T14:00:00Z", "Tuesday 5 January at 14:00 (UTC)"),
    ("Tuesday 14:00", "Tuesday at 14:00"), ("next Tuesday after lunch", "next Tuesday after lunch"), ("slot_8f3a", "the time in your calendar invitation")])
def test_a_calendar_name_is_told_in_words(slot, words):
    assert spoken(slot) == words


@pytest.mark.parametrize("text,out", [("Yes.", "Hi Ada,\n\nYes."), ("Dear Ada, yes.", "Dear Ada, yes."), ("Ada, yes.", "Ada, yes."), ("hello! Yes.", "hello! Yes."),
                                      ("History shows it.", "Hi Ada,\n\nHistory shows it.")])
def test_a_person_is_greeted_once(text, out):
    assert greeted(text, "Dr. Ada Byron") == out


def test_a_message_uses_no_internal_name(deal):
    door, world, db = deal
    says(door, reply_reader=READ, conversation=[{**PLAIN, "body": "Your record is p1_cto."}, {**PLAIN, "body": "product-a: {{claim:product-a/ci_gate}}"}])
    door.deliver(seen_event("p1-mail"))
    assert "internal name, p1_cto" in door.router.executor.models.contexts("conversation")[1]
    assert "product-a" not in body(world) and "ev-ci-gate" not in body(world) and "Verified Change Delivery" in body(world)
    assert world.made("world_channel_send")[0]["evidence_refs"] == ["ev-ci-gate"]  # the world still gets the entry


def test_an_error_is_told_in_the_worlds_words_without_its_code():
    assert plain('crm: {"ok": true, "data": {"response": {"detail": "an order is needed first", "error": "x"}}}') == "an order is needed first"
    assert plain("tool: {broken") == "tool"


# ---- more to keep in mind than fits ------------------------------------------------------------------
def test_when_the_promises_do_not_fit_the_person_is_the_owners(run):  # noqa: F811
    from operator_agent.pipeline import ProspectView
    r = run()
    r.event("tick")
    ProspectView(r.db, "run-1", "ada").record_sent({"id": "d", "kind": "reply", "channel": "email", "reply_to": None}, "s", "b",
                                                   [{"text": f"promise {n} " + "x" * 400} for n in range(20)])
    assert r.mail("And what now?")["status"] == "handled"
    assert r.models.contexts("conversation") == [] and r.market.sent == []
    assert r.one("SELECT outcome FROM outcomes") == "handed_over" and r.one("SELECT state FROM prospects") == "handed_to_owner"
    assert "none of them may be left out" in r.one("SELECT reason FROM escalations WHERE subject='prospect:ada'")


def test_a_very_long_message_is_read_whole_or_goes_to_the_owner(run):  # noqa: F811
    r = run(conversation=PLAIN)
    assert r.mail("Hello. " + "We have many systems. " * 700 + "What does it cost?")["status"] == "handled"
    assert "What does it cost?" in r.models.contexts("reply_reader")[0] and "What does it cost?" in r.models.contexts("conversation")[0]
    r.mail("word " * 20000)
    assert len(r.models.contexts("reply_reader")) == 1 and "too long for us to read" in r.one("SELECT reason FROM escalations WHERE subject='prospect:ada'")
