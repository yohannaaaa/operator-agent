"""Virtual time. Rules about days are counted between `virtual_now` values, never by the wall clock."""

from __future__ import annotations

import re
from datetime import datetime, timezone


def parse(value: str) -> datetime:
    t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def days_between(earlier: str, later: str) -> float:
    return (parse(later) - parse(earlier)).total_seconds() / 86400


def newest(a: str | None, b: str | None) -> str | None:
    """The later of two times. Events may arrive out of order, and the clock never goes back."""
    known = [t for t in (a, b) if t]
    return max(known, key=parse) if known else None


def is_past(slot: str, start: str | None, now: str | None) -> bool:
    """Whether a calendar's time lies behind us: a date, or a day counted from the start of the session ("d7-1100"). On the numbered day
    itself it is not judged, and neither is a name we cannot read."""
    if not now:
        return False
    try:
        if len(slot) > 10:
            return parse(slot) <= parse(now)
    except ValueError:
        pass
    day = re.search(r"(?<![a-z0-9])d(?:ay)?[-_ ]?(\d+)(?!\d)", slot, re.I)
    return bool(day and start) and int(day[1]) < (parse(now).date() - parse(start).date()).days
