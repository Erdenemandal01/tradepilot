"""Compare the current BUY/SELL filter with a fixed nonlinear variant offline."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from backend.app import selective
from backend.scripts import evaluate_signal_direction as audit
from backend.scripts.signal_direction_data import FEATURE_COLUMNS, read_minutes, signal_dataset


def interactions(rows: pd.DataFrame) -> pd.DataFrame:
    """Use only the proposed direction's signed features at the decision close."""
    return rows.assign(
        extension_atr=(rows.ema20_distance_atr - selective.MAX_EMA_DISTANCE_ATR).clip(lower=0),
        body_fraction=rows.body_atr * rows.atr_fraction,
        context_momentum=rows.return_4_atr * np.minimum(rows.h1_score, rows.h4_score),
    )


def _scores(rows: pd.DataFrame, probability: np.ndarray) -> dict:
    scored = rows.scored.to_numpy(dtype=bool)
    chance = probability[scored]
    if not len(chance):
        return {"scored": 0, "brier": None, "log_loss": None, "maximum": None}
    correct = rows.outcome.eq("correct").to_numpy()[scored]
    # selective.predict bounds its logits, so the probabilities are strictly inside (0, 1).
    loss = -np.where(correct, np.log(chance), np.log1p(-chance))
    return {"scored": len(chance), "brier": float(np.mean((chance - correct) ** 2)),
            "log_loss": float(loss.mean()), "maximum": float(chance.max())}


def compare(events: pd.DataFrame, splits=selective.SPLITS) -> dict:
    train_start, cal_start, test_start, test_end = selective.validate_splits(splits)
    all_rows = interactions(events)
    train = audit._window(all_rows, train_start, cal_start)
    calibration = audit._window(all_rows, cal_start, test_start)
    test = audit._window(all_rows, test_start, test_end)
    timely = np.isfinite(audit._inputs(test)[0]).all(axis=1) & selective.aligned_close(test)
    extra = ("extension_atr", "body_fraction", "context_momentum")
    result = {"splits_utc": list(splits), "cutoff": selective.CUTOFF}
    for name, columns in (("current", FEATURE_COLUMNS), ("nonlinear", FEATURE_COLUMNS + extra)):
        params = audit._fit(train[train.scored], calibration[calibration.scored], columns)
        if params is None:
            raise ValueError("insufficient training or calibration data")
        probability = selective.predict(params, *audit._inputs(test, columns))
        if not np.isfinite(probability).all():
            raise ValueError("invalid predicted probability")
        selected = test[timely & (probability >= selective.CUTOFF)]
        result[name] = {
            "raw": _scores(test, probability),
            "timely": _scores(test[timely], probability[timely]),
            "selected": audit._accuracy(selected, test_start, (test_end - test_start) // selective.DAY),
        }
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--m1", type=Path, nargs="+", required=True, help="Ordered UTC M1 CSV files from one feed")
    parser.add_argument("--source", required=True, help="Archive source for market-hours checks")
    for name, default in zip(("train-start", "cal-start", "test-start", "test-end"), selective.SPLITS):
        parser.add_argument(f"--{name}", type=audit._utc_date, default=default, metavar="YYYY-MM-DD")
    args = parser.parse_args()
    try:
        splits = selective.validate_splits((args.train_start, args.cal_start, args.test_start, args.test_end))
        minutes = read_minutes(args.m1)
        events = signal_dataset(minutes)
        closed = minutes.loc[minutes.closed, "time"] if "closed" in minutes else minutes.time
        audit._check_archive(closed.to_numpy(dtype=np.int64), splits[0], splits[-1], args.source)
        print(json.dumps(compare(events, splits), indent=2, allow_nan=False))
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
