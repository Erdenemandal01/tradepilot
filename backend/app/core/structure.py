"""Market structure from confirmed swings: pivots, structure state, zones and levels.

Pure calculation for the «Зах зээлийн шинжилгээ» panel (no I/O, no clock). Times
are UTC Unix seconds. Every function takes CLOSED candles only and judges at an
explicit moment ``as_of``; nothing is used before the moment it became knowable,
so a result at ``t`` never depends on a candle that closed after ``t``.

Definitions (fixed before any measurement):

- Swing (pivot, fractal) with ``k`` candles on each side (default 2). A swing
  high at candle i has a high strictly above each of the k highs before it and
  at or above each of the k highs after it; a swing low mirrors it (low strictly
  below the k lows before, at or below the k lows after).
  Ties: equal highs on the left kill the pivot, equal highs on the right do not,
  so a flat top of equal highs gives one swing high, on its first candle (the
  same for a flat bottom). One candle can be both a swing high and a swing low
  (an outside bar); both are reported, the high first.
  No hole: the 2k + 1 candles must follow each other without a missing candle
  (they span exactly 2k x tf_seconds), as everywhere else in TradePilot.
- ``Swing.time`` is the open time of the pivot candle; ``Swing.confirmed_at`` is
  the CLOSE time of the k-th candle after it (that candle's open time +
  tf_seconds): the swing is usable from that second on, never earlier.
  ``Swing.index`` is the pivot candle's position among the closed candles given.
- Structure at ``as_of``: only swings with ``confirmed_at <= as_of``; the last
  two swing highs and the last two swing lows (by pivot time). A higher high and
  a higher low is "up", a lower high and a lower low is "down", anything else
  (also an equal high or low) is "sideways"; fewer than two highs or fewer than
  two lows is "insufficient". Reason codes: ``hh|lh|eh`` + ``_`` + ``hl|ll|el``
  (eh / el = equal), or ``insufficient_swings``.
- Zones (observed pressure, not a prediction). The ATR is the caller's ATR(14)
  series aligned row by row to the candles; the value used is the one AS OF THE
  PIVOT CANDLE (known long before the zone is).
  Bullish: a confirmed swing low after which, within its k confirmation candles
  (the candles after the pivot up to the one whose close confirms it), the
  highest high rose at least ``DISPLACEMENT_ATR`` (1.0) x ATR above the low.
  Range [low, min(max(open, close), low + 0.5 x ATR)] of the pivot candle,
  widened upwards to at least ``MIN_THICKNESS_ATR`` (0.1) x ATR; invalidation =
  the low. Bearish mirrors it from a confirmed swing high: the lowest low fell at
  least 1.0 x ATR below the high; range [min(max(min(open, close), high - 0.5 x
  ATR), high - 0.1 x ATR), high]; invalidation = the high.
  ``known_at`` = the swing's ``confirmed_at``; a zone exists only when
  ``known_at <= as_of``. State from the candles that CLOSED after ``known_at``
  and by ``as_of``: "broken" at the first close strictly beyond the invalidation
  (below the low / above the high; a close exactly at it is not a break),
  ``state_at`` = that candle's close time; else "tested" when a candle's range
  overlapped the zone (``state_at`` = the first such candle's close time); else
  "untouched" (``state_at`` None).
  ``max_zones`` keeps the newest zones (by known_at, all states); the list is in
  time order (known_at, pivot time, bearish before bullish on one candle).
- ``nearest``: support = the non-broken bullish zone containing the price or
  closest below it (highest high <= price); resistance = the non-broken bearish
  zone containing the price or closest above it (lowest low >= price). Equally
  close zones: the latest known, then the one nearer the price.
- ``levels_at``: upper = the nearest confirmed swing high or non-broken
  bearish-zone low strictly above the price; lower = the nearest confirmed swing
  low or non-broken bullish-zone high strictly below it. A zone counts as broken
  only when it broke by ``as_of``; pass zones computed with the same ``as_of``.
  Equal prices: the latest known level, then a swing before a zone.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any, Iterable, Sequence

import numpy as np
import pandas as pd

DEFAULT_K = 2
MAX_ZONES = 12
DISPLACEMENT_ATR = 1.0  # the move away from the pivot within the k confirmation candles
ZONE_DEPTH_ATR = 0.5  # the zone reaches at most this far into the pivot candle
MIN_THICKNESS_ATR = 0.1  # and is never thinner than this

HIGH = "high"
LOW = "low"

UP = "up"
DOWN = "down"
SIDEWAYS = "sideways"
INSUFFICIENT = "insufficient"

BULLISH = "bullish"
BEARISH = "bearish"

UNTOUCHED = "untouched"
TESTED = "tested"
BROKEN = "broken"

SWING_HIGH = "swing_high"
SWING_LOW = "swing_low"
ZONE = "zone"

_PRICE_COLUMNS = ("open", "high", "low", "close")

_HIGH_MN = {"hh": "оргил өндөрссөн (HH)", "lh": "оргил намссан (LH)", "eh": "оргил тэнцүү"}
_LOW_MN = {"hl": "ёроол өндөрссөн (HL)", "ll": "ёроол намссан (LL)", "el": "ёроол тэнцүү"}
_STATE_MN = {UP: "Өсөх бүтэц", DOWN: "Буурах бүтэц", SIDEWAYS: "Хажуугийн хөдөлгөөн"}


@dataclass(frozen=True)
class Swing:
    kind: str  # HIGH or LOW
    time: int  # open time of the pivot candle
    price: float  # its high (HIGH) or low (LOW)
    confirmed_at: int  # close time of the k-th candle after the pivot: usable from then on
    index: int  # position of the pivot candle among the closed candles given

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Structure:
    state: str  # UP, DOWN, SIDEWAYS or INSUFFICIENT
    last_highs: tuple[Swing, ...]  # the last two confirmed swing highs, oldest first (fewer when unknown)
    last_lows: tuple[Swing, ...]  # the same for swing lows
    reason: str  # code: "hh_hl", "lh_ll", "hh_ll", ..., or "insufficient_swings"
    reason_mn: str  # the same in Mongolian, for the page

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Zone:
    side: str  # BULLISH or BEARISH
    tf: str  # timeframe name, e.g. "M15"
    low: float
    high: float
    swing_time: int  # open time of the pivot candle
    known_at: int  # = the swing's confirmed_at
    reason_mn: str
    invalidation: float  # bullish: the low; bearish: the high
    state: str  # UNTOUCHED, TESTED or BROKEN, as of the as_of it was computed for
    state_at: int | None  # close time of the candle that broke (or first tested) it

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Level:
    price: float
    kind: str  # SWING_HIGH, SWING_LOW or ZONE
    known_at: int
    label_mn: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# --- inputs -----------------------------------------------------------------


def _check_k(k: Any) -> int:
    if isinstance(k, bool) or not isinstance(k, (int, np.integer)) or k < 1:
        raise ValueError(f"k must be a positive integer, got {k!r}")
    return int(k)


def _check_step(tf_seconds: Any) -> int:
    if tf_seconds is None:
        raise TypeError("tf_seconds is required (the candle length in seconds)")
    if isinstance(tf_seconds, bool) or not isinstance(tf_seconds, (int, np.integer)) or tf_seconds <= 0:
        raise ValueError(f"tf_seconds must be a positive integer, got {tf_seconds!r}")
    return int(tf_seconds)


def _check_price(price: Any) -> float:
    value = float(price)
    if not math.isfinite(value):
        raise ValueError(f"price must be a finite number, got {price!r}")
    return value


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


# --- swings -----------------------------------------------------------------


def _pivot_centres(values: np.ndarray, k: int, sign: float) -> np.ndarray:
    """For candles k .. n-k-1: strictly beyond the k before, at or beyond the k after."""
    n = values.size
    v = sign * values
    centre = v[k : n - k]
    ok = np.ones(centre.size, dtype=bool)
    for j in range(1, k + 1):
        ok &= centre > v[k - j : n - k - j]
        ok &= centre >= v[k + j : n - k + j]
    return ok


def find_swings(candles: pd.DataFrame, k: int = DEFAULT_K, tf_seconds: int | None = None) -> list[Swing]:
    """Every confirmed swing of the closed candles, in candle order (a high before a low on one candle).

    ``tf_seconds`` (the candle length) is required. Rows whose ``closed`` column
    is False are ignored. A swing is listed only once its k right-hand candles
    are in the frame, i.e. it is confirmed by the frame's last close.
    """
    k = _check_k(k)
    step = _check_step(tf_seconds)
    times, _opens, highs, lows, _closes = _arrays(candles, _closed_rows(candles))
    n = times.size
    if n < 2 * k + 1:
        return []
    whole = (times[2 * k :] - times[: n - 2 * k]) == 2 * k * step  # no hole in the 2k + 1 candles
    is_high = _pivot_centres(highs, k, 1.0) & whole
    is_low = _pivot_centres(lows, k, -1.0) & whole
    found: list[Swing] = []
    for c in np.flatnonzero(is_high | is_low):
        i = int(c) + k
        time = int(times[i])
        confirmed = int(times[i + k]) + step
        if is_high[c]:
            found.append(Swing(HIGH, time, float(highs[i]), confirmed, i))
        if is_low[c]:
            found.append(Swing(LOW, time, float(lows[i]), confirmed, i))
    return found


def known_swings(swings: Iterable[Swing], as_of: int) -> list[Swing]:
    """The swings already confirmed at ``as_of``, in the given order."""
    return [s for s in swings if s.confirmed_at <= as_of]


# --- structure --------------------------------------------------------------


def _compare(newer: float, older: float, higher: str, lower: str, equal: str) -> str:
    if newer > older:
        return higher
    if newer < older:
        return lower
    return equal


def structure_at(swings: Iterable[Swing], as_of: int) -> Structure:
    """Structure from the last two swing highs and lows confirmed by ``as_of``."""
    known = sorted(known_swings(swings, as_of), key=lambda s: (s.time, s.kind != HIGH))
    highs = tuple(s for s in known if s.kind == HIGH)[-2:]
    lows = tuple(s for s in known if s.kind == LOW)[-2:]
    if len(highs) < 2 or len(lows) < 2:
        text = (
            f"Өгөгдөл хүрэлцээгүй: батлагдсан оргил {len(highs)}, ёроол {len(lows)} байна "
            "(тус бүр дор хаяж 2 хэрэгтэй)."
        )
        return Structure(INSUFFICIENT, highs, lows, "insufficient_swings", text)
    h = _compare(highs[1].price, highs[0].price, "hh", "lh", "eh")
    lo = _compare(lows[1].price, lows[0].price, "hl", "ll", "el")
    if (h, lo) == ("hh", "hl"):
        state = UP
    elif (h, lo) == ("lh", "ll"):
        state = DOWN
    else:
        state = SIDEWAYS
    text = f"{_STATE_MN[state]}: {_HIGH_MN[h]}, {_LOW_MN[lo]}."
    return Structure(state, highs, lows, f"{h}_{lo}", text)


# --- zones ------------------------------------------------------------------


def _swing_order(s: Swing) -> tuple[int, int, int]:
    """Same order as zones: known time, pivot time, a high (bearish) before a low (bullish)."""
    return (s.confirmed_at, s.time, 0 if s.kind == HIGH else 1)


def _zone_from(
    s: Swing,
    arrays: tuple[np.ndarray, ...],
    atr: np.ndarray,
    n_known: int,
    tf: str,
    step: int,
) -> tuple[Zone, int] | None:
    """The swing's zone (state not yet judged) and the index of its confirming candle, or None."""
    times, opens, highs, lows, closes = arrays
    n = times.size
    i = int(np.searchsorted(times, s.time))
    if i >= n or times[i] != s.time:
        return None  # the pivot candle is not in this frame
    j = int(np.searchsorted(times, s.confirmed_at - step))
    if j >= n or times[j] != s.confirmed_at - step or j <= i or j >= n_known:
        return None  # the confirming candle is not in this frame or not closed by as_of
    a = float(atr[i])
    if not math.isfinite(a) or a <= 0.0:
        return None
    k = j - i
    if s.kind == LOW:
        low = float(lows[i])
        rise = float(highs[i + 1 : j + 1].max()) - low
        if not rise >= DISPLACEMENT_ATR * a:
            return None
        top = min(max(float(opens[i]), float(closes[i])), low + ZONE_DEPTH_ATR * a)
        top = max(top, low + MIN_THICKNESS_ATR * a)
        # Only the price move is measured (no buyers / sellers apart): said as a move, never as "pressure".
        text = f"{tf} өсөх бүс: {low:.2f} ёроолын дараах {k} лаанд үнэ {rise / a:.1f} ATR өссөн."
        return Zone(BULLISH, tf, low, top, s.time, s.confirmed_at, text, low, UNTOUCHED, None), j
    high = float(highs[i])
    fall = high - float(lows[i + 1 : j + 1].min())
    if not fall >= DISPLACEMENT_ATR * a:
        return None
    bottom = max(min(float(opens[i]), float(closes[i])), high - ZONE_DEPTH_ATR * a)
    bottom = min(bottom, high - MIN_THICKNESS_ATR * a)
    text = f"{tf} буурах бүс: {high:.2f} оргилын дараах {k} лаанд үнэ {fall / a:.1f} ATR унасан."
    return Zone(BEARISH, tf, bottom, high, s.time, s.confirmed_at, text, high, UNTOUCHED, None), j


def _judge(zone: Zone, j: int, arrays: tuple[np.ndarray, ...], n_known: int, step: int) -> Zone:
    """The zone's state from the candles closed after it was known (after candle j) and by as_of."""
    times, _opens, highs, lows, closes = arrays
    h = highs[j + 1 : n_known]
    lo = lows[j + 1 : n_known]
    c = closes[j + 1 : n_known]
    broke = c < zone.invalidation if zone.side == BULLISH else c > zone.invalidation
    if broke.any():
        m = int(np.argmax(broke))
        return _with_state(zone, BROKEN, int(times[j + 1 + m]) + step)
    touched = (lo <= zone.high) & (h >= zone.low)
    if touched.any():
        m = int(np.argmax(touched))
        return _with_state(zone, TESTED, int(times[j + 1 + m]) + step)
    return zone


def _with_state(zone: Zone, state: str, state_at: int | None) -> Zone:
    return Zone(
        zone.side, zone.tf, zone.low, zone.high, zone.swing_time, zone.known_at,
        zone.reason_mn, zone.invalidation, state, state_at,
    )  # fmt: skip


def find_zones(
    candles: pd.DataFrame,
    swings: Sequence[Swing],
    atr: pd.Series,
    as_of: int,
    tf: str,
    tf_seconds: int,
    max_zones: int | None = MAX_ZONES,
) -> list[Zone]:
    """Zones known at ``as_of`` with their state at ``as_of``: the newest ``max_zones``, in time order.

    ``atr`` holds one ATR(14) value per row of ``candles`` (by position).
    ``max_zones=None`` keeps every zone.
    """
    step = _check_step(tf_seconds)
    if max_zones is not None and (
        isinstance(max_zones, bool) or not isinstance(max_zones, (int, np.integer)) or max_zones < 0
    ):
        raise ValueError(f"max_zones must be a non-negative integer or None, got {max_zones!r}")
    atr_values = np.asarray(atr, dtype=float)
    if atr_values.shape != (len(candles),):
        raise ValueError(f"atr must hold one value per candle: {atr_values.shape} vs {len(candles)} candles")
    keep = _closed_rows(candles)
    arrays = _arrays(candles, keep)
    if keep is not None:
        atr_values = atr_values[keep]
    times = arrays[0]
    n_known = int(np.searchsorted(times + step, as_of, side="right"))  # candles closed by as_of
    newest_first = sorted(known_swings(swings, as_of), key=_swing_order, reverse=True)
    # Each zone is judged as it is found, and only non-broken zones count toward ``max_zones``: a run of
    # freshly broken zones never pushes an older, still active one out. Broken zones are kept for display
    # only, at most ``max_zones`` of them.
    found: list[Zone] = []
    active = broken = 0
    for s in newest_first:
        if max_zones is not None and active >= max_zones:
            break
        made = _zone_from(s, arrays, atr_values, n_known, tf, step)
        if made is None:
            continue
        zone = _judge(made[0], made[1], arrays, n_known, step)
        if zone.state == BROKEN:
            if max_zones is not None and broken >= max_zones:
                continue
            broken += 1
        else:
            active += 1
        found.append(zone)
    found.reverse()
    return found


# --- support, resistance and levels -----------------------------------------


def nearest(zones: Iterable[Zone], price: float) -> tuple[Zone | None, Zone | None]:
    """(support, resistance): the closest non-broken bullish zone at or below ``price``
    and the closest non-broken bearish zone at or above it (a zone containing the price counts)."""
    price = _check_price(price)
    support: Zone | None = None
    resistance: Zone | None = None
    best_support: tuple[float, int, float] | None = None
    best_resistance: tuple[float, int, float] | None = None
    for z in zones:
        if z.state == BROKEN:
            continue
        if z.side == BULLISH and z.low <= price:
            key = (max(0.0, price - z.high), -z.known_at, -z.high)
            if best_support is None or key < best_support:
                best_support, support = key, z
        elif z.side == BEARISH and z.high >= price:
            key = (max(0.0, z.low - price), -z.known_at, z.low)
            if best_resistance is None or key < best_resistance:
                best_resistance, resistance = key, z
    return support, resistance


def _broken_by(zone: Zone, as_of: int) -> bool:
    return zone.state == BROKEN and zone.state_at is not None and zone.state_at <= as_of


def untaken(swings: Iterable[Swing], candles: pd.DataFrame, as_of: int, tf_seconds: int) -> list[Swing]:
    """The swings no closed candle has reached since they were confirmed, as of ``as_of``.

    A swing high is taken once a candle that opened at or after its ``confirmed_at`` and closed by
    ``as_of`` has a high at or above it (a swing low: a low at or below it); a taken swing is no longer
    a level. Only candles closed by ``as_of`` are looked at (no look-ahead)."""
    step = _check_step(tf_seconds)
    times, _opens, highs, lows, _closes = _arrays(candles, _closed_rows(candles))
    n_known = int(np.searchsorted(times + step, as_of, side="right"))
    swings = list(swings)
    if n_known == 0:
        return swings
    known_times = times[:n_known]
    highest_from = np.maximum.accumulate(highs[:n_known][::-1])[::-1]  # max high of candles j .. n_known-1
    lowest_from = np.minimum.accumulate(lows[:n_known][::-1])[::-1]
    kept: list[Swing] = []
    for s in swings:
        j = int(np.searchsorted(known_times, s.confirmed_at))  # the first candle opened after the confirmation
        if j < n_known and (highest_from[j] >= s.price if s.kind == HIGH else lowest_from[j] <= s.price):
            continue
        kept.append(s)
    return kept


def levels_at(
    swings: Iterable[Swing],
    zones: Iterable[Zone],
    as_of: int,
    price: float,
    *,
    candles: pd.DataFrame | None = None,
    tf_seconds: int | None = None,
) -> tuple[Level | None, Level | None]:
    """(upper, lower): the nearest known level strictly above and strictly below ``price`` at ``as_of``.

    With ``candles`` (and ``tf_seconds``), a swing that a closed candle has already reached since its
    confirmation is left out (``untaken``)."""
    price = _check_price(price)
    if candles is not None:
        swings = untaken(swings, candles, as_of, tf_seconds)
    above: list[tuple[float, int, int, Level]] = []
    below: list[tuple[float, int, int, Level]] = []
    for s in swings:
        if s.confirmed_at > as_of:
            continue
        if s.kind == HIGH and s.price > price:
            level = Level(s.price, SWING_HIGH, s.confirmed_at, "Батлагдсан оргил")
            above.append((s.price, -s.confirmed_at, 0, level))
        elif s.kind == LOW and s.price < price:
            level = Level(s.price, SWING_LOW, s.confirmed_at, "Батлагдсан ёроол")
            below.append((-s.price, -s.confirmed_at, 0, level))
    for z in zones:
        if z.known_at > as_of or _broken_by(z, as_of):
            continue
        if z.side == BEARISH and z.low > price:
            level = Level(z.low, ZONE, z.known_at, f"{z.tf} буурах бүсийн доод зах")
            above.append((z.low, -z.known_at, 1, level))
        elif z.side == BULLISH and z.high < price:
            level = Level(z.high, ZONE, z.known_at, f"{z.tf} өсөх бүсийн дээд зах")
            below.append((-z.high, -z.known_at, 1, level))
    upper = min(above, key=lambda item: item[:3])[3] if above else None
    lower = min(below, key=lambda item: item[:3])[3] if below else None
    return upper, lower
