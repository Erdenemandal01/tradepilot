from datetime import date

import numpy as np
import pandas as pd
import pytest

from backend.scripts import evaluate_chart_outlook as audit


START = audit.midnight_utc(date(2026, 11, 1))
WINDOW = 240 * 60


def _bars():
    # Each earlier four-hour path closes at 104, 96, 100, 100 at the checkpoints.
    history = audit.rangecone.MIN_SAMPLES * 240 + 1
    times = np.arange(START - history * 60, START + WINDOW, 60)
    prices = np.full(len(times), 100.0)
    prices[30:history:240] = 104.0
    prices[60:history:240] = 96.0
    prices[history - 1 + np.array([30, 60, 120, 240])] = [101, 104, 100, 108]
    return pd.DataFrame({"time": times, "open": prices, "high": prices, "low": prices,
                         "close": prices, "closed": True})


def test_compare_prices_uses_each_checkpoint_close_and_excludes_direction_ties():
    report = audit.evaluate(_bars(), START, START + WINDOW)
    assert report["origins"] == report["scored"] == 1
    rows = report["minutes"]
    assert rows["30"]["unchanged"]["mae"] == 1
    assert rows["30"]["median"]["mae"] == 3
    assert rows["30"]["outlook"] == {"mae": 0, "mae_bps": 0, "calls": 1, "hits": 1}
    assert rows["30"]["covered_80"] == 0
    assert rows["60"]["outlook"] == {"mae": 5, "mae_bps": 500, "calls": 1, "hits": 0}
    assert rows["60"]["unchanged"]["calls"] == 0
    assert rows["120"]["covered_80"] == rows["120"]["actual_flat"] == 1
    assert rows["120"]["outlook"]["calls"] == 0
    assert rows["240"]["outlook"] == {"mae": 8, "mae_bps": 800, "calls": 0, "hits": 0}


def test_outlook_keeps_raw_percentiles_and_counts_closed_paths_only():
    bars = _bars()
    cone = audit.rangecone.forecast(bars, now=START, tf="M1", four_hour=True)
    points = cone["points"]
    assert cone["samples"] == 30
    assert [(p["p50"], p["estimate"], p["up"], p["down"]) for p in
            [points[0], points[30], points[60], points[120]]] == [
        (100, 100, 0, 0), (104, 101, 30, 0), (96, 99, 0, 30), (100, 100, 0, 0)]
    assert cone == audit.rangecone.forecast(bars[bars.time < START], now=START, tf="M1", four_hour=True)
    assert "estimate" not in audit.rangecone.forecast(bars, now=START, tf="M1")["points"][0]


@pytest.mark.parametrize("missing", ["history", "future", "forming", "stop"])
def test_incomplete_window_never_contributes_partial_scores(missing):
    bars = _bars()
    stop = START + WINDOW
    if missing == "history":
        bars = bars.drop(index=1)  # one gap puts the history below the minimum sample count
    elif missing == "future":
        bars = bars.drop(index=bars.index[-2])
    elif missing == "forming":
        bars.loc[bars.index[-1], "closed"] = False
    else:
        stop -= 60
    report = audit.evaluate(bars, START, stop)
    assert report["scored"] == 0
    assert report["minutes"] == {}


def test_origins_are_nonoverlapping_and_never_supply_future_bars(monkeypatch):
    bars = _bars()
    later = bars.tail(240).copy()
    later["time"] += WINDOW
    seen = []
    forecast = audit.rangecone.forecast

    def replay(history, *, now, tf, four_hour):
        assert tf == "M1" and four_hour
        assert history.time.max() == now - 60
        seen.append(now)
        return forecast(history, now=now, tf=tf, four_hour=four_hour)

    monkeypatch.setattr(audit.rangecone, "forecast", replay)
    result = audit.evaluate(pd.concat([bars, later]), START, START + 2 * WINDOW)
    assert seen == [START, START + WINDOW]
    assert result["scored"] == 2
