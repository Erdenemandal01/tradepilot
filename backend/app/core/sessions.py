"""ASSUMED broker trading hours for spot gold (XAUUSD), for the backtest.

This is an assumption, not MOT Capital's calendar. The broker's real XAUUSD
session hours are an open question (docs/PLAN.md section 10: read them from
the symbol's specification in MT5). Until the owner gives them, the backtest
uses the hours most spot-gold CFD brokers keep, in New York time:

- weekly close Friday 17:00 New York, weekly open Sunday 18:00 New York,
- a daily break every day 17:00-18:00 New York.

New York time is UTC-5 (US winter time) or UTC-4 (US summer time). Summer time
runs from the second Sunday of March 02:00 local (07:00 UTC) to the first
Sunday of November 02:00 local (06:00 UTC). It is computed here by date
arithmetic, without time-zone files. Holidays (Christmas, New Year, US public
holidays with early closes) are NOT known here: on such days the model counts
hours as open that the broker may have closed or shortened.

Label every result that uses this model as resting on assumed hours
(``HOURS_LABEL``).

The live filters do not use this model: they use ``pricecheck.probably_closed``
(fixed UTC hours, US winter time all year). Whether to switch is the owner's
decision.

Pure: no clock, no I/O. Times are UTC Unix seconds.
"""

from __future__ import annotations

HOURS_LABEL = (
    "assumed spot-gold hours (not MOT Capital's real calendar): closed Friday 17:00 to Sunday 18:00 "
    "New York and daily 17:00-18:00 New York, US daylight saving time by date arithmetic; holidays unknown"
)

DAY = 86400
HOUR = 3600
CLOSE_HOUR = 17  # New York: the daily break and the Friday close start here
OPEN_HOUR = 18  # New York: the daily break and the Sunday open end here
FRIDAY = 4  # Monday is 0
SATURDAY = 5
SUNDAY = 6


def days_from_civil(year: int, month: int, day: int) -> int:
    """Days since 1970-01-01 of a proleptic Gregorian date (H. Hinnant's algorithm)."""
    year -= month <= 2
    era = (year if year >= 0 else year - 399) // 400
    yoe = year - era * 400
    doy = (153 * (month + (-3 if month > 2 else 9)) + 2) // 5 + day - 1
    doe = yoe * 365 + yoe // 4 - yoe // 100 + doy
    return era * 146097 + doe - 719468


def civil_from_days(days: int) -> tuple[int, int, int]:
    """(year, month, day) of a day count since 1970-01-01."""
    days += 719468
    era = (days if days >= 0 else days - 146096) // 146097
    doe = days - era * 146097
    yoe = (doe - doe // 1460 + doe // 36524 - doe // 146096) // 365
    year = yoe + era * 400
    doy = doe - (365 * yoe + yoe // 4 - yoe // 100)
    mp = (5 * doy + 2) // 153
    day = doy - (153 * mp + 2) // 5 + 1
    month = mp + (3 if mp < 10 else -9)
    return year + (month <= 2), month, day


def weekday(days: int) -> int:
    """Monday 0 ... Sunday 6 of a day count since 1970-01-01 (a Thursday)."""
    return (days + 3) % 7


def _nth_sunday(year: int, month: int, n: int) -> int:
    first = days_from_civil(year, month, 1)
    return first + (SUNDAY - weekday(first)) % 7 + 7 * (n - 1)


def us_summer_bounds(year: int) -> tuple[int, int]:
    """UTC seconds when US daylight saving time starts and ends in ``year``."""
    start = _nth_sunday(year, 3, 2) * DAY + 7 * HOUR  # 02:00 New York winter time
    end = _nth_sunday(year, 11, 1) * DAY + 6 * HOUR  # 02:00 New York summer time
    return start, end


def new_york_offset(utc_seconds: float) -> int:
    """New York's offset from UTC in seconds at this moment: -5 h or -4 h."""
    year = civil_from_days(int(utc_seconds // DAY))[0]
    start, end = us_summer_bounds(year)
    return -4 * HOUR if start <= utc_seconds < end else -5 * HOUR


def is_open(utc_seconds: float) -> bool:
    """Whether the assumed broker hours have spot gold open at this moment."""
    local = int(utc_seconds // 1) + new_york_offset(utc_seconds)
    days, rest = divmod(local, DAY)
    day = weekday(days)
    hour = rest // HOUR
    if CLOSE_HOUR <= hour < OPEN_HOUR:
        return False  # the daily break (and the first hour of the Friday close / last of the Sunday wait)
    if day == SATURDAY:
        return False
    if day == FRIDAY and hour >= CLOSE_HOUR:
        return False
    if day == SUNDAY and hour < OPEN_HOUR:
        return False
    return True


def candle_open(open_time: int, seconds: int = 900, step: int = 60) -> bool:
    """Whether the assumed hours have the market open for the whole candle ``[open_time, open_time + seconds)``.

    Checked minute by minute (every change of the model falls on a whole hour,
    so this is exact for candles on the minute grid).
    """
    return all(is_open(t) for t in range(int(open_time), int(open_time) + int(seconds), int(step)))
