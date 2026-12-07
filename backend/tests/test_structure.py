"""Tests for core/structure.py: swings, structure, zones, nearest zones, levels and no look-ahead."""

from __future__ import annotations

import re
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from backend.app.core import indicators as ind
from backend.app.core import structure as st
from backend.app.core.structure import Level, Swing, Zone

M15 = 900
START = 1_794_000_000 - 1_794_000_000 % 3600  # an exact hour
HISTORY_CSV = Path(__file__).resolve().parents[2] / "data" / "binance_XAUUSDT_M15_history.csv"
CYRILLIC = re.compile("[А-Яа-яЁёӨөҮү]")


# --- helpers ----------------------------------------------------------------


def frame(rows: list[tuple[float, float, float, float]], times: list[int] | None = None) -> pd.DataFrame:
    """M15 candles from (open, high, low, close) rows, one every 15 minutes unless ``times`` is given."""
    if times is None:
        times = [t(i) for i in range(len(rows))]
    data = {
        "time": times,
        "open": [r[0] for r in rows],
        "high": [r[1] for r in rows],
        "low": [r[2] for r in rows],
        "close": [r[3] for r in rows],
    }
    return pd.DataFrame(data)


def hl(highs: list[float], lows: list[float]) -> pd.DataFrame:
    """Candles with given highs and lows; open and close sit in the middle."""
    return frame([((h + lo) / 2, h, lo, (h + lo) / 2) for h, lo in zip(highs, lows)])


def t(i: int) -> int:
    """Open time of candle i."""
    return START + i * M15


def closes_at(i: int) -> int:
    """Close time of candle i."""
    return START + (i + 1) * M15


def mirror(candles: pd.DataFrame, around: float = 400.0) -> pd.DataFrame:
    """Price p becomes ``around - p``: highs become lows, bullish becomes bearish."""
    out = candles.copy()
    out["open"] = around - candles["open"]
    out["close"] = around - candles["close"]
    out["high"] = around - candles["low"]
    out["low"] = around - candles["high"]
    return out


def flat_atr(candles: pd.DataFrame, value: float = 2.0) -> pd.Series:
    return pd.Series([value] * len(candles), index=candles.index)


def atr14(candles: pd.DataFrame) -> pd.Series:
    return ind.atr(candles["high"], candles["low"], candles["close"], 14)


def walk(n: int, seed: int, start: int = START) -> pd.DataFrame:
    """A random walk of M15 candles with wicks."""
    rng = np.random.default_rng(seed)
    closes = 2000.0 + np.cumsum(rng.normal(0.0, 2.0, n))
    opens = np.concatenate([[2000.0], closes[:-1]])
    highs = np.maximum(opens, closes) + rng.exponential(1.0, n)
    lows = np.minimum(opens, closes) - rng.exponential(1.0, n)
    return pd.DataFrame(
        {
            "time": start + np.arange(n, dtype=np.int64) * M15,
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": 1.0,
            "closed": True,
        }
    )


def swing(kind: str, i: int, price: float, k: int = 2) -> Swing:
    return Swing(kind, t(i), price, closes_at(i + k), i)


def zone(
    side: str,
    low: float,
    high: float,
    state: str = st.UNTOUCHED,
    known_at: int = 0,
    state_at: int | None = None,
    tf: str = "M15",
) -> Zone:
    invalidation = low if side == st.BULLISH else high
    return Zone(side, tf, low, high, known_at - 2 * M15, known_at, "бүс", invalidation, state, state_at)


# A bullish zone: swing low at candle 2 (low 100), candles 3-4 rise 3.0 = 1.5 x ATR(2.0) above it.
# Later candles: 5 stays above (untouched), 6 dips into the zone (tested), 7 wicks below the low but
# closes above it (still tested), 8 closes below the low (broken).
BULL_ROWS = [
    (104.0, 105.0, 103.0, 104.0),
    (103.0, 104.0, 102.0, 103.0),
    (101.0, 102.0, 100.0, 101.5),  # pivot: body top 101.5, low + 0.5 x ATR = 101.0
    (101.5, 102.5, 101.0, 102.0),
    (102.0, 103.0, 101.5, 102.8),
    (102.8, 104.0, 102.5, 103.5),
    (103.5, 103.6, 100.8, 101.2),
    (101.2, 101.5, 99.5, 100.2),
    (100.2, 100.5, 99.0, 99.8),
]


def bull_zone(candles: pd.DataFrame, as_of: int, atr: pd.Series | None = None) -> list[Zone]:
    swings = [s for s in st.find_swings(candles, 2, M15) if s.kind == st.LOW]
    zones = st.find_zones(candles, swings, flat_atr(candles) if atr is None else atr, as_of, "M15", M15)
    return zones


def bear_zone(candles: pd.DataFrame, as_of: int, atr: pd.Series | None = None) -> list[Zone]:
    swings = [s for s in st.find_swings(candles, 2, M15) if s.kind == st.HIGH]
    zones = st.find_zones(candles, swings, flat_atr(candles) if atr is None else atr, as_of, "M15", M15)
    return zones


# --- swings -----------------------------------------------------------------


def test_find_swings_marks_pivots_with_their_confirmation_close():
    highs = [10, 11, 12, 11, 10, 11, 12, 13, 12, 11]
    lows = [9, 10, 11, 10, 9, 10, 11, 12, 11, 10]
    found = st.find_swings(hl(highs, lows), 2, M15)
    assert found == [
        Swing("high", t(2), 12.0, closes_at(4), 2),
        Swing("low", t(4), 9.0, closes_at(6), 4),
        Swing("high", t(7), 13.0, closes_at(9), 7),
    ]
    # confirmed_at is the CLOSE of the k-th candle after the pivot: its open time + tf_seconds.
    assert found[0].confirmed_at == t(4) + M15


def test_equal_highs_on_the_left_kill_a_pivot_equal_on_the_right_do_not():
    # Flat top of equal highs at candles 2 and 3: one swing high, on the first candle.
    highs = [10, 10, 12, 12, 11, 10, 10]
    lows = [h - 5 for h in highs]
    found = [s for s in st.find_swings(hl(highs, lows), 2, M15) if s.kind == st.HIGH]
    assert [(s.index, s.price) for s in found] == [(2, 12.0)]


def test_flat_bottom_gives_one_swing_low_on_its_first_candle():
    lows = [10, 10, 8, 8, 9, 10, 10]
    highs = [lo + 5 for lo in lows]
    found = [s for s in st.find_swings(hl(highs, lows), 2, M15) if s.kind == st.LOW]
    assert [(s.index, s.price) for s in found] == [(2, 8.0)]


def test_equal_left_low_is_not_a_pivot():
    lows = [10, 8, 8, 9, 10, 11, 12]
    highs = [lo + 5 for lo in lows]
    found = [s for s in st.find_swings(hl(highs, lows), 2, M15) if s.kind == st.LOW]
    assert found == []  # candle 1 lacks 2 candles on its left; candle 2 ties candle 1 on its left


def test_an_outside_bar_is_both_a_swing_high_and_a_swing_low_high_first():
    highs = [10, 10, 15, 10, 10]
    lows = [9, 9, 5, 9, 9]
    found = st.find_swings(hl(highs, lows), 2, M15)
    assert [(s.kind, s.index) for s in found] == [("high", 2), ("low", 2)]
    assert found[0].confirmed_at == found[1].confirmed_at == closes_at(4)


def test_edges_and_short_frames_give_no_unconfirmed_swings():
    # The highest high is the last-but-one candle: it lacks its second right-hand candle.
    highs = [10, 9, 8, 9, 12, 11]
    lows = [h - 1 for h in highs]
    assert [s for s in st.find_swings(hl(highs, lows), 2, M15) if s.kind == st.HIGH] == []
    assert st.find_swings(hl([1, 2, 1, 2], [0, 1, 0, 1]), 2, M15) == []
    assert st.find_swings(hl([], []), 2, M15) == []


def test_k_changes_the_window_and_the_confirmation():
    highs = [1, 3, 2, 4, 2, 1, 0]
    lows = [h - 0.5 for h in highs]
    k1 = [s for s in st.find_swings(hl(highs, lows), 1, M15) if s.kind == st.HIGH]
    assert [(s.index, s.confirmed_at) for s in k1] == [(1, closes_at(2)), (3, closes_at(4))]
    k3 = [s for s in st.find_swings(hl(highs, lows), 3, M15) if s.kind == st.HIGH]
    assert [(s.index, s.confirmed_at) for s in k3] == [(3, closes_at(6))]


def test_no_swing_is_built_over_a_hole():
    highs = [10, 11, 12, 11, 10, 9, 8]
    lows = [h - 1 for h in highs]
    rows = [((h + lo) / 2, h, lo, (h + lo) / 2) for h, lo in zip(highs, lows)]
    gapless = [s for s in st.find_swings(frame(rows), 2, M15) if s.kind == st.HIGH]
    assert [s.index for s in gapless] == [2]
    holed = [t(0), t(1), t(2), t(3), t(5), t(6), t(7)]  # candle 4 is missing
    assert [s for s in st.find_swings(frame(rows, holed), 2, M15) if s.kind == st.HIGH] == []


def test_an_open_candle_never_confirms_a_swing():
    candles = hl([10, 11, 12, 11, 10], [9, 10, 11, 10, 9])
    candles["closed"] = [True, True, True, True, False]
    assert st.find_swings(candles, 2, M15) == []
    candles["closed"] = True
    assert [s.index for s in st.find_swings(candles, 2, M15)] == [2]


def test_find_swings_rejects_bad_input():
    candles = hl([10, 11, 12, 11, 10], [9, 10, 11, 10, 9])
    with pytest.raises(TypeError):
        st.find_swings(candles, 2)
    for bad_k in (0, -1, True, 1.5):
        with pytest.raises(ValueError):
            st.find_swings(candles, bad_k, M15)
    for bad_tf in (0, -900, True):
        with pytest.raises(ValueError):
            st.find_swings(candles, 2, bad_tf)
    with pytest.raises(ValueError):
        st.find_swings(candles.iloc[::-1].reset_index(drop=True), 2, M15)
    with pytest.raises(ValueError):
        st.find_swings(candles.drop(columns=["low"]), 2, M15)
    assert st.find_swings(candles, tf_seconds=M15) == st.find_swings(candles, 2, M15)


# --- structure --------------------------------------------------------------

UP_SWINGS = [
    swing("high", 2, 100.0),
    swing("low", 4, 95.0),
    swing("high", 6, 105.0),
    swing("low", 8, 98.0),
]


def test_higher_highs_and_higher_lows_are_up():
    s = st.structure_at(UP_SWINGS, closes_at(10))
    assert (s.state, s.reason) == (st.UP, "hh_hl")
    assert s.last_highs == (UP_SWINGS[0], UP_SWINGS[2])
    assert s.last_lows == (UP_SWINGS[1], UP_SWINGS[3])
    assert CYRILLIC.search(s.reason_mn) and "HH" in s.reason_mn and "HL" in s.reason_mn


def test_lower_highs_and_lower_lows_are_down():
    swings = [swing("high", 2, 105.0), swing("low", 4, 98.0), swing("high", 6, 100.0), swing("low", 8, 95.0)]
    s = st.structure_at(swings, closes_at(10))
    assert (s.state, s.reason) == (st.DOWN, "lh_ll")
    assert "LH" in s.reason_mn and "LL" in s.reason_mn


@pytest.mark.parametrize(
    ("h2", "l2", "reason"),
    [(105.0, 90.0, "hh_ll"), (95.0, 98.0, "lh_hl"), (100.0, 98.0, "eh_hl"), (105.0, 95.0, "hh_el")],
)
def test_mixed_or_equal_swings_are_sideways(h2, l2, reason):
    swings = [swing("high", 2, 100.0), swing("low", 4, 95.0), swing("high", 6, h2), swing("low", 8, l2)]
    s = st.structure_at(swings, closes_at(10))
    assert (s.state, s.reason) == (st.SIDEWAYS, reason)
    assert s.reason_mn.startswith("Хажуугийн хөдөлгөөн")


def test_fewer_than_two_highs_or_lows_is_insufficient():
    s = st.structure_at(UP_SWINGS[:3], closes_at(10))  # two highs, one low
    assert (s.state, s.reason) == (st.INSUFFICIENT, "insufficient_swings")
    assert len(s.last_highs) == 2 and len(s.last_lows) == 1
    assert CYRILLIC.search(s.reason_mn)
    assert st.structure_at([], closes_at(10)).state == st.INSUFFICIENT


def test_structure_uses_only_swings_confirmed_by_as_of():
    last = UP_SWINGS[3]
    before = st.structure_at(UP_SWINGS, last.confirmed_at - 1)
    assert before.state == st.INSUFFICIENT and len(before.last_lows) == 1
    assert st.structure_at(UP_SWINGS, last.confirmed_at).state == st.UP


def test_structure_takes_the_last_two_of_each_in_pivot_order():
    older = [swing("high", 0, 200.0), swing("low", 1, 50.0)]  # would make it down if counted
    shuffled = [UP_SWINGS[2], *older, UP_SWINGS[3], UP_SWINGS[0], UP_SWINGS[1]]
    s = st.structure_at(shuffled, closes_at(20))
    assert s.state == st.UP
    assert [x.index for x in s.last_highs] == [2, 6]


# --- zones: formation and range -----------------------------------------------


def test_a_swing_low_with_displacement_makes_a_bullish_zone():
    candles = frame(BULL_ROWS[:5])
    zones = bull_zone(candles, closes_at(4))
    assert len(zones) == 1
    z = zones[0]
    assert (z.side, z.tf, z.low, z.high, z.invalidation) == (st.BULLISH, "M15", 100.0, 101.0, 100.0)
    assert (z.swing_time, z.known_at) == (t(2), closes_at(4))
    assert (z.state, z.state_at) == (st.UNTOUCHED, None)
    assert CYRILLIC.search(z.reason_mn) and "M15" in z.reason_mn


def test_displacement_must_reach_one_atr_within_the_confirmation_candles():
    exact = frame(BULL_ROWS[:3] + [(101.5, 101.8, 101.0, 101.5), (101.5, 102.0, 101.2, 101.8)])
    assert len(bull_zone(exact, closes_at(4))) == 1  # rose exactly 2.0 = 1.0 x ATR
    short = frame(BULL_ROWS[:3] + [(101.5, 101.8, 101.0, 101.5), (101.5, 101.9, 101.2, 101.8)])
    assert bull_zone(short, closes_at(4)) == []  # rose 1.9 < 2.0
    # A big move after the confirmation candles does not count as displacement.
    late = frame(BULL_ROWS[:3] + [(101.5, 101.8, 101.0, 101.5), (101.5, 101.9, 101.2, 101.8), (102, 110, 101.9, 109)])
    assert bull_zone(late, closes_at(5)) == []


def test_zone_uses_the_atr_as_of_the_pivot_candle():
    candles = frame(BULL_ROWS[:5])
    atr = pd.Series([2.0, 2.0, 2.0, 50.0, 50.0])  # later ATR values do not matter
    assert len(bull_zone(candles, closes_at(4), atr)) == 1
    atr = pd.Series([2.0, 2.0, 2.5, 2.0, 2.0])  # at the pivot: 3.0 rise >= 2.5, range capped at 100 + 1.25
    z = bull_zone(candles, closes_at(4), atr)[0]
    assert z.high == pytest.approx(101.25)
    assert bull_zone(candles, closes_at(4), pd.Series([2.0, 2.0, 3.5, 2.0, 2.0])) == []
    assert bull_zone(candles, closes_at(4), pd.Series([2.0, 2.0, np.nan, 2.0, 2.0])) == []
    # The real ATR(14) has no value for the first 13 candles: no zone there.
    assert bull_zone(candles, closes_at(4), atr14(candles)) == []
    with pytest.raises(ValueError):
        bull_zone(candles, closes_at(4), pd.Series([2.0, 2.0]))


def test_bullish_zone_range_body_cap_and_minimum_thickness():
    body = frame(BULL_ROWS[:2] + [(100.6, 102.0, 100.0, 100.4)] + BULL_ROWS[3:5])
    assert bull_zone(body, closes_at(4))[0].high == pytest.approx(100.6)  # body top below low + 0.5 x ATR
    capped = frame(BULL_ROWS[:5])
    assert capped[["open", "close"]].iloc[2].max() == 101.5
    assert bull_zone(capped, closes_at(4))[0].high == pytest.approx(101.0)  # low + 0.5 x ATR
    thin = frame(BULL_ROWS[:2] + [(100.05, 102.0, 100.0, 100.1)] + BULL_ROWS[3:5])
    z = bull_zone(thin, closes_at(4))[0]
    assert (z.low, z.high) == (100.0, pytest.approx(100.2))  # at least 0.1 x ATR thick


def test_bearish_zone_mirrors_the_bullish_one():
    candles = mirror(frame(BULL_ROWS[:5]))
    zones = bear_zone(candles, closes_at(4))
    assert len(zones) == 1
    z = zones[0]
    assert z.side == st.BEARISH
    assert (z.low, z.high, z.invalidation) == (pytest.approx(299.0), 300.0, 300.0)
    assert (z.swing_time, z.known_at, z.state) == (t(2), closes_at(4), st.UNTOUCHED)
    thin = mirror(frame(BULL_ROWS[:2] + [(100.05, 102.0, 100.0, 100.1)] + BULL_ROWS[3:5]))
    z = bear_zone(thin, closes_at(4))[0]
    assert (z.low, z.high) == (pytest.approx(299.8), 300.0)
    short = mirror(frame(BULL_ROWS[:3] + [(101.5, 101.8, 101.0, 101.5), (101.5, 101.9, 101.2, 101.8)]))
    assert bear_zone(short, closes_at(4)) == []


def test_a_zone_exists_only_from_its_known_at():
    candles = frame(BULL_ROWS[:5])
    assert bull_zone(candles, closes_at(4) - 1) == []
    assert [z.known_at for z in bull_zone(candles, closes_at(4))] == [closes_at(4)]


# --- zones: state -------------------------------------------------------------


@pytest.mark.parametrize(
    ("as_of", "state", "state_at"),
    [
        (closes_at(5), st.UNTOUCHED, None),
        (closes_at(6) - 1, st.UNTOUCHED, None),  # candle 6 has not closed yet
        (closes_at(6), st.TESTED, closes_at(6)),
        (closes_at(7), st.TESTED, closes_at(6)),  # a wick below the low, close above: not broken
        (closes_at(8), st.BROKEN, closes_at(8)),
        (closes_at(8) + 7 * M15, st.BROKEN, closes_at(8)),
    ],
)
def test_bullish_zone_state_from_candles_closed_by_as_of(as_of, state, state_at):
    zones = bull_zone(frame(BULL_ROWS), as_of)
    assert len(zones) == 1
    assert (zones[0].state, zones[0].state_at) == (state, state_at)


@pytest.mark.parametrize(
    ("as_of", "state", "state_at"),
    [
        (closes_at(5), st.UNTOUCHED, None),
        (closes_at(6), st.TESTED, closes_at(6)),
        (closes_at(7), st.TESTED, closes_at(6)),
        (closes_at(8), st.BROKEN, closes_at(8)),
    ],
)
def test_bearish_zone_state_mirrors(as_of, state, state_at):
    zones = bear_zone(mirror(frame(BULL_ROWS)), as_of)
    mine = [z for z in zones if z.swing_time == t(2)]
    assert len(mine) == 1
    assert (mine[0].state, mine[0].state_at) == (state, state_at)


def test_a_close_exactly_at_the_invalidation_is_not_a_break():
    rows = BULL_ROWS[:6] + [(103.5, 103.6, 99.0, 100.0)]  # closes at the low 100.0
    z = bull_zone(frame(rows), closes_at(6))[0]
    assert (z.state, z.state_at) == (st.TESTED, closes_at(6))
    rows = BULL_ROWS[:6] + [(103.5, 103.6, 99.0, 99.99)]
    z = bull_zone(frame(rows), closes_at(6))[0]
    assert (z.state, z.state_at) == (st.BROKEN, closes_at(6))


def test_candles_up_to_the_confirmation_never_test_the_zone():
    # Candle 3 (a confirmation candle) dips into the zone; it closed before the zone was known.
    rows = BULL_ROWS[:3] + [(101.5, 102.5, 100.5, 102.0)] + BULL_ROWS[4:6]
    z = bull_zone(frame(rows), closes_at(5))[0]
    assert z.state == st.UNTOUCHED


def test_max_zones_keeps_the_newest_in_time_order():
    candles = walk(600, seed=3)
    swings = st.find_swings(candles, 2, M15)
    atr = atr14(candles)
    as_of = int(candles["time"].iloc[-1]) + M15
    every = st.find_zones(candles, swings, atr, as_of, "M15", M15, max_zones=None)
    assert len(every) > 12
    active = [z for z in every if z.state != st.BROKEN]
    for cap in (12, 3):
        capped = st.find_zones(candles, swings, atr, as_of, "M15", M15, max_zones=cap)
        # Only non-broken zones count toward the cap: the newest `cap` active zones are all there,
        # whatever number of newer zones broke; broken ones are kept for display, at most `cap`.
        assert [z for z in capped if z.state != st.BROKEN] == active[-cap:]
        assert sum(z.state == st.BROKEN for z in capped) <= cap
        assert all(z in every for z in capped)
    assert st.find_zones(candles, swings, atr, as_of, "M15", M15, max_zones=0) == []
    keys = [(z.known_at, z.swing_time, z.side) for z in every]
    assert keys == sorted(keys)
    assert {z.side for z in every} == {st.BULLISH, st.BEARISH}
    assert {z.state for z in every} == {st.UNTOUCHED, st.TESTED, st.BROKEN}
    for z in every:
        assert z.high - z.low > 0
        assert z.invalidation == (z.low if z.side == st.BULLISH else z.high)
    with pytest.raises(ValueError):
        st.find_zones(candles, swings, atr, as_of, "M15", M15, max_zones=-1)


# --- nearest ----------------------------------------------------------------


def test_nearest_support_and_resistance():
    far_support = zone(st.BULLISH, 90.0, 91.0, known_at=10)
    near_support = zone(st.BULLISH, 95.0, 96.0, known_at=20)
    broken_support = zone(st.BULLISH, 97.0, 98.0, st.BROKEN, known_at=30, state_at=40)
    bullish_above = zone(st.BULLISH, 101.0, 102.0, known_at=30)
    near_res = zone(st.BEARISH, 103.0, 104.0, st.TESTED, known_at=20, state_at=50)
    far_res = zone(st.BEARISH, 110.0, 111.0, known_at=10)
    bearish_below = zone(st.BEARISH, 92.0, 93.0, known_at=30)
    zones = [far_support, near_support, broken_support, bullish_above, near_res, far_res, bearish_below]
    assert st.nearest(zones, 100.0) == (near_support, near_res)
    assert st.nearest([], 100.0) == (None, None)
    assert st.nearest([broken_support, bearish_below], 100.0) == (None, None)


def test_nearest_counts_a_zone_containing_the_price():
    inside_support = zone(st.BULLISH, 99.0, 101.0, known_at=10)
    lower_support = zone(st.BULLISH, 97.0, 98.0, known_at=20)
    inside_res = zone(st.BEARISH, 99.5, 100.5, known_at=10)
    upper_res = zone(st.BEARISH, 102.0, 103.0, known_at=20)
    support, resistance = st.nearest([inside_support, lower_support, inside_res, upper_res], 100.0)
    assert (support, resistance) == (inside_support, inside_res)
    edge = zone(st.BULLISH, 98.0, 100.0, known_at=5)  # high == price
    assert st.nearest([edge, lower_support], 100.0)[0] == edge
    with pytest.raises(ValueError):
        st.nearest([edge], float("nan"))


# --- levels -------------------------------------------------------------------


def test_levels_take_the_nearest_swing_or_zone_edge_strictly_beyond_the_price():
    swings = [swing("high", 2, 105.0), swing("low", 4, 95.0), swing("high", 6, 110.0), swing("low", 8, 90.0)]
    as_of = closes_at(20)
    upper, lower = st.levels_at(swings, [], as_of, 100.0)
    assert upper == Level(105.0, st.SWING_HIGH, closes_at(4), "Батлагдсан оргил")
    assert lower == Level(95.0, st.SWING_LOW, closes_at(6), "Батлагдсан ёроол")
    bear = zone(st.BEARISH, 103.0, 104.0, known_at=closes_at(12))
    bull = zone(st.BULLISH, 96.0, 97.0, known_at=closes_at(12))
    upper, lower = st.levels_at(swings, [bear, bull], as_of, 100.0)
    assert (upper.price, upper.kind, upper.known_at) == (103.0, st.ZONE, closes_at(12))
    assert (lower.price, lower.kind, lower.known_at) == (97.0, st.ZONE, closes_at(12))
    assert CYRILLIC.search(upper.label_mn) and "M15" in upper.label_mn and "M15" in lower.label_mn
    # Strictly beyond: a level at the price itself does not count.
    upper, lower = st.levels_at(swings, [], as_of, 105.0)
    assert upper.price == 110.0 and lower.price == 95.0
    assert st.levels_at([], [], as_of, 100.0) == (None, None)


def test_levels_skip_unconfirmed_swings_unknown_and_broken_zones():
    swings = [swing("high", 2, 105.0), swing("high", 10, 101.0), swing("low", 4, 95.0)]
    as_of = closes_at(11)  # the swing high at candle 10 is confirmed at closes_at(12)
    assert st.levels_at(swings, [], as_of, 100.0)[0].price == 105.0
    assert st.levels_at(swings, [], closes_at(12), 100.0)[0].price == 101.0
    later = zone(st.BEARISH, 102.0, 103.0, known_at=closes_at(11) + 1)
    broken = zone(st.BULLISH, 97.0, 98.0, st.BROKEN, known_at=closes_at(8), state_at=closes_at(10))
    upper, lower = st.levels_at(swings, [later, broken], as_of, 100.0)
    assert (upper.price, lower.price) == (105.0, 95.0)
    # A zone that broke only after as_of was still a level at as_of.
    upper, lower = st.levels_at(swings, [broken], closes_at(9), 100.0)
    assert (lower.price, lower.kind) == (98.0, st.ZONE)


def test_a_swing_already_reached_since_its_confirmation_is_no_level():
    # Swing high 105 at candle 2 (confirmed at closes_at(4)); candle 6 trades up to 105.2, then the price
    # falls back to 100: 105 was taken and is no target; the swing high 110 (candle 8) still is.
    rows = [(100, 101, 99, 100)] * 12
    rows[6] = (103, 105.2, 102, 104)
    candles = frame(rows)
    swings = [swing("high", 2, 105.0), swing("high", 8, 110.0), swing("low", 4, 95.0)]
    as_of = closes_at(11)
    assert st.levels_at(swings, [], as_of, 100.0)[0].price == 105.0  # without candles: as before
    upper, lower = st.levels_at(swings, [], as_of, 100.0, candles=candles, tf_seconds=M15)
    assert upper.price == 110.0 and lower.price == 95.0
    assert [s.price for s in st.untaken(swings, candles, as_of, M15)] == [110.0, 95.0]
    # No look-ahead: at closes_at(5), before candle 6 closed, 105 was still untouched.
    assert st.levels_at(swings, [], closes_at(5), 100.0, candles=candles, tf_seconds=M15)[0].price == 105.0
    # A low taken the same way: candle 9 reaches 94.9.
    rows[9] = (97, 98, 94.9, 97)
    candles = frame(rows)
    assert st.levels_at(swings, [], as_of, 100.0, candles=candles, tf_seconds=M15)[1] is None


def test_broken_zones_never_push_an_older_active_zone_past_the_cap():
    candles = walk(600, seed=3)
    swings = st.find_swings(candles, 2, M15)
    atr = atr14(candles)
    as_of = int(candles["time"].iloc[-1]) + M15
    every = st.find_zones(candles, swings, atr, as_of, "M15", M15, max_zones=None)
    active = [z for z in every if z.state != st.BROKEN]
    broken_newest = sum(1 for z in every[-12:] if z.state == st.BROKEN)
    assert broken_newest > 0  # the fixture has broken zones among the newest twelve
    capped = st.find_zones(candles, swings, atr, as_of, "M15", M15)
    assert [z for z in capped if z.state != st.BROKEN] == active[-12:]  # all twelve newest active zones


def test_levels_tie_prefers_the_latest_known_then_the_swing():
    swings = [swing("high", 2, 105.0)]
    same_price_later = zone(st.BEARISH, 105.0, 106.0, known_at=closes_at(9))
    same_price_earlier = zone(st.BEARISH, 105.0, 106.0, known_at=closes_at(3))
    assert st.levels_at(swings, [same_price_later], closes_at(20), 100.0)[0].kind == st.ZONE
    assert st.levels_at(swings, [same_price_earlier], closes_at(20), 100.0)[0].kind == st.SWING_HIGH
    same_time = zone(st.BEARISH, 105.0, 106.0, known_at=closes_at(4))
    assert st.levels_at(swings, [same_time], closes_at(20), 100.0)[0].kind == st.SWING_HIGH


# --- no look-ahead ------------------------------------------------------------


def truncated(candles: pd.DataFrame, as_of: int, tf_seconds: int = M15) -> pd.DataFrame:
    """The candles that had closed by ``as_of``."""
    return candles[candles["time"] + tf_seconds <= as_of].reset_index(drop=True)


def analysis(candles: pd.DataFrame, as_of: int, max_zones: int | None):
    """Swings, structure, zones, nearest zones and levels as known at ``as_of`` from the given candles."""
    swings = st.known_swings(st.find_swings(candles, 2, M15), as_of)
    zones = st.find_zones(candles, swings, atr14(candles), as_of, "M15", M15, max_zones)
    known = candles[candles["time"] + M15 <= as_of]
    price = float(known["close"].iloc[-1]) if len(known) else 0.0
    return swings, st.structure_at(swings, as_of), zones, st.nearest(zones, price), st.levels_at(swings, zones, as_of, price)


def check_no_look_ahead(candles: pd.DataFrame, moments: list[int], max_zones: int | None) -> int:
    """Truncated at t == full data judged at t == full data with every later candle scrambled."""
    rng = np.random.default_rng(11)
    full_swings = st.find_swings(candles, 2, M15)
    full_atr = atr14(candles)
    checked_zones = 0
    for as_of in moments:
        cut = truncated(candles, as_of)
        expected = analysis(cut, as_of, max_zones)
        swings_cut, _, zones_cut, _, _ = expected
        assert swings_cut == [s for s in full_swings if s.confirmed_at <= as_of]
        assert st.find_swings(cut, 2, M15) == swings_cut  # every swing in the cut is already confirmed
        zones_full = st.find_zones(candles, full_swings, full_atr, as_of, "M15", M15, max_zones)
        assert zones_full == zones_cut
        assert st.structure_at(full_swings, as_of) == expected[1]
        assert analysis(candles, as_of, max_zones) == expected
        # Scramble everything that closes after as_of: nothing known at as_of may change.
        later = candles["time"] + M15 > as_of
        scrambled = candles.copy()
        noise = rng.normal(0.0, 25.0, int(later.sum()))
        for column in ("open", "high", "low", "close"):
            scrambled.loc[later, column] = scrambled.loc[later, column].to_numpy() + noise
        scrambled.loc[later, "high"] = scrambled.loc[later, ["open", "high", "low", "close"]].max(axis=1)
        scrambled.loc[later, "low"] = scrambled.loc[later, ["open", "high", "low", "close"]].min(axis=1)
        assert analysis(scrambled, as_of, max_zones) == expected
        checked_zones += len(zones_cut)
    return checked_zones


def test_no_look_ahead_on_synthetic_candles():
    candles = walk(260, seed=7)
    closes = [int(x) + M15 for x in candles["time"]]
    moments = closes[::3] + [c - 1 for c in closes[1::7]] + [c + 400 for c in closes[2::11]]
    assert check_no_look_ahead(candles, moments, max_zones=None) > 0
    assert check_no_look_ahead(candles, closes[150::9], max_zones=st.MAX_ZONES) > 0


def test_no_look_ahead_on_a_slice_of_real_m15_history():
    if not HISTORY_CSV.exists():
        pytest.skip("data/binance_XAUUSDT_M15_history.csv is not present")
    candles = pd.read_csv(HISTORY_CSV, skiprows=range(1, 20_001), nrows=1_200)
    assert len(candles) == 1_200 and bool(candles["closed"].all())
    closes = [int(x) + M15 for x in candles["time"]]
    moments = closes[30::37] + [closes[-1]]
    assert check_no_look_ahead(candles, moments, max_zones=st.MAX_ZONES) > 0
    # The slice has real structure: zones of both sides and in every state.
    swings = st.find_swings(candles, 2, M15)
    every = st.find_zones(candles, swings, atr14(candles), closes[-1], "M15", M15, max_zones=None)
    assert {z.side for z in every} == {st.BULLISH, st.BEARISH}
    assert {z.state for z in every} == {st.UNTOUCHED, st.TESTED, st.BROKEN}
    assert st.structure_at(swings, closes[-1]).state in {st.UP, st.DOWN, st.SIDEWAYS}


def test_dataclasses_are_frozen_and_serialisable():
    s = swing("high", 2, 100.0)
    with pytest.raises(Exception):
        s.price = 1.0  # type: ignore[misc]
    assert s.to_dict() == {"kind": "high", "time": t(2), "price": 100.0, "confirmed_at": closes_at(4), "index": 2}
    z = zone(st.BULLISH, 1.0, 2.0, known_at=10)
    assert set(z.to_dict()) == {
        "side", "tf", "low", "high", "swing_time", "known_at", "reason_mn", "invalidation", "state", "state_at",
    }  # fmt: skip
    assert st.structure_at(UP_SWINGS, closes_at(10)).to_dict()["state"] == st.UP
    assert Level(1.0, st.ZONE, 5, "x").to_dict() == {"price": 1.0, "kind": "zone", "known_at": 5, "label_mn": "x"}
