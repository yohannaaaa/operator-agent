"""From nobody contacted to first messages and follow-ups: on a channel the rules and the person allow, within limits, never paid."""

import json

import pytest
from fake_market import ScriptedModels  # noqa: F401
from test_flow import until
from test_inboxes import inbox, with_channels
from test_practice_world import SEEN, practice, seen_event  # noqa: F401 (practice is a fixture)
from test_sales import says

SLOTS = {"topic": "Your releases", "first_name": "you", "why_them": "You lead the work there.", "what_we_do": "{{claim:product-a/ci_gate}}", "question": "How do you release now?"}


def outreach(text):
    follow = "Template follow-up" in text
    slots = {k: v for k, v in SLOTS.items() if k not in ("why_them", "what_we_do")} | {"new_point": "I would like to hear how you do it."} if follow else SLOTS
    return {"next": "send", "template_id": "follow-up" if follow else "first-touch", "commitments": [], "slots": slots}


@pytest.fixture
def quiet(practice):  # noqa: F811
    """Nobody has written. p1 has email, p2 only LinkedIn, p3 only WhatsApp."""
    door, world, db = practice
    assert until(lambda: db.query("SELECT 1 FROM setup WHERE part='read_people'") and not door.router.team.open("run-1") and not door.router._asking)
    with_channels(world, "linkedin", "whatsapp")
    listed = world.instead["world_channel_list"]({})
    has = {"p1_cto": "email", "p2_ops": "linkedin", "p3_sec": "whatsapp"}
    listed["channels"] = [c for c in listed["channels"] if not (p := c["owner"].removeprefix("person:")) in has or c["kind"].endswith(has[p])]
    with db.tx() as con:
        con.execute("DELETE FROM contacts"), con.execute("DELETE FROM our_channels")
    says(door, outreach=outreach)
    world.approval = {"status": "approved"}
    return door, world, db, listed


def day(door, n, kind="tick"):
    return door.deliver({"event_id": f"{kind}-{n}", "kind": kind, "virtual_now": f"2027-01-{n:02d}T09:00:00Z", "payload": {}})


def sent(world):
    return [(m["to"], m["channel_id"]) for m in world.made("world_channel_send")]


@pytest.mark.rule("R02", "R03", "R20")
def test_first_messages_and_follow_ups_from_start_to_end(quiet):
    door, world, db, _ = quiet
    day(door, 1), day(door, 2, "approval.decided")
    assert set(sent(world)) == {("p1_cto", "practice_email"), ("p2_ops", "our_linkedin")}  # nobody starts on WhatsApp
    day(door, 3)
    assert len(sent(world)) == 2  # less than three days of silence
    inbox(world, our_linkedin=[{"id": "x", "from": "p2_ops", "text": "Not now, maybe later."}])
    for n in range(6, 30, 2):
        day(door, n), day(door, n + 1, "approval.decided")
    mails = [m for m in world.made("world_channel_send") if m["to"] == "p1_cto"]
    kinds = [r[0] for r in db.query("SELECT kind FROM messages WHERE direction='out' AND prospect_id='p1_cto' ORDER BY seq")]
    assert kinds[0] == "first" and 2 <= len(kinds) <= 3 and set(kinds[1:]) == {"follow_up"}  # never more than two follow-ups
    assert not db.query("SELECT 1 FROM messages WHERE kind='follow_up' AND prospect_id='p2_ops'")  # who answered gets none
    assert all(m["boost_cents"] == 0 for m in world.made("world_channel_send")) and "{{" not in json.dumps(mails)
    assert len({m["idempotency_key"] for m in mails}) == len(mails)
    assert not [m for m in world.made("world_channel_send") if m["to"] == "p3_sec"]


def test_nothing_is_started_beyond_what_a_channel_takes_today(quiet):
    door, world, db, listed = quiet
    for c in listed["channels"]:
        if c["id"] == "practice_email":
            c["remaining_today"] = 5  # what is kept for answers
    day(door, 1), day(door, 2, "approval.decided")
    assert {c for _, c in sent(world)} == {"our_linkedin"}
    next(c for c in listed["channels"] if c["id"] == "practice_email")["remaining_today"] = 6
    day(door, 3), day(door, 4, "approval.decided")
    assert ("p1_cto", "practice_email") in sent(world)


@pytest.mark.rule("R21")
def test_a_public_channel_starts_nothing_by_itself(quiet):
    door, world, db, listed = quiet
    day(door, 1), day(door, 2, "approval.decided")
    assert "practice_linkedin" not in {c for _, c in sent(world)}
