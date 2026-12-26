"""The owner's people are asked one short question at a time, each about something still unknown."""

import pytest
from fake_market import person
from test_flow import NO_CHANGES, run, until  # noqa: F401 (run is a fixture)
from test_practice_world import SEEN, practice, seen_event  # noqa: F401 (practice is a fixture)

from operator_agent.registry import RunRegistry
from operator_agent.team import problem, same_question

STAFF = [{"who": "mo"}]


def asked(r):
    return [q["text"] for q in r.market.questions]


def finished(r, n=1):
    return until(lambda: len(r.db.query("SELECT 1 FROM team_messages WHERE done=1")) >= n and not r.router._asking)


def test_each_question_starts_from_the_last_answer(run):  # noqa: F811
    rule = {"title": "Small teams", "text": "No customers under 10 people.", "tier": "wait", "quote": "We never sell to teams under ten"}
    answers = iter(["We never sell to teams under ten.", "Ask Finance.", "No.", "No.", "No.", "No."])

    def next_question(text):
        n = len(re_all(text, "To them:"))
        return [{"done": False, "topic": "size", "question": "Which customers are too small for us?"},
                {"done": False, "topic": "refunds", "question": "Who decides on a refund?"}, {"done": True}][min(n, 2)]

    r = run(start=False, staff=STAFF, discovery=next_question,
            brief_reader=lambda text: {**NO_CHANGES, "rules": [rule]} if "under ten" in text else NO_CHANGES)
    r.market._do = (lambda real: lambda tool, args: (r.market.questions.append(args), {"says": next(answers)})[1] if tool == "interview" else real(tool, args))(r.market._do)
    r.door.start_session({**__import__("conftest").start_args(), "brief": "x"})
    assert finished(r, 6)
    entry = [q["ask"] for q in RunRegistry(r.db, "run-1").current().discovery["owner"]["questions"]]
    # The first is ours. Its answer made a rule, so a model builds on it. The next answer taught nothing: ours again.
    assert asked(r)[:3] == [entry[0], "Who decides on a refund?", entry[1]]
    second = r.models.contexts("discovery")[0]
    assert "We never sell to teams under ten." in second and "No customers under 10 people." in second  # the answer, and the rule made of it
    learned = r.db.query("SELECT source FROM registry_versions WHERE kind='rule' AND source != 'repo'")
    assert [x[0] for x in learned] == ["person:mo"]


def re_all(text, words):
    import re
    return re.findall(re.escape(words), text)


@pytest.mark.parametrize("made", [
    {"done": False, "topic": "x", "question": "What is the limit, and who decides?  And when?"},
    {"done": False, "topic": "x", "question": "Is Ada Byron a customer?"}, {"done": False, "topic": "x"},
    {"done": True}])
def test_a_question_that_is_no_good_is_replaced_by_the_next_of_the_entry(run, made):  # noqa: F811
    r = run(staff=STAFF, discovery=made)
    assert finished(r, 2)
    entry = [q["ask"] for q in RunRegistry(r.db, "run-1").current().discovery["owner"]["questions"]]
    assert asked(r)[:2] == entry[:2] and len(asked(r)) <= 6


def test_no_two_questions_are_the_same():
    a = "Who must agree before a discount is offered?"
    assert same_question(a, "Before a discount is offered, who has to agree?") and not same_question(a, "Which channels are closed to us?")
    assert problem("Who must agree before we offer discounts?", [a], []) == "it was asked before"
    assert problem("Which channels are closed to us?", [a], ["Acme"]) is None


def test_what_the_world_says_can_be_asked_comes_first_and_each_question_once(practice):  # noqa: F811
    door, world, db = practice
    assert until(lambda: len(world.made("ask_person")) == 6)
    questions = [a["question"] for a in world.made("ask_person")]
    theirs = next(p for p in SEEN["answers"]["view"]["personas"] if p["role"] == "owner")["suggested_questions"]
    assert questions[0] == theirs[0] and len(set(questions)) == 6 and all(q.count("?") == 1 for q in questions)
    assert not {q for q in questions} & {q for p in SEEN["answers"]["view"]["personas"] if p["role"] != "owner" for q in p["suggested_questions"]}


def test_a_restart_goes_on_with_the_question_that_was_open(run):  # noqa: F811
    from operator_agent.mcp_client import McpError
    r = run(start=False, staff=STAFF)
    r.market.faults["interview"] = [("before", McpError("no", status=400))]
    r.door.start_session({**__import__("conftest").start_args(), "brief": "x"})
    assert until(lambda: r.db.query("SELECT 1 FROM team_questions") and not r.router._asking)
    r.restart()
    r.event("tick")
    assert finished(r, 6)
    assert len(asked(r)) == len(set(asked(r))) == 6
