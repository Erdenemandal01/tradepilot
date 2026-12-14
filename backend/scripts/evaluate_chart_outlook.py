"""Compare M1 chart estimates at four checkpoints on non-overlapping four-hour windows."""

from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from backend.app.core import candles, rangecone
from backend.scripts.evaluate_range_cone import midnight_utc


STEPS = rangecone.FOUR_HOUR_STEPS["M1"]
CHECKPOINTS = (30, 60, 120, STEPS)


def _score(anchor, actual, estimate):
    """MAE includes every scored window. Direction excludes flat outcomes and abstentions."""
    error = np.abs(actual - estimate)
    calls = (actual != anchor) & ~np.isclose(estimate, anchor, rtol=1e-14, atol=0)
    hits = calls & ((estimate > anchor) == (actual > anchor))
    return {
        "mae": float(error.mean()),
        "mae_bps": float((error / anchor).mean() * 10_000),
        "calls": int(calls.sum()),
        "hits": int(hits.sum()),
    }


def evaluate(minutes: pd.DataFrame, start: int, stop: int) -> dict:
    """Replay the production cone at each boundary. Score only complete future M1 paths."""
    bars = candles.validate(minutes, "M1")
    times = bars.time.to_numpy()
    origins = range(start, stop - STEPS * 60 + 1, STEPS * 60)
    observations = {step: [] for step in CHECKPOINTS}
    for origin in origins:
        split = int(times.searchsorted(origin))
        history = bars.iloc[max(0, split - rangecone.MAX_SAMPLES * STEPS - 1):split]
        cone = rangecone.forecast(history, now=origin, tf="M1", four_hour=True)
        if not cone["available"]:
            continue
        future = bars.iloc[split:split + STEPS]
        if not future.closed.all() or future.time.tolist() != [p["time"] for p in cone["points"][:-1]]:
            continue
        for step, rows in observations.items():
            p = cone["points"][step]
            rows.append((cone["anchor"], future.close.iat[step - 1], p["p10"], p["p50"], p["p90"], p["estimate"]))

    results = {}
    for step, rows in observations.items():
        if not rows:
            continue
        anchor, actual, low, median, high, estimate = np.asarray(rows).T
        results[str(step)] = {
            "actual_flat": int((anchor == actual).sum()),
            "covered_80": int(((low <= actual) & (actual <= high)).sum()),
            "unchanged": _score(anchor, actual, anchor),
            "median": _score(anchor, actual, median),
            "outlook": _score(anchor, actual, estimate),
        }
    return {"origins": len(origins), "scored": len(observations[STEPS]), "minutes": results}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--m1", type=Path, nargs="+", required=True, help="Ordered UTC OHLC minute CSV files")
    parser.add_argument("--start", type=date.fromisoformat, required=True, help="First forecast day (UTC)")
    parser.add_argument("--stop", type=date.fromisoformat, required=True, help="Exclusive end date (UTC)")
    args = parser.parse_args()
    if args.stop <= args.start:
        parser.error("--stop must be after --start")
    minutes = pd.concat([pd.read_csv(path) for path in args.m1], ignore_index=True)
    result = evaluate(minutes, midnight_utc(args.start), midnight_utc(args.stop))
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
