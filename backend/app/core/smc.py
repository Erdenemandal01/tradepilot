"""Smart Money Concepts (SMC) objects for the chart: view only, never a signal.

Pure calculation (no I/O, no clock) for the chart's on/off layers «Order block», «FVG», «BOS / CHoCH»,
«Liquidity» and «Kill zone». SMC is popular but unproven: earlier pre-registered searches found no rule with a
proven edge, so nothing here creates, flips, blocks or grades a signal. Times are UTC Unix seconds.

No look-ahead. Every function takes CLOSED candles only (rows whose ``closed`` column is False are ignored)
and judges at an explicit moment ``as_of``. Every object carries ``known_at``: the close time of the candle
that made it knowable; an object exists only when ``known_at <= as_of`` and its state comes only from candles
closed by ``as_of``. So the candles truncated at ``as_of`` give exactly what the full candles give when judged
at ``as_of`` (tests prove it on synthetic candles and on real M15 history). Pass objects computed with the
same ``as_of`` (and the same candles) from one function to the next.

Inputs: ``candles`` has columns time (open time), open, high, low, close and optionally closed; times rise
strictly. ``tf_seconds`` is the candle length. ``atr`` is one ATR(14) value per row of ``candles`` (by
position), as for core.structure. Swings come from ``structure.find_swings`` (k = 2): a swing counts from its
``confirmed_at``.

Definitions (fixed before any measurement):

- ``breaks``: a CLOSE strictly beyond the last confirmed swing high (bullish) or low (bearish) known when the
  candle opened (``confirmed_at <= open time``). The "last" swing is the newest confirmed one; a newer swing of
  the same kind replaces it as the level even when the older one was never broken, and each swing is broken
  at most once. A close exactly at the level is not a break (a wick beyond it neither). The structure that
  held before a break is the direction of the previous break; before the first break of the frame it is
  ``structure_at`` (up: bullish, down: bearish) at the candle's open. A break that continues that structure is
  a BOS, the first break against it a CHoCH; the trend then follows the break. With no earlier break and no
  up / down structure the break is a BOS (nothing to change). A candle that breaks both ways lists the bullish
  break first. ``time`` = open time of the breaking candle, ``known_at`` = its close.
- ``order_blocks``: for a bullish break, the leg starts at the lowest low (first of equal lows) from the
  broken swing's pivot candle to the breaking candle; the order block is the last bearish candle
  (close < open) searching back from the candle before the break to that leg start (inclusive). No bearish
  candle there: no order block. Range = that candle's low .. high; ``known_at`` = the break's ``known_at``.
  Bearish mirrors it (highest high, last bullish candle close > open). Two breaks naming one candle give one
  order block, the earlier one. State from the candles closed after ``known_at`` and by ``as_of``: "broken" at
  the first close beyond the far side (bullish: below the low; bearish: above the high; a close exactly at it
  is not a break), else "tested" at the first candle trading into the range, else "untouched"; ``state_at`` =
  that candle's close time. Only non-broken blocks count toward ``max_items`` (the newest ones are kept);
  broken ones are kept for display, at most ``max_items``. ``max_items=None`` keeps all.
- ``fair_value_gaps``: three candles in a row (no hole) with the third closed by ``as_of``. Bullish when
  low[3rd] > high[1st] (gap high[1st] .. low[3rd]), bearish when high[3rd] < low[1st] (gap high[3rd] ..
  low[1st]). Gaps smaller than ``min_atr`` x ATR of the third candle are ignored (no finite ATR: ignored).
  ``time`` = open time of the middle candle, ``known_at`` = close of the third. State from later candles:
  bullish "partly_filled" at the first low below the gap's high, "filled" at the first low at or below its
  low (bearish: a high above its low, a high at or above its high); else "open". Only non-filled gaps count
  toward ``max_items``; filled ones kept for display, at most ``max_items``.
- ``liquidity`` (pools: where stop-losses may rest; buy side above highs, sell side below lows):
  equal highs = consecutive confirmed swing highs (in confirmation order) at most ``tol_atr`` x ATR (as of the
  newer pivot candle) apart. The pair makes a pool known at the newer swing's ``confirmed_at``; a further
  equal swing high extends the pool (price = the highest member) unless the pool was swept before that swing
  was confirmed (then the new swing stays single). Equal lows mirror it.
  pdh / pdl = high / low of each ended New York trading day. The trading day runs 17:00 to 17:00 New York
  (gold's daily break; MT5 broker daily candles start there), US summer time from core.sessions. Only trading
  days whose 18:00 New York start is open under core.sessions' assumed hours (Monday to Friday days), not the
  frame's first day when the frame starts inside it, only for candles up to 4 hours long, and only when the
  day's start and end are both candle bounds of the frame (UTC-aligned H4 candles straddle 17:00 New York, so
  they make no day levels) and the frame's candles reach the day's end. A day's candles are those opened in it;
  ``known_at`` = the day's end.
  asian_high / asian_low = high / low of the ICT Asian range (New York 20:00-00:00, the Asian kill zone below),
  for candles up to 1 hour long and only when the window is fully covered (no missing candle);
  ``known_at`` = the window's end.
  ``swept_at`` = close time of the first candle opened at or after the pool's last update (``known_at``, or the
  newest member's confirmation) whose wick passed the level strictly (high above / low below), by ``as_of``.
  Two keyword options (off by default; the research uses neither):
  ``broker_hours=True``: candles that opened while core.sessions' assumed broker hours have the market closed
  (the weekend, the 17:00-18:00 New York break; a 24/7 feed trades then) neither make a day / Asian range nor
  sweep a pool. Equal highs / lows still come from the swings given.
  ``day_candles`` (with ``day_step``): the day levels come from these candles (closed by ``as_of``; usually a
  longer frame of the same market, for a frame too short to hold a whole trading day, e.g. 1500 M1 candles)
  instead of ``candles``; ``swept_at`` still comes from ``candles``, and for the time before their first
  candle from ``day_candles``.
- ``sweeps``: a pool's sweeping candle (the one closing at ``swept_at``, whose wick passed the level) that, or
  one of the next ``max_back`` candles (in a row, no hole, closed by ``as_of``), closes back on the pool's
  original side (buy side: at or below the level; sell side: at or above it): a stop-loss hunt / false
  breakout. ``known_at`` = that close; ``extreme`` = the farthest wick from the sweeping candle to that one. A
  buy-side sweep points down (bearish), a sell-side one up (bullish).
- ``kill_zones``: the ICT windows in New York time, converted to UTC with core.sessions' summer time:
  Asian 20:00-00:00, London 02:00-05:00, New York 07:00-10:00, each kept only when core.sessions' assumed
  hours have the market open at its start (so no weekend windows; holidays unknown). A New York wall time
  that occurs twice takes its first occurrence; one skipped by the spring change keeps winter time (as
  zoneinfo does with fold 0).
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any, Callable, Iterable, Sequence

import numpy as np
import pandas as pd

from backend.app.core import indicators as ind
from backend.app.core import sessions
from backend.app.core import structure as st

HOUR = sessions.HOUR
DAY = sessions.DAY

BOS = "bos"
CHOCH = "choch"
BULLISH = st.BULLISH
BEARISH = st.BEARISH

UNTOUCHED = st.UNTOUCHED
TESTED = st.TESTED
BROKEN = st.BROKEN

OPEN = "open"
PARTLY_FILLED = "partly_filled"
FILLED = "filled"

BUY = "buy"  # buy-side liquidity: above highs (buy stops of short sellers, breakout buyers)
SELL = "sell"  # sell-side liquidity: below lows

EQUAL_HIGHS = "equal_highs"
EQUAL_LOWS = "equal_lows"
PDH = "pdh"
PDL = "pdl"
ASIAN_HIGH = "asian_high"
ASIAN_LOW = "asian_low"

ASIAN = "asian"
LONDON = "london"
NEW_YORK = "new_york"

MAX_ITEMS = 10
FVG_MIN_ATR = 0.1
EQUAL_TOL_ATR = 0.1
SWEEP_MAX_BACK = 2
ATR_PERIOD = 14
DAY_START_HOUR = 17  # New York: the trading day runs 17:00 -> 17:00
DAY_OPEN_HOUR = sessions.OPEN_HOUR  # 18:00 New York: a trading day counts when the market is open then
PDH_MAX_TF = 4 * HOUR  # previous-day levels only for candles up to H4
ASIAN_MAX_TF = HOUR  # the 4-hour Asian range only for candles up to H1

# (name, start hour, end hour in New York, chart label, Mongolian label)
KILL_ZONE_HOURS = (
    (ASIAN, 20, 24, "Asian", "Азийн сесс (Нью-Йоркийн 20:00–00:00)"),
    (LONDON, 2, 5, "London", "Лондонгийн нээлт (Нью-Йоркийн 02:00–05:00)"),
    (NEW_YORK, 7, 10, "NY", "Нью-Йоркийн нээлт (Нью-Йоркийн 07:00–10:00)"),
)

_POOL_LABEL = {
    EQUAL_HIGHS: "BSL", EQUAL_LOWS: "SSL", PDH: "PDH", PDL: "PDL", ASIAN_HIGH: "Asian H", ASIAN_LOW: "Asian L",
}  # fmt: skip
_POOL_ORDER = {EQUAL_HIGHS: 0, EQUAL_LOWS: 1, PDH: 2, PDL: 3, ASIAN_HIGH: 4, ASIAN_LOW: 5}
_PRICE_COLUMNS = ("open", "high", "low", "close")


# --- objects ----------------------------------------------------------------


@dataclass(frozen=True)
class Break:
    kind: str  # BOS or CHOCH
    direction: str  # BULLISH (a close above a swing high) or BEARISH (below a swing low)
    level: float  # the swing price broken
    swing_time: int  # open time of the broken swing's pivot candle
    time: int  # open time of the breaking candle
    known_at: int  # its close time
    tf: str = ""
    label: str = ""  # "BOS" or "CHoCH", for the chart
    reason_mn: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class OrderBlock:
    direction: str  # BULLISH or BEARISH (the break it came from)
    low: float
    high: float
    candle_time: int  # open time of the order-block candle
    known_at: int  # = the break's known_at
    state: str  # UNTOUCHED, TESTED or BROKEN at the as_of it was computed for
    state_at: int | None  # close time of the candle that broke (or first tested) it
    reason_mn: str
    tf: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class FVG:
    direction: str  # BULLISH or BEARISH
    low: float
    high: float
    time: int  # open time of the middle candle
    known_at: int  # close time of the third candle
    state: str  # OPEN, PARTLY_FILLED or FILLED
    state_at: int | None  # close time of the candle that filled (or first entered) it
    tf: str = ""
    reason_mn: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Pool:
    side: str  # BUY (above highs) or SELL (below lows)
    price: float
    kind: str  # EQUAL_HIGHS, EQUAL_LOWS, PDH, PDL, ASIAN_HIGH or ASIAN_LOW
    known_at: int
    swept_at: int | None  # close time of the first later candle whose wick passed the level
    tf: str = ""
    label: str = ""  # BSL, SSL, PDH, PDL, Asian H, Asian L
    start_time: int | None = None  # open time of the (first) candle that made the level
    count: int = 1  # swings in an equal highs / lows pool
    reason_mn: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Sweep:
    side: str  # the pool's side: BUY (wick above, close back below) or SELL
    pool_kind: str
    level: float  # the pool's price
    extreme: float  # the farthest wick beyond it
    time: int  # open time of the candle whose wick passed the level
    known_at: int  # close time of the candle that closed back
    tf: str = ""
    direction: str = ""  # BEARISH after a buy-side sweep, BULLISH after a sell-side one
    reason_mn: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class KillZone:
    name: str  # ASIAN, LONDON or NEW_YORK
    start: int  # UTC
    end: int  # UTC
    label: str = ""  # Asian, London, NY
    label_mn: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# --- inputs -----------------------------------------------------------------


def _check_step(tf_seconds: Any) -> int:
    if tf_seconds is None:
        raise TypeError("tf_seconds is required (the candle length in seconds)")
    if isinstance(tf_seconds, bool) or not isinstance(tf_seconds, (int, np.integer)) or tf_seconds <= 0:
        raise ValueError(f"tf_seconds must be a positive integer, got {tf_seconds!r}")
    return int(tf_seconds)


def _check_time(value: Any, name: str) -> int:
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{name} must be a time in UTC seconds, got {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return int(number)


def _check_max(max_items: Any) -> int | None:
    if max_items is None:
        return None
    if isinstance(max_items, bool) or not isinstance(max_items, (int, np.integer)) or max_items < 0:
        raise ValueError(f"max_items must be a non-negative integer or None, got {max_items!r}")
    return int(max_items)


def _check_ratio(value: Any, name: str) -> float:
    number = float(value)
    if not math.isfinite(number) or number < 0.0:
        raise ValueError(f"{name} must be a finite number >= 0, got {value!r}")
    return number


def _closed_rows(candles: pd.DataFrame) -> np.ndarray | None:
    """Rows to keep: those marked closed when the frame has a ``closed`` column (an open candle never counts)."""
    if "closed" not in candles.columns:
        return None
    return np.asarray(candles["closed"], dtype=bool)


def _arrays(candles: pd.DataFrame, keep: np.ndarray | None) -> tuple[np.ndarray, ...]:
    """(times, opens, highs, lows, closes) of the kept rows; times must rise strictly."""
    missing = [c for c in ("time", *_PRICE_COLUMNS) if c not in candles.columns]
    if missing:
        raise ValueError(f"candles lack column(s) {missing}")
    times = candles["time"].to_numpy(dtype=np.int64)
    prices = [candles[c].to_numpy(dtype=float) for c in _PRICE_COLUMNS]
    if keep is not None:
        times = times[keep]
        prices = [p[keep] for p in prices]
    if times.size > 1 and bool(np.any(np.diff(times) <= 0)):
        raise ValueError("candle times must be strictly increasing")
    return (times, *prices)


def _atr_values(atr: pd.Series | Sequence[float] | None, candles: pd.DataFrame, keep: np.ndarray | None,
                arrays: tuple[np.ndarray, ...]) -> np.ndarray:  # fmt: skip
    """ATR per kept row: the caller's series (one value per row of ``candles``) or ATR(14) of the closed candles.

    Wilder's ATR at a row depends only on the rows before it, so a later candle never changes it."""
    if atr is None:
        _times, _opens, highs, lows, closes = arrays
        value = ind.atr(pd.Series(highs), pd.Series(lows), pd.Series(closes), ATR_PERIOD)
        return value.to_numpy(dtype=float)
    values = np.asarray(atr, dtype=float)
    if values.shape != (len(candles),):
        raise ValueError(f"atr must hold one value per candle: {values.shape} vs {len(candles)} candles")
    return values[keep] if keep is not None else values


def _n_known(times: np.ndarray, step: int, as_of: int) -> int:
    """How many of the (time-ordered) candles closed by ``as_of``."""
    return int(np.searchsorted(times + step, as_of, side="right"))


def _first(values: np.ndarray, start: int, stop: int, test: Callable[[np.ndarray], np.ndarray]) -> int:
    """First index j in [start, stop) with ``test(values[j])``, or -1. Scans in growing chunks (most hits are near)."""
    size = 32
    j = start
    while j < stop:
        end = min(stop, j + size)
        hit = test(values[j:end])
        if hit.any():
            return j + int(np.argmax(hit))
        j = end
        size *= 4
    return -1


def _index_of(times: np.ndarray, time: int) -> int:
    """Position of the candle that opened at ``time``, or -1."""
    i = int(np.searchsorted(times, time))
    return i if i < times.size and int(times[i]) == int(time) else -1


# --- New York time ------------------------------------------------------------


def _ny_offsets(times: np.ndarray) -> np.ndarray:
    """New York's UTC offset (seconds) at each time: core.sessions.new_york_offset, vectorised."""
    out = np.full(times.shape, -5 * HOUR, dtype=np.int64)
    if times.size == 0:
        return out
    first = sessions.civil_from_days(int(times.min()) // DAY)[0]
    last = sessions.civil_from_days(int(times.max()) // DAY)[0]
    for year in range(first, last + 1):
        start, end = sessions.us_summer_bounds(year)
        out[(times >= start) & (times < end)] = -4 * HOUR
    return out


def broker_open(times: Sequence[int] | np.ndarray) -> np.ndarray:
    """Whether core.sessions' assumed broker hours have the market open at each time: sessions.is_open, vectorised."""
    t = np.asarray(times, dtype=np.int64)
    days, rest = np.divmod(t + _ny_offsets(t), DAY)
    day = (days + 3) % 7  # Monday 0 (1970-01-01 was a Thursday), as sessions.weekday
    hour = rest // HOUR
    closed = (
        ((hour >= sessions.CLOSE_HOUR) & (hour < sessions.OPEN_HOUR))
        | (day == sessions.SATURDAY)
        | ((day == sessions.FRIDAY) & (hour >= sessions.CLOSE_HOUR))
        | ((day == sessions.SUNDAY) & (hour < sessions.OPEN_HOUR))
    )
    return ~closed


def _local_to_utc(local: int) -> int:
    """UTC seconds of a New York wall time given as seconds since 1970-01-01 00:00 New York.

    A wall time that occurs twice (the autumn change) takes its first occurrence (summer time); one that the
    spring change skips keeps winter time. Both as zoneinfo with fold 0."""
    summer = int(local) + 4 * HOUR
    if sessions.new_york_offset(summer) == -4 * HOUR:
        return summer
    return int(local) + 5 * HOUR


# --- breaks: BOS and CHoCH ----------------------------------------------------


def _break_text(tf: str, kind: str, direction: str, level: float, prior: str | None) -> str:
    if direction == BULLISH:
        move = f"үнэ {level:.2f} оргилоос дээш хаагдлаа"
        if kind == CHOCH:
            return f"{tf} CHoCH: {move} — буурах бүтэц эвдэрлээ, чиг өөрчлөгдөж магадгүй."
        if prior is None:
            return f"{tf} BOS: {move} (өмнөх чиг тодорхойгүй байсан)."
        return f"{tf} BOS: {move} — өсөх бүтэц үргэлжилж байна."
    move = f"үнэ {level:.2f} ёроолоос доош хаагдлаа"
    if kind == CHOCH:
        return f"{tf} CHoCH: {move} — өсөх бүтэц эвдэрлээ, чиг өөрчлөгдөж магадгүй."
    if prior is None:
        return f"{tf} BOS: {move} (өмнөх чиг тодорхойгүй байсан)."
    return f"{tf} BOS: {move} — буурах бүтэц үргэлжилж байна."


def breaks(
    candles: pd.DataFrame,
    swings: Iterable[st.Swing],
    as_of: int,
    tf: str,
    tf_seconds: int,
) -> list[Break]:
    """Every BOS / CHoCH of the candles closed by ``as_of``, in time order (see the module text)."""
    step = _check_step(tf_seconds)
    as_of = _check_time(as_of, "as_of")
    times, _opens, _highs, _lows, closes = _arrays(candles, _closed_rows(candles))
    n = _n_known(times, step, as_of)
    known = [s for s in swings if s.confirmed_at <= as_of]
    events: list[tuple[int, int, st.Swing]] = []  # (breaking candle, 0 bullish / 1 bearish, swing)
    if n:
        for kind, order, sign in ((st.HIGH, 0, 1.0), (st.LOW, 1, -1.0)):
            side = sorted((s for s in known if s.kind == kind), key=lambda s: (s.confirmed_at, s.time))
            if not side:
                continue
            # A swing is the level from the first candle opened at or after its confirmation until the next
            # swing of its kind is confirmed.
            starts = np.searchsorted(times[:n], np.array([s.confirmed_at for s in side], dtype=np.int64))
            for m, s in enumerate(side):
                a = int(starts[m])
                b = int(starts[m + 1]) if m + 1 < len(side) else n
                if a >= b:
                    continue
                beyond = sign * closes[a:b] > sign * s.price
                if beyond.any():
                    events.append((a + int(np.argmax(beyond)), order, s))
    events.sort(key=lambda e: (e[0], e[1]))
    found: list[Break] = []
    trend: str | None = None
    for number, (i, order, s) in enumerate(events):
        direction = BULLISH if order == 0 else BEARISH
        if number == 0:
            state = st.structure_at(known, int(times[i])).state
            trend = BULLISH if state == st.UP else BEARISH if state == st.DOWN else None
        kind = BOS if trend in (None, direction) else CHOCH
        text = _break_text(tf, kind, direction, float(s.price), trend)
        label = "BOS" if kind == BOS else "CHoCH"
        found.append(Break(kind, direction, float(s.price), int(s.time), int(times[i]), int(times[i]) + step,
                           tf, label, text))  # fmt: skip
        trend = direction
    return found


# --- order blocks -------------------------------------------------------------


def _block_from(
    brk: Break,
    arrays: tuple[np.ndarray, ...],
    atr: np.ndarray,
    n: int,
    tf: str,
) -> tuple[OrderBlock, int] | None:
    """The break's order block (state not yet judged) and the breaking candle's index, or None."""
    times, opens, highs, lows, closes = arrays
    b = _index_of(times, brk.time)
    s = _index_of(times, brk.swing_time)
    if b < 0 or b >= n or s < 0 or s >= b:
        return None
    a = float(atr[b])
    has_atr = math.isfinite(a) and a > 0.0
    if brk.direction == BULLISH:
        start = s + int(np.argmin(lows[s : b + 1]))  # the leg's low (the first of equal lows)
        found = np.flatnonzero(closes[start:b] < opens[start:b])
        move = float(closes[b] - lows[start])
    else:
        start = s + int(np.argmax(highs[s : b + 1]))
        found = np.flatnonzero(closes[start:b] > opens[start:b])
        move = float(highs[start] - closes[b])
    if found.size == 0:
        return None
    j = start + int(found[-1])
    low, high = float(lows[j]), float(highs[j])
    size = f" ({move / a:.1f} ATR)" if has_atr else ""
    if brk.direction == BULLISH:
        text = (
            f"{tf} өсөх order block {low:.2f}–{high:.2f}: {brk.level:.2f} оргилыг эвдсэн өсөлтийн{size} өмнөх "
            "сүүлийн буурсан лаа. Үнэ буцаж ирвэл эндээс эргэж магадгүй гэж SMC үздэг; батлагдаагүй, "
            "зөвхөн харах зориулалттай."
        )
    else:
        text = (
            f"{tf} буурах order block {low:.2f}–{high:.2f}: {brk.level:.2f} ёроолыг эвдсэн уналтын{size} өмнөх "
            "сүүлийн өссөн лаа. Үнэ буцаж ирвэл эндээс эргэж магадгүй гэж SMC үздэг; батлагдаагүй, "
            "зөвхөн харах зориулалттай."
        )
    return OrderBlock(brk.direction, low, high, int(times[j]), int(brk.known_at), UNTOUCHED, None, text, tf), b


def _judge_block(ob: OrderBlock, b: int, arrays: tuple[np.ndarray, ...], n: int, step: int) -> OrderBlock:
    """The block's state from the candles closed after the break (after candle b) and by as_of."""
    times, _opens, highs, lows, closes = arrays
    if ob.direction == BULLISH:
        broke = _first(closes, b + 1, n, lambda c: c < ob.low)
        # Not broken: every later close is at or above the low, so a candle trades into the block exactly
        # when its low reaches the block's high.
        touched = _first(lows, b + 1, n, lambda x: x <= ob.high)
    else:
        broke = _first(closes, b + 1, n, lambda c: c > ob.high)
        touched = _first(highs, b + 1, n, lambda x: x >= ob.low)
    if broke >= 0:
        return _block_state(ob, BROKEN, int(times[broke]) + step)
    if touched >= 0:
        return _block_state(ob, TESTED, int(times[touched]) + step)
    return ob


def _block_state(ob: OrderBlock, state: str, state_at: int | None) -> OrderBlock:
    return OrderBlock(ob.direction, ob.low, ob.high, ob.candle_time, ob.known_at, state, state_at, ob.reason_mn, ob.tf)


def order_blocks(
    candles: pd.DataFrame,
    breaks: Iterable[Break],
    atr: pd.Series | Sequence[float] | None,
    as_of: int,
    tf: str,
    tf_seconds: int,
    max_items: int | None = MAX_ITEMS,
) -> list[OrderBlock]:
    """Order blocks known at ``as_of`` with their state then: the newest ``max_items`` active ones (plus at most
    ``max_items`` broken ones), in time order. ``atr=None`` uses ATR(14) of the closed candles."""
    step = _check_step(tf_seconds)
    as_of = _check_time(as_of, "as_of")
    max_items = _check_max(max_items)
    keep = _closed_rows(candles)
    arrays = _arrays(candles, keep)
    atr_values = _atr_values(atr, candles, keep, arrays)
    n = _n_known(arrays[0], step, as_of)
    oldest_first = sorted(
        (b for b in breaks if b.known_at <= as_of),
        key=lambda b: (b.known_at, b.time, 0 if b.direction == BULLISH else 1),
    )
    # One block per candle: the earliest break that names it (a later break never moves its known_at).
    blocks: list[tuple[OrderBlock, int]] = []
    seen: set[tuple[str, int]] = set()
    for brk in oldest_first:
        made = _block_from(brk, arrays, atr_values, n, tf)
        if made is None or (made[0].direction, made[0].candle_time) in seen:
            continue
        seen.add((made[0].direction, made[0].candle_time))
        blocks.append(made)
    found: list[OrderBlock] = []
    active = broken = 0
    for ob, b in reversed(blocks):
        if max_items is not None and active >= max_items:
            break
        ob = _judge_block(ob, b, arrays, n, step)
        if ob.state == BROKEN:
            if max_items is not None and broken >= max_items:
                continue
            broken += 1
        else:
            active += 1
        found.append(ob)
    found.reverse()
    return found


# --- fair value gaps ----------------------------------------------------------


def _fvg_text(tf: str, direction: str, low: float, high: float) -> str:
    if direction == BULLISH:
        return (
            f"{tf} өсөх FVG {low:.2f}–{high:.2f}: огцом өсөлтийн үед 1-р лааны дээд ба 3-р лааны доод үнийн "
            "хооронд арилжаа хийгдээгүй зай үлдсэн. Үнэ энэ зайг нөхөхөөр буцаж ирж магадгүй гэж SMC үздэг."
        )
    return (
        f"{tf} буурах FVG {low:.2f}–{high:.2f}: огцом уналтын үед 1-р лааны доод ба 3-р лааны дээд үнийн "
        "хооронд арилжаа хийгдээгүй зай үлдсэн. Үнэ энэ зайг нөхөхөөр буцаж ирж магадгүй гэж SMC үздэг."
    )


def fair_value_gaps(
    candles: pd.DataFrame,
    atr: pd.Series | Sequence[float] | None,
    as_of: int,
    tf: str,
    tf_seconds: int,
    min_atr: float = FVG_MIN_ATR,
    max_items: int | None = MAX_ITEMS,
) -> list[FVG]:
    """Fair value gaps known at ``as_of`` with their state then: the newest ``max_items`` not filled (plus at
    most ``max_items`` filled ones), in time order. ``atr=None`` uses ATR(14) of the closed candles."""
    step = _check_step(tf_seconds)
    as_of = _check_time(as_of, "as_of")
    min_atr = _check_ratio(min_atr, "min_atr")
    max_items = _check_max(max_items)
    keep = _closed_rows(candles)
    arrays = _arrays(candles, keep)
    times, _opens, highs, lows, _closes = arrays
    atr_values = _atr_values(atr, candles, keep, arrays)
    n = _n_known(times, step, as_of)
    if n < 3:
        return []
    whole = (times[2:n] - times[: n - 2]) == 2 * step  # three candles in a row
    third_atr = atr_values[2:n]
    with np.errstate(invalid="ignore"):
        need = min_atr * third_atr  # NaN when the ATR is unknown: every comparison below is then False
        bull_size = lows[2:n] - highs[: n - 2]
        bear_size = lows[: n - 2] - highs[2:n]
        bull = whole & (bull_size > 0.0) & (bull_size >= need)
        bear = whole & (bear_size > 0.0) & (bear_size >= need)
    middles = np.flatnonzero(bull | bear) + 1
    # Suffix extremes of the candles known by as_of: "never entered" is answered without a scan.
    lowest_from = np.minimum.accumulate(lows[:n][::-1])[::-1]
    highest_from = np.maximum.accumulate(highs[:n][::-1])[::-1]
    found: list[FVG] = []
    active = filled_count = 0
    for i in middles[::-1]:  # newest first
        if max_items is not None and active >= max_items:
            break
        i = int(i)
        later = i + 2  # the first candle after the third
        if bull[i - 1]:
            direction, low, high = BULLISH, float(highs[i - 1]), float(lows[i + 1])
            if later >= n or lowest_from[later] >= high:
                entered = filled = -1
            else:
                entered = _first(lows, later, n, lambda x: x < high)
                filled = -1 if lowest_from[later] > low else _first(lows, later, n, lambda x: x <= low)
        else:
            direction, low, high = BEARISH, float(highs[i + 1]), float(lows[i - 1])
            if later >= n or highest_from[later] <= low:
                entered = filled = -1
            else:
                entered = _first(highs, later, n, lambda x: x > low)
                filled = -1 if highest_from[later] < high else _first(highs, later, n, lambda x: x >= high)
        if filled >= 0:
            if max_items is not None and filled_count >= max_items:
                continue
            filled_count += 1
            state, state_at = FILLED, int(times[filled]) + step
        else:
            active += 1
            state, state_at = (PARTLY_FILLED, int(times[entered]) + step) if entered >= 0 else (OPEN, None)
        found.append(FVG(direction, low, high, int(times[i]), int(times[i + 1]) + step, state, state_at, tf,
                         _fvg_text(tf, direction, low, high)))  # fmt: skip
    found.reverse()
    return found


# --- liquidity pools ----------------------------------------------------------


def _pool_text(kind: str, price: float, count: int) -> str:
    if kind == EQUAL_HIGHS:
        return (
            f"Тэнцүү оргилууд ({count}): {price:.2f} түвшнээс дээш олон stop-loss хуримтлагдсан байж магадгүй "
            "гэж SMC үздэг (BSL)."
        )
    if kind == EQUAL_LOWS:
        return (
            f"Тэнцүү ёроолууд ({count}): {price:.2f} түвшнээс доош олон stop-loss хуримтлагдсан байж магадгүй "
            "гэж SMC үздэг (SSL)."
        )
    if kind == PDH:
        return f"Өмнөх өдрийн дээд үнэ (PDH) {price:.2f}: өдөр Нью-Йоркийн 17:00-оос 17:00 хүртэл."
    if kind == PDL:
        return f"Өмнөх өдрийн доод үнэ (PDL) {price:.2f}: өдөр Нью-Йоркийн 17:00-оос 17:00 хүртэл."
    if kind == ASIAN_HIGH:
        return f"Азийн сессийн (Нью-Йоркийн 20:00–00:00) дээд үнэ {price:.2f}."
    return f"Азийн сессийн (Нью-Йоркийн 20:00–00:00) доод үнэ {price:.2f}."


def _pool(side: str, sign: float, value: float, kind: str, known_at: int, swept_at: int | None, tf: str,
          start_time: int, count: int) -> Pool:  # fmt: skip
    price = float(sign * value)
    return Pool(side, price, kind, int(known_at), swept_at, tf, _POOL_LABEL[kind], int(start_time), int(count),
                _pool_text(kind, price, count))  # fmt: skip


def _passed(ext: np.ndarray, beyond_from: np.ndarray, times: np.ndarray, value: float, since: int, n: int) -> int:
    """First candle opened at or after ``since`` (and closed by as_of) whose signed wick ``ext`` is strictly
    beyond ``value``, or -1. ``beyond_from`` holds the suffix maxima of ``ext``."""
    j = int(np.searchsorted(times[:n], since))
    if j >= n or beyond_from[j] <= value:
        return -1
    return _first(ext, j, n, lambda x: x > value)


def _equal_pools(
    swings: list[st.Swing],
    sign: float,
    times: np.ndarray,
    ext: np.ndarray,
    beyond_from: np.ndarray,
    atr: np.ndarray,
    n: int,
    step: int,
    tol_atr: float,
    tf: str,
) -> list[Pool]:
    """Equal highs (sign +1, ext = highs) or equal lows (sign -1, ext = -lows) from swings of that kind."""
    side, kind = (BUY, EQUAL_HIGHS) if sign > 0 else (SELL, EQUAL_LOWS)
    clusters: list[dict[str, Any]] = []
    previous: tuple[float, dict[str, Any] | None, int] | None = None  # (signed price, its cluster, pivot time)
    for s in sorted(swings, key=lambda s: (s.confirmed_at, s.time)):
        i = _index_of(times, s.time)
        if i < 0 or i >= n:
            continue
        value = sign * s.price
        joined: dict[str, Any] | None = None
        if previous is not None:
            a = float(atr[i])
            prev_value, prev_cluster, prev_time = previous
            if math.isfinite(a) and a > 0.0 and abs(value - prev_value) <= tol_atr * a:
                if prev_cluster is None:
                    joined = {"value": max(prev_value, value), "start": prev_time, "known_at": s.confirmed_at,
                              "updated_at": s.confirmed_at, "count": 2}  # fmt: skip
                    clusters.append(joined)
                else:
                    hit = _passed(ext, beyond_from, times, prev_cluster["value"], prev_cluster["updated_at"], n)
                    if hit < 0 or int(times[hit]) + step > s.confirmed_at:  # not swept before this swing was known
                        prev_cluster["value"] = max(prev_cluster["value"], value)
                        prev_cluster["updated_at"] = s.confirmed_at
                        prev_cluster["count"] += 1
                        joined = prev_cluster
        previous = (value, joined, s.time)
    pools = []
    for c in clusters:
        hit = _passed(ext, beyond_from, times, c["value"], c["updated_at"], n)
        swept = int(times[hit]) + step if hit >= 0 else None
        pools.append(_pool(side, sign, c["value"], kind, c["known_at"], swept, tf, c["start"], c["count"]))
    return pools


class _Bars:
    """One frame's candles for the pools: those closed by ``as_of`` (``n``), and which of them count (``counts``:
    a bool per row, None: all) for a range or a sweep. ``up`` / ``down`` are the signed wicks a sweep is judged on
    (high, -low; minus infinity on rows that do not count), with their suffix maxima."""

    def __init__(self, arrays: tuple[np.ndarray, ...], step: int, as_of: int, counts: np.ndarray | None) -> None:
        self.times, _opens, self.highs, self.lows, _closes = arrays
        self.step = step
        self.counts = counts
        self.n = n = _n_known(self.times, step, as_of)
        if counts is None:
            self.up, self.down = self.highs, -self.lows
        else:
            self.up = np.where(counts, self.highs, -np.inf)
            self.down = np.where(counts, -self.lows, -np.inf)
        self.up_from = np.maximum.accumulate(self.up[:n][::-1])[::-1]
        self.down_from = np.maximum.accumulate(self.down[:n][::-1])[::-1]

    def rows(self, a: int, b: int) -> np.ndarray:
        """Indexes a .. b-1 of the rows that count."""
        idx = np.arange(a, b)
        return idx if self.counts is None else idx[self.counts[a:b]]

    def passed(self, buy: bool, price: float, since: int, before: int | None = None) -> int:
        """First counted candle opened at or after ``since`` (and before ``before``), closed by as_of, whose wick
        passed ``price`` strictly (buy side: high above; sell side: low below), or -1."""
        if buy:
            found = _passed(self.up, self.up_from, self.times, price, since, self.n)
        else:
            found = _passed(self.down, self.down_from, self.times, -price, since, self.n)
        return found if before is None or found < 0 or int(self.times[found]) < before else -1


def _swept(src: _Bars, main: _Bars, buy: bool, price: float, since: int) -> int | None:
    """``swept_at`` of a level known at ``since``: by ``main``'s candles opened from ``since``. When the level came
    from another frame (``src``), the time from ``since`` to ``main``'s first candle opened at or after it (``main``
    begins later, or its candles straddle ``since``) is judged on ``src``."""
    if src is not main:
        first = int(np.searchsorted(main.times[: main.n], since))
        k = src.passed(buy, price, since, before=int(main.times[first]) if first < main.n else None)
        if k >= 0:
            return int(src.times[k]) + src.step
    j = main.passed(buy, price, since)
    return int(main.times[j]) + main.step if j >= 0 else None


def _range_pools(kinds: tuple[str, str], src: _Bars, idx: np.ndarray, known_at: int, main: _Bars, tf: str) -> list[Pool]:
    """High and low pools of ``src``'s candles ``idx``, swept by candles opened from ``known_at`` (see ``_swept``)."""
    if idx.size == 0:
        return []
    top = int(idx[int(np.argmax(src.highs[idx]))])
    bottom = int(idx[int(np.argmin(src.lows[idx]))])
    high, low = float(src.highs[top]), float(src.lows[bottom])
    return [
        _pool(BUY, 1.0, high, kinds[0], known_at, _swept(src, main, True, high, known_at), tf, int(src.times[top]), 1),
        _pool(SELL, -1.0, -low, kinds[1], known_at, _swept(src, main, False, low, known_at), tf,
              int(src.times[bottom]), 1),
    ]  # fmt: skip


def _day_pools(src: _Bars, main: _Bars, as_of: int, tf: str) -> list[Pool]:
    """PDH / PDL of the trading days ``src`` holds whole (see the module text), swept by ``main``."""
    n, step = src.n, src.step
    if step > PDH_MAX_TF or n == 0:
        return []
    t = src.times[:n]
    grid = int(src.times[0])  # the frame's candle bounds are grid + k * step
    last_close = int(t[-1]) + step
    day = (t + _ny_offsets(t) - DAY_START_HOUR * HOUR) // DAY
    days, firsts = np.unique(day, return_index=True)  # times rise, so each day is one run of candles
    ends = np.append(firsts[1:], n)
    pools: list[Pool] = []
    for d, a, b in zip(days, firsts, ends):
        local_start = int(d) * DAY + DAY_START_HOUR * HOUR
        start = _local_to_utc(local_start)
        if grid > start:
            continue  # the frame begins inside this day: its high and low are not complete
        if not sessions.is_open(_local_to_utc(local_start + (DAY_OPEN_HOUR - DAY_START_HOUR) * HOUR)):
            continue  # a weekend day (the market is closed at its 18:00 start)
        end = _local_to_utc(local_start + DAY)
        if (start - grid) % step or (end - grid) % step:
            continue  # a candle straddles the day's start or end: its range would mix two days
        if end > as_of or last_close < end:
            continue  # not ended by as_of, or the candles stop before its end
        pools += _range_pools((PDH, PDL), src, src.rows(int(a), int(b)), end, main, tf)
    return pools


def _asian_pools(main: _Bars, as_of: int, tf: str) -> list[Pool]:
    times, n, step = main.times, main.n, main.step
    if step > ASIAN_MAX_TF or n == 0:
        return []
    pools: list[Pool] = []
    for z in kill_zones(int(times[0]), int(times[n - 1]) + step):
        if z.name != ASIAN or z.end > as_of or (z.end - z.start) % step:
            continue
        a = int(np.searchsorted(times[:n], z.start))
        b = int(np.searchsorted(times[:n], z.end))
        if b - a != (z.end - z.start) // step or a >= n or int(times[a]) != z.start or int(times[b - 1]) + step != z.end:
            continue  # the window is not fully covered (a missing candle)
        pools += _range_pools((ASIAN_HIGH, ASIAN_LOW), main, main.rows(a, b), z.end, main, tf)
    return pools


def liquidity(
    candles: pd.DataFrame,
    swings: Iterable[st.Swing],
    as_of: int,
    tf: str,
    tf_seconds: int,
    tol_atr: float = EQUAL_TOL_ATR,
    *,
    atr: pd.Series | Sequence[float] | None = None,
    broker_hours: bool = False,
    day_candles: pd.DataFrame | None = None,
    day_step: int | None = None,
) -> list[Pool]:
    """Liquidity pools known at ``as_of`` with ``swept_at`` as of then, in time order (see the module text).

    ``atr`` (optional, one value per row of ``candles``) defaults to ATR(14) of the closed candles.
    ``broker_hours`` and ``day_candles`` / ``day_step``: see the module text (both off by default)."""
    step = _check_step(tf_seconds)
    as_of = _check_time(as_of, "as_of")
    tol_atr = _check_ratio(tol_atr, "tol_atr")
    keep = _closed_rows(candles)
    arrays = _arrays(candles, keep)
    times = arrays[0]
    atr_values = _atr_values(atr, candles, keep, arrays)
    main = _Bars(arrays, step, as_of, broker_open(times) if broker_hours else None)
    n = main.n
    if n == 0:
        return []
    known = [s for s in swings if s.confirmed_at <= as_of]
    pools = _equal_pools([s for s in known if s.kind == st.HIGH], 1.0, times, main.up, main.up_from, atr_values, n,
                         step, tol_atr, tf)  # fmt: skip
    pools += _equal_pools([s for s in known if s.kind == st.LOW], -1.0, times, main.down, main.down_from, atr_values,
                          n, step, tol_atr, tf)  # fmt: skip
    src = main
    if day_candles is not None:
        day_arrays = _arrays(day_candles, _closed_rows(day_candles))
        src = _Bars(day_arrays, _check_step(day_step), as_of, broker_open(day_arrays[0]) if broker_hours else None)
    pools += _day_pools(src, main, as_of, tf)
    pools += _asian_pools(main, as_of, tf)
    pools.sort(key=lambda p: (p.known_at, _POOL_ORDER[p.kind], p.start_time or 0, p.price))
    return pools


# --- sweeps -----------------------------------------------------------------


def _sweep_text(tf: str, pool: Pool, extreme: float) -> str:
    label = _POOL_LABEL.get(pool.kind, pool.kind)
    if pool.side == BUY:
        move = f"үнэ {label} {pool.price:.2f} түвшнээс дээш сүүдрээр гарч ({extreme:.2f}) буцаад доор хаагдсан"
    else:
        move = f"үнэ {label} {pool.price:.2f} түвшнээс доош сүүдрээр гарч ({extreme:.2f}) буцаад дээр хаагдсан"
    return f"{tf}: {move} — stop-loss агналт / хуурамч эвдрэл байж магадгүй (зөвхөн харах зориулалттай)."


def sweeps(
    candles: pd.DataFrame,
    pools: Iterable[Pool],
    as_of: int,
    tf: str,
    tf_seconds: int,
    max_back: int = SWEEP_MAX_BACK,
) -> list[Sweep]:
    """Sweeps (stop-loss hunts, false breakouts) of the pools, known by ``as_of``, in time order.

    Pass pools from ``liquidity`` computed with the same candles and ``as_of``."""
    step = _check_step(tf_seconds)
    as_of = _check_time(as_of, "as_of")
    if isinstance(max_back, bool) or not isinstance(max_back, (int, np.integer)) or max_back < 0:
        raise ValueError(f"max_back must be a non-negative integer, got {max_back!r}")
    times, _opens, highs, lows, closes = _arrays(candles, _closed_rows(candles))
    n = _n_known(times, step, as_of)
    found: list[Sweep] = []
    for pool in pools:
        if pool.known_at > as_of or pool.swept_at is None or pool.swept_at > as_of:
            continue
        i = _index_of(times[:n], pool.swept_at - step)
        if i < 0:
            continue
        buy = pool.side == BUY
        if (highs[i] <= pool.price) if buy else (lows[i] >= pool.price):
            continue  # that candle's wick did not pass the level (swept_at judged on other candles)
        for m in range(int(max_back) + 1):
            j = i + m
            if j >= n or int(times[j]) != int(times[i]) + m * step:
                break  # not closed by as_of, or a hole: the next candle is not the next one
            back = closes[j] <= pool.price if buy else closes[j] >= pool.price
            if back:
                extreme = float(highs[i : j + 1].max()) if buy else float(lows[i : j + 1].min())
                found.append(Sweep(pool.side, pool.kind, float(pool.price), extreme, int(times[i]),
                                   int(times[j]) + step, tf, BEARISH if buy else BULLISH,
                                   _sweep_text(tf, pool, extreme)))  # fmt: skip
                break
    found.sort(key=lambda s: (s.known_at, s.time, s.side, s.pool_kind))
    return found


# --- kill zones -------------------------------------------------------------


def kill_zones(start: int, end: int) -> list[KillZone]:
    """The ICT kill zones (UTC) that overlap [start, end), in time order (see the module text)."""
    start = _check_time(start, "start")
    end = _check_time(end, "end")
    if end <= start:
        return []
    first = (start + sessions.new_york_offset(start)) // DAY - 1
    last = (end + sessions.new_york_offset(end)) // DAY + 1
    found: list[KillZone] = []
    for day in range(first, last + 1):
        for name, a, b, label, label_mn in KILL_ZONE_HOURS:
            zone_start = _local_to_utc(day * DAY + a * HOUR)
            zone_end = _local_to_utc(day * DAY + b * HOUR)
            if zone_end <= start or zone_start >= end or not sessions.is_open(zone_start):
                continue
            found.append(KillZone(name, zone_start, zone_end, label, label_mn))
    found.sort(key=lambda z: (z.start, z.end))
    return found
