"""The week panel's range view uses the chart's own confirmed daily candles."""

from unittest.mock import patch

import pytest

from backend.app.core import candles, rangecone
from backend.tests.test_multiframe import T, prices
from backend.tests.test_timeframe_positions import Chart, service
from backend.tests.test_web import site  # noqa: F401 - authenticated app fixture

DAY = 86400
MIDNIGHT = T // DAY * DAY


def daily_chart(count=430):
    chart = Chart()
    chart.frames["D1"] = prices("D1", count, end=MIDNIGHT)
    return chart


def test_the_range_reads_only_final_daily_candles_and_waits_for_the_next_close(tmp_path):
    clock, chart = [T + 5], daily_chart()
    chart.frames["D1"] = prices("D1", 431, end=MIDNIGHT + DAY)
    chart.frames["D1"].loc[430, "closed"] = False
    job = service(tmp_path, chart, clock)
    ready = job.range_cone()  # the paper account has not worked yet: the range needs nothing of it
    assert not job.path.exists() and chart.calls == ["D1"]
    assert ready["available"] and ready["as_of"] == MIDNIGHT and ready["samples"] == rangecone.MAX_SAMPLES
    assert ready["feed"] == {"source": "example", "symbol": "TEST", "timeframe": "D1"}
    assert ready["anchor"] == chart.frames["D1"].close.iat[-2]
    assert [p["time"] for p in ready["points"]] == [MIDNIGHT + i * DAY for i in range(8)]
    # One second before the day ends the answer stands; at the end it waits for the final candle.
    clock[0] = MIDNIGHT + DAY - 1
    assert job.range_cone() == ready
    clock[0] += 1
    stale = job.range_cone()
    assert stale["reason"] == "stale" and stale["anchor"] is None and stale["points"] == stale["targets"] == []
    assert stale["as_of"] == MIDNIGHT
    chart.frames["D1"].loc[430, "closed"] = True
    latest = job.range_cone()
    assert latest["available"] and latest["as_of"] == clock[0]


def test_the_range_is_kept_until_a_candle_is_corrected(tmp_path):
    chart = daily_chart(220)
    job = service(tmp_path, chart, [T])
    with patch.object(rangecone, "forecast", wraps=rangecone.forecast) as calc:
        first = job.range_cone()
        assert first["samples"] == 31 and job.range_cone() == first and calc.call_count == 1
        chart.frames["D1"].loc[219, "close"] += .25
        corrected = job.range_cone()
        assert calc.call_count == 2 and corrected["as_of"] == first["as_of"]
        assert corrected["anchor"] == first["anchor"] + .25 and corrected["points"] != first["points"]


def test_the_range_leaves_a_partial_first_candle_out_and_refuses_another_feeds(tmp_path):
    chart = daily_chart(211)
    job = service(tmp_path, chart, [T])
    first = job.range_cone()
    assert first["available"] and first["samples"] == 30
    payload = chart.candles("D1", 422)
    with patch.object(chart, "candles", return_value={**payload, "partial_first": True}):
        partial = job.range_cone()
        assert partial["reason"] == "insufficient_history" and partial["samples"] == 29
    for other in ({"symbol": "DIFFERENT"}, {"source": "different"}, {"timeframe": "H4"}):
        with patch.object(chart, "candles", return_value={**payload, **other}):
            assert job.range_cone()["reason"] == "unavailable"
    chart.failed.add("D1")
    lost = job.range_cone()
    assert lost["reason"] == "unavailable" and lost["points"] == lost["targets"] == [] and lost["anchor"] is None
    chart.failed.clear()
    assert job.range_cone() == first


def test_the_range_asks_for_no_candle_while_the_feed_is_late(tmp_path):
    chart = daily_chart()
    job = service(tmp_path, chart, [T])
    job.feed_status = lambda: "late"
    assert job.range_cone()["reason"] == "unavailable" and chart.calls == []
    # The feed is lost while the candles are being read.
    states = iter(["ok", "stale"])
    job.feed_status = lambda: next(states)
    answer = job.range_cone()
    assert not answer["available"] and answer["reason"] == "unavailable" and answer["points"] == []


def test_failed_cone_calculation_does_not_block_positions(tmp_path):
    job = service(tmp_path, daily_chart(), [T])
    with patch.object(rangecone, "forecast", side_effect=ValueError("bad range input")):
        assert job.range_cone()["reason"] == "unavailable" and job.range_cone()["points"] == []
        job.refresh()
    assert job.block("M30")["status"] == "ready"


def test_the_paper_worker_asks_for_no_daily_candle(tmp_path):
    chart = daily_chart()
    job = service(tmp_path, chart, [T])
    with patch.object(rangecone, "forecast", wraps=rangecone.forecast) as calc:
        job.refresh()
    assert "D1" not in chart.calls and calc.call_count == 0


def test_a_study_follows_a_correction_that_a_peer_has_committed(tmp_path):
    """Two servers share the file for a moment during a restart. The other one stored the corrected candle first, so
    this one's own batch changes nothing in the store; its study must follow it all the same."""
    chart, clock = Chart(), [T]
    first, second = (service(tmp_path, chart, clock) for _ in range(2))
    first.refresh()
    original = first.block("M30")["analysis"]
    chart.frames["M30"].loc[329, "close"] += .25
    second.refresh()
    first._next.clear()  # re-read the same close, as on recovery
    clock[0] += 1
    first.refresh()
    corrected = first.block("M30")
    assert corrected["analysis"] == second.block("M30")["analysis"] != original
    assert corrected["analysis"]["ema"][-1]["time"] == original["ema"][-1]["time"]


def test_range_cone_route_requires_login_and_answers_daily_candles_only(site):  # noqa: F811
    app = site()
    assert app.visitor().get("/api/range-cone?tf=D1").status_code == 401
    member = app.member()
    response = member.get("/api/range-cone?tf=D1")
    assert response.status_code == 200
    body = response.json()
    assert not body["available"] and body["points"] == body["targets"] == []
    assert body["feed"] == {"source": "fake", "symbol": "XAUTEST", "timeframe": "D1"}
    assert (body["timeframe"], body["horizon_steps"], body["horizon_seconds"]) == ("D1", 7, 7 * DAY)
    for tf in (*(tf for tf in candles.CHART_TIMEFRAMES if tf != "D1"), "invalid", "d1", ""):
        assert member.get(f"/api/range-cone?tf={tf}").status_code == 422, tf
    assert member.get("/api/range-cone").status_code == 422
    with patch.object(app.app.state.chart, "timeframes", return_value=["M15", "H1"]):
        assert member.get("/api/range-cone?tf=D1").status_code == 422


@pytest.mark.parametrize("path", ["/api/vol-cone", "/api/vol-cone-daily", "/api/vol-cone-now"])
def test_the_removed_cones_have_no_route(site, path):  # noqa: F811
    assert site().member().get(path).status_code == 404
