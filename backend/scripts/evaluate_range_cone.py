"""Walk the 24-hour cone forward at midnight UTC. Read consecutive M1 files for the same feed."""

from __future__ import annotations

import argparse
import json
from datetime import date, datetime, time, timezone
from pathlib import Path

import pandas as pd

from backend.app.core import candles, rangecone


def evaluate(hours: pd.DataFrame, start: int, stop: int) -> dict:
    """Score only complete future days. Each forecast can see candles closed at its origin."""
    bands = {"50": ("p25", "p75"), "80": ("p10", "p90"), "95": ("p025", "p975")}
    covered = dict.fromkeys(bands, 0)
    touches = {side: {"forecasts": 0, "hits": 0, "sum_probability": 0.0} for side in ("upper", "lower")}
    origins = range(start, stop, 86400)
    scored = 0
    for origin in origins:
        future = hours.loc[(hours.time >= origin) & (hours.time < origin + 86400)]
        if len(future) != 24 or not future.closed.all():
            continue
        forecast = rangecone.forecast(hours.loc[hours.time < origin], now=origin)
        if not forecast["available"]:
            continue
        closing = future.close.iat[-1]
        terminal = forecast["points"][-1]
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
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--stop", type=date.fromisoformat, required=True, help="Exclusive end date (UTC)")
    args = parser.parse_args()
    if args.stop <= args.start:
        parser.error("--stop must be after --start")
    minutes = pd.concat([pd.read_csv(path) for path in args.m1], ignore_index=True)
    hours = candles.aggregate(minutes, "M1", "H1")
    result = evaluate(hours, midnight_utc(args.start), midnight_utc(args.stop))
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
