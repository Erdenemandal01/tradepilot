"""Assumed broker hours for spot gold (core/sessions.py)."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from backend.app.core import sessions as ss


def ts(text: str) -> int:
    return int(datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc).timestamp())


@pytest.mark.parametrize("year", [1970, 2000, 2024, 2025, 2026, 2027, 2100])
def test_date_arithmetic_matches_the_standard_library(year: int) -> None:
    for month in range(1, 13):
        days = ss.days_from_civil(year, month, 15)
        expected = (datetime(year, month, 15, tzinfo=timezone.utc) - datetime(1970, 1, 1, tzinfo=timezone.utc)).days
        assert days == expected
        assert ss.civil_from_days(days) == (year, month, 15)
        assert ss.weekday(days) == datetime(year, month, 15).weekday()


@pytest.mark.parametrize(
    "year, start, end",
    [
        (2025, "2025-03-09 07:00", "2025-11-02 06:00"),
        (2026, "2026-03-08 07:00", "2026-11-01 06:00"),
        (2027, "2027-03-14 07:00", "2027-11-07 06:00"),
    ],
)
def test_us_summer_time_bounds(year: int, start: str, end: str) -> None:
    assert ss.us_summer_bounds(year) == (ts(start), ts(end))


def test_new_york_offset_switches_on_both_us_dates() -> None:
    assert ss.new_york_offset(ts("2026-03-08 06:59")) == -5 * 3600
    assert ss.new_york_offset(ts("2026-03-08 07:00")) == -4 * 3600
    assert ss.new_york_offset(ts("2026-11-01 05:59")) == -4 * 3600
    assert ss.new_york_offset(ts("2026-11-01 06:00")) == -5 * 3600


def test_daily_break_is_17_to_18_new_york_in_winter_and_summer() -> None:
    # Winter (UTC-5): 22:00-23:00 UTC. Tuesday 2026-01-13.
    assert ss.is_open(ts("2026-01-13 21:59"))
    assert not ss.is_open(ts("2026-01-13 22:00"))
    assert not ss.is_open(ts("2026-01-13 22:59"))
    assert ss.is_open(ts("2026-01-13 23:00"))
    # Summer (UTC-4): 21:00-22:00 UTC. Tuesday 2026-07-14.
    assert ss.is_open(ts("2026-07-14 20:59"))
    assert not ss.is_open(ts("2026-07-14 21:00"))
    assert ss.is_open(ts("2026-07-14 22:00"))


def test_friday_close_and_sunday_open() -> None:
    # Winter: Friday 2026-01-16 closes 22:00 UTC, Sunday 2026-01-18 opens 23:00 UTC.
    assert ss.is_open(ts("2026-01-16 21:59"))
    assert not ss.is_open(ts("2026-01-16 22:00"))
    assert not ss.is_open(ts("2026-01-17 12:00"))  # Saturday
    assert not ss.is_open(ts("2026-01-18 22:59"))
    assert ss.is_open(ts("2026-01-18 23:00"))
    # Summer: Friday 2026-07-17 closes 21:00 UTC, Sunday 2026-07-19 opens 22:00 UTC.
    assert ss.is_open(ts("2026-07-17 20:59"))
    assert not ss.is_open(ts("2026-07-17 21:00"))
    assert not ss.is_open(ts("2026-07-19 21:59"))
    assert ss.is_open(ts("2026-07-19 22:00"))


def test_the_weekend_of_the_spring_switch() -> None:
    # 2026-03-08 is the switch Sunday: the open at 18:00 New York is already summer time (22:00 UTC).
    assert not ss.is_open(ts("2026-03-08 21:59"))
    assert ss.is_open(ts("2026-03-08 22:00"))
    # The Friday before was winter time: close at 22:00 UTC.
    assert ss.is_open(ts("2026-03-06 21:45"))
    assert not ss.is_open(ts("2026-03-06 22:00"))


def test_the_weekend_of_the_autumn_switch() -> None:
    # Friday 2026-10-30 is summer time: close at 21:00 UTC; Sunday 2026-11-01 opens at 23:00 UTC (winter).
    assert ss.is_open(ts("2026-10-30 20:45"))
    assert not ss.is_open(ts("2026-10-30 21:00"))
    assert not ss.is_open(ts("2026-11-01 22:45"))
    assert ss.is_open(ts("2026-11-01 23:00"))


def test_candle_open_needs_the_whole_candle() -> None:
    assert ss.candle_open(ts("2026-01-13 21:45"))
    assert not ss.candle_open(ts("2026-01-13 22:00"))
    assert ss.candle_open(ts("2026-01-13 23:00"))
    # A 30-minute window that runs into the break is not open as a whole.
    assert not ss.candle_open(ts("2026-01-13 21:45"), seconds=1800)


def test_the_label_says_it_is_an_assumption() -> None:
    assert "assumed" in ss.HOURS_LABEL and "holidays unknown" in ss.HOURS_LABEL


# --- the broker calendar: gold's hours plus CME's holiday schedule (2026-12-17) ---------------------------------


@pytest.mark.parametrize(
    "year, month, day", [(2024, 3, 31), (2025, 4, 20), (2026, 4, 5), (2027, 3, 28), (2028, 4, 16), (2038, 4, 25)]
)
def test_easter_sunday(year: int, month: int, day: int) -> None:
    assert ss.civil_from_days(ss.easter(year)) == (year, month, day)


@pytest.mark.parametrize(
    "moment, closed, code",
    [
        # Christmas 2026 (a Friday): an early close at 13:45 New York on Thursday, closed until Sunday 18:00.
        ("2026-12-24 18:30", False, None),
        ("2026-12-24 18:45", True, "christmas_eve"),
        ("2026-12-24 23:00", True, "christmas"),
        ("2026-12-25 15:00", True, "christmas"),
        ("2026-12-27 22:59", True, None),  # the weekend
        ("2026-12-27 23:00", False, None),  # Sunday 18:00 New York
        # New Year 2027 (a Friday): Thursday a normal day to 17:00, closed to Sunday 18:00.
        ("2026-12-31 21:59", False, None),
        ("2026-12-31 22:30", True, None),  # the daily break
        ("2026-12-31 23:00", True, "new_year"),
        ("2027-01-01 15:00", True, "new_year"),
        ("2027-01-03 23:00", False, None),
        # Martin Luther King Jr. Day: a halt from 14:30 to 18:00 New York.
        ("2027-01-18 19:29", False, None),
        ("2027-01-18 19:30", True, "mlk_day"),
        ("2027-01-18 23:00", False, None),
        # Good Friday 2027, after the summer-time switch: Thursday ends 17:00, reopen Sunday 18:00 (22:00 UTC).
        ("2027-03-25 20:59", False, None),
        ("2027-03-25 22:00", True, "good_friday"),
        ("2027-03-26 15:00", True, "good_friday"),
        ("2027-03-28 21:59", True, None),
        ("2027-03-28 22:00", False, None),
        # Juneteenth 2027 on Friday June 18: an early close at 13:00 New York.
        ("2027-06-18 16:59", False, None),
        ("2027-06-18 17:00", True, "juneteenth"),
        # The Friday after Thanksgiving 2027: 14:45 New York.
        ("2027-11-26 19:44", False, None),
        ("2027-11-26 19:45", True, "thanksgiving_friday"),
        # Christmas 2027 on a Saturday: observed Friday December 24, closed all day; Thursday a normal day.
        ("2027-12-23 21:59", False, None),
        ("2027-12-24 15:00", True, "christmas"),
        ("2027-12-26 23:00", False, None),
        # New Year 2028 on a Saturday: not observed, Friday December 31 trades.
        ("2027-12-31 15:00", False, None),
        # Christmas 2022 on a Sunday: Monday December 26 closed, no Sunday open, reopen Monday 18:00.
        ("2022-12-25 23:30", True, "christmas"),
        ("2022-12-26 15:00", True, "christmas"),
        ("2022-12-26 23:00", False, None),
        # Christmas 2023 on a Monday: no Sunday open, no early close the day before.
        ("2023-12-24 23:30", True, "christmas"),
        ("2023-12-25 23:00", False, None),
        # New Year 2023 on a Sunday: Monday January 2 closed.
        ("2023-01-02 15:00", True, "new_year"),
        ("2023-01-02 23:00", False, None),
    ],
)
def test_golds_holiday_calendar(moment: str, closed: bool, code: str | None) -> None:
    t = ts(moment)
    assert ss.calendar_closed(t) is closed and ss.calendar_open(t) is (not closed)
    closure = ss.holiday_closure(t)
    assert (closure.code if closure else None) == code


def test_holidays_are_minute_aligned_and_known_by_kind() -> None:
    for year in range(2022, 2031):
        closures = ss.holidays(year)
        assert closures == tuple(sorted(closures, key=lambda c: c.start))
        wanted = {"good_friday", "christmas", "thanksgiving", "labor_day"}
        if ss.weekday(ss.days_from_civil(year, 1, 1)) != ss.SATURDAY:
            wanted.add("new_year")  # a Saturday New Year's Day is not observed
        assert {c.code for c in closures} >= wanted, year
        for c in closures:
            assert c.start % 900 == 0 and c.end % 900 == 0 and c.start < c.end
            assert c.kind in (ss.CLOSED, ss.EARLY_CLOSE)
            assert (c.end - c.start) <= ss.DAY
    # Christmas Eve's early close only when Christmas falls Tuesday to Friday.
    for year, eve in ((2022, False), (2023, False), (2024, True), (2025, True), (2026, True), (2027, False)):
        assert any(c.code == "christmas_eve" for c in ss.holidays(year)) is eve, year
    assert "juneteenth" not in {c.code for c in ss.holidays(2021)}  # observed by CME from 2022


def _utc(seconds: int) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%d %H:%M")


def test_the_exact_holiday_table_of_2026_and_2027() -> None:
    expected = [
        ("new_year", "closed", (2026, 1, 1), "2025-12-31 23:00", "2026-01-01 23:00"),
        ("mlk_day", "early_close", (2026, 1, 19), "2026-01-19 19:30", "2026-01-19 23:00"),
        ("presidents_day", "early_close", (2026, 2, 16), "2026-02-16 19:30", "2026-02-16 23:00"),
        ("good_friday", "closed", (2026, 4, 3), "2026-04-02 22:00", "2026-04-03 22:00"),
        ("memorial_day", "early_close", (2026, 5, 25), "2026-05-25 18:30", "2026-05-25 22:00"),
        ("juneteenth", "early_close", (2026, 6, 19), "2026-06-19 17:00", "2026-06-19 22:00"),
        ("independence_day", "early_close", (2026, 7, 3), "2026-07-03 17:00", "2026-07-03 22:00"),
        ("labor_day", "early_close", (2026, 9, 7), "2026-09-07 18:30", "2026-09-07 22:00"),
        ("thanksgiving", "early_close", (2026, 11, 26), "2026-11-26 19:30", "2026-11-26 23:00"),
        ("thanksgiving_friday", "early_close", (2026, 11, 27), "2026-11-27 19:45", "2026-11-27 23:00"),
        ("christmas_eve", "early_close", (2026, 12, 24), "2026-12-24 18:45", "2026-12-24 23:00"),
        ("christmas", "closed", (2026, 12, 25), "2026-12-24 23:00", "2026-12-25 23:00"),
        ("new_year", "closed", (2027, 1, 1), "2026-12-31 23:00", "2027-01-01 23:00"),
        ("mlk_day", "early_close", (2027, 1, 18), "2027-01-18 19:30", "2027-01-18 23:00"),
        ("presidents_day", "early_close", (2027, 2, 15), "2027-02-15 19:30", "2027-02-15 23:00"),
        ("good_friday", "closed", (2027, 3, 26), "2027-03-25 22:00", "2027-03-26 22:00"),
        ("memorial_day", "early_close", (2027, 5, 31), "2027-05-31 18:30", "2027-05-31 22:00"),
        ("juneteenth", "early_close", (2027, 6, 18), "2027-06-18 17:00", "2027-06-18 22:00"),
        ("independence_day", "early_close", (2027, 7, 5), "2027-07-05 18:30", "2027-07-05 22:00"),
        ("labor_day", "early_close", (2027, 9, 6), "2027-09-06 18:30", "2027-09-06 22:00"),
        ("thanksgiving", "early_close", (2027, 11, 25), "2027-11-25 19:30", "2027-11-25 23:00"),
        ("thanksgiving_friday", "early_close", (2027, 11, 26), "2027-11-26 19:45", "2027-11-26 23:00"),
        ("christmas", "closed", (2027, 12, 24), "2027-12-23 23:00", "2027-12-24 23:00"),
    ]
    got = [(c.code, c.kind, c.date, _utc(c.start), _utc(c.end)) for year in (2026, 2027) for c in ss.holidays(year)]
    assert got == expected


def test_outside_the_holidays_the_calendar_is_the_hours_model_and_in_winter_the_old_rule() -> None:
    # The calendar only adds holiday closures to is_open; and from 2026-11-01 to the 2027 summer-time switch it equals
    # the old live rule (pricecheck.probably_closed) at every quarter hour outside them: only holidays change now.
    from backend.app.core.pricecheck import probably_closed

    for t in range(ts("2026-01-01 00:00"), ts("2028-01-01 00:00"), 3600):
        if ss.holiday_closure(t) is None:
            assert ss.calendar_open(t) is ss.is_open(t), t
    for t in range(ts("2026-11-01 06:00"), ts("2027-03-14 07:00"), 900):
        if ss.holiday_closure(t) is None:
            assert ss.calendar_closed(t) is probably_closed(t), t


@pytest.mark.parametrize(
    "moment, closed",
    [
        ("2027-03-14 22:00", False),  # the first summer Sunday opens at 18:00 New York = 22:00 UTC
        ("2027-03-15 21:30", True),  # the daily break is now 21:00-22:00 UTC
        ("2027-03-15 22:30", False),
        ("2027-03-19 21:00", True),  # the Friday close is now 21:00 UTC
    ],
)
def test_the_calendar_follows_us_summer_time(moment: str, closed: bool) -> None:
    assert ss.calendar_closed(ts(moment)) is closed


def test_the_research_hours_stay_without_holidays() -> None:
    # The level-hit model was fitted under is_open and HOURS_LABEL (analysis.py rejects another label): both stay.
    assert ss.is_open(ts("2026-12-25 15:00")) is True
    assert "holidays unknown" in ss.HOURS_LABEL and "holiday" in ss.CALENDAR_LABEL


def test_the_next_open_moment() -> None:
    assert ss.next_calendar_open(ts("2026-12-25 15:00")) == ts("2026-12-27 23:00")
    assert ss.next_calendar_open(ts("2026-12-24 19:07") + 31) == ts("2026-12-27 23:00")
    assert ss.next_calendar_open(ts("2027-01-18 20:00")) == ts("2027-01-18 23:00")
    assert ss.next_calendar_open(ts("2026-12-22 12:00") + 7) == ts("2026-12-22 12:00") + 7  # open now: now
    assert ss.next_calendar_open(ts("2026-12-25 15:00"), limit=3600) is None
