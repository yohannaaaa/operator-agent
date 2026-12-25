"""Which rules are floor rules, and which code enforces each rule.

Floor rules hold whatever the registry says: no brief, owner change or rule edit can remove or weaken
them. `@enforces` marks the function that enforces a rule; scripts/make_docs.py reads those marks, and
the `@pytest.mark.rule` marks in tests/, to fill "Enforced by" in RULES.md."""

from __future__ import annotations

from collections import defaultdict

FLOOR = frozenset({"R01", "R07", "R10", "R13", "R14", "R16"})
ENFORCERS: dict[str, list[str]] = defaultdict(list)


def enforces(*rule_ids: str):
    def mark(fn):
        for rule_id in rule_ids:
            ENFORCERS[rule_id].append(f"{fn.__module__.replace('.', '/')}.py: {fn.__qualname__}")
        return fn
    return mark
