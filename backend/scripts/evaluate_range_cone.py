"""Score chart range forecasts at UTC midnight using consecutive M1 files from one feed."""

from __future__ import annotations

import argparse
import json
from datetime import date, datetime, time, timezone
from pathlib import Path

import pandas as pd

from backend.app.core import candles, rangecone


def evaluate(bars: pd.DataFrame, start: int, stop: int, tf: str = "H1") -> dict:
    """Use only earlier bars for each forecast and score complete, non-overlapping future windows."""
    bands = {"50": ("p25", "p75"), "80": ("p10", "p90"), "95": ("p025", "p975")}
    covered = dict.fromkeys(bands, 0)
    touches = {side: {"forecasts": 0, "hits": 0, "sum_probability": 0.0} for side in ("upper", "lower")}
    days = pd.Series(range(start, stop, 86400), dtype="int64")
    origins = days[candles.opens(days, tf).eq(days)]
    steps = rangecone.HORIZON_STEPS[tf]
    times = bars.time.to_numpy()
    scored = 0
    next_origin = start
    for origin in origins:
        if origin < next_origin:
            continue
        split = int(times.searchsorted(origin))
        history = bars.iloc[max(0, split - steps * rangecone.MAX_SAMPLES - 1):split]
        forecast = rangecone.forecast(history, now=origin, tf=tf)
        if not forecast["available"]:
            continue
        expected_opens = [point["time"] for point in forecast["points"][:-1]]
        future = bars.iloc[split:split + steps]
        if future.time.tolist() != expected_opens or not future.closed.all():
            continue
        closing = future.close.iat[-1]
        terminal = forecast["points"][-1]
        next_origin = terminal["time"]
        scored += 1
        for name, (lower, upper) in bands.items():
            covered[name] += int(terminal[lower] <= closing <= terminal[upper])
        for target in forecast["targets"]:
            side = target["side"]
            hit = future.high.max() >= target["price"] if side == "upper" else future.low.min() <= target["price"]
            touches[side]["forecasts"] += 1
            touches[side]["hits"] += int(hit)
            touches[side]["sum_probability"] += target["probability"]
    return {"origins": len(origins), "scored": scored, "covered": covered, "touches": touches}


def midnight_utc(day: date) -> int:
    return int(datetime.combine(day, time.min, tzinfo=timezone.utc).timestamp())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--m1", type=Path, nargs="+", required=True, help="Ordered UTC OHLC minute CSV files")
    parser.add_argument("--tf", choices=candles.CHART_TIMEFRAMES, default="H1", help="Selected chart interval")
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--stop", type=date.fromisoformat, required=True, help="Exclusive end date (UTC)")
    args = parser.parse_args()
    if args.stop <= args.start:
        parser.error("--stop must be after --start")
    minutes = pd.concat([pd.read_csv(path) for path in args.m1], ignore_index=True)
    if args.tf == "M1":
        bars = candles.validate(minutes, "M1")
    else:
        bars, _ = candles.resample(minutes, "M1", args.tf)
    result = evaluate(bars, midnight_utc(args.start), midnight_utc(args.stop), args.tf)
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
