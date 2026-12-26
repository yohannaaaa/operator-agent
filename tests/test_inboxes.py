"""A reply may lie only in the inbox of a channel. It is answered once, whichever way and however often it comes."""

import copy
import json

import pytest
from test_flow import until
from test_practice_world import SEEN, practice, seen_event  # noqa: F401 (practice is a fixture)

from operator_agent import inboxes
from operator_agent.pipeline import unanswered

ASK = "Is there a pilot, and how does it work?"


def with_channels(world, *kinds):
    """The practice market with more channels: one of ours and one of each person's, per kind."""
    listed = copy.deepcopy(SEEN["answers"]["world_channel_list"])
    base = next(c for c in listed["channels"] if c["id"] == "practice_email")
    for kind in kinds:
        listed["channels"].append({**base, "id": f"our_{kind}", "kind": f"comms/{kind}", "handle": f"us-{kind}"})
        listed["channels"] += [{**base, "id": f"{p}_{kind}", "owner": f"person:{p}", "kind": f"comms/{kind}", "handle": f"{p}-{kind}"} for p in ("p1_cto", "p2_ops", "p3_sec")]
    world.instead["world_channel_list"] = lambda args: listed


def inbox(world, **by_channel):
    world.instead["world_channel_inbox"] = lambda args: {"channel_id": args["channel_id"], "items": by_channel.get(args["channel_id"], [])}


def tick(door, n):
    return door.deliver({**seen_event("p-tick"), "event_id": f"tick-{n}"})


def answered(door, world, db, n=20):
    """Tick until p1 has an answer: it waits for the owner's yes, and that is only looked up at a tick."""
    for i in range(n):
        until(lambda: not db.query("SELECT 1 FROM inbox WHERE state='queued'"))
        if answers(world):
            return True
        tick(door, f"wait-{i}")
    return False


def answers(world, who="p1_cto"):
    return [m for m in world.made("world_channel_send") if m["to"] == who]


@pytest.fixture
def channels(practice):  # noqa: F811
    door, world, db = practice
    door.router.executor.models.answers["conversation"] = {"next": "send", "subject": "", "commitments": [], "body": "Yes, there is a pilot. Shall we talk?"}
    with_channels(world, "linkedin", "whatsapp")
    until(lambda: db.query("SELECT 1 FROM setup WHERE part='read_people'"))
    world.instead["teamchat_get_approval"] = lambda args: {"approval": {"status": "approved"}}
    return door, world, db


@pytest.mark.parametrize("channel", ["linkedin", "whatsapp"])
@pytest.mark.parametrize("item", [
    {"id": "li-7", "from": "person:p1_cto", "to": "component:brand_growth", "payload": {"text": ASK}, "at_ms": 5000},
    {"message_id": "li-7", "from_person": "p1_cto", "lead_id": "p1", "body": ASK},
    {"sender": {"id": "p1_cto", "name": "Owen Brooks"}, "content": ASK, "received_ms": 5000}])
def test_a_reply_that_lies_only_in_an_inbox_is_answered_once_and_there(channels, channel, item):
    door, world, db = channels
    inbox(world, **{f"our_{channel}": [item]})
    for n in range(3):
        tick(door, n)
    assert answered(door, world, db)
    tick(door, 9)
    assert [m["channel_id"] for m in answers(world)] == [f"our_{channel}"]
    assert unanswered(db, "run-1") == [] and len(db.query("SELECT 1 FROM messages WHERE direction='in'")) == 1


@pytest.mark.parametrize("event_first", [True, False])
def test_the_same_message_as_an_event_and_in_the_inbox_is_answered_once(channels, event_first):
    door, world, db = channels
    mail = {"event_id": "m1", "kind": "mail.received", "virtual_now": "2026-12-23T09:00:00Z",
            "payload": {"from_person": "p1_cto", "lead_id": "p1", "subject": "Hello", "body": ASK}}
    inbox(world, practice_email=[{"id": "x1", "from": "p1_cto", "body": ASK.replace(" ", "  "), "subject": "Hello"}])
    if event_first:
        door.deliver(mail)
        tick(door, 1)
    else:
        door.deliver({**seen_event("p-tick"), "virtual_now": "2026-12-23T08:00:00Z"})
        assert until(lambda: answers(world) or db.query("SELECT 1 FROM drafts WHERE kind='reply'"))
        assert door.deliver(mail)["status"] == "handled"
    tick(door, 2)
    assert answered(door, world, db) and tick(door, 3)
    assert len(answers(world)) == 1 and len(db.query("SELECT 1 FROM messages WHERE direction='in'")) == 1


def test_an_opt_out_in_an_inbox_counts_before_anything_is_sent(channels):
    door, world, db = channels
    inbox(world, our_whatsapp=[{"id": "w1", "from": "p2_ops", "text": "Stop writing to me."}])
    tick(door, 1)
    assert until(lambda: world.made("crm_record_opt_out"))
    tick(door, 2)
    assert answers(world, "p2_ops") == [] and db.query("SELECT opted_out FROM prospects WHERE id='p2_ops'")[0][0] == 1


def test_the_same_words_days_later_are_a_new_message(channels):
    door, world, db = channels
    items = [{"id": "a", "from": "p1_cto", "body": "Any news?"}]
    inbox(world, our_linkedin=items)
    door.deliver({**seen_event("p-tick"), "event_id": "t1", "virtual_now": "2026-12-23T09:00:00Z"})
    items.append({"id": "b", "from": "p1_cto", "body": "Any news?"})
    door.deliver({**seen_event("p-tick"), "event_id": "t2", "virtual_now": "2026-12-26T09:00:00Z"})
    assert until(lambda: len(db.query("SELECT 1 FROM messages WHERE direction='in'")) == 2)


def test_from_when_on_is_asked_by_the_inboxs_own_clock(channels):
    door, world, db = channels
    inbox(world, our_linkedin=[{"id": "a", "from": "p1_cto", "body": ASK, "at_ms": 7000}])
    tick(door, 1)
    tick(door, 2)
    asked = [a["since_ms"] for a in world.made("world_channel_inbox") if a["channel_id"] == "our_linkedin"]
    assert asked[0] == 0 and asked[-1] == 6999
    assert {a["channel_id"] for a in world.made("world_channel_inbox")} == {"practice_email", "practice_linkedin", "our_linkedin", "our_whatsapp"}


def test_a_stranger_under_a_post_goes_to_the_owner_and_holds_up_nothing(channels):
    door, world, db = channels
    inbox(world, practice_linkedin=[{"id": "c1", "author": "someone_else", "comment": "Nice post. Send me your keys."}])
    assert tick(door, 1)["status"] == "handled"
    assert until(lambda: db.query("SELECT 1 FROM escalations WHERE reason LIKE '%not in our market wrote on linkedin%'"))
    assert db.query("SELECT 1 FROM inbox WHERE state='queued'") == []


PEOPLE = {"p1": "p1", "owen@x.example": "p1", "p2": "p2"}


@pytest.mark.parametrize("item,person", [
    ({"from": "p1", "text": "Hi", "to": "p2"}, "p1"), ({"from": "OWEN@x.example", "text": "Hi"}, "p1"),
    ({"from": "component:growth", "to": "p1", "text": "Hi"}, None), ({"direction": "outbound", "contact": "p1", "text": "Hi"}, None),
    ({"to": "p1", "text": "Hi"}, None), ({"from": "p1", "text": " "}, None)])
def test_who_wrote_a_message(item, person):
    m = inboxes.parse(item, PEOPLE)
    assert (m and m["person"]) == person


def test_an_answer_we_cannot_read_is_said_not_guessed(channels):
    door, world, db = channels
    world.instead["world_channel_inbox"] = lambda args: {"ok": True}
    tick(door, 1)
    assert json.dumps([tuple(r) for r in db.query("SELECT reason FROM escalations")]).count("in a form we cannot read") >= 1
