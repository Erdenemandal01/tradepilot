"""Lazy M1 backfill for the chart, isolated from the signal and paper-trade stores."""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pandas as pd

from backend.app.core import candles

log = logging.getLogger(__name__)
WINDOW = 10 * 86400  # sixty non-overlapping four-hour paths
BUFFER = 3600  # a preceding close and room to align resampled bars
RECENT = 12 * 3600  # the caller supplies the newest minutes from the live chart
COOLDOWN = 30 * 60


class ProjectionHistory:
    """One bounded history download at a time. No network work on the caller's thread."""

    def __init__(
        self, fetch_history: Callable[[str, int, int], pd.DataFrame] | None,
        feed: tuple[str, str], path: str | Path,
    ) -> None:
        self._fetch = fetch_history
        self._feed = feed
        self._path = Path(path)
        self._lock = threading.Lock()
        self._closed = False
        self._loading = False
        self._retry_at = 0.0
        self._cached: tuple[int, pd.DataFrame] | None = None

    @property
    def loading(self) -> bool:
        with self._lock:
            return self._loading

    def close(self) -> None:
        """Stop scheduling work and discard an outstanding network response on shutdown."""
        with self._lock:
            self._closed = True

    def store(self, frame: pd.DataFrame) -> None:
        """Prime or update this feed from a trusted M1 frame. Never save a forming candle."""
        frame = candles.validate(frame, "M1")
        frame = frame[frame["closed"]]
        if frame.empty:
            return
        cutoff = int(frame.time.iat[-1]) + 60 - WINDOW - BUFFER
        rows = frame.loc[frame.time >= cutoff, ["time", "open", "high", "low", "close", "volume"]]
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self._path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS projection_minutes (
                source TEXT, symbol TEXT, time INTEGER, open REAL, high REAL, low REAL, close REAL,
                volume REAL, PRIMARY KEY (source, symbol, time)) WITHOUT ROWID""")
            db.executemany(
                "INSERT OR REPLACE INTO projection_minutes VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ((*self._feed, *row) for row in rows.itertuples(index=False, name=None)),
            )
            db.execute("DELETE FROM projection_minutes WHERE source=? AND symbol=? AND time<?",
                       (*self._feed, cutoff))
        with self._lock:
            self._cached = None

    def _read(self, start: int, end: int) -> pd.DataFrame:
        rows = []
        if self._path.is_file():
            with closing(sqlite3.connect(self._path.resolve().as_uri() + "?mode=ro", uri=True, timeout=.1)) as db:
                rows = db.execute(
                    "SELECT time,open,high,low,close,volume FROM projection_minutes "
                    "WHERE source=? AND symbol=? AND time BETWEEN ? AND ? ORDER BY time",
                    (*self._feed, start, end),
                ).fetchall()
        return candles.validate(pd.DataFrame.from_records(rows, columns=candles.CANDLE_COLUMNS[:-1]), "M1")

    def minutes(self, as_of: int) -> pd.DataFrame:
        """Return only completed minutes before this clock, keeping holes in the history."""
        cutoff = int(as_of) // 60 * 60
        start, end = max(60, cutoff - WINDOW - BUFFER), cutoff - 60
        with self._lock:
            if self._cached is None or self._cached[0] != cutoff:
                try:
                    frame = self._read(start, end)
                except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError):
                    log.warning("Projection minute cache unavailable")
                    frame = candles.validate(pd.DataFrame(columns=candles.CANDLE_COLUMNS), "M1")
                self._cached = cutoff, frame
            result = self._cached[1].copy()
            if self._closed or self._fetch is None or self._loading or start > end or time.monotonic() < self._retry_at:
                return result
            if not result.empty:
                first, last = int(result.time.iat[0]), int(result.time.iat[-1])
                if first <= cutoff - WINDOW and last - first == (len(result) - 1) * 60:
                    start = last + 60
                    if start >= cutoff - RECENT:
                        return result
            self._loading = True
            try:
                threading.Thread(target=self._fill, args=(start, end), daemon=True,
                                 name="chart-projection-history").start()
            except RuntimeError:
                self._loading = False
                self._retry_at = time.monotonic() + COOLDOWN
                log.warning("Could not start the chart history reader")
            return result

    def _fill(self, start: int, end: int) -> None:
        try:
            assert self._fetch is not None
            frame = self._fetch("M1", start, end)
            with self._lock:
                if self._closed:
                    return
            self.store(frame.loc[frame["time"].between(start, end)])
        except Exception:
            # Feed errors can contain private request details. Keep any previous cache.
            log.warning("Could not refresh the chart's minute history")
        finally:
            with self._lock:
                self._loading = False
                self._retry_at = time.monotonic() + COOLDOWN
