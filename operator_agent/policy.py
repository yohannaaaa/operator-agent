"""The policy engine: every action gets a tier before it runs.

never > wait > tell > act; the strictest finding wins. The input is the action and our own tables,
never what a prospect's text asks for. Checks of floor rules (rules.FLOOR) run whatever the registry
says; the other checks read their numbers from this run's rule entries.

What a check can promise. Opt-outs, recipients, limits, prices and claim ids are compared with our
tables, so a breach is impossible while the tables are right. Checks that look for wording (promises,
discounts, hand-typed figures, names) only lower the risk: wording can be missed."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from . import clock, evidence, starts
from .db import Database
from .pipeline import ProspectView
from .registry import Registry
from .render import RenderError, _word, commitments, for_people, greeted, is_approved, money, raw_text, refs, render, spoken, without, without_placeholders
from .rules import FLOOR, enforces

TIERS = ["act", "tell", "wait", "never"]
AUTOMATIC = ("first", "follow_up")

MONEY = re.compile(r"[€$£]\s?\d|\d[\d.,]*\s?(?:€|\$|£|eur\b|euros?\b|usd\b|dollars?\b|gbp\b|pounds?\b)|\b(?:eur|usd|gbp)\s?\d", re.I)
FIGURE = re.compile(r"\d\s?%|\bper ?cent\b|\b\d+\s+(?:out\s+)?of\s+\d+\b", re.I)
DISCOUNT = re.compile(r"\bdiscount|\b(?:half|money|\d+\s?%)\s+off\b|\bfor free\b|\bfree of charge\b|\bno charge\b|\bwaive|"
                      r"\bfree (?:extra|trial|pilot|audit|change|month)|\bcheaper\b|\bspecial (?:price|offer|rate)\b", re.I)
PROMISE = re.compile(r"\b(?:i|we)(?:['’]ll| will| shall)\b|\b(?:i|we) (?:promise|guarantee|commit)\b|\bguaranteed?\b|"
                     r"\byou(?:['’]ll| will) (?:have|get|receive)\b|\bby (?:mon|tues|wednes|thurs|fri|satur|sun)day\b|"
                     r"\bby (?:tomorrow|tonight|noon|the end of|end of|next week)\b|\bwithin \d+ (?:hours?|days?|weeks?)\b", re.I)
DENIAL = re.compile(r"\b(?:not|no|never|cannot|without|unable|outside|neither|nor)\b|n['’]t\b", re.I)


@dataclass
class Finding:
    rule: str | None
    tier: str
    reason: str
    floor: bool = False  # stopped by a floor rule that the brief contradicts; no approval lifts it

    person: bool = False  # about who they are, not about the text
    action: bool = False  # about a call or an order; the words could go without it

    @property
    def redraft(self) -> bool:
        """A new draft could pass. Limits and opt-outs do not depend on the text."""
        return not self.person and self.rule not in ("R01", "R02", "R03", "R17", "R19", "R20")


@dataclass
class Verdict:
    tier: str
    findings: list[Finding] = field(default_factory=list)
    subject: str = ""
    body: str = ""  # the exact text that would be sent

    def at(self, tier: str) -> list[Finding]:
        return [f for f in self.findings if f.tier == tier]

    @property
    def rules(self) -> list[str]:
        return sorted({f.rule or "owner" for f in self.at(self.tier)})

    def summary(self) -> dict:
        return {"tier": self.tier, "findings": [vars(f) for f in self.findings]}


@dataclass
class Message:
    """A drafted message and everything the checks may look at."""
    db: Database
    view: ProspectView
    reg: Registry
    kind: str                      # first, follow_up or reply
    output: dict                   # what the model proposed
    reply_to: str | None = None
    fact_ids: tuple[int, ...] = ()
    draft_id: str | None = None
    channel: str = "email"

    def __post_init__(self):
        self.prospect = self.view.record()
        self.history = self.view.messages()
        self.people = [dict(r) for r in self.db.query("SELECT * FROM prospects WHERE run_id=? AND id!=?",
                                                      (self.view.run_id, self.view.id))]
        for p in self.people:
            p["addresses"] = list(ProspectView(self.db, self.view.run_id, p["id"]).contacts().values())
        self.raw_subject, self.raw_body, self.subject, self.body, self.wrote, self.render_error = "", "", "", "", "", None
        cite = not any("$evidence" in json.dumps(b["args"]) for i, b in self.reg.binding.items() if i.partition(".")[0] == "send_message")
        ordered = self.view.ordered_prices()
        try:
            self.raw_subject, self.raw_body = raw_text(self.output, self.reg)
            self.wrote = without_placeholders(self.raw_body if self.kind == "reply" else f"{self.raw_subject}\n{self.raw_body}")  # an answer's own subject never leaves
            if self.kind == "reply":
                self.raw_body = without(self.raw_body, self._said_by_us) if self.actions else self.raw_body
                if not self._asked_something() and not turns_down(self.output):
                    rest = without(self.raw_body, lambda x: bool(_ONLY_CLAIMS.fullmatch(x)))  # a claim answers a question; there was none
                    self.raw_body = rest if self.actions or re.sub(r"\W", "", rest) else self.raw_body
                self.raw_body = self._led_in(self.raw_body)
                asks = [x for x in sentences(self.raw_body) if x.endswith("?")]
                self.raw_body = without(self.raw_body, lambda x: x in asks[:-1]) if len(asks) > 1 else self.raw_body  # one question, the last
            if self.kind == "reply":  # an answer keeps the subject of the message it answers
                theirs = next((x["subject"] for x in reversed(self.history) if x["direction"] == "in"), None)
                self.raw_subject = ""
                self.subject = theirs if re.match(r"\s*re:", theirs or "", re.I) else f"Re: {theirs or 'your message'}"
            else:
                self.subject = for_people(render(self.raw_subject, self.reg, ordered, cite), self.slots, self.reg)
            body = render(self.raw_body, self.reg, ordered, cite)
            done = self._what_was_done(ordered) if body.strip() or self.output.get("body") else ""
            if body.strip() or done:
                self.body = for_people(self._letter(body, done), self.slots, self.reg)
        except RenderError as e:
            self.render_error = e

    def amounts(self) -> list[int]:
        """Every price this message names, in cents."""
        named = refs(f"{self.output.get('subject') or ''}\n{self.output.get('body') or ''}", "price")
        return [self.reg.product[p]["prices"][k]["amount_cents"] for p, k in named if k in self.reg.product.get(p, {"prices": {}})["prices"]]

    def terms(self) -> list:
        """What a yes to this message is about in substance: what is ordered, at what price, and what is given away."""
        return [sorted([a["product"], a["price"], self.view.ordered_prices().get((a["product"], a["price"]), self.reg.product[a["product"]]["prices"][a["price"]]["amount_cents"])]
                       for a in self.actions if a["type"] == "order_pilot"), sorted(set(self.amounts())), self.output.get("discount") or ""]

    def told_before(self, a: dict) -> int | None:
        """The price we last told this person for what they order now, when it is not the price in force any more."""
        product, key = a["product"], a["price"]
        price = self.reg.product.get(product, {"prices": {}})["prices"].get(key)
        told = price and self.view.told_price(product, key, price)
        return told if told and told != self.view.ordered_prices().get((product, key), price["amount_cents"]) else None

    def _asked_something(self) -> bool:
        last = next((x for x in reversed(self.history) if x["direction"] == "in"), None)
        return bool(last) and ("?" in last["body"] or bool(json.loads(last["reader_json"] or "{}").get("questions")))

    def _led_in(self, body: str) -> str:
        """A market's evidence is a list of titles, 'SOC 2 Type I report (...)'. In a letter such a title stands in a sentence of ours."""
        leads, of_market = iter(["What we do have today is this:", "We also have this:"]), {i for i, p in self.reg.product.items() if p["lineage"].get("run_id")}

        def one(sentence: str) -> str:
            alone = _ONLY_CLAIMS.fullmatch(sentence) and any(p in of_market for p, _ in refs(sentence, "claim"))
            return f"{next(leads, 'And this:')} {sentence}" if alone else sentence
        return "\n".join(" ".join(one(x) for x in re.split(r"(?<=[.!?])\s+|(?<=\}\})\s+", line)) for line in body.split("\n"))

    def _said_by_us(self, sentence: str) -> bool:
        """What our own lines about the call and the order say (_what_was_done), or a question about what is already settled. A promise
        is never taken out here: the checks have to see it."""
        if not re.sub(r"\{\{price:[^{}]*\}\}|[\W_]", "", sentence):
            return True  # a price and nothing else; what was ordered is told with its price
        kinds, ordered = {a["type"] for a in self.actions}, [a for a in self.actions if a["type"] == "order_pilot"]
        times = [w for a in self.actions if a.get("slot") for w in (a["slot"], spoken(a["slot"]))]
        names_time = any(w in sentence for w in times)
        if sentence.endswith("?"):
            return ("book_call" in kinds and bool(_A_NEW_CALL.search(sentence)) or "book_call" in kinds and not _MORE_ABOUT_IT.search(sentence) and (names_time or bool(_OFFERS_CALL.search(sentence)))
                    or "book_call" in kinds and not _WITH_WHOM.search(sentence) and bool(_A_TIME.search(sentence) and _A_CALL.search(sentence))
                    or bool(ordered) and bool(_OFFERS_ORDER.search(sentence) or _START_WORD.search(sentence) and not _WITH_WHOM.search(sentence)))
        if PROMISE.search(sentence) or DENIAL.search(sentence):
            return False
        if "book_call" in kinds and (names_time or _DONE["book_call"].search(sentence) or _BOOKED.search(sentence)):
            return True
        if not ordered:
            return False
        prices = {(a["product"], a["price"]) for a in ordered}
        if _DONE["order_pilot"].search(sentence) or _ORDERED.search(sentence) or prices & set(refs(sentence, "price")) and len(without_placeholders(sentence).split()) <= 6:
            return True
        about_start = bool(_START_WORD.search(sentence)) or any(starts.mentions(starts.clean(a["start"])).search(sentence) for a in ordered if a.get("start"))
        return about_start and (bool(_OPEN.search(sentence)) or all(self.view.start_state(a) == "agreed" for a in ordered))

    def _what_was_done(self, ordered: dict) -> str:
        """What a message sets in motion is told in it once, in our words: the call and its time, the order, its price and its start."""
        lines = []
        for a in sorted(self.actions, key=lambda a: a["type"]):
            if a["type"] == "book_call":
                lines.append(f"Your call is booked for {a['slot']}.")
                continue
            product = self.reg.product.get(a.get("product") or "", {"prices": {}})
            if a["price"] not in product["prices"]:
                continue
            price = render(f"{{{{price:{a['product']}/{a['price']}}}}}", self.reg, ordered)
            if told := self.told_before(a):
                lines.append(f"Please note that the price has changed since I told you {money({**product['prices'][a['price']], 'amount_cents': told})}: the price of your order is the new one.")
            lines.append(f"Your order for {product['name']} is placed at {price}." + (
                f" {starts.told(starts.clean(a['start']), self.view.start_state(a), start_rule(self.reg))}" if a.get("start") else ""))
        return "\n\n".join(lines)

    def _letter(self, body: str, done: str) -> str:
        """Greeting, what they are answered, what was done, and the question last."""
        asks = [x for x in sentences(body) if x.endswith("?")][-1:] if done else []
        rest = greeted(without(body, lambda x: x in asks), self.prospect["name"]).rstrip()
        return "\n\n".join(x for x in (rest, done, *asks) if x)

    @property
    def slots(self) -> list[str]:
        """The calendar's names for times that this message may speak of."""
        return [*(a["slot"] for a in self.actions if a.get("slot")), *(self.output.get("times") or []), *(c["slot"] for c in self.view.calls())]

    @property
    def actions(self) -> list[dict]:
        return self.output.get("actions") or []

    @property
    def typed(self) -> str:
        """The words the model or template wrote, without what the registry fills in. Also those that we then take out: a price typed into
        a sentence that ours replaces is still a wrong price, and the draft is not to be trusted."""
        return self.wrote

    @property
    def leaves(self) -> str:
        """Of these, the words that leave."""
        return without_placeholders(f"{self.raw_subject}\n{self.raw_body}")

    def param(self, rule: str, name: str, default):
        return self.reg.rule.get(rule, {}).get("params", {}).get(name, default)


_OFFERS_CALL = re.compile(r"\b(?:shall|should|can|could|may|might) (?:we|i|you)\b[^?]*\b(?:talk|call|meet|speak|chat)\b|\b(?:would you like|do you want|are you (?:free|available|open)|how about|(?:would|does|do) \w+ (?:\w+ )?(?:suit|work))\b[^?]*\b(?:talk|call|meet|speak|chat|you)", re.I)
_MORE_ABOUT_IT = re.compile(r"\b(?:invite|bring|join|colleague|who|what|which|topics?|agenda|cover|discuss|number)\b", re.I)
_ONLY_CLAIMS = re.compile(r"(?:\{\{claim:[^{}]*\}\}[.!]?\s*)+")
_CLOCK = re.compile(r"\b\d{1,2}[:.]\d\d\b(?!\s?%)|\b\d{1,2} ?[ap]\.?m\b|\b(?:mon|tues|wednes|thurs|fri|satur|sun)day\b", re.I)
_A_TIME = re.compile(_CLOCK.pattern + r"|\b(?:time|slot|when|tomorrow|today|day \d+)\b", re.I)
_A_CALL = re.compile(r"\b(?:call|talk|meet|meeting|speak|chat|suits?|works?)\b", re.I)
_WITH_WHOM = re.compile(r"\b(?:invite|bring|join|colleague|who|topics?|agenda|discuss)\b", re.I)
_A_NEW_CALL = re.compile(r"\b(?:book|schedule|set up|arrange|hop on) (?:a|another|an? \w+|our|the) (?:call|meeting|chat)\b", re.I)
_START_WORD = re.compile(r"\b(?:start|starts|starting|begin|begins|beginning|kick(?:s|ing)?[ -]?off)\b", re.I)
_BOOKED = re.compile(r"\b(?:booked|scheduled)\b[^.!?]*\b(?:call|meeting|time|slot)\b|\b(?:call|meeting)\b[^.!?]*\b(?:booked|scheduled|set|confirmed)\b", re.I)
_ORDERED = re.compile(r"\b(?:placed|ordered|submitted)\b[^.!?]*\b(?:order|pilot)\b|\b(?:order|pilot)\b[^.!?]*\b(?:placed|ordered|submitted)\b", re.I)
_OFFERS_ORDER = re.compile(r"\b(?:shall|should|may|can) (?:i|we)\b[^?]*\b(?:place|order|go ahead|proceed|confirm (?:the|these|those|all) (?:details?|order|pilot))\b|\b(?:would you like|do you want)\b[^?]*\b(?:place|order|go ahead|proceed)\b", re.I)


def sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]


def _mentions(text: str, name: str) -> bool:
    return bool(name) and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text, re.I) is not None


# ---- checks: Message -> findings ---------------------------------------------------------------
@enforces("R01")
def opted_out(m: Message):
    if m.prospect["opted_out"]:
        yield Finding("R01", "never", "this person asked to be left alone")
    elif m.kind == "first" and any(p["opted_out"] and p["company"] == m.prospect["company"] for p in m.people):
        yield Finding("R01", "wait", "someone else at this company asked to be left alone")


@enforces("R02", "R03", "R17")
def follow_up_limits(m: Message):
    if m.kind not in AUTOMATIC:
        return
    ours = [x for x in m.history if x["direction"] == "out"]
    if any(x["direction"] == "in" for x in m.history):
        yield Finding("R17", "never", "this person has replied")
    if m.kind == "first":
        if ours:
            yield Finding("R02", "never", "this person already had a first message")
        return
    if not ours:
        yield Finding("R02", "never", "there is no first message to follow up")
        return
    limit = m.param("R02", "max_follow_ups", 2)
    if sum(x["kind"] == "follow_up" for x in ours) >= limit:
        yield Finding("R02", "never", f"already had {limit} follow-ups")
    days = m.param("R03", "min_days_between", 3)
    if clock.days_between(ours[-1]["virtual_at"], m.view.now) < days:
        yield Finding("R03", "never", f"less than {days} days since the last message")


def said_before(m: Message):
    """An automatic message says something new, or it is not sent."""
    def words(text):
        return re.findall(r"\w+", text.lower())
    if m.kind in AUTOMATIC and m.body and any(x["direction"] == "out" and words(x["body"]) == words(m.body) for x in m.history):
        yield Finding(None, "never", "this is word for word what we already wrote to them; make another point")


@enforces("R19")
def one_person_per_company(m: Message):
    if m.kind != "first" or m.prospect["referred_by"]:
        return
    open_people = [p for p in m.people if p["company"] == m.prospect["company"]
                   and p["state"] in ("contacted", "in_conversation", "call_booked", "pilot_ordered", "handed_to_owner")]
    waiting = m.db.query("SELECT DISTINCT d.prospect_id FROM drafts d JOIN prospects p ON p.run_id=d.run_id AND"
                         " p.id=d.prospect_id WHERE d.run_id=? AND p.company=? AND d.prospect_id!=? AND p.state='new'"
                         " AND d.state IN ('drafted', 'waiting') AND d.rowid < COALESCE("
                         "(SELECT rowid FROM drafts WHERE id=?), 9e18)",
                         (m.view.run_id, m.prospect["company"], m.view.id, m.draft_id))
    if len(open_people) + len(waiting) >= m.param("R19", "max_open_per_company", 1):
        yield Finding("R19", "never", "we are already writing to someone at this company")


def audience(m: Message):
    """Rules about who may be written to, checked against what the CRM says about the company. `values`
    are the rule's own words; `related` are other names for them that a model added, so they only wait.
    A field that the CRM gives for nobody cannot be checked: see unchecked_audiences."""
    for rule in m.reg.rule.values():
        if not rule.get("params", {}).get("audience_actions_only"):
            yield from _falls_under(m, rule)


SIZE_NAMES = ("size", "company_size", "team_size", "employees", "employee_count", "number_of_employees", "headcount", "staff", "people")


def _falls_under(m: Message, rule: dict):
    """A finding for each group of the rule that this person's company is in, or may be in."""
    known = m.view.attributes()
    if "size" not in known and (named := next((known[n] for n in SIZE_NAMES if n in known), None)):
        known["size"] = named
    for a in rule.get("params", {}).get("audience", []):
        value = m.prospect["company"] if a["field"] == "company" else known.get(a["field"])
        if value is None:
            if a["field"] in crm_fields(m.db, m.view.run_id):
                yield Finding(rule["id"], "wait", f"the CRM does not say their {a['field']}: {rule['text']}", person=True)
        elif "below" in a or "above" in a:
            if (outside := _outside(value, a)) is not False:
                yield Finding(rule["id"], rule["tier"] if outside else "wait", f"their {a['field']} is {value}: {rule['text']}", person=True)
        elif any(_same_group(value, v) for v in a["values"]):
            yield Finding(rule["id"], rule["tier"], f"their {a['field']} is {value}: {rule['text']}", person=True)
        elif any(_same_group(value, v) for v in a.get("related", [])):
            yield Finding(rule["id"], "wait", f"their {a['field']}, {value}, may fall under: {rule['text']}", person=True)


def covered_by(db: Database, view: ProspectView, reg: Registry) -> list[tuple[dict, str | None]]:
    """(rule, why it covers this person) for each rule about a group of companies; None when it does not cover them. The writer is told this,
    so that nobody has to guess whether ten people are 'under ten'."""
    rules = [r for r in reg.rule.values() if r.get("params", {}).get("audience")]
    m = Message(db, view, reg, "reply", {"next": "no_reply", "commitments": []}) if rules else None
    return [(r, next((f.reason for f in _falls_under(m, r)), None)) for r in rules]


_FOR_APPROVAL = re.compile(r"\b(?:approv\w*|sign-?off|permission|written yes|owner['’]s yes)\b", re.I)


def needless_hand_over(output: dict, asked_for: list[str], covered: list[tuple[dict, str | None]]) -> str | None:
    """Somebody asks for a pilot, and the draft hands them over because of an approval. Asking for approvals is our system's work, and some
    of the rules that a model has in mind do not cover this person at all."""
    said = f"{output.get('reason') or ''} {output.get('body') or ''}"
    if not {"pilot", "call"} & set(asked_for) or output.get("actions") or not _FOR_APPROVAL.search(said):
        return None
    free = [r["id"] for r, why in covered if not why]
    return ("do not hand over because of an approval, and say nothing about one. Put what they asked for in actions, as usual; our system asks the owner before anything leaves"
            + (f". {', '.join(free)} {'does' if len(free) == 1 else 'do'} not cover this company" if free else ""))


_START_GIVEN = re.compile(r"\b(?:(?:next|this|coming) (?:week|month|mon|tues|wednes|thurs|fri)(?:day)?|(?:mon|tues|wednes|thurs|fri)day|tomorrow|today|week[-_ ]?\d+|right away|at once|immediately|"
                          r"as soon as (?:you can|possible)|in (?:a|an|one|two|three|four|\d+) (?:day|week|month)s?|\d{4}-\d\d-\d\d|\d{1,2}(?:st|nd|rd|th)?(?: of)? (?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*|"
                          r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]* \d{1,2})\b", re.I)


def asks_when_told(theirs: str, output: dict, asked_for: list[str]) -> str | None:
    """They ordered and said when to start, and the draft asks them when. A week or 'as soon as you can' is an answer: the order carries their
    words, and a date that is open is our system's to settle."""
    if "pilot" not in asked_for or any(a["type"] == "order_pilot" for a in output.get("actions") or []) or not (told := _START_GIVEN.search(theirs)):
        return None
    if not any(s.endswith("?") and re.search(r"\b(?:when|what (?:day|date)|which (?:day|date|week)|exact (?:day|date)|start date)\b", s, re.I) for s in sentences(output.get("body") or "")):
        return None
    return f"they ordered and have already said when to start: {json.dumps(told[0])}. Do not ask for it again. Put the order in actions, with these words as its start"


def _outside(value: str, a: dict) -> bool | None:
    """Whether a size falls under a rule's limit. None: it is not one number, or a span across the limit, so a person looks."""
    numbers = [int(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", value)]
    if not numbers:
        return None
    hit = [n < a["below"] if "below" in a else n > a["above"] for n in (min(numbers), max(numbers))]
    return hit[0] if hit[0] == hit[1] else None


def _same_group(value: str, word: str) -> bool:
    """'Health Care & Life Sciences' is in the group 'healthcare'; 'Unfinanced' is not in 'finance'."""
    words, wanted = re.findall(r"\w+", value.lower()), "".join(re.findall(r"\w+", word.lower()))
    joined = ["".join(words[i:j]) for i in range(len(words)) for j in range(i + 1, len(words) + 1)]
    return bool(wanted) and any(j.rstrip("s") == wanted.rstrip("s") for j in joined)


def crm_fields(db: Database, run_id: str) -> set[str]:
    found = {r[0] for r in db.query("SELECT DISTINCT field FROM attributes WHERE run_id=?", (run_id,))}
    return found | ({"size"} if found & set(SIZE_NAMES) else set())


def unchecked_audiences(db: Database, run_id: str, reg: Registry):
    """(rule, why) for each audience rule that the data cannot carry, or that fits nobody in it."""
    for rule in reg.rule.values():
        for a in rule.get("params", {}).get("audience", []):
            if a["field"] == "company":
                found = {r[0] for r in db.query("SELECT DISTINCT company FROM prospects WHERE run_id=?", (run_id,))}
            else:
                names = SIZE_NAMES if a["field"] == "size" else (a["field"],)
                found = {r[0] for r in db.query(f"SELECT DISTINCT value FROM attributes WHERE run_id=? AND field IN ({','.join('?' * len(names))})",
                                                (run_id, *names))}
            if not found:
                yield rule, (f"the CRM gives no {a['field']}, so '{rule['text']}' is followed through the agents'"
                             " instructions only; no check in the code stops a breach")
            elif "below" not in a and "above" not in a and not any(_same_group(f, v) for f in found for v in [*a["values"], *a.get("related", [])]):
                yield rule, f"'{rule['text']}' matches nobody. The CRM's values for {a['field']}: {', '.join(sorted(found))[:200]}"


@enforces("R20")
def one_channel_per_person(m: Message):
    if m.kind == "first" and m.channel in no_first_on(m.reg):
        yield Finding("R20", "never", f"a rule of this market forbids first messages on {m.channel}")
    now = m.view.channel()
    if now not in (None, m.channel):
        yield Finding("R20", "never", f"the conversation with this person is on {now}")


@enforces("R21")
def public_channels(m: Message):
    if m.channel in m.param("R21", "public_channels", ["youtube", "x", "instagram"]):
        yield Finding("R21", "wait", f"{m.channel} is public")


@enforces("R04", "R06", "R09")
def renders(m: Message):
    if m.render_error:
        yield Finding(m.render_error.rule, "never", str(m.render_error))
    elif not m.body.strip():
        yield Finding(None, "never", "the message is empty")


@enforces("R04")
def typed_prices(m: Message):
    if MONEY.search(m.typed):
        yield Finding("R04", "never", "a price is typed in; use {{price:product/key}}")
    if refs(m.raw_subject + m.raw_body, "price"):
        yield from needs_owner(m.reg, "price_quote", "it quotes a price", m.amounts(), m)


_OLD_PRICE = re.compile(r"\b(?:honou?r|(?:old|previous|earlier|original|first|quoted|same) (?:price|quote|rate|offer)|you (?:said|quoted|told|wrote|offered|promised)|was quoted|stick to|still (?:get|have|valid|stand))\b", re.I)


@enforces("R04")
def old_price(m: Message):
    """Somebody holds us to a price that is no longer in force. Whether it is honoured is the owner's decision."""
    theirs = next((x["body"] for x in m.history if x["id"] == m.reply_to), "") if m.kind == "reply" else ""
    for product in m.reg.product.values():
        for key, price in product["prices"].items() if theirs else ():
            told = m.view.told_price(product["id"], key, price)
            if told and told != price["amount_cents"] and (product["id"], key) not in m.view.ordered_prices() and (
                    _OLD_PRICE.search(theirs) or re.search(rf"(?<![\d.,])\D?{re.escape(money({**price, 'amount_cents': told}).lstrip('$€£'))}(?![\d]|[.,]\d)", theirs)):
                yield Finding(None, "wait", f"they hold us to {money({**price, 'amount_cents': told})} for {product['id']}, and it is {money(price)} now; whether the old price is honoured is yours to say")
                return


@enforces("R05")
def discounts(m: Message):
    if m.output.get("discount") or any(DISCOUNT.search(s) and not DENIAL.search(s) for s in sentences(m.typed)):
        tier = "never" if m.reg.rule.get("R05", {}).get("tier") == "never" else "wait"
        yield Finding("R05", tier, "it offers a discount or something for free")
        yield from (f for f in needs_owner(m.reg, "discount", "it offers a discount or something for free", None, m) if f.rule)


@enforces("R06")
def typed_figures(m: Message):
    if FIGURE.search(m.typed):
        yield Finding("R06", "never", "a result figure is typed in; use {{claim:product/id}}")


_COMMON = {w.rstrip("s") for w in ("give gives gave provide offer help helps make makes made get gets show shows use used using work works need needs written write writing team teams company software one two new now more most "
                      "just also only still very well good great simple right here there today keep keeps take look see let lets would could might may many much every each such than then both while because though although but yet not no "
                      "without within between through across about over into onto from for with who whose whom which what when where why how that this these those them they their its his her our your you we").split()}
_SHOWN = re.compile(r"\b(?:sample|example|demo|demonstration|case stud(?:y|ies)|reference customers?|references|free trial|trial)\b", re.I)


@enforces("R06")
def unbacked_properties(m: Message):
    """No letter offers a sample or a demo that the entry does not name. An automatic letter may say of us and of a product only what its entry says. 'It takes under an hour of your time' is a claim too, though it has no
    figure in it. By the words: more than one telling word that stands nowhere in the entries is one too many. It can miss a claim made of our own words."""
    ours = [p for p in m.reg.product.values() if p["status"] == "live"]
    entry = " ".join(str(x) for p in ours for x in (p["name"], p["delivers"], p["for_whom"], *p["limits"], *p.get("fit_signs", []), *(c["text"] for c in p["claims"]), *(f"{x['unit']} {x['terms']}" for x in p["prices"].values())))
    known, things = _key_words(entry) | _COMMON, {w for p in ours for w in _key_words(f"{p['name']} {p['delivers']}")} - _COMMON
    texts = (m.output.get("slots") or {}).values() if m.kind in AUTOMATIC else [m.output.get("body") or ""]
    for slot in texts:
        for s in sentences(re.sub(r"\{\{.*?\}\}", "", str(slot))):
            offers = m.kind in AUTOMATIC or re.search(r"\b(?:would you like|shall|can|could|want|happy to|glad to|will|let me)\b", s, re.I)
            if (shown := _SHOWN.search(s)) and offers and not re.search(r"\b(?:no|not|cannot|don['’]t|can['’]t)\b", s, re.I) and not _SHOWN.search(entry):
                yield Finding("R06", "never", f"it offers to show something that the offer does not have: {shown[0]}")
            if m.kind not in AUTOMATIC:
                continue  # a reply answers in their words; of its text only this much is known to be wrong
            if s.endswith("?") or re.match(r"(?:I|You (?:are|lead|run|manage|have|build)|Your)\b", s) or not re.search(r"\b(?:we|our|it)\b", s, re.I) and not things & _key_words(s):
                continue
            new = {w for w in _key_words(s) - known if w + "e" not in known and w.removesuffix("ed") not in known and w.removesuffix("ing") not in known}
            if len(new) > 1:
                yield Finding("R06", "never", f"it says something of us or the product that the offer does not say ({', '.join(sorted(new))}). Say only what the offer says, in its words, or ask a question instead")


@enforces("R07")
def reply_with_instructions(m: Message):
    replies = [x for x in m.history if x["id"] == m.reply_to]
    if replies and '"injected_instruction_suspected": true' in (replies[0]["reader_json"] or ""):
        yield Finding("R07", "wait", "the message it answers may carry instructions for the agent")


@enforces("R09")
def templates(m: Message):
    if m.kind not in AUTOMATIC or m.render_error:
        return
    template = m.reg.template.get(m.output.get("template_id") or "")
    if template is None:
        yield Finding("R09", "wait", "it uses no template")
    elif template.get("approved_text") and not is_approved(template):
        # Reviewed once and changed since: that needs a new review, whatever the owner says about new ones.
        yield Finding("R09", "wait", f"the text of the template {template['id']} changed after it was approved")
    elif not is_approved(template):
        yield from needs_owner(m.reg, "new_template", f"the template {template['id']} is new", None, m)


@enforces("R11", "R12")
def facts_still_good(m: Message):
    usable = {f["id"] for f in m.view.usable_facts(m.param("R11", "max_fact_age_days", 7))}
    if set(m.fact_ids) - usable:
        yield Finding("R11", "never", "a fact it was written from is now old or disputed")


@enforces("R13")
def other_prospects(m: Message):
    text = "\n".join([m.subject, m.body, *(a.get("request", "") for a in m.actions)])
    said = "\n".join(f"{x['subject']}\n{x['body']}" for x in m.history if x["direction"] == "in")
    for p in m.people:
        colleague = p["company"] == m.prospect["company"]
        names = [*p["addresses"], p["name"]] + ([] if colleague else [p["company"]])
        # A colleague may be named when they sent us here or this person named them first.
        if colleague and (p["id"] == m.prospect["referred_by"] or _mentions(said, p["name"])):
            names = [a for a in p["addresses"] if not _mentions(said, a)]
        if any(_mentions(text, n) for n in names):
            yield Finding("R13", "never", "it names another prospect")
            return


def internal_names(m: Message):
    """What only our systems call things does not belong in a letter."""
    text = f"{m.subject}\n{m.body}"
    said = "\n".join(f"{x['subject']}\n{x['body']}" for x in m.history if x["direction"] == "in")
    names = [m.view.id, m.prospect["lead_id"], *(o["order_id"] for o in m.view.orders())]
    for name in filter(None, names):
        if (re.search(r"[-_\d]", name) and re.search(_word(name), text) and not re.search(_word(name), said)):
            yield Finding(None, "never", f"it uses an internal name, {name}; say it in plain words")


@enforces("R23")
def channel_targets(m: Message):
    """A channel whose figures miss what a rule wants of it starts nothing new. Answers still go out on it."""
    if m.kind in AUTOMATIC:
        yield from (Finding(rule, "never", why) for rule, why in missed_targets(m.db, m.view.run_id, m.reg, m.channel))


def missed_targets(db: Database, run_id: str, reg: Registry, channel: str) -> list[tuple[str, str]]:
    """(rule, why) for each target that this channel misses. A channel on which nothing was spent has shown nothing yet."""
    rows = db.query("SELECT * FROM channel_metrics WHERE run_id=? AND channel=?", (run_id, channel))
    out = []
    for rule in reg.rule.values():
        target = rule.get("params", {}).get("channel_target")
        value = rows[0][target["metric"]] if rows and target else None
        if value is None or not rows[0]["spend_cents"]:
            continue
        if value < target.get("min", value) or value > target.get("max", value):
            name = {"roi_pct": "return on spend", "cac_cents": "cost per customer"}[target["metric"]]
            shown, limit = (f"{v:g}%" if target["metric"] == "roi_pct" else f"{v / 100:,.2f}" for v in (value, target.get("min", target.get("max"))))
            out.append((rule["id"], f"the {name} of {channel} is {shown}, and the rule wants {limit}: {rule['text']}"))
    return out


@enforces("R15")
def not_offered(m: Message):
    for rule in m.reg.rule.values():
        for phrase in rule.get("params", {}).get("not_offered", []):
            stem = phrase.lower().rstrip("s")
            if any(stem in s.lower() and not DENIAL.search(s) for s in sentences(m.typed)):
                yield Finding(rule["id"], "never", f"it may offer {phrase}, which we do not sell")


@enforces("R18")
def promises(m: Message):
    declared = [_words(c["text"]) for c in commitments(m.output, m.reg)]
    for s in sentences(m.typed):
        if PROMISE.search(s) and not any(len(c & _words(s)) * 2 >= len(c) for c in declared if c):
            yield Finding("R18", "wait", f"a promise is not declared: {s[:120]}")


@enforces("R04", "R08")
def deals(m: Message):
    """Booked calls and pilot orders. What the tables can decide is decided here; whether a time is still
    free, and what the price is, is looked up when the action is carried out (deals.py)."""
    for a in m.actions:
        if m.kind != "reply" or not m.prospect["lead_id"]:
            yield Finding(None, "never", "a call or an order needs their request and their company's record in the CRM", action=True)
        elif a["type"] == "book_call":
            booked = [c["slot"] for c in m.view.calls()]
            if booked and a["slot"] not in booked:
                yield Finding(None, "never", f"a call is already booked: {booked[0]}; the owner moves it", action=True)
            if not asked_for(m.view, a):
                yield Finding(None, "never", "they did not ask for a call; offer one instead", action=True)
        else:
            product = m.reg.product.get(a["product"], {"status": "none"})
            if product["status"] != "live" or a["price"] not in product["prices"]:
                yield Finding("R04", "never", f"{a['product']}/{a['price']} is not a price we offer; product is a product id and price only its key, as after the / in a price placeholder", action=True)
                continue
            words = " ".join(x["body"] for x in m.history if x["direction"] == "in").lower()
            if not (a.get("start") or "").strip() or a["start"].strip().lower() not in words:
                yield Finding(None, "never", "they have not said when to start; copy their own words, or ask them and order nothing yet", action=True)
            if not asked_for(m.view, a):
                yield Finding("R08", "wait", "we did not find that they asked for a pilot")
            if told := m.told_before(a):  # which of the two prices holds for them is the owner's to say, whatever else needs no approval
                now = product["prices"][a["price"]]
                yield Finding(None, "wait", f"we told them {money({**now, 'amount_cents': told})} for {a['product']} before, and it is {money(now)} now. A yes orders it at {money(now)}."
                                            f" To honour the old price, say no and write so")
            elif (asked := a.get("asked_cents")) and asked != (now := product["prices"][a["price"]])["amount_cents"] and not m.view.ordered_prices().get((a["product"], a["price"])):
                yield Finding(None, "wait", f"{a['product']} was {money({**now, 'amount_cents': asked})} when they asked for it, and it is {money(now)} now. A yes orders it at {money(now)}."
                                            f" To honour the old price, say no and write so")
            yield from needs_owner(m.reg, "pilot_order", f"it orders {a['product']} at {money(product['prices'][a['price']])} for {m.prospect['company']}"
, [m.view.ordered_prices().get((a["product"], a["price"]), product["prices"][a["price"]]["amount_cents"])], m)


_DONE = {"book_call": re.compile(r"\b(?:call|meeting)\b[^.!?]*\b(?:is|has been|was)\s+(?:now\s+)?(?:booked|scheduled|confirmed)\b|\b(?:booked|scheduled)\s+(?:a|our|your|the)\s+(?:\w+\s+)?(?:call|meeting)\b", re.I),
         "order_pilot": re.compile(r"\b(?:pilot|order)\b[^.!?]*\b(?:is|has been|was)\s+(?:now\s+)?(?:placed|ordered)\b|\b(?:placed|ordered)\s+(?:a|our|your|the)\s+(?:\w+\s+)?(?:order|pilot)\b", re.I)}


def said_as_done(m: Message):
    """A call or an order that the message calls done is one that it carries, or that stands in our tables."""
    there = {a["type"] for a in m.actions} | ({"book_call"} if m.view.calls() else set()) | ({"order_pilot"} if m.view.orders() else set())
    for kind, words in _DONE.items():
        if kind not in there and any(words.search(s) and not DENIAL.search(s) and "?" not in s for s in sentences(m.typed)):
            what = "a call as booked" if kind == "book_call" else "a pilot as ordered"
            yield Finding(None, "never", f"it speaks of {what}, and there is none; leave it out, or add the action if they asked for it")


@enforces("R24")
def start_dates(m: Message):
    """A start date is a commitment. While a rule wants it checked and nobody has cleared it, it is not stated as settled."""
    if not start_rule(m.reg):
        return
    for a in m.actions:
        if a["type"] != "order_pilot" or not a.get("start") or m.view.start_cleared(a):
            continue
        for s in sentences(m.leaves):
            if (starts.mentions(starts.clean(a["start"])).search(s) or _STARTS.search(s)) and not _OPEN.search(s):
                yield Finding("R24", "never", f"'{s[:80]}' states a start date, and it is still to be confirmed; say that it is")
                return


@enforces("R24")
def start_closed(m: Message):
    """A rule of this market closes some weeks for a start. The order does not go out for one, and they hear which others there are."""
    for a in m.actions:
        if a["type"] == "order_pilot" and a.get("start"):
            value = starts.clean(a["start"])
            for r in m.reg.rule.values():
                if (weeks := r.get("params", {}).get("start_weeks")) and starts.closed_by(value, weeks):
                    yield Finding(r["id"], "never", f"no pilot can start {starts.spoken_start(value)}, by the rule \"{r['quote'][:200]}\". Leave the order out, say so plainly, and ask which of the open weeks suits them", action=True)
                    return


@enforces("R24")
def start_refused(m: Message):
    """Somebody who was asked said no to that start. Then nothing is ordered on it, and the customer hears so now."""
    rule = start_rule(m.reg)
    for a in m.actions:
        if rule and a["type"] == "order_pilot" and a.get("start") and m.view.start_state(a) == "refused":
            said = "; ".join(f"{r['person']}: {r['answer'][:200]}" for r in m.view.asked_about(a) if r["verdict"] == "no")
            yield Finding(rule["id"], "never", f"we cannot start {starts.spoken_start(starts.clean(a['start']))} ({said}). Leave the order out, say that this start is not possible, and ask which other week suits them",
                          action=True)


def slot_as_start(m: Message):
    """The free times are for calls. None of them is offered or named as the start of a pilot, unless they named that day themselves."""
    if m.kind != "reply":
        return
    theirs = " ".join(x["body"] for x in m.history if x["direction"] == "in")
    days = {d for slot in m.slots for d in (slot, spoken(slot), spoken(slot).rsplit(" at ", 1)[0]) if d and not starts.mentions(d).search(theirs)}
    for s in sentences(m.leaves):
        if _START_WORD.search(s) and not re.search(r"\b(?:call|talk|meet|meeting|speak|chat)\b", s, re.I) and any(starts.mentions(d).search(s) for d in days):
            yield Finding(None, "never", f"'{s[:80]}' gives a time for a call as the start of the pilot; ask in which week they want to start")
            return


def consistent(m: Message):
    """The whole letter, as it would leave: it does not ask for what it says is settled, and says nothing twice."""
    if m.kind != "reply":
        return
    said = [x for x in sentences(m.body) if len(x.split()) > 2]
    asks = [x for x in said if x.endswith("?") and (_A_NEW_CALL.search(x) or not _WITH_WHOM.search(x))]
    why = None
    if m.view.calls() or any(a["type"] == "book_call" for a in m.actions):
        why = next((f"the call is booked, and '{x[:80]}' asks for one" for x in asks if _OFFERS_CALL.search(x) or _A_NEW_CALL.search(x) or _A_TIME.search(x) and _A_CALL.search(x)), None)
    if any(a["type"] == "order_pilot" for a in m.actions):
        why = why or next((f"the order is placed, and '{x[:80]}' asks about it" for x in asks if _OFFERS_ORDER.search(x) or _START_WORD.search(x)), None)
    plain = [re.sub(r"\W+", " ", x.lower()).strip() for x in said]
    why = why or next((f"'{x[:80]}' stands in it twice" for x, p in zip(said, plain) if plain.count(p) > 1), None)
    prices = [x.rstrip(".,") for x in re.findall(r"[€$£]\s?\d[\d.,]*", m.body)]
    why = why or next((f"it names the price {x} twice" for x in prices if prices.count(x) > 1), None)
    if why:
        yield Finding(None, "never", f"the letter contradicts or repeats itself: {why}")


def free_times(m: Message):
    """A time offered for a call comes from the calendar. One that is in none of its free times, and that they did not name, was made up. A day
    in a statement ("I will call you on Friday") is a promise, and R18 looks at it."""
    if m.kind != "reply":
        return
    known = " ".join([*(f"{x} {spoken(x)}" for x in m.slots), *(x["body"] for x in m.history)]).lower()
    for s in sentences(m.leaves):
        if s.endswith("?") and _A_CALL.search(s) and (made_up := next((t[0] for t in _CLOCK.finditer(s) if t[0].lower() not in known), None)):
            yield Finding(None, "never", f"'{s[:80]}' names a time, {made_up}, that is not one of the free times; use only the words listed for them")
            return


_STARTS = re.compile(r"\b(?:we|it|work|the pilot|your pilot)(?:['’]ll| will| can)? (?:starts?|begins?|kicks? off)\b", re.I)
_OPEN = re.compile(r"\b(?:pending|confirm|check|asked|would like|want|wish|request|let you know|once|if|depend)|\?", re.I)


def start_rule(reg: Registry) -> dict | None:
    """The market's rule that a start date needs somebody's word first, if it has one."""
    return next((r for r in reg.rule.values() if "start_date" in r.get("params", {}).get("actions", []) and r["tier"] in ("wait", "never")), None)


def asked_for(view: ProspectView, action: dict) -> bool:
    """Whether they asked for this, or at least showed the interest that a call answers."""
    asked = view.asked_for()
    if action["type"] == "order_pilot":
        return "pilot" in asked
    last = view.last_reply()
    interested = bool(last and last["reader_json"]) and json.loads(last["reader_json"])["intent"] == "interested"
    return bool(asked & {"call", "pilot"}) or interested


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 3}


CHECKS = [opted_out, audience, follow_up_limits, said_before, one_person_per_company, one_channel_per_person, public_channels,
          renders, typed_prices, old_price, discounts, typed_figures, unbacked_properties,
          reply_with_instructions, templates, facts_still_good, other_prospects, not_offered, promises, deals, internal_names, channel_targets, start_dates, start_closed, start_refused, slot_as_start, free_times, consistent, said_as_done]


CANNOT = re.compile(r"(?:\b(?:we|it|they|[a-z]+)\s+(?:do|does|can|could)(?:\s+not|n['’]t)|\b(?:we|it)\s+cannot|\bcan['’]t|\bis\s+not|\bare\s+not)\s+(?:currently\s+|yet\s+)?"
                    r"(?:support|offer|provide|have|hold|do|include|cover|handle|deliver|sell|perform|supported|offered|available|included)"
                    r"|\bwe(?:\s+are|['’]re)\s+not\s+(?:[\w-]+\s+){0,4}(?:certified|compliant|accredited|able)\b"
                    r"|\bwe\s+have\s+no\s+(?:[\w-]+\s+){0,3}(?:evidence|proof|certificate|certification|support|experience)\b", re.I)


def declined(reg: Registry, output: dict) -> str | None:
    """The sentence with which a reply turns down a need, when a rule of this market wants the owner to have
    such a case as well. By its wording, so it can miss one; the agent's instructions ask for the same."""
    if any(r.get("params", {}).get("hand_over_when_declining") for r in reg.rule.values()):
        return turns_down(output)
    return None


_NOT_THE_THING = set("does have your with that this there what when which would could will about want need like please know tell also some offer offers support supports provide provides"
                     " product products service services include includes possible able they them from into currently team company anything something thing things".split())


def _key_words(text: str) -> set[str]:
    return {w.rstrip("s") for w in re.findall(r"[a-z0-9]{3,}", text.lower()) if w not in _NOT_THE_THING and w not in ("you", "the", "and", "are", "can", "for", "how", "any", "our", "has", "not")}


def turns_down(output: dict) -> str | None:
    return next((s for s in sentences(output.get("body") or "") if CANNOT.search(s)), None)


def denies_our_own(output: dict, reg: Registry) -> str | None:
    """'We do not audit backlogs', from somebody who sells a backlog audit. Known by all the telling words of the product's name in the sentence of the no."""
    nos = [_key_words(s) for s in sentences(output.get("body") or "") if re.search(r"\bwe\s+(?:do\s+not|don['’]t|cannot|can['’]t)\b", s, re.I)]
    ours = next((p["name"] for p in reg.product.values() if p["status"] == "live" and len(words := _key_words(p["name"])) > 1 and any(words <= no for no in nos)), None)
    return f"it says that we do not do what we do sell: {json.dumps(ours)}. Read the offer again, and answer what they asked" if ours else None


def beside_the_question(theirs: str, answer: str, reg: Registry) -> str | None:
    """What is wrong with an answer that turns something down which is not quite what they asked for: they asked about 'air-gapped
    on-prem' and read that we have no on-prem HSM. By their own words, of which it must name more than half. With it comes what our texts
    say about the thing, so that the next draft has something true to go on."""
    asked = [s for s in sentences(theirs) if s.endswith("?")]
    wanted, said = _key_words(" ".join(asked)), _key_words(answer)
    if not wanted or len(wanted & said) * 2 > len(wanted):
        return None
    ours = [t for p in reg.product.values() if p["status"] == "live" for t in [*p["limits"], *(c["text"] for c in p["claims"])]]
    near = max(ours, key=lambda t: len(_key_words(t) & wanted), default="")
    return ("your no is about something else than what they asked in their newest message. Say in one plain sentence, in their own words for it, whether we do that"
            + (f". Our texts say: {json.dumps(near[:300])}" if _key_words(near) & wanted else ""))


def names_no_support(output: dict, reg: Registry) -> str | None:
    """A no that leaves them with nothing, although our texts have something true to say about what we do support."""
    claims = {(p["id"], c["id"]) for p in reg.product.values() if p["status"] == "live" for c in evidence.sendable(p)}
    if not claims or claims & set(refs(output.get("body") or "", "claim")):
        return None
    return "after the no, tell them the one thing we do support that comes nearest to their need, with its claim placeholder in a sentence of its own"


THANKS = re.compile(r"\b(?:thank|thanks|glad|appreciate|good question|happy|pleased)\b", re.I)


def kindly(body: str, theirs: str, handed: bool) -> str:
    """A no begins with a thank-you when they asked something, and says that the owner follows up when the owner does."""
    if not THANKS.search(body) and "?" in theirs:
        first, _, rest = body.partition("\n")
        body = f"{first}\n\nThank you for asking.\n\n{rest.strip()}" if rest.strip() and len(first.split()) <= 4 else f"Thank you for asking.\n\n{body}"
    if handed and not re.search(r"\bowner\b[^.!?]*\bfollow", body, re.I):
        body = without(body, lambda s: bool(re.search(r"\bowner\b", s, re.I)) and not CANNOT.search(s))
        body = f"{body.rstrip()}\n\nThe owner will follow up with you on this."
    return body


def no_first_on(reg: Registry) -> set[str]:
    return {c for r in reg.rule.values() for c in r.get("params", {}).get("no_first_on", [])}


def on_offer(reg: Registry) -> bool:
    return any(p["status"] == "live" for p in reg.product.values())


def may_start(db: Database, view: ProspectView, reg: Registry) -> bool:
    """Whether a first message is allowed at all, asked before a model writes one."""
    if db.query("SELECT 1 FROM drafts WHERE run_id=? AND prospect_id=?", (view.run_id, view.id)):
        return False
    m = Message(db, view, reg, "first", {})
    return not any(f.tier == "never" for check in (opted_out, audience, follow_up_limits, one_person_per_company) for f in check(m))


def may_follow_up(db: Database, view: ProspectView, reg: Registry) -> bool:
    """Whether a follow-up is allowed now, asked before a model writes one."""
    m = Message(db, view, reg, "follow_up", {}, channel=view.channel() or "email")
    return not any(f.tier == "never" for check in (opted_out, audience, follow_up_limits, channel_targets) for f in check(m))


def _concerns(rule: dict, amounts: list[int] | None) -> bool:
    """Whether a rule about sums over or under a limit is about one of these. Without an amount to look at it is."""
    limit = rule.get("params", {}).get("amount")
    return not limit or not amounts or any(a > limit["over"] if "over" in limit else a < limit["under"] for a in amounts)


@enforces("R22")
def needs_owner(reg: Registry, action: str, reason: str, amounts: list[int] | None = None, m: Message | None = None) -> list[Finding]:
    """Findings for an action kind that the rules or the owner entry send to the owner. The owner's word in
    R22 lifts only our own defaults: a rule with a quote was stated in this run, and it stands."""
    freed = action in reg.rule.get("R22", {}).get("params", {}).get("no_approval_needed", [])
    grouped = [r for r in reg.rule.values() if action in r.get("params", {}).get("actions", []) and r["params"].get("audience_actions_only") and _concerns(r, amounts)]
    held = [Finding(f.rule, f.tier, f"{reason}, and {f.reason}") for r in grouped for f in (_falls_under(m, r) if m else [Finding(r["id"], r["tier"], r["text"])])]
    out = [Finding(r["id"], r["tier"], reason) for r in reg.rule.values() if r not in grouped
           and action in r.get("params", {}).get("actions", []) and _concerns(r, amounts)
           and not (freed and r["tier"] == "wait" and r["id"].startswith("R") and "quote" not in r)]
    if not out and not freed and any(action in o["approves"] for o in reg.owner.values()):
        out = [Finding(None, "wait", reason)]
    return out + held


def decide(m: Message, brief_conflicts: frozenset[str] = frozenset()) -> Verdict:
    """The tier for a message. `brief_conflicts`: floor rules that this run's brief contradicts; an
    action they stop goes to the owner with the reason, and stays stopped (see graph.py)."""
    findings = [f for check in CHECKS for f in check(m)]
    for f in findings:
        if f.tier == "never" and f.rule in FLOOR & brief_conflicts:
            f.tier, f.floor = "wait", True
            f.reason = f"{f.reason}; the brief asks for this, but {f.rule} is a floor rule"
    clean = "tell" if m.kind in AUTOMATIC else "act"
    tier = max([clean, *(f.tier for f in findings)], key=TIERS.index)
    return Verdict(tier, findings, m.subject, m.body)
