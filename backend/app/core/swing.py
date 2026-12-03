"""Swing analysis: H1 structure, M15 levels, breaks and retests, legs, filters F1 / F2.

Everything here is judged at an analysis time ``at`` (UTC Unix seconds) and
uses only candles that had closed by then. A pivot (fractal) is used only
from the moment it is confirmed. Changing any candle that closes after
``at`` changes nothing in a result.

Definitions (all numbers are proposed values, fixed before any measurement):

- Pivot: a fractal with ``PIVOT_K`` = 2 candles on each side. A pivot high at
  candle i has a high strictly above the K highs on its left and at or above
  the K highs on its right (so a flat top of equal highs gives one pivot, on
  its first candle); a pivot low mirrors it. The 2K + 1 candles must follow
  each other without a hole. It is confirmed at the close of candle i + K.
- H1 candles: built from closed M15 candles with ``candles.aggregate``, as the
  rule's H1 filter does; only closed H1 candles count.
- H1 structure: from the last two confirmed H1 pivot highs and the last two
  pivot lows: a higher high and a higher low is "up", a lower high and a
  lower low is "down", anything else (also fewer than two of either) "range".
- M15 levels: confirmed M15 pivots whose candle is among the last
  ``M15_LOOKBACK`` = 200 closed candles. Resistance is the nearest pivot high
  above the last close, support the nearest pivot low below it.
- Break: the first closed M15 candle after a pivot's confirmation that
  closes beyond it by more than ``BREAK_ATR`` = 0.1 x ATR(14) (the ATR as of
  the break candle). Retest: the first of the next ``RETEST_BARS`` = 8 candles
  that trades back to within ``RETEST_ATR`` = 0.25 x that ATR of the level
  and closes on the break side. A break counts as recent while its candle is
  among the last ``RECENT_BARS`` = 16 closed candles.
- Next-swing state: "up" when the H1 structure is up, "down" when it is
  down, "wait" otherwise.
- Legs: confirmed M15 pivots in time order, reduced to alternate high, low,
  high (of two highs in a row the higher one stays, of two lows the lower
  one; on a tie the earlier). A leg runs from one kept pivot's candle to the
  next one's; the last leg is open. ``leg_ids`` is a hindsight view whose ids
  can change as pivots confirm; ``leg_ids_as_sent`` judges each signal time
  on its own and never changes, so markers are grouped by it.

Filters F1 and F2 are an experiment, measured and never live. They act on
the signals the current rule SENT (after its H1 filter, duplicate rule and
market-hours rule). A signal they drop does not reset the duplicate rule:
the duplicate rule's run stays the current rule's.

The page words everything in Mongolian; this module returns plain data.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from typing import Any, Sequence

import numpy as np
import pandas as pd

from backend.app.core import indicators
from backend.app.core.candles import aggregate, timeframe_seconds, validate
from backend.app.core.signal import BUY, SELL

PIVOT_K = 2
M15_LOOKBACK = 200
ATR_PERIOD = 14
BREAK_ATR = 0.1
RETEST_ATR = 0.25
RETEST_BARS = 8
RECENT_BARS = 16  # also F2's window: a break-and-retest within the last 16 candles

BASE_TIMEFRAME = "M15"
HIGHER_TIMEFRAME = "H1"

HIGH = "high"
LOW = "low"
UP = "up"
DOWN = "down"
RANGE = "range"
WAIT = "wait"


@dataclass(frozen=True)
class Pivot:
    kind: str  # HIGH or LOW
    time: int  # open time of the pivot candle
    price: float  # its high (HIGH) or low (LOW)
    confirmed_at: int  # close time of the candle K places later: usable from then on


@dataclass(frozen=True)
class Structure:
    state: str  # UP, DOWN or RANGE
    highs: tuple[Pivot, ...]  # the last two confirmed H1 pivot highs, oldest first (fewer when unknown)
    lows: tuple[Pivot, ...]  # the same for pivot lows


@dataclass(frozen=True)
class Break:
    direction: str  # UP (a close above a pivot high) or DOWN (below a pivot low)
    level: Pivot
    time: int  # open time of the break candle
    at: int  # its close time
    atr: float  # ATR(14) as of the break candle; the retest band uses it too
    retest_time: int | None  # open time of the retest candle, None when none (yet)
    retest_at: int | None  # its close time


@dataclass(frozen=True)
class Reason:
    code: str  # h1_structure, m15_break, m15_retest, m15_resistance, m15_support
    data: dict[str, Any]


@dataclass(frozen=True)
class SwingState:
    state: str  # UP, DOWN or WAIT
    analysed_at: int | None  # close time of the last closed M15 candle used
    h1: Structure
    last_close: float | None
    atr: float | None  # M15 ATR(14) as of the last closed candle
    support: Pivot | None
    resistance: Pivot | None
    breaks: tuple[Break, ...]  # recent breaks, oldest first; a retest only when it had closed
    confirm_levels: tuple[Pivot, ...]  # UP: resistance; DOWN: support; WAIT: resistance and support
    invalidate_level: Pivot | None  # UP: last H1 higher low; DOWN: last H1 lower high; WAIT: None
    reasons: tuple[Reason, ...]

    def to_dict(self) -> dict[str, Any]:
        """Plain, JSON-serializable form."""
        return asdict(self)


@dataclass(frozen=True)
class Leg:
    id: str  # "<start pivot time>-<end pivot time>", or "<start pivot time>-" while open
    direction: str  # UP (from a low) or DOWN (from a high)
    start: Pivot
    end: Pivot | None


# --- candles ----------------------------------------------------------------


def closed_by(candles: pd.DataFrame, timeframe: str, at: int | None = None) -> pd.DataFrame:
    """Validated closed candles whose close time is at or before ``at`` (all closed ones when None)."""
    frame = validate(candles, timeframe)
    frame = frame[frame["closed"]]
    if at is not None:
        frame = frame[frame["time"] + timeframe_seconds(timeframe) <= at]
    return frame.reset_index(drop=True)


def h1_candles(m15: pd.DataFrame, at: int | None = None) -> pd.DataFrame:
    """Closed H1 candles built from the M15 candles closed by ``at``."""
    return _h1_from(closed_by(m15, BASE_TIMEFRAME, at))


def _h1_from(m15_closed: pd.DataFrame) -> pd.DataFrame:
    if m15_closed.empty:
        return m15_closed
    h1 = aggregate(m15_closed, BASE_TIMEFRAME, HIGHER_TIMEFRAME)
    return h1[h1["closed"]].reset_index(drop=True)


# --- pivots -----------------------------------------------------------------


def _pivot_mask(values: np.ndarray, times: np.ndarray, step: int, k: int, sign: float) -> np.ndarray:
    """Fractal candles: strictly beyond the k on the left, at or beyond the k on the right."""
    n = values.size
    mask = np.zeros(n, dtype=bool)
    if n < 2 * k + 1:
        return mask
    v = sign * values
    centre = v[k : n - k]
    inner = np.ones(centre.size, dtype=bool)
    for j in range(1, k + 1):
        inner &= centre > v[k - j : n - k - j]
        inner &= centre >= v[k + j : n - k + j]
    # No hole: the 2k + 1 candles span exactly 2k steps.
    inner &= (times[2 * k :] - times[: n - 2 * k]) == 2 * k * step
    mask[k : n - k] = inner
    return mask


def _pivots(frame: pd.DataFrame, step: int, k: int = PIVOT_K) -> list[Pivot]:
    """Every pivot of a frame of closed candles, in candle order (a high before a low on one candle)."""
    if frame.empty:
        return []
    times = frame["time"].to_numpy(dtype=np.int64)
    found: list[tuple[int, int, Pivot]] = []
    for kind, column, sign, order in ((HIGH, "high", 1.0, 0), (LOW, "low", -1.0, 1)):
        values = frame[column].to_numpy(dtype=float)
        for i in np.flatnonzero(_pivot_mask(values, times, step, k, sign)):
            confirmed = int(times[i + k]) + step
            found.append((int(i), order, Pivot(kind, int(times[i]), float(values[i]), confirmed)))
    found.sort(key=lambda item: (item[0], item[1]))
    return [p for _, _, p in found]


def find_pivots(candles: pd.DataFrame, timeframe: str, at: int | None = None, k: int = PIVOT_K) -> list[Pivot]:
    """Pivots confirmed by ``at`` (by the last close when None), in candle order."""
    frame = closed_by(candles, timeframe, at)
    return _pivots(frame, timeframe_seconds(timeframe), k)


# --- structure and levels ---------------------------------------------------


def structure(pivots: Sequence[Pivot]) -> Structure:
    """H1 structure from the last two pivot highs and the last two pivot lows."""
    ordered = sorted(pivots, key=lambda p: p.time)
    highs = tuple(p for p in ordered if p.kind == HIGH)[-2:]
    lows = tuple(p for p in ordered if p.kind == LOW)[-2:]
    state = RANGE
    if len(highs) == 2 and len(lows) == 2:
        if highs[1].price > highs[0].price and lows[1].price > lows[0].price:
            state = UP
        elif highs[1].price < highs[0].price and lows[1].price < lows[0].price:
            state = DOWN
    return Structure(state, highs, lows)


def nearest_levels(pivots: Sequence[Pivot], price: float) -> tuple[Pivot | None, Pivot | None]:
    """(support, resistance): the nearest pivot low below ``price`` and pivot high above it.

    On equal prices the later pivot is taken.
    """
    support: Pivot | None = None
    resistance: Pivot | None = None
    for p in sorted(pivots, key=lambda p: p.time):
        if p.kind == LOW and p.price < price and (support is None or p.price >= support.price):
            support = p
        if p.kind == HIGH and p.price > price and (resistance is None or p.price <= resistance.price):
            resistance = p
    return support, resistance


# --- breaks and retests -----------------------------------------------------


def _breaks(frame: pd.DataFrame, atr: np.ndarray, pivots: Sequence[Pivot]) -> list[Break]:
    """The first break of every pivot, with its first retest, from the candles of ``frame``."""
    if frame.empty:
        return []
    times = frame["time"].to_numpy(dtype=np.int64)
    high = frame["high"].to_numpy(dtype=float)
    low = frame["low"].to_numpy(dtype=float)
    close = frame["close"].to_numpy(dtype=float)
    step = timeframe_seconds(BASE_TIMEFRAME)
    found: list[Break] = []
    for p in pivots:
        first = int(np.searchsorted(times, p.confirmed_at, side="left"))  # opens at or after confirmation
        with np.errstate(invalid="ignore"):
            if p.kind == HIGH:
                beyond = close[first:] > p.price + BREAK_ATR * atr[first:]
            else:
                beyond = close[first:] < p.price - BREAK_ATR * atr[first:]
        hits = np.flatnonzero(beyond)
        if hits.size == 0:
            continue
        j = first + int(hits[0])
        band = RETEST_ATR * float(atr[j])
        window = slice(j + 1, min(j + 1 + RETEST_BARS, times.size))
        if p.kind == HIGH:
            retest = (low[window] <= p.price + band) & (close[window] > p.price)
        else:
            retest = (high[window] >= p.price - band) & (close[window] < p.price)
        r = np.flatnonzero(retest)
        retest_time = int(times[j + 1 + int(r[0])]) if r.size else None
        found.append(
            Break(
                direction=UP if p.kind == HIGH else DOWN,
                level=p,
                time=int(times[j]),
                at=int(times[j]) + step,
                atr=float(atr[j]),
                retest_time=retest_time,
                retest_at=None if retest_time is None else retest_time + step,
            )
        )
    found.sort(key=lambda b: (b.time, b.level.time))
    return found


def _as_of(found: Break, at: int) -> Break:
    """A break as it was known at ``at``: a retest that had not closed yet is not there."""
    if found.retest_at is not None and found.retest_at > at:
        return replace(found, retest_time=None, retest_at=None)
    return found


def find_breaks(m15: pd.DataFrame, at: int | None = None) -> list[Break]:
    """Breaks of confirmed M15 pivots (any age) whose break candle closed by ``at``."""
    frame = closed_by(m15, BASE_TIMEFRAME, at)
    prepared = _prepare(frame)
    end = prepared.end if at is None else at
    return [_as_of(b, end) for b in prepared.breaks if b.at <= end]


# --- the analysis -----------------------------------------------------------


@dataclass(frozen=True)
class _Prepared:
    """What a run over closed M15 candles finds; every item says from when it is known."""

    times: np.ndarray
    closes: np.ndarray
    atr: np.ndarray
    m15_pivots: list[Pivot]
    h1_pivots: list[Pivot]
    breaks: list[Break]

    @property
    def end(self) -> int:
        return int(self.times[-1]) + timeframe_seconds(BASE_TIMEFRAME) if self.times.size else 0


def _prepare(m15_closed: pd.DataFrame) -> _Prepared:
    step = timeframe_seconds(BASE_TIMEFRAME)
    if m15_closed.empty:
        empty = np.array([], dtype=float)
        return _Prepared(np.array([], dtype=np.int64), empty, empty, [], [], [])
    atr = indicators.atr(m15_closed["high"], m15_closed["low"], m15_closed["close"], ATR_PERIOD).to_numpy()
    m15_pivots = _pivots(m15_closed, step)
    return _Prepared(
        times=m15_closed["time"].to_numpy(dtype=np.int64),
        closes=m15_closed["close"].to_numpy(dtype=float),
        atr=atr,
        m15_pivots=m15_pivots,
        h1_pivots=_pivots(_h1_from(m15_closed), timeframe_seconds(HIGHER_TIMEFRAME)),
        breaks=_breaks(m15_closed, atr, m15_pivots),
    )


def _pivot_data(p: Pivot | None) -> dict[str, Any] | None:
    return None if p is None else asdict(p)


def _state_at(prepared: _Prepared, at: int) -> SwingState:
    step = timeframe_seconds(BASE_TIMEFRAME)
    n = int(np.searchsorted(prepared.times + step, at, side="right"))  # candles closed by at
    h1 = structure([p for p in prepared.h1_pivots if p.confirmed_at <= at])
    if n == 0:
        return SwingState(WAIT, None, h1, None, None, None, None, (), (), None, ())

    window_start = int(prepared.times[max(0, n - M15_LOOKBACK)])
    recent_start = int(prepared.times[max(0, n - RECENT_BARS)])
    levels = [p for p in prepared.m15_pivots if p.confirmed_at <= at and p.time >= window_start]
    last_close = float(prepared.closes[n - 1])
    atr_value = float(prepared.atr[n - 1])
    support, resistance = nearest_levels(levels, last_close)
    breaks = tuple(
        _as_of(b, at)
        for b in prepared.breaks
        if b.at <= at and b.time >= recent_start and b.level.time >= window_start
    )

    state = {UP: UP, DOWN: DOWN}.get(h1.state, WAIT)
    if state == UP:
        confirm = (resistance,)
        invalidate = h1.lows[-1]
    elif state == DOWN:
        confirm = (support,)
        invalidate = h1.highs[-1]
    else:
        confirm = (resistance, support)
        invalidate = None

    reasons = [
        Reason(
            "h1_structure",
            {"state": h1.state, "highs": [asdict(p) for p in h1.highs], "lows": [asdict(p) for p in h1.lows]},
        )
    ]
    for b in breaks:
        reasons.append(
            Reason(
                "m15_break",
                {
                    "direction": b.direction,
                    "level": b.level.price,
                    "level_time": b.level.time,
                    "time": b.time,
                    "at": b.at,
                    "atr": b.atr,
                },
            )
        )
        if b.retest_time is not None:
            reasons.append(
                Reason(
                    "m15_retest",
                    {"direction": b.direction, "level": b.level.price, "time": b.retest_time, "at": b.retest_at},
                )
            )
    if resistance is not None:
        reasons.append(Reason("m15_resistance", _pivot_data(resistance) or {}))
    if support is not None:
        reasons.append(Reason("m15_support", _pivot_data(support) or {}))

    return SwingState(
        state=state,
        analysed_at=int(prepared.times[n - 1]) + step,
        h1=h1,
        last_close=last_close,
        atr=atr_value if np.isfinite(atr_value) else None,
        support=support,
        resistance=resistance,
        breaks=breaks,
        confirm_levels=tuple(p for p in confirm if p is not None),
        invalidate_level=invalidate,
        reasons=tuple(reasons),
    )


def swing_state(m15: pd.DataFrame, at: int | None = None) -> SwingState:
    """The next-swing state at ``at`` (at the last close when None), from M15 candles closed by then."""
    frame = closed_by(m15, BASE_TIMEFRAME, at)
    prepared = _prepare(frame)
    return _state_at(prepared, prepared.end if at is None else at)


def swing_states(m15: pd.DataFrame, times: Sequence[int]) -> list[SwingState]:
    """``swing_state`` at many times in one pass; each result equals the single call's."""
    prepared = _prepare(closed_by(m15, BASE_TIMEFRAME))
    return [_state_at(prepared, int(at)) for at in times]


# --- legs -------------------------------------------------------------------


def _push(kept: list[Pivot], p: Pivot) -> None:
    """Add one pivot to the alternating list: of two of a kind in a row the more extreme stays."""
    if kept and kept[-1].kind == p.kind:
        more = p.price > kept[-1].price if p.kind == HIGH else p.price < kept[-1].price
        if more:
            kept[-1] = p
        return
    kept.append(p)


def _alternate(pivots: Sequence[Pivot]) -> list[Pivot]:
    kept: list[Pivot] = []
    for p in pivots:
        _push(kept, p)
    return kept


def legs(m15: pd.DataFrame, at: int | None = None) -> list[Leg]:
    """Legs between alternating confirmed M15 pivots (confirmed by ``at``), oldest first."""
    kept = _alternate(find_pivots(m15, BASE_TIMEFRAME, at))
    out: list[Leg] = []
    for i, start in enumerate(kept):
        end = kept[i + 1] if i + 1 < len(kept) else None
        leg_id = f"{start.time}-{end.time if end is not None else ''}"
        out.append(Leg(leg_id, UP if start.kind == LOW else DOWN, start, end))
    return out


def leg_ids(m15: pd.DataFrame, times: Sequence[int], at: int | None = None) -> list[str | None]:
    """The leg id of each time as seen at one analysis time ``at`` (the last close when None).

    The leg of a time is the one whose start pivot candle opened at or before
    it; None for a time before the first kept pivot. This is a hindsight
    view: pivots confirmed after a time count for it, and a later, more
    extreme pivot of the same kind moves a leg's start, so the id of a past
    time can change as new pivots confirm. To group a signal's markers, use
    ``leg_ids_as_sent``, which freezes each id at its own time.
    """
    found = legs(m15, at)
    starts = np.array([leg.start.time for leg in found], dtype=np.int64)
    out: list[str | None] = []
    for time in times:
        i = int(np.searchsorted(starts, int(time), side="right")) - 1
        out.append(found[i].id if i >= 0 else None)
    return out


def leg_ids_as_sent(m15: pd.DataFrame, times: Sequence[int]) -> list[str | None]:
    """The leg id of each time as it was known at that time: for grouping signal markers.

    Each id is judged only on the pivots confirmed by its own time, so it
    equals ``leg_ids(m15, [t], at=t)[0]``: the open leg "<start pivot time>-"
    that the time fell in when the signal was sent, or None before the first
    confirmed pivot. Later candles never change it, so the page can store it
    with the signal record and the grouping survives a restart. Same-side
    signals with one id are "the same swing". The answer keeps the order of
    ``times``.

    As with every pivot, the id depends on where the candles start only near
    the start of the frame: the alternation of highs and lows agrees from the
    first pivot of the other kind on.
    """
    pivots = find_pivots(m15, BASE_TIMEFRAME)  # in candle order, which is also the order of confirmation
    values = [int(t) for t in times]
    order = sorted(range(len(values)), key=lambda i: values[i])
    out: list[str | None] = [None] * len(values)
    kept: list[Pivot] = []
    j = 0
    for i in order:
        time = values[i]
        while j < len(pivots) and pivots[j].confirmed_at <= time:
            _push(kept, pivots[j])
            j += 1
        out[i] = f"{kept[-1].time}-" if kept else None
    return out


# --- experimental filters F1 and F2 (measured, never live) ------------------


def _direction(side: str) -> str:
    if side == BUY:
        return UP
    if side == SELL:
        return DOWN
    raise ValueError(f"side must be BUY or SELL, got {side!r}")


def agrees_f1(side: str, state: SwingState) -> bool:
    """F1: BUY with an "up" state, SELL with a "down" state."""
    return state.state == _direction(side)


def agrees_f2(side: str, state: SwingState) -> bool:
    """F2: F1 and a recent M15 break, retested, in the signal's direction."""
    direction = _direction(side)
    return agrees_f1(side, state) and any(
        b.direction == direction and b.retest_at is not None for b in state.breaks
    )


def keep_f1(side: str, signal_time: int, m15: pd.DataFrame) -> bool:
    """Whether F1 keeps a sent signal; judged on the candles closed by ``signal_time``."""
    _direction(side)
    return agrees_f1(side, swing_state(m15, signal_time))


def keep_f2(side: str, signal_time: int, m15: pd.DataFrame) -> bool:
    """Whether F2 keeps a sent signal: F1 and a break-and-retest in its direction
    within the last ``RECENT_BARS`` closed candles before ``signal_time``."""
    _direction(side)
    return agrees_f2(side, swing_state(m15, signal_time))
