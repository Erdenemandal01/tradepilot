"""Per-timeframe rule parity and minute-by-minute shared position admission."""

import numpy as np
import pandas as pd
import pytest

from backend.app.core import multiframe as mt
from backend.app.core import signal as sg
from backend.app.core import simulate as sim
from backend.scripts import compare_timeframe_stops as study


T = 1_797_897_600  # fixed UTC H4 boundary


def prices(tf, count, end=T):
    step = sg.params_for(tf).timeframe_seconds
    x = np.arange(count, dtype=float)
    close = 100 + 0.02*x + 2*np.sin(x/3)
    return pd.DataFrame({"time": np.arange(end-count*step, end, step), "open": close,
                         "low": close-.5, "high": close+.5, "close": close, "closed": True})


@pytest.mark.parametrize("tf", mt.TIMEFRAMES)
def test_actual_rule_on_each_timeframe_matches_signal_evaluate_and_never_uses_forming_data(tf):
    step = sg.params_for(tf).timeframe_seconds
    bars = prices(tf, 341, end=T+step)
    bars.loc[len(bars)-1, "closed"] = False
    expected = sg.evaluate(bars, sg.params_for(tf))
    prepared = mt.prepare({tf: bars}, now=T+step-1)[tf]
    answer = prepared.summary(T+step-1, points=2)
    assert answer["ready"] and (answer["as_of"], answer["side"], answer["score"]) == (T, expected.signal, expected.score)
    assert answer["conditions"] == expected.to_dict()["conditions"]
    assert answer["ema"][-1] == {"time": T-step, "ema20": expected.indicators["ema_fast"],
                                "ema50": expected.indicators["ema_mid"]}
    assert len(answer["ema"]) == 2
    assert prepared.summary(T+step)["reason"] == "stale"


def test_gap_resets_warmup_and_ema_series_starts_in_the_new_run():
    bars = prices("H1", 450).drop(index=210)
    last = mt.prepare({"H1": bars}, now=T)["H1"].summary(T, points=500)
    assert not last["ready"] and last["score"] is None and last["reason"] == "insufficient_bars"
    assert last["ema"][0]["time"] >= bars.loc[211, "time"]


@pytest.mark.parametrize("tf", ["H1", "H4"])
def test_trend_events_require_five_votes_on_a_closed_warm_native_bar(tf, monkeypatch):
    step = sg.params_for(tf).timeframe_seconds
    bars = prices(tf, 311, end=T+step)
    bars.loc[310, "closed"] = False
    frame = mt.prepare({tf: bars}, now=T+step)[tf]
    first = int(frame.table.index[299])
    assert frame.table["score"].iloc[:299].isna().all()
    frame.table.loc[first:, "score"] = [5, 5, 5, 5, 4, -5, -5, -3, -5, 5, 5]
    # A closed-market candle interrupts the episode; a 4/5 or 3/5 candle cannot start one.
    monkeypatch.setattr(mt, "market_closed", lambda at: at == first+step)
    got = frame.trend_signals(limit=20)
    assert [(e["signal_time"], e["side"]) for e in got] == [
        (first+9*step, "BUY"), (first+8*step, "SELL"), (first+5*step, "SELL"),
        (first+2*step, "BUY"), (first, "BUY"),
    ]
    assert all(e["origin"] == "trend" and e["timeframe"] == tf and
               e["candle_time"] == e["signal_time"] - step for e in got)
    assert frame.trend_signals(limit=2) == got[:2]


def forced_frames(minutes=8):
    # A deterministic admission/settlement fixture. The separate parity test exercises the real indicators.
    frames = {tf: prices(tf, 305, end=T) for tf in mt.TIMEFRAMES}
    for tf in mt.ENTRY_TIMEFRAMES:
        step = sg.params_for(tf).timeframe_seconds
        count = minutes * 60 // step
        if count:
            frames[tf] = pd.concat([frames[tf], prices(tf, count, end=T+count*step)], ignore_index=True)
    frames["M1"].loc[:, ["open", "high", "low", "close"]] = [100., 100.2, 99.8, 100.]
    prepared = mt.prepare(frames, now=T+minutes*60)
    for tf, scored in prepared.items():
        scored.table["score"] = np.nan
        scored.table.loc[T:, ["atr", "close"]] = [1.,100.]
        if tf in mt.CONTEXT_TIMEFRAMES:
            scored.table.loc[T:, "score"] = 3
    return prepared


def test_shared_slot_priority_skips_busy_episodes_and_resumes_from_checkpoint(monkeypatch):
    monkeypatch.setattr(mt, "market_closed", lambda t: False)
    data = forced_frames()
    for tf in mt.ENTRY_TIMEFRAMES:
        data[tf].table.loc[T, "score"] = 5
    data["M1"].table.loc[T+60:T+120, "score"] = 5
    data["M1"].table.loc[T+180, "score"] = 4
    data["M1"].table.loc[T+240, "score"] = 5
    data["M1"].table.loc[T+180, ["high", "close"]] = [103.,102.5]
    signals = []
    early, check = mt.replay(data, now=T+60, on_signal=signals.append)
    assert [(r["timeframe"], r["outcome"]["state"]) for r in early] == [("M30",sim.OPEN)]
    assert early[0]["expires_at"] == T+3600
    assert signals == [{"timeframe": tf, "side": "BUY", "signal_time": T,
                        "candle_time": T - data[tf].step} for tf in reversed(mt.ENTRY_TIMEFRAMES)]
    next_rows, check = mt.replay(data, now=T+240, checkpoint=check, on_signal=signals.append)
    assert [(r["timeframe"], r["outcome"]["state"]) for r in next_rows] == [("M30",sim.WIN),("M1",sim.PENDING_ENTRY)]
    assert next_rows[0]["outcome"]["exit_time"] == T+120
    assert signals[4:] == [{"timeframe": "M1", "side": "BUY", "signal_time": T+240, "candle_time": T+180}]
    same, again = mt.replay(data, now=T+240, checkpoint=check, on_signal=signals.append)
    assert same == [] and again == check
    assert len(signals) == 5


def test_busy_position_records_opposite_signal_only_after_all_entry_gates_pass(monkeypatch):
    monkeypatch.setattr(mt, "market_closed", lambda t: False)
    data = forced_frames()
    data["M1"].table.loc[T:T+240, "score"] = -5
    for tf in mt.CONTEXT_TIMEFRAMES:
        data[tf].table.at[T, "score"] = -3
    data["M1"].table.loc[T+120:T+180, "score"] = 0
    active = {"id": "prior", "side": "BUY", "signal_time": T-60, "expires_at": T+60,
              "entry": 100., "zone_low": 99., "zone_high": 101., "sl_distance": 10., "tp_distance": 10.,
              "outcome": sim.SimResult("prior", "BUY", T-60, T+60, sim.OPEN, fill_price=100.,
                                       fill_time=T-60, stop_loss=90., take_profit=110.).to_dict()}
    signals = []
    _, checkpoint = mt.replay(data, now=T+240, checkpoint={"at": T-60, "active": active},
                              can_enter=lambda t: t != T, on_signal=signals.append)
    assert checkpoint["active"]["id"] == active["id"]
    assert signals == [
        {"timeframe": "M1", "side": "SELL", "signal_time": T+60, "candle_time": T},
        {"timeframe": "M1", "side": "SELL", "signal_time": T+240, "candle_time": T+180},
    ]


def test_conflicting_or_stale_higher_frame_blocks_and_future_close_does_not_rescue_it(monkeypatch):
    monkeypatch.setattr(mt, "market_closed", lambda t: False)
    data = forced_frames()
    signals = []
    data["M1"].table.loc[T, "score"] = 5
    data["H4"].table.loc[T,"score"] = -3
    assert mt.replay(data, now=T, on_signal=signals.append)[0] == []
    data["H4"].table.loc[T,"score"] = np.nan
    assert mt.replay(data, now=T, on_signal=signals.append)[0] == []
    for tf in mt.CONTEXT_TIMEFRAMES:
        data[tf].table.loc[T, "score"] = 0
    assert mt.replay(data, now=T, on_signal=signals.append)[0] == []
    data["H4"].table.loc[T, "score"] = 3
    assert mt.replay(data, now=T, can_enter=lambda t: False, on_signal=signals.append)[0] == []
    data["M1"].table.at[T, "atr"] = 0.
    assert mt.replay(data, now=T, on_signal=signals.append)[0] == []
    data["M1"].table.at[T, "atr"] = 1.
    monkeypatch.setattr(mt, "market_closed", lambda t: True)
    assert mt.replay(data, now=T, on_signal=signals.append)[0] == []
    assert not signals


@pytest.mark.parametrize("side,sign", [("BUY", 1), ("SELL", -1)])
def test_m30_requires_an_independent_higher_vote_and_uses_its_own_closed_candle(monkeypatch, side, sign):
    monkeypatch.setattr(mt, "market_closed", lambda t: False)
    frames = forced_frames()
    frames["M30"].table.at[T, "score"] = 5 * sign
    frames["H1"].table.at[T, "score"] = 0
    for h4 in (0, -3 * sign, np.nan):
        frames["H4"].table.at[T, "score"] = h4
        assert not mt.replay(frames, now=T, checkpoint={"at": T - 60})[0]
    frames["H4"].table.at[T, "score"] = 3 * sign
    (trade,), _ = mt.replay(frames, now=T + 60, checkpoint={"at": T - 60})
    assert trade["timeframe"] == "M30" and trade["side"] == side
    assert trade["context_scores"] == {"H1": 0, "H4": 3 * sign}
    assert trade["candle_time"] == T - 1800 and trade["expires_at"] == T + 3600
    assert trade["outcome"]["state"] == sim.OPEN
    fill = trade["outcome"]["fill_price"]
    assert trade["outcome"]["stop_loss"] == pytest.approx(fill - sign * 1.5 * trade["atr"])


def test_historical_three_interval_replay_still_uses_m30_as_context(monkeypatch):
    monkeypatch.setattr(mt, "market_closed", lambda t: False)
    frames = forced_frames()
    original_intervals = ("M1", "M5", "M15")
    for tf in original_intervals:
        frames[tf].table.at[T, "score"] = 5
    frames["H1"].table.at[T, "score"] = 3
    frames["H4"].table.at[T, "score"] = 0
    frames["M30"].table.at[T, "score"] = -5
    assert not mt.replay(frames, now=T, checkpoint={"at": T-60}, entry_timeframes=original_intervals)[0]
    frames["M30"].table.at[T, "score"] = 5
    (trade,), _ = mt.replay(frames, now=T, checkpoint={"at": T-60}, entry_timeframes=original_intervals)
    assert trade["timeframe"] == "M15" and trade["context_scores"] == {"M30": 5, "H1": 3, "H4": 0}


def test_adopted_m15_keeps_its_real_fill_and_id_and_blocks_the_first_m1_setup(monkeypatch):
    monkeypatch.setattr(mt, "market_closed", lambda t: False)
    data = forced_frames()
    data["M1"].table.loc[T+60, "score"] = 5
    row = {"id":"r1-BUY-old", "side":"BUY", "signal_time":T-900, "expires_at":T+900,
           "entry":100., "zone_low":99., "zone_high":101., "sl_distance":3., "tp_distance":4.,
           "outcome":{"state":"open", "fill_time":T-900, "fill_price":99.5, "stop_loss":96.5,
                      "take_profit":103.5, "updated_at":T, "costs":.3}}
    saved = mt.bootstrap_legacy(row, T)
    updates, saved = mt.replay(data, now=T+60, checkpoint=saved, cost_usd=.3)
    assert updates == [] and saved["active"]["id"] == row["id"]
    data["M1"].table.loc[T+120, "high"] = 104.
    (closed,), saved = mt.replay(data, now=T+120, checkpoint=saved, cost_usd=.3)
    assert saved["active"] is None
    assert (closed["id"],closed["outcome"]["fill_price"],closed["outcome"]["exit_price"]) == (row["id"],99.5,103.5)


def test_minute_gap_cannot_manufacture_a_win_and_clear_slot_without_proof():
    signal = sim.SimSignal("BUY", T,100,99,101,3,4,T+120,"a")
    pending = sim.SimResult("a","BUY",T,T+120,sim.PENDING_ENTRY)
    unclear, released = sim.advance_minute(signal,pending,(T+60,100,100.5,99.5,100),sim.Costs(),missing_at=T)
    assert not released and unclear.state == sim.UNCERTAIN and unclear.fill_price is None
    held, released = sim.advance_minute(signal,unclear,(T+120,100,104.5,99.5,100),sim.Costs())
    assert not released
    held, released = sim.advance_minute(signal,held,(T+180,100,105,99.5,100),sim.Costs())
    assert released and held.net_r is None and held.exit_reason is None


def test_same_minute_double_touch_releases_without_guessing_which_barrier_won():
    signal = sim.SimSignal("SELL", T,100,99,101,3,4,T+120,"a")
    pending = sim.SimResult("a","SELL",T,T+120,sim.PENDING_ENTRY)
    tie, released = sim.advance_minute(signal,pending,(T,100,105,95,100),sim.Costs())
    assert released and tie.fill_price == 100 and tie.state == sim.UNCERTAIN and tie.net_r is None


@pytest.mark.parametrize("side,extreme,pivot_price", [("BUY", "low", 98.2), ("SELL", "high", 101.8)])
def test_swing_stop_can_only_use_confirmed_pivot_and_is_bounded(side, extreme, pivot_price):
    frame = forced_frames()["M1"]
    frame.table.loc[:, ["high", "low", "open", "close"]] = [100.25,99.75,100,100]
    frame.table.at[T-120, extreme] = pivot_price
    assert mt._stop(frame,T-60,side,100.,1.,1.5,mt.SWING_STOP) == (1.5,mt.ATR_STOP,None)
    distance, basis, pivot = mt._stop(frame,T,side,100.,1.,1.5,mt.SWING_STOP)
    assert basis == mt.SWING_STOP and distance == pytest.approx(1.95)
    assert pivot == {"time":T-180,"confirmed_at":T,"price":pivot_price}
    frame.table.at[T-120, extreme] = 95. if side == "BUY" else 105.
    assert mt._stop(frame,T,side,100.,1.,1.5,mt.SWING_STOP)[0] == 2.
    frame.table.at[T-120, extreme] = 99.7 if side == "BUY" else 100.3
    assert mt._stop(frame,T,side,100.,1.,1.5,mt.SWING_STOP)[0] == 1.
    wrong_side = 99.6 if side == "BUY" else 100.4
    assert mt._stop(frame,T,side,wrong_side,1.,1.5,mt.SWING_STOP) == (1.5,mt.ATR_STOP,None)


def test_structure_changes_stop_only_and_applies_its_distance_to_observed_fill(monkeypatch):
    monkeypatch.setattr(mt, "market_closed", lambda t: False)
    data = forced_frames()
    table = data["M1"].table
    table.loc[:, ["open", "high", "low", "close"]] = [100.,100.25,99.75,100.]
    table.at[T-120, "low"] = 98.2
    table.at[T, "score"] = 5
    table.loc[T+60, ["open","low","close"]] = [100.1,98.5,100.1]
    table.loc[T+120, ["high","close"]] = [103.,102.5]
    (base,), _ = mt.replay(data, now=T+120, stop_policy=mt.ATR_STOP, cost_usd=.3)
    (swing,), _ = mt.replay(data, now=T+120, stop_policy=mt.SWING_STOP, cost_usd=.3)
    assert base["id"] == swing["id"] and base["tp"] == swing["tp"] == 102
    assert [r["outcome"]["fill_price"] for r in (base,swing)] == [100.1,100.1]
    assert base["stop_basis"] == mt.ATR_STOP and swing["stop_basis"] == mt.SWING_STOP
    assert base["outcome"]["exit_reason"] == sim.EXIT_SL and swing["outcome"]["exit_reason"] == sim.EXIT_TP
    assert swing["outcome"]["stop_loss"] == pytest.approx(100.1-1.95)
    assert swing["outcome"]["net_r"] == pytest.approx((2-.3)/1.95)
    # The selected entry timeframe draws the same structural SL shown in its admitted plan.
    snapshot = data["M1"].summary(T)
    assert snapshot["stop_pivot"] == swing["stop_pivot"] and snapshot["levels"]["stop_loss"] == swing["sl"]


@pytest.mark.parametrize("tf,expected_basis,expected_sl", [
    ("M1", mt.SWING_STOP, 98.05),
    ("M5", mt.SWING_STOP, 98.05),
    ("M15", mt.ATR_STOP, 98.5),
    ("M30", mt.ATR_STOP, 98.5),
])
def test_default_stop_matches_chart_and_paper_entry_for_each_timeframe(monkeypatch, tf, expected_basis, expected_sl):
    monkeypatch.setattr(mt, "market_closed", lambda t: False)
    frames = forced_frames()
    frame = frames[tf]
    frame.table.loc[:, ["open", "high", "low", "close"]] = [100., 100.25, 99.75, 100.]
    frame.table.at[T - 2 * frame.step, "low"] = 98.2
    frame.table.at[T, "score"] = 5

    (trade,), _ = mt.replay(frames, now=T, checkpoint={"at": T - 60})
    chart = frame.summary(T)
    assert trade["stop_basis"] == chart["stop_basis"] == expected_basis
    assert trade["sl"] == chart["levels"]["stop_loss"] == pytest.approx(expected_sl)
    assert trade["stop_pivot"] == chart["stop_pivot"]
    assert (trade["stop_pivot"] is None) == (expected_basis == mt.ATR_STOP)


def test_existing_m15_swing_stop_survives_switch_to_timeframe_default(monkeypatch):
    monkeypatch.setattr(mt, "market_closed", lambda t: False)
    frames = forced_frames()
    m15 = frames["M15"].table
    m15.loc[:, ["open", "high", "low", "close"]] = [100., 100.25, 99.75, 100.]
    m15.at[T - 1800, "low"] = 98.2
    m15.at[T, "score"] = 5
    (original,), checkpoint = mt.replay(frames, now=T, checkpoint={"at": T - 60}, stop_policy=mt.SWING_STOP)
    assert original["stop_basis"] == mt.SWING_STOP

    # The next minute reaches the new ATR stop (98.5), but the pending plan already reserved 98.05.
    frames["M1"].table.at[T + 60, "low"] = 98.3
    (filled,), checkpoint = mt.replay(frames, now=T + 60, checkpoint=checkpoint)
    assert filled["outcome"]["state"] == sim.OPEN
    assert filled["outcome"]["stop_loss"] == pytest.approx(98.05)
    assert filled["outcome"]["take_profit"] == original["tp"]
    frames["M1"].table.at[T + 120, "low"] = 98.3
    updates, checkpoint = mt.replay(frames, now=T + 120, checkpoint=checkpoint)
    assert not updates and checkpoint["active"]["id"] == original["id"]


def test_report_counts_price_exits_even_when_cost_turns_a_small_target_into_a_net_loss():
    def trade(state, reason, exit_at, net):
        return {"stop_basis": mt.SWING_STOP, "outcome": {"state": state, "exit_reason": reason,
                                                        "exit_time": exit_at, "net_r": net}}

    rows = [trade(sim.LOSS, "sl", 5, -1.05), trade(sim.LOSS, "tp", 3, -.1),
            trade(sim.UNCERTAIN, None, None, None), trade(sim.PENDING_ENTRY, None, None, None)]
    measured = study.metrics(rows)
    assert (measured["accepted"], measured["resolved"], measured["tp"], measured["sl"]) == (4, 2, 1, 1)
    assert measured["sl_share"] == .5 and measured["mean_net_r"] == pytest.approx(-.575)
    assert measured["max_drawdown_r"] == pytest.approx(1.15)
    assert measured["uncertain"] == measured["pending_entry"] == 1


def test_the_study_and_paper_entries_use_the_live_filters_calendar() -> None:
    # 2026-12-17: the same rule as the live filter (gold's hours, US summer time, holidays), so a paper or selective
    # entry is never reserved while the announcements refuse it, nor refused while they would send it.
    from backend.app.core import sessions

    assert mt.market_closed is sessions.calendar_closed
