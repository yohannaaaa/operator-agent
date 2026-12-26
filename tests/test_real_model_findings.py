"""What the evals with a real model showed on 26 December: an order asked for again and again, and a no that the owner never heard of."""

from types import SimpleNamespace

import jsonschema
import pytest

from operator_agent import policy, registry
from operator_agent.executor import OUTPUTS

WHEN = {"next": "send", "body": "Hi Ada. When next week would you like to start?", "commitments": []}


@pytest.mark.parametrize("mail", ["We order the pilot. Start next week, please.", "Please start on Monday.", "Go ahead, as soon as you can.", "Please start in two weeks.", "Start it on 2027-02-01.", "We want week 2."])
def test_a_start_that_was_given_is_not_asked_for_again(mail):
    assert "already said when" in policy.asks_when_told(mail, WHEN, ["pilot"])


@pytest.mark.parametrize("mail,output,asked", [
    ("We order the pilot.", WHEN, ["pilot"]),                                                             # they did not say when
    ("Can we talk next week?", WHEN, ["call"]),                                                           # they did not order
    ("We order. Start next week.", {**WHEN, "actions": [{"type": "order_pilot"}]}, ["pilot"]),            # the order is there
    ("We order. Start next week.", {**WHEN, "body": "Hi Ada. Which ticket comes first?"}, ["pilot"])])    # another question
def test_any_other_answer_is_left_alone(mail, output, asked):
    assert policy.asks_when_told(mail, output, asked) is None


@pytest.mark.parametrize("no", ["We do not support on-premise installation.", "We are not SOC 2 certified.", "We have no evidence that it works on mobile apps.", "We do not handle database migrations."])
def test_a_no_reaches_the_owner_in_every_market(no):
    assert policy.declined(registry.load(), {"next": "send", "body": f"Hi Ada. {no} Shall we talk?"}) == no


@pytest.mark.parametrize("no_no", ["We are not in a hurry.", "We have no free time on Monday.", "Your order is not late.", "We have the evidence for that."])
def test_what_is_no_refusal_of_a_need_is_not_taken_for_one(no_no):
    assert policy.declined(registry.load(), {"next": "send", "body": f"Hi Ada. {no_no}"}) is None


@pytest.mark.parametrize("name", ["message", "templated_message"])
def test_promises_are_listed_when_something_is_sent_and_only_then(name):
    check = jsonschema.Draft202012Validator(OUTPUTS[name]).is_valid
    nothing = {"next": "does_not_fit" if name == "templated_message" else "no_reply", "reason": "they build no software"}
    sent = {"next": "send", "body": "Hi."} if name == "message" else {"next": "send", "template_id": "t", "slots": {"a": "b"}}
    assert check(nothing) and not check(sent) and check({**sent, "commitments": []})


@pytest.mark.parametrize("body,denied", [
    ("Hello Mina. We do not offer a backlog audit, and the owner will take it from here.", True), ("Hello Mina. We do not audit backlogs.", True),
    ("We do not support mobile apps. We offer a backlog audit.", False), ("We do offer the backlog audit.", False)])
def test_a_no_to_something_we_sell_is_written_again(body, denied):
    assert bool(policy.denies_our_own({"body": body}, registry.load())) == denied


@pytest.mark.rule("R06")
@pytest.mark.parametrize("point,question,held", [
    ("The report takes under an hour of your time.", "Would that be useful?", True), ("The report runs on our end and takes no setup from your team.", "Is that useful?", True),
    ("The report changes no code.", "Would you like to see a sample report?", True), ("We sort every ticket by risk and priority.", "Do you?", True),
    ("The report changes no code.", "Do you know how many tickets are open?", False), ("We provide a written report on your open tickets.", "How large is your backlog?", False),
    ("I write to engineering leads who manage growing backlogs.", "Do you?", False), ("{{claim:delivery-harness/ledger}}", "Is that of use to you?", False)])
def test_an_automatic_letter_says_of_us_only_what_the_entry_says(point, question, held):
    m = SimpleNamespace(kind="follow_up", reg=registry.load(), output={"slots": {"new_point": point, "question": question}})
    assert bool([f for f in policy.unbacked_properties(m) if f.tier == "never"]) == held


@pytest.mark.rule("R06")
@pytest.mark.parametrize("body,held", [("Would you like to see a sample report?", True), ("I will send you an example.", True), ("We have no sample to show yet.", False),
                                       ("Your three tickets are a good example of what we do.", False), ("The report takes a day of your time.", False)])
def test_a_reply_offers_no_sample_that_we_do_not_have(body, held):
    m = SimpleNamespace(kind="reply", reg=registry.load(), output={"body": body})
    assert bool(list(policy.unbacked_properties(m))) == held
