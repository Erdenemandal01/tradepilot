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
