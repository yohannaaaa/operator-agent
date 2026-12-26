"""The busy market of final_like.py from start to end with fixed answers that go wrong where a model could."""

import shutil

import pytest
from fake_market import ScriptedModels
from final_like import NEW, Brain, FinalLike, faults, play

from operator_agent import config
from operator_agent.front_door import FrontDoor
from operator_agent.gateway import WorldGateway
from operator_agent.router import Router


@pytest.mark.rule("R01", "R02", "R06", "R10", "R20", "R21")
def test_a_busy_market_from_start_to_end(db, tmp_path):
    root, world, b = tmp_path / "registry", FinalLike(), Brain()
    shutil.copytree(config.ROOT / "registry", root)
    models = ScriptedModels(brief_reader=b.brief, reply_reader=b.reader, conversation=b.conversation, outreach=b.outreach, discovery={"done": True})
    router = Router(db, WorldGateway(db, world, backoff_s=0.01), models, root, retry_s=0.05, inline_s=20)
    router.start()
    seen = []
    try:
        play(FrontDoor(db, stop_drain_s=2, router=router), world, lambda *a: seen.append(a))
    finally:
        router.close()
    print("\n".join(map(str, seen)))
    assert faults(world, db) == []
    assert {"f05", "p1_cto", "f04"} <= {o["lead_id"] for o in world.orders.values()}  # ten people are enough; nine waited for the owner's yes
    assert next(o for o in world.orders.values() if o["lead_id"] == "f06")["price_cents"] == NEW
    assert len({a["to"] for a in world.made("world_channel_send")}) >= 14
    held = [x["text"] for x in world.approvals.values() if "their size is" in x["text"]]
    assert len(held) == 1 and "Tiny Loom, and their size is 9" in held[0]
