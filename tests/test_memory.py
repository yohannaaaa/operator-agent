"""What is forgotten on request is gone, stays gone, and leaves a mark of who asked and when."""

import sqlite3

import pytest
from fake_market import person
from test_flow import ANSWER, NEUTRAL, READ, THREE, run, until  # noqa: F401 (run is a fixture)

from operator_agent import memory
from operator_agent.pipeline import ProspectView
from operator_agent.registry import RunRegistry

SECRET = "zebra-9000"
FACT = {**READ, "facts": [{"key": "team_size", "value": SECRET}]}
NO_PRICE = {**ANSWER, "body": f"We can help with {SECRET}.", "commitments": [{"text": f"We send the {SECRET} list."}]}


def everywhere(r, words):
    """Every table of the database, LangGraph's own included, in which these words stand."""
    con = sqlite3.connect(r.db.path)
    tables = [t[0] for t in con.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    return sorted({t for t in tables for row in con.execute(f"SELECT * FROM {t}") for v in row
                   if words.lower() in (v.decode("utf-8", "replace") if isinstance(v, bytes) else str(v)).lower()})


def talked(run, **kw):
    r = run(people=THREE, outreach=NEUTRAL, conversation=NO_PRICE, reply_reader=FACT, **kw)
    r.event("tick")
    r.mail(f"We have {SECRET} tickets.")
    assert {"facts", "messages", "inbox", "outbox", "drafts", "commitments", "checkpoints"} <= set(everywhere(r, SECRET))
    return r


@pytest.mark.rule("R01")
def test_somebody_who_asks_for_it_is_forgotten_everywhere_and_never_written_to(run):  # noqa: F811
    r = talked(run)
    sent = len(r.market.sent)
    assert r.mail(f"Please delete all my data, also {SECRET}.")["status"] == "handled"
    assert everywhere(r, SECRET) == [] and everywhere(r, "Ada Byron") == [] and everywhere(r, "ada@acme.example") == []
    gone = [dict(x) for x in r.db.query("SELECT * FROM forgotten")]
    assert {g["ref"] for g in gone} == {"ada"} and {g["source"] for g in gone} == {"prospect:ada"} and all(g["virtual_at"].startswith("2026-12-28") for g in gone)
    for day in ("2027-01-05", "2027-01-15"):
        r.event("tick", at=f"{day}T10:00:00Z")  # the market still lists them, with name and address
    assert not [m for m in r.market.sent[sent:] if m["recipient"] == "ada@acme.example"]
    assert everywhere(r, "ada@acme.example") == [] and everywhere(r, "Ada Byron") == []
    assert len({x[0] for x in r.db.query("SELECT id FROM prospects")}) == 3  # and nobody new came of it


def test_what_they_write_later_is_not_kept_and_the_owner_hears_of_it(run):  # noqa: F811
    r = talked(run)
    r.mail("Forget me.")
    n = len(r.models.contexts("reply_reader"))
    assert r.mail("The new secret is mauve walrus.")["status"] == "handled"
    assert everywhere(r, "walrus") == [] and len(r.models.contexts("reply_reader")) == n
    assert r.db.query("SELECT 1 FROM escalations WHERE reason LIKE '%wrote again%'")


def test_a_repeated_request_and_a_restart_change_nothing(run):  # noqa: F811
    r = talked(run)
    r.mail("Please erase my data.")
    before = [tuple(x) for x in r.db.query("SELECT * FROM forgotten")]
    r.restart()
    r.event("tick")
    assert memory.forget_person(r.db, "run-1", "ada", "owner:x") is False
    assert [tuple(x) for x in r.db.query("SELECT * FROM forgotten")] == before


def test_the_others_keep_everything(run):  # noqa: F811
    r = talked(run)
    r.mail("Hello from Bob, we have 12 people.", who="bob@borealis.example")
    kept = [tuple(x) for x in r.db.query("SELECT * FROM messages WHERE prospect_id='bob'")]
    r.mail("Forget me.")
    assert kept and [tuple(x) for x in r.db.query("SELECT * FROM messages WHERE prospect_id='bob'")] == kept


@pytest.mark.parametrize("text,asks", [
    ("Please delete my data.", True), ("Forget me.", True), ("Could you delete everything you have on us?", True), ("I use my right to erasure.", True),
    ("Erase all the information you hold about me.", True), ("Supprimez mes données, merci.", True), ("Bitte löschen Sie meine Daten.", True), ("Please remove my email address.", True),
    ("I see. Then please delete all my data and do not contact me again.", True), ("Do not write to me, and delete my data.", True),
    ("Do you delete my data after the pilot?", False), ("Please do not delete my data.", False), ("Delete my data if we do not sign.", False), ("Can it delete old records?", False),
    ("I forgot my details at home.", False), ("Remove me from your list.", False), ("Don't forget me on Monday.", False), ("What data do you have on us?", False)])
def test_only_a_request_counts(text, asks):
    assert memory.asks_to_be_forgotten(text) == asks


def test_the_owner_can_have_a_person_forgotten(run):  # noqa: F811
    r = talked(run)
    RunRegistry(r.db, "run-1").add("event", {"id": "owner.changed", "version": 1, "fields": {"body": "text"}}, "test")
    assert r.event("owner.changed", text="Please forget Ada Byron at Acme.")["status"] in ("handled", "accepted")
    assert everywhere(r, SECRET) == [] and r.one("SELECT source FROM forgotten") .startswith("owner.changed:")


# ---- one fact -------------------------------------------------------------------------------------------
def test_a_forgotten_fact_does_not_come_back_from_an_old_message_but_may_be_said_anew(run):  # noqa: F811
    r = talked(run)
    view = ProspectView(r.db, "run-1", "ada")
    message = r.one("SELECT id FROM messages WHERE direction='in'")
    assert [f["value"] for f in view.usable_facts(7)] == [SECRET]
    assert memory.forget_fact(r.db, "run-1", "ada", "team_size", "owner:x")
    assert view.usable_facts(7) == [] and not {"facts", "messages"} & set(everywhere(r, SECRET))
    view.add_fact("team_size", SECRET, view.subject, message)
    assert view.usable_facts(7) == []
    r.mail("We are ten now.")
    view.add_fact("team_size", "10", view.subject, r.one("SELECT id FROM messages WHERE direction='in' ORDER BY seq DESC"))
    assert [f["value"] for f in view.usable_facts(7)][-1] == "10"
    assert not memory.forget_fact(r.db, "run-1", "ada", "shoe_size", "owner:x")


def test_a_replaced_fact_is_forgotten_in_all_its_versions(run):  # noqa: F811
    r = run()
    r.event("tick")
    view = ProspectView(r.db, "run-1", "ada")
    for value in ("eleven", "twelve"):
        view.add_fact("team", value, "feed")
    assert memory.forget_fact(r.db, "run-1", "ada", "team", "owner:x")
    assert r.one("SELECT COUNT(*) FROM facts") == 0


# ---- the business -----------------------------------------------------------------------------------------
def learned(r):
    with r.db.tx() as con:
        con.execute("INSERT INTO owner_person VALUES ('run-1', 'kim', 'c')")
        con.execute("INSERT INTO team_messages (run_id, id, person, body, done) VALUES ('run-1', 'm', 'kim', 'Never write on Sundays. Thanks.', 1)")
    reg = RunRegistry(r.db, "run-1")
    base = next(x for x in reg.current().rule.values() if x["id"] == "R18")
    reg.add("rule", {**base, "id": "R90", "title": "Sundays", "text": "No messages on Sundays.", "quote": "Never write on Sundays."}, "owner:kim")
    return reg


def test_a_learned_rule_is_forgotten_only_on_the_owners_word(run):  # noqa: F811
    r = run()
    r.event("tick")
    reg = learned(r)
    for who in ("person:mo", "prospect:ada", "owner:mallory", "owner"):
        with pytest.raises(PermissionError):
            memory.forget_business(r.db, "run-1", "rule", "R90", who)
    assert memory.forget_business(r.db, "run-1", "rule", "R90", "owner:kim")
    assert "R90" not in reg.current().rule and everywhere(r, "Sundays") == []


@pytest.mark.rule("R01", "R07")
def test_no_floor_rule_is_forgotten_and_a_changed_one_goes_back_to_the_repository(run):  # noqa: F811
    r = run()
    r.event("tick")
    reg = learned(r)
    with pytest.raises(PermissionError):
        memory.forget_business(r.db, "run-1", "rule", "R01", "owner:kim")
    ours = reg.current().rule["R03"]
    reg.add("rule", {**ours, "params": {**ours["params"], "min_days_between": 9}}, "owner:kim")
    assert memory.forget_business(r.db, "run-1", "rule", "R03", "owner:kim")
    assert reg.current().rule["R03"]["params"] == ours["params"]
