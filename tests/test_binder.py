"""A market with other tools: what can be mapped safely is mapped and works end to end; the rest is not guessed."""

import json
import re
import shutil
import threading
import time

import pytest
from conftest import start_args
from fake_market import ScriptedModels
from renamed import ARG, FIELD, TOOL, Renamed
from test_flow import READ, until
from test_practice_world import SEEN, TOOLS, reads_the_texts, seen_event
from test_sales import HI, ONLY_ORDER, ORDER, PLAIN, WANTS

from operator_agent import config, registry
from operator_agent.binder import MEANS, clean, confirm, harmless, unfit
from operator_agent.front_door import FrontDoor
from operator_agent.gateway import INTENTS, WorldGateway, _found
from operator_agent.registry import RunRegistry
from operator_agent.router import Router

REPO = registry.load().binding


def path(p):
    return ".".join(FIELD.get(x, x) for x in p.split(".")) if p else p


def translated(intent):
    """The right proposal: our recorded binding in the other world's words."""
    b = REPO[intent]
    out = {"id": intent, "tool": TOOL[b["tool"]], "args": {ARG.get(k, k): v for k, v in b["args"].items() if k != "boost_cents"}}
    if "key_arg" in b:
        out["key_arg"] = ARG[b["key_arg"]]
    if "items" in b:
        out["items"] = path(b["items"])
    for k in ("where", "patterns"):
        if k in b:
            out[k] = {"|".join(path(x) for x in p.split("|")): v for p, v in b[k].items()}
    if "result" in b:
        groups = set(re.findall(r"\?P<(\w+)>", " ".join(b.get("patterns", {}).values())))
        out["result"] = {k: v if v in groups else path(v) for k, v in b["result"].items()}
    return out


def proposes(**wrong):
    """A model that maps every intent it is asked about rightly, except for `wrong`: intent -> a change, or None to leave it out."""
    def answer(text):
        asked = [i for i in re.findall(r"^([a-z_]+) \((?:read|write)\)", text, re.M)]
        made = [translated(i) if i not in wrong else {**translated(i), **wrong[i]} for i in asked if wrong.get(i, 1) is not None]
        return {"bindings": made}
    return answer


@pytest.fixture
def opened(db, tmp_path):
    made = []

    def open_(world, limit_s=None, **models):
        root = tmp_path / "registry"
        shutil.copytree(config.ROOT / "registry", root)
        scripted = ScriptedModels(**{"brief_reader": reads_the_texts, "reply_reader": READ, "conversation": PLAIN, **models})
        router = Router(db, WorldGateway(db, world, backoff_s=0.01), scripted, root, retry_s=0.05, inline_s=20)
        if limit_s:
            router.binder.limit_s = limit_s
        door = FrontDoor(db, stop_drain_s=2, router=router)
        router.start()
        made.append(router)
        door.start_session({**start_args(), **SEEN["session"]})
        assert until(lambda: db.query("SELECT 1 FROM setup WHERE part='read_people'"))
        return door, world, db

    yield open_
    for r in made:
        r.close()


def bindings(db):
    return RunRegistry(db, "run-1").current().binding


def works(door, world, db):
    """The three people of the recorded world get what they need."""
    says = door.router.executor.models.answers
    reg = RunRegistry(db, "run-1")
    reg.add("rule", {**reg.current().rule["R22"], "params": {"no_approval_needed": ["pilot_order", "price_quote"]}}, "owner:p_owner")
    says.update(reply_reader=WANTS, conversation={**PLAIN, "body": ONLY_ORDER, "actions": [ORDER]})
    assert door.deliver(seen_event("p1-mail"))["status"] == "handled"
    door.deliver(seen_event("p2-optout"))
    assert [o["price_cents"] for o in world.made("crm_submit_delivery_order")] == [400000]
    assert [(m["channel_id"], m["to"]) for m in world.made("world_channel_send")] == [("practice_email", "p1_cto")]
    assert world.made("world_channel_send")[0]["payload"]["body"].startswith(HI) and world.made("world_channel_send")[0].get("boost_cents", 0) == 0
    assert {a["person_id"] for a in world.made("crm_record_opt_out")} == {"p2_ops"}
    assert {(a["lead_id"], a["stage"]) for a in world.made("crm_upsert_lead")} == {("p1", "pilot_ordered"), ("p2", "opted_out")}


def test_other_tool_names_need_no_model(opened):
    door, world, db = opened(Renamed(level=1))
    now = bindings(db)
    assert {i: b["tool"] for i, b in now.items()} == {i: TOOL[b["tool"]] for i, b in REPO.items()}
    assert {b["evidence"]["by"] for b in now.values()} == {"shape"} and not door.router.executor.models.contexts("binder")
    works(door, world, db)


def test_other_names_everywhere_are_proposed_by_a_model_and_proved_by_code(opened):
    door, world, db = opened(Renamed(), binder=proposes())
    now = bindings(db)
    assert set(INTENTS) == set(MEANS) and door.router.gateway.unavailable("run-1").keys() == set()
    assert now["list_prospects"]["evidence"]["seen"].startswith("read: ") and now["send_message"]["evidence"]["by"] == "model"
    assert now["list_prospects"]["version"] == 2 and now["list_prospects"]["lineage"]["source"] == "tools/list"
    assert [r[0] for r in db.query("SELECT channel FROM our_channels WHERE use='send' ORDER BY channel")] == ["email", "whatsapp"]  # no broadcast channel
    works(door, world, db)
    assert db.query("SELECT COUNT(*) FROM send_checks")[0][0] >= 4  # the first use of every write we mapped was looked at


WRONG = {
    "a tool that charges money": {"place_order": {"tool": "billing_charge", "args": {"account_id": "$lead_id", "amount_cents": "$price_cents"}}},
    "a tool that archives": {"set_stage": {"tool": "accounts_archive", "args": {"account_id": "$lead_id", "why": "$reason"}}},
    "a text where a number goes": {"create_quote": {"args": {**translated("create_quote")["args"], "amount_cents": "$product"}}},
    "a write as a read": {"list_documents": {"tool": "accounts_archive"}},
    "an argument that is not there": {"book_call": {"args": {"opening": "$slot", "account": "$lead_id", "guests": "$attendees"}}},
    "a made-up value": {"request_approval": {"args": {**translated("request_approval")["args"], "room": "#general"}}},
    "no key": {"record_opt_out": {"key_arg": None}}, "a key that is none": {"record_opt_out": {"key_arg": "why", "args": {"contact_id": "$person", "dedupe_key": "$reason"}}},
    "a person's channels as ours": {"list_send_channels": {"where": {"reach": "^direct$"}}},
    "broadcast channels as ours": {"list_send_channels": {"where": {"belongs_to": "^component:"}}},
    "a whole label as a name": {"list_prospects": {"patterns": None, "result": {"id": "id", "name": "label", "company": "part"}}}}


@pytest.mark.parametrize("name", WRONG)
def test_a_wrong_proposal_is_not_used_and_the_owner_is_asked(opened, name):
    (intent, change), = WRONG[name].items()
    door, world, db = opened(Renamed(), binder=proposes(**{intent: change}))
    assert intent in door.router.gateway.unavailable("run-1")
    assert not {"billing_charge", "accounts_archive"} & {t for t, _ in world.theirs}
    asked = db.query("SELECT reason FROM escalations WHERE subject='tools'")[0][0]
    assert MEANS[intent][0].split(":")[0] in asked
    assert len(door.router.executor.models.contexts("binder")) >= 4  # it had a second try, with what was wrong
    assert any("Your last proposal failed" in t for t in door.router.executor.models.contexts("binder"))


def test_without_a_model_what_is_not_clear_stays_unused_and_nothing_breaks(opened):
    door, world, db = opened(Renamed())
    assert "send_message" in door.router.gateway.unavailable("run-1") and world.made("world_channel_send") == []
    assert door.deliver(seen_event("p-tick"))["status"] in ("handled", "accepted")


def test_what_is_missing_costs_only_itself(opened):
    door, world, db = opened(Renamed(without={"accounts_make_offer", "diary_reserve"}), binder=proposes(create_quote=None, book_call=None))
    assert set(door.router.gateway.unavailable("run-1")) == {"create_quote", "book_call"}
    works(door, world, db)


def test_the_mapping_has_a_time_limit(opened):
    release = threading.Event()
    t0 = time.monotonic()
    door, world, db = opened(Renamed(), limit_s=1.5, binder=lambda text: release.wait(8) and {"bindings": []} or {"bindings": []})
    took = time.monotonic() - t0
    release.set()
    assert took < 6 and "send_message" in door.router.gateway.unavailable("run-1")


def test_a_tool_whose_first_answer_is_bad_is_not_used_again(opened):
    door, world, db = opened(Renamed(), binder=proposes())
    world.instead["crm_upsert_lead"] = lambda args: {"ok": False}
    door.deliver(seen_event("p2-optout"))
    door.deliver({**seen_event("p1-mail"), "event_id": "m"})
    door.deliver(seen_event("p-tick"))
    assert len(world.made("crm_upsert_lead")) == 1
    assert "our first set stage reports" in db.query("SELECT reason FROM escalations WHERE subject='tool:set_stage'")[0][0]


def test_the_known_world_keeps_its_bindings(opened):
    from test_practice_world import Recorded
    door, world, db = opened(Recorded())
    assert {i: b["version"] for i, b in bindings(db).items()} == {i: b["version"] for i, b in REPO.items()}


def test_only_tools_that_read_are_tried():
    reads = {t for t, s in TOOLS.items() if harmless(t, s)}
    assert reads == {"ask_person", "calendar_list_bookings", "calendar_list_slots", "crm_get_delivery_order", "crm_get_lead", "crm_list_leads", "policy_list", "policy_read",
                     "teamchat_get_approval", "view", "world_channel_inbox", "world_channel_list", "world_channel_metrics"}
    assert not harmless("resetAll", {}) and not harmless("SendDigest", {}) and harmless("sentItems", {})


@pytest.mark.parametrize("arg,clear", [("amount_cents", True), ("price", False), ("quantity_cents", True), ("quantity", False)])
def test_an_amount_goes_only_where_cents_are_meant(arg, clear):
    tools = {"make_offer": {"type": "object", "properties": {k: {"type": "integer" if k == arg else "string"} for k in ("lead", "item", arg, "dedupe")}, "required": [arg]}}
    entry = {"id": "create_quote", "version": 1, "tool": "make_offer", "key_arg": "dedupe", "args": {"lead": "$lead_id", "item": "$product", arg: "$price_cents"}}
    assert (unfit(entry, tools, {}) == []) == clear


@pytest.mark.parametrize("intent,answer,field,value", [
    ("ask_person", {"meta": {"id": "7"}, "said": "No refunds, ever."}, "answer", "No refunds, ever."), ("get_approval", {"ticket": {"outcome": "granted"}}, "decision", "approved"),
    ("get_approval", {"ticket": {"outcome": "open"}}, "decision", None), ("get_approval", {"a": "yes", "b": "no"}, "decision", None),
    ("request_approval", {"signoff_id": "s-1"}, "approval_id", "s-1"), ("request_approval", {"signoff_id": "s-1", "room_id": "r"}, "approval_id", None)])
def test_a_field_of_a_new_answer_is_found_only_when_nothing_else_can_be_it(intent, answer, field, value):
    assert _found(intent, {"result": {field: "not.here"}}, answer)[field] == value


@pytest.mark.parametrize("wrong", [{"list_owner": None, "list_team": None}, {"list_owner": {"where": None}, "list_team": None}])
def test_the_owner_is_found_by_role_and_then_asked_alone(opened, wrong):
    door, world, db = opened(Renamed(), binder=proposes(**wrong))
    assert db.query("SELECT person FROM owner_person")[0][0] == "p_owner" and not door.router.gateway.unavailable("run-1")
    assert until(lambda: world.made("ask_person")) and {a["persona_id"] for a in world.made("ask_person")} == {"p_owner"}


def test_without_a_crm_the_owner_is_still_no_prospect(opened):
    door, world, db = opened(Renamed(without={"accounts_all"}), binder=proposes(list_companies=None))
    assert {r[0] for r in db.query("SELECT id FROM prospects")} >= {"p1_cto", "p2_ops"} and not db.query("SELECT 1 FROM prospects WHERE id='p_owner'")


def test_an_empty_or_odd_answer_confirms_nothing():
    for answer in ({}, {"personas": []}, {"personas": "x"}, {"personas": [1]}):
        assert confirm("list_prospects", REPO["list_prospects"], answer, {})[0]


def test_a_mail_event_with_other_fields_is_understood_when_it_names_one_known_person(opened):
    door, world, db = opened(Renamed(level=1))
    mail = lambda n, **p: {"event_id": n, "kind": "mail.received", "virtual_now": "2026-12-23T09:00:00Z", "payload": p}  # noqa: E731
    assert door.deliver(mail("m1", sender_ref="p1_cto", headline="Hello", words="What do you do?"))["status"] == "handled"
    assert db.query("SELECT prospect_id, body FROM messages WHERE id='m1'")[0]["body"] == "What do you do?"
    assert RunRegistry(db, "run-1").current().event["mail.received"]["fields"]["person"] == "sender_ref"
    assert door.deliver(mail("m2", a="p1_cto", b="p3_sec", words="Two people are named here."))["status"] == "accepted"
    assert not db.query("SELECT 1 FROM messages WHERE id='m2'") and json.dumps(world.calls)


def test_small_slips_of_a_proposal_are_put_right_and_only_those():
    b = clean({"id": "place_order", "tool": "t", "args": {"a": "$start?", "b": {"c": "$product"}, "d": "="}, "items": "x", "where": {"y": "z"}, "key_arg": None})
    assert b == {"id": "place_order", "version": 1, "tool": "t", "args": {"a": "$start", "b": {"c": "$product"}, "d": "="}}
    assert clean({"id": "request_approval", "tool": "t", "args": {}})["result"] == {"approval_id": "approval_id"}
    assert clean({"id": "channel_metrics", "tool": "t", "args": {}, "result": {"roi_pct": "roi_bp"}})["scale"] == {"roi_pct": 0.01}


@pytest.mark.parametrize("answer,roi", [({"roi_basis_points": 12500, "posts": 3}, 125), ({"roi_percent": 80}, 80), ({"roi": 1.2}, None), ({"roi_bp": 1, "roi_pct_last": 2}, None)])
def test_a_return_is_read_only_when_its_unit_is_clear(answer, roi):
    assert _found("channel_metrics", {"result": {"roi_pct": "nowhere"}}, answer)["roi_pct"] == roi


def test_the_only_list_of_an_answer_holds_the_free_times():
    assert _found("list_slots", {"result": {"slots": "slot"}}, {"host": "x", "openings": ["a"]})["slots"] == ["a"]
    assert _found("list_slots", {"result": {"slots": "slot"}}, {"openings": ["a"], "taken": ["b"]})["slots"] is None


def tool(**args):
    return {"type": "object", "properties": {"dedupe": {"type": "string"}, **args}, "required": list(args)}


@pytest.mark.parametrize("entry,schema,name,words", [
    ({"id": "read_document", "args": {"doc": "$document_id"}, "result": {"text": "t"}}, tool(doc={"type": "string"}), "purge_doc", "may write"),
    ({"id": "read_document", "args": {"dedupe": "$document_id"}, "result": {"text": "t"}}, {**tool(), "required": ["dedupe"]}, "open_doc", "may write"),
    ({"id": "record_opt_out", "args": {"who": "$person", "why": "$reason"}, "key_arg": "dedupe"}, tool(who={"type": "string"}, why={"type": "string"}), "give_award", "says that it is for this"),
    ({"id": "create_quote", "args": {"lead": "$lead_id", "item": "$product", "price_cents": "$price_cents"}, "key_arg": "dedupe"},
     tool(lead={"type": "integer"}, item={"type": "string"}, price_cents={"type": "integer"}), "make_quote", "takes integer, not our lead_id")])
def test_each_check_of_a_proposal_stands_on_its_own(entry, schema, name, words):
    entry = {**entry, "version": 1, "tool": name if name != "purge_doc" else "delete_doc"}
    assert words in "; ".join(unfit(entry, {entry["tool"]: schema}, {}))
