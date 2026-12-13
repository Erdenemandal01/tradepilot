"""The gold range cone uses historical closes for bands and intraday extrema for touches."""

import numpy as np
import pandas as pd
import pytest

from backend.app.core import rangecone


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
