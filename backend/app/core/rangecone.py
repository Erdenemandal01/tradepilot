"""Empirical price ranges of the seven days after a confirmed daily close (the page's «7 хоног»).

Each percentile describes closes that many daily candles ahead. Target touches
use the highs and lows from complete, non-overlapping historical paths.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from backend.app.core import candles


# The week panel uses D1's. The signal direction model and its evaluation were
# made with those of the paper account's intervals (selective.py, scripts/).
HORIZON_STEPS = {
    "M1": 30, "M5": 6, "M15": 4, "M30": 2, "H1": 24, "H4": 6, "D1": 7,
}
TIMEFRAME = "D1"
STEPS = HORIZON_STEPS[TIMEFRAME]
DAY = candles.timeframe_seconds(TIMEFRAME)
HORIZON = {"timeframe": TIMEFRAME, "horizon_steps": STEPS, "horizon_seconds": STEPS * DAY}
MAX_SAMPLES = 60
MIN_SAMPLES = 30
QUANTILES = {"p025": .025, "p10": .10, "p25": .25, "p50": .50, "p75": .75, "p90": .90, "p975": .975}


def unavailable(reason: str, *, as_of: int | None = None, samples: int = 0) -> dict[str, Any]:
    return {"available": False, "reason": reason, "as_of": as_of, "anchor": None, **HORIZON,
            "samples": samples, "points": [], "targets": []}


def _swing_steps(prices: np.ndarray) -> list[int]:
    """Simplify the projected curve without adding reversals or changing the endpoints."""
    delta = np.diff(prices)
    moves = np.flatnonzero(delta)
    # Across a plateau use the last unchanged close before the reversal.
    turns = moves[1:][np.diff(np.sign(delta[moves])) != 0]
    steps = [0, *turns.tolist(), len(prices) - 1]
    # Merge the weakest opposing swings first. Retain up to five pivots,
    # ignoring fluctuations below one sixth of the path's full price range.
    minimum = np.ptp(prices) / 6
    while len(steps) > 2:
        legs = np.abs(np.diff(prices[steps]))
        weakest = int(legs.argmin())
        if len(steps) <= 7 and legs[weakest] >= minimum and legs[weakest] > 0:
            break
        del steps[max(1, weakest):min(len(steps) - 1, weakest + 2)]
    return steps


MIN_PAIRS = 20


def _project(relative: np.ndarray, valid: np.ndarray, recent: np.ndarray, base: float,
             points: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Fit one direct regularized regression per future close, all with the same inputs.

    Each training pair runs from one complete context to its immediate successor.
    The last context can be a known training outcome but is only a predictor at
    inference. Missing windows cannot become neighbours by dropping rows.
    """
    pairs = np.flatnonzero(np.diff(np.flatnonzero(valid)) == 1)
    n = len(pairs)
    if not valid[-1] or n < MIN_PAIRS:
        return None
    moves = np.log(relative[:, :, 0])
    fast = STEPS // 4
    net = moves[:, -1]
    momentum = net - moves[:, -fast - 1]
    high = np.log(relative[:, :, 1].max(axis=1))
    low = np.log(relative[:, :, 2].min(axis=1))
    spread = high - low
    location = (net - (high + low) / 2) / np.maximum(spread, 1e-10)
    features = np.column_stack((net, momentum, spread, location))
    train = features[pairs]
    scale = np.maximum(train.std(axis=0), 1e-8)
    z = np.clip((features - train.mean(axis=0)) / scale, -2.5, 2.5)
    x = z[pairs] - z[pairs].mean(axis=0)
    query = z[-1] - z[pairs].mean(axis=0)
    # Downweight isolated shocks and shrink towards an unchanged price. Solve
    # once in feature space instead of fitting hundreds of independent models.
    y = moves[pairs + 1]
    lower, upper = np.quantile(y, [.05, .95], axis=0)
    y = np.clip(y, lower, upper)
    weights = x @ np.linalg.solve(x.T @ x + 2 * n * np.eye(x.shape[1]), query)
    fitted = .25 * y.mean(axis=0) + weights @ y
    fitted = np.clip(fitted, np.minimum(lower, 0), np.maximum(upper, 0))
    anchor = points[0]["p50"]
    with np.errstate(over="ignore", under="ignore"):
        curve = np.r_[anchor, anchor * np.exp(fitted)]
    if not np.isfinite(curve).all() or (curve <= 0).any():
        return None
    return {
        "samples": n,
        "recent_change": float(anchor - base),
        "recent_range": float(recent[:, 1].max() - recent[:, 2].min()),
        "fast_steps": fast,
        "fast_change": float(anchor - recent[-fast - 1, 0]),
        "points": [{"step": i, "time": points[i]["time"], "price": float(curve[i])}
                   for i in _swing_steps(curve)],
    }


def forecast(bars: pd.DataFrame, *, now: int) -> dict[str, Any]:
    """Measure closing-price ranges and intraday touches using only confirmed past daily candles."""
    as_of = int(candles.opens(pd.Series([int(now)]), TIMEFRAME).iat[0])
    try:
        # A replay may contain bars newer than its clock. Even one labelled
        # closed by the source must wait for the full candle before it is usable.
        times = pd.to_numeric(bars["time"])
        frame = candles.validate(bars.loc[times.lt(as_of)], TIMEFRAME)
    except (KeyError, TypeError, ValueError, OverflowError):
        return unavailable("invalid_history")
    frame = frame[frame["closed"]]
    if frame.empty:
        return unavailable("insufficient_history")
    latest = int(frame["time"].iat[-1]) + DAY
    if latest != as_of:
        return unavailable("stale", as_of=latest)
    anchor = float(frame["close"].iat[-1])

    # The base candle precedes the first measured path. Reindexing leaves
    # missing observations as NaN without stitching across a chart gap.
    grid = as_of + np.arange(-MAX_SAMPLES * STEPS - 1, 0) * DAY
    ohlc = frame.set_index("time")[["close", "high", "low"]].reindex(grid).to_numpy(dtype=float)
    bases = ohlc[:-1:STEPS, 0]
    paths = ohlc[1:].reshape(MAX_SAMPLES, STEPS, 3)
    valid = np.isfinite(bases) & np.isfinite(paths).all(axis=(1, 2))
    samples = int(valid.sum())
    if samples < MIN_SAMPLES:
        return unavailable("insufficient_history", as_of=as_of, samples=samples)

    with np.errstate(over="ignore", under="ignore", invalid="ignore"):
        relative = paths[valid] / bases[valid, None, None]
        if not np.isfinite(relative).all() or (relative <= 0).any():
            return unavailable("invalid_history", as_of=as_of)
        bands = np.quantile(relative[:, :, 0], list(QUANTILES.values()), axis=0)
        levels = anchor * bands
    if not np.isfinite(levels).all() or (levels <= 0).any():
        return unavailable("invalid_history", as_of=as_of)

    times_ahead = as_of + np.arange(1, STEPS + 1) * DAY
    points = [{"step": 0, "time": as_of, **dict.fromkeys(QUANTILES, anchor)}]
    for i, (at, level) in enumerate(zip(times_ahead, levels.T), start=1):
        points.append({"step": i, "time": int(at), **dict(zip(QUANTILES, map(float, level)))})

    targets = []
    terminal = dict(zip(QUANTILES, bands[:, -1]))
    # Use the same historical relative level that generated the displayed price,
    # so an exact touch stays inclusive even after scaling by the current anchor.
    for side, key in (("upper", "p90"), ("lower", "p10")):
        price = points[-1][key]
        if side == "upper" and price > anchor:
            touches = relative[:, :, 1].max(axis=1) >= terminal[key]
        elif side == "lower" and price < anchor:
            touches = relative[:, :, 2].min(axis=1) <= terminal[key]
        else:
            continue
        hits = int(touches.sum())
        targets.append({"side": side, "price": price, "hits": hits, "total": samples, "probability": hits / samples})
    result = {"available": True, "reason": None, "as_of": as_of, "anchor": anchor, **HORIZON,
              "samples": samples, "points": points, "targets": targets}
    projection = _project(relative, valid, paths[-1], bases[-1], points)
    if projection is not None:
        result["projection"] = projection
    return result
