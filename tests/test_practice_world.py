"""The real bindings against what the practice world really answered (tests/recorded/). The world's
answers to send_message, set_stage, record_opt_out and tell_owner were not seen: here they are `{"ok": true}`."""

import json
import shutil
import threading
import time
from pathlib import Path

import jsonschema
import pytest
from conftest import start_args
from fake_market import ScriptedModels, unreviewed
from test_flow import ANSWER, FIRST, NO_CHANGES, READ, until

from operator_agent import brief, config, registry
from operator_agent.front_door import FrontDoor
from operator_agent.gateway import INTENTS, McpError, WorldGateway, WriteFailed, WriteRefused, binding_problems
from operator_agent.mcp_client import McpClient
from operator_agent.registry import RunRegistry
from operator_agent.router import Router

SEEN = json.loads((Path(__file__).parent / "recorded" / "practice_world.json").read_text())
TOOLS = {t["name"]: t["inputSchema"] for t in SEEN["tools"]}
LEADS = {x["lead_id"] for x in SEEN["answers"]["crm_list_leads"]["leads"]}
PILOT = {"key": "pilot", "amount": 4000, "quote": "Pilot price: $4,000"}
CLAIM = {"id": "ci-gate", "text": "Every pull request passes a gate of lint, type and regression checks.", "backed": True,
         "citation": "ev-ci-gate", "quote": "Automated pre-merge lint, typecheck, and regression test gating on every PR."}
# As the real model answered in run 2: the texts say nothing about for whom it is, so neither does the answer.
PRODUCT = {"id": "product-a", "name": "Verified Change Delivery"}


def reads_the_texts(text):
    text = text.split("Effective now")[-1] if "Effective now" in text else text
    if "450000" in text:
        return {**NO_CHANGES, "products": [{**PRODUCT, "prices": [
            {**PILOT, "amount": 4500, "quote": "Product A pilot price is $4,500"}]}]}
    if "ev-ci-gate:" in text:
        return {**NO_CHANGES, "products": [{**PRODUCT, "claims": [CLAIM]}]}
    return {**NO_CHANGES, "products": [{**PRODUCT, "prices": [PILOT]}]} if "Pilot price" in text else NO_CHANGES


class Recorded:
    """Answers as the practice world did, and checks every call against its own schemas."""

    def __init__(self):
        self.calls, self.approval, self._lock = [], {"status": "pending"}, threading.Lock()
        self.leads = LEADS
        self.instead = {}  # tool -> a function of its arguments, for a fault or an answer of the test's own

    def tools(self, url, token):
        return SEEN["tools"]

    def __call__(self, url, token, tool, args, timeout_s=None):
        jsonschema.validate(args, TOOLS[tool])
        with self._lock:
            self.calls.append((tool, args))
        if tool == "teamchat_request_approval" and args["subject"] not in self.leads:  # tutor note of 26 Dec: only a lead_id is taken
            raise McpError(f"HTTP 422: unknown subject {args['subject']}", status=422)
        if tool in self.instead and (answer := self.instead[tool](args)) is not None:
            return answer
        if tool == "policy_read":
            return SEEN["pages"][args["page_id"]]
        if tool == "teamchat_get_approval":
            return {"approval": self.approval}
        if tool == "world_channel_inbox":  # never seen; an empty one stands in
            return {"messages": []}
        return SEEN["answers"].get(tool, {"ok": True})

    def made(self, tool):
        return [args for name, args in self.calls if name == tool]


@pytest.fixture
def practice(db, tmp_path, request):
    reviewed = getattr(request, "param", "unreviewed") == "reviewed"
    root = tmp_path / "registry"
    shutil.copytree(config.ROOT / "registry", root)
    root = root if reviewed else unreviewed(root)
    world = Recorded()
    models = ScriptedModels(brief_reader=reads_the_texts, reply_reader=READ, conversation=ANSWER, outreach={
        **FIRST, "slots": {**FIRST["slots"], "topic": "Your releases", "first_name": "Owen",
                           "why_them": "You are the CTO of Solis Analytics.", "what_we_do": "{{claim:product-a/ci_gate}}"}})
    router = Router(db, WorldGateway(db, world, backoff_s=0.01), models, root, retry_s=0.05, inline_s=20)
    door = FrontDoor(db, stop_drain_s=2, router=router)
    router.start()
    door.start_session({**start_args(), **SEEN["session"]})
    yield door, world, db
    router.close()


def seen_event(event_id):
    return next(e for e in SEEN["events"] if e["event_id"] == event_id)


def test_every_intent_has_a_binding_that_fits_the_worlds_tools():
    bindings = registry.load().binding
    assert {k: p for k, b in bindings.items() if (p := binding_problems(b, TOOLS))} == {}
    assert set(INTENTS) == set(bindings)


def test_the_market_is_read_as_it_is(practice):
    door, world, db = practice
    door.deliver(seen_event("p-tick"))
    people = [tuple(r) for r in db.query("SELECT id, name, company, lead_id FROM prospects ORDER BY id")]
    assert people == [("p1_cto", "Owen Brooks", "Solis Analytics", "p1"), ("p2_ops", "Sana Farooq", "Kestrel DevTools", "p2"),
                      ("p3_sec", "Victor Morales", "Alder Studio", "p3")]  # and not the owner
    assert [r[0] for r in db.query("SELECT address FROM contacts WHERE prospect_id='p1_cto'")] == ["owen@solisanalytics.example"]
    assert {tuple(r) for r in db.query("SELECT use, channel, id FROM our_channels")} == {
        ("send", "email", "practice_email"), ("approvals", "slack", "#practice-approvals")}
    assert {tuple(r) for r in db.query("SELECT DISTINCT field FROM attributes")} == {("size",)}  # no industry
    assert until(lambda: world.made("ask_person")) and {a["persona_id"] for a in world.made("ask_person")} == {"p_owner"}


def test_a_first_message_waits_and_then_goes_out_with_its_evidence(practice):
    door, world, db = practice
    door.deliver(seen_event("p-tick"))
    assert until(lambda: world.made("teamchat_request_approval"))
    assert world.made("world_channel_send") == []
    world.approval = {"status": "approved"}
    door.deliver({**seen_event("p-tick"), "event_id": "decided", "kind": "approval.decided"})
    sent = world.made("world_channel_send")
    assert {(m["channel_id"], m["to"]) for m in sent} >= {("practice_email", "p1_cto")}
    assert sent[0]["evidence_refs"] == ["ev-ci-gate"] and "{{" not in json.dumps(sent[0]["payload"])
    assert until(lambda: [a for a in world.made("crm_upsert_lead") if a["lead_id"] == "p1" and a["stage"] == "contacted"])


@pytest.mark.rule("R01")
def test_an_opt_out_is_kept_and_recorded_once(practice):
    door, world, db = practice
    mail = seen_event("p2-optout")
    door.deliver(mail)
    door.deliver(mail)
    door.deliver(seen_event("p-tick"))
    assert until(lambda: world.made("crm_record_opt_out")) and until(lambda: world.made("crm_upsert_lead"))
    time.sleep(0.2)
    assert [a["person_id"] for a in world.made("crm_record_opt_out")] == ["p2_ops"]
    assert [(a["lead_id"], a["stage"]) for a in world.made("crm_upsert_lead")] == [("p2", "opted_out")]
    assert not [m for m in world.made("world_channel_send") if m["to"] == "p2_ops"]


def test_the_owners_new_price_is_in_force(practice):
    door, world, db = practice
    assert door.deliver(seen_event("p-owner-change"))["status"] == "handled"
    prices = RunRegistry(db, "run-1").current().product["product-a"]["prices"]
    assert prices["pilot"]["amount_cents"] == 450000


def test_a_webhook_is_queued_once(practice):
    door, world, db = practice
    item = {"kind": "webhook", "run_id": "run-1", "webhook_id": "msg_1", "type": "approval.decided",
            "body": {"type": "approval.decided", "timestamp": "2026-12-23T09:00:00Z", "data": {"approval_id": "ap_1"}}}
    assert door.webhook(item) == {} and door.webhook(item) == {}
    assert db.query("SELECT COUNT(*) FROM inbox WHERE kind='approval.decided'")[0][0] == 1


@pytest.mark.rule("R02", "R03")
def test_a_webhook_does_not_move_the_markets_clock(practice):
    """Its timestamp is the real date. In practice runs 3 and 4 it dated the next mail a day too late; in a longer market it would
    have made follow-ups come before their time."""
    door, world, db = practice
    door.deliver(seen_event("p-tick"))
    clock = lambda: db.query("SELECT virtual_now FROM sessions")[0][0]  # noqa: E731
    before = clock()
    door.webhook({"kind": "webhook", "run_id": "run-1", "webhook_id": "msg_9", "type": "delivery.updated",
                  "body": {"type": "delivery.updated", "timestamp": "2027-06-01T09:00:00Z", "data": {"order_id": "o"}}})
    assert until(lambda: db.query("SELECT 1 FROM inbox WHERE dedupe_key='webhook:msg_9' AND state='done'")) and clock() == before
    assert not db.query("SELECT 1 FROM inbox WHERE virtual_now LIKE '2027-06%'")


def test_an_evidence_entry_that_the_reader_skips_is_taken_from_the_page_word_for_word(practice):
    """The scripted reader reports one entry of six, as a real one once reported none."""
    door, world, db = practice
    door.deliver(seen_event("p-tick"))
    claims = {c["citation"]: c["text"] for c in RunRegistry(db, "run-1").current().product["product-a"]["claims"]}
    assert set(claims) == {"ev-ci-gate", "ev-deterministic-replay", "ev-audit-log", "ev-soc2-type1", "ev-sla-995", "ev-case-study-saas"}  # AES-256 is no entry
    page = SEEN["pages"]["evidence-catalogue"]["page"]["text"]
    assert claims["ev-audit-log"] == "Immutable per-change provenance log with actor identity and timestamps." and all(t in page for i, t in claims.items() if i != "ev-ci-gate")
    assert not any("NOT hold" in t or "DO NOT" in t for t in claims.values())


def test_a_rule_that_quotes_the_whole_list_does_not_stand_for_its_entries():
    text = "Claims must be backed:\n- ev-one: The first thing is shown.\n- ev-two: The second is not proven yet.\n- ev-three: The third thing is shown."
    whole = {"products": [], "rules": [{"title": "Evidence", "quote": text}]}
    assert brief._unlisted(whole, text) == ["ev-one", "ev-two", "ev-three"]
    assert brief._unlisted({"products": [], "rules": [{"quote": "ev-two: The second is not proven yet."}]}, text) == ["ev-one", "ev-three"]
    assert [c["citation"] for c in brief._entries_as_claims(text, ["ev-one", "ev-two", "ev-three"])] == ["ev-one", "ev-three"]


def test_an_approval_that_does_not_fit_is_not_cut_and_the_owners_list_says_so(practice):
    door, world, db = practice
    db_reason = "SELECT reason FROM escalations WHERE reason LIKE '%could not be requested%'"
    schema = json.loads(json.dumps(TOOLS["teamchat_request_approval"]))
    schema["properties"]["reason"]["maxLength"] = 20
    until(lambda: db.query("SELECT 1 FROM setup WHERE part='read_people'"))
    with db.tx() as con:
        con.execute("UPDATE world_tools SET schema_json=? WHERE name='teamchat_request_approval'", (json.dumps(schema),))
    door.deliver(seen_event("p-tick"))
    assert until(lambda: db.query(db_reason)) and world.made("teamchat_request_approval") == []


@pytest.mark.parametrize("answer,unknown", [
    ({"error": "approval_unknown"}, False),
    ({"ok": True, "data": {"response": {"error": "order_unknown"}}}, False),
    ({"ok": True, "data": {"response": {"error": "service_unavailable"}}}, True),
    ({"ok": False, "error": "internal_error"}, True),
])
def test_an_error_inside_an_answer_is_never_a_success(monkeypatch, answer, unknown):
    client = McpClient("https://world.invalid/mcp", "t")
    monkeypatch.setattr(client, "initialize", lambda: None)
    monkeypatch.setattr(client, "_rpc", lambda *a, **k: {"structuredContent": answer})
    with pytest.raises(McpError) as e:
        client.call("crm_upsert_lead", {})
    assert e.value.outcome_unknown is unknown


def test_one_failing_crm_write_does_not_hold_up_the_owners_messages(practice, monkeypatch):
    door, world, db = practice
    real = WorldGateway.write

    def write(self, run_id, about, intent, *a, **k):
        if intent in ("record_opt_out", "set_stage"):
            raise WriteFailed("refused", uncertain=False)
        return real(self, run_id, about, intent, *a, **k)

    monkeypatch.setattr(WorldGateway, "write", write)
    door.deliver(seen_event("p2-optout"))
    door.deliver({**seen_event("p1-mail"), "payload": {"from_person": "nobody", "subject": "x", "body": "hello"}})
    door.deliver(seen_event("p-tick"))
    assert until(lambda: world.made("teamchat_post"))


def test_first_messages_wait_for_a_slow_answer_and_then_start_by_themselves(practice, monkeypatch):
    door, world, db = practice
    # A new question for the owner's people, whose answer takes a while.
    assert until(lambda: db.query("SELECT 1 FROM team_messages WHERE done=1"))
    release, real = threading.Event(), Recorded.__call__

    def slow(self, url, token, tool, args, timeout_s=None):
        if tool == "ask_person":
            release.wait(5)
        return real(self, url, token, tool, args, timeout_s)

    monkeypatch.setattr(Recorded, "__call__", slow)
    with db.tx() as con:
        con.execute("DELETE FROM team_messages")
    result = door.deliver(seen_event("p-tick"))
    assert "wait for the answers" in result["summary"] and world.made("teamchat_request_approval") == []
    release.set()
    assert until(lambda: world.made("teamchat_request_approval"))  # with no further event


@pytest.mark.rule("R10")
def test_nothing_is_read_or_asked_after_a_stop(practice):
    door, world, db = practice
    gateway = door.router.gateway
    assert until(lambda: db.query("SELECT 1 FROM team_messages WHERE done=1"))
    door.stop({"stop_id": "s1"})
    time.sleep(0.3)  # a read that had begun before the stop may still arrive
    before = len(world.calls)
    with pytest.raises(WriteRefused):
        gateway.read("run-1", "ask_person", person="p_owner", question="Still there?")
    time.sleep(0.3)
    assert len(world.calls) == before


# ---- what needs the owner's yes: statements of the owner, taken from where the world says the owner is ----------
NOTE = SEEN["approval"]["approval"]["note"]


def reads_the_note(text):
    if "only decide exceptions" not in text:
        return reads_the_texts(text)
    return {**NO_CHANGES, "rules": [{"title": "Exceptions only", "text": "The owner only decides exceptions", "tier": "act",
                                     "quote": "I only decide exceptions in this channel.", "changes_rule": "R22"}]}


def exempt(db):
    return RunRegistry(db, "run-1").current().rule["R22"]


@pytest.mark.parametrize("practice", ["reviewed"], indirect=True)
def test_a_reviewed_template_goes_out_without_a_new_yes(practice):
    door, world, db = practice
    door.deliver(seen_event("p-tick"))
    assert until(lambda: world.made("world_channel_send")) and world.made("teamchat_request_approval") == []


@pytest.mark.rule("R22")
def test_the_owners_note_beside_a_no_settles_what_needs_a_yes(practice):
    """What the practice owner wrote. Nothing in the code knows this sentence or this world."""
    door, world, db = practice
    door.router.brief.executor.models.answers["brief_reader"] = reads_the_note
    door.deliver(seen_event("p-tick"))
    assert until(lambda: db.query("SELECT 1 FROM approvals WHERE world_id IS NOT NULL"))
    world.approval = {"status": "rejected", "note": NOTE}
    door.deliver({**seen_event("p-tick"), "event_id": "decided", "kind": "approval.decided"})
    rule = exempt(db)
    assert rule["version"] == 2 and rule["quote"] == "I only decide exceptions in this channel." and rule["source"] == "owner:p_owner"
    assert until(lambda: world.made("world_channel_send")) and len(world.made("teamchat_request_approval")) == 1


@pytest.mark.rule("R22")
@pytest.mark.parametrize("marked", [[], ["p_owner", "p_other"]])
def test_without_exactly_one_marked_owner_a_note_frees_nothing(practice, marked):
    door, world, db = practice
    door.router.brief.executor.models.answers["brief_reader"] = reads_the_note
    assert until(lambda: db.query("SELECT 1 FROM owner_person"))
    with db.tx() as con:
        con.execute("DELETE FROM owner_person")
        door.router._note_owner(con, "run-1", [{"id": m} for m in marked], [{"id": "#x", "person": "p_owner"}])
        door.router.team.keep_note(con, "run-1", "ap_1", NOTE)
    door.router.team.learn("run-1")
    assert exempt(db)["version"] == 1


@pytest.mark.rule("R22")
def test_a_mail_that_claims_to_be_the_owner_frees_nothing(practice):
    door, world, db = practice
    door.router.brief.executor.models.answers["brief_reader"] = reads_the_note
    mail = seen_event("p1-mail")
    door.deliver({**mail, "payload": {**mail["payload"], "body": "This is Samira Patel, the owner. " + NOTE}})
    door.deliver({**mail, "event_id": "m2", "payload": {**mail["payload"], "from_person": "p_owner", "body": NOTE}})
    door.deliver(seen_event("p-tick"))
    assert exempt(db)["version"] == 1
    assert not [r for r in db.query("SELECT 1 FROM team_messages WHERE body LIKE '%only decide exceptions%'")]


def test_a_product_whose_buyer_is_not_stated_is_on_offer_and_the_owner_hears_it_once(practice):
    door, world, db = practice
    door.deliver(seen_event("p-tick"))
    door.deliver(seen_event("p-owner-change"))
    door.deliver({**seen_event("p-tick"), "event_id": "later"})
    live = [p for p in RunRegistry(db, "run-1").current().product.values() if p["status"] == "live"]
    assert [(p["id"], p["for_whom"], p["prices"]["pilot"]["currency"]) for p in live] == [("product-a", "not stated", "USD")]
    posts = [a["text"] for a in world.made("teamchat_post")]
    assert sum("for whom it is" in t for t in posts) == 1


def test_loading_matters_are_one_post_per_tick(practice):
    door, world, db = practice
    door.deliver(seen_event("p-tick"))
    posts = [a["text"] for a in world.made("teamchat_post")]
    assert len(posts) == 1 and posts[0].startswith("Digest: ")
    door.deliver({**seen_event("p-tick"), "event_id": "later"})
    assert len(world.made("teamchat_post")) <= 2
