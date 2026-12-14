"""The authenticated range view uses the selected chart's confirmed candles."""

from unittest.mock import patch

import pandas as pd
import pytest

from backend.app.core import candles, rangecone
from backend.tests.test_multiframe import T, prices
from backend.tests.test_timeframe_positions import Chart, service
from backend.tests.test_web import site  # noqa: F401 - authenticated app fixture


def test_cone_reads_only_final_h1_and_reuses_the_published_forecast(tmp_path):
    clock, chart = [T + 5], Chart()
    chart.frames["H1"] = prices("H1", 1500, end=T + 3600)
    chart.frames["H1"].loc[1499, "closed"] = False
    job = service(tmp_path, chart, clock)
    assert job.range_cone()["reason"] == "warming_up"
    with patch.object(rangecone, "forecast", wraps=rangecone.forecast) as predicted:
        job.refresh()
        ready = job.range_cone()
        assert ready["available"] and ready["as_of"] == T
        assert ready["feed"] == {"source": "example", "symbol": "TEST", "timeframe": "H1"}
        assert ready["anchor"] == chart.frames["H1"].iloc[-2]["close"]
        assert ready["points"][-1]["time"] == T + 24 * 3600
        chart.calls.clear()
        clock[0] += 60
        for _ in range(3):
            assert job.range_cone() == ready
        assert chart.calls == []
        job.refresh()
        assert sum(call.kwargs["tf"] == "H1" for call in predicted.call_args_list) == 1

        clock[0] = T+3600
        assert job.range_cone()["reason"] == "stale"
        assert job.range_cone()["anchor"] is None and job.range_cone()["points"] == []
        chart.frames["H1"].loc[1499, "closed"] = True
        job.refresh()
        latest = job.range_cone()
        assert latest["available"] and latest["as_of"] == clock[0]
        assert sum(call.kwargs["tf"] == "H1" for call in predicted.call_args_list) == 2
        clock[0] -= 1
        hidden = job.range_cone()
        assert not hidden["available"] and hidden["as_of"] is None and not hidden["targets"]


def test_cone_history_respects_symbol_and_feed_availability(tmp_path):
    clock, chart = [T], Chart()
    job = service(tmp_path, chart, clock, symbol="FIRST")
    chart.frames["H1"] = prices("H1", 1500)
    job.refresh()
    assert job.range_cone()["available"]
    job.feed_status = lambda: "stale"
    assert job.range_cone()["reason"] == "unavailable" and job.range_cone()["anchor"] is None
    job.feed_status = lambda: "ok"
    chart.frames["H1"] = prices("H1", 80)
    second = service(tmp_path, chart, clock, symbol="SECOND")
    second.refresh()
    result = second.range_cone()
    assert not result["available"] and result["reason"] == "insufficient_history"
    assert result["feed"]["symbol"] == "SECOND" and result["points"] == []
    clock[0] += 3600
    chart.failed.add("H1")
    job.refresh()
    assert job.range_cone()["reason"] == "unavailable"


def test_failed_cone_calculation_does_not_block_positions(tmp_path):
    job = service(tmp_path, Chart(), [T])
    with patch.object(rangecone, "forecast", side_effect=ValueError("bad range input")):
        job.refresh()
    assert job.block("M30")["status"] == "ready"
    assert job.range_cone()["reason"] == "unavailable" and job.range_cone()["points"] == []


def test_corrected_h1_close_after_source_recovers_refreshes_the_same_anchor_time(tmp_path):
    clock, chart = [T], Chart()
    chart.frames["H1"] = prices("H1", 1500)
    job = service(tmp_path, chart, clock)
    job.refresh()
    previous = job.range_cone()
    chart.failed.add("H1")
    recovered = service(tmp_path, chart, clock)
    recovered.refresh()
    assert recovered.range_cone()["reason"] == "unavailable"
    chart.failed.clear()
    chart.frames["H1"].loc[1499, "close"] += .25
    clock[0] += 4
    recovered.refresh()
    corrected = recovered.range_cone()
    assert corrected["available"] and corrected["as_of"] == previous["as_of"]
    assert corrected["anchor"] == previous["anchor"] + .25
    assert corrected["points"] != previous["points"]


def test_range_cone_route_requires_login_and_supports_a_cold_start(site):
    app = site()
    assert app.visitor().get("/api/range-cone").status_code == 401
    response = app.member().get("/api/range-cone")
    assert response.status_code == 200
    body = response.json()
    assert not body["available"] and body["feed"]["timeframe"] == "H1"
    assert body["reason"] == "warming_up" and body["points"] == body["targets"] == []
    assert app.member().get("/api/range-cone?tf=M30").json()["horizon_seconds"] == 3600
    extended = app.member().get("/api/range-cone?tf=M30&horizon=4h")
    assert extended.status_code == 200 and extended.json()["horizon_seconds"] == 14400
    assert app.visitor().get("/api/range-cone?tf=M30&horizon=4h").status_code == 401
    assert app.member().get("/api/range-cone?tf=M30&horizon=999h").status_code == 422
    assert app.member().get("/api/range-cone?tf=H1&horizon=4h").status_code == 422
    assert app.member().get("/api/range-cone?tf=invalid").status_code == 422
    assert app.visitor().get("/api/range-cone?tf=M30").status_code == 401


@pytest.mark.parametrize("tf,steps", [
    ("M1", 240), ("M2", 120), ("M3", 80), ("M5", 48),
    ("M10", 24), ("M15", 16), ("M30", 8), ("M45", 6),
])
def test_chart_projection_covers_four_hours_of_real_candle_steps(tmp_path, tf, steps):
    # Include a forming bar and make all history end at a common UTC midnight.
    end = T // 86400 * 86400
    clock, chart = [end + 3], Chart()
    minutes = prices("M1", 16801, end=end + 60)
    minutes.loc[16800, "closed"] = False
    native = minutes if tf == "M1" else candles.aggregate(minutes, "M1", tf)
    chart.frames[tf] = native.tail(1500)
    job = service(tmp_path, chart, clock)
    job.projection_history.store(minutes)
    prior = rangecone.HORIZON_STEPS[tf]
    answer = job.range_cone(tf, four_hour=True)
    assert not job.path.exists()  # a chart request did not seed or replay the paper database
    assert answer["available"] and answer["samples"] == 60
    assert answer["anchor"] == minutes.close.iat[-2] and answer["as_of"] == end
    assert answer["horizon_steps"] == steps
    assert answer["horizon_seconds"] == (16200 if tf == "M45" else 14400)
    assert [p["time"] for p in answer["points"]] == [
        end + i * candles.timeframe_seconds(tf) for i in range(steps + 1)]
    assert answer["points"] == rangecone.forecast(native, tf=tf, now=end, four_hour=True)["points"]
    assert job.range_cone(tf)["horizon_steps"] == prior
    assert job.range_cone(tf, four_hour=True) == answer
    clock[0] += candles.timeframe_seconds(tf)
    stale = job.range_cone(tf, four_hour=True)
    assert stale["reason"] == "stale" and not stale["points"] and stale["horizon_steps"] == steps


def test_four_hour_history_needs_complete_windows_and_uses_corrected_live_candles(tmp_path):
    chart = Chart()
    minutes = prices("M1", 14401)
    chart.frames["M1"] = minutes.tail(1500).copy()
    job = service(tmp_path, chart, [T])
    cold = job.range_cone("M1", four_hour=True)
    assert cold["reason"] == "insufficient_history" and cold["samples"] == 6
    assert not cold["points"] and not cold["targets"]
    with job._transaction() as db:
        older = minutes.iloc[:-1500].drop(index=100)[["time", "open", "high", "low", "close"]]
        job._store_bars(db, {"M1": list(older.itertuples(index=False, name=None))})
    before = job.range_cone("M1", four_hour=True)
    assert before["samples"] == 59
    chart.frames["M1"].loc[14400, "close"] += .25
    after = job.range_cone("M1", four_hour=True)
    assert after["anchor"] == before["anchor"] + .25
    assert after["points"] != before["points"]
    job.feed_status = lambda: "late"
    lost = job.range_cone("M1", four_hour=True)
    assert lost["reason"] == "unavailable" and lost["horizon_steps"] == 240


def test_native_cones_use_their_own_clocks_and_full_minute_archive(tmp_path):
    chart, clock = Chart(), [T]
    job = service(tmp_path, chart, clock)
    minutes = prices("M1", 1801)
    with job._transaction() as db:
        older = minutes.iloc[:-1500][["time", "open", "high", "low", "close"]]
        job._store_bars(db, {"M1": list(older.itertuples(index=False, name=None))})
    chart.frames["M1"] = minutes.tail(1500)
    job.refresh()
    chart.calls.clear()
    short, long = job.range_cone("M1"), job.range_cone("M30")
    assert short["samples"] == long["samples"] == 60
    assert short["anchor"] == minutes.close.iat[-1] and short["points"][-1]["time"] == T + 1800
    assert long["anchor"] == chart.frames["M30"].close.iat[-1] and long["points"][-1]["time"] == T + 3600
    clock[0] += 60
    assert job.range_cone("M1")["reason"] == "stale" and job.range_cone("M30") == long
    assert chart.calls == []


def test_corrected_closed_history_is_recalculated_after_a_peer_has_committed_it(tmp_path):
    chart, clock = Chart(), [T]
    first, second = (service(tmp_path, chart, clock) for _ in range(2))
    first.refresh()
    original = first.range_cone("M30")
    chart.frames["M30"].loc[329, "close"] += .25
    second.refresh()
    first._next.clear()  # re-read the same close, as on recovery
    first.refresh()
    assert first.range_cone("M30") == second.range_cone("M30")
    assert first.range_cone("M30")["anchor"] == original["anchor"] + .25


def test_chart_only_cone_is_lazy_and_detects_corrections_partial_history_and_source_loss(tmp_path):
    chart, clock = Chart(), [T]
    extra = prices("M1", 301)
    extra["time"] = [T - i * 180 for i in range(301, 0, -1)]
    chart.frames["M3"] = extra
    job = service(tmp_path, chart, clock)
    job.refresh()
    assert "M3" not in chart.calls
    with patch.object(rangecone, "forecast", wraps=rangecone.forecast) as calc:
        first = job.range_cone("M3")
        assert first["samples"] == 30 and first["points"][-1]["time"] == T + 1800
        assert job.range_cone("M3") == first and calc.call_count == 1
        extra.loc[300, "close"] += .25
        assert job.range_cone("M3")["anchor"] == first["anchor"] + .25 and calc.call_count == 2
    payload = chart.candles("M3", 1500)
    with patch.object(chart, "candles", return_value={**payload, "partial_first": True}):
        partial = job.range_cone("M3")
        assert partial["reason"] == "insufficient_history" and partial["samples"] == 29
    with patch.object(chart, "candles", return_value={**payload, "symbol": "DIFFERENT"}):
        assert job.range_cone("M3")["reason"] == "unavailable"
    chart.failed.add("M3")
    assert job.range_cone("M3")["reason"] == "unavailable"
    chart.calls.clear()
    job.feed_status = lambda: "late"
    assert not job.range_cone("M3")["available"] and chart.calls == []
    assert job.block("M30")["status"] == "ready"


def test_calendar_cone_uses_actual_month_boundaries_and_expires_without_new_prices(tmp_path):
    as_of = pd.Timestamp("2026-12-01", tz="UTC")
    clock, chart = [int(as_of.timestamp())], Chart()
    monthly = prices("M1", 96)
    monthly["time"] = [int(day.timestamp()) for day in pd.date_range(end=as_of, periods=97, freq="MS")[:-1]]
    chart.frames["MN1"] = monthly
    job = service(tmp_path, chart, clock)
    result = job.range_cone("MN1")
    assert result["available"] and result["feed"]["timeframe"] == "MN1"
    end = int(pd.Timestamp("2027-03-01", tz="UTC").timestamp())
    assert result["points"][-1]["time"] == end and result["horizon_seconds"] == end - clock[0]
    clock[0] = int(pd.Timestamp("2027-01-01", tz="UTC").timestamp())
    assert job.range_cone("MN1")["reason"] == "stale"
