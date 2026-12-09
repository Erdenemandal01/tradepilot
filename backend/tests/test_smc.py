"""Tests for core/smc.py: BOS / CHoCH, order blocks, fair value gaps, liquidity pools, sweeps, kill zones,
New York time across DST changes, no look-ahead and speed."""

from __future__ import annotations

import re
import time as clock
from datetime import date, datetime, timedelta
from datetime import time as wall
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from backend.app.core import indicators as ind
from backend.app.core import sessions
from backend.app.core import smc
from backend.app.core import structure as st
from backend.app.core.smc import FVG, Break, KillZone, OrderBlock, Pool, Sweep
from backend.app.core.structure import Swing

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    NY = ZoneInfo("America/New_York")
except (ImportError, ZoneInfoNotFoundError):  # pragma: no cover - no time-zone data on this machine
    NY = None

needs_tz = pytest.mark.skipif(NY is None, reason="zoneinfo has no America/New_York data here")

M15 = 900
H1 = 3600
START = 1_794_000_000 - 1_794_000_000 % 3600  # an exact hour
HISTORY_CSV = Path(__file__).resolve().parents[2] / "data" / "binance_XAUUSDT_M15_history.csv"
CYRILLIC = re.compile("[А-Яа-яЁёӨөҮү]")


# --- helpers ----------------------------------------------------------------


def t(i: int, step: int = M15) -> int:
    """Open time of candle i."""
    return START + i * step


def closes_at(i: int, step: int = M15) -> int:
    """Close time of candle i."""
    return START + (i + 1) * step


def frame(rows: list[tuple[float, float, float, float]], times: list[int] | None = None,
          closed: list[bool] | None = None) -> pd.DataFrame:  # fmt: skip
    """Candles from (open, high, low, close) rows, one every 15 minutes from START unless ``times`` is given."""
    data = {
        "time": times if times is not None else [t(i) for i in range(len(rows))],
        "open": [r[0] for r in rows],
        "high": [r[1] for r in rows],
        "low": [r[2] for r in rows],
        "close": [r[3] for r in rows],
    }
    if closed is not None:
        data["closed"] = closed
    return pd.DataFrame(data)


def path(closes: list[float], wick: float = 0.25) -> list[tuple[float, float, float, float]]:
    """Rows where each candle opens at the previous close, with a wick on both sides."""
    rows = []
    for i, c in enumerate(closes):
        o = closes[i - 1] if i else c
        rows.append((float(o), max(o, c) + wick, min(o, c) - wick, float(c)))
    return rows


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


def walk(n: int, seed: int, start: int = START, step: int = M15) -> pd.DataFrame:
    """A random walk of candles with wicks."""
    rng = np.random.default_rng(seed)
    closes = 2000.0 + np.cumsum(rng.normal(0.0, 2.0, n))
    opens = np.concatenate([[2000.0], closes[:-1]])
    highs = np.maximum(opens, closes) + rng.exponential(1.0, n)
    lows = np.minimum(opens, closes) - rng.exponential(1.0, n)
    return pd.DataFrame(
        {
            "time": start + np.arange(n, dtype=np.int64) * step,
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": 1.0,
            "closed": True,
        }
    )


def ny(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> int:
    """UTC seconds of a New York wall time (zoneinfo, fold 0)."""
    return int(datetime(year, month, day, hour, minute, tzinfo=NY).timestamp())


def hourly(start: int, hours: int, overrides: dict[int, tuple[float, float, float, float]] | None = None,
           drop: set[int] | None = None) -> pd.DataFrame:  # fmt: skip
    """Flat H1 candles (100, 100.5, 99.5, 100) from ``start``; ``overrides`` replace the row opened at a time."""
    overrides = overrides or {}
    drop = drop or set()
    times = [start + h * H1 for h in range(hours) if start + h * H1 not in drop]
    rows = [overrides.get(x, (100.0, 100.5, 99.5, 100.0)) for x in times]
    return frame(rows, times)


def swings_of(candles: pd.DataFrame, step: int = M15) -> list[Swing]:
    return st.find_swings(candles, 2, step)


# A zigzag (wicks 0.25). Swings (k = 2): high 3 (106.25, confirmed at close 5), low 6 (102.75, close 8),
# high 9 (109.25, close 11), low 15 (99.75, close 17), high 18 (103.25, close 20).
# Breaks: 8 closes above high 3 (first break, no earlier structure: BOS), 14 closes below low 6 (CHoCH),
# 19 closes below low 15 (BOS), 21 closes above high 18 (CHoCH; the older, higher high 9 is no longer the level).
ZIGZAG = [100, 102, 104, 106, 105, 104, 103, 105, 107, 109, 108, 107, 106, 104, 102, 100, 101, 102, 103, 99, 97, 104]


def zigzag() -> pd.DataFrame:
    return frame(path(ZIGZAG))


def zig_breaks(candles: pd.DataFrame | None = None, as_of: int | None = None) -> list[Break]:
    candles = zigzag() if candles is None else candles
    as_of = closes_at(len(candles) - 1) if as_of is None else as_of
    return smc.breaks(candles, swings_of(candles), as_of, "M15", M15)


def summary(items) -> list[tuple]:
    return [(b.kind, b.direction, b.level, b.swing_time, b.time, b.known_at) for b in items]


# --- breaks: BOS and CHoCH --------------------------------------------------


def test_swings_of_the_zigzag_are_as_designed():
    found = [(s.kind, s.index, s.price, s.confirmed_at) for s in swings_of(zigzag())]
    assert found == [
        ("high", 3, 106.25, closes_at(5)),
        ("low", 6, 102.75, closes_at(8)),
        ("high", 9, 109.25, closes_at(11)),
        ("low", 15, 99.75, closes_at(17)),
        ("high", 18, 103.25, closes_at(20)),
    ]


def test_breaks_of_the_zigzag_bos_choch_bos_choch():
    found = zig_breaks()
    assert summary(found) == [
        ("bos", "bullish", 106.25, t(3), t(8), closes_at(8)),
        ("choch", "bearish", 102.75, t(6), t(14), closes_at(14)),
        ("bos", "bearish", 99.75, t(15), t(19), closes_at(19)),
        ("choch", "bullish", 103.25, t(18), t(21), closes_at(21)),
    ]
    assert [b.label for b in found] == ["BOS", "CHoCH", "BOS", "CHoCH"]
    assert all(b.tf == "M15" and CYRILLIC.search(b.reason_mn) for b in found)
    assert "тодорхойгүй" in found[0].reason_mn  # the first break had no structure before it
    assert "102.75" in found[1].reason_mn and "доош" in found[1].reason_mn


def test_breaks_mirror_for_a_mirrored_market():
    mirrored = mirror(zigzag())
    found = smc.breaks(mirrored, swings_of(mirrored), closes_at(21), "M15", M15)
    flip = {"bullish": "bearish", "bearish": "bullish"}
    assert summary(found) == [(k, flip[d], 400.0 - lvl, s, tm, ka) for k, d, lvl, s, tm, ka in summary(zig_breaks())]


def test_breaks_appear_only_from_the_breaking_close():
    candles = zigzag()
    assert zig_breaks(candles, closes_at(8) - 1) == []
    assert len(zig_breaks(candles, closes_at(8))) == 1
    assert len(zig_breaks(candles, closes_at(14) - 1)) == 1
    assert len(zig_breaks(candles, closes_at(14))) == 2
    # Breaks never change once known: an earlier answer is a prefix of a later one.
    final = zig_breaks(candles)
    for i in range(len(candles)):
        assert zig_breaks(candles, closes_at(i)) == [b for b in final if b.known_at <= closes_at(i)]


def test_a_close_at_the_level_or_a_wick_beyond_is_no_break():
    rows = path(ZIGZAG)
    rows[8] = (105.0, 107.5, 104.75, 106.25)  # wick above high 3 (106.25), close exactly at it
    rows[9] = (106.25, 109.25, 106.0, 109.0)
    candles = frame(rows)
    found = zig_breaks(candles)
    assert found[0].time == t(9) and found[0].level == 106.25  # the break moved to the next close above
    assert t(8) not in [b.time for b in found]


def test_each_swing_breaks_once_and_a_newer_swing_replaces_the_level():
    found = zig_breaks()
    # Candles 9 and 10 also close above high 3: no second break of it.
    assert [b.swing_time for b in found if b.direction == "bullish"] == [t(3), t(18)]
    # Candle 21 closes at 104: above high 18 (103.25) but far below the older high 9 (109.25), which is no
    # longer the level once high 18 is confirmed.
    assert found[-1].level == 103.25


def test_an_open_candle_never_breaks():
    rows = path(ZIGZAG[:21]) + [(97.0, 120.25, 96.75, 120.0)]
    candles = frame(rows, closed=[True] * 21 + [False])
    found = smc.breaks(candles, swings_of(candles), closes_at(30), "M15", M15)
    assert [b.time for b in found] == [t(8), t(14), t(19)]


def manual_swings(prices: list[tuple[str, float]]) -> list[Swing]:
    """Swings before the frame: pivots at t(-12), t(-10), ... confirmed 3 candles later."""
    out = []
    for n, (kind, price) in enumerate(prices):
        i = -12 + 2 * n
        out.append(Swing(kind, t(i), price, closes_at(i + 2), 0))
    return out


UP_SWINGS = manual_swings([("high", 105.0), ("low", 95.0), ("high", 110.0), ("low", 100.0)])  # HH + HL
DOWN_SWINGS = manual_swings([("high", 110.0), ("low", 100.0), ("high", 105.0), ("low", 95.0)])  # LH + LL
SIDEWAYS_SWINGS = manual_swings([("high", 105.0), ("low", 95.0), ("high", 110.0), ("low", 90.0)])  # HH + LL


@pytest.mark.parametrize(
    "swings, close, expected",
    [
        (UP_SWINGS, 110.5, ("bos", "bullish")),  # an up structure breaking its high continues it
        (UP_SWINGS, 99.5, ("choch", "bearish")),  # breaking its low is the first break against it
        (DOWN_SWINGS, 94.5, ("bos", "bearish")),
        (DOWN_SWINGS, 105.5, ("choch", "bullish")),
        (SIDEWAYS_SWINGS, 110.5, ("bos", "bullish")),  # no up / down structure: nothing to change
    ],
)
def test_the_first_break_is_judged_against_the_structure_before_it(swings, close, expected):
    rows = [(102.0, 102.5, 101.5, 102.0), (102.0, max(102.0, close) + 0.25, min(102.0, close) - 0.25, close)]
    found = smc.breaks(frame(rows), swings, closes_at(1), "M15", M15)
    assert [(b.kind, b.direction) for b in found] == [expected]
    assert found[0].time == t(1) and found[0].known_at == closes_at(1)


def test_a_candle_breaking_both_ways_lists_the_bullish_break_first():
    swings = [Swing("high", t(-8), 100.0, t(-5), 0), Swing("low", t(-6), 105.0, t(-3), 0)]
    found = smc.breaks(frame([(103.0, 103.5, 101.5, 102.0)]), swings, closes_at(0), "M15", M15)
    assert [(b.kind, b.direction) for b in found] == [("bos", "bullish"), ("choch", "bearish")]


def test_a_swing_confirmed_after_as_of_is_not_used():
    candles = zigzag()
    swings = swings_of(candles)
    # At the close of candle 7 the low 6 is not confirmed yet (close 8): no bearish break can name it.
    assert smc.breaks(candles, swings, closes_at(7), "M15", M15) == []


# --- order blocks -----------------------------------------------------------


def zig_blocks(as_of: int = closes_at(21), max_items: int | None = 10, candles: pd.DataFrame | None = None):
    candles = zigzag() if candles is None else candles
    found = smc.breaks(candles, swings_of(candles), as_of, "M15", M15)
    return smc.order_blocks(candles, found, flat_atr(candles), as_of, "M15", M15, max_items)


def block_summary(items) -> list[tuple]:
    return [(o.direction, o.low, o.high, o.candle_time, o.known_at, o.state, o.state_at) for o in items]


def test_order_blocks_of_the_zigzag():
    assert block_summary(zig_blocks()) == [
        # Break 8: leg from the low at 6 (first of equal lows 6 and 7); 6 is the last bearish candle.
        ("bullish", 102.75, 104.25, t(6), closes_at(8), "broken", closes_at(14)),
        # Break 14: leg from the high at 9 (first of equal highs 9 and 10); 9 is the last bullish candle.
        ("bearish", 106.75, 109.25, t(9), closes_at(14), "untouched", None),
        # Break 19: leg from the high at 18; candle 21 trades into the block and closes above it.
        ("bearish", 101.75, 103.25, t(18), closes_at(19), "broken", closes_at(21)),
        ("bullish", 96.75, 99.25, t(20), closes_at(21), "untouched", None),
    ]
    blocks = zig_blocks()
    assert all(o.tf == "M15" and CYRILLIC.search(o.reason_mn) for o in blocks)
    assert "2.1 ATR" in blocks[0].reason_mn  # the leg from the low 102.75 to the breaking close 107: 4.25 / ATR 2


@pytest.mark.parametrize(
    "as_of, state, state_at",
    [
        (closes_at(8), "untouched", None),  # candle 7 dips into the block before the break: not counted
        (closes_at(12), "untouched", None),
        (closes_at(13), "tested", closes_at(13)),  # low 103.75 trades into [102.75, 104.25]
        (closes_at(14) - 1, "tested", closes_at(13)),
        (closes_at(14), "broken", closes_at(14)),  # close 102 below the far side 102.75
    ],
)
def test_order_block_state_and_its_time(as_of, state, state_at):
    first = zig_blocks(as_of, max_items=None)[0]
    assert (first.candle_time, first.state, first.state_at) == (t(6), state, state_at)


def test_an_order_block_exists_only_from_its_break():
    assert zig_blocks(closes_at(8) - 1) == []
    assert [o.candle_time for o in zig_blocks(closes_at(8))] == [t(6)]


def test_order_blocks_mirror():
    candles = mirror(zigzag())
    got = block_summary(zig_blocks(candles=candles))
    flip = {"bullish": "bearish", "bearish": "bullish"}
    want = [(flip[d], 400.0 - hi, 400.0 - lo, ct, ka, s, sa) for d, lo, hi, ct, ka, s, sa in block_summary(zig_blocks())]
    assert got == want


def test_a_close_at_the_far_side_tests_but_does_not_break():
    rows = path(ZIGZAG[:15]) + [(102.0, 109.5, 101.75, 109.25), (109.25, 109.75, 109.0, 109.5)]
    candles = frame(rows)
    at_edge = [o for o in zig_blocks(closes_at(15), None, candles) if o.candle_time == t(9)][0]
    assert (at_edge.state, at_edge.state_at) == ("tested", closes_at(15))
    beyond = [o for o in zig_blocks(closes_at(16), None, candles) if o.candle_time == t(9)][0]
    assert (beyond.state, beyond.state_at) == ("broken", closes_at(16))


def test_max_items_keeps_the_newest_active_blocks_and_broken_ones_never_push_them_out():
    def times(items):
        return [o.candle_time for o in items]

    assert times(zig_blocks(max_items=1)) == [t(20)]
    # The broken block of break 19 is newer than the active one of break 14 but does not push it out.
    assert times(zig_blocks(max_items=2)) == [t(9), t(18), t(20)]
    assert times(zig_blocks(max_items=0)) == []
    assert times(zig_blocks(max_items=None)) == [t(6), t(9), t(18), t(20)]


def capped(full: list, max_items: int, done: str) -> list:
    """Reference: newest first, only items not in state ``done`` count; ``done`` ones kept up to max_items."""
    kept, active, finished = [], 0, 0
    for item in reversed(full):
        if active >= max_items:
            break
        if item.state == done:
            if finished >= max_items:
                continue
            finished += 1
        else:
            active += 1
        kept.append(item)
    return kept[::-1]


def test_max_items_on_a_random_walk_matches_the_rule():
    candles = walk(900, seed=3)
    as_of = closes_at(899)
    swings = swings_of(candles)
    found = smc.breaks(candles, swings, as_of, "M15", M15)
    full = smc.order_blocks(candles, found, atr14(candles), as_of, "M15", M15, None)
    assert {o.state for o in full} == {"untouched", "tested", "broken"}
    for m in (1, 3, 5, 10):
        got = smc.order_blocks(candles, found, atr14(candles), as_of, "M15", M15, m)
        assert got == capped(full, m, "broken")
        assert sum(o.state != "broken" for o in got) <= m and sum(o.state == "broken" for o in got) <= m


def test_two_breaks_naming_one_candle_give_one_block_the_earlier():
    candles = zigzag()
    real = zig_breaks(candles)[0]  # break 8 of high 3: block at candle 6
    # A later (made-up) break of the same swing whose leg also ends at candle 6.
    later = Break("bos", "bullish", 106.25, t(3), t(9), closes_at(9))
    blocks = smc.order_blocks(candles, [later, real, real], flat_atr(candles), closes_at(21), "M15", M15, None)
    assert [(o.candle_time, o.known_at) for o in blocks] == [(t(6), closes_at(8))]


def test_no_block_without_a_bearish_candle_in_the_leg():
    candles = zigzag()
    made_up = Break("bos", "bullish", 102.75, t(7), t(9), closes_at(9))  # candles 7 and 8 are both bullish
    assert smc.order_blocks(candles, [made_up], flat_atr(candles), closes_at(21), "M15", M15) == []
    outside = Break("bos", "bullish", 1.0, t(-5), t(9), closes_at(9))  # the swing is not in the frame
    assert smc.order_blocks(candles, [outside], flat_atr(candles), closes_at(21), "M15", M15) == []


def test_order_blocks_without_an_atr_still_work_without_the_size_text():
    candles = zigzag()
    found = zig_breaks(candles)
    nan_atr = pd.Series([np.nan] * len(candles))
    blocks = smc.order_blocks(candles, found, nan_atr, closes_at(21), "M15", M15)
    assert [o.candle_time for o in blocks] == [t(6), t(9), t(18), t(20)]
    assert all("ATR" not in o.reason_mn for o in blocks)
    # atr=None: ATR(14) of the closed candles (NaN for the first 13 rows here, so the same blocks).
    assert [o.candle_time for o in smc.order_blocks(candles, found, None, closes_at(21), "M15", M15)] == [
        t(6), t(9), t(18), t(20),
    ]  # fmt: skip


# --- fair value gaps --------------------------------------------------------

# A bullish gap [101, 102] (candle 0 high 101, candle 2 low 102), size 1.0 = 0.5 x ATR 2.
# Candle 3 reaches exactly 102 (not inside), 4 dips to 101.5 (partly filled), 5 reaches 101 (filled).
FVG_ROWS = [
    (100.0, 101.0, 99.0, 100.5),
    (100.5, 104.0, 100.5, 103.75),
    (103.75, 105.0, 102.0, 104.5),
    (104.5, 104.75, 102.0, 103.5),
    (103.5, 103.75, 101.5, 102.5),
    (102.5, 103.25, 101.0, 101.25),
]


def gaps(candles: pd.DataFrame, as_of: int, atr: pd.Series | None = None, **kw) -> list[FVG]:
    return smc.fair_value_gaps(candles, flat_atr(candles) if atr is None else atr, as_of, "M15", M15, **kw)


def gap_summary(items) -> list[tuple]:
    return [(g.direction, g.low, g.high, g.time, g.known_at, g.state, g.state_at) for g in items]


@pytest.mark.parametrize(
    "as_of, state, state_at",
    [
        (closes_at(2), "open", None),
        (closes_at(3), "open", None),  # a low exactly at the gap's high is not inside
        (closes_at(4), "partly_filled", closes_at(4)),
        (closes_at(5) - 1, "partly_filled", closes_at(4)),
        (closes_at(5), "filled", closes_at(5)),  # a low exactly at the gap's low fills it
    ],
)
def test_bullish_gap_and_its_states(as_of, state, state_at):
    assert gap_summary(gaps(frame(FVG_ROWS), as_of)) == [("bullish", 101.0, 102.0, t(1), closes_at(2), state, state_at)]


def test_bearish_gap_mirrors():
    found = gaps(mirror(frame(FVG_ROWS)), closes_at(5))
    assert gap_summary(found) == [("bearish", 298.0, 299.0, t(1), closes_at(2), "filled", closes_at(5))]
    assert gap_summary(gaps(mirror(frame(FVG_ROWS)), closes_at(4)))[0][5:] == ("partly_filled", closes_at(4))
    assert all(CYRILLIC.search(g.reason_mn) and g.tf == "M15" for g in found)


def test_a_gap_is_known_only_at_the_third_close():
    candles = frame(FVG_ROWS)
    assert gaps(candles, closes_at(2) - 1) == []
    open_third = frame(FVG_ROWS[:3], closed=[True, True, False])
    assert gaps(open_third, closes_at(10)) == []


def test_gap_size_against_min_atr():
    candles = frame(FVG_ROWS)
    assert len(gaps(candles, closes_at(2), min_atr=0.5)) == 1  # 1.0 >= 0.5 x 2 (equal is kept)
    assert gaps(candles, closes_at(2), min_atr=0.51) == []
    assert len(gaps(candles, closes_at(2), min_atr=0.0)) == 1
    assert gaps(candles, closes_at(2), atr=pd.Series([np.nan] * 6)) == []  # no ATR: no judgement, no gap


def test_touching_wicks_or_a_hole_make_no_gap():
    rows = list(FVG_ROWS)
    rows[2] = (103.75, 105.0, 101.0, 104.5)  # third low == first high: no gap
    assert gaps(frame(rows), closes_at(5)) == []
    holed = frame(FVG_ROWS, times=[t(0), t(1), t(3), t(4), t(5), t(6)])
    assert gaps(holed, closes_at(6)) == []


# A staircase: every three candles leave a bullish gap (middles 1-4); candle 6 drops to 24 and fills the
# gaps of middles 3 [25, 40] and 4 [35, 50], enters the one of middle 2 [15, 30] and misses middle 1 [5, 20].
STAIRS = [(10.0 * i + 1, 10.0 * i + 5, 10.0 * i, 10.0 * i + 4) for i in range(6)] + [(54.0, 56.0, 24.0, 30.0)]


def test_fvg_max_items_keeps_the_newest_not_filled_gaps():
    candles = frame(STAIRS)
    full = gaps(candles, closes_at(6), max_items=None)
    assert [(g.time, g.state) for g in full] == [
        (t(1), "open"), (t(2), "partly_filled"), (t(3), "filled"), (t(4), "filled"),
    ]  # fmt: skip
    assert [g.time for g in gaps(candles, closes_at(6), max_items=1)] == [t(2), t(4)]
    assert gaps(candles, closes_at(6), max_items=2) == full
    assert gaps(candles, closes_at(6), max_items=0) == []
    assert [g.state for g in gaps(candles, closes_at(5), max_items=None)] == ["open"] * 4


def test_fvg_max_items_on_a_random_walk_matches_the_rule():
    candles = walk(900, seed=5)
    full = smc.fair_value_gaps(candles, atr14(candles), closes_at(899), "M15", M15, max_items=None)
    assert {g.state for g in full} == {"open", "partly_filled", "filled"}
    assert {g.direction for g in full} == {"bullish", "bearish"}
    for m in (1, 4, 10):
        got = smc.fair_value_gaps(candles, atr14(candles), closes_at(899), "M15", M15, max_items=m)
        assert got == capped(full, m, "filled")


# --- liquidity: equal highs and lows ----------------------------------------


def eq_rows(n: int, peaks: dict[int, float] | None = None) -> list[tuple[float, float, float, float]]:
    """A rise, then a repeating top: swing highs at 3, 7, 11 ... (106.25 unless ``peaks`` says otherwise) and
    swing lows at 5, 9, 13 ... (102.75)."""
    rows = [(100.0, 100.25, 99.75, 100.0), (100.0, 102.25, 99.75, 102.0), (102.0, 104.25, 101.75, 104.0)]
    block = [(104.0, 106.25, 103.75, 106.0), (106.0, 106.25, 104.75, 105.0),
             (105.0, 105.25, 102.75, 103.0), (103.0, 104.25, 102.75, 104.0)]  # fmt: skip
    while len(rows) < n:
        rows.append(block[(len(rows) - 3) % 4])
    peaks = peaks or {}
    for i, high in peaks.items():
        o, _h, lo, c = rows[i]
        rows[i] = (o, high, lo, min(c, high))
        _o, h1, lo1, c1 = rows[i + 1]  # the next candle opens at that close and stays at or below the peak
        rows[i + 1] = (min(c, high), min(h1, high), lo1, c1)
    return rows[:n]


def pools_of(candles: pd.DataFrame, as_of: int, kind: str | None = None, tol_atr: float = 0.125,
             atr: pd.Series | None = None, step: int = M15) -> list[Pool]:  # fmt: skip
    found = smc.liquidity(candles, swings_of(candles, step), as_of, "M15", step, tol_atr,
                          atr=flat_atr(candles) if atr is None else atr)  # fmt: skip
    return [p for p in found if kind is None or p.kind == kind]


def pool_summary(items) -> list[tuple]:
    return [(p.side, p.price, p.kind, p.known_at, p.swept_at, p.start_time, p.count) for p in items]


def test_two_equal_swing_highs_make_a_buy_side_pool():
    candles = frame(eq_rows(12))
    found = pools_of(candles, closes_at(11), "equal_highs")
    assert pool_summary(found) == [("buy", 106.25, "equal_highs", closes_at(9), None, t(3), 2)]
    assert found[0].label == "BSL" and CYRILLIC.search(found[0].reason_mn)
    assert pools_of(candles, closes_at(9) - 1, "equal_highs") == []  # the second high is confirmed at close 9


@pytest.mark.parametrize("peak, pooled", [(106.5, True), (106.75, False), (106.0, True), (105.75, False)])
def test_equal_highs_tolerance_is_tol_atr_times_atr(peak, pooled):
    # tol_atr 0.125 x ATR 2 = 0.25: a difference of exactly 0.25 still counts.
    candles = frame(eq_rows(12, {7: peak}))
    found = pools_of(candles, closes_at(11), "equal_highs")
    assert bool(found) == pooled
    if pooled:
        assert found[0].price == max(106.25, peak)


def test_equal_lows_mirror_into_a_sell_side_pool():
    candles = mirror(frame(eq_rows(12)))
    found = pools_of(candles, closes_at(11), "equal_lows")
    assert pool_summary(found) == [("sell", 293.75, "equal_lows", closes_at(9), None, t(3), 2)]
    assert found[0].label == "SSL"


def test_a_third_equal_high_extends_the_pool():
    candles = frame(eq_rows(14))
    assert pool_summary(pools_of(candles, closes_at(12), "equal_highs")) == [
        ("buy", 106.25, "equal_highs", closes_at(9), None, t(3), 2),  # high 11 is not confirmed yet
    ]
    assert pool_summary(pools_of(candles, closes_at(13), "equal_highs")) == [
        ("buy", 106.25, "equal_highs", closes_at(9), None, t(3), 3),
    ]
    lower = frame(eq_rows(14, {11: 106.0}))  # lower but within the tolerance: joins, the price stays
    assert pool_summary(pools_of(lower, closes_at(13), "equal_highs"))[0][1:] == (
        106.25, "equal_highs", closes_at(9), None, t(3), 3,
    )  # fmt: skip


def test_a_pool_swept_before_the_next_equal_high_is_not_extended():
    # High 11 at 106.5: its own candle passes the pool (106.25) before the swing is confirmed (close 13).
    candles = frame(eq_rows(14, {11: 106.5}))
    found = pools_of(candles, closes_at(13), "equal_highs")
    assert pool_summary(found) == [("buy", 106.25, "equal_highs", closes_at(9), closes_at(11), t(3), 2)]
    # ... and that candle closed back below: a stop-loss hunt of the equal highs.
    hunts = smc.sweeps(candles, found, closes_at(13), "M15", M15)
    assert [(s.side, s.pool_kind, s.level, s.extreme, s.time, s.known_at, s.direction) for s in hunts] == [
        ("buy", "equal_highs", 106.25, 106.5, t(11), closes_at(11), "bearish"),
    ]


def test_only_consecutive_swing_highs_are_compared():
    # Highs 106.25, 105.5, 106.25: the middle one breaks the pair.
    candles = frame(eq_rows(14, {7: 105.5}))
    assert [s.price for s in swings_of(candles) if s.kind == "high"] == [106.25, 105.5, 106.25]
    assert pools_of(candles, closes_at(13), "equal_highs") == []


def test_equal_pool_needs_a_finite_atr():
    candles = frame(eq_rows(12))
    assert pools_of(candles, closes_at(11), "equal_highs", atr=pd.Series([np.nan] * 12)) == []
    # Default ATR(14) of the candles: unknown before row 13, so these early swings make no pool.
    default = smc.liquidity(candles, swings_of(candles), closes_at(11), "M15", M15, 0.125)
    assert [p for p in default if p.kind == "equal_highs"] == []


def test_a_later_wick_above_sweeps_the_pool():
    rows = eq_rows(12) + [(101.0, 106.5, 100.75, 105.75)]
    candles = frame(rows)
    found = pools_of(candles, closes_at(12), "equal_highs")
    assert found[0].swept_at == closes_at(12)
    assert pools_of(candles, closes_at(12) - 1, "equal_highs")[0].swept_at is None


# --- liquidity: previous day and Asian range --------------------------------


@needs_tz
def test_previous_day_high_and_low_with_the_17h_new_york_day():
    start = ny(2026, 11, 30, 17)  # Monday 17:00 New York: Tuesday's trading day begins
    candles = hourly(start, 72, {
        ny(2026, 12, 1, 5): (100.0, 105.0, 99.5, 100.0),
        ny(2026, 12, 1, 9): (100.0, 100.5, 95.0, 100.0),
        ny(2026, 12, 2, 10): (100.0, 106.0, 99.5, 100.0),  # next day: wicks above 105, closes back
    })  # fmt: skip
    end = start + 72 * H1
    found = [p for p in pools_of(candles, end, step=H1) if p.kind in ("pdh", "pdl")]
    assert pool_summary(found) == [
        ("buy", 105.0, "pdh", ny(2026, 12, 1, 17), ny(2026, 12, 2, 11), ny(2026, 12, 1, 5), 1),
        ("sell", 95.0, "pdl", ny(2026, 12, 1, 17), None, ny(2026, 12, 1, 9), 1),
        ("buy", 106.0, "pdh", ny(2026, 12, 2, 17), None, ny(2026, 12, 2, 10), 1),
        ("sell", 99.5, "pdl", ny(2026, 12, 2, 17), None, ny(2026, 12, 1, 17), 1),
        ("buy", 100.5, "pdh", ny(2026, 12, 3, 17), None, ny(2026, 12, 2, 17), 1),
        ("sell", 99.5, "pdl", ny(2026, 12, 3, 17), None, ny(2026, 12, 2, 17), 1),
    ]
    assert [p.label for p in found[:2]] == ["PDH", "PDL"]
    # Known only at the day's end.
    early = [p for p in pools_of(candles, ny(2026, 12, 1, 17) - 1, step=H1) if p.kind in ("pdh", "pdl")]
    assert early == []
    hunts = smc.sweeps(candles, found, end, "H1", H1)
    assert [(s.pool_kind, s.level, s.extreme, s.time, s.known_at, s.direction) for s in hunts] == [
        ("pdh", 105.0, 106.0, ny(2026, 12, 2, 10), ny(2026, 12, 2, 11), "bearish"),
    ]


@needs_tz
def test_a_frame_starting_inside_a_day_skips_that_day():
    start = ny(2026, 11, 30, 18)
    candles = hourly(start, 71)
    found = [p for p in pools_of(candles, start + 71 * H1, step=H1) if p.kind == "pdh"]
    assert [p.known_at for p in found] == [ny(2026, 12, 2, 17), ny(2026, 12, 3, 17)]


@needs_tz
def test_weekend_days_have_no_previous_day_levels():
    start = ny(2026, 12, 3, 17)  # Thursday 17:00: Friday's trading day; candles every hour to Monday 17:00
    candles = hourly(start, 96)
    found = [p for p in pools_of(candles, start + 96 * H1, step=H1) if p.kind == "pdh"]
    assert [p.known_at for p in found] == [ny(2026, 12, 4, 17), ny(2026, 12, 7, 17)]


@needs_tz
def test_previous_day_ends_follow_the_dst_change():
    start = ny(2026, 3, 5, 17)  # Thursday; US summer time starts Sunday 8 March
    candles = hourly(start, 6 * 24)
    found = [p for p in pools_of(candles, start + 6 * 24 * H1, step=H1) if p.kind == "pdl"]
    ends = [ny(2026, 3, 6, 17), ny(2026, 3, 9, 17), ny(2026, 3, 10, 17), ny(2026, 3, 11, 17)]
    assert [p.known_at for p in found] == ends
    assert ends[0] - ends[0] // 86400 * 86400 == 22 * H1 and ends[1] - ends[1] // 86400 * 86400 == 21 * H1


@needs_tz
def test_asian_range_high_and_low_and_a_london_sweep():
    start = ny(2026, 11, 30, 17)
    candles = hourly(start, 72, {
        ny(2026, 12, 1, 21): (100.0, 103.0, 99.5, 100.0),
        ny(2026, 12, 1, 23): (100.0, 100.5, 97.0, 100.0),
        ny(2026, 12, 2, 3): (100.0, 100.5, 96.5, 99.0),  # London kill zone: wick below the Asian low, close back
    })  # fmt: skip
    end = start + 72 * H1
    asian = [p for p in pools_of(candles, end, step=H1) if p.kind in ("asian_high", "asian_low")]
    assert [p.known_at for p in asian] == [ny(2026, 12, 1, 0)] * 2 + [ny(2026, 12, 2, 0)] * 2 + [ny(2026, 12, 3, 0)] * 2
    tuesday = [p for p in asian if p.known_at == ny(2026, 12, 2, 0)]
    assert pool_summary(tuesday) == [
        ("buy", 103.0, "asian_high", ny(2026, 12, 2, 0), None, ny(2026, 12, 1, 21), 1),
        ("sell", 97.0, "asian_low", ny(2026, 12, 2, 0), ny(2026, 12, 2, 4), ny(2026, 12, 1, 23), 1),
    ]
    assert [p.label for p in tuesday] == ["Asian H", "Asian L"]
    hunts = [s for s in smc.sweeps(candles, asian, end, "H1", H1) if s.level == 97.0]
    assert [(s.side, s.level, s.extreme, s.time, s.known_at, s.direction) for s in hunts] == [
        ("sell", 97.0, 96.5, ny(2026, 12, 2, 3), ny(2026, 12, 2, 4), "bullish"),
    ]
    london = [z for z in smc.kill_zones(ny(2026, 12, 2, 0), ny(2026, 12, 2, 12)) if z.name == "london"][0]
    assert london.start <= hunts[0].time < london.end


@needs_tz
def test_asian_range_needs_every_candle_of_the_window():
    start = ny(2026, 11, 30, 17)
    candles = hourly(start, 72, drop={ny(2026, 12, 1, 22)})
    asian = [p for p in pools_of(candles, start + 72 * H1, step=H1) if p.kind == "asian_high"]
    assert [p.known_at for p in asian] == [ny(2026, 12, 1, 0), ny(2026, 12, 3, 0)]


@needs_tz
def test_asian_range_in_summer_time_and_not_on_friday():
    start = ny(2026, 7, 9, 17)  # Thursday: Thursday evening has a window, Friday evening none (closed)
    candles = hourly(start, 72)
    asian = [p for p in pools_of(candles, start + 72 * H1, step=H1) if p.kind == "asian_low"]
    assert [p.known_at for p in asian] == [ny(2026, 7, 10, 0)]
    assert ny(2026, 7, 10, 0) % 86400 == 4 * H1  # midnight New York = 04:00 UTC in summer


def test_long_candles_have_no_day_or_asian_levels():
    # H4 candles on the New York day's grid (22:00 UTC = 17:00 New York in winter) make day levels, no Asian range.
    h4 = walk(200, seed=2, start=sessions.days_from_civil(2026, 11, 10) * 86400 + 22 * H1, step=4 * H1)
    kinds = {p.kind for p in smc.liquidity(h4, swings_of(h4, 4 * H1), int(h4["time"].iloc[-1]) + 4 * H1, "H4", 4 * H1)}
    assert {"pdh", "pdl"} <= kinds and not kinds & {"asian_high", "asian_low"}
    d1 = walk(200, seed=2, step=86400)
    kinds = {p.kind for p in smc.liquidity(d1, swings_of(d1, 86400), int(d1["time"].iloc[-1]) + 86400, "D1", 86400)}
    assert not kinds & {"pdh", "pdl", "asian_high", "asian_low"}


def day_range(candles: pd.DataFrame, start: int, end: int, step: int) -> tuple[float, float]:
    """Brute force: (high, low) of the candles opened in [start, end) (they close by end)."""
    inside = candles[(candles["time"] >= start) & (candles["time"] + step <= end)]
    return float(inside["high"].max()), float(inside["low"].min())


@pytest.mark.parametrize("month", [7, 12])  # US summer (17:00 New York = 21:00 UTC) and winter (22:00 UTC)
def test_utc_aligned_h4_candles_straddle_the_new_york_day_and_make_no_day_levels(month):
    # The H4 candle 20:00-24:00 UTC holds the day's last hour(s) and the next day's first: no PDH / PDL from it.
    h4 = walk(120, seed=3, start=sessions.days_from_civil(2026, month, 1) * 86400, step=4 * H1)
    as_of = int(h4["time"].iloc[-1]) + 4 * H1
    assert {p.kind for p in smc.liquidity(h4, swings_of(h4, 4 * H1), as_of, "H4", 4 * H1)} <= {"equal_highs", "equal_lows"}


@needs_tz
@pytest.mark.parametrize("month", [7, 12])
def test_h4_day_levels_from_h1_candles_are_the_h1_levels_and_swept_on_h4(month):
    first_day = sessions.days_from_civil(2026, month, 1) * 86400
    h1 = walk(24 * 20, seed=4, start=first_day, step=H1)
    h4 = cd_resample(h1, 4 * H1)
    as_of = int(h4["time"].iloc[-1]) + 4 * H1
    from_h1 = [p for p in smc.liquidity(h1, swings_of(h1, H1), as_of, "H1", H1) if p.kind in ("pdh", "pdl")]
    on_h4 = [p for p in smc.liquidity(h4, swings_of(h4, 4 * H1), as_of, "H4", 4 * H1, day_candles=h1, day_step=H1)
             if p.kind in ("pdh", "pdl")]  # fmt: skip
    assert len(on_h4) >= 20 and [(p.side, p.price, p.known_at, p.start_time) for p in on_h4] == [
        (p.side, p.price, p.known_at, p.start_time) for p in from_h1
    ]
    for p in on_h4:
        high, low = day_range(h1, p.known_at - 86400, p.known_at, H1)  # no DST change inside these 20 days
        assert p.price == (high if p.kind == "pdh" else low)
        # swept_at: the H1 candles until the first H4 candle opened at or after the day's end, then the H4 candles.
        after = h4["time"][h4["time"] >= p.known_at]
        cover = int(after.iloc[0]) if len(after) else as_of
        later_h1 = h1[(h1["time"] >= p.known_at) & (h1["time"] < cover)]
        later_h4 = h4[h4["time"] >= cover]
        passed_h1 = later_h1[later_h1["high"] > p.price] if p.side == "buy" else later_h1[later_h1["low"] < p.price]
        passed_h4 = later_h4[later_h4["high"] > p.price] if p.side == "buy" else later_h4[later_h4["low"] < p.price]
        if len(passed_h1):
            expected = int(passed_h1["time"].iloc[0]) + H1
        elif len(passed_h4):
            expected = int(passed_h4["time"].iloc[0]) + 4 * H1
        else:
            expected = None
        assert p.swept_at == expected


def cd_resample(candles: pd.DataFrame, step: int) -> pd.DataFrame:
    """Longer candles on the UTC grid from whole groups of shorter ones (as core.candles.resample would)."""
    group = candles["time"] // step * step
    out = candles.groupby(group).agg(time=("time", "first"), open=("open", "first"), high=("high", "max"),
                                     low=("low", "min"), close=("close", "last"), n=("time", "size"))  # fmt: skip
    short = int(candles["time"].iloc[1] - candles["time"].iloc[0])
    out = out[out["n"] == step // short].drop(columns="n").reset_index(drop=True)
    out["time"] = out["time"] // step * step
    return out


@needs_tz
def test_a_frame_too_short_for_a_day_takes_its_day_levels_from_longer_candles():
    # 1,500 M1 candles cover 25 h: Tuesday's trading day (Mon 17:00 - Tue 17:00 New York) is not whole in them.
    m5 = walk(12 * 24 * 4, seed=5, start=ny(2026, 11, 30, 17), step=300)
    m1_start = ny(2026, 12, 2, 2)  # Wednesday 02:00 New York: after Tuesday's end
    m1 = walk(1500, seed=6, start=m1_start, step=60)
    as_of = int(m1["time"].iloc[-1]) + 60
    own = [p for p in smc.liquidity(m1, swings_of(m1, 60), as_of, "M1", 60) if p.kind in ("pdh", "pdl")]
    assert own == []
    pools = [p for p in smc.liquidity(m1, swings_of(m1, 60), as_of, "M1", 60, day_candles=m5, day_step=300)
             if p.kind in ("pdh", "pdl")]  # fmt: skip
    m5_pools = [p for p in smc.liquidity(m5, swings_of(m5, 300), as_of, "M5", 300) if p.kind in ("pdh", "pdl")]
    assert [(p.price, p.known_at) for p in pools] == [(p.price, p.known_at) for p in m5_pools]
    assert [p.known_at for p in pools if p.kind == "pdh"] == [ny(2026, 12, 1, 17), ny(2026, 12, 2, 17)]
    for p in pools:
        assert p.tf == "M1"
        before = m5[(m5["time"] >= p.known_at) & (m5["time"] < m1_start)]
        hit = before[before["high"] > p.price] if p.side == "buy" else before[before["low"] < p.price]
        if len(hit):
            assert p.swept_at == int(hit["time"].iloc[0]) + 300  # before the M1 candles: judged on M5
        else:
            later = m1[m1["time"] >= p.known_at]
            on_m1 = later[later["high"] > p.price] if p.side == "buy" else later[later["low"] < p.price]
            assert p.swept_at == (int(on_m1["time"].iloc[0]) + 60 if len(on_m1) else None)
    # Not before the M5 candles reach the day's end, and nothing of a later M5 candle counts.
    cut = m5[m5["time"] + 300 <= ny(2026, 12, 1, 16, 55)]
    assert [p for p in smc.liquidity(m1, swings_of(m1, 60), as_of, "M1", 60, day_candles=cut, day_step=300)
            if p.kind in ("pdh", "pdl")] == []  # fmt: skip


@needs_tz
def test_broker_hours_keep_closed_hours_candles_out_of_ranges_and_sweeps():
    start = ny(2026, 12, 3, 17)  # Thursday 17:00: Friday's trading day; hourly to Tuesday 17:00
    candles = hourly(start, 120, {
        ny(2026, 12, 3, 17): (100.0, 108.0, 99.5, 100.0),  # the daily break: not Friday's at the broker
        ny(2026, 12, 4, 9): (100.0, 103.0, 99.5, 100.0),  # Friday's high at the broker
        ny(2026, 12, 5, 10): (100.0, 104.0, 99.5, 100.0),  # Saturday (24/7 feed): would sweep Friday's PDH
        ny(2026, 12, 7, 4): (100.0, 103.5, 99.5, 100.0),  # Monday 04:00: the sweep at the broker
    })  # fmt: skip
    end = start + 120 * H1
    plain = [p for p in pools_of(candles, end, "pdh", step=H1)]
    assert (plain[0].price, plain[0].start_time) == (108.0, ny(2026, 12, 3, 17))
    hours = [p for p in smc.liquidity(candles, swings_of(candles, H1), end, "H1", H1, 0.125, atr=flat_atr(candles),
                                      broker_hours=True) if p.kind == "pdh"]  # fmt: skip
    friday = hours[0]
    assert (friday.price, friday.known_at, friday.start_time) == (103.0, ny(2026, 12, 4, 17), ny(2026, 12, 4, 9))
    assert friday.swept_at == ny(2026, 12, 7, 5)  # Monday's candle, not Saturday's
    hunts = smc.sweeps(candles, hours, end, "H1", H1)
    assert [(s.level, s.time) for s in hunts if s.pool_kind == "pdh"][:1] == [(103.0, ny(2026, 12, 7, 4))]


def test_broker_open_is_sessions_is_open():
    first = sessions.days_from_civil(2026, 3, 1) * 86400  # 400 days: both DST changes of 2026 and the spring of 2027
    times = np.arange(first, first + 400 * 86400, 1800, dtype=np.int64)
    assert smc.broker_open(times).tolist() == [sessions.is_open(int(x)) for x in times]
    assert smc.broker_open(np.array([], dtype=np.int64)).tolist() == []


def test_a_sweep_needs_the_wick_of_the_candle_at_swept_at():
    candles = sweep_frame([(100.0, 101.5, 99.5, 100.0), (100.0, 103.0, 99.5, 101.0)])
    pool = Pool("buy", 102.0, "equal_highs", closes_at(0), closes_at(2))  # swept_at names a candle that did not pass
    assert smc.sweeps(candles, [pool], closes_at(3), "M15", M15) == []


# --- sweeps -------------------------------------------------------------------


def sweep_frame(rows_after: list[tuple[float, float, float, float]], times: list[int] | None = None) -> pd.DataFrame:
    rows = [(100.0, 101.0, 99.0, 100.0)] * 2 + rows_after
    return frame(rows, times)


def first_pass(candles: pd.DataFrame, level: float, side: str) -> int | None:
    for i in range(1, len(candles)):
        if (candles["high"].iloc[i] > level) if side == "buy" else (candles["low"].iloc[i] < level):
            return int(candles["time"].iloc[i]) + M15
    return None


def hunt(candles: pd.DataFrame, as_of: int, side: str = "buy", level: float = 102.0, **kw) -> list[Sweep]:
    pool = Pool(side, level, "equal_highs" if side == "buy" else "equal_lows", closes_at(0),
                first_pass(candles, level, side))  # fmt: skip
    if pool.swept_at is not None and pool.swept_at > as_of:
        pool = Pool(pool.side, pool.price, pool.kind, pool.known_at, None)
    return smc.sweeps(candles, [pool], as_of, "M15", M15, **kw)


def test_a_wick_through_and_a_close_back_on_the_same_candle():
    candles = sweep_frame([(100.0, 103.0, 99.5, 101.5)])
    found = hunt(candles, closes_at(2))
    assert [(s.time, s.known_at, s.extreme, s.level, s.direction) for s in found] == [
        (t(2), closes_at(2), 103.0, 102.0, "bearish"),
    ]
    assert CYRILLIC.search(found[0].reason_mn) and found[0].tf == "M15"


def test_a_close_back_on_a_later_candle_and_the_limit_max_back():
    beyond = (101.0, 103.0, 100.5, 102.5)
    back = (102.5, 103.5, 101.0, 101.5)
    found = hunt(sweep_frame([beyond, back]), closes_at(3))
    assert [(s.time, s.known_at, s.extreme) for s in found] == [(t(2), closes_at(3), 103.5)]
    assert hunt(sweep_frame([beyond, back]), closes_at(3) - 1) == []  # not known before that close
    late = sweep_frame([beyond, beyond, beyond, back])
    assert hunt(late, closes_at(5)) == []  # three closes beyond, back only on the 4th: accepted, no sweep
    assert [s.known_at for s in hunt(late, closes_at(5), max_back=3)] == [closes_at(5)]


def test_a_close_exactly_at_the_level_counts_as_back():
    found = hunt(sweep_frame([(100.0, 103.0, 99.5, 102.0)]), closes_at(2))
    assert [s.known_at for s in found] == [closes_at(2)]


def test_a_hole_after_the_sweeping_candle_ends_the_search():
    beyond = (101.0, 103.0, 100.5, 102.5)
    back = (102.5, 103.5, 101.0, 101.5)
    candles = sweep_frame([beyond, back], times=[t(0), t(1), t(2), t(4)])
    assert hunt(candles, closes_at(4)) == []


def test_sell_side_sweep_mirrors():
    candles = sweep_frame([(100.0, 100.5, 97.0, 98.5)])
    found = hunt(candles, closes_at(2), side="sell", level=98.0)
    assert [(s.side, s.extreme, s.direction, s.known_at) for s in found] == [("sell", 97.0, "bullish", closes_at(2))]


def test_unswept_or_unknown_pools_give_no_sweep():
    candles = sweep_frame([(100.0, 103.0, 99.5, 101.5)])
    pool = Pool("buy", 102.0, "equal_highs", closes_at(0), None)
    assert smc.sweeps(candles, [pool], closes_at(2), "M15", M15) == []
    later = Pool("buy", 102.0, "equal_highs", closes_at(5), closes_at(2))
    assert smc.sweeps(candles, [later], closes_at(2), "M15", M15) == []
    with pytest.raises(ValueError):
        smc.sweeps(candles, [], closes_at(2), "M15", M15, max_back=-1)


# --- kill zones and New York time -------------------------------------------


def oracle_zones(start: int, end: int) -> list[tuple[str, int, int]]:
    """Kill zones from zoneinfo: Asian Sunday to Thursday evenings, London and New York Monday to Friday."""
    out = []
    day = datetime.fromtimestamp(start, NY).date() - timedelta(days=2)
    last = datetime.fromtimestamp(end, NY).date() + timedelta(days=2)
    while day <= last:
        for name, a, b, weekdays in (("asian", 20, 24, {6, 0, 1, 2, 3}), ("london", 2, 5, set(range(5))),
                                     ("new_york", 7, 10, set(range(5)))):  # fmt: skip
            if day.weekday() not in weekdays:
                continue
            zone_start = int(datetime.combine(day, wall(a), NY).timestamp())
            zone_end = int(datetime.combine(day + timedelta(days=b // 24), wall(b % 24), NY).timestamp())
            if zone_end > start and zone_start < end:
                out.append((name, zone_start, zone_end))
        day += timedelta(days=1)
    return sorted(out, key=lambda z: (z[1], z[2]))


@needs_tz
@pytest.mark.parametrize(
    "first, last",
    [
        (date(2026, 3, 1), date(2026, 3, 16)),  # summer time starts 8 March 2026
        (date(2026, 10, 25), date(2026, 11, 9)),  # and ends 1 November 2026
        (date(2025, 3, 2), date(2025, 3, 17)),
        (date(2025, 10, 26), date(2025, 11, 10)),
        (date(2027, 3, 7), date(2027, 3, 22)),
        (date(2027, 10, 31), date(2027, 11, 15)),
        (date(2026, 12, 1), date(2026, 12, 9)),
    ],
)
def test_kill_zones_match_zoneinfo_across_dst(first, last):
    start = int(datetime.combine(first, wall(0), NY).timestamp())
    end = int(datetime.combine(last, wall(0), NY).timestamp())
    got = smc.kill_zones(start, end)
    assert [(z.name, z.start, z.end) for z in got] == oracle_zones(start, end)
    assert all(z.end - z.start == {"asian": 4, "london": 3, "new_york": 3}[z.name] * H1 for z in got)
    labels = {z.name: (z.label, z.label_mn) for z in got}
    assert labels["asian"][0] == "Asian" and labels["london"][0] == "London" and labels["new_york"][0] == "NY"
    assert all(CYRILLIC.search(z.label_mn) for z in got)


@needs_tz
def test_one_week_has_five_of_each_and_none_at_the_weekend():
    start = ny(2026, 12, 6, 0)  # Sunday
    got = smc.kill_zones(start, start + 7 * 86400)
    assert {name: sum(z.name == name for z in got) for name in ("asian", "london", "new_york")} == {
        "asian": 5, "london": 5, "new_york": 5,
    }  # fmt: skip
    assert all(sessions.is_open(z.start) for z in got)
    assert smc.kill_zones(ny(2026, 12, 5, 0), ny(2026, 12, 6, 12)) == []  # Saturday and Sunday morning


@needs_tz
def test_kill_zones_overlap_rule_and_bad_spans():
    london = (ny(2026, 12, 8, 2), ny(2026, 12, 8, 5))
    assert [(z.name, z.start, z.end) for z in smc.kill_zones(london[0] + 60, london[0] + 120)] == [("london", *london)]
    assert smc.kill_zones(london[1], london[1] + 60) == []  # a zone ending at the start does not overlap
    assert smc.kill_zones(london[0], london[0]) == []
    assert smc.kill_zones(london[1], london[0]) == []
    with pytest.raises(ValueError):
        smc.kill_zones(float("nan"), 1)
    assert KillZone("london", 1, 2, "London", "x").to_dict() == {
        "name": "london", "start": 1, "end": 2, "label": "London", "label_mn": "x",
    }  # fmt: skip


@needs_tz
@pytest.mark.parametrize(
    "day",
    [date(2026, 3, 8), date(2026, 11, 1), date(2025, 3, 9), date(2025, 11, 2), date(2027, 3, 14),
     date(2027, 11, 7), date(2026, 7, 4), date(2026, 1, 15)],
)  # fmt: skip
def test_new_york_wall_time_to_utc_matches_zoneinfo_fold_zero(day):
    base = (day - date(1970, 1, 1)).days * 86400
    for minute in range(0, 24 * 60, 15):
        local = base + minute * 60
        expected = int(datetime.combine(day, wall(minute // 60, minute % 60), NY).timestamp())
        assert smc._local_to_utc(local) == expected, (day, minute)


@needs_tz
def test_vectorised_offsets_match_sessions_and_zoneinfo():
    rng = np.random.default_rng(1)
    times = np.sort(rng.integers(ny(2024, 1, 1), ny(2028, 1, 1), 2000)).astype(np.int64)
    times = np.concatenate([times, [sessions.us_summer_bounds(2026)[0] + d for d in (-1, 0, 1)]])
    got = smc._ny_offsets(times)
    assert [int(x) for x in got] == [sessions.new_york_offset(int(x)) for x in times]
    sample = times[::50]
    assert [int(x) for x in got[::50]] == [int(datetime.fromtimestamp(int(x), NY).utcoffset().total_seconds())
                                           for x in sample]  # fmt: skip


# --- input checks and serialisation -------------------------------------------


def test_bad_inputs_are_rejected():
    candles = zigzag()
    swings = swings_of(candles)
    with pytest.raises(TypeError):
        smc.breaks(candles, swings, closes_at(5), "M15", None)
    with pytest.raises(ValueError):
        smc.breaks(candles, swings, closes_at(5), "M15", 0)
    with pytest.raises(ValueError):
        smc.breaks(candles, swings, float("nan"), "M15", M15)
    with pytest.raises(ValueError):
        smc.breaks(candles.iloc[::-1], swings, closes_at(5), "M15", M15)
    with pytest.raises(ValueError):
        smc.breaks(candles.drop(columns=["close"]), swings, closes_at(5), "M15", M15)
    with pytest.raises(ValueError):
        smc.order_blocks(candles, [], flat_atr(candles), closes_at(5), "M15", M15, -1)
    with pytest.raises(ValueError):
        smc.order_blocks(candles, [], [1.0, 2.0], closes_at(5), "M15", M15)
    with pytest.raises(ValueError):
        smc.fair_value_gaps(candles, flat_atr(candles), closes_at(5), "M15", M15, min_atr=-0.1)
    with pytest.raises(ValueError):
        smc.liquidity(candles, swings, closes_at(5), "M15", M15, tol_atr=float("nan"))


def test_empty_and_tiny_frames_give_nothing():
    empty = frame([])
    assert smc.breaks(empty, [], 10**10, "M15", M15) == []
    assert smc.order_blocks(empty, [], flat_atr(empty), 10**10, "M15", M15) == []
    assert smc.fair_value_gaps(empty, flat_atr(empty), 10**10, "M15", M15) == []
    assert smc.liquidity(empty, [], 10**10, "M15", M15) == []
    assert smc.sweeps(empty, [], 10**10, "M15", M15) == []
    two = frame(FVG_ROWS[:2])
    assert smc.fair_value_gaps(two, flat_atr(two), 10**10, "M15", M15) == []


def test_dataclasses_are_frozen_and_serialisable():
    b = Break("bos", "bullish", 1.0, 2, 3, 4)
    with pytest.raises(Exception):
        b.level = 2.0  # type: ignore[misc]
    assert set(b.to_dict()) == {"kind", "direction", "level", "swing_time", "time", "known_at", "tf", "label",
                                "reason_mn"}  # fmt: skip
    ob = OrderBlock("bullish", 1.0, 2.0, 3, 4, "untouched", None, "x")
    assert set(ob.to_dict()) == {"direction", "low", "high", "candle_time", "known_at", "state", "state_at",
                                 "reason_mn", "tf"}  # fmt: skip
    g = FVG("bullish", 1.0, 2.0, 3, 4, "open", None)
    assert set(g.to_dict()) == {"direction", "low", "high", "time", "known_at", "state", "state_at", "tf",
                                "reason_mn"}  # fmt: skip
    p = Pool("buy", 1.0, "pdh", 4, None)
    assert set(p.to_dict()) == {"side", "price", "kind", "known_at", "swept_at", "tf", "label", "start_time",
                                "count", "reason_mn"}  # fmt: skip
    s = Sweep("buy", "pdh", 1.0, 1.5, 3, 4)
    assert set(s.to_dict()) == {"side", "pool_kind", "level", "extreme", "time", "known_at", "tf", "direction",
                                "reason_mn"}  # fmt: skip


# --- no look-ahead ------------------------------------------------------------


def truncated(candles: pd.DataFrame, as_of: int, step: int) -> pd.DataFrame:
    """The candles that had closed by ``as_of``."""
    return candles[candles["time"] + step <= as_of].reset_index(drop=True)


def smc_at(candles: pd.DataFrame, as_of: int, step: int, max_items: int | None) -> tuple[list, ...]:
    """Everything core/smc.py knows at ``as_of`` from the given candles."""
    swings = st.find_swings(candles, 2, step)
    atr = atr14(candles)
    found = smc.breaks(candles, swings, as_of, "X", step)
    blocks = smc.order_blocks(candles, found, atr, as_of, "X", step, max_items)
    fvgs = smc.fair_value_gaps(candles, atr, as_of, "X", step, max_items=max_items)
    pools = smc.liquidity(candles, swings, as_of, "X", step)
    hunts = smc.sweeps(candles, pools, as_of, "X", step)
    return found, blocks, fvgs, pools, hunts


def scramble(candles: pd.DataFrame, as_of: int, step: int, rng: np.random.Generator) -> pd.DataFrame:
    """Every candle that closes after ``as_of`` gets new prices."""
    later = candles["time"] + step > as_of
    out = candles.copy()
    noise = rng.normal(0.0, 25.0, int(later.sum()))
    for column in ("open", "high", "low", "close"):
        out.loc[later, column] = out.loc[later, column].to_numpy() + noise
    out.loc[later, "high"] = out.loc[later, ["open", "high", "low", "close"]].max(axis=1) + 0.5
    out.loc[later, "low"] = out.loc[later, ["open", "high", "low", "close"]].min(axis=1) - 0.5
    return out


def check_no_look_ahead(candles: pd.DataFrame, moments: list[int], step: int, max_items: int | None) -> dict:
    """Truncated at t == full data judged at t == full data with every later candle scrambled."""
    rng = np.random.default_rng(11)
    counts = {"breaks": 0, "blocks": 0, "fvgs": 0, "pools": 0, "sweeps": 0}
    for as_of in moments:
        expected = smc_at(truncated(candles, as_of, step), as_of, step, max_items)
        assert smc_at(candles, as_of, step, max_items) == expected, as_of
        assert smc_at(scramble(candles, as_of, step, rng), as_of, step, max_items) == expected, as_of
        found, blocks, fvgs, pools, hunts = expected
        for item in (*found, *blocks, *fvgs, *pools, *hunts):
            assert item.known_at <= as_of
        assert all(o.state_at is None or o.known_at < o.state_at <= as_of for o in (*blocks, *fvgs))
        assert all(p.swept_at is None or p.known_at < p.swept_at <= as_of for p in pools)
        for name, items in zip(counts, expected):
            counts[name] += len(items)
    return counts


def test_no_look_ahead_on_synthetic_m15_candles():
    candles = walk(700, seed=7)
    closes = [int(x) + M15 for x in candles["time"]]
    moments = closes[40::9] + [c - 1 for c in closes[45::23]] + [c + 400 for c in closes[50::29]]
    counts = check_no_look_ahead(candles, moments, M15, max_items=None)
    assert all(v > 0 for v in counts.values()), counts
    counts = check_no_look_ahead(candles, closes[300::31], M15, max_items=smc.MAX_ITEMS)
    assert all(v > 0 for v in counts.values()), counts


def test_no_look_ahead_on_synthetic_h1_candles():
    candles = walk(500, seed=8, step=H1)
    closes = [int(x) + H1 for x in candles["time"]]
    counts = check_no_look_ahead(candles, closes[30::13], H1, max_items=smc.MAX_ITEMS)
    assert all(v > 0 for v in counts.values()), counts


def test_no_look_ahead_with_broker_hours_and_day_candles():
    m5 = walk(12 * 24 * 12, seed=12, start=sessions.days_from_civil(2026, 11, 2) * 86400, step=300)  # 12 days of M5
    m15 = cd_resample(m5, M15).iloc[-400:].reset_index(drop=True)  # the last ~4 days only: days come from M5
    closes = [int(x) + M15 for x in m15["time"]]
    rng = np.random.default_rng(13)

    def pools_at(main: pd.DataFrame, days: pd.DataFrame, as_of: int) -> list[Pool]:
        found = smc.liquidity(main, swings_of(main), as_of, "M15", M15, atr=atr14(main), broker_hours=True,
                              day_candles=days, day_step=300)  # fmt: skip
        return found + smc.sweeps(main, found, as_of, "M15", M15)

    seen = 0
    for as_of in closes[20::17] + [c - 1 for c in closes[25::41]]:
        # The main frame's ATR is computed on its own rows, so the truncated frame keeps the full frame's start.
        expected = pools_at(truncated(m15, as_of, M15), truncated(m5, as_of, 300), as_of)
        assert pools_at(m15, m5, as_of) == expected, as_of
        assert pools_at(scramble(m15, as_of, M15, rng), scramble(m5, as_of, 300, rng), as_of) == expected, as_of
        seen += sum(1 for p in expected if isinstance(p, Pool) and p.kind in ("pdh", "pdl"))
        assert all(p.known_at <= as_of and (not isinstance(p, Pool) or p.swept_at is None or p.swept_at <= as_of)
                   for p in expected)  # fmt: skip
    assert seen > 0


def test_known_objects_never_change_except_their_state():
    candles = walk(600, seed=9)
    closes = [int(x) + M15 for x in candles["time"]]
    final = smc_at(candles, closes[-1], M15, None)

    def ident(o):
        return (o.direction, o.low, o.high, o.known_at)

    for as_of in closes[50::41]:
        found, blocks, fvgs, pools, hunts = smc_at(candles, as_of, M15, None)
        assert found == [b for b in final[0] if b.known_at <= as_of]
        assert [ident(o) for o in blocks] == [ident(o) for o in final[1] if o.known_at <= as_of]
        assert [ident(g) for g in fvgs] == [ident(g) for g in final[2] if g.known_at <= as_of]
        # A swept pool is final (an equal pool grows only until it is swept), and so is every sweep.
        assert [p for p in pools if p.swept_at is not None] == [
            p for p in final[3] if p.swept_at is not None and p.swept_at <= as_of
        ]
        assert hunts == [s for s in final[4] if s.known_at <= as_of]


def real_slice() -> pd.DataFrame:
    if not HISTORY_CSV.exists():
        pytest.skip("data/binance_XAUUSDT_M15_history.csv is not present")
    candles = pd.read_csv(HISTORY_CSV, skiprows=range(1, 20_001), nrows=1_200)
    assert len(candles) == 1_200 and bool(candles["closed"].all())
    return candles


def test_no_look_ahead_on_a_slice_of_real_m15_history():
    candles = real_slice()
    closes = [int(x) + M15 for x in candles["time"]]
    # Besides evenly spread moments: the close at which each of the newest objects of every kind became known
    # and the close before it (where a detector peeking one candle ahead would already show it).
    final = smc_at(candles, closes[-1], M15, None)
    edges = sorted({o.known_at + d for items in final for o in items[-6:] for d in (-M15, 0)})
    counts = check_no_look_ahead(candles, closes[30::37] + [closes[-1]] + edges, M15, max_items=smc.MAX_ITEMS)
    assert all(v > 0 for v in counts.values()), counts


def test_the_real_slice_has_every_kind_of_object():
    candles = real_slice()
    as_of = int(candles["time"].iloc[-1]) + M15
    found, blocks, fvgs, pools, hunts = smc_at(candles, as_of, M15, None)
    assert {(b.kind, b.direction) for b in found} == {
        ("bos", "bullish"), ("bos", "bearish"), ("choch", "bullish"), ("choch", "bearish"),
    }  # fmt: skip
    assert {o.state for o in blocks} == {"untouched", "tested", "broken"}
    assert {o.direction for o in blocks} == {"bullish", "bearish"}
    assert {g.state for g in fvgs} == {"open", "partly_filled", "filled"}
    assert {p.kind for p in pools} == {"equal_highs", "equal_lows", "pdh", "pdl", "asian_high", "asian_low"}
    assert {s.side for s in hunts} == {"buy", "sell"}
    # Breaks alternate sensibly: a CHoCH always flips the direction of the break before it, a BOS keeps it.
    for before, after in zip(found, found[1:]):
        assert (after.kind == "choch") == (after.direction != before.direction)


# --- speed --------------------------------------------------------------------


def test_seven_timeframes_of_1500_candles_in_well_under_a_second():
    steps = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400, "D1": 86400}
    frames = {tf: walk(1500, seed=20 + n, step=s) for n, (tf, s) in enumerate(steps.items())}
    best = float("inf")
    for _ in range(2):
        began = clock.perf_counter()
        for tf, step in steps.items():
            candles = frames[tf]
            as_of = int(candles["time"].iloc[-1]) + step
            swings = st.find_swings(candles, 2, step)
            atr = atr14(candles)
            found = smc.breaks(candles, swings, as_of, tf, step)
            smc.order_blocks(candles, found, atr, as_of, tf, step)
            smc.fair_value_gaps(candles, atr, as_of, tf, step)
            pools = smc.liquidity(candles, swings, as_of, tf, step, atr=atr)
            smc.sweeps(candles, pools, as_of, tf, step)
        smc.kill_zones(as_of - 5 * 86400, as_of + 86400)
        best = min(best, clock.perf_counter() - began)
    assert best < 1.0, f"{best:.3f} s"
