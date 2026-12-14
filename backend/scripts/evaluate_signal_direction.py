"""Evaluate a fixed 70% confidence filter on the existing six-timeframe BUY/SELL episodes."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
import time
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from backend.app import selective
from backend.app.core import forecast, multiframe, rangecone, smc
from backend.scripts.signal_direction_data import FEATURE_COLUMNS, read_minutes, signal_dataset


TRAIN_START, CAL_START, TEST_START, TEST_END = selective.SPLITS
CUTOFF = selective.CUTOFF
DAY = selective.DAY
MIN_FIT_ROWS = 30


def _window(events: pd.DataFrame, start: int, stop: int) -> pd.DataFrame:
    rows = events.loc[events.signal_time.ge(start) & events.signal_time.lt(stop)].copy()
    rows["scored"] = rows.target_time.le(stop) & rows.outcome.isin(["correct", "wrong", "flat"])
    return rows


def _inputs(rows, columns=FEATURE_COLUMNS):
    return rows.loc[:, list(columns)].to_numpy(dtype=float), rows.side.to_numpy(), rows.timeframe.to_numpy()


def _fit(train: pd.DataFrame, calibration: pd.DataFrame, columns=FEATURE_COLUMNS) -> dict | None:
    """Fit one success classifier on the train split and its probability mapping on the next split."""
    for split in (train, calibration):
        if len(split) < MIN_FIT_ROWS or split.outcome.eq("correct").nunique() != 2:
            return None
    raw = train.loc[:, list(columns)].replace([np.inf, -np.inf], np.nan)
    median = raw.median().fillna(0.)
    imputed = raw.fillna(median)
    mean, scale = imputed.mean(), imputed.std(ddof=0)
    scale = scale.where(scale > 1e-12, 1.)

    def design(rows):
        return selective.design(*_inputs(rows, columns), median.to_numpy(), mean.to_numpy(), scale.to_numpy())

    weights = forecast._logistic(design(train), train.outcome.eq("correct").to_numpy(), strength=0.01)
    calibration_logits = design(calibration) @ weights
    calibration_design = np.column_stack([np.ones(len(calibration)), calibration_logits])
    intercept, slope = forecast._logistic(
        calibration_design, calibration.outcome.eq("correct").to_numpy(), strength=0.001
    )
    return {"median": median.tolist(), "mean": mean.tolist(), "scale": scale.tolist(),
            "weights": weights.tolist(), "calibration": [float(intercept), float(slope)]}


def _daily_counts(rows: pd.DataFrame, test_start: int, test_days: int):
    scored = rows[rows.scored]
    day = ((scored.signal_time.to_numpy() - test_start) // DAY).astype(int)
    return (np.bincount(day, minlength=test_days),
            np.bincount(day[scored.outcome.eq("correct").to_numpy()], minlength=test_days))


def _accuracy(rows: pd.DataFrame, test_start: int, test_days: int) -> dict:
    totals, wins = _daily_counts(rows, test_start, test_days)
    censored = int(rows.target_time.gt(test_start + test_days * DAY).sum())
    unresolved = len(rows) - int(totals.sum()) - censored
    record = selective.evidence(totals, wins, unresolved)
    return {**record, "issued": len(rows), "end_censored": censored,
            "flat": int((rows.scored & rows.outcome.eq("flat")).sum()),
            "unresolved_or_outside": len(rows) - record["scored"]}


def _check_archive(closed_minutes, start: int, stop: int, source: str) -> None:
    if stop > time.time():
        raise ValueError("the test period has not ended yet")
    if closed_minutes is None or len(closed_minutes) == 0:
        raise ValueError("export requires the archive's closed M1 timestamps")
    # The chart consumes every Binance minute, even when paper entry is disabled.
    # For spot feeds, only gaps within the configured broker session are required.
    expected = np.arange(start, stop, 60, dtype=np.int64)
    missing = np.setdiff1d(expected, closed_minutes, assume_unique=True)
    if source != "binance" and len(missing):
        missing = missing[smc.broker_open(missing)]
    if len(missing):
        first = datetime.fromtimestamp(int(missing[0]), tz=timezone.utc).isoformat()
        raise ValueError(f"archive lacks {len(missing)} required closed M1 candles, first missing at {first}")


def evaluate(events: pd.DataFrame, *, model_out: Path | None = None, source: str = "", symbol: str = "",
             splits=selective.SPLITS, closed_minutes=None) -> dict:
    """Use the declared chronological windows. Only fully matured outcomes may enter a fit."""
    train_start, cal_start, test_start, test_end = selective.validate_splits(splits)
    if model_out is not None or closed_minutes is not None:
        _check_archive(closed_minutes, train_start, test_end, source)
    test_days = (test_end - test_start) // DAY
    train = _window(events, train_start, cal_start)
    calibration = _window(events, cal_start, test_start)
    test = _window(events, test_start, test_end)
    params = _fit(train[train.scored], calibration[calibration.scored])
    raw, sides, tfs = _inputs(test)
    chances = None if params is None else selective.predict(params, raw, sides, tfs)
    test["timely"] = np.isfinite(raw).all(axis=1) & selective.aligned_close(test)
    test["selected"] = False if chances is None else test.timely & (chances >= CUTOFF)
    metrics, held = {}, {}
    for tf in ("all", *multiframe.TIMEFRAMES):
        rows = test if tf == "all" else test[test.timeframe.eq(tf)]
        kept = rows[rows.selected]
        metrics[tf] = {"all": _accuracy(rows, test_start, test_days),
                       "timing_only": _accuracy(rows[rows.timely], test_start, test_days),
                       "selected": _accuracy(kept, test_start, test_days),
                       "selection_fraction": len(kept) / len(rows) if len(rows) else None}
        if tf != "all":
            totals, wins = _daily_counts(kept, test_start, test_days)
            held[tf] = {"issued": len(rows), "selected_issued": len(kept),
                        "end_censored": metrics[tf]["selected"]["end_censored"],
                        "scored_by_day": totals.tolist(), "correct_by_day": wins.tolist()}
    split_counts = {
        name: {"issued": len(rows), "scored": int(rows.scored.sum()),
               "correct": int((rows.scored & rows.outcome.eq("correct")).sum())}
        for name, rows in (("train", train), ("calibration", calibration), ("test", test))
    }
    if model_out is not None:
        if params is None:
            raise ValueError("insufficient history to export fitted coefficients")
        model = {"version": selective.VERSION, "feed": {"source": source, "symbol": symbol},
                 "cutoff": CUTOFF, "splits_utc": list(splits), "features": list(FEATURE_COLUMNS),
                 "coefficient_order": list(selective.COEFFICIENT_NAMES),
                 "horizon_steps": {tf: rangecone.HORIZON_STEPS[tf] for tf in multiframe.TIMEFRAMES},
                 "fits": {k: split_counts[k] for k in ("train", "calibration")}, "parameters": params, "holdout": held}
        selective.check_model(model, source, symbol)
        data = json.dumps(model, allow_nan=False, separators=(",", ":"))
        model_out.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf8", dir=model_out.parent, delete=False) as temp:
                temporary = Path(temp.name)
                temp.write(data)
            os.replace(temporary, model_out)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    return {"cutoff": CUTOFF, "minimum_scored_calls": selective.MIN_SCORED_CALLS,
            "minimum_scored_days": selective.MIN_SCORED_DAYS,
            "model_fitted": chances is not None, "splits_utc": list(splits), "splits": split_counts,
            "maximum_test_confidence": float(np.max(chances)) if chances is not None and len(chances) else None,
            "holdout": metrics}


def _utc_date(value: str) -> int:
    try:
        day = date.fromisoformat(value)
        if day.isoformat() != value:
            raise ValueError
    except ValueError:
        raise argparse.ArgumentTypeError("expected UTC date YYYY-MM-DD") from None
    return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--m1", type=Path, nargs="+", required=True, help="Ordered UTC M1 CSV files from one feed")
    parser.add_argument("--model-out", type=Path, help="Atomically export this fitted filter and held-out evidence")
    parser.add_argument("--source", help="Exact configured feed that supplied the CSVs")
    parser.add_argument("--symbol", help="Exact instrument of the supplied CSVs")
    for name, default in zip(("train-start", "cal-start", "test-start", "test-end"), selective.SPLITS):
        kind = "exclusive end" if name == "test-end" else "inclusive start"
        parser.add_argument(f"--{name}", type=_utc_date, default=default, metavar="YYYY-MM-DD",
                            help=f"UTC {kind}, default {datetime.fromtimestamp(default, timezone.utc):%Y-%m-%d}")
    args = parser.parse_args()
    if args.model_out is not None and not (args.source and args.symbol):
        parser.error("--model-out requires --source and --symbol")
    try:
        splits = selective.validate_splits((args.train_start, args.cal_start, args.test_start, args.test_end))
        minutes = read_minutes(args.m1)
        events = signal_dataset(minutes)  # validates OHLC, closed flags and chronological M1 timestamps
        closed = minutes.loc[minutes["closed"], "time"] if "closed" in minutes else minutes["time"]
        result = evaluate(events, model_out=args.model_out, source=args.source, symbol=args.symbol,
                          splits=splits, closed_minutes=closed.to_numpy(dtype=np.int64))
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
