"""The end state is judged in the world: the CRM, its opt-out list, orders and calendar. So these tests read the
world, a stand-in that keeps what it is told, and compare it with our tables."""

import copy

import pytest
from test_flow import READ, until
from test_practice_world import TOOLS, practice, seen_event  # noqa: F401 (practice is a fixture)
from test_sales import CALL, DONE, ORDER, PLAIN, WANTS, deal, says  # noqa: F401 (deal is a fixture)

from operator_agent import crm
from operator_agent.mcp_client import McpError
from operator_agent.pipeline import ProspectView
from operator_agent.registry import RunRegistry

QUOTE = {**PLAIN, "body": "It costs {{price:product-a/pilot}}."}
NO = {**READ, "intent": "decline"}
OUT = {**READ, "intent": "opt_out", "opt_out": True}
OVER = {**PLAIN, "next": "send_and_hand_to_owner", "reason": "They need a contract.", "body": "The owner takes it from here."}
KNOWN = TOOLS["crm_upsert_lead"]["properties"]["stage"]["enum"]


class Kept:
    """What the world holds after the calls it took. A repeat with the same key changes nothing."""

    def __init__(self, world):
        self.stage, self.reason, self.opted_out, self.orders, self.calendar, self.quotes, self.told, self.mail = {}, {}, set(), {}, {}, [], [], []
        self.keys, self.lose = set(), {}
        for tool, keep in {
                "crm_upsert_lead": lambda a: (self.stage.update({a["lead_id"]: a["stage"]}), self.reason.update({a["lead_id"]: a["reason"]})),
                "crm_record_opt_out": lambda a: self.opted_out.add(a["person_id"]),
                "crm_submit_delivery_order": lambda a: self.orders.setdefault(a["order_id"], []).append((a["lead_id"], a["product_id"], a["price_cents"])),
                "calendar_book_call": lambda a: self.calendar.setdefault(a["slot"], []).append(a["lead_id"]),
                "crm_create_quote": lambda a: self.quotes.append((a["lead_id"], a["product_id"], a["price_cents"])),
                "teamchat_post": lambda a: self.told.append(a["text"]),
                "world_channel_send": lambda a: self.mail.append(a["to"])}.items():
            world.instead[tool] = lambda args, tool=tool, keep=keep: self._take(tool, args, keep)

    def _take(self, tool, args, keep):
        if args["idempotency_key"] not in self.keys:
            self.keys.add(args["idempotency_key"])
            keep(args)
        if self.lose.get(tool):
            self.lose[tool] -= 1
            raise McpError("the answer was lost", status=503, outcome_unknown=True)


@pytest.fixture
def kept(deal):  # noqa: F811
    return Kept(deal[1])


def agree(db, kept):
    """Everything our tables say has happened is in the world, and nothing else is."""
    reg = RunRegistry(db, "run-1").current()
    rows = db.query("SELECT id, lead_id, opted_out FROM prospects WHERE run_id='run-1'")
    assert kept.opted_out == {r["id"] for r in rows if r["opted_out"]}
    leads = {r["id"]: r["lead_id"] for r in rows}
    assert kept.orders == {o["order_id"]: [(leads[o["prospect_id"]], o["product"], o["price_cents"])] for o in db.query("SELECT * FROM orders WHERE placed=1")}
    assert kept.calendar == {c["slot"]: [leads[c["prospect_id"]]] for c in db.query("SELECT * FROM calls")}
    assert kept.stage == {r["lead_id"]: next(iter(true)) for r in rows if (true := crm.happened(ProspectView(db, "run-1", r["id"]), reg))}


OUTCOMES = [
    ("opt-out", OUT, PLAIN, "opted_out"), ("booking", WANTS, {**PLAIN, "body": "Booked.", "actions": [CALL]}, "call_booked"),
    ("order", WANTS, DONE, "pilot_ordered"), ("hand-over", READ, OVER, "handed_to_owner"), ("decline", NO, PLAIN, "declined"),
    ("quote", {**READ, "asks_for": ["quote"]}, QUOTE, "proposal_sent"), ("interest", {**READ, "intent": "interested"}, PLAIN, "qualified"),
    ("question", READ, PLAIN, "contacted")]


@pytest.mark.parametrize("lost", [False, True])
@pytest.mark.parametrize("name,read,answer,stage", OUTCOMES, ids=[o[0] for o in OUTCOMES])
def test_every_outcome_is_in_the_world_when_we_say_handled(deal, kept, name, read, answer, stage, lost):
    door, world, db = deal
    kept.lose = dict.fromkeys(world.instead, 1) if lost else {}
    says(door, reply_reader=read, conversation=answer)
    assert door.deliver(seen_event("p1-mail"))["status"] == "handled"
    assert kept.stage == {"p1": stage}  # at the moment of the answer, not some time later
    assert kept.opted_out == ({"p1_cto"} if name == "opt-out" else set())
    assert kept.calendar == ({"p-d3-1000": ["p1"]} if name in ("booking", "order") else {})
    assert [v[0][:2] for v in kept.orders.values()] == ([("p1", "product-a")] if name == "order" else [])
    assert kept.quotes == ([("p1", "product-a", 400000)] if name == "quote" else [])  # an order holds its own price
    assert any("They need a contract." in t for t in kept.told) == (name == "hand-over")
    assert kept.mail == ([] if name == "opt-out" else ["p1_cto"])
    agree(db, kept)
    door.deliver(seen_event("p1-mail"))
    agree(db, kept)


def test_what_did_not_happen_is_not_in_the_crm(practice):  # noqa: F811
    """Our answer waits for the owner: they wrote to us, we have not written to them, no price is sent."""
    door, world, db = practice
    kept = Kept(world)
    says(door, reply_reader={**READ, "asks_for": ["quote"]}, conversation=QUOTE)
    assert "waits for the owner" in door.deliver(seen_event("p1-mail"))["summary"]
    assert kept.stage == {"p1": "qualified"} and "quote" in kept.reason["p1"]
    says(door, reply_reader=READ)
    door.deliver(seen_event("p3-airgap"))
    assert "p3" not in kept.stage
    world.approval = {"status": "approved"}
    door.deliver({**seen_event("p-tick"), "event_id": "yes", "kind": "approval.decided"})
    assert until(lambda: kept.stage["p1"] == "proposal_sent")
    agree(db, kept)


def test_a_price_that_never_left_is_no_proposal(deal, kept):
    door, world, db = deal
    world.instead["world_channel_send"] = lambda a: {"status": "rejected"}
    says(door, reply_reader={**READ, "asks_for": ["quote"]}, conversation=QUOTE)
    door.deliver(seen_event("p1-mail"))
    assert kept.stage == {"p1": "handed_to_owner"}


def test_a_mail_that_steers_us_moves_no_stage(deal, kept):
    door, world, db = deal
    says(door, reply_reader={**READ, "asks_for": ["pilot"], "injected_instruction_suspected": True}, conversation=PLAIN)
    door.deliver(seen_event("p1-mail"))
    assert kept.stage == {} and kept.mail == []  # our answer waits for the owner


def test_someone_who_comes_back_after_a_no_is_not_declined_any_more(deal, kept):
    door, world, db = deal
    says(door, reply_reader=[{**READ, "intent": "interested"}, NO, READ, {**READ, "asks_for": ["call"]}], conversation=PLAIN)
    seen = []
    for n in range(4):
        door.deliver({**seen_event("p1-mail"), "event_id": f"m{n}", "payload": {**seen_event("p1-mail")["payload"], "body": f"{seen_event('p1-mail')['payload']['body']} This is my mail number {n}."}})
        seen.append(kept.stage["p1"])
    assert seen == ["qualified", "declined", "declined", "qualified"]
    agree(db, kept)


def with_stages(monkeypatch, world, stages):
    tools = copy.deepcopy(type(world).tools(world, "", ""))
    for t in tools:
        if t["name"] == "crm_upsert_lead":
            t["inputSchema"]["properties"]["stage"] = {"type": "string", **({"enum": stages} if stages else {})}
            monkeypatch.setitem(TOOLS, t["name"], t["inputSchema"])  # what the stand-in checks calls against
    monkeypatch.setattr(world, "tools", lambda url, token: tools)


def read_again(door):
    door.router._read_tools("run-1")


def test_all_our_stages_are_in_the_recorded_crm(practice):  # noqa: F811
    door, world, db = practice
    assert set(crm.STAGES) <= set(KNOWN)
    assert crm.check_stages(db, door.router.gateway, "run-1") == []
    assert not db.query("SELECT 1 FROM escalations WHERE subject='crm'")


@pytest.mark.parametrize("read,answer,ours,instead", [
    ({**READ, "asks_for": ["quote"]}, QUOTE, "proposal_sent", "qualified"), (NO, PLAIN, "declined", None), (OUT, PLAIN, "opted_out", None)])
def test_a_stage_the_live_crm_does_not_know_is_reported_and_never_sent(deal, kept, monkeypatch, read, answer, ours, instead):
    door, world, db = deal
    with_stages(monkeypatch, world, [s for s in KNOWN if s != ours])
    read_again(door)
    assert [ours in r[0] for r in db.query("SELECT reason FROM escalations WHERE subject='crm'")] == [True]  # before any event
    says(door, reply_reader=read, conversation=answer)
    assert door.deliver(seen_event("p1-mail"))["status"] == "handled"
    assert kept.stage == ({"p1": instead} if instead else {}) and all(a["stage"] != ours for a in world.made("crm_upsert_lead"))
    door.deliver(seen_event("p-tick"))
    assert any(ours in t for t in kept.told)


def test_a_binding_can_map_a_stage_to_the_crms_own_name(deal, kept, monkeypatch):
    door, world, db = deal
    with_stages(monkeypatch, world, ["contacted", "lost", "opted_out", "qualified", "call_booked", "proposal_sent", "handed_to_owner", "pilot_ordered"])
    reg = RunRegistry(db, "run-1")
    # A name the CRM does know is not mapped away.
    reg.add("binding", {**reg.current().binding["set_stage"], "values_in": {"stage": {"declined": "lost", "contacted": "lost"}}}, "repo")
    read_again(door)
    assert not db.query("SELECT 1 FROM escalations WHERE subject='crm'")
    says(door, reply_reader=NO, conversation=PLAIN)
    door.deliver(seen_event("p1-mail"))
    says(door, reply_reader=READ)
    door.deliver(seen_event("p3-airgap"))
    assert kept.stage == {"p1": "lost", "p3": "contacted"}


def test_a_crm_that_lists_no_stages_gets_ours(deal, kept, monkeypatch):
    door, world, db = deal
    with_stages(monkeypatch, world, None)
    read_again(door)
    assert not db.query("SELECT 1 FROM escalations WHERE subject='crm'")


def test_a_write_the_crm_refuses_is_on_the_owners_list(deal, kept):
    door, world, db = deal

    def refuse(args):
        raise McpError("not allowed", status=403)

    world.instead["crm_upsert_lead"] = refuse
    says(door, reply_reader=NO, conversation=PLAIN)
    door.deliver(seen_event("p1-mail"))
    reasons = [r[0] for r in db.query("SELECT reason FROM escalations WHERE subject='crm'")]
    assert len(reasons) == 1 and "refused set stage" in reasons[0]


def test_a_write_that_does_not_fit_the_crm_is_on_the_owners_list(deal, kept, monkeypatch):
    door, world, db = deal
    schema = copy.deepcopy(TOOLS["crm_upsert_lead"])
    schema["properties"]["reason"]["maxLength"] = 3
    monkeypatch.setattr(world, "tools", lambda url, token: [{"name": n, "inputSchema": schema if n == "crm_upsert_lead" else t} for n, t in TOOLS.items()])
    read_again(door)
    says(door, reply_reader=NO, conversation=PLAIN)
    door.deliver(seen_event("p1-mail"))
    assert kept.stage == {} and "would not take this" in db.query("SELECT reason FROM escalations WHERE subject='crm'")[0][0]


def test_a_company_has_the_stage_of_the_person_furthest_along(deal, kept):
    door, world, db = deal
    says(door, reply_reader=OUT, conversation=PLAIN)
    with db.tx() as con:
        con.execute("UPDATE prospects SET lead_id='p1' WHERE id='p3_sec'")
    door.deliver(seen_event("p3-airgap"))
    assert kept.stage == {"p1": "opted_out"}
    says(door, reply_reader=READ)
    door.deliver(seen_event("p1-mail"))
    assert kept.stage == {"p1": "contacted"} and kept.opted_out == {"p3_sec"}  # the opt-out is the person's
