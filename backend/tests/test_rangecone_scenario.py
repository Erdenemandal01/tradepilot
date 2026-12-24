"""The projected path uses complete training pairs and only information known at the chart close."""

import numpy as np
import pandas as pd
import pytest

from backend.app.core import rangecone


DAY = 86400
END = int(pd.Timestamp("2026-10-05", tz="UTC").timestamp())


def history(windows):
    close = np.r_[100., np.asarray(windows).ravel()]
    times = END - np.arange(len(close), 0, -1) * DAY
    return pd.DataFrame({"time": times, "open": close, "high": close, "low": close, "close": close})


def test_projection_uses_real_chart_times_and_reports_the_latest_closed_context():
    path = np.interp(np.arange(1, 8), [0, 1, 3, 5, 7], [100, 105, 98, 106, 100])
    windows = np.tile(path, (60, 1))
    windows[-1, -1] = 125.
    bars = history(windows)
    # An incomplete penultimate window invalidates both adjacent training pairs.
    bars = bars.drop(index=len(bars) - 9)
    result = rangecone.forecast(bars, now=END)
    assert result["samples"] == 59
    model = result["projection"]
    assert model["samples"] == 57
    assert model["recent_change"] == 25
    assert model["recent_range"] == 27
    assert model["fast_steps"] == 1
    assert model["fast_change"] == 125 - path[-2]
    points = model["points"]
    assert points[0] == {"step": 0, "time": END, "price": 125}
    assert points[-1]["step"] == 7
    assert points[-1]["time"] == END + result["horizon_seconds"]
    assert 2 < len(points) <= 7
    assert [p["step"] for p in points] == sorted(set(p["step"] for p in points))
    for p in points:
        assert p["time"] == END + p["step"] * DAY
        assert p["time"] == result["points"][p["step"]]["time"]
        assert np.isfinite(p["price"]) and p["price"] > 0
    legs = np.diff([p["price"] for p in points])
    assert (legs[:-1] * legs[1:] < 0).all()


def test_forecast_blends_many_outcomes_instead_of_copying_an_individual_path():
    small = [100, 104, 100, 96, 100, 100, 100]
    large = [100, 108, 100, 92, 100, 100, 100]

    def fit(count):
        # Same last window, net move, fast move and range everywhere. Only
        # the proportion of the two possible training outcomes changes.
        bars = history([large] * count + [small] * (60 - count))
        bars.loc[1::7, "high"] = 110
        bars.loc[1::7, "low"] = 90
        projection = rangecone.forecast(bars, now=END)["projection"]
        return {p["step"]: p["price"] for p in projection["points"]}

    mostly_small, mostly_large = fit(12), fit(48)
    assert 100 < mostly_small[2] < mostly_large[2] < 104
    assert 96 < mostly_large[4] < mostly_small[4] < 100


def test_fast_momentum_changes_the_projection_even_at_the_same_anchor_and_range():
    rising = [101, 102, 102, 102, 99, 99, 100]
    falling = [101, 102, 102, 102, 99, 101, 100]
    down = [95, 97, 99, 105, 104, 101, 100]
    up = [104, 103, 102, 96, 96, 98, 100]

    def fit(last):
        bars = history([rising, down, falling, up] * 14 + [last])
        return rangecone.forecast(bars, now=END)["projection"]

    after_rise, after_fall = fit(rising), fit(falling)
    assert after_rise["fast_change"] == 1 and after_fall["fast_change"] == -1
    assert after_rise["recent_range"] == after_fall["recent_range"] == 3
    assert after_rise["points"][1]["price"] < 100 < after_fall["points"][1]["price"]


def test_only_changing_latest_wicks_changes_the_projection_in_a_range_sensitive_market():
    flat = [100] * 7
    down = [95, 97, 99, 105, 104, 101, 100]
    up = [104, 103, 102, 96, 96, 98, 100]
    bars = history([flat, down, flat, up] * 14 + [flat])
    bars.loc[1::28, ["high", "low"]] = [101, 99]
    bars.loc[15::28, ["high", "low"]] = [104, 96]
    narrow = rangecone.forecast(bars, now=END)["projection"]
    bars.loc[len(bars) - 7, ["high", "low"]] = [104, 96]
    wide = rangecone.forecast(bars, now=END)["projection"]
    assert narrow["recent_range"] == 2 and wide["recent_range"] == 8
    assert narrow["points"][1]["price"] < 100 < wide["points"][1]["price"]


def test_range_remains_available_but_no_projection_if_latest_context_is_incomplete():
    bars = history([[100] * 7] * 60).drop(index=419)
    result = rangecone.forecast(bars, now=END)
    assert result["available"] and result["samples"] == 59
    assert result["points"] and "projection" not in result


def test_enough_marginal_windows_do_not_compensate_for_too_few_consecutive_pairs():
    bars = history([[100] * 7] * 60)
    # Break 20 isolated windows, leaving 40 complete windows and 19 adjacent pairs.
    bars = bars.drop(index=1 + 7 * np.arange(1, 41, 2))
    result = rangecone.forecast(bars, now=END)
    assert result["available"] and result["samples"] == 40
    assert "projection" not in result


def test_future_and_forming_candles_cannot_change_fitted_path_or_rescue_stale_inputs():
    a, b = [105, 97, 108, 94, 103, 101, 100], [99, 100, 99, 98, 99, 99, 100]
    c = [112, 105, 120, 119, 117, 108, 100]
    bars = history([a, b, c] * 20)
    result = rangecone.forecast(bars, now=END)
    assert result["projection"]["samples"] == 59
    future = bars.tail(2).copy()
    future["time"] += 2 * DAY
    future[["open", "high", "low", "close"]] = 999.
    replay = pd.concat([bars, future], ignore_index=True)
    assert rangecone.forecast(replay, now=END + 7200) == result
    stale = rangecone.forecast(replay.drop(index=len(bars) - 1), now=END + 7200)
    assert stale["reason"] == "stale" and "projection" not in stale


@pytest.mark.parametrize("move", [-.001, 0., .001])
def test_one_way_or_flat_closes_have_no_invented_turns(move):
    bars = history(100 * (1 + move) ** np.arange(1, 211))
    bars["high"] += 100  # large wicks do not count as close-price reversals
    points = rangecone.forecast(bars, now=END)["projection"]["points"]
    assert [p["step"] for p in points] == [0, 7]
    assert np.sign(points[1]["price"] - points[0]["price"]) == np.sign(move)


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
