"""Measure the current rule against the experimental swing filters F1 and F2 on history.

    .venv/Scripts/python -m backend.scripts.compare_rules --out <folder>

Every number is a simulated trade ("Симуляц") on the price feed's candles
(Binance XAUUSDT perpetual, M15), made by ``core.simulate``. It is not the
owner's trade, not a broker fill, and past results do not prove future profit.

What it does:

1. Reads the full M15 history of the feed (public market data, read in pages
   with a pause) and keeps it in ``data/`` as CSV. A second run reads the file.
2. Runs the current rule over the whole history with ``core.filters.replay``,
   one closed candle at a time, each judged on the live feed's frame: the last
   ``LIVE_WINDOW`` closed candles (config.history_candles 1500 with the forming
   one). The market-hours rule is ``core.pricecheck.probably_closed``, the live
   feed's rule until 2026-12-17 (it uses ``core.sessions.calendar_closed`` since).
3. Simulates every sent signal at three round-trip cost levels. M1 candles
   are read only for the M15 candles whose order of events the simulator has
   to settle, one request per candle, paced, and kept in ``data/``.
4. The experimental filters F1 and F2 (``core.swing``) only remove sent
   signals; the kept ones keep their simulated records. A removed signal does
   not reset the duplicate rule: the duplicate run is the current rule's.
5. Writes ``report.md`` (tables, intervals, verdict lines, and a
   one-position-at-a-time view of the same records for the PLAN 6 gate),
   ``records.csv`` (one row per signal and cost level) and ``summary.json``
   to ``--out``.

All parameters below were fixed before the first measurement and are not
tuned on results. The owner's real costs at the broker are not known: the
three cost levels are assumptions.

This script reads public prices and writes files. It sends no orders.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import sys
import time
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

import numpy as np
import pandas as pd

from backend.app.core import candles as cd
from backend.app.core import filters as fl
from backend.app.core import simulate as sim
from backend.app.core import swing as sw
from backend.app.core.pricecheck import probably_closed
from backend.app.core.signal import BUY, RULES_VERSION, SELL
from backend.app.datasource import http
from backend.app.datasource.base import DataSourceError
from backend.app.datasource.binance_source import BinanceSource

# --- parameters, fixed before any measurement ------------------------------------

SYMBOL = "XAUUSDT"
TIMEFRAME = "M15"
STEP = 900
LIVE_HISTORY = 1500  # config.history_candles default: the live frame, the forming candle included
LIVE_WINDOW = LIVE_HISTORY - 1  # closed candles each live decision is judged on
COST_LEVELS = (0.0, 0.30, 0.60)  # USD per ounce, round trip (spread + 2 x slippage + commission): assumptions
M1_PAUSE = 1.0  # seconds between two M1 requests
LAST_SHARE = 0.30  # PLAN section 6: evaluate on the last 30% of the data
GATE_TRADES = 100  # PLAN section 6: at least 100 closed trades on the last 30%
BOOTSTRAP_RESAMPLES = 10_000
BOOTSTRAP_SEED = 20261123
Z95 = 1.959963984540054
SLICE_CANDLES = 2 + sim.MAX_HOLD_CANDLES + 8  # more than a signal's window plus its longest hold
VARIANTS = ("current", "F1", "F2")
REFUSED = (418, 429)
WEIGHT_LIMIT = 2400  # Binance USD-M request weight per minute

DATA_DIR = Path("data")
M15_FILE = f"binance_{SYMBOL}_M15_history.csv"
M1_FILE = f"binance_{SYMBOL}_M1_for_simulation.csv"
M1_ASKED_FILE = f"binance_{SYMBOL}_M1_asked.csv"


def utc(seconds: float | None) -> str:
    if seconds is None:
        return ""
    return datetime.fromtimestamp(seconds, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


def month_of(seconds: int) -> str:
    return datetime.fromtimestamp(seconds, tz=timezone.utc).strftime("%Y-%m")


def klines_weight(limit: int) -> int:
    """Request weight of one USD-M klines request by its limit."""
    if limit < 100:
        return 1
    if limit < 500:
        return 2
    if limit <= 1000:
        return 5
    return 10


# --- requests ---------------------------------------------------------------------


class CountingGetter:
    """Wraps the JSON getter and counts requests and their weight."""

    def __init__(self, get_json: Callable[[str, Any], Any] = http.get_json) -> None:
        self._get_json = get_json
        self.calls: list[tuple[float, int, str]] = []  # (time, weight, interval)

    def __call__(self, url: str, params: Any) -> Any:
        limit = int(params.get("limit", 500)) if url.endswith("/klines") else 0
        weight = klines_weight(limit) if limit else 1
        self.calls.append((time.time(), weight, str(params.get("interval", ""))))
        return self._get_json(url, params)

    def count(self, interval: str | None = None) -> int:
        return sum(1 for _, _, i in self.calls if interval is None or i == interval)

    def weight(self, interval: str | None = None) -> int:
        return sum(w for _, w, i in self.calls if interval is None or i == interval)

    def peak_minute_weight(self) -> int:
        """The largest weight sent within any 60 seconds."""
        times = [t for t, _, _ in self.calls]
        weights = [w for _, w, _ in self.calls]
        peak = 0
        for i, start in enumerate(times):
            peak = max(peak, sum(w for t, w in zip(times[i:], weights[i:]) if t < start + 60))
        return peak


# --- candles ----------------------------------------------------------------------


def write_candles(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    frame.to_csv(tmp, index=False)
    tmp.replace(path)


def load_m15(path: Path, source: BinanceSource, counter: CountingGetter | None = None) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Closed M15 candles from the file, or downloaded and saved when the file is not there.

    The download's request count and weight are kept next to the file, so a
    later run that reads the file can still report them. The sidecar's
    ``note`` says who wrote it; a sidecar without one is reported as such.
    """
    sidecar = path.with_suffix(".json")
    if path.exists():
        info = json.loads(sidecar.read_text(encoding="utf-8")) if sidecar.exists() else {}
        info.setdefault("note", "who wrote these numbers is not known")
        return cd.validate(pd.read_csv(path), TIMEFRAME), {**info, "this_run": "read from file"}
    frame = source.fetch_history(TIMEFRAME)
    closed = frame[frame["closed"]].reset_index(drop=True)
    write_candles(closed, path)
    info = {
        "downloaded_at": utc(time.time()),
        "requests": counter.count("15m") if counter else None,
        "weight": counter.weight("15m") if counter else None,
        "note": "written by this script from its own request count",
    }
    sidecar.write_text(json.dumps(info), encoding="utf-8")
    return cd.validate(closed, TIMEFRAME), {**info, "this_run": "downloaded"}


class M1Lookup:
    """The simulator's finer-candle lookup: one paced request per M15 candle, kept on disk.

    A failed request gives None (the trade stays uncertain) and is not stored,
    so a later run asks again. After a refusal (HTTP 418 / 429) nothing more
    is asked in this run.
    """

    def __init__(self, source: BinanceSource, folder: Path, pause: float = M1_PAUSE) -> None:
        self._source = source
        self._pause = pause
        self._rows_path = folder / M1_FILE
        self._asked_path = folder / M1_ASKED_FILE
        self._last_request = 0.0
        self.frames: dict[int, pd.DataFrame] = {}
        self.asked: set[int] = set()  # M15 candle opens the simulator asked about in this run
        self.requests = 0
        self.cache_hits = 0  # answers given from memory or from the file, without a request
        self.loaded = 0  # M15 candles whose M1 candles were read from the file at the start
        self.errors: list[str] = []
        self.refused = False
        self._load()

    def _load(self) -> None:
        if not self._asked_path.exists():
            return
        asked = pd.read_csv(self._asked_path)
        rows = pd.read_csv(self._rows_path) if self._rows_path.exists() else pd.DataFrame(columns=["m15"])
        for start in asked["m15"].astype("int64"):
            part = rows[rows["m15"] == start].drop(columns=["m15"])
            self.frames[int(start)] = part.reset_index(drop=True)
        self.loaded = len(self.frames)

    def _store(self, start: int, frame: pd.DataFrame) -> None:
        self._rows_path.parent.mkdir(parents=True, exist_ok=True)
        rows = frame.assign(m15=start)[["m15", *cd.CANDLE_COLUMNS]]
        rows.to_csv(self._rows_path, mode="a", header=not self._rows_path.exists(), index=False)
        pd.DataFrame({"m15": [start], "rows": [len(frame)]}).to_csv(
            self._asked_path, mode="a", header=not self._asked_path.exists(), index=False
        )

    def __call__(self, start: int, end: int) -> pd.DataFrame | None:
        self.asked.add(int(start))
        if start in self.frames:
            self.cache_hits += 1
            return self.frames[start]
        if self.refused:
            return None
        wait = self._last_request + self._pause - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._last_request = time.monotonic()
        self.requests += 1
        try:
            found = self._source.fetch_history("M1", start=int(start), end=int(end) - 60)
        except DataSourceError as exc:
            self.errors.append(f"{utc(start)}: {exc}")
            if getattr(exc, "status", None) in REFUSED:
                self.refused = True
            return None
        frame = found[(found["time"] >= start) & (found["time"] < end)].reset_index(drop=True)
        self.frames[int(start)] = frame
        self._store(int(start), frame)
        return frame


# --- the current rule over the history ---------------------------------------------


@dataclass(frozen=True)
class SentSignal:
    signal_id: str
    rules_version: int
    side: str
    candle_time: int
    signal_time: int
    expires_at: int
    score: int
    h1_score: int
    run: int
    entry: float
    zone_low: float
    zone_high: float
    sl_distance: float
    tp_distance: float

    def sim_signal(self) -> sim.SimSignal:
        return sim.SimSignal(
            side=self.side,
            signal_time=self.signal_time,
            entry=self.entry,
            zone_low=self.zone_low,
            zone_high=self.zone_high,
            sl_distance=self.sl_distance,
            tp_distance=self.tp_distance,
            expires_at=self.expires_at,
            signal_id=self.signal_id,
        )


def signal_id(side: str, signal_time: int) -> str:
    return f"r{RULES_VERSION}-{side}-{signal_time}"


def sent_signal(decision: fl.Decision) -> SentSignal:
    result = decision.result
    levels = result.levels
    assert levels is not None and result.signal_time is not None and result.expires_at is not None
    assert result.candle_time is not None and result.score is not None and decision.h1_score is not None
    return SentSignal(
        signal_id=signal_id(str(result.signal), result.signal_time),
        rules_version=result.rules_version,
        side=str(result.signal),
        candle_time=result.candle_time,
        signal_time=result.signal_time,
        expires_at=result.expires_at,
        score=result.score,
        h1_score=decision.h1_score,
        run=decision.run,
        entry=levels.entry,
        zone_low=levels.zone_low,
        zone_high=levels.zone_high,
        sl_distance=levels.sl_distance,
        tp_distance=levels.tp_distance,
    )


def replay_history(
    closed: pd.DataFrame,
    window: int = LIVE_WINDOW,
    closed_hours: Callable[[float], bool] = probably_closed,
    progress: Callable[[int, int], None] | None = None,
) -> tuple[list[SentSignal], Counter[str]]:
    """The current rule's decisions for every closed candle, as the live feed made them until 2026-12-17
    (market hours by ``probably_closed``; see the module docstring).

    Each candle is decided by ``filters.replay`` on the ``window`` closed
    candles up to it, with the last signal sent before it as ``previous``.
    Returns the sent signals and a count of every decision's outcome.
    """
    previous: fl.Decision | None = None
    sent: list[SentSignal] = []
    outcomes: Counter[str] = Counter()
    total = len(closed)
    for end in range(1, total + 1):
        frame = closed.iloc[max(0, end - window) : end]
        decision = fl.replay(frame, TIMEFRAME, 1, previous=previous, closed_hours=closed_hours)[0]
        if decision.sent:
            previous = decision
            sent.append(sent_signal(decision))
            outcomes[f"sent {decision.result.signal}"] += 1
        elif decision.blocked is not None:
            side = decision.result.signal or "none"
            outcomes[f"{decision.blocked} ({side})"] += 1
        else:
            outcomes[str(decision.result.signal)] += 1
        if progress is not None and (end % 1000 == 0 or end == total):
            progress(end, total)
    return sent, outcomes


def cached_replay(closed: pd.DataFrame, cache: Path, window: int) -> tuple[list[SentSignal], Counter[str], bool]:
    """``replay_history``, kept in a JSON file keyed by the candles and the window."""
    candle_hashes = pd.util.hash_pandas_object(closed, index=False)
    key = {
        "rules_version": RULES_VERSION,
        "replay_version": 2,  # Require a complete latest H1 candle.
        "window": window,
        "candles_sha256": hashlib.sha256(candle_hashes.to_numpy().tobytes()).hexdigest(),
    }
    if cache.exists():
        stored = json.loads(cache.read_text(encoding="utf-8"))
        if stored.get("key") == key:
            return [SentSignal(**row) for row in stored["sent"]], Counter(stored["outcomes"]), False
    started = time.monotonic()

    def progress(done: int, total: int) -> None:
        print(f"  replay {done}/{total} candles, {time.monotonic() - started:.0f} s", flush=True)

    sent, outcomes = replay_history(closed, window, progress=progress)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(
        json.dumps({"key": key, "sent": [asdict(s) for s in sent], "outcomes": dict(outcomes)}), encoding="utf-8"
    )
    return sent, outcomes, True


# --- simulation and filters --------------------------------------------------------


def simulate_signals(
    signals: Sequence[SentSignal], closed: pd.DataFrame, cost: float, fine: sim.FineLookup | None
) -> list[sim.SimResult]:
    times = closed["time"].to_numpy(dtype=np.int64)
    out = []
    for s in signals:
        first = int(np.searchsorted(times, s.signal_time, side="left"))
        frame = closed.iloc[first : first + SLICE_CANDLES]
        out.append(sim.simulate(s.sim_signal(), frame, sim.Costs(spread=cost), fine=fine))
    return out


@dataclass(frozen=True)
class SwingView:
    state: str
    h1_structure: str
    keep_f1: bool
    keep_f2: bool


def swing_views(closed: pd.DataFrame, signals: Sequence[SentSignal]) -> list[SwingView]:
    """F1 and F2 for every sent signal, judged on the candles closed by its signal time."""
    states = sw.swing_states(closed, [s.signal_time for s in signals])
    return [
        SwingView(st.state, st.h1.state, sw.agrees_f1(s.side, st), sw.agrees_f2(s.side, st))
        for s, st in zip(signals, states)
    ]


def path_end_open(record: sim.SimResult, data_end: int) -> int:
    """Open time of the last M15 candle a record's life touched (from the signal on)."""
    start = record.signal_time
    if record.state in sim.CLOSED_STATES and record.exit_time is not None:
        if record.exit_reason == sim.EXIT_TIME:
            return record.exit_time - STEP
        return record.exit_time - (record.exit_time - start) % STEP
    if record.state == sim.NO_ENTRY:
        return record.expires_at - STEP
    if record.state == sim.UNCERTAIN and record.uncertain_time is not None:
        return record.uncertain_time - (record.uncertain_time - start) % STEP
    return max(start, data_end - STEP)


def in_open_hours(
    record: sim.SimResult, data_end: int, closed_hours: Callable[[float], bool] = probably_closed
) -> bool:
    """Whether every M15 candle from the signal to the end of the record's life is in open market hours."""
    last = path_end_open(record, data_end)
    return not any(closed_hours(t) for t in range(record.signal_time, last + 1, STEP))


@lru_cache(maxsize=None)
def _us_summer_bounds(year: int) -> tuple[int, int]:
    """UTC seconds when US daylight saving time starts and ends in ``year``.

    It starts on the second Sunday of March at 02:00 New York winter time
    (07:00 UTC) and ends on the first Sunday of November at 02:00 New York
    summer time (06:00 UTC).
    """
    march_1 = datetime(year, 3, 1, tzinfo=timezone.utc)
    november_1 = datetime(year, 11, 1, tzinfo=timezone.utc)
    second_sunday = 1 + (6 - march_1.weekday()) % 7 + 7
    first_sunday = 1 + (6 - november_1.weekday()) % 7
    start = datetime(year, 3, second_sunday, 7, tzinfo=timezone.utc)
    end = datetime(year, 11, first_sunday, 6, tzinfo=timezone.utc)
    return int(start.timestamp()), int(end.timestamp())


def us_summer_time(seconds: float) -> bool:
    """Whether US daylight saving time is on at this UTC moment."""
    start, end = _us_summer_bounds(datetime.fromtimestamp(seconds, tz=timezone.utc).year)
    return start <= seconds < end


def summer_hour_missed(seconds: float) -> bool:
    """An hour that ``probably_closed`` counts as open although spot gold is usually closed then.

    ``probably_closed`` uses US winter hours all year. In US summer time the
    daily break is 21:00-22:00 UTC and the Friday close 21:00 UTC, one hour
    earlier, so 21:00-22:00 UTC Monday to Friday is missed. (The opposite
    error, 22:00-23:00 UTC counted as closed although usually open, only
    loses signals.) A note for the report; since 2026-12-17 the live filter uses
    ``core.sessions.calendar_closed``, which knows US summer time and holidays.
    """
    days, rest = divmod(int(seconds), 86400)
    weekday = (days + 3) % 7  # Monday is 0; 1970-01-01 was a Thursday
    return weekday <= 4 and rest // 3600 == 21 and us_summer_time(seconds)


def one_position(records: Sequence[sim.SimResult], data_end: int) -> list[int]:
    """Indexes of the records a one-position-at-a-time trader takes (PLAN 6 rule 3), oldest first.

    ``records`` are in signal order. A signal is taken when no taken signal
    holds the slot at its signal time. A taken signal holds the slot until the
    close of the last M15 candle of its life (``path_end_open``): the exit
    candle (a time exit: its close), the end of the entry window for a no
    entry, the candle that could not be settled for an uncertain record (its
    result stays out of every R), and the end of the data for an open or
    pending record. Costs do not change which signals are taken.
    """
    taken: list[int] = []
    free_at = -1
    for i, record in enumerate(records):
        if record.signal_time < free_at:
            continue
        taken.append(i)
        free_at = path_end_open(record, data_end) + STEP
    return taken


# --- statistics ---------------------------------------------------------------------


@dataclass(frozen=True)
class Metrics:
    signals: int
    pending_entry: int
    no_entry: int
    no_entry_share: float | None
    entered: int
    open_trades: int
    win: int
    loss: int
    breakeven: int
    uncertain: int
    n_closed: int
    win_rate: float | None
    avg_net_r: float | None
    total_net_r: float
    max_drawdown_r: float
    longest_losing_streak: int
    avg_win_r: float | None
    avg_loss_r: float | None
    breakeven_win_rate: float | None  # |avg loss| / (avg win + |avg loss|), from wins and losses only


def closed_in_exit_order(records: Iterable[sim.SimResult]) -> list[sim.SimResult]:
    done = [r for r in records if r.state in sim.CLOSED_STATES and r.net_r is not None]
    return sorted(done, key=lambda r: (r.exit_time or 0, r.signal_time))


def max_drawdown(values: Sequence[float]) -> float:
    """Largest fall of the running sum from its peak (the start counts as a peak of 0)."""
    peak = total = worst = 0.0
    for value in values:
        total += value
        peak = max(peak, total)
        worst = max(worst, peak - total)
    return worst


def longest_streak(states: Sequence[str], state: str = sim.LOSS) -> int:
    best = run = 0
    for s in states:
        run = run + 1 if s == state else 0
        best = max(best, run)
    return best


def metrics(records: Sequence[sim.SimResult]) -> Metrics:
    stats = sim.summarize(records)
    ordered = closed_in_exit_order(records)
    net = [float(r.net_r) for r in ordered if r.net_r is not None]
    wins = [float(r.net_r) for r in ordered if r.state == sim.WIN and r.net_r is not None]
    losses = [float(r.net_r) for r in ordered if r.state == sim.LOSS and r.net_r is not None]
    avg_win = sum(wins) / len(wins) if wins else None
    avg_loss = sum(losses) / len(losses) if losses else None
    breakeven_rate = None
    if avg_win is not None and avg_loss is not None and avg_win - avg_loss > 0:
        breakeven_rate = -avg_loss / (avg_win - avg_loss)
    assert stats.n_closed == len(net)
    return Metrics(
        signals=stats.total,
        pending_entry=stats.pending_entry,
        no_entry=stats.no_entry,
        no_entry_share=stats.no_entry_share,
        entered=sum(1 for r in records if r.fill_price is not None),
        open_trades=stats.open_trades,
        win=stats.win,
        loss=stats.loss,
        breakeven=stats.breakeven,
        uncertain=stats.uncertain,
        n_closed=stats.n_closed,
        win_rate=stats.win_rate,
        avg_net_r=stats.avg_net_r,
        total_net_r=sum(net),
        max_drawdown_r=max_drawdown(net),
        longest_losing_streak=longest_streak([r.state for r in ordered]),
        avg_win_r=avg_win,
        avg_loss_r=avg_loss,
        breakeven_win_rate=breakeven_rate,
    )


def wilson(k: int, n: int, z: float = Z95) -> tuple[float, float] | None:
    """Wilson score interval of a proportion k / n."""
    if n == 0:
        return None
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return centre - half, centre + half


def bootstrap_mean(values: Sequence[float], rng: np.random.Generator, resamples: int = BOOTSTRAP_RESAMPLES) -> tuple[float, float] | None:
    """95% percentile bootstrap interval of the mean, resampling trades."""
    data = np.asarray(values, dtype=float)
    if data.size < 2:
        return None
    picks = rng.integers(0, data.size, size=(resamples, data.size))
    means = data[picks].mean(axis=1)
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def paired_difference(
    net: Sequence[float], won: Sequence[bool], kept: Sequence[bool], rng: np.random.Generator,
    resamples: int = BOOTSTRAP_RESAMPLES,
) -> dict[str, tuple[float, float] | None]:
    """95% bootstrap intervals of (kept trades - all trades) for avg net R and win rate.

    Resamples the current rule's closed trades; the filtered variant's trades
    are the kept ones of the same resample.
    """
    r = np.asarray(net, dtype=float)
    w = np.asarray(won, dtype=float)
    k = np.asarray(kept, dtype=bool)
    if r.size < 2 or k.sum() < 2:
        return {"avg_net_r": None, "win_rate": None}
    picks = rng.integers(0, r.size, size=(resamples, r.size))
    kept_picks = k[picks]
    counts = kept_picks.sum(axis=1)
    valid = counts > 0
    all_r = r[picks].mean(axis=1)
    all_w = w[picks].mean(axis=1)
    kept_r = np.where(kept_picks, r[picks], 0.0).sum(axis=1)[valid] / counts[valid]
    kept_w = np.where(kept_picks, w[picks], 0.0).sum(axis=1)[valid] / counts[valid]
    diff_r = kept_r - all_r[valid]
    diff_w = kept_w - all_w[valid]
    return {
        "avg_net_r": (float(np.percentile(diff_r, 2.5)), float(np.percentile(diff_r, 97.5))),
        "win_rate": (float(np.percentile(diff_w, 2.5)), float(np.percentile(diff_w, 97.5))),
    }


def day_block_bootstrap(
    net: Sequence[float], won: Sequence[bool], kept: Sequence[bool], days: Sequence[int],
    rng: np.random.Generator, resamples: int = BOOTSTRAP_RESAMPLES,
) -> dict[str, tuple[float, float] | None]:
    """95% bootstrap intervals that resample whole UTC days of signals instead of single trades.

    The rule sends up to one signal every 30 minutes, and signals close in time
    share one price path, so single trades are not independent. Resampling
    days keeps each day's trades together. Gives the kept trades' avg net R
    and win rate, and their difference from all trades of the same resample.
    """
    r = np.asarray(net, dtype=float)
    w = np.asarray(won, dtype=float)
    k = np.asarray(kept, dtype=bool)
    d = np.asarray(days, dtype=np.int64)
    empty: dict[str, tuple[float, float] | None] = {
        "avg_net_r": None, "win_rate": None, "diff_avg_net_r": None, "diff_win_rate": None,
    }
    if r.size < 2 or k.sum() < 2:
        return empty
    _, day_index = np.unique(d, return_inverse=True)
    n_days = int(day_index.max()) + 1
    if n_days < 2:
        return empty

    def per_day(values: np.ndarray) -> np.ndarray:
        return np.bincount(day_index, weights=values, minlength=n_days)

    n_all, r_all, w_all = per_day(np.ones_like(r)), per_day(r), per_day(w)
    n_kept, r_kept, w_kept = per_day(k * 1.0), per_day(r * k), per_day(w * k)
    picks = rng.integers(0, n_days, size=(resamples, n_days))
    count_all = n_all[picks].sum(axis=1)
    count_kept = n_kept[picks].sum(axis=1)
    valid = count_kept > 0
    mean_all = r_all[picks].sum(axis=1)[valid] / count_all[valid]
    rate_all = w_all[picks].sum(axis=1)[valid] / count_all[valid]
    mean_kept = r_kept[picks].sum(axis=1)[valid] / count_kept[valid]
    rate_kept = w_kept[picks].sum(axis=1)[valid] / count_kept[valid]

    def ci(values: np.ndarray) -> tuple[float, float]:
        return float(np.percentile(values, 2.5)), float(np.percentile(values, 97.5))

    return {
        "avg_net_r": ci(mean_kept),
        "win_rate": ci(rate_kept),
        "diff_avg_net_r": ci(mean_kept - mean_all),
        "diff_win_rate": ci(rate_kept - rate_all),
    }


# --- report -------------------------------------------------------------------------


def pct(value: float | None, digits: int = 1) -> str:
    return "-" if value is None else f"{100 * value:.{digits}f}%"


def num(value: float | None, digits: int = 3) -> str:
    return "-" if value is None else f"{value:+.{digits}f}"


def interval(value: tuple[float, float] | None, percent: bool = False) -> str:
    if value is None:
        return "-"
    if percent:
        return f"[{100 * value[0]:.1f}%, {100 * value[1]:.1f}%]"
    return f"[{value[0]:+.3f}, {value[1]:+.3f}]"


TABLE_HEAD = (
    "| variant | cost | signals | no entry | entered | win | loss | BE | unc. | open | pend. "
    "| win rate (n) | avg net R | total R | max DD R | loss streak | BE win rate |\n"
    "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|\n"
)


def table_row(variant: str, cost: float, m: Metrics) -> str:
    return (
        f"| {variant} | {cost:.2f} | {m.signals} | {pct(m.no_entry_share)} | {m.entered} | {m.win} | {m.loss} "
        f"| {m.breakeven} | {m.uncertain} | {m.open_trades} | {m.pending_entry} "
        f"| {pct(m.win_rate)} ({m.n_closed}) | {num(m.avg_net_r)} | {m.total_net_r:+.1f} "
        f"| {m.max_drawdown_r:.1f} | {m.longest_losing_streak} | {pct(m.breakeven_win_rate)} |\n"
    )


def table(rows: Iterable[tuple[str, float, Metrics]]) -> str:
    return TABLE_HEAD + "".join(table_row(v, c, m) for v, c, m in rows)


# --- the run ------------------------------------------------------------------------


@dataclass
class Run:
    closed: pd.DataFrame
    signals: list[SentSignal]
    outcomes: Counter[str]
    views: list[SwingView]
    records: dict[float, list[sim.SimResult]]  # by cost level, in signal order
    open_path: list[bool]  # per signal, from the zero-cost records (the path does not depend on costs)
    cut_time: int  # signal times at or after this are the last 30%
    data_end: int


def keep_mask(run: Run, variant: str) -> list[bool]:
    if variant == "current":
        return [True] * len(run.signals)
    if variant == "F1":
        return [v.keep_f1 for v in run.views]
    return [v.keep_f2 for v in run.views]


def chosen(run: Run, variant: str, cost: float, select: Callable[[int], bool]) -> list[sim.SimResult]:
    mask = keep_mask(run, variant)
    return [r for i, r in enumerate(run.records[cost]) if mask[i] and select(i)]


def section(run: Run, title: str, select: Callable[[int], bool]) -> str:
    rows = [
        (variant, cost, metrics(chosen(run, variant, cost, select)))
        for variant in VARIANTS
        for cost in COST_LEVELS
    ]
    return f"#### {title}\n\n" + table(rows) + "\n"


def uncertainty_block(
    run: Run, select: Callable[[int], bool], rng: np.random.Generator, block_rng: np.random.Generator
) -> tuple[str, dict[str, Any]]:
    """Intervals per variant and cost, and the paired difference of F1 / F2 against the current rule."""
    lines = [
        "Trade level (as specified): Wilson interval of the win rate, bootstrap over single trades for avg net R, "
        "and a paired bootstrap of (variant - current) over the current rule's closed trades.\n\n",
        "| variant | cost | n closed | win rate [95% Wilson] | avg net R [95% bootstrap] "
        "| diff. avg net R vs current [95%] | diff. win rate vs current [95%] |\n",
        "|---|---|---|---|---|---|---|\n",
    ]
    block_lines = [
        "\nDay blocks (honesty check): the same intervals when whole UTC days of signals are resampled, because "
        "signals sent 30 minutes apart share one price path and are not independent.\n\n",
        "| variant | cost | days | win rate [95% day blocks] | avg net R [95% day blocks] "
        "| diff. avg net R vs current [95% day blocks] | diff. win rate vs current [95% day blocks] |\n",
        "|---|---|---|---|---|---|---|\n",
    ]
    data: dict[str, Any] = {}
    for cost in COST_LEVELS:
        base_idx = [
            i for i, r in enumerate(run.records[cost])
            if select(i) and r.state in sim.CLOSED_STATES and r.net_r is not None
        ]
        net = [float(run.records[cost][i].net_r or 0.0) for i in base_idx]
        won = [run.records[cost][i].state == sim.WIN for i in base_idx]
        days = [run.signals[i].signal_time // 86400 for i in base_idx]
        for variant in VARIANTS:
            mask = keep_mask(run, variant)
            kept = [mask[i] for i in base_idx]
            sample = [x for x, k in zip(net, kept) if k]
            wins = sum(1 for w, k in zip(won, kept) if k and w)
            wr = wilson(wins, len(sample))
            boot = bootstrap_mean(sample, rng)
            diff = paired_difference(net, won, kept, rng) if variant != "current" else {"avg_net_r": None, "win_rate": None}
            block = day_block_bootstrap(net, won, kept, days, block_rng)
            n_days = len({day for day, k in zip(days, kept) if k})
            data[f"{variant}@{cost:.2f}"] = {
                "n_closed": len(sample),
                "days": n_days,
                "win_rate": wins / len(sample) if sample else None,
                "win_rate_ci": wr,
                "avg_net_r": sum(sample) / len(sample) if sample else None,
                "avg_net_r_ci": boot,
                "diff_avg_net_r_ci": diff["avg_net_r"],
                "diff_win_rate_ci": diff["win_rate"],
                "block_win_rate_ci": block["win_rate"],
                "block_avg_net_r_ci": block["avg_net_r"],
                "block_diff_avg_net_r_ci": block["diff_avg_net_r"] if variant != "current" else None,
                "block_diff_win_rate_ci": block["diff_win_rate"] if variant != "current" else None,
            }
            lines.append(
                f"| {variant} | {cost:.2f} | {len(sample)} | {pct(wins / len(sample) if sample else None)} "
                f"{interval(wr, True)} | {num(sum(sample) / len(sample) if sample else None)} {interval(boot)} "
                f"| {interval(diff['avg_net_r'])} | {interval(diff['win_rate'], True)} |\n"
            )
            entry = data[f"{variant}@{cost:.2f}"]
            block_lines.append(
                f"| {variant} | {cost:.2f} | {n_days} | {interval(entry['block_win_rate_ci'], True)} "
                f"| {interval(entry['block_avg_net_r_ci'])} | {interval(entry['block_diff_avg_net_r_ci'])} "
                f"| {interval(entry['block_diff_win_rate_ci'], True)} |\n"
            )
    return "".join(lines) + "".join(block_lines) + "\n", data


def one_position_picks(run: Run, variant: str, select: Callable[[int], bool]) -> list[int]:
    """Signal indexes taken one position at a time among the variant's kept signals that ``select`` chooses.

    The picks come from the zero-cost records; costs never change exit times
    (``main`` checks that), so they hold for every cost level.
    """
    mask = keep_mask(run, variant)
    candidates = [i for i in range(len(run.signals)) if mask[i] and select(i)]
    base = run.records[COST_LEVELS[0]]
    return [candidates[k] for k in one_position([base[i] for i in candidates], run.data_end)]


def one_position_block(
    run: Run, select: Callable[[int], bool], rng: np.random.Generator, block_rng: np.random.Generator
) -> tuple[str, dict[str, Any], dict[str, list[int]]]:
    """Table and intervals of the one-position view for the signals ``select`` chooses.

    Trades no longer overlap, so the trade-level bootstrap is closer to
    honest here; the day-block interval is still given. The variants take
    different trades, so there is no paired difference.
    """
    picks = {variant: one_position_picks(run, variant, select) for variant in VARIANTS}
    rows = [
        (variant, cost, metrics([run.records[cost][i] for i in picks[variant]]))
        for variant in VARIANTS
        for cost in COST_LEVELS
    ]
    lines = [
        table(rows),
        "\n| variant | cost | n closed | days | win rate [95% Wilson] | avg net R [95% bootstrap over trades] "
        "| avg net R [95% day blocks] |\n",
        "|---|---|---|---|---|---|---|\n",
    ]
    data: dict[str, Any] = {}
    for cost in COST_LEVELS:
        for variant in VARIANTS:
            closed = [
                i for i in picks[variant]
                if run.records[cost][i].state in sim.CLOSED_STATES and run.records[cost][i].net_r is not None
            ]
            net = [float(run.records[cost][i].net_r or 0.0) for i in closed]
            won = [run.records[cost][i].state == sim.WIN for i in closed]
            days = [run.signals[i].signal_time // 86400 for i in closed]
            wins = sum(won)
            wr = wilson(wins, len(net))
            boot = bootstrap_mean(net, rng)
            block = day_block_bootstrap(net, won, [True] * len(net), days, block_rng)
            entry = {
                "taken": len(picks[variant]),
                "n_closed": len(net),
                "days": len(set(days)),
                "win_rate": wins / len(net) if net else None,
                "win_rate_ci": wr,
                "avg_net_r": sum(net) / len(net) if net else None,
                "avg_net_r_ci": boot,
                "block_win_rate_ci": block["win_rate"],
                "block_avg_net_r_ci": block["avg_net_r"],
            }
            data[f"{variant}@{cost:.2f}"] = entry
            lines.append(
                f"| {variant} | {cost:.2f} | {len(net)} | {entry['days']} | {pct(entry['win_rate'])} {interval(wr, True)} "
                f"| {num(entry['avg_net_r'])} {interval(boot)} | {interval(block['avg_net_r'])} |\n"
            )
    return "".join(lines) + "\n", data, picks


def side_of_zero(ci: tuple[float, float] | None) -> str:
    """'above', 'below' or 'includes 0' for an interval; 'none' without one."""
    if ci is None:
        return "none"
    if ci[0] > 0:
        return "above"
    if ci[1] < 0:
        return "below"
    return "includes 0"


def judged(trade_ci: tuple[float, float] | None, block_ci: tuple[float, float] | None) -> str:
    """One word from both intervals: a side of 0 counts only when both intervals agree on it."""
    a, b = side_of_zero(trade_ci), side_of_zero(block_ci)
    if a == b and a in ("above", "below"):
        return a
    if "none" in (a, b):
        return "no interval"
    return "includes 0"


def verdict_lines(whole: dict[str, Any], last: dict[str, Any]) -> list[str]:
    """Mechanical verdict lines.

    Rules fixed before the measurement: an interval of avg net R above or
    below 0 decides; a variant is better or worse than the current rule only
    when the interval of the difference says so; under 100 closed trades on
    the last 30% the sample is too small. Added after the first run, as a
    stricter reading: a side of 0 counts only when the trade-level and the
    day-block intervals agree. Changed after the independent check: these
    lines count overlapping signals, while the PLAN 6 gate counts one
    position at a time, so they give no gate verdict; ``one_position_verdicts``
    does that.
    """
    words = {"above": "above 0", "below": "below 0", "includes 0": "not distinguishable from 0", "no interval": "no interval"}
    better = {"above": "better", "below": "worse", "includes 0": "no measurable difference", "no interval": "no interval"}
    out = []
    for variant in VARIANTS:
        for cost in COST_LEVELS:
            key = f"{variant}@{cost:.2f}"
            w, l = whole[key], last[key]
            parts = [
                f"whole period: avg net R {num(w['avg_net_r'])} {words[judged(w['avg_net_r_ci'], w['block_avg_net_r_ci'])]} "
                f"(trades {interval(w['avg_net_r_ci'])}, day blocks {interval(w['block_avg_net_r_ci'])})"
            ]
            if variant != "current":
                verdict = judged(w["diff_avg_net_r_ci"], w["block_diff_avg_net_r_ci"])
                parts.append(
                    f"vs current: {better[verdict]} in avg net R (trades {interval(w['diff_avg_net_r_ci'])}, "
                    f"day blocks {interval(w['block_diff_avg_net_r_ci'])})"
                )
            n_last = l["n_closed"]
            last_ci = f"(trades {interval(l['avg_net_r_ci'])}, day blocks {interval(l['block_avg_net_r_ci'])})"
            small = f", under {GATE_TRADES}: sample too small" if n_last < GATE_TRADES else ""
            side = words[judged(l["avg_net_r_ci"], l["block_avg_net_r_ci"])]
            parts.append(
                f"last 30%: {n_last} closed trades on overlapping signals{small} (not the PLAN 6 one-position "
                f"count: no gate verdict here), avg net R {num(l['avg_net_r'])} {side} {last_ci}"
            )
            out.append(f"- {variant}, cost {cost:.2f}: " + "; ".join(parts))
    return out


def one_position_verdicts(last: dict[str, Any]) -> list[str]:
    """Gate lines on the one-position view of the last 30%: an approximation of the PLAN 6 gate.

    The gate as written: at least ``GATE_TRADES`` trades on the last 30% and
    a positive expectancy after costs. It is an approximation because the
    simulator fills in the entry zone (PLAN 6 rule 2 enters at the next
    open), makes a trade "uncertain" instead of counting SL first (rule 3),
    and exits a trade after 96 candles. The real gate is the Phase 4
    backtest. The interval is reported next to the point estimate.
    """
    words = {"above": "above 0", "below": "below 0", "includes 0": "not distinguishable from 0", "no interval": "no interval"}
    note = "an approximation, not the Phase 4 backtest"
    out = []
    for variant in VARIANTS:
        for cost in COST_LEVELS:
            l = last[f"{variant}@{cost:.2f}"]
            n = l["n_closed"]
            ci = f"(trades {interval(l['avg_net_r_ci'])}, day blocks {interval(l['block_avg_net_r_ci'])})"
            side = words[judged(l["avg_net_r_ci"], l["block_avg_net_r_ci"])]
            if n < GATE_TRADES:
                text = f"{n} closed trades, under {GATE_TRADES}: sample too small, gate not judged {ci}"
            elif l["avg_net_r"] is not None and l["avg_net_r"] > 0:
                text = (
                    f"{n} closed trades, avg net R {num(l['avg_net_r'])} > 0: the PLAN 6 gate as written is met at "
                    f"this assumed cost ({note}), but the interval is {side} {ci}"
                )
            else:
                text = f"{n} closed trades, avg net R {num(l['avg_net_r'])} not > 0: PLAN 6 gate not met ({note}) {ci}"
            out.append(f"- {variant}, cost {cost:.2f}, one position at a time, last 30%: {text}")
    return out


def write_records(run: Run, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    columns = [
        "signal_id", "rules_version", "side", "candle_time", "signal_time", "signal_time_utc", "expires_at",
        "score", "h1_score", "run", "entry", "zone_low", "zone_high", "sl_distance", "tp_distance",
        "swing_state", "h1_structure", "keep_f1", "keep_f2", "open_hours_path", "last_30", "month",
        "cost_round_trip", "state", "fill_price", "fill_time", "fill_time_utc", "stop_loss", "take_profit",
        "exit_price", "exit_time", "exit_time_utc", "exit_reason", "gross_r", "net_r", "resolved_by",
        "uncertain_reason", "uncertain_time",
    ]  # fmt: skip
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        for cost in COST_LEVELS:
            for i, (s, v, r) in enumerate(zip(run.signals, run.views, run.records[cost])):
                row = {**asdict(s), **r.to_dict()}
                row.update(
                    signal_time_utc=utc(s.signal_time),
                    swing_state=v.state,
                    h1_structure=v.h1_structure,
                    keep_f1=v.keep_f1,
                    keep_f2=v.keep_f2,
                    open_hours_path=run.open_path[i],
                    last_30=s.signal_time >= run.cut_time,
                    month=month_of(s.signal_time),
                    cost_round_trip=cost,
                    fill_time_utc=utc(r.fill_time),
                    exit_time_utc=utc(r.exit_time),
                )
                writer.writerow({c: row.get(c) for c in columns})


def build_report(run: Run, notes: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    rng = np.random.default_rng(BOOTSTRAP_SEED)
    block_rng = np.random.default_rng(BOOTSTRAP_SEED + 1)  # its own stream: the trade-level draws stay as they were
    every = lambda i: True  # noqa: E731
    last = lambda i: run.signals[i].signal_time >= run.cut_time  # noqa: E731
    open_only = lambda i: run.open_path[i]  # noqa: E731
    months = sorted({month_of(s.signal_time) for s in run.signals})

    parts = [
        "# Current rule vs swing filters F1 / F2: simulated outcomes (Симуляц)\n\n",
        "Simulated trades on the Binance XAUUSDT M15 feed by core/simulate.py. Not the owner's trades, not broker "
        "fills. Past results do not prove future profit. Costs are ASSUMPTIONS: the owner must give the real "
        "spread and commission at MOT Capital.\n\n",
        "## Setup\n\n",
    ]
    for key, value in notes.items():
        parts.append(f"- {key}: {value}\n")
    parts.append(
        "\nParameters fixed before any measurement (none tuned after looking at results): "
        f"rule v{RULES_VERSION} with its PLAN 5 values; live frame {LIVE_WINDOW} closed candles; "
        f"MAX_HOLD_CANDLES={sim.MAX_HOLD_CANDLES}; BREAKEVEN_R={sim.BREAKEVEN_R}; "
        f"swing PIVOT_K={sw.PIVOT_K}, M15_LOOKBACK={sw.M15_LOOKBACK}, ATR_PERIOD={sw.ATR_PERIOD}, "
        f"BREAK_ATR={sw.BREAK_ATR}, RETEST_ATR={sw.RETEST_ATR}, RETEST_BARS={sw.RETEST_BARS}, "
        f"RECENT_BARS={sw.RECENT_BARS} (F2 window); cost levels {COST_LEVELS} USD/oz round trip; "
        f"last share {LAST_SHARE}; gate {GATE_TRADES} closed trades; bootstrap {BOOTSTRAP_RESAMPLES} resamples, "
        f"seed {BOOTSTRAP_SEED}.\n\n"
    )
    parts.append(
        "Column notes: 'no entry' = no_entry / (signals - pending); 'entered' = records with a fill (closed, "
        "open, and uncertain ones whose fill was certain); win rate = win / (win + loss + BE) with that n; "
        "avg and total net R over the same closed trades; max DD and loss streak over closed trades in exit "
        "order (a win or a breakeven ends a streak); 'BE win rate' = |avg loss R| / (avg win R + |avg loss R|) "
        "from wins and losses only: the win rate at which these average sizes break even. Every sent signal is "
        "simulated on its own (trades can overlap), so total R and drawdown assume 1R on every signal.\n\n"
        "How this differs from the PLAN 6 backtest (Phase 4, not done here): the fill is in the entry zone "
        "within the signal's 30 minutes, not at the next open; trades are not limited to one position at a "
        "time (except in the section 'One position at a time'); a candle that cannot tell the order of events "
        "makes the trade 'uncertain' instead of 'SL first'; a trade still open after 96 candles exits at that "
        "candle's close.\n\n"
    )

    parts.append("## Whole period, all hours\n\n")
    parts.append(section(run, f"Whole period ({utc(int(run.closed['time'].iloc[0]))} to {utc(run.data_end)} UTC)", every))
    parts.append("## Last 30% of the period (chronological out-of-sample view; nothing was fitted)\n\n")
    parts.append(section(run, f"Signals from {utc(run.cut_time)} UTC on", last))

    parts.append("## Uncertainty\n\n### Whole period\n\n")
    text_whole, data_whole = uncertainty_block(run, every, rng, block_rng)
    parts.append(text_whole)
    parts.append("### Last 30%\n\n")
    text_last, data_last = uncertainty_block(run, last, rng, block_rng)
    parts.append(text_last)
    parts.append(
        "### Verdict lines (mechanical)\n\n"
        "Rules fixed before the run: an interval decides the side of 0; a variant is better or worse only when "
        "the interval of its difference from the current rule excludes 0; under 100 closed trades on the last "
        "30% the sample is too small. Added after the first run, as a stricter reading (it can only make a claim "
        "weaker): a side of 0 counts only when the trade-level and the day-block intervals agree. Changed after "
        "the independent check: these lines count overlapping signals, and the PLAN 6 gate counts one position "
        "at a time, so they give no gate verdict; the gate lines are in the section 'One position at a time'.\n\n"
    )
    verdicts = verdict_lines(data_whole, data_last)
    parts.append("\n".join(verdicts) + "\n\n")

    # Own random streams: every interval above and below stays as it was without this section.
    solo_rng = np.random.default_rng(BOOTSTRAP_SEED + 2)
    solo_block_rng = np.random.default_rng(BOOTSTRAP_SEED + 3)
    solo_text_whole, solo_whole, solo_picks_whole = one_position_block(run, every, solo_rng, solo_block_rng)
    solo_text_last, solo_last, solo_picks_last = one_position_block(run, last, solo_rng, solo_block_rng)
    solo_verdicts = one_position_verdicts(solo_last)
    taken_uncertain = sum(
        1 for i in solo_picks_whole["current"] if run.records[COST_LEVELS[0]][i].state == sim.UNCERTAIN
    )
    parts.append(
        "## One position at a time (PLAN 6 rule 3 view; added after the independent check)\n\n"
        "Added after the results had been seen, because the PLAN 6 gate counts one position at a time and the "
        "tables above count every sent signal. It has no parameter of its own and changes no record: from the "
        "same simulated records, in signal order, a signal is taken only when no taken signal still holds the "
        "slot at its signal time. A taken signal holds the slot until the close of the last M15 candle of its "
        "life: the exit candle (a time exit: its close), the end of its entry window when it never entered, the "
        "candle that could not be settled when it is uncertain (its result stays out of every R), and the end "
        "of the data when it is still open. F1 and F2 choose among their kept signals; the duplicate rule's run "
        "stays the current rule's. The last 30% starts flat at the cut. Costs do not change which signals are "
        f"taken. Uncertain records taken by the current rule over the whole period: {taken_uncertain}.\n\n"
        "This is still not the PLAN 6 backtest: the fill is in the entry zone (rule 2 enters at the next open), "
        "an unsettled candle makes a trade uncertain instead of 'SL first', and a trade exits after 96 candles. "
        "The variants take different trades, so there is no paired difference here.\n\n"
        f"#### One position at a time, whole period\n\n{solo_text_whole}"
        f"#### One position at a time, signals from {utc(run.cut_time)} UTC on (last 30%)\n\n{solo_text_last}"
        "#### Gate lines, one position at a time (an approximation of the PLAN 6 gate)\n\n"
        + "\n".join(solo_verdicts)
        + "\n\n"
    )

    parts.append("## Each calendar month, all hours\n\n")
    for month in months:
        parts.append(section(run, month, lambda i, m=month: month_of(run.signals[i].signal_time) == m))

    sent_in_summer_hour = sum(1 for s in run.signals if summer_hour_missed(s.signal_time))
    kept_summer_aware = sum(
        1
        for r in run.records[COST_LEVELS[0]]
        if in_open_hours(r, run.data_end, lambda t: probably_closed(t) or summer_hour_missed(t))
    )
    parts.append(
        "## Second look: open market hours only\n\n"
        "Only records whose whole life (from the signal to the exit, to the end of the entry window when there "
        "was no entry, or to the end of the data) lies in hours when core.pricecheck.probably_closed is False. "
        "The rule already sends no signal while the market is probably closed; this view also drops trades "
        "that were held, or waited for entry, through a closed hour (the daily break or the weekend), because "
        "the owner cannot trade then. Caveat: the view depends on the outcome (a trade that ends fast is kept "
        "more often than a slow one, and almost every 24 h time exit crosses the daily break), so it is a "
        "rough check, not a simulation of the broker's hours.\n\n"
        "Caveat on the hours themselves: probably_closed uses the US winter-time hours all year (its own "
        "docstring says the daily break and the Friday close are one hour earlier in US summer time). In US "
        f"summer time, 21:00-22:00 UTC on a weekday is usually closed, but the rule and this view count it as "
        f"open: {sent_in_summer_hour} of the {len(run.signals)} sent signals were sent in such an hour. With "
        f"those hours also counted as closed, this view would keep {kept_summer_aware} records instead of "
        f"{sum(run.open_path)} (not tabled here). A summer-time-aware market-hours rule is a change of its own: the "
        "live filter has used one since 2026-12-17 (`core.sessions.calendar_closed`); this replay keeps the old rule.\n\n"
        f"Records kept: {sum(run.open_path)} of {len(run.signals)} signals.\n\n"
    )
    parts.append(section(run, "Whole period, open hours only", open_only))
    parts.append(section(run, "Last 30%, open hours only", lambda i: open_only(i) and last(i)))
    text_open, data_open = uncertainty_block(run, open_only, rng, block_rng)
    parts.append("#### Uncertainty, whole period, open hours only\n\n" + text_open)
    text_open_last, data_open_last = uncertainty_block(run, lambda i: open_only(i) and last(i), rng, block_rng)
    parts.append("#### Uncertainty, last 30%, open hours only\n\n" + text_open_last)
    verdicts_open = verdict_lines(data_open, data_open_last)
    parts.append("#### Verdict lines, open hours only\n\n" + "\n".join(verdicts_open) + "\n\n")
    for month in months:
        parts.append(
            section(run, f"{month}, open hours only", lambda i, m=month: open_only(i) and month_of(run.signals[i].signal_time) == m)
        )

    summary = {
        "notes": notes,
        "whole": {f"{v}@{c:.2f}": asdict(metrics(chosen(run, v, c, every))) for v in VARIANTS for c in COST_LEVELS},
        "last_30": {f"{v}@{c:.2f}": asdict(metrics(chosen(run, v, c, last))) for v in VARIANTS for c in COST_LEVELS},
        "open_hours": {f"{v}@{c:.2f}": asdict(metrics(chosen(run, v, c, open_only))) for v in VARIANTS for c in COST_LEVELS},
        "open_hours_last_30": {
            f"{v}@{c:.2f}": asdict(metrics(chosen(run, v, c, lambda i: open_only(i) and last(i))))
            for v in VARIANTS
            for c in COST_LEVELS
        },
        "intervals_whole": data_whole,
        "intervals_last_30": data_last,
        "intervals_open_hours": data_open,
        "intervals_open_hours_last_30": data_open_last,
        "verdict_lines": verdicts,
        "verdict_lines_open_hours": verdicts_open,
        "one_position_whole": {
            f"{v}@{c:.2f}": asdict(metrics([run.records[c][i] for i in solo_picks_whole[v]]))
            for v in VARIANTS
            for c in COST_LEVELS
        },
        "one_position_last_30": {
            f"{v}@{c:.2f}": asdict(metrics([run.records[c][i] for i in solo_picks_last[v]]))
            for v in VARIANTS
            for c in COST_LEVELS
        },
        "intervals_one_position_whole": solo_whole,
        "intervals_one_position_last_30": solo_last,
        "one_position_taken_ids_whole": {v: [run.signals[i].signal_id for i in solo_picks_whole[v]] for v in VARIANTS},
        "one_position_taken_ids_last_30": {v: [run.signals[i].signal_id for i in solo_picks_last[v]] for v in VARIANTS},
        "verdict_lines_one_position": solo_verdicts,
        "summer_time": {
            "sent_in_summer_hour_missed": sent_in_summer_hour,
            "open_hours_kept": sum(run.open_path),
            "open_hours_kept_summer_aware": kept_summer_aware,
        },
    }
    return "".join(parts), summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=DATA_DIR / "compare_rules", help="folder for report.md, records.csv")
    parser.add_argument("--data", type=Path, default=DATA_DIR, help="folder for the downloaded candles")
    parser.add_argument("--download-only", action="store_true", help="read the M15 history and stop")
    args = parser.parse_args(argv)

    counter = CountingGetter()
    source = BinanceSource(SYMBOL, get_json=counter)
    started = time.monotonic()
    try:
        closed, download = load_m15(args.data / M15_FILE, source, counter)
    except DataSourceError as exc:
        print(f"The M15 history could not be read: {exc}", file=sys.stderr)
        return 1
    m15_requests, m15_weight = download.get("requests"), download.get("weight")
    gaps = cd.find_gaps(closed, TIMEFRAME)
    first, last = int(closed["time"].iloc[0]), int(closed["time"].iloc[-1])
    data_end = last + STEP
    print(
        f"M15: {len(closed)} closed candles {utc(first)} to {utc(data_end)} UTC, {download['this_run']} "
        f"(download: {m15_requests} requests, weight {m15_weight}); gaps: {len(gaps)}",
        flush=True,
    )
    if args.download_only:
        return 0

    args.out.mkdir(parents=True, exist_ok=True)
    print(f"Replaying the current rule on a {LIVE_WINDOW}-candle frame ...", flush=True)
    signals, outcomes, fresh = cached_replay(closed, args.out / "decisions.json", LIVE_WINDOW)
    replay_seconds = time.monotonic() - started
    print(f"Sent signals: {len(signals)} ({'computed' if fresh else 'from cache'})", flush=True)

    views = swing_views(closed, signals)
    fine = M1Lookup(source, args.data)
    records = {cost: simulate_signals(signals, closed, cost, fine) for cost in COST_LEVELS}
    for cost in COST_LEVELS[1:]:  # costs never change which events happened
        for a, b in zip(records[COST_LEVELS[0]], records[cost]):
            assert (a.state in sim.CLOSED_STATES) == (b.state in sim.CLOSED_STATES) and a.exit_time == b.exit_time
    open_path = [in_open_hours(r, data_end) for r in records[COST_LEVELS[0]]]
    cut_index = int(len(closed) * (1 - LAST_SHARE))
    cut_time = int(closed["time"].iloc[cut_index])
    run = Run(closed, signals, outcomes, views, records, open_path, cut_time, data_end)

    base = records[COST_LEVELS[0]]
    uncertain = Counter(r.uncertain_reason for r in base if r.state == sim.UNCERTAIN)
    by_m1 = sum(1 for r in base if r.resolved_by == sim.BY_M1)
    m1_requests, m1_weight = counter.count("1m"), counter.weight("1m")
    notes = {
        "M15 history": f"{len(closed)} closed candles, {utc(first)} to {utc(data_end)} UTC; holes: {len(gaps)}"
        + (f" ({', '.join(f'{utc(g.after)}-{utc(g.before)}' for g in gaps[:10])})" if gaps else ""),
        "Requests": f"M15 history download {m15_requests} (weight {m15_weight}, {download.get('downloaded_at', '?')} "
        f"UTC; sidecar {download.get('note', '?')}; this run: {download['this_run']}); M1 requests this run "
        f"{m1_requests} (weight {m1_weight}); "
        f"M1 candles of {fine.loaded} M15 candles read from the file at the start; {fine.cache_hits} lookups "
        f"answered without a request; peak weight in any minute of this run "
        f"{counter.peak_minute_weight()} of {WEIGHT_LIMIT}; M1 errors {len(fine.errors)}"
        + (f": {fine.errors[:5]}" if fine.errors else ""),
        "Replay": f"filters.replay per closed candle on the last {LIVE_WINDOW} closed candles, market hours by "
        f"pricecheck.probably_closed; {'computed' if fresh else 'read from decisions.json'} "
        f"({replay_seconds:.0f} s incl. download)",
        "Decision outcomes": ", ".join(f"{k}: {v}" for k, v in sorted(outcomes.items())),
        "Sent signals": f"{len(signals)} (BUY {sum(s.side == BUY for s in signals)}, SELL {sum(s.side == SELL for s in signals)})",
        "F1 keeps": f"{sum(v.keep_f1 for v in views)}; F2 keeps: {sum(v.keep_f2 for v in views)}; swing states at "
        f"signal times: {dict(Counter(v.state for v in views))}",
        "M15 candles that needed M1": f"{len(fine.asked)}; records settled with M1: {by_m1}",
        "Uncertain records": f"{sum(uncertain.values())}: {dict(uncertain)}; "
        + ", ".join(
            f"{r.signal_id} ({r.uncertain_reason} at {utc(r.uncertain_time)} UTC)" for r in base if r.state == sim.UNCERTAIN
        ),
        "Last 30%": f"signal times from {utc(cut_time)} UTC (candle {cut_index} of {len(closed)})",
    }
    report, summary = build_report(run, notes)
    (args.out / "report.md").write_text(report, encoding="utf-8")
    write_records(run, args.out / "records.csv")
    (args.out / "summary.json").write_text(json.dumps(summary, indent=1, default=str), encoding="utf-8")
    for key, value in notes.items():
        print(f"{key}: {value}")
    print(f"Wrote {args.out / 'report.md'}, records.csv and summary.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
