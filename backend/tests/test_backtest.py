"""Phase 4 backtest engine (core/backtest.py): the PLAN 6 rules."""

from __future__ import annotations

import math

import pandas as pd
import pytest

from backend.app.core import backtest as bt
from backend.app.core.signal import BUY, SELL

T0 = 1_768_298_400  # 2026-01-13 10:00 UTC, a Tuesday
STEP = 900


def frame(rows: list[tuple[float, float, float, float]], start: int = T0, step: int = STEP) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "time": [start + i * step for i in range(len(rows))],
            "open": [r[0] for r in rows],
            "high": [r[1] for r in rows],
            "low": [r[2] for r in rows],
            "close": [r[3] for r in rows],
        }
    )


def candles(rows, tradable=None, start: int = T0) -> bt.Candles:
    return bt.Candles.from_frame(frame(rows, start), tradable)


def fine(rows, start: int = T0) -> bt.Candles:
    return bt.Candles.from_frame(frame(rows, start, 60), seconds=60)


def sig(t: int = T0, side: str = BUY, entry: float = 100.0, sl: float = 3.0, tp: float = 4.0, half: float = 0.5, sid: str | None = None) -> bt.BtSignal:
    return bt.BtSignal(sid or f"{side}-{t}", side, t, entry, entry - half, entry + half, sl, tp)


FLAT = (100.0, 100.5, 99.5, 100.0)  # touches nothing of 97 / 104


# --- entry ------------------------------------------------------------------


def test_entry_is_the_open_of_the_candle_that_opens_at_the_decision_time() -> None:
    c = candles([(100.2, 100.4, 99.9, 100.1), (100.1, 104.5, 100.0, 104.2)])
    trade = bt.follow(sig(entry=99.0), c)
    assert isinstance(trade, bt.Trade)
    assert trade.fill_time == T0 and trade.fill_price == 100.2
    assert trade.stop_loss == pytest.approx(97.2) and trade.take_profit == pytest.approx(104.2)
    assert trade.outcome == bt.TP and trade.exit_time == T0 + STEP and trade.free_at == T0 + 2 * STEP


def test_nothing_before_the_decision_time_is_used() -> None:
    before = [(50.0, 200.0, 10.0, 60.0)] * 4  # wild candles that would hit every level
    after = [FLAT, (100.0, 104.5, 99.8, 104.0)]
    with_past = bt.follow(sig(T0), candles(before + after, start=T0 - 4 * STEP))
    without = bt.follow(sig(T0), candles(after))
    assert with_past == without
    assert isinstance(with_past, bt.Trade) and with_past.outcome == bt.TP


def test_changing_candles_after_a_time_changes_nothing_decided_before_it() -> None:
    rows = [FLAT, (100.0, 104.5, 99.8, 104.0), FLAT, FLAT, (100.0, 100.2, 96.0, 96.5), FLAT, FLAT, FLAT]
    signals = [sig(T0 + i * STEP, sid=f"s{i}") for i in range(len(rows))]
    full = bt.run(signals, candles(rows))
    cut = T0 + 5 * STEP
    changed_rows = rows[:5] + [(100.0, 150.0, 50.0, 70.0)] * 3
    changed = bt.run(signals, candles(changed_rows))
    early = lambda r: [t for t in r.trades if t.free_at is not None and t.free_at <= cut]  # noqa: E731
    assert early(full) == early(changed) and len(early(full)) >= 2
    assert [s for s in full.skips if s.signal_time < cut] == [s for s in changed.skips if s.signal_time < cut]


def test_signal_at_the_end_of_the_data_has_no_entry_candle() -> None:
    c = candles([FLAT])
    assert bt.follow(sig(T0 + STEP), c) == bt.SKIP_NO_CANDLE


# --- SL first ---------------------------------------------------------------


def test_sl_first_when_the_entry_candle_touches_both() -> None:
    c = candles([(100.0, 104.5, 96.5, 101.0)])
    trade = bt.follow(sig(), c)
    assert trade.outcome == bt.SL and trade.exit_price == 97.0 and trade.both_touched
    assert trade.net_r == pytest.approx(-1.0)


def test_sl_first_when_a_later_candle_touches_both() -> None:
    c = candles([FLAT, FLAT, (100.0, 104.5, 96.5, 101.0)])
    trade = bt.follow(sig(), c)
    assert trade.outcome == bt.SL and trade.exit_time == T0 + 2 * STEP and trade.both_touched


def test_sell_side_levels_and_sl_first() -> None:
    c = candles([(100.0, 103.5, 95.5, 99.0)])
    trade = bt.follow(sig(side=SELL), c)
    assert trade.stop_loss == 103.0 and trade.take_profit == 96.0
    assert trade.outcome == bt.SL and trade.exit_price == 103.0


# --- one position at a time -------------------------------------------------


def test_a_signal_during_an_open_position_is_skipped_and_the_slot_frees_after_the_exit_candle() -> None:
    rows = [FLAT, FLAT, (100.0, 104.5, 99.8, 104.0), FLAT, FLAT]
    signals = [sig(T0, sid="a"), sig(T0 + STEP, side=SELL, sid="b"), sig(T0 + 2 * STEP, sid="c"), sig(T0 + 3 * STEP, sid="d")]
    result = bt.run(signals, candles(rows))
    assert [t.signal_id for t in result.trades] == ["a", "d"]
    assert [(s.signal_id, s.reason) for s in result.skips] == [("b", bt.SKIP_POSITION_OPEN), ("c", bt.SKIP_POSITION_OPEN)]
    # "d" was decided at the close of the exit candle: its entry candle opens after the exit.
    assert result.trades[0].free_at == T0 + 3 * STEP == result.trades[1].fill_time


def test_an_open_position_at_the_end_blocks_every_later_signal() -> None:
    result = bt.run([sig(T0, sid="a"), sig(T0 + STEP, sid="b")], candles([FLAT, FLAT, FLAT]))
    assert [t.outcome for t in result.trades] == [bt.OPEN_AT_END]
    assert result.skips[0].reason == bt.SKIP_POSITION_OPEN
    s = bt.stats(result.trades)
    assert s.trades == 1 and s.n_closed == 0 and s.open_at_end == 1 and s.win_rate is None


def test_costs_do_not_change_which_trades_are_taken() -> None:
    rows = [FLAT, (100.0, 104.5, 99.8, 104.0), FLAT, (100.0, 100.2, 96.0, 96.5), FLAT]
    signals = [sig(T0 + i * STEP, sid=f"s{i}") for i in range(len(rows))]
    a, b = bt.run(signals, candles(rows), 0.0), bt.run(signals, candles(rows), 0.6)
    assert [t.signal_id for t in a.trades] == [t.signal_id for t in b.trades]
    assert a.skips == b.skips


# --- broker hours -----------------------------------------------------------


def test_no_entry_into_a_closed_candle_and_the_signal_is_not_carried() -> None:
    rows = [FLAT, FLAT, FLAT]
    result = bt.run([sig(T0)], candles(rows, tradable=[False, True, True]))
    assert result.trades == () and result.skips[0].reason == bt.SKIP_MARKET_CLOSED


def test_no_exit_in_closed_hours_and_a_gap_loss_at_the_reopen() -> None:
    rows = [FLAT, (99.0, 99.5, 90.0, 92.0), (93.0, 95.0, 92.0, 94.0)]
    trade = bt.follow(sig(), candles(rows, tradable=[True, False, True]))
    assert trade.outcome == bt.SL and trade.gap and trade.exit_price == 93.0
    assert trade.exit_time == T0 + 2 * STEP and trade.closed_candles_held == 1
    assert trade.net_r == pytest.approx(-7.0 / 3.0)  # worse than -1R


def test_a_reopen_beyond_the_target_exits_at_the_target_price() -> None:
    rows = [FLAT, (101.0, 110.0, 100.5, 109.0), (108.0, 109.0, 107.0, 108.5)]
    trade = bt.follow(sig(), candles(rows, tradable=[True, False, True]))
    # Flagged as a gap exit too (target side); it is a win, so not a gap loss.
    assert trade.outcome == bt.TP and trade.exit_price == 104.0 and trade.gap
    assert bt.stats([trade]).gap_losses == 0 and bt.stats([trade]).gap_wins == 1


def test_the_gap_rule_applies_to_any_candle_opening_beyond_the_stop() -> None:
    trade = bt.follow(sig(), candles([FLAT, (95.0, 96.0, 94.0, 95.5)]))
    assert trade.outcome == bt.SL and trade.gap and trade.exit_price == 95.0


# --- costs and metrics ------------------------------------------------------


def test_cost_arithmetic_and_net_r() -> None:
    win = bt.follow(sig(), candles([FLAT, (100.0, 104.5, 99.8, 104.0)]), cost=0.3)
    loss = bt.follow(sig(), candles([FLAT, (100.0, 100.2, 96.0, 96.5)]), cost=0.3)
    assert win.gross_r == pytest.approx(4 / 3) and win.net_r == pytest.approx((4 - 0.3) / 3)
    assert loss.gross_r == pytest.approx(-1.0) and loss.net_r == pytest.approx((-3 - 0.3) / 3)
    sell = bt.follow(sig(side=SELL), candles([FLAT, (100.0, 100.2, 95.5, 96.0)]), cost=0.6)
    assert sell.net_r == pytest.approx((4 - 0.6) / 3)


def test_cost_must_be_non_negative() -> None:
    with pytest.raises(ValueError):
        bt.run([], candles([FLAT]), cost=-0.1)


def test_profit_factor_drawdown_and_losing_streak_on_hand_made_sequences() -> None:
    net = [1.0, -1.0, -1.0, 2.0, -1.0, -1.0, -1.0, 0.5]
    assert bt.profit_factor(net) == pytest.approx(3.5 / 5.0)
    assert bt.max_drawdown(net) == pytest.approx(3.0)  # peak 1.0 after trade 4, low -2.0 after trade 7
    assert bt.longest_losing_streak(net) == 3
    assert bt.profit_factor([1.0, 2.0]) is None
    assert bt.max_drawdown([-1.0, -1.0]) == 2.0  # the start counts as a peak of 0
    assert bt.max_drawdown([]) == 0.0 and bt.longest_losing_streak([]) == 0


def test_stats_order_trades_by_exit_and_count_only_closed_ones() -> None:
    rows = [FLAT, (100.0, 104.5, 99.8, 104.0), FLAT, (100.0, 100.2, 96.0, 96.5), FLAT, FLAT]
    signals = [sig(T0, sid="a"), sig(T0 + 2 * STEP, sid="b"), sig(T0 + 4 * STEP, sid="c")]
    result = bt.run(signals, candles(rows), cost=0.0)
    s = bt.stats(result.trades)
    assert (s.trades, s.n_closed, s.wins, s.losses, s.open_at_end) == (3, 2, 1, 1, 1)
    assert s.win_rate == 0.5 and s.avg_net_r == pytest.approx((4 / 3 - 1) / 2)
    assert s.profit_factor == pytest.approx(4 / 3) and s.max_drawdown_r == pytest.approx(1.0)
    assert s.hold_hours_median == pytest.approx(0.5)


# --- 70 / 30 cut ------------------------------------------------------------


def test_cut_time_is_the_first_candle_of_the_last_share() -> None:
    c = candles([FLAT] * 10)
    assert bt.cut_time(c, 0.30) == (7, T0 + 7 * STEP)


def test_the_last_part_starts_flat_at_the_cut() -> None:
    rows = [FLAT] * 6 + [(100.0, 104.5, 99.8, 104.0)] + [FLAT] * 3
    signals = [sig(T0, sid="early"), sig(T0 + 4 * STEP, sid="late")]
    whole = bt.run(signals, candles(rows))
    assert [t.signal_id for t in whole.trades] == ["early"]
    first = bt.run(signals, candles(rows), end=T0 + 4 * STEP)
    last = bt.run(signals, candles(rows), start=T0 + 4 * STEP)
    # The position opened before the cut belongs to the first part and exits after the cut.
    assert [t.signal_id for t in first.trades] == ["early"] and first.trades[0].exit_time == T0 + 6 * STEP
    assert [t.signal_id for t in last.trades] == ["late"] and last.skips == ()


# --- delays and the zone check ---------------------------------------------


def test_one_candle_delay_enters_at_the_open_of_the_second_candle() -> None:
    rows = [(100.0, 100.4, 99.6, 100.3), (100.3, 104.6, 100.1, 104.5)]
    trade = bt.follow(sig(), candles(rows), rule=bt.EntryRule(delay_candles=1))
    assert trade.fill_time == T0 + STEP and trade.fill_price == 100.3
    assert trade.take_profit == pytest.approx(104.3) and trade.outcome == bt.TP


def test_zone_check_rejects_a_delayed_fill_outside_the_zone() -> None:
    rows = [(100.0, 101.2, 99.8, 101.0), (101.0, 101.5, 100.8, 101.2)]
    rule = bt.EntryRule(delay_candles=1, zone_only=True)
    assert bt.follow(sig(), candles(rows), rule=rule) == bt.SKIP_OUTSIDE_ZONE
    result = bt.run([sig()], candles(rows), rule=rule)
    assert result.skip_counts()[bt.SKIP_OUTSIDE_ZONE] == 1
    # Without the check it enters anyway.
    assert isinstance(bt.follow(sig(), candles(rows), rule=bt.EntryRule(delay_candles=1)), bt.Trade)


def test_one_candle_delay_checks_the_slot_at_the_delayed_fill() -> None:
    # A fills at candle 1 (T0 + STEP) and hits TP there: the slot is free from T0 + 2 STEP.
    # B is decided at T0 + STEP, while A is open, but its delayed fill is at T0 + 2 STEP: it enters.
    rows = [FLAT, (100.0, 104.5, 99.8, 104.0), FLAT, FLAT]
    a, b = sig(T0, sid="A"), sig(T0 + STEP, sid="B")
    rule = bt.EntryRule(delay_candles=1)
    result = bt.run([a, b], candles(rows), rule=rule)
    assert [t.signal_id for t in result.trades] == ["A", "B"]
    assert result.trades[1].fill_time == T0 + 2 * STEP == result.trades[0].free_at
    # The comparison rule checks the slot at the decision time and skips B.
    old = bt.run([a, b], candles(rows), rule=bt.EntryRule(delay_candles=1, slot_at_decision=True))
    assert [t.signal_id for t in old.trades] == ["A"] and old.skips[0].reason == bt.SKIP_POSITION_OPEN
    # A signal whose delayed fill is still before the slot frees is skipped either way.
    c = sig(T0 + STEP, sid="C")
    slow = [FLAT, FLAT, (100.0, 104.5, 99.8, 104.0), FLAT]  # A exits at candle 2: free from T0 + 3 STEP
    assert bt.run([a, c], candles(slow), rule=rule).skips[0].reason == bt.SKIP_POSITION_OPEN
    # Without a delay nothing changes: decision time = fill time.
    assert bt.run([a, b], candles(rows)).skip_counts() == bt.run(
        [a, b], candles(rows), rule=bt.EntryRule(slot_at_decision=True)
    ).skip_counts()


def minute_rows(opens: list[float]) -> list[tuple[float, float, float, float]]:
    return [(o, o + 0.1, o - 0.1, o) for o in opens]


def test_minute_delay_fills_at_the_m1_open_and_follows_the_rest_of_the_candle_on_m1() -> None:
    m1 = minute_rows([100.0, 100.1, 100.2] + [100.2] * 12)
    m15 = candles([(100.0, 100.3, 99.9, 100.2), (100.2, 104.5, 100.0, 104.4)])
    trade = bt.follow(sig(), m15, rule=bt.EntryRule(delay_minutes=2), fine=fine(m1))
    assert trade.fill_time == T0 + 120 and trade.fill_price == 100.2
    assert trade.take_profit == pytest.approx(104.2) and trade.outcome == bt.TP and trade.exit_time == T0 + STEP


def test_minute_delay_counts_sl_first_in_the_fill_minute() -> None:
    m1 = minute_rows([100.0, 100.0]) + [(100.5, 105.0, 97.0, 101.0)] + minute_rows([101.0] * 12)
    m15 = candles([(100.0, 105.0, 97.0, 101.0)])
    trade = bt.follow(sig(), m15, rule=bt.EntryRule(delay_minutes=2), fine=fine(m1))
    assert trade.fill_price == 100.5 and trade.outcome == bt.SL and trade.exit_price == pytest.approx(97.5)
    assert trade.both_touched and trade.settled_by == "M1"


def test_minute_delay_without_m1_candles_is_not_settled_never_guessed() -> None:
    m1 = minute_rows([100.0] * 15)
    m15 = candles([FLAT, FLAT])
    rule = bt.EntryRule(delay_minutes=2)
    broken = bt.Candles.from_frame(frame(m1, T0, 60).drop(index=5).reset_index(drop=True), seconds=60)
    assert bt.follow(sig(), m15, rule=rule, fine=broken) == bt.SKIP_FILL_NOT_SETTLED
    assert bt.follow(sig(), m15, rule=rule, fine=None) == bt.SKIP_FILL_NOT_SETTLED


def test_minute_delay_needs_m1_that_adds_up_to_the_entry_candle() -> None:
    m15 = candles([FLAT, FLAT])  # high 100.5, low 99.5
    rule = bt.EntryRule(delay_minutes=2)
    complete_but_wrong = minute_rows([100.0] * 15)  # every minute there, but high 100.1 / low 99.9
    assert bt.follow(sig(), m15, rule=rule, fine=fine(complete_but_wrong)) == bt.SKIP_FILL_MISMATCH
    result = bt.run([sig()], m15, rule=rule, fine=fine(complete_but_wrong))
    assert result.trades == () and result.skip_counts()[bt.SKIP_FILL_MISMATCH] == 1
    right = minute_rows([100.0] * 15)
    right[4] = (100.0, 100.5, 99.5, 100.0)
    assert isinstance(bt.follow(sig(), m15, rule=rule, fine=fine(right)), bt.Trade)


def test_minute_delay_with_zone_check() -> None:
    m1 = minute_rows([100.0, 100.4, 100.8] + [100.8] * 12)
    m15 = candles([(100.0, 100.9, 99.9, 100.8), FLAT])
    rule = bt.EntryRule(delay_minutes=2, zone_only=True)
    assert bt.follow(sig(), m15, rule=rule, fine=fine(m1)) == bt.SKIP_OUTSIDE_ZONE
    rule1 = bt.EntryRule(delay_minutes=1, zone_only=True)
    assert isinstance(bt.follow(sig(), m15, rule=rule1, fine=fine(m1)), bt.Trade)


def test_entry_rule_rejects_impossible_delays() -> None:
    with pytest.raises(ValueError):
        bt.EntryRule(delay_minutes=15)
    with pytest.raises(ValueError):
        bt.EntryRule(delay_candles=-1)


# --- M1 settlement of a candle that touched both ----------------------------


def both_candle_m1(tp_first: bool) -> list[tuple[float, float, float, float]]:
    rows = minute_rows([100.0] * 15)
    if tp_first:
        rows[3] = (100.0, 104.5, 99.9, 104.0)
        rows[9] = (100.0, 100.1, 96.5, 97.0)
    else:
        rows[3] = (100.0, 100.1, 96.5, 97.0)
        rows[9] = (100.0, 104.5, 99.9, 104.0)
    rows[-1] = (100.0, 100.1, 99.9, 100.0)
    return rows


def test_m1_settles_a_candle_that_touched_both_levels() -> None:
    m15 = candles([(100.0, 104.5, 96.5, 100.0)])
    main = bt.follow(sig(), m15)
    assert main.outcome == bt.SL
    settled = bt.follow(sig(), m15, rule=bt.EntryRule(settle_with_m1=True), fine=fine(both_candle_m1(True)))
    assert settled.outcome == bt.TP and settled.settled_by == "M1" and settled.exit_time == T0 + 3 * 60
    assert settled.free_at == main.free_at  # the slot is the same either way
    stays = bt.follow(sig(), m15, rule=bt.EntryRule(settle_with_m1=True), fine=fine(both_candle_m1(False)))
    assert stays.outcome == bt.SL


def test_m1_settlement_reports_missing_mismatch_and_tie_as_not_settled() -> None:
    m15 = candles([(100.0, 104.5, 96.5, 100.0)])
    rule = bt.EntryRule(settle_with_m1=True)
    missing = bt.follow(sig(), m15, rule=rule, fine=None)
    assert missing.outcome == bt.NOT_SETTLED and missing.not_settled_reason == bt.M1_MISSING
    wrong = both_candle_m1(True)
    wrong[0] = (100.0, 100.1, 99.9, 100.0)
    wrong[3] = (100.0, 104.0, 99.9, 104.0)  # the M1 high does not reach the M15 high
    mismatch = bt.follow(sig(), m15, rule=rule, fine=fine(wrong))
    assert mismatch.not_settled_reason == bt.M1_MISMATCH
    tie = minute_rows([100.0] * 15)
    tie[4] = (100.0, 104.5, 96.5, 100.0)
    tied = bt.follow(sig(), m15, rule=rule, fine=fine(tie))
    assert tied.outcome == bt.NOT_SETTLED and tied.not_settled_reason == bt.M1_TIE
    assert tied.net_r is None and not tied.closed and tied.free_at == T0 + STEP


def test_signal_validation() -> None:
    with pytest.raises(ValueError):
        bt.BtSignal("x", "HOLD", T0, 100.0, 99.5, 100.5, 3.0, 4.0)
    with pytest.raises(ValueError):
        bt.BtSignal("x", BUY, T0, 100.0, 99.5, 100.5, 0.0, 4.0)
    with pytest.raises(ValueError):
        bt.BtSignal("x", BUY, T0, math.nan, 99.5, 100.5, 3.0, 4.0)
