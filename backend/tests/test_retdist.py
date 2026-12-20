"""core/retdist.py: returns over an exact horizon from closed candles, and their plain statistics."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from backend.app.core import retdist as rd

HISTORY_CSV = Path(__file__).resolve().parents[2] / "data" / "binance_XAUUSDT_M15_history.csv"


def test_returns_are_log_returns_between_exact_closes():
    times = [900, 1800, 2700, 3600]
    closes = [100.0, 110.0, 121.0, 100.0]
    sample = rd.horizon_returns(times, closes, 900, as_of=3600)
    assert sample.origins.tolist() == [900, 1800, 2700]
    assert sample.ends.tolist() == [1800, 2700, 3600]
    assert sample.returns == pytest.approx([math.log(1.1), math.log(1.1), math.log(100 / 121)])
    two = rd.horizon_returns(times, closes, 1800, as_of=3600)
    assert two.origins.tolist() == [900, 1800] and two.ends.tolist() == [2700, 3600]
    assert two.returns == pytest.approx([math.log(1.21), math.log(100 / 110)])
    assert len(two) == 2 and two.origins.dtype == np.int64


def test_nothing_closed_after_as_of_is_read():
    times = np.arange(1, 41) * 900
    closes = 100 + np.cumsum(np.random.default_rng(3).normal(0, 0.5, 40))
    as_of = int(times[29])
    base = rd.horizon_returns(times, closes, 1800, as_of=as_of)
    cut = rd.horizon_returns(times[:30], closes[:30], 1800, as_of=as_of)
    scrambled = closes.copy()
    scrambled[30:] = scrambled[30:][::-1] * 1.37
    later = rd.horizon_returns(times, scrambled, 1800, as_of=as_of)
    for other in (cut, later):
        assert np.array_equal(base.origins, other.origins)
        assert np.array_equal(base.returns, other.returns)
    assert base.ends.max() == as_of
    # as_of between two closes: the candle that closes after it is not read
    between = rd.horizon_returns(times, scrambled, 1800, as_of=as_of + 899)
    assert np.array_equal(between.returns, base.returns)


def test_the_lookback_is_inclusive_and_the_end_must_be_known_by_as_of():
    times = np.arange(1, 21) * 900
    closes = np.linspace(100, 120, 20)
    as_of = 18000  # the 20th close
    sample = rd.horizon_returns(times, closes, 900, as_of=as_of, lookback_s=4500)
    # origins from as_of - 4500 (inclusive) to as_of - 900 (inclusive)
    assert sample.origins.tolist() == [13500, 14400, 15300, 16200, 17100]
    one_less = rd.horizon_returns(times, closes, 900, as_of=as_of, lookback_s=4499)
    assert one_less.origins.tolist() == [14400, 15300, 16200, 17100]
    hour = rd.horizon_returns(times, closes, 3600, as_of=as_of, lookback_s=4500)
    assert hour.origins.tolist() == [13500, 14400] and hour.ends.tolist() == [17100, 18000]
    assert rd.horizon_returns(times, closes, 900, as_of=as_of, lookback_s=0).origins.size == 0
    none = rd.horizon_returns(times, closes, 900, as_of=as_of)
    assert none.origins[0] == 900 and none.origins[-1] == 17100


def test_a_missing_end_candle_drops_the_sample_and_nothing_is_carried():
    times = [900, 1800, 3600, 4500]  # the candle closing at 2700 is missing
    closes = [100.0, 101.0, 103.0, 104.0]
    sample = rd.horizon_returns(times, closes, 900, as_of=4500)
    assert sample.origins.tolist() == [900, 3600]  # 1800 -> 2700 has no end: dropped, not carried to 1800's close
    assert sample.ends.tolist() == [1800, 4500]
    two = rd.horizon_returns(times, closes, 1800, as_of=4500)
    assert two.origins.tolist() == [1800] and two.ends.tolist() == [3600]


def test_origin_and_end_masks_filter_the_sample():
    times = np.arange(1, 7) * 900
    closes = np.array([100.0, 101, 102, 103, 104, 105])
    origin_ok = np.array([True, False, True, True, True, True])
    end_ok = np.array([True, True, True, False, True, True])
    sample = rd.horizon_returns(times, closes, 900, as_of=5400, origin_ok=origin_ok, end_ok=end_ok)
    # origins 900..4500; 1800 is refused as an origin, 2700's end (3600) is refused as an end
    assert sample.origins.tolist() == [900, 3600, 4500]
    assert sample.ends.tolist() == [1800, 4500, 5400]


def test_quantiles_dead_zone_and_class_shares_by_hand():
    returns = np.array([-0.3, -0.2, -0.1, 0.0, 0.1, 0.2, 0.3])
    assert rd.dead_zone(returns, 1 / 3) == pytest.approx(0.1)  # sorted |r| 0 .1 .1 .2 .2 .3 .3, position 2
    up, neutral, down = rd.class_shares(returns, 0.1)
    assert (up, down) == (pytest.approx(2 / 7), pytest.approx(2 / 7))
    assert neutral == pytest.approx(3 / 7)  # the boundary +-0.1 is neutral
    assert up + neutral + down == pytest.approx(1.0)
    assert rd.quantiles([1.0, 2.0, 3.0, 4.0], [0.0, 0.5, 1.0]).tolist() == [1.0, 2.5, 4.0]
    assert rd.quantiles([1.0, 2.0, 3.0, 4.0], 0.25) == pytest.approx(1.75)  # linear interpolation
    assert rd.class_shares([0.5, 0.5], 0.0) == (1.0, 0.0, 0.0)


def test_bad_inputs_are_refused():
    t, c = [900, 1800, 2700], [1.0, 2.0, 3.0]
    bad_calls = [
        lambda: rd.horizon_returns([900, 900, 1800], c, 900, as_of=2700),  # not strictly increasing
        lambda: rd.horizon_returns([1800, 900, 2700], c, 900, as_of=2700),
        lambda: rd.horizon_returns([900.5, 1800, 2700], c, 900, as_of=2700),  # not whole seconds
        lambda: rd.horizon_returns(t, [1.0, float("nan"), 3.0], 900, as_of=2700),
        lambda: rd.horizon_returns(t, [1.0, -2.0, 3.0], 900, as_of=2700),
        lambda: rd.horizon_returns(t, [1.0, 0.0, 3.0], 900, as_of=2700),
        lambda: rd.horizon_returns(t, [1.0, 2.0], 900, as_of=2700),  # unequal lengths
        lambda: rd.horizon_returns(t, c, 0, as_of=2700),
        lambda: rd.horizon_returns(t, c, -900, as_of=2700),
        lambda: rd.horizon_returns(t, c, 900.0, as_of=2700),
        lambda: rd.horizon_returns(t, c, True, as_of=2700),
        lambda: rd.horizon_returns(t, c, 900, as_of=2700, lookback_s=-1),
        lambda: rd.horizon_returns(t, c, 900, as_of=float("nan")),
        lambda: rd.horizon_returns(t, c, 900, as_of=2700, origin_ok=[True, True]),
        lambda: rd.horizon_returns(t, c, 900, as_of=2700, end_ok=[1, 1, 1]),
        lambda: rd.horizon_returns(["a", "b", "c"], c, 900, as_of=2700),
        lambda: rd.quantiles([], [0.5]),
        lambda: rd.quantiles([1.0, 2.0], [1.5]),
        lambda: rd.dead_zone([], 1 / 3),
        lambda: rd.class_shares([0.1], -0.1),
        lambda: rd.class_shares([float("inf")], 0.1),
    ]
    for call in bad_calls:
        with pytest.raises(ValueError):
            call()
    assert len(rd.horizon_returns([], [], 900, as_of=0)) == 0


def test_no_look_ahead_on_a_slice_of_real_m15_history():
    if not HISTORY_CSV.exists():
        pytest.skip("data/binance_XAUUSDT_M15_history.csv is not present")
    candles = pd.read_csv(HISTORY_CSV)  # read only
    times = candles["time"].to_numpy(dtype=np.int64) + 900
    closes = candles["close"].to_numpy(dtype=float)
    for k in (12_000, 20_000, 30_000):
        as_of = int(times[k])
        full = rd.horizon_returns(times, closes, 3600, as_of=as_of, lookback_s=7_776_000)
        cut = rd.horizon_returns(times[: k + 1], closes[: k + 1], 3600, as_of=as_of, lookback_s=7_776_000)
        scrambled = closes.copy()
        scrambled[k + 1 :] = np.random.default_rng(k).permutation(scrambled[k + 1 :]) * 1.5
        later = rd.horizon_returns(times, scrambled, 3600, as_of=as_of, lookback_s=7_776_000)
        assert len(full) > 1000
        for other in (cut, later):
            assert np.array_equal(full.origins, other.origins)
            assert np.array_equal(full.ends, other.ends)
            assert np.array_equal(full.returns, other.returns)
        assert full.ends.max() <= as_of
