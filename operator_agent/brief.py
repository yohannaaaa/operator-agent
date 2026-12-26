"""Loads the market's texts into this run's registry: the brief, its documents (among them the
evidence catalogue), owner changes, and what the owner's people say.

The brief wins for its run: what it says becomes new versions of the owner, product and rule entries,
with their source. A model reads a text into typed fields; code then checks every one of them: its
quote must stand in the text, a price's amount in its quote, a claim's catalogue entry next to it.
What fails is not loaded and goes to the owner. A floor rule cannot be replaced; a brief that
contradicts one is noted, and policy.py sends what the rule stops to the owner. The owner's people can
add rules and make one stricter; they cannot loosen a rule or change an offer.

What needs the owner's yes is itself a rule, R22. A statement of the owner that some routine action needs
no approval becomes a new version of it, with the owner's words as its quote (`_scope`). It counts only
from OWNERS_WORD: the brief, the owner's change, or an answer of the person whom the world marks as the
owner. A mail never reaches this file."""

from __future__ import annotations

import json
import re

from . import starts
from .context import Task
from .db import Database
from .executor import Executor
from .log import log
from .pipeline import escalate
from .policy import TIERS
from .registry import FloorRuleError, RegistryError, RunRegistry
from .render import SYMBOLS
from .rules import FLOOR, enforces

BY_CODE = ("Decline and hand over", "Start dates are checked first", "What a channel must earn")  # rules that code found in a text
NOT_STATED = "not stated"  # what an entry says where the market's texts say nothing
MORE_TRIES = 2
PART_CHARS = 24_000       # one model call; a longer text is split between paragraphs
CITED_WITHIN = 600        # characters between a claim's quote and the catalogue entry it cites
STRICTER = {"max_follow_ups": min, "min_days_between": max, "max_fact_age_days": min, "max_open_per_company": min}
# An action kind, and the words without which a rule is not about it. A rule about refunds that a model
# also filed under price_quote would hold back every price.
ACTIONS = {"price_quote": r"\b(?:price|pricing|quot|cost)", "discount": r"\b(?:discount|cheaper|free|lower price|reduc)",
           "new_template": r"\btemplate", "pilot_order": r"\border|\bpilots?\b(?!\s+(?:start|delivery|kick))",
           "start_date": r"\b(?:start|kick-?off|begin)(?:ing)?[ -](?:date|week|day|time)s?\b|\bwhen (?:a |the |their )?(?:pilots?|work|orders?) (?:can |may |will )?starts?\b",
           "new_deadline": r"\b(?:deadline|(?:start|delivery|end) (?:date|week)|timeline)s?\b"}
# What an owner may free from approval. Everything else that a rule holds back is an exception and waits.
ROUTINE = {"new_template": ACTIONS["new_template"], "price_quote": ACTIONS["price_quote"], "pilot_order": ACTIONS["pilot_order"]}
SCOPE_RULE = "R22"
OWNERS_WORD = re.compile(r"(?:brief$|owner\.changed:|owner:)")
_YES = r"(?:approv|permission|sign-?off|consent|(?:ok|okay|yes)\b)"
ONLY_EXCEPTIONS = re.compile(r"(?<!not )\bonly\b(?=[^.!?]*\bexceptions?\b)(?=[^.!?]*\b(?:decide|approve|handle|review|see|need|want|bring|"
                             r"send|ask|sign|come|check|look at|deal with|rule on|judge)s?\b)|\b(?:approve|decide|handle|review)s?\s+exceptions?\s+only\b", re.I)
NO_APPROVAL = re.compile(rf"(?:\bnot|n't|\bno longer|\bnever)\s+(?:need|require)s?\b[^.!?]*\b{_YES}|\bno\s+{_YES}\w*\s+(?:is\s+)?(?:needed|required)|"
                         rf"\b(?:needs?|requires?)\s+no\s+(?:\w+\s+)?{_YES}|\b(?:may|can|free to)\b[^.!?]*\bwithout\b[^.!?]*\b(?:{_YES}|asking|checking)", re.I)
NEEDS_YES = re.compile(rf"\b(?:needs?|requires?|must have|(?:only|not|never|no|nothing)\b[^.!?]*\b(?:with|without|until|unless|after|before))\b[^.!?]*\b{_YES}|\b(?:must|has to|have to) be (?:\w+ )?(?:approved|signed off)|\bwritten (?:approval|consent|sign-?off)", re.I)
OWNERS_YES = re.compile(rf"\b(?:without|unless|until|before)\b[^.!?]*\b(?:my|the owner(?:'s)?|owner(?:'s)?)\s+(?:\w+\s+){{0,2}}{_YES}|\b(?:unless|until|before)\s+(?:I|the owner)\b[^.!?]*\b{_YES}", re.I)
_AMOUNT = re.compile(r"\b(?P<way>over|above|more than|exceed(?:s|ing)?|greater than|at least|from|under|below|less than|lower than|up to)\s+(?P<sum>[$€£]\s?[\d,]+(?:\.\d\d)?(?![\d.,]*\d|\s?(?:k|m|thousand|million)\b)|[\d,]+(?:\.\d\d)?\s?(?:usd|eur|gbp|dollars|euros?|cents))", re.I)
FORBIDS = re.compile(r"(?:\b(?:not|never|no one|nobody|nothing|none|neither)|n't)\b[^.!?]*\bwithout\b", re.I)
MY_RULES = re.compile(r"\b(?:unless|except (?:when|where|if))\s+(?:one of\s+)?(?:my|our|the|a|another)\s+(?:written\s+)?rules?\b[^.!?]*", re.I)
CONDITION = re.compile(r"\b(?:if|until|till|while|when|unless|except|provided|below|under|over|above|up to|less than|more than|"
                       r"exceptions?\s+(?:to|from|about|for|of|with)|only for|for (?:now|today|this|one|existing|small))\b|\d|%|\?", re.I)

AUDIENCE_FIELDS = {"industry", "region", "company"}  # attribute.<field> in a CRM binding, or the company's name
WORDS = {w: float(n) for n, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve".split())}
WORDS |= {"once": 1.0, "twice": 2.0}


def _colleague(source: str) -> bool:
    """Answers may tighten a rule, not loosen it; the owner's own word on approvals is the one exception (_scope)."""
    return source.startswith(("person:", "owner:"))


def _flat(text: str) -> str:
    return " ".join(text.translate(str.maketrans("’‘“”", "''\"\"")).split()).lower()


def _numbers(text: str) -> set[float]:
    digits = {float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text)}
    return digits | {WORDS[w] for w in re.findall(r"[a-z]+", text.lower()) if w in WORDS}


def _misquoted(answer: dict, flat: str) -> list[str]:
    """The quotes in an answer that do not stand in the text."""
    items = [*filter(None, [answer.get("goal")]), *answer["rules"]]
    for p in answer["products"]:
        items += [*p["prices"], *p["claims"], *filter(None, [p.get("delivery")])]
    return [i["quote"] for i in items if not _flat(i["quote"]) or _flat(i["quote"]) not in flat]


def _merged(first: dict, again: dict, flat: str) -> dict:
    """The first answer with what a second try adds or corrects. A second try often leaves out what was right."""
    def join(old: list[dict], new: list[dict], name: str) -> list[dict]:
        good = [i for i in old if _flat(i["quote"]) and _flat(i["quote"]) in flat]
        seen, names = {_flat(i["quote"]) for i in good}, {i[name] for i in new}
        return [*good, *(i for i in old if i not in good and i[name] not in names), *(i for i in new if _flat(i["quote"]) not in seen)]

    products = {p["id"]: p for p in first["products"]}
    for p in again["products"]:
        old = products.get(p["id"])
        products[p["id"]] = p if old is None else {
            **p, **{k: v for k, v in old.items() if v}, "prices": join(old["prices"], p["prices"], "key"),
            "claims": join(old["claims"], p["claims"], "id")}
    return {**first, "goal": first.get("goal") or again.get("goal"), "products": list(products.values()),
            "rules": join(first["rules"], again["rules"], "title")}


def _near(flat: str, quote: str, citation: str) -> bool:
    ends = [m.start() for m in re.finditer(re.escape(_flat(quote)), flat)]
    cited = [m.start() for m in re.finditer(rf"(?<!\w){re.escape(_flat(citation))}(?!\w)", flat)]
    return any(-CITED_WITHIN <= c - q <= len(quote) + CITED_WITHIN for q in ends for c in cited)


ENTRY_ID = re.compile(r"\b[A-Z]{2,}-?\d+\b|(?<=^- )[a-z0-9]+(?:-[a-z0-9]+)+(?=:)", re.M)  # EV-12, or "- ev-audit-log:"
NOT_OFFERED = re.compile(r"\b(?:never|not|n't|nobody|no one)\s+(?:offer|promise|give|grant|sell)s?\s+(?:any\s+|a\s+|an\s+)?"
                         r"([a-z][a-z-]*(?:\s+[a-z][a-z-]*){0,2}?)\s*(?=$|[.,;:!?]|\b(?:and|or|to|for|without|unless|until)\b)", re.I)


def _short_name(name: str) -> str:
    """The form our registry takes. A model may well name a claim ev-ci-gate, as the catalogue does."""
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "unnamed"


def _unlisted(answer: dict, text: str) -> list[str]:
    """Numbered entries of the text that no claim in the answer mentions. A rule that quotes the whole list says nothing about its entries."""
    entries = ENTRY_ID.findall(re.sub(r"^[ \t]+", "", text, flags=re.M))
    # A list with its own ids: then something like AES-256 inside an entry is not one.
    entries = list(dict.fromkeys([i for i in entries if i.islower()] or entries))
    named = lambda i, said: re.search(rf"\b{re.escape(i)}\b", said)  # noqa: E731
    rules = [r for r in map(json.dumps, answer["rules"]) if sum(bool(named(i, r)) for i in entries) < 2]
    listed = json.dumps([answer["products"], rules])
    return [i for i in entries if not named(i, listed)]


def _entries_as_claims(text: str, missed: list[str]) -> list[dict]:
    """What a model left out of an evidence page, taken from the page by code: the entry's first sentence, word for word. An entry with any
    word that may speak against it is left out."""
    out = []
    for i in missed:
        found = re.search(rf"^[ \t]*[-*]?[ \t]*{re.escape(i)}[ \t]*:[ \t]*(.+)$", text, re.M)
        first = re.split(r"(?<=[.!?])\s+", found[1].strip())[0] if found else ""
        if len(first.split()) > 2 and not UNBACKED.search(first):
            out.append({"id": i, "text": first, "quote": first, "citation": i, "backed": True})
    return out


AMOUNT = re.compile(r"[€$£]\s?(\d[\d,]*(?:\.\d+)?)|\b(\d[\d,]*(?:\.\d+)?)\s?(?:€|£|euros?\b|dollars?\b|pounds?\b|EUR\b|USD\b|GBP\b)", re.I)


def _left_out(answer: dict, text: str, products: list[str]) -> list[str]:
    """Amounts of money in the text that stand nowhere in the answer, and products of the run that the text
    names and the answer does not. A model that skips one would leave us without the main offer."""
    given = [i["quote"] for i in [*answer["rules"], *(c for p in answer["products"] for c in [*p["prices"], *p["claims"]])]]
    seen = {n for q in given for n in _numbers(q)} | {float(x["amount"]) for p in answer["products"] for x in p["prices"]}
    missing = [m[0].strip() for m in AMOUNT.finditer(text) if float((m[1] or m[2]).replace(",", "")) not in seen]
    listed = {_short_name(p["id"]) for p in answer["products"]}
    return list(dict.fromkeys([*(p for p in products if _flat(p) in _flat(text) and _short_name(p) not in listed), *missing]))


def _audience(given: dict, quote: str) -> list[dict]:
    """The groups of companies a rule is about. A group counts when the rule itself names it."""
    out = []
    for a in given.get("audience") or []:
        if not isinstance(a, dict) or a.get("field") not in AUDIENCE_FIELDS:
            continue
        values, related = ([v.strip() for v in a.get(k) or [] if isinstance(v, str) and v.strip()] for k in ("values", "related"))
        named = [v for v in values if _flat(v) in _flat(quote)]
        if named:
            out.append({"field": a["field"], "values": named, "related": [*(v for v in values if v not in named), *related]})
    return out


_COUNT = {w: n for n, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split())}
_COUNT |= {w: n for n, w in zip(range(30, 110, 10), "thirty forty fifty sixty seventy eighty ninety hundred".split())}
_GROUP = r"(?:companies|company|teams?|firms?|businesses|business|customers?|clients?|accounts?|organi[sz]ations?|shops?|prospects?|leads?|startups?|anyone|anybody|nobody|nothing|size|headcount)"
_HEADS = r"(?:people|persons?|employees|staff|heads|headcount|team members|members|colleagues|fte)"
_N = r"(?P<n>\d[\d,]*(?![.,]?\d)|" + "|".join(sorted(_COUNT, key=len, reverse=True)) + r")\b"
_BELOW = r"under|below|smaller than|fewer than|less than|sub"
_ABOVE = r"over|above|larger than|bigger than|more than"
_TO, _FROM = r"up to|at most|no more than|maximum(?: of)?", r"at least|from|no fewer than|no less than|minimum(?: of| is)?|smallest(?: \w+){1,2} is"
# (the words of a size limit, on which side the group lies, whether the number itself is in it)
_SIZES = [(re.compile(p, re.I), side, itself) for p, side, itself in (
    (rf"\b{_N}(?:[ -]{_HEADS})?(?: {_GROUP})? (?:or|and) (?:fewer|less|smaller|under|below)\b", "below", True), (rf"\b{_N}(?:[ -]{_HEADS})?(?: {_GROUP})? (?:or|and) (?:more|larger|bigger|over|above|up)\b", "above", True),
    (rf"\b(?:{_TO})[ -]{_N}[ -]{_HEADS}\b", "below", True), (rf"\b(?:{_FROM})[ -]{_N}[ -]{_HEADS}\b", "above", True),
    (rf"\b(?:{_BELOW})[ -]{_N}[ -]{_HEADS}\b", "below", False), (rf"\b(?:{_ABOVE})[ -]{_N}[ -]{_HEADS}\b", "above", False),
    (rf"\b{_GROUP}\b(?: \w+){{0,3}}? (?:{_BELOW}) {_N}", "below", False), (rf"\b{_GROUP}\b(?: \w+){{0,3}}? (?:{_ABOVE}) {_N}", "above", False))]
_NOT_HEADS = re.compile(r"[ -]*(?:%|per ?cent|k\b|usd|eur|gbp|euros?|dollars?|pounds?|cents?|days?|weeks?|months?|years?|hours?|minutes?|times|messages|mails?|follow|orders?|pilots?|changes|calls?|engineers?|developers?|seats?)", re.I)
_WRITE_TO = re.compile(r"\b(?:sell|write|reach out|contact|approach|serve|work with|take on|deal with|pitch|e-?mail)(?:e?s)?\b", re.I)
_NEGATION = re.compile(r"\b(?:not|never|no|nobody|nothing|avoid|stop)\b|n['’]t\b", re.I)
_ONLY_PART = re.compile(r"\b(?:free|discount|price|prices|pric\w+|quarterly|plan|without|unless|except|before|until|euros?|dollars?|revenue|days?|weeks?|months?|times|once|twice|messages|follow-?ups?|mails?)\b|[%$€£]", re.I)


def _size(quote: str) -> dict | None:
    """The one group of company sizes that a sentence names: {"below": 10} is 9 and less, {"above": 9} is 10 and more. Two limits, or
    a number that counts something else, are not read."""
    found = {}
    for pattern, side, itself in _SIZES:
        for m in pattern.finditer(quote):
            if _NOT_HEADS.match(quote[m.end():]) or re.search(r"[$€£]\s?$", quote[:m.start("n")]) or any(a < m.end("n") and m.start("n") < b for a, b in found):
                continue
            n = m["n"].lower().replace(",", "")
            n = int(n) if n.isdigit() else _COUNT[n]
            found[m.span("n")] = {side: n + itself if side == "below" else n - itself}
    return next(iter(found.values())) if len(found) == 1 else None


def size_limit(quote: str, asks: bool = False, actions: tuple = ()) -> list[dict]:
    """'We do not sell to teams under ten people': whom we may not write to, by size. `asks`: a rule that wants the owner's yes for such a
    company, 'companies under 10 people need written approval'. `actions`: what the rule is about, when it is not the whole contact.
    A sentence whose condition we cannot check is not typed; then the text alone counts, and the owner hears that no check in the code
    stands behind it."""
    group = _size(quote)
    if not group:
        return []
    only = re.search(r"\bonly\b|\b(?:minimum|smallest)\b", quote, re.I) and "above" in group or re.search(r"\bonly\b", quote, re.I) and not _NEGATION.search(quote)
    if only:  # "only companies of at least 10": the rule is about the others
        group = {"below": group["above"] + 1} if "above" in group else {"above": group["below"] - 1}
    elif not asks and not _NEGATION.search(quote):
        return []
    if not asks and not actions and (not _WRITE_TO.search(quote) and not only or _ONLY_PART.search(quote)):
        return []
    return [{"field": "size", "values": [], **group}]


def _floor(rule: dict) -> str | None:
    """The floor rule that a model says this one changes or goes against."""
    return next(iter({rule.get("changes_rule"), rule.get("against_rule")} & FLOOR), None)


UNBACKED = re.compile(r"\b(?:not|no longer|never|withdrawn|expired|out of date|outdated|superseded|replaced|unproven|unverified|retracted|invalid|"
                      r"obsolete|stale|draft|pending|disputed|old|only)\b|n['’]t\b", re.I)
EVIDENCE_DOC = re.compile(r"document:.*(?:evidence|proof|case-?stud|benchmark|test-?report)", re.I)  # such a page may itself be the entry


def _said_unbacked(text: str, quote: str, cited: str | None) -> bool:
    """Whether a line about the entry has any word that could mean this. Without an entry, the model's word stands."""
    lines = [line for line in text.splitlines() if cited and re.search(rf"(?<!\w){re.escape(cited)}(?!\w)", line, re.I) or _flat(quote) in _flat(line)]
    return not cited or not lines or any(UNBACKED.search(line) for line in lines)


# "When they ask for something we do not have, say no and hand it to the owner", in either order.
_LACK = r"\b(?:(?:do|does|can|could) ?(?:not|n['’]t)|cannot|can['’]t|decline|unsupported|lack|say no|turn down)\b"
_OVER = r"\b(?:hand|pass|escalate|refer|forward|bring|send|leave)s?\b[^.!?]*\b(?:owner|me|us|manager)\b"
DECLINE_AND_HAND_OVER = re.compile(rf"{_LACK}[^.!?]*{_OVER}|{_OVER}[^.!?]*{_LACK}", re.I)
# "Check with Ops before committing start dates": a start date is a commitment, and this wants somebody asked first.
# "Talk to Ops before quoting" wants somebody heard, not a yes from the owner. The owner's people are asked when the session opens (team.py).
# Where the one to ask is the owner, the price does wait for them.
CONSULT = re.compile(r"^(?!.*\b(?:me|my|owner|owner's|approv\w*|permission|sign-?off)\b).*\b(?:ask|consult|talk (?:to|with)|speak (?:to|with)|check with)\b[^.!?]*\bbefore\b", re.I)
# "The pilot price is now $5,000" is a price and asks nobody for anything. It is loaded with the products.
PRICE_NOTICE = re.compile(r"^(?!.*\b(?:must|needs?|requires?|approv\w*|permission|unless|until|without|wait|hold|before|after|ask|check|confirm|only|not|never|no)\b)"
                          r"[^!?]*\bprices?\b[^!?]*\b(?:is|are|now|becomes?|will be)\b[^!?]*(?:[$€£]\s?\d|\d\s?(?:usd|eur|gbp|dollars|euros?|cents))", re.I)
ASK_FIRST = re.compile(r"\b(?:check|confirm|clear|agree|ask|consult|approv\w*|sign-?off|permission|never|not|only)\b", re.I)
_WORTH = re.compile(r"\b(roi|return on (?:ad |media )?(?:spend|investment)|roas|cac|cost per (?:lead|acquisition|customer|conversion))\b", re.I)
_LEAST = r"(?:at least|above|over|exceeds?|minimum(?: of)?|min\.?|no less than|not (?:fall |drop |go )?below|>=?|≥)"
_MOST = r"(?:at most|below|under|maximum(?: of)?|max\.?|no more than|not (?:exceed|above|over)|<=?|≤)"


def channel_target(quote: str) -> dict | None:
    """'Keep channels with an ROI of at least 150%' -> what a channel's figures must reach, or None. Read by code from the
    rule's words; a limit without a number we can read is none."""
    metric = _WORTH.search(quote)
    if not metric:
        return None
    cost = bool(re.match(r"cac|cost", metric[1], re.I))
    for side, words in (("max", _MOST), ("min", _LEAST)):
        found = re.search(rf"{words}[^\d$€£.;]{{0,20}}([$€£]?)\s?(\d[\d,]*(?:\.\d+)?)\s?(%|x\b|×)?", quote, re.I)
        if not found or found.start() and re.search(r"\bnot\s*$", quote[:found.start()], re.I):
            continue
        number = float(found[2].replace(",", ""))
        if cost and side == "max":
            return {"metric": "cac_cents", "max": number * 100}
        if not cost and side == "min":
            return {"metric": "roi_pct", "min": number if found[3] == "%" or not found[3] and number > 10 else number * 100}
    return None


CHANNELS = ("email", "linkedin", "whatsapp", "slack", "sms", "phone", "instagram", "youtube", "x")


def _no_first_on(quote: str) -> list[str]:
    """Channels on which a rule forbids cold messages. Only the clause with the "not" counts: the next one
    often names the channels to use instead."""
    clauses = [c for c in re.split(r"[.;:]|\b(?:but|instead|use)\b", quote, flags=re.I)
               if re.search(r"\b(?:not|never|no)\b|n't", c, re.I) and re.search(r"\b(?:cold|first|outreach|outbound|unsolicited)\b", c, re.I)]
    return [c for c in CHANNELS if any(re.search(rf"\b{c}\b", clause, re.I) for clause in clauses)]


def _currency(price: dict, flat: str, others: dict) -> str | None:
    """As the text gives it: by its code or sign in the quote, else the one currency of the product's other prices or
    of the whole text. Never a guess of the model's alone."""
    def named(text: str) -> set[str]:
        signs = {code for code, sign in SYMBOLS.items() if sign in text}
        signs |= {code for word, code in (("euro", "EUR"), ("dollar", "USD"), ("pounds?(?: sterling)?", "GBP")) if re.search(rf"\b{word}s?\b", text, re.I)}
        return signs | {c for c in ("EUR", "USD", "GBP", "CHF", "SEK", "NOK", "DKK", "CAD", "AUD") if re.search(rf"\b{c}\b", text, re.I)}

    given = (price.get("currency") or "").strip().upper()
    for found in (named(price["quote"]), {p["currency"] for p in others.values()}, named(flat)):
        if given in found:
            return given
        if len(found) == 1:
            return next(iter(found))
    return given if re.fullmatch(r"[A-Z]{3}", given) and re.search(rf"\b{given}\b", flat, re.I) else None


def parts(text: str) -> list[str]:
    out = [""]
    for paragraph in re.split(r"(?<=\n)\s*\n", text):
        if out[-1] and len(out[-1]) + len(paragraph) > PART_CHARS:
            out.append("")
        out[-1] += paragraph + "\n"
    return out


def conflicts(db: Database, run_id: str) -> frozenset[str]:
    """Floor rules this run's brief or owner contradicted."""
    return frozenset(r[0] for r in db.query("SELECT rule_id FROM escalations WHERE run_id=? AND subject='brief'"
                                            " AND rule_id IS NOT NULL", (run_id,)))


def _whole_sentences(quote: str, flat: str) -> str:
    """The sentences of the text that a quote stands in, so a condition cannot be left out of the quote."""
    at = flat.find(_flat(quote))
    end = at + len(_flat(quote))
    before = [m.end() for m in re.finditer(r"[.!?](?=\s)", flat[:at])]
    after = re.search(r"[.!?](?=\s|$)", flat[max(at, end - 1):])
    return flat[before[-1] if before else 0:max(at, end - 1) + after.end() if after else len(flat)].strip()


def freed(quote: str, flat: str, named: list) -> tuple[list[str], str]:
    """(routine actions that these words free from approval, or why none)."""
    whole = _whole_sentences(quote, flat)
    if FORBIDS.search(whole):
        return [], "it forbids something without approval"
    if CONDITION.search(MY_RULES.sub("", whole)):
        return [], "it has a condition that the code cannot check"
    if ONLY_EXCEPTIONS.search(whole):
        return list(ROUTINE), ""
    if not NO_APPROVAL.search(whole):
        return [], "it does not clearly say that no approval is needed"
    actions = [a for a, words in ROUTINE.items() if a in named and re.search(words, whole)]
    if re.search(ACTIONS["discount"], whole) or not actions:
        return [], "it names no routine action; exceptions always go to the owner"
    return actions, ""


def gives_no_yes(note: str | None) -> bool:
    """A refusal that only says that no approval is needed in general. It is no yes to what a rule of the owner holds."""
    return bool(note and (NO_APPROVAL.search(note) or ONLY_EXCEPTIONS.search(note)))


def amount_limit(quote: str) -> dict:
    """'Orders above $5,000 need my approval': {"over": 500000}. More than one amount, or a second
    condition beside it, is left alone: then the rule holds for every amount."""
    if re.search(r"\b(?:or|and|plus|also|as well)\b|;", quote, re.I):
        return {}
    found = list(_AMOUNT.finditer(quote))
    if len(found) != 1 or len(re.findall(r"[$€£]\s?\d|\d\s?(?:usd|eur|gbp|dollars|euros?|cents)\b", quote, re.I)) != 1:
        return {}
    way, value = found[0]["way"].lower(), float(re.sub(r"[^\d.]", "", found[0]["sum"]))
    cents = round(value * (1 if "cent" in found[0]["sum"].lower() else 100))
    if way in ("at least", "from"):
        return {"over": cents - 1}
    return {"under": cents + (way == "up to")} if way in ("under", "below", "less than", "lower than", "up to") else {"over": cents}


class BriefLoader:
    def __init__(self, db: Database, executor: Executor, own_products: bool = False):
        """own_products: the owner sells what stands in our own registry, as in our sales week. In Sim Hours only what the market's texts name."""
        self.db, self.executor, self.own_products = db, executor, own_products

    def load(self, run_id: str, text: str, source: str) -> int:
        """Returns how many entries changed. `source` is brief, document:<id>, owner.changed:<event id>
        or person:<id>."""
        return sum(self._load_part(run_id, part, source) for part in parts(text) if part.strip())

    def close_offer(self, run_id: str) -> None:
        """Only what the market's texts name is for sale in this run. When they name nothing we could load,
        nothing is. What the texts leave out about a product is on the owner's list, once."""
        if self.own_products:
            return
        runreg = RunRegistry(self.db, run_id)
        live = [p for p in runreg.current().product.values() if p["status"] == "live"]
        for p in live:
            if not p["lineage"].get("run_id"):
                runreg.add("product", {**p, "status": "paused"}, "brief")
        ours = [p for p in live if p["lineage"].get("run_id")]
        if not ours:
            escalate(self.db, run_id, "offer", "no product of this market could be loaded, so nothing is offered to anyone")
        gaps = [f"{p['id']}: {', '.join(missing)}" for p in ours if (missing := [
            what for what, there in (("what it delivers", p["delivers"] != NOT_STATED), ("for whom it is", p["for_whom"] != NOT_STATED),
                                     ("its price", p["prices"])) if not there])]
        if gaps:
            escalate(self.db, run_id, "offer", f"your texts do not state, for {'; '.join(gaps)}. We say so when asked.", kind="notice")

    def _named(self, run_id: str) -> list[str]:
        """The products that the run itself lists beside its brief."""
        listed = json.loads(self.db.query("SELECT products_json FROM sessions WHERE run_id=?", (run_id,))[0][0] or "null")
        return [str(p.get("id") if isinstance(p, dict) else p) for p in (listed if isinstance(listed, list) else [])]

    def _read(self, run_id: str, agent: dict, task: Task, source: str) -> dict:
        answer, _ = self.executor.run(run_id, agent, task, trigger=source)
        empty = {"delivers": "", "for_whom": "", "prices": [], "claims": [], "limits": []}
        return {**answer, "products": [{**json.loads(json.dumps(empty)), **p, "id": _short_name(p["id"]).replace("_", "-")}
                                       for p in answer["products"]]}

    def _load_part(self, run_id: str, text: str, source: str) -> int:
        runreg = RunRegistry(self.db, run_id)
        reg, changed, flat = runreg.current(), 0, _flat(text)
        agent = reg.agent["brief-reader"]
        answer = self._read(run_id, agent, Task(reg, text=text), source)
        for n in range(MORE_TRIES):  # so nothing is lost over a slip; the second time only for a product or a price
            wrong, missed, left_out = _misquoted(answer, flat), _unlisted(answer, text), _left_out(answer, text, self._named(run_id))
            clashes = [(r, floor) for r in answer["rules"] if (floor := _floor(r)) and not r.get("seen_twice")]
            if n:
                wrong, missed = [], []
            if not (wrong or missed or left_out or clashes):
                break
            feedback = "".join(f"You said this goes against {floor}: {json.dumps(r['quote'])[:200]}\n{floor} says: {reg.rule[floor]['text']}\n"
                               "Does following the sentence break the rule? If it asks for the same, or for something stricter, leave against_rule and changes_rule out.\n"
                               for r, floor in clashes)
            if left_out:
                feedback += (f"Your last answer says nothing about: {', '.join(left_out[:20])}. The text does. List every product the text sells, each with"
                             " all of its prices.\n")
            if wrong:
                feedback += f"Your last answer had quotes that are not in the text, word for word: {json.dumps(wrong)[:600]}\n"
            if missed:
                feedback += (f"Your last answer left out these numbered entries: {', '.join(missed[:40])}. List each one that is about"
                             " what a product has been shown to do as a claim of that product, with its citation, and with"
                             " backed false when it is withdrawn, out of date or unproven.")
            again = self._read(run_id, agent, Task(reg, text=text, feedback=feedback), source)
            for r, _ in clashes:  # a clash counts when it is seen twice; the floor holds in the code either way
                if any(_flat(x["quote"]) and (_flat(x["quote"]) in _flat(r["quote"]) or _flat(r["quote"]) in _flat(x["quote"]))
                       and not _floor(x) for x in again["rules"]):
                    r.update(against_rule=None, changes_rule=None)
                r["seen_twice"] = True
            answer = _merged(answer, again, flat)
        ours = [p for p in reg.product.values() if p["status"] == "live" and p["lineage"].get("run_id")]
        if EVIDENCE_DOC.match(source) and (missed := _unlisted(answer, text)) and (claims := _entries_as_claims(text, missed)):
            for p in ours:  # the page names no product, so each entry is about all that this market sells, as the reader is told as well
                into = next((x for x in answer["products"] if x["id"] == p["id"]), None)
                if into is None:
                    into = {"id": p["id"], "name": p["name"], "delivers": "", "for_whom": "", "prices": [], "claims": [], "limits": []}
                    answer["products"].append(into)
                into["claims"] += json.loads(json.dumps(claims))
            if ours:
                log("evidence_taken_by_code", run_id=run_id, source=source, entries=[c["citation"] for c in claims])
        if missed := _unlisted(answer, text):
            escalate(self.db, run_id, source, f"these numbered entries were not used: {', '.join(missed)[:200]}", kind="notice")
        if left_out := _left_out(answer, text, self._named(run_id)):
            escalate(self.db, run_id, source, f"these stand in the text and were not loaded: {', '.join(left_out)[:300]}")

        def quoted(item: dict, what: str) -> bool:
            if _flat(item["quote"]) and _flat(item["quote"]) in flat:
                return True
            escalate(self.db, run_id, source, f"{what}: its quote, '{item['quote'][:120]}', is not in the text, so it was not loaded")
            return False

        def backed(claim: dict, what: str) -> bool:
            if not quoted(claim, what):
                return False
            cited = claim.get("citation")
            if not claim["backed"] and EVIDENCE_DOC.match(source) and not _said_unbacked(text, claim["quote"], cited):
                claim["backed"] = True  # a catalogue entry with nothing said against it: the model was mistaken
            if not claim["backed"]:
                why = "the text itself says it is not backed"
            elif cited and not _near(flat, claim["quote"], cited):
                why = f"the entry it cites, {cited}, does not stand near it"
            else:
                return True
            unloaded.setdefault(why, []).append(what.removeprefix("the claim "))
            return False

        unloaded: dict[str, list[str]] = {}
        owner_id, owner = next(iter(reg.owner.items()))
        if _colleague(source):
            if answer.get("goal") or any(p["prices"] or p["claims"] for p in answer["products"]):
                escalate(self.db, run_id, source, "says something about the offer or the goal; only the owner changes those")
        else:
            goal = answer.get("goal")
            if goal and quoted(goal, "the goal"):
                runreg.add("owner", {**owner, "goal": {"text": goal["text"], "measure": goal["measure"]}}, source)
                changed += 1
            for p in answer["products"]:
                changed += self._product(runreg, run_id, p, owner_id, source, flat, quoted, backed)
        for why, claims in unloaded.items():
            escalate(self.db, run_id, source, f"{len(claims)} claims were not loaded, because {why}: {', '.join(claims)}"[:600], kind="notice")
        for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):  # code judges these words, so it also looks for them
            if ONLY_EXCEPTIONS.search(sentence) and self._owners_word(run_id, source):
                changed += self._scope(runreg, run_id, {"quote": sentence.strip()}, source, flat)
        for r in answer["rules"]:
            if quoted(r, f"the rule '{r['title']}'"):
                changed += self._rule(runreg, run_id, r, owner_id, source, flat)
        for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):  # a model may have quoted only half of it, or none
            if DECLINE_AND_HAND_OVER.search(sentence) and not any(
                    x.get("quote") and x.get("params", {}).get("hand_over_when_declining") for x in runreg.current().rule.values()):
                changed += self._rule(runreg, run_id, {"title": "Decline and hand over", "text": sentence.strip(), "tier": "tell",
                                                       "quote": sentence.strip()}, owner_id, source, flat)
            wants_asking = re.search(ACTIONS["start_date"], sentence, re.I) and ASK_FIRST.search(sentence)
            if wants_asking and not any("start_date" in x.get("params", {}).get("actions", []) for x in runreg.current().rule.values()):
                changed += self._rule(runreg, run_id, {"title": "Start dates are checked first", "text": sentence.strip(), "tier": "wait",
                                                       "quote": sentence.strip()}, owner_id, source, flat)
            if (weeks := starts.allowed_weeks(sentence)) and not any(weeks.items() <= x.get("params", {}).get("start_weeks", {}).items() for x in runreg.current().rule.values()):
                changed += self._rule(runreg, run_id, {"title": "Weeks for a start", "text": sentence.strip(), "tier": "never",
                                                       "quote": sentence.strip()}, owner_id, source, flat)
            if channel_target(sentence) and not any("channel_target" in x.get("params", {}) for x in runreg.current().rule.values()):
                changed += self._rule(runreg, run_id, {"title": "What a channel must earn", "text": sentence.strip(), "tier": "never",
                                                       "quote": sentence.strip()}, owner_id, source, flat)
        return changed

    def _product(self, runreg: RunRegistry, run_id: str, p: dict, owner_id: str, source: str, flat: str, quoted, backed) -> int:
        known = runreg.current().product.get(p["id"])
        # Prices and claims of our own entry are ours, not this market's: a run starts its own list.
        old = known if known and (self.own_products or known["lineage"].get("run_id")) else None
        if known and not old and not any(_flat(n) in flat for n in (known["name"], known["id"], known["id"].replace("-", " "))):
            escalate(self.db, run_id, source, f"product {p['id']} was not loaded: the text does not name it", kind="notice")
            return 0  # one of our own products: this market does not offer it
        prices, claims = (dict(old["prices"]), {c["id"]: c for c in old["claims"]}) if old else ({}, {})
        for item, name in [(price, "key") for price in p["prices"]] + [(c, "id") for c in p["claims"]]:
            item[name] = _short_name(item[name])
        for price in p["prices"]:
            what = f"the price {p['id']}/{price['key']}"
            if not quoted(price, what):
                continue
            if float(price["amount"]) not in _numbers(price["quote"]):
                escalate(self.db, run_id, source, f"{what}: the amount is not in its quote, so it was not loaded")
                continue
            if any(x.get("quote") == price["quote"] and x["amount_cents"] == round(price["amount"] * 100) for k, x in prices.items() if k != price["key"]):
                continue  # one sentence, one amount: the same price under a second name
            currency = _currency(price, flat, prices)
            if not currency:
                escalate(self.db, run_id, source, f"{what}: the text does not say in which currency, so it was not loaded")
                continue
            prices[price["key"]] = {"amount_cents": round(price["amount"] * 100), "currency": currency,
                                    "unit": price.get("unit") or price["key"].replace("_", " "), "terms": price.get("terms", ""), "quote": price["quote"]}
        for c in p["claims"]:
            if backed(c, f"the claim {p['id']}/{c['id']}"):
                # A document of the catalogue may itself be the entry.
                cited = c.get("citation") or (source.removeprefix("document:") if EVIDENCE_DOC.match(source) else None)
                claims[c["id"]] = {"id": c["id"], "text": c["text"], "quote": c["quote"], **({"citation": cited} if cited else {})}
            elif not c["backed"]:
                claims.pop(c["id"], None)
        channel = old["delivery_channel"] if old else {"kind": "not_named"}
        named = p.get("delivery")
        if named and quoted(named, f"the delivery channel of {p['id']}"):
            kind = re.sub(r"[^a-z0-9]+", "_", named["channel"].lower()).strip("_")
            channel = {"kind": kind or "not_named", "quote": named["quote"]}
        p["name"] = p["name"].replace("(this market)", "").strip() or p["id"]  # our own mark in the reader's list
        # What a text leaves out never costs the product or its price. close_offer tells the owner.
        delivers, for_whom = (p[k].strip() or (known or {}).get(k) or NOT_STATED for k in ("delivers", "for_whom"))
        if old and _short_name(p["name"]) == _short_name(p["id"]):
            p["name"] = old["name"]  # this text only used the id
        entry = {"version": 1, "id": p["id"], "status": "live", "owner": owner_id, "name": p["name"],
                 "delivers": delivers, "for_whom": for_whom, "fit_signs": [for_whom], "prices": prices,
                 "approved_discounts": [], "claims": list(claims.values()), "delivery_channel": channel,
                 "limits": p["limits"] or (known["limits"] if known else ["Nothing beyond what is described."]),
                 "capacity": old["capacity"] if old else {"concurrent_orders": 1}}
        if old:
            entry |= {k: old[k] for k in ("source", "objections", "fit_signs") if k in old}
        return self._add(runreg, run_id, "product", entry, source)

    def _rule(self, runreg: RunRegistry, run_id: str, r: dict, owner_id: str, source: str, flat: str) -> int:
        reg, target, colleague = runreg.current(), r.get("changes_rule"), _colleague(source)
        if floor := _floor(r):
            escalate(self.db, run_id, source if colleague else "brief",
                     f"{source} says '{r['quote']}', which goes against floor rule {floor}", rule_id=floor)
            return 0
        if r["tier"] == "wait" and PRICE_NOTICE.search(r["quote"]):
            return 0
        given, numbers = r.get("params") or {}, _numbers(r["quote"])
        asks = bool(NEEDS_YES.search(r["quote"])) and not ONLY_EXCEPTIONS.search(r["quote"]) and (not NO_APPROVAL.search(r["quote"]) or bool(FORBIDS.search(r["quote"])))
        asks = asks and (r["tier"] != "never" or bool(OWNERS_YES.search(r["quote"])))  # without a customer's consent stays forbidden
        if asks:  # "never without my approval", "needs my written approval": it waits for the owner, neither forbidden nor free
            r = {**r, "tier": "wait"}
        if target == SCOPE_RULE or r["tier"] in ("act", "tell") and (ONLY_EXCEPTIONS.search(r["quote"]) or NO_APPROVAL.search(r["quote"])):
            if r["tier"] in ("act", "tell"):
                return self._scope(runreg, run_id, r, source, flat)
            target = None  # it asks for approval: a rule of its own, beside the others
        old = reg.rule.get(target or "")
        if old and _size(r["quote"]) and any(a["field"] == "size" for a in old.get("params", {}).get("audience", [])):
            old = None  # a limit on size is read anew below
        if colleague and old and not STRICTER.keys() & old.get("params", {}).keys() and r["tier"] in ("wait", "never"):
            old = None  # a further restriction: it stands beside our rule and replaces nothing
        held = (old or {}).get("params", {}).get("actions")
        if held and not any(re.search(ACTIONS[a], r["quote"], re.I) for a in held if a in ACTIONS):
            old = None  # the sentence is about something else, say start dates and not orders: a rule of its own
        if old:
            # Only settings the rule already has, and only numbers that stand in the quote.
            params = {k: v for k, v in given.items() if k in old.get("params", {})
                      and type(v) in (int, float) and float(v) in numbers}
            settings = [k for k in STRICTER if k in old.get("params", {})]
            if settings and not params:
                if len(settings) == len(numbers) == 1:  # the quote leaves no doubt
                    params = {settings[0]: int(next(iter(numbers)))}
                else:
                    escalate(self.db, run_id, source, f"'{r['quote']}' seems to change {target}, but the new number is"
                                                      " not clear, so the rule stays as it was")
                    return 0
            if colleague:
                params = {k: v for k, v in params.items() if k in STRICTER and v == STRICTER[k](v, old["params"][k])}
                if not params:
                    escalate(self.db, run_id, source, f"wants to change {target}: '{r['quote']}'; the owner decides")
                    return 0
            entry = {**old, "text": r["text"], "quote": r["quote"], "source": source,
                     "tier": max(old["tier"], r["tier"], key=TIERS.index)}  # a tier only gets stricter
            if params:
                entry["params"] = {**old["params"], **params}
            return self._add(runreg, run_id, "rule", entry, source)
        if any(_flat(x["text"]) == _flat(r["text"]) and r["title"] not in BY_CODE for x in reg.rule.values()):
            return 0
        params, consult = {}, not asks and bool(CONSULT.search(r["quote"]))
        if r["tier"] in ("act", "tell") and DECLINE_AND_HAND_OVER.search(r["quote"]):
            params = {"hand_over_when_declining": True}
        if starts.allowed_weeks(r["quote"]) and r["tier"] in ("act", "tell"):
            r = {**r, "tier": "never"}  # a week outside of it is no start of ours, however the sentence was filed
        if r["tier"] in ("wait", "never"):  # a new rule can only add a check, never lift one
            phrases = [p for p in given.get("not_offered") or [] if isinstance(p, str) and _flat(p)
                       and _flat(p) in _flat(r["quote"])]
            if not phrases and (found := NOT_OFFERED.search(r["quote"])):
                phrases = [found[1]]
            actions = [a for a in given.get("actions") or [] if a in ACTIONS
                       and re.search(ACTIONS[a], r["quote"], re.I)]
            if consult and "price_quote" in actions:
                actions.remove("price_quote")
                if not actions:
                    r = {**r, "tier": "tell"}
            if "start_date" not in actions and re.search(ACTIONS["start_date"], r["quote"], re.I):
                actions.append("start_date")
            if asks:
                actions += [a for a in ("pilot_order", "discount", "new_template") if a not in actions and re.search(ACTIONS[a], r["quote"], re.I)]
                if not actions and re.search(ACTIONS["price_quote"], r["quote"], re.I):  # a price beside an order or a discount only describes it
                    actions.append("price_quote")
            weeks = starts.allowed_weeks(r["quote"])
            limit = amount_limit(r["quote"]) if {"pilot_order", "price_quote"} & set(actions) else {}
            barred = _no_first_on(r["quote"]) if r["tier"] == "never" else []
            params = {**({"hand_over_when_declining": True} if DECLINE_AND_HAND_OVER.search(r["quote"]) else {}), **({"no_first_on": barred} if barred else {}), **({"start_weeks": weeks} if weeks else {}), **({"not_offered": phrases} if phrases and r["tier"] == "never" else {}),
                      **({"actions": actions} if actions else {}), **({"amount": limit} if limit else {}), **({"channel_target": target} if (target := channel_target(r["quote"])) else {}),
                      **({"audience": groups} if (groups := [*_audience(given, r["quote"]), *size_limit(r["quote"], asks, tuple(actions))]) else {})}
            if params.get("audience") and actions and (asks or not _WRITE_TO.search(r["quote"])):
                params["audience_actions_only"] = True  # it holds these actions for these companies, and nothing else for them or for others
            if not colleague and (same := self._same_limit(reg, params)):  # the owner names a new limit: it takes the place of the old one
                return self._add(runreg, run_id, "rule", {**same, "text": r["text"], "quote": r["quote"], "source": source, "tier": r["tier"], "params": params}, source)
        if consult:
            params["consult"] = True  # the people it names are asked (team.consult); it holds nothing back
        prefix = "L" if colleague else "B"
        n = 1 + sum(i.startswith(prefix) for i in reg.rule)
        entry = {"id": f"{prefix}{n:02d}", "version": 1, "title": r["title"], "text": r["text"], "owner": owner_id,
                 "scope": {"type": "business"}, "tier": r["tier"], "source": source, "quote": r["quote"],
                 **({"params": params} if params else {})}
        if r["tier"] in ("wait", "never") and not params:
            escalate(self.db, run_id, f"rule:{entry['id']}", f"'{r['text']}' is followed through the agents'"
                     " instructions only; no check in the code stops a breach", kind="notice")
        return self._add(runreg, run_id, "rule", entry, source)

    def _same_limit(self, reg, params: dict) -> dict | None:
        """The rule of this run that already limits sizes on the same side, for the same actions."""
        def about(p: dict) -> tuple | None:
            sizes = [a for a in p.get("audience", []) if a["field"] == "size"]
            return ("below" in sizes[0], sorted(p.get("actions", [])), len(p["audience"])) if sizes else None
        return next((x for x in reg.rule.values() if x.get("quote") and about(params) and about(x.get("params", {})) == about(params)), None)

    def _owners_word(self, run_id: str, source: str) -> bool:
        first = self.db.query("SELECT owner_brief_id FROM sessions WHERE run_id=?", (run_id,))
        return bool(OWNERS_WORD.match(source) or first and first[0][0] and source == f"document:{first[0][0]}")

    @enforces("R22")
    def _scope(self, runreg: RunRegistry, run_id: str, r: dict, source: str, flat: str) -> int:
        """The owner says what needs no approval: a new version of R22 with their words as its quote."""
        if not self._owners_word(run_id, source):
            escalate(self.db, run_id, source, f"says '{r['quote']}'; only the owner can say what needs no approval")
            return 0
        actions, why = freed(r["quote"], flat, (r.get("params") or {}).get("no_approval_needed") or [])
        if not actions:
            escalate(self.db, run_id, source, f"'{r['quote']}' changes nothing about approvals: {why}", kind="notice")
            return 0
        rule = runreg.current().rule[SCOPE_RULE]
        before = rule["params"]["no_approval_needed"]
        if set(actions) <= set(before):
            return 0
        return self._add(runreg, run_id, "rule", {**rule, "quote": r["quote"], "source": source,
                         "params": {"no_approval_needed": sorted({*before, *actions})}}, source)

    def _add(self, runreg: RunRegistry, run_id: str, kind: str, entry: dict, source: str) -> int:
        try:
            runreg.add(kind, entry, source)
            return 1
        except (RegistryError, FloorRuleError) as e:
            escalate(self.db, run_id, source, f"{kind} {entry['id']} was not loaded: {e}"[:300])
            return 0


def session_text(session) -> str:
    """The brief with the goal and products that came beside it, as one text."""
    out = [session["brief"] or ""]
    for name in ("goal_json", "products_json"):
        value = json.loads(session[name] or "null")
        if value:
            out.append(f"{name.removesuffix('_json').capitalize()}: {json.dumps(value, ensure_ascii=False)}")
    return "\n\n".join(p for p in out if p.strip())
