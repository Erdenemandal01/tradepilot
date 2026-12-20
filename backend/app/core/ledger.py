"""The prediction ledger's rule: which cases exist, what each model says, how a case is scored and read.

Every constant here is frozen by the pre-registration docs/prereg/<date>-prediction-ledger.{md,json}: the
.json's ``frozen`` block must equal ``FROZEN`` key for key, or the server writes no row
(backend/app/ledger.py). A change of any of them is a new rule id with records from zero.

Measurement only. Nothing here creates, flips, blocks, grades or announces a signal; nothing reaches the
signal path. Pure: no clock, no I/O. Times are UTC Unix seconds.

Notation: an M15 candle has open time ``a`` (a multiple of 900) and close time ``a + 900``. The origin ``T``
of a case is the close time of the newest closed candle; a horizon ``h`` ends at ``T + h``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from backend.app.core import retdist, sessions

RULE = "ledger-1"
TIMEFRAME = "M15"
STEP = 900
HORIZONS = {"15m": 900, "1h": 3600, "4h": 14400, "24h": 86400}
LOOKBACK_S = 7_776_000  # 90 days
MIN_SAMPLES = 3000
SPAN_SLACK_S = 345_600  # on candles: the window's start and every gap between neighbours (4 days)
NEUTRAL_SHARE = (1, 3)  # used as 1 / 3: the smallest third of past moves is "neutral"
QUANTILES = (0.025, 0.16, 0.5, 0.84, 0.975)
THIN_TAIL_SLOTS = 400  # below it the 95% range is labelled approximate
MAX_WRITE_DELAY_S = 60
BASELINE = "climatology"
BASELINE_VERSION = "1"
RIDGE = "ridge_m15"
RIDGE_VERSION_PREFIX = "1"  # model_version = "1.<trained_at>": a retrained model starts its own record
RIDGE_POINT = {"15m": 0, "1h": 3}  # which point of the forecast's four answers which horizon
RIDGE_PROB_HORIZON = "1h"
RIDGE_BAND_LEVEL = 0.8  # the forecast's band is its 10% to 90% error quantile (core/forecast.py BAND)
RIDGE_MAPPING = "binary_up_with_baseline_neutral"
MIN_WEEKS = 8
MIN_SCORED = 2000
MIN_SLOTS = 100
DRAWS = 10_000
SEED = 20261220
RELIABILITY_BINS = 20
MIN_BIN_N = 100
WEEK = 604_800
MONDAY = 345_600  # 1970-01-05 00:00 UTC: week blocks start on a Monday
VERDICT_PASSED, VERDICT_NOT_PASSED = "passed", "not_passed"
CALENDAR_LABEL = sessions.CALENDAR_LABEL
CALENDAR_SPAN = (1_767_225_600, 1_861_920_000)  # 2026-01-01 to 2029-01-01 UTC: what the calendar fingerprint covers

FROZEN: dict[str, Any] = {
    "RULE": RULE,
    "TIMEFRAME": TIMEFRAME,
    "STEP": STEP,
    "HORIZONS": dict(HORIZONS),
    "LOOKBACK_S": LOOKBACK_S,
    "MIN_SAMPLES": MIN_SAMPLES,
    "SPAN_SLACK_S": SPAN_SLACK_S,
    "NEUTRAL_SHARE": list(NEUTRAL_SHARE),
    "QUANTILES": list(QUANTILES),
    "THIN_TAIL_SLOTS": THIN_TAIL_SLOTS,
    "MAX_WRITE_DELAY_S": MAX_WRITE_DELAY_S,
    "BASELINE": BASELINE,
    "BASELINE_VERSION": BASELINE_VERSION,
    "RIDGE": RIDGE,
    "RIDGE_VERSION_PREFIX": RIDGE_VERSION_PREFIX,
    "RIDGE_POINT": dict(RIDGE_POINT),
    "RIDGE_PROB_HORIZON": RIDGE_PROB_HORIZON,
    "RIDGE_BAND_LEVEL": RIDGE_BAND_LEVEL,
    "RIDGE_MAPPING": RIDGE_MAPPING,
    "MIN_WEEKS": MIN_WEEKS,
    "MIN_SCORED": MIN_SCORED,
    "MIN_SLOTS": MIN_SLOTS,
    "DRAWS": DRAWS,
    "SEED": SEED,
    "RELIABILITY_BINS": RELIABILITY_BINS,
    "MIN_BIN_N": MIN_BIN_N,
    "WEEK": WEEK,
    "MONDAY": MONDAY,
    "VERDICT_PASSED": VERDICT_PASSED,
    "VERDICT_NOT_PASSED": VERDICT_NOT_PASSED,
    "CALENDAR_LABEL": CALENDAR_LABEL,
    "CALENDAR_SPAN": list(CALENDAR_SPAN),
}

# Why a case has no row of a model.
NO_ORIGIN_CANDLE = "no_origin_candle"
ORIGIN_CLOSED = "origin_closed"
END_CLOSED = "end_closed"
INSUFFICIENT_HISTORY = "insufficient_history"
DEGENERATE_SAMPLE = "degenerate_sample"

CLASSES = ("up", "neutral", "down")
HORIZON_NAMES = {seconds: name for name, seconds in HORIZONS.items()}


# --- the market calendar -----------------------------------------------------------------------------

_MARKET: dict[int, bool] = {}  # open time -> market candle, worked out once (no I/O, no clock)
_MARKET_KEPT = 1_000_000


def market_candle(open_time: int) -> bool:
    """Whether the candle ``[open_time, open_time + 900)`` is a market candle: ``sessions.calendar_open`` at its
    open. Every calendar change falls on a quarter hour, so the open instant decides the whole candle."""
    key = int(open_time)
    known = _MARKET.get(key)
    if known is None:
        if len(_MARKET) >= _MARKET_KEPT:
            _MARKET.clear()
        known = _MARKET[key] = bool(sessions.calendar_open(key))
    return known


def eligible(origin: int, horizon_s: int) -> str | None:
    """None when the case (origin, horizon) gets rows; else ``origin_closed`` (the origin candle or the one
    after it is not a market candle) or ``end_closed`` (the outcome candle is not)."""
    if not (market_candle(origin - STEP) and market_candle(origin)):
        return ORIGIN_CLOSED
    if not market_candle(origin + horizon_s - STEP):
        return END_CLOSED
    return None


def calendar_mask() -> np.ndarray:
    """``sessions.calendar_open`` at every quarter hour of CALENDAR_SPAN (the calendar's fingerprint)."""
    start, end = CALENDAR_SPAN
    count = (end - start) // STEP
    return np.fromiter((sessions.calendar_open(a) for a in range(start, end, STEP)), dtype=bool, count=count)


# --- rows ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Row:
    model: str
    model_version: str
    horizon: str
    horizon_s: int
    origin_time: int
    target_time: int
    ref_price: float
    dead_zone: float
    p_up: float | None
    p_neutral: float | None
    p_down: float | None
    q025: float | None
    q16: float | None
    q50: float | None
    q84: float | None
    q975: float | None
    band_low: float | None
    band_high: float | None
    band_level: float | None
    n_samples: int | None
    sample_from: int | None
    sample_slots: int | None
    detail: dict[str, Any]

    @property
    def probabilities(self) -> tuple[float, float, float] | None:
        if self.p_up is None or self.p_neutral is None or self.p_down is None:
            return None
        return self.p_up, self.p_neutral, self.p_down


def thin_tail(sample_slots: int | None) -> bool | None:
    """The page's label: fewer than THIN_TAIL_SLOTS non-overlapping slots (about 10 beyond the 2.5% quantile)."""
    return None if sample_slots is None else sample_slots < THIN_TAIL_SLOTS


def _origin(origin: Any) -> int:
    if isinstance(origin, bool) or not isinstance(origin, (int, np.integer)) or int(origin) % STEP:
        raise ValueError(f"an origin is a close time on the {TIMEFRAME} grid, got {origin!r}")
    return int(origin)


def _known_closes(candles: pd.DataFrame, origin: int) -> tuple[np.ndarray, np.ndarray]:
    """Close times and closes of the closed candles that close at or before ``origin``, oldest first."""
    if candles is None or len(candles) == 0:
        return np.zeros(0, dtype=np.int64), np.zeros(0, dtype=float)
    opens = candles["time"].to_numpy(dtype=np.int64)
    closed = candles["closed"].to_numpy(dtype=bool)
    closes = candles["close"].to_numpy(dtype=float)
    keep = closed & (opens + STEP <= origin) & (opens + STEP >= origin - LOOKBACK_S)
    opens, closes = opens[keep], closes[keep]
    order = np.argsort(opens, kind="stable")
    return opens[order] + STEP, closes[order]


def baseline_rows(candles: pd.DataFrame, origin: int) -> dict[str, Row | str]:
    """The climatology row of every horizon at ``origin``, or the reason there is none.

    Reads only the candles with ``closed`` true and ``time + 900 <= origin`` (nothing later exists for it).
    The sample is every eligible return over the horizon that starts in ``[origin - 90 d, origin - h]``
    (4.2); its dead zone is the 1/3 quantile of |return|, its probabilities the shares above, inside and
    below it, its quantiles the reference price times exp(quantile of the returns) (4.3).
    """
    origin = _origin(origin)
    close_times, closes = _known_closes(candles, origin)
    has_origin = bool(close_times.size) and int(close_times[-1]) == origin
    covered = False
    origin_ok = end_ok = None
    if has_origin:
        # K: every closed candle closing in [origin - 90 d, origin]; no hole over 4 d, the first within 4 d.
        covered = int(close_times[0]) <= origin - LOOKBACK_S + SPAN_SLACK_S and (
            close_times.size < 2 or int(np.diff(close_times).max()) <= SPAN_SLACK_S
        )
        end_ok = np.fromiter((market_candle(int(c) - STEP) for c in close_times), dtype=bool, count=close_times.size)
        after = np.fromiter((market_candle(int(c)) for c in close_times), dtype=bool, count=close_times.size)
        origin_ok = end_ok & after
    out: dict[str, Row | str] = {}
    for name, horizon in HORIZONS.items():
        reason = eligible(origin, horizon)
        if reason is not None:
            out[name] = reason
            continue
        if not has_origin:
            out[name] = NO_ORIGIN_CANDLE
            continue
        if not covered:
            out[name] = INSUFFICIENT_HISTORY
            continue
        sample = retdist.horizon_returns(
            close_times, closes, horizon, as_of=origin, lookback_s=LOOKBACK_S, origin_ok=origin_ok, end_ok=end_ok
        )
        n = len(sample)
        if n < MIN_SAMPLES:
            out[name] = INSUFFICIENT_HISTORY
            continue
        zone = retdist.dead_zone(sample.returns, NEUTRAL_SHARE[0] / NEUTRAL_SHARE[1])
        if not zone > 0:
            out[name] = DEGENERATE_SAMPLE
            continue
        up, neutral, down = retdist.class_shares(sample.returns, zone)
        ref = float(closes[-1])
        q025, q16, q50, q84, q975 = (float(ref * math.exp(q)) for q in retdist.quantiles(sample.returns, QUANTILES))
        out[name] = Row(
            model=BASELINE,
            model_version=BASELINE_VERSION,
            horizon=name,
            horizon_s=horizon,
            origin_time=origin,
            target_time=origin + horizon,
            ref_price=ref,
            dead_zone=zone,
            p_up=up,
            p_neutral=neutral,
            p_down=down,
            q025=q025,
            q16=q16,
            q50=q50,
            q84=q84,
            q975=q975,
            band_low=None,
            band_high=None,
            band_level=None,
            n_samples=n,
            sample_from=int(sample.origins[0]),
            sample_slots=int(np.unique(sample.origins // horizon).size),
            detail={"lookback_s": LOOKBACK_S, "neutral_share": f"{NEUTRAL_SHARE[0]}/{NEUTRAL_SHARE[1]}"},
        )
    return out


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, np.integer, np.floating)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _whole(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)):
        return None
    return int(value)


def ridge_rows(block: Mapping[str, Any], baseline: Mapping[str, Row | str]) -> list[Row]:
    """The ridge forecast's rows, exactly from the block the page was shown (/api/state "prediction").

    ``baseline`` holds the case's stored climatology rows. Nothing is written unless the block is available,
    was made at the same origin from the same reference price, and its four points are the four candles after
    the origin. 15 min: the line and the band, no probabilities. 1 h: the same plus the frozen mapping
    ``binary_up_with_baseline_neutral``. Nothing at 4 h or 24 h.
    """
    stored = [row for row in baseline.values() if isinstance(row, Row)]
    if not stored or not isinstance(block, Mapping) or block.get("available") is not True:
        return []
    origin, ref = stored[0].origin_time, stored[0].ref_price
    if any(row.origin_time != origin or row.ref_price != ref for row in stored):
        return []
    if _whole(block.get("made_at")) != origin:
        return []
    base = _number(block.get("base_price"))
    if base is None or abs(base - ref) > 1e-9 * ref:
        return []
    points = block.get("points")
    if not isinstance(points, Sequence) or isinstance(points, (str, bytes)) or len(points) != 4:
        return []
    for k, point in enumerate(points):
        if not isinstance(point, Mapping) or _whole(point.get("time")) != origin + k * STEP:
            return []
    u = _number(block.get("up_probability"))
    trained_at = _whole(block.get("trained_at"))
    if u is None or not 0.0 <= u <= 1.0 or trained_at is None or trained_at <= 0:
        return []
    direction = block.get("direction")
    detail = {
        "up_probability": u,
        "direction": direction if isinstance(direction, str) else None,
        "trained_at": trained_at,
        "mapping": RIDGE_MAPPING,
    }
    out: list[Row] = []
    for name, k in RIDGE_POINT.items():
        row = baseline.get(name)
        if not isinstance(row, Row):
            continue
        close, low, high = (_number(points[k].get(key)) for key in ("close", "low", "high"))
        if close is None or low is None or high is None or not 0 < low <= close <= high:
            continue
        p_up = p_neutral = p_down = None
        if name == RIDGE_PROB_HORIZON and row.p_neutral is not None:
            p_neutral = row.p_neutral
            p_up = (1.0 - p_neutral) * u
            p_down = (1.0 - p_neutral) * (1.0 - u)
        out.append(
            Row(
                model=RIDGE,
                model_version=f"{RIDGE_VERSION_PREFIX}.{trained_at}",
                horizon=name,
                horizon_s=HORIZONS[name],
                origin_time=origin,
                target_time=origin + HORIZONS[name],
                ref_price=row.ref_price,
                dead_zone=row.dead_zone,
                p_up=p_up,
                p_neutral=p_neutral,
                p_down=p_down,
                q025=None,
                q16=None,
                q50=close,
                q84=None,
                q975=None,
                band_low=low,
                band_high=high,
                band_level=RIDGE_BAND_LEVEL,
                n_samples=None,
                sample_from=None,
                sample_slots=None,
                detail=dict(detail),
            )
        )
    return out


# --- one case -----------------------------------------------------------------------------------------


def classify(ref_price: float, dead_zone: float, outcome_price: float) -> tuple[float, str]:
    """(log return, class): up above the dead zone, down below minus it, neutral inside (the edges included)."""
    if not (ref_price > 0 and outcome_price > 0 and math.isfinite(ref_price) and math.isfinite(outcome_price)):
        raise ValueError("prices must be finite and positive")
    if not (math.isfinite(dead_zone) and dead_zone > 0):
        raise ValueError("the dead zone must be finite and positive")
    r = math.log(outcome_price / ref_price)
    return r, "up" if r > dead_zone else "down" if r < -dead_zone else "neutral"


def largest_class(p_up: float | None, p_neutral: float | None, p_down: float | None) -> str | None:
    """The class with the strictly largest probability; None when it is shared or there are no probabilities."""
    values = (p_up, p_neutral, p_down)
    if any(value is None for value in values):
        return None
    top = max(values)  # type: ignore[type-var]
    if sum(1 for value in values if value == top) > 1:
        return None
    return CLASSES[values.index(top)]


def tv_distance(p: Sequence[float], q: Sequence[float]) -> float:
    """Total variation distance of two three-class vectors: 0 the same, 1 no overlap."""
    return 0.5 * sum(abs(float(a) - float(b)) for a, b in zip(p, q, strict=True))


def disagreement(vectors: Sequence[tuple[float, float, float]]) -> float | None:
    """The largest total variation distance between two of the vectors; None with fewer than two."""
    if len(vectors) < 2:
        return None
    return max(tv_distance(vectors[i], vectors[j]) for i in range(len(vectors)) for j in range(i + 1, len(vectors)))


def week_of(origin_time: int) -> int:
    return (int(origin_time) - MONDAY) // WEEK


def slot_of(origin_time: int, horizon_s: int) -> int:
    return int(origin_time) // int(horizon_s)


def gate_met(n: int, weeks: int, slots: int) -> bool:
    """The reading rule's gate: 8 distinct weeks, 2,000 scored paired rows and 100 non-overlapping slots."""
    return n >= MIN_SCORED and weeks >= MIN_WEEKS and slots >= MIN_SLOTS


def probability_bin(p: float) -> int:
    return max(0, min(int(math.floor(float(p) * RELIABILITY_BINS)), RELIABILITY_BINS - 1))


def measured(reliability: Mapping[str, Sequence[Mapping[str, Any]]] | None, p: Sequence[float] | None) -> dict[str, Any] | None:
    """The measured-beside figure of a live vector: its largest class, its probability's bin, and that bin's
    observed frequency and count in the model's own live reliability table (shown from MIN_BIN_N rows on)."""
    if p is None:
        return None
    cls = largest_class(*p)
    if cls is None:
        return None
    b = probability_bin(p[CLASSES.index(cls)])
    lo, hi = round(b / RELIABILITY_BINS, 2), round((b + 1) / RELIABILITY_BINS, 2)
    entry = next((e for e in (reliability or {}).get(cls, ()) if abs(float(e["lo"]) - lo) < 1e-9), None)
    count = int(entry["count"]) if entry is not None else 0
    enough = count >= MIN_BIN_N
    return {"class": cls, "lo": lo, "hi": hi, "observed": entry["observed"] if enough and entry else None,
            "count": count, "enough": enough}  # fmt: skip


# --- a record -----------------------------------------------------------------------------------------

_FOUR_PLACES = {"mae", "mae_stay", "mae_gain", "mae_gain_lo", "mae_gain_hi"}  # price units, kept fine enough to compare


def _rounded(value: Any, key: str | None = None) -> Any:
    if isinstance(value, dict):
        return {k: _rounded(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_rounded(v, key) for v in value]
    if isinstance(value, float):
        return round(value, 4 if key in _FOUR_PLACES else 6)
    return value


def _interval(picks: np.ndarray | None, statistic: Any) -> tuple[float | None, float | None]:
    """The 2.5th and 97.5th percentiles of a statistic over the week-block draws (None before MIN_WEEKS)."""
    if picks is None:
        return None, None
    with np.errstate(divide="ignore", invalid="ignore"):
        draws = statistic(picks)
    if not np.isfinite(draws).all():
        return None, None
    lo, hi = np.percentile(draws, [2.5, 97.5])
    return float(lo), float(hi)


def _onehot(classes: np.ndarray) -> np.ndarray:
    out = np.zeros((classes.size, 3), dtype=float)
    for k, name in enumerate(CLASSES):
        out[classes == name, k] = 1.0
    return out


def _probability(frame: pd.DataFrame, weeks: np.ndarray, count: int, picks: np.ndarray | None,
                 baseline: bool) -> dict[str, Any] | None:  # fmt: skip
    p = frame[["p_up", "p_neutral", "p_down"]].to_numpy(dtype=float)
    has = np.isfinite(p).all(axis=1)
    if not has.any():
        return None
    p, w = p[has], weeks[has]
    o = _onehot(frame["realized_class"].to_numpy(dtype=object)[has])
    b = frame[["b_up", "b_neutral", "b_down"]].to_numpy(dtype=float)[has]
    n = int(has.sum())
    bs = ((p - o) ** 2).sum(axis=1)
    bs_thirds = ((1.0 / 3.0 - o) ** 2).sum(axis=1)
    bs_base = ((b - o) ** 2).sum(axis=1)
    model_w = np.bincount(w, weights=bs, minlength=count)
    thirds_w = np.bincount(w, weights=bs_thirds, minlength=count)
    base_w = np.bincount(w, weights=bs_base, minlength=count)
    skill_thirds = 1.0 - float(bs.sum()) / float(bs_thirds.sum())
    st_lo, st_hi = _interval(picks, lambda k: 1.0 - model_w[k].sum(axis=1) / thirds_w[k].sum(axis=1))
    skill = skill_lo = skill_hi = brier_baseline = None
    if not baseline:
        brier_baseline = float(bs_base.mean())
        if bs_base.sum() > 0:
            skill = 1.0 - float(bs.sum()) / float(bs_base.sum())
            skill_lo, skill_hi = _interval(picks, lambda k: 1.0 - model_w[k].sum(axis=1) / base_w[k].sum(axis=1))
    top = p.max(axis=1)
    shared = (p == top[:, None]).sum(axis=1) > 1
    called = p.argmax(axis=1)
    realized = o.argmax(axis=1)
    calls: dict[str, Any] = {}
    for k, name in enumerate(CLASSES):
        mine = (called == k) & ~shared
        calls[name] = {"n": int(mine.sum()), "hits": int((mine & (realized == k)).sum())}
    calls["none"] = int(shared.sum())
    total_calls = sum(calls[name]["n"] for name in CLASSES)
    total_hits = sum(calls[name]["hits"] for name in CLASSES)
    reliability: dict[str, list[dict[str, Any]]] = {}
    for k, name in enumerate(CLASSES):
        bins = np.minimum(np.floor(np.clip(p[:, k], 0.0, 1.0) * RELIABILITY_BINS).astype(int), RELIABILITY_BINS - 1)
        entries = []
        for b in np.unique(bins):
            sel = bins == b
            entries.append({
                "lo": round(int(b) / RELIABILITY_BINS, 2),
                "hi": round((int(b) + 1) / RELIABILITY_BINS, 2),
                "mean_predicted": float(p[sel, k].mean()),
                "observed": float(o[sel, k].mean()),
                "count": int(sel.sum()),
            })  # fmt: skip
        reliability[name] = entries
    return {
        "n": n,
        "brier": float(bs.mean()),
        "brier_baseline": brier_baseline,
        "brier_thirds": float(bs_thirds.mean()),
        "skill": skill,
        "skill_lo": skill_lo,
        "skill_hi": skill_hi,
        "skill_thirds": skill_thirds,
        "skill_thirds_lo": st_lo,
        "skill_thirds_hi": st_hi,
        "calls": calls,
        "hit_rate": total_hits / total_calls if total_calls else None,
        "base_rates": {name: float(o[:, k].mean()) for k, name in enumerate(CLASSES)},
        "reliability": reliability,
    }


def _coverage(low: np.ndarray, high: np.ndarray, y: np.ndarray, weeks: np.ndarray, count: int,
              picks: np.ndarray | None, level: float) -> dict[str, Any] | None:  # fmt: skip
    has = np.isfinite(low) & np.isfinite(high)
    if not has.any():
        return None
    inside = (low[has] <= y[has]) & (y[has] <= high[has])
    n, hits = int(has.sum()), int(inside.sum())
    inside_w = np.bincount(weeks[has], weights=inside.astype(float), minlength=count)
    rows_w = np.bincount(weeks[has], minlength=count).astype(float)
    lo, hi = _interval(picks, lambda k: inside_w[k].sum(axis=1) / rows_w[k].sum(axis=1))
    return {"level": level, "n": n, "inside": hits, "share": hits / n, "lo": lo, "hi": hi}


def _range(frame: pd.DataFrame, weeks: np.ndarray, count: int, picks: np.ndarray | None) -> dict[str, Any] | None:
    q50 = frame["q50"].to_numpy(dtype=float)
    has = np.isfinite(q50)
    if not has.any():
        return None
    y = frame["outcome_price"].to_numpy(dtype=float)
    ref = frame["ref_price"].to_numpy(dtype=float)
    err = np.abs(y[has] - q50[has])
    stay = np.abs(y[has] - ref[has])
    err_w = np.bincount(weeks[has], weights=err, minlength=count)
    stay_w = np.bincount(weeks[has], weights=stay, minlength=count)
    rows_w = np.bincount(weeks[has], minlength=count).astype(float)
    gain_lo, gain_hi = _interval(picks, lambda k: (stay_w[k].sum(axis=1) - err_w[k].sum(axis=1)) / rows_w[k].sum(axis=1))
    coverage = []
    for level, lo_col, hi_col in ((0.68, "q16", "q84"), (0.95, "q025", "q975")):
        entry = _coverage(frame[lo_col].to_numpy(dtype=float), frame[hi_col].to_numpy(dtype=float), y, weeks, count,
                          picks, level)  # fmt: skip
        if entry is not None:
            coverage.append(entry)
    levels = frame["band_level"].to_numpy(dtype=float)
    for level in sorted(set(levels[np.isfinite(levels)].tolist())):
        mine = levels == level
        low = np.where(mine, frame["band_low"].to_numpy(dtype=float), np.nan)
        high = np.where(mine, frame["band_high"].to_numpy(dtype=float), np.nan)
        entry = _coverage(low, high, y, weeks, count, picks, float(level))
        if entry is not None:
            coverage.append(entry)
    mae, mae_stay = float(err.mean()), float(stay.mean())
    return {"n": int(has.sum()), "mae": mae, "mae_stay": mae_stay, "mae_gain": mae_stay - mae,
            "mae_gain_lo": gain_lo, "mae_gain_hi": gain_hi, "coverage": coverage}  # fmt: skip


def _disagreement(frame: pd.DataFrame) -> dict[str, Any] | None:
    p = frame[["p_up", "p_neutral", "p_down"]].to_numpy(dtype=float)
    b = frame[["b_up", "b_neutral", "b_down"]].to_numpy(dtype=float)
    has = np.isfinite(p).all(axis=1) & np.isfinite(b).all(axis=1)
    if not has.any():
        return None
    tv = 0.5 * np.abs(p[has] - b[has]).sum(axis=1)
    return {"n": int(has.sum()), "mean": float(tv.mean()), "max": float(tv.max()), "against": BASELINE}


def _measure(rows: pd.DataFrame, *, baseline: bool) -> dict[str, Any]:
    frame = rows.sort_values("origin_time", kind="stable").reset_index(drop=True)
    n = len(frame)
    out: dict[str, Any] = {"n": n, "since": None, "until": None, "weeks": 0, "slots": 0,
                           "probability": None, "range": None, "disagreement": None}  # fmt: skip
    if n == 0:
        return out
    origins = frame["origin_time"].to_numpy(dtype=np.int64)
    horizons = frame["horizon_s"].to_numpy(dtype=np.int64)
    blocks, weeks = np.unique((origins - MONDAY) // WEEK, return_inverse=True)
    count = int(blocks.size)
    picks = np.random.default_rng(SEED).integers(0, count, size=(DRAWS, count)) if count >= MIN_WEEKS else None
    out.update(
        since=int(origins.min()),
        until=int(origins.max()),
        weeks=count,
        slots=int(np.unique(origins // horizons).size),
        probability=_probability(frame, weeks, count, picks, baseline),
        range=_range(frame, weeks, count, picks),
        disagreement=None if baseline else _disagreement(frame),
    )
    return out


def score(rows: pd.DataFrame, *, baseline: bool) -> dict[str, Any]:
    """The live record of one (feed, rule, model, version, horizon) from its scored paired rows (4.5, 4.6).

    ``rows`` is the joined frame of backend/app/ledger.py: one row per scored case with this model's row
    (``p_*``, ``q*``, ``band_*``), the outcome (``outcome_price``, ``realized_class``) and the stored
    baseline row of the same case (``b_up``, ``b_neutral``, ``b_down``). ``baseline``: the rows are the
    baseline's own (no skill against itself, no disagreement). Probabilities, shares, Brier and skills are
    rounded to 6 places, the central errors to 4. The interval resamples whole weeks with the frozen seed and
    exists only from MIN_WEEKS weeks on.
    """
    return _rounded(_measure(rows, baseline=baseline))


def evaluate(rows: pd.DataFrame, *, computed_at: float, prereg_sha256: str | None) -> dict[str, Any] | None:
    """The one frozen evaluation of a model's record, or None while the gate is not met (4.7).

    Reads the rows whose outcome was settled by ``computed_at``. A model with probabilities passes when the
    lower ends of the 95% intervals of its skill against climatology and against thirds are both above 0; a
    model with a central value only when the lower end of the interval of ``mae_gain`` is above 0. A pass is
    "passed the pre-set bar", never a confirmation.
    """
    settled = rows["settled_at"].to_numpy(dtype=float) <= float(computed_at)
    raw = _measure(rows[settled], baseline=False)
    if not gate_met(raw["n"], raw["weeks"], raw["slots"]):
        return None
    prob, central = raw["probability"], raw["range"]
    if prob is not None:
        test = "brier_skill"
        passed = (prob["skill_lo"] is not None and prob["skill_lo"] > 0
                  and prob["skill_thirds_lo"] is not None and prob["skill_thirds_lo"] > 0)  # fmt: skip
    elif central is not None:
        test = "mae_gain"
        passed = central["mae_gain_lo"] is not None and central["mae_gain_lo"] > 0
    else:
        return None
    prob = prob or {}
    central = central or {}
    body = {
        "rule": RULE,
        "computed_at": float(computed_at),
        "prereg_sha256": prereg_sha256,
        "test": test,
        "numpy": np.__version__,
        "n": raw["n"],
        "weeks": raw["weeks"],
        "slots": raw["slots"],
        "from": raw["since"],
        "to": raw["until"],
        **{key: prob.get(key) for key in ("skill", "skill_lo", "skill_hi", "skill_thirds", "skill_thirds_lo",
                                           "skill_thirds_hi")},  # fmt: skip
        **{key: central.get(key) for key in ("mae_gain", "mae_gain_lo", "mae_gain_hi")},
        "verdict": VERDICT_PASSED if passed else VERDICT_NOT_PASSED,
    }
    out = _rounded(body)
    out["computed_at"] = float(computed_at)  # a time, not a statistic: kept whole
    return out
