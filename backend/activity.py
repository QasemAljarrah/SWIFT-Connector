"""Activity periods for the Control Center chart: day / week / month / custom range.

Day      last 24 hours, one bar per hour
Week     last 7 days (today included), one bar per day
Month    last 30 days (today included), one bar per day
Custom   start..end dates (inclusive); one bar per hour when the range is at most
         2 days, otherwise one bar per day. At most 366 days.
All boundaries use the server's local time.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

PERIODS = ("day", "week", "month", "custom")
MAX_CUSTOM_DAYS = 366
OUTCOMES = ("clear", "hit", "error", "other")
STATUS_OUTCOME = {"CLEAR": "clear", "CLEAN": "clear", "HIT": "hit", "BLOCKED": "hit", "ERROR": "error"}


class PeriodError(ValueError):
    pass


def _local_midnight(day: date) -> datetime:
    return datetime(day.year, day.month, day.day).astimezone()


def window(period: str, start: str | None = None, end: str | None = None,
           now: datetime | None = None) -> dict[str, Any]:
    """Return since/until (aware datetimes), the bucket size and every bucket start."""
    now = (now or datetime.now()).astimezone()
    if period not in PERIODS:
        raise PeriodError("Period must be day, week, month or custom.")
    if period == "day":
        last = now.replace(minute=0, second=0, microsecond=0)
        starts = [last - timedelta(hours=23 - i) for i in range(24)]
        return {"bucket": "hour", "since": starts[0], "until": last + timedelta(hours=1), "starts": starts}
    if period in ("week", "month"):
        days = 7 if period == "week" else 30
        today = now.date()
        first = today - timedelta(days=days - 1)
        return _days(first, today)
    try:
        first = date.fromisoformat(str(start or ""))
        last_day = date.fromisoformat(str(end or ""))
    except ValueError:
        raise PeriodError("Choose a start and an end date.") from None
    if last_day < first:
        raise PeriodError("The end date is before the start date.")
    span = (last_day - first).days + 1
    if span > MAX_CUSTOM_DAYS:
        raise PeriodError(f"Choose at most {MAX_CUSTOM_DAYS} days.")
    if span <= 2:
        since = _local_midnight(first)
        hours = span * 24
        starts = [since + timedelta(hours=i) for i in range(hours)]
        return {"bucket": "hour", "since": since, "until": _local_midnight(last_day + timedelta(days=1)), "starts": starts}
    return _days(first, last_day)


def _days(first: date, last: date) -> dict[str, Any]:
    starts = [_local_midnight(first + timedelta(days=i)) for i in range((last - first).days + 1)]
    return {"bucket": "day", "since": starts[0], "until": _local_midnight(last + timedelta(days=1)), "starts": starts}


def fold(rows: list[dict[str, Any]], win: dict[str, Any]) -> list[dict[str, Any]]:
    """Put hourly database rows into the window's buckets."""
    starts = [moment.timestamp() for moment in win["starts"]]
    until = win["until"].timestamp()
    buckets = [{"start": stamp, **{key: 0 for key in OUTCOMES}} for stamp in starts]
    edges = starts + [until]
    index = 0
    for row in sorted(rows, key=lambda item: item["hour"]):
        stamp = row["hour"]
        if stamp < edges[0] or stamp >= until:
            continue
        while index + 1 < len(starts) and stamp >= edges[index + 1]:
            index += 1
        outcome = STATUS_OUTCOME.get(str(row.get("status") or "").upper(), "other")
        buckets[index][outcome] += int(row.get("messages") or 0)
    return buckets
