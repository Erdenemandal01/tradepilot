"""The paper admission gate and notification use the same freshly assessed chart episode."""

import json
from types import SimpleNamespace

import pytest

from backend.app.core import multiframe, simulate
from backend.app.timeframe_positions import TimeframePositions
from backend.tests.test_multiframe import T, forced_frames
from backend.tests.test_selective_model import model_artifact
from backend.tests.test_timeframe_positions import Chart


def strict_service(tmp_path, clock, notify, passing=True, source="binance", *, reversal=False):
    path = tmp_path / "model.json"
    path.write_text(json.dumps(model_artifact(passing)), encoding="utf-8")
    chart = Chart()
    if not reversal:
        # The shared fixture ends with a doji after a retreat, despite a 5/5 BUY study.
        # Here a bullish bar closes past the prior and four-bars-ago closes within 1 ATR of EMA20.
        bars = chart.frames["M1"]
        bars["high"] += .5
        bars["low"] -= .5
        bars.loc[bars.index[-1], ["open", "high", "low", "close"]] = [107.73, 109., 107.4, 108.7]
    return TimeframePositions(chart, lambda: clock[0], tmp_path / "signals.db", (source, "XAUUSDT"),
                              cost_usd=.30, news=SimpleNamespace(enforced=False), feed_status=lambda: "ok",
                              model_path=path, selective_only=True, on_selected=notify)


@pytest.mark.parametrize(("passing", "source", "status"),
                         [(True, "binance", "selected"), (False, "binance", "unverified"),
                          (True, "other", "unavailable")])
def test_model_gates_actual_signals_positions_and_notifications(tmp_path, passing, source, status):
    clock, sent = [T], []
    job = strict_service(tmp_path, clock, sent.append, passing, source)
    with job._transaction() as db:
        job._save_checkpoint(db, {"at": T-60, "active": None, "episodes": {}})
    job.refresh()
    view = job.block("M1")
    assert view["signals"][0]["signal_time"] == T and view["selective_only"]
    result = view["selection"]
    assert result["required"] and result["status"] == status
    if status != "selected":
        assert result["selected_signal"] is None and view["current"] is None and not sent
        return
    assert result["selected_signal"] == {"timeframe": "M1", "side": "BUY", "signal_time": T}
    assert result["assessed"] == 200 and result["selected"] == result["scored"] == result["correct"] == 100
    assert view["current"]["timeframe"] == "M1" and view["rows"][0]["selective_qualified"]
    assert [r["id"] for r in sent] == [view["rows"][0]["id"]]
    assert not job.block("H1")["selection"]["selected_signal"]
    job.refresh()
    # A second worker cannot admit and publish the transaction's already-consumed close.
    strict_service(tmp_path, clock, sent.append).refresh()
    assert len(sent) == 1
    job.feed_status = lambda: "down"
    assert job.block("M1")["selection"]["selected_signal"] is None
    job.feed_status = lambda: "ok"
    clock[0] -= 1
    assert job.block("M1")["selection"]["selected_signal"] is None
    clock[0] += 61
    assert job.block("M1")["selection"]["selected_signal"] is None


def test_strict_restart_never_admits_pre_start_raw_episodes(tmp_path):
    sent = []
    job = strict_service(tmp_path, [T+2], sent.append)
    job.refresh()
    assert job.block("M1")["signals"] and job.block("M1")["current"] is None
    assert not job.block("M1")["selection"]["selected_signal"] and not sent


def test_reversal_preserves_raw_study_but_suppresses_entry_and_delivery(tmp_path):
    sent = []
    job = strict_service(tmp_path, [T], sent.append, reversal=True)
    with job._transaction() as db:
        job._save_checkpoint(db, {"at": T-60, "active": None, "episodes": {}})
    job.refresh()
    view = job.block("M1")
    assert view["signals"][0]["side"] == "BUY"
    assert view["selection"]["status"] == "waiting"
    assert view["selection"]["selected_signal"] is None
    assert view["current"] is None and not view["rows"] and not sent


@pytest.mark.parametrize("fill_before_cutover", [True, False])
def test_basic_plan_filled_before_cutover_survives_and_unfilled_plan_is_retired(fill_before_cutover):
    data = forced_frames(minutes=4)
    active = {"id": "prior", "timeframe": "M1", "side": "BUY", "signal_time": T-60, "expires_at": T+180,
              "entry": 100., "zone_low": 99.9, "zone_high": 100.1, "sl_distance": 5., "tp_distance": 5.,
              "outcome": simulate.SimResult("prior", "BUY", T-60, T+180, simulate.PENDING_ENTRY).to_dict()}
    if not fill_before_cutover:
        data["M1"].table.loc[T, ["open", "high", "low", "close"]] = [102., 102., 102., 102.]
    rows, check = multiframe.replay(data, now=T+60, checkpoint={"at": T-60, "active": active, "episodes": {}},
                                   selective_since=T, qualify_entry=lambda *_: False)
    (row,) = rows
    if fill_before_cutover:
        assert row["outcome"]["state"] == simulate.OPEN and row["outcome"]["fill_time"] == T-60
        assert check["active"]["id"] == "prior"
    else:
        assert row["outcome"]["state"] == simulate.NO_ENTRY and row["entry_suppressed_reason"] == "selective_only"
        assert check["active"] is None
