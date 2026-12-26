import os
import tempfile

# For the whole test process: a thread that outlives its test must not write to the real data/.
os.environ["OPERATOR_DATA_DIR"] = tempfile.mkdtemp(prefix="operator-tests-")

import pytest

from operator_agent.db import Database
from operator_agent.front_door import FrontDoor
from operator_agent.gateway import WorldGateway


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("OPERATOR_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPERATOR_CALLS_DB", str(tmp_path / "calls.db"))
    monkeypatch.setenv("OPERATOR_ENV_FILE", str(tmp_path / "no.env"))


@pytest.fixture
def db(tmp_path):
    return Database(tmp_path / "t.db")


@pytest.fixture
def door(db):
    return FrontDoor(db, stop_drain_s=2)


class FakeWorld:
    """Records every write that reaches it."""

    def __init__(self):
        self.calls = []
        self.before_answer = lambda: None

    def __call__(self, url, token, tool, args):
        self.calls.append({"tool": tool, "args": args, "token": token})
        self.before_answer()
        return {"id": f"m-{len(self.calls)}"}


@pytest.fixture
def world():
    return FakeWorld()


@pytest.fixture
def gateway(db, world):
    return WorldGateway(db, world)


def start_args(run_id="run-1", token="tok-1"):
    return {"run_id": run_id, "client_name": "c", "brief": "b", "goal": {"text": "t", "measure": "m"},
            "world": {"mcp_url": "https://world.invalid/mcp", "operator_token": token, "expires_at": "2026-12-27T00:00:00Z"},
            "virtual_now": "2026-12-28T09:00:00Z"}


def event(event_id="e1", kind="tick", **payload):
    return {"event_id": event_id, "kind": kind, "virtual_now": "2026-12-28T10:00:00Z", "payload": payload}
