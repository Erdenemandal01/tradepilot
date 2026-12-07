"""Fit the level-hit probabilities (30 min / 1 h / 4 h) on the stored history and measure them honestly.

    .venv/Scripts/python -m backend.scripts.train_levelprob --lookback 1500 [--workers 8]

``--lookback`` defaults to 1500 (LOOKBACK), the server's level window
(backend/app/analysis.py LIMIT); it never reads .env. The server accepts a
model only when its lookback equals the window it builds its levels from,
min(1500, TRADEPILOT_HISTORY_CANDLES): with fewer history candles, pass
that number.

What it does:

1. Reads the stored Binance XAUUSDT history (read-only): M15 candles for the
   levels, M1 candles for the outcomes. Closed candles only.
2. Decision times: the close ``t`` of every M15 candle. At each one the two
   levels are built the way the server builds them from its own window: the
   last ``--lookback`` closed M15 candles up to ``t`` (only the part after the
   latest hole, at least ``--min-candles`` of them), ATR(14) on those candles,
   ``core.structure.find_swings`` (k = 2), ``find_zones`` (as of ``t``) and
   ``levels_at`` at the close of the candle that ends at ``t``, with the
   candles passed in so that only untaken swings count (a swing that a closed
   candle reached after its confirmation is no level: ``structure.untaken``).
   Nothing that closed after ``t`` is passed in, and every level must have
   become known by ``t`` (checked: the run stops otherwise). Distance ``x`` =
   |level - close| / ATR(14) of that candle.
3. Labels from the M1 candles that opened in ``[t, t + window)``
   (``core.levelprob.hit_many``); an example whose window has a missing minute
   is excluded and counted. Only windows that spot gold is open through count
   (``core.levelprob.open_windows`` over the ASSUMED broker hours of
   ``core.sessions``: no weekend, no daily break; ``sessions.HOURS_LABEL``);
   the rest are counted as ``market_closed``. Binance trades around the clock,
   the owner's broker does not. Together this is ``levelprob.LEVEL_RULE``,
   stored in the model file; the server refuses a model of another rule.
4. Walk-forward with monthly folds and a purge of at least the window
   (``core.levelprob.walk_forward``), then the final fit on everything with
   the display rule applied (``fit``): a bin's probability is shown only with
   at least 200 training examples and a window skill of at least 0. Up and
   down are fitted apart only where a day-clustered z test says they clearly
   differ; every fold makes that choice on its own training set.
5. For the record only (never used by the display rule): the same
   walk-forward test rows split by the assumed hours of ``core.sessions``
   (``session_record``), in New York time so that summer and winter fall
   alike: the first hour after the weekly open (a window that starts within
   60 minutes after Sunday 18:00 New York, when the ATR still carries the
   quiet weekend), the last hour before the weekly close (a window that ends
   within 60 minutes before Friday 17:00 New York) and the rest of the week,
   each with its mean probability given beside the observed hit rate (a
   skill above 0 is no calibration); the same rows by the New York hour the
   window starts in, and in three hour groups (``time_of_day_record``: the
   model is one number per distance bin pooled over every hour, while the
   intraday rhythm is not in the 3.5 h of ATR14(M15)); the spread inside the
   nearest and the open-ended farthest bin (``inside_bins_record``: the panel
   shows the bin's average); and a 95% interval of each window's skill from
   resampling whole UTC weeks of test rows (``skill_interval``).
6. Writes data/levelprob_model.json (whole or not at all) and a research
   report in docs/reports/. A web app with the analysis panel re-reads the
   model file when it changes; no restart is needed for a new model.

The decisions are independent of each other, so ``--workers`` spreads them over
processes; the result is the same for any number of workers.

This script reads candles and writes two files. It sends nothing anywhere.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

import numpy as np
import pandas as pd

from backend.app.core import candles as cd
from backend.app.core import indicators
from backend.app.core import levelprob as lp
from backend.app.core import sessions

TIMEFRAME = "M15"
STEP = cd.timeframe_seconds(TIMEFRAME)
K = 2
ATR_PERIOD = 14
LOOKBACK = 1500  # the server's level window: analysis.LIMIT (min(LIMIT, history_candles) is what it checks)
MIN_CANDLES = 100  # a timeframe with fewer candles is not analysed (the panel's rule)
DEFAULT_M15 = Path("data/binance_XAUUSDT_M15_history.csv")
DEFAULT_M1 = Path("data/binance_XAUUSDT_M1_history.csv")
DEFAULT_OUT = Path("data/levelprob_model.json")
CHUNK = 1000  # decisions per task when spread over processes

# The record's slices by the assumed hours (core.sessions), in New York time so that summer and winter time
# fall alike: a window that starts within EDGE_S after the weekly open (Sunday 18:00 New York), one that ends within
# EDGE_S before the weekly close (Friday 17:00 New York), and the rest. The examples hold only windows the market is
# open through (step 3). A slice of the record, never a rule.
WEEK = 7 * 86400
MONDAY = 4 * 86400  # 1970-01-05 00:00 UTC, the first Monday after the epoch (the interval's week blocks)
EDGE_S = 3600
INSIDE, WEEK_OPEN, WEEK_CLOSE = "rest_of_week", "week_open", "week_close"
SLICES = (
    (INSIDE, "Rest of the week"),
    (WEEK_OPEN, "First hour after the weekly open (window starts by Sunday 19:00 New York)"),
    (WEEK_CLOSE, "Last hour before the weekly close (window ends after Friday 16:00 New York)"),
)
# The record by the New York hour the window starts in (every test row in one hour), and three hour groups scored
# apart, the rest in OTHER_HOURS. Named after the 2026-12-07 review's look at these rows: a slice of the record, never
# a rule (the model stays one number per distance bin for every hour).
NY_MORNING, NY_AFTERNOON, NY_EVENING, OTHER_HOURS = "ny_08_10", "ny_12_17", "ny_18_21", "other_hours"
HOUR_GROUPS = (
    (NY_MORNING, "08:00-10:00 New York (the US morning)", 8, 10),
    (NY_AFTERNOON, "12:00-17:00 New York (the US afternoon, up to the daily break)", 12, 17),
    (NY_EVENING, "18:00-21:00 New York (the first hours after the daily break)", 18, 21),
)
OTHER_LABEL = "Every other hour"
# The spread inside the nearest bin and the open-ended farthest one (the panel shows the bin's average).
INSIDE_EDGES = ((0.0, 0.05, 0.1, 0.15, 0.2, 0.25), (3.0, 4.0, 5.0, 7.0, 10.0, math.inf))
BOOTSTRAP_DRAWS = 2000
BOOTSTRAP_SEED = 0

DECISION_COLUMNS = (
    "t", "price", "atr", "candles",
    "upper", "upper_kind", "upper_known_at",
    "lower", "lower_kind", "lower_known_at",
)  # fmt: skip
DECISION_DTYPES = {
    "t": "int64", "price": float, "atr": float, "candles": "int64",
    "upper": float, "upper_kind": object, "upper_known_at": "Int64",
    "lower": float, "lower_kind": object, "lower_known_at": "Int64",
}  # fmt: skip

LevelsFn =Callable[[pd.DataFrame, pd.Series, int, float], tuple[Any, Any]]


def utc(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


# --- candles -----------------------------------------------------------------


def read_candles(path: Path, timeframe: str) -> pd.DataFrame:
    """The closed candles of a stored history file, checked (``candles.validate``)."""
    frame = pd.read_csv(path)
    if "closed" in frame.columns:
        frame = frame[frame["closed"].astype(bool)]
    return cd.validate(frame.reset_index(drop=True), timeframe)


def run_starts(times: np.ndarray, step: int) -> np.ndarray:
    """For every row, the index of the first row of its run without a hole."""
    breaks = np.flatnonzero(np.diff(times) != step) + 1
    starts = np.zeros(times.size, dtype="int64")
    starts[breaks] = breaks
    return np.maximum.accumulate(starts) if times.size else starts


# --- levels at each decision time ----------------------------------------------


def slice_atr(candles: pd.DataFrame) -> pd.Series:
    """``indicators.atr(high, low, close, 14)`` of these candles, the same numbers, without pandas' row-wise max.

    The true range is the largest of three exact differences, so NumPy gives
    the same floats; the smoothing is ``indicators.wilder_smooth`` itself.
    """
    high = candles["high"].to_numpy(dtype=float)
    low = candles["low"].to_numpy(dtype=float)
    previous = np.concatenate([[np.nan], candles["close"].to_numpy(dtype=float)[:-1]])
    true_range = np.fmax(high - low, np.fmax(np.abs(high - previous), np.abs(low - previous)))
    return indicators.wilder_smooth(pd.Series(true_range, index=candles.index), ATR_PERIOD).rename("atr")


def structure_levels(candles: pd.DataFrame, atr: pd.Series, as_of: int, price: float) -> tuple[Any, Any]:
    """The server's levels: M15 swings (k = 2) and zones of these candles, judged at ``as_of``."""
    from backend.app.core import structure as st  # written in parallel; imported only when levels are built

    swings = st.find_swings(candles, k=K, tf_seconds=STEP)
    zones = st.find_zones(candles, swings, atr, as_of, TIMEFRAME, STEP)
    return st.levels_at(swings, zones, as_of, price, candles=candles, tf_seconds=STEP)


def decide(
    frame: pd.DataFrame, spans: Sequence[tuple[int, int]], levels_fn: LevelsFn = structure_levels
) -> list[tuple[Any, ...]]:
    """One row per span ``(first, last)`` of ``frame``: the levels known at the close of row ``last``."""
    out = []
    for first, last in spans:
        candles = frame.iloc[first : last + 1].reset_index(drop=True)
        atr = slice_atr(candles)
        t = int(candles["time"].iloc[-1]) + STEP
        price = float(candles["close"].iloc[-1])
        upper, lower = levels_fn(candles, atr, t, price)
        row: list[Any] = [t, price, float(atr.iloc[-1]), len(candles)]
        for level, above in ((upper, True), (lower, False)):
            if level is None:
                row += [math.nan, None, None]
                continue
            if int(level.known_at) > t:
                raise RuntimeError(f"look-ahead: a level known at {level.known_at} was used at {t}")
            if (level.price <= price) if above else (level.price >= price):
                raise RuntimeError(f"the level {level.price} is on the wrong side of the price {price} at {t}")
            row += [float(level.price), str(level.kind), int(level.known_at)]
        out.append(tuple(row))
    return out


def _decide_task(args: tuple[pd.DataFrame, list[tuple[int, int]], LevelsFn]) -> list[tuple[Any, ...]]:
    return decide(*args)


def decision_levels(
    m15: pd.DataFrame,
    *,
    lookback: int = LOOKBACK,
    min_candles: int = MIN_CANDLES,
    workers: int = 1,
    levels_fn: LevelsFn = structure_levels,
) -> pd.DataFrame:
    """The levels at every M15 close that has ``min_candles`` candles without a hole behind it."""
    times = m15["time"].to_numpy(dtype="int64")
    starts = run_starts(times, STEP)
    last = np.arange(times.size)
    first = np.maximum(starts, last - lookback + 1)
    usable = last - first + 1 >= min_candles
    spans = list(zip(first[usable].tolist(), last[usable].tolist()))
    tasks = []
    for i in range(0, len(spans), CHUNK):
        chunk = spans[i : i + CHUNK]
        base, end = chunk[0][0], chunk[-1][1]
        part = m15.iloc[base : end + 1].reset_index(drop=True)
        tasks.append((part, [(a - base, b - base) for a, b in chunk], levels_fn))
    if workers > 1 and len(tasks) > 1:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(_decide_task, tasks))
    else:
        results = [_decide_task(task) for task in tasks]
    rows = [row for result in results for row in result]
    frame = pd.DataFrame(rows, columns=list(DECISION_COLUMNS), dtype=object)
    return frame.astype(DECISION_DTYPES)


# --- examples ------------------------------------------------------------------


def build_examples(decisions: pd.DataFrame, m1: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, dict[str, dict[str, int]]]]:
    """Examples ``(t, window, side, x, hit)`` and, per window and side, how many decisions became one."""
    bars = lp.minute_bars(m1)
    t = decisions["t"].to_numpy(dtype="int64")
    price = decisions["price"].to_numpy(dtype=float)
    atr = decisions["atr"].to_numpy(dtype=float)
    good_atr = np.isfinite(atr) & (atr > 0)
    levels = {
        lp.UP: decisions["upper"].to_numpy(dtype=float),
        lp.DOWN: decisions["lower"].to_numpy(dtype=float),
    }
    with np.errstate(invalid="ignore", divide="ignore"):
        xs = {lp.UP: (levels[lp.UP] - price) / atr, lp.DOWN: (price - levels[lp.DOWN]) / atr}
    parts, counts = [], {}
    for window, length in lp.WINDOWS.items():
        hit_up, hit_down = lp.hit_many(bars, t, length, levels[lp.UP], levels[lp.DOWN])
        # Only windows that spot gold is open through: the owner trades MT5, which is closed at the
        # weekend and in the daily break while Binance keeps trading.
        market_open = lp.open_windows(t, length)
        counts[window] = {}
        for side, hits in ((lp.UP, hit_up), (lp.DOWN, hit_down)):
            has_level = ~np.isnan(levels[side])
            labelled = ~np.asarray(hits.isna())
            keep = has_level & good_atr & labelled & market_open
            counts[window][side] = {
                "decisions": int(t.size),
                "no_level": int((~has_level).sum()),
                "no_atr": int((has_level & ~good_atr).sum()),
                "incomplete_m1": int((has_level & good_atr & ~labelled).sum()),
                "market_closed": int((has_level & good_atr & labelled & ~market_open).sum()),
                "examples": int(keep.sum()),
                "hits": int(np.asarray(hits[keep], dtype=bool).sum()),
            }
            parts.append(
                pd.DataFrame(
                    {
                        "t": t[keep],
                        "window": window,
                        "side": side,
                        "x": xs[side][keep],
                        "hit": np.asarray(hits[keep], dtype=bool),
                    }
                )
            )
    examples = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=list(lp.EXAMPLE_COLUMNS))
    return examples, counts


# --- the record, sliced (for the report; never used by the display rule) ------------------------


def _new_york(times: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(weekday Monday 0 ... Sunday 6, seconds into the day) of UTC ``times`` in New York time (core.sessions)."""
    t = np.asarray(times, dtype="int64")
    offsets = np.fromiter((sessions.new_york_offset(int(v)) for v in t), dtype="int64", count=t.size)
    days, rest = np.divmod(t + offsets, sessions.DAY)
    return (days + 3) % 7, rest  # sessions.weekday: 1970-01-01 was a Thursday


def week_open(times: np.ndarray, window_s: int) -> np.ndarray:
    """True where the window ``[t, t + window_s)`` starts within EDGE_S after the weekly open (Sunday 18:00 New York)."""
    day, rest = _new_york(times)
    opened = sessions.OPEN_HOUR * sessions.HOUR
    return (day == sessions.SUNDAY) & (rest >= opened) & (rest < opened + EDGE_S)


def week_close(times: np.ndarray, window_s: int) -> np.ndarray:
    """True where the window ``[t, t + window_s)`` ends within EDGE_S before the weekly close (Friday 17:00 New York)."""
    day, rest = _new_york(np.asarray(times, dtype="int64") + int(window_s))
    closed = sessions.CLOSE_HOUR * sessions.HOUR
    return (day == sessions.FRIDAY) & (rest > closed - EDGE_S) & (rest <= closed)


def _slice_scores(rows: pd.DataFrame) -> dict[str, Any]:
    p = rows["p"].to_numpy(dtype=float)
    y = rows["hit"].to_numpy(dtype=bool)
    clim = rows["climatology"].to_numpy(dtype=float)
    model, reference = lp.brier(p, y), lp.brier(clim, y)
    bins = []
    for index, edge in enumerate(lp.bin_edges()):
        inside = rows["bin"].to_numpy() == index
        count = int(inside.sum())
        bins.append(
            {
                **edge,
                "n": count,
                "mean_predicted": float(p[inside].mean()) if count else None,
                "observed": float(y[inside].mean()) if count else None,
            }
        )
    return {
        "n": int(p.size),
        "hit_rate": float(y.mean()) if y.size else None,
        # Beside the hit rate: the skill against the slice's base rate is no calibration (distance can still rank
        # the levels while every probability is too high or too low).
        "mean_predicted": float(p.mean()) if p.size else None,
        "brier": model,
        "brier_climatology": reference,
        "skill": lp.skill_score(model, reference),
        "bins": bins,
    }


def _calibration(rows: pd.DataFrame) -> dict[str, Any]:
    """Count, mean probability given and observed hit rate of some walk-forward test rows."""
    p = rows["p"].to_numpy(dtype=float)
    y = rows["hit"].to_numpy(dtype=bool)
    return {
        "n": int(p.size),
        "mean_predicted": float(p.mean()) if p.size else None,
        "observed": float(y.mean()) if y.size else None,
    }


def _folds_above(rows: pd.DataFrame) -> dict[str, int]:
    """In how many monthly test folds these rows have any test row, and in how many of them observed > predicted."""
    folds = above = 0
    for _, fold in rows.groupby("fold_start"):
        folds += 1
        above += int(fold["hit"].to_numpy(dtype=float).mean() > fold["p"].to_numpy(dtype=float).mean())
    return {"folds": folds, "folds_above": above}


def session_record(predictions: pd.DataFrame) -> dict[str, dict[str, Any]]:
    """Walk-forward test rows per window, split into the first hour after the weekly open, the last hour before the
    weekly close and the rest of the week, scored apart (every test row in exactly one slice)."""
    record = {}
    for window, length in lp.WINDOWS.items():
        rows = predictions[predictions["window"] == window]
        times = rows["t"].to_numpy(dtype="int64")
        opening, closing = week_open(times, length), week_close(times, length)
        rest = ~(opening | closing)
        record[window] = {
            INSIDE: _slice_scores(rows[rest]),
            WEEK_OPEN: _slice_scores(rows[opening]),
            WEEK_CLOSE: _slice_scores(rows[closing & ~opening]),
        }
    return record


def time_of_day_record(predictions: pd.DataFrame) -> dict[str, dict[str, Any]]:
    """Walk-forward test rows per window by the New York hour their window starts in (summer and winter alike).

    ``hours``: per hour with rows, the count, the mean probability given, the observed hit rate and in how many
    monthly folds observed was above predicted. ``groups``: HOUR_GROUPS and every other hour (OTHER_HOURS) scored
    apart like the week slices, with the same fold count. Every test row is in one hour and in one group.
    """
    record = {}
    for window in lp.WINDOWS:
        rows = predictions[predictions["window"] == window]
        _, rest = _new_york(rows["t"].to_numpy(dtype="int64"))
        hour = rest // sessions.HOUR
        hours = [
            {"hour": h, **_calibration(rows[hour == h]), **_folds_above(rows[hour == h])}
            for h in range(24)
            if (hour == h).any()
        ]
        groups: dict[str, Any] = {}
        taken = np.zeros(len(rows), dtype=bool)
        for name, _label, lo, hi in HOUR_GROUPS:
            inside = (hour >= lo) & (hour < hi)
            taken |= inside
            groups[name] = {**_slice_scores(rows[inside]), **_folds_above(rows[inside])}
        groups[OTHER_HOURS] = {**_slice_scores(rows[~taken]), **_folds_above(rows[~taken])}
        record[window] = {"hours": hours, "groups": groups}
    return record


def inside_bins_record(predictions: pd.DataFrame) -> dict[str, list[dict[str, Any]]]:
    """Walk-forward test rows per window inside the nearest bin and the open-ended farthest one, by narrower x ranges
    (INSIDE_EDGES): the count, the mean probability given (the bin's) and the observed hit rate."""
    record = {}
    for window in lp.WINDOWS:
        rows = predictions[predictions["window"] == window]
        x = rows["x"].to_numpy(dtype=float)
        parts = []
        for edges in INSIDE_EDGES:
            for lo, hi in zip(edges[:-1], edges[1:]):
                parts.append({"lo": lo, "hi": None if math.isinf(hi) else hi, **_calibration(rows[(x >= lo) & (x < hi)])})
        record[window] = parts
    return record


def skill_interval(
    predictions: pd.DataFrame, *, draws: int = BOOTSTRAP_DRAWS, seed: int = BOOTSTRAP_SEED
) -> dict[str, dict[str, Any]]:
    """Per window, a 95% interval of the walk-forward skill from resampling whole UTC weeks (Monday-based).

    Overlapping windows make neighbouring examples alike; resampling weeks
    keeps that dependence inside a block. Seeded, so the same rows give the
    same interval.
    """
    rng = np.random.default_rng(seed)
    out = {}
    for window in lp.WINDOWS:
        rows = predictions[predictions["window"] == window]
        y = rows["hit"].to_numpy(dtype=float)
        weeks = (rows["t"].to_numpy(dtype="int64") - MONDAY) // WEEK
        blocks, index = np.unique(weeks, return_inverse=True)
        entry: dict[str, Any] = {"lo": None, "hi": None, "blocks": int(blocks.size), "draws": draws, "seed": seed, "block_s": WEEK}
        if blocks.size >= 2:
            model = np.bincount(index, weights=(rows["p"].to_numpy(dtype=float) - y) ** 2)
            reference = np.bincount(index, weights=(rows["climatology"].to_numpy(dtype=float) - y) ** 2)
            picks = rng.integers(0, blocks.size, (draws, blocks.size))
            with np.errstate(divide="ignore", invalid="ignore"):
                skills = 1.0 - model[picks].sum(axis=1) / reference[picks].sum(axis=1)
            if np.isfinite(skills).all():  # a draw whose climatology was never wrong has no skill score
                entry["lo"], entry["hi"] = (float(v) for v in np.percentile(skills, [2.5, 97.5]))
        out[window] = entry
    return out


# --- report ----------------------------------------------------------------------


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1%}"


def _num(value: float | None, digits: int = 4) -> str:
    return "n/a" if value is None else f"{value:.{digits}f}"


def _points(predicted: float | None, observed: float | None) -> str:
    """Observed minus predicted in percentage points, signed."""
    if predicted is None or observed is None:
        return "n/a"
    return f"{100.0 * (observed - predicted):+.1f}"


def _slice_line(piece: dict[str, Any]) -> str:
    """A slice in one line: mean predicted beside observed first (calibration), then the scores (ranking)."""
    folds = f", observed above predicted in {piece['folds_above']} of {piece['folds']} folds" if "folds" in piece else ""
    return (
        f"{piece['n']} test rows, mean predicted {_pct(piece.get('mean_predicted'))}, observed {_pct(piece['hit_rate'])} "
        f"({_points(piece.get('mean_predicted'), piece['hit_rate'])} points{folds}); Brier {_num(piece['brier'])}, "
        f"climatology {_num(piece['brier_climatology'])}, skill {_num(piece['skill'])}."
    )


def _time_of_day_lines(record: dict[str, Any] | None) -> list[str]:
    if not record:
        return []
    lines = [
        "",
        "By the New York hour the window starts in (walk-forward test rows; the model gives one number per distance "
        "bin for every hour):",
        "",
        "| hour (New York) | test rows | mean predicted | observed | observed − predicted (points) | folds observed above |",
        "|---|---|---|---|---|---|",
    ]
    for row in record["hours"]:
        lines.append(
            f"| {row['hour']:02d}:00 | {row['n']} | {_pct(row['mean_predicted'])} | {_pct(row['observed'])} "
            f"| {_points(row['mean_predicted'], row['observed'])} | {row['folds_above']} of {row['folds']} |"
        )
    groups = record["groups"]
    labels = [(name, label) for name, label, _lo, _hi in HOUR_GROUPS] + [(OTHER_HOURS, OTHER_LABEL)]
    lines.append("")
    for name, label in labels:
        lines.append(f"- {label}: {_slice_line(groups[name])}")
    names = [name for name, _label in labels]
    lines += [
        "",
        "Per bin by hour group (predicted = mean probability given):",
        "",
        "| x (ATR) | " + " | ".join(f"{name} n | predicted | observed" for name in names) + " |",
        "|---|" + "---|---|---|" * len(names),
    ]
    for index in range(lp.BIN_COUNT):
        cells = []
        for name in names:
            b = groups[name]["bins"][index]
            cells.append(f"{b['n']} | {_pct(b['mean_predicted'])} | {_pct(b['observed'])}")
        lines.append(f"| {lp.bin_label(index)} | " + " | ".join(cells) + " |")
    return lines


def _inside_bins_lines(parts: list[dict[str, Any]] | None) -> list[str]:
    if not parts:
        return []
    lines = [
        "",
        "Inside the nearest and the farthest bin (walk-forward test rows; the panel shows the bin's number for all):",
        "",
        "| x (ATR) | test rows | mean predicted | observed |",
        "|---|---|---|---|",
    ]
    for part in parts:
        span = f"{part['lo']:g}+" if part["hi"] is None else f"{part['lo']:g}-{part['hi']:g}"
        lines.append(f"| {span} | {part['n']} | {_pct(part['mean_predicted'])} | {_pct(part['observed'])} |")
    return lines


def _shown_bins(entry: dict[str, Any]) -> int:
    if entry["sides"] == "split":
        return sum(1 for side in lp.SIDES for b in entry["by_side"][side] if b["shown"])
    return sum(1 for b in entry["bins"] if b["shown"])


def render_report(stored: dict[str, Any], decisions: pd.DataFrame) -> str:
    """The research record: data, the level rule and population, method, the frozen display rule, every window's record."""
    data = stored["data_range"]
    rule = stored["display_rule"]
    hours = stored.get("hours", sessions.HOURS_LABEL)
    lines = [
        "# Level-hit probabilities for the «Зах зээлийн шинжилгээ» panel (research record, not trading advice)",
        "",
        f"Written by backend/scripts/train_levelprob.py at {utc(stored['trained_at'])}. "
        "Model file: data/levelprob_model.json (not in git). "
        f"Model version {stored['version']}, level rule `{stored.get('level_rule')}`.",
        "",
        f"**Every number here rests on assumed hours**: {hours}. Only windows the market is open through under "
        "these hours are examples; a window that touches the weekend or the daily break is left out.",
        "",
        "## Товч дүгнэлт",
    ]
    for window, entry in stored["windows"].items():
        metrics = entry["metrics"] or {}
        shown = _shown_bins(entry)
        apart = " (өсөх, буурах талд тусдаа)" if entry["sides"] == "split" else ""
        if shown:
            lines.append(
                f"- {window}: түвшинд хүрэх магадлалыг {shown} бүлэгт харуулна{apart} "
                f"(walk-forward Brier skill {_num(metrics.get('skill'), 3)})."
            )
        else:
            lines.append(f"- {window}: Магадлал тооцоход өгөгдөл хүрэлцээгүй (skill {_num(metrics.get('skill'), 3)}).")
    lines += [
        "",
        "## Data",
        f"- M15 candles: {data['m15']['count']} closed, {utc(data['m15']['from'])} to {utc(data['m15']['to'] + STEP)}, "
        f"holes {data['m15']['holes']} ({data['m15']['missing']} candles).",
        f"- M1 candles: {data['m1']['count']} closed, {utc(data['m1']['from'])} to {utc(data['m1']['to'] + 60)}, "
        f"holes {data['m1']['holes']} ({data['m1']['missing']} minutes).",
        f"- Decision times (M15 closes with at least {stored['min_candles']} candles without a hole behind them): "
        f"{len(decisions)}, {utc(data['from'])} to {utc(data['to'])}.",
        f"- Levels: core.structure.levels_at on M15 swings (k = {stored['k']}) and zones from the last "
        f"{stored['lookback']} candles (the server's window), price = the M15 close at t: the nearest untaken "
        "confirmed swing or non-broken zone edge above and below the price. A swing that a closed candle reached "
        "after its confirmation is no level (structure.untaken).",
        "- Examples: only windows spot gold is open through under the assumed hours above "
        "(levelprob.window_open); the others are counted under \"market closed\".",
        f"- Source: Binance {stored['source']['symbol']} perpetual (not the broker's XAUUSD quote).",
        "",
        "Examples per window and side. Every decision is counted once: decisions = no level + no ATR + M1 window "
        "incomplete + market closed + examples.",
        "",
        "| window | side | decisions | no level | no ATR | M1 window incomplete | market closed | examples | hit rate |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for window, sides in stored["examples"].items():
        for side, c in sides.items():
            rate = c["hits"] / c["examples"] if c["examples"] else None
            lines.append(
                f"| {window} | {side} | {c['decisions']} | {c['no_level']} | {c['no_atr']} | {c['incomplete_m1']} "
                f"| {c.get('market_closed', 0)} | {c['examples']} | {_pct(rate)} |"
            )
    lines += [
        "",
        "## Method and the display rule (frozen before any test result)",
        "- Label: an M1 candle that opened in [t, t + window) traded at or beyond the level (high >= upper, "
        "low <= lower). The upper and the lower level are judged apart; both or neither can be reached.",
        "- Model: per window and distance bin (x = distance / ATR14(M15)), (hits + 1) / (n + 2). Sides are "
        f"pooled unless, in a bin where each side has at least {rule['min_bin_n']} examples, the two hit rates differ "
        f"by at least {rule['split_z']} standard errors clustered by UTC day (|z| >= {rule['split_z']}; neighbouring "
        "examples share most of their window, so a plain two-proportion z, shown as \"z naive\", overstates the "
        "evidence). Every walk-forward fold makes the same choice on its own training set.",
        f"- Walk-forward: expanding training set, monthly test folds from {lp.MIN_TRAIN_DAYS} days after the first "
        "decision, purge gap of at least the window between the training set's last window and the test month.",
        f"- Shown only when the bin has at least {rule['min_bin_n']} training examples AND the window's walk-forward "
        f"Brier skill is at least {rule['min_skill']}; otherwise «Магадлал тооцоход өгөгдөл хүрэлцээгүй».",
        "- History of the rule: the untaken-swing levels and the market-hours population (this level rule) were "
        "chosen on 2026-12-07 after the walk-forward results of the earlier rule (every swing a level, all 24/7 "
        "windows) on the same test months had been seen. The skill below is therefore not a pre-registered "
        "out-of-sample estimate for this rule; the live record (data/level_predictions.db) is its first clean "
        "out-of-sample test. It settles each set on the same minutes as a training example ([t, t + window), t = the "
        "M15 close, price = that close) and is read only by the rule fixed before any live row existed: per window "
        f"settled rows with a shown probability in at least {lp.LIVE_MIN_WEEKS} different UTC weeks and at least "
        f"{lp.LIVE_MIN_SCORED} such rows"
        "; it confirms the model in that window only when the lower end of the live skill's 95% "
        "interval (skill against this model's base rate, whole weeks resampled) is above 0. No conclusion before.",
        "- Caveat: consecutive decisions overlap (a 4 h window spans 16 M15 closes), so examples are not "
        "independent and the counts overstate how much information there is. A past record is not a promise.",
        "- For the record only (the display rule never reads them): the skill's 95% interval from resampling whole "
        f"UTC weeks of test rows ({BOOTSTRAP_DRAWS} draws, seed {BOOTSTRAP_SEED}), and the test rows split by the "
        "assumed hours, in New York time (summer and winter alike): the first hour after the weekly open (the window "
        "starts within 60 minutes after Sunday 18:00 New York), the last hour before the weekly close (it ends within "
        "60 minutes before Friday 17:00 New York) and the rest of the week; by the New York hour the window starts in "
        "and in hour groups; and inside the nearest and the farthest bin. Each slice shows the mean probability given "
        "beside the observed hit rate: a skill above 0 says the distance still ranks the levels, not that the "
        "probabilities are right (calibrated) there.",
        "- The model is one number per distance bin, pooled over every hour of the day and over every distance inside "
        "the bin; the tables below show how far that average is from the hit rate by hour and inside a bin.",
    ]
    for window, entry in stored["windows"].items():
        m = entry["metrics"] or {}
        lines += [
            "",
            f"## Window {window}",
            f"- Sides: {entry['sides']} (walk-forward folds that split: {m.get('split_folds', 0)} of "
            f"{m.get('n_folds', 0)}). Training examples: {entry['n']}, base rate {_pct(entry['climatology'])}. "
            f"Bins shown: {_shown_bins(entry)}.",
            f"- Walk-forward: {m.get('n_folds', 0)} folds, {m.get('n_test', 0)} test examples, purge {m.get('purge_s')} s.",
            f"- Brier model {_num(m.get('brier'))}, climatology {_num(m.get('brier_climatology'))}, "
            f"skill {_num(m.get('skill'))}; folds with skill >= {rule['min_skill']}: "
            f"{m.get('folds_with_skill', 0)} of {m.get('n_folds', 0)}.",
        ]
        eligible = m.get("eligible") or {}
        lines.append(
            f"- Only test rows whose bin had >= {rule['min_bin_n']} training examples: {eligible.get('n', 0)} rows, "
            f"skill {_num(eligible.get('skill'))} (for the record; the rule uses the window's skill)."
        )
        interval = (stored.get("skill_interval") or {}).get(window)
        if interval:
            lines.append(
                f"- Skill 95% interval (whole UTC weeks resampled, {interval['blocks']} weeks): "
                f"{_num(interval['lo'])} to {_num(interval['hi'])}."
            )
        slices = (stored.get("session_record") or {}).get(window)
        if slices:
            for name, label in SLICES:
                lines.append(f"- {label}: {_slice_line(slices[name])}")
        lines += [
            "",
            "| fold | sides | train | test | base rate (train) | Brier | Brier clim. | skill |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for fold in m.get("folds", []):
            lines.append(
                f"| {utc(fold['start'])[:7]} | {fold.get('sides', 'pooled')} | {fold['n_train']} | {fold['n_test']} "
                f"| {_pct(fold['base_rate_train'])} | {_num(fold['brier'])} | {_num(fold['brier_climatology'])} "
                f"| {_num(fold['skill'])} |"
            )
        tables = [("pooled", entry["bins"])]
        if entry["sides"] == "split":
            tables = [(side, entry["by_side"][side]) for side in lp.SIDES]
        for name, bins in tables:
            lines += ["", f"Bins ({name}):", "", "| x (ATR) | n | hits | probability | shown |", "|---|---|---|---|---|"]
            for index, b in enumerate(bins):
                lines.append(
                    f"| {lp.bin_label(index)} | {b['n']} | {b['hits']} | {_pct(b['prob'])} | {'yes' if b['shown'] else 'no'} |"
                )
        lines += ["", "Reliability (walk-forward test rows):", "", "| predicted | mean predicted | observed | count |", "|---|---|---|---|"]
        for r in entry["reliability"]:
            lines.append(f"| {r['lo']:.1f}-{r['hi']:.1f} | {_pct(r['mean_predicted'])} | {_pct(r['observed'])} | {r['count']} |")
        if slices:
            lines += [
                "",
                "Rest of the week vs the hour after the weekly open and the hour before the weekly close, per bin "
                "(walk-forward test rows; predicted = mean probability given):",
                "",
                "| x (ATR) | rest n | predicted | observed | open n | predicted | observed | close n | predicted | observed |",
                "|---|---|---|---|---|---|---|---|---|---|",
            ]
            parts = zip(slices[INSIDE]["bins"], slices[WEEK_OPEN]["bins"], slices[WEEK_CLOSE]["bins"])
            for index, (a, b, c) in enumerate(parts):
                lines.append(
                    f"| {lp.bin_label(index)} | {a['n']} | {_pct(a['mean_predicted'])} | {_pct(a['observed'])} "
                    f"| {b['n']} | {_pct(b['mean_predicted'])} | {_pct(b['observed'])} "
                    f"| {c['n']} | {_pct(c['mean_predicted'])} | {_pct(c['observed'])} |"
                )
        lines += _time_of_day_lines((stored.get("time_of_day_record") or {}).get(window))
        lines += _inside_bins_lines((stored.get("inside_bins_record") or {}).get(window))
        lines += [
            "",
            "Side test (hit rate up / down; z clustered by UTC day decides, z naive for comparison):",
            "",
            "| x (ATR) | n up | n down | up | down | z | z naive | days |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for index, test in enumerate(entry["side_test"]):
            lines.append(
                f"| {lp.bin_label(index)} | {test['n_up']} | {test['n_down']} | {_pct(test['rate_up'])} "
                f"| {_pct(test['rate_down'])} | {_num(test['z'], 2)} | {_num(test.get('z_naive'), 2)} "
                f"| {test.get('clusters', 'n/a')} |"
            )
    return "\n".join(lines) + "\n"


# --- training --------------------------------------------------------------------


def write_atomic(path: Path, text: str) -> None:
    """Write the file whole or not at all: a half-written file must never be read."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _describe(frame: pd.DataFrame, timeframe: str) -> dict[str, int]:
    gaps = cd.find_gaps(frame, timeframe)
    return {
        "from": int(frame["time"].iloc[0]),
        "to": int(frame["time"].iloc[-1]),
        "count": int(len(frame)),
        "holes": len(gaps),
        "missing": int(sum(g.missing for g in gaps)),
    }


def train(
    m15_path: Path,
    m1_path: Path,
    out_path: Path,
    report_path: Path | None,
    *,
    lookback: int = LOOKBACK,
    min_candles: int = MIN_CANDLES,
    purge_s: int = 0,
    workers: int = 1,
    symbol: str = "XAUUSDT",
    levels_fn: LevelsFn = structure_levels,
    clock: Callable[[], float] = time.time,
    out: Callable[[str], None] = print,
) -> int:
    """Read, build, measure, fit, write. Returns the process exit code."""
    try:
        m15 = read_candles(m15_path, TIMEFRAME)
        m1 = read_candles(m1_path, "M1")
    except (OSError, ValueError, KeyError) as error:
        out(f"STOPPED: the history could not be read: {error}. No model was written.")
        return 1
    if len(m15) < min_candles or m1.empty:
        out("STOPPED: too few candles. No model was written.")
        return 1
    out(f"M15: {len(m15)} closed candles, {utc(m15['time'].iloc[0])} to {utc(m15['time'].iloc[-1] + STEP)}")
    out(f"M1:  {len(m1)} closed candles, {utc(m1['time'].iloc[0])} to {utc(m1['time'].iloc[-1] + 60)}")
    started = time.perf_counter()
    decisions = decision_levels(m15, lookback=lookback, min_candles=min_candles, workers=workers, levels_fn=levels_fn)
    out(f"Levels at {len(decisions)} M15 closes in {time.perf_counter() - started:.1f} s ({workers} worker(s))")
    if decisions.empty:
        out("STOPPED: no decision time has enough candles. No model was written.")
        return 1
    examples, counts = build_examples(decisions, m1)
    if examples.empty:
        out("STOPPED: no example could be labelled. No model was written.")
        return 1
    metrics = lp.walk_forward(examples, purge_s)
    predictions = lp.walk_forward_predictions(examples, purge_s)
    for window, measured in metrics.items():  # the sliced record must be made of exactly the scored rows
        rows = predictions[predictions["window"] == window]
        again = lp.brier(rows["p"].to_numpy(dtype=float), rows["hit"].to_numpy(dtype=bool))
        if len(rows) != measured["n_test"] or (again is None) != (measured["brier"] is None) or (
            again is not None and abs(again - measured["brier"]) > 1e-12
        ):
            raise RuntimeError(f"window {window}: the listed walk-forward rows do not match the scored ones")
    model = lp.fit(examples, metrics)
    stored = {
        **model,
        "trained_at": int(clock()),
        "data_range": {
            "from": int(decisions["t"].iloc[0]),
            "to": int(decisions["t"].iloc[-1]),
            "m15": _describe(m15, TIMEFRAME),
            "m1": _describe(m1, "M1"),
        },
        "tf_for_levels": TIMEFRAME,
        "k": K,
        "level_rule": lp.LEVEL_RULE,  # untaken swings, windows the market is open through (the server checks it)
        "hours": sessions.HOURS_LABEL,
        "lookback": int(lookback),
        "min_candles": int(min_candles),
        "price_at_computation": "close of the M15 candle that ends at t",
        "source": {"source": "binance", "symbol": symbol},
        "examples": counts,
        # For the record only; the display rule never reads these.
        "session_record": session_record(predictions),
        "time_of_day_record": time_of_day_record(predictions),
        "inside_bins_record": inside_bins_record(predictions),
        "skill_interval": skill_interval(predictions),
    }
    lp.check_model(stored)  # what the web app will accept
    write_atomic(out_path, json.dumps(stored, allow_nan=False, indent=1))
    out("")
    for window, entry in stored["windows"].items():
        m = entry["metrics"] or {}
        shown = _shown_bins(entry)
        interval = stored["skill_interval"][window]
        slices = stored["session_record"][window]
        out(
            f"{window:>3}: {entry['n']} examples ({entry['sides']} sides), {m.get('n_folds', 0)} folds, "
            f"Brier {_num(m.get('brier'))} vs climatology {_num(m.get('brier_climatology'))}, "
            f"skill {_num(m.get('skill'))} (95% {_num(interval['lo'], 3)} to {_num(interval['hi'], 3)}; "
            f"rest of week {_num(slices[INSIDE]['skill'], 3)}, hour after the weekly open "
            f"{_num(slices[WEEK_OPEN]['skill'], 3)}, hour before the weekly close {_num(slices[WEEK_CLOSE]['skill'], 3)}) "
            f"-> {shown} bin(s) shown"
        )
    out(f"Model written to {out_path}")
    if report_path is not None:
        write_atomic(report_path, render_report(stored, decisions))
        out(f"Report written to {report_path}")
    out("A web app with the analysis panel re-reads the model file when it changes.")
    return 0


def default_workers() -> int:
    return max(1, min(8, (os.cpu_count() or 2) // 2))


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--m15", type=Path, default=DEFAULT_M15, help="stored M15 history (read only)")
    parser.add_argument("--m1", type=Path, default=DEFAULT_M1, help="stored M1 history (read only)")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="model file to write")
    parser.add_argument("--report", type=Path, default=None, help="report to write (default docs/reports/<date>-levelprob-research.md)")
    parser.add_argument("--no-report", action="store_true", help="write the model only")
    parser.add_argument(
        "--lookback", type=int, default=LOOKBACK,
        help=f"M15 candles behind each decision (default {LOOKBACK}, the server's window; with "
        "TRADEPILOT_HISTORY_CANDLES below it, pass that number)",
    )  # fmt: skip
    parser.add_argument("--purge", type=int, default=0, help="purge gap in seconds (at least the window is always kept)")
    parser.add_argument("--workers", type=int, default=default_workers(), help="processes for the level building")
    args = parser.parse_args(argv)
    lookback = args.lookback  # never read from .env: the server checks it against its own window
    if lookback < MIN_CANDLES or args.workers < 1 or args.purge < 0:
        parser.error(f"--lookback must be at least {MIN_CANDLES}, --workers at least 1, --purge not negative")
    report = None
    if not args.no_report:
        report = args.report or Path("docs/reports") / f"{datetime.now(timezone.utc):%Y-%m-%d}-levelprob-research.md"
    return train(args.m15, args.m1, args.out, report, lookback=lookback, purge_s=args.purge, workers=args.workers)


if __name__ == "__main__":
    raise SystemExit(main())
