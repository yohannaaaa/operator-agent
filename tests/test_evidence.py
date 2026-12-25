import json

import pytest

from operator_agent import evidence, registry


@pytest.mark.rule("R06")
@pytest.mark.parametrize("change,problem", [
    ({}, None), ({"passed": False}, "failed"), ({"commit": "0" * 40}, "another commit"), ({"text": "Better"}, "wording")])
def test_evidence_must_be_passed_current_and_for_this_wording(tmp_path, change, problem):
    product = registry.load().product["delivery-harness"]
    claim = product["claims"][0]
    record = {"passed": True, "commit": product["source"]["live_commit"], "text": claim["text"], **change}
    (tmp_path / product["id"]).mkdir()
    (tmp_path / product["id"] / f"{claim['id']}.json").write_text(json.dumps(record))
    found = evidence.problem(product, claim["id"], tmp_path)
    assert found is None if problem is None else problem in found


def test_what_is_in_the_repository_matches_the_registry():
    product = registry.load().product["delivery-harness"]
    assert {c["id"] for c in evidence.sendable(product)} == {"idempotent_requests", "exactly_once", "safe_mode", "ledger"}
    assert "no evidence" in evidence.problem(product, "blue_green")
