"""Expanding a repeat rule into occurrence dates."""
from __future__ import annotations

import calendar
from datetime import date, timedelta

WEEKDAYS = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]
MAX_SPAN_DAYS = 366


class RepeatError(ValueError):
    pass


def _weekday(name) -> int:
    if name not in WEEKDAYS:
        raise RepeatError(f"unknown weekday {name!r}")
    return WEEKDAYS.index(name)


def _until(repeat: dict, start: date) -> date:
    text = repeat.get("until")
    try:
        until = date.fromisoformat(text) if isinstance(text, str) else None
    except ValueError:
        until = None
    if until is None:
        raise RepeatError("until must be a date YYYY-MM-DD")
    if until < start:
        raise RepeatError("until is before the start date")
    if (until - start).days > MAX_SPAN_DAYS:
        raise RepeatError(f"until is more than {MAX_SPAN_DAYS} days after the start date")
    return until


def _days(start: date, until: date):
    d = start
    while d <= until:
        yield d
        d += timedelta(days=1)


def _daily(repeat: dict, start: date, until: date) -> list[date]:
    if "weekdays" in repeat:
        raise RepeatError("weekdays is not allowed for daily")
    return list(_days(start, until))


def _weekly(repeat: dict, start: date, until: date) -> list[date]:
    names = repeat.get("weekdays")
    if not isinstance(names, list) or not names:
        raise RepeatError("weekly needs a non-empty weekdays list")
    wanted = {_weekday(n) for n in names}
    return [d for d in _days(start, until) if d.weekday() in wanted]


def nth_weekday(year: int, month: int, week: int, weekday: int) -> date | None:
    days = [d for d in range(1, calendar.monthrange(year, month)[1] + 1) if date(year, month, d).weekday() == weekday]
    if week == -1:
        return date(year, month, days[-1])
    return date(year, month, days[week - 1]) if week <= len(days) else None


def _monthly(repeat: dict, start: date, until: date) -> list[date]:
    if "weekdays" in repeat:
        raise RepeatError("weekdays is not allowed for monthly")
    week = repeat.get("week")
    if week not in (1, 2, 3, 4, -1) or isinstance(week, bool):
        raise RepeatError("week must be 1, 2, 3, 4 or -1")
    weekday = _weekday(repeat.get("weekday"))
    out, year, month = [], start.year, start.month
    while date(year, month, 1) <= until:
        d = nth_weekday(year, month, week, weekday)
        if d and start <= d <= until:
            out.append(d)
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return out


EXPANDERS = {"daily": _daily, "weekly": _weekly}
MONTHLY = {"monthly": _monthly}


def expand(repeat: dict | None, start: date, monthly: bool = False) -> list[date]:
    """Occurrence dates for a repeat rule (a single date when there is none)."""
    if repeat is None:
        return [start]
    if not isinstance(repeat, dict):
        raise RepeatError("repeat must be an object")
    expanders = {**EXPANDERS, **(MONTHLY if monthly else {})}
    expander = expanders.get(str(repeat.get("freq")))
    if expander is None:
        raise RepeatError(f"freq must be one of {', '.join(expanders)}")
    dates = expander(repeat, start, _until(repeat, start))
    if not dates:
        raise RepeatError("the rule produces no occurrences")
    return dates
