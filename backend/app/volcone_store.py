"""The durable M15 candle store of «Хэлбэлзлийн хүрээ» (data/volcone_candles.db): candles, verified ranges, a capped fill.

- ``candles``: every closed candle of a feed ever seen, live or from a history call. A stored candle is never
  overwritten; a later, different value of it is counted in ``meta.conflicts`` and logged once.
- ``verified``: ranges ``[start, stop)`` the source was read for in full. A missing candle inside a verified range is
  definitive (the source has none); outside one it is unknown and asks for a history call.
- ``fetches``: one row per history call (an audit trail, the daily cap and the waits after a refusal, so that a
  restart neither repeats a refused call early nor resets the cap).
- ``meta``: ``exhausted_before`` / ``exhausted_at`` (the source has nothing older), ``conflicts``.

Every query is filtered by (source, source_symbol, timeframe): two feeds in one file never mix. One connection, one
lock, opened on first use. The constructor touches no file; reading never creates it; only ``add_live``,
``add_history`` and ``note_call`` do (and the service calls them only while the live feed runs).

A view only: these candles feed the volatility cone and its settlement, never the signal rule.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from pathlib import Path
from typing import Any, Callable, Sequence

import numpy as np
import pandas as pd

from backend.app.core import candles as cd
from backend.app.core import sessions

log = logging.getLogger("tradepilot.volcone")

SCHEMA_VERSION = 1
CHUNK_SLOTS = 1344  # 14 days of M15 slots per history call (Binance: one request)
MAX_CALLS_PER_DAY = 120  # per feed and UTC day, kept in the file
CALL_SPACING = 2.0  # seconds between two history calls
FAIL_WAIT, REFUSED, REFUSED_WAIT, WAIT_MAX = 60.0, (418, 429), 900.0, 3600.0
TARGET_DAYS = 3660  # how far back the fill goes at most
EXHAUSTED_RECHECK = 7 * 86400
SLOT = 900
DAY = 86400

SCHEMA = """
CREATE TABLE IF NOT EXISTS candles (
  source TEXT NOT NULL, source_symbol TEXT NOT NULL, timeframe TEXT NOT NULL,
  time INTEGER NOT NULL,
  open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL, close REAL NOT NULL,
  volume REAL,
  stored_at INTEGER NOT NULL,
  origin TEXT NOT NULL CHECK (origin IN ('live', 'history')),
  PRIMARY KEY (source, source_symbol, timeframe, time)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS verified (
  source TEXT NOT NULL, source_symbol TEXT NOT NULL, timeframe TEXT NOT NULL,
  start INTEGER NOT NULL, stop INTEGER NOT NULL,
  PRIMARY KEY (source, source_symbol, timeframe, start)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS fetches (
  id INTEGER PRIMARY KEY,
  source TEXT NOT NULL, source_symbol TEXT NOT NULL, timeframe TEXT NOT NULL,
  asked_at INTEGER NOT NULL, day INTEGER NOT NULL,
  start INTEGER NOT NULL, stop INTEGER NOT NULL,
  rows INTEGER,
  error TEXT,
  wait_until INTEGER
);
CREATE TABLE IF NOT EXISTS meta (
  source TEXT NOT NULL, source_symbol TEXT NOT NULL, timeframe TEXT NOT NULL,
  key TEXT NOT NULL, value TEXT NOT NULL,
  PRIMARY KEY (source, source_symbol, timeframe, key)
) WITHOUT ROWID;
"""

_FEED = "source = ? AND source_symbol = ? AND timeframe = ?"
_PRICES = ("open", "high", "low", "close")


def _subtract(span: tuple[int, int], ranges: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    """The parts of ``span`` that no range covers, oldest first (``ranges`` sorted by start)."""
    start, stop = span
    parts = []
    cursor = start
    for lo, hi in ranges:
        if hi <= cursor or lo >= stop:
            continue
        if lo > cursor:
            parts.append((cursor, min(lo, stop)))
        cursor = max(cursor, hi)
        if cursor >= stop:
            break
    if cursor < stop:
        parts.append((cursor, stop))
    return parts


def _newest_chunk(span: tuple[int, int]) -> tuple[int, int]:
    """At most CHUNK_SLOTS slots of ``span``, taken from its newer end."""
    start, stop = span
    return max(start, stop - CHUNK_SLOTS * SLOT), stop


class CandleStore:
    """data/volcone_candles.db seen through one feed (source, symbol) and timeframe."""

    def __init__(self, path: str | Path, feed: tuple[str, str], timeframe: str = "M15", *,
                 closed: Callable[[float], bool] = sessions.calendar_closed) -> None:
        self.path = Path(path)
        self.feed = (str(feed[0]), str(feed[1]))
        self.timeframe = str(timeframe)
        self._key = (*self.feed, self.timeframe)
        self._closed = closed
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = None
        self._ready = False
        self._last_live: int | None = None  # the newest closed candle add_live has taken in this process
        self._conflict_logged = False

    # --- the connection -------------------------------------------------------------------------------------------

    def _conn(self, create: bool) -> sqlite3.Connection | None:
        if self._db is None:
            if not self.path.exists():
                if not create:
                    return None
                self.path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None, timeout=10.0)
            db.row_factory = sqlite3.Row
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                db.close()
                raise RuntimeError(f"{self.path.name} has schema {version}, newer than this program's {SCHEMA_VERSION}")
            self._db, self._ready = db, version == SCHEMA_VERSION
        if not self._ready:
            if not create:
                return None  # a file without these tables yet: nothing to read
            self._db.executescript(f"BEGIN;{SCHEMA}PRAGMA user_version = {SCHEMA_VERSION};COMMIT;")
            self._ready = True
        return self._db

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db, self._ready = None, False

    # --- writing --------------------------------------------------------------------------------------------------

    def _closed_rows(self, frame: pd.DataFrame | None) -> pd.DataFrame:
        if frame is None or not len(frame):
            return pd.DataFrame(columns=list(cd.CANDLE_COLUMNS))
        checked = cd.validate(frame, self.timeframe)
        return checked[checked["closed"].to_numpy(dtype=bool)].reset_index(drop=True)

    def _insert(self, db: sqlite3.Connection, rows: pd.DataFrame, now: int, origin: str) -> int:
        """Insert closed candles; a stored one is kept as it is (a differing value is counted as a conflict)."""
        if not len(rows):
            return 0
        times = rows["time"].to_numpy(dtype=np.int64)
        known = {
            int(row["time"]): tuple(float(row[c]) for c in _PRICES)
            for row in db.execute(
                f"SELECT time, open, high, low, close FROM candles WHERE {_FEED} AND time >= ? AND time <= ?",
                (*self._key, int(times[0]), int(times[-1])),
            )
        }
        conflicts = 0
        inserted = 0
        for row in rows.itertuples(index=False):
            t = int(row.time)
            values = (float(row.open), float(row.high), float(row.low), float(row.close))
            if t in known:
                conflicts += known[t] != values
                continue
            volume = None if pd.isna(row.volume) else float(row.volume)
            cursor = db.execute(
                "INSERT INTO candles (source, source_symbol, timeframe, time, open, high, low, close, volume, "
                "stored_at, origin) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (source, source_symbol, timeframe, time) DO NOTHING",
                (*self._key, t, *values, volume, int(now), origin),
            )
            inserted += cursor.rowcount
        if conflicts:
            db.execute(
                "INSERT INTO meta (source, source_symbol, timeframe, key, value) VALUES (?, ?, ?, 'conflicts', ?) "
                "ON CONFLICT (source, source_symbol, timeframe, key) DO UPDATE SET "
                "value = CAST(CAST(value AS INTEGER) + excluded.value AS TEXT)",
                (*self._key, str(conflicts)),
            )
            if not self._conflict_logged:
                self._conflict_logged = True
                log.warning("volcone store: %d candle(s) of %s/%s came again with other prices; the first stored "
                            "values are kept", conflicts, *self.feed)
        return inserted

    def _verify(self, db: sqlite3.Connection, start: int, stop: int) -> None:
        """Mark ``[start, stop)`` verified, merged with every range it overlaps or touches."""
        if stop <= start:
            return
        touching = db.execute(
            f"SELECT start, stop FROM verified WHERE {_FEED} AND start <= ? AND stop >= ?",
            (*self._key, int(stop), int(start)),
        ).fetchall()
        lo = min([int(start), *(int(r["start"]) for r in touching)])
        hi = max([int(stop), *(int(r["stop"]) for r in touching)])
        db.execute(f"DELETE FROM verified WHERE {_FEED} AND start <= ? AND stop >= ?",
                   (*self._key, int(stop), int(start)))
        db.execute("INSERT INTO verified (source, source_symbol, timeframe, start, stop) VALUES (?, ?, ?, ?, ?)",
                   (*self._key, lo, hi))

    def _runs(self, times: np.ndarray) -> list[tuple[int, int]]:
        """Runs of consecutive candles as ``[first, last + 900)``; a run continues across a calendar-closed gap."""
        runs = []
        first = int(times[0])
        for before, after in zip(times[:-1], times[1:]):
            before, after = int(before), int(after)
            if after - before != SLOT and any(not self._closed(u) for u in range(before + SLOT, after, SLOT)):
                runs.append((first, before + SLOT))
                first = after
        runs.append((first, int(times[-1]) + SLOT))
        return runs

    def add_live(self, frame: pd.DataFrame | None, now: int) -> int:
        """The live feed's M15 frame: store the closed candles newer than the last one taken (all of them on the
        first call of the process) and mark each run of them verified. Returns the candles inserted."""
        if frame is None or not len(frame):
            return 0
        if self._last_live is not None:
            closed_times = frame["time"][frame["closed"].astype(bool)]
            if not len(closed_times) or int(closed_times.max()) <= self._last_live:
                return 0  # nothing new: the frame is not validated again
        rows = self._closed_rows(frame)
        if self._last_live is not None:
            rows = rows[rows["time"] >= self._last_live].reset_index(drop=True)  # the last one seeds the run
        fresh = rows if self._last_live is None else rows[rows["time"] > self._last_live]
        if not len(fresh):
            return 0
        with self._lock:
            db = self._conn(create=True)
            assert db is not None
            db.execute("BEGIN IMMEDIATE")
            try:
                inserted = self._insert(db, fresh, now, "live")
                for start, stop in self._runs(rows["time"].to_numpy(dtype=np.int64)):
                    self._verify(db, start, stop)
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
        self._last_live = int(fresh["time"].iloc[-1])
        return inserted

    def add_history(self, frame: pd.DataFrame | None, asked: tuple[int, int], now: int) -> int:
        """The answer to ``fetch_history("M15", start, stop - 900)``: store its closed candles in ``[start, stop)``,
        then mark ``[start, min(stop, N + 900))`` verified, N being the newest closed candle stored. A full chunk
        older than every stored candle that holds none marks the source exhausted. Returns the candles inserted."""
        start, stop = int(asked[0]), int(asked[1])
        rows = self._closed_rows(frame)
        rows = rows[(rows["time"] >= start) & (rows["time"] < stop)].reset_index(drop=True)
        with self._lock:
            db = self._conn(create=True)
            assert db is not None
            db.execute("BEGIN IMMEDIATE")
            try:
                oldest = db.execute(f"SELECT MIN(time) FROM candles WHERE {_FEED}", self._key).fetchone()[0]
                inserted = self._insert(db, rows, now, "history")
                newest = db.execute(f"SELECT MAX(time) FROM candles WHERE {_FEED}", self._key).fetchone()[0]
                if newest is not None:
                    self._verify(db, start, min(stop, int(newest) + SLOT))
                full_chunk = stop - start >= CHUNK_SLOTS * SLOT
                if oldest is not None and full_chunk and stop <= int(oldest):
                    if len(rows):
                        db.execute(f"DELETE FROM meta WHERE {_FEED} AND key IN ('exhausted_before', 'exhausted_at')",
                                   self._key)
                    else:
                        for key, value in (("exhausted_before", stop), ("exhausted_at", int(now))):
                            db.execute(
                                "INSERT INTO meta (source, source_symbol, timeframe, key, value) VALUES (?, ?, ?, ?, ?) "
                                "ON CONFLICT (source, source_symbol, timeframe, key) DO UPDATE SET value = excluded.value",
                                (*self._key, key, str(value)),
                            )
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
        return inserted

    def note_call(self, now: int, asked: tuple[int, int], rows: int | None, error: str | None,
                  wait_until: int | None = None) -> None:
        """One history call: its range, what it gave (closed candles stored, or the error) and the wait after it."""
        if error not in (None, "refused", "failed", "unsupported"):
            raise ValueError(f"unknown error kind {error!r}")
        with self._lock:
            db = self._conn(create=True)
            assert db is not None
            db.execute(
                "INSERT INTO fetches (source, source_symbol, timeframe, asked_at, day, start, stop, rows, error, "
                "wait_until) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (*self._key, int(now), int(now) // DAY, int(asked[0]), int(asked[1]),
                 None if rows is None else int(rows), error, None if wait_until is None else int(wait_until)),
            )

    # --- reading --------------------------------------------------------------------------------------------------

    def _ranges(self, db: sqlite3.Connection) -> list[tuple[int, int]]:
        return [(int(r["start"]), int(r["stop"])) for r in
                db.execute(f"SELECT start, stop FROM verified WHERE {_FEED} ORDER BY start", self._key)]

    def ranges(self) -> list[tuple[int, int]]:
        """The verified ranges of this feed, oldest first."""
        with self._lock:
            db = self._conn(create=False)
            return [] if db is None else self._ranges(db)

    def run(self, at: int, *, since: int | None = None, before: int | None = None
            ) -> tuple[pd.DataFrame, int, int] | None:
        """The verified range ``[start, stop)`` holding the open time ``at``, with its candles; None when there is
        none. ``since`` / ``before`` limit the candles read (open times), never the range returned."""
        with self._lock:
            db = self._conn(create=False)
            if db is None:
                return None
            found = db.execute(
                f"SELECT start, stop FROM verified WHERE {_FEED} AND start <= ? AND stop > ?",
                (*self._key, int(at), int(at)),
            ).fetchone()
            if found is None:
                return None
            start, stop = int(found["start"]), int(found["stop"])
            lo = start if since is None else max(start, int(since))
            hi = stop if before is None else min(stop, int(before))
            rows = db.execute(
                f"SELECT time, open, high, low, close, volume FROM candles WHERE {_FEED} AND time >= ? AND time < ? "
                "ORDER BY time",
                (*self._key, lo, hi),
            ).fetchall()
        frame = pd.DataFrame([tuple(r) for r in rows], columns=["time", *_PRICES, "volume"])
        frame = frame.astype({"time": "int64", **{c: float for c in _PRICES}})
        frame["volume"] = pd.to_numeric(frame["volume"]).astype(float)
        frame["closed"] = True
        return frame, start, stop

    def newest(self) -> int | None:
        """Open time of the newest stored candle of this feed (None: none)."""
        with self._lock:
            db = self._conn(create=False)
            if db is None:
                return None
            value = db.execute(f"SELECT MAX(time) FROM candles WHERE {_FEED}", self._key).fetchone()[0]
        return None if value is None else int(value)

    def _meta(self, db: sqlite3.Connection) -> dict[str, str]:
        return {r["key"]: r["value"] for r in db.execute(f"SELECT key, value FROM meta WHERE {_FEED}", self._key)}

    def _exhausted(self, db: sqlite3.Connection, now: int) -> bool:
        at = self._meta(db).get("exhausted_at")
        return at is not None and int(now) - int(at) < EXHAUSTED_RECHECK

    def _limits(self, db: sqlite3.Connection, now: int) -> tuple[int, float | None, int | None, str | None]:
        """(calls today, seconds since the last call, the newest wait, the last call's error)."""
        calls = db.execute(f"SELECT COUNT(*) FROM fetches WHERE {_FEED} AND day = ?",
                           (*self._key, int(now) // DAY)).fetchone()[0]
        last = db.execute(f"SELECT asked_at, error FROM fetches WHERE {_FEED} ORDER BY id DESC LIMIT 1",
                          self._key).fetchone()
        wait = db.execute(f"SELECT MAX(wait_until) FROM fetches WHERE {_FEED}", self._key).fetchone()[0]
        since = None if last is None else float(now) - float(last["asked_at"])
        return int(calls), since, (None if wait is None else int(wait)), (None if last is None else last["error"])

    def _plan(self, db: sqlite3.Connection, now: int, need: Sequence[tuple[int, int]]) -> tuple[int, int] | None:
        newest = db.execute(f"SELECT MAX(time) FROM candles WHERE {_FEED}", self._key).fetchone()[0]
        if newest is None:
            return None  # an empty store: the live frame comes first
        edge = int(newest) + SLOT  # the live feed's own job beyond this
        ranges = self._ranges(db)
        parts = [part for span in need for part in _subtract((int(span[0]), min(int(span[1]), edge)), ranges)
                 if part[1] > part[0]]
        if parts:
            return _newest_chunk(max(parts, key=lambda part: part[1]))
        gaps = [(a[1], b[0]) for a, b in zip(ranges[:-1], ranges[1:]) if b[0] > a[1]]
        if gaps:
            return _newest_chunk(gaps[-1])
        if not ranges:
            return None
        oldest = ranges[0][0]
        if oldest < int(now) - TARGET_DAYS * DAY or self._exhausted(db, now):
            return None
        return oldest - CHUNK_SLOTS * SLOT, oldest

    def next_fill(self, now: int, need: Sequence[tuple[int, int]] = ()) -> tuple[int, int] | None:
        """The next range ``[start, stop)`` to ask the source for, or None (capped, too soon, waiting, nothing to do).

        Order: the newest unverified part of a ``need`` range (the forward log's due rows), the newest unverified
        stretch between two verified ranges, then the chunk before the oldest verified start (back to TARGET_DAYS,
        unless the source is exhausted). At most CHUNK_SLOTS slots, from the newer end.
        """
        with self._lock:
            db = self._conn(create=False)
            if db is None:
                return None
            calls, since, wait, _ = self._limits(db, now)
            if calls >= MAX_CALLS_PER_DAY or (since is not None and since < CALL_SPACING):
                return None
            if wait is not None and int(now) < wait:
                return None
            return self._plan(db, now, need)

    def conflicts(self) -> int:
        with self._lock:
            db = self._conn(create=False)
            return 0 if db is None else int(self._meta(db).get("conflicts", 0))

    def status(self, now: int) -> dict[str, Any]:
        """The fill's state for the page: idle, filling, capped, paused or unsupported."""
        out: dict[str, Any] = {"state": "idle", "supported": True, "calls_today": 0, "cap_per_day": MAX_CALLS_PER_DAY,
                               "exhausted": False, "wait_until": None}
        with self._lock:
            db = self._conn(create=False)
            if db is None:
                return out
            calls, _, wait, error = self._limits(db, now)
            out["calls_today"] = calls
            out["exhausted"] = self._exhausted(db, now)
            out["wait_until"] = wait if wait is not None and int(now) < wait else None
            out["supported"] = error != "unsupported"
            if not out["supported"]:
                out["state"] = "unsupported"
            elif calls >= MAX_CALLS_PER_DAY:
                out["state"] = "capped"
            elif out["wait_until"] is not None:
                out["state"] = "paused"
            elif self._plan(db, now, ()) is not None:
                out["state"] = "filling"
        return out
