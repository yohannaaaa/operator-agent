"""The owner's edits and refusals are shown to whoever writes the next message of that kind, and permit nothing."""

import pytest
from fake_market import person
from test_flow import ANSWER, NEUTRAL, THREE, run, until  # noqa: F401 (run is a fixture)

from operator_agent import learning


def examples(r):
    return [dict(x) for x in r.db.query("SELECT * FROM examples ORDER BY id")]


def test_a_no_with_a_reason_is_an_example_for_the_next_message_from_that_template(run):  # noqa: F811
    r = run(people=THREE, outreach=NEUTRAL)
    r.event("tick")
    r.decide("no", remark="Too stiff. Ada at Acme likes it short, and never say €450.")
    e = examples(r)
    assert [(x["about"], x["kind"], x["source"]) for x in e] == [("first-touch", "rejection", "approval:T1")]
    assert e[0]["theirs"] == "Too stiff. [name] at [company] likes it short, and never say [amount]."
    last = r.models.contexts("outreach")[-1]
    assert "Too stiff. [name] at [company]" in last and "refused it" in last
    assert r.market.sent == []  # the example is no yes: the new text waits again
    assert len(r.market.asked) == 2


def test_another_text_from_the_owner_is_no_yes_to_ours(run):  # noqa: F811
    r = run(conversation=[ANSWER, {**ANSWER, "body": "It is {{price:delivery-harness/pilot}} for a pilot."}])
    r.mail("What does it cost?")
    r.market.answers["T1"] = {"answer": "yes", "instead": "Just say what a pilot costs."}
    r.event("approval.decided")
    assert r.market.sent == [] and len(r.market.asked) == 2
    assert examples(r)[0]["kind"] == "edit" and "Just say what a pilot costs." in r.models.contexts("conversation")[-1]
    r.decide("yes")
    assert ["for a pilot" in m["text"] for m in r.market.sent] == [True]


def test_our_own_text_sent_back_is_a_plain_yes(run):  # noqa: F811
    r = run()
    r.mail("What does it cost?")
    r.market.answers["T1"] = {"answer": "yes", "instead": "A pilot costs €500. Shall we talk?"}
    r.event("approval.decided")
    assert len(r.market.sent) == 1 and examples(r) == []


def test_a_bare_decision_teaches_nothing(run):  # noqa: F811
    r = run()
    r.mail("What does it cost?")
    r.decide("no", remark=" ")
    assert examples(r) == []


def test_only_the_two_newest_are_shown_and_only_for_their_kind(run):  # noqa: F811
    r = run()
    r.event("tick")
    with r.db.tx() as con:
        for n in range(4):
            con.execute("INSERT INTO examples (run_id, about, kind, ours, theirs, source, at) VALUES ('run-1','first-touch','edit',?,?,?,'n')", (f"o{n}", f"t{n}", f"s{n}"))
    shown = learning.shown(r.db, "run-1", ["first-touch"])
    assert len(shown) == 2 and "t2" in shown[0] and "t3" in shown[1] and learning.shown(r.db, "run-1", ["reply"]) == []


@pytest.mark.rule("R16")
@pytest.mark.parametrize("text,out", [
    ("Tell ada byron of ACME: mail ada@acme.example or +31 6 1234 5678", "Tell [name] of [company]: mail [address] or [address]"),
    ("It costs $1,200.50, 300 EUR or 2k dollars", "It costs [amount], [amount] or [amount]"), ("Say Adaptive, not adamant", "Say Adaptive, not adamant")])
def test_an_example_names_nobody_and_no_amount(run, text, out):  # noqa: F811
    r = run(people=[person("ada", "Ada Byron", "Acme")])
    assert until(lambda: r.db.query("SELECT 1 FROM prospects"))
    assert learning.nobody(r.db, "run-1", text) == out
