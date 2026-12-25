"""Virtual time. Rules about days are counted between `virtual_now` values, never by the wall clock."""

from __future__ import annotations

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
