"""core/volcone.py: the volatility cone «Хэлбэлзлийн хүрээ» (spec notes/specs/2026-12-20-cone-spec.md, section 6).

Pure maths on candle frames: no file is written. The real-history tests read data/binance_XAUUSDT_M15_history.csv
read-only and are skipped when it is absent.
"""

from __future__ import annotations

import bisect
import inspect
import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from backend.app.core import sessions
from backend.app.core import volcone as vc

HISTORY_CSV = Path(__file__).resolve().parents[2] / "data" / "binance_XAUUSDT_M15_history.csv"
DAY = 86400
START = sessions.days_from_civil(2025, 1, 6) * DAY  # a Monday, 00:00 UTC
PROBS = [0.025, 0.16, 0.5, 0.84, 0.975]


def always_open(t: float) -> bool:
    """A calendar on which the market never closes: every missing candle is a hole."""
    return False


def utc(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> int:
    return sessions.days_from_civil(year, month, day) * DAY + hour * 3600 + minute * 60


def candles_from_closes(times, closes, *, seed: int = 7, wick: float = 0.0003) -> pd.DataFrame:
    """A valid M15 candle frame whose opens are the previous closes, with small wicks."""
    times = np.asarray(times, dtype=np.int64)
    closes = np.asarray(closes, dtype=float)
    rng = np.random.default_rng(seed)
    opens = np.concatenate([[closes[0]], closes[:-1]])
    extra = np.abs(rng.normal(0.0, wick, len(closes))) * closes
    return pd.DataFrame({
        "time": times,
        "open": opens,
        "high": np.maximum(opens, closes) + extra,
        "low": np.minimum(opens, closes) - extra,
        "close": closes,
        "volume": np.nan,
        "closed": True,
    })  # fmt: skip


def walk_frame(days: float, *, start: int = START, seed: int = 1, vol: float = 0.001, price: float = 3000.0,
               vol_of=None) -> pd.DataFrame:
    """A 24/7 random walk of M15 candles. ``vol_of(open_time)`` may give each candle its own volatility."""
    n = int(round(days * 96))
    times = start + 900 * np.arange(n, dtype=np.int64)
    rng = np.random.default_rng(seed)
    scale = np.full(n, vol) if vol_of is None else np.array([vol_of(int(t)) for t in times])
    closes = price * np.exp(np.cumsum(rng.normal(0.0, 1.0, n) * scale))
    return candles_from_closes(times, closes, seed=seed + 1)


def drop_closed(frame: pd.DataFrame, closed=sessions.calendar_closed) -> pd.DataFrame:
    """The frame as a feed with closed-market gaps would give it: no candle for a calendar-closed quarter hour."""
    keep = [not closed(int(t)) for t in frame["time"]]
    return frame[keep].reset_index(drop=True)


def end_of(frame: pd.DataFrame) -> int:
    return int(frame["time"].iloc[-1]) + 900


def prices(point) -> list[float]:
    return [point[key] for key in vc.PRICE_KEYS]


# --- the maths ---------------------------------------------------------------------------------------------------


def test_quantiles_are_sample_quantiles_of_log_returns():
    a = 0.0001  # a straight trend in log price: every step-k return is k * a
    n = 92 * 96
    times = START + 900 * np.arange(n)
    trend = vc.prepare(candles_from_closes(times, 3000.0 * np.exp(a * np.arange(n))), closed=always_open)
    as_of = int(trend.time[-1]) + 900
    model = vc.cone(trend, as_of=as_of, horizon="4h", lookback="3m", closed=always_open)
    assert model["available"] and model["state"] == "open"
    anchor = float(trend.close[-1])
    for k, point in enumerate(model["points"]):
        assert prices(point) == pytest.approx([anchor * math.exp(k * a)] * 5, rel=1e-12)

    d = 0.002  # closes alternate between two prices: step-1 returns are -d or +d, step-2 returns are exactly 0
    closes = np.where(np.arange(n) % 2 == 0, 3000.0, 3000.0 * math.exp(d))
    flip = vc.prepare(candles_from_closes(times, closes), closed=always_open)
    model = vc.cone(flip, as_of=as_of, horizon="4h", lookback="3m", closed=always_open)
    anchor = float(flip.close[-1])
    one, two = model["points"][1], model["points"][2]
    down, up = anchor * math.exp(-d), anchor * math.exp(d)
    assert [one["p025"], one["p16"], one["p84"], one["p975"]] == pytest.approx([down, down, up, up], rel=1e-12)
    origin_index = np.flatnonzero((times + 900 >= as_of - 91 * DAY) & (times + 900 + 4 * 3600 <= as_of))
    returns = np.where(origin_index % 2 == 0, d, -d)  # from a low close up, from a high close down
    assert one["p50"] == pytest.approx(anchor * math.exp(float(np.quantile(returns, 0.5))), rel=1e-12)
    assert prices(two) == [anchor] * 5
    assert model["origins"] == len(origin_index) == model["samples"]


def scalar_reference(frame: pd.DataFrame, *, as_of: int, horizon: str, lookback: str, closed):
    """A slow, independent loop over 6.3 and 6.4: (state, origins, quantiles per step).

    A sample is valid when no slot between its last candle and the target time is calendar-open (prefix sums of
    the calendar's open slots on the quarter-hour grid).
    """
    times = [int(t) for t in frame["time"]]
    closes = [float(c) for c in frame["close"]]
    step, steps = vc.HORIZONS[horizon]
    span = step * steps
    length = vc.LOOKBACK_DAYS[lookback] * DAY
    grid = times[0]
    prefix = [0]
    for s in range((as_of - grid) // 900 + 1):
        prefix.append(prefix[-1] + (0 if closed(grid + 900 * s) else 1))

    def open_slots(a: int, b: int) -> int:  # calendar-open slots u in [a, b)
        return prefix[(b - grid) // 900] - prefix[(a - grid) // 900]

    def state_of(t: int) -> str:
        return "closed" if closed(t) and closed(t + 3600) else "open"

    state = state_of(as_of)
    origins = [i for i, t in enumerate(times)
               if as_of - length <= t + 900 and t + 900 + span <= as_of and state_of(t + 900) == state]
    out = []
    for k in range(1, steps + 1):
        values = []
        for i in origins:
            target = times[i] + 900 + k * step
            j = bisect.bisect_right(times, target - 900) - 1
            if open_slots(times[j] + 900, target) == 0:
                values.append(math.log(closes[j]) - math.log(closes[i]))
        out.append(np.quantile(values, PROBS))
    return state, len(origins), out


@pytest.mark.parametrize("gapped", [False, True])
def test_cone_equals_a_scalar_reference_at_every_step(monkeypatch, gapped):
    monkeypatch.setattr(vc, "MIN_INDEPENDENT", 10)  # so that 3 months also serve the 7-day horizon here
    frame = walk_frame(100, seed=11)
    holes = [2000, 2001, 5000, 7777, 9100]  # open-market candles that never came
    frame = frame.drop(index=holes).reset_index(drop=True)
    if gapped:
        frame = drop_closed(frame)
    series = vc.prepare(frame)
    as_of = end_of(frame)
    for horizon in vc.HORIZONS:
        model = vc.cone(series, as_of=as_of, horizon=horizon, lookback="3m")
        state, origins, reference = scalar_reference(frame, as_of=as_of, horizon=horizon, lookback="3m",
                                                     closed=sessions.calendar_closed)
        assert model["available"], model
        assert model["state"] == state and model["origins"] == origins
        anchor = float(frame["close"].iloc[-1])
        for k, quantiles in enumerate(reference, start=1):
            expected = [anchor * math.exp(q) for q in quantiles]
            assert prices(model["points"][k]) == pytest.approx(expected, rel=1e-12, abs=0), (horizon, k)


def test_samples_come_only_from_origins_in_the_same_market_state():
    loud, quiet = 0.002, 0.000002
    frame = walk_frame(100, seed=5, vol_of=lambda t: quiet if sessions.calendar_closed(t) else loud)
    weekend = utc(2025, 4, 12, 12)  # Saturday noon: closed
    weekday = utc(2025, 4, 15, 15)  # Tuesday afternoon: open
    for as_of, state in ((weekend, "closed"), (weekday, "open")):
        assert vc.state_at(as_of) == state
        cut = series_cut(frame, as_of)
        model = vc.cone(vc.prepare(cut), as_of=as_of, horizon="4h", lookback="3m")
        assert model["available"] and model["state"] == state
        expected = sum(
            1 for t in cut["time"]
            if as_of - 91 * DAY <= t + 900 <= as_of - 4 * 3600 and vc.state_at(int(t) + 900) == state
        )  # fmt: skip
        assert model["origins"] == expected
        if state == "closed":
            closed_width = model["end"]["p84"] / model["end"]["p16"] - 1
        else:
            open_width = model["end"]["p84"] / model["end"]["p16"] - 1
    assert closed_width < open_width / 5  # the quiet weekend windows never widen or narrow the open cone


def series_cut(frame: pd.DataFrame, as_of: int) -> pd.DataFrame:
    return frame[frame["time"] + 900 <= as_of].reset_index(drop=True)


def test_the_daily_break_is_open_and_a_weekend_or_holiday_is_closed():
    assert vc.state_at(utc(2026, 12, 15, 22)) == "open"  # Tuesday 17:00 New York: the daily break
    assert sessions.calendar_closed(utc(2026, 12, 15, 22))
    assert vc.state_at(utc(2026, 12, 15, 15)) == "open"
    assert vc.state_at(utc(2026, 12, 18, 22)) == "closed"  # Friday close
    assert vc.state_at(utc(2026, 12, 19, 12)) == "closed"  # Saturday
    assert vc.state_at(utc(2026, 12, 20, 21, 45)) == "closed"  # Sunday, more than an hour before the open
    assert vc.state_at(utc(2026, 12, 20, 22)) == "open"  # Sunday, one hour before the open
    assert vc.state_at(utc(2026, 12, 25, 12)) == "closed"  # Christmas (a Friday)
    assert vc.state_at(utc(2026, 11, 26, 19, 30)) == "closed"  # Thanksgiving: early close 14:30 New York
    assert vc.state_at(utc(2026, 11, 26, 19, 15)) == "open"
    assert vc.state_at(utc(2026, 11, 26, 22)) == "open"  # reopens 18:00 New York


def test_origins_are_every_matching_candle_whose_path_ends_by_as_of():
    frame = walk_frame(95, seed=3)
    series = vc.prepare(frame, closed=always_open)
    as_of = end_of(frame)
    for horizon in ("4h", "24h"):
        span = vc.HORIZONS[horizon][0] * vc.HORIZONS[horizon][1]
        model = vc.cone(series, as_of=as_of, horizon=horizon, lookback="3m", closed=always_open)
        # o from as_of - L to as_of - H, both ends included: one more than the slots between them
        assert model["origins"] == (91 * DAY - span) // 900 + 1
        assert model["window_start"] == as_of - 91 * DAY
    # the first origin may sit exactly at the window's start; one candle less is too short
    exact = frame[frame["time"] + 900 >= as_of - 91 * DAY].reset_index(drop=True)
    assert int(exact["time"].iloc[0]) + 900 == as_of - 91 * DAY
    assert vc.cone(vc.prepare(exact, closed=always_open), as_of=as_of, horizon="4h", lookback="3m",
                   closed=always_open)["available"]
    short = exact.iloc[1:].reset_index(drop=True)
    model = vc.cone(vc.prepare(short, closed=always_open), as_of=as_of, horizon="4h", lookback="3m", closed=always_open)
    assert model["reason"] == "history_too_short"


def test_independent_is_the_greedy_count_of_non_overlapping_windows():
    origins = np.array([0, 900, 13500, 14400, 20000, 28799, 28800, 30000, 43200], dtype=np.int64)
    assert vc._greedy_independent(origins, 14400) == 4  # 0, 14400, 28800, 43200
    assert vc._greedy_independent(origins[1:], 14400) == 3  # 900, 20000, 43200
    assert vc._greedy_independent(np.array([], dtype=np.int64), 14400) == 0
    frame = walk_frame(95, seed=4)
    model = vc.cone(vc.prepare(frame, closed=always_open), as_of=end_of(frame), horizon="7d", lookback="3m",
                    closed=always_open)
    assert model["reason"] == "too_few_independent"
    assert model["independent"] == 13 and model["need"] == vc.MIN_INDEPENDENT
    assert model["points"] == [] and model["end"] is None


def test_points_are_ordered_start_at_the_anchor_and_step_in_calendar_time():
    frame = walk_frame(95, seed=6)
    series = vc.prepare(frame)
    as_of = end_of(frame)
    anchor = float(frame["close"].iloc[-1])
    out = vc.cones(series, as_of=as_of, horizon="24h")
    assert out["available"] and out["anchor"] == anchor and out["end_time"] == as_of + 86400
    model = out["models"]["3m"]
    assert len(model["points"]) == 25
    assert prices(model["points"][0]) == [anchor] * 5
    for k, point in enumerate(model["points"]):
        assert point["step"] == k and point["time"] == as_of + k * 3600
        values = prices(point)
        assert values == sorted(values) and all(math.isfinite(v) and v > 0 for v in values)
    assert model["end"] == {key: model["points"][-1][key] for key in vc.PRICE_KEYS}
    assert out["touches_closed"] is True  # every 24-hour window holds a daily break


def scrambled_after(frame: pd.DataFrame, as_of: int, seed: int) -> pd.DataFrame:
    """The frame with every candle after ``as_of`` given other prices, and some of them removed."""
    later = frame["time"] + 900 > as_of
    rng = np.random.default_rng(seed)
    out = frame.copy()
    closes = out["close"].to_numpy(copy=True)
    closes[later.to_numpy()] = closes[later.to_numpy()] * np.exp(rng.normal(0, 0.05, int(later.sum())))
    fresh = candles_from_closes(out["time"], closes, seed=seed)
    out.loc[later, ["open", "high", "low", "close"]] = fresh.loc[later, ["open", "high", "low", "close"]]
    drop = out.index[later][::7]
    return out.drop(index=drop).reset_index(drop=True)


def assert_no_look_ahead(frame: pd.DataFrame, as_of: int, closed=sessions.calendar_closed) -> None:
    full = vc.prepare(frame, closed=closed)
    others = (
        vc.prepare(series_cut(frame, as_of), closed=closed),  # truncated at as_of
        vc.prepare(scrambled_after(frame, as_of, 3), closed=closed),  # later candles changed or removed
        vc.prepare(frame, closed=closed, until=end_of(frame) + 86400),  # walked further after the last candle
    )
    for horizon in vc.HORIZONS:
        expected = vc.cones(full, as_of=as_of, horizon=horizon, closed=closed)
        assert expected["available"], expected
        for other in others:
            assert vc.cones(other, as_of=as_of, horizon=horizon, closed=closed) == expected


def test_no_look_ahead_on_synthetic_candles():
    frame = walk_frame(110, seed=8)
    as_of = START + 100 * DAY + 13 * 900
    assert vc.cones(vc.prepare(frame), as_of=as_of, horizon="4h")["models"]["3m"]["available"]
    assert_no_look_ahead(frame, as_of)
    assert_no_look_ahead(drop_closed(frame), as_of)


@pytest.mark.parametrize("gapped", [False, True])
def test_no_look_ahead_on_a_slice_of_real_m15_history(gapped):
    if not HISTORY_CSV.exists():
        pytest.skip("data/binance_XAUUSDT_M15_history.csv is not present")
    frame = pd.read_csv(HISTORY_CSV, nrows=12_000)  # read-only
    frame["closed"] = frame["closed"].astype(bool)
    if gapped:
        frame = drop_closed(frame)
    as_of = int(frame["time"].iloc[int(len(frame) * 0.8)]) + 900
    out = vc.cones(vc.prepare(frame), as_of=as_of, horizon="4h")
    assert out["models"]["3m"]["available"]
    assert_no_look_ahead(frame, as_of)


def test_closed_time_is_read_across_not_dropped():
    gapped = drop_closed(walk_frame(30, start=utc(2025, 3, 3), seed=9))
    series = vc.prepare(gapped)
    friday_close = utc(2025, 3, 7, 22)  # 17:00 New York (US winter time)
    last = gapped[gapped["time"] == friday_close - 900]
    assert len(last) == 1 and series.missing.sum() == 0
    friday_price = float(last["close"].iloc[0])
    sunday_open = utc(2025, 3, 9, 22)  # 18:00 New York: US summer time began that morning
    for t in range(friday_close, sunday_open + 1, 900):  # the whole weekend reads Friday's last close
        assert vc.value_at(series, t) == (friday_price, True)
    assert vc.value_at(series, sunday_open + 900) != (friday_price, True)
    # a window wholly in closed time: every step returns 0
    assert vc.state_at(friday_close) == "closed"
    for k in range(1, 17):
        assert vc.value_at(series, friday_close + k * 900)[0] == friday_price
    # a Friday origin whose horizon ends in the weekend reads Friday's last close
    as_of = utc(2025, 3, 7, 20)
    verdict = vc.settle(vc.prepare(gapped, until=as_of + 14400), as_of=as_of, horizon="4h",
                        edges={"p025": 1, "p16": 2, "p84": 1e9, "p975": 2e9}, verified_until=as_of + 14400)
    assert verdict["status"] == "scored" and verdict["close_price"] == friday_price
    assert verdict["close_time"] == friday_close and verdict["path_complete"] is True


def test_a_hole_in_open_hours_drops_only_the_samples_that_end_in_it():
    frame = walk_frame(95, seed=12)
    as_of = end_of(frame)
    whole = vc.cone(vc.prepare(frame, closed=always_open), as_of=as_of, horizon="4h", lookback="3m", closed=always_open)
    hole = 5000
    gap = frame.drop(index=[hole, hole + 1, hole + 2]).reset_index(drop=True)
    model = vc.cone(vc.prepare(gap, closed=always_open), as_of=as_of, horizon="4h", lookback="3m", closed=always_open)
    assert model["available"]
    assert model["origins"] == whole["origins"] - 3  # the three missing candles are no origins
    assert model["samples"] == model["origins"] - 3  # three windows end in the hole at the last step
    assert model["missing_open_share"] == round(3 / (91 * 96 + 1), 6)  # 8,734 candles in the window, 3 slots missing
    h = int(frame["time"].iloc[hole])
    series = vc.prepare(gap, closed=always_open)
    assert vc.value_at(series, h) == (float(frame["close"].iloc[hole - 1]), True)  # the candle before the hole
    for t in (h + 900, h + 1800, h + 2700):
        assert vc.value_at(series, t)[1] is False
    assert vc.value_at(series, h + 3600) == (float(frame["close"].iloc[hole + 3]), True)


def test_a_feed_cut_to_market_hours_agrees_on_windows_without_closed_time():
    full = walk_frame(40, seed=13)
    gapped = drop_closed(full)
    a, b = vc.prepare(full), vc.prepare(gapped)
    checked = 0
    for o in range(START + 10 * DAY, START + 39 * DAY, 4 * 900):
        if any(sessions.calendar_closed(u) for u in range(o - 900, o + 14400, 900)):
            continue
        for k in range(1, 17):
            assert vc.value_at(a, o + k * 900) == vc.value_at(b, o + k * 900)
        checked += 1
    assert checked > 300


def test_too_little_history_is_unavailable_never_a_shorter_window():
    short = walk_frame(60, seed=14)
    out = vc.cones(vc.prepare(short), as_of=end_of(short), horizon="4h")
    model = out["models"]["3m"]
    assert model["reason"] == "history_too_short" and model["available"] is False
    assert model["have_days"] == 60.0 and model["need_days"] == 91
    assert model["points"] == [] and model["end"] is None and model["origins"] == 0 and model["tail_weak"] is None
    longer = walk_frame(300, seed=15)
    out = vc.cones(vc.prepare(longer), as_of=end_of(longer), horizon="4h")
    assert out["models"]["3m"]["available"] is True
    assert out["models"]["1y"]["reason"] == "history_too_short" and out["models"]["1y"]["need_days"] == 364
    assert out["models"]["long"]["reason"] == "history_too_short" and out["models"]["long"]["need_days"] == 728
    assert out["history"]["candles"] == len(longer) and out["history"]["span_days"] == 300.0


def test_three_months_cannot_serve_seven_days():
    frame = walk_frame(400, seed=16)
    out = vc.cones(vc.prepare(frame, closed=always_open), as_of=end_of(frame), horizon="7d", closed=always_open)
    assert out["models"]["3m"]["reason"] == "too_few_independent" and out["models"]["3m"]["independent"] == 13
    assert out["models"]["1y"]["available"] is True and out["models"]["1y"]["independent"] == 52
    assert out["models"]["1y"]["tail_weak"] is True


def test_a_gapped_feed_has_no_closed_state_cone():
    gapped = drop_closed(walk_frame(372, start=utc(2025, 1, 6), seed=17))
    series = vc.prepare(gapped)
    friday = utc(2026, 1, 9, 22)  # a Friday close: the anchor candle exists, the state is closed
    assert vc.state_at(friday) == "closed" and int(series.time[-1]) >= friday - 900
    out = vc.cones(series, as_of=friday, horizon="4h")
    assert out["available"] and out["state"] == "closed"
    assert out["models"]["3m"]["reason"] == "too_few_independent"  # about 13 Friday closes in 91 days
    assert out["models"]["1y"]["reason"] == "too_few_samples"  # enough Fridays, far too few samples
    assert out["models"]["1y"]["samples"] < vc.MIN_SAMPLES
    assert all(not model["available"] for model in out["models"].values())
    opened = vc.cones(series, as_of=utc(2026, 1, 8, 15), horizon="4h")
    assert opened["state"] == "open" and opened["models"]["3m"]["available"]


def test_tail_weak_below_200_independent_windows(monkeypatch):
    frame = walk_frame(95, seed=18)
    series = vc.prepare(frame, closed=always_open)
    as_of = end_of(frame)
    four = vc.cone(series, as_of=as_of, horizon="4h", lookback="3m", closed=always_open)
    day = vc.cone(series, as_of=as_of, horizon="24h", lookback="3m", closed=always_open)
    assert four["independent"] == 91 * 6 and four["tail_weak"] is False
    assert day["independent"] == 91 and day["tail_weak"] is True
    monkeypatch.setattr(vc, "WEAK_TAIL_INDEPENDENT", day["independent"])
    assert vc.cone(series, as_of=as_of, horizon="24h", lookback="3m", closed=always_open)["tail_weak"] is False
    monkeypatch.setattr(vc, "WEAK_TAIL_INDEPENDENT", day["independent"] + 1)
    assert vc.cone(series, as_of=as_of, horizon="24h", lookback="3m", closed=always_open)["tail_weak"] is True


def test_long_needs_two_years_then_uses_all_history():
    frame = walk_frame(729, seed=19, vol=0.0005)
    as_of = end_of(frame)
    long_enough = vc.cone(vc.prepare(frame, closed=always_open), as_of=as_of, horizon="4h", lookback="long",
                          closed=always_open)
    assert long_enough["available"] and long_enough["lookback_days"] == 729.0
    assert long_enough["window_start"] == START
    assert long_enough["origins"] == (as_of - 14400 - (START + 900)) // 900 + 1  # every candle's close is an origin
    short = frame[frame["time"] >= START + 2 * DAY].reset_index(drop=True)  # 727 days
    model = vc.cone(vc.prepare(short, closed=always_open), as_of=as_of, horizon="4h", lookback="long",
                    closed=always_open)
    assert model["reason"] == "history_too_short" and model["have_days"] == 727.0 and model["need_days"] == 728
    assert model["lookback_days"] is None


def test_holes_over_two_percent_make_a_lookback_unavailable():
    frame = walk_frame(95, seed=20)
    rng = np.random.default_rng(1)
    drop = rng.choice(np.arange(100, len(frame) - 100), size=int(0.03 * len(frame)), replace=False)
    holed = frame.drop(index=drop).reset_index(drop=True)
    model = vc.cone(vc.prepare(holed, closed=always_open), as_of=end_of(frame), horizon="4h", lookback="3m",
                    closed=always_open)
    assert model["reason"] == "history_holes"
    assert 0.025 < model["missing_open_share"] < 0.035


def test_bad_frames_raise_in_prepare_and_never_give_a_cone():
    good = walk_frame(2, seed=21)
    bad = []
    nan = good.copy()
    nan.loc[5, "close"] = np.nan
    bad.append(nan)
    zero = good.copy()
    zero.loc[5, ["open", "high", "low", "close"]] = 0.0
    bad.append(zero)
    bad.append(good.iloc[::-1].reset_index(drop=True))
    misaligned = good.copy()
    misaligned.loc[3, "time"] += 60
    bad.append(misaligned)
    bad.append(pd.concat([good.iloc[:5], good.iloc[4:]]).reset_index(drop=True))
    for frame in bad:
        with pytest.raises(ValueError):
            vc.prepare(frame)


def test_the_calendar_is_a_parameter_and_defaults_to_calendar_closed():
    for function in (vc.state_at, vc.prepare, vc.cone, vc.cones):
        assert inspect.signature(function).parameters["closed"].default is sessions.calendar_closed
    gapped = drop_closed(walk_frame(95, seed=22))
    calendar = vc.prepare(gapped)
    assert int(calendar.missing.sum()) == 0
    assert vc.cone(calendar, as_of=end_of(gapped), horizon="4h", lookback="3m")["available"]
    blind = vc.prepare(gapped, closed=always_open)
    assert int(blind.missing.sum()) > 0.2 * len(gapped)  # every weekend and daily break is a hole now
    model = vc.cone(blind, as_of=end_of(gapped), horizon="4h", lookback="3m", closed=always_open)
    assert model["reason"] == "history_holes"


def test_origin_grids():
    assert [h for h in range(24) if vc.is_origin("4h", utc(2026, 12, 15, h))] == [0, 4, 8, 12, 16, 20]
    assert not vc.is_origin("4h", utc(2026, 12, 15, 4, 15))
    assert [h for h in range(24) if vc.is_origin("24h", utc(2026, 12, 15, h))] == [4]
    monday = utc(2026, 12, 14, 4)
    assert sessions.weekday(monday // DAY) == 0
    assert vc.is_origin("7d", monday) and not vc.is_origin("7d", utc(2026, 12, 15, 4))
    assert vc.next_origin("7d", monday) == monday + 7 * DAY
    assert vc.next_origin("7d", monday - 1) == monday
    assert vc.next_origin("24h", utc(2026, 12, 15, 4)) == utc(2026, 12, 16, 4)
    assert vc.next_origin("24h", utc(2026, 12, 15, 3, 45)) == utc(2026, 12, 15, 4)
    assert vc.next_origin("4h", utc(2026, 12, 15, 21)) == utc(2026, 12, 16, 0)
    assert vc.week_of(monday) == vc.week_of(monday + 7 * DAY - 4 * 3600 - 1) == vc.week_of(monday + 7 * DAY) - 1


# --- settlement ----------------------------------------------------------------------------------------------------

EDGES = {"p025": 2900.0, "p16": 2950.0, "p84": 3050.0, "p975": 3100.0}


def flat_frame(hours: float, price: float = 3000.0, start: int = START) -> pd.DataFrame:
    n = int(hours * 4)
    return candles_from_closes(start + 900 * np.arange(n), np.full(n, price), wick=0.0)


def test_settle_waits_until_the_range_is_verified_through_the_end():
    frame = flat_frame(30)
    as_of = START + 4 * 3600
    series = vc.prepare(frame, until=as_of + 14400)
    assert vc.settle(series, as_of=as_of, horizon="4h", edges=EDGES, verified_until=as_of + 14400 - 900) == {
        "status": "wait"}
    assert vc.settle(series, as_of=as_of, horizon="4h", edges=EDGES, verified_until=as_of + 14400)["status"] == "scored"


def test_settle_counts_the_edges_as_inside():
    frame = flat_frame(30)
    as_of = START + 4 * 3600
    for price, inside68, inside95 in ((3050.0, True, True), (3100.0, False, True), (2950.0, True, True),
                                      (2900.0, False, True), (3100.01, False, False)):
        edited = frame.copy()
        end = as_of + 14400
        row = edited.index[edited["time"] == end - 900][0]
        edited.loc[row, ["close", "high", "low"]] = [price, max(price, 3000.0), min(price, 3000.0)]
        edited.loc[row + 1, ["open", "high", "low"]] = [price, max(price, 3000.0), min(price, 3000.0)]
        verdict = vc.settle(vc.prepare(edited, until=end), as_of=as_of, horizon="4h", edges=EDGES, verified_until=end)
        assert (verdict["inside68"], verdict["inside95"]) == (inside68, inside95), price
        assert verdict["close_price"] == price and verdict["close_time"] == end


def test_settle_reads_the_last_close_across_closed_time():
    gapped = drop_closed(walk_frame(10, start=utc(2025, 3, 3), seed=23))
    as_of = utc(2025, 3, 7, 4)  # Friday 04:00 UTC; the 24-hour horizon ends Saturday 04:00
    end = as_of + DAY
    verdict = vc.settle(vc.prepare(gapped, until=end), as_of=as_of, horizon="24h", edges=EDGES, verified_until=end)
    friday = gapped[gapped["time"] == utc(2025, 3, 7, 21, 45)]
    assert verdict["status"] == "scored" and verdict["close_price"] == float(friday["close"].iloc[0])
    assert verdict["close_time"] == utc(2025, 3, 7, 22) and verdict["path_complete"] is True
    path = gapped[(gapped["time"] >= as_of) & (gapped["time"] < end)]
    assert verdict["path_high"] == max(float(path["high"].max()), verdict["close_price"])
    assert verdict["path_low"] == min(float(path["low"].min()), verdict["close_price"])


def test_settle_is_unscorable_when_open_candles_before_the_end_are_absent():
    frame = flat_frame(30)
    as_of = START + 4 * 3600
    end = as_of + 14400
    no_last = frame[frame["time"] != end - 900].reset_index(drop=True)
    assert vc.settle(vc.prepare(no_last, until=end), as_of=as_of, horizon="4h", edges=EDGES, verified_until=end) == {
        "status": "unscorable", "reason": "no_candles"}
    tail_cut = frame[frame["time"] < end - 1800].reset_index(drop=True)  # the store ends before the horizon does
    assert vc.settle(vc.prepare(tail_cut, until=end), as_of=as_of, horizon="4h", edges=EDGES,
                     verified_until=end)["reason"] == "no_candles"
    no_anchor = frame[frame["time"] != as_of - 900].reset_index(drop=True)
    assert vc.settle(vc.prepare(no_anchor, until=end), as_of=as_of, horizon="4h", edges=EDGES,
                     verified_until=end)["reason"] == "no_candles"


def test_closed_inside_and_stayed_inside_are_kept_apart():
    frame = flat_frame(30)
    as_of = START + 4 * 3600
    end = as_of + 14400
    pierced = frame.copy()
    row = pierced.index[pierced["time"] == as_of + 3600][0]
    pierced.loc[row, "high"] = 3075.0  # above the 68% edge, inside the 95% one; the close stays at 3000
    verdict = vc.settle(vc.prepare(pierced, until=end), as_of=as_of, horizon="4h", edges=EDGES, verified_until=end)
    assert verdict["inside68"] is True and verdict["stayed68"] is False
    assert verdict["inside95"] is True and verdict["stayed95"] is True
    assert verdict["path_high"] == 3075.0 and verdict["reason"] is None
    holed = pierced[pierced["time"] != as_of + 7200].reset_index(drop=True)  # an open-market candle missing mid-path
    verdict = vc.settle(vc.prepare(holed, until=end), as_of=as_of, horizon="4h", edges=EDGES, verified_until=end)
    assert verdict["status"] == "scored" and verdict["inside68"] is True
    assert verdict["path_complete"] is False and verdict["stayed68"] is None and verdict["stayed95"] is None
    assert verdict["reason"] == "path_hole"


def test_settle_never_reads_candles_after_the_end():
    frame = walk_frame(3, seed=24)
    as_of = START + DAY
    end = as_of + 14400
    edges = {"p025": 1.0, "p16": 2900.0, "p84": 3000.0, "p975": 9999.0}
    base = vc.settle(vc.prepare(frame, until=end), as_of=as_of, horizon="4h", edges=edges, verified_until=end + DAY)
    cut = frame[frame["time"] < end].reset_index(drop=True)
    assert vc.settle(vc.prepare(cut, until=end), as_of=as_of, horizon="4h", edges=edges, verified_until=end) == base
    other = scrambled_after(frame, end, 5)
    assert vc.settle(vc.prepare(other, until=end), as_of=as_of, horizon="4h", edges=edges,
                     verified_until=end + DAY) == base
    assert base["status"] == "scored"


# --- intervals, verdicts, tallies, record --------------------------------------------------------------------------


def test_interval_needs_twelve_weeks_is_seeded_and_sorts_its_weeks():
    rng = np.random.default_rng(3)
    n = rng.integers(10, 40, 12)
    hits = (n * 0.68).astype(int)
    assert vc.coverage_interval(n[:11], hits[:11]) is None
    first = vc.coverage_interval(n, hits)
    assert first == vc.coverage_interval(n, hits)
    pick = np.random.default_rng(vc.BOOT_SEED).integers(0, 12, size=(vc.BOOT_DRAWS, 12))
    by_hand = np.percentile(hits[pick].sum(axis=1) / n[pick].sum(axis=1), [2.5, 97.5])
    assert first == (round(float(by_hand[0]), 6), round(float(by_hand[1]), 6))
    assert first[0] <= hits.sum() / n.sum() <= first[1]
    monday = utc(2026, 1, 5, 4)
    rows = []
    for week in range(13):
        for k in range(20):
            rows.append({"as_of": monday + week * 7 * DAY + k * 14400, "status": "scored", "inside68": k % 3 != 0,
                         "inside95": k != 7, "path_complete": True, "stayed68": False, "stayed95": k % 2 == 0})
    one = vc.tally(rows, horizon="4h")
    shuffled = list(rows)
    np.random.default_rng(9).shuffle(shuffled)
    assert vc.tally(shuffled, horizon="4h") == one
    assert one["weeks"] == 13 and one["interval68"] is not None and one["interval95"] is not None
    assert vc.tally(rows[: 20 * 11], horizon="4h")["interval68"] is None


def test_band_verdict_and_gate():
    assert vc.band_verdict(0.68, (0.60, 0.70)) == "ok"
    assert vc.band_verdict(0.68, (0.68, 0.70)) == "ok"
    assert vc.band_verdict(0.68, (0.55, 0.6799)) == "narrow"
    assert vc.band_verdict(0.95, (0.951, 0.99)) == "wide"
    assert vc.gate_met(300, 12) and not vc.gate_met(299, 50) and not vc.gate_met(1000, 11)
    assert (vc.GATE_MIN_SCORED, vc.GATE_MIN_WEEKS) == (300, 12)


def test_tally_counts_and_groups_by_origin_hour():
    t = utc(2026, 12, 14, 4)
    rows = [
        {"as_of": t, "status": "scored", "inside68": 1, "inside95": 1, "path_complete": 1, "stayed68": 1, "stayed95": 1},
        {"as_of": t + 14400, "status": "scored", "inside68": 0, "inside95": 1, "path_complete": 1, "stayed68": 0,
         "stayed95": 0},
        {"as_of": t + DAY, "status": "scored", "inside68": True, "inside95": True, "path_complete": False,
         "stayed68": None, "stayed95": None},
        {"as_of": t + 8 * DAY, "status": "scored", "inside68": False, "inside95": False, "path_complete": True,
         "stayed68": False, "stayed95": False},
        {"as_of": t - 4 * 3600, "status": "unscorable", "reason": "no_candles"},
        {"as_of": t + 9 * DAY, "status": "pending"},
    ]
    out = vc.tally(rows, horizon="4h")
    assert {k: out[k] for k in ("rows", "n", "pending", "unscorable", "inside68", "inside95", "n_path", "stayed68",
                                "stayed95", "weeks")} == {
        "rows": 6, "n": 4, "pending": 1, "unscorable": 1, "inside68": 2, "inside95": 3, "n_path": 3, "stayed68": 1,
        "stayed95": 1, "weeks": 2}
    assert out["since"] == t - 4 * 3600 and out["last"] == t + 8 * DAY
    assert out["by_origin_hour"] == {"04": {"n": 3, "inside68": 2, "inside95": 2},
                                     "08": {"n": 1, "inside68": 0, "inside95": 1}}
    assert out["interval68"] is None and out["interval95"] is None
    empty = vc.tally([], horizon="24h")
    assert empty["n"] == 0 and empty["since"] is None and empty["by_origin_hour"] == {}
    with pytest.raises(ValueError):
        vc.tally(rows, horizon="1h")


def good_record(feed=("binance", "XAUUSDT")) -> dict:
    tally = {"available": True, "reason": None, "rows": 10, "n": 10, "pending": 0, "unscorable": 0, "inside68": 7,
             "inside95": 9, "n_path": 10, "stayed68": 4, "stayed95": 8, "weeks": 2, "interval68": None,
             "interval95": None, "explored": {"n": 3, "inside68": 2, "inside95": 3}, "by_origin_hour": {}}
    series = {h: {lb: {s: dict(tally) for s in vc.STATES} for lb in vc.LOOKBACK_DAYS} for h in vc.HORIZONS}
    series["7d"]["3m"]["open"] = {"available": False, "reason": "not_measured"}
    return {"kind": "volcone_backtest", "version": 1, "model_version": vc.MODEL_VERSION,
            "feed": {"source": feed[0], "symbol": feed[1], "timeframe": "M15"}, "calendar": sessions.CALENDAR_LABEL,
            "series": series}


def test_check_record_reasons():
    feed = ("binance", "XAUUSDT")
    label = sessions.CALENDAR_LABEL
    assert vc.check_record(good_record(), feed=feed, calendar=label) is None
    assert vc.check_record(None, feed=feed, calendar=label) == "invalid_record"
    assert vc.check_record({**good_record(), "kind": "other"}, feed=feed, calendar=label) == "invalid_record"
    assert vc.check_record({**good_record(), "version": 2}, feed=feed, calendar=label) == "invalid_record"
    assert vc.check_record(good_record(("csv", "XAUUSD")), feed=feed, calendar=label) == "other_feed"
    assert vc.check_record({**good_record(), "model_version": 2}, feed=feed, calendar=label) == "other_model"
    assert vc.check_record(good_record(), feed=feed, calendar="another calendar") == "other_model"
    broken = good_record()
    broken["series"]["4h"]["3m"]["open"]["inside68"] = 11  # more inside the 68% band than scored
    assert vc.check_record(broken, feed=feed, calendar=label) == "invalid_record"
    broken = good_record()
    broken["series"]["4h"]["1y"]["closed"]["stayed68"] = 8  # stayed inside more often than closed inside
    broken["series"]["4h"]["1y"]["closed"]["stayed95"] = 9
    broken["series"]["4h"]["1y"]["closed"]["inside68"] = 7
    assert vc.check_record(broken, feed=feed, calendar=label) == "invalid_record"
    broken = good_record()
    broken["series"]["24h"]["long"]["open"]["interval68"] = [0.9, 0.5]
    assert vc.check_record(broken, feed=feed, calendar=label) == "invalid_record"
    broken = good_record()
    del broken["series"]["7d"]["long"]
    assert vc.check_record(broken, feed=feed, calendar=label) == "invalid_record"
    broken = good_record()
    broken["series"]["4h"]["3m"]["open"]["n"] = True  # a boolean is not a count
    assert vc.check_record(broken, feed=feed, calendar=label) == "invalid_record"
