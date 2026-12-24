"""«Урт хугацаа (spot өдрийн)»: the volatility cone from a daily spot XAU/USD close file, and how it is scored.

Model version 2 (docs/prereg/2026-12-23-volcone-v2-daily.md; the constants below are frozen by its .json, which also
pins the SHA-256 of this file). It stands beside model version 1 (core/volcone.py, frozen, imported here and never
changed): another history, other horizons in trading days, its own records.

- One distribution per number of rows k (1 to 5) and lookback: the percentiles 2.5, 16, 50, 84 and 97.5 of the log
  returns from each daily close to the close k rows later. Returns only: no price level of the file is used.
- The band is anchored at the last closed M15 candle of the server's own feed, while the market is open.
- A horizon of k trading days ends at the same UTC time k trading days later (weekends and full holidays skipped): the
  "1d" horizon of a Friday lasts 72 hours.
- ``separate`` counts windows that share no day. It is not a number of statistically independent samples.
- No look-ahead: a file row dated D is used from D + 2 days 00:00 UTC on, and the file's newest row never.

A view only: nothing here feeds the signal rule, the journal or a notification. Pure: no clock, no I/O.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

import numpy as np

from backend.app.core import sessions
from backend.app.core import volcone as v1

# --- constants (all frozen by the pre-registration; a change needs a new model version) ------------------------

MODEL_VERSION = 2
MODEL_NAME = "volcone-daily"
DATA_LABEL = {"source": "investing.com", "symbol": "XAU/USD", "timeframe": "D1"}
DAY = 86400
FIRST_DATE = 1825  # 1974-12-31 in days since 1970-01-01: the first close used
QUANTILES = {"p025": 0.025, "p16": 0.16, "p50": 0.50, "p84": 0.84, "p975": 0.975}
BANDS = {"68": ("p16", "p84"), "95": ("p025", "p975")}
NOMINAL = {"68": 0.68, "95": 0.95}
HORIZONS = {"1d": 1, "5d": 5}  # trading days
LOOKBACK_DAYS = {"all": None, "10y": 3652}
MIN_SAMPLES = 1000
MIN_SEPARATE = 200  # windows that share no day
USE_LAG_DAYS = 2  # a row dated D is used from D + 2 days 00:00 UTC on
SUNDAY_ROW_DAYS = 7  # a Sunday row this close to the newest row is left out: the source merges it into Monday later
MAX_ABS_RETURN = 0.25  # a larger one-row log return refuses the file
MAX_GAP_DAYS = 7  # a longer calendar gap between two rows refuses the file
FILE_OLD_DAYS, FILE_MAX_AGE_DAYS = 45, 100
ORIGIN_SECOND = 14400  # 04:00 UTC
GRID_DAY = 20437  # Monday 2025-12-15: trading day 0 of the origin grid
MAX_LATE = 60
GIVE_UP_DAYS, GIVE_UP_LOOKS = 30, 17280  # a row still unverified: 30 days after its end and 24 h of 5-second checks
GATE = {"1d": (300, 52), "5d": (150, 52)}  # (scored rows, UTC weeks)
BOOT_DRAWS, BOOT_SEED = 2000, 20261223
# The bytes of the owner's export the registered walk runs on (the live model takes any later valid export), and the
# origins that walk has, counted from the dates alone.
REGISTERED_SHA256 = "e82f02f15accdea4fcd01b35a75b47b1117146487cf4a810d1bf594d8edcd0eb"
EXPECTED_ORIGINS = {"1d": {"all": 12386, "10y": 10871}, "5d": {"all": 2476, "10y": 2174}}
RECORD_KIND, RECORD_VERSION = "volcone_daily_backtest", 1

PRICE_KEYS = tuple(QUANTILES)
EDGE_KEYS = ("p025", "p16", "p84", "p975")
MAX_STEP = max(HORIZONS.values())
_PROBS = [QUANTILES[key] for key in PRICE_KEYS]


class DailyError(ValueError):
    """The daily rows cannot be used; ``code`` says why, ``detail`` where (never a price)."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


# --- the daily series ------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Daily:
    """The usable daily rows, oldest first: from FIRST_DATE on, without the file's newest row."""

    day: np.ndarray  # int64, days since 1970-01-01, strictly increasing
    high: np.ndarray  # float64
    low: np.ndarray
    close: np.ndarray
    logc: np.ndarray

    def __len__(self) -> int:
        return len(self.day)


def prepare(day: Any, high: Any, low: Any, close: Any) -> Daily:
    """The usable rows of a whole file (ascending). DailyError with a code when a rule is broken."""
    d = np.asarray(day, dtype=np.int64)
    h, lo, c = (np.asarray(x, dtype=np.float64) for x in (high, low, close))
    if d.ndim != 1 or not (len(d) == len(h) == len(lo) == len(c)):
        raise DailyError("shape")
    if len(d) < 2 or (np.diff(d) <= 0).any():
        raise DailyError("order")
    weekday = (d + 3) % 7  # Monday 0 .. Sunday 6
    evening = (weekday == 6) & (d > int(d[-1]) - SUNDAY_ROW_DAYS)  # this week's Sunday session, not merged yet
    if ((weekday > 4) & ~evening).any():
        raise DailyError("weekend_row")
    if not (np.isfinite(h).all() and np.isfinite(lo).all() and np.isfinite(c).all()) or (lo <= 0).any():
        raise DailyError("price")
    if (h < c).any() or (lo > c).any():
        raise DailyError("ohlc")
    start = int(np.searchsorted(d, FIRST_DATE))
    if start >= len(d) or int(d[start]) != FIRST_DATE:
        raise DailyError("start_missing")
    keep = ~evening
    keep[:start] = False
    keep[-1] = False  # the newest row may be an unfinished day
    d, h, lo, c = (x[keep].copy() for x in (d, h, lo, c))
    if len(d) < 2:
        raise DailyError("too_few_rows")
    if int(np.diff(d).max()) > MAX_GAP_DAYS:
        raise DailyError("gap")
    logc = np.log(c)
    if float(np.abs(np.diff(logc)).max()) > MAX_ABS_RETURN:
        raise DailyError("implausible_return")
    return Daily(day=d, high=h, low=lo, close=c, logc=logc)


def last_usable(daily: Daily, as_of: int) -> int:
    """Index of the newest row usable at ``as_of`` (-1: none)."""
    return int(np.searchsorted(daily.day, int(as_of) // DAY - USE_LAG_DAYS, side="right")) - 1


# --- one model -----------------------------------------------------------------------------------------------------------


def returns_model(daily: Daily, *, last: int, lookback: str, sessions_ahead: int) -> dict[str, Any]:
    """The return quantiles for 1 .. ``sessions_ahead`` rows ahead, from the rows ``0 .. last`` only."""
    days = LOOKBACK_DAYS[lookback]
    out: dict[str, Any] = {"lookback": lookback, "lookback_days": days, "available": False, "reason": None,
                           "first_date": None, "last_date": None, "samples": 0, "separate": 0, "quantiles": []}
    if last < 0:
        return {**out, "reason": "history_too_short", "have_days": 0, "need_days": days}
    end_day = int(daily.day[last])
    lo = 0
    if days is not None:
        if int(daily.day[0]) > end_day - days:
            return {**out, "reason": "history_too_short", "have_days": end_day - int(daily.day[0]), "need_days": days}
        lo = int(np.searchsorted(daily.day, end_day - days, side="left"))
    k = int(sessions_ahead)
    samples = last - lo + 1 - k
    separate = (last - lo) // k
    out.update(first_date=int(daily.day[lo]), last_date=end_day, samples=max(0, samples), separate=separate)
    if separate < MIN_SEPARATE:
        return {**out, "reason": "too_few_separate", "need": MIN_SEPARATE}
    if samples < MIN_SAMPLES:
        return {**out, "reason": "too_few_samples", "need": MIN_SAMPLES}
    logc = daily.logc[lo : last + 1]
    out["quantiles"] = [np.quantile(logc[j:] - logc[:-j], _PROBS) for j in range(1, k + 1)]
    out["available"] = True
    return out


# --- trading days ----------------------------------------------------------------------------------------------------------


def session_day(t: int) -> int:
    """The New York trading date (days since 1970-01-01) of a moment: it turns at 18:00 New York."""
    return int((int(t) + sessions.new_york_offset(t) + 6 * 3600) // DAY)


def _holidays(first: int, last: int) -> np.ndarray:
    years = range(sessions.civil_from_days(first)[0], sessions.civil_from_days(last)[0] + 1)
    found = sorted(sessions.days_from_civil(*c.date) for y in years for c in sessions.holidays(y) if c.kind == sessions.CLOSED)
    return np.array(found, dtype="datetime64[D]")


def is_trading_day(day: int) -> bool:
    """Monday to Friday without a full holiday closure (a day with an early close counts)."""
    return bool(np.is_busday(np.datetime64(int(day), "D"), holidays=_holidays(day, day)))


def market_open(as_of: int) -> bool:
    """Whether a cone may start at ``as_of``: market state "open" (version 1's rule: the daily break counts as
    open) on a trading day (so the last hour before the Sunday or holiday reopening does not)."""
    return v1.state_at(int(as_of)) == "open" and is_trading_day(session_day(as_of))


def end_time(as_of: int, sessions_ahead: int) -> int:
    """The same UTC time ``sessions_ahead`` trading days after the trading day of ``as_of``."""
    day = session_day(as_of)
    target = np.busday_offset(np.datetime64(day, "D"), int(sessions_ahead), roll="forward",
                              holidays=_holidays(day, day + 2 * int(sessions_ahead) + 14))
    return int(as_of) + (int(target.astype(np.int64)) - day) * DAY


def is_origin(horizon: str, as_of: int) -> bool:
    """Whether a forward row of this horizon starts at ``as_of``: 04:00 UTC of every trading day ("1d"), of every
    fifth trading day counted from GRID_DAY ("5d"). The windows of one series touch but never overlap."""
    day, second = divmod(int(as_of), DAY)
    if second != ORIGIN_SECOND or day < GRID_DAY or not is_trading_day(day):
        return False
    count = int(np.busday_count(np.datetime64(GRID_DAY, "D"), np.datetime64(day, "D"), holidays=_holidays(GRID_DAY, day)))
    return count % HORIZONS[horizon] == 0


def next_origin(horizon: str, after: int) -> int:
    """The first origin later than ``after``."""
    t = (max(int(after), GRID_DAY * DAY) - ORIGIN_SECOND) // DAY * DAY + ORIGIN_SECOND + DAY
    while not is_origin(horizon, t):
        t += DAY
    return t


# --- the cones ----------------------------------------------------------------------------------------------------------------


def cones(daily: Daily, *, as_of: int, anchor: float) -> dict[str, Any]:
    """Every horizon and lookback at ``as_of`` (the close time of the feed's anchor candle, price ``anchor``)."""
    as_of, anchor = int(as_of), float(anchor)
    last = last_usable(daily, as_of)
    age = None if last < 0 else as_of // DAY - int(daily.day[last])
    out: dict[str, Any] = {"available": False, "reason": None, "as_of": as_of, "anchor": anchor,
                           "file_age_days": age, "file_old": age is None or age > FILE_OLD_DAYS, "horizons": {}}
    if not market_open(as_of):
        return {**out, "reason": "market_closed"}
    if age is None or age > FILE_MAX_AGE_DAYS:
        return {**out, "reason": "file_expired"}
    ends = [end_time(as_of, k) for k in range(1, MAX_STEP + 1)]
    for horizon, k in HORIZONS.items():
        models = {}
        for lookback in LOOKBACK_DAYS:
            model = returns_model(daily, last=last, lookback=lookback, sessions_ahead=k)
            quantiles = model.pop("quantiles")
            points = []
            if model["available"]:
                points = [{"step": 0, "time": as_of, **{key: anchor for key in PRICE_KEYS}}]
                points += [{"step": j, "time": ends[j - 1],
                            **{key: anchor * math.exp(float(q)) for key, q in zip(PRICE_KEYS, row)}}
                           for j, row in enumerate(quantiles, start=1)]
            model["points"] = points
            model["end"] = {key: points[-1][key] for key in PRICE_KEYS} if points else None
            models[lookback] = model
        out["horizons"][horizon] = {"sessions": k, "end_time": ends[k - 1], "models": models}
    out["available"] = any(m["available"] for h in out["horizons"].values() for m in h["models"].values())
    if not out["available"]:
        out["reason"] = "history_too_short"
    return out


# --- settlement ----------------------------------------------------------------------------------------------------------------


def _verdict(close_price: float, high: float, low: float, complete: bool, edges: Mapping[str, float]) -> dict[str, Any]:
    p025, p16, p84, p975 = (float(edges[key]) for key in EDGE_KEYS)
    high, low = max(high, close_price), min(low, close_price)
    return {"status": "scored", "close_price": close_price,
            "inside68": p16 <= close_price <= p84, "inside95": p025 <= close_price <= p975,
            "path_complete": complete, "path_high": high, "path_low": low,
            "stayed68": (p16 <= low and high <= p84) if complete else None,
            "stayed95": (p025 <= low and high <= p975) if complete else None,
            "reason": None if complete else "path_hole"}


def settle(series: v1.Series, *, as_of: int, end: int, edges: Mapping[str, float], verified_until: int) -> dict[str, Any]:
    """Version 1's settlement rule on the feed's M15 candles, with this model's own end time.

    ``series`` is prepared with ``until = end``. ``wait`` until the verified range that holds the anchor candle reaches
    ``end``; ``unscorable`` (``no_candles``) when the anchor candle is missing, or an open-market quarter hour between
    the last candle before ``end`` and ``end``; else ``scored``. A hole earlier in the window only makes the path
    incomplete (``path_hole``: closed inside counts, stayed inside does not).
    """
    as_of, end = int(as_of), int(end)
    if int(verified_until) < end:
        return {"status": "wait"}
    time = series.time
    a = int(np.searchsorted(time, as_of - v1.BASE_SECONDS, side="left"))
    if a >= len(time) or int(time[a]) != as_of - v1.BASE_SECONDS:
        return {"status": "unscorable", "reason": "no_candles"}
    close_price, valid = v1.value_at(series, end)
    if not valid:
        return {"status": "unscorable", "reason": "no_candles"}
    j = int(np.searchsorted(time, end - v1.BASE_SECONDS, side="right")) - 1
    high = float(series.high[a + 1 : j + 1].max()) if j > a else close_price
    low = float(series.low[a + 1 : j + 1].min()) if j > a else close_price
    out = _verdict(close_price, high, low, int(series.missing[a:j].sum()) == 0, edges)
    out["close_time"] = int(time[j]) + v1.BASE_SECONDS
    return out


def not_verified(end: int, now: int, looks: int) -> bool:
    """Whether a row whose candles are still not verified is given up: GIVE_UP_DAYS after its end, and only once this
    run of the server has looked at it GIVE_UP_LOOKS times (a count, so a PC that was off or asleep uses none of it up:
    after a long stop version 1's candle store fills the gap within its first checks)."""
    return int(now) >= int(end) + GIVE_UP_DAYS * DAY and int(looks) >= GIVE_UP_LOOKS


def walk(daily: Daily, *, horizon: str, lookback: str) -> list[dict[str, Any]]:
    """The walk-forward test on the daily rows themselves: at row i (every k-th row, so windows never overlap) the
    band comes from the rows 0 .. i and is settled at the close of row i + k. ``as_of`` is the row's date at 00:00."""
    k = HORIZONS[horizon]
    rows = []
    for i in range(0, len(daily) - k, k):
        model = returns_model(daily, last=i, lookback=lookback, sessions_ahead=k)
        if not model["available"]:
            continue
        anchor = float(daily.close[i])
        edges = {key: anchor * math.exp(float(q)) for key, q in zip(PRICE_KEYS, model["quantiles"][-1])}
        path = slice(i + 1, i + k + 1)
        ranged = bool((daily.high[path] > daily.low[path]).all())  # a row with one price has no daily range
        rows.append({"as_of": int(daily.day[i]) * DAY, "edges": edges,
                     **_verdict(float(daily.close[i + k]), float(daily.high[path].max()), float(daily.low[path].min()), ranged, edges)})
    return rows


# --- counts, intervals, the gate -------------------------------------------------------------------------------------------------


def year_of(as_of: int) -> int:
    return sessions.civil_from_days(int(as_of) // DAY)[0]


def _hits(rows: list[Mapping[str, Any]]) -> dict[str, int]:
    return {"n": len(rows), "inside68": sum(bool(r["inside68"]) for r in rows), "inside95": sum(bool(r["inside95"]) for r in rows)}


def tally(rows: Iterable[Mapping[str, Any]], *, block: str) -> dict[str, Any]:
    """The counts of one series (one horizon and lookback), never pooled. ``block``: "week" (forward log, transfer
    test) or "year" (the walk on the daily rows); intervals are block bootstraps, None below 12 blocks."""
    if block not in ("week", "year"):
        raise ValueError(f"block must be week or year, got {block!r}")
    rows = list(rows)
    scored = [r for r in rows if r["status"] == "scored"]
    complete = [r for r in scored if r.get("path_complete")]
    groups: dict[int, list[Mapping[str, Any]]] = {}
    for r in scored:
        groups.setdefault(v1.week_of(r["as_of"]) if block == "week" else year_of(r["as_of"]), []).append(r)
    counts = {key: _hits(groups[key]) for key in sorted(groups)}
    n = np.array([c["n"] for c in counts.values()], dtype=np.int64)
    out = {
        "rows": len(rows), **_hits(scored),
        "pending": sum(r["status"] == "pending" for r in rows), "unscorable": sum(r["status"] == "unscorable" for r in rows),
        "n_path": len(complete), "stayed68": sum(bool(r["stayed68"]) for r in complete),
        "stayed95": sum(bool(r["stayed95"]) for r in complete),
        "since": min((int(r["as_of"]) for r in rows), default=None), "last": max((int(r["as_of"]) for r in scored), default=None),
        "block": block, "blocks": len(groups), "by_year": {},
    }  # fmt: skip
    by_year: dict[int, list[Mapping[str, Any]]] = {}
    for r in scored:
        by_year.setdefault(year_of(r["as_of"]), []).append(r)
    out["by_year"] = {str(y): _hits(by_year[y]) for y in sorted(by_year)}
    for band in BANDS:
        found = v1.coverage_interval(n, np.array([c["inside" + band] for c in counts.values()], dtype=np.int64),
                                     draws=BOOT_DRAWS, seed=BOOT_SEED) if len(n) else None
        out["interval" + band] = None if found is None else [found[0], found[1]]
        out["verdict" + band] = None if found is None or block == "week" else v1.band_verdict(NOMINAL[band], found)
    return out


def gate_met(horizon: str, n: int, weeks: int) -> bool:
    need_rows, need_weeks = GATE[horizon]
    return int(n) >= need_rows and int(weeks) >= need_weeks


# --- the record file -------------------------------------------------------------------------------------------------------------


def _count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _tally_holds(t: Any, *, block: str) -> bool:
    """Whether one part of a record is a tally that can be: counts in order, years adding up, intervals and verdicts
    that belong together."""
    if not isinstance(t, Mapping) or t.get("block") != block:
        return False
    keys = ("rows", "n", "inside68", "inside95", "n_path", "stayed68", "stayed95", "blocks")
    if not all(_count(t.get(key)) for key in keys):
        return False
    if not (t["inside68"] <= t["inside95"] <= t["n"] <= t["rows"] and t["stayed68"] <= t["stayed95"] <= t["n_path"] <= t["n"]
            and t["stayed68"] <= t["inside68"] and t["stayed95"] <= t["inside95"]):
        return False
    years = t.get("by_year")
    if not isinstance(years, Mapping) or not all(
        isinstance(y, Mapping) and all(_count(y.get(key)) for key in ("n", "inside68", "inside95")) for y in years.values()
    ):
        return False
    if any(sum(y[key] for y in years.values()) != t[key] for key in ("n", "inside68", "inside95")):
        return False
    for band in BANDS:
        pair, verdict = t.get("interval" + band), t.get("verdict" + band)
        if pair is None:
            if verdict is not None or block == "year":
                return False  # the registered walk has 43 years and more: it always has its intervals
            continue
        if not (isinstance(pair, (list, tuple)) and len(pair) == 2 and all(isinstance(x, float) for x in pair)
                and 0.0 <= pair[0] <= pair[1] <= 1.0):
            return False
        if verdict != (v1.band_verdict(NOMINAL[band], (pair[0], pair[1])) if block == "year" else None):
            return False
    return True


def check_record(body: Any, *, prereg: str) -> str | None:
    """None when the registered walk's record is acceptable, else the reason: ``invalid_record``, ``other_model``,
    ``other_file`` (not the registered bytes) or ``other_prereg`` (another frozen text or .json)."""
    if not isinstance(body, Mapping) or body.get("kind") != RECORD_KIND or body.get("version") != RECORD_VERSION:
        return "invalid_record"
    if body.get("model_version") != MODEL_VERSION or body.get("model") != MODEL_NAME:
        return "other_model"
    data = body.get("data")
    if not isinstance(data, Mapping):
        return "invalid_record"
    if data.get("sha256") != REGISTERED_SHA256:
        return "other_file"
    if body.get("prereg_sha256") != prereg:
        return "other_prereg"
    series = body.get("series")
    for horizon in HORIZONS:
        for lookback in LOOKBACK_DAYS:
            item = series.get(horizon, {}).get(lookback) if isinstance(series, Mapping) and isinstance(series.get(horizon), Mapping) else None
            part = item.get("walk") if isinstance(item, Mapping) else None
            if not _tally_holds(part, block="year") or part["n"] != EXPECTED_ORIGINS[horizon][lookback]:
                return "invalid_record"
    return None


def transfer_of(body: Mapping[str, Any], horizon: str, lookback: str, *, feed: tuple[str, str]) -> dict[str, Any]:
    """The transfer part of one series of an accepted record: its tally, or unavailable with a reason
    (``not_measured``, ``other_feed``, ``invalid_record``). It never decides about the walk."""
    label = body.get("transfer")
    if not isinstance(label, Mapping):
        return {"available": False, "reason": "not_measured"}
    if (label.get("source"), label.get("symbol"), label.get("timeframe")) != (feed[0], feed[1], v1.BASE_TF):
        return {"available": False, "reason": "other_feed"}
    part = body["series"][horizon][lookback].get("transfer")
    if part is None:
        return {"available": False, "reason": "not_measured"}
    if not _tally_holds(part, block="week"):
        return {"available": False, "reason": "invalid_record"}
    return {**part, "available": True, "reason": None}
