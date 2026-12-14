"""The chart zigzag is one rebased, completed example, never a synthetic wave."""

import numpy as np
import pandas as pd
import pytest

from backend.app.core import candles, rangecone


END = int(pd.Timestamp("2026-10-05", tz="UTC").timestamp())


def history(tf, windows):
    close = np.r_[100., np.asarray(windows).ravel()]
    times = END - np.arange(len(close), 0, -1) * candles.timeframe_seconds(tf)
    return pd.DataFrame({"time": times, "open": close, "high": close, "low": close, "close": close})


@pytest.mark.parametrize("tf", candles.TIMEFRAME_SECONDS)
def test_observed_swings_are_rebased_on_the_last_close_at_real_chart_steps(tf):
    extended = tf in rangecone.FOUR_HOUR_STEPS
    steps = (rangecone.FOUR_HOUR_STEPS if extended else rangecone.HORIZON_STEPS)[tf]
    pivots = np.linspace(0, steps, 5, dtype=int)
    path = np.interp(np.arange(1, steps + 1), pivots, [100, 105, 98, 106, 100])
    windows = np.tile(path, (60, 1))
    windows[-1, -1] = 125.  # latest close sets the anchor, not a typical historical path
    bars = history(tf, windows)
    # Make the penultimate sample incomplete. The selected source must skip it.
    bars = bars.drop(index=len(bars) - steps - 2)
    result = rangecone.forecast(bars, now=END, tf=tf, four_hour=extended)
    assert result["samples"] == 59
    scenario = result["zigzag"]
    duration = steps * candles.timeframe_seconds(tf)
    assert scenario["source_start"] == END - 3 * duration
    assert scenario["source_end"] == END - 2 * duration
    points = scenario["points"]
    assert [p["step"] for p in points] == pivots.tolist()
    assert [p["time"] for p in points] == [result["points"][i]["time"] for i in pivots]
    assert [p["price"] for p in points] == pytest.approx([125, 131.25, 122.5, 132.5, 125])


def test_similar_preceding_windows_select_their_successors_without_future_data():
    a, b, c = [105, 97, 108, 94, 103, 100], [99, 100, 99, 98, 99, 100], [112, 105, 120, 119, 117, 100]
    bars = history("H4", [a, b, c] * 20)
    result = rangecone.forecast(bars, now=END, tf="H4")
    scenario = result["zigzag"]
    assert [p["price"] for p in scenario["points"]] == pytest.approx([100, *a])
    assert scenario["source_end"] == END - 2 * 86400
    future = bars.tail(2).copy()
    future["time"] += 2 * 14400
    future[["open", "high", "low", "close"]] = 999.
    replay = pd.concat([bars, future], ignore_index=True)
    assert rangecone.forecast(replay, now=END + 7200, tf="H4") == result


@pytest.mark.parametrize("move", [-.001, 0., .001])
def test_one_way_or_flat_closes_have_no_invented_turns(move):
    bars = history("H4", 100 * (1 + move) ** np.arange(1, 181))
    bars["high"] += 100  # large wicks do not count as close-price reversals
    scenario = rangecone.forecast(bars, now=END, tf="H4")["zigzag"]
    assert [p["step"] for p in scenario["points"]] == [0, 6]
    assert "zigzag" not in rangecone.forecast(bars.iloc[:-1], now=END, tf="H4")


def test_noisy_path_keeps_at_most_five_turns_at_observed_extrema():
    path = np.array([100, 101, 99, 110, 110, 92, 95, 94, 107, 91, 109, 89, 98, 97, 107, 100])
    steps = rangecone._swing_steps(path)
    assert 4 <= len(steps) <= 7
    assert steps == sorted(set(steps)) and steps[0] == 0 and steps[-1] == len(path) - 1
    legs = np.diff(path[steps])
    assert (legs[:-1] * legs[1:] < 0).all()
    assert np.abs(legs).min() >= np.ptp(path) / 6


def test_plateau_marks_only_its_last_close_before_the_turn():
    assert rangecone._swing_steps(np.array([100, 104, 104, 98, 98, 101])) == [0, 2, 4, 5]
