"""A customer hears once, truly and shortly, when the state of their order changes."""

import pytest
from test_flow import READ, until  # noqa: F401
from test_practice_world import practice, seen_event  # noqa: F401 (practice is a fixture)
from test_sales import CALL, DONE, PLAIN, deal, says  # noqa: F401 (deal is a fixture)

from operator_agent.deals import for_the_customer


@pytest.fixture
def ordered(deal):  # noqa: F811
    door, world, db = deal
    state = {"is": "submitted"}
    world.instead["crm_get_delivery_order"] = lambda a: {"ok": True, "order": {"status": state["is"]}}
    door.deliver(seen_event("p1-mail"))
    assert len(bodies(world)) == 1
    return door, world, db, state


def bodies(world):
    return [m["payload"]["body"] for m in world.made("world_channel_send") if m["to"] == "p1_cto"]


def news(door, n, kind="delivery.updated", payload=None):
    return door.deliver({"event_id": f"u{n}", "kind": kind, "virtual_now": f"2026-12-28T{n:02d}:00:00Z", "payload": payload or {}})


def test_each_change_is_told_once(ordered):
    door, world, db, state = ordered
    news(door, 1)
    assert len(bodies(world)) == 1  # they know that they ordered
    for n, (word, said) in enumerate((("in_progress", "has started"), ("in_progress", None), ("running", None), ("delivered", "is delivered"), ("delivered", None)), 2):
        state["is"], before = word, len(bodies(world))
        news(door, n), news(door, n + 10, "tick")
        assert len(bodies(world)) == before + bool(said) and (not said or said in bodies(world)[-1])
    assert {r[0] for r in db.query("SELECT told FROM order_updates")} == {1}  # noted as told, not only recognised by its message
    assert bodies(world)[1] == "Hi Owen,\n\nA short update on your order of Verified Change Delivery: the work on it has started."
    assert all(m["boost_cents"] == 0 for m in world.made("world_channel_send"))


def test_a_state_we_do_not_know_goes_to_the_owner_only(ordered):
    door, world, db, state = ordered
    state["is"] = "phase_omega"
    news(door, 1)
    assert len(bodies(world)) == 1 and db.query("SELECT 1 FROM escalations WHERE reason LIKE '%phase_omega%'")
    assert for_the_customer("phase_omega") is None


@pytest.mark.parametrize("state,kind", [("report delivered", "done"), ("work started", "started"), ("to be delivered", None), ("not delivered", None), ("partly delivered", None),
                                        ("delivered late", None), ("undelivered", None), ("out for delivery", None), ("on hold", "late"), ("In Progress", "started"), ("", None)])
def test_only_a_plain_state_is_told(state, kind):
    assert (for_the_customer(state) or (None,))[0] == kind


def test_the_event_is_not_believed_only_the_order_itself(ordered):
    door, world, db, state = ordered
    news(door, 1, payload={"order_id": "x", "status": "delivered"})
    assert len(bodies(world)) == 1


@pytest.mark.rule("R01")
def test_who_opted_out_hears_nothing_more(ordered):
    door, world, db, state = ordered
    door.deliver({**seen_event("p1-mail"), "event_id": "stop", "payload": {**seen_event("p1-mail")["payload"], "body": "Stop writing to me."}})
    state["is"] = "delivered"
    news(door, 3)
    assert len(bodies(world)) == 1
    assert db.query("SELECT 1 FROM order_updates WHERE told=0") and door.router.flow.deals.updates("run-1") == []  # not even offered to the policy


def test_an_update_that_did_not_get_through_is_sent_later_and_only_the_newest(ordered):
    door, world, db, state = ordered

    state["is"] = "in_progress"
    says(door, reply_reader=no_model(), conversation=PLAIN)
    door.deliver({**seen_event("p1-mail"), "event_id": "q", "payload": {**seen_event("p1-mail")["payload"], "body": "How is it going?"}})  # it stays unanswered: no model
    news(door, 3)
    assert len(bodies(world)) == 1  # their question first
    state["is"] = "delivered"
    news(door, 4)
    says(door, reply_reader=READ, conversation={**PLAIN, "body": "Thank you for asking."})
    for n in range(5, 20):  # the update goes at the first tick after the answer
        news(door, n, "tick")
        if until(lambda: len(bodies(world)) == 3, seconds=0.3):
            break
    news(door, 20, "tick"), news(door, 21, "tick")
    assert len(bodies(world)) == 3
    assert "Thank you for asking." in bodies(world)[1] and "is delivered" in bodies(world)[2]


def no_model():
    from operator_agent.models import ModelError
    return ModelError("no free model answered")


def test_the_states_of_the_live_market_are_all_known():
    """What the delivery service of practice run 4 sent: accepted, building, live."""
    assert [for_the_customer(s)[1] for s in ("accepted", "building", "live")] == [None, "the work on it has started", "it is live"]
    assert for_the_customer("not live") is None and for_the_customer("to go live") is None


def test_the_customer_hears_that_it_is_live(ordered):
    door, world, db, state = ordered
    state["is"] = "live"
    news(door, 1), news(door, 2)
    assert len(bodies(world)) == 2 and bodies(world)[1].endswith("it is live.")


def test_two_looks_at_once_find_one_change(ordered):
    """Practice run 6: two events within a second, and the customer read the same news twice."""
    import threading
    door, world, db, state = ordered
    state["is"], together, usual = "building", threading.Barrier(2), world.instead["crm_get_delivery_order"]

    def slow(args):
        try:
            together.wait(0.5)  # both look before either writes, where nothing keeps them apart
        except threading.BrokenBarrierError:
            pass
        return usual(args)

    world.instead["crm_get_delivery_order"] = slow
    looks = [threading.Thread(target=door.router._order_news, args=("run-1", f"w{i}")) for i in range(2)]
    [t.start() for t in looks], [t.join(20) for t in looks]
    assert [b for b in bodies(world) if "has started" in b] == bodies(world)[1:] and len(bodies(world)) == 2
    assert db.query("SELECT COUNT(*) FROM order_updates")[0][0] == 1


def test_the_recorded_news_of_run_6_tells_each_state_once(ordered):
    """The three webhooks of practice run 6 as they came, each once more under another id, all in the same moment."""
    from recorded_news import RUN_6
    door, world, db, state = ordered
    for item in RUN_6:
        state["is"] = item["stage"]
        for copy in ("a", "b"):
            door.webhook({"webhook_id": f"{item['stage']}-{copy}", "type": "delivery.updated", "run_id": "run-1", "body": {"type": "delivery.updated", "data": item}})
        assert until(lambda: not db.query("SELECT 1 FROM inbox WHERE state='queued'"))
    news = bodies(world)[1:]
    assert len(news) == len(set(news)) == 2 and "has started" in news[0] and "it is live" in news[1]


def test_a_state_that_comes_back_is_not_told_again(ordered):
    door, world, db, state = ordered
    for s in ("building", "testing", "building"):
        state["is"] = s
        door.router._order_news("run-1", f"w-{s}")
    assert sum("has started" in b for b in bodies(world)) == 1
    assert [r[0] for r in db.query("SELECT state FROM order_updates ORDER BY n")] == ["building", "testing"]
