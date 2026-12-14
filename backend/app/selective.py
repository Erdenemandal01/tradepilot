"""Validated directional confidence filter for closed, published BUY/SELL episodes."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from backend.app.core import candles, multiframe, rangecone
from backend.app.core.signal_direction_features import FEATURE_COLUMNS


# Version 1 measured selection before the closed-candle timing check.
VERSION = 2
CUTOFF = .70
MAX_EMA_DISTANCE_ATR = 1.
MIN_SCORED_CALLS = 100
MIN_SCORED_DAYS = 20
DAY = 86400
SPLITS = tuple(int(datetime(y, m, d, tzinfo=timezone.utc).timestamp()) for y, m, d in
               [(2026, 7, 1), (2026, 10, 1), (2026, 11, 1), (2026, 12, 13)])
TEST_DAYS = (SPLITS[-1] - SPLITS[-2]) // DAY
COEFFICIENT_NAMES = ("intercept", *FEATURE_COLUMNS, "BUY", *multiframe.TIMEFRAMES[1:])


def validate_splits(values) -> tuple[int, int, int, int]:
    if (not isinstance(values, (tuple, list)) or len(values) != 4 or
            any(type(v) is not int or not 0 < v <= candles.MAX_TIME or v % DAY for v in values) or
            any(left >= right for left, right in zip(values, values[1:]))):
        raise ValueError("train start, calibration start, test start and test end must be increasing UTC dates")
    return tuple(values)


def design(raw, sides, timeframes, median, mean, scale) -> np.ndarray:
    raw = np.asarray(raw, dtype=float)
    imputed = np.where(np.isfinite(raw), raw, median)
    numeric = np.clip((imputed - mean) / scale, -5., 5.)
    categories = [sides == "BUY", *(timeframes == tf for tf in multiframe.TIMEFRAMES[1:])]
    return np.column_stack([np.ones(len(raw)), numeric, *categories])


def predict(params, raw, sides, timeframes) -> np.ndarray:
    matrix = design(raw, sides, timeframes, params["median"], params["mean"], params["scale"])
    intercept, slope = params["calibration"]
    with np.errstate(over="ignore", invalid="ignore"):
        logits = intercept + slope * (matrix @ params["weights"])
        probability = 1. / (1. + np.exp(-np.clip(logits, -30., 30.)))
    return np.where(np.isfinite(logits), probability, np.nan)


def aligned_close(features):
    """Check a single episode or an archive. All distances are signed toward the proposed side."""
    distance = features["ema20_distance_atr"]
    return ((features["body_atr"] > 0) & (features["return_1_atr"] > 0) &
            (features["return_4_atr"] > 0) & (distance > 0) & (distance <= MAX_EMA_DISTANCE_ATR))


def _resampled_rates(totals: np.ndarray, wins: np.ndarray) -> np.ndarray:
    """Resample consecutive three-day blocks in batches, including days with no calls."""
    days = len(totals)
    rng = np.random.default_rng(20261214)
    rates = []
    batch = max(1, 500_000 // days)
    for offset in range(0, 10000, batch):
        size = min(batch, 10000 - offset)
        starts = rng.integers(days, size=(size, (days + 2) // 3))
        indices = ((starts[:, :, None] + np.arange(3)) % days).reshape(size, -1)[:, :days]
        denominator = totals[indices].sum(axis=1)
        numerator = wins[indices].sum(axis=1)
        valid = denominator > 0
        rates.append(numerator[valid] / denominator[valid])
    return np.concatenate(rates)


def evidence(totals: np.ndarray, wins: np.ndarray, unresolved_eligible: int = 0) -> dict:
    count, hits = int(totals.sum()), int(wins.sum())
    days = int((totals > 0).sum())
    lower = interval = None
    if days >= 7:
        p, z = hits / count, 1.6448536269514722
        wilson = (p + z*z/(2*count) - z*math.sqrt(p*(1-p)/count + z*z/(4*count*count))) / (1 + z*z/count)
        rates = _resampled_rates(totals, wins)
        lower = max(0., min(wilson, float(np.quantile(rates, .05))))
        if 0 < hits < count:
            interval = np.quantile(rates, [.025, .975]).tolist()
    return {"scored": count, "correct": hits, "days_with_scored_calls": days,
            "accuracy": hits / count if count else None, "lower_95_conservative": lower,
            "day_block_interval_95": interval, "unresolved_eligible": unresolved_eligible,
            "meets_evidence_gate": (unresolved_eligible == 0 and count >= MIN_SCORED_CALLS and days >= MIN_SCORED_DAYS and
                                    hits / count >= CUTOFF and lower is not None and lower >= CUTOFF)}


@dataclass(frozen=True)
class SelectiveModel:
    source: str
    symbol: str
    test_end: int
    params: dict
    evidence: dict


def _count(value):
    if type(value) is not int or not 0 <= value <= 10**8:
        raise ValueError("invalid held-out count")
    return value


def _vector(values, size):
    if not isinstance(values, list) or len(values) != size or not all(
            type(v) in (int, float) and math.isfinite(v) for v in values):
        raise ValueError("invalid model coefficients")
    return np.asarray(values, dtype=float)


def check_model(body: dict, source: str, symbol: str) -> SelectiveModel:
    """Reject inconsistent records. Recompute the lower bounds from the original per-day counts."""
    if (not isinstance(body, dict) or type(body.get("version")) is not int or body["version"] != VERSION or
            not source or not symbol or body.get("feed") != {"source": source, "symbol": symbol} or
            body.get("cutoff") != CUTOFF or body.get("features") != list(FEATURE_COLUMNS) or
            body.get("coefficient_order") != list(COEFFICIENT_NAMES) or
            body.get("horizon_steps") != {tf: rangecone.HORIZON_STEPS[tf] for tf in multiframe.TIMEFRAMES}):
        raise ValueError("model metadata does not match this policy and feed")
    _, _, test_start, test_end = validate_splits(body.get("splits_utc"))
    test_days = (test_end - test_start) // DAY
    params = {}
    for name, size in (("median", len(FEATURE_COLUMNS)), ("mean", len(FEATURE_COLUMNS)),
                       ("scale", len(FEATURE_COLUMNS)), ("weights", len(COEFFICIENT_NAMES)), ("calibration", 2)):
        params[name] = _vector(body["parameters"][name], size)
    if (params["scale"] <= 0).any():
        raise ValueError("invalid feature scale")
    for split in ("train", "calibration"):
        fit = body["fits"][split]
        issued, scored, correct = (_count(fit[k]) for k in ("issued", "scored", "correct"))
        if not 0 < correct < scored <= issued or scored < 30:
            raise ValueError("insufficient or inconsistent fit record")
    holdout = body["holdout"]
    if not isinstance(holdout, dict) or set(holdout) != set(multiframe.TIMEFRAMES):
        raise ValueError("missing timeframe evidence")
    aggregate_counts = np.zeros((2, test_days), dtype=np.int64)
    issued_total = selected_total = censored_total = unresolved_total = 0
    records = {}
    for tf in multiframe.TIMEFRAMES:
        entry = holdout[tf]
        issued, selected = _count(entry["issued"]), _count(entry["selected_issued"])
        daily = []
        for k in ("scored_by_day", "correct_by_day"):
            values = entry[k]
            if not isinstance(values, list) or len(values) != test_days:
                raise ValueError("invalid held-out dates")
            daily.append(np.array([_count(v) for v in values], dtype=np.int64))
        totals, wins = daily
        opens_per_day = DAY // candles.timeframe_seconds(tf)
        scored = int(totals.sum())
        # Unscored calls without explicit horizon censoring count as missing outcomes.
        censored = _count(entry.get("end_censored", 0))
        unresolved = selected - scored - censored
        if (not scored <= selected <= issued <= test_days * opens_per_day
                or unresolved < 0 or censored > rangecone.HORIZON_STEPS[tf]
                or (wins > totals).any() or (totals > opens_per_day).any()):
            raise ValueError("inconsistent held-out record")
        records[tf] = {**evidence(totals, wins, unresolved), "issued": issued, "selected_issued": selected,
                       "end_censored": censored}
        aggregate_counts += daily
        issued_total += issued
        selected_total += selected
        censored_total += censored
        unresolved_total += unresolved
    records["all"] = {**evidence(*aggregate_counts, unresolved_total), "issued": issued_total,
                      "selected_issued": selected_total, "end_censored": censored_total}
    return SelectiveModel(source, symbol, test_end, params, records)


def load_model(path: str | Path, source: str, symbol: str) -> SelectiveModel | None:
    try:
        with Path(path).open(encoding="utf8") as file:
            return check_model(json.load(file), source, symbol)
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, OverflowError):
        return None


def validation_counts(model, source, symbol, timeframe):
    if model is None or (source, symbol) != (model.source, model.symbol) or timeframe not in model.evidence:
        return None, None, None, None
    record = model.evidence[timeframe]
    return record["issued"], record["selected_issued"], record["scored"], record["correct"]


def verified_for(model, source, symbol, timeframe, as_of) -> bool:
    return bool(model is not None and (source, symbol) == (model.source, model.symbol) and
                isinstance(as_of, (int, np.integer)) and as_of > model.test_end and timeframe in multiframe.TIMEFRAMES and
                model.evidence["all"]["meets_evidence_gate"] and model.evidence[timeframe]["meets_evidence_gate"])


def assess(model, *, source, symbol, timeframe, side, signal_time, features) -> dict:
    unavailable = {"status": "unverified", "probability": None}
    if not verified_for(model, source, symbol, timeframe, signal_time) or side not in ("BUY", "SELL"):
        return unavailable
    try:
        values = [features[k] for k in FEATURE_COLUMNS]
        if not all(isinstance(x, (int, float, np.integer, np.floating)) and not isinstance(x, bool) and
                   math.isfinite(x) for x in values):
            return unavailable
        prob = float(predict(model.params, [values], np.array([side]), np.array([timeframe]))[0])
    except (TypeError, KeyError, ValueError, OverflowError):
        return unavailable
    if not math.isfinite(prob):
        return unavailable
    selected = prob >= CUTOFF and aligned_close(features)
    return {"status": "selected" if selected else "hold", "probability": prob}
