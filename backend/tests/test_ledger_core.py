"""core/ledger.py: eligibility, the climatology baseline, the ridge mapping, scores and the reading rule."""

from __future__ import annotations

import ast
import datetime as dt
import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from backend.app.core import forecast as fc
from backend.app.core import ledger as lg
from backend.app.core import sessions
from backend.tests.test_guards import core_violations

BACKEND_DIR = Path(__file__).resolve().parents[1]
HISTORY_CSV = BACKEND_DIR.parent / "data" / "binance_XAUUSDT_M15_history.csv"
DAY = 86_400


def utc(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> int:
    return int(dt.datetime(year, month, day, hour, minute, tzinfo=dt.timezone.utc).timestamp())


T = utc(2026, 3, 18, 14)  # a Wednesday, 10:00 New York: every horizon is eligible
FRIDAY = utc(2026, 3, 20, 14)


def walk(first_open: int, count: int, seed: int = 1, price: float = 3000.0, vol: float = 0.0012) -> pd.DataFrame:
    """A 24/7 M15 random walk (every quarter hour, as Binance lists it), all candles closed."""
    rng = np.random.default_rng(seed)
    closes = price * np.exp(np.cumsum(rng.normal(0.0, vol, count)))
    opens = np.concatenate([[price], closes[:-1]])
    return pd.DataFrame({
        "time": first_open + 900 * np.arange(count, dtype=np.int64),
        "open": opens,
        "high": np.maximum(opens, closes) * 1.0005,
        "low": np.minimum(opens, closes) * 0.9995,
        "close": closes,
        "volume": np.ones(count),
        "closed": np.ones(count, dtype=bool),
    })  # fmt: skip


def history_until(origin: int, days: int = 92, seed: int = 1) -> pd.DataFrame:
    """Closed candles from ``days`` days before ``origin`` up to the one closing at ``origin``."""
    count = days * 96
    return walk(origin - count * 900, count, seed)


def stored_baseline(origin: int = T, seed: int = 1) -> dict[str, Any]:
    return lg.baseline_rows(history_until(origin, seed=seed), origin)


def block(origin: int, base: float, u: float = 0.55, trained_at: int = 1_795_369_609, **extra: Any) -> dict[str, Any]:
    """A forecast block as /api/state "prediction" serves it."""
    points = []
    for k in range(4):
        close = base + 0.5 * (k + 1)
        points.append({"time": origin + k * 900, "close": close, "low": close - 3.0 - k, "high": close + 3.0 + k})
    out = {"available": True, "reason": None, "timeframe": "M15", "horizon_candles": 4, "made_at": origin,
           "base_price": base, "points": points, "up_probability": u, "direction": "flat", "skill": None,
           "trained_at": trained_at}  # fmt: skip
    out.update(extra)
    return out


def joined_frame(n_weeks: int, per_week: int, p: Any, outcomes: Any, *, b: Any = None, horizon: int = 3600,
                 start: int = utc(2026, 1, 5, 1), q50: Any = None, ref: float = 100.0,
                 prices: Any = None) -> pd.DataFrame:  # fmt: skip
    """A joined frame (backend/app/ledger.py JOINED_COLUMNS) built by hand: ``per_week`` rows in each of
    ``n_weeks`` Monday weeks, 15 minutes apart."""
    origins = np.concatenate([start + w * lg.WEEK + 900 * np.arange(per_week) for w in range(n_weeks)])
    n = origins.size
    p = np.broadcast_to(np.asarray(p, dtype=float), (n, 3))
    b = p if b is None else np.broadcast_to(np.asarray(b, dtype=float), (n, 3))
    cls = np.asarray(outcomes, dtype=object)
    cls = np.broadcast_to(cls, (n,)) if cls.ndim == 0 else cls
    y = np.full(n, ref) if prices is None else np.asarray(prices, dtype=float)
    frame = pd.DataFrame({
        "origin_time": origins.astype(np.int64), "horizon_s": np.full(n, horizon, dtype=np.int64),
        "ref_price": np.full(n, ref), "dead_zone": np.full(n, 0.001),
        "p_up": p[:, 0], "p_neutral": p[:, 1], "p_down": p[:, 2],
        "q025": np.nan, "q16": np.nan, "q50": np.nan if q50 is None else q50, "q84": np.nan, "q975": np.nan,
        "band_low": np.nan, "band_high": np.nan, "band_level": np.nan,
        "outcome_price": y, "realized_return": np.log(y / ref), "realized_class": list(cls),
        "settled_at": origins.astype(float) + horizon + 60,
        "b_up": b[:, 0], "b_neutral": b[:, 1], "b_down": b[:, 2],
    })  # fmt: skip
    return frame


# --- eligibility --------------------------------------------------------------------------------------


def test_eligibility_follows_the_market_calendar():
    names = list(lg.HORIZONS)

    def at(origin: int) -> dict[str, str | None]:
        return {name: lg.eligible(origin, h) for name, h in zip(names, lg.HORIZONS.values())}

    assert at(T) == dict.fromkeys(names)
    # A Friday afternoon (US summer time: the week closes at 21:00 UTC): only 15 min fits before the close.
    assert at(utc(2026, 3, 20, 20, 30)) == {"15m": None, "1h": "end_closed", "4h": "end_closed", "24h": "end_closed"}
    # The closing instant: the candle after the origin is closed, so nobody could act on it.
    assert set(at(utc(2026, 3, 20, 21)).values()) == {"origin_closed"}
    assert set(at(utc(2026, 3, 21, 12)).values()) == {"origin_closed"}  # Saturday
    # The daily break (21:00-22:00 UTC in summer): a horizon may span it when both ends are open.
    assert at(utc(2026, 3, 18, 20, 45)) == {"15m": None, "1h": "end_closed", "4h": None, "24h": None}
    assert set(at(utc(2026, 3, 18, 21)).values()) == {"origin_closed"}
    # Christmas 2026: early close on Christmas Eve at 13:45 New York (18:45 UTC), closed on the 25th.
    assert at(utc(2026, 12, 24, 18, 30)) == {"15m": None, "1h": "end_closed", "4h": "end_closed", "24h": "end_closed"}
    assert set(at(utc(2026, 12, 24, 18, 45)).values()) == {"origin_closed"}
    assert set(at(utc(2026, 12, 25, 15)).values()) == {"origin_closed"}
    # US summer time moves the break by an hour: 21:30 UTC is closed in July, open in January.
    assert set(at(utc(2026, 7, 15, 21, 30)).values()) == {"origin_closed"}
    assert at(utc(2026, 1, 14, 21, 30)) == {"15m": None, "1h": "end_closed", "4h": None, "24h": None}
    assert set(at(utc(2026, 1, 14, 22, 15)).values()) == {"origin_closed"}
    # The open instant decides a candle: every calendar change is on a quarter hour.
    for a in range(utc(2026, 3, 16), utc(2026, 3, 23), 900):
        assert lg.market_candle(a) == sessions.calendar_open(a) == sessions.calendar_open(a + 899)


def test_friday_origins_have_no_24h_case_and_holiday_gaps_do_not_refuse_the_history():
    for friday in (utc(2026, 3, 20), utc(2026, 6, 5), utc(2026, 11, 13)):
        for origin in range(friday, friday + DAY, 900):
            assert lg.eligible(origin, 86_400) is not None
    # The 24 h origins around Christmas 2025 are more than 4 days apart; 90 days later the window starts
    # inside that gap. The history has no hole, so the row exists.
    origin = utc(2026, 3, 23, 19)
    assert lg.eligible(origin, 86_400) is None
    rows = lg.baseline_rows(history_until(origin), origin)
    day = rows["24h"]
    assert isinstance(day, lg.Row)
    assert day.sample_from > origin - lg.LOOKBACK_S + lg.SPAN_SLACK_S  # the first draft's test would refuse it
    assert day.n_samples >= lg.MIN_SAMPLES


# --- the baseline -------------------------------------------------------------------------------------


def test_the_baseline_row_is_the_empirical_distribution():
    candles = history_until(T)
    rows = lg.baseline_rows(candles, T)
    closes = dict(zip((candles["time"] + 900).tolist(), candles["close"].tolist()))
    ref = closes[T]
    for name, h in lg.HORIZONS.items():
        row = rows[name]
        assert isinstance(row, lg.Row)
        starts, returns = [], []
        for s in sorted(closes):
            if T - lg.LOOKBACK_S <= s <= T - h and s + h in closes and lg.eligible(s, h) is None:
                starts.append(s)
                returns.append(math.log(closes[s + h] / closes[s]))
        r = np.array(returns)
        zone = float(np.quantile(np.abs(r), 1 / 3))
        assert row.model == "climatology" and row.model_version == "1" and row.horizon_s == h
        assert row.origin_time == T and row.target_time == T + h and row.ref_price == ref
        assert row.n_samples == len(r) and row.sample_from == starts[0]
        assert row.sample_slots == len({s // h for s in starts})
        assert row.dead_zone == pytest.approx(zone, rel=1e-12)
        assert row.p_up == pytest.approx(np.mean(r > zone)) and row.p_down == pytest.approx(np.mean(r < -zone))
        assert row.p_up + row.p_neutral + row.p_down == pytest.approx(1.0, abs=1e-12)
        expected = [ref * math.exp(q) for q in np.quantile(r, lg.QUANTILES)]
        assert [row.q025, row.q16, row.q50, row.q84, row.q975] == pytest.approx(expected, rel=1e-12)
        assert row.q025 < row.q16 < row.q50 < row.q84 < row.q975
        assert row.band_low is row.band_high is row.band_level is None
        assert row.detail == {"lookback_s": 7_776_000, "neutral_share": "1/3"}
    assert rows["15m"].sample_slots == rows["15m"].n_samples  # 15-minute returns never overlap
    assert lg.thin_tail(rows["24h"].sample_slots) is True and lg.thin_tail(rows["15m"].sample_slots) is False


def test_a_feed_without_closed_hour_candles_gives_the_same_baseline_row():
    candles = history_until(T)
    market = np.array([lg.market_candle(int(a)) for a in candles["time"]])
    assert 0 < market.sum() < len(market)
    assert lg.baseline_rows(candles[market].reset_index(drop=True), T) == lg.baseline_rows(candles, T)


def test_too_little_history_gives_no_row_and_says_why():
    full = history_until(T)
    assert all(isinstance(row, lg.Row) for row in lg.baseline_rows(full, T).values())
    closes = full["time"] + 900

    def reasons(frame: pd.DataFrame) -> set[Any]:
        return set(lg.baseline_rows(frame.reset_index(drop=True), T).values())

    # 30 days of candles: the window is not covered from its start
    assert reasons(full[closes > T - 30 * DAY]) == {"insufficient_history"}
    # a late start: the first candle 5 days after the window's start
    assert reasons(full[closes >= T - lg.LOOKBACK_S + 5 * DAY]) == {"insufficient_history"}
    # just inside the slack: rows
    inside = lg.baseline_rows(full[closes >= T - lg.LOOKBACK_S + 3 * DAY].reset_index(drop=True), T)
    assert all(isinstance(row, lg.Row) for row in inside.values())
    # a hole longer than 4 days inside the window
    hole = (closes > T - 40 * DAY) & (closes <= T - 35 * DAY + 3600)
    assert reasons(full[~hole]) == {"insufficient_history"}
    # holes of 3 days (covered) that leave too few samples
    day_index = ((T - closes) // DAY).astype(int)
    sparse = full[(day_index % 4 == 0) | (closes == T)]
    assert reasons(sparse) == {"insufficient_history"}
    # no origin candle
    assert reasons(full[closes < T]) == {"no_origin_candle"}
    # a forming candle at the origin is not read; a later candle is not read either
    later = pd.concat([full, walk(T, 3, seed=9).assign(closed=[True, True, False])], ignore_index=True)
    assert lg.baseline_rows(later, T) == lg.baseline_rows(full, T)


def test_a_degenerate_sample_gives_no_row():
    flat = history_until(T).assign(close=3000.0)
    assert set(lg.baseline_rows(flat, T).values()) == {"degenerate_sample"}


def test_rows_cut_at_the_origin_equal_rows_from_the_full_history():
    if not HISTORY_CSV.exists():
        pytest.skip("data/binance_XAUUSDT_M15_history.csv is not present")
    candles = pd.read_csv(HISTORY_CSV)  # read only
    closes = candles["time"].to_numpy(dtype=np.int64) + 900
    open_origins = [int(t) for t in closes[12_000:33_000:37] if lg.eligible(int(t), 900) is None]
    origins = open_origins[:: max(1, len(open_origins) // 12)][:12]
    assert len(origins) == 12
    made = 0
    for origin in origins:
        full = lg.baseline_rows(candles, origin)
        cut = lg.baseline_rows(candles[closes <= origin].reset_index(drop=True), origin)
        scrambled = candles.copy()
        later = closes > origin
        scrambled.loc[later, "close"] = scrambled.loc[later, "close"].to_numpy()[::-1] * 1.3
        assert full == cut == lg.baseline_rows(scrambled, origin)
        made += sum(isinstance(row, lg.Row) for row in full.values())
    assert made >= 20


# --- the ridge forecast -------------------------------------------------------------------------------


def test_the_ridge_forecast_maps_without_inventing():
    base = stored_baseline()
    ref = base["1h"].ref_price
    rows = lg.ridge_rows(block(T, ref, u=0.62), base)
    assert [(r.model, r.horizon) for r in rows] == [("ridge_m15", "15m"), ("ridge_m15", "1h")]
    quarter, hour = rows
    assert quarter.p_up is quarter.p_neutral is quarter.p_down is None
    assert quarter.q50 == ref + 0.5 and (quarter.band_low, quarter.band_high) == (ref + 0.5 - 3.0, ref + 0.5 + 3.0)
    assert hour.q50 == ref + 2.0 and (hour.band_low, hour.band_high) == (ref + 2.0 - 6.0, ref + 2.0 + 6.0)
    for row in rows:
        assert row.model_version == "1.1795369609" and row.band_level == 0.8
        assert row.q025 is row.q16 is row.q84 is row.q975 is None
        assert row.n_samples is row.sample_from is row.sample_slots is None
        assert row.ref_price == ref and row.dead_zone == base[row.horizon].dead_zone
        assert row.detail == {"up_probability": 0.62, "direction": "flat", "trained_at": 1_795_369_609,
                              "mapping": "binary_up_with_baseline_neutral"}  # fmt: skip
    neutral = base["1h"].p_neutral
    assert hour.p_neutral == neutral
    assert hour.p_up == pytest.approx((1 - neutral) * 0.62) and hour.p_down == pytest.approx((1 - neutral) * 0.38)
    assert hour.p_up + hour.p_neutral + hour.p_down == pytest.approx(1.0, abs=1e-12)
    # no baseline row at a horizon: no ridge row there either
    only_quarter = {**base, "1h": "end_closed"}
    assert [r.horizon for r in lg.ridge_rows(block(T, ref), only_quarter)] == ["15m"]


def test_the_hybrid_vector_equals_the_baseline_when_the_model_says_the_baseline():
    base = stored_baseline()
    b = base["1h"]
    u = b.p_up / (b.p_up + b.p_down)
    hour = lg.ridge_rows(block(T, b.ref_price, u=u), base)[1]
    assert (hour.p_up, hour.p_neutral, hour.p_down) == pytest.approx((b.p_up, b.p_neutral, b.p_down), abs=1e-12)


def test_a_forecast_of_another_candle_or_price_gives_no_row():
    base = stored_baseline()
    ref = base["1h"].ref_price
    assert lg.ridge_rows(block(T, ref), base)
    shifted = block(T, ref)
    shifted["points"] = [dict(p, time=p["time"] + 900) for p in shifted["points"]]
    wrong = [
        block(T - 900, ref),
        block(T + 900, ref),
        block(T, ref * 1.0001),
        block(T, ref, available=False),
        block(T, ref, u=1.2),
        block(T, ref, u=float("nan")),
        block(T, ref, trained_at=None),
        dict(block(T, ref), points=block(T, ref)["points"][:3]),
        shifted,
        {},
    ]
    for item in wrong:
        assert lg.ridge_rows(item, base) == []
    assert lg.ridge_rows(block(T, ref), {name: "insufficient_history" for name in lg.HORIZONS}) == []
    outside = block(T, ref)
    outside["points"][3] = dict(outside["points"][3], low=outside["points"][3]["close"] + 1)
    assert [r.horizon for r in lg.ridge_rows(outside, base)] == ["15m"]  # a point outside its own band


def test_the_ridge_constants_match_core_forecast():
    assert lg.RIDGE_BAND_LEVEL == pytest.approx(fc.BAND[1] - fc.BAND[0])
    assert fc.HORIZON == 4 and fc.STEP == 900 == lg.STEP
    assert fc.TIMEFRAME == lg.TIMEFRAME
    assert lg.RIDGE_VERSION_PREFIX == str(fc.MODEL_VERSION)
    assert lg.RIDGE_POINT == {"15m": 0, "1h": fc.HORIZON - 1}


# --- one case -----------------------------------------------------------------------------------------


def test_the_class_uses_the_cases_dead_zone():
    zone = 0.001
    assert lg.classify(100.0, zone, 100.0 * math.exp(0.0011))[1] == "up"
    assert lg.classify(100.0, zone, 100.0 * math.exp(-0.0011))[1] == "down"
    assert lg.classify(100.0, zone, 100.05)[1] == "neutral"
    assert lg.classify(100.0, 0.0004, 100.05)[1] == "up"  # the same price, another case's zone
    r, cls = lg.classify(100.0, zone, 101.0)
    assert r == pytest.approx(math.log(1.01)) and cls == "up"
    for bad in ((0.0, zone, 100.0), (100.0, 0.0, 100.0), (100.0, zone, -1.0), (100.0, float("nan"), 100.0)):
        with pytest.raises(ValueError):
            lg.classify(*bad)


def test_the_largest_class_is_strict():
    assert lg.largest_class(0.4, 0.3, 0.3) == "up"
    assert lg.largest_class(0.3, 0.3, 0.4) == "down"
    assert lg.largest_class(0.2, 0.6, 0.2) == "neutral"
    assert lg.largest_class(0.4, 0.2, 0.4) is None
    assert lg.largest_class(1 / 3, 1 / 3, 1 / 3) is None
    assert lg.largest_class(None, None, None) is None


# --- scores ---------------------------------------------------------------------------------------------


def test_brier_is_the_three_class_sum_and_thirds_scores_two_thirds():
    p = [0.5, 0.3, 0.2]
    frame = joined_frame(1, 4, p, ["up", "neutral", "down", "up"], b=[1 / 3, 1 / 3, 1 / 3])
    out = lg.score(frame, baseline=False)["probability"]
    expected = np.mean([(0.5 - 1) ** 2 + 0.09 + 0.04, 0.25 + 0.49 + 0.04, 0.25 + 0.09 + 0.64, 0.25 + 0.09 + 0.04])
    assert out["brier"] == pytest.approx(expected, abs=1e-6)
    assert out["brier_thirds"] == pytest.approx(2 / 3, abs=1e-6) and out["brier_baseline"] == pytest.approx(2 / 3, abs=1e-6)
    assert out["skill"] == pytest.approx(1 - expected / (2 / 3), abs=1e-6) == out["skill_thirds"]
    thirds = lg.score(joined_frame(1, 3, [1 / 3] * 3, ["up", "neutral", "down"]), baseline=True)["probability"]
    assert thirds["brier"] == pytest.approx(2 / 3, abs=1e-6) and thirds["skill_thirds"] == 0.0
    assert thirds["brier_baseline"] is None and thirds["skill"] is None  # the baseline against itself: nothing


def test_the_interval_resamples_whole_weeks_with_the_frozen_seed_and_is_absent_before_eight_weeks():
    rng = np.random.default_rng(5)
    for weeks in (7, 8, 11):
        per_week = 30
        n = weeks * per_week
        p = rng.dirichlet([4, 4, 4], n)
        cls = np.array(lg.CLASSES)[rng.integers(0, 3, n)]
        frame = joined_frame(weeks, per_week, p, cls, b=[0.3, 0.35, 0.35])
        out = lg.score(frame, baseline=False)
        prob = out["probability"]
        assert out["weeks"] == weeks
        if weeks < lg.MIN_WEEKS:
            assert prob["skill_lo"] is prob["skill_hi"] is prob["skill_thirds_lo"] is None
            continue
        o = np.zeros((n, 3))
        o[np.arange(n), [lg.CLASSES.index(c) for c in cls]] = 1
        model = ((p - o) ** 2).sum(1).reshape(weeks, per_week).sum(1)
        base = ((np.array([0.3, 0.35, 0.35]) - o) ** 2).sum(1).reshape(weeks, per_week).sum(1)
        picks = np.random.default_rng(20261220).integers(0, weeks, size=(10_000, weeks))
        draws = 1 - model[picks].sum(1) / base[picks].sum(1)
        lo, hi = np.percentile(draws, [2.5, 97.5])
        assert (prob["skill_lo"], prob["skill_hi"]) == (round(lo, 6), round(hi, 6))
        assert prob["skill_lo"] <= prob["skill"] <= prob["skill_hi"]


def test_hit_rates_split_by_largest_class_beside_the_constant_call():
    p = [[0.5, 0.3, 0.2]] * 4 + [[0.2, 0.3, 0.5]] * 3 + [[0.4, 0.2, 0.4]]
    cls = ["up", "up", "down", "neutral", "down", "down", "up", "up"]
    prob = lg.score(joined_frame(1, 8, p, cls), baseline=True)["probability"]
    assert prob["calls"] == {"up": {"n": 4, "hits": 2}, "neutral": {"n": 0, "hits": 0},
                             "down": {"n": 3, "hits": 2}, "none": 1}  # fmt: skip
    assert prob["hit_rate"] == pytest.approx(4 / 7, abs=1e-6)
    assert prob["base_rates"] == {"up": 0.5, "neutral": 0.125, "down": 0.375}


def test_coverage_counts_closes_inside_each_band():
    prices = [100.0, 101.0, 103.0, 99.5, 95.0]
    frame = joined_frame(1, 5, [0.3, 0.4, 0.3], ["neutral"] * 5, q50=100.0, prices=prices)
    frame["q16"], frame["q84"] = 99.0, 101.0  # 100, 101 (edge), 99.5 inside
    frame["q025"], frame["q975"] = 96.0, 103.0  # all but 95 (103 on the edge)
    frame["band_low"], frame["band_high"], frame["band_level"] = 99.6, 102.0, 0.8  # 100, 101
    coverage = lg.score(frame, baseline=True)["range"]["coverage"]
    assert [(c["level"], c["n"], c["inside"], c["share"]) for c in coverage] == [
        (0.68, 5, 3, 0.6), (0.95, 5, 4, 0.8), (0.8, 5, 2, 0.4)]
    assert all(c["lo"] is None and c["hi"] is None for c in coverage)  # one week: no interval


def test_reliability_bins_are_twentieths_per_class():
    p = [[0.0, 0.05, 0.95], [0.05, 0.0, 0.95], [1.0, 0.0, 0.0], [0.049, 0.951, 0.0]]
    cls = ["down", "down", "up", "neutral"]
    rel = lg.score(joined_frame(1, 4, p, cls), baseline=True)["probability"]["reliability"]
    assert rel["up"] == [
        {"lo": 0.0, "hi": 0.05, "mean_predicted": 0.0245, "observed": 0.0, "count": 2},
        {"lo": 0.05, "hi": 0.1, "mean_predicted": 0.05, "observed": 0.0, "count": 1},
        {"lo": 0.95, "hi": 1.0, "mean_predicted": 1.0, "observed": 1.0, "count": 1},  # p = 1 is in the last bin
    ]
    assert [e["count"] for e in rel["neutral"]] == [2, 1, 1]
    assert [(e["lo"], e["count"], e["observed"]) for e in rel["down"]] == [(0.0, 2, 0.0), (0.95, 2, 1.0)]
    assert lg.probability_bin(0.05) == 1 and lg.probability_bin(0.0) == 0 and lg.probability_bin(1.0) == 19
    measured = lg.measured(rel, (0.02, 0.03, 0.95))
    assert measured == {"class": "down", "lo": 0.95, "hi": 1.0, "observed": None, "count": 2, "enough": False}
    big = {"down": [{"lo": 0.35, "hi": 0.4, "mean_predicted": 0.37, "observed": 0.341, "count": 812}]}
    assert lg.measured(big, (0.3, 0.33, 0.37)) == {"class": "down", "lo": 0.35, "hi": 0.4, "observed": 0.341,
                                                   "count": 812, "enough": True}  # fmt: skip
    assert lg.measured(big, (0.4, 0.2, 0.4)) is None and lg.measured(big, None) is None


def test_the_central_error_is_paired_with_price_stays():
    prices = [101.0, 99.0, 104.0, 100.0]
    frame = joined_frame(1, 4, [0.3, 0.4, 0.3], ["up", "down", "up", "neutral"], q50=[100.5, 100.5, 102.0, 100.0],
                         prices=prices)  # fmt: skip
    central = lg.score(frame, baseline=True)["range"]
    mae = np.mean([0.5, 1.5, 2.0, 0.0])
    stay = np.mean([1.0, 1.0, 4.0, 0.0])
    assert (central["n"], central["mae"], central["mae_stay"]) == (4, mae, stay)
    assert central["mae_gain"] == pytest.approx(stay - mae)
    assert central["mae_gain_lo"] is None
    assert lg.score(joined_frame(1, 2, [0.3, 0.4, 0.3], ["up", "up"]), baseline=True)["range"] is None


def test_disagreement_is_total_variation_and_needs_two_models():
    assert lg.tv_distance((1, 0, 0), (0, 0, 1)) == 1.0
    assert lg.tv_distance((0.3, 0.4, 0.3), (0.3, 0.4, 0.3)) == 0.0
    assert lg.tv_distance((0.5, 0.3, 0.2), (0.3, 0.3, 0.4)) == pytest.approx(0.2)
    assert lg.disagreement([(0.5, 0.3, 0.2)]) is None and lg.disagreement([]) is None
    assert lg.disagreement([(0.5, 0.3, 0.2), (0.3, 0.3, 0.4), (0.4, 0.3, 0.3)]) == pytest.approx(0.2)
    frame = joined_frame(1, 2, [[0.5, 0.3, 0.2], [0.3, 0.4, 0.3]], ["up", "up"], b=[0.3, 0.4, 0.3])
    assert lg.score(frame, baseline=False)["disagreement"] == {"n": 2, "mean": 0.1, "max": 0.2, "against": "climatology"}
    assert lg.score(frame, baseline=True)["disagreement"] is None


def test_the_gate_needs_weeks_rows_and_slots():
    assert lg.gate_met(2000, 8, 100)
    assert not lg.gate_met(1999, 8, 100) and not lg.gate_met(2000, 7, 100) and not lg.gate_met(2000, 8, 99)
    # 24 h rows 15 minutes apart: thousands of rows over 8 weeks, but too few non-overlapping days
    frame = joined_frame(8, 260, [0.3, 0.4, 0.3], "up", horizon=86_400)
    out = lg.score(frame, baseline=False)
    assert out["n"] == 2080 and out["weeks"] == 8 and out["slots"] < 100
    assert lg.evaluate(frame, computed_at=2e9, prereg_sha256=None) is None
    assert lg.week_of(utc(2026, 1, 5)) == lg.week_of(utc(2026, 1, 11, 23, 45)) == lg.week_of(utc(2026, 1, 12)) - 1
    assert lg.slot_of(utc(2026, 1, 5, 1), 3600) == utc(2026, 1, 5, 1) // 3600


def _simulated(seed: int, edge: bool, weeks: int = 9, per_week: int = 250) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    n = weeks * per_week
    if edge:
        p = rng.dirichlet([2, 2, 2], n)  # informative and honest: the outcome is drawn from the model's vector
        cls = np.array([rng.choice(3, p=row) for row in p])
    else:
        p = np.clip(1 / 3 + rng.normal(0, 0.03, (n, 3)), 0.01, None)
        p /= p.sum(axis=1, keepdims=True)
        cls = rng.integers(0, 3, n)  # a random walk: the outcome ignores the model
    return joined_frame(weeks, per_week, p, np.array(lg.CLASSES)[cls], b=[1 / 3, 1 / 3, 1 / 3])


def test_a_planted_edge_passes_and_a_random_walk_does_not():
    for seed in range(5):
        body = lg.evaluate(_simulated(seed, edge=True), computed_at=2e9, prereg_sha256="ab" * 32)
        assert body is not None and body["verdict"] == "passed" and body["test"] == "brier_skill"
        assert body["skill_lo"] > 0 and body["skill_thirds_lo"] > 0 and body["numpy"] == np.__version__
    passes = sum(
        lg.evaluate(_simulated(100 + seed, edge=False), computed_at=2e9, prereg_sha256=None)["verdict"] == "passed"
        for seed in range(20)
    )
    assert passes <= 2  # a no-skill model passes rarely: here at most 2 of 20 seeds (simulations: 3 to 6%)


def test_a_constant_thirds_model_never_passes_against_a_drifting_baseline():
    rng = np.random.default_rng(11)
    weeks, per_week = 9, 250
    cls = np.array(lg.CLASSES)[rng.integers(0, 3, weeks * per_week)]
    frame = joined_frame(weeks, per_week, [1 / 3, 1 / 3, 1 / 3], cls, b=[0.25, 0.333, 0.417])
    body = lg.evaluate(frame, computed_at=2e9, prereg_sha256=None)
    assert body["skill_lo"] > 0  # it beats the drifting climatology...
    assert body["skill_thirds"] == body["skill_thirds_lo"] == 0.0  # ...but not thirds, so it never passes
    assert body["verdict"] == "not_passed"


def test_the_evaluation_reads_only_rows_settled_by_its_time_and_a_central_value_model_uses_mae_gain():
    rng = np.random.default_rng(2)
    weeks, per_week = 9, 250
    n = weeks * per_week
    prices = 100 + rng.normal(0, 1, n)
    frame = joined_frame(weeks, per_week, [np.nan] * 3, "up", q50=prices + rng.normal(0, 0.2, n), prices=prices)
    body = lg.evaluate(frame, computed_at=2e9, prereg_sha256=None)
    assert body["test"] == "mae_gain" and body["mae_gain_lo"] > 0 and body["verdict"] == "passed"
    assert body["skill"] is None and body["n"] == n and body["weeks"] == weeks
    cut = float(frame["settled_at"].iloc[n // 2])
    assert lg.evaluate(frame, computed_at=cut, prereg_sha256=None) is None  # fewer rows settled: before the gate


# --- the frozen rule and the guards ---------------------------------------------------------------------

SPEC_CONSTANTS = {
    "RULE", "TIMEFRAME", "STEP", "HORIZONS", "LOOKBACK_S", "MIN_SAMPLES", "SPAN_SLACK_S", "NEUTRAL_SHARE", "QUANTILES",
    "THIN_TAIL_SLOTS", "MAX_WRITE_DELAY_S", "BASELINE", "BASELINE_VERSION", "RIDGE", "RIDGE_VERSION_PREFIX",
    "RIDGE_POINT", "RIDGE_PROB_HORIZON", "RIDGE_BAND_LEVEL", "RIDGE_MAPPING", "MIN_WEEKS", "MIN_SCORED", "MIN_SLOTS",
    "DRAWS", "SEED", "RELIABILITY_BINS", "MIN_BIN_N", "WEEK", "MONDAY", "VERDICT_PASSED", "VERDICT_NOT_PASSED",
    "CALENDAR_LABEL", "CALENDAR_SPAN",
}  # fmt: skip


def _plain(value: Any) -> Any:
    if isinstance(value, tuple):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    return value


def test_frozen_holds_every_constant():
    assert set(lg.FROZEN) == SPEC_CONSTANTS
    for name, value in lg.FROZEN.items():
        assert value == _plain(getattr(lg, name)), name
    assert lg.FROZEN["HORIZONS"] == {"15m": 900, "1h": 3600, "4h": 14400, "24h": 86400}
    assert lg.FROZEN["SEED"] == 20261220 and lg.FROZEN["DRAWS"] == 10_000
    assert lg.FROZEN["CALENDAR_LABEL"] == sessions.CALENDAR_LABEL
    assert lg.FROZEN["CALENDAR_SPAN"] == [utc(2026, 1, 1), utc(2029, 1, 1)]
    mask = lg.calendar_mask()
    assert mask.size == 105_216 and int(mask.sum()) == 70_940


def test_the_core_modules_import_only_what_core_may():
    for name in ("retdist.py", "ledger.py"):
        assert core_violations((BACKEND_DIR / "app" / "core" / name).read_text(encoding="utf-8")) == [], name
    tree = ast.parse((BACKEND_DIR / "app" / "core" / "ledger.py").read_text(encoding="utf-8"))
    modules = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert "backend.app.core.forecast" not in modules and "backend.app.core" in modules


def test_nothing_in_the_signal_path_imports_the_ledger():
    files = ["core/signal.py", "core/filters.py", "core/simulate.py", "core/quality.py", "core/shadow.py",
             "live.py", "journal.py", "notify.py"]  # fmt: skip
    for name in files:
        text = (BACKEND_DIR / "app" / name).read_text(encoding="utf-8")
        assert "ledger" not in text and "retdist" not in text, name
