"""The start of an order: what they asked for as a clean value, whether it is agreed, and how that is said. The order, the owner's
approval and the letter to the customer all take it from here, so that they cannot say three different things."""

from __future__ import annotations

import calendar
import re

MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
DAY = r"(?:mon|tues|wednes|thurs|fri|satur|sun)day"
NTH = r"\d{1,2}(?:st|nd|rd|th)?"
DATE = re.compile(rf"(?<![\w-])(?:\d{{4}}-\d\d-\d\d|(?:{DAY},? )?(?:the )?{NTH} (?:of )?{MONTH}(?: \d{{4}})?|(?:{DAY},? )?{MONTH} {NTH}(?:,? \d{{4}})?|week[-_ ]?\d+(?: of {MONTH})?"
                  rf"|day[-_ ]?\d+|(?:early|mid|late)[- ]{MONTH}|q[1-4](?: \d{{4}})?|(?:this|next) (?:week|month|{DAY})|{DAY}|{MONTH}(?: \d{{4}})?|tomorrow|today|as soon as possible|asap)(?![\w-])", re.I)
LIMITS = re.compile(r"\b(?:not|no|before|after|until|till|or|between|to|earliest|latest|by|except|unless|if)\b|\d\s*[-–]\s*\d", re.I)
LEADING = re.compile(r"^(?:(?:in|on|from|for|at|starting|start|beginning|the)\s+)+", re.I)
ROLE = re.compile(r"\b(?:[A-Z][A-Za-z]+ ){1,2}(?:Lead|Controller|Manager|Director|Officer|Head)\b|\bHead of [A-Z]\w+|\b(?:CFO|CTO|COO|CEO|CISO|CIO)\b")
RANK = {"Lead", "Controller", "Manager", "Director", "Officer", "Head", "of", "The", "Our", "Your", "Ask", "Check", "With"}


def clean(words: str) -> str:
    """The date or week in their words. Where they set a limit ('not before week 5') or name none, their own words, short."""
    words = " ".join((words or "").split()).strip(" .,;:!")
    dates = [d for d in DATE.finditer(words)]
    if len(dates) == 1 and not LIMITS.search(words.replace(dates[0][0], " ")):
        return LEADING.sub("", dates[0][0])
    return LEADING.sub("", re.split(r"[.;!?,]", words)[0]).strip()[:60].strip()


def allowed_weeks(quote: str) -> dict | None:
    """The weeks in which a rule lets work start: {"only": [1, 2, 3]} for a list of them, {"not_last_of_month": True} for a closed last week."""
    out = {}
    for s in re.split(r"(?<=[.!?])\s+", quote):
        if not re.search(r"\b(?:start|begin|kick)", s, re.I):
            continue
        listed = [int(n) for n in re.findall(r"\bweek[-_ ]?(\d)\b", s, re.I)]
        if listed and re.search(r"\b(?:must|only|has to|have to)\b[^.!?]*\bweek", s, re.I) and not re.search(r"\b(?:not|never|before|after|no)\b|n't\b", s, re.I):
            out["only"] = sorted(set(listed))
        if re.search(r"\b(?:not|cannot|never|no)\b[^.!?]*\blast week of (?:\w+ ){0,3}month|\blast week of (?:\w+ ){0,3}month[^.!?]*\b(?:not|cannot|never|no)\b", s, re.I):
            out["not_last_of_month"] = True
    return out or None


_WEEK = re.compile(r"week[-_ ]?([1-5])(?: start)?(?P<of> of [\w ]+)?", re.I)  # a week of a month, also "week-2 of next month"


def opened_by(value: str, answer: str) -> bool:
    """Whether an answer that lists the open weeks lists this one."""
    weeks, n = allowed_weeks(answer) or {}, _WEEK.fullmatch(value.strip())
    return bool(n and "only" in weeks) and not closed_by(value, weeks)


def as_field(value: str) -> tuple[str, str]:
    """For an order: the week by itself, and what else they said about it, for the text of the order: ('week-2', 'week-2 of next month')."""
    n = _WEEK.fullmatch(value.strip())
    return (re.match(r"week[-_ ]?\d", value.strip(), re.I)[0], value.strip()) if n and n["of"] else (value, "")


def closed_by(value: str, weeks: dict) -> bool:
    """Whether a start lies in a week that such a rule closes. Words that name neither a numbered week nor a date are not judged."""
    if n := _WEEK.fullmatch(value.strip()):
        return "only" in weeks and int(n[1]) not in weeks["only"] or "not_last_of_month" in weeks and int(n[1]) == 4
    if weeks.get("not_last_of_month") and (d := re.fullmatch(r"(\d{4})-(\d\d)-(\d\d)", value.strip())):
        try:
            return int(d[3]) > calendar.monthrange(int(d[1]), int(d[2]))[1] - 7
        except (ValueError, calendar.IllegalMonthError):
            return False
    return bool(weeks.get("not_last_of_month") and re.search(r"\blast week of\b|\bend of (?:the |this |next )?month\b", value, re.I))


def spoken_start(value: str) -> str:
    """'week-2' as 'in week 2', to stand after 'start'."""
    text = re.sub(r"\b(week|day)[-_ ]?(\d+)", r"\1 \2", value, flags=re.I)
    if re.match(rf"(?:week|early|mid|late|q[1-4])\b|{MONTH}(?: \d{{4}})?$", text, re.I):
        return f"in {text}"
    return f"on {text}" if re.match(rf"(?:\d|day \d|{DAY}|{MONTH} \d)", text, re.I) else text


def mentions(value: str) -> re.Pattern:
    return re.compile(r"(?<!\w)" + r"[-_ ]?".join(re.escape(w) for w in re.split(r"[-_ ]+", value)) + r"(?!\w)", re.I)


def roles(text: str) -> list[str]:
    """The roles that a rule names: 'Ops Lead', 'Finance Controller'."""
    found = [" ".join(w for i, w in enumerate(r.split()) if i or w not in ("The", "Our", "Your", "Ask", "Check", "With")) for r in ROLE.findall(text)]
    return list(dict.fromkeys(found))


def confirmers(rule: dict) -> list[str]:
    """Whose word is still missing, short enough for a letter: 'Ops', 'Finance'. Without such roles it is the owner's."""
    short = [" ".join(w for w in r.split() if w not in RANK) or r for r in roles(rule.get("quote") or rule["text"])]
    return list(dict.fromkeys(short)) or ["owner"]


def note(rule: dict) -> str:
    """For the order itself."""
    return f"start pending {'/'.join(confirmers(rule))} confirmation"


def told(value: str, state: str, rule: dict | None) -> str:
    """The one sentence for the customer."""
    if state == "agreed":
        return f"It starts {spoken_start(value)}."
    if rule is None:
        return f"You asked to start {spoken_start(value)}."
    who = confirmers(rule)
    whom = "the owner" if who == ["owner"] else "our " + (" and ".join([", ".join(who[:-1]), who[-1]]) if len(who) > 1 else who[0]) + " team"
    return f"You asked to start {spoken_start(value)}; that date is pending confirmation by {whom}."
