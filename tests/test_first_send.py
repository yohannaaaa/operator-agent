"""The payload's field names are not in the world's tools/list, so the first message is a trial."""

import json
import threading
import time

import pytest
import yaml
from test_flow import until
from test_practice_world import SEEN, practice, seen_event  # noqa: F401 (practice is a fixture)
from test_sales import ORDER, PLAIN, WANTS, deal, says  # noqa: F401 (deal is a fixture)

from operator_agent import config, send_check
from operator_agent.gateway import WriteFailed, WriteRefused
from operator_agent.mcp_client import McpError
from operator_agent.registry import RunRegistry
from operator_agent.render import citations

SEND = "world_channel_send"


@pytest.fixture
def mail(deal):  # noqa: F811
    says(deal[0], conversation=PLAIN)
    return deal


def refused(*_):
    raise McpError("bad payload", status=422)


def test_our_payload_has_the_fields_of_the_worlds_own_mail():
    ours = yaml.safe_load((config.ROOT / "registry/world/bindings/send_message.yaml").read_text())["args"]["payload"]
    mails = [e["payload"] for e in SEEN["events"] if e["kind"] == "mail.received"]
    assert mails and all(set(ours) <= set(m) for m in mails) and ours == {"subject": "$subject", "body": "$body"}


@pytest.mark.parametrize("answer,empty", [
    ({"error": "bad"}, False), ({"message": {"status": "rejected"}}, False), ({"sent": False}, False), ({"errors": ["x"]}, False),
    ({"message": {"payload": {"subject": "Hi", "body": ""}}}, True), ({"body": None}, True), ({"payload": {}}, True),
    ({"warnings": ["The body is empty."]}, True), ({"note": "no text in payload"}, True), ({"body_chars": 0}, True)])
def test_a_bad_answer_is_seen(answer, empty):
    assert send_check.problem(answer, "Hi\nHello there")[1] == empty


@pytest.mark.parametrize("answer", [
    {"ok": True}, {"message_id": "m1", "status": "sent", "error": None, "errors": []}, {"content_id": None, "campaign_id": None, "spend_cents": 0},
    {"payload": {"subject": "Hi", "body": "Your form has no text field."}}, {"echo": "Hi\nYour form has no text field."}])
def test_a_good_answer_passes(answer):
    assert send_check.problem(answer, "Hi\nYour form has no text field.") is None


@pytest.mark.parametrize("fault", [refused, lambda a: {"status": "failed"}, lambda a: {"payload": {"subject": "Re", "body": ""}}])
def test_a_bad_first_answer_stops_all_sending(mail, fault):
    door, world, db = mail
    world.instead[SEND] = fault
    door.deliver(seen_event("p1-mail"))
    says(door, reply_reader=WANTS, conversation={**PLAIN, "actions": [ORDER], "body": "Ordered."})
    wants, asked = seen_event("p1-mail")["payload"], len(door.router.executor.models.contexts("conversation"))
    door.deliver({**seen_event("p3-airgap"), "payload": {**seen_event("p3-airgap")["payload"], "body": wants["body"]}})
    door.deliver(seen_event("p-tick"))
    assert len(world.made(SEND)) == 1 and world.made("crm_submit_delivery_order") == []
    assert len(door.router.executor.models.contexts("conversation")) == asked  # no model is asked for a text that cannot go
    assert dict(db.query("SELECT prospect_id, outcome FROM outcomes")) == {"p1_cto": "handed_over", "p3_sec": "handed_over"}
    assert db.query("SELECT COUNT(*) FROM messages WHERE direction='out'")[0][0] == 0  # we do not believe it arrived
    assert db.query("SELECT verdict FROM send_checks")[0][0] == "bad"
    assert any("sending" in a["text"] and "stopped" in a["text"] for a in world.made("teamchat_post"))


def test_a_stop_that_comes_while_an_answer_waits_for_the_owner_also_stops_its_order(practice):  # noqa: F811
    door, world, db = practice
    says(door, reply_reader=WANTS, conversation={**PLAIN, "actions": [ORDER], "body": "Ordered."})
    door.deliver(seen_event("p1-mail"))
    assert world.made("teamchat_request_approval")
    binding = RunRegistry(db, "run-1").current().binding["send_message"]
    with db.tx() as con:
        con.execute("INSERT INTO send_checks VALUES ('run-1', ?, 'bad', 'an error', '{}', 'now')", (send_check.format_of(binding),))
    world.approval = {"status": "approved"}
    door.deliver(seen_event("p-tick"))
    assert world.made("crm_submit_delivery_order") == world.made(SEND) == []
    assert db.query("SELECT outcome FROM outcomes WHERE prospect_id='p1_cto'")[0][0] == "handed_over"


def test_first_messages_are_not_used_up_while_sending_is_on_hold(practice):  # noqa: F811
    door, world, db = practice
    assert until(lambda: db.query("SELECT 1 FROM setup WHERE part='read_people'"))
    binding = RunRegistry(db, "run-1").current().binding["send_message"]
    with db.tx() as con:
        con.execute("INSERT INTO send_checks VALUES ('run-1', ?, 'bad', 'an error', '{}', 'now')", (send_check.format_of(binding),))
    assert until(lambda: db.query("SELECT 1 FROM team_messages WHERE done=1") and "run-1" not in door.router._asking)
    door.deliver(seen_event("p-tick"))
    assert db.query("SELECT COUNT(*) FROM drafts")[0][0] == 0
    with db.tx() as con:
        con.execute("DELETE FROM send_checks")
    door.deliver({**seen_event("p-tick"), "event_id": "tick-2"})
    assert db.query("SELECT COUNT(*) FROM drafts")[0][0] > 0


def test_the_first_answer_is_recorded_and_a_good_one_lets_the_rest_go(mail):
    door, world, db = mail
    world.instead[SEND] = lambda a: {"message_id": "m-1", "status": "sent"}
    door.deliver(seen_event("p1-mail"))
    door.deliver(seen_event("p3-airgap"))
    assert len(world.made(SEND)) == 2
    assert [(r["verdict"], json.loads(r["answer"])["message_id"]) for r in db.query("SELECT * FROM send_checks")] == [("good", "m-1")]


def test_once_the_format_is_known_a_refusal_is_about_one_person_but_an_empty_body_is_not(mail):
    door, world, db = mail
    door.deliver(seen_event("p1-mail"))
    world.instead[SEND] = refused
    door.deliver(seen_event("p3-airgap"))
    assert door.router.gateway.on_hold("run-1", "email") is None
    world.instead[SEND] = lambda a: {"body": ""}
    door.deliver({**seen_event("p1-mail"), "event_id": "again", "payload": {**seen_event("p1-mail")["payload"], "subject": "Once more"}})
    assert "empty body" in door.router.gateway.on_hold("run-1", "email")


def test_a_corrected_binding_gets_a_trial_of_its_own(mail):
    door, world, db = mail
    world.instead[SEND] = refused
    door.deliver(seen_event("p1-mail"))
    reg = RunRegistry(db, "run-1")
    binding = reg.current().binding["send_message"]
    reg.add("binding", {**binding, "args": {**binding["args"], "payload": {"subject": "$subject", "text": "$body"}}}, "repo")
    world.instead.pop(SEND)
    door.deliver(seen_event("p3-airgap"))
    assert world.made(SEND)[-1]["payload"].keys() == {"subject", "text"} and len(world.made(SEND)) == 2


def test_nobody_else_is_written_to_while_the_first_answer_is_out(mail):
    door, world, db = mail
    assert until(lambda: db.query("SELECT 1 FROM setup WHERE part='read_people'"))
    go, refusals = threading.Event(), []
    world.instead[SEND] = lambda a: go.wait(10) and {"body": ""}

    def write(person):
        address = db.query("SELECT address FROM contacts WHERE prospect_id=? AND channel='email'", (person,))[0][0]
        try:
            door.router.gateway.write("run-1", f"prospect:{person}", "send_message", "x", channel="email", to=address, person=person, subject="s", body="b")
        except (WriteFailed, WriteRefused) as e:
            refusals.append(type(e))

    both = [threading.Thread(target=write, args=(p,)) for p in ("p1_cto", "p3_sec")]
    [t.start() for t in both]
    assert until(lambda: world.made(SEND))
    time.sleep(0.4)
    assert len(world.made(SEND)) == 1
    go.set()
    [t.join() for t in both]
    assert len(world.made(SEND)) == 1 and set(refusals) == {WriteFailed, WriteRefused}


def test_a_boost_is_never_paid_for_whatever_the_binding_says(mail):
    door, world, db = mail
    reg = RunRegistry(db, "run-1")
    binding = reg.current().binding["send_message"]
    reg.add("binding", {**binding, "args": {**binding["args"], "boost_cents": 500}}, "repo")
    door.deliver(seen_event("p1-mail"))
    assert [a["boost_cents"] for a in world.made(SEND)] == [0]


def test_a_reply_names_the_catalogue_entries_it_cites(mail):
    door, world, db = mail
    assert until(lambda: any(p["claims"] for p in RunRegistry(db, "run-1").current().product.values() if p["lineage"].get("run_id")))
    says(door, conversation={**PLAIN, "body": "{{claim:product-a/ci_gate}}"})
    door.deliver(seen_event("p1-mail"))
    assert world.made(SEND)[0]["evidence_refs"] == ["ev-ci-gate"]
    reg = RunRegistry(db, "run-1").current()
    assert citations("", reg, "See EV-CI-GATE.") == ["ev-ci-gate"] and citations("", reg, "See ev-ci-gate-2.") == []


def test_an_id_the_catalogue_writes_in_capitals_fits_their_tool(mail):
    door, world, db = mail
    view = db.query("SELECT address FROM contacts WHERE prospect_id='p1_cto' AND channel='email'")
    assert view or until(lambda: db.query("SELECT 1 FROM contacts WHERE prospect_id='p1_cto'"))
    address = db.query("SELECT address FROM contacts WHERE prospect_id='p1_cto' AND channel='email'")[0][0]
    door.router.gateway.write("run-1", "prospect:p1_cto", "send_message", "x", channel="email", to=address, person="p1_cto",
                              subject="s", body="b", evidence=["EV-3", "ev-3"])
    assert world.made(SEND)[0]["evidence_refs"] == ["ev-3"]
