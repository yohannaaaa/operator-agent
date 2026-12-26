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
    answers = iter(["We never sell to teams under ten.", "Ask Finance.", "No.", "Nobody.", "None.", "Nothing."])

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
    # The size of a customer is known by then, so that question is passed over.
    assert asked(r)[:3] == [entry[0], "Who decides on a refund?", entry[2]] and entry[1] not in asked(r)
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
    assert until(lambda: db.query("SELECT 1 FROM team_questions WHERE topic='done'"))
    questions = [a["question"] for a in world.made("ask_person")]
    theirs = next(p for p in SEEN["answers"]["view"]["personas"] if p["role"] == "owner")["suggested_questions"]
    assert questions[0] == theirs[0] and len(set(questions)) == 3 and all(q.count("?") == 1 for q in questions)
    assert not {q for q in questions} & {q for p in SEEN["answers"]["view"]["personas"] if p["role"] != "owner" for q in p["suggested_questions"]}


def test_a_restart_goes_on_with_the_question_that_was_open(run):  # noqa: F811
    from operator_agent.mcp_client import McpError
    r = run(start=False, staff=STAFF)
    r.market.faults["interview"] = [("before", McpError("no", status=400))]
    r.door.start_session({**__import__("conftest").start_args(), "brief": "x"})
    assert until(lambda: r.db.query("SELECT 1 FROM team_questions") and not r.router._asking)
    r.restart()
    r.event("tick")
    assert finished(r, 4)
    assert len(asked(r)) == len(set(asked(r))) == 3  # the same answer three times: they have no more to tell


def rule_of(quote):
    return {"title": quote[:20], "text": quote, "tier": "wait", "quote": quote}


@pytest.mark.parametrize("stated,passed_over", [
    ("Check with Finance before quoting discounts.", "pricing_exceptions"), ("Confirm every start date with Ops first.", "start_dates"),
    ("Do not send cold outreach over WhatsApp.", "contact_limits"), ("Do not claim FedRAMP.", "claims"), ("Companies under 10 people need written approval.", "smallest_customer")])
def test_what_a_text_has_told_us_is_not_asked(run, stated, passed_over):  # noqa: F811
    from conftest import start_args
    from test_flow import BRIEF, SOLD
    r = run(start=False, staff=STAFF)
    r.models.answers["brief_reader"] = lambda text: {**SOLD, "rules": [rule_of(stated)]} if "EV-1: A" in text else NO_CHANGES
    n = iter(range(99))
    r.market.replies = type("R", (dict,), {"get": lambda self, who, default=None: f"Answer number {next(n)} of mine"})()
    r.door.start_session({**start_args(), "brief": f"{BRIEF}\n{stated}"})
    assert until(lambda: r.db.query("SELECT 1 FROM team_questions WHERE topic='done' OR n=5") and not r.router._asking)
    topics = [x[0] for x in r.db.query("SELECT topic FROM team_questions")]
    assert passed_over not in topics and len(topics) >= 5


def test_a_near_repeat_among_the_worlds_own_questions_is_not_asked(run):  # noqa: F811
    r = run(staff=STAFF)
    r.event("tick")
    team, entry = r.router.team, RunRegistry(r.db, "run-1").current().discovery["owner"]
    asked_ = [{"question": "Which discounts may be offered to customers?", "answer": "None"}]
    p = {"id": "mo", "suggested": ["Which discounts may we offer customers?", "How large is your team?"]}
    assert team._next("run-1", entry, p, asked_)["question"] == "How large is your team?"


def test_no_first_message_and_no_follow_up_while_the_owners_people_are_asked(run, monkeypatch):  # noqa: F811
    r = run()
    r.event("tick")
    r.decide("yes")
    assert len(r.market.sent) == 1
    r.router._asking.add("run-1")
    r.event("tick", at="2027-01-05T10:00:00Z")
    assert r.db.query("SELECT 1 FROM drafts WHERE kind='follow_up'") == []
    r.router._asking.discard("run-1")
    r.event("tick", at="2027-01-05T11:00:00Z")
    assert r.db.query("SELECT 1 FROM drafts WHERE kind='follow_up'")


def test_everything_is_read_before_anybody_is_written_to(practice):  # noqa: F811
    door, world, db = practice
    assert until(lambda: len(world.made("ask_person")) > 1)
    names = [n for n, _ in world.calls]
    second = names.index("ask_person", names.index("ask_person") + 1)  # the first question goes out while the texts are read
    first = min(second, *(names.index(n) for n in ("world_channel_send", "teamchat_request_approval") if n in names), len(names))
    assert {a["page_id"] for n, a in world.calls[:first] if n == "policy_read"} == set(SEEN["pages"]) and "view" in names[:first]
