"""The week panel's range uses historical daily closes for bands and intraday extrema for touches."""

import numpy as np
import pandas as pd
import pytest

from backend.app.core import multiframe, rangecone


DAY = 86400
END = int(pd.Timestamp("2026-10-08T00:00:00Z").timestamp())


def alternating_weeks(weeks):
    # The price alternates between 100 and 120 at every seventh close.
    # Halfway through each seven days both wicks cross the terminal 80% band.
    rows = [(END - (weeks * 7 + 1) * DAY, 100., 150., 50., 100.)]
    for week in range(weeks):
        start, finish = (100., 120.) if week % 2 == 0 else (120., 100.)
        for d in range(7):
            opened = END - (7 * (weeks - week) - d) * DAY
            close = finish if d == 6 else start
            high, low = max(start, close), min(start, close)
            if d == 3:
                high, low = 1.3 * start, .7 * start
            rows.append((opened, start, high, low, close))
    return pd.DataFrame(rows, columns=["time", "open", "high", "low", "close"])


def test_bands_anchor_at_latest_closed_price_and_touches_use_wicks():
    bars = alternating_weeks(60)
    result = rangecone.forecast(bars, now=END + DAY - 1)
    assert result["available"] and result["reason"] is None
    assert (result["samples"], result["as_of"], result["anchor"]) == (60, END, 100)
    assert (result["timeframe"], result["horizon_steps"], result["horizon_seconds"]) == ("D1", 7, 7 * DAY)
    assert [(p["step"], p["time"]) for p in result["points"]] == [(i, END + i * DAY) for i in range(8)]
    keys = ["p025", "p10", "p25", "p50", "p75", "p90", "p975"]
    for p in result["points"]:
        values = [p[key] for key in keys]
        assert values == sorted(values)
        if p["step"] < 7:
            assert values == [100.] * 7
    last = result["points"][-1]
    assert [last["p10"], last["p50"], last["p90"]] == pytest.approx([100 * 100/120, 100 * (100/120 + 1.2)/2, 120])
    assert {t["side"]: t["price"] for t in result["targets"]} == pytest.approx({"lower": last["p10"], "upper": last["p90"]})
    assert all((t["hits"], t["total"], t["probability"]) == (60, 60, 1.) for t in result["targets"])

    # Without the wicks only the 30 weeks ending at each level touch it. The
    # 150/50 wick on the initial base candle was before every observation window.
    bars.loc[1:, "high"] = bars.iloc[1:][["open", "close"]].max(axis=1)
    bars.loc[1:, "low"] = bars.iloc[1:][["open", "close"]].min(axis=1)
    plain = rangecone.forecast(bars, now=END)
    assert plain["points"] == result["points"]
    assert all((t["hits"], t["total"], t["probability"]) == (30, 60, .5) for t in plain["targets"])


def test_observations_are_nonoverlapping_complete_windows_from_the_past_sixty_weeks():
    bars = alternating_weeks(62)
    cut = bars.iloc[14:].reset_index(drop=True)
    assert rangecone.forecast(bars, now=END) == rangecone.forecast(cut, now=END)
    # Missing two days in one historical window removes the whole window only.
    result = rangecone.forecast(cut.drop(index=[8, 11]), now=END)
    assert result["available"] and result["samples"] == 59
    # A missing window boundary also removes the next window's starting close.
    assert rangecone.forecast(cut.drop(index=14), now=END)["samples"] == 58
    thin = rangecone.forecast(alternating_weeks(30).drop(index=1), now=END)
    assert not thin["available"] and thin["reason"] == "insufficient_history" and thin["samples"] == 29
    assert thin["anchor"] is None and not thin["targets"] and not thin["points"]
    assert rangecone.forecast(alternating_weeks(30), now=END)["available"]


def test_future_and_forming_candles_cannot_change_a_historical_forecast():
    base = alternating_weeks(36)
    expected = rangecone.forecast(base, now=END)
    future = pd.DataFrame({"time": [END, END + DAY], "open": [100., 900.], "high": [1000., 2000.],
                           "low": [1., 1.], "close": [900., 1800.], "closed": [True, False]})
    with_future = pd.concat([base.assign(closed=True), future], ignore_index=True)
    assert rangecone.forecast(with_future, now=END + 1800) == expected
    forming = base.assign(closed=True)
    forming.loc[len(forming)-1, "closed"] = False
    for bars in (forming, base.iloc[:-1]):
        stale = rangecone.forecast(bars, now=END)
        assert stale["reason"] == "stale" and stale["as_of"] == END-DAY
        assert stale["anchor"] is None and not stale["points"] and not stale["targets"]


def test_invalid_history_is_unavailable_and_a_flat_price_has_no_directional_target():
    flat = alternating_weeks(36)
    flat[["open", "high", "low", "close"]] = 75.
    result = rangecone.forecast(flat, now=END)
    assert result["available"] and result["points"][-1]["p975"] == 75 and result["targets"] == []
    flat.loc[10, "low"] = np.inf
    invalid = rangecone.forecast(flat, now=END)
    assert invalid["reason"] == "invalid_history" and invalid["points"] == [] and invalid["targets"] == []


def test_the_range_projects_the_calendars_own_days_from_the_last_closed_one():
    # An independent calendar, over the leap day in February 2028.
    as_of = pd.Timestamp("2028-02-26", tz="UTC")
    start = pd.date_range(end=as_of, periods=30 * 7 + 2, freq="D")[:-1]
    times = [int(d.timestamp()) for d in start]
    bars = pd.DataFrame({"time": times, "open": 100., "high": 111., "low": 89., "close": 100.})
    projected = [int(d.timestamp()) for d in pd.date_range(start=as_of, periods=8, freq="D")]
    # Evaluate in the middle of the new candle. An extreme forming
    # candle and a wrongly pre-marked closed future one cannot move the range.
    future = pd.DataFrame({"time": projected[:2], "open": 300., "high": 499., "low": 298., "close": 444.})
    result = rangecone.forecast(pd.concat([bars, future], ignore_index=True), now=sum(projected[:2]) // 2)
    assert result["available"] and result["samples"] == 30 and result["anchor"] == 100.
    assert result["as_of"] == projected[0] and result["horizon_seconds"] == projected[-1] - projected[0]
    assert [(p["step"], p["time"]) for p in result["points"]] == list(enumerate(projected))
    assert all(p["p50"] == 100. for p in result["points"])

    # An incomplete path cannot provide a 30th sample.
    thin = rangecone.forecast(bars.iloc[1:], now=projected[0])
    assert thin["reason"] == "insufficient_history" and thin["samples"] == 29
    assert (thin["timeframe"], thin["horizon_steps"], thin["points"]) == ("D1", 7, [])

    unconfirmed = bars.assign(closed=True)
    unconfirmed.loc[unconfirmed.index[-1], "closed"] = False
    stale = rangecone.forecast(unconfirmed, now=projected[0])
    assert stale["reason"] == "stale" and stale["as_of"] == times[-1]


def test_the_horizons_the_signal_direction_model_was_made_with_stay():
    model = {"M1": 30, "M5": 6, "M15": 4, "M30": 2, "H1": 24, "H4": 6}
    assert tuple(model) == tuple(multiframe.TIMEFRAMES)
    assert rangecone.HORIZON_STEPS == {**model, "D1": 7}
