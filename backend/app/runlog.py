"""When the server ran, and when it did not (2026-12-16, after the system audit found it ran about 28% of the time and
nothing on the page said so).

A small SQLite file beside the journal (server_runs.db, its own file: the journal is never touched). One row per start
of the live feed (`runs`: started_at, last_seen, stopped_at) and one per gap (`gaps`: start, end, kind):

- "down": no server was running. Found at start-up: from the latest sign of life of any earlier run (its newest
  heartbeat) to now. A second copy started while one runs (its port is taken, so it stops at once) finds the first
  one's fresh heartbeat and records no gap.
- "asleep": the process was alive but frozen (the laptop slept or hibernated). Found by the heartbeat thread: the wall
  clock jumped by more than GAP_SECONDS between two of its wake-ups (kept in memory, whatever the file did).

The heartbeat writes last_seen every BEAT_SECONDS, so a killed process (the usual way it stops here) still leaves its
end within a minute. A gap that could not be written is kept in memory and written with the next beat that succeeds.
Nothing is ever deleted (a row per start and per gap: a few KB a year).

GET /api/state "uptime" reads status(): worked out from the rows last read, up to now, with overlapping runs merged
(two feeds on one data folder are counted once) and the sleep subtracted once. It never waits on the file. A gap is a
system alert of the feed (server_gap, server_asleep).
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("tradepilot.runlog")

BEAT_SECONDS = 60.0
GAP_SECONDS = 180.0  # a pause longer than three beats is a gap; shorter ones are a busy or slow minute
WEEK = 7 * 86_400
GAPS_SHOWN = 5
SCHEMA = 1


class RunLog:
    """The record of runs and gaps. All methods are safe to call from several threads; status() never waits on I/O."""

    def __init__(self, path: str | Path, *, clock: Callable[[], float] = time.time, offset_hours: int = 8) -> None:
        self.path = Path(path)
        self._clock = clock
        self._offset = offset_hours * 3600
        self._lock = threading.Lock()  # the cached rows and the flags below; held only briefly
        self._io = threading.Lock()  # one writer at a time
        self._run_id: int | None = None
        self._started: float | None = None  # this run's own start
        self._last_tick: float | None = None  # the heartbeat thread's last wake-up (in memory, whatever the file did)
        self._pending: list[tuple[float, float, str]] = []  # gaps not written yet
        self._rows: tuple[list[Any], list[Any]] | None = None  # the runs and gaps as last read
        self._failed: str | None = None  # why this run is not kept
        self._write_failing = False

    @property
    def active(self) -> bool:
        return self._run_id is not None

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(str(self.path), timeout=10)
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA:
            db.close()
            raise RuntimeError(f"{self.path.name} has schema {version}, newer than this program's {SCHEMA}")
        db.execute(
            "CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY, started_at REAL NOT NULL, "
            "last_seen REAL NOT NULL, stopped_at REAL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS gaps (id INTEGER PRIMARY KEY, start REAL NOT NULL, end REAL NOT NULL, "
            "kind TEXT NOT NULL CHECK (kind IN ('down', 'asleep')))"
        )
        if version == 0:
            db.execute(f"PRAGMA user_version = {SCHEMA}")
        return db

    def open(self) -> dict[str, Any] | None:
        """Record this start. Returns the "down" gap since the latest sign of life of any earlier run, or None.
        Raises (sqlite3.Error, OSError, RuntimeError) when the file cannot be used; then fail() says so."""
        now = self._clock()
        gap = None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._io:
            with closing(self._connect()) as db:
                with db:
                    latest = db.execute("SELECT MAX(last_seen) FROM runs").fetchone()[0]
                    if latest is not None and now - latest > GAP_SECONDS:
                        gap = {"start": float(latest), "end": now, "kind": "down"}
                        db.execute("INSERT INTO gaps (start, end, kind) VALUES (?, ?, ?)", (gap["start"], now, "down"))
                    run_id = int(db.execute("INSERT INTO runs (started_at, last_seen) VALUES (?, ?)", (now, now)).lastrowid)
                rows = self._read(db)
        # Only after the commit: a start that was not written is not a run.
        with self._lock:
            self._run_id = run_id
            self._started = now
            self._last_tick = now
            self._rows = rows
            self._failed = None
        return gap

    def fail(self, reason: str) -> None:
        """The record could not be opened: the live feed runs, but this run is not kept (the page says so)."""
        with self._lock:
            self._failed = reason

    def beat(self) -> dict[str, Any] | None:
        """The heartbeat. Returns the "asleep" gap when the wall clock jumped since the thread last woke, or None.
        A failed write raises; its gap (if any) stays in memory and is written by the next beat that succeeds."""
        if self._run_id is None:
            return None
        now = self._clock()
        gap = None
        with self._lock:
            last = self._last_tick if self._last_tick is not None else now
            self._last_tick = now
            if now - last > GAP_SECONDS:
                gap = {"start": last, "end": now, "kind": "asleep"}
                self._pending.append((last, now, "asleep"))
            pending = list(self._pending)
        rows = None
        try:
            with self._io:
                with closing(self._connect()) as db:
                    with db:
                        db.executemany("INSERT INTO gaps (start, end, kind) VALUES (?, ?, ?)", pending)
                        db.execute("UPDATE runs SET last_seen = ? WHERE id = ?", (now, self._run_id))
                    with self._lock:  # written: never again, whatever the read below does
                        del self._pending[: len(pending)]
                    try:
                        rows = self._read(db)
                    except sqlite3.Error:
                        rows = None  # the rows read before stay; the next beat reads again
        except (sqlite3.Error, OSError, RuntimeError) as error:
            if not self._write_failing:
                log.warning("run log: the heartbeat could not be written (kept in memory): %s", error)
            self._write_failing = True
            return gap
        if self._write_failing:
            log.warning("run log: the heartbeat is written again")
        self._write_failing = False
        if rows is not None:
            with self._lock:
                self._rows = rows
        return gap

    def close(self) -> None:
        """A clean stop (Ctrl+C, the app's shutdown): the run's end is exact."""
        if self._run_id is None:
            return
        now = self._clock()
        with self._lock:
            # Stopped soon after a wake, before the next beat: the sleep is a gap all the same.
            if self._last_tick is not None and now - self._last_tick > GAP_SECONDS:
                self._pending.append((self._last_tick, now, "asleep"))
            pending = list(self._pending)
        try:
            with self._io, closing(self._connect()) as db, db:
                db.executemany("INSERT INTO gaps (start, end, kind) VALUES (?, ?, ?)", pending)
                db.execute("UPDATE runs SET last_seen = ?, stopped_at = ? WHERE id = ?", (now, now, self._run_id))
        except (sqlite3.Error, OSError, RuntimeError) as error:
            log.warning("run log: the stop could not be written: %s", error)
        with self._lock:
            self._run_id = None
            self._rows = None
            self._pending.clear()

    def status(self) -> dict[str, Any] | None:
        """For GET /api/state "uptime": {error} when this run is not kept, None while not running, else the rows last
        read measured up to now."""
        with self._lock:
            if self._failed is not None:
                return {"error": self._failed}
            if self._rows is None:
                return None
            runs, gaps = self._rows
            pending = list(self._pending)
            last_tick = self._last_tick
            run_id = self._run_id
            started = self._started
        return measure(runs, gaps + pending, self._clock(), run_id, last_tick, self._offset, started)

    @staticmethod
    def _read(db: sqlite3.Connection) -> tuple[list[Any], list[Any]]:
        runs = db.execute("SELECT id, started_at, last_seen FROM runs ORDER BY id").fetchall()
        gaps = db.execute("SELECT start, end, kind FROM gaps ORDER BY start").fetchall()
        return runs, gaps


def _union(spans: list[tuple[float, float]]) -> list[tuple[float, float]]:
    merged: list[tuple[float, float]] = []
    for start, end in sorted(span for span in spans if span[1] > span[0]):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _length(spans: list[tuple[float, float]], begin: float, end: float) -> float:
    return sum(max(0.0, min(b, end) - max(a, begin)) for a, b in spans)


def measure(
    runs: list[Any], gaps: list[Any], now: float, run_id: int | None, last_tick: float | None, offset: int,
    started: float | None = None,
) -> dict[str, Any]:
    """The week and today: time covered by runs (merged) minus sleep (merged, inside the runs), up to now."""
    since = float(runs[0][1]) if runs else now
    # The running run reaches now, unless its thread has not woken for a while (the laptop sleeps right now: until the
    # next beat writes the gap, the run ends at the last wake-up). A finished run ends at its last heartbeat.
    current_end = now if last_tick is None or now - last_tick <= GAP_SECONDS else last_tick
    ran = _union([(float(started), current_end if rid == run_id else float(last)) for rid, started, last in runs])
    asleep = _union([(float(start), float(end)) for start, end, kind in gaps if kind == "asleep"])
    day_start = (int(now) + offset) // 86_400 * 86_400 - offset

    def covered(wanted: float) -> dict[str, Any]:
        begin = max(wanted, since)
        total = max(0.0, now - begin)
        running = _length(ran, begin, now)
        sleeping = sum(_length(ran, max(a, begin), min(b, now)) for a, b in asleep if b > begin and a < now)
        seconds = min(max(running - sleeping, 0.0), total)
        return {
            "from": begin,
            "seconds": total,
            "ran_seconds": seconds,
            "share": seconds / total if total > 0 else None,
            # The record began after the start of this span: what came before is not known.
            "partial": since > wanted,
        }

    shown = sorted(
        ({"start": float(start), "end": float(end), "kind": kind} for start, end, kind in gaps if end > now - WEEK),
        key=lambda gap: gap["start"],
    )[-GAPS_SHOWN:]
    return {
        "since": since,
        "started_at": started if started is not None else float(runs[-1][1]) if runs else now,  # this server's start
        "week": covered(now - WEEK),
        "today": covered(day_start),
        "gaps": list(reversed(shown)),  # newest first
        "updated_at": now,
    }


def gap_words(gap: dict[str, Any], offset_hours: int) -> dict[str, str]:
    """The values of the server_gap / server_asleep alert texts: start and end in the display zone, and the length."""
    offset = offset_hours * 3600

    def clock(at: float) -> str:
        return time.strftime("%m.%d %H:%M", time.gmtime(at + offset))

    seconds = max(0, int(gap["end"] - gap["start"]))
    hours, rest = divmod(seconds, 3600)
    length = f"{hours} цаг {rest // 60} мин" if hours else f"{max(1, rest // 60)} мин"
    return {"start": clock(gap["start"]), "end": clock(gap["end"]), "length": length}
