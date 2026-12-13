"""The gold range cone uses historical closes for bands and intraday extrema for touches."""

import numpy as np
import pandas as pd
import pytest

from backend.app.core import candles, rangecone


HOUR = 3600
END = int(pd.Timestamp("2026-10-08T07:00:00Z").timestamp())


def alternating_days(days):
    # The price alternates between 100 and 120 at successive 07:00 closes.
    # Halfway through each day both wicks cross the terminal 80% band.
    rows = [(END - (days * 24 + 1) * HOUR, 100., 150., 50., 100.)]
    for day in range(days):
        start, finish = (100., 120.) if day % 2 == 0 else (120., 100.)
        for h in range(24):
            opened = END - (24 * (days - day) - h) * HOUR
            close = finish if h == 23 else start
            high, low = max(start, close), min(start, close)
            if h == 12:
                high, low = 1.3 * start, .7 * start
            rows.append((opened, start, high, low, close))
    return pd.DataFrame(rows, columns=["time", "open", "high", "low", "close"])


def test_hourly_bands_anchor_at_latest_closed_price_and_touches_use_wicks():
    bars = alternating_days(60)
    result = rangecone.forecast(bars, now=END + HOUR - 1)
    assert result["available"] and result["reason"] is None
    assert (result["samples"], result["horizon_hours"], result["as_of"], result["anchor"]) == (60, 24, END, 100)
    assert [(p["hour"], p["time"]) for p in result["points"]] == [(i, END + i * HOUR) for i in range(25)]
    keys = ["p025", "p10", "p25", "p50", "p75", "p90", "p975"]
    for p in result["points"]:
        values = [p[key] for key in keys]
        assert values == sorted(values)
        if p["hour"] < 24:
            assert values == [100.] * 7
    last = result["points"][-1]
    assert [last["p10"], last["p50"], last["p90"]] == pytest.approx([100 * 100/120, 100 * (100/120 + 1.2)/2, 120])
    assert {t["side"]: t["price"] for t in result["targets"]} == pytest.approx({"lower": last["p10"], "upper": last["p90"]})
    assert all((t["hits"], t["total"], t["probability"]) == (60, 60, 1.) for t in result["targets"])

    # Without the wicks only the 30 days ending at each level touch it. The
    # 150/50 wick on the initial base candle was before every observation window.
    bars.loc[1:, "high"] = bars.iloc[1:][["open", "close"]].max(axis=1)
    bars.loc[1:, "low"] = bars.iloc[1:][["open", "close"]].min(axis=1)
    plain = rangecone.forecast(bars, now=END)
    assert plain["points"] == result["points"]
    assert all((t["hits"], t["total"], t["probability"]) == (30, 60, .5) for t in plain["targets"])


def test_observations_are_nonoverlapping_complete_windows_from_the_past_sixty_days():
    bars = alternating_days(62)
    cut = bars.iloc[48:].reset_index(drop=True)
    assert rangecone.forecast(bars, now=END) == rangecone.forecast(cut, now=END)
    # Missing two hours in one historical day removes the whole day only.
    result = rangecone.forecast(cut.drop(index=[25, 28]), now=END)
    assert result["available"] and result["samples"] == 59
    # A missing day boundary also removes the next day's starting close.
    assert rangecone.forecast(cut.drop(index=48), now=END)["samples"] == 58
    thin = rangecone.forecast(alternating_days(30).drop(index=1), now=END)
    assert not thin["available"] and thin["reason"] == "insufficient_history" and thin["samples"] == 29
    assert thin["anchor"] is None and not thin["targets"] and not thin["points"]
    assert rangecone.forecast(alternating_days(30), now=END)["available"]


def test_future_and_forming_candles_cannot_change_a_historical_forecast():
    base = alternating_days(36)
    expected = rangecone.forecast(base, now=END)
    future = pd.DataFrame({"time": [END, END + HOUR], "open": [100., 900.], "high": [1000., 2000.],
                           "low": [1., 1.], "close": [900., 1800.], "closed": [True, False]})
    with_future = pd.concat([base.assign(closed=True), future], ignore_index=True)
    assert rangecone.forecast(with_future, now=END + 1800) == expected
    forming = base.assign(closed=True)
    forming.loc[len(forming)-1, "closed"] = False
    for bars in (forming, base.iloc[:-1]):
        stale = rangecone.forecast(bars, now=END)
        assert stale["reason"] == "stale" and stale["as_of"] == END-HOUR
        assert stale["anchor"] is None and not stale["points"] and not stale["targets"]


def test_invalid_history_is_unavailable_and_a_flat_price_has_no_directional_target():
    flat = alternating_days(36)
    flat[["open", "high", "low", "close"]] = 75.
    result = rangecone.forecast(flat, now=END)
    assert result["available"] and result["points"][-1]["p975"] == 75 and result["targets"] == []
    flat.loc[10, "low"] = np.inf
    invalid = rangecone.forecast(flat, now=END)
    assert invalid["reason"] == "invalid_history" and invalid["points"] == [] and invalid["targets"] == []


# Independent calendar frequencies so a projected month or week must end on
# the actual chart boundary, including the leap day in February 2028.
CHART_CASES = {
    "M1": ("1min", 30), "M2": ("2min", 15), "M3": ("3min", 10),
    "M5": ("5min", 6), "M10": ("10min", 6), "M15": ("15min", 4),
    "M30": ("30min", 2), "M45": ("45min", 4),
    "H1": ("1h", 24), "H2": ("2h", 12), "H3": ("3h", 8), "H4": ("4h", 6),
    "D1": ("D", 7), "W1": ("W-MON", 4),
    "MN1": ("MS", 3), "MN3": ("3MS", 2), "MN6": ("6MS", 2), "MN12": ("12MS", 1),
}


@pytest.mark.parametrize("tf", CHART_CASES)
def test_forecast_runs_on_each_native_chart_and_projects_real_candle_boundaries(tf):
    frequency, steps = CHART_CASES[tf]
    as_of = pd.Timestamp("2028-01-01" if tf.startswith("MN") else "2028-01-03", tz="UTC")
    start = pd.date_range(end=as_of, periods=30 * steps + 2, freq=frequency)[:-1]
    times = [int(d.timestamp()) for d in start]
    bars = pd.DataFrame({"time": times, "open": 100., "high": 111., "low": 89., "close": 100.})
    projected = [int(d.timestamp()) for d in pd.date_range(start=as_of, periods=steps + 1, freq=frequency)]
    # Evaluate in the middle of the new chart candle. An extreme forming
    # candle and a wrongly pre-marked closed future one cannot move the range.
    future = pd.DataFrame({"time": projected[:2], "open": 300., "high": 499., "low": 298., "close": 444.})
    result = rangecone.forecast(pd.concat([bars, future], ignore_index=True), tf=tf, now=sum(projected[:2]) // 2)
    assert set(CHART_CASES) == set(candles.CHART_TIMEFRAMES) == set(rangecone.HORIZON_STEPS)
    assert result["timeframe"] == tf
    assert result["available"] and result["samples"] == 30 and result["anchor"] == 100.
    assert result["horizon_steps"] == steps and result["as_of"] == projected[0]
    assert result["horizon_seconds"] == projected[-1] - projected[0]
    assert [(p["step"], p["time"]) for p in result["points"]] == list(enumerate(projected))
    assert all(p["p50"] == 100. for p in result["points"])

    # An incomplete path cannot provide a 30th sample. For a one-bar path the
    # deleted first bar is the first base; no other window uses it.
    thin = rangecone.forecast(bars.iloc[1:], tf=tf, now=projected[0])
    assert thin["reason"] == "insufficient_history" and thin["samples"] == 29
    assert thin["timeframe"] == tf and thin["horizon_steps"] == steps and not thin["points"]

    unconfirmed = bars.assign(closed=True)
    unconfirmed.loc[unconfirmed.index[-1], "closed"] = False
    stale = rangecone.forecast(unconfirmed, tf=tf, now=projected[0])
    assert stale["reason"] == "stale" and stale["as_of"] == times[-1]
