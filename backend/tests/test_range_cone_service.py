"""The authenticated hourly range view shares closed prices, not paper account decisions."""

from unittest.mock import patch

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
        assert predicted.call_count == 1

        clock[0] = T+3600
        assert job.range_cone()["reason"] == "stale"
        assert job.range_cone()["anchor"] is None and job.range_cone()["points"] == []
        chart.frames["H1"].loc[1499, "closed"] = True
        job.refresh()
        latest = job.range_cone()
        assert latest["available"] and latest["as_of"] == clock[0] and predicted.call_count == 2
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
