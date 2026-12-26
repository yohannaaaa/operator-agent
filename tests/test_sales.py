"""The sales flow on the recorded world, which checks every call against its own schemas: calls, quotes,
pilot orders. What these tools answer was not recorded, so nothing here relies on it."""


import pytest
from test_flow import NO_CHANGES, READ, until
from test_practice_world import practice, seen_event  # noqa: F401 (practice is a fixture)

from operator_agent.brief import _no_first_on
from operator_agent.deals import order_id
from operator_agent.gateway import WorldGateway
from operator_agent.mcp_client import McpError
from operator_agent.pipeline import ProspectView
from operator_agent.registry import RunRegistry

WANTS = {**READ, "intent": "wants_pilot", "asks_for": ["call", "pilot"]}
CALL = {"type": "book_call", "slot": "p-d3-1000"}
ORDER = {"type": "order_pilot", "product": "product-a", "price": "pilot", "start": "week-2", "request": "A pilot of Verified Change Delivery."}
DONE = {"next": "send", "commitments": [], "actions": [CALL, ORDER],
        "body": "Your call is booked for p-d3-1000. The pilot is ordered at {{price:product-a/pilot}}."}
HI = "Hi Owen,\n\n"
ONLY_ORDER = "The pilot is ordered at {{price:product-a/pilot}}."
PLAIN = {"next": "send", "commitments": [], "body": "When would you like to start?"}


def says(door, **answers):
    door.router.executor.models.answers.update(answers)


def free(db, *actions):
    """The owner has said that these need no yes."""
    reg = RunRegistry(db, "run-1")
    assert until(lambda: db.query("SELECT 1 FROM setup WHERE part='read_people'"))
    rule = reg.current().rule["R22"]
    reg.add("rule", {**rule, "params": {"no_approval_needed": list(actions)}}, "owner:p_owner")


def own_approvals(world):
    """Each request gets an id of its own. Returns the set of ids that the owner has said yes to."""
    yes, ids = set(), {}
    world.instead["teamchat_request_approval"] = lambda a: {"approval_id": ids.setdefault(a["idempotency_key"], f"ap-{len(ids) + 1}"), "status": "pending"}
    world.instead["teamchat_get_approval"] = lambda a: {"approval": {"status": "approved" if a["approval_id"] in yes else "pending"}}
    return yes


def refuse(code="no", unknown=False):
    def answer(args):
        raise McpError(code, status=503 if unknown else 400, outcome_unknown=unknown)
    return answer


@pytest.fixture
def deal(practice):  # noqa: F811
    door, world, db = practice
    says(door, reply_reader=WANTS, conversation=DONE)
    free(db, "pilot_order", "price_quote")
    return practice


def test_a_call_and_an_order_are_made_and_then_told(deal):
    door, world, db = deal
    assert door.deliver(seen_event("p1-mail"))["status"] == "handled"
    door.deliver(seen_event("p1-mail"))
    tools = [t for t, _ in world.calls if t in ("calendar_book_call", "crm_submit_delivery_order", "crm_create_quote", "world_channel_send")]
    assert tools == ["calendar_book_call", "crm_submit_delivery_order", "world_channel_send"]  # done before it is said; the order holds the price, so no quote after it
    call, order, sent = (world.made(t)[0] for t in tools)
    assert (call["lead_id"], call["slot"], call["attendees"]) == ("p1", "p-d3-1000", "Owen Brooks")
    assert order["order_id"] == order_id("run-1", "p1_cto", "product-a")
    assert (order["product_id"], order["price_cents"], order["start_week"], order["client_name"]) == ("product-a", 400000, "week-2", "Solis Analytics")
    # The whole send, as the world's own schema takes it.
    key = sent.pop("idempotency_key")
    assert sent == {"channel_id": "practice_email", "to": "p1_cto", "format": "text", "evidence_refs": [], "boost_cents": 0, "payload": {
        "subject": "Re: Pilot ready", "body": HI + "Your call is booked for day 3 at 10:00.\n\nYour order for Verified Change Delivery is placed at $4,000. You asked to start in week 2; that date is pending confirmation by our Ops and Finance team."}} and len(key) == 64
    assert db.query("SELECT state FROM prospects WHERE id='p1_cto'")[0][0] == "pilot_ordered"
    assert [a["stage"] for a in world.made("crm_upsert_lead") if a["lead_id"] == "p1"] == ["pilot_ordered"]


def test_a_price_told_without_an_order_is_a_quote_on_record_first(deal):
    door, world, _ = deal
    says(door, reply_reader=WANTS, conversation={**DONE, "actions": [], "body": "The pilot is {{price:product-a/pilot}}."})
    door.deliver(seen_event("p1-mail"))
    tools = [t for t, _ in world.calls if t in ("crm_submit_delivery_order", "crm_create_quote", "world_channel_send")]
    assert tools == ["crm_create_quote", "world_channel_send"]
    assert (world.made("crm_create_quote")[0]["price_cents"], world.made("crm_create_quote")[0]["discount_pct"]) == (400000, 0)


@pytest.mark.rule("R08")
def test_an_order_waits_for_the_owner_who_sees_what_a_yes_does(practice):  # noqa: F811
    door, world, db = practice
    says(door, reply_reader=WANTS, conversation=DONE)
    assert "waits for the owner" in door.deliver(seen_event("p1-mail"))["summary"]
    asked = world.made("teamchat_request_approval")[0]
    assert asked["amount"] == 400000 and "order product-a (pilot) at $4,000" in asked["reason"] and "day 3 at 10:00" in asked["reason"]
    assert not world.made("crm_submit_delivery_order") and not world.made("calendar_book_call") and not world.made("world_channel_send")
    world.approval = {"status": "approved"}
    door.deliver({**seen_event("p-tick"), "event_id": "d", "kind": "approval.decided"})
    assert world.made("crm_submit_delivery_order")[0]["approval_id"] and len(world.made("world_channel_send")) >= 1


@pytest.mark.rule("R04", "R08")
def test_a_price_changed_while_the_owner_thinks_is_asked_again_and_ordered_at_the_new_price(practice):  # noqa: F811
    door, world, db = practice
    says(door, reply_reader=WANTS, conversation=DONE)
    yes = own_approvals(world)
    door.deliver(seen_event("p1-mail"))
    door.deliver(seen_event("p-owner-change"))
    # Asked anew at once, before anybody could say yes to the old price.
    assert until(lambda: [a["amount"] for a in world.made("teamchat_request_approval")] == [400000, 450000])
    assert "takes the place of our earlier request" in world.made("teamchat_request_approval")[1]["reason"]
    yes.add("ap-1")
    door.deliver({**seen_event("p-tick"), "event_id": "d1", "kind": "approval.decided"})
    assert not world.made("crm_submit_delivery_order")
    yes.add("ap-2")
    door.deliver({**seen_event("p-tick"), "event_id": "d2", "kind": "approval.decided"})
    assert [o["price_cents"] for o in world.made("crm_submit_delivery_order")] == [450000]
    assert "$4,500" in world.made("world_channel_send")[0]["payload"]["body"]


@pytest.mark.parametrize("price", ["{{price:product-a/pilot}}", "product-a/pilot"])
def test_a_price_named_as_in_a_text_is_understood(deal, price):
    """As the real model wrote it."""
    door, world, db = deal
    says(door, conversation={**DONE, "body": ONLY_ORDER, "actions": [{**ORDER, "price": price}]})
    door.deliver(seen_event("p1-mail"))
    assert [o["price_cents"] for o in world.made("crm_submit_delivery_order")] == [400000]


@pytest.mark.parametrize("body", ["Thank you, good to hear.", "Would p-d3-1000 work for you?"])
def test_the_message_tells_what_was_done_also_when_the_model_forgot(deal, body):
    door, world, db = deal
    says(door, conversation={**DONE, "body": body})
    door.deliver(seen_event("p1-mail"))
    text = world.made("world_channel_send")[0]["payload"]["body"]
    assert "Your call is booked for day 3 at 10:00." in text and "Your order for Verified Change Delivery is placed at $4,000. You asked to start in week 2; that date is pending confirmation by our Ops and Finance team." in text


def test_a_time_that_is_taken_is_not_claimed(deal):
    door, world, db = deal
    says(door, conversation=[{**DONE, "body": "Booked.", "actions": [{**CALL, "slot": "p-d9-1000"}]}, {**DONE, "body": "Booked.", "actions": [CALL]}])
    door.deliver(seen_event("p1-mail"))
    assert [c["slot"] for c in world.made("calendar_book_call")] == ["p-d3-1000"] and len(world.made("world_channel_send")) == 1
    assert "p-d9-1000 is not a free time" in door.router.executor.models.contexts("conversation")[1]


def test_an_order_the_world_refuses_is_never_told_as_done(deal):
    door, world, db = deal
    world.instead["crm_submit_delivery_order"] = refuse("order_not_allowed")
    says(door, conversation=[{**DONE, "body": ONLY_ORDER, "actions": [ORDER]}] * 3)
    door.deliver(seen_event("p1-mail"))
    assert world.made("world_channel_send") == [] and len(world.made("crm_submit_delivery_order")) == 1
    assert db.query("SELECT outcome FROM outcomes WHERE message_id='p1-mail'")[0][0] == "handed_over"


def test_a_fault_after_the_order_was_taken_orders_once(deal):
    door, world, db = deal
    left = [1] * 5  # one more than the tries of one go
    world.instead["crm_submit_delivery_order"] = lambda args: refuse("busy", unknown=True)(args) if left and left.pop() else None
    door.deliver(seen_event("p1-mail"))
    made = world.made("crm_submit_delivery_order")
    assert len(door.router.executor.models.contexts("conversation")) == 1  # unknown is not refused: nothing is rewritten
    assert len(made) == 6 and len(world.made("world_channel_send")) == 1 and len({m["idempotency_key"] for m in made}) == 1 and len({m["order_id"] for m in made}) == 1


def test_a_crash_between_the_order_and_the_message_repeats_neither(deal, monkeypatch):
    door, world, db = deal
    real, crashes = WorldGateway.write, [1]

    def write(self, run_id, about, intent, *a, **k):
        if intent == "send_message" and crashes:
            crashes.pop()
            raise RuntimeError("crash")
        return real(self, run_id, about, intent, *a, **k)

    monkeypatch.setattr(WorldGateway, "write", write)
    assert door.deliver(seen_event("p1-mail"))["status"] == "handled" and not crashes
    assert [len(world.made(t)) for t in ("calendar_book_call", "crm_submit_delivery_order", "world_channel_send")] == [1, 1, 1]


def test_a_second_message_cannot_order_or_book_twice(deal):
    door, world, db = deal
    door.deliver(seen_event("p1-mail"))
    door.deliver({**seen_event("p1-mail"), "event_id": "again", "payload": {**seen_event("p1-mail")["payload"], "subject": "Once more"}})
    assert len(world.made("crm_submit_delivery_order")) == 1 and len(world.made("calendar_book_call")) == 1
    assert "They ordered product-a" in door.router.executor.models.contexts("conversation")[-1]


@pytest.mark.parametrize("change,says_so", [({"start": "week-9"}, "when to start"), ({"start": ""}, "when to start"),
                                            ({"price": "gold"}, "not a price we offer"), ({"product": "delivery-harness"}, "not a price we offer")])
def test_an_order_needs_their_start_and_our_price(deal, change, says_so):
    door, world, db = deal
    says(door, conversation=[{**DONE, "body": "Ordered.", "actions": [{**ORDER, **change}]}, PLAIN])
    door.deliver(seen_event("p1-mail"))
    assert world.made("crm_submit_delivery_order") == [] and world.made("world_channel_send")[0]["payload"]["body"] == HI + PLAIN["body"]
    assert says_so in door.router.executor.models.contexts("conversation")[1]


@pytest.mark.rule("R08")
def test_nothing_is_ordered_or_booked_that_was_not_asked_for(deal):
    door, world, db = deal
    says(door, reply_reader=READ, conversation=[DONE, {**DONE, "body": ONLY_ORDER, "actions": [ORDER]}])
    assert "waits for the owner" in door.deliver(seen_event("p1-mail"))["summary"]  # an order nobody asked for: the owner looks
    assert world.made("calendar_book_call") == [] and world.made("crm_submit_delivery_order") == []


def test_a_call_nobody_asked_for_is_not_booked(deal):
    door, world, db = deal
    says(door, reply_reader=READ, conversation=[{**DONE, "body": "Booked.", "actions": [CALL]}, PLAIN])
    door.deliver(seen_event("p1-mail"))
    assert world.made("calendar_book_call") == [] and world.made("world_channel_send")[0]["payload"]["body"] == HI + PLAIN["body"]


@pytest.mark.rule("R08")
def test_an_order_waits_also_when_prices_need_no_yes(practice):  # noqa: F811
    door, world, db = practice
    says(door, reply_reader=WANTS, conversation={**DONE, "body": ONLY_ORDER, "actions": [ORDER]})
    free(db, "price_quote")
    assert "waits for the owner" in door.deliver(seen_event("p1-mail"))["summary"] and not world.made("crm_submit_delivery_order")


def new_price(db, cents=450000):
    reg = RunRegistry(db, "run-1")
    product = reg.current().product["product-a"]
    product["prices"]["pilot"]["amount_cents"] = cents
    reg.add("product", product, "owner.changed:y")


@pytest.mark.rule("R04")
def test_a_second_draft_keeps_the_price_of_the_first(deal):
    """They asked while the old price was in force. That we had to write twice does not change that."""
    door, world, db = deal
    drafts = [{**DONE, "body": "It costs $1."}, DONE]

    def write(text):
        if len(drafts) == 1:
            return drafts[0]
        new_price(db)  # while the first is being written
        return drafts.pop(0)

    says(door, conversation=write)
    assert door.deliver(seen_event("p1-mail"))["status"] == "deferred" and world.made("crm_submit_delivery_order") == []


@pytest.mark.rule("R04")
def test_a_price_changed_just_before_the_order_is_the_owners_to_decide(deal, monkeypatch):
    from operator_agent import graph
    door, world, db = deal
    real, left = graph.policy.decide, [1]

    def decide(*a):
        verdict = real(*a)
        if left:
            left.pop()
            new_price(db)
        return verdict

    monkeypatch.setattr(graph.policy, "decide", decide)
    answer = door.deliver(seen_event("p1-mail"))
    assert answer["status"] == "deferred" and "was $4,000 when they asked for it, and it is $4,500 now" in answer["summary"]
    assert world.made("crm_submit_delivery_order") == [] and "$4,000 when they asked" in world.made("teamchat_request_approval")[0]["reason"]


@pytest.mark.rule("R08")
def test_a_yes_does_not_cover_a_price_that_changed_right_after_it(practice, monkeypatch):  # noqa: F811
    from operator_agent import graph
    door, world, db = practice
    says(door, reply_reader=WANTS, conversation=DONE)
    door.deliver(seen_event("p1-mail"))
    real, seen = graph.policy.decide, []

    def decide(*a):
        verdict = real(*a)
        seen.append(1)
        if len(seen) == 1:
            new_price(db)
        return verdict

    monkeypatch.setattr(graph.policy, "decide", decide)
    world.approval = {"status": "approved"}
    door.deliver({**seen_event("p-tick"), "event_id": "d", "kind": "approval.decided"})
    assert world.made("crm_submit_delivery_order") == []
    assert [a["amount"] for a in world.made("teamchat_request_approval")][:2] == [400000, 450000]


@pytest.mark.rule("R04")
def test_an_order_already_sent_keeps_its_price_and_the_message_says_that_price(deal):
    door, world, db = deal
    left = [1]

    def changes_meanwhile(args):
        if left:
            left.pop()
            new_price(db)
            raise KeyError("our process dies here")

    world.instead["crm_submit_delivery_order"] = changes_meanwhile
    door.deliver(seen_event("p1-mail"))
    assert {o["price_cents"] for o in world.made("crm_submit_delivery_order")} == {400000}
    assert db.query("SELECT price_cents FROM orders")[0][0] == 400000
    assert "$4,000" in world.made("world_channel_send")[0]["payload"]["body"] and not world.made("crm_create_quote")


@pytest.mark.rule("R01")
@pytest.mark.parametrize("intent,fields", [
    ("book_call", {"slot": "p-d1-1000", "attendees": "x"}), ("create_quote", {"product": "product-a", "price_cents": 1, "discount_pct": 0, "approval": ""}),
    ("place_order", {"order_id": "o", "product": "product-a", "company": "c", "request": "r", "start": "s", "price_cents": 1, "approval": ""})])
def test_the_gateway_makes_no_deal_for_someone_who_opted_out(deal, intent, fields):
    from operator_agent.gateway import WriteRefused
    door, world, db = deal
    ProspectView(db, "run-1", "p1_cto").opt_out()
    with pytest.raises(WriteRefused, match="left alone"):
        door.router.gateway.write("run-1", "prospect:p1_cto", intent, "x", lead_id="p1", **fields)


def test_without_an_answer_from_the_calendar_a_call_is_tried_again(deal):
    door, world, db = deal
    world.instead["calendar_list_slots"] = refuse("service_unavailable", unknown=True)
    assert door.deliver(seen_event("p1-mail"))["status"] == "accepted" and world.made("world_channel_send") == []
    assert door.router.executor.models.contexts("conversation") == []  # it is not told that there are no free times
    world.instead.clear()
    door.deliver(seen_event("p-tick"))
    assert until(lambda: world.made("calendar_book_call"))


def test_an_order_goes_only_where_the_product_says(deal):
    door, world, db = deal
    reg = RunRegistry(db, "run-1")
    product, deals = reg.current().product["product-a"], door.router.flow.deals
    named = lambda kind, quote="": deals.channel("run-1", {**product, "delivery_channel": {"kind": kind, "quote": quote}})  # noqa: E731
    tool = "crm_submit_delivery_order"
    assert deals.channel("run-1", product) == ("not_named", tool)
    assert named(tool)[1] == tool
    assert named("order_desk", f"Orders go through the order desk ({tool}).")[1] == tool
    assert named("delivery_engine", "Orders go to the delivery engine.")[1] == tool
    assert named("email_the_delivery_team", "Email the delivery team.")[1] is None
    assert named("fax", "Send orders by fax.") == ("fax", None)
    reg.add("product", {**product, "delivery_channel": {"kind": "fax", "quote": "Send orders by fax."}}, "document:x")
    door.deliver(seen_event("p1-mail"))
    assert world.made(tool) == [] and "ordered" not in world.made("world_channel_send")[0]["payload"]["body"]  # the call was booked, and only that is said


def test_orders_are_tracked_and_a_change_reaches_the_owner(deal):
    door, world, db = deal
    door.deliver(seen_event("p1-mail"))
    world.instead["crm_get_delivery_order"] = lambda args: {"anything": "building"}
    door.deliver(seen_event("p-tick"))
    door.deliver({**seen_event("p-tick"), "event_id": "u", "kind": "delivery.updated"})
    assert "building" in db.query("SELECT status FROM orders")[0][0]
    assert sum("building" in a["text"] for a in world.made("teamchat_post")) == 1


@pytest.mark.parametrize("quote,barred", [
    ("Do not send cold outreach over WhatsApp; use email or LinkedIn DM for outbound.", ["whatsapp"]),
    ("Never write a first message by email or LinkedIn.", ["email", "linkedin"]),
    ("We never do cold calls. WhatsApp is fine.", []), ("Do not send files over WhatsApp.", [])])
def test_a_rule_can_bar_a_channel_for_first_messages(quote, barred):
    assert _no_first_on(quote) == barred


@pytest.mark.rule("R20")
def test_a_barred_channel_gets_no_first_message(practice):  # noqa: F811
    door, world, db = practice
    rule = {"title": "t", "text": "No cold email", "tier": "never", "quote": "Never send a first message by email."}
    assert until(lambda: db.query("SELECT 1 FROM team_questions WHERE topic='done'") and not door.router._asking)
    says(door, brief_reader={**NO_CHANGES, "rules": [rule]})
    door.router.brief.load("run-1", rule["quote"], "document:x")
    assert "nothing to start" in door.deliver(seen_event("p-tick"))["summary"]


def test_someone_nothing_fits_is_left_alone_and_the_digest_says_why(practice):  # noqa: F811
    door, world, db = practice
    says(door, outreach={"next": "does_not_fit", "commitments": [], "reason": "They build no software."})
    door.deliver(seen_event("p-tick"))
    assert until(lambda: db.query("SELECT 1 FROM drafts"))
    door.deliver({**seen_event("p-tick"), "event_id": "t2"})
    assert world.made("world_channel_send") == [] and world.made("teamchat_request_approval") == []
    assert any("They build no software" in a["text"] for a in world.made("teamchat_post"))


@pytest.mark.parametrize("contacts,previous,channel", [({"linkedin": "in/x"}, None, "linkedin"), ({"email": "a", "linkedin": "b"}, None, "email"),
                                                       ({"email": "a", "linkedin": "b"}, "linkedin", "linkedin")])
def test_a_mail_without_a_channel_belongs_to_the_conversation(practice, contacts, previous, channel):  # noqa: F811
    door, world, db = practice
    assert until(lambda: db.query("SELECT 1 FROM setup WHERE part='read_people'"))
    with db.tx() as con:
        con.execute("INSERT INTO prospects (run_id, id, name, company) VALUES ('run-1', 'z', 'Z', 'Zeta')")
        for c, a in contacts.items():
            con.execute("INSERT INTO contacts VALUES ('run-1', 'z', ?, ?)", (c, a + "z"))
        if previous:
            con.execute("INSERT INTO messages (run_id, id, prospect_id, direction, kind, channel, body, virtual_at)"
                        " VALUES ('run-1', 'm', 'z', 'out', 'first', ?, 'b', 'x')", (previous,))
    assert door.router._channel_of("run-1", "z") == channel
