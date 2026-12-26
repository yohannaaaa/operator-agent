"""The world does one thing at a time while somebody thinks about a question. Whoever waits for an answer of ours goes first."""

import threading
import time

from conftest import start_args
from test_flow import READ, run, until  # noqa: F401 (run is a fixture)
from test_practice_world import SEEN, practice, seen_event  # noqa: F401 (practice is a fixture)
from test_sales import DONE, PLAIN, WANTS, deal, own_approvals, says  # noqa: F401 (deal is a fixture)

from operator_agent import deals, team


class Loader:
    executor = None


def crew(monkeypatch, waiting, patience=60):
    asked = []

    class World:
        def read(self, run_id, intent, **f):
            asked.append(f["question"])

    class Db:
        def query(self, *a):
            return []

    monkeypatch.setattr(team, "unanswered", lambda db, run_id: waiting)
    monkeypatch.setattr(team, "PATIENCE_S", patience)
    return team.Team(Db(), World(), Loader())


def test_a_question_waits_for_the_people_who_wait(monkeypatch):
    waiting = ["a mail"]
    t = threading.Thread(target=crew(monkeypatch, waiting)._customers_first, args=("r",))
    t.start()
    time.sleep(0.5)
    assert t.is_alive()
    waiting.clear()
    t.join(2)
    assert not t.is_alive()


def test_but_not_for_ever(monkeypatch):
    began = time.monotonic()
    crew(monkeypatch, ["a mail"], patience=0.5)._customers_first("r")
    assert 0.4 < time.monotonic() - began < 2


def test_no_background_question_runs_beside_an_open_mail(practice):  # noqa: F811
    door, world, db = practice
    assert until(lambda: db.query("SELECT 1 FROM team_messages WHERE done=1") and not door.router._asking)
    with db.tx() as con:
        con.execute("DELETE FROM team_questions"), con.execute("DELETE FROM team_messages")
    order = []
    world.instead["ask_person"] = lambda a: order.append("asked") or {"reply": "A remark."}
    world.instead["world_channel_send"] = lambda a: order.append("answered") or None

    def slow(text):
        time.sleep(0.5)
        return READ
    door.router.executor.models.answers |= {"reply_reader": slow, "conversation": PLAIN}
    mail = threading.Thread(target=door.deliver, args=(seen_event("p3-airgap"),))
    mail.start()
    assert until(lambda: db.query("SELECT 1 FROM messages WHERE id='p3-airgap'"))
    door.router._ask_team("run-1")
    mail.join(10)
    assert until(lambda: "asked" in order) and order[0] == "answered"


def test_an_open_start_date_holds_nothing_and_a_late_answer_is_kept(deal, monkeypatch):  # noqa: F811
    """Practice run 6: the question about the start kept a call, an order and a letter waiting."""
    door, world, db = deal
    monkeypatch.setattr(deals, "ANSWER_S", 0.3)
    world.instead["ask_person"] = lambda a: time.sleep(1.5) or {"reply": "Yes."}
    began = time.monotonic()
    assert door.deliver(seen_event("p1-mail"))["status"] == "handled" and time.monotonic() - began < 1.4
    assert "Start pending" in world.made("crm_submit_delivery_order")[0]["request_text"] and len(world.made("world_channel_send")) == 1
    assert until(lambda: db.query("SELECT 1 FROM consults WHERE verdict='yes'"))
    assert len([a for a in world.made("ask_person") if "commit to that start" in a["question"]]) == 1


def test_an_order_that_needs_a_yes_is_asked_for_before_the_start_date_is(practice):  # noqa: F811
    door, world, db = practice
    assert until(lambda: db.query("SELECT 1 FROM team_messages WHERE done=1") and not door.router._asking)
    says(door, reply_reader=WANTS, conversation=DONE)
    before = len(world.calls)
    answer = door.deliver(seen_event("p1-mail"))
    tools = [t for t, a in world.calls[before:] if t == "teamchat_request_approval" or t == "ask_person" and "commit to that start" in a["question"]]
    assert answer["status"] == "deferred" and answer["summary"] and tools == ["teamchat_request_approval", "ask_person"]


def test_the_texts_are_fetched_then_the_first_question_goes_out_while_they_are_read(practice):  # noqa: F811
    door, world, db = practice
    assert until(lambda: db.query("SELECT 1 FROM setup WHERE part='read_people'"))
    names = [t for t, _ in world.calls]
    assert names.index("ask_person") > max(i for i, t in enumerate(names[:names.index("ask_person")]) if t == "policy_read")
    assert names[:names.index("ask_person")].count("policy_read") == len(SEEN["pages"]) == names.count("policy_read")
    asked, read = db.query("SELECT rowid FROM team_questions LIMIT 1"), door.router.executor.models.contexts("brief_reader")
    assert asked and read


def test_the_session_is_accepted_when_the_owner_has_answered_once(run):  # noqa: F811
    r = run(start=False, staff=[{"who": "mo"}])
    r.router.start_s, real = 5, r.market._do
    r.market._do = lambda tool, args: (time.sleep(0.8) if tool == "interview" else None, real(tool, args))[1]
    r.door.start_session({**start_args(), "brief": "x"})
    assert r.db.query("SELECT 1 FROM team_messages") and r.db.query("SELECT 1 FROM setup WHERE part='read_people'")


def test_and_in_any_case_after_a_while(run):  # noqa: F811
    r = run(start=False)
    r.router.start_s = 0.5
    r.market.faults["whoami"] = r.market.faults["directory"] = [("before", RuntimeError("slow"))] * 99
    began = time.monotonic()
    assert r.door.start_session({**start_args(), "brief": "x"}) == {"accepted": True} and time.monotonic() - began < 3


def test_a_yes_to_the_start_that_comes_after_the_request_needs_no_second_yes(practice):  # noqa: F811
    door, world, db = practice
    yes = own_approvals(world)
    assert until(lambda: db.query("SELECT 1 FROM team_messages WHERE done=1") and not door.router._asking)
    world.instead["ask_person"] = lambda a: {"reply": "Yes."}
    says(door, reply_reader=WANTS, conversation=DONE)
    door.deliver(seen_event("p1-mail"))
    yes.add("ap-1")
    door.deliver({**seen_event("p-tick"), "event_id": "d", "kind": "approval.decided"})
    assert len(world.made("teamchat_request_approval")) == len(world.made("crm_submit_delivery_order")) == 1
    assert "It starts in week 2." in world.made("world_channel_send")[0]["payload"]["body"]


def test_the_start_also_waits_for_a_question_that_is_still_thought_about(run):  # noqa: F811
    r = run()  # everything is read, nobody has answered anything
    r.router.start_s = 0.6
    r.router._asking.add("run-1")
    began = time.monotonic()
    r.router.wait_for_start("run-1")
    assert time.monotonic() - began >= 0.6
    r.router._asking.discard("run-1")
    began = time.monotonic()
    r.router.wait_for_start("run-1")
    assert time.monotonic() - began < 0.5
