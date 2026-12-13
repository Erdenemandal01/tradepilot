"""Durable per-feed studies, asynchronous candle publication, and access via the web app."""

import sqlite3
from types import SimpleNamespace
from unittest.mock import patch

from backend.app.chart import ChartUnavailable
from backend.app.core import filters, multiframe as mt
from backend.app.core.candles import timeframe_seconds
from backend.app.timeframe_positions import TimeframePositions
from backend.tests.test_multiframe import T, prices
from backend.tests.test_web import site  # noqa: F401 - shared login/site fixture


class Chart:
    def __init__(self):
        self.frames = {tf: prices(tf, 330) for tf in mt.TIMEFRAMES}
        self.failed = set()
        self.calls = []

    def timeframes(self):
        return list(self.frames)

    def candles(self, tf, limit):
        self.calls.append(tf)
        if tf in self.failed:
            raise ChartUnavailable(3)
        return {"bars": self.frames[tf].tail(limit).to_dict("records"), "partial_first": False}


def service(tmp_path, chart, clock, symbol="TEST"):
    return TimeframePositions(
        chart, lambda: clock[0], tmp_path / "signals.db", ("example", symbol), cost_usd=.30,
        news=SimpleNamespace(enforced=False), feed_status=lambda: "ok",
    )


def test_selected_study_uses_its_own_closes_and_waits_for_boundary_context(tmp_path):
    clock, chart = [T + 2], Chart()
    job = service(tmp_path, chart, clock)
    chart.frames["H4"].loc[329, "closed"] = False
    job.refresh()
    answer = job.block("M5")
    assert answer["observed_at"] == T - 60
    assert answer["feed"] == {"source": "example", "symbol": "TEST", "timeframe": "M5"}
    assert answer["entry_timeframes"] == ["M1", "M5", "M15", "M30"]
    assert [s["timeframe"] for s in answer["overview"]] == ["M1", "M5", "M15", "M30", "H1", "H4"]
    assert answer["analysis"]["ema"][-1]["time"] == T - 300
    assert not job.block("H4")["analysis"]["ready"]
    with sqlite3.connect(job.path) as db:
        assert db.execute("SELECT max(time) FROM candles WHERE tf='H4'").fetchone() == (T-2*14400,)
    chart.calls.clear()
    clock[0] += 4
    chart.frames["H4"].loc[329, "closed"] = True
    job.refresh()
    assert chart.calls == ["H4"]
    for tf in mt.TIMEFRAMES:
        answer = job.block(tf)
        assert answer["observed_at"] == T
        assert answer["status"] == "ready" and answer["analysis"]["ready"]
        assert answer["analysis"]["ema"][-1]["time"] == T - timeframe_seconds(tf)
        assert len(answer["analysis"]["conditions"]) == 5
        if tf in ("H1", "H4"):
            assert answer["rows"] == []
    clock[0] += 60
    assert job.block("M1")["status"] == "stale" and job.block("H4")["status"] == "ready"
    chart.failed.add("M1")
    job.refresh()
    assert job.block("M1")["status"] == "unavailable"


def test_initial_history_waits_for_a_temporarily_missing_entry_timeframe(tmp_path):
    clock, chart = [T + 1], Chart()
    chart.failed.add("M15")
    job = service(tmp_path, chart, clock)
    job.refresh()
    assert job.block("M1")["observed_at"] is None
    chart.failed.clear()
    clock[0] += 4
    job.refresh()
    assert job.block("M1")["observed_at"] == T


def test_new_entries_obey_live_feed_health_and_the_news_decision_known_at_each_close(tmp_path):
    job = service(tmp_path, Chart(), [T])
    job.feed_status = lambda: "not_started"
    assert not job._entry_gate(T, T-600)(T)
    checked = []

    def news_gate(at, *, live):
        checked.append((at, live))
        return filters.NewsGate(mode="enforce", unavailable=live, policy="hold")

    job.feed_status = lambda: "ok"
    job.news = SimpleNamespace(enforced=True, recorded=lambda since: {T-120: SimpleNamespace(blocks=True)},
                               gate=news_gate)
    allow = job._entry_gate(T, T-600)
    assert not allow(T-120) and allow(T-60) and not allow(T)
    assert checked == [(T-60, False), (T, True)]


def test_m30_position_enters_after_existing_three_timeframe_checkpoint_and_survives_restart(tmp_path):
    clock, chart = [T], Chart()
    job = service(tmp_path, chart, clock)
    with job._transaction() as db:
        job._save_checkpoint(db, {"at": T - 60, "active": None, "episodes": {"M1": "BUY"}})
    job.refresh()
    (plan,) = job.block("M30")["rows"]
    assert plan["timeframe"] == "M30" and plan["signal_time"] == T and plan["score"] == 5
    assert plan["stop_basis"] == mt.ATR_STOP and plan["context_scores"] == {"H1": 5, "H4": 5}
    assert all(job.block(tf)["rows"] == [] for tf in ("M1", "M5", "M15", "H1", "H4"))
    for tf in ("M5", "M15", "M30"):
        assert job.block(tf)["signals"] == [{"timeframe": tf, "side": "BUY", "signal_time": T,
                                             "candle_time": T - timeframe_seconds(tf)}]
    assert job.block("M1")["signals"] == []
    assert all(job.block(tf)["signals"][0]["origin"] == "trend" for tf in ("H1", "H4"))

    fill = plan["entry"]
    chart.frames["M1"].loc[330] = {"time": T, "open": fill, "low": fill-.01, "high": fill+.01,
                                   "close": fill, "closed": True}
    clock[0] += 60
    restarted = service(tmp_path, chart, clock)
    restarted.refresh()
    view = restarted.block("M30")
    (opened,) = view["rows"]
    assert opened["id"] == plan["id"] and opened["outcome"]["fill_price"] == fill
    assert view["current"] == {"timeframe": "M30", "side": "BUY", "state": "open"}
    assert opened["outcome"]["stop_loss"] == plan["sl"] and opened["outcome"]["take_profit"] == plan["tp"]
    for tf in ("M5", "M15", "M30"):
        assert restarted.block(tf)["signals"] == job.block(tf)["signals"]


def test_six_latest_signals_use_native_trend_history_even_without_minutes_and_survive_restart(tmp_path):
    clock, chart = [T], Chart()
    for tf in mt.ENTRY_TIMEFRAMES:
        chart.frames[tf] = chart.frames[tf].iloc[:0]
    job = service(tmp_path, chart, clock)
    job.refresh()
    initial = job.block("M1")
    assert initial["observed_at"] is None and initial["current"] is None
    latest = initial["latest_signals"]
    assert list(latest) == list(mt.TIMEFRAMES) and all(latest[tf] is None for tf in mt.ENTRY_TIMEFRAMES)
    for tf in ("H1", "H4"):
        view = job.block(tf)
        assert view["signals"] and view["signals"][0] == latest[tf]
        assert all(e["timeframe"] == tf and e["origin"] == "trend" for e in view["signals"])
        assert not view["rows"] and latest[tf]["signal_time"] <= view["analysis"]["as_of"]
    restarted = service(tmp_path, chart, clock)
    restarted.refresh()
    assert restarted.block("H4")["latest_signals"] == latest
    chart.failed.add("H1")
    clock[0] += 3600
    restarted.refresh()
    assert restarted.block("H1")["status"] == "unavailable" and restarted.block("H1")["latest_signals"] == latest
    del chart.frames["H4"]
    switched = service(tmp_path, chart, clock)
    switched.refresh()
    off = switched.block("H4")
    assert off["status"] == "unavailable" and off["signals"][0] == latest["H4"]
    assert off["analysis"]["as_of"] >= latest["H4"]["signal_time"]


def test_native_trend_history_survives_a_rolling_chart_window_without_a_false_first_signal(tmp_path):
    tf = "H1"
    step = timeframe_seconds(tf)
    history = prices(tf, 1701, end=T+step)
    expected = mt.prepare({tf: history}, now=T)[tf].trend_signals(limit=200)
    chart, clock = Chart(), [T]
    chart.frames[tf] = history.iloc[:-1]
    job = service(tmp_path, chart, clock)
    with job._transaction() as db:
        rows = history.iloc[:201][["time", "open", "high", "low", "close"]].itertuples(index=False, name=None)
        job._store_bars(db, {tf: list(rows)})
    job.refresh()
    assert expected and job.block(tf)["signals"] == expected
    chart.frames[tf] = history
    clock[0] += step
    job.refresh()
    signals = job.block(tf)["signals"]
    assert signals == mt.prepare({tf: history}, now=T+step)[tf].trend_signals(limit=200)
    assert [s for s in signals if s["signal_time"] <= T] == expected


def test_restarted_clock_behind_persisted_checkpoint_hides_future_snapshots(tmp_path):
    clock, chart = [T], Chart()
    job = service(tmp_path, chart, clock)
    with job._transaction() as db:
        job._save_checkpoint(db, {"at": T + 900, "active": None, "episodes": {}})
        job._save_signals(db, [{"timeframe": "M15", "side": "BUY", "signal_time": T+900}])
    job.refresh()
    answer = job.block("M15")
    assert answer["status"] == "unavailable" and answer["observed_at"] is None
    assert answer["signals"] == [] and answer["latest_signals"] == dict.fromkeys(mt.TIMEFRAMES)


def test_upgrade_seeds_only_proven_position_signals_in_decision_order(tmp_path):
    clock, chart = [T], Chart()
    job = service(tmp_path, chart, clock)
    def stored(prefix, side, offset, score):
        at = T - offset * 900
        return {"id": f"{prefix}-{side}-{at}", "timeframe": "M15", "side": side, "score": score,
                "signal_time": at, "candle_time": at-900}
    with job._transaction() as db:
        job._save_rows(db, [
            stored("mt1-M15", "SELL", 1, -5), stored("r1", "BUY", 2, 5),
            stored("r1", "SELL", 3, 5), stored("unverified", "BUY", 4, 5),
            {**stored("mt1-M15", "BUY", 5, 5), "candle_time": T},
        ])
        job._save_checkpoint(db, {"at": T, "active": None, "episodes": {}})
    job.refresh()
    expected = [
        {"timeframe": "M15", "side": "SELL", "signal_time": T-900, "candle_time": T-1800},
        {"timeframe": "M15", "side": "BUY", "signal_time": T-1800, "candle_time": T-2700, "origin": "legacy_m15"},
    ]
    assert job.block("M15")["signals"] == expected
    other = service(tmp_path, chart, clock, symbol="OTHER")
    with other._transaction() as db:
        other._save_checkpoint(db, {"at": T, "active": None, "episodes": {}})
    other.refresh()
    assert other.block("M15")["signals"] == []
    restarted = service(tmp_path, chart, clock)
    restarted.refresh()
    assert restarted.block("M15")["signals"] == expected


def old_trade():
    return {"id": "r1-BUY-prior", "side": "BUY", "score": 5, "signal_time": T-900, "expires_at": T+900,
           "entry": 100., "zone_low": 99., "zone_high": 101., "sl": 97., "tp": 104.,
           "sl_distance": 3., "tp_distance": 4., "outcome": {"state": "open", "fill_time": T-900,
           "fill_price": 99.5, "stop_loss": 96.5, "take_profit": 103.5, "costs": .3}}


def test_adoption_runs_once_per_feed_and_keeps_one_real_fill_over_restart(tmp_path):
    clock, chart = [T], Chart()
    job = service(tmp_path, chart, clock)
    row = old_trade()
    job.capture_legacy(lambda: (T, row))
    job.refresh()
    for tf in mt.TIMEFRAMES:
        assert job.block(tf)["current"] == {"timeframe": "M15", "side": "BUY", "state": "open"}
    assert job.block("M1")["rows"] == []
    assert [r["id"] for r in job.block("M15")["rows"]] == [row["id"]]

    restarted = service(tmp_path, chart, clock)
    restarted.capture_legacy(lambda: (_ for _ in ()).throw(AssertionError("already adopted")))
    clock[0] = T + 60
    chart.frames["M1"].loc[330, ["time", "open", "high", "low", "close", "closed"]] = [T, 100., 105., 99., 104., True]
    restarted.refresh()
    trade, = restarted.block("M15")["rows"]
    assert trade["source_symbol"] == "TEST" and trade["id"] == row["id"]
    assert trade["outcome"]["fill_price"] == 99.5
    assert trade["outcome"]["exit_reason"] == "tp"
    assert restarted.block("M15")["current"] is None
    other = service(tmp_path, Chart(), clock, symbol="OTHER")
    other.capture_legacy(lambda: None)
    other.refresh()
    assert row["id"] not in [r["id"] for r in other.block("M15")["rows"]]


def test_frozen_handoff_retries_store_and_uses_archived_minutes_older_than_the_chart_buffer(tmp_path):
    clock, chart = [T + 1600 * 60 + 17], Chart()
    job = service(tmp_path, chart, clock)
    with patch.object(job, "_transaction", side_effect=sqlite3.OperationalError("database is locked")):
        job.capture_legacy(lambda: (T, old_trade()))
    minutes = prices("M1", 1600, end=T + 1600 * 60)
    minutes.loc[:, ["open", "high", "low", "close"]] = [100., 101., 99., 100.]
    minutes.loc[3, "high"] = 104.
    chart.frames["M1"] = minutes
    # These older local minutes include the only exit. The source now returns its last 1500.
    with job._transaction() as db:
        bars = minutes[["time", "open", "high", "low", "close"]].itertuples(index=False, name=None)
        job._store_bars(db, {"M1": list(bars)})
    for _ in range(3):
        job.refresh()
    answer = job.block("M15")
    trade, = answer["rows"]
    assert trade["outcome"]["exit_reason"] == "tp" and trade["outcome"]["exit_time"] == T + 180
    assert answer["observed_at"] == T + 1600 * 60


def test_timeframe_api_is_protected_and_analysis_only_views_have_no_entries(site):
    s = site()
    route = "/api/timeframe-positions"
    assert s.visitor().get(route, params={"tf":"M5"}).status_code == 401
    member = s.member()
    assert member.get(route, params={"tf": "D1"}).status_code == 400
    assert member.get(route, params={"tf": "M15"}).json()["status"] == "warming_up"
    assert member.get(route, params={"tf": "M30"}).json()["entry_timeframes"] == ["M1", "M5", "M15", "M30"]
    answer = member.get(route, params={"tf": "H4"}).json()
    assert answer["rows"] == answer["signals"] == [] and answer["feed"]["timeframe"] == "H4"
    assert answer["latest_signals"] == dict.fromkeys(mt.TIMEFRAMES)
    assert len(answer["overview"]) == 6
