"""ASSUMED broker trading hours for spot gold (XAUUSD): for the research and, with the holiday calendar at the
end of this module, for the live filter.

This is an assumption, not MOT Capital's calendar. The broker's real XAUUSD
session hours are an open question (docs/PLAN.md section 10: read them from
the symbol's specification in MT5). Until the owner gives them, the backtest
uses the hours most spot-gold CFD brokers keep, in New York time:

- weekly close Friday 17:00 New York, weekly open Sunday 18:00 New York,
- a daily break every day 17:00-18:00 New York.

New York time is UTC-5 (US winter time) or UTC-4 (US summer time). Summer time
runs from the second Sunday of March 02:00 local (07:00 UTC) to the first
Sunday of November 02:00 local (06:00 UTC). It is computed here by date
arithmetic, without time-zone files. ``is_open``, ``candle_open`` and
``HOURS_LABEL`` do NOT know holidays (Christmas, New Year, US public holidays
with early closes): on such days they count hours as open that the broker may
have closed or shortened. The holiday calendar at the end of this module
(``calendar_closed``) adds them for the live filter.

Label every result that uses this model as resting on assumed hours
(``HOURS_LABEL``).

The live filter uses ``calendar_closed`` at the end of this module (2026-12-17,
the owner's choice): these hours plus gold's holiday schedule. ``is_open`` and
``HOURS_LABEL`` stay as they are for the level-hit model and the research.
``pricecheck.probably_closed`` (fixed UTC hours, US winter time all year) stays
for the forecast's feature and the scripts that call it directly (backtest,
compare_rules, compare_prices); the MT5 readings are flagged when either rule
says closed; the 5/5 research scripts built on ``core/multiframe`` follow
``calendar_closed`` since 2026-12-17.

Pure: no clock, no I/O. Times are UTC Unix seconds.
"""

from __future__ import annotations

from dataclasses import dataclass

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


# --- the broker calendar: these hours plus gold's holiday schedule (2026-12-17) ----------------------------------
#
# The live filter (live.LiveFeed, multiframe's study and paper entries) asks ``calendar_closed``: the hours above,
# with US summer time, plus the holidays on which gold does not trade. ``is_open``, ``candle_open`` and
# ``HOURS_LABEL`` above stay as they are: the level-hit model was fitted under them (analysis.py checks the label),
# and the research results rest on them.
#
# The holidays follow CME's schedule for gold (COMEX metals on Globex), which retail XAUUSD brokers copy (several
# stop a few minutes earlier). MOT Capital's own calendar is not public: the owner can read the XAUUSD sessions in
# MT5 (Symbol specification) and the broker's notices. Researched 2026-12-17 from CME's holiday calendar as quoted by
# futures brokers and calendars, checked against XAUUSD notices of retail brokers (docs/WEB.md "Market hours").
#
# - Closed all day, on the observed weekday: New Year's Day (not observed when it falls on a Saturday; Monday when
#   on a Sunday), Good Friday (Easter Sunday minus two days), Christmas (Friday when on a Saturday, Monday when on
#   a Sunday). No trading from 18:00 New York the evening before to 18:00 New York that day; on a Friday the
#   weekend follows, so trading reopens Sunday 18:00.
# - Christmas Eve, when Christmas falls Tuesday to Friday: trading stops at 13:45 New York.
# - US holidays on which gold trades with a halt: Martin Luther King Jr. Day, Presidents Day, Memorial Day,
#   Juneteenth (from 2022), Independence Day (Saturday dates on the Friday before, Sunday dates on the Monday after),
#   Labor Day, Thanksgiving: trading stops at 14:30 New York (13:00 when the day is a Friday) until 18:00 New York.
# - The Friday after Thanksgiving: trading stops at 14:45 New York (13:45 Chicago, CME's metals close since 2024),
#   13:45 New York before 2024.
# - New Year's Eve is a normal day (when New Year's Day is a weekday, the evening session does not open).

CALENDAR_LABEL = (
    "New York hours with US summer time and CME's gold holiday schedule (Christmas, New Year and Good Friday "
    "closed; early closes on Christmas Eve and US holidays); MOT Capital's own calendar not confirmed"
)

CLOSED = "closed"  # no trading from 18:00 New York the evening before to 18:00 New York that day
EARLY_CLOSE = "early_close"  # trading stops early that day, until 18:00 New York
MONDAY = 0
THURSDAY = 3


@dataclass(frozen=True)
class Closure:
    """A holiday's extra closed time ``[start, end)`` in UTC seconds, on top of the daily and weekend hours."""

    start: int
    end: int
    code: str  # christmas, christmas_eve, new_year, good_friday, mlk_day, presidents_day, memorial_day, ...
    kind: str  # CLOSED | EARLY_CLOSE
    date: tuple[int, int, int]  # the holiday's (observed) New York date


def new_york_utc(days: int, hour: int, minute: int = 0) -> int:
    """UTC seconds of a New York wall time on the New York date ``days`` (since 1970-01-01).

    Exact away from the 02:00 change of summer time (every time used here is in the afternoon or evening).
    """
    local = days * DAY + hour * HOUR + minute * 60
    return local - new_york_offset(local + 5 * HOUR)


def easter(year: int) -> int:
    """Easter Sunday of ``year`` (Gregorian), as days since 1970-01-01 (the anonymous Gregorian algorithm)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7  # noqa: E741 (the algorithm's own letter)
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return days_from_civil(year, month, day + 1)


def _nth_weekday(year: int, month: int, wanted: int, n: int) -> int:
    first = days_from_civil(year, month, 1)
    return first + (wanted - weekday(first)) % 7 + 7 * (n - 1)


def _last_weekday(year: int, month: int, wanted: int) -> int:
    after = days_from_civil(year + (month == 12), month % 12 + 1, 1)  # the first day of the next month
    return after - 1 - (weekday(after - 1) - wanted) % 7


def _observed(days: int) -> int:
    """A fixed-date holiday's observed day: a Saturday's on the Friday before, a Sunday's on the Monday after."""
    return days - 1 if weekday(days) == SATURDAY else days + 1 if weekday(days) == SUNDAY else days


def _closed_day(days: int, code: str) -> Closure:
    return Closure(new_york_utc(days - 1, OPEN_HOUR), new_york_utc(days, OPEN_HOUR), code, CLOSED,
                   civil_from_days(days))


def _early_close(days: int, code: str, hour: int, minute: int) -> Closure:
    return Closure(new_york_utc(days, hour, minute), new_york_utc(days, OPEN_HOUR), code, EARLY_CLOSE,
                   civil_from_days(days))


_HOLIDAYS: dict[int, tuple[Closure, ...]] = {}  # each year's closures, worked out once (no I/O, no clock)


def holidays(year: int) -> tuple[Closure, ...]:
    """The holiday closures of the New York dates in ``year``, in time order."""
    known = _HOLIDAYS.get(year)
    if known is None:
        known = _HOLIDAYS[year] = _work_out_holidays(year)
    return known


def _work_out_holidays(year: int) -> tuple[Closure, ...]:
    out = []
    new_year = days_from_civil(year, 1, 1)
    if weekday(new_year) != SATURDAY:  # a Saturday New Year's Day is not observed (Friday Dec 31 trades)
        out.append(_closed_day(_observed(new_year), "new_year"))
    out.append(_closed_day(easter(year) - 2, "good_friday"))
    christmas = days_from_civil(year, 12, 25)
    if MONDAY < weekday(christmas) <= FRIDAY:
        out.append(_early_close(christmas - 1, "christmas_eve", 13, 45))
    out.append(_closed_day(_observed(christmas), "christmas"))
    halts = [
        (_nth_weekday(year, 1, MONDAY, 3), "mlk_day"),
        (_nth_weekday(year, 2, MONDAY, 3), "presidents_day"),
        (_last_weekday(year, 5, MONDAY), "memorial_day"),
        (_observed(days_from_civil(year, 7, 4)), "independence_day"),
        (_nth_weekday(year, 9, MONDAY, 1), "labor_day"),
        (_nth_weekday(year, 11, THURSDAY, 4), "thanksgiving"),
    ]
    if year >= 2022:
        halts.append((_observed(days_from_civil(year, 6, 19)), "juneteenth"))
    for days, code in halts:
        hour, minute = (13, 0) if weekday(days) == FRIDAY else (14, 30)
        out.append(_early_close(days, code, hour, minute))
    friday = (14, 45) if year >= 2024 else (13, 45)  # CME moved the metals close to 13:45 Chicago in 2024
    out.append(_early_close(_nth_weekday(year, 11, THURSDAY, 4) + 1, "thanksgiving_friday", *friday))
    return tuple(sorted(out, key=lambda closure: closure.start))


def holiday_closure(utc_seconds: float) -> Closure | None:
    """The holiday closure that covers this moment, if any."""
    year = civil_from_days(int((utc_seconds + new_york_offset(utc_seconds)) // DAY))[0]
    for y in (year - 1, year, year + 1):  # a closure starts the evening before its date (Jan 1's on Dec 31)
        for closure in holidays(y):
            if closure.start <= utc_seconds < closure.end:
                return closure
    return None


def calendar_open(utc_seconds: float) -> bool:
    """Whether gold trades at this moment: the hours above (``is_open``) and no holiday closure."""
    return is_open(utc_seconds) and holiday_closure(utc_seconds) is None


def calendar_closed(utc_seconds: float) -> bool:
    """The live filter's rule (``closed_hours``): the market is closed at this moment (``calendar_open``)."""
    return not calendar_open(utc_seconds)


def next_calendar_open(utc_seconds: float, limit: int = 7 * DAY) -> int | None:
    """The first moment, from this one on, at which ``calendar_open`` holds (None within ``limit``).

    Every change of the calendar falls on a quarter hour, so the quarter hours after this moment are enough.
    """
    t = int(utc_seconds)
    if calendar_open(t):
        return t
    quarter = 15 * 60
    t = (t // quarter + 1) * quarter
    end = int(utc_seconds) + limit
    while t <= end:
        if calendar_open(t):
            return t
        t += quarter
    return None
