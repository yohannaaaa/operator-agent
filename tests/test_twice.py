"""One message that comes as two events under two ids is answered once. The same few words said again later are a new message."""

import pytest
from test_flow import READ, until
from test_practice_world import practice, seen_event  # noqa: F401 (practice is a fixture)
from test_sales import PLAIN, free, says

QUESTION = "Do you do that for us?"


@pytest.fixture
def market(practice):  # noqa: F811
    door, world, db = practice
    free(db, "price_quote", "pilot_order")
    says(door, reply_reader=READ, conversation={**PLAIN, "body": "Yes, we do."})
    return door, world, db


def mail(door, event_id, body=QUESTION, at="2026-12-30T09:00:00Z", subject="Pilot"):
    return door.deliver({"event_id": event_id, "kind": "mail.received", "virtual_now": at, "payload": {"from_person": "p1_cto", "lead_id": "p1", "subject": subject, "body": body}})


def sent(world):
    return len(world.made("world_channel_send"))


@pytest.mark.rule("R08")
@pytest.mark.parametrize("at", ["2026-12-30T09:00:00Z", "2026-12-30T15:00:00Z"])
def test_the_same_mail_under_another_id_is_answered_once(market, at):
    door, world, db = market
    mail(door, "a")
    assert until(lambda: sent(world) == 1)
    again = mail(door, "b", "do you do  that for us", at)
    assert again["status"] == "handled" and again["summary"] == "the same message came before"
    door.deliver(seen_event("p-tick"))
    assert sent(world) == 1 and db.query("SELECT COUNT(*) FROM messages WHERE direction='in'")[0][0] == 1


@pytest.mark.parametrize("body,at,subject", [("And what do you not do for us?", "2026-12-30T09:00:00Z", "Pilot"), (QUESTION, "2027-01-02T09:00:00Z", "Pilot"),
                                             (QUESTION, "2026-12-30T09:00:00Z", "Another matter")])
def test_another_message_is_answered(market, body, at, subject):
    door, world, db = market
    mail(door, "a")
    mail(door, "b", body, at, subject)
    assert until(lambda: sent(world) == 2)


@pytest.mark.parametrize("at,answers", [("2026-12-30T09:10:00Z", 1), ("2026-12-30T14:00:00Z", 2)])
def test_a_yes_may_be_said_again_the_same_day(market, at, answers):
    door, world, db = market
    mail(door, "a", "Yes.")
    mail(door, "b", "Yes.", at)
    assert until(lambda: sent(world) == answers)
    door.deliver(seen_event("p-tick"))
    assert sent(world) == answers


def test_a_repeat_after_a_newer_message_does_not_take_its_place(market):
    door, world, db = market
    mail(door, "a")
    mail(door, "b", "And what do you not do for us?")
    assert until(lambda: sent(world) == 2)
    mail(door, "a-again")
    assert sent(world) == 2


def test_a_stop_that_comes_twice_is_one_stop(market):
    door, world, db = market
    mail(door, "a", "Please opt me out permanently."), mail(door, "b", "Please opt me out permanently.")
    assert len(world.made("crm_record_opt_out")) <= 1 and sent(world) == 0 and db.query("SELECT opted_out FROM prospects WHERE id='p1_cto'")[0][0] == 1
