"""The «Зах зээлийн шинжилгээ» panel's server side: GET /api/analysis (docs/WEB.md "Market analysis").

Market structure per timeframe from confirmed swings, bullish / bearish zones, and the nearest level
above and below the price with its hit probability for a 30 min / 1 h / 4 h window
(core/structure.py, core/levelprob.py). It sits beside the signals and never creates, flips, blocks
or grades one.

Rules kept here:
- Closed candles only, from the server's own candle stores (backend/app/chart.py: the feed's M15
  candles, the source's own lengths, or lengths built from real shorter candles, never over a hole).
  The forming candle, and a candle whose final values are not confirmed yet, are left out. A
  timeframe is analysed on its closed candles after the newest hole (``newest_run``: never across a
  hole, the same window backend/scripts/train_levelprob.py builds its levels from); with fewer than
  MIN_CANDLES of them it is listed as not supported, with the reason.
- Swings count from the close that confirmed them (``Swing.confirmed_at``), zones from their
  ``known_at``; core/structure.py never lets a later candle in.
- Off the request path. While the live feed runs, a thread of its own (``run``) checks every
  CHECK_SECONDS; without it (tests, live feed off) a request does the check, at most once per
  CHECK_SECONDS. A timeframe is asked again only when its next candle is due by the clock (or after
  REVISIT_SECONDS), and is worked out again only when its closed candles changed; a request reads
  the answer made by the last check (bytes kept per window and status). A candle due by the clock
  but not listed as closed yet is asked for on every check for GRACE_SECONDS (the store may list it a
  moment after its close), only then less often; a timeframe whose next candle is overdue by more
  than that is marked stale (M15: the answer's status too). Nothing here runs inside the feed's
  2-second loop, and /api/candles, /api/state and the streams never wait for it.
- Targets (the nearest level above and below, from M15 swings and zones with k = 2) are fixed once
  per closed M15 candle and never replaced: the next M15 close makes the next set. A set is the one
  a training example has for that close (backend/scripts/train_levelprob.py): levels known at the
  close ``levels_as_of``, the price is that M15 close (``price_at_computation``; the feed's price
  when the set was made is ``price_live``, for display only), and the window is
  [levels_as_of, levels_as_of + window): the same minutes, the same price and the same market-hours
  test (``levelprob.window_open``) as the trainer's example at t = levels_as_of. A set is made only
  within TARGET_MAX_AGE of its candle's close, with a fresh feed; its first seconds may have traded
  already, as in training (a side reached in them is shown as reached, below). While the live feed runs, every set is kept as shown
  (``target_sets``, for a restart within the same M15 candle: then the kept set of every window is
  shown again, not a new one), and a set whose window the market is open through is logged once per
  M15 candle and window in ``predictions`` (its own SQLite file, TRADEPILOT_LEVEL_PREDICTIONS_PATH)
  and settled after its window from M1 candles of the same feed (``levelprob.hit``: the M1 candles
  that open in [window_start, window_end), window_start = levels_as_of). This live record is
  reported apart from the model's backtest record, and per model: only the rows made under the
  current model file count, with the skill against that model's base rate and a week-block
  interval; it is read only by the rule fixed before any live row (levelprob.LIVE_MIN_WEEKS). Beside
  it, descriptive only, its calibration (``live_calibration``: the mean probability shown, the share
  of those targets reached and their gap, the gap's week-block interval from LIVE_MIN_WEEKS weeks).
- A side whose outcome is decided shows no percentage, as it is no forecast any more: on every
  check (the one that makes the set included) a side is ``reached`` once a closed M1 candle that
  opened in [window_start, now) traded at or beyond it (``levelprob.first_reach``: the rule of
  ``levelprob.hit`` and of the settlement, on the minutes so far), or the feed's price (``ok``) was at
  or beyond it at a check inside the window (kept for the set, as the price may come back); it says
  when (``reached_at``). A set whose window has ended is still shown (until the next set) but
  marked ``expired``, every side not reached with no percentage (reason "window_ended"). The
  logged rows stay as made at the close (they are scored from the close). Under status "error" or
  "insufficient" no set is shown at all.
- A percentage comes only from the fitted model file (TRADEPILOT_LEVELPROB_MODEL_PATH, written by
  backend/scripts/train_levelprob.py, re-read when it changes; refused when stored under another
  version, level rule (``levelprob.LEVEL_RULE``), market hours (``hours`` must be
  ``core.sessions.HOURS_LABEL``: the model's examples are the windows open under those hours),
  timeframe, k, feed, or another window of M15 candles than the one the levels are built from here:
  min(LIMIT, history_candles)) and
  only where levelprob's display rule allows it (at least MIN_BIN_N training examples in the bin AND
  the window's walk-forward Brier skill at least 0); else ``prob`` is null with reason
  "insufficient". Upper and lower are separate probabilities: they never add up to 100% by
  construction.
- An error costs this panel only: the last good answer stays (status "stale"), and with none the
  route answers 503 analysis_unavailable.
- Smart Money Concepts layers (2026-12-08, view only; core/smc.py): per supported timeframe ``smc``
  holds the newest few breaks (BOS / CHoCH), order blocks, fair value gaps, liquidity pools and sweeps,
  worked out with the structure (same run of closed candles after the newest hole, same swings and
  ATR, same ``as_of``, only when the closed candles changed) and never anything with ``known_at`` after
  ``as_of``; the answer's ``kill_zones`` lists the ICT kill zones (core.smc.kill_zones) from
  KILL_ZONE_DAYS_BACK UTC days back to two ahead, made once per UTC day. They never create, flip, block
  or grade a signal. An SMC failure (or no core/smc.py at all) costs only these layers: ``smc`` /
  ``kill_zones`` null, the structure, zones, targets and the chart unchanged. The view's own rules (core.smc's
  definitions stay as the research measured them; ``smc_block``): the feed trades 24/7, the broker does not, so
  an object made by a candle that opened while core.sessions has the market closed is left out, and such
  candles neither make nor sweep a day / Asian level (core's ``broker_hours``); PDH / PDL only of the newest
  ended New York day; one pool per level (same side, price and sweep: kept once, ``also_kinds``); the newest
  holding pools plus the nearest one on each side, then a few swept ones; M1 and H4 take their day levels
  from M5 and H1 (SMC_DAY_LEVELS_FROM); the sentences and labels the page never reads are not sent.
"""

from __future__ import annotations

import json
import logging
import math
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

import numpy as np
import pandas as pd

from backend.app.chart import ChartUnavailable
from backend.app.core import candles as cd
from backend.app.core import indicators as ind
from backend.app.core import levelprob as lp
from backend.app.core import sessions
from backend.app.core import structure as st

try:  # the SMC layers are view only: without core/smc.py, or with a broken one, the panel works as before
    from backend.app.core import smc
except Exception as _error:  # noqa: BLE001 - never this panel's (or the app's) failure
    smc = None  # type: ignore[assignment]
    _SMC_IMPORT_ERROR: str | None = f"{type(_error).__name__}: {_error}"
else:
    _SMC_IMPORT_ERROR = None

log = logging.getLogger("tradepilot.analysis")
if _SMC_IMPORT_ERROR is not None:
    log.warning("analysis: core.smc cannot be imported, the SMC layers stay off: %s", _SMC_IMPORT_ERROR)

WINDOW_SECONDS: dict[str, int] = dict(lp.WINDOWS)  # "30m" 1800, "1h" 3600, "4h" 14400
DEFAULT_WINDOW = "1h"
TIMEFRAMES = ("M1", "M5", "M15", "M30", "H1", "H4", "D1")  # the table's rows, shortest first
HIGHER = ("H1", "H4", "D1")
LEVEL_TF = "M15"  # targets: M15 swings and zones, ATR14(M15)
SETTLE_TF = "M1"
SIDES = ("up", "down")
K = st.DEFAULT_K  # 2
ATR_PERIOD = 14
MIN_CANDLES = 100  # closed candles a timeframe needs before its structure is shown
LIMIT = 1500  # candles asked from the store per timeframe (the chart keeps at most this many)
MAX_ZONES = st.MAX_ZONES  # 12 per timeframe
CHECK_SECONDS = 5.0  # between two checks of the candle stores
GRACE_SECONDS = 60.0  # a candle due by the clock but not listed yet is asked for on every check this long
TARGET_MAX_AGE = 60.0  # a target set is made at most this long after its M15 candle closed (training uses the close)
REVISIT_SECONDS = 900.0  # a timeframe is asked again at least this often (older candles may be revised)
SETS_KEPT_SECONDS = 7 * 86400  # shown target sets kept for a restart (the predictions stay for good)
STALE_SECONDS = 60.0  # a last check older than this (a stuck thread) makes the answer "stale"
GIVE_UP_SECONDS = 86400  # a window without its M1 candles this long after its end is excluded
DUE_ROWS = 500  # pending predictions settled per check at most
FEED_OK = "ok"
PRICED = ("ok", "late")  # feed states whose price is shown against the zones

# Smart Money Concepts layers (view only, core/smc.py): the newest few of each kind per timeframe.
SMC_MAX_ITEMS = 10  # order blocks / gaps: the newest 10 holding (not broken / filled) plus at most 10 broken / filled
SMC_POOLS_HOLDING = 12  # liquidity: the newest 12 pools not swept (the nearest one on each side always among them) ...
SMC_POOLS_SWEPT = 8  # ... plus at most the newest 8 swept ones
SMC_SHOWN = {"breaks": 10, "order_blocks": 2 * SMC_MAX_ITEMS, "fvgs": 2 * SMC_MAX_ITEMS,
             "liquidity": SMC_POOLS_HOLDING + SMC_POOLS_SWEPT, "sweeps": 10}  # fmt: skip  (at most, per list)
SMC_KEYS = tuple(SMC_SHOWN)  # the "smc" block's lists, in this order
SMC_LEFT_OUT = ("reason_mn", "label", "label_mn", "tf")  # core.smc fields the page never reads: not sent (size)
# Rows whose own candles hold no whole New York day take their PDH / PDL from another row's candles: 1500 M1
# candles cover 25 h, and UTC-aligned H4 candles straddle the day's 17:00 New York bounds.
SMC_DAY_LEVELS_FROM = {"M1": "M5", "H4": "H1"}
# The order the rows are asked for and worked out in a check: the rows SMC_DAY_LEVELS_FROM names first.
UPDATE_ORDER = tuple(sorted(TIMEFRAMES, key=lambda tf: tf not in SMC_DAY_LEVELS_FROM.values()))
DAY = 86400
KILL_ZONE_DAYS_BACK = 63  # the answer's kill zones: from this many UTC days before today's start (the H1 chart) ...
KILL_ZONE_DAYS_AHEAD = 2  # ... to this many days after it (always past now + 24 h); made once per UTC day
SMC_LOG_SECONDS = 300.0  # an SMC failure is logged at most this often per timeframe
_BROKEN, _FILLED = "broken", "filled"  # core.smc's states of an order block / a gap that is done
_EQUAL_KINDS = ("equal_highs", "equal_lows")
_DAY_KINDS = ("pdh", "pdl")
_KIND_RANK = {"pdh": 0, "pdl": 0, "asian_high": 1, "asian_low": 1, "equal_highs": 2, "equal_lows": 2}  # merged pools

# Why a timeframe is not supported (``reason``), and the same for the page.
NOT_AVAILABLE = "not_available"  # the source can neither give nor build this length
UNAVAILABLE = "unavailable"  # the source gave no candles of it right now, and none are kept
TOO_FEW = "too_few_candles"
HOLE = "hole"  # enough candles, but fewer than MIN_CANDLES after the newest hole
FAILED = "error"  # working it out failed (logged); the other timeframes are not touched
REASON_MN = {
    NOT_AVAILABLE: "Энэ интервалын лааг эх сурвалжаас авах боломжгүй",
    UNAVAILABLE: "Эх сурвалж одоогоор лаа өгөхгүй байна",
    TOO_FEW: f"Хаагдсан лаа {MIN_CANDLES}-аас цөөн тул бүтэц тооцоогүй",
    HOLE: f"Лааны цуваанд тасалдал бий: тасалдлаас хойш хаагдсан лаа {MIN_CANDLES}-аас цөөн тул бүтэц тооцоогүй",
    FAILED: "Энэ интервалыг тооцоолоход алдаа гарлаа",
}
PROB_MN = "Магадлал тооцоход өгөгдөл хүрэлцээгүй"
# The window touches a minute that is closed under the ASSUMED hours (core.sessions, not the broker's calendar):
# no probability. Said as "may be closed", since the hours are an estimate.
MARKET_CLOSED = "market_closed"
MARKET_CLOSED_MN = (
    "Энэ цонх зах зээл хаалттай байж болох цагтай давхцаж байгаа тул (ойролцоо цагийн хуваарь) магадлал харуулахгүй"
)
WINDOW_ENDED = "window_ended"  # the set's window is over: its outcome is decided, no percentage is shown
WINDOW_ENDED_MN = "Цонх дууссан: энэ магадлал хуучирсан"
REACHED = "reached"  # the price has reached this side inside its window: decided (a hit), no percentage is shown
REACHED_MN = "Үнэ энэ түвшинд хүрсэн: үр дүн тодорхой болсон тул магадлал харуулахгүй"
_STATE_MN = {st.UP: "өсөх", st.DOWN: "буурах"}
_MOVE_MN = {st.UP: "өсөлт", st.DOWN: "бууралт"}

# What the model block repeats of a window's walk-forward metrics (its fold list stays in the file).
METRIC_KEYS = (
    "n_test", "n_folds", "folds_with_skill", "purge_s", "brier", "brier_climatology", "skill",
    "base_rate_test", "eligible",
)  # fmt: skip

# Prediction log statuses.
PENDING, HIT, MISS, EXCLUDED = "pending", "hit", "miss", "excluded"
NO_M1, GAP = "no_m1", "gap"


class AnalysisUnavailable(RuntimeError):
    """There is no analysis to show: the first check has not succeeded."""


# --- small helpers ----------------------------------------------------------------------------------


def plain(value: Any) -> Any:
    """``value`` as JSON-safe Python: numpy numbers made plain, a number that is not finite made None."""
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, (int, np.integer)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        number = float(value)
        return round(number, 6) if math.isfinite(number) else None
    if isinstance(value, dict):
        return {str(key): plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    if hasattr(value, "to_dict"):
        return plain(value.to_dict())
    return None


def _swing(swing: st.Swing) -> dict[str, Any]:
    return {"kind": swing.kind, "time": int(swing.time), "price": plain(swing.price), "confirmed_at": int(swing.confirmed_at)}


def _price(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, np.integer, np.floating)):
        return None
    number = float(value)
    return number if math.isfinite(number) and number > 0 else None


def _closed_frame(bars: Iterable[dict[str, Any]]) -> pd.DataFrame:
    """The closed candles of a candles answer, oldest first (the forming and unconfirmed ones left out)."""
    rows = [
        (int(bar["time"]), float(bar["open"]), float(bar["high"]), float(bar["low"]), float(bar["close"]))
        for bar in bars
        if bar.get("closed")
    ]
    frame = pd.DataFrame(rows, columns=["time", "open", "high", "low", "close"])
    return frame.astype({"time": "int64", "open": float, "high": float, "low": float, "close": float})


def newest_run(closed: pd.DataFrame, step: int) -> pd.DataFrame:
    """The candles after the newest hole (all of them without one): what a timeframe is analysed on.

    The same window train_levelprob.py builds its levels from, so a live target and a trained one
    come from one rule.
    """
    times = closed["time"].to_numpy(dtype="int64")
    breaks = np.flatnonzero(np.diff(times) != step)
    if breaks.size == 0:
        return closed
    return closed.iloc[int(breaks[-1]) + 1 :].reset_index(drop=True)


def _backoff(step: int) -> float:
    """Seconds before a timeframe is asked again once its grace period is over (or when nothing was due)."""
    return min(max(step / 4.0, CHECK_SECONDS), 300.0)


def conflict_text(states: dict[str, str | None]) -> str | None:
    """A warning when the higher structure (H1, else H4) and the short one (M5, else M15) point opposite ways.

    The higher one is H1 when it is up or down, else H4; the short one is the first of M5 and M15
    that is supported (an M5 that is sideways is no conflict, and M15 is then not looked at).
    """
    high = next((tf for tf in ("H1", "H4") if states.get(tf) in (st.UP, st.DOWN)), None)
    low = next((tf for tf in ("M5", "M15") if states.get(tf) not in (None, st.INSUFFICIENT)), None)
    if high is None or low is None:
        return None
    higher, lower = states[high], states[low]
    if {higher, lower} != {st.UP, st.DOWN}:
        return None
    return f"{high} {_STATE_MN[higher]} бүтэцтэй, {low} дээр богино хугацааны {_MOVE_MN[lower]} үргэлжилж байна"


def _served(block: dict[str, Any], now: float, reached: dict[str, int | None] | None = None) -> dict[str, Any]:
    """A kept set as the answer shows it at ``now``: a side whose outcome is decided gets no percentage.

    ``reached`` gives, per side, when the price reached it inside the window (None: not yet): that side
    is "reached" with ``reached_at``. Once the window has ended the set is ``expired`` and every side not
    reached is "window_ended". Every side carries ``reached_at`` (None unless reached).
    """
    expired = now >= int(block["window_end"])
    gone = {"prob": None, "shown": False}
    ended = {**gone, "reason": WINDOW_ENDED, "why": WINDOW_ENDED, "reason_mn": WINDOW_ENDED_MN}
    sides: dict[str, Any] = {}
    for side in SIDES:
        item = block.get(side)
        at = (reached or {}).get(side)
        if item is None:
            sides[side] = None
        elif at is not None:
            sides[side] = {**item, **gone, "reason": REACHED, "why": REACHED, "reason_mn": REACHED_MN, "reached_at": int(at)}
        elif expired:
            sides[side] = {**item, **ended, "reached_at": None}
        else:
            sides[side] = {**item, "reached_at": None}
    return {**block, **sides, "expired": expired}


def _side(
    target: float, kind: str, label_mn: str, known_at: int, price: float, x: float | None, detail: dict[str, Any]
) -> dict[str, Any]:
    """One target of a set (the level above or below) as the API shows it."""
    distance = abs(target - price)
    shown = detail.get("prob") is not None
    return {
        "price": plain(target),
        "kind": kind,
        "label_mn": label_mn,
        "known_at": int(known_at),
        "distance_usd": round(distance, 2),
        "distance_pct": round(distance / price * 100.0, 3),
        "x": None if x is None else round(float(x), 3),  # distance / ATR14(M15)
        "prob": plain(detail.get("prob")) if shown else None,
        "n_examples": int(detail.get("n") or 0),
        "shown": shown,
        "reason": None if shown else (detail.get("reason") or lp.INSUFFICIENT),
        "why": None if shown else detail.get("why"),
        "reason_mn": None if shown else (MARKET_CLOSED_MN if detail.get("reason") == MARKET_CLOSED else PROB_MN),
    }


# --- Smart Money Concepts layers (view only) -------------------------------------------------------------


def _traded(open_time: int) -> bool:
    """Whether a candle that opened at ``open_time`` traded at the broker (core.sessions' assumed hours)."""
    return sessions.is_open(open_time)


def _out(item: Any) -> dict[str, Any]:
    """A core.smc object as JSON, without the fields the page never reads (SMC_LEFT_OUT)."""
    shown = plain(item)
    return {key: value for key, value in shown.items() if key not in SMC_LEFT_OUT} if isinstance(shown, dict) else shown


def _newest(items: Iterable[Any], as_of: int, count: int) -> list[dict[str, Any]]:
    """The newest ``count`` items knowable by ``as_of`` (by known_at; core's order kept on ties), oldest first, as JSON.

    Anything with a ``known_at`` after ``as_of`` is left out: core.smc never makes one, this is the last guard.
    """
    shown = [_out(item) for item in items]  # each core.smc object through its to_dict()
    known = [item for item in shown if isinstance(item, dict) and isinstance(item.get("known_at"), int)
             and item["known_at"] <= as_of]  # fmt: skip
    known.sort(key=lambda item: item["known_at"])  # stable
    return known[-count:] if count > 0 else []


def _active_first(items: list[Any], done: Callable[[Any], bool], count: int = SMC_MAX_ITEMS) -> list[Any]:
    """core.smc's ``max_items`` rule on a list in time order: from the newest back, the newest ``count`` items not
    ``done`` (holding) plus at most ``count`` done ones met before the last of those; oldest first."""
    kept: list[Any] = []
    active = finished = 0
    for item in reversed(items):
        if active >= count:
            break
        if done(item):
            if finished >= count:
                continue
            finished += 1
        else:
            active += 1
        kept.append(item)
    kept.reverse()
    return kept


def _view_pools(pools: list[Any], step: int) -> list[tuple[Any, list[str]]]:
    """The pools the chart shows, each with the other kinds merged into it (``also_kinds``), in core's order.

    Equal highs / lows made by a candle the broker did not trade (the confirming one, ``known_at - step``, or the
    first pivot, ``start_time``) are left out; PDH / PDL only of the newest ended day ("the previous day"); pools of
    the same side, price and sweep (a day's high made in its Asian session: PDH = Asian H) are one, the PDH / PDL
    kept before an Asian level and an Asian level before equal highs / lows.
    """
    kept = [p for p in pools if p.kind not in _EQUAL_KINDS
            or (_traded(p.known_at - step) and (p.start_time is None or _traded(p.start_time)))]  # fmt: skip
    ends = [p.known_at for p in kept if p.kind in _DAY_KINDS]
    if ends:
        kept = [p for p in kept if p.kind not in _DAY_KINDS or p.known_at == max(ends)]
    groups: dict[tuple[Any, ...], list[Any]] = {}
    for p in kept:
        groups.setdefault((p.side, p.price, p.swept_at), []).append(p)
    merged: list[tuple[Any, list[str]]] = []
    for p in kept:
        group = groups[(p.side, p.price, p.swept_at)]
        lead = min(group, key=lambda q: (_KIND_RANK.get(q.kind, 3), q.known_at))
        if p is lead:
            merged.append((p, sorted({q.kind for q in group if q is not p} - {p.kind})))
    return merged


def _take_newest(indexes: list[int], pools: list[Any], limit: int, chosen: set[int]) -> None:
    """Add the newest of ``indexes`` (by known_at) to ``chosen`` while at most ``limit`` of them are chosen. Pools
    known at one moment (a day's PDH and PDL, an Asian range's high and low) go in together or not at all."""
    count = sum(1 for i in indexes if i in chosen)
    moments: dict[int, list[int]] = {}
    for i in indexes:
        if i not in chosen:
            moments.setdefault(int(pools[i].known_at), []).append(i)
    for moment in sorted(moments, reverse=True):
        group = moments[moment]
        if count + len(group) > limit:
            break
        chosen.update(group)
        count += len(group)


def _pools_out(items: list[tuple[Any, list[str]]], as_of: int) -> list[dict[str, Any]]:
    """The liquidity list: the previous day's PDH / PDL (swept or not) and the nearest holding (not swept) pool on
    each side, then the newest holding ones up to SMC_POOLS_HOLDING in all and the newest swept ones up to
    SMC_POOLS_SWEPT in all; oldest first by known_at, as JSON.

    A holding buy-side pool lies above every high since it was known (else it would be swept), so the nearest one
    to the price is the lowest; the nearest sell-side one the highest.
    """
    items = [(p, also) for p, also in items if p.known_at <= as_of]
    pools = [p for p, _ in items]
    holding = [i for i, p in enumerate(pools) if p.swept_at is None or p.swept_at > as_of]
    swept = [i for i, p in enumerate(pools) if not (p.swept_at is None or p.swept_at > as_of)]
    chosen = {i for i, p in enumerate(pools) if p.kind in _DAY_KINDS}  # only the newest day's (_view_pools)
    for side, nearest in (("buy", min), ("sell", max)):
        own = [i for i in holding if pools[i].side == side]
        if own:
            chosen.add(nearest(own, key=lambda i: (pools[i].price, pools[i].known_at)))
    _take_newest(holding, pools, SMC_POOLS_HOLDING, chosen)
    _take_newest(swept, pools, SMC_POOLS_SWEPT, chosen)
    shown = [{**_out(items[i][0]), "also_kinds": items[i][1]} for i in sorted(chosen)]
    shown.sort(key=lambda item: item["known_at"])  # stable: core's order on ties
    return shown


def smc_block(
    candles: pd.DataFrame,
    swings: list[st.Swing],
    atr: pd.Series,
    as_of: int,
    tf: str,
    step: int,
    *,
    day_candles: pd.DataFrame | None = None,
    day_step: int | None = None,
) -> dict[str, Any] | None:
    """One timeframe's SMC layers at ``as_of`` (core.smc on the closed candles analysed), or None without core.smc.

    ``candles`` are the closed candles after the newest hole, ``swings`` their confirmed swings (k = 2) and
    ``atr`` their ATR14, row by row: the structure's own inputs. ``day_candles`` / ``day_step``: another row's
    closed candles the PDH / PDL come from (SMC_DAY_LEVELS_FROM), or None. The view's rules (module text): an
    object whose deciding candle the broker did not trade is left out, before the newest few are picked: a break
    by its breaking candle, an order block by its break's candle and its own, a gap by its three candles, a sweep
    by its sweeping candle and the one that closed back. Raises what core.smc raises (the caller isolates it).
    """
    if smc is None:
        return None
    breaks = [b for b in smc.breaks(candles, swings, as_of, tf, step) if _traded(b.known_at - step)]
    blocks = smc.order_blocks(candles, breaks, atr, as_of, tf, step, max_items=None)
    blocks = [o for o in blocks if o.known_at <= as_of and _traded(o.known_at - step) and _traded(o.candle_time)]
    blocks = _active_first(blocks, lambda o: o.state == _BROKEN)
    gaps = smc.fair_value_gaps(candles, atr, as_of, tf, step, max_items=None)
    gaps = [g for g in gaps
            if g.known_at <= as_of and _traded(g.time - step) and _traded(g.time) and _traded(g.known_at - step)]  # fmt: skip
    gaps = _active_first(gaps, lambda g: g.state == _FILLED)
    found = smc.liquidity(candles, swings, as_of, tf, step, atr=atr, broker_hours=True, day_candles=day_candles,
                          day_step=day_step)  # fmt: skip
    pools = _view_pools(found, step)
    hunts, seen = [], set()
    for s in smc.sweeps(candles, [p for p, _ in pools], as_of, tf, step):
        if _traded(s.time) and _traded(s.known_at - step) and (s.side, s.level, s.time) not in seen:
            seen.add((s.side, s.level, s.time))
            hunts.append(s)
    return {
        "as_of": int(as_of),
        "breaks": _newest(breaks, as_of, SMC_SHOWN["breaks"]),
        "order_blocks": _newest(blocks, as_of, SMC_SHOWN["order_blocks"]),
        "fvgs": _newest(gaps, as_of, SMC_SHOWN["fvgs"]),
        "liquidity": _pools_out(pools, as_of),
        "sweeps": _newest(hunts, as_of, SMC_SHOWN["sweeps"]),
    }


def kill_zone_span(now: float) -> tuple[int, int]:
    """The UTC span the answer's kill zones cover: whole days around ``now`` (the H1 chart's days and the next 24 h)."""
    today = int(now) // DAY * DAY
    return today - KILL_ZONE_DAYS_BACK * DAY, today + KILL_ZONE_DAYS_AHEAD * DAY


def kill_zones_block(now: float) -> list[dict[str, Any]] | None:
    """The ICT kill zones (core.smc.kill_zones) over ``kill_zone_span(now)``, oldest first, each {name, start, end};
    None without core.smc."""
    if smc is None:
        return None
    start, end = kill_zone_span(now)
    zones = [_out(zone) for zone in smc.kill_zones(start, end)]
    return sorted(zones, key=lambda zone: (zone["start"], zone["end"]))


# --- the model file ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class LevelModel:
    """A checked data/levelprob_model.json."""

    data: dict[str, Any]
    trained_at: int

    def detail(self, window: str, x: float | None, side: str) -> dict[str, Any]:
        return lp.predict_detail(self.data, window, x, side)


def level_window(history_candles: int) -> int:
    """The M15 candles the live levels come from: LIMIT, or fewer when the feed keeps fewer (history_candles)."""
    return min(LIMIT, int(history_candles))


def parse_model(data: Any, source: tuple[str, str], lookback: int = LIMIT) -> LevelModel:
    """The model, or ValueError when it is not one this server may show (levelprob.check_model and more).

    ``lookback`` is the window the server builds its levels from (``level_window``): a model fitted on
    levels from another window scores other targets.
    """
    lp.check_model(data)
    trained_at = data.get("trained_at")
    if isinstance(trained_at, bool) or not isinstance(trained_at, int) or not 0 < trained_at < cd.MAX_TIME:
        raise ValueError("the model file has no trained_at time")
    if data.get("tf_for_levels", LEVEL_TF) != LEVEL_TF:
        raise ValueError(f"the model was fitted on levels of another timeframe than {LEVEL_TF}")
    k = data.get("k", K)
    if isinstance(k, bool) or k != K:
        raise ValueError(f"the model was fitted on swings with another k than {K}")
    # The level rule and the window the levels come from: a model of other targets would score these wrongly.
    if data.get("level_rule") != lp.LEVEL_RULE:
        raise ValueError(f"the model was fitted under another level rule than {lp.LEVEL_RULE!r}")
    # The examples are the windows open under these hours; the server marks market_open, hides percentages and
    # logs live rows by its own (core.sessions): a model of other hours would be scored on other windows.
    if data.get("hours") != sessions.HOURS_LABEL:
        raise ValueError("the model was fitted under other market hours than core.sessions.HOURS_LABEL (retrain)")
    fitted = data.get("lookback")
    if isinstance(fitted, bool) or fitted != lookback:
        raise ValueError(
            f"the model was fitted on levels from {fitted!r} M15 candles, the server builds them from the last {lookback} "
            f"(retrain with --lookback {lookback})"
        )
    named = data.get("source")
    if isinstance(named, dict) and (named.get("source"), named.get("symbol")) != tuple(source):
        raise ValueError("the model was fitted on another source or instrument")
    return LevelModel(data, trained_at)


class ModelFile:
    """The model file, re-read when it changes (size or modification time); no file or a bad one: no model."""

    def __init__(self, path: str | Path, source: tuple[str, str], lookback: int = LIMIT) -> None:
        self.path = Path(path)
        self._source = source
        self.lookback = int(lookback)
        self._seen: tuple[int, int] | None = None
        self._model: LevelModel | None = None
        self.reason: str | None = "no_model"

    def current(self) -> LevelModel | None:
        try:
            stat = self.path.stat()
        except OSError:
            self._seen, self._model, self.reason = None, None, "no_model"
            return None
        key = (stat.st_mtime_ns, stat.st_size)
        if key == self._seen:
            return self._model
        try:
            text = self.path.read_text(encoding="utf-8")
        except OSError as error:  # held by the training script for a moment: tried again on the next check
            log.info("level model: %s cannot be read now: %s", self.path.name, type(error).__name__)
            return self._model
        self._seen = key
        try:
            self._model, self.reason = parse_model(json.loads(text), self._source, self.lookback), None
        except (ValueError, TypeError, KeyError, AttributeError) as error:
            log.warning("level model: %s is not used: %s", self.path.name, error)
            self._model, self.reason = None, "invalid_model"
        return self._model

    def block(self, model: LevelModel | None) -> dict[str, Any]:
        """The ``model`` block of the answer: the backtest record per window, never the live one."""
        rule = {"min_bin_n": lp.MIN_BIN_N, "min_skill": lp.MIN_SKILL}
        if model is None:
            return {"available": False, "reason": self.reason, "trained_at": None, "data_range": None,
                    "display_rule": rule, "metrics": {}, "reliability": {}}  # fmt: skip
        metrics: dict[str, Any] = {}
        reliability: dict[str, Any] = {}
        for window in WINDOW_SECONDS:
            entry = model.data["windows"][window]
            measured = entry.get("metrics") or {}
            rows = [entry["bins"]] + (list(entry["by_side"].values()) if entry.get("sides") == "split" else [])
            metrics[window] = {
                **{key: plain(measured.get(key)) for key in METRIC_KEYS},
                "climatology": plain(entry.get("climatology")),
                "sides": entry.get("sides"),
                "bins_shown": sum(1 for group in rows for row in group if row.get("shown")),
            }
            reliability[window] = plain(entry.get("reliability") or [])
        return {
            "available": True,
            "reason": None,
            "trained_at": model.trained_at,
            "data_range": plain(model.data.get("data_range")),
            "tf_for_levels": LEVEL_TF,
            "k": K,
            "level_rule": lp.LEVEL_RULE,
            "hours": sessions.HOURS_LABEL,  # the model's (checked equal): every number rests on these assumed hours
            "lookback": self.lookback,
            "display_rule": rule,
            "metrics": metrics,
            "reliability": reliability,
        }


# --- the prediction log ------------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS predictions (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    symbol TEXT NOT NULL,
    candle_time INTEGER NOT NULL,          -- open time of the closed M15 candle the levels were known at
    computed_at INTEGER NOT NULL,          -- when the set was computed (UTC seconds, at most TARGET_MAX_AGE after the close)
    window_name TEXT NOT NULL,             -- 30m | 1h | 4h
    window_start INTEGER NOT NULL,         -- levels_as_of: the M15 close (the trainer's t)
    window_end INTEGER NOT NULL,           -- window_start + the window: M1 candles opening in [start, end) count
    side TEXT NOT NULL CHECK (side IN ('up', 'down')),
    target REAL NOT NULL,
    kind TEXT NOT NULL,                    -- swing_high | swing_low | zone
    label_mn TEXT NOT NULL,
    known_at INTEGER NOT NULL,             -- when the level became knowable
    price REAL NOT NULL,                   -- the M15 close at window_start (the trainer's price)
    atr REAL NOT NULL,                     -- ATR14(M15) of the last closed candle
    x REAL,                                -- |target - price| / atr
    prob REAL,                             -- the probability shown, NULL when none was shown
    n INTEGER NOT NULL,                    -- training examples in its bin
    why TEXT,                              -- why none was shown (levelprob.predict_detail)
    model_trained_at INTEGER,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'hit', 'miss', 'excluded')),
    settled_at INTEGER,
    settle_reason TEXT,                    -- excluded: no_m1 | gap
    UNIQUE (source, symbol, candle_time, window_name, side)
);
CREATE INDEX IF NOT EXISTS predictions_due ON predictions (source, symbol, status, window_end);
-- Every target set as it was shown (also those never logged above: the market closed in its window, or no
-- level on either side), so a restart within the same M15 candle shows it again instead of a new one.
-- Kept SETS_KEPT_SECONDS; the predictions above are the record and stay.
CREATE TABLE IF NOT EXISTS target_sets (
    source TEXT NOT NULL,
    symbol TEXT NOT NULL,
    candle_time INTEGER NOT NULL,
    window_name TEXT NOT NULL,
    computed_at INTEGER NOT NULL,
    body TEXT NOT NULL,                    -- the set as the API shows it (JSON)
    PRIMARY KEY (source, symbol, candle_time, window_name)
);
"""
_INSERT_COLUMNS = (
    "source", "symbol", "candle_time", "computed_at", "window_name", "window_start", "window_end", "side",
    "target", "kind", "label_mn", "known_at", "price", "atr", "x", "prob", "n", "why", "model_trained_at",
)  # fmt: skip


WEEK = 7 * 86400
MONDAY = 4 * 86400  # 1970-01-05 00:00 UTC: the live record's week blocks start on a Monday (as the trainer's)
VERDICT_CONFIRMED, VERDICT_NOT_CONFIRMED = "confirmed", "not_confirmed"


def _empty_record(model_trained_at: int | None = None) -> dict[str, dict[str, Any]]:
    return {
        window: {"settled": 0, "hits": 0, "brier": None, "scored": 0, "scored_hits": 0, "closes": 0, "pending": 0,
                 "excluded": 0, "since": None, "model_trained_at": model_trained_at, "other_models": 0, **_no_skill(),
                 **_no_calibration()}
        for window in WINDOW_SECONDS
    }  # fmt: skip


def _no_calibration() -> dict[str, Any]:
    """The calibration fields of a window without scored rows (``live_calibration``)."""
    return {"mean_prob": None, "reached_share": None, "calibration_gap": None, "gap_lo": None, "gap_hi": None}


def _no_skill() -> dict[str, Any]:
    """The live skill fields of a window without a reference (no model) or without scored rows."""
    return {"brier_reference": None, "skill": None, "skill_lo": None, "skill_hi": None, "weeks": 0, "verdict": None,
            "min_weeks": lp.LIVE_MIN_WEEKS, "min_scored": lp.LIVE_MIN_SCORED}  # fmt: skip


def _climatology(model: LevelModel | None) -> dict[str, float] | None:
    """The current model's base rate per window (its training set's hit rate): the live skill's reference."""
    if model is None:
        return None
    out: dict[str, float] = {}
    for window in WINDOW_SECONDS:
        value = (model.data["windows"].get(window) or {}).get("climatology")
        if not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value) and 0 <= value <= 1:
            out[window] = float(value)
    return out


def live_skill(n: np.ndarray, hits: np.ndarray, squared: np.ndarray, climatology: float) -> dict[str, Any]:
    """The live skill of one window from its week blocks (scored rows, hits, the model's squared errors per week).

    The reference is the model's own base rate ``climatology`` given to every row (Brier of climatology,
    as in the walk-forward record); skill = 1 - Brier / reference. The 95% interval resamples whole weeks
    (LIVE_DRAWS draws, seed LIVE_SEED), as neighbouring rows share most of their window. It is given only
    from levelprob.LIVE_MIN_WEEKS weeks on: with a few weeks a percentile bootstrap of weekly blocks is no
    95% interval (with 2 weeks it only spans the two weekly skills), and even at 8 it is approximate (a
    block bootstrap tends to be too narrow). The verdict is given only once the reading rule is met
    (LIVE_MIN_WEEKS weeks, LIVE_MIN_SCORED rows): confirmed when the interval's lower end is above 0, else
    not confirmed. None before: no conclusion.
    """
    out = _no_skill()
    n, hits, squared = (np.asarray(a, dtype=float) for a in (n, hits, squared))
    total = float(n.sum())
    out["weeks"] = int((n > 0).sum())
    if total <= 0:
        return out
    c = float(climatology)
    reference = n * c * c - 2.0 * c * hits + hits  # sum over the week's rows of (c - y)^2, y in {0, 1}
    out["brier_reference"] = round(float(reference.sum()) / total, 6)
    if reference.sum() > 0:
        out["skill"] = round(1.0 - float(squared.sum()) / float(reference.sum()), 6)
    if out["weeks"] >= lp.LIVE_MIN_WEEKS and out["skill"] is not None:
        rng = np.random.default_rng(lp.LIVE_SEED)
        picks = rng.integers(0, n.size, (lp.LIVE_DRAWS, n.size))
        with np.errstate(divide="ignore", invalid="ignore"):
            draws = 1.0 - squared[picks].sum(axis=1) / reference[picks].sum(axis=1)
        if np.isfinite(draws).all():
            lo, hi = np.percentile(draws, [2.5, 97.5])
            out["skill_lo"], out["skill_hi"] = round(float(lo), 6), round(float(hi), 6)
    if out["weeks"] >= lp.LIVE_MIN_WEEKS and total >= lp.LIVE_MIN_SCORED:
        confirmed = out["skill_lo"] is not None and out["skill_lo"] > 0
        out["verdict"] = VERDICT_CONFIRMED if confirmed else VERDICT_NOT_CONFIRMED
    return out


def live_calibration(n: np.ndarray, hits: np.ndarray, prob_sum: np.ndarray) -> dict[str, Any]:
    """How the shown probabilities compare with what was reached, from one window's week blocks (scored rows,
    hits and the sum of the shown probabilities per week).

    ``mean_prob`` = the mean probability shown, ``reached_share`` = the share of those targets reached,
    ``calibration_gap`` = reached - shown (each rounded to 6 places). The gap's 95% interval resamples whole
    weeks with the very draws ``live_skill`` makes (LIVE_DRAWS draws, seed LIVE_SEED) and is given only from
    levelprob.LIVE_MIN_WEEKS weeks on (approximate, as the skill's). Descriptive only: no verdict, and the
    reading rule is unchanged.
    """
    out = _no_calibration()
    n, hits, prob_sum = (np.asarray(a, dtype=float) for a in (n, hits, prob_sum))
    total = float(n.sum())
    if total <= 0:
        return out
    shown = float(prob_sum.sum()) / total
    reached = float(hits.sum()) / total
    out["mean_prob"] = round(shown, 6)
    out["reached_share"] = round(reached, 6)
    out["calibration_gap"] = round(reached - shown, 6)
    if n.size >= lp.LIVE_MIN_WEEKS:
        picks = np.random.default_rng(lp.LIVE_SEED).integers(0, n.size, (lp.LIVE_DRAWS, n.size))
        with np.errstate(divide="ignore", invalid="ignore"):
            drawn = n[picks].sum(axis=1)
            gaps = hits[picks].sum(axis=1) / drawn - prob_sum[picks].sum(axis=1) / drawn
        if np.isfinite(gaps).all():
            lo, hi = np.percentile(gaps, [2.5, 97.5])
            out["gap_lo"], out["gap_hi"] = round(float(lo), 6), round(float(hi), 6)
    return out


class PredictionLog:
    """data/level_predictions.db seen through one feed (source, symbol). One connection, one lock.

    Opened on first use. Reading never creates the file; only writing does (``record``, ``settle``),
    and the service writes only while the live feed runs.
    """

    def __init__(self, path: str | Path, source: tuple[str, str]) -> None:
        self.path = Path(path)
        self._feed = (str(source[0]), str(source[1]))
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = None
        self._ready = False

    def _conn(self, create: bool) -> sqlite3.Connection | None:
        if self._db is None:
            if not create and not self.path.exists():
                return None
            self.path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None, timeout=5.0)
            db.row_factory = sqlite3.Row
            self._db = db
        if create and not self._ready:
            self._db.executescript(SCHEMA)
            self._ready = True
        return self._db

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db, self._ready = None, False

    def record(self, candle_time: int, sets: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """Keep each window's set unless one is kept for this M15 candle already; every kept set of it, by window.

        Each set goes to ``target_sets`` as shown. A set whose window the market is open through
        (``market_open``) with a level on some side is also logged in ``predictions``, one row per side,
        and is marked ``logged``. A window with a stored set is never written again (not a side that is
        missing there either): a set is one computation, never two mixed. One transaction.
        """
        with self._lock:
            db = self._conn(create=True)
            assert db is not None
            marks = ", ".join("?" for _ in _INSERT_COLUMNS)
            insert = f"INSERT OR IGNORE INTO predictions ({', '.join(_INSERT_COLUMNS)}) VALUES ({marks})"
            db.execute("BEGIN IMMEDIATE")
            try:
                for window, block in sets.items():
                    if self._kept(db, candle_time, window):
                        continue
                    sides = [side for side in SIDES if block.get(side) is not None]
                    logged = bool(block.get("market_open", True)) and bool(sides)
                    shown = {**block, "logged": logged}
                    db.execute(
                        "INSERT INTO target_sets (source, symbol, candle_time, window_name, computed_at, body) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (*self._feed, int(candle_time), window, int(block["computed_at"]),
                         json.dumps(plain(shown), ensure_ascii=False, allow_nan=False)),
                    )  # fmt: skip
                    if not logged:
                        continue  # the record measures only what the model covers: windows with the market open
                    for side in sides:
                        target = block[side]
                        db.execute(
                            insert,
                            (
                                *self._feed, int(candle_time), int(block["computed_at"]), window,
                                int(block["window_start"]), int(block["window_end"]), side,
                                float(target["price"]), target["kind"], target["label_mn"], int(target["known_at"]),
                                float(block["price_at_computation"]), float(block["atr"]), target["x"],
                                target["prob"], int(target["n_examples"]), target["why"], block["model_trained_at"],
                            ),
                        )  # fmt: skip
                db.execute(
                    "DELETE FROM target_sets WHERE source = ? AND symbol = ? AND candle_time < ?",
                    (*self._feed, int(candle_time) - SETS_KEPT_SECONDS),
                )
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
            return self._sets(db, candle_time)

    def _kept(self, db: sqlite3.Connection, candle_time: int, window: str) -> bool:
        for table in ("target_sets", "predictions"):
            row = db.execute(
                f"SELECT 1 FROM {table} WHERE source = ? AND symbol = ? AND candle_time = ? AND window_name = ? LIMIT 1",
                (*self._feed, int(candle_time), window),
            ).fetchone()
            if row is not None:
                return True
        return False

    def _sets(self, db: sqlite3.Connection, candle_time: int) -> dict[str, dict[str, Any]]:
        """The kept sets of one M15 candle by window: from ``target_sets``, else rebuilt from its logged rows."""
        found: dict[str, dict[str, Any]] = {}
        for row in db.execute(
            "SELECT window_name, body FROM target_sets WHERE source = ? AND symbol = ? AND candle_time = ?",
            (*self._feed, int(candle_time)),
        ):
            found[row["window_name"]] = json.loads(row["body"])
        grouped: dict[str, list[sqlite3.Row]] = {}
        for row in db.execute(
            "SELECT * FROM predictions WHERE source = ? AND symbol = ? AND candle_time = ? ORDER BY id",
            (*self._feed, int(candle_time)),
        ):
            grouped.setdefault(row["window_name"], []).append(row)
        for window, rows in grouped.items():
            if window not in found:  # a file written before target_sets existed
                found[window] = _set_from_rows(window, rows)
        return {window: found[window] for window in WINDOW_SECONDS if window in found}

    def sets(self, candle_time: int) -> dict[str, dict[str, Any]]:
        """The kept sets of one M15 candle (a restart within it shows them again); {} without any. Never creates."""
        with self._lock:
            db = self._conn(create=False)
            if db is None:
                return {}
            try:
                return self._sets(db, candle_time)
            except sqlite3.OperationalError as error:
                if "no such table" in str(error):
                    return {}
                raise

    def due(self, now: float) -> list[sqlite3.Row]:
        """Pending predictions whose window has ended by ``now``, oldest window end first."""
        with self._lock:
            db = self._conn(create=False)
            if db is None:
                return []
            try:
                return db.execute(
                    "SELECT * FROM predictions WHERE source = ? AND symbol = ? AND status = 'pending' "
                    "AND window_end <= ? ORDER BY window_end, id LIMIT ?",
                    (*self._feed, int(now), DUE_ROWS),
                ).fetchall()
            except sqlite3.OperationalError as error:
                if "no such table" in str(error):
                    return []
                raise

    def settle(self, updates: list[tuple[int, str, str | None]], at: int) -> int:
        """Set each (id, status, reason) once: a settled row is never changed again. Returns the rows changed."""
        if not updates:
            return 0
        with self._lock:
            db = self._conn(create=True)
            assert db is not None
            before = db.total_changes
            db.execute("BEGIN IMMEDIATE")
            try:
                db.executemany(
                    "UPDATE predictions SET status = ?, settle_reason = ?, settled_at = ? "
                    "WHERE id = ? AND status = 'pending'",
                    [(status, reason, int(at), int(row_id)) for row_id, status, reason in updates],
                )
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
            return db.total_changes - before

    def summary(
        self, model_trained_at: int | None = None, climatology: dict[str, float] | None = None
    ) -> dict[str, dict[str, Any]]:
        """The live record per window of one model: settled (hit or miss), hits, the Brier score of the shown probabilities.

        Only rows made under the model trained at ``model_trained_at`` count (None: rows made without a
        model): a retrained model (or another level rule) starts a record of its own, never one blended
        with the last. ``other_models`` is how many settled rows belong to other models (not counted here).
        ``scored`` is how many settled rows had a probability shown (the Brier score's count); ``brier``
        is None without any. With the model's base rate per window (``climatology``) also the live skill
        against it, its week-block interval and the verdict of the pre-set reading rule (``live_skill``).
        With or without it, the calibration of the scored rows (``live_calibration``): ``scored_hits`` of the
        ``scored`` rows reached their target, ``closes`` is how many distinct M15 closes they come from.
        Rows of other feeds are never counted.
        """
        record = _empty_record(model_trained_at)
        with self._lock:
            db = self._conn(create=False)
            if db is None:
                return record
            try:
                rows = db.execute(
                    """
                    SELECT window_name,
                           SUM(mine AND status IN ('hit', 'miss')) AS settled,
                           SUM(mine AND status = 'hit') AS hits,
                           SUM(mine AND status = 'pending') AS pending,
                           SUM(mine AND status = 'excluded') AS excluded,
                           SUM(mine AND prob IS NOT NULL AND status IN ('hit', 'miss')) AS scored,
                           SUM(mine AND prob IS NOT NULL AND status = 'hit') AS scored_hits,
                           COUNT(DISTINCT CASE WHEN mine AND prob IS NOT NULL AND status IN ('hit', 'miss')
                                               THEN candle_time END) AS closes,
                           AVG(CASE WHEN mine AND prob IS NOT NULL AND status IN ('hit', 'miss')
                                    THEN (prob - (status = 'hit')) * (prob - (status = 'hit')) END) AS brier,
                           MIN(CASE WHEN mine THEN computed_at END) AS since,
                           SUM(NOT mine AND status IN ('hit', 'miss')) AS other_models
                    FROM (SELECT *, (model_trained_at IS ?) AS mine FROM predictions WHERE source = ? AND symbol = ?)
                    GROUP BY window_name
                    """,
                    (model_trained_at, *self._feed),
                ).fetchall()
                weeks = db.execute(
                    """
                    SELECT window_name, (window_start - ?) / ? AS week, COUNT(*) AS n, SUM(status = 'hit') AS hits,
                           SUM((prob - (status = 'hit')) * (prob - (status = 'hit'))) AS squared,
                           SUM(prob) AS prob_sum
                    FROM predictions
                    WHERE source = ? AND symbol = ? AND model_trained_at IS ? AND prob IS NOT NULL
                          AND status IN ('hit', 'miss')
                    GROUP BY window_name, week ORDER BY window_name, week
                    """,
                    (MONDAY, WEEK, *self._feed, model_trained_at),
                ).fetchall()
            except sqlite3.OperationalError as error:
                if "no such table" in str(error):
                    return record
                raise
        blocks: dict[str, list[sqlite3.Row]] = {}
        for row in weeks:
            blocks.setdefault(row["window_name"], []).append(row)
        for row in rows:
            if row["window_name"] in record:
                record[row["window_name"]] = {
                    "settled": int(row["settled"] or 0),
                    "hits": int(row["hits"] or 0),
                    "brier": None if row["brier"] is None else round(float(row["brier"]), 6),
                    "scored": int(row["scored"] or 0),
                    "scored_hits": int(row["scored_hits"] or 0),
                    "closes": int(row["closes"] or 0),
                    "pending": int(row["pending"] or 0),
                    "excluded": int(row["excluded"] or 0),
                    "since": None if row["since"] is None else int(row["since"]),
                    "model_trained_at": model_trained_at,
                    "other_models": int(row["other_models"] or 0),
                    **_no_skill(),
                    **_no_calibration(),
                }
        for window, found in blocks.items():
            if window not in record:
                continue
            n = np.array([float(r["n"]) for r in found])
            hits = np.array([float(r["hits"] or 0) for r in found])
            record[window].update(live_calibration(n, hits, np.array([float(r["prob_sum"] or 0.0) for r in found])))
            if climatology and window in climatology:
                record[window].update(
                    live_skill(n, hits, np.array([float(r["squared"] or 0.0) for r in found]), climatology[window])
                )
        return record


def _set_from_rows(window: str, rows: list[sqlite3.Row]) -> dict[str, Any]:
    """A stored target set, shown exactly as it was computed."""
    first = rows[0]
    price = float(first["price"])
    sides: dict[str, Any] = {side: None for side in SIDES}
    for row in rows:
        detail = {"prob": row["prob"], "n": row["n"], "reason": lp.INSUFFICIENT, "why": row["why"]}
        sides[row["side"]] = _side(
            float(row["target"]), row["kind"], row["label_mn"], int(row["known_at"]), price, row["x"], detail
        )
    return {
        "window": window,
        "computed_at": int(first["computed_at"]),
        "candle_time": int(first["candle_time"]),
        "levels_as_of": int(first["candle_time"]) + cd.timeframe_seconds(LEVEL_TF),
        "price_at_computation": plain(price),
        "price_live": None,  # not logged
        "atr": plain(first["atr"]),
        "window_start": int(first["window_start"]),
        "window_end": int(first["window_end"]),
        "model_trained_at": first["model_trained_at"],
        "logged": True,
        "market_open": True,  # only windows with the market open are logged
        "up": sides["up"],
        "down": sides["down"],
    }


# --- one timeframe -------------------------------------------------------------------------------------


@dataclass
class _Frame:
    """What is kept of one timeframe between checks."""

    tf: str
    step: int
    key: tuple | None = None  # (closed candles, first open, last open, the store's rev): changes mean work
    closed: pd.DataFrame | None = None  # every closed candle the store gave (M1: also for the settlement)
    used: int = 0  # closed candles after the newest hole: the ones analysed
    reason: str | None = UNAVAILABLE  # None: supported
    last_open: int | None = None
    as_of: int | None = None  # close time of the newest closed candle: what is known is known by then
    gaps: int = 0  # breaks among all the closed candles the store gave
    swings: list[st.Swing] = field(default_factory=list)
    zones: list[st.Zone] = field(default_factory=list)
    atr: float | None = None
    structure: dict[str, Any] | None = None
    zones_out: list[dict[str, Any]] = field(default_factory=list)
    run: pd.DataFrame | None = None  # the closed candles analysed (after the newest hole); None: not supported
    smc_out: dict[str, Any] | None = None  # the SMC layers (view only); None: not supported, or they failed
    smc_logged_at: float = -math.inf  # timer: the last SMC failure logged for this timeframe
    asked_at: float = -math.inf  # source time of the last ask
    next_ask: float = -math.inf
    failed: bool = False  # the newest ask failed: what is kept is older

    @property
    def supported(self) -> bool:
        return self.reason is None

    def clear(self, reason: str) -> None:
        """Nothing to show for this timeframe (the candles kept stay, for the settlement)."""
        self.reason = reason
        self.swings, self.zones, self.zones_out = [], [], []
        self.atr, self.structure, self.smc_out, self.run = None, None, None, None

    def due(self, now: float) -> bool:
        if now < self.next_ask:
            return False
        if self.last_open is None:
            return True
        return now >= self.last_open + 2 * self.step or now - self.asked_at >= REVISIT_SECONDS

    def retry_at(self, now: float) -> float:
        """When to ask again after an answer that brought no newer candle.

        While the next candle is due by the clock (it has closed) but not listed yet, on every check for
        GRACE_SECONDS: the store may list a candle as closed a moment after its close (the feed polls every
        2 s; a stream-closed bar waits for REST). Only after that, the slower backoff.
        """
        if self.last_open is not None:
            due_at = self.last_open + 2 * self.step  # the close of the candle after the newest closed one
            if due_at <= now < due_at + GRACE_SECONDS:
                return now
        return now + _backoff(self.step)

    def late(self, now: float) -> bool:
        """Whether the newest closed candle is older than it should be: the next one closed GRACE_SECONDS ago."""
        return self.as_of is not None and now >= self.as_of + self.step + GRACE_SECONDS

    def block(self, price: float | None, now: float) -> dict[str, Any]:
        support = resistance = None
        if self.supported and price is not None:
            support, resistance = st.nearest(self.zones, price)
        structure = self.structure or {
            "state": st.INSUFFICIENT, "reason": self.reason, "reason_mn": REASON_MN.get(self.reason or ""),
            "last_highs": [], "last_lows": [],
        }  # fmt: skip
        return {
            "tf": self.tf,
            "supported": self.supported,
            "reason": self.reason,
            "reason_mn": None if self.reason is None else REASON_MN.get(self.reason),
            "candles": self.used,
            "as_of": self.as_of,
            "gaps": self.gaps,
            "stale": self.failed or self.late(now),  # the newest ask failed, or the newest candle is overdue
            "structure": structure,
            "support": plain(support),
            "resistance": plain(resistance),
            "zones": self.zones_out,
            "smc": self.smc_out if self.supported else None,
        }


# --- the service ---------------------------------------------------------------------------------------


class AnalysisService:
    """GET /api/analysis: worked out by ``refresh`` (its own thread, or a request), read by ``block`` / ``payload``.

    ``candles(tf, limit)`` is ``ChartCandles.candles`` (ValueError: the source cannot show it;
    ChartUnavailable: nothing right now), ``timeframes()`` its menu, ``tick()`` the feed's tick
    (``price``, ``feed``), ``now()`` the feed's clock. ``live()`` says whether the live feed runs:
    only then are predictions written and settled. ``level_window`` is how many M15 candles the levels
    come from (``level_window(settings.history_candles)``): a model file must have been fitted on it.
    """

    def __init__(
        self,
        candles: Callable[[str, int], dict[str, Any]],
        timeframes: Callable[[], Iterable[str]],
        tick: Callable[[], dict[str, Any]],
        now: Callable[[], float],
        *,
        source: tuple[str, str],
        model_path: str | Path,
        log_path: str | Path,
        live: Callable[[], bool] = lambda: False,
        timer: Callable[[], float] = time.monotonic,
        check_seconds: float = CHECK_SECONDS,
        level_window: int = LIMIT,
    ) -> None:
        self._candles = candles
        self._timeframes = timeframes
        self._tick = tick
        self._now = now
        self._live = live
        self._timer = timer
        self._check_seconds = float(check_seconds)
        self._source = (str(source[0]), str(source[1]))
        self.model = ModelFile(model_path, self._source, level_window)
        self.log = PredictionLog(log_path, self._source)
        self._frames = {tf: _Frame(tf, cd.timeframe_seconds(tf)) for tf in TIMEFRAMES}
        self._lock = threading.Lock()  # one check at a time
        self._state: dict[str, Any] | None = None
        self._attempted = -math.inf  # timer: the last check, good or bad
        self._targets: dict[str, dict[str, Any]] = {}
        self._targets_candle: int | None = None  # the M15 candle the shown targets belong to
        self._kept_sets: tuple[int, dict[str, dict[str, Any]]] | None = None  # (M15 candle, its kept sets)
        # (M15 candle, side, level) -> when the feed's price was first seen at or beyond that target (_note_touches)
        self._touches: dict[tuple[int, str, float], int] = {}
        self._record: dict[str, dict[str, Any]] | None = None
        self._record_dirty = True
        self._record_model: int | None = None  # the model the live record is of (its trained_at)
        self._failure: str | None = None  # the last check failed with this error (kind only)
        self._fresh_at: int | None = None  # the last check with the feed ok and the newest M15 candle in time
        self._logged_at = -math.inf
        self._kill_zones: tuple[int, list[dict[str, Any]]] | None = None  # (UTC day number, its kill zones)
        self._kill_zones_logged_at = -math.inf
        self.running = False

    # --- reading -----------------------------------------------------------------------------------

    def block(self, window: str = DEFAULT_WINDOW) -> dict[str, Any]:
        """The answer for ``window``. AnalysisUnavailable when no check has succeeded yet."""
        if window not in WINDOW_SECONDS:
            raise ValueError(f"window must be one of {', '.join(WINDOW_SECONDS)}")
        self._ensure()
        state = self._state
        if state is None:
            raise AnalysisUnavailable(self._failure or "no analysis yet")
        return self._answer(state, window, self._status(state))

    def payload(self, window: str = DEFAULT_WINDOW) -> bytes:
        """``block`` as strict JSON bytes, made once per check, window and status."""
        if window not in WINDOW_SECONDS:
            raise ValueError(f"window must be one of {', '.join(WINDOW_SECONDS)}")
        self._ensure()
        state = self._state
        if state is None:
            raise AnalysisUnavailable(self._failure or "no analysis yet")
        status = self._status(state)
        bodies = state["bodies"]
        body = bodies.get((window, status))
        if body is None:
            text = json.dumps(self._answer(state, window, status), ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            body = bodies[(window, status)] = text.encode("utf-8")
        return body

    def _answer(self, state: dict[str, Any], window: str, status: str) -> dict[str, Any]:
        return {"status": status, "window": window, **state["base"], "targets": state["targets"].get(window)}

    def _status(self, state: dict[str, Any]) -> str:
        reason = state["m15_reason"]
        if reason in (UNAVAILABLE, FAILED, NOT_AVAILABLE):
            return "error"  # nothing to show for the base timeframe
        if reason in (TOO_FEW, HOLE):
            return "insufficient"
        late = self._timer() - state["checked"] > STALE_SECONDS
        if state["feed"] != FEED_OK or state["m15_failed"] or self._failure is not None or late:
            return "stale"
        return "ready"

    def _ensure(self) -> None:
        """Without the thread: check now when the last check is CHECK_SECONDS old (one at a time)."""
        if self._state is None:
            self.refresh(wait=True)
        elif not self.running and self._timer() - self._attempted >= self._check_seconds:
            self.refresh(wait=False)  # a check under way: the answer of the last one

    # --- the thread ----------------------------------------------------------------------------------

    def run(self, stop: threading.Event) -> None:
        """Check every CHECK_SECONDS until ``stop`` is set (started with the live feed)."""
        self.running = True
        try:
            while not stop.is_set():
                self.refresh()
                stop.wait(self._check_seconds)
        finally:
            self.running = False

    def close(self) -> None:
        self.log.close()

    def refresh(self, *, wait: bool = True) -> bool:
        """One check. Never raises: a failure is logged, and the last good answer stays. False: skipped."""
        if not self._lock.acquire(blocking=wait):
            return False
        try:
            self._attempted = self._timer()
            try:
                self._check()
                self._failure = None
            except Exception as error:  # noqa: BLE001 - this panel's failure must stay this panel's
                self._failure = type(error).__name__
                if self._timer() - self._logged_at >= 300.0:
                    self._logged_at = self._timer()
                    log.exception("analysis: the check failed")
        finally:
            self._lock.release()
        return True

    # --- one check -------------------------------------------------------------------------------------

    def _check(self) -> None:
        now = float(self._now())
        tick = self._tick() or {}
        feed = tick.get("feed")
        price = _price(tick.get("price")) if feed in PRICED else None
        menu = set(self._timeframes())
        for tf in UPDATE_ORDER:  # the answer keeps the rows in TIMEFRAMES order
            self._update(self._frames[tf], now, menu)
        model = self.model.current()
        self._make_targets(now, feed, price, model)
        self._note_touches(now, tick, feed)
        if self._live():
            self._settle(now)
        trained_at = None if model is None else model.trained_at
        if self._record is None or self._record_dirty or trained_at != self._record_model:
            try:
                self._record = self.log.summary(trained_at, _climatology(model))  # the current model's own record
                self._record_dirty = False
                self._record_model = trained_at
            except sqlite3.Error as error:
                log.warning("analysis: the prediction log cannot be read: %s", type(error).__name__)
                if self._record is None or trained_at != self._record_model:
                    self._record = _empty_record(trained_at)
                    self._record_model = trained_at
        m15 = self._frames[LEVEL_TF]
        if feed == FEED_OK and m15.supported and not (m15.failed or m15.late(now)):
            self._fresh_at = int(now)  # what "stale" answers say was the last success
        blocks = [frame.block(price, now) for frame in self._frames.values()]
        states = {item["tf"]: (item["structure"]["state"] if item["supported"] else None) for item in blocks}
        self._state = {
            "base": {
                "updated_at": int(now),
                "last_fresh_at": self._fresh_at,
                "source": {"source": self._source[0], "symbol": self._source[1]},
                "price": plain(price),
                "feed": feed,
                "level_timeframe": LEVEL_TF,
                "k": K,
                "timeframes": blocks,
                "higher": {tf: states.get(tf) for tf in HIGHER},
                "conflict_mn": conflict_text(states),
                "kill_zones": self._kill_zones_for(now),
                "model": self.model.block(model),
                "live_record": self._record,
            },
            "targets": {window: _served(block, now, self._reached(block)) for window, block in self._targets.items()},
            "checked": self._timer(),
            "feed": feed,
            "m15_reason": m15.reason,
            "m15_failed": m15.failed or m15.late(now),  # failed, or its newest candle is overdue
            "bodies": {},
        }

    def _update(self, frame: _Frame, now: float, menu: set[str]) -> None:
        """Ask the store for one timeframe when it is due; work it out again when its closed candles changed."""
        if frame.tf not in menu:
            if frame.reason != NOT_AVAILABLE or frame.closed is not None:
                frame.closed, frame.key, frame.last_open, frame.as_of, frame.gaps, frame.used = None, None, None, None, 0, 0
                frame.clear(NOT_AVAILABLE)
            return
        if not frame.due(now):
            return
        if frame.reason == NOT_AVAILABLE:
            frame.reason = UNAVAILABLE  # asked again: until it answers, it is "nothing right now"
        frame.asked_at = now
        try:
            answer = self._candles(frame.tf, LIMIT)
        except ChartUnavailable as error:
            frame.failed = True
            frame.next_ask = now + max(float(error.retry_after), CHECK_SECONDS)
            return
        except ValueError:
            frame.closed, frame.key, frame.last_open, frame.as_of, frame.gaps, frame.used = None, None, None, None, 0, 0
            frame.clear(NOT_AVAILABLE)
            frame.next_ask = now + REVISIT_SECONDS
            return
        frame.failed = False
        closed = _closed_frame(answer.get("bars") or [])
        if closed.empty:
            frame.failed = True
            frame.next_ask = now + _backoff(frame.step)
            return
        key = (len(closed), int(closed["time"].iloc[0]), int(closed["time"].iloc[-1]), answer.get("rev"))
        if key == frame.key:
            frame.next_ask = frame.retry_at(now)  # due, but the store lists nothing newer yet
            return
        moved = int(closed["time"].iloc[-1]) != frame.last_open
        frame.key = key
        self._analyse(frame, closed)
        frame.next_ask = -math.inf if moved else frame.retry_at(now)

    def _analyse(self, frame: _Frame, closed: pd.DataFrame) -> None:
        frame.closed = closed
        frame.last_open = int(closed["time"].iloc[-1])
        frame.as_of = frame.last_open + frame.step
        frame.gaps = cd.count_breaks(closed, frame.tf)
        run = newest_run(closed, frame.step)  # never across a hole
        frame.used = int(len(run))
        if len(run) < MIN_CANDLES:
            frame.clear(HOLE if len(closed) >= MIN_CANDLES else TOO_FEW)
            return
        try:
            swings = st.find_swings(run, k=K, tf_seconds=frame.step)
            structure = st.structure_at(swings, frame.as_of)
            atr = ind.atr(run["high"], run["low"], run["close"], ATR_PERIOD)
            zones = st.find_zones(run, swings, atr, frame.as_of, frame.tf, frame.step, max_zones=MAX_ZONES)
        except Exception:  # noqa: BLE001 - one timeframe's failure leaves the others
            log.exception("analysis: %s could not be worked out", frame.tf)
            frame.clear(FAILED)
            return
        last_atr = float(atr.iloc[-1])
        frame.reason = None
        frame.swings, frame.zones = swings, zones
        frame.atr = last_atr if math.isfinite(last_atr) and last_atr > 0 else None
        frame.structure = {
            "state": structure.state,
            "reason": structure.reason,
            "reason_mn": structure.reason_mn,
            "last_highs": [_swing(item) for item in structure.last_highs],
            "last_lows": [_swing(item) for item in structure.last_lows],
        }
        frame.zones_out = [plain(zone.to_dict()) for zone in zones]
        frame.run = run
        frame.smc_out = self._smc(frame, run, swings, atr)

    def _smc(self, frame: _Frame, run: pd.DataFrame, swings: list[st.Swing], atr: pd.Series) -> dict[str, Any] | None:
        """The SMC layers of a timeframe just worked out; None when they fail (logged): the rest of it stays.

        A row named in SMC_DAY_LEVELS_FROM takes its PDH / PDL from the other row's candles as they are now (that
        row is worked out first in a check, UPDATE_ORDER); core.smc uses only those closed by this row's as_of, and
        no day whose end they do not reach. None there (not supported): the row's own candles."""
        assert frame.as_of is not None
        source = self._frames.get(SMC_DAY_LEVELS_FROM.get(frame.tf, ""))
        day = source.run if source is not None and source.supported else None
        try:
            return smc_block(run, swings, atr, frame.as_of, frame.tf, frame.step, day_candles=day,
                             day_step=None if day is None else source.step)  # fmt: skip
        except Exception:  # noqa: BLE001 - a view-only layer never costs the structure, zones or targets
            if self._timer() - frame.smc_logged_at >= SMC_LOG_SECONDS:
                frame.smc_logged_at = self._timer()
                log.exception("analysis: the SMC layers of %s could not be worked out", frame.tf)
            return None

    def _kill_zones_for(self, now: float) -> list[dict[str, Any]] | None:
        """The answer's kill zones, made once per UTC day (again after a failure, at most once per check)."""
        day = int(now) // DAY
        if self._kill_zones is not None and self._kill_zones[0] == day:
            return self._kill_zones[1]
        try:
            zones = kill_zones_block(now)
        except Exception:  # noqa: BLE001 - a view-only layer never costs the analysis
            if self._timer() - self._kill_zones_logged_at >= SMC_LOG_SECONDS:
                self._kill_zones_logged_at = self._timer()
                log.exception("analysis: the kill zones could not be worked out")
            return None
        if zones is not None:
            self._kill_zones = (day, zones)
        return zones

    # --- targets -----------------------------------------------------------------------------------------

    def _make_targets(self, now: float, feed: str | None, price: float | None, model: LevelModel | None) -> None:
        """The target set of the newest closed M15 candle, once, then fixed.

        The set is the trainer's example at the close (``_compute_targets``: the close's price, a window
        from the close). Made only with a fresh feed (``ok``) and at most TARGET_MAX_AGE after the candle
        closed: its window starts at the close, so a set made minutes later would show a probability for
        a window partly traded already. Later than that, or without a fresh feed, the candle gets no set
        of its own and the shown one (if any) stays, with its own time (``expired`` once its window is
        over). A set kept for this candle (a restart within it) is shown again instead of a new one,
        every window of it. While M15 is not supported ("error" / "insufficient") no set is shown.
        """
        m15 = self._frames[LEVEL_TF]
        if not m15.supported:
            # "error" / "insufficient": no set is shown (an older one would look current under that status).
            self._targets, self._targets_candle = {}, None
            return
        if m15.failed or m15.last_open is None or m15.as_of is None:
            return
        candle = m15.last_open
        if self._targets_candle == candle:
            return  # fixed for this candle
        kept = self._kept_for(candle)
        if len(kept) == len(WINDOW_SECONDS):
            self._targets, self._targets_candle = dict(kept), candle
            return
        if feed != FEED_OK or price is None or m15.atr is None or m15.closed is None:
            return  # no fresh feed: wait (the shown set, if any, stays with its own time)
        if now > m15.as_of + TARGET_MAX_AGE:
            return  # too long after the close: this candle gets no set; the next close makes one
        sets = self._compute_targets(m15, now, price, model)
        sets.update(kept)  # a window kept before stays as it was
        if self._live():
            try:
                stored = self.log.record(candle, sets)
            except sqlite3.Error as error:
                log.warning("analysis: the prediction log cannot be written: %s", type(error).__name__)
            else:
                sets.update(stored)
                self._kept_sets = (candle, stored)
                self._record_dirty = True
        self._targets = sets
        self._targets_candle = candle

    def _kept_for(self, candle: int) -> dict[str, dict[str, Any]]:
        """The sets kept in the log for this M15 candle, read once per candle; {} without any or on an error."""
        if self._kept_sets is None or self._kept_sets[0] != candle:
            try:
                found = self.log.sets(candle)
            except (sqlite3.Error, ValueError) as error:
                log.warning("analysis: the kept target sets cannot be read: %s", type(error).__name__)
                found = {}
            self._kept_sets = (candle, found)
        return self._kept_sets[1]

    def _note_touches(self, now: float, tick: dict[str, Any], feed: str | None) -> None:
        """Keep when the feed's price was first seen at or beyond a target of the shown set (fresh feed only).

        The time is the price's own at the latest (``now`` less the tick's ``age``), so a price from before
        the window never counts. Kept for the shown set's M15 candle only: the price may come back, the
        touch stays (its M1 candle, once closed, says the same by the rule of ``levelprob.hit``).
        """
        candle = self._targets_candle
        self._touches = {key: at for key, at in self._touches.items() if key[0] == candle}
        price = _price(tick.get("price"))
        if candle is None or feed != FEED_OK or price is None:
            return
        age = tick.get("age")
        fresh = not isinstance(age, bool) and isinstance(age, (int, float)) and math.isfinite(age) and age >= 0
        seen = now - float(age) if fresh else now
        for block in self._targets.values():
            if seen < int(block["window_start"]):
                continue
            for side in SIDES:
                item = block.get(side)
                if item is None:
                    continue
                level = float(item["price"])
                if (price >= level) if side == "up" else (price <= level):
                    self._touches.setdefault((candle, side, level), int(seen))

    def _reached(self, block: dict[str, Any]) -> dict[str, int | None]:
        """Per side of a set, when the price reached it inside its window so far (None: not yet).

        From the closed M1 candles that opened in [window_start, window_end) (``levelprob.first_reach``:
        the rule of the settlement, on the minutes there are), or a touch of the feed's price inside the
        window (``_note_touches``), whichever came first.
        """
        start, end = int(block["window_start"]), int(block["window_end"])
        levels = {side: None if block.get(side) is None else float(block[side]["price"]) for side in SIDES}
        found: dict[str, int | None] = {side: None for side in SIDES}
        m1 = self._frames[SETTLE_TF].closed
        if m1 is not None and len(m1):
            found["up"], found["down"] = lp.first_reach(m1, start, end - start, levels["up"], levels["down"])
        candle = int(block["candle_time"])
        for side, level in levels.items():
            at = None if level is None else self._touches.get((candle, side, level))
            if at is not None and start <= at < end:
                found[side] = at if found[side] is None else min(int(found[side]), at)
        return found

    def _compute_targets(
        self, m15: _Frame, now: float, live_price: float, model: LevelModel | None
    ) -> dict[str, dict[str, Any]]:
        """Every window's set for the newest closed M15 candle: the trainer's example at t = its close.

        Levels known at the close, the price = that candle's close, the window [close, close + window) and
        the market-hours test on that window, as backend/scripts/train_levelprob.py labels its examples.
        ``live_price`` (the feed's price now) is kept for display only.
        """
        assert m15.as_of is not None and m15.atr is not None and m15.last_open is not None and m15.closed is not None
        price = float(m15.closed["close"].iloc[-1])  # the close of the candle that ends at as_of (the trainer's price)
        upper, lower = st.levels_at(
            m15.swings, m15.zones, m15.as_of, price, candles=m15.closed, tf_seconds=m15.step
        )  # a swing already reached since its confirmation is no target
        start = int(m15.as_of)  # the trainer's t: its window starts at the close
        sets: dict[str, dict[str, Any]] = {}
        for window, seconds in WINDOW_SECONDS.items():
            market_open = lp.window_open(start, seconds)  # the model knows only fully open windows
            sides: dict[str, Any] = {}
            for side, level in zip(SIDES, (upper, lower)):
                if level is None:
                    sides[side] = None
                    continue
                x = lp.distance_x(level.price, price, m15.atr)
                if model is None:
                    detail = lp.predict_detail(None, window, x, side)
                else:
                    detail = model.detail(window, x, side)
                if not market_open:
                    detail = {**detail, "prob": None, "shown": False, "reason": MARKET_CLOSED, "why": MARKET_CLOSED}
                sides[side] = _side(level.price, level.kind, level.label_mn, level.known_at, price, x, detail)
            sets[window] = {
                "window": window,
                "computed_at": int(now),
                "candle_time": m15.last_open,
                "levels_as_of": m15.as_of,
                "price_at_computation": plain(price),
                "price_live": plain(live_price),
                "atr": plain(m15.atr),
                "window_start": start,
                "window_end": start + seconds,
                "model_trained_at": None if model is None else model.trained_at,
                "logged": False,
                "market_open": market_open,
                "up": sides["up"],
                "down": sides["down"],
            }
        return sets

    # --- settlement --------------------------------------------------------------------------------------

    def _settle(self, now: float) -> None:
        """Settle the predictions whose window has ended, from the M1 candles kept (never from anything else)."""
        try:
            rows = self.log.due(now)
        except sqlite3.Error as error:
            log.warning("analysis: the prediction log cannot be read: %s", type(error).__name__)
            return
        if not rows:
            return
        m1 = self._frames[SETTLE_TF].closed
        first = last = None
        if m1 is not None and len(m1):
            first, last = int(m1["time"].iloc[0]), int(m1["time"].iloc[-1])
        groups: dict[tuple[int, str], list[sqlite3.Row]] = {}
        for row in rows:
            groups.setdefault((int(row["candle_time"]), row["window_name"]), []).append(row)
        updates: list[tuple[int, str, str | None]] = []
        for group in groups.values():
            start, end = int(group[0]["window_start"]), int(group[0]["window_end"])
            if first is None or last is None or last < end - 60:
                if now >= end + GIVE_UP_SECONDS:  # its M1 candles never came: nothing is guessed
                    updates += [(int(row["id"]), EXCLUDED, NO_M1) for row in group]
                continue
            if start < first:  # the kept M1 candles begin after the window did: they will not come back
                updates += [(int(row["id"]), EXCLUDED, NO_M1) for row in group]
                continue
            targets = {row["side"]: float(row["target"]) for row in group}
            hit_up, hit_down = lp.hit(m1, start, end - start, targets.get("up"), targets.get("down"))
            for row in group:
                outcome = hit_up if row["side"] == "up" else hit_down
                if outcome is None:
                    updates.append((int(row["id"]), EXCLUDED, GAP))
                else:
                    updates.append((int(row["id"]), HIT if outcome else MISS, None))
        if not updates:
            return
        try:
            self.log.settle(updates, int(now))
        except sqlite3.Error as error:
            log.warning("analysis: the prediction log cannot be written: %s", type(error).__name__)
            return
        self._record_dirty = True
