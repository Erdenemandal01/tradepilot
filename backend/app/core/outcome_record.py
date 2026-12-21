"""The honest record of the journal's simulated outcomes: measures shown beside the cards' own numbers.

Pure calculation (no I/O, no clock). Times are UTC Unix seconds. Everything here is additive: the
journal's stored outcomes, ``simulate.summarize`` and the cards' figures keep their meaning; the caller
gives one origin's (and one filter's) rows at a time, so origins are never blended.

- **Closed row**: state in ``simulate.CLOSED_STATES`` and a finite ``net_r``. A closed-state row
  without a finite net R is left out of every measure here (its block's ``n_closed`` then differs from
  the cards' count, which the page refuses to show as a number).
- **Break-even win rate** (``break_even``, rule ``net_r_v1``): with n closed rows, w wins, l losses and
  e breakevens (the simulator's grades), W the mean net R of the wins, L the mean of -net R of the
  losses, B the mean net R of the breakevens (0 without any) and b = e / n,
  p* = ((1 - b) L - b B) / (W + L). Then mean net R = (W + L)(w / n - p*): the win rate is above p*
  exactly when the mean net R is above 0. None with a reason when nothing closed, no win or no loss.
- **Mean net R with a UTC-day block bootstrap 95% interval** (``day_block_interval``): the C0 path of
  ``quality.day_cluster_bootstrap`` (S1's frozen evaluation), its own constants: days of
  ``signal_time`` sorted, one draw ``default_rng(SEED).integers(0, days, size=(RESAMPLES, days))``,
  percentiles at ``(1 - CONFIDENCE) / 2 * 100`` and its complement. Approximate (few days, days not
  independent) and not a pre-registered test; given only from ``MIN_DAYS`` distinct UTC days.
- **Runs, known at decision time** (``run_keys``, rule ``known_at_decision_v1``): a row's
  predecessor is the journal row of the same rules version with the largest (signal_time, id) below
  its own among the rows known when it was decided (decided_at, else signal_time, at most its own).
  It continues the predecessor's run when the side is the same and its signal_time is at most the
  predecessor's expiry plus one more validity (``filters._decide``'s run test). A key never changes
  when later rows arrive.
- **One position at a time** (``one_at_a_time``, rule ``journal_outcomes_v1``): the journal's own
  outcomes (the cards' trades) in (signal_time, id) order; a row is taken when the slot is free at its
  signal_time (a row exactly at the release is taken), else skipped; a taken row that is still open,
  pending, uncertain without proof, or closed without its exit time holds the slot, and every later
  row is not judged.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

import numpy as np
import pandas as pd

from backend.app.core import serial_positions as sp
from backend.app.core import simulate as sim

RESAMPLES = 10_000
SEED = 20261210
CONFIDENCE = 0.95
MIN_DAYS = 10  # distinct UTC days with a closed row before an interval is given
DAY_SECONDS = 86_400
EVEN_TOL = 1e-12  # |win rate - break-even win rate| up to this is "equal"
RUN_RULE = "known_at_decision_v1"
ONE_AT_A_TIME_RULE = "journal_outcomes_v1"
BREAK_EVEN_RULE = "net_r_v1"
INTERVAL_METHOD = "utc_day_block_bootstrap"

# Why a value is not given
NO_CLOSED = "no_closed"
NO_WIN = "no_win"
NO_LOSS = "no_loss"
TOO_FEW_DAYS = "too_few_days"

# Where the win rate stands against the break-even win rate
ABOVE = "above"
BELOW = "below"
EQUAL = "equal"

_BAR_COLUMNS = ("time", "open", "high", "low", "close")


def _finite(value: Any) -> float | None:
    """A finite float, or None (None, bool, text, NaN and infinities are not numbers here)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _whole(value: Any, name: str, least: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)) or int(value) < least:
        raise ValueError(f"{name} must be an integer of at least {least}, got {value!r}")
    return int(value)


def _is_closed(result: sim.SimResult) -> bool:
    return result.state in sim.CLOSED_STATES and _finite(result.net_r) is not None


def _points(closed: Iterable[sim.SimResult]) -> list[tuple[int, float]]:
    return [(int(r.signal_time), float(r.net_r)) for r in closed]  # type: ignore[arg-type]


def _ids(closed: Iterable[sim.SimResult]) -> list[str]:
    ids = []
    for r in closed:
        if r.signal_id is None:
            raise ValueError("a closed row needs its signal_id to be counted in a run")
        ids.append(str(r.signal_id))
    return ids


# --- break-even win rate ---------------------------------------------------------------------------


def break_even(results: Iterable[sim.SimResult]) -> dict[str, Any]:
    """The break-even win rate of the closed rows from their net R (after cost), beside their win rate.

    ``avg_loss_r`` is positive. Unknown values are None; ``reason`` says why p* is not given
    (``no_closed``, ``no_win``, ``no_loss``)."""
    closed = [r for r in results if _is_closed(r)]
    wins = [float(r.net_r) for r in closed if r.state == sim.WIN]  # type: ignore[arg-type]
    losses = [-float(r.net_r) for r in closed if r.state == sim.LOSS]  # type: ignore[arg-type]
    evens = [float(r.net_r) for r in closed if r.state == sim.BREAKEVEN]  # type: ignore[arg-type]
    n, w, l, e = len(closed), len(wins), len(losses), len(evens)
    avg_win = math.fsum(wins) / w if w else None
    avg_loss = math.fsum(losses) / l if l else None
    avg_even = math.fsum(evens) / e if e else None
    win_rate = w / n if n else None
    reason = NO_CLOSED if n == 0 else NO_WIN if w == 0 else NO_LOSS if l == 0 else None
    p_star: float | None = None
    position: str | None = None
    if reason is None:
        assert avg_win is not None and avg_loss is not None and win_rate is not None
        spread = avg_win + avg_loss
        if not spread > 0:
            raise ValueError("wins and losses must be graded by net R (simulate.grade): mean win + mean loss is not positive")
        share = e / n
        p_star = ((1.0 - share) * avg_loss - share * (avg_even if avg_even is not None else 0.0)) / spread
        gap = win_rate - p_star
        position = ABOVE if gap > EVEN_TOL else BELOW if gap < -EVEN_TOL else EQUAL
    return {
        "n_closed": n,
        "win": w,
        "loss": l,
        "breakeven": e,
        "avg_win_r": avg_win,
        "avg_loss_r": avg_loss,
        "avg_breakeven_r": avg_even,
        "win_rate": win_rate,
        "break_even_win_rate": p_star,
        "position": position,
        "reason": reason,
    }


# --- mean net R with a UTC-day block bootstrap interval ------------------------------------------------


def day_block_interval(
    points: Iterable[tuple[int, float]], *, resamples: int = RESAMPLES, seed: int = SEED, min_days: int = MIN_DAYS
) -> dict[str, Any]:
    """Mean net R of ``(signal_time, net_r)`` points with a percentile 95% interval over resampled UTC days.

    Bit-identical to ``quality.day_cluster_bootstrap(...)["c0"]`` on the same points. ``lo`` and ``hi``
    are None with reason ``too_few_days`` below ``min_days`` days, everything None (``no_closed``) without
    points. A non-finite R raises ValueError; plain Python numbers out, never NaN."""
    resamples = _whole(resamples, "resamples", 1)
    seed = _whole(seed, "seed", 0)
    min_days = _whole(min_days, "min_days", 1)
    by_day: dict[int, list[float]] = {}
    for signal_time, net_r in points:
        value = _finite(net_r)
        if value is None:
            raise ValueError(f"net R must be a finite number, got {net_r!r}")
        by_day.setdefault(int(signal_time) // DAY_SECONDS, []).append(value)
    days = sorted(by_day)
    n = sum(len(values) for values in by_day.values())
    if n == 0:
        return {"mean": None, "lo": None, "hi": None, "n": 0, "days": 0, "reason": NO_CLOSED}
    mean = math.fsum(value for day in days for value in by_day[day]) / n
    out: dict[str, Any] = {"mean": float(mean), "lo": None, "hi": None, "n": int(n), "days": len(days), "reason": None}
    if len(days) < min_days:
        out["reason"] = TOO_FEW_DAYS
        return out
    sums = np.array([math.fsum(by_day[day]) for day in days], dtype=float)
    counts = np.array([len(by_day[day]) for day in days], dtype=float)
    tail = (1.0 - CONFIDENCE) / 2 * 100.0  # exactly as quality._interval (2.500000000000002)
    pick = np.random.default_rng(seed).integers(0, len(days), size=(resamples, len(days)))
    means = sums[pick].sum(axis=1) / counts[pick].sum(axis=1)
    lo, hi = np.percentile(means[np.isfinite(means)], [tail, 100.0 - tail])
    out["lo"], out["hi"] = float(lo), float(hi)
    return out


# --- runs known at decision time -------------------------------------------------------------------


@dataclass(frozen=True)
class RunRow:
    """What the run rule reads of one journal row (any origin)."""

    id: str
    rules_version: int
    side: str
    signal_time: int
    expires_at: int
    decided_at: float | None


def _known_at(row: RunRow) -> float:
    decided = _finite(row.decided_at)
    return decided if decided is not None else float(row.signal_time)


def _position(items: list[tuple[int, str]], value: tuple[int, str]) -> int:
    """The first index whose item is not below ``value`` (a hand-written binary search; core/ imports no bisect)."""
    lo, hi = 0, len(items)
    while lo < hi:
        mid = (lo + hi) // 2
        if items[mid] < value:
            lo = mid + 1
        else:
            hi = mid
    return lo


def _insert_sorted(items: list[tuple[int, str]], value: tuple[int, str]) -> None:
    items.insert(_position(items, value), value)


def _index_of(items: list[tuple[int, str]], value: tuple[int, str]) -> int:
    at = _position(items, value)
    if at >= len(items) or items[at] != value:
        raise ValueError(f"{value!r} is not in the list")
    return at


def run_keys(rows: Iterable[RunRow]) -> dict[str, str]:
    """The run key of every row: the id of its run's first row. Pass the feed's whole journal (all origins,
    all times, all rules versions); a duplicate id raises ValueError.

    Rows are walked by the time they became known (decided_at, else signal_time); a group sharing one
    time (a replay batch) is put in the per-rules-version order first, then resolved in (signal_time, id)
    order, so its rows see each other and nothing known later."""
    table = list(rows)
    by_id: dict[str, RunRow] = {}
    for row in table:
        if row.id in by_id:
            raise ValueError(f"duplicate row id {row.id!r}")
        by_id[row.id] = row
    order = sorted(table, key=lambda r: (_known_at(r), int(r.signal_time), r.id))
    lists: dict[int, list[tuple[int, str]]] = {}
    keys: dict[str, str] = {}
    first = 0
    while first < len(order):
        known = _known_at(order[first])
        end = first
        while end < len(order) and _known_at(order[end]) == known:
            end += 1
        group = order[first:end]  # already in (signal_time, id) order
        for row in group:
            _insert_sorted(lists.setdefault(int(row.rules_version), []), (int(row.signal_time), row.id))
        for row in group:
            ordered = lists[int(row.rules_version)]
            at = _index_of(ordered, (int(row.signal_time), row.id))
            key = row.id
            if at > 0:
                previous = by_id[ordered[at - 1][1]]
                validity = int(previous.expires_at) - int(previous.signal_time)
                if previous.side == row.side and int(row.signal_time) <= int(previous.expires_at) + validity:
                    key = keys[previous.id]
            keys[row.id] = key
        first = end
    return keys


def run_counts(closed_ids: Iterable[str], keys: Mapping[str, str]) -> dict[str, Any]:
    """Runs among a block's closed rows: distinct keys, closed rows, the most closed rows sharing one key."""
    sizes: dict[str, int] = {}
    closed = 0
    for row_id in closed_ids:
        if row_id not in keys:
            raise ValueError(f"row {row_id!r} has no run key: pass the whole journal to run_keys")
        key = keys[row_id]
        sizes[key] = sizes.get(key, 0) + 1
        closed += 1
    return {"runs": len(sizes), "closed": closed, "largest": max(sizes.values()) if sizes else None}


# --- one position at a time ---------------------------------------------------------------------------


def _bar_frame(bars: pd.DataFrame | None) -> pd.DataFrame:
    if bars is None:
        return pd.DataFrame({name: pd.Series(dtype="float64") for name in _BAR_COLUMNS})
    return bars


def release_at(signal: sim.SimSignal, result: sim.SimResult, bars: pd.DataFrame | None) -> int | None:
    """When a taken row frees the slot, or None while it still holds it.

    tp / sl: the close of the exit's M15 candle (as ``serial_positions``); a time exit: its exit time
    (already a close); a closed row without its exit time: held; no_entry: the expiry; uncertain:
    ``serial_positions.uncertain_release`` on ``bars`` (M15, columns time, open, high, low, close), held
    until they prove it free; open, pending_entry (and any other state): held."""
    if result.state in sim.CLOSED_STATES:
        exit_time = _finite(result.exit_time)
        if exit_time is None:
            return None
        if result.exit_reason == sim.EXIT_TIME:
            return int(exit_time)
        return (int(exit_time) // sim.BAR_SECONDS + 1) * sim.BAR_SECONDS
    if result.state == sim.NO_ENTRY:
        return int(signal.expires_at)
    if result.state == sim.UNCERTAIN:
        release = sp.uncertain_release(signal, result, _bar_frame(bars))
        return None if release is None else int(release)
    return None


def one_at_a_time(items: Sequence[tuple[sim.SimSignal, sim.SimResult]], bars: pd.DataFrame | None) -> dict[str, Any]:
    """One position at a time over a block's rows (one origin, the period, the side filter).

    taken + skipped + not_judged = the block's rows. A position opened before the block's first row is
    not considered; only exits before a row's signal_time decide whether it is taken."""
    ordered = sorted(items, key=lambda pair: (int(pair[0].signal_time), pair[0].signal_id or ""))
    free_at: float = -math.inf
    held: tuple[sim.SimSignal, sim.SimResult] | None = None
    taken: list[sim.SimResult] = []
    skipped = not_judged = 0
    for signal, result in ordered:
        if held is not None:
            not_judged += 1
        elif signal.signal_time < free_at:
            skipped += 1
        else:
            taken.append(result)
            release = release_at(signal, result, bars)
            if release is None:
                held = (signal, result)
            else:
                free_at = release
    held_by = None
    if held is not None:
        held_id = held[0].signal_id if held[0].signal_id is not None else held[1].signal_id
        held_by = {"id": held_id, "state": held[1].state, "signal_time": int(held[0].signal_time)}
    return {
        "taken": len(taken),
        "skipped": skipped,
        "not_judged": not_judged,
        "held_by": held_by,
        "stats": sim.summarize(taken).to_dict(),
        "mean_net_r": day_block_interval(_points(r for r in taken if _is_closed(r))),
    }


# --- blocks -------------------------------------------------------------------------------------------


def side_block(results: Iterable[sim.SimResult], keys: Mapping[str, str]) -> dict[str, Any]:
    """The cards' counts of ``results`` (``simulate.summarize``, in the order given) with the extra measures."""
    rows = list(results)
    closed = [r for r in rows if _is_closed(r)]
    return {
        "stats": sim.summarize(rows).to_dict(),
        "break_even": break_even(rows),
        "mean_net_r": day_block_interval(_points(closed)),
        "runs": run_counts(_ids(closed), keys),
    }


def origin_block(
    items: Sequence[tuple[sim.SimSignal, sim.SimResult]], keys: Mapping[str, str], bars: pd.DataFrame | None
) -> dict[str, Any]:
    """``side_block`` of one origin's rows plus the one-position-at-a-time result."""
    pairs = list(items)
    return {**side_block([result for _, result in pairs], keys), "one_at_a_time": one_at_a_time(pairs, bars)}


def method() -> dict[str, Any]:
    """The rules and constants the measures were made with (the answer's ``method``)."""
    return {
        "interval": INTERVAL_METHOD,
        "confidence": CONFIDENCE,
        "resamples": RESAMPLES,
        "seed": SEED,
        "min_days": MIN_DAYS,
        "run_rule": RUN_RULE,
        "one_at_a_time_rule": ONE_AT_A_TIME_RULE,
        "break_even_rule": BREAK_EVEN_RULE,
    }
