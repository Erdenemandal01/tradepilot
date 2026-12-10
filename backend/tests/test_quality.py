"""Tests for core/quality.py: the S1 swing anchor and eligibility, point-in-time diagnostics,
the quality statistics and the frozen day-cluster bootstrap evaluation.

Written before the module. The look-ahead tests judge every function on a full frame, on the frame
truncated at the moment, and on a frame whose later candles were scrambled: a later candle must
never change anything.
"""

from __future__ import annotations

import math
from dataclasses import asdict
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from backend.app.core import indicators as ind
from backend.app.core import quality as q
from backend.app.core import sessions as ses
from backend.app.core import simulate as sim
from backend.app.core import structure as st

M15 = 900
DAY = 86_400
START = 1_794_000_000 - 1_794_000_000 % 3600  # an exact hour (2026-11)
HISTORY_CSV = Path(__file__).resolve().parents[2] / "data" / "binance_XAUUSDT_M15_history.csv"
# Linear legs between turning points: swing lows at 4, 12, 20 and swing highs at 8, 16, 24.
# L12 (84) is a lower low than L4 (89), H16 (96) a lower high than H8 (101), L20 (87) a higher low than L12.
ZIGZAG = [(0, 100.0), (4, 90.0), (8, 100.0), (12, 85.0), (16, 95.0), (20, 88.0), (24, 99.0), (28, 92.0)]


# --- helpers ----------------------------------------------------------------


def t(i: int, start: int = START) -> int:
    """Open time of candle i."""
    return start + i * M15


def closes_at(i: int, start: int = START) -> int:
    """Close time of candle i."""
    return start + (i + 1) * M15


def from_hl(highs: list[float], lows: list[float], start: int = START) -> pd.DataFrame:
    """Closed candles with given highs and lows; open and close sit in the middle."""
    mids = [(h + lo) / 2 for h, lo in zip(highs, lows)]
    return pd.DataFrame(
        {
            "time": [t(i, start) for i in range(len(highs))],
            "open": mids,
            "high": [float(h) for h in highs],
            "low": [float(lo) for lo in lows],
            "close": mids,
            "closed": [True] * len(highs),
        }
    )


def from_mid(mids: np.ndarray, start: int = START, width: float = 1.0) -> pd.DataFrame:
    mids = np.asarray(mids, dtype=float)
    return from_hl(list(mids + width), list(mids - width), start)


def zigzag(points: list[tuple[int, float]] = ZIGZAG, start: int = START) -> pd.DataFrame:
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return from_mid(np.interp(np.arange(xs[-1] + 1), xs, ys), start)


def drop(candles: pd.DataFrame, *positions: int) -> pd.DataFrame:
    return candles.drop(index=list(positions)).reset_index(drop=True)


def flat(n: int, start: int = START) -> pd.DataFrame:
    """n closed candles open = close = 100, high 100.5, low 99.5: no swing at all, ATR(14) exactly 1.0."""
    return pd.DataFrame(
        {
            "time": [t(i, start) for i in range(n)],
            "open": [100.0] * n,
            "high": [100.5] * n,
            "low": [99.5] * n,
            "close": [100.0] * n,
            "closed": [True] * n,
        }
    )


def put(candles: pd.DataFrame, i: int, o: float, h: float, lo: float, c: float) -> None:
    candles.loc[i, ["open", "high", "low", "close"]] = [o, h, lo, c]


def v_at(candles: pd.DataFrame, p: int) -> None:
    """A sharp V: swing low at p (low 97) and a strong rise on the next two candles (a bullish zone at p)."""
    put(candles, p, 100.0, 100.5, 97.0, 97.5)
    put(candles, p + 1, 99.5, 102.0, 99.5, 101.5)
    put(candles, p + 2, 101.5, 102.0, 99.5, 100.0)


def walk(n: int, seed: int, start: int = START) -> pd.DataFrame:
    """A random walk of closed M15 candles with wicks."""
    rng = np.random.default_rng(seed)
    closes = 2000.0 + np.cumsum(rng.normal(0.0, 2.0, n))
    opens = np.concatenate([[2000.0], closes[:-1]])
    return pd.DataFrame(
        {
            "time": [t(i, start) for i in range(n)],
            "open": opens,
            "high": np.maximum(opens, closes) + rng.exponential(1.0, n),
            "low": np.minimum(opens, closes) - rng.exponential(1.0, n),
            "close": closes,
            "closed": [True] * n,
        }
    )


def scrambled_after(candles: pd.DataFrame, i: int, seed: int) -> pd.DataFrame:
    """Candles after position i get other prices and the newest one is still forming: none may matter at i's close."""
    out = candles.copy()
    m = len(out) - i - 1
    if m <= 0:
        return out
    rng = np.random.default_rng(seed)
    later = out.iloc[i + 1 :]
    base = later[["open", "high", "low", "close"]].to_numpy(dtype=float) + rng.normal(0.0, 30.0, size=(m, 1))
    out.loc[later.index, "open"] = base[:, 0]
    out.loc[later.index, "close"] = base[:, 3]
    out.loc[later.index, "high"] = base.max(axis=1) + 5.0
    out.loc[later.index, "low"] = base.min(axis=1) - 5.0
    out.loc[out.index[-1], "closed"] = False
    return out


def history(skip: int, n: int) -> pd.DataFrame:
    if not HISTORY_CSV.exists():
        pytest.skip("data/binance_XAUUSDT_M15_history.csv is not present")
    candles = pd.read_csv(HISTORY_CSV, skiprows=range(1, skip + 1), nrows=n)
    assert len(candles) == n and bool(candles["closed"].all())
    return candles


def anchor_at(candles: pd.DataFrame, at: int, side: str) -> st.Swing | None:
    return q.swing_anchor(st.find_swings(q.closed_by(candles, at), q.SWING_K, M15), at, side)


def key(s: st.Swing | None) -> tuple | None:
    return None if s is None else (s.kind, s.time, s.price, s.confirmed_at)


def atr_at(candles: pd.DataFrame, i: int) -> float:
    return float(ind.atr(candles["high"], candles["low"], candles["close"], 14).iloc[i])


# --- constants --------------------------------------------------------------


def test_constants_are_the_frozen_values():
    from backend.app import live

    assert q.DIAG_VERSION == 1 and q.SWING_DEF == "A" and q.SWING_K == 2 and q.BAR == M15
    assert q.COVERAGE_SECONDS == 192 * 900 == live.REPLAY * 900  # the window a (re)start replays
    # The look-ahead critic's strict eligibility bound: 24 h, inside the 48 h replay window.
    assert q.SPAN_SECONDS == 86_400 and q.SPAN_SECONDS < q.COVERAGE_SECONDS
    assert q.LATE_FILL_TOLERANCE == 60
    assert q.CONTEXT_LOOKBACK == 960 and q.MIN_CONTEXT_CANDLES == 1300
    assert q.ATR_REGIME == (0.8, 1.25)
    assert q.MIN_CLOSED_S1 == 100 and q.RESAMPLES == 10_000 and q.SEED == 20261210
    assert q.COSTS == (0.30, 0.60)
    assert q.PREREG_NAME == "2026-12-10-s1-swing-first" and q.PREREG_FILE == "2026-12-10-s1-swing-first.md"
    assert dict((name, (a, b)) for name, a, b in q.NY_SESSIONS) == {
        "asia": (18, 2), "london": (2, 7), "ny_am": (7, 12), "ny_pm": (12, 17), "break": (17, 18),
    }  # fmt: skip


# --- 1. side anchor -----------------------------------------------------------


def test_v_shape_anchors_buy_on_the_low_and_has_no_sell_anchor():
    candles = from_hl([12, 11, 10, 9, 8, 9, 10, 11, 12], [10, 9, 8, 7, 6, 7, 8, 9, 10])
    swings = st.find_swings(candles, 2, M15)
    assert [(s.kind, s.time) for s in swings] == [(st.LOW, t(4))]
    at = closes_at(8)
    buy = q.swing_anchor(swings, at, "BUY")
    assert key(buy) == (st.LOW, t(4), 6.0, closes_at(6))
    assert q.swing_anchor(swings, at, "SELL") is None


def test_inverted_v_anchors_sell_on_the_high_and_has_no_buy_anchor():
    candles = from_hl([10, 11, 12, 13, 14, 13, 12, 11, 10], [8, 9, 10, 11, 12, 11, 10, 9, 8])
    swings = st.find_swings(candles, 2, M15)
    at = closes_at(8)
    assert key(q.swing_anchor(swings, at, "SELL")) == (st.HIGH, t(4), 14.0, closes_at(6))
    assert q.swing_anchor(swings, at, "BUY") is None


def test_buy_resets_on_any_new_swing_low_and_sell_only_on_a_new_swing_high():
    swings = st.find_swings(zigzag(), 2, M15)
    assert [(s.kind, s.time) for s in swings] == [
        (st.LOW, t(4)), (st.HIGH, t(8)), (st.LOW, t(12)), (st.HIGH, t(16)), (st.LOW, t(20)), (st.HIGH, t(24)),
    ]  # fmt: skip
    # A lower low (L12) resets BUY but not SELL.
    assert q.swing_anchor(swings, closes_at(14), "BUY").time == t(12)
    for i in (14, 15, 16, 17):
        assert q.swing_anchor(swings, closes_at(i), "SELL").time == t(8)
    # A lower high (H16) resets SELL.
    assert q.swing_anchor(swings, closes_at(18), "SELL").time == t(16)
    assert q.swing_anchor(swings, closes_at(18), "BUY").time == t(12)
    # A higher low (L20) resets BUY.
    assert q.swing_anchor(swings, closes_at(22), "BUY").time == t(20)


def test_unknown_side_is_refused():
    swings = st.find_swings(zigzag(), 2, M15)
    with pytest.raises(ValueError):
        q.swing_anchor(swings, closes_at(20), "LONG")
    with pytest.raises(ValueError):
        q.diagnostics(zigzag(), closes_at(20), "buy", 90.0, 1.0)


def test_any_pivot_anchor_takes_the_last_confirmed_pivot_of_either_kind():
    swings = st.find_swings(zigzag(), 2, M15)
    assert q.any_pivot_anchor(swings, closes_at(13)).time == t(8)
    assert q.any_pivot_anchor(swings, closes_at(14)).time == t(12)
    assert q.any_pivot_anchor(swings, closes_at(18)).time == t(16)
    assert q.any_pivot_anchor(swings, closes_at(5)) is None


# --- 2. tie at the signal candle and unconfirmed pivots -------------------------


def test_a_swing_confirmed_on_the_signal_candle_is_the_anchor_and_starts_a_new_count():
    swings = st.find_swings(zigzag(), 2, M15)
    at = closes_at(18)  # H16 is confirmed by the close of candle 18
    sell = q.swing_anchor(swings, at, "SELL")
    assert sell.time == t(16) and sell.confirmed_at == at  # a strict "<" rule would still say H8
    earlier_sells = [closes_at(16), closes_at(17)]  # after H8's confirmation, before H16's
    assert q.rep_index(sell.confirmed_at, at, earlier_sells) == 1
    h8 = q.swing_anchor(swings, at - 1, "SELL")
    assert h8.time == t(8) and q.rep_index(h8.confirmed_at, at, earlier_sells) == 3


def test_a_pivot_counts_from_the_close_that_confirms_it_never_earlier():
    candles = zigzag()
    confirm = closes_at(14)  # L12's confirmation: the close of candle 14
    assert anchor_at(candles, confirm - M15, "BUY").time == t(4)
    assert anchor_at(candles, confirm - 1, "BUY").time == t(4)
    assert anchor_at(candles, confirm, "BUY").time == t(12)
    assert q.diagnostics(candles, confirm - M15, "BUY", 88.0, 1.0).swing_time == t(4)
    assert q.diagnostics(candles, confirm, "BUY", 88.0, 1.0).swing_since == confirm


def test_a_candle_not_marked_closed_never_counts_even_when_its_time_has_passed():
    candles = zigzag().iloc[:15].copy()
    candles.loc[14, "closed"] = False  # the confirming candle of L12 is still forming
    assert anchor_at(candles, closes_at(14), "BUY").time == t(4)
    assert len(q.closed_by(candles, closes_at(14))) == 14
    assert q.closed_by(candles, closes_at(14))["closed"].all()


def test_closed_by_keeps_candles_closed_by_the_moment():
    candles = zigzag()
    assert list(q.closed_by(candles, closes_at(9))["time"]) == [t(i) for i in range(10)]
    assert list(q.closed_by(candles, closes_at(9) - 1)["time"]) == [t(i) for i in range(9)]
    no_flag = candles.drop(columns=["closed"])
    assert list(q.closed_by(no_flag, closes_at(9))["time"]) == [t(i) for i in range(10)]


# --- 3. / 4. outside bar and flat bottom ---------------------------------------


def test_outside_bar_gives_the_low_to_buy_and_the_high_to_sell():
    candles = from_hl([8, 9, 10, 12, 10, 9, 8], [5, 4, 3, 0, 3, 4, 5])
    swings = st.find_swings(candles, 2, M15)
    at = closes_at(6)
    buy = q.swing_anchor(swings, at, "BUY")
    sell = q.swing_anchor(swings, at, "SELL")
    assert key(buy) == (st.LOW, t(3), 0.0, closes_at(5))
    assert key(sell) == (st.HIGH, t(3), 12.0, closes_at(5))


def test_flat_bottom_pivot_is_on_the_first_equal_candle():
    candles = from_hl([12, 11, 10, 9, 9, 9, 10, 11, 12], [10, 9, 8, 7, 7, 7, 8, 9, 10])
    buy = anchor_at(candles, closes_at(8), "BUY")
    assert buy.time == t(3) and buy.confirmed_at == closes_at(5)


# --- 5. no look-ahead -----------------------------------------------------------


def test_synthetic_anchor_and_diagnostics_never_depend_on_a_later_candle():
    candles = zigzag()
    swings_full = st.find_swings(candles, 2, M15)
    for i in range(len(candles)):
        at = closes_at(i)
        truncated = candles.iloc[: i + 1]
        scrambled = scrambled_after(candles, i, seed=i)
        for side in ("BUY", "SELL"):
            expected = key(q.swing_anchor(swings_full, at, side))
            assert key(anchor_at(truncated, at, side)) == expected
            assert key(anchor_at(scrambled, at, side)) == expected
            # Without closed_by: the confirmation filter alone already excludes every later candle.
            assert key(q.swing_anchor(st.find_swings(scrambled, 2, M15), at, side)) == expected
            entry = float(candles["close"].iloc[i])
            full = q.diagnostics(candles, at, side, entry, 1.0)
            assert full == q.diagnostics(truncated, at, side, entry, 1.0)
            assert full == q.diagnostics(scrambled, at, side, entry, 1.0)


def test_diagnostics_with_full_context_never_depend_on_a_later_candle():
    candles = walk(1500, seed=7)
    for i in range(1300, 1500, 17):
        at = closes_at(i)
        entry = float(candles["close"].iloc[i])
        atr = atr_at(candles, i)
        for side in ("BUY", "SELL"):
            full = q.diagnostics(candles, at, side, entry, atr)
            assert full.context_complete, full
            assert full == q.diagnostics(candles.iloc[: i + 1], at, side, entry, atr)
            assert full == q.diagnostics(scrambled_after(candles, i, seed=i), at, side, entry, atr)


def test_real_history_anchor_never_depends_on_a_later_candle():
    candles = history(20_000, 1_800)
    closes = (candles["time"] + M15).to_numpy(dtype=np.int64)
    swings_full = st.find_swings(candles, 2, M15)
    checked = 0
    for i in range(200, len(candles), 7):
        at = int(closes[i])
        scrambled = scrambled_after(candles, i, seed=i)
        for side in ("BUY", "SELL"):
            expected = key(q.swing_anchor(swings_full, at, side))
            assert key(anchor_at(candles.iloc[: i + 1], at, side)) == expected
            assert key(anchor_at(scrambled, at, side)) == expected
            assert key(q.swing_anchor(st.find_swings(scrambled, 2, M15), at, side)) == expected
            checked += expected is not None
    assert checked > 300


def test_real_history_diagnostics_never_depend_on_a_later_candle():
    candles = history(20_000, 1_800)
    closes = (candles["time"] + M15).to_numpy(dtype=np.int64)
    complete = 0
    for i in range(1_350, len(candles), 37):
        at = int(closes[i])
        entry = float(candles["close"].iloc[i])
        atr = atr_at(candles, i)
        for side in ("BUY", "SELL"):
            full = q.diagnostics(candles, at, side, entry, atr)
            assert full == q.diagnostics(candles.iloc[: i + 1], at, side, entry, atr)
            assert full == q.diagnostics(scrambled_after(candles, i, seed=i), at, side, entry, atr)
            complete += full.context_complete
    assert complete > 0


# --- 6. frame start -------------------------------------------------------------


def test_real_history_anchor_is_the_same_from_1499_or_120_closed_candles():
    candles = history(10_000, 3_000)
    closes = (candles["time"] + M15).to_numpy(dtype=np.int64)
    found = 0
    for i in range(1_500, len(candles), 5):
        at = int(closes[i])
        long_frame = candles.iloc[i + 1 - 1499 : i + 1]
        short_frame = candles.iloc[i + 1 - 120 : i + 1]
        for side in ("BUY", "SELL"):
            a = key(anchor_at(long_frame, at, side))
            assert a == key(anchor_at(short_frame, at, side))
            found += a is not None
    assert found > 500


def test_real_history_context_agrees_from_1499_or_1300_closed_candles():
    candles = history(10_000, 3_000)
    closes = (candles["time"] + M15).to_numpy(dtype=np.int64)
    for i in range(1_500, len(candles), 97):
        at = int(closes[i])
        entry = float(candles["close"].iloc[i])
        atr = atr_at(candles, i)
        for side in ("BUY", "SELL"):
            a = asdict(q.diagnostics(candles.iloc[i + 1 - 1499 : i + 1], at, side, entry, atr))
            b = asdict(q.diagnostics(candles.iloc[i + 1 - 1300 : i + 1], at, side, entry, atr))
            assert a["context_complete"] and b["context_complete"]
            for name, value in a.items():
                if isinstance(value, float):
                    assert b[name] == pytest.approx(value, rel=1e-9, abs=1e-9), name
                else:
                    assert b[name] == value, name


# --- 7. / 8. holes and no anchor ---------------------------------------------------


def test_a_missing_candle_after_the_anchor_is_a_hole():
    at = closes_at(26)  # BUY anchor L20: the range checked is [t(18), t(25)]
    whole = q.diagnostics(zigzag(), at, "BUY", 95.0, 1.0)
    assert whole.swing_time == t(20) and whole.swing_hole == 0 and whole.swing_reason is None
    gap = q.diagnostics(drop(zigzag(), 23), at, "BUY", 95.0, 1.0)  # also hides H24
    assert gap.swing_time == t(20) and gap.swing_hole == 1 and gap.swing_reason == q.HOLE
    last = q.diagnostics(drop(zigzag(), 25), at, "BUY", 95.0, 1.0)  # the candle that closes at t
    assert last.swing_time == t(20) and last.swing_reason == q.HOLE


def test_a_missing_candle_before_the_anchor_window_is_harmless():
    at = closes_at(26)
    for position in (2, 17):  # before t(18) = anchor time - 2 candles
        d = q.diagnostics(drop(zigzag(), position), at, "BUY", 95.0, 1.0)
        assert d.swing_time == t(20) and d.swing_hole == 0 and d.swing_reason is None


def test_swing_hole_checks_the_first_and_last_open_and_the_spacing():
    times = [t(i) for i in range(10)]
    assert not q.swing_hole(times, t(4), closes_at(9))  # range [t(2), t(9)]
    assert q.swing_hole(times[1:], t(4), closes_at(10))  # t(10) missing at the end... and range starts t(2)
    assert q.swing_hole([x for x in times if x != t(2)], t(4), closes_at(9))  # the first open missing
    assert q.swing_hole([x for x in times if x != t(6)], t(4), closes_at(9))  # a gap inside
    assert not q.swing_hole([x for x in times if x != t(1)], t(4), closes_at(9))  # before the range
    assert q.swing_hole([], t(4), closes_at(9))


def test_no_anchor_gives_no_anchor_and_no_swing_fields():
    v = from_hl([12, 11, 10, 9, 8, 9, 10, 11, 12], [10, 9, 8, 7, 6, 7, 8, 9, 10])
    d = q.diagnostics(v, closes_at(8), "SELL", 9.0, 1.0)
    assert d.swing_reason == q.NO_ANCHOR
    assert (d.swing_time, d.swing_price, d.swing_since, d.swing_hole) == (None, None, None, None)
    assert (d.swing_formed_closed, d.swing_span_closed) == (None, None)
    tiny = from_hl([10, 11, 10], [9, 10, 9])
    assert q.diagnostics(tiny, closes_at(2), "BUY", 10.0, 1.0).swing_reason == q.NO_ANCHOR
    assert q.ineligible_reason(None, None, closes_at(8)) == q.NO_ANCHOR


# --- 9. eligibility: the span bound uses decided_at ---------------------------------


def test_span_bound_is_strict_and_uses_decided_at():
    since = START
    assert q.index_complete(since + 86_399.999, since)
    assert not q.index_complete(since + 86_400.0, since)
    assert q.ineligible_reason(since, False, since + 86_399.999) is None
    assert q.ineligible_reason(since, False, since + 86_400.0) == q.SPAN
    # A row whose signal is 1 h after its anchor but which was decided 30 h after it (a replay written at a
    # restart) is NOT complete: the journal may miss rows in [since, t). A signal_time test would pass it.
    signal_time = since + 3600
    assert signal_time - since < q.SPAN_SECONDS
    assert q.ineligible_reason(since, False, since + 30 * 3600) == q.SPAN
    # decided_at is a float, since an int; a slightly early feed clock (W < since) is absorbed.
    assert q.index_complete(float(since) - 1.0, since)


def test_ineligible_reasons_come_in_the_frozen_order():
    since = START
    w = since + 3600.0
    assert q.ineligible_reason(None, True, None, journal_gap=True) == q.NO_ANCHOR
    assert q.ineligible_reason(since, True, None, journal_gap=True) == q.HOLE
    assert q.ineligible_reason(since, False, None, journal_gap=True) == q.NO_DECIDED_AT
    assert q.ineligible_reason(since, False, float("nan")) == q.NO_DECIDED_AT
    assert q.ineligible_reason(since, False, since + DAY, journal_gap=True) == q.SPAN
    assert q.ineligible_reason(since, False, w, journal_gap=True) == q.JOURNAL_GAP
    assert q.ineligible_reason(since, False, w) is None
    assert q.ineligible_reason(since, 0, w) is None  # the stored 0 / 1 flag works as well
    assert q.ineligible_reason(since, 1, w) == q.HOLE
    assert not q.index_complete(None, since) and not q.index_complete(w, None)


def test_s1_is_null_never_0_for_every_ineligible_reason():
    for reason in q.INELIGIBLE_REASONS:
        assert q.s1_value(reason, 1) is None
        assert q.s1_value(reason, 4) is None
    assert q.s1_value(None, None) is None
    assert q.s1_value(None, 1) == 1
    assert q.s1_value(None, 2) == 0 and q.s1_value(None, 7) == 0
    with pytest.raises(ValueError):
        q.s1_value(None, 0)


def test_audit_rep_index_counts_only_rows_held_at_the_rows_own_decision():
    since, at, w = 1000, 5000, 5100.0
    rows = [
        (1000, 900.0),  # decided before: counts
        (2000, w),  # same batch (same decided_at), earlier signal: counts
        (3000, 9000.0),  # inserted later by a restart's replay: does not count
        (4000, None),  # no decided_at (older rows): counts
        (5000, w),  # the row itself / t: never
        (999, 500.0),  # before since: never
    ]
    assert q.audit_rep_index(since, at, w, rows) == 4
    assert q.rep_index(since, at, [r[0] for r in rows]) == 5  # a naive count of the final journal differs
    assert q.audit_rep_index(None, at, w, rows) is None
    with pytest.raises(ValueError):
        q.audit_rep_index(since, at, None, rows)


def test_late_entry_from_only_for_live_and_late_rows_decided_after_the_tolerance():
    at = START
    assert q.late_entry_from("live", at, at + 60.0) is None  # within 60 s: the plain next-open fill
    assert q.late_entry_from("live", at, at + 60.5) == at + 60.5
    assert q.late_entry_from("late", at, at + 3600.0) == at + 3600.0
    assert q.late_entry_from("replay", at, at + 3600.0) is None
    assert q.late_entry_from("live", at, None) is None
    assert q.late_entry_from("live", None, at + 3600.0) is None


def test_rep_index_counts_same_side_rows_from_since_to_before_t():
    since, at = 1000, 5000
    assert q.rep_index(since, at, []) == 1
    assert q.rep_index(since, at, [999, 5000, 6000]) == 1  # before since, at t itself, after t
    assert q.rep_index(since, at, [1000, 4999]) == 3  # since counts (<=), t does not (<)
    assert q.rep_index(None, at, [1000]) is None


# --- 10. invariant: one S1 per (side, anchor) ----------------------------------------


def test_real_history_rep_index_1_equals_the_distinct_side_anchor_pairs():
    candles = history(5_000, 3_000)
    closes = (candles["time"] + M15).to_numpy(dtype=np.int64)
    swings = st.find_swings(candles, 2, M15)
    rng = np.random.default_rng(3)
    picks = np.sort(rng.choice(np.arange(150, len(candles)), size=600, replace=False))
    sides = rng.choice(["BUY", "SELL"], size=picks.size)
    seen: dict[str, list[int]] = {"BUY": [], "SELL": []}
    firsts = 0
    pairs = set()
    for i, side in zip(picks, sides):
        at = int(closes[i])
        anchor = q.swing_anchor(swings, at, side)
        assert key(anchor) == key(anchor_at(candles.iloc[: i + 1], at, side))
        if anchor is not None:
            pairs.add((side, anchor.kind, anchor.time))
            firsts += q.rep_index(anchor.confirmed_at, at, seen[side]) == 1
        seen[side].append(at)
    assert firsts == len(pairs) > 50


# --- sessions: New York hour buckets and closed hours ------------------------------------


def test_ny_session_buckets_follow_new_york_daylight_saving_time():
    march = ses.days_from_civil(2026, 3, 8) * DAY  # US summer time starts 07:00 UTC
    assert q.ny_session(march + 6 * 3600 + 45 * 60) == (1, "asia")
    assert q.ny_session(march + 7 * 3600) == (3, "london")
    winter = ses.days_from_civil(2026, 1, 15) * DAY
    summer = ses.days_from_civil(2026, 7, 1) * DAY
    assert q.ny_session(winter + 11 * 3600) == (6, "london")
    assert q.ny_session(summer + 11 * 3600) == (7, "ny_am")
    assert q.ny_session(summer + 16 * 3600 + 45 * 60) == (12, "ny_pm")
    october = ses.days_from_civil(2026, 10, 31) * DAY
    november = ses.days_from_civil(2026, 11, 2) * DAY  # after the 1 November change
    assert q.ny_session(october + 22 * 3600) == (18, "asia")
    assert q.ny_session(november + 22 * 3600) == (17, "break")
    assert q.ny_session(winter + 7 * 3600) == (2, "london")
    assert q.ny_session(winter + 6 * 3600 + 45 * 60) == (1, "asia")


def test_every_new_york_hour_has_exactly_one_bucket():
    winter = ses.days_from_civil(2026, 1, 15) * DAY
    buckets = [q.ny_session(winter + 5 * 3600 + h * 3600)[1] for h in range(24)]  # NY hours 0 .. 23
    assert buckets == ["asia"] * 2 + ["london"] * 5 + ["ny_am"] * 5 + ["ny_pm"] * 5 + ["break"] + ["asia"] * 6


def test_diagnostics_take_the_hour_of_the_signal_candles_open():
    summer = ses.days_from_civil(2026, 7, 1) * DAY
    start = summer + 9 * 3600  # 05:00 New York
    candles = zigzag(start=start)
    at = closes_at(15, start)  # the signal candle (15) opens at 12:45 UTC = 08:45 New York
    d = q.diagnostics(candles, at, "BUY", 90.0, 1.0)
    assert (d.ny_hour, d.ny_session) == q.ny_session(at - M15)


def test_closed_hours_flags_over_a_weekend():
    friday = ses.days_from_civil(2026, 12, 4)
    assert ses.weekday(friday) == ses.FRIDAY
    start = friday * DAY + 18 * 3600  # Friday 13:00 New York (US winter time)
    n = 214  # to Sunday 23:30 UTC
    # Pivot low at candle 8 (Friday 20:00 UTC = 15:00 NY), then lows and highs rising every candle.
    mids = np.concatenate([100.0 - np.arange(9) * 1.0, 92.0 + np.arange(1, n - 8) * 0.1])
    candles = from_mid(mids, start)
    pivot = t(8, start)
    at = pivot + 3 * M15
    d = q.diagnostics(candles, at, "BUY", 95.0, 1.0)
    assert d.swing_time == pivot and d.swing_since == at
    assert (d.swing_formed_closed, d.swing_span_closed) == (0, 0)
    sunday = closes_at(n - 1, start)
    assert ses.is_open(sunday - M15)
    d = q.diagnostics(candles, sunday, "BUY", 95.0, 1.0)
    assert d.swing_time == pivot
    assert (d.swing_formed_closed, d.swing_span_closed) == (0, 1)
    # Pivot at candle 14 (21:30 UTC): its five candles reach 22:00 UTC = 17:00 NY Friday, the weekly close.
    mids = np.concatenate([100.0 - np.arange(15) * 1.0, 86.0 + np.arange(1, 10) * 0.1])
    late = from_mid(mids, start)
    d = q.diagnostics(late, t(14, start) + 3 * M15, "BUY", 90.0, 1.0)
    assert d.swing_time == t(14, start) and d.swing_formed_closed == 1 and d.swing_span_closed == 1


def test_closed_hours_helper_checks_every_candle_in_the_range():
    friday = ses.days_from_civil(2026, 12, 4) * DAY
    assert q.closed_hours(friday + 21 * 3600, friday + 22 * 3600) == 0  # 16:00-17:00 NY
    assert q.closed_hours(friday + 21 * 3600, friday + 22 * 3600 + M15) == 1
    assert q.closed_hours(friday + 22 * 3600, friday + 22 * 3600) == 0  # empty range


# --- zones, ATR baseline and context completeness ---------------------------------------


def test_atr_regime_boundaries():
    assert q.atr_regime(0.7999) == "low"
    assert q.atr_regime(0.8) == "normal" and q.atr_regime(1.25) == "normal"
    assert q.atr_regime(1.2501) == "high"
    assert q.atr_regime(None) is None and q.atr_regime(float("nan")) is None


def test_atr_baseline_ratio_and_regime_on_a_flat_frame():
    candles = flat(1400)
    at = closes_at(1399)
    for atr, regime in ((0.79, "low"), (0.8, "normal"), (1.0, "normal"), (1.25, "normal"), (1.26, "high")):
        d = q.diagnostics(candles, at, "BUY", 100.0, atr)
        assert d.context_complete and d.incomplete_reason is None
        assert d.atr_baseline == 1.0 and d.atr_ratio == pytest.approx(atr) and d.atr_regime == regime
    assert (d.bull_zone_state, d.bear_zone_state) == (None, None)  # no swing, no zone
    assert d.swing_reason == q.NO_ANCHOR and d.m15_structure == st.INSUFFICIENT


def test_frame_too_short_leaves_context_empty_and_swing_fields_valid():
    candles = flat(1299)
    v_at(candles, 1290)
    at = closes_at(1298)
    d = q.diagnostics(candles, at, "BUY", 100.0, 1.0)
    assert not d.context_complete and d.incomplete_reason == q.FRAME_TOO_SHORT
    for name in ("bull_zone_dist_atr", "bull_zone_state", "bull_zone_known_at", "bear_zone_dist_atr",
                 "bear_zone_state", "bear_zone_known_at", "atr_baseline", "atr_ratio", "atr_regime"):  # fmt: skip
        assert getattr(d, name) is None, name
    assert d.swing_time == t(1290) and d.swing_price == 97.0 and d.swing_reason is None
    longer = flat(1300)
    v_at(longer, 1291)
    assert q.diagnostics(longer, closes_at(1299), "BUY", 100.0, 1.0).context_complete


def test_missing_atr_marks_context_incomplete_but_keeps_the_rest():
    candles = flat(1400)
    v_at(candles, 1370)
    for atr in (None, float("nan"), 0.0, -1.0):
        d = q.diagnostics(candles, closes_at(1399), "BUY", 100.0, atr)
        assert not d.context_complete and d.incomplete_reason == q.NO_ATR
        assert d.bull_zone_dist_atr is None and d.atr_ratio is None and d.atr_regime is None
        assert d.bull_zone_state == st.UNTOUCHED and d.atr_baseline is not None
        assert d.swing_time == t(1370)


def test_zones_are_found_within_the_lookback_and_measured_from_the_entry():
    candles = flat(1400)
    v_at(candles, 50)  # older than 960 candles at the end: excluded
    at = closes_at(1399)
    d = q.diagnostics(candles, at, "BUY", 100.0, 1.0)
    assert d.bull_zone_state is None and d.bull_zone_dist_atr is None and d.bear_zone_state is None
    closed = q.closed_by(candles, at)
    atr = ind.atr(closed["high"], closed["low"], closed["close"], 14)
    every = st.find_zones(closed, st.find_swings(closed, 2, M15), atr, at, "M15", M15, max_zones=None)
    assert any(z.side == st.BULLISH and z.state != st.BROKEN for z in every)  # only the lookback removed it

    v_at(candles, 1370)
    d = q.diagnostics(candles, at, "BUY", 100.0, 1.25)
    closed = q.closed_by(candles, at)
    atr = ind.atr(closed["high"], closed["low"], closed["close"], 14)
    recent = [s for s in st.find_swings(closed, 2, M15) if s.time >= at - 960 * M15]
    zones = st.find_zones(closed, recent, atr, at, "M15", M15, max_zones=None)
    support, resistance = st.nearest(zones, 100.0)
    assert support.swing_time == t(1370) and resistance.swing_time == t(1371)
    assert d.bull_zone_state == st.UNTOUCHED and d.bull_zone_known_at == t(1370) + 3 * M15
    assert d.bull_zone_dist_atr == pytest.approx((100.0 - support.high) / 1.25)
    assert d.bear_zone_state == st.UNTOUCHED and d.bear_zone_known_at == t(1371) + 3 * M15
    assert d.bear_zone_dist_atr == pytest.approx((resistance.low - 100.0) / 1.25)
    # Entry inside the zone: distance 0, never negative.
    inside = q.diagnostics(candles, at, "BUY", 97.3, 1.0)
    assert inside.bull_zone_dist_atr == 0.0 and inside.bull_zone_known_at == t(1370) + 3 * M15


def test_a_wick_into_the_zone_marks_it_tested():
    candles = flat(1400)
    v_at(candles, 1370)
    put(candles, 1380, 100.0, 100.5, 97.5, 98.0)  # dips into [97, 97.59] and closes above the low
    put(candles, 1381, 98.0, 98.3, 97.9, 98.2)  # no rise of 1 ATR: the dip makes no zone of its own
    put(candles, 1382, 98.2, 98.3, 97.9, 98.2)
    d = q.diagnostics(candles, closes_at(1399), "BUY", 100.0, 1.0)
    assert d.bull_zone_state == st.TESTED and d.bull_zone_known_at == t(1370) + 3 * M15


def test_zone_fields_match_an_independent_computation_on_a_random_walk():
    candles = walk(1600, seed=11)
    both = 0
    for i in range(1350, 1600, 23):
        at = closes_at(i)
        entry = float(candles["close"].iloc[i])
        atr = atr_at(candles, i)
        d = q.diagnostics(candles, at, "SELL", entry, atr)
        closed = candles.iloc[: i + 1]
        series = ind.atr(closed["high"], closed["low"], closed["close"], 14)
        recent = [s for s in st.find_swings(closed, 2, M15) if s.time >= at - 960 * M15]
        support, resistance = st.nearest(st.find_zones(closed, recent, series, at, "M15", M15, max_zones=None), entry)
        if support is None:
            assert d.bull_zone_state is None
        else:
            assert d.bull_zone_state == support.state and d.bull_zone_known_at == support.known_at
            assert d.bull_zone_dist_atr == pytest.approx(max(0.0, entry - support.high) / atr)
        if resistance is None:
            assert d.bear_zone_state is None
        else:
            assert d.bear_zone_state == resistance.state and d.bear_zone_known_at == resistance.known_at
            assert d.bear_zone_dist_atr == pytest.approx(max(0.0, resistance.low - entry) / atr)
        both += support is not None and resistance is not None
        assert d.atr_baseline == pytest.approx(float(np.median(series.to_numpy()[-960:])))
        assert d.atr_ratio == pytest.approx(atr / d.atr_baseline)
        structure = st.structure_at(st.find_swings(closed, 2, M15), at)
        assert (d.m15_structure, d.m15_structure_reason) == (structure.state, structure.reason)
    assert both > 0


def test_a_failing_context_step_never_changes_the_swing_fields(monkeypatch):
    candles = flat(1400)
    v_at(candles, 1370)
    at = closes_at(1399)
    good = q.diagnostics(candles, at, "BUY", 100.0, 1.0)

    def boom(*args, **kwargs):
        raise ValueError("zone step failed")

    monkeypatch.setattr(st, "find_zones", boom)
    bad = q.diagnostics(candles, at, "BUY", 100.0, 1.0)
    assert not bad.context_complete and bad.incomplete_reason == q.CONTEXT_ERROR
    assert bad.bull_zone_state is None and bad.atr_baseline is None
    swing_fields = ("swing_def", "swing_time", "swing_price", "swing_since", "swing_hole", "swing_reason",
                    "any_pivot_since", "swing_formed_closed", "swing_span_closed", "m15_structure", "ny_hour")  # fmt: skip
    for name in swing_fields:
        assert getattr(bad, name) == getattr(good, name), name


def test_diagnostics_to_dict_is_plain_and_versioned():
    d = q.diagnostics(zigzag(), closes_at(26), "BUY", 95.0, 1.0)
    out = d.to_dict()
    assert out["diag_version"] == 1 and out["swing_def"] == "A"
    assert out["swing_time"] == t(20) and out["swing_since"] == closes_at(22)
    assert out["any_pivot_since"] == closes_at(26)
    expected = {
        "diag_version", "swing_def", "swing_time", "swing_price", "swing_since", "swing_hole", "swing_reason",
        "any_pivot_since", "swing_formed_closed", "swing_span_closed", "m15_structure", "m15_structure_reason",
        "bull_zone_dist_atr", "bull_zone_state", "bull_zone_known_at", "bear_zone_dist_atr", "bear_zone_state",
        "bear_zone_known_at", "ny_hour", "ny_session", "atr_baseline", "atr_ratio", "atr_regime",
        "context_complete", "incomplete_reason",
    }  # fmt: skip
    assert set(out) == expected
    full = q.diagnostics(walk(1400, seed=2), closes_at(1399), "SELL", 2000.0, 1.5).to_dict()
    assert full["context_complete"] is True
    for value in [*out.values(), *full.values()]:  # plain Python types only: SQLite binds them, JSON writes them
        assert value is None or type(value) in (bool, int, float, str), (type(value), value)
    with pytest.raises(Exception):
        d.swing_time = 0  # frozen


# --- outcome classes and net R ------------------------------------------------------------


def test_outcome_classes():
    assert q.outcome_class("win", "tp") == q.TP
    assert q.outcome_class("loss", "sl") == q.SL
    assert q.outcome_class("breakeven", "time") == q.EXPIRED
    assert q.outcome_class("win", "time") == q.EXPIRED
    assert q.outcome_class("no_entry", None) == q.NO_ENTRY
    assert q.outcome_class("open", None) == q.OPEN
    assert q.outcome_class("pending_entry", None) == q.OPEN
    assert q.outcome_class(None, None) == q.OPEN  # not worked out yet
    assert q.outcome_class("uncertain", None) == q.AMBIGUOUS
    assert q.outcome_class("uncertain", "tp") == q.AMBIGUOUS
    with pytest.raises(ValueError):
        q.outcome_class("win", None)
    with pytest.raises(ValueError):
        q.outcome_class("lost", "sl")


def test_net_r_at_equals_simulate_reprice():
    result = sim.SimResult(
        signal_id="r1-BUY-1", side="BUY", signal_time=0, expires_at=900, state="win", fill_price=2000.0,
        stop_loss=1998.5, exit_reason="tp", exit_time=1800, gross_r=2.0, net_r=1.8, costs=0.3,
    )  # fmt: skip
    for cost in (0.0, 0.3, 0.6):
        repriced = sim.reprice(result, sim.Costs(spread=cost), 1.5)
        assert q.net_r_at(asdict(result), cost) == pytest.approx(repriced.net_r, abs=1e-12)
    assert q.net_r_at({"state": "open", "fill_price": 1.0, "stop_loss": 0.5, "gross_r": 1.0}, 0.3) is None
    assert q.net_r_at({"state": "uncertain", "fill_price": 1.0, "stop_loss": 0.5, "gross_r": 1.0}, 0.3) is None
    assert q.net_r_at({"state": "loss", "exit_reason": "sl", "fill_price": 1.0, "stop_loss": 1.0, "gross_r": -1.0}, 0.3) is None
    with pytest.raises(ValueError):
        q.net_r_at(asdict(result), -0.1)


# --- statistics -----------------------------------------------------------------------------


def row(rid: str, state: str | None, exit_reason: str | None = None, gross: float | None = None, *,
        fill: float | None = None, stop: float | None = None, exit_time: int | None = None,
        signal_time: int = START, s1: int | None = 1) -> dict:  # fmt: skip
    return {
        "id": rid, "state": state, "exit_reason": exit_reason, "gross_r": gross, "fill_price": fill,
        "stop_loss": stop, "exit_time": exit_time, "signal_time": signal_time, "s1": s1,
    }  # fmt: skip


def sample_rows() -> list[dict]:
    return [
        row("a", "win", "tp", 2.0, fill=100.0, stop=99.0, exit_time=START + 1000),
        row("b", "loss", "sl", -1.0, fill=100.0, stop=101.0, exit_time=START + 2000),
        row("c", "breakeven", "time", 0.5, fill=100.0, stop=98.0, exit_time=START + 3000),
        row("d", "no_entry"),
        row("e", "pending_entry"),
        row("f", "open", fill=100.0, stop=99.0),
        row("g", "uncertain", fill=100.0, stop=99.0),
        row("h", "uncertain"),
    ]


def test_variant_stats_counts_and_r_on_hand_made_rows():
    s = q.variant_stats(sample_rows(), 10)
    assert {k: s[k] for k in ("opportunities", "selected", "entered", "tp", "sl", "expired", "no_entry",
                              "open", "ambiguous", "closed")} == {  # fmt: skip
        "opportunities": 10, "selected": 8, "entered": 5, "tp": 1, "sl": 1, "expired": 1, "no_entry": 1,
        "open": 2, "ambiguous": 2, "closed": 3,
    }  # fmt: skip
    assert s["win"]["num"] == 1 and s["win"]["den"] == 3 and s["win"]["rate"] == pytest.approx(1 / 3)
    # Net R at 0.30: 2.0 - 0.3/1 = 1.7; -1.0 - 0.3/1 = -1.3; 0.5 - 0.3/2 = 0.35.
    assert s["avg_net_r"]["0.30"] == pytest.approx(0.75 / 3)
    assert s["avg_net_r"]["0.60"] == pytest.approx(0.0, abs=1e-12)  # 1.4 - 1.6 + 0.2
    assert s["r_per_opportunity"]["0.30"] == pytest.approx(0.075)
    assert s["max_drawdown_r"]["0.30"] == pytest.approx(1.3)
    assert s["max_drawdown_r"]["0.60"] == pytest.approx(1.6)
    assert set(s["avg_net_r"]) == set(s["r_per_opportunity"]) == set(s["max_drawdown_r"]) == {"0.30", "0.60"}


def test_variant_stats_with_nothing_closed_says_none_not_zero():
    s = q.variant_stats([row("d", "no_entry"), row("e", "open", fill=1.0)], 2)
    assert s["closed"] == 0 and s["win"] == {"num": 0, "den": 0, "rate": None}
    for field in ("avg_net_r", "r_per_opportunity", "max_drawdown_r"):
        assert s[field] == {"0.30": None, "0.60": None}
    empty = q.variant_stats([], 0)
    assert empty["selected"] == 0 and empty["opportunities"] == 0 and empty["avg_net_r"]["0.30"] is None
    with pytest.raises(ValueError):
        q.variant_stats([], -1)


def test_max_drawdown_follows_exit_time_order_not_row_order():
    rows = [
        row("B", "loss", "sl", -1.0, fill=10.0, stop=11.0, exit_time=20),
        row("A", "win", "tp", 1.0, fill=10.0, stop=9.0, exit_time=10),
        row("D", "win", "tp", 1.0, fill=10.0, stop=9.0, exit_time=40),
        row("C", "loss", "sl", -1.0, fill=10.0, stop=11.0, exit_time=30),
    ]
    s = q.variant_stats(rows, 4, costs=(0.0,))
    assert s["max_drawdown_r"] == {"0.00": 2.0}  # +1, -1, -1, +1 by exit time: peak 1 down to -1
    assert q.max_drawdown([-1.0, 1.0, 1.0, -1.0]) == 1.0  # the row order would say 1
    assert q.max_drawdown([1.0, 2.0]) == 0.0 and q.max_drawdown([-0.5]) == 0.5 and q.max_drawdown([]) == 0.0


def test_a_closed_row_without_r_is_an_error_not_a_silent_skip():
    with pytest.raises(ValueError):
        q.variant_stats([row("x", "win", "tp", None, fill=1.0, stop=0.5, exit_time=1)], 1)


def test_tp_first_rate_only_from_the_gate_on():
    stats = q.variant_stats([row(str(i), "win", "tp", 1.0, fill=1.0, stop=0.5, exit_time=i) for i in range(60)]
                            + [row(f"s{i}", "loss", "sl", -1.0, fill=1.0, stop=1.5, exit_time=100 + i) for i in range(39)],
                            99)  # fmt: skip
    assert q.tp_first(stats) == {"n": 99, "needed": 100, "rate": None}
    stats["sl"] += 1
    assert q.tp_first(stats) == {"n": 100, "needed": 100, "rate": 0.6}


def test_split_sample_refuses_rows_outside_the_s1_sample():
    rows = [row("a", "win", "tp", 1.0, fill=1.0, stop=0.5, exit_time=1, s1=1), row("b", "no_entry", s1=0)]
    c0, s1, skipped = q.split_sample(rows)
    assert [r["id"] for r in c0] == ["a", "b"] and [r["id"] for r in s1] == ["a"] and [r["id"] for r in skipped] == ["b"]
    with pytest.raises(ValueError):
        q.split_sample([row("n", "no_entry", s1=None)])


# --- day-cluster bootstrap and the frozen evaluation -------------------------------------------


def day_rows(days: int, s1_r: float, skip_r: float, *, per_day: int = 2, start: int = START) -> list[dict]:
    """Each UTC day: per_day closed S1 rows of gross s1_r and per_day closed skipped rows of gross skip_r
    (fill 100, stop 1 away), plus some noise so the days differ."""
    rows = []
    base = start - start % DAY
    rng = np.random.default_rng(days)
    for d in range(days):
        for j in range(per_day):
            for s1, gross in ((1, s1_r), (0, skip_r)):
                at = base + d * DAY + 3600 * (j + 1) + 60 * s1
                noise = float(rng.normal(0.0, 0.2))
                reason, state = ("tp", "win") if gross + noise > 0 else ("sl", "loss")
                rows.append(row(f"{d}-{j}-{s1}", state, reason, gross + noise, fill=100.0, stop=99.0,
                                exit_time=at + 1800, signal_time=at, s1=s1))  # fmt: skip
    rows.append(row("open", "open", fill=100.0, stop=99.0, signal_time=base + 3600, s1=1))  # never in R
    rows.append(row("amb", "uncertain", signal_time=base + 7200, s1=0))
    return rows


def reference_bootstrap(rows: list[dict], cost: float, resamples: int, seed: int) -> dict[str, np.ndarray]:
    """The documented procedure written out plainly: days sorted, one draw of (resamples, days) indices."""
    closed = [r for r in rows if q.outcome_class(r["state"], r["exit_reason"]) in q.CLOSED_CLASSES]
    days = sorted({r["signal_time"] // DAY for r in closed})
    rng = np.random.default_rng(seed)
    pick = rng.integers(0, len(days), size=(resamples, len(days)))
    out = {"c0": [], "s1": [], "opp": [], "diff": []}
    for draw in pick:
        c0 = [q.net_r_at(r, cost) for d in draw for r in closed if r["signal_time"] // DAY == days[d]]
        s1 = [q.net_r_at(r, cost) for d in draw for r in closed if r["signal_time"] // DAY == days[d] and r["s1"] == 1]
        out["c0"].append(sum(c0) / len(c0))
        out["s1"].append(sum(s1) / len(s1))
        out["opp"].append(sum(s1) / len(c0))
        out["diff"].append(sum(s1) / len(s1) - sum(c0) / len(c0))
    return {k: np.array(v) for k, v in out.items()}


def test_bootstrap_matches_the_documented_procedure():
    rows = day_rows(12, 1.0, -0.5)
    got = q.day_cluster_bootstrap(rows, 0.3, resamples=300, seed=5)
    ref = reference_bootstrap(rows, 0.3, 300, 5)
    for name, values in (("c0", ref["c0"]), ("s1", ref["s1"]), ("s1_per_opportunity", ref["opp"]), ("diff", ref["diff"])):
        lo, hi = np.percentile(values, [2.5, 97.5])
        assert got[name]["lo"] == pytest.approx(lo, rel=1e-9) and got[name]["hi"] == pytest.approx(hi, rel=1e-9), name
    closed = [r for r in rows if q.outcome_class(r["state"], r["exit_reason"]) in q.CLOSED_CLASSES]
    c0 = [q.net_r_at(r, 0.3) for r in closed]
    s1 = [q.net_r_at(r, 0.3) for r in closed if r["s1"] == 1]
    assert got["c0"]["mean"] == pytest.approx(sum(c0) / len(c0))
    assert got["s1"]["mean"] == pytest.approx(sum(s1) / len(s1))
    assert got["s1_per_opportunity"]["mean"] == pytest.approx(sum(s1) / len(c0))
    assert got["diff"]["mean"] == pytest.approx(sum(s1) / len(s1) - sum(c0) / len(c0))
    assert got["days"] == 12 and got["n_closed"] == {"c0": 48, "s1": 24}
    assert got["resamples"] == 300 and got["seed"] == 5 and got["cost"] == 0.3


def test_bootstrap_is_deterministic_with_the_seed():
    rows = day_rows(15, 0.8, -0.2)
    a = q.day_cluster_bootstrap(rows, 0.3, resamples=500, seed=q.SEED)
    b = q.day_cluster_bootstrap(list(reversed(rows)), 0.3, resamples=500, seed=q.SEED)
    assert a == b  # row order does not matter: the days are sorted
    c = q.day_cluster_bootstrap(rows, 0.3, resamples=500, seed=q.SEED + 1)
    assert (c["c0"]["lo"], c["c0"]["hi"]) != (a["c0"]["lo"], a["c0"]["hi"])


def test_bootstrap_of_one_day_has_no_spread_and_paired_difference_is_paired():
    one = [r for r in day_rows(1, 1.0, -1.0) if r["state"] in ("win", "loss")]
    got = q.day_cluster_bootstrap(one, 0.0, resamples=200, seed=1)
    assert got["c0"]["lo"] == pytest.approx(got["c0"]["mean"]) and got["c0"]["hi"] == pytest.approx(got["c0"]["mean"])
    # Every closed row is S1: S1 equals C0 in every resample, so the paired difference is exactly 0.
    all_s1 = [dict(r, s1=1) for r in day_rows(10, 1.0, -1.0)]
    got = q.day_cluster_bootstrap(all_s1, 0.3, resamples=200, seed=1)
    assert got["diff"] == {"mean": pytest.approx(0.0, abs=1e-12), "lo": pytest.approx(0.0, abs=1e-12),
                           "hi": pytest.approx(0.0, abs=1e-12)}  # fmt: skip


def test_bootstrap_without_closed_rows_gives_none():
    got = q.day_cluster_bootstrap([row("d", "no_entry", s1=1)], 0.3, resamples=100, seed=1)
    assert got["days"] == 0 and got["n_closed"] == {"c0": 0, "s1": 0}
    for name in ("c0", "s1", "s1_per_opportunity", "diff"):
        assert got[name] == {"mean": None, "lo": None, "hi": None}
    only_skipped = [r for r in day_rows(5, 1.0, -1.0) if r["s1"] == 0]
    got = q.day_cluster_bootstrap(only_skipped, 0.3, resamples=100, seed=1)
    assert got["c0"]["mean"] is not None and got["s1"] == {"mean": None, "lo": None, "hi": None}


EVALUATION_KEYS = {
    "computed_at", "prereg_sha256", "cost", "days", "n_closed", "c0", "s1", "s1_per_opportunity", "diff",
    "stress_0.60", "passed", "rule",
}  # fmt: skip


def test_evaluation_passes_only_when_both_lower_bounds_are_above_zero():
    good = q.evaluate(day_rows(40, 1.5, -1.0), 0.3, computed_at=1_800_000_000.5, prereg_sha256="ab" * 32,
                      resamples=2000)  # fmt: skip
    assert set(good) == EVALUATION_KEYS
    assert good["passed"] is True and good["cost"] == 0.3 and good["days"] == 40
    assert good["computed_at"] == 1_800_000_000.5 and good["prereg_sha256"] == "ab" * 32
    assert good["n_closed"] == {"c0": 160, "s1": 80}
    assert good["s1"]["lo"] > 0 and good["diff"]["lo"] > 0
    assert set(good["stress_0.60"]) == {"c0", "s1", "diff"}
    assert good["stress_0.60"]["s1"]["mean"] == pytest.approx(good["s1"]["mean"] - 0.3)  # stop 1 away: 0.3 R more
    for part in ("c0", "s1", "s1_per_opportunity", "diff"):
        assert set(good[part]) == {"mean", "lo", "hi"}
        assert good[part]["lo"] <= good[part]["mean"] <= good[part]["hi"]
    assert "0.30" in good["rule"] and "10000" not in good["rule"] and "2000" in good["rule"]

    # S1 positive but no better than C0 (the skipped rows do a little better): the difference's lower bound is below 0.
    same = q.evaluate(day_rows(40, 1.0, 1.2), 0.3, computed_at=1.0, resamples=2000)
    assert same["s1"]["lo"] > 0 and same["passed"] is False
    # S1 better than C0 but losing: fails on the S1 lower bound.
    losing = q.evaluate(day_rows(40, -0.2, -1.5), 0.3, computed_at=1.0, resamples=2000)
    assert losing["diff"]["lo"] > 0 and losing["s1"]["lo"] < 0 and losing["passed"] is False


def test_evaluation_defaults_are_the_preregistered_ones_and_deterministic():
    rows = day_rows(20, 0.9, -0.3)
    a = q.evaluate(rows, computed_at=5.0)
    b = q.evaluate(rows, computed_at=5.0)
    assert a == b and a["cost"] == 0.3 and "stress_0.60" in a and a["prereg_sha256"] is None
    assert "10000" in a["rule"] and str(q.SEED) in a["rule"]
    with pytest.raises(ValueError):
        q.evaluate(rows + [row("n", "win", "tp", 1.0, fill=1.0, stop=0.5, exit_time=1, s1=None)], computed_at=5.0)


def test_evaluation_is_plain_json():
    import json

    out = q.evaluate(day_rows(8, 1.0, -0.5), computed_at=2.0, resamples=200)
    assert json.loads(json.dumps(out)) == out
