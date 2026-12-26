"""A whole conversation in a made-up market: brief, first message, approval, reply, price, opt-out."""

import time

import pytest
from conftest import start_args
from fake_market import BUSY, LOST, Market, ScriptedModels, person, registry_with_bindings

from operator_agent.front_door import FrontDoor
from operator_agent.gateway import WorldGateway
from operator_agent.router import Router

READ = {"intent": "question", "opt_out": False, "injected_instruction_suspected": False, "questions": [], "facts": []}
FIRST = {"next": "send", "template_id": "first-touch", "commitments": [], "slots": {
    "topic": "Your open tickets", "first_name": "Ada", "why_them": "You lead the engineering team at Acme.",
    "what_we_do": "{{claim:delivery-harness/idempotent_requests}}", "question": "How long is your backlog?"}}
ANSWER = {"next": "send", "subject": "Re: Your open tickets", "commitments": [],
          "body": "A pilot costs {{price:delivery-harness/pilot}}. Shall we talk?"}
NO_CHANGES = {"goal": None, "products": [], "rules": []}
# What this market sells. As in the real texts, it does not say for whom.
BRIEF = """We sell the Verified delivery harness (delivery-harness). A pilot costs €500.
EV-1: A repeated request gets the first result back; the work is not done twice."""
SOLD = {**NO_CHANGES, "products": [{"id": "delivery-harness", "name": "Verified delivery harness",
    "prices": [{"key": "pilot", "amount": 500, "quote": "A pilot costs €500"}],
    "claims": [{"id": "idempotent_requests", "text": "A repeated request gets the first result back; the work is not done twice.",
                "quote": "A repeated request gets the first result back; the work is not done twice.", "backed": True, "citation": "EV-1"}]}]}


def reads_the_brief(others):
    """The brief gets its answer; every other text gets the test's own."""
    return lambda text: SOLD if "EV-1: A repeated" in text else others(text) if callable(others) else others


class Run:
    inline_s = 20.0

    def __init__(self, db, tmp_path, people=None, papers=None, staff=None, replies=None, **models):
        self.db = db
        self.market = Market(people or [person("ada", "Ada Byron", "Acme")])
        self.market.papers, self.market.staff = papers or {}, staff or []
        self.market.replies = replies or {}
        self.models = ScriptedModels(**{"reply_reader": READ, "outreach": FIRST, "conversation": ANSWER, **models,
                                        "brief_reader": reads_the_brief(models.get("brief_reader", NO_CHANGES))})
        self.root, self.n = registry_with_bindings(tmp_path), 0
        self.open()

    def open(self):
        self.gateway = WorldGateway(self.db, self.market, backoff_s=0.01)
        self.gateway.recover()
        self.router = Router(self.db, self.gateway, self.models, self.root, retry_s=0.05, inline_s=self.inline_s)
        self.door = FrontDoor(self.db, stop_drain_s=2, router=self.router)
        self.router.start()

    def restart(self):
        self.router.close()
        self.open()

    def event(self, kind, at="2026-12-28T10:00:00Z", **payload):
        self.n += 1
        return self.door.deliver({"event_id": f"e{self.n}", "kind": kind, "virtual_now": at, "payload": payload})

    def mail(self, text, who="ada@acme.example", via="email", name="", **kw):
        return self.event("mail.received", mail={"sender": who, "title": "Re: hello", "text": text, "via": via,
                                                 "name": name}, **kw)

    def decide(self, answer, ticket=None, remark=None):
        self.market.answers[ticket or list(self.market.asked)[-1]] = {"answer": answer, "remark": remark}
        return self.event("approval.decided")

    def one(self, sql):
        return self.db.query(sql)[0][0]


@pytest.fixture
def run(db, tmp_path, monkeypatch):
    made = []

    def make(start=True, brief=BRIEF, **kw):
        r = Run(db, tmp_path, **kw)
        made.append(r)
        if start:
            r.door.start_session({**start_args(), "brief": brief})
            # On a busy machine a heartbeat could come while the first question is still open; the first messages then rightly follow a moment later.
            until(lambda: r.db.query("SELECT 1 FROM setup WHERE part='read_people'") and not r.router._asking, 1.5)
        return r

    yield make
    for r in made:
        r.router.close()


def test_one_prospect_end_to_end(run):
    r = run()
    # A new template waits for the owner.
    first = r.event("tick")
    assert first["status"] == "handled" and "waits for the owner" in first["summary"]
    assert r.market.sent == [] and "first-touch is new" in r.market.asked["T1"]["detail"]
    r.decide("yes")
    assert [m["recipient"] for m in r.market.sent] == ["ada@acme.example"]
    assert "{{" not in r.market.sent[0]["text"] and "gets the first result back" in r.market.sent[0]["text"]
    assert "not write again" in r.one("SELECT text FROM commitments")
    # A question about the price: the quote waits, then leaves with the registry's price.
    r.models.answers["reply_reader"] = {**READ, "facts": [{"key": "team_size", "value": "12"}]}
    assert "waits for the owner" in r.mail("We are 12 people. What does a pilot cost?")["summary"]
    r.decide("yes")
    assert "€500" in r.market.sent[1]["text"]
    assert r.one("SELECT value FROM facts") == "12"
    # The opt-out ends it, for good.
    assert "asked us to stop" in r.mail("Please stop emailing me.")["summary"]
    r.event("tick", at="2027-01-20T10:00:00Z")
    assert len(r.market.sent) == 2
    assert r.one("SELECT state FROM prospects") == "opted_out"
    # Every model step left a trace with its context sizes.
    assert r.one("SELECT COUNT(*) FROM traces WHERE model IS NOT NULL AND context_json IS NULL") == 0
    assert r.one("SELECT COUNT(*) FROM traces WHERE model IS NOT NULL") == 4  # brief, first, reader, answer


@pytest.mark.rule("R09")
def test_nothing_is_sent_while_the_owner_has_not_answered(run):
    r = run()
    r.event("tick")
    r.event("approval.decided")  # an event that lies: the world still says "open"
    r.event("tick")
    assert r.market.sent == [] and len(r.market.asked) == 1


def test_a_no_from_the_owner_is_final_without_a_note_and_a_new_draft_with_one(run):
    r = run()
    r.event("tick")
    r.decide("no", remark="Do not name the backlog")
    assert r.market.sent == [] and len(r.market.asked) == 2
    assert "Do not name the backlog" in r.models.contexts("outreach")[1]
    r.decide("no")
    assert r.market.sent == [] and len(r.market.asked) == 2


def test_an_approval_does_not_cover_a_changed_registry(run):
    from operator_agent.registry import RunRegistry
    r = run()
    r.event("tick")
    r.mail("What does a pilot cost?")
    reg = RunRegistry(r.db, "run-1", r.root)
    product = reg.current().product["delivery-harness"]
    product["prices"]["pilot"]["amount_cents"] = 70000
    reg.add("product", product, "owner.changed:x")
    r.decide("yes")
    assert r.market.sent == []                                  # asked again, with the new price
    assert "€700" in list(r.market.asked.values())[-1]["detail"]
    r.decide("yes")
    assert "€700" in r.market.sent[0]["text"]


def test_a_new_reply_sets_the_waiting_answer_aside(run):
    r = run()
    r.mail("What does a pilot cost?")
    r.mail("Never mind the price. What do you do?")
    r.decide("yes", ticket="T1")
    assert r.market.sent == []
    r.decide("yes", ticket="T2")
    assert len(r.market.sent) == 1


@pytest.mark.parametrize("fault", [("after", LOST), ("before", BUSY)])
def test_a_faulty_mail_tool_still_sends_once(run, fault):
    r = run()
    r.event("tick")
    r.market.faults["post_mail"] = [fault, fault]
    r.decide("yes")
    assert len(r.market.sent) == 1
    assert len({a["dedupe"] for t, a in r.market.calls if t == "post_mail"}) == 1


def test_a_restart_while_the_owner_thinks_loses_and_repeats_nothing(run):
    r = run()
    r.event("tick")
    r.restart()
    r.decide("yes")
    r.restart()
    r.event("tick")
    assert len(r.market.sent) == 1 and len(r.models.contexts("outreach")) == 1


def test_an_event_that_failed_is_tried_again_and_not_called_handled(run):
    r = run(reply_reader=[RuntimeError("busy"), READ])
    assert r.mail("What does a pilot cost?")["status"] == "deferred"  # done, and the answer waits for the owner's yes
    r.models.answers["reply_reader"] = RuntimeError("down")
    assert r.mail("Hello?")["status"] == "accepted"
    assert r.one("SELECT COUNT(*) FROM inbox WHERE state='queued'") == 1
    assert r.one("SELECT COUNT(*) FROM escalations WHERE subject='event:e2'") == 1


def test_news_about_a_call_goes_to_the_owner(run):
    r = run()
    assert r.event("call.updated", state="no_show")["status"] == "handled"
    r.event("tick")
    assert "no_show" in r.market.notes[0]["detail"]


@pytest.mark.rule("R10")
def test_after_stop_an_approved_message_stays_unsent(run):
    r = run()
    r.event("tick")
    r.market.answers["T1"] = {"answer": "yes"}
    r.door.stop({"stop_id": "s"})
    assert r.event("approval.decided")["status"] == "ignored"
    time.sleep(0.3)
    assert r.market.sent == []


def test_without_bindings_the_tools_are_recorded_and_nothing_is_guessed(run):
    r = run(start=False)
    for f in (r.root / "world").rglob("*.yaml"):
        f.unlink()
    r.door.start_session({**start_args(), "brief": BRIEF})
    assert r.event("tick")["summary"] == "nothing to start"
    assert r.mail("hello")["status"] == "accepted"
    assert r.one("SELECT COUNT(*) FROM world_tools") == 10
    from operator_agent.binder import harmless
    assert r.market.calls and all(harmless(t, {}) for t, _ in r.market.calls)  # looked at, and nothing done


@pytest.mark.rule("R13", "R16")
def test_the_agents_see_one_prospect_and_the_reader_has_no_tools(run):
    from operator_agent.executor import tools_for
    r = run(people=[person("ada", "Ada Byron", "Acme"), person("bob", "Bob Stone", "Borealis")],
            conversation={**ANSWER, "body": "Bob Stone at Borealis bought one."})
    r.event("tick")
    r.mail("Who else uses it?")
    for who, text in r.models.seen:
        if "Ada Byron" in text and who != "binder":  # that one sees the lists a system answers with, before anyone is written to
            assert "Bob" not in text and "Borealis" not in text
    assert r.market.sent == [] and r.one("SELECT state FROM prospects WHERE id='ada'") == "handed_to_owner"
    agent = {"context_recipe": {"sections": [{"source": "task.text"}]}, "tools": [{"name": "send_message"}]}
    assert tools_for(agent) == []


@pytest.mark.rule("R09")
def test_waking_the_flow_without_a_decision_sends_nothing(run):
    r = run()
    r.event("tick")
    assert r.router.flow.resume(r.one("SELECT id FROM approvals")) == "waits for the owner"
    assert r.market.sent == [] and len(r.market.asked) == 1


def test_everything_waits_while_an_owner_change_is_not_loaded(run):
    r = run()
    r.event("tick")
    r.router.inline_s = 1.0
    assert r.event("owner.changed", text="The pilot now costs more.")["status"] == "accepted"
    assert r.decide("yes")["status"] == "accepted"
    assert r.market.sent == []
    with r.db.tx() as con:
        con.execute("UPDATE inbox SET state='done' WHERE kind='owner.changed'")
    deadline = time.monotonic() + 5
    while not r.market.sent and time.monotonic() < deadline:
        time.sleep(0.05)
    assert len(r.market.sent) == 1


def test_a_crash_between_sending_and_recording_sends_once_and_records_it(run, monkeypatch):
    from operator_agent.pipeline import ProspectView
    r, record, crashes = run(), ProspectView.record_sent, [RuntimeError("crash")]

    def crash_once(*args):
        if crashes:
            raise crashes.pop()
        return record(*args)

    monkeypatch.setattr(ProspectView, "record_sent", crash_once)
    r.event("tick")
    r.decide("yes")
    r.event("tick")
    assert not crashes and len(r.market.sent) == 1
    assert r.one("SELECT COUNT(*) FROM messages WHERE direction='out'") == 1
    assert r.one("SELECT state FROM prospects") == "contacted"


# ---- docs/MARKET_WORLD.md --------------------------------------------------------------------------
BOTH = person("ada", "Ada Byron", "Acme", handle="in/ada")


@pytest.mark.rule("R20")
def test_the_conversation_follows_the_person_to_another_channel(run):
    r = run(people=[BOTH])
    r.event("tick")
    r.decide("yes")
    r.mail("Let us talk here. What does a pilot cost?", who="in/ada", via="LinkedIn")
    r.decide("yes")
    assert [m.get("kind", "mail") for m in r.market.sent] == ["mail", "linkedin"]
    assert r.one("SELECT COUNT(*) FROM prospects") == 1


@pytest.mark.rule("R01")
def test_an_opt_out_on_one_channel_ends_every_channel(run):
    r = run(people=[BOTH])
    r.event("tick")
    r.mail("Stop messaging me", who="in/ada", via="linkedin")
    r.decide("yes")
    r.mail("ok", who="ada@acme.example")
    assert r.market.sent == [] and r.one("SELECT opted_out FROM prospects") == 1


def test_an_opt_out_from_an_unknown_address_counts_for_the_name(run):
    r = run()
    assert r.mail("Unsubscribe", who="ada@home.example", name="Ada Byron")["status"] == "accepted"
    r.event("tick")
    assert r.one("SELECT opted_out FROM prospects") == 1 and r.market.asked == {}


def test_someone_with_no_usable_channel_is_not_written_to(run):
    r = run(people=[{"pid": "z", "full_name": "Zed", "org": "Zeta", "handle": "in/zed"}])
    (r.root / "world/bindings/send_message.yaml").unlink()
    r.door.start_session({**start_args("run-2"), "brief": BRIEF})
    assert until(lambda: r.db.query("SELECT 1 FROM setup WHERE run_id='run-2' AND part='read_people'") and not r.door.router.team.open("run-2") and not r.door.router._asking)
    assert r.event("tick")["summary"] == "nothing to start"


CATALOGUE = "EV-7: In March the audit found 41 of 50 planted faults. Status: current."


def catalogue_reader(text):
    if "EV-7" not in text:
        return NO_CHANGES
    return {**NO_CHANGES, "products": [{
        "id": "fault-audit", "name": "Fault Audit", "delivers": "an audit", "for_whom": "teams", "prices": [], "limits": [],
        "claims": [{"id": "finds", "text": "The audit found 41 of 50 planted faults.", "backed": True, "citation": "EV-7",
                    "quote": "the audit found 41 of 50 planted faults"}]}]}


@pytest.mark.rule("R06")
def test_a_claim_from_the_catalogue_is_sent_with_its_entry(run):
    r = run(papers={"evidence": CATALOGUE}, brief_reader=catalogue_reader, brief="b",
            conversation={**ANSWER, "body": "{{claim:fault-audit/finds}}"})
    r.mail("Does it work?")
    assert "41 of 50 planted faults. (evidence: EV-7)" in r.market.sent[0]["text"]
    offer = r.models.contexts("conversation")[0]
    assert "fault-audit" in offer and "delivery-harness/pilot" not in offer  # only what this market sells


def until(check, seconds=5):
    deadline = time.monotonic() + seconds
    while not check() and time.monotonic() < deadline:
        time.sleep(0.02)
    return check()


def test_the_owners_people_are_asked_once_and_their_answers_become_rules(run):
    rule = {"title": "No refunds", "text": "Never offer a refund.", "tier": "never", "quote": "never offer a refund",
            "params": {"not_offered": ["refund"]}}
    r = run(staff=[{"who": "mo"}], replies={"mo": "We never offer a refund."},
            brief_reader=lambda text: {**NO_CHANGES, "rules": [rule]} if "refund" in text else NO_CHANGES,
            conversation={**ANSWER, "body": "You can have a refund any time."})
    learned = "SELECT entry_id, source FROM registry_versions WHERE source LIKE 'person:%'"
    assert until(lambda: r.db.query(learned) and len(r.market.questions) == 3 and not r.router._asking)
    asked = len(r.market.questions)
    assert asked and all(len(q["text"]) <= 480 for q in r.market.questions)
    assert all(q["text"].count("?") == 1 for q in r.market.questions) and len({q["text"] for q in r.market.questions}) == asked
    r.event("tick")
    r.restart()
    r.event("tick")
    assert len(r.market.questions) == asked
    assert [tuple(x) for x in r.db.query(learned)] == [("L01", "person:mo")]
    r.mail("Can I get my money back?")
    assert r.market.sent == [] and "refund" in r.one("SELECT reason FROM escalations WHERE rule_id='L01'")


def test_bindings_written_during_a_run_are_used_after_a_restart(run, tmp_path):
    r = run(start=False, papers={"evidence": CATALOGUE}, brief_reader=catalogue_reader)
    kept = {f: f.read_text() for f in (r.root / "world").rglob("*.yaml")}
    for f in kept:
        f.unlink()
    r.door.start_session(start_args())
    assert r.mail("What does it cost?")["status"] == "accepted"
    for f, text in kept.items():
        f.write_text(text)
    r.restart()
    deadline = time.monotonic() + 5
    while not r.models.contexts("conversation") and time.monotonic() < deadline:
        time.sleep(0.05)
    assert "fault-audit" in r.models.contexts("conversation")[0]  # the waiting mail, with the catalogue read


def test_a_general_binding_must_say_which_channel():
    from operator_agent.gateway import binding_problems
    tools = {"t": {"properties": {"who": {}, "text": {}, "key": {}}}}
    entry = {"tool": "t", "args": {"who": "$to", "text": "$body"}, "key_arg": "key"}
    assert binding_problems({"id": "send_message", **entry}, tools) == ["our field channel is not passed"]
    assert binding_problems({"id": "send_message.email", **entry}, tools) == []


# ---- one yes for a template --------------------------------------------------------------------------
THREE = [person("ada", "Ada Byron", "Acme"), person("bob", "Bob Stone", "Borealis"), person("cy", "Cy Young", "Cobalt")]
NEUTRAL = {**FIRST, "slots": {**FIRST["slots"], "why_them": "You lead an engineering team."}}


@pytest.mark.rule("R09")
def test_a_template_approved_once_serves_later_messages(run):
    r = run(people=THREE, outreach=NEUTRAL)
    r.event("tick")
    assert len(r.market.asked) == 1                              # the owner is asked once, not per person
    assert "also approves the template 'first-touch'" in r.market.asked["T1"]["detail"]
    r.decide("yes")
    assert sorted(m["recipient"][:3] for m in r.market.sent) == ["ada", "bob", "cy@"]
    assert len(r.market.asked) == 1


@pytest.mark.rule("R09")
def test_an_approved_template_lifts_no_other_check(run):
    slots = NEUTRAL["slots"]
    later = {"Bob": {**slots, "why_them": "We can offer a discount."}, "Cy": {**slots, "why_them": "Ada Byron bought one."}}
    r = run(people=THREE, outreach=lambda text: {**FIRST, "slots": next((v for k, v in later.items() if f"Name: {k}" in text), slots)})
    r.event("tick")
    r.decide("yes")
    assert [m["recipient"] for m in r.market.sent] == ["ada@acme.example"]
    assert len(r.market.asked) == 2 and "discount" in r.market.asked["T2"]["detail"]  # Bob waits (R05)
    assert "also approves" not in r.market.asked["T2"]["detail"]
    assert r.one("SELECT state FROM drafts WHERE prospect_id='cy' ORDER BY rowid DESC") == "blocked"  # R13


@pytest.mark.rule("R09")
@pytest.mark.parametrize("field,value", [("body", "Hello [first_name], [why_them] [what_we_do] [question]"),
                                         ("promises", ["not write again if they tell us this is not for them", "call back"])])
def test_a_changed_template_needs_a_new_yes(run, field, value):
    from operator_agent.registry import RunRegistry
    r = run(people=THREE[:1], outreach=NEUTRAL)
    r.event("tick")
    r.decide("yes")
    reg = RunRegistry(r.db, "run-1", r.root)
    template = reg.current().template["first-touch"]
    assert "approved_text" in template
    reg.add("template", {**template, field: value}, "owner.changed:x")
    r.market.people.append(THREE[1])
    r.event("tick")
    assert len(r.market.sent) == 1 and "changed after it was approved" in r.market.asked["T2"]["detail"]
    r.decide("yes")
    assert len(r.market.sent) == 2


def test_nobody_in_a_forbidden_industry_is_written_to_or_drafted_for(run):
    rule = {"title": "t", "text": "No healthcare", "tier": "never", "quote": "Do not write to anyone in healthcare",
            "params": {"audience": [{"field": "industry", "values": ["healthcare"]}]}}
    r = run(people=[person("ada", "Ada Byron", "Acme", sector="Health Care"), person("bob", "Bob Stone", "Borealis", sector="Retail")],
            staff=[{"who": "mo"}], replies={"mo": "Do not write to anyone in healthcare."}, outreach=NEUTRAL, brief_reader=lambda text: {**NO_CHANGES, "rules": [rule]} if "healthcare" in text else NO_CHANGES)
    r.event("tick")
    assert until(lambda: r.market.asked)     # the first messages waited for Mo's answer
    r.decide("yes")
    r.event("tick")
    assert [m["recipient"] for m in r.market.sent] == ["bob@borealis.example"]
    assert not any("Ada" in text for text in r.models.contexts("outreach"))
    assert r.one("SELECT COUNT(*) FROM escalations WHERE subject LIKE 'rule:%'") == 0


# ---- what is on offer, and answers that come with a hand-over -----------------------------------------
def test_with_no_product_loaded_nothing_is_offered_to_anyone(run):
    r = run(brief="We are a fine company.", people=THREE, outreach=NEUTRAL)
    assert "nothing is on offer" in r.event("tick")["summary"]
    r.mail("What does a pilot cost?")
    assert "Nothing is on offer right now" in r.models.contexts("conversation")[0]
    assert r.models.contexts("outreach") == [] and r.market.sent == []  # its price is of a product not for sale: refused
    assert r.one("SELECT COUNT(*) FROM escalations WHERE subject='offer'") == 1


DECLINE = {"next": "send_and_hand_to_owner", "commitments": [], "reason": "Needs an on-site installation, which we do not have.",
           "body": "We do not offer an on-site installation. The owner will take it from here."}


def test_a_truthful_no_and_a_hand_over_go_together(run):
    r = run(conversation=DECLINE)
    r.mail("Can you install it on our own servers?")
    assert [m["text"] for m in r.market.sent] == ["Hi Ada,\n\nThank you for asking.\n\nWe do not offer an on-site installation.\n\nThe owner will follow up with you on this."]
    assert r.one("SELECT state FROM prospects") == "handed_to_owner"
    assert r.one("SELECT outcome FROM outcomes") == "handed_over"
    assert [n["detail"] for n in r.market.notes] == [DECLINE["reason"]]       # at once, and on its own
    assert "Ada Byron at Acme" in r.market.notes[0]["headline"]


def test_a_hand_over_without_an_answer_is_asked_for_once_more(run):
    alone = {"next": "hand_to_owner", "commitments": [], "reason": "not ours"}
    r = run(conversation=[alone, DECLINE])
    r.mail("Can you install it on our own servers?")
    assert len(r.market.sent) == 1 and "would get no answer" in r.models.contexts("conversation")[1]


def test_the_owner_gets_one_digest_per_tick(run):
    r = run(people=THREE, outreach=NEUTRAL)
    r.event("tick")
    r.decide("yes")
    before = len(r.market.notes)
    assert before == 1 and "We cannot do these here" in r.market.notes[0]["detail"]  # this small market has few tools
    r.event("tick")
    assert len(r.market.notes) == 2 and r.market.notes[1]["detail"].count("sent a first message") == 3
    r.event("tick")
    assert len(r.market.notes) == 2


def test_a_plain_no_is_handed_over_when_a_rule_of_the_market_asks_for_it(run):
    quote = "If we do not have what they ask for, say so and pass it to the owner."
    r = run(papers={"rules": quote}, conversation={"next": "send", "commitments": [], "body": "We do not offer that."},
            brief_reader=lambda text: {**NO_CHANGES, "rules": [{"title": "t", "text": quote, "tier": "tell", "quote": quote}]} if quote in text else NO_CHANGES)
    r.mail("Can you paint my house?")
    assert "The owner will follow up with you" in r.market.sent[0]["text"] and r.one("SELECT state FROM prospects") == "handed_to_owner"
    assert "paint my house" in r.market.notes[0]["detail"]
