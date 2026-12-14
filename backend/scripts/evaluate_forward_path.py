"""Walk forward on M1, scoring the displayed line against each subsequent close."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from backend.app.core import candles, rangecone
from backend.scripts.evaluate_chart_outlook import CHECKPOINTS, STEPS, _score
from backend.scripts.evaluate_range_cone import midnight_utc


def _lines(cone: dict, origin: int) -> tuple[np.ndarray, np.ndarray]:
    """Check the projection clock and interpolate as the chart does, with no extrapolation."""
    pivots = cone["projection"]["points"]
    steps = [p["step"] for p in pivots]
    prices = np.array([p["price"] for p in pivots])
    if (cone["as_of"] != origin or not steps or steps[0] != 0 or steps[-1] != STEPS
            or prices[0] != cone["anchor"] or not np.isfinite(prices).all() or (prices <= 0).any()
            or (np.diff(steps) <= 0).any()
            or any(not isinstance(p["step"], int) or p["time"] != origin + p["step"] * 60 for p in pivots)):
        raise ValueError("inconsistent M1 projection")
    minutes = np.arange(1, STEPS + 1)
    # Reconstruct the four old dots from the raw bands even if the live estimate changes.
    anchor = cone["anchor"]
    old = [anchor + 0.25 * (cone["points"][step]["p50"] - anchor) for step in CHECKPOINTS]
    return np.interp(minutes, steps, prices), np.interp(minutes, (0, *CHECKPOINTS), [anchor, *old])


def evaluate(minutes: pd.DataFrame, start: int, stop: int) -> dict:
    """One forecast per disjoint 4h block. Each model gets the same complete future blocks."""
    bars = candles.validate(minutes, "M1")
    times = bars.time.to_numpy()
    origins = range(start, stop - STEPS * 60 + 1, STEPS * 60)
    observations = []
    pivots = Counter()
    missing_forecast = incomplete = 0
    for origin in origins:
        split = int(times.searchsorted(origin))
        history = bars.iloc[max(0, split - rangecone.MAX_SAMPLES * STEPS - 1):split]
        cone = rangecone.forecast(history, now=origin, tf="M1", four_hour=True)
        if not cone["available"] or not cone.get("projection"):
            missing_forecast += 1
            continue
        line, old = _lines(cone, origin)
        future = bars.iloc[split:split + STEPS]
        if not future.closed.all() or not np.array_equal(future.time.to_numpy(), origin + 60 * np.arange(STEPS)):
            incomplete += 1
            continue
        pivots[len(cone["projection"]["points"]) - 2] += 1
        observations.append((cone["anchor"], future.close.to_numpy(), line, old))

    result = {"origins": len(origins), "scored": len(observations), "unavailable": missing_forecast,
              "incomplete": incomplete, "interior_pivots": dict(sorted(pivots.items())),
              "minutes": {}, "whole_path_mae": {}}
    if observations:
        anchor, actual, line, old = map(np.asarray, zip(*observations))
        models = {"unchanged": np.broadcast_to(anchor[:, None], actual.shape), "previous": old, "projection": line}
        for name, estimated in models.items():
            result["whole_path_mae"][name] = float(np.abs(estimated - actual).mean())
        for step in CHECKPOINTS:
            observed = actual[:, step - 1]
            scores = {name: _score(anchor, observed, values[:, step - 1]) for name, values in models.items()}
            result["minutes"][str(step)] = {"actual_flat": int((observed == anchor).sum()), **scores}
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--m1", nargs="+", type=Path, required=True, help="Ordered UTC minute CSV files")
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--stop", type=date.fromisoformat, required=True, help="Exclusive UTC end date")
    args = parser.parse_args()
    if args.stop <= args.start:
        parser.error("--stop must be after --start")
    minutes = pd.concat([pd.read_csv(path) for path in args.m1], ignore_index=True)
    result = evaluate(minutes, midnight_utc(args.start), midnight_utc(args.stop))
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
