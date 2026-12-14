"""Compare two pre-specified stop rules on real, closed M1 history in the chart's shared simulator.

Example: python -m backend.scripts.compare_timeframe_stops --m1 data/xau_m1.csv --cost 0.30 --output data/stops.json
CSV columns: time (UTC Unix seconds), open, high, low, close. Optional native files
--m5, --m15, --m30, --h1 and --h4 can supply a longer warmup; otherwise the
higher timeframes are built only from complete, gap-free buckets of the M1 file.
All supplied series must belong to the same instrument and feed. No news filter
is replayed without a point-in-time news archive. Market hours and all price
conditions are the same for both policies. The original comparison used M1/M5/M15 entries.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pandas as pd

from backend.app.core import candles, multiframe, simulate
from backend.app.core.backtest import max_drawdown

STUDY_ENTRY_TIMEFRAMES = ("M1", "M5", "M15")


def metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Per-entry cohort; a position held across the split belongs to the cohort where it began."""
    settled = [row["outcome"] for row in rows if row["outcome"]["exit_reason"] in (simulate.EXIT_TP, simulate.EXIT_SL)]
    settled.sort(key=lambda outcome: outcome["exit_time"])
    net = [outcome["net_r"] for outcome in settled]
    tp = sum(outcome["exit_reason"] == simulate.EXIT_TP for outcome in settled)
    sl = len(settled) - tp
    swing = sum(row["stop_basis"] == multiframe.SWING_STOP for row in rows)
    return {
        "accepted": len(rows), "resolved": len(settled), "tp": tp, "sl": sl,
        "sl_share": sl / len(settled) if settled else None,
        "mean_net_r": sum(net) / len(net) if net else None,
        "max_drawdown_r": max_drawdown(net) if net else None,
        "uncertain": sum(row["outcome"]["state"] == simulate.UNCERTAIN for row in rows),
        "no_entry": sum(row["outcome"]["state"] == simulate.NO_ENTRY for row in rows),
        "open": sum(row["outcome"]["state"] == simulate.OPEN for row in rows),
        "pending_entry": sum(row["outcome"]["state"] == simulate.PENDING_ENTRY for row in rows),
        "swing_stops": swing, "swing_share": swing / len(rows) if rows else None,
    }


def comparison(frames: dict[str, pd.DataFrame], cost: float) -> dict[str, Any]:
    minute = candles.validate(frames["M1"], "M1")
    minute = minute[minute["closed"]]
    if minute.empty:
        raise ValueError("at least one closed M1 bar is required")
    end = int(minute["time"].iloc[-1]) + 60
    all_frames = {tf: frames[tf] if tf in frames else candles.aggregate(minute, "M1", tf)
                  for tf in multiframe.TIMEFRAMES}
    prepared = multiframe.prepare(all_frames, now=end)
    starts = [None if data.table.empty else data.table["score"].first_valid_index() for data in prepared.values()]
    if any(start is None for start in starts):
        raise ValueError("need 300 consecutive closed candles in each of the six timeframes")
    start = int(max(starts))
    if start >= end:
        raise ValueError("insufficient history after all six timeframes have warmed up")
    # Pre-specified final 30% by elapsed UTC minutes after warmup, independent of entries and outcomes.
    holdout = start + ((end - start) // 60 * 7 // 10) * 60
    policies = {}
    for policy in (multiframe.ATR_STOP, multiframe.SWING_STOP):
        rows, _ = multiframe.replay(prepared, now=end, checkpoint={"at": start - 60}, cost_usd=cost,
                                    stop_policy=policy, entry_timeframes=STUDY_ENTRY_TIMEFRAMES)
        held_out = [r for r in rows if r["signal_time"] >= holdout]
        policies[policy] = {
            "all": metrics(rows), "holdout": metrics(held_out),
            "holdout_by_timeframe": {
                tf: metrics([r for r in held_out if r["timeframe"] == tf]) for tf in STUDY_ENTRY_TIMEFRAMES
            },
        }
    base, swing = (policies[p]["holdout"] for p in (multiframe.ATR_STOP, multiframe.SWING_STOP))
    enough = min(base["resolved"], swing["resolved"]) >= 100
    passed = enough and swing["sl_share"] < base["sl_share"] and swing["mean_net_r"] > base["mean_net_r"] and (
        swing["max_drawdown_r"] <= base["max_drawdown_r"])
    return {"history_start": int(minute["time"].iat[0]), "evaluation_start": start, "holdout_start": holdout,
            "observed_at": end, "closed_m1": len(minute), "cost_per_round_trip": cost,
            "missing_m1_bars": (end - int(minute["time"].iat[0])) // 60 - len(minute),
            "holdout_share": .30, "required_resolved_per_policy": 100,
            "baseline_stop_atr": 1.5, "target_atr": 2.0,
            "candidate": {"swing_k": multiframe.SWING_K, "max_age_bars": multiframe.MAX_PIVOT_AGE,
                          "beyond_pivot_atr": multiframe.PIVOT_BUFFER,
                          "min_stop_atr": multiframe.MIN_STOP_ATR, "max_stop_atr": multiframe.MAX_STOP_ATR},
            "policies": policies, "passes_adoption_rule": passed}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for tf in multiframe.TIMEFRAMES:
        parser.add_argument("--" + tf.lower(), type=Path, required=tf == "M1")
    parser.add_argument("--cost", type=float, default=.30, help="Estimated round-trip cost per unit of price")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    files = {tf: getattr(args, tf.lower()) for tf in multiframe.TIMEFRAMES if getattr(args, tf.lower())}
    report = comparison({tf: pd.read_csv(path) for tf, path in files.items()}, args.cost)
    result = json.dumps(report, indent=2, allow_nan=False)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(result + "\n", encoding="utf-8")
    print(result)


if __name__ == "__main__":
    main()
