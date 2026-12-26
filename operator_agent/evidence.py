"""Whether a claim about a product may be sent.

A claim of our own product entry needs evidence/<product>/<claim>.json: written by
scripts/make_evidence.py, passed, for this wording, at the commit the product entry calls live. A claim
of an entry that came from a run needs its sentence and the evidence catalogue entry it cites (brief.py
checked that both are in the market's text)."""

from __future__ import annotations

import json
from pathlib import Path

from . import config


def problem(product: dict, claim_id: str, root: Path | None = None) -> str | None:
    """Why this claim may not be sent, or None."""
    claim = next((c for c in product["claims"] if c["id"] == claim_id), None)
    if claim is None:
        return f"{product['id']} makes no claim {claim_id}"
    if product["lineage"].get("run_id") and not claim.get("evidence"):
        return None if claim.get("quote") and claim.get("citation") else f"{claim_id}: it cites no evidence catalogue entry"
    path = (root or config.ROOT / "evidence") / product["id"] / f"{claim_id}.json"
    if not path.exists():
        return f"{claim_id}: no evidence file"
    record = json.loads(path.read_text())
    if not record["passed"]:
        return f"{claim_id}: its check failed"
    if record["commit"] != product.get("source", {}).get("live_commit"):
        return f"{claim_id}: its evidence is for another commit"
    if record["text"] != claim["text"]:
        return f"{claim_id}: its wording changed after the check"
    return None


def sendable(product: dict, root: Path | None = None) -> list[dict]:
    return [c for c in product["claims"] if problem(product, c["id"], root) is None]
