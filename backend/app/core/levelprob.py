"""Level-hit probabilities: how often the price reached a level within 30 min, 1 h or 4 h.

What it answers: at a computation time ``t`` (the close of an M15 candle) there
is a level above the price and one below it (``core.structure.levels_at``).
How often, in the past, did the price reach a level that far away within the
next 30 minutes, hour or four hours? The upper and the lower level are judged
separately: both can be reached in one window, or neither, so the two numbers
are never forced to add up to 100%.

Every number here can be checked by hand:

- Distance ``x`` = |level - price| / ATR14(M15) as of the last closed M15
  candle. It is put into one of the bins ``BIN_EDGES`` (a bin holds
  ``lo <= x < hi``; the last bin has no upper end).
- Label (``hit``): the M1 candles that OPENED in ``[t, t + window)``. The upper
  level is hit when any of their highs is at or above it, the lower level when
  any low is at or below it. When a minute of that window is missing (or a
  candle is still forming) the example is excluded: nothing is guessed.
  ``first_reach`` applies the same rule to the closed minutes of a window so
  far: the server shows a side reached inside its window as decided.
- Model (``fit``): per window and bin, the Laplace-smoothed frequency
  ``(hits + 1) / (n + 2)`` with its count ``n``. The two sides are pooled,
  unless in some bin where each side has at least ``MIN_BIN_N`` examples the
  difference of the two hit rates reaches ``SPLIT_Z`` standard errors (the
  data clearly differ); then that window keeps a model per side. The
  standard error is clustered by UTC day (``CLUSTER_S``): neighbouring
  examples share most of their window, so treating them as independent
  would inflate z (the naive two-proportion z is kept beside it, for the
  record only). The model says which (``"sides": "pooled" | "split"``) and
  keeps the test (``side_test``). Every walk-forward fold makes the same
  choice on its own training set (``split_folds``).
- Record (``walk_forward``): an expanding training set and monthly test
  folds in time order. Between the end of the training set and the start of
  the test month there is a purge gap of at least the window, so no training
  label overlaps the test month. Brier score of the model, Brier score of
  climatology (the training base rate), Brier skill score, a reliability
  table and the number of test examples, per window.
  ``walk_forward_predictions`` lists the same test rows with their
  probabilities (one fold maker serves both), for slicing the record.
- Display rule (frozen before any test result was seen): a (window, bin)
  probability is shown only when that bin has at least ``MIN_BIN_N`` training
  examples AND the window's walk-forward Brier skill is at least
  ``MIN_SKILL``. Otherwise the probability is None with the reason
  ``"insufficient"`` (the page says «Магадлал тооцоход өгөгдөл хүрэлцээгүй»).

No AI confidence is used anywhere. Nothing here reads a clock, a file or the
network: same examples, same numbers.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

import numpy as np
import pandas as pd

from backend.app.core import sessions

MODEL_VERSION = 2  # 2: day-clustered side test; examples under LEVEL_RULE (version 1 files are refused)
# What a level and an example are (train_levelprob builds the examples, the server its targets, by this rule;
# the server refuses a model file stored under another one):
# - levels: core.structure.levels_at on M15 swings (k = 2) and zones, with only untaken swings (a swing that a
#   closed candle reached after its confirmation is no level);
# - examples: only windows that spot gold is open through (``window_open``: the assumed hours of core.sessions).
LEVEL_RULE = "untaken-swings+open-market-windows/1"
WINDOWS: dict[str, int] = {"30m": 1800, "1h": 3600, "4h": 14400}
BIN_EDGES: tuple[float, ...] = (0.0, 0.25, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, math.inf)
BIN_COUNT = len(BIN_EDGES) - 1
SIDES: tuple[str, str] = ("up", "down")
UP, DOWN = SIDES

MIN_BIN_N = 200  # training examples a bin needs before its probability is shown
MIN_SKILL = 0.0  # the window's walk-forward Brier skill must be at least this
SPLIT_Z = 4.0  # |z| that counts as "the sides clearly differ" (two-sided p ~ 6e-5, below 0.001 / 8 bins)
CLUSTER_S = 86400  # the side test's standard error treats one UTC day of examples as one cluster
MIN_TRAIN_DAYS = 45  # the first test month starts at least this long after the first example
RELIABILITY_BINS = 10
MINUTE = 60
# When the live record (backend/app/analysis.py, data/level_predictions.db) may be read, fixed on 2026-12-07 before
# any live row existed: per window, settled rows with a shown probability in at least LIVE_MIN_WEEKS different UTC
# weeks (Monday-based, by window start) AND at least LIVE_MIN_SCORED such rows. It confirms the model in that window only when the lower end of
# the live skill's 95% interval (whole weeks resampled, LIVE_DRAWS draws, seed LIVE_SEED) is above 0. Before that,
# no conclusion. Neighbouring rows overlap (a 4 h window spans 16 sets, two sides each), hence the week blocks.
LIVE_MIN_WEEKS = 8
LIVE_MIN_SCORED = 2000
LIVE_DRAWS = 2000
LIVE_SEED = 0

INSUFFICIENT = "insufficient"
EXAMPLE_COLUMNS: tuple[str, ...] = ("t", "window", "side", "x", "hit")


# --- market hours ---------------------------------------------------------------


def window_open(start: int, window_s: int) -> bool:
    """Whether spot gold (the assumed broker hours, ``core.sessions.is_open``) is open for every minute of
    ``[start, start + window_s)``. Binance trades around the clock; the owner trades MT5, so the model is
    fitted, tested and shown only for windows the market is open through."""
    return all(sessions.is_open(minute) for minute in range(int(start), int(start) + int(window_s), MINUTE))


def open_windows(times: np.ndarray, window_s: int) -> np.ndarray:
    """``window_open`` for many starts at once (whole minutes), from one pass over the minutes they span."""
    t = np.asarray(times, dtype="int64")
    if t.size == 0:
        return np.zeros(0, dtype=bool)
    first = int(t.min()) // MINUTE * MINUTE
    minutes = np.arange(first, int(t.max()) + int(window_s) + MINUTE, MINUTE, dtype="int64")
    closed = np.fromiter((not sessions.is_open(int(m)) for m in minutes), dtype=bool, count=minutes.size)
    closed_before = np.concatenate([[0], np.cumsum(closed, dtype="int64")])  # closed minutes in [first, m)
    lo = (t - first) // MINUTE
    hi = (t + int(window_s) - first + MINUTE - 1) // MINUTE
    return (closed_before[hi] - closed_before[lo]) == 0


# --- labels ------------------------------------------------------------------


def _window_seconds(window_s: int) -> int:
    if isinstance(window_s, bool) or int(window_s) != window_s or window_s <= 0:
        raise ValueError(f"window_s must be a positive whole number of seconds, got {window_s!r}")
    return int(window_s)


def _level(value: float | None, name: str) -> float | None:
    if value is None:
        return None
    value = float(value)
    if not math.isfinite(value):
        raise ValueError(f"{name} must be a finite price or None, got {value!r}")
    return value


def expected_minutes(t: int, window_s: int) -> int:
    """How many minute-aligned open times lie in ``[t, t + window_s)``."""
    first = -(-int(t) // MINUTE) * MINUTE
    return max(0, -(-(int(t) + int(window_s) - first) // MINUTE))


def hit(
    m1: pd.DataFrame, t: int, window_s: int, upper: float | None, lower: float | None
) -> tuple[bool | None, bool | None]:
    """Was the upper / lower level reached by an M1 candle that opened in ``[t, t + window_s)``?

    ``hit_up`` is True when any high there is at or above ``upper``,
    ``hit_down`` when any low is at or below ``lower``. A side is None when
    its level is None. Both are None when the window is not complete: a minute
    is missing, a candle there is still forming (``closed`` False) or is not
    minute-aligned. Such an example is excluded, never guessed.
    """
    window_s = _window_seconds(window_s)
    t = int(t)
    upper, lower = _level(upper, "upper"), _level(lower, "lower")
    times = m1["time"].to_numpy(dtype="int64")
    inside = (times >= t) & (times < t + window_s)
    found = times[inside]
    expected = expected_minutes(t, window_s)
    complete = (
        expected > 0
        and bool((found % MINUTE == 0).all())
        and np.unique(found).size == expected
        and ("closed" not in m1.columns or bool(m1["closed"].to_numpy(dtype=bool)[inside].all()))
    )
    if not complete:
        return None, None
    hit_up = None if upper is None else bool((m1["high"].to_numpy(dtype=float)[inside] >= upper).any())
    hit_down = None if lower is None else bool((m1["low"].to_numpy(dtype=float)[inside] <= lower).any())
    return hit_up, hit_down


def first_reach(
    m1: pd.DataFrame, t: int, window_s: int, upper: float | None, lower: float | None
) -> tuple[int | None, int | None]:
    """When the upper / lower level was first reached in ``[t, t + window_s)``, on the minutes there are so far.

    ``hit``'s rule applied to the closed M1 candles that opened in the window up to now: the open time of
    the first one whose high is at or above ``upper`` (low at or below ``lower``), else None. A window still
    running, or one with a missing minute, can already be decided for a side that was reached (``hit``
    would give True once the window is complete); a side not reached yet is None: undecided, never a miss.
    A candle still forming (``closed`` False) is left out.
    """
    window_s = _window_seconds(window_s)
    t = int(t)
    upper, lower = _level(upper, "upper"), _level(lower, "lower")
    times = m1["time"].to_numpy(dtype="int64")
    inside = (times >= t) & (times < t + window_s)
    if "closed" in m1.columns:
        inside &= m1["closed"].to_numpy(dtype=bool)

    def first(reached: np.ndarray) -> int | None:
        found = times[inside & reached]
        return int(found.min()) if found.size else None

    up = None if upper is None else first(m1["high"].to_numpy(dtype=float) >= upper)
    down = None if lower is None else first(m1["low"].to_numpy(dtype=float) <= lower)
    return up, down


@dataclass(frozen=True)
class MinuteBars:
    """M1 candles as sorted arrays, for labelling many examples at once (``hit_many``)."""

    time: np.ndarray  # int64 open times, strictly increasing, minute-aligned
    high: np.ndarray
    low: np.ndarray
    forming: np.ndarray  # int64 running count of not-closed candles, length len(time) + 1


def minute_bars(m1: pd.DataFrame) -> MinuteBars:
    """Check M1 candles once (strictly increasing, minute-aligned) and keep them as arrays."""
    times = m1["time"].to_numpy(dtype="int64")
    if times.size and ((times % MINUTE != 0).any() or (np.diff(times) <= 0).any()):
        raise ValueError("M1 candle times must be minute-aligned and strictly increasing")
    closed = m1["closed"].to_numpy(dtype=bool) if "closed" in m1.columns else np.ones(times.size, dtype=bool)
    forming = np.concatenate([[0], np.cumsum(~closed)]).astype("int64")
    return MinuteBars(times, m1["high"].to_numpy(dtype=float), m1["low"].to_numpy(dtype=float), forming)


def hit_many(
    m1: pd.DataFrame | MinuteBars,
    times: Iterable[int],
    window_s: int,
    uppers: Iterable[float | None],
    lowers: Iterable[float | None],
) -> tuple[pd.arrays.BooleanArray, pd.arrays.BooleanArray]:
    """``hit`` for many computation times at once; <NA> where ``hit`` gives None.

    Same rule, same answers (the tests compare them), in O(total window
    length) instead of one scan of the M1 table per example. A missing level
    is None or NaN.
    """
    window_s = _window_seconds(window_s)
    bars = m1 if isinstance(m1, MinuteBars) else minute_bars(m1)
    ts = np.asarray(list(times) if not isinstance(times, np.ndarray) else times, dtype="int64")
    ups = np.asarray([np.nan if v is None else v for v in uppers], dtype=float)
    downs = np.asarray([np.nan if v is None else v for v in lowers], dtype=float)
    if not (ts.size == ups.size == downs.size):
        raise ValueError("times, uppers and lowers must have the same length")
    if np.isinf(ups).any() or np.isinf(downs).any():
        raise ValueError("levels must be finite prices or None")
    count = ts.size
    if count == 0:
        empty = pd.array([], dtype="boolean")
        return empty, empty.copy()
    start = np.searchsorted(bars.time, ts, side="left")
    end = np.searchsorted(bars.time, ts + window_s, side="left")
    first = -(-ts // MINUTE) * MINUTE
    expected = np.maximum(0, -(-(ts + window_s - first) // MINUTE))
    complete = (end - start == expected) & (expected > 0) & (bars.forming[end] == bars.forming[start])
    # Range max / min over [start, end) for every example with one reduceat call;
    # a sentinel keeps every index inside the array. Rows that are not complete are masked below.
    high = np.append(bars.high, -np.inf)
    low = np.append(bars.low, np.inf)
    pairs = np.empty(2 * count, dtype="int64")
    pairs[0::2], pairs[1::2] = start, end
    top = np.maximum.reduceat(high, pairs)[0::2]
    bottom = np.minimum.reduceat(low, pairs)[0::2]
    hit_up = pd.array(top >= ups, dtype="boolean")
    hit_down = pd.array(bottom <= downs, dtype="boolean")
    hit_up[~complete | np.isnan(ups)] = pd.NA
    hit_down[~complete | np.isnan(downs)] = pd.NA
    return hit_up, hit_down


# --- distances and bins --------------------------------------------------------


def distance_x(level: float, price: float, atr: float) -> float | None:
    """|level - price| / ATR; None when the ATR is not a positive number."""
    if atr is None or not math.isfinite(atr) or atr <= 0:
        return None
    return abs(float(level) - float(price)) / float(atr)


def bin_index(x: float | None) -> int | None:
    """Bin of ``x`` (``lo <= x < hi``); None for a missing, negative or infinite distance."""
    if x is None:
        return None
    x = float(x)
    if not math.isfinite(x) or x < 0:
        return None
    return int(np.searchsorted(BIN_EDGES, x, side="right")) - 1


def _bin_indexes(xs: np.ndarray) -> np.ndarray:
    return np.searchsorted(BIN_EDGES, xs, side="right").astype("int64") - 1


def bin_edges() -> list[dict[str, float | None]]:
    """The bins as stored in the model file; ``hi`` None means no upper end."""
    return [
        {"lo": float(BIN_EDGES[i]), "hi": None if math.isinf(BIN_EDGES[i + 1]) else float(BIN_EDGES[i + 1])}
        for i in range(BIN_COUNT)
    ]


def bin_label(index: int) -> str:
    lo, hi = BIN_EDGES[index], BIN_EDGES[index + 1]
    return f"{lo:g}+ ATR" if math.isinf(hi) else f"{lo:g}-{hi:g} ATR"


# --- examples ----------------------------------------------------------------


def examples_frame(examples: Iterable[tuple[Any, ...]] | pd.DataFrame) -> pd.DataFrame:
    """Examples ``(t, window, side, x, hit)`` as a checked frame in time order, with their bin.

    An example whose ``hit`` is None (an incomplete window) is not an example
    and is dropped. Anything else that is malformed raises ValueError.
    """
    if isinstance(examples, pd.DataFrame):
        missing = [c for c in EXAMPLE_COLUMNS if c not in examples.columns]
        if missing:
            raise ValueError(f"examples are missing columns: {', '.join(missing)}")
        frame = examples.loc[:, list(EXAMPLE_COLUMNS)].copy()
    else:
        frame = pd.DataFrame([tuple(row) for row in examples], columns=list(EXAMPLE_COLUMNS))
    frame = frame[frame["hit"].notna()].reset_index(drop=True)
    if frame.empty:
        frame = frame.astype({"t": "int64", "x": float})
        frame["hit"] = frame["hit"].astype(bool)
        frame["bin"] = pd.Series(dtype="int64")
        return frame
    if not frame["window"].isin(list(WINDOWS)).all():
        raise ValueError(f"window must be one of {', '.join(WINDOWS)}")
    if not frame["side"].isin(list(SIDES)).all():
        raise ValueError("side must be 'up' or 'down'")
    xs = pd.to_numeric(frame["x"], errors="coerce").to_numpy(dtype=float)
    if not np.isfinite(xs).all() or (xs < 0).any():
        raise ValueError("x must be a finite distance of at least 0")
    times = pd.to_numeric(frame["t"], errors="coerce").to_numpy(dtype=float)
    if not np.isfinite(times).all() or (times % 1 != 0).any():
        raise ValueError("t must be whole UTC Unix seconds")
    labels = frame["hit"].to_numpy()
    if not all(isinstance(v, (bool, np.bool_)) or v in (0, 1) for v in labels):
        raise ValueError("hit must be True, False or None")
    frame["t"] = times.astype("int64")
    frame["x"] = xs
    frame["hit"] = labels.astype(bool)
    frame["bin"] = _bin_indexes(xs)
    return frame.sort_values("t", kind="stable").reset_index(drop=True)


# --- fit ---------------------------------------------------------------------


def _laplace(hits: np.ndarray, n: np.ndarray) -> np.ndarray:
    return (np.asarray(hits, dtype=float) + 1.0) / (np.asarray(n, dtype=float) + 2.0)


@dataclass(frozen=True)
class _Counts:
    n: np.ndarray  # per bin, sides pooled
    hits: np.ndarray
    n_side: np.ndarray  # shape (2, BIN_COUNT): up, down
    hits_side: np.ndarray


def _count(bins: np.ndarray, sides: np.ndarray, hits: np.ndarray) -> _Counts:
    """``sides`` is 0 for up, 1 for down."""
    keys = bins + BIN_COUNT * sides
    n_side = np.bincount(keys, minlength=2 * BIN_COUNT).reshape(2, BIN_COUNT)
    hits_side = np.bincount(keys, weights=hits.astype(float), minlength=2 * BIN_COUNT).reshape(2, BIN_COUNT)
    hits_side = np.rint(hits_side).astype("int64")
    return _Counts(n_side.sum(axis=0), hits_side.sum(axis=0), n_side, hits_side)


def _clustered_z(
    t: np.ndarray, sides: np.ndarray, hits: np.ndarray, rate_up: float, rate_down: float, n_up: int, n_down: int
) -> tuple[float | None, int]:
    """(rate_up - rate_down) / its standard error clustered by UTC day, and the number of clusters.

    The difference of two means is a linear statistic: each example adds
    ``(hit - its side's rate) / n_side`` (with a minus for the down side).
    Summed per day, the day totals are treated as independent (sandwich
    estimator with the G / (G - 1) small-sample factor). None with fewer than
    two days; 0 when the rates are equal; infinite when they differ without
    any spread (every example of each side alike).
    """
    up = sides == 0
    resid = hits.astype(float) - np.where(up, rate_up, rate_down)
    contrib = resid * np.where(up, 1.0 / n_up, -1.0 / n_down)
    _, cluster = np.unique(np.asarray(t, dtype="int64") // CLUSTER_S, return_inverse=True)
    totals = np.bincount(cluster, weights=contrib)
    count = int(totals.size)
    diff = rate_up - rate_down
    if count < 2:
        return None, count
    variance = float(totals @ totals) * count / (count - 1)
    if variance <= 0:
        return (0.0 if diff == 0 else math.copysign(math.inf, diff)), count
    return diff / math.sqrt(variance), count


def _side_test(
    counts: _Counts, t: np.ndarray, bins: np.ndarray, sides: np.ndarray, hits: np.ndarray
) -> tuple[list[dict[str, Any]], bool]:
    """Per bin: both sides' rates and z (day-clustered, see ``_clustered_z``); split when it is clearly not 0.

    ``z_naive`` is the plain two-proportion z (examples taken as independent),
    kept for the record; the choice uses ``z``.
    """
    rows, split = [], False
    for b in range(BIN_COUNT):
        n_up, n_down = int(counts.n_side[0, b]), int(counts.n_side[1, b])
        h_up, h_down = int(counts.hits_side[0, b]), int(counts.hits_side[1, b])
        z = naive = None
        clusters = 0
        if n_up and n_down:
            pooled = (h_up + h_down) / (n_up + n_down)
            spread = math.sqrt(pooled * (1 - pooled) * (1 / n_up + 1 / n_down))
            naive = 0.0 if spread == 0 else (h_up / n_up - h_down / n_down) / spread
            inside = bins == b
            z, clusters = _clustered_z(t[inside], sides[inside], hits[inside], h_up / n_up, h_down / n_down, n_up, n_down)
        tested = n_up >= MIN_BIN_N and n_down >= MIN_BIN_N
        differs = tested and z is not None and abs(z) >= SPLIT_Z
        split = split or differs
        rows.append(
            {
                **bin_edges()[b],
                "n_up": n_up,
                "n_down": n_down,
                "rate_up": h_up / n_up if n_up else None,
                "rate_down": h_down / n_down if n_down else None,
                "z": None if z is None else (z if math.isfinite(z) else math.copysign(1e9, z)),
                "z_naive": naive,
                "clusters": clusters,
                "tested": tested,
                "differs": differs,
            }
        )
    return rows, split


def _bin_rows(n: np.ndarray, hits: np.ndarray, may_show: bool) -> list[dict[str, Any]]:
    probs = _laplace(hits, n)
    return [
        {
            **edge,
            "n": int(n[b]),
            "hits": int(hits[b]),
            "prob": float(probs[b]),
            "shown": bool(may_show and n[b] >= MIN_BIN_N),
        }
        for b, edge in enumerate(bin_edges())
    ]


def _skill_ok(metrics: Mapping[str, Any] | None) -> bool:
    skill = None if metrics is None else metrics.get("skill")
    return skill is not None and math.isfinite(skill) and skill >= MIN_SKILL


def _window_model(
    window: str, t: np.ndarray, bins: np.ndarray, sides: np.ndarray, hits: np.ndarray, metrics: Mapping[str, Any] | None
) -> dict[str, Any]:
    counts = _count(bins, sides, hits)
    side_test, split = _side_test(counts, t, bins, sides, hits)
    may_show = _skill_ok(metrics)
    total, total_hits = int(counts.n.sum()), int(counts.hits.sum())
    return {
        "window_s": WINDOWS[window],
        "n": total,
        "hits": total_hits,
        "climatology": total_hits / total if total else None,
        "sides": "split" if split else "pooled",
        "side_test": side_test,
        # A pooled probability is never shown for a window whose sides clearly differ.
        "bins": _bin_rows(counts.n, counts.hits, may_show and not split),
        "by_side": (
            {side: _bin_rows(counts.n_side[i], counts.hits_side[i], may_show) for i, side in enumerate(SIDES)}
            if split
            else None
        ),
        "metrics": {k: v for k, v in metrics.items() if k != "reliability"} if metrics is not None else None,
        "reliability": list(metrics.get("reliability", [])) if metrics is not None else [],
    }


def _arrays(frame: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    return (
        frame["t"].to_numpy(dtype="int64"),
        frame["bin"].to_numpy(dtype="int64"),
        (frame["side"] == DOWN).to_numpy(dtype="int64"),
        frame["hit"].to_numpy(dtype=bool),
    )


def fit(
    examples: Iterable[tuple[Any, ...]] | pd.DataFrame, metrics: Mapping[str, Mapping[str, Any]] | None = None
) -> dict[str, Any]:
    """Laplace-smoothed hit frequency per window and bin (per side only where the sides clearly differ).

    ``metrics`` is ``walk_forward``'s result. Without it no bin is shown:
    the display rule needs the window's measured skill.
    """
    frame = examples_frame(examples)
    windows = {}
    for window in WINDOWS:
        sub = frame[frame["window"] == window]
        t, bins, sides, hits = _arrays(sub)
        windows[window] = _window_model(window, t, bins, sides, hits, None if metrics is None else metrics.get(window))
    return {
        "version": MODEL_VERSION,
        "bin_edges": bin_edges(),
        "display_rule": {"min_bin_n": MIN_BIN_N, "min_skill": MIN_SKILL, "split_z": SPLIT_Z, "cluster_s": CLUSTER_S},
        "windows": windows,
    }


# --- predict -------------------------------------------------------------------


def predict_detail(model: Mapping[str, Any] | None, window: str, x: float | None, side: str | None = None) -> dict[str, Any]:
    """The probability for one level with why it is (not) shown.

    ``reason`` is None when shown, else ``"insufficient"``; ``why`` says
    which part failed: no_model, unknown_window, bad_distance, side_required
    (the window keeps a model per side and no side was given), no_skill,
    few_examples or not_shown.
    """
    if side is not None and side not in SIDES:
        raise ValueError("side must be 'up', 'down' or None")
    answer: dict[str, Any] = {"prob": None, "n": 0, "shown": False, "reason": INSUFFICIENT, "why": None, "sides": None}
    windows = model.get("windows") if model else None
    if not windows:
        return {**answer, "why": "no_model"}
    entry = windows.get(window)
    if entry is None:
        return {**answer, "why": "unknown_window"}
    answer["sides"] = entry.get("sides", "pooled")
    index = bin_index(x)
    if index is None:
        return {**answer, "why": "bad_distance"}
    if answer["sides"] == "split":
        if side is None:
            return {**answer, "n": int(entry["bins"][index]["n"]), "why": "side_required"}
        row = entry["by_side"][side][index]
    else:
        row = entry["bins"][index]
    answer["n"] = int(row["n"])
    if not _skill_ok(entry.get("metrics")):
        return {**answer, "why": "no_skill"}
    if row["n"] < MIN_BIN_N:
        return {**answer, "why": "few_examples"}
    if not row.get("shown"):
        return {**answer, "why": "not_shown"}
    return {**answer, "prob": float(row["prob"]), "shown": True, "reason": None}


def predict(
    model: Mapping[str, Any] | None, window: str, x: float | None, side: str | None = None
) -> tuple[float | None, int]:
    """``(probability, training examples in its bin)``; the probability is None unless the display rule allows it.

    Pass ``side`` ('up' / 'down'): a window whose sides clearly differ shows
    nothing without it.
    """
    answer = predict_detail(model, window, x, side)
    return answer["prob"], answer["n"]


# --- scores ------------------------------------------------------------------


def brier(probs: Iterable[float], outcomes: Iterable[bool]) -> float | None:
    """Mean squared difference between the probability and the outcome (1 hit, 0 miss)."""
    p = np.asarray(list(probs) if not isinstance(probs, np.ndarray) else probs, dtype=float)
    y = np.asarray(list(outcomes) if not isinstance(outcomes, np.ndarray) else outcomes, dtype=float)
    if p.size != y.size:
        raise ValueError("probabilities and outcomes must have the same length")
    return float(np.mean((p - y) ** 2)) if p.size else None


def skill_score(model_brier: float | None, reference_brier: float | None) -> float | None:
    """1 - model / reference; None when either is missing or the reference is 0."""
    if model_brier is None or reference_brier is None or reference_brier <= 0:
        return None
    return 1.0 - model_brier / reference_brier


def reliability_table(probs: Iterable[float], outcomes: Iterable[bool], bins: int = RELIABILITY_BINS) -> list[dict[str, Any]]:
    """Equal-width bins of the predicted probability: mean predicted, observed frequency, count."""
    p = np.asarray(list(probs) if not isinstance(probs, np.ndarray) else probs, dtype=float)
    y = np.asarray(list(outcomes) if not isinstance(outcomes, np.ndarray) else outcomes, dtype=float)
    index = np.clip((p * bins).astype("int64"), 0, bins - 1) if p.size else np.array([], dtype="int64")
    rows = []
    for b in range(bins):
        mask = index == b
        count = int(mask.sum())
        rows.append(
            {
                "lo": b / bins,
                "hi": (b + 1) / bins,
                "mean_predicted": float(p[mask].mean()) if count else None,
                "observed": float(y[mask].mean()) if count else None,
                "count": count,
            }
        )
    return rows


# --- walk-forward ----------------------------------------------------------------


def month_starts(first: int, last: int) -> list[int]:
    """Every UTC month start ``s`` with ``first <= s <= last``."""
    month = np.datetime64(int(first), "s").astype("datetime64[M]")
    starts = []
    while True:
        second = int(month.astype("datetime64[s]").astype("int64"))
        if second > last:
            return starts
        if second >= first:
            starts.append(second)
        month += 1


def _fold_probabilities(counts: _Counts, split: bool, bins: np.ndarray, sides: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Probabilities for test rows from a training fit, and the training count behind each."""
    if split:
        n = counts.n_side[sides, bins]
        return _laplace(counts.hits_side[sides, bins], n), n
    n = counts.n[bins]
    return _laplace(counts.hits[bins], n), n


def _scores(p: np.ndarray, y: np.ndarray, clim: np.ndarray) -> dict[str, Any]:
    model, reference = brier(p, y), brier(clim, y)
    return {"n": int(p.size), "brier": model, "brier_climatology": reference, "skill": skill_score(model, reference)}


def _test_months(frame: pd.DataFrame) -> list[int]:
    """The walk-forward test months: UTC month starts at least ``MIN_TRAIN_DAYS`` after the first example."""
    if not len(frame):
        return []
    return month_starts(int(frame["t"].iloc[0]) + MIN_TRAIN_DAYS * 86400, int(frame["t"].iloc[-1]))


@dataclass(frozen=True)
class _Fold:
    start: int
    end: int
    n_train: int
    lo: int  # test rows are [lo, hi) of the window's examples
    hi: int
    split: bool
    p: np.ndarray  # the probability each test row got from the training set
    n_bin: np.ndarray  # training examples behind each of them
    base: float  # the training base rate (climatology)


def _folds(
    t: np.ndarray, bins: np.ndarray, sides: np.ndarray, hits: np.ndarray, starts: list[int], purge: int
) -> Iterable[tuple[int, int, _Fold | None]]:
    """``(start, end, fold)`` per test month in time order; ``fold`` is None without training or test rows.

    The one place the folds are made: ``walk_forward`` scores them and
    ``walk_forward_predictions`` lists their rows, so the two always agree.
    """
    for number, start in enumerate(starts):
        end = starts[number + 1] if number + 1 < len(starts) else month_starts(start + 1, start + 32 * 86400)[0]
        n_train = int(np.searchsorted(t, start - purge, side="left"))
        lo, hi = int(np.searchsorted(t, start, side="left")), int(np.searchsorted(t, end, side="left"))
        if n_train == 0 or hi <= lo:
            yield start, end, None
            continue
        counts = _count(bins[:n_train], sides[:n_train], hits[:n_train])
        _, split = _side_test(counts, t[:n_train], bins[:n_train], sides[:n_train], hits[:n_train])
        p, n_bin = _fold_probabilities(counts, split, bins[lo:hi], sides[lo:hi])
        yield start, end, _Fold(start, end, n_train, lo, hi, split, p, n_bin, float(hits[:n_train].mean()))


def walk_forward_predictions(examples: Iterable[tuple[Any, ...]] | pd.DataFrame, purge_s: int = 0) -> pd.DataFrame:
    """Every walk-forward test row with the probability its fold gave it: exactly what ``walk_forward`` scores.

    Columns: t, window, side, x, bin, hit, p (the model's probability from
    the fold's training set), climatology (that training set's base rate),
    n_bin_train (training examples in the row's bin) and fold_start. For
    slicing the record afterwards (e.g. by time of week); nothing here is
    used by the display rule.
    """
    frame = examples_frame(examples)
    starts = _test_months(frame)
    columns = ["t", "window", "side", "x", "bin", "hit"]
    parts = []
    for window, length in WINDOWS.items():
        sub = frame[frame["window"] == window].reset_index(drop=True)
        t, bins, sides, hits = _arrays(sub)
        for start, _, fold in _folds(t, bins, sides, hits, starts, max(int(purge_s), length)):
            if fold is None:
                continue
            part = sub.iloc[fold.lo : fold.hi][columns].copy()
            part["p"] = fold.p
            part["climatology"] = fold.base
            part["n_bin_train"] = fold.n_bin.astype("int64")
            part["fold_start"] = start
            parts.append(part)
    if not parts:
        empty = pd.DataFrame({c: pd.Series(dtype=d) for c, d in (
            ("t", "int64"), ("window", object), ("side", object), ("x", float), ("bin", "int64"), ("hit", bool),
            ("p", float), ("climatology", float), ("n_bin_train", "int64"), ("fold_start", "int64"),
        )})  # fmt: skip
        return empty
    return pd.concat(parts, ignore_index=True)


def walk_forward(examples: Iterable[tuple[Any, ...]] | pd.DataFrame, purge_s: int = 0) -> dict[str, dict[str, Any]]:
    """Expanding-window, monthly-fold evaluation per window, in time order.

    Test folds are the UTC calendar months that start at least
    ``MIN_TRAIN_DAYS`` after the first example. A fold's training set is
    every example with ``t < month_start - purge``, where purge is
    ``max(purge_s, window)``: every training window has ended before the test
    month starts. Climatology is the training set's base rate (sides pooled).
    ``eligible`` scores only the test rows whose bin had at least
    ``MIN_BIN_N`` training examples, for the record; the display rule uses
    ``skill``.
    """
    frame = examples_frame(examples)
    result: dict[str, dict[str, Any]] = {}
    starts = _test_months(frame)
    for window, length in WINDOWS.items():
        purge = max(int(purge_s), length)
        t, bins, sides, hits = _arrays(frame[frame["window"] == window])
        probs, outcomes, clims, eligible, folds = [], [], [], [], []
        skipped, split_folds = 0, 0
        for start, end, fold in _folds(t, bins, sides, hits, starts, purge):
            if fold is None:
                skipped += 1
                continue
            split_folds += fold.split
            p, y = fold.p, hits[fold.lo : fold.hi]
            clim = np.full(p.size, fold.base)
            probs.append(p)
            outcomes.append(y)
            clims.append(clim)
            eligible.append(fold.n_bin >= MIN_BIN_N)
            folds.append(
                {
                    "start": start,
                    "end": end,
                    "train_first_t": int(t[0]),
                    "train_last_t": int(t[fold.n_train - 1]),
                    "n_train": fold.n_train,
                    "base_rate_train": fold.base,
                    "sides": "split" if fold.split else "pooled",
                    **{("n_test" if k == "n" else k): v for k, v in _scores(p, y, clim).items()},
                }
            )
        p = np.concatenate(probs) if probs else np.array([], dtype=float)
        y = np.concatenate(outcomes) if outcomes else np.array([], dtype=bool)
        clim = np.concatenate(clims) if clims else np.array([], dtype=float)
        keep = np.concatenate(eligible) if eligible else np.array([], dtype=bool)
        overall = _scores(p, y, clim)
        result[window] = {
            "window_s": length,
            "purge_s": purge,
            "n_test": overall["n"],
            "n_folds": len(folds),
            "folds_skipped": skipped,
            "folds_with_skill": sum(1 for f in folds if f["skill"] is not None and f["skill"] >= MIN_SKILL),
            "split_folds": int(split_folds),
            "brier": overall["brier"],
            "brier_climatology": overall["brier_climatology"],
            "skill": overall["skill"],
            "base_rate_test": float(y.mean()) if y.size else None,
            "eligible": _scores(p[keep], y[keep], clim[keep]),
            "reliability": reliability_table(p, y),
            "folds": folds,
        }
    return result


# --- the stored model ----------------------------------------------------------


def _number(value: Any, name: str, *, lo: float | None = None, hi: float | None = None, none: bool = False) -> None:
    if value is None and none:
        return
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    if (lo is not None and value < lo) or (hi is not None and value > hi):
        raise ValueError(f"{name} is out of range")


def _check_bins(rows: Any, name: str) -> None:
    if not isinstance(rows, list) or len(rows) != BIN_COUNT:
        raise ValueError(f"{name} must list {BIN_COUNT} bins")
    for row, edge in zip(rows, bin_edges()):
        if not isinstance(row, dict) or row.get("lo") != edge["lo"] or row.get("hi") != edge["hi"]:
            raise ValueError(f"{name} does not use the bins {BIN_EDGES}")
        if isinstance(row.get("n"), bool) or not isinstance(row.get("n"), int) or row["n"] < 0:
            raise ValueError(f"{name}: n must be a count")
        _number(row.get("prob"), f"{name}: prob", lo=0.0, hi=1.0)
        if not isinstance(row.get("shown"), bool):
            raise ValueError(f"{name}: shown must be true or false")
        if row["shown"] and row["n"] < MIN_BIN_N:
            raise ValueError(f"{name}: a bin with fewer than {MIN_BIN_N} examples is marked shown")


def check_model(model: Any) -> None:
    """Raise ValueError unless ``model`` has the shape ``fit`` (and data/levelprob_model.json) uses."""
    if not isinstance(model, dict) or model.get("version") != MODEL_VERSION:
        raise ValueError(f"not a level-probability model of version {MODEL_VERSION}")
    windows = model.get("windows")
    if not isinstance(windows, dict) or set(windows) != set(WINDOWS):
        raise ValueError(f"the model must hold the windows {', '.join(WINDOWS)}")
    for window, entry in windows.items():
        if not isinstance(entry, dict) or entry.get("sides") not in ("pooled", "split"):
            raise ValueError(f"window {window}: sides must be 'pooled' or 'split'")
        _check_bins(entry.get("bins"), f"window {window}")
        if entry["sides"] == "split":
            by_side = entry.get("by_side")
            if not isinstance(by_side, dict) or set(by_side) != set(SIDES):
                raise ValueError(f"window {window}: a split window needs bins per side")
            for side in SIDES:
                _check_bins(by_side[side], f"window {window} {side}")
            if any(row["shown"] for row in entry["bins"]):
                raise ValueError(f"window {window}: a split window never shows a pooled bin")
        _number(entry.get("climatology"), f"window {window}: climatology", lo=0.0, hi=1.0, none=True)
        metrics = entry.get("metrics")
        if metrics is not None and not isinstance(metrics, dict):
            raise ValueError(f"window {window}: metrics must be an object")
        skill = None if metrics is None else metrics.get("skill")
        _number(skill, f"window {window}: skill", none=True)
        shown = [row["shown"] for row in entry["bins"]]
        if entry["sides"] == "split":
            shown += [row["shown"] for side in SIDES for row in entry["by_side"][side]]
        if any(shown) and not _skill_ok(metrics):
            raise ValueError(f"window {window}: a bin is shown without a walk-forward skill of at least {MIN_SKILL}")
