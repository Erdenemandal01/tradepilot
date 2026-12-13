"""The authenticated range view uses the selected chart's confirmed candles."""

from unittest.mock import patch

import pandas as pd

from backend.app.core import rangecone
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
    assert app.member().get("/api/range-cone?tf=invalid").status_code == 422
    assert app.visitor().get("/api/range-cone?tf=M30").status_code == 401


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
