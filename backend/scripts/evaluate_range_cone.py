"""Score range and direction at UTC midnight or every horizon using continuous M1 history."""

from __future__ import annotations

import argparse
import json
import math
from datetime import date, datetime, time, timezone
from pathlib import Path

import pandas as pd

from backend.app.core import candles, rangecone


def _origins(start: int, stop: int, tf: str, every_horizon: bool, *, steps: int | None = None):
    if not every_horizon:
        days = pd.Series(range(start, stop, 86400), dtype="int64")
        return days[candles.opens(days, tf).eq(days)]
    first = candles.opens(pd.Series([start]), tf)
    if first.iat[0] < start:
        first = candles.following(first, tf)
    if first.iat[0] >= stop:
        return []
    if steps is None:
        steps = rangecone.HORIZON_STEPS[tf]
    if tf in candles.MONTH_TIMEFRAMES:
        offset = pd.offsets.MonthBegin(steps * candles.MONTH_TIMEFRAMES[tf])
        stamps = pd.date_range(pd.Timestamp(int(first.iat[0]), unit="s", tz="UTC"),
                               pd.Timestamp(stop, unit="s", tz="UTC"), freq=offset, inclusive="left")
        return [int(stamp.timestamp()) for stamp in stamps]
    return range(int(first.iat[0]), stop, steps * candles.timeframe_seconds(tf))


def evaluate(bars: pd.DataFrame, start: int, stop: int, tf: str = "H1", *, every_horizon: bool = False,
             four_hour: bool = False) -> dict:
    """Use only earlier bars for each forecast and score complete, non-overlapping future windows."""
    bands = {"50": ("p25", "p75"), "80": ("p10", "p90"), "95": ("p025", "p975")}
    covered = dict.fromkeys(bands, 0)
    touches = {side: {"forecasts": 0, "hits": 0, "sum_probability": 0.0} for side in ("upper", "lower")}
    if four_hour and tf not in rangecone.FOUR_HOUR_STEPS:
        raise ValueError("The four-hour chart projection requires a minute interval")
    steps = rangecone.FOUR_HOUR_STEPS[tf] if four_hour else rangecone.HORIZON_STEPS[tf]
    origins = _origins(start, stop, tf, every_horizon, steps=steps)
    options = {"four_hour": True} if four_hour else {}
    times = bars.time.to_numpy()
    scored = 0
    calls = hits = always_up_hits = actual_flat = abstentions = 0
    absolute_error = unchanged_error = band_score = 0.0
    next_origin = start
    for origin in origins:
        if origin < next_origin:
            continue
        split = int(times.searchsorted(origin))
        history = bars.iloc[max(0, split - steps * rangecone.MAX_SAMPLES - 1):split]
        forecast = rangecone.forecast(history, now=origin, tf=tf, **options)
        if not forecast["available"]:
            continue
        expected_opens = [point["time"] for point in forecast["points"][:-1]]
        future = bars.iloc[split:split + steps]
        if future.time.tolist() != expected_opens or not future.closed.all():
            continue
        closing = future.close.iat[-1]
        terminal = forecast["points"][-1]
        if every_horizon and terminal["time"] > stop:
            continue
        next_origin = terminal["time"]
        scored += 1
        anchor, median = forecast["anchor"], terminal["p50"]
        if closing == anchor:
            actual_flat += 1
        elif math.isclose(median, anchor, rel_tol=1e-14):
            abstentions += 1
        else:
            calls += 1
            hits += int((median > anchor) == (closing > anchor))
            always_up_hits += int(closing > anchor)
        to_bps = 10_000 / anchor
        absolute_error += abs(closing - median) * to_bps
        unchanged_error += abs(closing - anchor) * to_bps
        # Central 80% interval score penalises width plus 2/0.2 times the outside distance.
        lo, hi = terminal["p10"], terminal["p90"]
        band_score += (hi - lo + 10 * max(lo - closing, closing - hi, 0)) * to_bps
        for name, (lower, upper) in bands.items():
            covered[name] += int(terminal[lower] <= closing <= terminal[upper])
        for target in forecast["targets"]:
            side = target["side"]
            hit = future.high.max() >= target["price"] if side == "upper" else future.low.min() <= target["price"]
            touches[side]["forecasts"] += 1
            touches[side]["hits"] += int(hit)
            touches[side]["sum_probability"] += target["probability"]
    return {"origins": len(origins), "scored": scored, "covered": covered, "touches": touches,
            "direction": {"calls": calls, "hits": hits, "always_up_hits_on_same_calls": always_up_hits,
                          "actual_flat": actual_flat, "abstentions_on_nonflat": abstentions},
            "median_mae_bps": absolute_error / scored if scored else None,
            "unchanged_mae_bps": unchanged_error / scored if scored else None,
            "interval_score_80_bps": band_score / scored if scored else None}


def midnight_utc(day: date) -> int:
    return int(datetime.combine(day, time.min, tzinfo=timezone.utc).timestamp())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--m1", type=Path, nargs="+", required=True, help="Ordered UTC OHLC minute CSV files")
    parser.add_argument("--tf", choices=candles.CHART_TIMEFRAMES, default="H1", help="Selected chart interval")
    parser.add_argument("--four-hour", action="store_true",
                        help="Use the chart's four-hour projection on minute intervals (4h30 on M45)")
    parser.add_argument("--every-horizon", action="store_true",
                        help="Score complete, successive non-overlapping horizons across all UTC hours")
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--stop", type=date.fromisoformat, required=True, help="Exclusive end date (UTC)")
    args = parser.parse_args()
    if args.stop <= args.start:
        parser.error("--stop must be after --start")
    if args.four_hour and args.tf not in rangecone.FOUR_HOUR_STEPS:
        parser.error("--four-hour requires a minute interval for --tf")
    minutes = pd.concat([pd.read_csv(path) for path in args.m1], ignore_index=True)
    if args.tf == "M1":
        bars = candles.validate(minutes, "M1")
    else:
        bars, _ = candles.resample(minutes, "M1", args.tf)
    result = evaluate(bars, midnight_utc(args.start), midnight_utc(args.stop), args.tf,
                      every_horizon=args.every_horizon, four_hour=args.four_hour)
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
