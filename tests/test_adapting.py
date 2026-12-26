"""A wrong forecast changes what is done next, inside the rules, and the change is on record with what caused it."""

import json

import pytest
from fake_market import person
from test_flow import NEUTRAL, THREE, run, until  # noqa: F401 (run is a fixture)
from test_lead import FOLLOW, approve_templates, plan

from operator_agent import lead as lead_module
from operator_agent.registry import RunRegistry

MANY = [person(f"p{n}", f"Person{n} Lastname{n}", f"Firm{n}") for n in range(8)]


def writes(text):
    """A first message or a follow-up; the second follow-up makes another point than the first."""
    if "Template follow-up" not in text:
        return NEUTRAL
    point = "Every change can be undone." if "leaves a record" in text else "Every change leaves a record."
    return {**FOLLOW, "slots": {"topic": "Your releases", "first_name": "you", "new_point": point, "question": "How do you release now?"}}


@pytest.fixture
def ready(run):  # noqa: F811
    r = run(people=MANY, outreach=writes, lead=plan([f"p{n}" for n in range(8)], forecasts=[("first", 8, 0), ("follow_up", 8, 0)]))
    assert until(lambda: r.db.query("SELECT 1 FROM setup WHERE part='read_people'") and not r.router.team.open("run-1") and not r.router._asking)
    approve_templates(r)
    return r


def tick(r, day):
    r.event("tick", at=f"2027-01-{day:02d}T09:00:00Z")


def changes(r):
    return [dict(x) for x in r.db.query("SELECT * FROM adaptations ORDER BY seq")]


def test_nobody_answers_so_the_next_first_message_goes_another_allowed_way(ready):
    r = ready
    tick(r, 4), tick(r, 8)
    c = changes(r)[0]
    assert c["what"] == "channel_order" and json.loads(c["before"]) == ["email", "linkedin"] and json.loads(c["after"]) == ["linkedin", "email"]
    assert "expected 8.0 replies and 0 of 8 answered" in c["because"] and json.loads(c["counts"])["email first"] == "0 of 8"
    assert r.db.query("SELECT 1 FROM traces WHERE agent='lead' AND action='changed_plan' AND reason LIKE '%0 of 8 answered%'")
    assert r.router.lead.channel_order("run-1", ["email", "linkedin"]) == ["linkedin", "email"]
    assert r.db.query("SELECT change FROM forecasts WHERE kind='first'")[0][0]


@pytest.mark.rule("R20")
def test_it_only_orders_what_is_allowed(ready):
    r = ready
    with r.db.tx() as con:
        con.execute("INSERT INTO adaptations (run_id, trigger, kind, what, before, after, because, counts, virtual_at) VALUES"
                    " ('run-1','x','first','channel_order','[]','[\"whatsapp\", \"linkedin\"]','x','{}','x')")
    assert r.router.lead.channel_order("run-1", ["email"]) == ["email"]
    assert r.router.lead.channel_order("run-1", ["email", "linkedin"]) == ["linkedin", "email"]
    tick(r, 4)
    assert len(r.market.sent) == 8  # these people have email only


@pytest.mark.rule("R02", "R03")
def test_follow_ups_that_bring_nothing_wait_longer_and_never_less_than_the_rule(ready):
    r = ready
    tick(r, 4)
    tick(r, 8)
    assert len(r.market.sent) == 16  # the first follow-up came after the days of the rule
    tick(r, 11)
    assert [c["after"] for c in changes(r) if c["what"] == "extra_days"] == ["2"]
    assert len(r.market.sent) == 16
    tick(r, 12)
    assert len(r.market.sent) == 16  # four days: enough for the rule, not for what we learned
    tick(r, 13)
    assert len(r.market.sent) == 24
    for day in (20, 26):
        tick(r, day)
    assert len(r.market.sent) == 24  # two follow-ups are the most


@pytest.mark.parametrize("stored,used", [("-9", 0), ("99", lead_module.EXTRA_MOST), ("2", 2)])
def test_what_is_stored_cannot_shorten_the_wait(ready, stored, used):
    with ready.db.tx() as con:
        con.execute("INSERT INTO adaptations (run_id, trigger, kind, what, before, after, because, counts, virtual_at) VALUES ('run-1','x','follow_up','extra_days','0',?,'x','{}','x')", (stored,))
    assert ready.router.lead.extra_days("run-1") == used


def test_a_forecast_that_was_right_changes_nothing(run):  # noqa: F811
    r = run(people=MANY, outreach=NEUTRAL, lead=plan([f"p{n}" for n in range(8)], forecasts=[("first", 0, 0)]))
    assert until(lambda: r.db.query("SELECT 1 FROM setup WHERE part='read_people'") and not r.router.team.open("run-1") and not r.router._asking)
    approve_templates(r)
    tick(r, 4), tick(r, 8)
    assert r.db.query("SELECT 1 FROM forecasts WHERE kind='first' AND scored_at IS NOT NULL") and not changes(r)


def test_the_lead_sees_how_many_answered_by_channel_and_kind(ready):
    r = ready
    tick(r, 4)
    tick(r, 8), tick(r, 12)
    assert any("first on email: 0 of 8 answered" in c for c in r.models.contexts("lead"))


def test_learning_touches_no_rule_price_claim_or_template(ready):
    r = ready
    before = r.db.query("SELECT COUNT(*) FROM registry_versions")[0][0]
    tick(r, 4), tick(r, 8), tick(r, 12)
    assert changes(r) and r.db.query("SELECT COUNT(*) FROM registry_versions")[0][0] == before


def test_what_the_owner_changed_reaches_the_first_message_to_somebody_else(run):  # noqa: F811
    r = run(people=THREE, outreach=NEUTRAL)
    r.event("tick")
    r.market.answers["T1"] = {"answer": "yes", "remark": "Fine. From now on begin with their problem, not with us."}
    r.event("approval.decided")
    later = r.models.contexts("outreach")[1:]
    assert len(r.market.sent) >= 1 and later and all("begin with their problem" in c for c in later)
