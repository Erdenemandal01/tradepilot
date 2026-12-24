"""«Одоогийн хэлбэлзэл»: the 1-trading-day volatility cone whose width follows the present, and how it is judged.

Model version 3 (docs/prereg/2026-12-24-volcone-v3-now.md; the constants below are frozen by its .json, which also pins
the SHA-256 of this file). It stands beside versions 1 and 2 (core/volcone.py, core/volcone_daily.py: frozen, imported
here and never changed):

- the shape comes from the owner's daily file: percentiles of each daily log move divided by the average size of the 74
  moves before it (newer days weigh more);
- the size comes from the server's own feed: the same average over its last 75 day prices at 04:00 UTC, worked out once
  a trading day (T0) and held until the next. The file's own size is never used live and never fills a hole;
- the band is ``price * exp(percentile * size)``, for the close one trading day later. Nothing about the way there.

It follows, it does not foresee: a storm widens it only afterwards. Everything not said here is version 2's rule.

A view only: nothing here feeds the signal rule, the journal or a notification. Pure: no clock, no I/O.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

import numpy as np
import pandas as pd

from backend.app.core import volcone as v1
from backend.app.core import volcone_daily as vd

# --- constants (all frozen by the pre-registration; a change needs a new model version) ------------------------

MODEL_VERSION = 3
MODEL_NAME = "volcone-now"
HORIZON, LOOKBACK = "1d", "all"  # the one series, as version 2's log names it
DECAY, WINDOW = 0.94, 74  # the weight of one day older; how many moves
MIN_SAMPLES = 1000  # scaled moves behind the percentiles
DAY_PRICE_SECONDS = 3600  # an earlier trading day's price: the last candle that closed in the hour up to 04:00 UTC
MAX_MISSING_DAYS = 3  # trading days without a price between the oldest and T0
MAX_ABS_MOVE = 0.25  # a larger move between two day prices gives no size
JUDGED_UNTIL = 20453  # 2025-12-31 in days since 1970-01-01: 2026 had been seen
LATE_ROWS = 60  # the rival with an old size
AVERAGE_LIMITS = {"68": (0.64, 0.72), "95": (0.93, 0.97)}  # condition 1: the whole interval
PART_LIMITS = {"68": (0.58, 0.78), "95": (0.90, 1.0)}  # conditions 2 and 3 (the 68% band only), and "bad figures"
MIN_THIRD, MIN_YEAR, YEARS_SHARE = 300, 20, 0.75
BOOT_DRAWS, BOOT_SEED = 2000, 20261224
STOP_BLOCK, STOP_MAX = 60, {"68": 30, "95": 51}  # that many or fewer of a block inside: the band goes
MIN_PAIRS = 100  # for the conversion between the feed's size and the file's
RATIO_LIMITS = (2 / 3, 3 / 2)  # small below, large above
# What the registered file gives, from its row numbers and dates alone, and version 2's published counts on it
# (docs/reports/2026-12-24-volcone-daily-backtest.md): the walk is refused when it does not find them again.
EXPECTED = {"first_row": 1074, "origins": 12312, "judged": 12059, "all": 12059, "10y": 10618, "late": 11999}
OLDER_COUNTS = {"all": {"n": 12386, "inside68": 8976, "inside95": 11997},
                "10y": {"n": 10871, "inside68": 7545, "inside95": 10284}}
RECORD_KIND, RECORD_VERSION = "volcone_now_backtest", 1

RIVALS = ("all", "10y", "late")
THIRDS = ("small", "middle", "large")
CONDITIONS = ("average", "sizes", "years", "rivals")
HITS = ("n", "inside68", "inside95")
PATHS = ("n_path", "stayed68", "stayed95")
_WEIGHTS = DECAY ** np.arange(WINDOW - 1, -1, -1, dtype=np.float64)  # oldest move first
_WEIGHTS /= _WEIGHTS.sum()
_PROBS = [vd.QUANTILES[key] for key in vd.PRICE_KEYS]
_EDGE_PROBS = np.array([vd.QUANTILES[key] for key in vd.EDGE_KEYS])


# --- the size of the present movement -----------------------------------------------------------------------------


def size(logc: Any) -> float:
    """The weighted mean absolute move of ``WINDOW + 1`` log closes, oldest first. The one formula of file and feed."""
    x = np.asarray(logc, dtype=np.float64)
    if x.shape != (WINDOW + 1,):
        raise ValueError(f"a size needs {WINDOW + 1} closes, got {x.shape}")
    return float(np.dot(_WEIGHTS, np.abs(np.diff(x))))


def sizes(logc: np.ndarray) -> np.ndarray:
    """``size`` at every row from its own and the ``WINDOW`` rows before; nan for the first ``WINDOW`` rows."""
    out = np.full(len(logc), np.nan)
    for i in range(WINDOW, len(logc)):
        out[i] = size(logc[i - WINDOW : i + 1])
    return out


# --- the shape: percentiles of the scaled moves ----------------------------------------------------------------------


@dataclass(frozen=True)
class Scaled:
    """Every move of the file divided by the size before it. ``row`` j holds ``(c[j+1] - c[j]) / s[j]``; a row without
    a size, or with size 0, is left out. The move of row j is known from row j + 1 on."""

    row: np.ndarray
    value: np.ndarray

    def percentiles(self, last: int) -> np.ndarray | None:
        """At last usable row ``last``: from the moves of the rows before it. None below MIN_SAMPLES."""
        count = self.samples(last)
        return None if count < MIN_SAMPLES else np.quantile(self.value[:count], _PROBS)

    def samples(self, last: int) -> int:
        return int(np.searchsorted(self.row, last))


def scaled(logc: np.ndarray, s: np.ndarray) -> Scaled:
    with np.errstate(divide="ignore", invalid="ignore"):
        value = np.diff(logc) / s[:-1]
    row = np.flatnonzero(np.isfinite(value))
    return Scaled(row=row, value=value[row])


def _late(s: np.ndarray, rows: int) -> np.ndarray:
    return s if rows == 0 else np.concatenate([np.full(rows, np.nan), s[:-rows]])


def shape(daily: vd.Daily, t0: int) -> dict[str, Any]:
    """The percentiles that hold for ``t0``, from the rows usable then. They belong to T0, whenever they are computed."""
    last = vd.last_usable(daily, t0)
    out = {"t0": int(t0), "available": False, "samples": 0, "first_date": None, "last_date": None, "quantiles": None}
    if last < 0:
        return out
    moves = scaled(daily.logc[: last + 1], sizes(daily.logc[: last + 1]))
    found = moves.percentiles(last)
    out.update(samples=moves.samples(last), first_date=int(daily.day[0]), last_date=int(daily.day[last]))
    if found is not None:
        out.update(available=True, quantiles=[float(q) for q in found])
    return out


# --- the feed's size at T0 ---------------------------------------------------------------------------------------------


def size_time(as_of: int) -> int:
    """T0: the latest 04:00 UTC of a trading day at or before ``as_of``."""
    day = (int(as_of) - vd.ORIGIN_SECOND) // vd.DAY
    while not vd.is_trading_day(day):
        day -= 1
    return day * vd.DAY + vd.ORIGIN_SECOND


def no_size(t0: int, reason: str, have: int = 0) -> dict[str, Any]:
    return {"available": False, "reason": reason, "t0": int(t0), "value": None, "price": None, "have": have}


def day_prices(candles: pd.DataFrame, start: int, stop: int, t0: int) -> tuple[list[float], int, str | None]:
    """(the newest ``WINDOW + 1`` day prices up to T0, oldest first; trading days missing among them; why not).

    ``candles`` are the stored closed M15 candles of the verified range ``[start, stop)`` that holds T0's last quarter
    hour (``CandleStore.run(t0 - 900)``); nothing outside that range is looked at. T0's own price is the close of the
    candle that closed at T0 and nothing else; an earlier trading day's is the last close in (03:00, 04:00] UTC, and a
    day without one is left out."""
    t0, base = int(t0), v1.BASE_SECONDS
    if not (int(start) <= t0 - base and t0 <= int(stop)):
        return [], 0, "not_verified"
    rows = candles[candles["closed"].astype(bool)]
    opened, close = rows["time"].to_numpy(dtype=np.int64), rows["close"].to_numpy(dtype=np.float64)
    lo, hi = np.searchsorted(opened, [int(start), t0])
    opened, close = opened[lo:hi], close[lo:hi]
    if not len(opened) or int(opened[-1]) != t0 - base:
        return [], 0, "no_candle"
    prices, missing, passed = [float(close[-1])], 0, 0
    day = t0 // vd.DAY - 1
    while len(prices) <= WINDOW and (at := day * vd.DAY + vd.ORIGIN_SECOND) > int(start):
        if vd.is_trading_day(day):
            i = int(np.searchsorted(opened, at)) - 1
            if i >= 0 and int(opened[i]) + base > at - DAY_PRICE_SECONDS:
                prices.append(float(close[i]))
                missing += passed  # counted only between two prices
                passed = 0
            else:
                passed += 1
        day -= 1
    return prices[::-1], missing, None


def feed_size(candles: pd.DataFrame, start: int, stop: int, t0: int) -> dict[str, Any]:
    """The feed's size at T0: {available, reason, t0, value, price (of T0's day), have (day prices found)}.

    Reasons: ``not_verified`` (the range does not hold T0's last quarter hour yet), ``no_candle`` (it does, and there is
    none), ``too_few_days``, ``days_missing``, ``implausible_move``, ``no_movement``."""
    prices, missing, reason = day_prices(candles, start, stop, t0)
    have = len(prices)
    if reason is None and have <= WINDOW:
        reason = "too_few_days"
    if reason is None and missing > MAX_MISSING_DAYS:
        reason = "days_missing"
    if reason is not None:
        return no_size(t0, reason, have)
    if min(prices) <= 0:
        return no_size(t0, "implausible_move", have)
    logc = np.log(np.array(prices))
    if not (np.abs(np.diff(logc)) <= MAX_ABS_MOVE).all():
        return no_size(t0, "implausible_move", have)
    value = size(logc)
    if value <= 0:
        return no_size(t0, "no_movement", have)
    return {"available": True, "reason": None, "t0": int(t0), "value": value, "price": prices[-1], "have": have}


# --- the live band --------------------------------------------------------------------------------------------------------


def _edges(anchor: float, quantiles: Sequence[float], s: float) -> dict[str, float]:
    return {key: anchor * math.exp(float(q) * s) for key, q in zip(vd.PRICE_KEYS, quantiles)}


def cone(daily: vd.Daily, *, as_of: int, anchor: float, shaped: Mapping[str, Any], sized: Mapping[str, Any]) -> dict[str, Any]:
    """The band from ``as_of`` (the close time of the feed's anchor candle, price ``anchor``). ``shaped`` and ``sized``:
    ``shape`` and ``feed_size`` of the same T0, the one of ``as_of``."""
    as_of, anchor = int(as_of), float(anchor)
    last = vd.last_usable(daily, as_of)
    age = None if last < 0 else as_of // vd.DAY - int(daily.day[last])  # as version 2's card counts it
    out: dict[str, Any] = {
        "available": False, "reason": None, "as_of": as_of, "anchor": anchor, "t0": int(sized["t0"]), "end_time": None,
        "samples": int(shaped["samples"]), "first_date": shaped["first_date"], "last_date": shaped["last_date"],
        "points": [], "end": None,
    }  # fmt: skip
    if not (shaped["t0"] == sized["t0"] == size_time(as_of)):
        raise ValueError("the shape, the size and the band's start belong to different days")
    if not vd.market_open(as_of):
        return {**out, "reason": "market_closed"}
    if age is None or age > vd.FILE_MAX_AGE_DAYS:
        return {**out, "reason": "file_expired"}
    if not shaped["available"]:
        return {**out, "reason": "history_too_short"}
    if not sized["available"]:
        return {**out, "reason": sized["reason"]}
    end, edges = vd.end_time(as_of, 1), _edges(anchor, shaped["quantiles"], sized["value"])
    points = [{"step": 0, "time": as_of, **{key: anchor for key in vd.PRICE_KEYS}}, {"step": 1, "time": end, **edges}]
    return {**out, "available": True, "end_time": end, "points": points, "end": edges}


def broke(closes: Any, shaped: Mapping[str, Any], sized: Mapping[str, Any]) -> bool:
    """Whether one of ``closes`` (the feed's M15 closes since T0) lies outside the 95% band drawn from T0's own price."""
    if not (shaped["available"] and sized["available"]):
        return False
    edges = _edges(sized["price"], shaped["quantiles"], sized["value"])
    x = np.asarray(closes, dtype=np.float64)
    return bool(((x < edges["p025"]) | (x > edges["p975"])).any())


def ratio(value: float, usual: float, conversion: float) -> tuple[float, str]:
    """(R, its word): the feed's size over the file's usual one, brought to the feed's scale. Never part of the band."""
    r = float(value) / (float(conversion) * float(usual))
    return r, "small" if r < RATIO_LIMITS[0] else "large" if r > RATIO_LIMITS[1] else "usual"


# --- the walk on the daily file --------------------------------------------------------------------------------------------


def walk(daily: vd.Daily, *, late: int = 0) -> list[dict[str, Any]]:
    """The rule at every row of the file, settled at the next row's close. ``late``: every size taken so many rows
    earlier (the rival of condition 4)."""
    s = _late(sizes(daily.logc), late)
    moves = scaled(daily.logc, s)
    rows = []
    for n in range(len(daily) - 1):
        if not math.isfinite(s[n]):
            continue
        found = moves.percentiles(n)
        if found is None:
            continue
        edges = _edges(float(daily.close[n]), found, float(s[n]))
        high, low = float(daily.high[n + 1]), float(daily.low[n + 1])
        rows.append({"as_of": int(daily.day[n]) * vd.DAY, "row": n, "size": float(s[n]), "edges": edges,
                     **vd._verdict(float(daily.close[n + 1]), high, low, high > low, edges)})  # version 2's settlement
    return rows


def thirds(daily: vd.Daily, rows: Iterable[Mapping[str, Any]]) -> list[str]:
    """Each origin's size among the sizes of all rows up to it: ``small``, ``middle`` or ``large``."""
    s = sizes(daily.logc)
    out = []
    for r in rows:
        n = int(r["row"])
        lo, hi = np.percentile(s[WINDOW : n + 1], [100 / 3, 200 / 3])
        out.append("small" if s[n] <= lo else "large" if s[n] > hi else "middle")
    return out


def scores(rows: Sequence[Mapping[str, Any]], moves: np.ndarray, anchors: np.ndarray) -> np.ndarray:
    """The quantile score of each row's four edges (lower is better): width and misses in one figure."""
    edges = np.array([[r["edges"][key] for key in vd.EDGE_KEYS] for r in rows], dtype=np.float64).reshape(len(rows), 4)
    d = np.asarray(moves)[:, None] - np.log(edges / np.asarray(anchors)[:, None])
    return np.where(d >= 0, d * _EDGE_PROBS, -d * (1 - _EDGE_PROBS)).sum(axis=1)


def year_interval(years: Any, top: Any, bottom: Any) -> tuple[float, float]:
    """The 95% interval of sum(top) / sum(bottom), from whole calendar years drawn with replacement."""
    index = np.unique(np.asarray(years), return_inverse=True)[1]
    a, b = (np.bincount(index, weights=np.asarray(x, dtype=np.float64)) for x in (top, bottom))
    pick = np.random.default_rng(BOOT_SEED).integers(0, len(a), (BOOT_DRAWS, len(a)))
    lo, hi = np.percentile(a[pick].sum(axis=1) / b[pick].sum(axis=1), [2.5, 97.5])
    return float(lo), float(hi)


def hits(rows: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    rows = list(rows)
    return {"n": len(rows), "inside68": sum(bool(r["inside68"]) for r in rows), "inside95": sum(bool(r["inside95"]) for r in rows)}


def part(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The counts of some rows of the walk, with how many never left the band on the way."""
    whole = [r for r in rows if r["path_complete"]]
    return {**hits(rows), "n_path": len(whole), "stayed68": sum(bool(r["stayed68"]) for r in whole),
            "stayed95": sum(bool(r["stayed95"]) for r in whole),
            "since": min((r["as_of"] for r in rows), default=None), "last": max((r["as_of"] for r in rows), default=None)}


def evaluate(daily: vd.Daily) -> tuple[dict[str, Any], dict[str, Any]]:
    """(the figures of test A for the record, every single row behind them for a digest)."""
    mine, late = walk(daily), walk(daily, late=LATE_ROWS)
    older = {lookback: vd.walk(daily, horizon=HORIZON, lookback=lookback) for lookback in ("all", "10y")}
    row_of = {int(day) * vd.DAY: n for n, day in enumerate(daily.day.tolist())}
    judged = [r for r in mine if r["as_of"] // vd.DAY <= JUDGED_UNTIL]
    recent = [r for r in mine if r["as_of"] // vd.DAY > JUDGED_UNTIL]
    years = np.array([vd.year_of(r["as_of"]) for r in judged])

    figures: dict[str, Any] = {**part(judged), "blocks": len(set(years.tolist())), "by_year": {}, "sizes": {}, "rivals": {}}
    for band in vd.BANDS:
        inside = [bool(r["inside" + band]) for r in judged]
        figures["interval" + band] = list(year_interval(years, inside, np.ones(len(judged))))
    for year in sorted(set(years.tolist())):
        figures["by_year"][str(year)] = hits(r for r, y in zip(judged, years) if y == year)
    named = thirds(daily, judged)
    for third in THIRDS:
        figures["sizes"][third] = hits(r for r, name in zip(judged, named) if name == third)
    by_time = {r["as_of"]: r for r in judged}
    for rival, theirs in (*older.items(), ("late", late)):
        both = [(by_time[r["as_of"]], r) for r in theirs if r["as_of"] in by_time]
        at = np.array([row_of[r["as_of"]] for _, r in both], dtype=np.int64)
        moves, anchors = daily.logc[at + 1] - daily.logc[at], daily.close[at]
        a, b = (scores([pair[i] for pair in both], moves, anchors) for i in (0, 1))
        figures["rivals"][rival] = {"n": len(both), "ratio": float(a.sum() / b.sum()),
                                    "interval": list(year_interval([vd.year_of(r["as_of"]) for _, r in both], a, b))}
    failed = failed_conditions(figures)
    s = sizes(daily.logc)
    out = {"walk": figures, "recent": part(recent), "verdict": {"passed": not failed, "failed": failed},
           "older": {lookback: hits(rows) for lookback, rows in older.items()}, "usual": float(np.median(s[WINDOW:]))}
    return out, {"walk": mine, "late": late, "older": older, "thirds": named}


# --- the four conditions -------------------------------------------------------------------------------------------------


def _within(k: int, n: int, limits: tuple[float, float]) -> bool:
    return limits[0] <= k / n <= limits[1]


def years_held(by_year: Mapping[str, Mapping[str, int]]) -> tuple[int, int]:
    """(years whose 68% band held within the limits, years with enough origins)."""
    enough = [y for y in by_year.values() if y["n"] >= MIN_YEAR]
    return sum(_within(y["inside68"], y["n"], PART_LIMITS["68"]) for y in enough), len(enough)


def failed_conditions(figures: Mapping[str, Any]) -> list[str]:
    """The names of the conditions of section 6 that do not hold (empty: PASS), from the record's own figures."""
    average = all(lo <= figures["interval" + band][0] and figures["interval" + band][1] <= hi
                  for band, (lo, hi) in AVERAGE_LIMITS.items())
    by_size = all(_within(t["inside" + band], t["n"], PART_LIMITS[band])
                  for t in figures["sizes"].values() if t["n"] >= MIN_THIRD for band in vd.BANDS)
    held, enough = years_held(figures["by_year"])
    years = enough > 0 and held / enough >= YEARS_SHARE
    better = all(figures["rivals"][rival]["interval"][1] < 1 for rival in RIVALS)
    return [name for name, holds in zip(CONDITIONS, (average, by_size, years, better)) if not holds]


def off_side(counts: Mapping[str, Any]) -> str | None:
    """For the warning beside 2026 and the transfer test (no verdict): ``narrow`` or ``wide`` when their figures are
    bad, else None."""
    n = int(counts["n"])
    if n == 0:
        return None
    if counts["inside68"] / n < PART_LIMITS["68"][0] or counts["inside95"] / n < PART_LIMITS["95"][0]:
        return "narrow"
    return "wide" if counts["inside68"] / n > PART_LIMITS["68"][1] else None


# --- the conversion between the two sizes (test T) ---------------------------------------------------------------------------


def conversion(daily: vd.Daily, feed_sizes: Mapping[int, float]) -> dict[str, Any]:
    """{value (None below MIN_PAIRS), pairs}: the median of the feed's size at a trading day's 04:00 UTC over the file's
    size at the row of the trading day before. ``feed_sizes``: T0 -> size."""
    s, row_of = sizes(daily.logc), {int(day): n for n, day in enumerate(daily.day.tolist())}
    found = []
    for t0, value in sorted(feed_sizes.items()):
        before = int(t0) // vd.DAY - 1
        while not vd.is_trading_day(before):
            before -= 1
        n = row_of.get(before)
        if n is not None and s[n] > 0:
            found.append(float(value) / float(s[n]))
    return {"value": float(np.median(found)) if len(found) >= MIN_PAIRS else None, "pairs": len(found)}


# --- the forward log: the stop rule --------------------------------------------------------------------------------------------


def stop_rule(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any] | None:
    """The first block of STOP_BLOCK scored rows that takes the band off, or None. ``rows``: every stored row of ONE feed
    (as_of, status, inside68, inside95, settled_at), any order. A block is read once it is full and no earlier origin
    is still pending; ``at`` is when that was."""
    ordered = sorted(rows, key=lambda r: r["as_of"])
    block: list[Mapping[str, Any]] = []
    at = 0
    for r in ordered:
        if r["status"] == "pending":
            return None
        at = max(at, int(r["settled_at"]))
        if r["status"] != "scored":
            continue
        block.append(r)
        if len(block) == STOP_BLOCK:
            counts = hits(block)
            if any(counts["inside" + band] <= most for band, most in STOP_MAX.items()):
                return {**counts, "at": at, "last_as_of": int(block[-1]["as_of"])}
            block = []
    return None


# --- the record file --------------------------------------------------------------------------------------------------------------


def _count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _number(value: Any) -> bool:
    return isinstance(value, float) and math.isfinite(value)


def _pair(value: Any) -> bool:
    return isinstance(value, list) and len(value) == 2 and all(_number(x) for x in value) and 0 <= value[0] <= value[1]


def _hits_hold(c: Any) -> bool:
    return isinstance(c, Mapping) and all(_count(c.get(key)) for key in HITS) and c["inside68"] <= c["inside95"] <= c["n"]


def _part_holds(c: Any, n: int) -> bool:
    return (
        _hits_hold(c) and c["n"] == n and all(_count(c.get(key)) for key in (*PATHS, "since", "last"))
        and c["stayed68"] <= c["stayed95"] <= c["n_path"] <= n and c["since"] <= c["last"]
        and c["stayed68"] <= c["inside68"] and c["stayed95"] <= c["inside95"]
    )  # fmt: skip


def _adds_up(parts: Any, whole: Mapping[str, Any]) -> bool:
    return (isinstance(parts, Mapping) and all(_hits_hold(c) for c in parts.values())
            and all(sum(c[key] for c in parts.values()) == whole[key] for key in HITS))


def _walk_holds(w: Any) -> bool:
    if not _part_holds(w, EXPECTED["judged"]) or not (_pair(w.get("interval68")) and _pair(w.get("interval95"))):
        return False
    if not (_adds_up(w.get("by_year"), w) and _adds_up(w.get("sizes"), w) and set(w["sizes"]) == set(THIRDS)):
        return False
    if w.get("blocks") != len(w["by_year"]) or not all(len(y) == 4 and y.isascii() and y.isdigit() for y in w["by_year"]):
        return False
    rivals = w.get("rivals")
    return isinstance(rivals, Mapping) and set(rivals) == set(RIVALS) and all(
        isinstance(r, Mapping) and r.get("n") == EXPECTED[name] and _number(r.get("ratio")) and r["ratio"] > 0
        and _pair(r.get("interval")) for name, r in rivals.items())  # fmt: skip


def _conversion_holds(c: Any) -> bool:
    if c is None:
        return True
    if not (isinstance(c, Mapping) and _count(c.get("pairs"))):
        return False
    return (_number(c.get("value")) and c["value"] > 0) if c["pairs"] >= MIN_PAIRS else c.get("value") is None


def check_record(body: Any, *, prereg: str) -> str | None:
    """None when the registered walk's record is acceptable, else the reason: ``invalid_record``, ``other_model``,
    ``other_file`` (not the registered bytes) or ``other_prereg``. The verdict must be the one its own figures give."""
    if not isinstance(body, Mapping) or body.get("kind") != RECORD_KIND or body.get("version") != RECORD_VERSION:
        return "invalid_record"
    if body.get("model_version") != MODEL_VERSION or body.get("model") != MODEL_NAME:
        return "other_model"
    data = body.get("data")
    if not isinstance(data, Mapping):
        return "invalid_record"
    if data.get("sha256") != vd.REGISTERED_SHA256:
        return "other_file"
    if body.get("prereg_sha256") != prereg:
        return "other_prereg"
    if not _walk_holds(body.get("walk")) or not _part_holds(body.get("recent"), EXPECTED["origins"] - EXPECTED["judged"]):
        return "invalid_record"
    failed = failed_conditions(body["walk"])
    if body.get("verdict") != {"passed": not failed, "failed": failed} or body.get("older") != OLDER_COUNTS:
        return "invalid_record"
    if not (_number(body.get("usual")) and body["usual"] > 0 and _conversion_holds(body.get("conversion"))):
        return "invalid_record"
    return None


def of_feed(body: Mapping[str, Any], feed: tuple[str, str]) -> str | None:
    """Why the record's figures from candles (transfer, conversion) say nothing about ``feed``; None when they do."""
    label = body.get("candles")
    if not isinstance(label, Mapping):
        return "not_measured"
    if (label.get("source"), label.get("symbol"), label.get("timeframe")) != (feed[0], feed[1], v1.BASE_TF):
        return "other_feed"
    return None


def transfer_of(body: Mapping[str, Any], *, feed: tuple[str, str]) -> dict[str, Any]:
    """Test A2 of an accepted record: version 2's tally by weeks, or unavailable with a reason (``not_measured``,
    ``other_feed``, ``invalid_record``). It never decides about the walk."""
    reason, found = of_feed(body, feed), body.get("transfer")
    if reason is None and found is None:
        reason = "not_measured"
    if reason is None and not vd._tally_holds(found, block="week"):
        reason = "invalid_record"
    return {"available": False, "reason": reason} if reason is not None else {**found, "available": True, "reason": None}


def conversion_of(body: Mapping[str, Any], *, feed: tuple[str, str]) -> float | None:
    """``t`` of an accepted record for this feed; None when it was not measured, on too few pairs or on another feed."""
    found = body.get("conversion")
    return found["value"] if found is not None and of_feed(body, feed) is None else None
