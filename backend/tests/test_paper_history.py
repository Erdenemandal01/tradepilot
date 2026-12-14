"""The bot's filled paper entries have a separate history from chart signals and replays."""

import pytest

from backend.app.core import simulate as sim
from backend.tests.test_multiframe import T
from backend.tests.test_selective_positions import strict_service
from backend.tests.test_web import site  # noqa: F401 - authenticated app fixture


@pytest.mark.parametrize(("exit_side", "accuracy"), [("tp", 1), ("sl", 0), ("uncertain", None)])
def test_one_selected_trade_updates_in_place_at_fill_and_exit_and_survives_restart(tmp_path, exit_side, accuracy):
    clock, notifications = [T], []
    job = strict_service(tmp_path, clock, notifications.append)
    with job._transaction() as db:
        job._save_checkpoint(db, {"at": T-60, "active": None, "episodes": {}})
    job.refresh()
    (plan,) = notifications
    assert job.paper_history()["rows"] == []  # admitted, but still pending

    def minute(low, high):
        bars = job.chart.frames["M1"]
        bars.loc[len(bars)] = {"time": clock[0], "open": fill, "high": high, "low": low,
                               "close": fill, "closed": True}
        clock[0] += 60
        job.refresh()

    fill = (plan["entry"] + plan["zone_high"]) / 2
    assert fill != plan["entry"]
    minute(fill - .01, fill + .01)
    view = job.paper_history()
    assert view["stats"]["open"] == 1 and view["stats"]["accuracy"] is None
    (trade,) = view["rows"]
    stop, target = fill - plan["sl_distance"], fill + plan["tp_distance"]
    assert trade == {
        "id": plan["id"], "side": "BUY", "timeframe": "M1", "signal_time": T,
        "fill_time": T, "fill_price": fill, "stop_loss": stop, "take_profit": target,
        "result": "open", "exit_time": None, "exit_price": None,
    }
    minute(stop if exit_side != "tp" else fill, target if exit_side != "sl" else fill)
    settled = job.paper_history()
    assert settled["stats"]["total"] == settled["stats"][exit_side] == 1
    assert settled["stats"]["accuracy"] == accuracy
    (trade,) = settled["rows"]
    assert trade["id"] == plan["id"] and trade["result"] == exit_side
    assert trade["exit_price"] == {"tp": target, "sl": stop, "uncertain": None}[exit_side]
    other_worker = strict_service(tmp_path, clock, notifications.append)
    assert other_worker.paper_history() == settled and len(notifications) == 1
    clock[0] -= 1  # an outcome on a minute that has not closed yet must not leak
    assert other_worker.paper_history()["stats"]["scored"] == 0


def _position(at, tf, state, reason=None, *, filled=True):
    key = f"mt1-{tf}-SELL-{at}"
    outcome = sim.SimResult(
        key, "SELL", at, at+300, state,
        fill_price=100. if filled else None, fill_time=at if filled else None,
        stop_loss=101. if filled else None, take_profit=98. if filled else None,
        exit_reason=reason, exit_time=at+60 if reason else None,
        exit_price={"tp": 98., "sl": 101., "time": 99.}.get(reason),
    )
    return {"id": key, "timeframe": tf, "signal_time": at, "side": "SELL", "origin": "live",
            "selective_qualified": True, "outcome": outcome.to_dict()}


def test_only_live_qualified_fills_for_this_feed_count_across_intervals_and_pages(site):
    app = site(selective_only=True)
    job = app.app.state.timeframe_positions
    at = int(job.now()) // 1800 * 1800 - 1800
    tp = _position(at-9000, "M30", sim.WIN, "tp")
    with job._transaction() as db:
        job._save_rows(db, [
            tp, tp,  # retry of the same committed selection
            _position(at-7200, "M5", sim.LOSS, "sl"),
            _position(at-5400, "M15", sim.WIN, "tp"),
            _position(at-3600, "M1", sim.WIN, "time"),
            _position(at-1800, "M5", sim.UNCERTAIN),
            _position(at, "M1", sim.OPEN),
            _position(at-240, "M1", sim.NO_ENTRY, filled=False),
            _position(at-180, "M1", sim.UNCERTAIN, filled=False),
            _position(at-120, "M1", sim.PENDING_ENTRY, filled=False),
            dict(_position(at-300, "M1", sim.WIN, "tp"), origin="replay"),
            dict(_position(at-360, "M1", sim.WIN, "tp"), selective_qualified=False),
            _position(at-18000, "H1", sim.WIN, "tp"),
        ])
        job._save_signals(db, [{"timeframe": "M1", "side": "SELL", "signal_time": at-60}])
        for source, symbol in [("elsewhere", job.feed[1]), (job.feed[0], "OTHER")]:
            db.execute("INSERT INTO positions SELECT ?,?,tf,signal_time,id,body FROM positions "
                       "WHERE source=? AND symbol=? AND tf='M30'", (source, symbol, *job.feed))

    client = app.member()
    expected = {"total": 6, "tp": 2, "sl": 1, "scored": 3, "accuracy": 2/3,
                "open": 1, "other": 1, "uncertain": 1}
    params, trades = {"limit": 2}, []
    for _ in range(3):
        page = client.get("/api/paper-history", params=params).json()
        assert (page["source"], page["symbol"]) == job.feed and page["selective_only"]
        assert page["stats"] == expected
        trades.extend(page["rows"])
        params["before"] = page["next_before"]
    assert params["before"] is None
    assert [row["result"] for row in trades] == ["open", "uncertain", "other", "tp", "sl", "tp"]
    assert [row["signal_time"] for row in trades] == [at-i*1800 for i in range(6)]


def test_route_requires_auth_validates_pages_and_distinguishes_empty_from_unavailable(site):
    app = site()
    route = "/api/paper-history"
    assert app.visitor().get(route).status_code == 401
    client = app.member()
    empty = client.get(route).json()
    assert empty["rows"] == [] and empty["next_before"] is None
    assert empty["stats"]["total"] == 0 and empty["stats"]["accuracy"] is None
    for limit in (0, 201):
        assert client.get(route, params={"limit": limit}).status_code == 422
    assert client.get(route, params={"before": "invalid"}).status_code == 400
    path = app.app.state.timeframe_positions.path
    assert not path.exists()
    path.write_bytes(b"broken database")
    assert client.get(route).status_code == 503
