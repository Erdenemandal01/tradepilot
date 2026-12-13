"""Empirical gold-feed range for the 24 hours after a confirmed hourly close.

At each horizon, percentiles describe the distribution of closes at that hour.
Touch counts use every subsequent hourly high or low in each historical path.
Only complete, non-overlapping paths starting at the same UTC hour are sampled.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from backend.app.core import candles


HOUR = 3600
HORIZON = 24
LOOKBACK_DAYS = 60
MIN_SAMPLES = 30
QUANTILES = {"p025": .025, "p10": .10, "p25": .25, "p50": .50, "p75": .75, "p90": .90, "p975": .975}


def unavailable(reason: str, *, as_of: int | None = None, samples: int = 0) -> dict[str, Any]:
    return {"available": False, "reason": reason, "as_of": as_of, "anchor": None,
            "horizon_hours": HORIZON, "samples": samples, "points": [], "targets": []}


def forecast(bars: pd.DataFrame, *, now: int) -> dict[str, Any]:
    """Estimate hourly central price ranges and historical touch rates from closed native H1 OHLC."""
    as_of = int(now) // HOUR * HOUR
    last_open = as_of - HOUR
    try:
        # A replay may contain bars newer than its clock. Even one labelled
        # closed by the source must wait for the full hour before it is usable.
        times = pd.to_numeric(bars["time"])
        frame = candles.validate(bars.loc[times.le(last_open)], "H1")
    except (KeyError, TypeError, ValueError, OverflowError):
        return unavailable("invalid_history")
    frame = frame[frame["closed"]]
    if frame.empty:
        return unavailable("insufficient_history")
    latest = int(frame["time"].iat[-1]) + HOUR
    if latest != as_of:
        return unavailable("stale", as_of=latest)
    anchor = float(frame["close"].iat[-1])

    # One extra base close precedes the 60 x 24 subsequent hourly candles.
    # Reindexing leaves holes as NaN; a path with any missing observation is dropped.
    first_open = last_open - LOOKBACK_DAYS * HORIZON * HOUR
    grid = np.arange(first_open, as_of, HOUR)
    ohlc = frame.set_index("time")[["close", "high", "low"]].reindex(grid).to_numpy(dtype=float)
    bases = ohlc[:-1:HORIZON, 0]
    paths = ohlc[1:].reshape(LOOKBACK_DAYS, HORIZON, 3)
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

    points = [{"hour": 0, "time": as_of, **dict.fromkeys(QUANTILES, anchor)}]
    for h, level in enumerate(levels.T, start=1):
        points.append({"hour": h, "time": as_of + h * HOUR, **dict(zip(QUANTILES, map(float, level)))})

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
    return {"available": True, "reason": None, "as_of": as_of, "anchor": anchor, "horizon_hours": HORIZON,
            "samples": samples, "points": points, "targets": targets}
