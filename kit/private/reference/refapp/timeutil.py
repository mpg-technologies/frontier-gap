"""Room-local wall-clock time <-> real instants."""
from datetime import date, datetime, timedelta, UTC
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

UTC = UTC


def zone(name: str) -> ZoneInfo | None:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return None


def room_zone(name: str) -> ZoneInfo:
    """The zone of a stored room; its name was validated when the room was created."""
    tz = zone(name)
    if tz is None:
        raise ValueError(f"unknown timezone {name!r}")
    return tz


def to_instant(local: datetime, tz: ZoneInfo) -> datetime | None:
    """The real instant of a local wall-clock time, or None if the clocks skip it. Repeated times mean the first."""
    aware = local.replace(tzinfo=tz, fold=0)
    instant = aware.astimezone(UTC)
    if instant.astimezone(tz).replace(tzinfo=None) != local:
        return None
    return instant


def local_iso(instant: datetime, tz: ZoneInfo) -> str:
    return instant.astimezone(tz).isoformat(timespec="seconds")


def parse_local(text: str) -> datetime | None:
    try:
        value = datetime.strptime(text, "%Y-%m-%dT%H:%M")
    except (TypeError, ValueError):
        return None
    return value if value.isoformat(timespec="minutes") == text else None  # strptime also reads 2027-2-1T9:00


def parse_date(text: str | None) -> date | None:
    try:
        value = date.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return value if value.isoformat() == text else None  # fromisoformat also reads 20270201 and 2027-W05-1


def minutes(n: int) -> timedelta:
    return timedelta(minutes=n)
