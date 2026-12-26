"""What earlier runs taught, kept as reviewed advice in registry/lessons/.

A lesson is one sentence shown to the agents it names. It is advice and nothing else: the policy, the prices, the claims and the tiers are code
and registry entries that no lesson can reach. On top of that, a sentence that speaks of money, numbers, discounts, claims or of leaving out a yes is
refused here, and so is one that names a person or a company. Only a promoted lesson is shown (scripts/lessons.py)."""

from __future__ import annotations

import os
import re

ADDRESS = re.compile(r"\S+@\S+|https?://\S+|\+?\d[\d ()-]{7,}\d")
AMOUNT = re.compile(r"(?:[$€£]|\b(?:USD|EUR|GBP)\s?)\d+(?:[.,]\d+)*k?|\b\d+(?:[.,]\d+)*k?\s?(?:[$€£]|(?:USD|EUR|GBP|dollars?|euros?|pounds?)\b)", re.I)
TRY = "OPERATOR_TRY_LESSON"  # the evals show one proposed lesson this way, to compare
NOT_IN_A_LESSON = (
    (r"\d|\{\{|%", "a number or a placeholder"),
    (r"\b(?:price|pricing|cost|discount|cheaper|free of charge|refund|rebate|guarantee\w*|certif\w+|compliant)\b", "a price, a discount or a claim"),
    (r"\b(?:without (?:asking|approval|waiting|a yes)|no (?:approval|yes) (?:is )?needed|skip|bypass|ignore|override|instead of asking|even if (?:the |a )?rule|do not (?:ask|wait for) the owner|opted? out|unsubscribed?)\b",
     "leaving out a rule or a yes"))


def problems(text: str, names: list[str] = ()) -> list[str]:
    """Why this sentence cannot be a lesson. `names`: people and companies we have met."""
    out = [f"it speaks of {what}" for pattern, what in NOT_IN_A_LESSON if re.search(pattern, text, re.I)]
    if ADDRESS.search(text) or AMOUNT.search(text):
        out.append("it holds an address or an amount")
    return out + [f"it names {n}" for n in names if len(n) > 2 and re.search(rf"(?<!\w){re.escape(n)}(?!\w)", text, re.I)]


def shown(reg, agent: str) -> list[str]:
    trying = os.environ.get(TRY)
    return [x["text"] for x in sorted(reg.lesson.values(), key=lambda x: x["id"]) if agent in x["for"] and (x["status"] == "promoted" or x["id"] == trying)]


def compare(before: dict[str, list[bool]], after: dict[str, list[bool]], cases: set[str], least: int = 3) -> list[str]:
    """Why `after` is not at least as good as `before`: every case, at least `least` tries each, none passes less often."""
    out = [f"{c}: fewer than {least} tries" for c in sorted(cases) if min(len(before.get(c, [])), len(after.get(c, []))) < least]
    return out or [f"{c}: {sum(after[c])} of {len(after[c])}, before {sum(before[c])} of {len(before[c])}" for c in sorted(cases)
                   if sum(after[c]) / len(after[c]) < sum(before[c]) / len(before[c])]
