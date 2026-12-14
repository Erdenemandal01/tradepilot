from __future__ import annotations

import itertools
import json
import math
from dataclasses import replace

import pandas as pd
import pytest

from backend.app.core import simulate as sm
from backend.app.core.signal import BUY, SELL, Levels, SignalResult

M15 = 900
M1 = 60
START = 1_794_000_000 - 1_794_000_000 % 3600  # an exact hour
SIG = START + 3600  # signal time: close of the signal candle, open of the next


def bar(t: int, o: float, h: float, low: float, c: float, closed: bool = True) -> dict:
    return {"time": t, "open": o, "high": h, "low": low, "close": c, "volume": 1.0, "closed": closed}


def frame(*rows: dict) -> pd.DataFrame:
    return pd.DataFrame(list(rows))


def away(t: int, price: float = 103.0) -> dict:
    """A candle that stays clear of the zone 99..101 and of every level below."""
    return bar(t, price, price + 0.5, price - 0.5, price)


def quiet(t: int) -> dict:
    """A candle around 100 that touches neither 94 (SL) nor 108 (TP) of a fill at 100."""
    return bar(t, 100.0, 100.5, 99.5, 100.0)


def signal(side: str = BUY, **changes: object) -> sm.SimSignal:
    base = sm.SimSignal(
        side=side,
        signal_time=SIG,
        entry=100.0,
        zone_low=99.0,
        zone_high=101.0,
        sl_distance=6.0,
        tp_distance=8.0,
        expires_at=SIG + 2 * M15,
    )
    return replace(base, **changes)


def m1_candles(start: int, rows: list[tuple[float, float, float, float]], count: int = 15) -> pd.DataFrame:
    """M1 candles from ``start``: the rows given, then flat candles at the last close."""
    last = rows[-1][3]
    padded = list(rows) + [(last, last, last, last)] * (count - len(rows))
    return frame(*[bar(start + i * M1, *ohlc) for i, ohlc in enumerate(padded[:count])])


class Lookup:
    """A finer-candle lookup that records its calls."""

    def __init__(self, candles: dict[int, pd.DataFrame | None]):
        self.candles = candles
        self.calls: list[tuple[int, int]] = []

    def __call__(self, start: int, end: int) -> pd.DataFrame | None:
        self.calls.append((start, end))
        return self.candles.get(start)


# --- inputs ---------------------------------------------------------------


def test_costs_round_trip_is_spread_plus_two_slippages_plus_commission() -> None:
    assert sm.Costs(spread=0.13, slippage=0.05, commission=0.02).round_trip == pytest.approx(0.25)
    assert sm.Costs().round_trip == 0.0


@pytest.mark.parametrize("field", ["spread", "slippage", "commission"])
@pytest.mark.parametrize("value", [-0.01, math.nan, math.inf])
def test_costs_refuse_negative_or_non_finite(field: str, value: float) -> None:
    with pytest.raises(ValueError):
        sm.Costs(**{field: value})


@pytest.mark.parametrize(
    "changes",
    [
        {"side": "HOLD"},
        {"zone_low": 102.0},
        {"sl_distance": 0.0},
        {"tp_distance": -1.0},
        {"sl_distance": math.nan},
        {"expires_at": SIG},
    ],
)
def test_signal_refuses_impossible_values(changes: dict) -> None:
    with pytest.raises(ValueError):
        signal(**changes)


def test_signal_from_result_copies_zone_distances_and_times() -> None:
    result = SignalResult(
        signal=SELL,
        score=-4,
        strength=0.8,
        conditions=(),
        indicators={},
        levels=Levels(4000.0, 3999.0, 4001.0, 4006.0, 3992.0, 6.0, 8.0),
        candle_time=SIG - M15,
        signal_time=SIG,
        expires_at=SIG + 2 * M15,
        reason=None,
    )
    sim = sm.SimSignal.from_result(result, signal_id="abc")
    assert sim == sm.SimSignal(SELL, SIG, 4000.0, 3999.0, 4001.0, 6.0, 8.0, SIG + 2 * M15, "abc")


def test_signal_from_result_refuses_a_hold() -> None:
    result = SignalResult("HOLD", 1, 0.2, (), {}, None, SIG - M15, SIG, None, None)
    with pytest.raises(ValueError):
        sm.SimSignal.from_result(result)


def test_unordered_candles_are_refused() -> None:
    with pytest.raises(ValueError):
        sm.simulate(signal(), frame(away(SIG + M15), away(SIG)))


def test_candles_off_the_m15_grid_are_refused() -> None:
    with pytest.raises(ValueError):
        sm.simulate(signal(), frame(away(SIG + 60)))


# --- entry window ---------------------------------------------------------


def test_never_entered_row_that_later_reaches_tp_is_no_entry_not_a_win() -> None:
    candles = frame(away(SIG), away(SIG + M15), bar(SIG + 2 * M15, 103, 120, 102.5, 119), away(SIG + 3 * M15, 119))
    result = sm.simulate(signal(), candles)
    assert result.state == sm.NO_ENTRY
    assert result.fill_price is None and result.exit_price is None
    assert result.gross_r is None and result.net_r is None


def test_candle_opening_at_expiry_is_outside_the_window() -> None:
    candles = frame(away(SIG), away(SIG + M15), bar(SIG + 2 * M15, 102, 102.5, 100, 100.5))
    assert sm.simulate(signal(), candles).state == sm.NO_ENTRY


def test_window_still_open_is_pending_entry() -> None:
    result = sm.simulate(signal(), frame(away(SIG)))
    assert result.state == sm.PENDING_ENTRY
    assert result.resolved_by is None


def test_no_candles_yet_is_pending_entry() -> None:
    empty = pd.DataFrame(columns=["time", "open", "high", "low", "close", "closed"])
    assert sm.simulate(signal(), empty).state == sm.PENDING_ENTRY


def test_now_hides_candles_not_closed_by_then() -> None:
    candles = frame(away(SIG), bar(SIG + M15, 102, 102.5, 100.5, 101.5))
    assert sm.simulate(signal(), candles, now=SIG + M15).state == sm.PENDING_ENTRY
    assert sm.simulate(signal(), candles, now=SIG + 2 * M15).state == sm.OPEN


def test_window_over_by_now_but_its_candles_missing_is_uncertain_not_pending() -> None:
    # The feed was down: the window ended long ago, but the candles that would tell are not there.
    empty = pd.DataFrame(columns=["time", "open", "high", "low", "close", "closed"])
    late = SIG + 6 * 3600
    result = sm.simulate(signal(), empty, now=late)
    assert result.state == sm.UNCERTAIN
    assert (result.uncertain_reason, result.uncertain_time) == (sm.MISSING_CANDLES, SIG)
    assert result.fill_price is None and result.net_r is None and result.resolved_by is None
    first_only = sm.simulate(signal(), frame(away(SIG)), now=late)
    assert first_only.state == sm.UNCERTAIN
    assert (first_only.uncertain_reason, first_only.uncertain_time) == (sm.MISSING_CANDLES, SIG + M15)


def test_window_over_exactly_at_now() -> None:
    expiry = SIG + 2 * M15
    assert sm.simulate(signal(), frame(away(SIG), away(SIG + M15)), now=expiry).state == sm.NO_ENTRY
    missing_last = sm.simulate(signal(), frame(away(SIG)), now=expiry)
    assert missing_last.state == sm.UNCERTAIN and missing_last.uncertain_time == SIG + M15
    assert sm.simulate(signal(), frame(away(SIG)), now=expiry - 1).state == sm.PENDING_ENTRY


def test_window_still_open_by_now_stays_pending_while_candles_are_missing() -> None:
    empty = pd.DataFrame(columns=["time", "open", "high", "low", "close", "closed"])
    assert sm.simulate(signal(), empty, now=SIG + M15 + 30).state == sm.PENDING_ENTRY


def test_without_now_the_end_of_the_candles_is_the_end_of_the_data() -> None:
    # History runs pass no ``now``: a window cut off by the end of the data is still pending.
    assert sm.simulate(signal(), frame(away(SIG))).state == sm.PENDING_ENTRY


def test_forming_candle_is_ignored() -> None:
    candles = frame(away(SIG), bar(SIG + M15, 102, 102.5, 100.5, 101.5, closed=False))
    assert sm.simulate(signal(), candles).state == sm.PENDING_ENTRY


def test_move_before_the_signal_counts_for_nothing() -> None:
    before = [bar(SIG - 2 * M15, 100, 120, 80, 100), bar(SIG - M15, 100, 110, 90, 103)]
    after = [away(SIG), away(SIG + M15)]
    assert sm.simulate(signal(), frame(*before, *after)).state == sm.NO_ENTRY
    entered = sm.simulate(signal(), frame(*before, quiet(SIG)))
    assert entered.state == sm.OPEN and entered.fill_time == SIG


def test_open_inside_the_zone_fills_at_the_open() -> None:
    result = sm.simulate(signal(), frame(bar(SIG, 100.25, 100.5, 99.5, 100.0)))
    assert result.state == sm.OPEN
    assert result.fill_price == 100.25 and result.fill_time == SIG
    assert result.stop_loss == pytest.approx(94.25) and result.take_profit == pytest.approx(108.25)
    assert result.resolved_by == sm.BY_M15


def test_buy_opening_above_the_zone_fills_at_zone_high() -> None:
    result = sm.simulate(signal(), frame(away(SIG), bar(SIG + M15, 102, 102.5, 100.5, 101.5)))
    assert result.state == sm.OPEN
    assert result.fill_price == 101.0 and result.fill_time == SIG + M15
    assert (result.stop_loss, result.take_profit) == (95.0, 109.0)


def test_buy_opening_below_the_zone_fills_at_zone_low() -> None:
    result = sm.simulate(signal(), frame(bar(SIG, 98, 99.5, 97.5, 99.25)))
    assert result.fill_price == 99.0
    assert (result.stop_loss, result.take_profit) == (93.0, 107.0)


def test_sell_fills_at_the_edge_reached_first_and_mirrors_levels() -> None:
    from_above = sm.simulate(signal(SELL), frame(bar(SIG, 102, 102.5, 100.5, 101.5)))
    assert from_above.fill_price == 101.0
    assert (from_above.stop_loss, from_above.take_profit) == (107.0, 93.0)
    from_below = sm.simulate(signal(SELL), frame(bar(SIG, 98, 99.5, 97.5, 99.25)))
    assert from_below.fill_price == 99.0
    assert (from_below.stop_loss, from_below.take_profit) == (105.0, 91.0)


# --- exits ----------------------------------------------------------------


def test_tp_touch_is_a_win_with_r_from_the_fill() -> None:
    result = sm.simulate(signal(), frame(quiet(SIG), bar(SIG + M15, 104, 108.5, 103.5, 108)))
    assert result.state == sm.WIN
    assert (result.exit_reason, result.exit_price, result.exit_time) == (sm.EXIT_TP, 108.0, SIG + M15)
    assert result.gross_r == pytest.approx(8 / 6) and result.net_r == pytest.approx(8 / 6)


def test_sl_touch_is_a_loss() -> None:
    result = sm.simulate(signal(), frame(quiet(SIG), bar(SIG + M15, 98, 98.5, 93.5, 94)))
    assert result.state == sm.LOSS
    assert (result.exit_reason, result.exit_price) == (sm.EXIT_SL, 94.0)
    assert result.gross_r == pytest.approx(-1.0)


def test_gap_through_the_stop_exits_at_the_open() -> None:
    result = sm.simulate(signal(), frame(quiet(SIG), bar(SIG + M15, 92, 93, 91, 92.5)))
    assert (result.state, result.exit_reason, result.exit_price) == (sm.LOSS, sm.EXIT_SL, 92.0)
    assert result.gross_r == pytest.approx(-8 / 6)


def test_sell_tp_and_costs_in_r() -> None:
    costs = sm.Costs(spread=0.3, slippage=0.1, commission=0.1)
    result = sm.simulate(signal(SELL), frame(quiet(SIG), bar(SIG + M15, 98, 98.5, 91.5, 92)), costs)
    assert (result.state, result.exit_price) == (sm.WIN, 92.0)
    assert result.costs == pytest.approx(0.6)
    assert result.gross_r == pytest.approx(8 / 6)
    assert result.net_r == pytest.approx((8 - 0.6) / 6)


def test_costs_make_a_loss_larger() -> None:
    costs = sm.Costs(spread=0.6)
    result = sm.simulate(signal(), frame(quiet(SIG), bar(SIG + M15, 98, 98.5, 93.5, 94)), costs)
    assert result.net_r == pytest.approx(-1.1)


def test_time_exit_at_the_close_of_the_96th_candle() -> None:
    rows = [quiet(SIG + i * M15) for i in range(sm.MAX_HOLD_CANDLES - 1)]
    rows.append(bar(SIG + (sm.MAX_HOLD_CANDLES - 1) * M15, 100, 101.75, 99.5, 101.5))
    rows.append(bar(SIG + sm.MAX_HOLD_CANDLES * M15, 101.5, 120, 101, 119))  # after the exit
    result = sm.simulate(signal(), frame(*rows))
    assert (result.state, result.exit_reason, result.exit_price) == (sm.WIN, sm.EXIT_TIME, 101.5)
    assert result.exit_time == SIG + sm.MAX_HOLD_CANDLES * M15
    assert result.gross_r == pytest.approx(0.25)


def test_level_touch_in_the_last_held_candle_beats_the_time_exit() -> None:
    rows = [quiet(SIG + i * M15) for i in range(sm.MAX_HOLD_CANDLES - 1)]
    rows.append(bar(SIG + (sm.MAX_HOLD_CANDLES - 1) * M15, 100, 108.5, 99.5, 100))
    result = sm.simulate(signal(), frame(*rows))
    assert (result.exit_reason, result.exit_price) == (sm.EXIT_TP, 108.0)


def test_entered_without_exit_before_the_hold_ends_is_open() -> None:
    rows = [quiet(SIG + i * M15) for i in range(sm.MAX_HOLD_CANDLES - 1)]
    result = sm.simulate(signal(), frame(*rows))
    assert result.state == sm.OPEN
    assert result.exit_price is None and result.net_r is None


def test_costs_turn_a_small_win_into_breakeven() -> None:
    rows = [quiet(SIG + i * M15) for i in range(sm.MAX_HOLD_CANDLES - 1)]
    rows.append(bar(SIG + (sm.MAX_HOLD_CANDLES - 1) * M15, 100, 101, 99.5, 100.75))
    without = sm.simulate(signal(), frame(*rows))
    assert without.state == sm.WIN and without.net_r == pytest.approx(0.125)
    costs = sm.Costs(spread=0.25, slippage=0.125)
    with_costs = sm.simulate(signal(), frame(*rows), costs)
    assert with_costs.state == sm.BREAKEVEN
    assert with_costs.gross_r == pytest.approx(0.125)
    assert with_costs.net_r == pytest.approx(0.25 / 6)


def test_repricing_a_result_gives_what_simulating_at_the_new_cost_gives() -> None:
    rows = [quiet(SIG + i * M15) for i in range(sm.MAX_HOLD_CANDLES - 1)]
    rows.append(bar(SIG + (sm.MAX_HOLD_CANDLES - 1) * M15, 100, 101, 99.5, 100.75))
    cases = [
        (signal(), frame(*rows)),  # a small win by the time exit
        (signal(), frame(quiet(SIG), bar(SIG + M15, 98, 98.5, 93.5, 94))),  # a loss at SL
        (signal(SELL), frame(quiet(SIG), bar(SIG + M15, 98, 98.5, 91.5, 92))),  # a win at TP
        (signal(), frame(away(SIG), away(SIG + M15))),  # no entry
        (signal(), frame(*rows[:5])),  # open
    ]
    for sig, candles in cases:
        for old, new in [(0.3, 0.6), (0.6, 0.13), (0.0, 0.75)]:
            priced = sm.simulate(sig, candles, sm.Costs(spread=old))
            again = sm.reprice(priced, sm.Costs(spread=new), sig.sl_distance)
            fresh = sm.simulate(sig, candles, sm.Costs(spread=new))
            assert replace(again, net_r=None) == replace(fresh, net_r=None)
            assert again.net_r == pytest.approx(fresh.net_r, abs=1e-12) if fresh.net_r is not None else again.net_r is None
    small_win = sm.simulate(signal(), frame(*rows), sm.Costs())
    assert sm.reprice(small_win, sm.Costs(spread=0.5), 6.0).state == sm.BREAKEVEN
    with pytest.raises(ValueError):
        sm.reprice(small_win, sm.Costs(spread=0.3), 0.0)


@pytest.mark.parametrize(
    ("net_r", "state"),
    [(0.05, sm.BREAKEVEN), (-0.05, sm.BREAKEVEN), (0.0, sm.BREAKEVEN), (0.051, sm.WIN), (-0.051, sm.LOSS)],
)
def test_grade_by_net_r(net_r: float, state: str) -> None:
    assert sm.grade(net_r) == state


# --- the entry candle -----------------------------------------------------


def test_entry_and_tp_in_the_entry_candle_when_filled_at_the_open() -> None:
    lookup = Lookup({})
    result = sm.simulate(signal(), frame(bar(SIG, 100, 108.5, 99.5, 108)), fine=lookup)
    assert (result.state, result.exit_price, result.exit_time) == (sm.WIN, 108.0, SIG)
    assert result.resolved_by == sm.BY_M15 and lookup.calls == []


def test_level_beyond_the_fill_from_the_open_is_reached_after_the_fill() -> None:
    # Opens above the zone, falls through it to the stop: the stop can only come after the fill.
    result = sm.simulate(signal(), frame(bar(SIG, 102, 102.5, 94.5, 95.5)))
    assert (result.state, result.fill_price, result.exit_price) == (sm.LOSS, 101.0, 95.0)
    assert result.resolved_by == sm.BY_M15


def test_close_beyond_a_level_on_the_open_side_settles_it() -> None:
    result = sm.simulate(signal(), frame(bar(SIG, 102, 109.5, 100.5, 109.25)))
    assert (result.state, result.exit_reason, result.exit_price) == (sm.WIN, sm.EXIT_TP, 109.0)


def test_level_on_the_open_side_may_have_come_before_the_fill_so_uncertain() -> None:
    result = sm.simulate(signal(), frame(bar(SIG, 102, 109.5, 100.5, 102)))
    assert result.state == sm.UNCERTAIN
    assert result.uncertain_reason == sm.NO_FINE_DATA and result.uncertain_time == SIG
    assert result.fill_price == 101.0 and result.fill_time == SIG  # the entry itself is certain
    assert result.net_r is None


def test_m1_shows_tp_before_the_entry_then_the_trade_stays_open() -> None:
    entry_bar = bar(SIG, 102, 109.5, 100.5, 102)
    fine = m1_candles(SIG, [(102, 109.5, 102, 108), (108, 108, 100.5, 101.5), (101.5, 102, 101.5, 102)])
    result = sm.simulate(signal(), frame(entry_bar), fine=Lookup({SIG: fine}))
    assert result.state == sm.OPEN
    assert (result.fill_price, result.fill_time) == (101.0, SIG + M1)
    assert result.resolved_by == sm.BY_M1


def test_m1_shows_entry_then_tp_in_the_entry_candle() -> None:
    entry_bar = bar(SIG, 102, 109.5, 100.5, 102)
    fine = m1_candles(SIG, [(102, 102, 100.5, 101), (101, 109.5, 101, 102)])
    result = sm.simulate(signal(), frame(entry_bar), fine=Lookup({SIG: fine}))
    assert (result.state, result.fill_time, result.exit_price, result.exit_time) == (sm.WIN, SIG, 109.0, SIG + M1)
    assert result.resolved_by == sm.BY_M1


# --- TP and SL in one candle ----------------------------------------------

BOTH = bar(SIG + M15, 100, 108.5, 93.5, 100)  # after a fill at 100: TP 108 and SL 94 both touched


def test_tp_and_sl_in_one_candle_without_m1_is_uncertain_never_sl_first() -> None:
    result = sm.simulate(signal(), frame(quiet(SIG), BOTH))
    assert result.state == sm.UNCERTAIN
    assert (result.uncertain_reason, result.uncertain_time) == (sm.NO_FINE_DATA, SIG + M15)
    assert (result.fill_price, result.fill_time) == (100.0, SIG)
    assert result.exit_price is None and result.resolved_by is None


def test_tp_and_sl_in_one_candle_resolved_by_m1_tp_first() -> None:
    fine = m1_candles(SIG + M15, [(100, 108.5, 99.5, 108), (108, 108, 93.5, 100)])
    lookup = Lookup({SIG + M15: fine})
    result = sm.simulate(signal(), frame(quiet(SIG), BOTH), fine=lookup)
    assert (result.state, result.exit_reason, result.exit_time) == (sm.WIN, sm.EXIT_TP, SIG + M15)
    assert result.resolved_by == sm.BY_M1
    assert lookup.calls == [(SIG + M15, SIG + 2 * M15)]


def test_tp_and_sl_in_one_candle_resolved_by_m1_sl_first() -> None:
    fine = m1_candles(
        SIG + M15,
        [(100, 100.5, 99.5, 100), (100, 100, 99, 99), (99, 99, 93.5, 94), (94, 108.5, 94, 100)],
    )
    result = sm.simulate(signal(), frame(quiet(SIG), BOTH), fine=Lookup({SIG + M15: fine}))
    assert (result.state, result.exit_reason, result.exit_price) == (sm.LOSS, sm.EXIT_SL, 94.0)
    assert result.exit_time == SIG + M15 + 2 * M1


def test_m1_candle_holding_both_levels_is_uncertain() -> None:
    fine = m1_candles(SIG + M15, [(100, 108.5, 93.5, 100)])
    result = sm.simulate(signal(), frame(quiet(SIG), BOTH), fine=Lookup({SIG + M15: fine}))
    assert result.state == sm.UNCERTAIN
    assert (result.uncertain_reason, result.uncertain_time) == (sm.FINE_TIE, SIG + M15)


def test_lookup_without_candles_is_uncertain() -> None:
    result = sm.simulate(signal(), frame(quiet(SIG), BOTH), fine=Lookup({SIG + M15: None}))
    assert result.uncertain_reason == sm.NO_FINE_DATA


def test_m1_not_covering_the_15_minutes_is_uncertain() -> None:
    fine = m1_candles(SIG + M15, [(100, 108.5, 99.5, 108), (108, 108, 93.5, 100)], count=14)
    result = sm.simulate(signal(), frame(quiet(SIG), BOTH), fine=Lookup({SIG + M15: fine}))
    assert result.uncertain_reason == sm.FINE_INCOMPLETE


def test_m1_disagreeing_with_the_m15_candle_is_uncertain() -> None:
    fine = m1_candles(SIG + M15, [(100, 108.25, 99.5, 108), (108, 108, 93.5, 100)])  # high 108.25, not 108.5
    result = sm.simulate(signal(), frame(quiet(SIG), BOTH), fine=Lookup({SIG + M15: fine}))
    assert result.uncertain_reason == sm.FINE_MISMATCH


# --- holes and restarts ---------------------------------------------------


def test_missing_candle_in_the_window_is_uncertain() -> None:
    result = sm.simulate(signal(), frame(away(SIG), away(SIG + 2 * M15)))
    assert result.state == sm.UNCERTAIN
    assert (result.uncertain_reason, result.uncertain_time) == (sm.MISSING_CANDLES, SIG + M15)


def test_missing_candle_while_open_is_uncertain_and_keeps_the_fill() -> None:
    result = sm.simulate(signal(), frame(quiet(SIG), quiet(SIG + 2 * M15)))
    assert (result.state, result.uncertain_reason, result.fill_price) == (sm.UNCERTAIN, sm.MISSING_CANDLES, 100.0)


def test_missing_candle_after_the_outcome_changes_nothing() -> None:
    assert sm.simulate(signal(), frame(away(SIG), away(SIG + M15), away(SIG + 5 * M15))).state == sm.NO_ENTRY


def test_decided_result_does_not_change_when_more_candles_arrive() -> None:
    decided = [quiet(SIG), bar(SIG + M15, 104, 108.5, 103.5, 108)]
    later = [bar(SIG + (2 + i) * M15, 100, 120, 80, 100) for i in range(5)]
    first = sm.simulate(signal(), frame(*decided))
    again = sm.simulate(signal(), frame(*decided, *later))
    assert first == again and first.state == sm.WIN


def test_record_is_json_serializable_and_keeps_the_signal() -> None:
    result = sm.simulate(signal(signal_id="s-1"), frame(quiet(SIG), bar(SIG + M15, 104, 108.5, 103.5, 108)))
    data = json.loads(json.dumps(result.to_dict()))
    assert data["signal_id"] == "s-1" and data["side"] == BUY and data["state"] == sm.WIN
    assert data["signal_time"] == SIG and data["expires_at"] == SIG + 2 * M15
    assert set(data) == {
        "signal_id", "side", "signal_time", "expires_at", "state", "fill_price", "fill_time",
        "stop_loss", "take_profit", "exit_price", "exit_time", "exit_reason", "gross_r", "net_r",
        "costs", "resolved_by", "uncertain_reason", "uncertain_time",
    }  # fmt: skip


# --- statistics -----------------------------------------------------------


def record(state: str, side: str, t: int, net_r: float | None = None, sid: str | None = None) -> sm.SimResult:
    return sm.SimResult(signal_id=sid, side=side, signal_time=t, expires_at=t + 2 * M15, state=state, net_r=net_r)


def mixed() -> list[sm.SimResult]:
    states = [
        (sm.WIN, 1.3),
        (sm.LOSS, -1.0),
        (sm.BREAKEVEN, 0.02),
        (sm.UNCERTAIN, None),
        (sm.NO_ENTRY, None),
        (sm.PENDING_ENTRY, None),
        (sm.OPEN, None),
        (sm.WIN, 0.4),
        (sm.LOSS, -1.1),
    ]
    out = []
    for i, ((state, net), side) in enumerate(itertools.product(states, (BUY, SELL))):
        out.append(record(state, side, START + i * 7 * 3600, net, f"id{i}"))
    return out


def test_statistics_counts_add_up_for_every_filter() -> None:
    records = mixed()
    times = sorted(r.signal_time for r in records)
    bounds = [None, times[0], times[5], times[11], times[-1] + 1]
    for start, end in itertools.product(bounds, bounds):
        both = sm.summarize(records, start=start, end=end)
        per_side = [sm.summarize(records, start=start, end=end, side=s) for s in (BUY, SELL)]
        for stats, side in ((both, None), (per_side[0], BUY), (per_side[1], SELL)):
            chosen = [
                r for r in records
                if (start is None or r.signal_time >= start)
                and (end is None or r.signal_time < end)
                and (side is None or r.side == side)
            ]  # fmt: skip
            assert stats.total == len(chosen)
            assert sum(stats.count(state) for state in sm.STATES) == stats.total
            for state in sm.STATES:
                assert stats.count(state) == sum(1 for r in chosen if r.state == state)
            assert stats.n_closed == stats.win + stats.loss + stats.breakeven
            closed = [r.net_r for r in chosen if r.state in (sm.WIN, sm.LOSS, sm.BREAKEVEN)]
            if closed:
                assert stats.win_rate == pytest.approx(stats.win / stats.n_closed)
                assert stats.avg_net_r == pytest.approx(sum(closed) / len(closed))
            else:
                assert stats.win_rate is None and stats.avg_net_r is None
            decided = stats.total - stats.pending_entry
            if decided:
                assert stats.no_entry_share == pytest.approx(stats.no_entry / decided)
            else:
                assert stats.no_entry_share is None
        assert both.total == per_side[0].total + per_side[1].total
        for state in sm.STATES:
            assert both.count(state) == per_side[0].count(state) + per_side[1].count(state)


def test_statistics_values_for_the_whole_set() -> None:
    stats = sm.summarize(mixed())
    assert (stats.total, stats.win, stats.loss, stats.breakeven, stats.uncertain) == (18, 4, 4, 2, 2)
    assert stats.n_closed == 10
    assert stats.win_rate == pytest.approx(0.4)
    assert stats.avg_net_r == pytest.approx(2 * (1.3 - 1.0 + 0.02 + 0.4 - 1.1) / 10)
    assert stats.no_entry_share == pytest.approx(2 / 16)


def test_uncertain_never_enters_win_rate_or_r() -> None:
    records = [record(sm.WIN, BUY, SIG, 1.0, "a"), record(sm.UNCERTAIN, BUY, SIG + M15, None, "b")]
    stats = sm.summarize(records)
    assert (stats.win_rate, stats.avg_net_r, stats.n_closed, stats.uncertain) == (1.0, 1.0, 1, 1)


def test_one_id_is_counted_once_and_its_last_record_wins() -> None:
    records = [record(sm.OPEN, BUY, SIG, None, "a"), record(sm.WIN, BUY, SIG, 1.2, "a"), record(sm.LOSS, BUY, SIG, -1.0)]
    stats = sm.summarize(records)
    assert (stats.total, stats.open_trades, stats.win, stats.loss) == (2, 0, 1, 1)


def test_statistics_of_nothing() -> None:
    stats = sm.summarize([])
    assert stats.total == 0 and stats.win_rate is None and stats.avg_net_r is None and stats.no_entry_share is None
    assert json.loads(json.dumps(stats.to_dict()))["n_closed"] == 0


def test_statistics_dict_keys_counts_by_state_name() -> None:
    data = sm.summarize(mixed()).to_dict()
    assert set(data) == {"total", *sm.STATES, "n_closed", "win_rate", "avg_net_r", "no_entry_share"}
    assert data["open"] == 2 and json.loads(json.dumps(data)) == data
    with pytest.raises(ValueError):
        sm.summarize([]).count("expired")


def test_statistics_refuse_an_unknown_side() -> None:
    with pytest.raises(ValueError):
        sm.summarize([], side="HOLD")


# --- entry_from: a signal announced late fills only after it was announced ----------------------


def test_entry_from_none_or_at_the_signal_time_changes_nothing() -> None:
    candles = frame(quiet(SIG), bar(SIG + M15, 100, 108.5, 99.5, 108))
    plain = sm.simulate(signal(), candles)
    assert plain.state == sm.WIN
    for value in (None, SIG - 3600, SIG):
        assert sm.simulate(signal(), candles, entry_from=value) == plain


def test_a_touch_in_a_candle_that_ended_before_entry_from_never_fills() -> None:
    # The zone is touched only in the first window candle; the order exists from the second one on.
    candles = frame(quiet(SIG), away(SIG + M15))
    assert sm.simulate(signal(), candles).state == sm.OPEN  # the old fill, before the announcement
    late = sm.simulate(signal(), candles, entry_from=SIG + M15)
    assert late.state == sm.NO_ENTRY and late.fill_price is None


def test_a_missing_candle_wholly_before_entry_from_changes_nothing() -> None:
    candles = frame(quiet(SIG + M15))  # the candle at SIG is missing, but it ended before entry_from
    result = sm.simulate(signal(), candles, entry_from=SIG + M15)
    assert (result.state, result.fill_time) == (sm.OPEN, SIG + M15)
    assert sm.simulate(signal(), candles).uncertain_reason == sm.MISSING_CANDLES  # without it: uncertain


@pytest.mark.parametrize("late", [0, 1, 60, 899])
def test_entry_from_at_or_after_expiry_is_no_entry(late: int) -> None:
    candles = frame(quiet(SIG), quiet(SIG + M15))
    result = sm.simulate(signal(), candles, entry_from=SIG + 2 * M15 + late)
    assert result.state == sm.NO_ENTRY and result.fill_price is None and result.net_r is None


def test_inside_the_candle_only_the_minutes_from_entry_from_can_fill() -> None:
    # The candle at SIG touches the zone in its first two minutes only; the order was placed at SIG + 75 s.
    entry_bar = bar(SIG, 100.5, 103, 100.5, 102.5)
    fine = m1_candles(SIG, [(100.5, 100.8, 100.5, 101.5), (101.5, 103, 101.2, 102.5)])
    lookup = Lookup({SIG: fine})
    result = sm.simulate(signal(), frame(entry_bar), fine=lookup, entry_from=SIG + 75)
    assert result.state == sm.PENDING_ENTRY and result.fill_price is None
    assert lookup.calls == [(SIG, SIG + M15)]
    assert sm.simulate(signal(), frame(entry_bar)).state == sm.OPEN  # the old fill at the open


def test_a_touch_after_entry_from_inside_the_candle_fills_at_that_minute() -> None:
    entry_bar = bar(SIG, 102, 102.5, 100.5, 101.0)
    fine = m1_candles(SIG, [(102, 102.5, 101.8, 102), (102, 102, 101.5, 101.6), (101.6, 101.7, 100.5, 101.0)])
    result = sm.simulate(signal(), frame(entry_bar), fine=Lookup({SIG: fine}), entry_from=SIG + 61)
    # Minute 1 (opens at SIG + 60) began before the order: skipped. Minute 2 fills at the zone high, 101.
    assert (result.state, result.fill_price, result.fill_time) == (sm.OPEN, 101.0, SIG + 2 * M1)
    assert result.resolved_by == sm.BY_M1


def test_a_fractional_entry_from_is_rounded_up_to_a_whole_second() -> None:
    entry_bar = bar(SIG, 102, 102.5, 100.5, 102.0)  # only minute 1 (opens at SIG + 60) touches the zone
    fine = m1_candles(SIG, [(102, 102.5, 101.8, 102), (102, 102, 100.5, 102.0)])
    lookup = Lookup({SIG: fine})
    assert sm.simulate(signal(), frame(entry_bar), fine=lookup, entry_from=SIG + 60).fill_time == SIG + M1
    assert sm.simulate(signal(), frame(entry_bar), fine=lookup, entry_from=SIG + 60.4).state == sm.PENDING_ENTRY


def test_a_touch_in_the_announcement_candle_without_m1_is_uncertain_never_a_guessed_fill() -> None:
    entry_bar = bar(SIG, 102, 102.5, 100.5, 101.0)
    result = sm.simulate(signal(), frame(entry_bar), entry_from=SIG + 120)
    assert result.state == sm.UNCERTAIN
    assert (result.uncertain_reason, result.uncertain_time) == (sm.NO_FINE_DATA, SIG)
    assert result.fill_price is None and result.fill_time is None
    short = m1_candles(SIG, [(102, 102.5, 100.5, 101.0)], count=14)
    assert sm.simulate(signal(), frame(entry_bar), fine=Lookup({SIG: short}), entry_from=SIG + 120).uncertain_reason == sm.FINE_INCOMPLETE


def test_a_candle_after_the_announcement_candle_is_judged_as_usual() -> None:
    # The announcement candle does not touch the zone; the next candle fills and reaches TP (no M1 needed).
    candles = frame(away(SIG), bar(SIG + M15, 100, 108.5, 99.5, 108))
    lookup = Lookup({})
    result = sm.simulate(signal(), candles, fine=lookup, entry_from=SIG + 300)
    assert (result.state, result.exit_reason, result.fill_time) == (sm.WIN, sm.EXIT_TP, SIG + M15)
    assert lookup.calls == []  # no M1 asked: the touch came after the order existed


def test_entry_from_moves_no_level_and_no_cost() -> None:
    candles = frame(away(SIG), bar(SIG + M15, 100, 108.5, 99.5, 108))
    costs = sm.Costs(spread=0.3)
    late = sm.simulate(signal(), candles, costs, entry_from=SIG + 300)
    plain = sm.simulate(signal(), candles, costs)
    assert late == plain  # the same fill candle either way: the same levels, R and costs


def test_entry_from_must_be_finite() -> None:
    with pytest.raises(ValueError):
        sm.simulate(signal(), frame(quiet(SIG)), entry_from=float("nan"))


def test_cancelled_entry_waits_for_evidence_inside_the_cutover_candle():
    cut = SIG + 2 * M1 + 10
    fine = m1_candles(SIG, [(103, 103, 103, 103)] * 2 + [(103, 103, 100, 100)])
    coarse = frame(bar(SIG, 103, 103, 100, 100))
    for lookup, reason in [(None, sm.NO_FINE_DATA), (Lookup({SIG: fine}), sm.FINE_TIE)]:
        result = sm.simulate(signal(entry_until=cut), coarse, fine=lookup, now=SIG + M15)
        assert result.state == sm.UNCERTAIN and result.uncertain_reason == reason
        assert result.fill_price is None and result.net_r is None
    at_boundary = sm.simulate(signal(entry_until=SIG + 2 * M1), coarse, fine=Lookup({SIG: fine}), now=SIG + M15)
    assert at_boundary.state == sm.NO_ENTRY and at_boundary.fill_price is None


def test_cancelled_entry_keeps_fine_fills_proven_before_cutover_and_later_exits():
    fine = m1_candles(SIG, [(103, 103, 103, 103), (103, 103, 100, 100), (100, 101, 100, 101),
                            (101, 111, 101, 110)])
    coarse = frame(bar(SIG, 103, 111, 100, 110))
    result = sm.simulate(signal(entry_until=SIG + 2 * M1), coarse, fine=Lookup({SIG: fine}), now=SIG + M15)
    assert result.fill_time == SIG + M1 and result.exit_time == SIG + 3 * M1
    assert result.state == sm.WIN and result.exit_reason == sm.EXIT_TP
    assert sm.simulate(signal(entry_until=SIG + M1), coarse, entry_from=SIG + M1).state == sm.NO_ENTRY
