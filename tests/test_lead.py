"""The lead plans, code decides what it may plan, and the figures say whether the goal is in reach."""

import json

import pytest
from conftest import start_args
from fake_market import ScriptedModels, person
from test_flow import NEUTRAL, READ, THREE, run, until  # noqa: F401 (run is a fixture)

from operator_agent.lead import target_of
from operator_agent.models import ModelError
from operator_agent.registry import RunRegistry

FOLLOW = {"next": "send", "commitments": [], "template_id": "follow-up"}


def plan(order=(), hold=(), forecasts=(), reason="It opens talks."):
    return {"assignments": [{"task": f"first:{p}", "decision": "hold" if p in hold else "now", "reason": "r"} for p in order],
            "forecasts": [{"kind": k, "replies": r, "calls": c} for k, r, c in forecasts], "reason": reason}


def first_to(r):
    return [x["person"] if "person" in x else x["to"] for x in r.market.sent]


def approve_templates(r):
    from operator_agent.render import template_text
    reg = RunRegistry(r.db, "run-1")
    for t in list(reg.current().template.values()):
        reg.approve_template(t["id"], template_text(t), "test")


def ready(run, **kw):
    r = run(people=THREE, outreach=NEUTRAL, **kw)
    assert until(lambda: r.db.query("SELECT 1 FROM setup WHERE part='read_people'"))
    approve_templates(r)
    return r


def rows(r, table):
    return [dict(x) for x in r.db.query(f"SELECT * FROM {table} ORDER BY rowid")]


# ---- the plan ----------------------------------------------------------------------------------------
def test_the_leads_order_is_the_order_of_the_work_and_all_of_it_goes_through_the_flow(run):  # noqa: F811
    r = ready(run, lead=plan(["cy", "ada", "bob"]))
    r.event("tick")
    given = [a["prospect_id"] for a in rows(r, "assignments")]
    assert given == ["cy", "ada", "bob"] and len(r.market.sent) == 3
    assert rows(r, "plans")[0]["made_by"] == "lead"
    assert {t["agent"] for t in rows(r, "traces")} >= {"lead", "outreach", "policy"}


def test_a_task_nobody_offered_does_not_exist_and_a_forgotten_one_is_still_done(run):  # noqa: F811
    r = ready(run, lead=plan(["stranger", "bob"]))
    r.event("tick")
    assert [a["prospect_id"] for a in rows(r, "assignments")] == ["bob", "ada", "cy"] and len(r.market.sent) == 3


def test_nobody_is_held_back_twice(run):  # noqa: F811
    r = ready(run, lead=plan(["ada", "bob", "cy"], hold=["ada", "bob", "cy"]))
    r.event("tick")
    assert r.market.sent == [] and {a["decision"] for a in rows(r, "assignments")} == {"hold"}
    r.event("tick")
    assert len(r.market.sent) == 3


@pytest.mark.rule("R01")
def test_the_lead_cannot_have_somebody_written_to_who_asked_us_to_stop(run):  # noqa: F811
    r = ready(run, lead=plan(["ada", "bob", "cy"]))
    with r.db.tx() as con:
        con.execute("UPDATE prospects SET opted_out=1, state='opted_out' WHERE id='ada'")
    r.event("tick")
    assert len(r.market.sent) == 2 and "first:ada" not in r.models.contexts("lead")[0]


def test_without_an_answer_of_the_model_all_allowed_work_is_done(run):  # noqa: F811
    r = ready(run, lead=ModelError("down"))
    r.event("tick")
    assert len(r.market.sent) == 3 and rows(r, "plans")[0]["made_by"] == "default"


def test_the_lead_sees_figures_and_candidates_but_no_message_and_no_address(run):  # noqa: F811
    r = ready(run, lead=plan(["bob", "cy"]), conversation={"next": "no_reply", "commitments": [], "reason": "a thank-you"})
    r.mail("My secret words are blue giraffe.")
    r.event("tick")
    seen = r.models.contexts("lead")[0]
    assert "giraffe" not in seen and "@" not in seen and "first:bob" in seen and "Book 3 qualified calls" in seen
    assert "0 of 3 calls booked" in seen and "replies: 1" in seen


def test_the_model_is_not_asked_when_there_is_nothing_to_plan(run):  # noqa: F811
    r = ready(run, lead=plan(["ada", "bob", "cy"]))
    r.event("tick")
    r.event("tick")
    assert len(r.models.contexts("lead")) == 1 and len(rows(r, "plans")) == 2


def test_the_same_trigger_keeps_its_plan(run):  # noqa: F811
    r = ready(run, lead=plan(["ada", "bob", "cy"], hold=["cy"]))
    tasks = [{"id": f"first:{p}", "kind": "first", "person": p, "channel": "email"} for p in ("ada", "bob", "cy")]
    assert r.router.lead.plan("run-1", "t", tasks) == r.router.lead.plan("run-1", "t", tasks) == ["first:ada", "first:bob"]
    assert len(r.models.contexts("lead")) == 1 and len(rows(r, "forecasts")) == 1


# ---- forecasts ------------------------------------------------------------------------------------------
def test_a_forecast_is_written_before_the_work_and_scored_when_it_is_due(run):  # noqa: F811
    seen = []
    r = ready(run, lead=plan(["ada", "bob", "cy"], forecasts=[("first", 3, 9)]), reply_reader=READ,
              conversation={"next": "no_reply", "commitments": [], "reason": "a thank-you"})
    r.models.answers["outreach"] = lambda text: seen.append(len(rows(r, "forecasts"))) or NEUTRAL
    r.event("tick")
    assert seen == [1, 1, 1]
    f = rows(r, "forecasts")[0]
    assert (f["expected_replies"], f["expected_calls"], f["made_by"]) == (3, 3, "lead")  # never more than the people written to
    r.mail("Thanks.", at="2026-12-29T10:00:00Z")
    r.event("tick", at="2026-12-30T10:00:00Z")
    assert rows(r, "forecasts")[0]["scored_at"] is None  # not due yet
    r.event("tick", at="2026-12-31T10:00:01Z")
    f = rows(r, "forecasts")[0]
    assert (f["replies"], f["calls"], f["scored_at"]) == (1, 0, "2026-12-31T10:00:01Z") and "1 of 3 answered" in f["change"]


def test_a_forecast_whose_messages_are_not_out_waits(run):  # noqa: F811
    r = run(people=THREE, outreach=NEUTRAL)  # the template needs the owner's yes, which does not come
    r.event("tick")
    r.event("tick", at="2027-01-10T10:00:00Z")
    assert rows(r, "forecasts") and all(f["scored_at"] is None for f in rows(r, "forecasts"))
    assert len(rows(r, "forecasts")) == 1  # nobody stands in two open forecasts


def test_our_own_figures_bound_the_next_forecast(run):  # noqa: F811
    r = ready(run)
    people = [f"p{n}" for n in range(6)]
    with r.db.tx() as con:
        for p in people:
            con.execute("INSERT INTO prospects (run_id, id, name, company, state) VALUES ('run-1', ?, ?, ?, 'contacted')", (p, p, p))
            con.execute("INSERT INTO messages (run_id, id, prospect_id, direction, kind, body, virtual_at) VALUES ('run-1', ?, ?, 'out', 'first', 'x', '2026-12-28T10:00:00Z')", (p, p))
        con.execute("INSERT INTO forecasts VALUES ('run-1', 'old', 'first', ?, 3, 1, 'lead', 'a', 'b', 0, 0, 'c', NULL)", (json.dumps(people),))
    r.models.answers["lead"] = plan(["ada", "bob", "cy"], forecasts=[("first", 3, 2)])
    r.event("tick")
    assert [f["expected_replies"] for f in rows(r, "forecasts")][-1] == 1  # none of six answered


# ---- the goal --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text,measure,out", [
    ("Book 3 qualified calls with the owner in the 4-week cycle", "qualified_calls_booked", ("calls", 3, 28)),
    ("Grow.", "five pilots ordered in 30 days", ("orders", 5, 30)), ("Two demos this month, then pilots", "demos held", ("calls", 2, None)),
    ("Get replies from ten companies", "number of replies", ("replies", None, None)), ("Win trust", "brand feeling", (None, None, None)),
    ("Recall the customers' names", "names known", ("orders", None, None))])
def test_what_a_goal_is_measured_by_is_read_from_its_words(text, measure, out):
    t = target_of({"text": text, "measure": measure})
    assert (t["what"], t["target"], t["days"]) == out


def told(r):
    return [(e["subject"], e["reason"]) for e in rows(r, "escalations") if e["subject"].startswith("goal")]


def goal(r, **g):
    reg = RunRegistry(r.db, "run-1")
    owner = next(iter(reg.current().owner.values()))
    reg.add("owner", {**owner, "goal": {"text": "Book calls", "measure": "calls", **g}}, "brief")


def test_the_owner_hears_once_and_in_figures_that_the_goal_is_at_risk(run):  # noqa: F811
    r = ready(run)
    r.event("tick")
    assert told(r) == []  # three people for three calls: still in reach
    with r.db.tx() as con:
        con.execute("UPDATE prospects SET state='declined' WHERE id='ada'")
    r.event("tick")
    r.event("tick")
    assert told(r) == [("goal at risk", "0 of 3 calls booked, day 0 of 28. The goal is at risk: 3 more are needed, and only 2 people are still open to it")]
    assert any("goal at risk: 0 of 3 calls booked" in n["detail"] for n in r.market.notes)


def test_a_goal_behind_its_time_is_at_risk_and_one_out_of_time_is_missed(run):  # noqa: F811
    r = ready(run)
    goal(r, target=2, period_days=10)
    r.event("tick")
    assert told(r) == []
    r.event("tick", at="2027-01-02T11:00:00Z")
    assert told(r)[0][0] == "goal at risk" and "5 of 10 days are gone" in told(r)[0][1]
    r.event("tick", at="2027-01-08T10:00:00Z")
    assert told(r)[1] == ("goal missed", "0 of 2 calls booked, day 11 of 10")


def test_a_goal_that_is_reached_or_cannot_be_counted_is_said_so(run):  # noqa: F811
    r = ready(run)
    goal(r, target=1, period_days=10)
    with r.db.tx() as con:
        con.execute("INSERT INTO calls VALUES ('run-1', 'ada', 's', 'now')")
    r.event("tick")
    goal(r, text="Win trust", measure="brand feeling")
    r.event("tick")
    assert [s for s, _ in told(r)] == ["goal reached", "goal"] and "cannot count" in told(r)[1][1]
