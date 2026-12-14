from datetime import date

import pandas as pd

from backend.scripts import evaluate_range_cone as audit


def test_scores_new_candles_once_and_compares_direction_on_identical_cases(monkeypatch):
    start = audit.midnight_utc(date(2026, 11, 1))
    prices = [100, 101, 110, 103, 105, 104, 103, 103, 103]
    # One anchor bar followed by four one-hour horizons, each formed by two M30 candles.
    bars = pd.DataFrame({"time": range(start - 1800, start + 4 * 3600, 1800), "close": prices,
                         "high": prices, "low": prices, "closed": True})

    def forecast(history, *, now, tf):
        assert tf == "M30" and history.time.iat[-1] <= now - 1800
        if history.time.iat[-1] != now - 1800:
            return {"available": False}
        anchor = history.close.iat[-1]
        change = [1, 1, 0, -1][(now - start) // 3600]
        terminal = {"time": now + 3600, "p50": anchor + change,
                    **dict.fromkeys(("p025", "p10", "p25"), anchor - 2),
                    **dict.fromkeys(("p75", "p90", "p975"), anchor + 2)}
        return {"available": True, "anchor": anchor, "targets": [],
                "points": [{"time": now}, {"time": now + 1800}, terminal]}

    monkeypatch.setattr(audit.rangecone, "forecast", forecast)
    result = audit.evaluate(bars, start, start + 4 * 3600, "M30", every_horizon=True)
    assert result["scored"] == 4
    assert result["direction"] == {"calls": 2, "hits": 1, "always_up_hits_on_same_calls": 1,
                                   "actual_flat": 1, "abstentions_on_nonflat": 1}
    assert result["covered"]["80"] == 2
    expected_score = (84 / 100 + 34 / 110 + 4 / 105 + 4 / 103) * 10_000 / 4
    assert abs(result["interval_score_80_bps"] - expected_score) < 1e-9
    truncated = audit.evaluate(bars, start, start + 3 * 3600 + 1800, "M30", every_horizon=True)
    assert truncated["scored"] == 3
    broken = audit.evaluate(bars.drop(index=2), start, start + 4 * 3600, "M30", every_horizon=True)
    assert broken["scored"] < result["scored"]


def test_calendar_horizons_follow_the_next_available_chart_boundary():
    def stamp(month, day=1):
        return audit.midnight_utc(date(2028, month, day))

    assert list(audit._origins(stamp(1, 4), stamp(2), "MN1", True)) == []
    assert list(audit._origins(stamp(1, 4), stamp(9), "MN1", True)) == [stamp(2), stamp(5), stamp(8)]
    assert list(audit._origins(stamp(1, 4), stamp(2, 7), "W1", True)) == [stamp(1, 10)]
