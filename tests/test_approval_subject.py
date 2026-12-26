"""An approval is asked for under the lead_id of the prospect it is about, as the CRM shows it (tutor note, 26 December 2026)."""

import json

import pytest
from test_practice_world import TOOLS, practice, seen_event  # noqa: F401 (practice is a fixture)
from test_flow import READ, until
from test_sales import DONE, PLAIN, WANTS, says

from operator_agent import registry
from operator_agent.binder import unfit
from operator_agent.gateway import Misfit, binding_problems

ASK = "teamchat_request_approval"


def asked(world):
    return world.made(ASK)


def test_the_exact_request_for_an_order(practice):  # noqa: F811
    door, world, db = practice
    says(door, reply_reader=WANTS, conversation=DONE)
    door.deliver(seen_event("p1-mail"))
    (a,) = asked(world)
    assert set(a) == {"channel", "subject", "amount", "reason", "idempotency_key"}
    assert (a["channel"], a["subject"], a["amount"]) == ("#practice-approvals", "p1", 400000)
    assert a["reason"].startswith("Order a pilot for Solis Analytics, and tell Owen Brooks?\n\nIt needs your yes because:\n") and "$4,000" in a["reason"]


def test_the_exact_request_for_a_message(practice):  # noqa: F811
    door, world, db = practice
    says(door, reply_reader=READ, conversation={**PLAIN, "body": "Here is a promise: we will call you by Monday."})
    door.deliver(seen_event("p3-airgap"))
    assert until(lambda: asked(world))
    a = asked(world)[0]
    name, company = db.query("SELECT name, company FROM prospects WHERE id='p3_sec'")[0]
    assert (a["channel"], a["subject"], a["amount"]) == ("#practice-approvals", "p3", 0)
    assert a["reason"].startswith(f"Send this message to {name} at {company} by email?\n\n") and "by Monday" in a["reason"]


def test_a_new_template_is_asked_for_under_the_prospect_it_is_for(practice):  # noqa: F811
    door, world, db = practice
    door.deliver(seen_event("p-tick"))
    assert until(lambda: asked(world)) and "Your yes also approves the template" in asked(world)[0]["reason"]
    person = db.query("SELECT d.prospect_id FROM approvals a JOIN drafts d ON d.id=a.draft_id")[0][0]
    assert asked(world)[0]["subject"] == db.query("SELECT lead_id FROM prospects WHERE id=?", (person,))[0][0]


@pytest.mark.parametrize("lead", ["Order a pilot for Solis Analytics?", "Solis Analytics", "order-123", "p2", "P1", None])
def test_any_other_subject_is_never_sent(practice, lead):  # noqa: F811
    door, world, db = practice
    until(lambda: db.query("SELECT 1 FROM setup WHERE part='read_people'"))
    with pytest.raises(Misfit, match="own id of the prospect"):
        door.router.gateway.write("run-1", "prospect:p1_cto", "request_approval", "x", lead_id=lead, title="A question", body="May we?", amount_cents=0)
    assert asked(world) == [] and not db.query("SELECT 1 FROM outbox WHERE action='request_approval'")


def test_without_a_lead_the_owner_is_told_and_not_asked(practice):  # noqa: F811
    door, world, db = practice
    says(door, reply_reader=READ, conversation={**PLAIN, "body": "Here is a promise: we will call you by Monday."})
    until(lambda: db.query("SELECT 1 FROM setup WHERE part='read_people'"))
    with db.tx() as con:
        con.execute("UPDATE prospects SET lead_id=NULL WHERE id='p3_sec'")
    door.deliver(seen_event("p3-airgap"))
    assert until(lambda: any("could not be requested" in p["text"] for p in world.made("teamchat_post")))
    assert asked(world) == [] and world.made("world_channel_send") == []


def test_a_request_that_the_world_refuses_goes_to_the_owner_in_words(practice):  # noqa: F811
    """Asking again would change nothing, and nobody may be left waiting for an answer that cannot come."""
    door, world, db = practice
    world.leads = set()  # whatever we send, this market takes no request
    says(door, reply_reader=READ, conversation={**PLAIN, "body": "Here is a promise: we will call you by Monday."})
    assert door.deliver(seen_event("p3-airgap"))["status"] == "deferred"
    door.deliver(seen_event("p-tick"))
    assert any("could not be requested" in p["text"] and "unknown subject" in p["text"] for p in world.made("teamchat_post"))
    assert db.query("SELECT outcome FROM outcomes WHERE prospect_id='p3_sec'")[0][0] == "handed_over"
    assert len([a for a in asked(world) if a["subject"] == "p3"]) == 1 and world.made("world_channel_send") == []


@pytest.mark.parametrize("subject", ["$title", "={title}", "Approval", "$body"])
def test_a_binding_with_another_subject_is_not_used(subject):
    ours = registry.load().binding["request_approval"]
    assert binding_problems(ours, TOOLS) == [] and unfit(ours, TOOLS, {ASK: "Ask the approver"}) == []
    assert "subject has to be the prospect's lead_id" in binding_problems({**ours, "args": {**ours["args"], "subject": subject}}, TOOLS)
