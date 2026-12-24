"""core/volcone_daily.py: the cone's model version 2, from daily spot closes (docs/prereg/2026-12-23-volcone-v2-daily.md).

Every price here is invented (random walks and small series worked out by hand); the owner's daily file is never read,
looked for or needed. Where a formula matters it is compared with a slow version written from the pre-registration's
words with ``datetime`` and plain loops, not with the module's own helpers.
"""

from __future__ import annotations

import datetime as dt
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from backend.app.core import sessions
from backend.app.core import volcone as v1
from backend.app.core import volcone_daily as vd
from backend.tests import test_guards as guards

DAY = 86400
EPOCH = dt.date(1970, 1, 1)
FIRST = dt.date(1974, 12, 31)
PROBS = {"p025": 0.025, "p16": 0.16, "p50": 0.5, "p84": 0.84, "p975": 0.975}
FEED = ("binance", "XAUUSDT")
WIDE = {"p025": 1.0, "p16": 2.0, "p84": 1e8, "p975": 1e9}

# CME's full closures of the forward log's years, typed by hand (Christmas 2027 is a Saturday, seen on the Friday; New
# Year's Day 2028 is a Saturday, not observed).
CLOSED_DATES = {
    dt.date(2025, 12, 25), dt.date(2026, 1, 1), dt.date(2026, 4, 3), dt.date(2026, 12, 25), dt.date(2027, 1, 1),
    dt.date(2027, 3, 26), dt.date(2027, 12, 24), dt.date(2028, 4, 14), dt.date(2028, 12, 25), dt.date(2029, 1, 1),
    dt.date(2029, 3, 30), dt.date(2029, 12, 25), dt.date(2030, 1, 1), dt.date(2030, 4, 19), dt.date(2030, 12, 25),
}  # fmt: skip


def number(date: dt.date) -> int:
    return (date - EPOCH).days


def utc(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> int:
    return number(dt.date(year, month, day)) * DAY + hour * 3600 + minute * 60


def weekdays(count: int, first: dt.date = FIRST) -> np.ndarray:
    """The first ``count`` Mondays to Fridays from ``first`` on, as day numbers."""
    span = np.arange(number(first), number(first) + 2 * count + 7)
    return span[(span + 3) % 7 < 5][:count]


def invented(count: int, *, seed: int = 1, sd: float = 0.01, price: float = 200.0) -> tuple[np.ndarray, np.ndarray]:
    """(day numbers, closes) of a random walk, with a few weekdays missing as a vendor's file has them."""
    rng = np.random.default_rng(seed)
    day = weekdays(count + count // 50)
    keep = np.ones(len(day), dtype=bool)
    keep[rng.choice(np.arange(5, len(day) - 5), size=len(day) - count, replace=False)] = False
    return day[keep], price * np.exp(np.cumsum(rng.standard_normal(count) * sd))


def series(day, close, *, wick: float = 0.004) -> vd.Daily:
    close = np.asarray(close, dtype=float)
    return vd.prepare(day, close * (1 + wick), close * (1 - wick), close)


@pytest.fixture(scope="module")
def daily() -> vd.Daily:
    """About sixteen years of invented rows (4,150 used)."""
    return series(*invented(4151))


# --- slow versions, from the words of the pre-registration ----------------------------------------------------------


def slow_percentile(values: list[float], p: float) -> float:
    """Linear interpolation between the two order statistics around p * (n - 1)."""
    x = sorted(values)
    at = p * (len(x) - 1)
    low = math.floor(at)
    high = min(low + 1, len(x) - 1)
    return x[low] + (at - low) * (x[high] - x[low])


def slow_band(day: list[int], close: list[float], last: int, years10: bool, k: int) -> tuple[int, dict[str, float]]:
    """(number of k-row returns, their percentiles) from the rows up to and including ``last``."""
    rows = [i for i in range(last + 1) if not years10 or day[i] >= day[last] - 3652]
    returns = [math.log(close[i + k] / close[i]) for i in rows if i + k <= last]
    return len(returns), {key: slow_percentile(returns, p) for key, p in PROBS.items()}


def new_york(t: int) -> dt.datetime:
    """New York's wall clock: summer time from the second Sunday of March 07:00 UTC to the first of November 06:00."""
    at = dt.datetime(1970, 1, 1) + dt.timedelta(seconds=int(t))

    def sunday(month: int, nth: int, hour: int) -> dt.datetime:
        first = dt.datetime(at.year, month, 1, hour)
        return first + dt.timedelta(days=(6 - first.weekday()) % 7 + 7 * (nth - 1))

    return at - dt.timedelta(hours=4 if sunday(3, 2, 7) <= at < sunday(11, 1, 6) else 5)


def slow_session(t: int) -> dt.date:
    wall = new_york(t)
    return wall.date() + dt.timedelta(days=1 if wall.hour >= 18 else 0)


def slow_trading(date: dt.date) -> bool:
    return date.weekday() < 5 and date not in CLOSED_DATES


def slow_end(t: int, k: int) -> int:
    """Walk forward one calendar day at a time until k trading days have been met."""
    date, days = slow_session(t), 0
    while k:
        days += 1
        k -= slow_trading(date + dt.timedelta(days=days))
    return t + days * DAY


# --- the core rules -------------------------------------------------------------------------------------------------


def test_the_module_keeps_the_core_rules():
    source = Path(vd.__file__).read_text(encoding="utf-8")
    assert guards.core_violations(source) == [] and guards.third_party_violations(source) == []
    assert guards.token_violations(source, guards.FORBIDDEN_TRADING_TOKENS) == []
    assert {module for module, _ in guards.imports(source) if module.startswith("backend")} == {"backend.app.core"}
    assert "сигнал" not in source.casefold()
    assert vd.MODEL_VERSION == 2 and v1.MODEL_VERSION == 1
    assert vd.FIRST_DATE == number(FIRST) and vd.GRID_DAY == number(dt.date(2025, 12, 15))
    assert dt.date(2025, 12, 15).weekday() == 0 and vd.ORIGIN_SECOND == 4 * 3600


# --- the daily rows -------------------------------------------------------------------------------------------------


def test_the_rows_used_start_at_the_first_date_and_leave_out_the_newest():
    early = weekdays(300, dt.date(1973, 11, 7))
    later = weekdays(400)
    day = np.concatenate([early[early < number(FIRST)], later])
    close = 100 + 0.01 * np.arange(len(day))
    used = series(day, close)
    assert len(used) == 399 and used.day[0] == number(FIRST) and used.day[-1] == later[-2]
    assert used.close.tolist() == close[-400:-1].tolist() and used.logc.tolist() == np.log(close[-400:-1]).tolist()
    close[:] = 1.0  # the series is a copy
    assert used.close[0] != 1.0
    # nothing before the first date matters, not even a gap or a jump there
    lone = np.concatenate([[number(dt.date(1970, 1, 5))], later])
    assert series(lone, np.concatenate([[1.0], np.full(400, 100.0)])).day[0] == number(FIRST)


def test_this_weeks_sunday_row_is_left_out_and_any_other_weekend_row_refuses_the_file():
    monday = dt.date(1975, 6, 16)
    upto = [d for d in weekdays(300).tolist() if d <= number(monday)]
    sunday = number(monday) - 1

    def used(day: list[int]) -> vd.Daily:
        return series(sorted(day), np.full(len(day), 100.0))

    plain = used(upto)
    assert plain.day[-1] == number(dt.date(1975, 6, 13))  # Monday, the newest row, is never used
    assert used(upto + [sunday]).day.tolist() == plain.day.tolist()  # a Monday export with its Sunday row
    assert used([d for d in upto if d < sunday] + [sunday]).day.tolist() == plain.day.tolist()  # an export on Sunday
    friday = upto + [number(monday) + n for n in range(1, 5)]
    assert used(friday + [sunday]).day.tolist() == friday[:-1]  # five days old: still left out
    for extra in (sunday - 7, sunday - 1, number(monday) - 9):  # an earlier Sunday, this Saturday, an earlier Saturday
        with pytest.raises(vd.DailyError) as error:
            used(upto + [extra])
        assert error.value.code == "weekend_row"
    # exactly seven days older than the newest row is no longer this week's
    with pytest.raises(vd.DailyError) as error:
        used([d for d in upto if d < sunday] + [sunday - 7, sunday])
    assert error.value.code == "weekend_row"


def test_a_broken_file_is_refused_with_a_code_and_never_a_price():
    day = weekdays(300)
    good = np.full(300, 123.45)

    def code(d=day, h=None, lo=None, c=good) -> str:
        with pytest.raises(vd.DailyError) as error:
            vd.prepare(d, c if h is None else h, c if lo is None else lo, c)
        assert "123" not in str(error.value) and isinstance(error.value, ValueError)
        return error.value.code

    def but(index: int, value: float) -> np.ndarray:
        out = good.copy()
        out[index] = value
        return out

    assert vd.prepare(day, good, good, good).close[0] == 123.45
    assert code(d=day[:-1]) == "shape"
    assert code(d=day[::-1]) == code(d=np.concatenate([day[:-1], day[-2:-1]])) == "order"
    assert code(d=day[:1], c=good[:1]) == "order"
    assert code(lo=but(7, 0.0)) == code(h=but(7, math.inf)) == code(c=but(7, math.nan), h=good, lo=good) == "price"
    assert code(h=but(7, 123.44)) == code(lo=but(7, 123.46)) == "ohlc"
    assert code(d=weekdays(300, dt.date(1975, 1, 1))) == code(d=weekdays(300, dt.date(1960, 1, 1))) == "start_missing"
    assert code(d=day[:2], c=good[:2]) == "too_few_rows"  # one usable row: no return
    assert code(d=np.concatenate([day[:100], day[106:], day[-1:] + 7])[:300], c=good[: 295]) == "gap"
    jump = np.where(np.arange(300) < 150, 100.0, 100.0 * math.exp(0.2501))
    assert code(c=jump) == "implausible_return"
    vd.prepare(day, jump, np.minimum(jump, 100.0), np.where(np.arange(300) < 150, 100.0, 100.0 * math.exp(0.2499)))
    # the unfinished newest row is not looked at
    vd.prepare(day, but(-1, 999.0), good, but(-1, 999.0))


def test_the_gap_limit_is_seven_calendar_days():
    day = weekdays(300)
    monday = int(np.flatnonzero((day + 3) % 7 == 0)[20])

    def without(rows: int) -> np.ndarray:  # the ``rows`` weekdays after a Monday are missing
        return np.delete(day, np.arange(monday + 1, monday + 1 + rows))

    assert np.diff(series(without(4), np.full(296, 50.0)).day).max() == 7  # Monday to Monday
    with pytest.raises(vd.DailyError) as error:
        series(without(5), np.full(295, 50.0))
    assert error.value.code == "gap"


def test_a_row_is_used_from_two_days_after_its_date_on(daily):
    for i in (1200, 1201, 1202, 1203, 1204, 4149):
        d = int(daily.day[i])
        assert vd.last_usable(daily, (d + 2) * DAY - 1) == i - 1
        assert vd.last_usable(daily, (d + 2) * DAY) == i
    assert vd.last_usable(daily, int(daily.day[0] + 2) * DAY - 1) == -1
    assert vd.last_usable(daily, int(daily.day[-1] + 90) * DAY) == len(daily) - 1  # the file's newest row never


# --- one model ------------------------------------------------------------------------------------------------------


def test_the_percentiles_of_a_small_series_worked_out_by_hand(monkeypatch):
    monkeypatch.setattr(vd, "MIN_SAMPLES", 2)
    monkeypatch.setattr(vd, "MIN_SEPARATE", 1)
    # log closes in hundredths: 0, 1, 0, 3, 2, 2 -> one-row returns 1, -1, 3, -1, 0; two-row returns 0, 2, 2, -1
    level = np.array([0, 1, 0, 3, 2, 2, 9]) / 100  # the last row is the unfinished one
    small = series(weekdays(7), 80 * np.exp(level))
    model = vd.returns_model(small, last=5, lookback="all", sessions_ahead=2)
    assert model["available"] and model["samples"] == 4 and model["separate"] == 2
    assert (model["first_date"], model["last_date"]) == (number(FIRST), int(small.day[5]))
    # five values -1 -1 0 1 3: positions 0.1, 0.64, 2, 3.36, 3.9 -> -1, -1, 0, 1.72, 2.8
    assert model["quantiles"][0] == pytest.approx([-0.01, -0.01, 0.0, 0.0172, 0.028], abs=1e-14)
    # four values -1 0 2 2: positions 0.075, 0.48, 1.5, 2.52, 2.925 -> -0.925, -0.52, 1, 2, 2
    assert model["quantiles"][1] == pytest.approx([-0.00925, -0.0052, 0.01, 0.02, 0.02], abs=1e-14)
    # from the rows up to index 3 only: 1, -1, 3 -> positions 0.05, 0.32, 1, 1.68, 1.95
    early = vd.returns_model(small, last=3, lookback="all", sessions_ahead=1)
    assert early["quantiles"][0] == pytest.approx([-0.009, -0.0036, 0.01, 0.0236, 0.029], abs=1e-14)


@pytest.mark.parametrize("lookback", ["all", "10y"])
def test_a_model_equals_a_slow_version_from_the_words(daily, lookback):
    day, close = daily.day.tolist(), daily.close.tolist()
    for last in (2700, 3333, 4149):
        for k in (1, 5):
            model = vd.returns_model(daily, last=last, lookback=lookback, sessions_ahead=k)
            assert model["available"] and len(model["quantiles"]) == k
            for j in range(1, k + 1):
                count, expected = slow_band(day, close, last, lookback == "10y", j)
                assert model["quantiles"][j - 1] == pytest.approx([expected[key] for key in vd.PRICE_KEYS], abs=1e-12)
            assert model["samples"] == count  # at the horizon itself


def test_both_lookbacks_take_the_rows_the_text_names(daily):
    last = 4149
    end = EPOCH + dt.timedelta(days=int(daily.day[last]))
    whole = vd.returns_model(daily, last=last, lookback="all", sessions_ahead=5)
    ten = vd.returns_model(daily, last=last, lookback="10y", sessions_ahead=5)
    assert whole["first_date"] == number(FIRST) and whole["samples"] == last + 1 - 5 and whole["separate"] == last // 5
    first = min(d for d in daily.day.tolist() if d >= number(end) - 3652)
    rows = int((daily.day[: last + 1] >= first).sum())
    assert ten["first_date"] == first and ten["samples"] == rows - 5 and ten["separate"] == (rows - 1) // 5
    assert ten["last_date"] == whole["last_date"] == number(end) and ten["lookback_days"] == 3652
    # a row exactly 3,652 days before the last one belongs to the ten years
    on_the_edge = [i for i in range(2700, 4150) if int(daily.day[i]) - 3652 in set(daily.day.tolist())]
    model = vd.returns_model(daily, last=on_the_edge[0], lookback="10y", sessions_ahead=1)
    assert model["first_date"] == int(daily.day[on_the_edge[0]]) - 3652


def test_ten_years_need_a_ten_year_span_never_a_shorter_window(daily):
    enough = int(np.searchsorted(daily.day, number(FIRST) + 3652))
    assert vd.returns_model(daily, last=enough, lookback="10y", sessions_ahead=1)["available"]
    short = vd.returns_model(daily, last=enough - 1, lookback="10y", sessions_ahead=1)
    assert not short["available"] and short["reason"] == "history_too_short" and short["quantiles"] == []
    assert short["need_days"] == 3652 and short["have_days"] == int(daily.day[enough - 1]) - number(FIRST) < 3652
    assert vd.returns_model(daily, last=enough - 1, lookback="all", sessions_ahead=1)["available"]
    # a span of exactly 3,652 days is ten years: Wednesday 1 January 1975 to Monday 31 December 1984
    day = weekdays(2800, dt.date(1975, 1, 1))
    flat = np.full(len(day), 9.0)
    exact = vd.Daily(day, flat, flat, flat, np.log(flat))
    last = int(np.searchsorted(day, number(dt.date(1984, 12, 31))))
    assert day[last] - day[0] == 3652 and vd.returns_model(exact, last=last, lookback="10y", sessions_ahead=1)["available"]
    assert vd.returns_model(exact, last=last - 1, lookback="10y", sessions_ahead=1)["reason"] == "history_too_short"
    assert vd.returns_model(daily, last=-1, lookback="all", sessions_ahead=1)["reason"] == "history_too_short"


def test_too_few_windows_or_returns_are_unavailable_at_the_exact_limits(daily):
    def reason(last: int, k: int):
        model = vd.returns_model(daily, last=last, lookback="all", sessions_ahead=k)
        assert model["available"] is (model["reason"] is None) and bool(model["quantiles"]) is model["available"]
        return model["reason"]

    assert (reason(999, 1), reason(1000, 1)) == ("too_few_samples", None)  # 1,001 rows give 1,000 one-day returns
    assert (reason(199, 1), reason(200, 1)) == ("too_few_separate", "too_few_samples")
    assert (reason(999, 5), reason(1000, 5)) == ("too_few_separate", "too_few_samples")  # 200 windows, 996 returns
    assert (reason(1003, 5), reason(1004, 5)) == ("too_few_samples", None)


def test_the_expected_origins_follow_from_the_number_of_rows():
    rows = 13387  # used rows of the registered file (its structure, named in the text): no price is needed to count
    assert vd.EXPECTED_ORIGINS["1d"]["all"] == len([i for i in range(0, rows - 1) if i >= 1000]) == 12386
    assert vd.EXPECTED_ORIGINS["5d"]["all"] == len([i for i in range(0, rows - 5, 5) if i >= 1004]) == 2476
    first = rows - 1 - vd.EXPECTED_ORIGINS["1d"]["10y"]  # the row the ten-year series start at, the same in both
    assert first % 5 == 0 and vd.EXPECTED_ORIGINS["5d"]["10y"] == len(range(first, rows - 5, 5)) == 2174


# --- trading days ----------------------------------------------------------------------------------------------------


def test_trading_days_equal_a_calendar_typed_by_hand():
    date = dt.date(2025, 12, 1)
    while date < dt.date(2031, 1, 1):
        assert vd.is_trading_day(number(date)) is slow_trading(date), date
        date += dt.timedelta(days=1)


def test_the_end_is_the_same_utc_time_k_trading_days_later():
    def end(k: int, *start: int) -> int:
        return vd.end_time(utc(*start), k)

    assert end(1, 2026, 12, 15, 4) == utc(2026, 12, 16, 4)
    assert end(1, 2026, 12, 18, 4) == utc(2026, 12, 21, 4)  # a Friday: 72 hours
    # Christmas 2026 (a Friday) and New Year 2027 (a Friday)
    assert end(1, 2026, 12, 24, 4) == utc(2026, 12, 28, 4)
    assert end(5, 2026, 12, 23, 4) == utc(2026, 12, 31, 4) and end(5, 2026, 12, 24, 4) == utc(2027, 1, 4, 4)
    # Christmas 2027 is seen on Friday 24 December; New Year's Day 2028, a Saturday, closes nothing more
    assert end(1, 2027, 12, 23, 4) == utc(2027, 12, 27, 4) and end(1, 2027, 12, 31, 4) == utc(2028, 1, 3, 4)
    # Good Friday 2026; US holidays with an early close are trading days
    assert end(1, 2026, 4, 2, 4) == utc(2026, 4, 6, 4) and end(5, 2026, 4, 2, 4) == utc(2026, 4, 10, 4)
    assert end(1, 2026, 11, 25, 4) == utc(2026, 11, 26, 4) and end(1, 2026, 7, 2, 4) == utc(2026, 7, 3, 4)
    # the New York clock changes on 8 March and 1 November 2026: the UTC time stays
    assert end(1, 2026, 3, 6, 20) == utc(2026, 3, 9, 20) and end(5, 2026, 10, 30, 4) == utc(2026, 11, 6, 4)
    # the trading date turns at 18:00 New York: 22:45 UTC in winter belongs to the day, 23:00 UTC to the next one
    assert vd.session_day(utc(2026, 12, 16, 22, 45)) == number(dt.date(2026, 12, 16))
    assert vd.session_day(utc(2026, 12, 16, 23)) == number(dt.date(2026, 12, 17))
    assert vd.session_day(utc(2026, 7, 15, 21, 45)) == number(dt.date(2026, 7, 15))
    assert vd.session_day(utc(2026, 7, 15, 22)) == number(dt.date(2026, 7, 16))
    assert end(1, 2026, 12, 17, 22, 45) == utc(2026, 12, 18, 22, 45)  # Thursday's break: to Friday
    assert end(1, 2026, 12, 17, 23) == utc(2026, 12, 20, 23)  # already Friday's session: to Sunday evening, Monday's


def test_ends_and_sessions_equal_a_slow_walk_through_the_days():
    checked = 0
    for start in ((2025, 12, 12), (2026, 3, 1), (2026, 3, 30), (2026, 10, 20), (2026, 12, 14), (2027, 12, 13), (2028, 4, 5)):
        for t in range(utc(*start), utc(*start) + 25 * DAY, 2700):
            assert vd.session_day(t) == number(slow_session(t)), t
            if slow_trading(slow_session(t)):
                assert [vd.end_time(t, k) for k in range(1, 6)] == [slow_end(t, k) for k in range(1, 6)], t
                checked += 1
    assert checked > 3500


def test_a_cone_starts_only_while_the_market_is_open_on_a_trading_day():
    # Sunday 17:00 New York: version 1 calls the hour before the reopening open, this model does not
    for sunday in (utc(2026, 12, 20, 22), utc(2026, 7, 19, 21)):  # winter and summer time
        assert new_york(sunday).hour == 17 and v1.state_at(sunday) == "open"
        for minutes in (0, 15, 45):
            assert not vd.market_open(sunday + minutes * 60)
        assert vd.market_open(sunday + 3600) and not vd.market_open(sunday - 900)
    # the same hour before a holiday ends (Christmas 2025, a Thursday; New Year 2026)
    for holiday in (utc(2025, 12, 25, 22), utc(2026, 1, 1, 22)):
        assert v1.state_at(holiday) == "open" and not vd.market_open(holiday) and vd.market_open(holiday + 3600)
    assert vd.market_open(utc(2026, 12, 15, 22))  # Tuesday 17:00 New York: the daily break counts as open
    assert vd.market_open(utc(2026, 12, 18, 21, 45)) and not vd.market_open(utc(2026, 12, 18, 22))  # Friday's close
    assert not vd.market_open(utc(2026, 12, 19, 12)) and not vd.market_open(utc(2026, 12, 25, 12))
    assert not vd.market_open(utc(2026, 4, 2, 22)) and not vd.market_open(utc(2026, 4, 3, 4))  # Good Friday
    assert vd.market_open(utc(2026, 11, 26, 4)) and not vd.market_open(utc(2026, 11, 26, 20))  # Thanksgiving's halt
    for t in range(utc(2026, 12, 14), utc(2027, 1, 5), 900):
        assert vd.market_open(t) is (v1.state_at(t) == "open" and slow_trading(slow_session(t))), t


def test_the_last_hour_before_an_opening_counts_as_open_only_when_the_market_opens_the_same_evening():
    """The pre-registration, section 3, point 9: every closed stretch of 2026 to 2030. The daily break and the early halt
    of a US holiday end on the New York date they began on; a weekend and a full holiday closure do not."""
    seen = {"daily break": 0, "early halt": 0, "over a night": 0}
    t, stop, start = utc(2026, 1, 2), utc(2031, 1, 1), None
    while t < stop:
        if sessions.calendar_closed(t):
            start = t if start is None else start
        elif start is not None:
            same_evening = new_york(start).date() == new_york(t).date()
            assert [vd.market_open(u) for u in range(t - 3600, t, 900)] == [same_evening] * 4, t
            assert not any(vd.market_open(u) for u in range(start, t - 3600, 900)) and vd.market_open(t)
            seen["over a night" if not same_evening else "daily break" if t - start == 3600 else "early halt"] += 1
            assert not same_evening or new_york(t).hour == 18
            start = None
        t += 900
    assert min(seen.values()) >= 25, seen


def test_the_origins_are_every_trading_day_and_every_fifth_from_the_grid_day():
    date, trading = dt.date(2025, 12, 15), []
    while date < dt.date(2030, 1, 1):
        trading += [number(date)] if slow_trading(date) else []
        date += dt.timedelta(days=1)
    expected = {"1d": [d * DAY + 14400 for d in trading], "5d": [d * DAY + 14400 for d in trading[::5]]}
    assert (len(expected["1d"]), len(expected["5d"])) == (1044, 209)
    for horizon, k in vd.HORIZONS.items():
        found, t = [], utc(2025, 1, 1)
        while (t := vd.next_origin(horizon, t)) < utc(2030, 1, 1):
            found.append(t)
        assert found == expected[horizon]
        assert all(vd.market_open(t) for t in found)
        # each window ends exactly where the next one starts: they touch and never overlap
        assert [vd.end_time(t, k) for t in found[:-1]] == found[1:]
    first = utc(2025, 12, 15, 4)
    assert vd.next_origin("5d", first - 1) == first and vd.next_origin("5d", first) == utc(2025, 12, 22, 4)
    assert vd.is_origin("1d", first) and vd.is_origin("5d", first) and not vd.is_origin("5d", first + DAY)
    assert not vd.is_origin("1d", first + 900) and not vd.is_origin("1d", first - 3 * DAY)  # before the grid: none
    assert not vd.is_origin("1d", utc(2026, 12, 25, 4)) and not vd.is_origin("1d", utc(2026, 12, 19, 4))


# --- the cones -------------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def recent() -> vd.Daily:
    """Invented rows for every weekday from the first date to Friday 11 December 2026 (that one is never used)."""
    day = weekdays(13600)
    day = day[day <= number(dt.date(2026, 12, 11))]
    rng = np.random.default_rng(4)
    return series(day, 150 * np.exp(np.cumsum(rng.standard_normal(len(day)) * 0.01)))


def test_the_cones_are_the_anchor_times_the_percentiles(recent):
    as_of, anchor = utc(2026, 12, 11, 4), 3456.7
    out = vd.cones(recent, as_of=as_of, anchor=anchor)
    assert out["available"] and out["reason"] is None and (out["as_of"], out["anchor"]) == (as_of, anchor)
    last = vd.last_usable(recent, as_of)
    assert recent.day[last] == number(dt.date(2026, 12, 9)) and out["file_age_days"] == 2 and out["file_old"] is False
    assert list(out["horizons"]) == ["1d", "5d"]
    day, close = recent.day.tolist(), recent.close.tolist()
    for horizon, k in (("1d", 1), ("5d", 5)):
        item = out["horizons"][horizon]
        assert item["sessions"] == k and item["end_time"] == slow_end(as_of, k) and list(item["models"]) == ["all", "10y"]
        for lookback, model in item["models"].items():
            assert model["available"] and "quantiles" not in model and len(model["points"]) == k + 1
            assert model["points"][0] == {"step": 0, "time": as_of, **{key: anchor for key in vd.PRICE_KEYS}}
            assert [p["time"] for p in model["points"]] == [as_of] + [slow_end(as_of, j) for j in range(1, k + 1)]
            _, q = slow_band(day, close, last, lookback == "10y", k)
            expected = [anchor * math.exp(q[key]) for key in vd.PRICE_KEYS]
            assert [model["end"][key] for key in vd.PRICE_KEYS] == pytest.approx(expected, rel=1e-12)
            for point in model["points"]:
                values = [point[key] for key in vd.PRICE_KEYS]
                assert values == sorted(values)
    for lookback in ("all", "10y"):  # the one-day band is the same in both horizons
        one, five = (out["horizons"][h]["models"][lookback] for h in ("1d", "5d"))
        assert one["points"] == five["points"][:2]
    assert json.loads(json.dumps(out, allow_nan=False)) == out  # plain numbers only


def test_no_price_level_of_the_file_is_used(recent):
    as_of = utc(2026, 12, 11, 4)
    dearer = series(np.append(recent.day, recent.day[-1] + 3), np.append(recent.close, 1.0) * 37.5)
    a, b = (vd.cones(d, as_of=as_of, anchor=100.0) for d in (recent, dearer))
    double = vd.cones(recent, as_of=as_of, anchor=200.0)
    for horizon in vd.HORIZONS:
        for lookback in vd.LOOKBACK_DAYS:
            x, y, z = (out["horizons"][horizon]["models"][lookback]["end"] for out in (a, b, double))
            assert [y[key] for key in vd.PRICE_KEYS] == pytest.approx([x[key] for key in vd.PRICE_KEYS], rel=1e-12)
            assert [z[key] for key in vd.PRICE_KEYS] == pytest.approx([2 * x[key] for key in vd.PRICE_KEYS], rel=1e-12)


def test_no_look_ahead(recent):
    as_of = utc(2026, 11, 20, 14, 30)
    out = vd.cones(recent, as_of=as_of, anchor=3000.0)
    last = vd.last_usable(recent, as_of)
    assert recent.day[last] == number(dt.date(2026, 11, 18)) and last < len(recent) - 5
    keep = slice(0, last + 2)  # the file as it was: the row of the 19th is its newest, never used
    cut = vd.prepare(recent.day[keep], recent.high[keep], recent.low[keep], recent.close[keep])
    assert len(cut) == last + 1 and vd.cones(cut, as_of=as_of, anchor=3000.0) == out
    rng = np.random.default_rng(8)
    close = recent.close.copy()
    close[last + 1 :] *= np.exp(rng.normal(0, 0.05, len(close) - last - 1))
    changed = vd.Daily(recent.day, close * 1.01, close * 0.99, close, np.log(close))
    assert vd.cones(changed, as_of=as_of, anchor=3000.0) == out
    assert vd.cones(changed, as_of=as_of + 7 * DAY, anchor=3000.0) != vd.cones(recent, as_of=as_of + 7 * DAY, anchor=3000.0)


def test_a_closed_market_gives_no_cone(recent):
    for when in ((2026, 12, 19, 12), (2026, 12, 20, 22), (2026, 12, 25, 12)):  # Saturday, Sunday 17:00 NY, Christmas
        out = vd.cones(recent, as_of=utc(*when), anchor=3000.0)
        assert (out["available"], out["reason"], out["horizons"]) == (False, "market_closed", {})


def test_the_age_limits_are_exact(recent):
    """Asked for a new export above 45 days, stopped above 100: the age is the origin's date minus the last used row's."""
    monday = number(dt.date(2026, 9, 14))
    keep = recent.day <= monday + 1  # Tuesday's row is the file's newest and never used
    file = vd.prepare(*(x[keep] for x in (recent.day, recent.high, recent.low, recent.close)))
    assert file.day[-1] == monday
    for age, old, reason in ((45, False, None), (46, True, None), (100, True, None), (101, True, "file_expired")):
        out = vd.cones(file, as_of=(monday + age) * DAY + 14400, anchor=3000.0)  # Thursday, Friday, Wednesday, Thursday
        assert (out["file_age_days"], out["file_old"], out["reason"]) == (age, old, reason)
        assert out["available"] is (reason is None) and bool(out["horizons"]) is (reason is None)


def test_a_short_file_has_no_model_and_says_why(recent):
    few = vd.Daily(*(x[-900:] for x in (recent.day, recent.high, recent.low, recent.close, recent.logc)))
    out = vd.cones(few, as_of=utc(2026, 12, 11, 4), anchor=5.0)
    assert (out["available"], out["reason"]) == (False, "history_too_short")
    models = out["horizons"]["5d"]["models"]
    assert models["all"]["reason"] == "too_few_separate" and models["10y"]["reason"] == "history_too_short"
    assert models["all"]["points"] == [] and models["all"]["end"] is None


# --- settlement -------------------------------------------------------------------------------------------------------


def m15(start: int, days: float, *, seed: int = 3, closed_hours: bool = False, drop: tuple[int, ...] = ()) -> pd.DataFrame:
    """Invented M15 candles; without ``closed_hours`` the feed has none while the calendar has the market closed."""
    time = np.arange(start, start + int(days * 96) * 900, 900, dtype=np.int64)
    if not closed_hours:
        time = time[[not sessions.calendar_closed(int(t)) for t in time]]
    time = time[~np.isin(time, drop)]
    rng = np.random.default_rng(seed)
    close = 3000 * np.exp(np.cumsum(rng.standard_normal(len(time)) * 0.001))
    opened = np.concatenate([[3000.0], close[:-1]])
    return pd.DataFrame({"time": time, "open": opened, "high": np.maximum(opened, close) * 1.0004,
                         "low": np.minimum(opened, close) * 0.9996, "close": close, "volume": 1.0, "closed": True})


def around(price: float) -> dict[str, float]:
    return {"p025": price * 0.985, "p16": price * 0.993, "p84": price * 1.007, "p975": price * 1.015}


def slow_settle(frame: pd.DataFrame, as_of: int, end: int, edges: dict[str, float]) -> dict:
    rows = {int(r.time): r for r in frame.itertuples()}
    path = [t for t in range(as_of, end, 900) if t in rows]
    if as_of - 900 not in rows:
        return {"status": "unscorable", "reason": "no_candles"}
    newest = path[-1] if path else as_of - 900
    if any(not sessions.calendar_closed(t) for t in range(newest + 900, end, 900)):
        return {"status": "unscorable", "reason": "no_candles"}
    close = rows[newest].close
    whole = all(t in rows or sessions.calendar_closed(t) for t in range(as_of, end, 900))
    high, low = max([rows[t].high for t in path] + [close]), min([rows[t].low for t in path] + [close])
    return {"status": "scored", "close_price": close, "close_time": newest + 900,
            "inside68": edges["p16"] <= close <= edges["p84"], "inside95": edges["p025"] <= close <= edges["p975"],
            "path_complete": whole, "path_high": high, "path_low": low,
            "stayed68": edges["p16"] <= low and high <= edges["p84"] if whole else None,
            "stayed95": edges["p025"] <= low and high <= edges["p975"] if whole else None,
            "reason": None if whole else "path_hole"}


# Candles that never came: the one before an origin (an anchor, and the end of the window before), the one right after an
# anchor, and some in the middle of a path.
HOLES = (utc(2026, 1, 13, 3, 45), utc(2026, 1, 22, 3, 45), utc(2026, 1, 29, 4), utc(2026, 1, 15, 10), utc(2026, 1, 27, 1),
         utc(2026, 2, 4, 15))


@pytest.mark.parametrize("closed_hours", [False, True])
def test_settle_equals_version_1_wherever_the_ends_are_the_same(closed_hours):
    start = utc(2026, 1, 5)
    frame = m15(start, 45, closed_hours=closed_hours, drop=HOLES)
    price = dict(zip(frame["time"].tolist(), frame["close"].tolist()))
    same, seen = 0, set()
    for as_of in range(start + DAY + 14400, start + 35 * DAY, DAY):
        for horizon, other in (("1d", "24h"), ("5d", "7d")):
            end = vd.end_time(as_of, vd.HORIZONS[horizon])
            step, steps = v1.HORIZONS[other]
            if not vd.market_open(as_of) or end != as_of + step * steps:
                continue
            candles = v1.prepare(frame, until=end)
            edges = around(price.get(as_of - 900, 3000.0))
            mine = vd.settle(candles, as_of=as_of, end=end, edges=edges, verified_until=end)
            assert mine == v1.settle(candles, as_of=as_of, horizon=other, edges=edges, verified_until=end)
            assert mine == slow_settle(frame, as_of, end, edges)
            same += 1
            seen.add(mine.get("reason") or mine["status"])
    assert same > 35 and seen == {"scored", "path_hole", "no_candles"}


def test_a_friday_window_settles_on_monday_with_the_feeds_own_weekend():
    friday = utc(2026, 1, 16, 4)
    end = vd.end_time(friday, 1)
    assert end == utc(2026, 1, 19, 4)
    for closed_hours in (False, True):
        frame = m15(utc(2026, 1, 12), 10, closed_hours=closed_hours)
        edges = around(float(frame.loc[frame["time"] == friday - 900, "close"].iloc[0]))
        out = vd.settle(v1.prepare(frame, until=end), as_of=friday, end=end, edges=edges, verified_until=end)
        assert out == slow_settle(frame, friday, end, edges)
        assert out["status"] == "scored" and out["close_time"] == end and out["path_complete"] is True
        window = frame[(frame["time"] >= friday) & (frame["time"] < end)]
        assert len(window) == (288 if closed_hours else 4 * 23)
        assert (out["path_high"], out["path_low"]) == (window["high"].max(), window["low"].min())


def test_settle_waits_reads_nothing_after_the_end_and_counts_the_edges_as_inside():
    frame = m15(utc(2026, 1, 12), 10, closed_hours=True)
    as_of, end = utc(2026, 1, 13, 4), utc(2026, 1, 14, 4)
    candles = v1.prepare(frame, until=end)
    assert vd.settle(candles, as_of=as_of, end=end, edges=WIDE, verified_until=end - 900) == {"status": "wait"}
    base = vd.settle(candles, as_of=as_of, end=end, edges=WIDE, verified_until=end + DAY)
    cut = frame[frame["time"] < end].reset_index(drop=True)
    assert vd.settle(v1.prepare(cut, until=end), as_of=as_of, end=end, edges=WIDE, verified_until=end) == base
    close = base["close_price"]
    for edges, inside68, inside95 in (
        ({**WIDE, "p84": close}, True, True), ({**WIDE, "p16": close}, True, True),
        ({"p025": 1.0, "p16": 2.0, "p84": 3.0, "p975": close}, False, True),
        ({"p025": close, "p16": close + 1, "p84": 1e8, "p975": 1e9}, False, True),
        ({"p025": 1.0, "p16": 2.0, "p84": 3.0, "p975": close - 0.01}, False, False),
    ):  # fmt: skip
        out = vd.settle(candles, as_of=as_of, end=end, edges=edges, verified_until=end)
        assert (out["inside68"], out["inside95"]) == (inside68, inside95)


def test_an_unverified_row_is_given_up_only_after_thirty_days_and_a_day_of_looks():
    end, looks = utc(2026, 12, 16, 4), 24 * 3600 // 5
    assert looks == vd.GIVE_UP_LOOKS == 17280
    assert vd.not_verified(end, end + 30 * DAY, looks)
    assert not vd.not_verified(end, end + 30 * DAY - 1, 10**9)
    assert not vd.not_verified(end, end + 30 * DAY, looks - 1)
    assert not vd.not_verified(end, end + 400 * DAY, 0)  # a long stop uses up no looks


# --- the walk ---------------------------------------------------------------------------------------------------------


def test_the_walk_equals_a_slow_walk(daily):
    day, close, high, low = (x.tolist() for x in (daily.day, daily.close, daily.high, daily.low))
    for horizon, k in vd.HORIZONS.items():
        for lookback in vd.LOOKBACK_DAYS:
            rows = vd.walk(daily, horizon=horizon, lookback=lookback)
            origins = [i for i in range(0, len(day), k) if i + k < len(day) and i - k + 1 >= 1000 and i // k >= 200
                       and (lookback == "all" or day[0] <= day[i] - 3652)]
            assert [r["as_of"] for r in rows] == [day[i] * DAY for i in origins] and len(rows) > 300
            for r, i in list(zip(rows, origins))[:: max(1, len(rows) // 25)]:  # the slow version of every one takes minutes
                _, q = slow_band(day, close, i, lookback == "10y", k)
                edge = {key: close[i] * math.exp(value) for key, value in q.items()}
                assert r["edges"] == pytest.approx(edge, rel=1e-12)
                end, top, floor = close[i + k], max(high[i + 1 : i + k + 1]), min(low[i + 1 : i + k + 1])
                assert (r["status"], r["close_price"], r["path_high"], r["path_low"]) == ("scored", end, top, floor)
                assert r["inside68"] is (edge["p16"] <= end <= edge["p84"])
                assert r["inside95"] is (edge["p025"] <= end <= edge["p975"])
                assert r["path_complete"] is True and r["stayed68"] is (edge["p16"] <= floor and top <= edge["p84"])
                assert r["stayed95"] is (edge["p025"] <= floor and top <= edge["p975"])


def test_the_walk_reads_no_row_after_its_origin_for_the_band(daily):
    base = vd.walk(daily, horizon="5d", lookback="all")
    i = 2000  # a row on the five-row grid
    close = daily.close.copy()
    close[i + 1 :] *= np.exp(np.random.default_rng(2).normal(0, 0.05, len(close) - i - 1))
    changed = vd.walk(vd.Daily(daily.day, close * 1.004, close * 0.996, close, np.log(close)), horizon="5d", lookback="all")
    upto = [r["as_of"] <= daily.day[i] * DAY for r in base]
    assert sum(upto) == (i - 1005) // 5 + 1
    assert [r["edges"] for r, early in zip(changed, upto) if early] == [r["edges"] for r, early in zip(base, upto) if early]
    assert changed[-1]["edges"] != base[-1]["edges"]
    before = [r for r in base if r["as_of"] < daily.day[i] * DAY]
    assert changed[: len(before)] == before  # settled before the change as well


def test_a_row_with_one_price_has_no_path(daily):
    high, low = daily.high.copy(), daily.low.copy()
    high[3001] = low[3001] = daily.close[3001]
    rows = vd.walk(vd.Daily(daily.day, high, low, daily.close, daily.logc), horizon="1d", lookback="all")
    plain = vd.walk(daily, horizon="1d", lookback="all")
    different = [n for n, (a, b) in enumerate(zip(rows, plain)) if a != b]
    assert different == [2000]  # the window that starts at row 3,000: the first origin is row 1,000
    row = rows[2000]
    assert (row["path_complete"], row["stayed68"], row["stayed95"], row["reason"]) == (False, None, None, "path_hole")
    assert (row["status"], row["inside68"], row["inside95"]) == ("scored", plain[2000]["inside68"], plain[2000]["inside95"])
    a, b = vd.tally(rows, block="year"), vd.tally(plain, block="year")
    assert (a["n"], a["inside68"], a["n_path"]) == (b["n"], b["inside68"], b["n_path"] - 1)


# --- counts, intervals, the gate ---------------------------------------------------------------------------------------


def scored(as_of: int, inside68: bool = True, inside95: bool = True, **extra) -> dict:
    return {"as_of": as_of, "status": "scored", "inside68": inside68, "inside95": inside95, "path_complete": True,
            "stayed68": False, "stayed95": inside95, **extra}


def test_the_tally_counts_by_year_and_keeps_pending_and_unscorable_rows_apart():
    rows = [
        scored(utc(2026, 12, 31, 4), stayed68=True), scored(utc(2027, 1, 4, 4), False),
        scored(utc(2027, 1, 5, 4), 0, 0, path_complete=0, stayed68=None, stayed95=None),  # as a database gives them
        {"as_of": utc(2026, 12, 30, 4), "status": "unscorable", "reason": "no_candles"},
        {"as_of": utc(2027, 1, 6, 4), "status": "pending"},
    ]  # fmt: skip
    out = vd.tally(iter(rows), block="week")
    expected = {"rows": 5, "n": 3, "inside68": 1, "inside95": 2, "pending": 1, "unscorable": 1, "n_path": 2, "stayed68": 1,
                "stayed95": 2, "blocks": 2, "block": "week", "since": utc(2026, 12, 30, 4), "last": utc(2027, 1, 5, 4)}
    assert {key: out[key] for key in expected} == expected
    assert out["by_year"] == {"2026": {"n": 1, "inside68": 1, "inside95": 1}, "2027": {"n": 2, "inside68": 0, "inside95": 1}}
    assert [out[key + band] for key in ("interval", "verdict") for band in ("68", "95")] == [None] * 4
    empty = vd.tally([], block="year")
    assert (empty["n"], empty["since"], empty["last"], empty["by_year"], empty["blocks"]) == (0, None, None, {}, 0)
    with pytest.raises(ValueError):
        vd.tally(rows, block="month")


def slow_interval(blocks: list[tuple[int, int]]) -> list[float]:
    """The block bootstrap of the reading rule with plain sums and the slow percentile."""
    w = len(blocks)
    shares = []
    for picks in np.random.default_rng(20261223).integers(0, w, (2000, w)).tolist():
        shares.append(sum(blocks[p][1] for p in picks) / sum(blocks[p][0] for p in picks))
    return [round(slow_percentile(shares, 0.025), 6), round(slow_percentile(shares, 0.975), 6)]


def test_the_walks_intervals_resample_calendar_years_and_give_the_verdict():
    rng = np.random.default_rng(6)
    rows = []
    for year in range(1980, 1996):
        for n in range(int(rng.integers(30, 60))):
            hit = bool(rng.random() < 0.68)
            rows.append(scored(utc(year, 1, 1) + n * 6 * DAY, hit, hit or bool(rng.random() < 0.5)))
    assert dt.date.fromordinal(EPOCH.toordinal() + max(r["as_of"] for r in rows) // DAY).year == 1995
    out = vd.tally(rows, block="year")
    assert out["blocks"] == 16 == len(out["by_year"]) and out["n"] == len(rows)
    for band, nominal in (("68", 0.68), ("95", 0.95)):
        years = [out["by_year"][str(y)] for y in range(1980, 1996)]
        expected = slow_interval([(y["n"], y["inside" + band]) for y in years])
        assert out["interval" + band] == expected
        verdict = "narrow" if expected[1] < nominal else "wide" if expected[0] > nominal else "ok"
        assert out["verdict" + band] == verdict
    assert (out["verdict68"], out["verdict95"]) == ("ok", "narrow")
    shuffled = list(rows)
    np.random.default_rng(1).shuffle(shuffled)
    assert vd.tally(shuffled, block="year") == out  # the order of the rows never matters
    assert vd.tally([r | {"inside68": True, "inside95": True} for r in rows], block="year")["verdict68"] == "wide"
    # weeks give an interval and no verdict: only a frozen evaluation of the log gives one
    weeks = vd.tally(rows, block="week")
    assert weeks["blocks"] > 16 and weeks["interval68"] is not None and weeks["verdict68"] is weeks["verdict95"] is None
    assert weeks["interval68"] != out["interval68"] and weeks["by_year"] == out["by_year"]
    eleven = vd.tally([r for r in rows if r["as_of"] < utc(1991, 1, 1)], block="year")
    assert eleven["blocks"] == 11 and eleven["interval68"] is None and eleven["verdict68"] is None


def test_a_year_block_is_the_calendar_year_of_the_origin():
    assert [vd.year_of(t) for t in (utc(2026, 12, 31, 23, 59), utc(2027, 1, 1), utc(1974, 12, 31))] == [2026, 2027, 1974]


def test_the_gate_needs_its_rows_and_its_weeks():
    assert vd.GATE == {"1d": (300, 52), "5d": (150, 52)}
    assert vd.gate_met("1d", 300, 52) and not vd.gate_met("1d", 299, 99) and not vd.gate_met("1d", 999, 51)
    assert vd.gate_met("5d", 150, 52) and not vd.gate_met("5d", 149, 99) and not vd.gate_met("5d", 150, 51)


# --- the record file ---------------------------------------------------------------------------------------------------

KEY = "a" * 64


@pytest.fixture(scope="module")
def record() -> dict:
    """A record with invented hits and exactly the registered numbers of origins, as the JSON file gives it back."""
    rng = np.random.default_rng(12)
    body: dict = {"kind": "volcone_daily_backtest", "version": 1, "model": "volcone-daily", "model_version": 2,
                  "prereg_sha256": KEY, "data": {"sha256": vd.REGISTERED_SHA256}, "transfer": None, "series": {}}
    for horizon, per_lookback in vd.EXPECTED_ORIGINS.items():
        body["series"][horizon] = {}
        for lookback, count in per_lookback.items():
            first = utc(1978, 12, 28) if lookback == "all" else utc(1984, 12, 31)
            step = (utc(2026, 12, 15) - first) // DAY / count
            rows = [scored(first + int(n * step) * DAY, u < 0.68, u < 0.95) for n, u in enumerate(rng.random(count))]
            body["series"][horizon][lookback] = {"walk": vd.tally(rows, block="year"), "transfer": None}
    return json.loads(json.dumps(body, allow_nan=False))


def altered(record: dict, change) -> dict:
    body = json.loads(json.dumps(record))
    change(body)
    return body


def test_check_record_accepts_only_the_registered_walk(record):
    assert vd.check_record(record, prereg=KEY) is None
    for body in (None, [], "x", {}, {**record, "kind": "volcone_backtest"}, {**record, "version": 2}, {**record, "data": None}):
        assert vd.check_record(body, prereg=KEY) == "invalid_record"
    assert vd.check_record({**record, "model_version": 1}, prereg=KEY) == "other_model"
    assert vd.check_record({**record, "model": "volcone"}, prereg=KEY) == "other_model"
    assert vd.check_record({**record, "data": {"sha256": "0" * 64}}, prereg=KEY) == "other_file"
    assert vd.check_record(record, prereg="b" * 64) == "other_prereg"
    assert vd.check_record({k: v for k, v in record.items() if k != "prereg_sha256"}, prereg=KEY) == "other_prereg"


def test_check_record_refuses_counts_that_cannot_be(record):
    def walk(body: dict) -> dict:
        return body["series"]["5d"]["10y"]["walk"]

    changes = {
        "one more hit than the years have": lambda b: walk(b).update(inside68=walk(b)["inside68"] + 1),
        "one row less": lambda b: walk(b).update(n=walk(b)["n"] - 1),
        "a year without its rows": lambda b: walk(b)["by_year"].pop("1999"),
        "another number of origins": lambda b: b["series"]["5d"].update({"10y": b["series"]["5d"]["all"]}),
        "more inside 68% than 95%": lambda b: walk(b).update(inside68=walk(b)["inside95"] + 1),
        "stayed more often than closed inside": lambda b: walk(b).update(stayed68=walk(b)["inside68"] + 1),
        "a boolean count": lambda b: walk(b).update(n_path=True),
        "a negative count": lambda b: walk(b).update(stayed68=-1),
        "another verdict": lambda b: walk(b).update(verdict68="wide" if walk(b)["verdict68"] != "wide" else "ok"),
        "no verdict": lambda b: walk(b).update(verdict95=None),
        "no interval": lambda b: walk(b).update(interval68=None, verdict68=None),
        "an interval upside down": lambda b: walk(b).update(interval68=walk(b)["interval68"][::-1]),
        "NaN": lambda b: walk(b).update(interval95=[float("nan"), 0.96]),
        "a week tally": lambda b: walk(b).update(block="week"),
        "a missing lookback": lambda b: b["series"]["1d"].pop("all"),
        "a missing horizon": lambda b: b["series"].pop("5d"),
        "no walk": lambda b: b["series"]["5d"]["10y"].pop("walk"),
        "no series": lambda b: b.update(series=[]),
    }
    for name, change in changes.items():
        assert vd.check_record(altered(record, change), prereg=KEY) == "invalid_record", name


def test_the_transfer_part_is_served_for_its_own_feed_only_and_never_decides_about_the_walk(record):
    assert vd.transfer_of(record, "1d", "all", feed=FEED) == {"available": False, "reason": "not_measured"}
    rows = [scored(utc(2025, 12, 15, 4) + n * 7 * DAY, n % 3 > 0) for n in range(52)]
    part = json.loads(json.dumps(vd.tally(rows, block="week")))

    def put(body: dict) -> None:
        body["transfer"] = {"source": "binance", "symbol": "XAUUSDT", "timeframe": "M15", "from": 1, "until": 2}
        body["series"]["1d"]["all"]["transfer"] = part

    body = altered(record, put)
    assert vd.check_record(body, prereg=KEY) is None
    out = vd.transfer_of(body, "1d", "all", feed=FEED)
    assert out == {**part, "available": True, "reason": None}
    assert out["n"] == 52 and out["verdict68"] is None and out["interval68"] is not None
    assert vd.transfer_of(body, "5d", "all", feed=FEED)["reason"] == "not_measured"
    assert vd.transfer_of(body, "1d", "all", feed=("tradingview", "XAUUSD"))["reason"] == "other_feed"
    body["transfer"]["timeframe"] = "M5"
    assert vd.transfer_of(body, "1d", "all", feed=FEED)["reason"] == "other_feed"
    body["transfer"]["timeframe"] = "M15"
    for change in ({"inside68": 53}, {"block": "year"}, {"verdict68": "ok"}):  # no verdict is given to a transfer
        body["series"]["1d"]["all"]["transfer"] = {**part, **change}
        assert vd.transfer_of(body, "1d", "all", feed=FEED) == {"available": False, "reason": "invalid_record"}
        assert vd.check_record(body, prereg=KEY) is None
    few = json.loads(json.dumps(vd.tally(rows[:5], block="week")))  # under twelve weeks: counts without an interval
    body["series"]["1d"]["all"]["transfer"] = few
    out = vd.transfer_of(body, "1d", "all", feed=FEED)
    assert out["available"] and out["n"] == 5 and out["interval68"] is None
