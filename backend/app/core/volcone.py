"""«Хэлбэлзлийн хүрээ»: a volatility cone from the feed's own closed M15 candles, and how its records are scored.

Model version 1 (docs/prereg/2026-12-20-volcone-v1.md; the constants below are frozen by its .json):

- One distribution per horizon, lookback and market state: the percentiles 2.5, 16, 50, 84 and 97.5 of
  overlapping log returns of closes. Bands 68% (p16-p84) and 95% (p025-p975), plus the median.
- Samples come only from windows whose origin is in the same market state as the cone's own origin: "closed"
  when the calendar has the market closed at that moment and still closed one hour later (so the one-hour daily
  break counts as open), else "open".
- The value at a time T is the last close at or before T. A missing candle is expected when the calendar has
  that quarter hour closed, and a data hole when it has it open. A sample that ends in a hole is dropped; nothing
  is stitched or interpolated.
- Too little history is unavailable with the reason (four checks, ``cone``), never a shorter window.
- No look-ahead: a cone at ``as_of`` reads only the candles that closed by ``as_of`` (their prices, times and
  count); ``settle`` reads no candle that opens at or after the horizon end.

A view only: nothing here feeds the signal rule, the journal or a notification. Pure: no clock, no I/O.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping

import numpy as np
import pandas as pd

from backend.app.core import candles, sessions

# --- constants (all frozen by the pre-registration; a change needs a new MODEL_VERSION) -----------------------

MODEL_VERSION = 1
BASE_TF, BASE_SECONDS = "M15", 900
DAY, WEEK, MONDAY = 86400, 604800, 345600  # MONDAY: 1970-01-05 00:00 UTC
QUANTILES = {"p025": 0.025, "p16": 0.16, "p50": 0.50, "p84": 0.84, "p975": 0.975}
BANDS = {"68": ("p16", "p84"), "95": ("p025", "p975")}
NOMINAL = {"68": 0.68, "95": 0.95}
HORIZONS = {"4h": (900, 16), "24h": (3600, 24), "7d": (21600, 28)}  # (step seconds, steps)
LOOKBACK_DAYS = {"3m": 91, "1y": 364, "long": None}  # None: all history
LONG_MIN_DAYS = 728
STATES = ("open", "closed")
CLASS_AHEAD = 3600  # "closed" only when still closed this long after: the daily break is "open"
MIN_INDEPENDENT = 40  # non-overlapping sample windows (greedy count)
WEAK_TAIL_INDEPENDENT = 200  # below this the 95% band is served as weak (display only)
MIN_SAMPLES = 1000  # valid samples at every step
MAX_MISSING_SHARE = 0.02  # open-market slots without a candle inside the lookback
ORIGINS = {"4h": (14400, 0), "24h": (86400, 14400), "7d": (604800, 360000)}  # as_of % period == offset
MAX_LATE = 60  # seconds after as_of within which a forward row may be written
GATE_MIN_SCORED, GATE_MIN_WEEKS = 300, 12
BOOT_DRAWS, BOOT_SEED = 2000, 20261221

PRICE_KEYS = tuple(QUANTILES)
EDGE_KEYS = ("p025", "p16", "p84", "p975")
RECORD_KIND, RECORD_VERSION = "volcone_backtest", 1

Calendar = Callable[[float], bool]


# --- series ------------------------------------------------------------------------------------------------------


def state_at(t: int, closed: Calendar = sessions.calendar_closed) -> str:
    """"closed" when the calendar has the market closed at ``t`` and still one hour later, else "open"."""
    return "closed" if closed(t) and closed(t + CLASS_AHEAD) else "open"


@dataclass(frozen=True)
class Series:
    """The closed M15 candles of one feed, with what the cone needs precomputed.

    ``reach[i]``: for every time ``T <= reach[i]`` candle ``i``'s close is still "the last close at or before T"
    with no open-market candle missing after it. ``missing[i]``: open-market slots without a candle between
    candle ``i`` and candle ``i + 1`` (for the last candle: up to ``until``). ``closed_state[i]``: the market state
    at the candle's close is "closed".
    """

    time: np.ndarray  # int64 open times, strictly increasing, multiples of 900
    high: np.ndarray  # float64
    low: np.ndarray
    close: np.ndarray
    logc: np.ndarray  # ln(close)
    reach: np.ndarray  # int64
    missing: np.ndarray  # int64
    closed_state: np.ndarray  # bool

    def __len__(self) -> int:
        return len(self.time)


def _walk(first: int, stop: int, closed: Calendar) -> tuple[int | None, int]:
    """(the first open-market slot in ``[first, stop)``, or None; how many open-market slots there are)."""
    found: int | None = None
    count = 0
    for u in range(int(first), int(stop), BASE_SECONDS):
        if not closed(u):
            count += 1
            if found is None:
                found = u
    return found, count


def _closed_states(times: np.ndarray, closed: Calendar) -> np.ndarray:
    """``state_at(t) == "closed"`` for every time, asking the calendar once per distinct moment."""
    if not len(times):
        return np.zeros(0, dtype=bool)
    later = times + CLASS_AHEAD
    probe = np.unique(np.concatenate([times, later]))
    flags = np.fromiter((bool(closed(int(t))) for t in probe), dtype=bool, count=len(probe))
    return flags[np.searchsorted(probe, times)] & flags[np.searchsorted(probe, later)]


def prepare(frame: pd.DataFrame, *, closed: Calendar = sessions.calendar_closed, until: int | None = None) -> Series:
    """The closed candles of an M15 candle frame as a ``Series``. ValueError for a frame that breaks the schema.

    A slot is the quarter hour ``[u, u + 900)``; it is a hole when the calendar has the market open at ``u``
    (every calendar change falls on a quarter hour). With ``until`` the slots after the last candle up to
    ``until`` are walked too (settlement: ``until`` is the horizon end).
    """
    checked = candles.validate(frame, BASE_TF)
    checked = checked[checked["closed"].to_numpy(dtype=bool)]
    time = checked["time"].to_numpy(dtype=np.int64).copy()
    high = checked["high"].to_numpy(dtype=np.float64).copy()
    low = checked["low"].to_numpy(dtype=np.float64).copy()
    close = checked["close"].to_numpy(dtype=np.float64).copy()
    n = len(time)
    reach = np.zeros(n, dtype=np.int64)
    missing = np.zeros(n, dtype=np.int64)
    if n:
        reach[:-1] = time[1:]
        for i in np.flatnonzero(np.diff(time) != BASE_SECONDS):
            found, count = _walk(int(time[i]) + BASE_SECONDS, int(time[i + 1]), closed)
            reach[i] = int(time[i + 1]) if found is None else found
            missing[i] = count
        tail = int(time[-1]) + BASE_SECONDS
        if until is None:
            reach[-1] = tail
        else:
            found, count = _walk(tail, int(until), closed)
            reach[-1] = max(int(until), tail) if found is None else found
            missing[-1] = count
    return Series(
        time=time,
        high=high,
        low=low,
        close=close,
        logc=np.log(close),
        reach=reach,
        missing=missing,
        closed_state=_closed_states(time + BASE_SECONDS, closed),
    )


def _last_index(series: Series, as_of: int) -> int:
    """Index of the candle that closes at ``as_of`` or the newest one before it (-1: none)."""
    return int(np.searchsorted(series.time, int(as_of) - BASE_SECONDS, side="right")) - 1


def value_at(series: Series, t: int) -> tuple[float, bool]:
    """(the last close at or before ``t``, whether it is valid) for a time on the quarter-hour grid."""
    j = int(np.searchsorted(series.time, int(t) - BASE_SECONDS, side="right")) - 1
    if j < 0:
        return math.nan, False
    return float(series.close[j]), bool(int(t) <= int(series.reach[j]))


# --- one model ---------------------------------------------------------------------------------------------------


def _floor1(value: float) -> float:
    return math.floor(value * 10.0) / 10.0


def _greedy_independent(origins: np.ndarray, horizon_seconds: int) -> int:
    """Non-overlapping windows among sorted origin times, earliest first."""
    count = 0
    k = 0
    size = len(origins)
    while k < size:
        count += 1
        k = int(np.searchsorted(origins, origins[k] + horizon_seconds, side="left"))
    return count


def _model_unavailable(lookback: str, lookback_days: float | None, state: str | None, window_start: int | None,
                       reason: str, **extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "lookback": lookback, "lookback_days": lookback_days, "state": state, "available": False, "reason": reason,
        "window_start": window_start, "origins": 0, "samples": 0, "independent": None, "tail_weak": None,
        "missing_open_share": None, "points": [], "end": None,
    }  # fmt: skip
    out.update(extra)
    return out


def _model(series: Series, *, last: int, as_of: int, horizon: str, lookback: str, state: str) -> dict[str, Any]:
    """One lookback's cone from candles ``0..last`` (the candle closing at ``as_of`` is ``last``)."""
    step, steps = HORIZONS[horizon]
    span = step * steps
    time = series.time[: last + 1]  # nothing after the origin candle is ever read
    first = int(time[0])
    days = LOOKBACK_DAYS[lookback]
    have_days = _floor1((as_of - first) / DAY)
    if days is None:
        length = as_of - first
        if length < LONG_MIN_DAYS * DAY:
            return _model_unavailable(lookback, None, state, None, "history_too_short",
                                      have_days=have_days, need_days=LONG_MIN_DAYS)
        lookback_days: float = round(length / DAY, 1)
    else:
        length = days * DAY
        lookback_days = float(days)
        if first + BASE_SECONDS > as_of - length:
            return _model_unavailable(lookback, lookback_days, state, as_of - length, "history_too_short",
                                      have_days=have_days, need_days=days)
    window_start = as_of - length

    # B: origins of the same market state whose whole path ends by as_of; the greedy count of independent windows.
    origin_times = time + BASE_SECONDS
    lo_o = int(np.searchsorted(origin_times, window_start, side="left"))
    hi_o = int(np.searchsorted(origin_times, as_of - span, side="right"))
    index = np.arange(lo_o, max(lo_o, hi_o), dtype=np.int64)
    index = index[series.closed_state[index] == (state == "closed")]
    starts = origin_times[index]
    independent = _greedy_independent(starts, span)
    if independent < MIN_INDEPENDENT:
        return _model_unavailable(lookback, lookback_days, state, window_start, "too_few_independent",
                                  independent=independent, need=MIN_INDEPENDENT)

    # C: open-market slots without a candle inside the lookback.
    lo = int(np.searchsorted(time, window_start - BASE_SECONDS, side="left"))
    holes = int(series.missing[lo:last].sum())
    share = holes / ((last - lo + 1) + holes)
    if share > MAX_MISSING_SHARE:
        return _model_unavailable(lookback, lookback_days, state, window_start, "history_holes",
                                  missing_open_share=round(share, 6))

    # D: valid samples at every step.
    reach = series.reach[: last + 1]
    logc = series.logc[: last + 1]
    base = logc[index]
    probs = [QUANTILES[key] for key in PRICE_KEYS]
    quantiles: list[np.ndarray] = []
    counts: list[int] = []
    for k in range(1, steps + 1):
        target = starts + k * step
        j = np.searchsorted(time, target - BASE_SECONDS, side="right") - 1
        valid = target <= reach[j]
        counts.append(int(valid.sum()))
        if counts[-1]:
            quantiles.append(np.quantile(logc[j[valid]] - base[valid], probs))
    if min(counts) < MIN_SAMPLES:
        return _model_unavailable(lookback, lookback_days, state, window_start, "too_few_samples",
                                  samples=min(counts), need=MIN_SAMPLES)

    anchor = float(series.close[last])
    points = [{"step": 0, "time": int(as_of), **{key: anchor for key in PRICE_KEYS}}]
    for k, q in enumerate(quantiles, start=1):
        points.append({"step": k, "time": int(as_of + k * step),
                       **{key: float(anchor * math.exp(float(value))) for key, value in zip(PRICE_KEYS, q)}})
    return {
        "lookback": lookback, "lookback_days": lookback_days, "state": state, "available": True, "reason": None,
        "window_start": int(window_start), "origins": int(len(index)), "samples": counts[-1],
        "independent": independent, "tail_weak": independent < WEAK_TAIL_INDEPENDENT,
        "missing_open_share": round(share, 6),
        "points": points, "end": {key: points[-1][key] for key in PRICE_KEYS},
    }  # fmt: skip


def _check_horizon(horizon: str) -> tuple[int, int]:
    if horizon not in HORIZONS:
        raise ValueError(f"horizon must be one of {', '.join(HORIZONS)}, got {horizon!r}")
    return HORIZONS[horizon]


def _anchor_reason(series: Series, as_of: int) -> tuple[int, str | None]:
    last = _last_index(series, as_of)
    if last < 0:
        return last, "no_candles"
    if int(series.time[last]) != int(as_of) - BASE_SECONDS:
        return last, "stale"
    return last, None


def cone(series: Series, *, as_of: int, horizon: str, lookback: str,
         closed: Calendar = sessions.calendar_closed) -> dict[str, Any]:
    """One lookback's cone at ``as_of`` (the close time of the anchor candle).

    Checks, the first failure wins: A ``history_too_short`` (fixed lookback: the first candle closes by the
    window's start; long: at least LONG_MIN_DAYS of history), B ``too_few_independent`` (MIN_INDEPENDENT
    non-overlapping windows), C ``history_holes`` (at most MAX_MISSING_SHARE open-market slots missing),
    D ``too_few_samples`` (MIN_SAMPLES valid samples at every step). Without the anchor candle: ``no_candles``
    or ``stale``.
    """
    _check_horizon(horizon)
    if lookback not in LOOKBACK_DAYS:
        raise ValueError(f"lookback must be one of {', '.join(LOOKBACK_DAYS)}, got {lookback!r}")
    as_of = int(as_of)
    last, reason = _anchor_reason(series, as_of)
    days = LOOKBACK_DAYS[lookback]
    if reason is not None:
        return _model_unavailable(lookback, None if days is None else float(days), None, None, reason)
    return _model(series, last=last, as_of=as_of, horizon=horizon, lookback=lookback, state=state_at(as_of, closed))


def cones(series: Series, *, as_of: int, horizon: str, closed: Calendar = sessions.calendar_closed) -> dict[str, Any]:
    """Every lookback's cone for one horizon at ``as_of``, with the anchor and the history they rest on.

    Candles after the one closing at ``as_of`` are never read: ``cones(full) == cones(cut at as_of)``.
    """
    step, steps = _check_horizon(horizon)
    as_of = int(as_of)
    span = step * steps
    out: dict[str, Any] = {
        "available": False, "reason": None, "as_of": as_of, "anchor": None, "state": None, "horizon": horizon,
        "horizon_seconds": span, "step_seconds": step, "steps": steps, "end_time": as_of + span,
        "touches_closed": None, "history": None, "models": {},
    }  # fmt: skip
    last, reason = _anchor_reason(series, as_of)
    if last >= 0:
        first = int(series.time[0])
        out["history"] = {
            "first_time": first,
            "last_time": int(series.time[last]),
            "candles": last + 1,
            "span_days": round((as_of - first) / DAY, 1),
            "missing_open": int(series.missing[:last].sum()),
        }
    if reason is not None:
        out["reason"] = reason
        out["models"] = {
            lookback: _model_unavailable(lookback, None if days is None else float(days), None, None, reason)
            for lookback, days in LOOKBACK_DAYS.items()
        }
        return out
    state = state_at(as_of, closed)
    out.update(
        available=True,
        anchor=float(series.close[last]),
        state=state,
        touches_closed=any(bool(closed(u)) for u in range(as_of, as_of + span, BASE_SECONDS)),
        models={lookback: _model(series, last=last, as_of=as_of, horizon=horizon, lookback=lookback, state=state)
                for lookback in LOOKBACK_DAYS},
    )
    return out


# --- origins -----------------------------------------------------------------------------------------------------


def is_origin(horizon: str, as_of: int) -> bool:
    """Whether a forward row of this horizon may start at ``as_of`` (the fixed, non-overlapping grid)."""
    period, offset = ORIGINS[horizon]
    return int(as_of) % period == offset


def next_origin(horizon: str, after: int) -> int:
    """The first origin time of this horizon later than ``after``."""
    period, offset = ORIGINS[horizon]
    return (int(after) - offset) // period * period + offset + period


def week_of(as_of: int) -> int:
    """The UTC week (Monday 00:00 to Monday 00:00) a time falls in, counted from 1970-01-05."""
    return (int(as_of) - MONDAY) // WEEK


# --- settlement --------------------------------------------------------------------------------------------------


def settle(series: Series, *, as_of: int, horizon: str, edges: Mapping[str, float],
           verified_until: int) -> dict[str, Any]:
    """The verdict of one forecast whose terminal prices are ``edges`` (p025, p16, p84, p975).

    ``series`` must have been prepared with ``until`` = the horizon end E, from a range the source was read for
    up to ``verified_until``. ``wait`` while that range does not reach E; ``unscorable`` (``no_candles``) when
    the anchor candle or an open-market candle before E is missing; else ``scored``. Edges count as inside.
    No candle that opens at or after E is read.
    """
    step, steps = _check_horizon(horizon)
    as_of = int(as_of)
    end = as_of + step * steps
    if int(verified_until) < end:
        return {"status": "wait"}
    time = series.time
    a = int(np.searchsorted(time, as_of - BASE_SECONDS, side="left"))
    if a >= len(time) or int(time[a]) != as_of - BASE_SECONDS:
        return {"status": "unscorable", "reason": "no_candles"}
    j = int(np.searchsorted(time, end - BASE_SECONDS, side="right")) - 1
    if end > int(series.reach[j]):
        return {"status": "unscorable", "reason": "no_candles"}
    close_price = float(series.close[j])
    p025, p16, p84, p975 = (float(edges[key]) for key in EDGE_KEYS)
    path_high = max(float(series.high[a + 1: j + 1].max()) if j > a else close_price, close_price)
    path_low = min(float(series.low[a + 1: j + 1].min()) if j > a else close_price, close_price)
    complete = int(series.missing[a:j].sum()) == 0
    return {
        "status": "scored",
        "close_price": close_price,
        "close_time": int(time[j]) + BASE_SECONDS,
        "inside68": p16 <= close_price <= p84,
        "inside95": p025 <= close_price <= p975,
        "path_complete": complete,
        "path_high": path_high,
        "path_low": path_low,
        "stayed68": (p16 <= path_low and path_high <= p84) if complete else None,
        "stayed95": (p025 <= path_low and path_high <= p975) if complete else None,
        "reason": None if complete else "path_hole",
    }


# --- coverage interval, verdict, gate ------------------------------------------------------------------------------


def coverage_interval(n_by_week: np.ndarray, hits_by_week: np.ndarray, *, draws: int = BOOT_DRAWS,
                      seed: int = BOOT_SEED) -> tuple[float, float] | None:
    """Week-block bootstrap 95% percentile interval of the coverage (hits / n); None below GATE_MIN_WEEKS weeks.

    The arrays hold one entry per UTC week with at least one scored row, in ascending week order (``tally``
    sorts them). Whole weeks are resampled with replacement: ``default_rng(seed).integers(0, w, (draws, w))``.
    """
    n = np.asarray(n_by_week, dtype=np.int64)
    hits = np.asarray(hits_by_week, dtype=np.int64)
    if n.shape != hits.shape or n.ndim != 1:
        raise ValueError("n_by_week and hits_by_week must be one-dimensional and of the same length")
    weeks = len(n)
    if weeks < GATE_MIN_WEEKS or int(n.sum()) <= 0 or (n <= 0).any():
        return None
    pick = np.random.default_rng(int(seed)).integers(0, weeks, size=(int(draws), weeks))
    coverage = hits[pick].sum(axis=1) / n[pick].sum(axis=1)
    lo, hi = np.percentile(coverage, [2.5, 97.5])
    return round(float(lo), 6), round(float(hi), 6)


def band_verdict(nominal: float, interval: tuple[float, float]) -> str:
    """``ok`` (no difference detected: the nominal rate is inside the interval), ``narrow`` or ``wide``."""
    lo, hi = float(interval[0]), float(interval[1])
    if hi < nominal:
        return "narrow"  # too few closes inside
    if lo > nominal:
        return "wide"
    return "ok"


def gate_met(n: int, weeks: int) -> bool:
    """A series is evaluated once, the first time it has GATE_MIN_SCORED scored rows from GATE_MIN_WEEKS weeks."""
    return int(n) >= GATE_MIN_SCORED and int(weeks) >= GATE_MIN_WEEKS


# --- tallies and the record check ----------------------------------------------------------------------------------


def _flag(value: Any) -> bool:
    return bool(value) if value is not None else False


def tally(rows: Iterable[Mapping[str, Any]], *, horizon: str) -> dict[str, Any]:
    """The counts of one series (one feed, model, horizon, lookback and market state). Never pooled.

    Each row has ``as_of``, ``status`` (pending, scored, unscorable) and, when scored, ``inside68``,
    ``inside95``, ``path_complete``, ``stayed68``, ``stayed95``. Intervals are week-block bootstraps
    (``coverage_interval``) over the scored rows' UTC weeks, sorted, so the row order never matters.
    """
    _check_horizon(horizon)
    rows = list(rows)
    scored = [row for row in rows if row["status"] == "scored"]
    complete = [row for row in scored if _flag(row.get("path_complete"))]
    by_week: dict[int, list[int]] = {}
    hours: dict[str, dict[str, int]] = {}
    for row in scored:
        as_of = int(row["as_of"])
        week = by_week.setdefault(week_of(as_of), [0, 0, 0])
        week[0] += 1
        week[1] += _flag(row.get("inside68"))
        week[2] += _flag(row.get("inside95"))
        hour = hours.setdefault(f"{as_of % DAY // 3600:02d}", {"n": 0, "inside68": 0, "inside95": 0})
        hour["n"] += 1
        hour["inside68"] += _flag(row.get("inside68"))
        hour["inside95"] += _flag(row.get("inside95"))
    ordered = [by_week[week] for week in sorted(by_week)]
    n_by_week = np.array([item[0] for item in ordered], dtype=np.int64)
    intervals = {}
    for band, column in (("68", 1), ("95", 2)):
        found = coverage_interval(n_by_week, np.array([item[column] for item in ordered], dtype=np.int64))
        intervals[band] = None if found is None else [found[0], found[1]]
    return {
        "rows": len(rows),
        "n": len(scored),
        "pending": sum(1 for row in rows if row["status"] == "pending"),
        "unscorable": sum(1 for row in rows if row["status"] == "unscorable"),
        "inside68": sum(_flag(row.get("inside68")) for row in scored),
        "inside95": sum(_flag(row.get("inside95")) for row in scored),
        "n_path": len(complete),
        "stayed68": sum(_flag(row.get("stayed68")) for row in complete),
        "stayed95": sum(_flag(row.get("stayed95")) for row in complete),
        "since": min((int(row["as_of"]) for row in rows), default=None),
        "last": max((int(row["as_of"]) for row in scored), default=None),
        "weeks": len(by_week),
        "interval68": intervals["68"],
        "interval95": intervals["95"],
        "by_origin_hour": {hour: hours[hour] for hour in sorted(hours)},
    }


def _count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _counts_hold(item: Mapping[str, Any]) -> bool:
    keys = ("n", "inside68", "inside95", "n_path", "stayed68", "stayed95")
    if not all(_count(item.get(key)) for key in keys):
        return False
    n, i68, i95 = item["n"], item["inside68"], item["inside95"]
    n_path, s68, s95 = item["n_path"], item["stayed68"], item["stayed95"]
    return i68 <= i95 <= n and s68 <= s95 <= n_path <= n and s68 <= i68 and s95 <= i95


def _interval_holds(value: Any) -> bool:
    if value is None:
        return True
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return False
    if not all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in value):
        return False
    return 0.0 <= value[0] <= value[1] <= 1.0


def _series_holds(item: Any) -> bool:
    if not isinstance(item, Mapping) or not isinstance(item.get("available"), bool):
        return False
    if not item["available"]:
        return isinstance(item.get("reason"), str) and bool(item["reason"])
    if not _counts_hold(item) or not _interval_holds(item.get("interval68")) or not _interval_holds(item.get("interval95")):
        return False
    explored = item.get("explored")
    if explored is not None:
        if not isinstance(explored, Mapping) or not all(_count(explored.get(k)) for k in ("n", "inside68", "inside95")):
            return False
        if not explored["inside68"] <= explored["inside95"] <= explored["n"] <= item["n"]:
            return False
    return True


def check_record(body: Any, *, feed: tuple[str, str], calendar: str) -> str | None:
    """None when a back-test record body is acceptable for this feed and model; else the reason.

    ``invalid_record`` (wrong kind, version or shape, or counts that cannot be), ``other_feed`` (another source,
    symbol or timeframe) or ``other_model`` (another model version or calendar).
    """
    if not isinstance(body, Mapping) or body.get("kind") != RECORD_KIND or body.get("version") != RECORD_VERSION:
        return "invalid_record"
    record_feed = body.get("feed")
    if not isinstance(record_feed, Mapping):
        return "invalid_record"
    wanted = {"source": str(feed[0]), "symbol": str(feed[1]), "timeframe": BASE_TF}
    if any(record_feed.get(key) != value for key, value in wanted.items()):
        return "other_feed"
    if body.get("model_version") != MODEL_VERSION or body.get("calendar") != calendar:
        return "other_model"
    series = body.get("series")
    if not isinstance(series, Mapping):
        return "invalid_record"
    for horizon in HORIZONS:
        by_lookback = series.get(horizon)
        if not isinstance(by_lookback, Mapping):
            return "invalid_record"
        for lookback in LOOKBACK_DAYS:
            by_state = by_lookback.get(lookback)
            if not isinstance(by_state, Mapping):
                return "invalid_record"
            for state in STATES:
                if not _series_holds(by_state.get(state)):
                    return "invalid_record"
    return None
