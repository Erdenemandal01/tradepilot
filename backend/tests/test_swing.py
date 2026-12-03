"""Tests for core/swing.py: pivots, H1 structure, M15 levels, breaks, legs, filters F1 / F2."""

from __future__ import annotations

import json
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from backend.app.core import candles as cd
from backend.app.core import swing as sw
from backend.app.core.signal import BUY, SELL

M15 = 900
H1 = 3600
START = 1_794_000_000 - 1_794_000_000 % 3600  # an exact hour


# --- helpers ----------------------------------------------------------------


def frame(rows: list[tuple[float, float, float, float]], start: int = START) -> pd.DataFrame:
    """M15 candles from (open, high, low, close) rows, one every 15 minutes."""
    data = [
        {"time": start + i * M15, "open": o, "high": h, "low": l, "close": c, "volume": 1.0, "closed": True}
        for i, (o, h, l, c) in enumerate(rows)
    ]
    return cd.validate(pd.DataFrame(data), "M15")


def hl(highs: list[float], lows: list[float]) -> pd.DataFrame:
    """Candles with given highs and lows; open and close sit in the middle."""
    return frame([((h + l) / 2, h, l, (h + l) / 2) for h, l in zip(highs, lows)])


def t(i: int) -> int:
    """Open time of candle i."""
    return START + i * M15


def closes_at(i: int) -> int:
    """Close time of candle i."""
    return START + (i + 1) * M15


def mirror(candles: pd.DataFrame, around: float = 400.0) -> pd.DataFrame:
    """Price p becomes ``around - p``: up becomes down, highs become lows."""
    out = candles.copy()
    out["open"] = around - candles["open"]
    out["close"] = around - candles["close"]
    out["high"] = around - candles["low"]
    out["low"] = around - candles["high"]
    return cd.validate(out, "M15")


def walk(n: int, seed: int, start: int = START) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    closes = 2000.0 + np.cumsum(rng.normal(0.0, 2.0, n))
    opens = np.r_[2000.0, closes[:-1]]
    highs = np.maximum(opens, closes) + rng.uniform(0.0, 1.5, n)
    lows = np.minimum(opens, closes) - rng.uniform(0.0, 1.5, n)
    return frame(list(zip(opens, highs, lows, closes)), start)


def h1_path_to_m15(closes: list[float], spread: float = 0.3) -> pd.DataFrame:
    """M15 candles whose H1 candles follow ``closes``: each H1 opens at the previous close.

    Every H1 candle (o, h, l, c) becomes four M15 candles o->h, h->l, l->c, c.
    """
    rows = []
    previous = closes[0]
    for close in closes:
        o, c = previous, close
        h, l = max(o, c) + spread, min(o, c) - spread
        rows += [(o, h, o, h), (h, h, l, l), (l, c, l, c), (c, c, c, c)]
        previous = close
    return frame(rows)


def zigzag(waves: int, up: float, down: float, step: float = 2.0, start: float = 100.0) -> list[float]:
    """H1 closes: ``up`` steps up, then ``down`` steps down, repeated."""
    path, level = [], start
    for _ in range(waves):
        for _ in range(int(up)):
            level += step
            path.append(level)
        for _ in range(int(down)):
            level -= step
            path.append(level)
    return path


def uptrend() -> pd.DataFrame:
    return h1_path_to_m15(zigzag(10, 4, 3))  # +2 per wave: higher highs, higher lows


def triangle() -> pd.DataFrame:
    """Highs falling, lows rising: H1 range."""
    path, level = [], 100.0
    for size in (12, 10, 8, 6, 4):
        for _ in range(size // 2):
            level += 2.0
            path.append(level)
        for _ in range(size // 2 + (1 if size > 4 else 0)):
            level -= 2.0
            path.append(level)
        for _ in range(1):
            level += 2.0
            path.append(level)
    return h1_path_to_m15(path)


def pivot(kind: str, i: int, price: float, step: int = H1) -> sw.Pivot:
    return sw.Pivot(kind=kind, time=START + i * step, price=price, confirmed_at=START + (i + 3) * step)


# --- pivots: confirmation and look-ahead ------------------------------------


def test_pivot_high_is_found_only_once_confirmed():
    candles = hl([10, 11, 15, 12, 11, 10, 10], [8, 9, 13, 10, 9, 8, 8])
    confirmed = closes_at(4)  # pivot candle 2 + K = 2 candles
    assert sw.find_pivots(candles, "M15", confirmed - 1) == []
    pivots = sw.find_pivots(candles, "M15", confirmed)
    assert pivots == [sw.Pivot(kind=sw.HIGH, time=t(2), price=15.0, confirmed_at=confirmed)]


def test_pivot_needs_k_candles_on_both_sides():
    # Candle 5's low (8) has two higher lows on its left but only one candle on its right.
    candles = hl([10, 11, 15, 12, 11, 10, 10], [8, 9, 13, 10, 9, 8, 8])
    lows = [p for p in sw.find_pivots(candles, "M15") if p.kind == sw.LOW]
    assert lows == []
    longer = hl([10, 11, 15, 12, 11, 10, 10, 11], [8, 9, 13, 10, 9, 8, 8, 9])
    lows = [p for p in sw.find_pivots(longer, "M15") if p.kind == sw.LOW]
    assert lows == [sw.Pivot(kind=sw.LOW, time=t(5), price=8.0, confirmed_at=closes_at(7))]


def test_equal_highs_give_one_pivot_on_the_first_candle():
    candles = hl([10, 11, 15, 15, 11, 10], [8, 9, 13, 13, 9, 8])
    highs = [p for p in sw.find_pivots(candles, "M15") if p.kind == sw.HIGH]
    assert [p.time for p in highs] == [t(2)]


def test_no_pivot_over_a_hole():
    candles = hl([10, 11, 15, 12, 11, 10], [8, 9, 13, 10, 9, 8])
    holed = candles.drop(index=4).reset_index(drop=True)  # candle 4 is missing
    assert [p for p in sw.find_pivots(holed, "M15") if p.kind == sw.HIGH] == []


def test_forming_candle_is_ignored():
    candles = hl([10, 11, 15, 12, 11], [8, 9, 13, 10, 9])
    forming = candles.copy()
    forming.loc[forming.index[-1], "closed"] = False
    assert sw.find_pivots(forming, "M15") == []
    assert len(sw.find_pivots(candles, "M15")) == 1


@pytest.mark.parametrize("cut", [150, 333, 420, 599])
@pytest.mark.parametrize("mid_candle", [False, True])
def test_changing_candles_after_the_analysis_time_changes_nothing(cut, mid_candle):
    base = walk(700, seed=1)
    other = walk(700, seed=99)
    at = closes_at(cut) + (450 if mid_candle else 0)
    changed = base.copy()
    later = changed["time"] + M15 > at  # not closed by the analysis time
    changed.loc[later, ["open", "high", "low", "close"]] = other.loc[later, ["open", "high", "low", "close"]] + 37.0
    assert later.any()

    assert sw.find_pivots(base, "M15", at) == sw.find_pivots(changed, "M15", at)
    assert sw.find_breaks(base, at) == sw.find_breaks(changed, at)
    assert sw.swing_state(base, at).to_dict() == sw.swing_state(changed, at).to_dict()
    assert sw.legs(base, at) == sw.legs(changed, at)
    times = [closes_at(i) for i in range(0, cut, 25)]
    assert sw.leg_ids(base, times, at) == sw.leg_ids(changed, times, at)
    for side in (BUY, SELL):
        assert sw.keep_f1(side, at, base) == sw.keep_f1(side, at, changed)
        assert sw.keep_f2(side, at, base) == sw.keep_f2(side, at, changed)
    # And the batch form gives the same as one call at a time.
    assert sw.swing_states(changed, [at])[0].to_dict() == sw.swing_state(base, at).to_dict()


def test_batch_states_equal_single_states():
    candles = walk(500, seed=7)
    times = [closes_at(i) for i in range(0, 500, 9)] + [closes_at(499) + 1]
    batch = sw.swing_states(candles, times)
    assert [s.to_dict() for s in batch] == [sw.swing_state(candles, at).to_dict() for at in times]


# --- H1 structure -----------------------------------------------------------


@pytest.mark.parametrize(
    "highs, lows, expected",
    [
        ((100, 105), (90, 95), sw.UP),  # higher high, higher low
        ((105, 100), (95, 90), sw.DOWN),  # lower high, lower low
        ((100, 105), (95, 90), sw.RANGE),  # higher high, lower low
        ((105, 100), (90, 95), sw.RANGE),  # lower high, higher low
        ((100, 100), (90, 95), sw.RANGE),  # equal highs
        ((105,), (90, 95), sw.RANGE),  # one high only
        ((), (), sw.RANGE),
    ],
)
def test_structure_cases(highs, lows, expected):
    pivots = [pivot(sw.HIGH, 10 * i, p) for i, p in enumerate(highs)]
    pivots += [pivot(sw.LOW, 10 * i + 5, p) for i, p in enumerate(lows)]
    pivots.sort(key=lambda p: p.time)
    result = sw.structure(pivots)
    assert result.state == expected
    assert [p.price for p in result.highs] == list(highs)
    assert [p.price for p in result.lows] == list(lows)


def test_structure_uses_the_last_two_of_each():
    pivots = [
        pivot(sw.HIGH, 0, 120),
        pivot(sw.LOW, 5, 80),
        pivot(sw.HIGH, 10, 100),
        pivot(sw.LOW, 15, 90),
        pivot(sw.HIGH, 20, 105),
        pivot(sw.LOW, 25, 95),
    ]
    result = sw.structure(pivots)
    assert result.state == sw.UP
    assert [p.price for p in result.highs] == [100, 105]
    assert [p.price for p in result.lows] == [90, 95]


def test_h1_candles_are_closed_ones_built_from_m15():
    candles = uptrend()
    at = closes_at(len(candles) - 1) - M15  # the last H1 is one M15 short
    h1 = sw.h1_candles(candles, at)
    assert h1["closed"].all()
    assert int(h1["time"].iloc[-1]) + H1 <= at
    assert len(h1) == len(candles) // 4 - 1


def test_uptrend_gives_up_with_its_levels():
    candles = uptrend()
    state = sw.swing_state(candles)
    assert state.h1.state == sw.UP
    assert state.state == sw.UP
    assert state.analysed_at == closes_at(len(candles) - 1)
    assert state.invalidate_level == state.h1.lows[-1]
    assert state.h1.lows[-1].price > state.h1.lows[-2].price
    expected = () if state.resistance is None else (state.resistance,)
    assert state.confirm_levels == expected
    codes = [r.code for r in state.reasons]
    assert codes[0] == "h1_structure"
    json.dumps(state.to_dict())  # plain data for the API


def test_downtrend_gives_down_with_its_levels():
    candles = mirror(uptrend())
    state = sw.swing_state(candles)
    assert state.h1.state == sw.DOWN
    assert state.state == sw.DOWN
    assert state.invalidate_level == state.h1.highs[-1]
    assert state.h1.highs[-1].price < state.h1.highs[-2].price
    expected = () if state.support is None else (state.support,)
    assert state.confirm_levels == expected


def test_range_gives_wait_with_both_levels():
    candles = triangle()
    state = sw.swing_state(candles)
    assert state.h1.state == sw.RANGE
    assert state.state == sw.WAIT
    assert state.invalidate_level is None
    assert state.confirm_levels == tuple(p for p in (state.resistance, state.support) if p is not None)


def test_no_candles_gives_wait():
    state = sw.swing_state(walk(5, seed=3), START)  # nothing closed yet
    assert state.state == sw.WAIT
    assert state.analysed_at is None
    assert state.confirm_levels == ()


# --- M15 levels -------------------------------------------------------------


def test_nearest_levels():
    pivots = [
        sw.Pivot(sw.HIGH, t(1), 106.0, closes_at(3)),
        sw.Pivot(sw.HIGH, t(5), 104.0, closes_at(7)),
        sw.Pivot(sw.HIGH, t(9), 99.0, closes_at(11)),  # below the close: not resistance
        sw.Pivot(sw.LOW, t(13), 95.0, closes_at(15)),
        sw.Pivot(sw.LOW, t(17), 97.0, closes_at(19)),
        sw.Pivot(sw.LOW, t(21), 101.0, closes_at(23)),  # above the close: not support
    ]
    support, resistance = sw.nearest_levels(pivots, 100.0)
    assert resistance == pivots[1]
    assert support == pivots[4]
    assert sw.nearest_levels([], 100.0) == (None, None)


def flat_with_spikes(n: int, spikes: dict[int, tuple[float, float]]) -> pd.DataFrame:
    highs = [100.5] * n
    lows = [99.5] * n
    for i, (h, l) in spikes.items():
        highs[i], lows[i] = h, l
    return frame([(100.0, h, l, 100.0) for h, l in zip(highs, lows)])


def test_levels_come_from_the_last_200_candles():
    candles = flat_with_spikes(300, {10: (110.0, 99.5), 250: (106.0, 99.5), 270: (100.5, 95.0)})
    state = sw.swing_state(candles)
    assert state.resistance is not None and state.resistance.price == 106.0
    assert state.support is not None and state.support.price == 95.0
    without = flat_with_spikes(300, {10: (110.0, 99.5), 270: (100.5, 95.0)})
    assert sw.swing_state(without).resistance is None  # 110 is older than 200 candles


# --- breaks and retests -----------------------------------------------------


def break_rows(after_break: list[tuple[float, float, float, float]], break_close: float = 103.6):
    rows = [(100.0, 100.5, 99.5, 100.0)] * 30  # 30 quiet candles: ATR near 1
    rows.append((100.0, 103.0, 99.8, 100.2))  # 30: pivot high at 103
    rows += [(100.0, 100.5, 99.5, 100.0)] * 2  # 31, 32: confirm it
    rows.append((100.0, max(103.8, break_close), 99.9, break_close))  # 33: the break candle
    rows += after_break
    return rows


RETEST = (103.6, 103.9, 103.1, 103.5)
HOLD_HIGH = (103.6, 104.0, 103.5, 103.8)


def test_break_and_retest_up():
    candles = frame(break_rows([RETEST] + [HOLD_HIGH] * 5))
    breaks = sw.find_breaks(candles)
    assert len(breaks) == 1
    found = breaks[0]
    assert found.direction == sw.UP
    assert found.level.price == 103.0 and found.level.time == t(30)
    assert (found.time, found.at) == (t(33), closes_at(33))
    assert (found.retest_time, found.retest_at) == (t(34), closes_at(34))
    assert 1.0 <= found.atr < 4.0


def test_retest_is_known_only_after_its_candle_closes():
    candles = frame(break_rows([RETEST] + [HOLD_HIGH] * 5))
    early = sw.find_breaks(candles, closes_at(34) - 1)
    assert len(early) == 1 and early[0].retest_time is None and early[0].retest_at is None
    assert sw.find_breaks(candles, closes_at(33) - 1) == []


def test_small_close_beyond_the_level_is_no_break():
    stay = (103.05, 103.1, 102.9, 103.0)
    candles = frame(break_rows([stay] * 3, break_close=103.05))  # 0.05 < 0.1 x ATR
    assert [b for b in sw.find_breaks(candles) if b.level.price == 103.0] == []


def test_retest_after_eight_candles_does_not_count():
    away = (105.0, 105.5, 104.5, 105.0)
    candles = frame(break_rows([away] * 8 + [RETEST] + [HOLD_HIGH] * 3))
    found = [b for b in sw.find_breaks(candles) if b.level.price == 103.0]
    assert len(found) == 1 and found[0].retest_time is None
    within = frame(break_rows([away] * 7 + [RETEST] + [HOLD_HIGH] * 3))
    found = [b for b in sw.find_breaks(within) if b.level.price == 103.0]
    assert found[0].retest_time == t(41)


def test_retest_must_close_on_the_break_side():
    back_below = (103.6, 103.7, 102.5, 102.8)
    candles = frame(break_rows([back_below] + [(102.8, 103.0, 102.5, 102.8)] * 3))
    found = [b for b in sw.find_breaks(candles) if b.level.price == 103.0]
    assert len(found) == 1 and found[0].retest_time is None


def test_break_and_retest_down_mirrored():
    candles = mirror(frame(break_rows([RETEST] + [HOLD_HIGH] * 5)), around=200.0)
    breaks = sw.find_breaks(candles)
    assert len(breaks) == 1
    assert breaks[0].direction == sw.DOWN
    assert breaks[0].level.kind == sw.LOW and breaks[0].level.price == pytest.approx(97.0)
    assert breaks[0].retest_time == t(34)


def test_state_reasons_name_a_recent_break_and_retest():
    candles = frame(break_rows([RETEST] + [HOLD_HIGH] * 5))
    state = sw.swing_state(candles)
    codes = [r.code for r in state.reasons]
    assert "m15_break" in codes and "m15_retest" in codes
    data = next(r.data for r in state.reasons if r.code == "m15_retest")
    assert data["direction"] == sw.UP and data["level"] == 103.0 and data["time"] == t(34)
    # 16 candles after the break candle it is no longer recent.
    later = frame(break_rows([RETEST] + [HOLD_HIGH] * 20))
    assert sw.swing_state(later, closes_at(33 + 15)).breaks != ()
    assert sw.swing_state(later, closes_at(33 + 16)).breaks == ()


# --- legs -------------------------------------------------------------------

LEG_HIGHS = [10, 11, 12, 13, 12, 11, 10, 11, 12, 11.5, 11.8, 12.5, 12, 11, 10, 9, 9, 10, 11]
LEG_LOWS = [9, 10, 11, 12, 11, 10, 9, 10, 11, 10.5, 10.2, 10.1, 9.9, 9.5, 9, 8, 8, 9, 10]


def test_legs_alternate_high_and_low():
    # Pivots: high 3, low 6, high 8, high 11 (the higher of two highs in a row), low 15.
    candles = hl(LEG_HIGHS, LEG_LOWS)
    found = sw.legs(candles)
    assert [(leg.start.time, leg.end.time if leg.end else None, leg.direction) for leg in found] == [
        (t(3), t(6), sw.DOWN),
        (t(6), t(11), sw.UP),
        (t(11), t(15), sw.DOWN),
        (t(15), None, sw.UP),
    ]
    assert found[1].id == f"{t(6)}-{t(11)}"
    assert found[3].id == f"{t(15)}-"


def test_leg_ids_of_signal_times():
    candles = hl(LEG_HIGHS, LEG_LOWS)
    times = [t(2), t(3), t(5), t(7), t(9), t(12), t(18)]
    assert sw.leg_ids(candles, times) == [
        None,  # before the first pivot
        f"{t(3)}-{t(6)}",
        f"{t(3)}-{t(6)}",
        f"{t(6)}-{t(11)}",
        f"{t(6)}-{t(11)}",  # the dropped high at 8 does not split the leg
        f"{t(11)}-{t(15)}",
        f"{t(15)}-",
    ]


def test_leg_ids_use_only_pivots_confirmed_by_then():
    candles = hl(LEG_HIGHS, LEG_LOWS)
    at = closes_at(17) - 1  # the low at 15 is not confirmed yet
    assert sw.leg_ids(candles, [t(16)], at) == [f"{t(11)}-"]
    assert sw.leg_ids(candles, [t(16)]) == [f"{t(15)}-"]


def test_leg_ids_as_sent_are_judged_at_each_time():
    candles = hl(LEG_HIGHS, LEG_LOWS)
    times = [t(2), t(5), t(9), t(12), t(14), t(16), t(18)]
    # t(9): the low at 6 is confirmed (close of 8), the high at 8 not yet (close of 10).
    # t(12): the high at 8 is confirmed, the higher high at 11 not yet (close of 13): the leg began at 8.
    #        In hindsight the high at 11 replaces it, and t(12) falls in the leg from 11.
    # t(16): the low at 15 is not confirmed yet (close of 17).
    assert sw.leg_ids_as_sent(candles, times) == [
        None,  # no pivot confirmed yet
        None,  # the high at 3 is confirmed at the close of 5 = t(6)
        f"{t(6)}-",
        f"{t(8)}-",
        f"{t(11)}-",
        f"{t(11)}-",
        f"{t(15)}-",
    ]
    assert sw.leg_ids(candles, [t(12)]) == [f"{t(11)}-{t(15)}"]  # hindsight differs
    assert sw.leg_ids_as_sent(candles, times) == [sw.leg_ids(candles, [x], at=x)[0] for x in times]


def test_leg_ids_as_sent_equal_one_call_at_each_time_and_keep_input_order():
    candles = walk(400, seed=11)
    times = [closes_at(i) for i in range(0, 400, 7)] + [closes_at(30) + 450]
    times = times[::-1]  # not sorted: the answer keeps the order of the times given
    expected = [sw.leg_ids(candles, [x], at=x)[0] for x in times]
    assert sw.leg_ids_as_sent(candles, times) == expected
    assert sw.leg_ids_as_sent(candles, []) == []


@pytest.mark.parametrize("cut", [120, 260, 399])
def test_leg_ids_as_sent_never_change_when_later_candles_arrive(cut):
    full = walk(500, seed=4)
    times = [closes_at(i) for i in range(10, cut + 1, 5)]
    early = full.iloc[: cut + 1].reset_index(drop=True)  # what the server held when the signals were sent
    changed = full.copy()
    later = changed["time"] + M15 > closes_at(cut)
    other = walk(500, seed=77)
    changed.loc[later, ["open", "high", "low", "close"]] = other.loc[later, ["open", "high", "low", "close"]] - 25.0
    frozen = sw.leg_ids_as_sent(early, times)
    assert sw.leg_ids_as_sent(full, times) == frozen
    assert sw.leg_ids_as_sent(changed, times) == frozen
    # The hindsight ids of the same times do change as later pivots confirm.
    assert sw.leg_ids(full, times) != sw.leg_ids(early, times)


# --- filters F1 and F2 ------------------------------------------------------


def test_f1_keeps_signals_that_agree_with_the_state():
    up = uptrend()
    at = closes_at(len(up) - 1)
    assert sw.keep_f1(BUY, at, up) is True
    assert sw.keep_f1(SELL, at, up) is False
    down = mirror(up)
    assert sw.keep_f1(SELL, at, down) is True
    assert sw.keep_f1(BUY, at, down) is False
    flat = triangle()
    end = closes_at(len(flat) - 1)
    assert sw.keep_f1(BUY, end, flat) is False and sw.keep_f1(SELL, end, flat) is False


def state_with(state: str, breaks: tuple[sw.Break, ...]) -> sw.SwingState:
    empty = sw.swing_state(walk(5, seed=3), START)
    return replace(empty, state=state, breaks=breaks)


def a_break(direction: str, retested: bool) -> sw.Break:
    level = sw.Pivot(sw.HIGH if direction == sw.UP else sw.LOW, t(1), 100.0, closes_at(3))
    return sw.Break(
        direction=direction,
        level=level,
        time=t(5),
        at=closes_at(5),
        atr=1.0,
        retest_time=t(6) if retested else None,
        retest_at=closes_at(6) if retested else None,
    )


def test_f2_needs_a_retested_break_in_the_signal_direction():
    assert sw.agrees_f2(BUY, state_with(sw.UP, (a_break(sw.UP, True),))) is True
    assert sw.agrees_f2(BUY, state_with(sw.UP, (a_break(sw.UP, False),))) is False
    assert sw.agrees_f2(BUY, state_with(sw.UP, (a_break(sw.DOWN, True),))) is False
    assert sw.agrees_f2(BUY, state_with(sw.WAIT, (a_break(sw.UP, True),))) is False
    assert sw.agrees_f2(SELL, state_with(sw.DOWN, (a_break(sw.DOWN, True),))) is True
    assert sw.agrees_f2(SELL, state_with(sw.DOWN, ())) is False


def test_f2_on_candles_is_f1_and_a_recent_retested_break():
    candles = uptrend()
    times = [closes_at(i) for i in range(100, len(candles))]
    states = sw.swing_states(candles, times)
    kept_f1 = kept_f2 = 0
    for at, state in zip(times, states):
        f1 = sw.keep_f1(BUY, at, candles)
        f2 = sw.keep_f2(BUY, at, candles)
        assert f1 == sw.agrees_f1(BUY, state)
        assert f2 == sw.agrees_f2(BUY, state)
        assert not f2 or f1
        kept_f1 += f1
        kept_f2 += f2
    assert kept_f1 > kept_f2 > 0  # the test data has both cases


def test_filters_refuse_an_unknown_side():
    with pytest.raises(ValueError):
        sw.keep_f1("HOLD", closes_at(10), walk(20, seed=2))
