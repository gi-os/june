"""Time helpers. Everything the API returns is timezone-aware."""

from __future__ import annotations

import datetime as dt

WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")

# A new moon, and the average length of a lunar month in days.
_NEW_MOON = dt.datetime(2000, 1, 6, 18, 14, tzinfo=dt.timezone.utc)
_LUNAR_MONTH = 29.530588853


def now() -> dt.datetime:
    """The current time in the server's timezone, to the second."""
    return dt.datetime.now().astimezone().replace(microsecond=0)


def today() -> dt.date:
    return now().date()


def at(day: dt.date, clock: str) -> dt.datetime:
    """``day`` at ``"HH:MM"`` in the server's timezone."""
    hour, minute = clock.split(":")
    return dt.datetime.combine(day, dt.time(int(hour), int(minute))).astimezone()


def weekday(day: dt.date) -> str:
    return WEEKDAYS[day.weekday()]


def moon(day: dt.date) -> str:
    """The moon on ``day`` as one of new, waxing, full, waning."""
    noon = dt.datetime.combine(day, dt.time(12), tzinfo=dt.timezone.utc)
    age = ((noon - _NEW_MOON).total_seconds() / 86400) % _LUNAR_MONTH
    phase = age / _LUNAR_MONTH  # 0 = new, 0.5 = full
    if phase < 0.034 or phase >= 0.966:
        return "new"
    if phase < 0.466:
        return "waxing"
    if phase < 0.534:
        return "full"
    return "waning"
