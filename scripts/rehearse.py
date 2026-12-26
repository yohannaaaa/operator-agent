"""The whole system with the real free models against the recorded practice world. No Sim Hours, no sending:
the world is tests/recorded/, which checks every call against the world's own schemas.

  .venv/bin/python scripts/rehearse.py [yes|no] 2>&1 | tee data/logs/rehearse.txt     (needs GEMINI_API_KEY in .env)

  .venv/bin/python scripts/rehearse.py final 2>&1 | tee data/logs/rehearse-final.txt     the busy market of tests/final_like.py: 18 people, about 100 calls;
      `final only p1_cto,f05` plays it with these people only

yes / no: what the owner answers to approvals (default no, with the note the practice owner really wrote)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
FOLDER = tempfile.mkdtemp(prefix="rehearse-")
os.environ["OPERATOR_DATA_DIR"] = FOLDER

from conftest import start_args  # noqa: E402
from test_practice_world import NOTE, Recorded, SEEN  # noqa: E402

os.environ["OPERATOR_DATA_DIR"] = FOLDER  # conftest sets one of its own

from operator_agent.db import Database  # noqa: E402
from operator_agent.front_door import FrontDoor  # noqa: E402
from operator_agent.gateway import WorldGateway  # noqa: E402
from operator_agent.models import Models  # noqa: E402
from operator_agent.pipeline import unanswered  # noqa: E402
from operator_agent.registry import RunRegistry  # noqa: E402
from operator_agent.router import Router  # noqa: E402

SHOWN = ("world_channel_send", "calendar_book_call", "crm_create_quote", "crm_submit_delivery_order", "crm_upsert_lead",
         "crm_record_opt_out", "teamchat_request_approval", "teamchat_post")


def final() -> None:
    """The busy market once, with the real models. Ends with what is wrong, if anything, by the same checks as the scripted test."""
    from final_like import FinalLike, faults, play
    from operator_agent import budget
    db, world, t0 = Database(Path(FOLDER) / "r.db"), FinalLike(set(sys.argv[sys.argv.index("only") + 1].split(",")) if "only" in sys.argv else None), time.monotonic()
    before = budget.left()
    router = Router(db, WorldGateway(db, world), Models(), inline_s=45)
    router.start()
    took = []

    def say(*what):
        took.append(what)
        print(f"[{time.monotonic() - t0:5.0f} s]", *what, flush=True)
    play(FrontDoor(db, stop_drain_s=2, router=router), world, say)
    print("\nsent:")
    for at, tool, a in world.log:
        if tool == "world_channel_send":
            print("  ", at[:10], a["to"], a["channel_id"], json.dumps(a["payload"], ensure_ascii=False))
    print("\nasked the owner:")
    for x in world.approvals.values():
        print("  ", x["status"], x["text"][:500])
    print("\norders:", [(o["lead_id"], o["price_cents"], o["start_week"]) for o in world.orders.values()])
    print("questions:", [a["question"] for a in world.made("ask_person")])
    print("rules learned:", [(r[0], r[1], json.loads(r[2])["text"]) for r in db.query("SELECT entry_id, source, body_json FROM registry_versions WHERE kind='rule' AND source!='repo'")])
    print("outcomes:", [tuple(r) for r in db.query("SELECT prospect_id, outcome, reason FROM outcomes")])
    print("changes of plan:", [tuple(r) for r in db.query("SELECT what, before, after, because FROM adaptations")])
    print("steps:", [tuple(r) for r in db.query("SELECT agent, action, model, COUNT(*) FROM traces WHERE model IS NOT NULL OR action='model_failed' GROUP BY 1, 2, 3")])
    print("calls:", {r: v["for_tests"] - budget.left()[r]["for_tests"] for r, v in before.items()}, f"in {time.monotonic() - t0:.0f} s")
    print("wrong:", json.dumps(faults(world, db), indent=1, ensure_ascii=False))
    router.close()


def main() -> None:
    if "final" in sys.argv[1:]:
        return final()
    yes = "yes" in sys.argv[1:]
    db, world = Database(Path(FOLDER) / "r.db"), Recorded()
    router = Router(db, WorldGateway(db, world), Models(), inline_s=45)
    door = FrontDoor(db, stop_drain_s=2, router=router)
    router.start()
    door.start_session({**start_args(), **SEEN["session"]})
    decided = {"status": "approved"} if yes else {"status": "rejected", "note": NOTE}
    events = [e for e in SEEN["events"] if e["kind"] == "mail.received"] + [e for e in SEEN["events"] if e["kind"] != "mail.received"]
    for e in events:
        t0 = time.monotonic()
        answer = door.deliver(e)
        print(f"{e['event_id']}: {answer['status']} in {time.monotonic() - t0:.1f} s: {answer['summary']}")
        if world.made("teamchat_request_approval") and world.approval["status"] == "pending":
            world.approval = decided
            print("   the owner decided:", door.deliver({**e, "event_id": f"decided-{e['event_id']}", "kind": "approval.decided"})["summary"])
    print("\nproducts:")
    for p in RunRegistry(db, "run-1").current().product.values():
        print("  ", p["id"], p["status"], {k: v["amount_cents"] for k, v in p["prices"].items()}, [c["id"] for c in p["claims"]])
    print("\nwrites:")
    for tool, args in world.calls:
        if tool in SHOWN:
            print("  ", tool, json.dumps({k: v for k, v in args.items() if k != "idempotency_key"}, ensure_ascii=False))
    print("\nstates:", [tuple(r) for r in db.query("SELECT id, state FROM prospects")])
    print("outcomes:", [tuple(r) for r in db.query("SELECT prospect_id, outcome, reason FROM outcomes")])
    print("unanswered:", unanswered(db, "run-1"))
    print("floor clashes:", [tuple(r) for r in db.query("SELECT rule_id, reason FROM escalations WHERE rule_id IS NOT NULL")])
    print("model steps:", [tuple(r) for r in db.query("SELECT agent, action, model, tokens_in, tokens_out, seconds FROM traces WHERE model IS NOT NULL OR action='model_failed'")])
    router.close()


if __name__ == "__main__":
    main()
