"""Gold's market hours as spans, and candles cut down to them (core/markethours.py).

The calendar itself is core.sessions' and is tested there; here every moment is compared with it. The candle tests
make M1 candles that trade around the clock, build the 24/7 candles of each length from them, and compare the market
candles with ``by_minutes``: the same candle built slowly from the minutes that open in market hours.
"""

from __future__ import annotations

import functools
import random
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest

from backend.app.core import candles as cd
from backend.app.core import markethours as mh
from backend.app.core import sessions as ss

QUARTER = 900


def ts(text: str) -> int:
    form = "%Y-%m-%d %H:%M:%S" if text.count(":") == 2 else "%Y-%m-%d %H:%M"
    return int(datetime.strptime(text, form).replace(tzinfo=timezone.utc).timestamp())


@functools.lru_cache(maxsize=None)
def quarter_open(t: int) -> bool:
    """The calendar's own answer for the quarter hour that begins at ``t``."""
    return ss.calendar_open(t)


def slow_open_seconds(start: int, end: int) -> int:
    """Second by second, asked of the calendar once per quarter hour (its changes fall on quarter hours)."""
    total, t = 0, start
    while t < end:
        stop = min((t // QUARTER + 1) * QUARTER, end)
        total += (stop - t) if quarter_open(t // QUARTER * QUARTER) else 0
        t = stop
    return total


# --- the spans ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("year", range(2025, 2032))
def test_the_spans_are_the_calendar_at_every_quarter_hour(year: int) -> None:
    times = np.arange(ts(f"{year}-01-01 00:00"), ts(f"{year + 1}-01-01 00:00"), QUARTER)
    expected = np.array([ss.calendar_open(int(t)) for t in times])
    assert np.array_equal(mh.open_seconds(times, times + 1) == 1, expected)
    assert np.array_equal(mh.open_seconds(times, times + QUARTER), expected * QUARTER)
    inside = np.zeros(len(times), dtype=bool)
    for span in mh.closed_spans(int(times[0]), int(times[-1]) + QUARTER):
        inside |= (times >= span.start) & (times < span.end)
    assert np.array_equal(~inside, expected)


@pytest.mark.parametrize("year", range(2025, 2032))
def test_every_edge_of_a_span_is_an_edge_of_the_calendar(year: int) -> None:
    spans = mh.closed_spans(ts(f"{year}-01-01 00:00"), ts(f"{year + 1}-01-01 00:00"))
    assert len(spans) > 250
    for before, after in zip(spans[:-1], spans[1:]):
        assert before.end < after.start  # sorted, and touching ones are one span
    for start, end, kind in spans:
        assert start % QUARTER == end % QUARTER == 0 and kind in ("break", "weekend", "holiday")
        for t in (start - 1, start, start + 1, end - 1, end, end + 1):
            assert (mh.span_at(t) is not None) is ss.calendar_closed(t), t
        assert mh.span_at(start) == mh.span_at(end - 1) == (start, end, kind)
        assert mh.span_at(start - 1) is None and mh.span_at(end) is None
        assert mh.next_span(start - 1) == (start, end, kind)
        assert mh.next_span(start).start > end and mh.next_span(end) == mh.next_span(start)
        assert mh.last_span(end) == (start, end, kind) == mh.last_span(mh.next_span(start).end - 1)
        assert mh.last_span(end - 1).end < start


@pytest.mark.parametrize(
    "start, end, kind",
    [
        ("2026-11-17 22:00", "2026-11-17 23:00", "break"),  # a Tuesday in winter
        ("2026-07-14 21:00", "2026-07-14 22:00", "break"),  # and in US summer time
        ("2026-11-20 22:00", "2026-11-22 23:00", "weekend"),
        ("2026-07-17 21:00", "2026-07-19 22:00", "weekend"),
        ("2026-03-06 22:00", "2026-03-08 22:00", "weekend"),  # summer time starts on the Sunday: 48 hours
        ("2026-10-30 21:00", "2026-11-01 23:00", "weekend"),  # and ends on it: 50 hours
        ("2026-11-26 19:30", "2026-11-26 23:00", "holiday"),  # Thanksgiving: the early close runs into the break
        ("2026-11-27 19:45", "2026-11-29 23:00", "holiday"),  # the Friday after it, into the weekend
        ("2026-12-24 18:45", "2026-12-27 23:00", "holiday"),  # Christmas Eve to Sunday, one span of 76 h 15 min
        ("2026-12-31 22:00", "2027-01-03 23:00", "holiday"),  # New Year's Day on a Friday
        ("2026-04-02 21:00", "2026-04-05 22:00", "holiday"),  # Good Friday
    ],
)
def test_known_closures_are_one_span_each(start: str, end: str, kind: str) -> None:
    span = mh.span_at(ts(start))
    assert span == mh.ClosedSpan(ts(start), ts(end), kind)
    assert mh.closed_spans(ts(start), ts(start) + 1) == [span] == mh.closed_spans(ts(end) - 1, ts(end))


def test_closed_spans_are_those_that_overlap_the_stretch() -> None:
    monday, saturday = ts("2026-11-16 00:00"), ts("2026-11-21 00:00")
    kinds = [span.kind for span in mh.closed_spans(monday, saturday)]
    assert kinds == ["break"] * 4 + ["weekend"]
    assert mh.closed_spans(ts("2026-11-17 23:00"), ts("2026-11-18 22:00")) == []  # edges do not overlap
    assert mh.closed_spans(saturday, saturday) == [] == mh.closed_spans(saturday, monday)


def test_open_seconds_equals_a_slow_count_over_random_stretches() -> None:
    rng = random.Random(20261223)
    stretches = []
    for around in ("2026-03-08 07:00", "2026-11-01 06:00", "2027-03-14 07:00", "2026-12-25 12:00", "2026-11-26 19:30"):
        for _ in range(60):  # both daylight-saving weekends, Christmas and Thanksgiving
            start = ts(around) + rng.randint(-4 * 86400, 2 * 86400)
            stretches.append((start, start + rng.randint(0, 3 * 86400)))
    for _ in range(200):
        start = rng.randint(ts("2025-01-01 00:00"), ts("2031-12-01 00:00"))
        stretches.append((start, start + rng.choice((1, 59, 900, 3600, 86400, 9 * 86400)) + rng.randint(0, 5000)))
    starts, ends = np.array(stretches).T
    assert mh.open_seconds(starts, ends).tolist() == [slow_open_seconds(s, e) for s, e in stretches]
    # A stretch that ends before it starts has no open second; single moments work too; nothing asked, nothing told.
    assert mh.open_seconds(ends, starts).max() == 0
    assert int(mh.open_seconds(ts("2026-11-20 21:00"), ts("2026-11-22 23:30"))) == 3600 + 1800
    assert mh.open_seconds(np.array([], dtype=np.int64), np.array([], dtype=np.int64)).tolist() == []


def test_the_table_grows_with_the_years_asked_for_and_the_order_does_not_matter(monkeypatch) -> None:
    asked = [ts("2030-06-01 00:00"), ts("2012-02-01 00:00"), ts("2026-12-31 23:30"), ts("2027-01-01 00:30")]
    monkeypatch.setattr(mh, "_KEPT", None)
    forward = [(mh.span_at(t), mh.next_span(t)) for t in asked]
    monkeypatch.setattr(mh, "_KEPT", None)
    assert [(mh.span_at(t), mh.next_span(t)) for t in reversed(asked)] == forward[::-1]
    assert forward[2][0] == forward[3][0] == (ts("2026-12-31 22:00"), ts("2027-01-03 23:00"), "holiday")


# --- candles that trade around the clock, made minute by minute ------------------------------------------------------


@functools.lru_cache(maxsize=None)
def minutes(start: str | int, end: str | int, seed: int = 7) -> pd.DataFrame:
    """M1 candles from ``start`` to ``end`` without a break: a random walk, every candle its own values."""
    first, last = (ts(x) if isinstance(x, str) else x for x in (start, end))
    times = np.arange(first, last, 60)
    rng = np.random.default_rng(seed)
    close = 4000 + np.cumsum(rng.normal(0, 0.6, len(times)))
    opened = np.concatenate([[4000.0], close[:-1]]) + rng.normal(0, 0.05, len(times))
    spread = np.abs(rng.normal(0, 0.8, (2, len(times))))
    frame = pd.DataFrame({
        "time": times, "open": opened, "high": np.maximum(opened, close) + spread[0],
        "low": np.minimum(opened, close) - spread[1], "close": close,
        "volume": rng.integers(1, 500, len(times)).astype(float),  # whole numbers: every way of adding them is exact
        "closed": True,
    })  # fmt: skip
    return cd.validate(frame, "M1")


def listed(m1: pd.DataFrame, timeframe: str, now: float) -> pd.DataFrame:
    """The 24/7 candles a source lists at ``now`` (a minute shows its values from its first second on)."""
    seen = m1[m1["time"] <= now]
    buckets = cd.opens(seen["time"], timeframe).to_numpy()
    grouped = seen.groupby(buckets, sort=True)
    frame = pd.DataFrame({
        "open": grouped["open"].first(), "high": grouped["high"].max(), "low": grouped["low"].min(),
        "close": grouped["close"].last(), "volume": grouped["volume"].sum(min_count=1), "closed": True,
    })  # fmt: skip
    frame["time"] = frame.index
    frame.iloc[-1, frame.columns.get_loc("closed")] = False  # closed only when a newer one is listed
    return cd.validate(frame.reset_index(drop=True), timeframe)


def by_minutes(m1: pd.DataFrame, timeframe: str, now: float) -> pd.DataFrame:
    """The market candles at ``now``, slowly: the minutes that open in market hours, put together per candle."""
    seen = m1[m1["time"] <= now]
    quarter = seen["time"] // QUARTER * QUARTER
    opened = {int(t): quarter_open(int(t)) for t in quarter.unique()}
    kept = seen[quarter.map(opened).to_numpy(dtype=bool)]
    grouped = kept.groupby(cd.opens(kept["time"], timeframe).to_numpy(), sort=True)
    frame = grouped.agg(open=("open", "first"), high=("high", "max"), low=("low", "min"), close=("close", "last"),
                        volume=("volume", "sum"), time=("time", "first"))  # fmt: skip
    frame["time"] = frame.index
    ends = cd.following(frame["time"], timeframe)
    frame["closed"] = [slow_open_seconds(int(now), int(end)) == 0 for end in ends]
    return cd.validate(frame.reset_index(drop=True), timeframe)


OWN = ("M1", "M3", "M5", "M15", "M30", "H1", "H2", "H4", "D1", "W1", "MN1")
MOMENTS = [
    ("2026-11-13 00:00", "2026-11-20 21:50:30"),  # a Friday before the close
    ("2026-11-13 00:00", "2026-11-20 22:10:30"),  # and after it
    ("2026-11-13 00:00", "2026-11-21 12:00:30"),  # Saturday noon
    ("2026-11-13 00:00", "2026-11-22 22:59:30"),  # Sunday, before the opening
    ("2026-11-13 00:00", "2026-11-22 23:20:30"),  # and after it
    ("2026-11-13 00:00", "2026-11-24 22:30:30"),  # the daily break
    ("2026-11-13 00:00", "2026-11-24 23:00:30"),  # half a minute after it
    ("2026-11-20 00:00", "2026-11-26 19:40:30"),  # Thanksgiving: closed since 19:30, inside the H1, H2, H4 candle
    ("2026-11-20 00:00", "2026-11-27 19:50:30"),  # the Friday after it: closed since 19:45, inside M30 and H1
    ("2026-12-14 00:00", "2026-12-24 18:50:30"),  # Christmas Eve: closed since 18:45, inside M10 and M2 too
    ("2026-12-14 00:00", "2026-12-26 12:00:30"),
    ("2026-12-14 00:00", "2026-12-27 23:10:30"),  # after 76 hours
    ("2026-07-10 00:00", "2026-07-15 21:30:30"),  # US summer time: the break is an hour earlier
    ("2026-07-10 00:00", "2026-07-19 22:05:30"),
    ("2026-10-25 00:00", "2026-11-02 12:00:30"),  # over the end of US summer time
]


@pytest.mark.parametrize("start, now", MOMENTS)
@pytest.mark.parametrize("timeframe", OWN)
def test_market_rows_equal_candles_built_from_the_minutes_in_market_hours(timeframe: str, start: str, now: str) -> None:
    m1, at = minutes(start, "2027-01-01 00:00" if start.startswith("2026-12") else ts(now) + 60), ts(now)
    raw = listed(m1, timeframe, at)
    parts = listed(m1, "M15", at)
    rows = mh.market_rows(raw, timeframe, at, parts=parts, short=True)
    expected = by_minutes(m1, timeframe, at)
    # A 24/7 candle is closed when the source lists a newer one; a market candle also when only closed time is left.
    got = rows.frame
    pd.testing.assert_frame_equal(got.drop(columns="closed"), expected.drop(columns="closed"))
    assert got["closed"].tolist() == expected["closed"].tolist()
    assert not rows.mixed.any() and rows.wanted is None
    cd.validate(got, timeframe)  # still a candle frame: only the last one may be forming


def test_a_candle_wholly_inside_market_hours_is_kept_as_it_is_and_a_closed_one_is_dropped() -> None:
    m1 = minutes("2026-11-20 00:00", "2026-11-22 00:00")
    raw = listed(m1, "H1", ts("2026-11-20 15:30"))
    rows = mh.market_rows(raw, "H1", ts("2026-11-20 15:30"))
    assert rows.frame is raw and not rows.final  # nothing to change: not even a copy
    later = ts("2026-11-21 10:00:30")
    rows = mh.market_rows(listed(m1, "H1", later), "H1", later)
    assert rows.frame["time"].iloc[-1] == ts("2026-11-20 21:00") and len(rows.frame) == 22 and rows.final


def test_when_a_candle_is_closed_and_when_it_is_only_still() -> None:
    m1 = minutes("2026-11-02 00:00", "2026-11-22 00:00")
    now = ts("2026-11-20 22:00:20")  # Friday, the market closed 20 seconds ago
    parts = listed(m1, "M15", now)
    for timeframe, closed in (("H4", True), ("D1", True), ("W1", False), ("MN1", False)):
        rows = mh.market_rows(listed(m1, timeframe, now), timeframe, now, parts=parts, short=True)
        # Friday's D1 has no market time left; the week still has Sunday's last hour, the month a week.
        assert (bool(rows.frame["closed"].iloc[-1]), rows.final) == (closed, True), timeframe
    late = parts.copy()
    late = late[late["time"] < ts("2026-11-20 22:00")].reset_index(drop=True)
    late.loc[late.index[-1], "closed"] = False  # the 21:45 candle has not its final values yet
    rows = mh.market_rows(listed(m1, "D1", now), "D1", now, parts=late, short=True)
    assert (bool(rows.frame["closed"].iloc[-1]), rows.final) == (False, False)


def test_a_forming_candle_moves_with_its_own_newest_price() -> None:
    m1 = minutes("2026-11-22 00:00", "2026-11-24 00:00")
    now = ts("2026-11-22 23:20:30")  # Sunday, 20 minutes after the opening
    raw = listed(m1, "D1", now)
    parts = listed(m1, "M15", ts("2026-11-22 23:17:00"))  # the M15 candles lag a little behind
    raw.loc[raw.index[-1], ["close", "high"]] = [5000.0, 5001.0]
    row = mh.market_rows(raw, "D1", now, parts=parts, short=True).frame.iloc[-1]
    assert row["close"] == 5000.0 and row["high"] == 5000.0  # the newest price, and room for it: not the day's own high
    assert row["open"] == m1[m1["time"] == ts("2026-11-22 23:00")]["open"].iloc[0]
    raw.loc[raw.index[-1], ["close", "low"]] = [3000.0, 2999.0]
    row = mh.market_rows(raw, "D1", now, parts=parts, short=True).frame.iloc[-1]
    assert row["close"] == row["low"] == 3000.0 < row["open"] <= row["high"]


def test_a_price_from_before_the_opening_never_becomes_the_close() -> None:
    # The 24/7 candle was last read at 22:59:58; the market opened at 23:00 and it is 23:00:01 now.
    m1 = minutes("2026-11-22 00:00", "2026-11-24 00:00")
    now, read = ts("2026-11-22 23:00:01"), ts("2026-11-22 22:59:58")
    raw = listed(m1, "D1", read)
    assert not len(mh.market_rows(raw, "D1", now, parts=listed(m1, "M15", read), as_of=read, short=True).frame)
    # Read again in the first second, before the M15 candle of 23:00 is there: still nothing to build it from.
    rows = mh.market_rows(listed(m1, "D1", now), "D1", now, parts=listed(m1, "M15", read), as_of=now, short=True)
    assert not len(rows.frame) and rows.wanted is None
    rows = mh.market_rows(listed(m1, "D1", now), "D1", now, parts=listed(m1, "M15", now), as_of=now, short=True)
    pd.testing.assert_frame_equal(rows.frame, by_minutes(m1, "D1", now))


def test_a_missing_part_leaves_the_candle_as_the_source_gave_it_and_says_which() -> None:
    m1 = minutes("2026-11-16 00:00", "2026-11-21 00:00")
    now = ts("2026-11-19 12:05:30")
    raw, parts = listed(m1, "D1", now), listed(m1, "M15", now)
    hole = ts("2026-11-17 10:15")
    rows = mh.market_rows(raw, "D1", now, parts=parts[parts["time"] != hole].reset_index(drop=True), short=True)
    assert rows.mixed.tolist() == [False, True, False, False]
    pd.testing.assert_series_equal(rows.frame.iloc[1], raw.iloc[1])
    assert rows.wanted == (ts("2026-11-17 00:00"), ts("2026-11-18 00:00"))
    # A part missing in closed hours is not needed.
    rows = mh.market_rows(raw, "D1", now, parts=parts[parts["time"] != ts("2026-11-17 22:15")], short=True)
    assert not rows.mixed.any()
    # The newest part may be late, no other one: with two late the candle stays as it is.
    late = parts[parts["time"] <= ts("2026-11-19 11:45")]
    week = listed(m1, "W1", now)
    assert not mh.market_rows(week, "W1", now, parts=late, short=True).mixed.any()
    assert mh.market_rows(week, "W1", now, parts=late.iloc[:-1], short=True).mixed.all()
    # Without any part every mixed candle stays, and all of it is wanted.
    rows = mh.market_rows(raw, "D1", now)
    assert rows.mixed.tolist() == [True, True, True, False] and rows.wanted == (ts("2026-11-16 00:00"), ts("2026-11-19 00:00"))


def test_the_first_candle_of_a_young_history_counts_its_parts_from_the_first_trade() -> None:
    m1 = minutes("2026-11-11 08:00", "2026-11-13 00:00")  # listed on a Wednesday at 08:00
    now = ts("2026-11-12 23:30:30")
    raw, parts = listed(m1, "D1", now), listed(m1, "M15", now)
    rows = mh.market_rows(raw, "D1", now, parts=parts, short=True)
    pd.testing.assert_frame_equal(rows.frame, by_minutes(m1, "D1", now))
    # Without "short" older candles exist somewhere: the parts before 08:00 are missing.
    assert mh.market_rows(raw, "D1", now, parts=parts).mixed.tolist() == [True, False]
    # Parts that begin later than the candle's own first trade are not its beginning, whatever "short" says.
    cut = parts[parts["time"] >= ts("2026-11-11 12:00")]
    assert mh.market_rows(raw, "D1", now, parts=cut, short=True).mixed.tolist() == [True, False]


def test_no_volume_stays_no_volume() -> None:
    m1 = minutes("2026-11-17 00:00", "2026-11-19 00:00")
    now = ts("2026-11-18 12:00:30")
    raw, parts = (listed(m1, tf, now).assign(volume=np.nan) for tf in ("D1", "M15"))
    rows = mh.market_rows(raw, "D1", now, parts=parts, short=True)
    assert rows.frame["volume"].isna().all() and not rows.mixed.any()


# --- built intervals -------------------------------------------------------------------------------------------------


BUILT = [("M1", "M2"), ("M5", "M10"), ("M15", "M45"), ("H1", "H3"), ("M15", "H1"), ("M15", "H4"), ("M15", "D1"),
         ("M15", "W1"), ("M15", "MN1"), ("MN1", "MN3")]  # fmt: skip


@pytest.mark.parametrize("source, target", BUILT)
@pytest.mark.parametrize("start, now", MOMENTS)
def test_longer_market_candles_equal_candles_built_from_the_minutes(source: str, target: str, start: str, now: str) -> None:
    m1, at = minutes(start, ts(now) + 60), ts(now)
    rows = mh.market_rows(listed(m1, source, at), source, at, parts=listed(m1, "M15", at), short=True)
    built = mh.market_resample(rows.frame, source, target, history_starts=True)
    pd.testing.assert_frame_equal(built.frame, by_minutes(m1, target, at))
    first = int(rows.frame["time"].iloc[0])
    assert built.partial is bool(slow_open_seconds(int(built.frame["time"].iloc[0]), first))


@pytest.mark.parametrize("source, target", [("M1", "M2"), ("M5", "M10"), ("M15", "M45"), ("M15", "H4"), ("H1", "H3")])
@pytest.mark.parametrize("starts", [False, True])
def test_without_closed_hours_the_result_is_resamples_own(source: str, target: str, starts: bool) -> None:
    rng = np.random.default_rng(5)
    m1 = minutes("2026-11-19 00:00", "2026-11-19 22:00").copy()  # a trading day from midnight: no candle of it begins before 00:00
    m1["volume"] = rng.random(len(m1)) * 300  # sums that round: added in the same order as resample
    m1.loc[rng.random(len(m1)) < 0.1, "volume"] = np.nan
    for now in ("2026-11-19 21:59:30", "2026-11-19 14:07:30", "2026-11-19 14:14:30"):
        raw = listed(m1, source, ts(now))
        for frame in (raw, raw.iloc[1:], raw.iloc[2:], raw.iloc[:1], raw.iloc[:0],
                      raw.drop(index=raw.index[[3, 4, 11]]), raw.drop(index=raw.index[[-2]])):  # fmt: skip
            frame = frame.reset_index(drop=True)
            expected, partial = cd.resample(frame, source, target, history_starts=starts)
            built = mh.market_resample(frame, source, target, history_starts=starts)
            pd.testing.assert_frame_equal(built.frame, expected)
            assert built.partial is partial


def test_a_candle_is_never_built_over_a_real_hole_and_closed_hours_are_no_hole() -> None:
    m1 = minutes("2026-11-26 12:00", "2026-11-27 04:00")  # Thanksgiving: closed 19:30 to 23:00
    now = ts("2026-11-27 03:30:30")
    rows = mh.market_rows(listed(m1, "M15", now), "M15", now).frame
    built = mh.market_resample(rows, "M15", "H4")
    assert built.frame["time"].tolist() == [ts("2026-11-26 12:00") + 14400 * i for i in range(4)]
    assert built.frame["closed"].tolist() == [True, True, True, False]
    holed = rows[rows["time"] != ts("2026-11-26 18:15")].reset_index(drop=True)
    built = mh.market_resample(holed, "M15", "H4")
    assert ts("2026-11-26 16:00") not in built.frame["time"].tolist() and len(built.frame) == 3


def test_a_longer_candle_is_mixed_when_one_of_its_parts_is() -> None:
    m1 = minutes("2026-06-01 00:00", "2026-11-21 00:00")
    now = ts("2026-11-20 12:00:30")
    raw, parts = listed(m1, "MN1", now), listed(m1, "M15", now)
    rows = mh.market_rows(raw, "MN1", now, parts=parts[parts["time"] != ts("2026-08-11 10:00")], short=True)
    assert rows.mixed.tolist() == [False, False, True, False, False, False]  # August
    built = mh.market_resample(rows.frame, "MN1", "MN3", mixed=rows.mixed, history_starts=True)
    assert built.frame["time"].tolist() == [ts("2026-04-01 00:00"), ts("2026-07-01 00:00"), ts("2026-10-01 00:00")]
    assert built.mixed.tolist() == [False, True, False] and built.partial is True


# --- what lies between two candles -----------------------------------------------------------------------------------


def test_a_closure_joins_two_candles_and_only_missing_market_time_is_a_gap() -> None:
    m1 = minutes("2026-11-19 00:00", "2026-11-23 06:00")
    now = ts("2026-11-23 05:00:30")
    rows = mh.market_rows(listed(m1, "M15", now), "M15", now).frame
    joined, gaps = mh.links(rows["time"].to_numpy(), "M15")
    assert rows["time"][joined].tolist() == [ts("2026-11-19 23:00"), ts("2026-11-22 23:00")] and not gaps.any()
    # One candle missing before the closure, one after it, one in the middle of a day: three gaps, and no join.
    lost = [ts("2026-11-19 21:45"), ts("2026-11-22 23:00"), ts("2026-11-20 10:00")]
    times = rows["time"][~rows["time"].isin(lost)].to_numpy()
    joined, gaps = mh.links(times, "M15")
    assert times[gaps].tolist() == [ts("2026-11-19 23:00"), ts("2026-11-20 10:15"), ts("2026-11-22 23:15")]
    assert not joined.any()
    days = mh.market_rows(listed(m1, "D1", now), "D1", now, parts=listed(m1, "M15", now), short=True).frame["time"].to_numpy()
    joined, gaps = mh.links(days, "D1")
    assert days[joined].tolist() == [ts("2026-11-22 00:00")] and not gaps.any()  # Saturday has no candle
    assert [part.tolist() for part in mh.links(days[:1], "D1")] == [[False], [False]]
    assert [part.tolist() for part in mh.links(days[:0], "D1")] == [[], []]
