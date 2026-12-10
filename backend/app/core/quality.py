"""Signal quality: point-in-time diagnostics of every C0 signal and the S1 shadow variant («Swing-ийн эхний дохио»).

Pure calculation (no I/O, no clock). Times are UTC Unix seconds. Every value about a signal is judged
at its ``signal_time`` t (the close of the signal candle) from the candles that had CLOSED by t; a
candle that closed later, or that is not marked closed, never changes anything.

S1 is observed in shadow only: it never creates, flips, blocks or grades a C0 signal and is never
announced. Its levels, validity, fill and costs are C0's own; S1 only SELECTS some C0 rows.

S1 RULE, VERSION 1 (definition A, side-anchored swing, k = 2; frozen with core/structure.py)
--------------------------------------------------------------------------------------------
- Candles: C = the frame's candles with ``closed`` True and open time + 900 <= t (``closed_by``).
  Every feed candle counts, also in broker-closed hours (those are flagged, descriptively only).
- Swings: ``structure.find_swings(C, k=2, tf_seconds=900)``. A swing counts from its
  ``confirmed_at`` (the pivot candle's open time + 3 x 900), never earlier.
- Anchor: BUY = the swing LOW with the largest ``confirmed_at <= t``; SELL = the swing HIGH with the
  largest ``confirmed_at <= t``. A swing confirmed by the signal candle itself (confirmed_at = t) is
  the anchor. ``since`` = the anchor's ``confirmed_at``. Signals between a pivot candle and its
  confirmation belong to the previous anchor: S1 is the first signal AFTER the swing is confirmed.
- Eligibility (the first reason that applies; ``ineligible_reason``):
  ``no_anchor`` (no such swing), ``hole`` (C lacks a candle with an open time in
  [anchor.time - 1800, t - 900]), ``no_decided_at`` (the row's decided_at W is missing),
  ``span`` (W - since >= 86,400 s, strict: ``SPAN_SECONDS``), ``journal_gap`` (the journal lost a
  batch that held a row of the feed with signal_time in [since, t); the caller knows this).
- Index (the journal counts it inside the transaction that inserts the row, only for a newly
  inserted row): rep_index = 1 + the number of journal rows of the same feed, rules_version and
  side, any origin, with since <= signal_time < t. ``rep_index`` is the same count in plain Python;
  ``audit_rep_index`` re-derives it from a later journal, counting only rows held at the row's decision.
- Value: s1 = 1 when eligible and rep_index = 1, 0 when eligible and rep_index >= 2, NULL (None)
  otherwise (``s1_value``). An ineligible row is never 0, so it never falls into "skipped".

Two points follow the look-ahead critic of 2026-12-10 where it differs from the first plan:
the completeness test uses the row's ``decided_at`` (not its signal_time) with a strict 24 h bound
(``SPAN_SECONDS`` = 86,400, inside the 48 h replay window ``COVERAGE_SECONDS``) and no lower bound
(an early feed clock is absorbed by the margin); and ``hole`` / ``journal_gap`` are reasons too.

Descriptive only (never selection): definition B (``any_pivot_anchor``, the last confirmed pivot of
either kind), the journal's leg-id index (definition C), and the context fields of ``diagnostics``:
New York hour bucket of the signal candle's OPEN, broker-closed-hours flags (``core.sessions``, an
assumed-hours model), M15 structure, nearest zones from the last ``CONTEXT_LOOKBACK`` candles and
the ATR regime. The context needs ``MIN_CONTEXT_CANDLES`` closed candles before t, else it stays
empty (``frame_too_short``); a context step that fails never changes the swing fields, and S1
eligibility never depends on the context.

Quality statistics (stored columns unchanged): outcome classes ``tp`` / ``sl`` / ``expired``
(exit_reason tp / sl / time of a closed row), ``no_entry``, ``open`` (open, pending_entry, or not
worked out yet) and ``ambiguous`` (uncertain, «Дараалал тодорхойгүй»); closed = tp + sl + expired;
win rate = tp / closed; net R at a round-trip cost c = gross_r - c / |fill_price - stop_loss| (the
formula of ``simulate.reprice``). Ambiguous, open and no_entry rows never enter R.

Evaluation (pre-registered ``PREREG_NAME``, written once by the journal when the forward sample
first holds ``MIN_CLOSED_S1`` closed S1 rows): UTC-day cluster bootstrap of the closed sample rows,
``RESAMPLES`` resamples, ``np.random.default_rng(SEED).integers(0, days, size=(resamples, days))``
over the days sorted ascending, percentile 95% intervals; passed = S1's lower bound > 0 and the
paired (S1 - C0) lower bound > 0 at the primary cost 0.30.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any, Iterable, Mapping, Sequence

import numpy as np
import pandas as pd

from backend.app.core import indicators as ind
from backend.app.core import sessions as ses
from backend.app.core import simulate as sim
from backend.app.core import structure as st
from backend.app.core.signal import BUY, SELL

DIAG_VERSION = 1
SWING_DEF = "A"  # side-anchored swing (the pre-registered definition)
SWING_K = 2
BAR = 900  # M15
COVERAGE_SECONDS = 192 * BAR  # the window a (re)start replays: live.REPLAY candles (48 h)
SPAN_SECONDS = 86_400  # strict bound on decided_at - since for S1 eligibility (24 h, inside the replay window)
LATE_FILL_TOLERANCE = 60  # seconds: a live / late row decided later than this after its close fills from decided_at
CONTEXT_LOOKBACK = 960  # candles: zones from swings this recent, the ATR baseline over this many candles
MIN_CONTEXT_CANDLES = 1300  # closed candles before t needed for the context fields
ATR_PERIOD = 14
ATR_REGIME = (0.8, 1.25)  # low < 0.8 <= normal <= 1.25 < high (ATR / baseline)
# New York hour of the signal candle's OPEN: (name, first hour, end hour); asia wraps midnight.
NY_SESSIONS = (("asia", 18, 2), ("london", 2, 7), ("ny_am", 7, 12), ("ny_pm", 12, 17), ("break", 17, 18))
MIN_CLOSED_S1 = 100
RESAMPLES = 10_000
SEED = 20261210
CONFIDENCE = 0.95
COSTS = (0.30, 0.60)  # round-trip USD: primary, stress
PREREG_NAME = "2026-12-10-s1-swing-first"
PREREG_FILE = f"{PREREG_NAME}.md"
TIMEFRAME = "M15"

# Why a row is not eligible for S1 (in the order they are tested).
NO_ANCHOR = "no_anchor"
HOLE = "hole"
NO_DECIDED_AT = "no_decided_at"
SPAN = "span"
JOURNAL_GAP = "journal_gap"
INELIGIBLE_REASONS = (NO_ANCHOR, HOLE, NO_DECIDED_AT, SPAN, JOURNAL_GAP)

# Why the context fields are empty.
FRAME_TOO_SHORT = "frame_too_short"
NO_ATR = "no_atr"
CONTEXT_ERROR = "context_error"

# Outcome classes for the quality statistics.
TP = "tp"
SL = "sl"
EXPIRED = "expired"
NO_ENTRY = "no_entry"
OPEN = "open"
AMBIGUOUS = "ambiguous"
OUTCOME_CLASSES = (TP, SL, EXPIRED, NO_ENTRY, OPEN, AMBIGUOUS)
CLOSED_CLASSES = (TP, SL, EXPIRED)
_EXIT_CLASS = {sim.EXIT_TP: TP, sim.EXIT_SL: SL, sim.EXIT_TIME: EXPIRED}

LOW_REGIME = "low"
NORMAL_REGIME = "normal"
HIGH_REGIME = "high"


@dataclass(frozen=True)
class Diagnostics:
    """What was knowable about one C0 signal at its close t. Swing fields are None without an anchor;
    context fields (zones, ATR) are None when ``context_complete`` is False for ``frame_too_short`` or
    ``context_error``. Flags are 0 / 1."""

    diag_version: int
    swing_def: str
    swing_time: int | None  # open time of the anchor's pivot candle
    swing_price: float | None  # its low (BUY) or high (SELL)
    swing_since: int | None  # the anchor's confirmed_at
    swing_hole: int | None  # 1 when a candle is missing in [swing_time - 1800, t - 900]
    swing_reason: str | None  # the frame's part of S1 eligibility: no_anchor, hole or None
    any_pivot_since: int | None  # definition B: confirmed_at of the last confirmed pivot of either kind
    swing_formed_closed: int | None  # a candle opening in [swing_time - 1800, swing_since) in assumed closed hours
    swing_span_closed: int | None  # the same over [swing_time - 1800, t)
    m15_structure: str
    m15_structure_reason: str
    bull_zone_dist_atr: float | None  # nearest non-broken bullish zone at or below the entry, in ATR, >= 0
    bull_zone_state: str | None  # untouched or tested
    bull_zone_known_at: int | None
    bear_zone_dist_atr: float | None  # nearest non-broken bearish zone at or above the entry
    bear_zone_state: str | None
    bear_zone_known_at: int | None
    ny_hour: int  # New York hour of the signal candle's open
    ny_session: str
    atr_baseline: float | None  # median ATR(14) of the last CONTEXT_LOOKBACK closed candles
    atr_ratio: float | None  # the signal's ATR / the baseline
    atr_regime: str | None
    context_complete: bool
    incomplete_reason: str | None  # frame_too_short, no_atr, context_error or None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# --- small helpers ------------------------------------------------------------------------------


def _number(value: Any) -> float | None:
    """A finite float, or None (None, bool, text, NaN and infinities are not numbers here)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _positive(value: Any) -> float | None:
    number = _number(value)
    return number if number is not None and number > 0 else None


def _field(row: Any, name: str) -> Any:
    """``row[name]`` for a dict or a sqlite3.Row; None when the row has no such field."""
    try:
        return row[name]
    except (KeyError, IndexError):
        return None


def _anchor_kind(side: str) -> str:
    if side == BUY:
        return st.LOW
    if side == SELL:
        return st.HIGH
    raise ValueError(f"side must be {BUY!r} or {SELL!r}, got {side!r}")


def cost_key(cost: float) -> str:
    """The key of a cost in the statistics: 0.3 -> "0.30"."""
    number = _number(cost)
    if number is None or number < 0:
        raise ValueError(f"cost must be a finite, non-negative price amount, got {cost!r}")
    return f"{number:.2f}"


def _bucket_table() -> tuple[str, ...]:
    table = []
    for hour in range(24):
        names = [name for name, first, end in NY_SESSIONS if (first <= hour < end if first < end else hour >= first or hour < end)]
        if len(names) != 1:
            raise ValueError(f"New York hour {hour} falls in {len(names)} session buckets")
        table.append(names[0])
    return tuple(table)


_BUCKET_BY_HOUR = _bucket_table()


# --- the S1 rule --------------------------------------------------------------------------------


def closed_by(frame: pd.DataFrame, t: int) -> pd.DataFrame:
    """The candles of ``frame`` closed by ``t``: ``closed`` True (when the column exists) and open time + 900 <= t."""
    keep = frame["time"].to_numpy(dtype=np.int64) + BAR <= int(t)
    if "closed" in frame.columns:
        keep = keep & frame["closed"].to_numpy(dtype=bool)
    return frame[keep].reset_index(drop=True)


def swing_anchor(swings: Iterable[st.Swing], t: int, side: str) -> st.Swing | None:
    """BUY: the swing low with the largest confirmed_at <= t; SELL: the swing high (definition A)."""
    kind = _anchor_kind(side)
    best: st.Swing | None = None
    for s in swings:
        if s.kind == kind and s.confirmed_at <= t and (best is None or (s.confirmed_at, s.time) > (best.confirmed_at, best.time)):
            best = s
    return best


def any_pivot_anchor(swings: Iterable[st.Swing], t: int) -> st.Swing | None:
    """Definition B (descriptive): the pivot of either kind with the largest confirmed_at <= t."""
    best: st.Swing | None = None
    for s in swings:
        if s.confirmed_at <= t and (best is None or (s.confirmed_at, s.time) > (best.confirmed_at, best.time)):
            best = s
    return best


def swing_hole(times: Iterable[int], anchor_time: int, t: int) -> bool:
    """Whether a candle with an open time in [anchor_time - 1800, t - 900] is missing from the closed candles' ``times``."""
    first = int(anchor_time) - SWING_K * BAR
    last = int(t) - BAR
    arr = np.asarray(times if isinstance(times, (np.ndarray, pd.Series)) else list(times), dtype=np.int64)
    inside = arr[(arr >= first) & (arr <= last)]
    if inside.size == 0:
        return True
    whole = int(inside[0]) == first and int(inside[-1]) == last and bool(np.all(np.diff(inside) == BAR))
    return not whole


def index_complete(decided_at: Any, since: Any) -> bool:
    """Whether the journal can hold every row in [since, t) at the row's decision: decided_at - since < 24 h (strict).

    Judged from the row's own ``decided_at`` (a replay written long after t may miss rows), never from
    its signal_time; compared as floats."""
    w = _number(decided_at)
    s = _number(since)
    return w is not None and s is not None and w - s < SPAN_SECONDS


def ineligible_reason(since: Any, hole: Any, decided_at: Any, journal_gap: bool = False) -> str | None:
    """The first reason the row is not eligible for S1, or None when it is (``hole`` may be the stored 0 / 1)."""
    if since is None:
        return NO_ANCHOR
    if hole:
        return HOLE
    if _number(decided_at) is None:
        return NO_DECIDED_AT
    if not index_complete(decided_at, since):
        return SPAN
    if journal_gap:
        return JOURNAL_GAP
    return None


def rep_index(since: int | None, t: int, same_side_times: Iterable[int]) -> int | None:
    """1 + the number of same-feed, same-rules, same-side signal times in [since, t); None without an anchor.

    The journal counts the same inside its insert transaction; this is the plain reference (and the audit)."""
    if since is None:
        return None
    return 1 + sum(1 for x in same_side_times if since <= x < t)


def audit_rep_index(since: int | None, t: int, decided_at: Any, rows: Iterable[tuple[Any, Any]]) -> int | None:
    """The audit's re-derivation of a stored rep_index from ``(signal_time, decided_at)`` of the journal's
    same-feed, same-rules, same-side rows: only rows the journal held at this row's decision count
    (decided_at <= this row's, with signal_time in [since, t)). A row a later restart inserted is not
    counted; a row without a decided_at counts (it predates the column). A mismatch is reported, never written."""
    if since is None:
        return None
    w = _number(decided_at)
    if w is None:
        raise ValueError(f"decided_at must be a finite time, got {decided_at!r}")
    n = 0
    for signal_time, row_decided in rows:
        when = _number(row_decided)
        if since <= int(signal_time) < t and (when is None or when <= w):
            n += 1
    return 1 + n


def late_entry_from(origin: str | None, signal_time: Any, decided_at: Any) -> float | None:
    """``entry_from`` for the MAIN C0 outcome: the decision time of a live / late row decided more than
    ``LATE_FILL_TOLERANCE`` seconds after its close (the order did not exist before), else None.
    Replay rows and rows without a decision time keep the plain next-open fill."""
    if origin not in ("live", "late"):
        return None
    start = _number(signal_time)
    decided = _number(decided_at)
    if start is None or decided is None or decided - start <= LATE_FILL_TOLERANCE:
        return None
    return decided


def s1_value(reason: str | None, rep: int | None) -> int | None:
    """1 for the first signal of an anchor, 0 for a later one, None (NULL) for an ineligible row."""
    if reason is not None or rep is None:
        return None
    if isinstance(rep, bool) or int(rep) < 1:
        raise ValueError(f"rep_index starts at 1, got {rep!r}")
    return 1 if int(rep) == 1 else 0


# --- context --------------------------------------------------------------------------------------


def ny_session(open_time: int) -> tuple[int, str]:
    """(New York hour, bucket) of a candle's open time, US daylight saving time by date arithmetic."""
    local = int(open_time) + ses.new_york_offset(int(open_time))
    hour = (local // 3600) % 24
    return hour, _BUCKET_BY_HOUR[hour]


def closed_hours(start: int, end: int) -> int:
    """1 when any M15 candle opening in [start, end) is not wholly open in the assumed broker hours (core.sessions)."""
    return int(any(not ses.candle_open(o, BAR) for o in range(int(start), int(end), BAR)))


def atr_regime(ratio: Any) -> str | None:
    value = _number(ratio)
    if value is None:
        return None
    low, high = ATR_REGIME
    if value < low:
        return LOW_REGIME
    if value > high:
        return HIGH_REGIME
    return NORMAL_REGIME


_EMPTY_CONTEXT: dict[str, Any] = {
    "bull_zone_dist_atr": None, "bull_zone_state": None, "bull_zone_known_at": None,
    "bear_zone_dist_atr": None, "bear_zone_state": None, "bear_zone_known_at": None,
    "atr_baseline": None, "atr_ratio": None, "atr_regime": None,
}  # fmt: skip


def _context(closed: pd.DataFrame, swings: Sequence[st.Swing], t: int, entry: Any, atr: Any) -> dict[str, Any]:
    if len(closed) < MIN_CONTEXT_CANDLES:
        return {**_EMPTY_CONTEXT, "context_complete": False, "incomplete_reason": FRAME_TOO_SHORT}
    try:
        series = ind.atr(closed["high"], closed["low"], closed["close"], ATR_PERIOD)
        tail = series.to_numpy(dtype=float)[-CONTEXT_LOOKBACK:]
        if not bool(np.all(np.isfinite(tail))):
            raise ValueError("ATR baseline window holds a missing value")
        baseline = float(np.median(tail))
        if not baseline > 0:
            raise ValueError("ATR baseline is not positive")
        price = _number(entry)
        if price is None:
            raise ValueError(f"entry must be a finite price, got {entry!r}")
        recent = [s for s in swings if s.time >= t - CONTEXT_LOOKBACK * BAR]
        zones = st.find_zones(closed, recent, series, t, TIMEFRAME, BAR, max_zones=None)
        support, resistance = st.nearest(zones, price)
    except (ValueError, ArithmeticError, IndexError, KeyError):
        return {**_EMPTY_CONTEXT, "context_complete": False, "incomplete_reason": CONTEXT_ERROR}
    scale = _positive(atr)
    out: dict[str, Any] = {**_EMPTY_CONTEXT, "atr_baseline": baseline}
    if support is not None:
        out["bull_zone_state"] = support.state
        out["bull_zone_known_at"] = int(support.known_at)
        if scale is not None:
            out["bull_zone_dist_atr"] = max(0.0, price - support.high) / scale
    if resistance is not None:
        out["bear_zone_state"] = resistance.state
        out["bear_zone_known_at"] = int(resistance.known_at)
        if scale is not None:
            out["bear_zone_dist_atr"] = max(0.0, resistance.low - price) / scale
    if scale is not None:
        out["atr_ratio"] = scale / baseline
        out["atr_regime"] = atr_regime(out["atr_ratio"])
    out["context_complete"] = scale is not None
    out["incomplete_reason"] = None if scale is not None else NO_ATR
    return out


def diagnostics(frame: pd.DataFrame, t: int, side: str, entry: float, atr: float | None) -> Diagnostics:
    """Everything knowable about a C0 signal of ``side`` at its close ``t`` from the candles closed by then.

    ``entry`` is the signal's reference entry and ``atr`` its ATR(14) (for the zone distances and the
    ATR ratio). Pass the full feed frame: only candles closed by ``t`` are read."""
    _anchor_kind(side)
    t = int(t)
    closed = closed_by(frame, t)
    swings = st.find_swings(closed, SWING_K, BAR)
    anchor = swing_anchor(swings, t, side)
    pivot = any_pivot_anchor(swings, t)
    structure = st.structure_at(swings, t)
    hour, session = ny_session(t - BAR)
    if anchor is None:
        hole = formed = span = None
        reason: str | None = NO_ANCHOR
    else:
        hole = int(swing_hole(closed["time"].to_numpy(dtype=np.int64), anchor.time, t))
        formed = closed_hours(anchor.time - SWING_K * BAR, anchor.confirmed_at)
        span = closed_hours(anchor.time - SWING_K * BAR, t)
        reason = HOLE if hole else None
    context = _context(closed, swings, t, entry, atr)
    return Diagnostics(
        diag_version=DIAG_VERSION,
        swing_def=SWING_DEF,
        swing_time=None if anchor is None else int(anchor.time),
        swing_price=None if anchor is None else float(anchor.price),
        swing_since=None if anchor is None else int(anchor.confirmed_at),
        swing_hole=hole,
        swing_reason=reason,
        any_pivot_since=None if pivot is None else int(pivot.confirmed_at),
        swing_formed_closed=formed,
        swing_span_closed=span,
        m15_structure=structure.state,
        m15_structure_reason=structure.reason,
        ny_hour=int(hour),
        ny_session=session,
        **context,
    )


# --- outcome classes and net R ------------------------------------------------------------------


def outcome_class(state: str | None, exit_reason: str | None) -> str:
    """tp / sl / expired for a closed row by its exit reason; no_entry; open (open, pending or not yet
    worked out); ambiguous (uncertain). An unknown state or a closed row without its exit is an error."""
    if state is None or state in (sim.PENDING_ENTRY, sim.OPEN):
        return OPEN
    if state == sim.NO_ENTRY:
        return NO_ENTRY
    if state == sim.UNCERTAIN:
        return AMBIGUOUS
    if state in sim.CLOSED_STATES:
        try:
            return _EXIT_CLASS[exit_reason]  # type: ignore[index]
        except KeyError:
            raise ValueError(f"a closed outcome ({state}) needs exit reason tp, sl or time, got {exit_reason!r}") from None
    raise ValueError(f"unknown outcome state {state!r}")


def net_r_at(row: Any, cost: float) -> float | None:
    """Net R of a closed row at the round-trip ``cost``: gross_r - cost / |fill_price - stop_loss|; None otherwise."""
    cost_key(cost)
    if outcome_class(_field(row, "state"), _field(row, "exit_reason")) not in CLOSED_CLASSES:
        return None
    gross = _number(_field(row, "gross_r"))
    fill = _number(_field(row, "fill_price"))
    stop = _number(_field(row, "stop_loss"))
    if gross is None or fill is None or stop is None:
        return None
    distance = abs(fill - stop)
    if not distance > 0:
        return None
    return gross - float(cost) / distance


def _closed_net_r(row: Any, cost: float) -> float:
    value = net_r_at(row, cost)
    if value is None:
        raise ValueError(f"closed row {_field(row, 'id')!r} has no gross R, fill or stop: its R cannot be counted")
    return value


def _exit_order(row: Any) -> tuple[float, float, str]:
    exit_time = _number(_field(row, "exit_time"))
    if exit_time is None:
        raise ValueError(f"closed row {_field(row, 'id')!r} has no exit time")
    signal_time = _number(_field(row, "signal_time"))
    return exit_time, -math.inf if signal_time is None else signal_time, str(_field(row, "id"))


def _entered(row: Any, cls: str) -> bool:
    if cls in CLOSED_CLASSES:
        return True
    if cls == OPEN:
        return _field(row, "state") == sim.OPEN
    if cls == AMBIGUOUS:
        return _number(_field(row, "fill_price")) is not None
    return False


# --- statistics ---------------------------------------------------------------------------------


def max_drawdown(net_rs: Sequence[float]) -> float:
    """The largest fall of cumulative net R from its running peak (the peak starts at 0), as a positive R amount."""
    cum = peak = worst = 0.0
    for r in net_rs:
        cum += float(r)
        peak = max(peak, cum)
        worst = max(worst, peak - cum)
    return worst


def variant_stats(rows: Iterable[Any], opportunities: int, costs: Sequence[float] = COSTS) -> dict[str, Any]:
    """The Stats block of /api/quality for one variant's selected ``rows``.

    ``opportunities`` is the number of C0 opportunities (the denominator of ``r_per_opportunity``).
    Averages, R per opportunity and drawdowns are None while nothing is closed; the drawdown follows
    exit time (then signal time, then id)."""
    if isinstance(opportunities, bool) or not isinstance(opportunities, (int, np.integer)) or opportunities < 0:
        raise ValueError(f"opportunities must be a non-negative integer, got {opportunities!r}")
    keys = [cost_key(c) for c in costs]
    rows = list(rows)
    counts = dict.fromkeys(OUTCOME_CLASSES, 0)
    entered = 0
    closed_rows = []
    for row in rows:
        cls = outcome_class(_field(row, "state"), _field(row, "exit_reason"))
        counts[cls] += 1
        entered += _entered(row, cls)
        if cls in CLOSED_CLASSES:
            closed_rows.append(row)
    closed_rows.sort(key=_exit_order)
    closed = len(closed_rows)
    avg: dict[str, float | None] = {}
    per_opportunity: dict[str, float | None] = {}
    drawdown: dict[str, float | None] = {}
    for key, cost in zip(keys, costs):
        rs = [_closed_net_r(row, cost) for row in closed_rows]
        total = math.fsum(rs)
        avg[key] = total / closed if closed else None
        per_opportunity[key] = total / int(opportunities) if closed and opportunities else None
        drawdown[key] = max_drawdown(rs) if closed else None
    return {
        "opportunities": int(opportunities),
        "selected": len(rows),
        "entered": entered,
        "tp": counts[TP],
        "sl": counts[SL],
        "expired": counts[EXPIRED],
        "no_entry": counts[NO_ENTRY],
        "open": counts[OPEN],
        "ambiguous": counts[AMBIGUOUS],
        "closed": closed,
        "win": {"num": counts[TP], "den": closed, "rate": counts[TP] / closed if closed else None},
        "avg_net_r": avg,
        "r_per_opportunity": per_opportunity,
        "max_drawdown_r": drawdown,
    }


def tp_first(stats: Mapping[str, Any], needed: int = MIN_CLOSED_S1) -> dict[str, Any]:
    """«Оролт үүссэний дараа TP түрүүлж хүрэх магадлал»: tp / (tp + sl), only once tp + sl reaches ``needed``."""
    n = int(stats["tp"]) + int(stats["sl"])
    return {"n": n, "needed": int(needed), "rate": int(stats["tp"]) / n if n >= needed and n > 0 else None}


def split_sample(rows: Iterable[Any]) -> tuple[list[Any], list[Any], list[Any]]:
    """(C0, S1, skipped) of a sample: every row must carry s1 = 1 or 0 (an ineligible NULL row is not in the sample)."""
    c0: list[Any] = []
    s1: list[Any] = []
    skipped: list[Any] = []
    for row in rows:
        value = _field(row, "s1")
        if value is None or value not in (0, 1):  # NaN and text are not in (0, 1) either
            raise ValueError(f"row {_field(row, 'id')!r} has s1 {value!r}: only rows with s1 = 1 or 0 are in the S1 sample")
        c0.append(row)
        (s1 if value == 1 else skipped).append(row)
    return c0, s1, skipped


# --- day-cluster bootstrap and the frozen evaluation ------------------------------------------------


def _interval(point: float | None, values: np.ndarray) -> dict[str, float | None]:
    finite = values[np.isfinite(values)]
    if point is None or finite.size == 0:
        return {"mean": point, "lo": None, "hi": None}
    tail = (1.0 - CONFIDENCE) / 2 * 100.0
    lo, hi = np.percentile(finite, [tail, 100.0 - tail])
    return {"mean": point, "lo": float(lo), "hi": float(hi)}


def day_cluster_bootstrap(rows: Iterable[Any], cost: float, resamples: int = RESAMPLES, seed: int = SEED) -> dict[str, Any]:
    """Point estimates and percentile 95% intervals over resampled UTC days (of signal_time) of the closed sample rows.

    c0 = mean net R of the closed sample rows; s1 = mean net R of the closed S1 rows; s1_per_opportunity
    = sum of S1 net R / closed C0 rows; diff = s1 - c0 on the same resample. Days are the UTC days with
    at least one closed row, sorted; one draw ``default_rng(seed).integers(0, days, size=(resamples, days))``.
    A resample without a closed S1 row has no S1 mean and is left out of that interval only."""
    cost_key(cost)
    if isinstance(resamples, bool) or not isinstance(resamples, (int, np.integer)) or resamples < 1:
        raise ValueError(f"resamples must be a positive integer, got {resamples!r}")
    c0_rows, _s1, _skipped = split_sample(rows)
    by_day: dict[int, tuple[list[float], list[float]]] = {}
    for row in c0_rows:
        r = net_r_at(row, cost)
        if r is None:
            if outcome_class(_field(row, "state"), _field(row, "exit_reason")) in CLOSED_CLASSES:
                _closed_net_r(row, cost)  # raises: a closed row must carry its R
            continue
        signal_time = _number(_field(row, "signal_time"))
        if signal_time is None:
            raise ValueError(f"row {_field(row, 'id')!r} has no signal_time")
        c0_list, s1_list = by_day.setdefault(int(signal_time // 86_400), ([], []))
        c0_list.append(r)
        if _field(row, "s1") == 1:
            s1_list.append(r)
    days = sorted(by_day)
    c0_sum = np.array([math.fsum(by_day[d][0]) for d in days], dtype=float)
    c0_n = np.array([len(by_day[d][0]) for d in days], dtype=float)
    s1_sum = np.array([math.fsum(by_day[d][1]) for d in days], dtype=float)
    s1_n = np.array([len(by_day[d][1]) for d in days], dtype=float)
    n0 = int(c0_n.sum())
    n1 = int(s1_n.sum())
    all_c0 = [r for d in days for r in by_day[d][0]]
    all_s1 = [r for d in days for r in by_day[d][1]]
    c0_point = math.fsum(all_c0) / n0 if n0 else None
    s1_point = math.fsum(all_s1) / n1 if n1 else None
    opp_point = math.fsum(all_s1) / n0 if n0 else None
    diff_point = s1_point - c0_point if s1_point is not None and c0_point is not None else None
    out: dict[str, Any] = {
        "cost": float(cost),
        "days": len(days),
        "resamples": int(resamples),
        "seed": int(seed),
        "n_closed": {"c0": n0, "s1": n1},
    }
    if not days:
        empty = np.array([], dtype=float)
        for name in ("c0", "s1", "s1_per_opportunity", "diff"):
            out[name] = _interval(None, empty)
        return out
    pick = np.random.default_rng(int(seed)).integers(0, len(days), size=(int(resamples), len(days)))
    b_c0_sum = c0_sum[pick].sum(axis=1)
    b_c0_n = c0_n[pick].sum(axis=1)
    b_s1_sum = s1_sum[pick].sum(axis=1)
    b_s1_n = s1_n[pick].sum(axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        b_c0 = b_c0_sum / b_c0_n
        b_s1 = np.where(b_s1_n > 0, b_s1_sum / b_s1_n, np.nan)
        b_opp = b_s1_sum / b_c0_n
    out["c0"] = _interval(c0_point, b_c0)
    out["s1"] = _interval(s1_point, b_s1)
    out["s1_per_opportunity"] = _interval(opp_point, b_opp)
    out["diff"] = _interval(diff_point, b_s1 - b_c0)
    return out


def rule_text(cost: float = COSTS[0], resamples: int = RESAMPLES, seed: int = SEED) -> str:
    return (
        f"passed = lower 95% bound of S1 mean net R > 0 and lower 95% bound of (S1 - C0) > 0 at cost {cost_key(cost)}; "
        f"UTC-day cluster bootstrap, {int(resamples)} resamples, seed {int(seed)}, percentile intervals; "
        f"evaluated once when the forward sample first holds {MIN_CLOSED_S1} closed S1"
    )


def evaluate(
    rows: Iterable[Any],
    cost: float = COSTS[0],
    *,
    stress_cost: float = COSTS[1],
    computed_at: float | None = None,
    prereg_sha256: str | None = None,
    resamples: int = RESAMPLES,
    seed: int = SEED,
) -> dict[str, Any]:
    """The frozen evaluation of the forward sample ``rows`` (every row s1 = 1 or 0).

    ``computed_at`` (the journal's clock) and ``prereg_sha256`` are passed in: this module reads no
    clock and no file. passed = S1's lower bound > 0 and the (S1 - C0) lower bound > 0 at ``cost``.
    The gate (``MIN_CLOSED_S1`` closed S1) and writing it once are the journal's job."""
    rows = list(rows)
    main = day_cluster_bootstrap(rows, cost, resamples, seed)
    stress = day_cluster_bootstrap(rows, stress_cost, resamples, seed)
    s1_lo = main["s1"]["lo"]
    diff_lo = main["diff"]["lo"]
    passed = s1_lo is not None and diff_lo is not None and s1_lo > 0 and diff_lo > 0
    return {
        "computed_at": None if computed_at is None else float(computed_at),
        "prereg_sha256": prereg_sha256,
        "cost": float(cost),
        "days": main["days"],
        "n_closed": main["n_closed"],
        "c0": main["c0"],
        "s1": main["s1"],
        "s1_per_opportunity": main["s1_per_opportunity"],
        "diff": main["diff"],
        f"stress_{cost_key(stress_cost)}": {"c0": stress["c0"], "s1": stress["s1"], "diff": stress["diff"]},
        "passed": bool(passed),
        "rule": rule_text(cost, resamples, seed),
    }
