"""A whole conversation in a made-up market: brief, first message, approval, reply, price, opt-out."""

import time

import pytest
from conftest import start_args
from market import BUSY, LOST, Market, ScriptedModels, person, registry_with_bindings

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


class Run:
    inline_s = 20.0

    def __init__(self, db, tmp_path, people=None, **models):
        self.db = db
        self.market = Market(people or [person("ada", "Ada Byron", "Acme")])
        self.models = ScriptedModels(**{"brief_reader": NO_CHANGES, "reply_reader": READ, "outreach": FIRST,
                                        "conversation": ANSWER, **models})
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

    def mail(self, text, who="ada@acme.example", **kw):
        return self.event("mail.received", mail={"sender": who, "title": "Re: hello", "text": text}, **kw)

    def decide(self, answer, ticket=None, remark=None):
        self.market.answers[ticket or list(self.market.asked)[-1]] = {"answer": answer, "remark": remark}
        return self.event("approval.decided")

    def one(self, sql):
        return self.db.query(sql)[0][0]


@pytest.fixture
def run(db, tmp_path, monkeypatch):
    made = []

    def make(start=True, **kw):
        r = Run(db, tmp_path, **kw)
        made.append(r)
        if start:
            r.door.start_session(start_args())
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
    assert r.mail("What does a pilot cost?")["status"] == "handled"
    r.models.answers["reply_reader"] = RuntimeError("down")
    assert r.mail("Hello?")["status"] == "accepted"
    assert r.one("SELECT COUNT(*) FROM inbox WHERE state='queued'") == 1
    assert r.one("SELECT COUNT(*) FROM escalations WHERE subject='event:e2'") == 1


def test_an_event_kind_that_is_not_built_is_reported(run):
    r = run()
    assert r.event("call.updated")["status"] == "accepted"
    assert "not built" in r.one("SELECT reason FROM escalations WHERE subject='event:e1'")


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
    r.door.start_session(start_args())
    assert r.event("tick")["summary"] == "nothing to start"
    assert r.mail("hello")["status"] == "accepted"
    assert r.one("SELECT COUNT(*) FROM world_tools") == 5
    assert [t for t, _ in r.market.calls] == []


@pytest.mark.rule("R13", "R16")
def test_the_agents_see_one_prospect_and_the_reader_has_no_tools(run):
    from operator_agent.executor import tools_for
    r = run(people=[person("ada", "Ada Byron", "Acme"), person("bob", "Bob Stone", "Borealis")],
            conversation={**ANSWER, "body": "Bob Stone at Borealis bought one."})
    r.event("tick")
    r.mail("Who else uses it?")
    for who, text in r.models.seen:
        if "Ada Byron" in text:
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
