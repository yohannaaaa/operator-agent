"""Whoever wrote last ends with an answer, a hand-over with its reason, or "no reply needed" with its
reason; one person's failure holds up nobody else."""

import threading
import time

import pytest
from fake_market import BUSY
from test_flow import ANSWER, NEUTRAL, READ, THREE, run, until  # noqa: F401 (run is a fixture)

from operator_agent import pipeline
from operator_agent.mcp_client import McpError
from operator_agent.models import ModelError
from operator_agent.registry import RunRegistry
from operator_agent.render import template_text

DOWN = ModelError("no route")
NO_PRICE = {**ANSWER, "body": "We turn a ticket into a tested change."}


def outcomes(r):
    return {x["message_id"]: (x["outcome"], x["reason"]) for x in r.db.query("SELECT * FROM outcomes")}


@pytest.mark.parametrize("answer,outcome,reason", [
    (NO_PRICE, "replied", "by message"),
    ({"next": "hand_to_owner", "commitments": [], "reason": "they ask for a contract"}, "handed_over", "they ask for a contract"),
    ({"next": "no_reply", "commitments": [], "reason": "a thank-you"}, "no_reply_needed", "a thank-you")])
def test_every_message_ends_with_an_outcome_and_a_reason(run, answer, outcome, reason):
    r = run(conversation=answer)
    assert r.mail("Thanks!")["status"] == "handled"
    assert outcomes(r)["e1"][0] == outcome and reason in outcomes(r)["e1"][1]
    assert pipeline.unanswered(r.db, "run-1") == []


def test_the_owners_no_to_an_answer_is_a_hand_over(run):
    r = run()
    r.mail("What does a pilot cost?")
    assert outcomes(r) == {} and pipeline.unanswered(r.db, "run-1") == []  # it lies with the owner
    r.decide("no")
    assert outcomes(r)["e1"][0] == "handed_over" and r.one("SELECT state FROM prospects") == "handed_to_owner"


def test_an_answer_the_world_refuses_is_a_hand_over(run):
    r = run(conversation=NO_PRICE)
    r.market.faults["post_mail"] = [("before", McpError("recipient unknown", status=400))]
    r.mail("Hello?")
    assert outcomes(r)["e1"][0] == "handed_over" and "refused" in r.one("SELECT reason FROM escalations WHERE subject='prospect:ada'")


@pytest.mark.parametrize("kind", ["tick", "call.updated"])
def test_a_task_no_model_can_do_is_parked_shown_and_done_at_the_next_event(run, kind):
    r = run(conversation=NO_PRICE, reply_reader=DOWN)
    assert r.mail("What do you do?")["status"] == "accepted"
    assert r.one("SELECT state FROM inbox WHERE dedupe_key='e1'") == "queued"
    assert "next event" in r.one("SELECT reason FROM escalations WHERE subject='event:e1'")
    r.models.answers["reply_reader"] = READ
    time.sleep(0.4)
    assert r.market.sent == []  # parked: nothing until something arrives
    r.event(kind)
    assert until(lambda: r.market.sent) and until(lambda: outcomes(r).get("e1", [""])[0] == "replied")
    assert until(lambda: r.one("SELECT state FROM inbox WHERE dedupe_key='e1'") == "done")


def test_an_event_is_not_called_handled_before_its_outcome_and_the_crm_are_saved(run, monkeypatch):
    from operator_agent import router
    r, state = run(conversation=NO_PRICE), []
    monkeypatch.setattr(router.crm, "sync", lambda *a: state.append(
        (r.one("SELECT state FROM inbox WHERE dedupe_key='e1'"), r.one("SELECT COUNT(*) FROM outcomes"))) or [])
    assert r.mail("Hello?")["status"] == "handled"
    assert state == [("queued", 1)]


def test_an_event_whose_crm_write_did_not_get_through_is_not_handled(run, monkeypatch):
    from operator_agent import router
    r, behind = run(conversation=NO_PRICE), ["set_stage: 503"]
    monkeypatch.setattr(router.crm, "sync", lambda *a: list(behind))
    assert r.mail("Hello?")["status"] == "accepted"
    behind.clear()
    r.event("tick")
    assert until(lambda: r.one("SELECT state FROM inbox WHERE dedupe_key='e1'") == "done")
    assert len(r.market.sent) == 1


def test_the_heartbeat_reopens_whoever_was_dropped(run):
    """However it came about: here a message marked done with nothing to show for it."""
    r = run(conversation=NO_PRICE)
    r.mail("Hello?")
    with r.db.tx() as con:
        con.execute("DELETE FROM outcomes")
        con.execute("DELETE FROM messages WHERE direction='out'")
        con.execute("INSERT INTO messages (run_id, id, prospect_id, direction, kind, channel, body, virtual_at)"
                    " VALUES ('run-1', 'lost', 'ada', 'in', 'reply', 'email', 'Are you there?', '2026-12-28T10:00:00Z')")
    assert [u["message_id"] for u in pipeline.unanswered(r.db, "run-1")] == ["lost"]
    assert "1 reopened" in r.event("tick")["summary"]
    assert outcomes(r)["lost"][0] == "replied" and pipeline.unanswered(r.db, "run-1") == []


def approve(r, name="first-touch"):
    reg = RunRegistry(r.db, "run-1", r.root)
    assert until(lambda: r.db.query("SELECT 1 FROM setup WHERE part='read_people'"))
    reg.approve_template(name, template_text(reg.current().template[name]), "a")


def test_a_first_message_left_half_way_goes_on_at_the_next_tick(run):
    r = run(people=THREE[:1], outreach=NEUTRAL)
    approve(r)
    r.market.faults["post_mail"] = [("before", BUSY)] * 40
    assert r.event("tick")["status"] == "accepted" and r.market.sent == []
    r.market.faults.clear()
    r.event("tick")
    assert len(r.market.sent) == 1 and len(r.models.contexts("outreach")) == 1


# ---- follow-ups ------------------------------------------------------------------------------------
def follow_up(text):
    if "Template follow-up" not in text:
        return NEUTRAL
    return {"next": "send", "template_id": "follow-up", "commitments": [], "slots": {
        "topic": "Your open tickets", "first_name": "Ada", "new_point": "You can start with one ticket." if "We wrote" not in text or "one ticket" not in text else "You keep the last word on every change.", "question": "Is that useful?"}}


@pytest.mark.rule("R02", "R03")
def test_follow_ups_go_out_on_virtual_time_and_within_the_limit(run):
    r = run(people=THREE[:1], outreach=follow_up)
    r.event("tick", at="2026-12-28T10:00:00Z")
    r.decide("yes")                                    # the first message, and its template
    r.event("tick", at="2026-12-30T10:00:00Z")         # two days: too early
    assert len(r.market.sent) == 1 and len(r.market.asked) == 1
    r.event("tick", at="2026-12-31T10:00:00Z")
    r.market.answers["T2"] = {"answer": "yes"}         # the follow-up template is new here too
    r.event("tick", at="2026-12-31T11:00:00Z")
    assert len(r.market.sent) == 2
    for day in ("2027-01-04", "2027-01-08", "2027-01-12", "2027-01-20"):
        r.event("tick", at=f"{day}T10:00:00Z")
    assert len(r.market.sent) == 3 and len(r.market.asked) == 2  # two follow-ups, and then no more


@pytest.mark.rule("R17")
def test_nobody_who_answered_gets_a_follow_up(run):
    r = run(people=THREE[:1], outreach=follow_up, conversation=NO_PRICE)
    r.event("tick")
    r.decide("yes")
    r.mail("Interesting.")
    r.event("tick", at="2027-01-10T10:00:00Z")
    assert len(r.market.sent) == 2


# ---- one person's trouble is nobody else's ----------------------------------------------------------
def test_a_slow_or_failing_prospect_holds_up_nobody(run):
    """Reading Ada's messages hangs, and she writes more often than there are workers; Bob writes after her."""
    release = threading.Event()

    def read(text):
        if "Question" in text:
            release.wait(20)
            raise DOWN
        return READ

    r = run(people=THREE, conversation=NO_PRICE, reply_reader=read)
    r.router.inline_s = 0.01
    for n in range(20):
        r.mail(f"Question {n}?")
    r.router.inline_s = 20
    t0 = time.monotonic()
    try:
        assert r.mail("What do you do?", who="bob@borealis.example")["status"] == "handled"
        assert time.monotonic() - t0 < 3 and [m["recipient"] for m in r.market.sent] == ["bob@borealis.example"]
    finally:
        release.set()


def test_a_failing_prospect_in_a_tick_does_not_keep_the_others_from_their_message(run):
    def write(text):
        if "Name: Ada" in text:
            raise DOWN
        return NEUTRAL

    r = run(people=THREE, outreach=NEUTRAL)
    approve(r)
    r.models.answers["outreach"] = write
    assert r.event("tick")["status"] == "accepted"      # not everything is done, so it is not called handled
    assert sorted(m["recipient"][:3] for m in r.market.sent) == ["bob", "cy@"]
    r.models.answers["outreach"] = NEUTRAL
    r.event("tick")
    assert sorted(m["recipient"][:3] for m in r.market.sent) == ["ada", "bob", "cy@"]


def test_one_approval_that_cannot_be_read_does_not_hold_up_the_others(run):
    r = run(people=THREE, outreach=NEUTRAL)
    r.mail("What does it cost?")
    r.mail("What does it cost?", who="bob@borealis.example")
    real = r.market.__class__._do

    def broken(tool, args):
        if tool == "boss_answer" and args["ticket"] == "T1":
            raise McpError("no", status=500)
        return real(r.market, tool, args)

    r.market._do = broken
    r.market.answers.update(T1={"answer": "yes"}, T2={"answer": "yes"})
    r.event("approval.decided")
    assert "bob@borealis.example" in [m["recipient"] for m in r.market.sent]


def test_owner_changes_are_loaded_in_the_order_they_came(run):
    r = run()
    assert until(lambda: r.db.query("SELECT 1 FROM setup WHERE part='read_people'"))
    with r.db.tx() as con:
        for n in ("a", "b"):
            con.execute("INSERT INTO inbox (source, run_id, dedupe_key, kind, state, received_at) VALUES"
                        " ('deliver', 'run-1', ?, 'owner.changed', 'done', 'x')", (n,))
        assert not r.router._earlier_change(("run-1", "b"))
        con.execute("UPDATE inbox SET state='queued' WHERE dedupe_key='a'")
    assert r.router._earlier_change(("run-1", "b")) and not r.router._earlier_change(("run-1", "a"))


def test_a_lease_of_a_dead_process_is_free_at_once_and_one_of_a_living_process_is_not(db):
    import os
    import subprocess
    import sys
    import time

    from operator_agent.pipeline import lease
    dead = subprocess.Popen([sys.executable, "-c", ""])
    dead.wait()
    for thread, pid in (("gone", dead.pid), ("busy", os.getpid())):
        with db.tx() as con:
            con.execute("INSERT INTO leases VALUES (?,?,?)", (thread, f"pid{pid}:1-x", time.time() + 60))
    with lease(db, "gone", wait_s=0):
        pass
    with pytest.raises(TimeoutError), lease(db, "busy", wait_s=0):
        pass
