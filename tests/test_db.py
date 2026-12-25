"""A database made by an earlier step is upgraded in place and keeps its rows."""

import sqlite3
import subprocess

from operator_agent.config import ROOT
from operator_agent.db import SCHEMA_VERSION, Database


def test_a_version_2_file_keeps_its_people(tmp_path):
    old = subprocess.run(["git", "show", "c5c496f:operator_agent/db.py"], cwd=ROOT, capture_output=True, text=True, check=True)
    scope = {}
    exec(old.stdout, scope)
    scope["Database"](tmp_path / "t.db")
    con = sqlite3.connect(tmp_path / "t.db")
    con.execute("INSERT INTO sessions (run_id, world_url, created_at) VALUES ('r', 'u', 't')")
    con.execute("INSERT INTO prospects (run_id, id, name, email, company, opted_out) VALUES ('r', 'a', 'A', 'a@x', 'X', 1)")
    con.commit()
    con.close()
    for _ in range(2):
        db = Database(tmp_path / "t.db")
    assert db.query("PRAGMA user_version")[0][0] == SCHEMA_VERSION
    assert tuple(db.query("SELECT address, opted_out FROM contacts JOIN prospects ON id=prospect_id")[0]) == ("a@x", 1)
    fresh = Database(tmp_path / "new.db")
    for table in ("prospects", "contacts", "messages", "drafts"):
        columns = [{r["name"] for r in d.query(f"PRAGMA table_info({table})")} for d in (db, fresh)]
        assert columns[0] == columns[1]
