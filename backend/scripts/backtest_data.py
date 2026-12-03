"""Data for the Phase 4 backtest: the M1 history download and the measured feed delay.

    .venv/Scripts/python -m backend.scripts.backtest_data --download-m1
    .venv/Scripts/python -m backend.scripts.backtest_data --measure-delay --boundaries 10

Both read Binance public market data only (https://fapi.binance.com, the
project's own ``BinanceSource``). Every request goes through ``WeightLimiter``,
which keeps this process's request weight under ``WEIGHT_PER_MINUTE`` in any
60 seconds and stops at once on HTTP 418 or 429. No keys, no account
endpoints, no orders.

M1 history: ``data/binance_XAUUSDT_M1_history.csv`` (columns of
``core.candles.CANDLE_COLUMNS``), written page by page, so a stopped run
resumes where it ended. The sidecar ``.json`` keeps the requests, weight,
peak minute weight and times of every run that added rows.

Measured delay: ``data/measured_delay.json``. The live feed asks the source
for the last ``TAIL`` candles every ``POLL_SECONDS`` and counts a candle as
closed only when the source lists a newer one, so a signal can be decided no
earlier than the first poll that lists the next candle. Here the same call
with M1 (``fetch_candles("M1", TAIL)``) is made every ``POLL_SECONDS`` across M1
candle boundaries, and for each boundary the seconds from the boundary to the
first poll whose answer listed the new candle are recorded. The live feed
itself asks for the signal timeframe (``settings.signal_timeframe``, M15);
M1 is a proxy that gives a boundary every minute instead of every 15 (an M15
boundary is also an M1 boundary, at the same instant). The PC clock is
checked against the exchange's own clock (``/fapi/v1/time``) before and after.
A human's reaction time is not measured here.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from backend.app.core import candles as cd
from backend.app.datasource import http
from backend.app.datasource.base import DataSourceError
from backend.app.datasource.binance_source import BASE_URL, MAX_LIMIT, BinanceSource

SYMBOL = "XAUUSDT"
DATA_DIR = Path("data")
M15_FILE = f"binance_{SYMBOL}_M15_history.csv"
M1_HISTORY_FILE = f"binance_{SYMBOL}_M1_history.csv"
DELAY_FILE = "measured_delay.json"
WEIGHT_PER_MINUTE = 500  # this process's own ceiling (the task allows 600; the delay probe adds about 30)
REFUSED = (418, 429)
POLL_SECONDS = 2.0  # config.poll_seconds: the live feed's poll interval
TAIL = 3  # live.TAIL: candles asked for on a normal live cycle
PAGE_MINUTES = MAX_LIMIT - 1  # one request per page: the 1500th row shows a newer candle exists


def utc(seconds: float | None) -> str:
    if seconds is None:
        return ""
    return datetime.fromtimestamp(seconds, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def request_weight(url: str, params: Any) -> int:
    """Binance USD-M weight of one request (klines by its limit; everything else here is 1)."""
    if url.endswith("/klines"):
        limit = int(params.get("limit", 500))
        if limit < 100:
            return 1
        if limit < 500:
            return 2
        if limit <= 1000:
            return 5
        return 10
    return 1


class Refused(RuntimeError):
    """The exchange refused a request (HTTP 418 / 429): stop everything."""


class WeightLimiter:
    """Wraps the JSON getter: waits so that the weight sent in any 60 s stays under the limit."""

    def __init__(
        self,
        limit: int = WEIGHT_PER_MINUTE,
        get_json: Callable[[str, Any], Any] = http.get_json,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.limit = limit
        self._get_json = get_json
        self._clock = clock
        self._sleep = sleep
        self._window: deque[tuple[float, int]] = deque()
        self.calls: list[tuple[float, int]] = []
        self.refused = False

    def _used(self, now: float) -> int:
        while self._window and self._window[0][0] <= now - 60:
            self._window.popleft()
        return sum(w for _, w in self._window)

    def __call__(self, url: str, params: Any) -> Any:
        if self.refused:
            raise Refused("an earlier request was refused; nothing more is asked")
        weight = request_weight(url, params)
        while True:
            now = self._clock()
            if self._used(now) + weight <= self.limit:
                break
            self._sleep(max(self._window[0][0] + 60 - now, 0.05))
        now = self._clock()
        self._window.append((now, weight))
        self.calls.append((now, weight))
        try:
            return self._get_json(url, params)
        except DataSourceError as exc:
            if getattr(exc, "status", None) in REFUSED:
                self.refused = True
                raise Refused(str(exc)) from None
            raise

    @property
    def weight(self) -> int:
        return sum(w for _, w in self.calls)

    def peak_minute_weight(self) -> int:
        peak = 0
        start = 0
        total = 0
        for t, w in self.calls:
            total += w
            while self.calls[start][0] <= t - 60:
                total -= self.calls[start][1]
                start += 1
            peak = max(peak, total)
        return peak


# --- M1 history ---------------------------------------------------------------------


def m15_span(data: Path) -> tuple[int, int]:
    """First open and end (last open + 900) of the saved M15 history."""
    frame = pd.read_csv(data / M15_FILE, usecols=["time"])
    return int(frame["time"].iloc[0]), int(frame["time"].iloc[-1]) + 900


def load_m1(path: Path) -> pd.DataFrame:
    frame = pd.read_csv(path)
    frame = frame.drop_duplicates("time", keep="last").sort_values("time").reset_index(drop=True)
    return cd.validate(frame, "M1")


def m1_holes(frame: pd.DataFrame, start: int, end: int) -> list[tuple[int, int]]:
    """Missing M1 opens in [start, end) as (first missing, last missing) runs."""
    times = frame["time"].to_numpy()
    holes: list[tuple[int, int]] = []
    expected = start
    for t in times:
        t = int(t)
        if t < start or t >= end:
            continue
        if t > expected:
            holes.append((expected, t - 60))
        expected = t + 60
    if expected < end:
        holes.append((expected, end - 60))
    return holes


def download_m1(data: Path, limiter: WeightLimiter, start: int, end: int, log: Callable[[str], None] = print) -> dict[str, Any]:
    """M1 candles with open time in [start, end), appended page by page; resumes from the file."""
    path = data / M1_HISTORY_FILE
    sidecar = path.with_suffix(".json")
    info: dict[str, Any] = json.loads(sidecar.read_text(encoding="utf-8")) if sidecar.exists() else {"runs": []}
    cursor = start
    if path.exists():
        last = int(pd.read_csv(path, usecols=["time"])["time"].max())
        cursor = max(cursor, last + 60)
    source = BinanceSource(SYMBOL, get_json=limiter, history_pause=0.0)
    began = time.time()
    first_call = len(limiter.calls)
    pages = 0
    rows_added = 0
    error = None
    while cursor < end:
        page_end = min(cursor + (PAGE_MINUTES - 1) * 60, end - 60)
        try:
            frame = source.fetch_history("M1", start=cursor, end=page_end)
        except (DataSourceError, Refused) as exc:
            error = f"{type(exc).__name__}: {exc}"
            log(f"  stopped at {utc(cursor)}: {error}")
            break
        pages += 1
        frame = frame[(frame["time"] >= cursor) & (frame["time"] <= page_end)]
        if len(frame):
            frame[list(cd.CANDLE_COLUMNS)].assign(closed=True).to_csv(
                path, mode="a", header=not path.exists(), index=False
            )
            rows_added += len(frame)
        cursor = page_end + 60
        if pages % 20 == 0:
            log(f"  M1 page {pages}: up to {utc(page_end)} UTC, weight so far {limiter.weight}")
    calls = limiter.calls[first_call:]
    run = {
        "started": utc(began),
        "finished": utc(time.time()),
        "requests": len(calls),
        "weight": sum(w for _, w in calls),
        "peak_minute_weight": limiter.peak_minute_weight(),
        "weight_ceiling_per_minute": limiter.limit,
        "rows_added": rows_added,
        "range_asked": [utc(start), utc(end - 60)],
        "error": error,
    }
    if calls or error:
        info["runs"].append(run)
        info["note"] = "written by backend/scripts/backtest_data.py from its own request count"
        sidecar.write_text(json.dumps(info, indent=1), encoding="utf-8")
    return run


# --- measured delay -----------------------------------------------------------------


def server_offset(limiter: WeightLimiter, samples: int = 3) -> dict[str, float]:
    """PC clock minus the exchange clock, in seconds (midpoint of each request), from a few samples."""
    offsets = []
    trips = []
    for _ in range(samples):
        sent = time.time()
        answer = limiter(f"{BASE_URL}/fapi/v1/time", {})
        back = time.time()
        offsets.append((sent + back) / 2 - float(answer["serverTime"]) / 1000)
        trips.append(back - sent)
        time.sleep(0.5)
    return {"offset_s": statistics.median(offsets), "round_trip_s": statistics.median(trips)}


def delay_method() -> str:
    """How measure_delay measures, in words (written to measured_delay.json and the report)."""
    return (
        f"BinanceSource.fetch_candles('M1', {TAIL}) every {POLL_SECONDS:g} s: the live feed's poll interval and tail, "
        "but on M1 as a proxy for its M15 boundaries (the live feed asks for settings.signal_timeframe, M15; an M15 "
        "boundary is also an M1 boundary at the same instant). Per M1 boundary, seconds from the boundary to the "
        "moment the first answer listing the new candle came back, on the exchange's clock (PC clock corrected by "
        "/fapi/v1/time)."
    )


def measure_delay(data: Path, limiter: WeightLimiter, boundaries: int, log: Callable[[str], None] = print) -> dict[str, Any]:
    """Seconds from each M1 boundary to the first live-style poll that lists the new candle."""
    source = BinanceSource(SYMBOL, get_json=limiter)
    before = server_offset(limiter)
    offset = before["offset_s"]
    log(f"  PC clock minus exchange clock: {offset:+.3f} s (round trip {before['round_trip_s']:.3f} s)")
    newest_seen: int | None = None
    rows: list[dict[str, Any]] = []
    trips: list[float] = []
    polls = 0
    started = time.time()
    deadline = started + (boundaries + 2) * 60 + 30
    while len(rows) < boundaries and time.time() < deadline:
        cycle = time.monotonic()
        sent = time.time()
        try:
            frame = source.fetch_candles("M1", TAIL)
        except Refused:
            raise
        except DataSourceError as exc:
            log(f"  poll failed: {exc}")
            frame = None
        back = time.time()
        polls += 1
        trips.append(back - sent)
        if frame is not None and len(frame):
            newest = int(frame["time"].iloc[-1])
            if newest_seen is not None and newest > newest_seen:
                # The answer listed a new candle: the one before it is now closed for the live feed.
                exchange_back = back - offset
                rows.append(
                    {
                        "boundary": newest,
                        "boundary_utc": utc(newest),
                        "seen_after_s": round(exchange_back - newest, 3),
                        "request_sent_after_s": round(sent - offset - newest, 3),
                        "round_trip_s": round(back - sent, 3),
                    }
                )
                log(f"  boundary {utc(newest)}: listed {rows[-1]['seen_after_s']:.2f} s after it")
            newest_seen = newest if newest_seen is None else max(newest_seen, newest)
        wait = POLL_SECONDS - (time.monotonic() - cycle)
        if wait > 0:
            time.sleep(wait)
    after = server_offset(limiter)
    seen = [r["seen_after_s"] for r in rows]
    result = {
        "measured_at": utc(started),
        "method": delay_method(),
        "boundaries": len(rows),
        "polls": polls,
        "clock_offset_before_s": before["offset_s"],
        "clock_offset_after_s": after["offset_s"],
        "median_round_trip_s": statistics.median(trips) if trips else None,
        "min_s": min(seen) if seen else None,
        "median_s": statistics.median(seen) if seen else None,
        "max_s": max(seen) if seen else None,
        "rows": rows,
        "requests": len(limiter.calls),
        "weight": limiter.weight,
        "peak_minute_weight": limiter.peak_minute_weight(),
        "not_measured": "a person's reaction time (reading the notification, opening the terminal, placing the order)",
    }
    (data / DELAY_FILE).write_text(json.dumps(result, indent=1), encoding="utf-8")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", type=Path, default=DATA_DIR)
    parser.add_argument("--download-m1", action="store_true")
    parser.add_argument("--measure-delay", action="store_true")
    parser.add_argument("--boundaries", type=int, default=10)
    parser.add_argument("--weight", type=int, default=WEIGHT_PER_MINUTE, help="weight ceiling per minute")
    args = parser.parse_args(argv)
    limiter = WeightLimiter(args.weight)
    try:
        if args.download_m1:
            start, end = m15_span(args.data)
            print(f"M1 history {utc(start)} to {utc(end)} UTC, weight ceiling {args.weight}/min", flush=True)
            run = download_m1(args.data, limiter, start, end, log=lambda s: print(s, flush=True))
            print(json.dumps(run, indent=1))
            frame = load_m1(args.data / M1_HISTORY_FILE)
            holes = m1_holes(frame, start, end)
            print(f"M1 rows {len(frame)}, holes {len(holes)}: {[(utc(a), utc(b)) for a, b in holes[:20]]}")
        if args.measure_delay:
            result = measure_delay(args.data, limiter, args.boundaries, log=lambda s: print(s, flush=True))
            print(json.dumps({k: v for k, v in result.items() if k != "rows"}, indent=1))
    except Refused as exc:
        print(f"Refused by the exchange, stopped: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
