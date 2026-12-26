import shutil
import subprocess
import sys

import pytest
import yaml

from operator_agent import registry
from operator_agent.config import ROOT

LINEAGE = {"changed_by": "owner", "changed_at": "2026-12-25", "reason": "initial"}
AGENT = {
    "id": "outreach", "version": 1, "role": "First messages", "instructions": "Write one short message.",
    "output": "templated_message",
    "model": {"primary": "m", "max_input_tokens": 6000, "max_turns": 1, "daily_cost_cap_usd": 0},
    "tools": [{"name": "draft_message", "tier": "act"}],
    "context_recipe": {"sections": [{"section": "commitments", "source": "work.commitments", "max_tokens": 600,
                                     "never_cut": True}], "keep_out": ["other_prospects"]},
    "memory": {"reads": ["prospect", "business"], "writes": ["prospect"]},
    "triggers": ["followup.due"], "evals": ["opt_out_cases"], "lineage": LINEAGE}
DISCOVERY = {
    "id": "decider", "version": 1, "audience": "prospect", "role": "decider",
    "questions": [{"id": "budget", "ask": "What could you spend?", "records": "budget"}],
    "on_conflict": "ask_second_source", "lineage": LINEAGE}


@pytest.fixture
def root(tmp_path):
    return shutil.copytree(ROOT / "registry", tmp_path / "registry")


def edit(path, change):
    entry = yaml.safe_load(path.read_text())
    change(entry)
    path.write_text(yaml.safe_dump(entry))


def test_the_registry_loads():
    reg = registry.load()
    assert set(reg.owner) == {"yohanna"}
    assert set(reg.product) == {"delivery-harness", "backlog-audit"}
    assert len(reg.rule) >= 10


def test_a_new_product_needs_only_a_new_entry(root):
    entry = yaml.safe_load((root / "products/backlog-audit.yaml").read_text())
    entry["id"] = "third-product"
    (root / "products/third.yaml").write_text(yaml.safe_dump(entry))
    assert "third-product" in registry.load(root).product


@pytest.mark.parametrize("file,change", [
    ("products/backlog-audit.yaml", lambda e: e.pop("prices")),
    ("products/backlog-audit.yaml", lambda e: e.update(owner="nobody")),
    ("products/backlog-audit.yaml", lambda e: e.update(surprise=1)),
    ("products/delivery-harness.yaml", lambda e: e["claims"][0].update(status="verified")),
    ("rules/R15.yaml", lambda e: e["scope"].update(id="no-such-product")),
    ("rules/R01.yaml", lambda e: e.update(tier="maybe")),
    ("rules/R02.yaml", lambda e: e.update(id="R01")),
    ("owner.yaml", lambda e: e["goal"].pop("measure")),
])
def test_a_bad_entry_stops_the_load(root, file, change):
    edit(root / file, change)
    with pytest.raises(registry.RegistryError):
        registry.load(root)


@pytest.mark.parametrize("kind,entry", [("agent", AGENT), ("discovery", DISCOVERY)])
def test_agent_and_discovery_schemas(kind, entry):
    assert registry.check(kind, entry) == []
    assert registry.check(kind, {**entry, "surprise": 1})
    assert registry.check(kind, {k: v for k, v in entry.items() if k != "lineage"})


def test_an_agent_cannot_be_given_a_paid_budget():
    paid = {**AGENT, "model": {**AGENT["model"], "daily_cost_cap_usd": 1}}
    assert registry.check("agent", paid)


def test_rules_md_matches_the_registry():
    subprocess.run([sys.executable, ROOT / "scripts/make_docs.py", "--check"], check=True)
    subprocess.run([sys.executable, ROOT / "scripts/make_results.py", "--check"], check=True)
    subprocess.run([sys.executable, ROOT / "scripts/make_autonomy.py", "--check"], check=True)
    subprocess.run([sys.executable, ROOT / "evals/report.py", "--check"], check=True)


def test_every_rule_has_an_eval_case_and_every_case_a_source():
    cases = [c for f in sorted((ROOT / "evals" / "cases").glob("*.yaml")) for c in yaml.safe_load(f.read_text())["cases"]]
    assert all(c["source"] and c["checks"] for c in cases) and len({c["id"] for c in cases}) == len(cases)
    assert set(registry.load().rule) <= {r for c in cases for r in c["rules"]}


def test_every_template_text_has_been_reviewed_by_the_owner():
    """A changed text fails here until the owner has read it: approved_text and reviewed_version are then renewed."""
    from operator_agent.render import is_approved
    for t in registry.load().template.values():
        assert is_approved(t) and t["lineage"]["reviewed_by"] == t["lineage"]["changed_by"], t["id"]
        assert t["lineage"]["reviewed_version"] == t["version"], t["id"]
