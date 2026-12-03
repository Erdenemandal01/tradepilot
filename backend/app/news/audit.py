"""The news filter's audit log: every live decision the news filter touched, in its own SQLite file.

One row per candle (per feed: source, symbol, signal timeframe), written once
when the live feed decides that candle, never changed afterwards:

    signal_time (the candle's close = the decision time), side, mode, action
    (blocked | would_block | held | unavailable_allowed), code, event_id,
    event_name, revision, event_ids, window_start, window_end, checked (decision |
    dispatch), decided_at, dispatched_at (when the live feed decided it),
    origin (live | late | replay), announced, recorded_at.

After a restart the live feed's history replay reads these rows back
(``recorded``): a candle keeps what the live filter did with it, so a held or
blocked signal never turns into a sent one and a signal sent in shadow mode
never into a blocked one.

Its own file (``settings.news_audit_path``), not the journal: the journal's
schema and migration stay as they are. Opened on first use. Signals only.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable

from backend.app.core import filters as fl

SCHEMA_VERSION = 1
_TABLE = """
CREATE TABLE IF NOT EXISTS news_decisions (
    source TEXT NOT NULL, source_symbol TEXT NOT NULL, timeframe TEXT NOT NULL,
    signal_time INTEGER NOT NULL, side TEXT NOT NULL, mode TEXT NOT NULL, action TEXT NOT NULL, code TEXT NOT NULL,
    event_id TEXT, event_name TEXT, revision INTEGER, event_ids TEXT NOT NULL, window_start INTEGER, window_end INTEGER,
    checked TEXT, decided_at REAL NOT NULL, dispatched_at REAL, origin TEXT NOT NULL, announced INTEGER NOT NULL,
    recorded_at REAL NOT NULL,
    PRIMARY KEY (source, source_symbol, timeframe, signal_time)
)"""
COLUMNS = (
    "signal_time", "side", "mode", "action", "code", "event_id", "event_name", "revision", "event_ids", "window_start",
    "window_end", "checked", "decided_at", "dispatched_at", "origin", "announced", "recorded_at",
)  # fmt: skip
FEED_KEY = "source = ? AND source_symbol = ? AND timeframe = ?"


def audit_row(decision: fl.Decision, origin: str, announced: bool, recorded_at: float) -> dict[str, Any]:
    """The audit row of a decision the news filter touched."""
    hit = decision.news
    assert hit is not None
    return {
        "signal_time": int(decision.result.signal_time or 0),
        "side": str(decision.result.signal),
        "mode": hit.mode,
        "action": hit.action,
        "code": hit.code,
        "event_id": hit.event_id,
        "event_name": hit.event_name or None,
        "revision": hit.revision,
        "event_ids": list(hit.event_ids),
        "window_start": hit.window_start,
        "window_end": hit.window_end,
        "checked": hit.checked,
        "decided_at": float(hit.decided_at),
        "dispatched_at": hit.dispatch_at,
        "origin": origin,
        "announced": bool(announced),
        "recorded_at": float(recorded_at),
    }


def hit_dict(hit: fl.NewsHit | None) -> dict[str, Any] | None:
    """A NewsHit for the API (signal rows, the card)."""
    if hit is None:
        return None
    return {
        "mode": hit.mode,
        "action": hit.action,
        "code": hit.code,
        "checked": hit.checked,
        "event_id": hit.event_id,
        "event_name": hit.event_name or None,
        "revision": hit.revision,
        "event_ids": list(hit.event_ids),
        "window_start": hit.window_start,
        "window_end": hit.window_end,
        "decided_at": hit.decided_at,
        "dispatched_at": hit.dispatch_at,
    }


class NewsAudit:
    def __init__(self, path: str | Path, feed: tuple[str, str, str], clock: Callable[[], float] = time.time) -> None:
        self.path = Path(path)
        self.feed = tuple(feed)
        self._clock = clock
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = None

    def _conn(self) -> sqlite3.Connection:
        if self._db is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
            db.row_factory = sqlite3.Row
            try:
                version = int(db.execute("PRAGMA user_version").fetchone()[0])
                if version > SCHEMA_VERSION:
                    raise RuntimeError(f"the news audit file has schema {version}; this program knows up to {SCHEMA_VERSION}")
                db.execute(_TABLE)
                db.execute(
                    "CREATE INDEX IF NOT EXISTS news_decisions_recent ON news_decisions (source, source_symbol, timeframe, recorded_at)"
                )
                db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            except BaseException:
                db.close()
                raise
            self._db = db
        return self._db

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    def record(self, rows: Iterable[dict[str, Any]]) -> int:
        """Write new rows; a candle already recorded is left as it was. Returns how many were new."""
        rows = list(rows)
        if not rows:
            return 0
        names = ("source", "source_symbol", "timeframe", *COLUMNS)
        insert = (
            f"INSERT INTO news_decisions ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)}) "
            "ON CONFLICT(source, source_symbol, timeframe, signal_time) DO NOTHING"
        )
        with self._lock:
            db = self._conn()
            before = db.total_changes
            db.execute("BEGIN")
            try:
                for row in rows:
                    values = {**row, "event_ids": json.dumps(list(row.get("event_ids") or [])), "announced": int(bool(row.get("announced")))}
                    db.execute(insert, (*self.feed, *(values.get(name) for name in COLUMNS)))
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
            return db.total_changes - before

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        """The newest rows of this feed, newest first."""
        with self._lock:
            found = self._conn().execute(
                f"SELECT {', '.join(COLUMNS)} FROM news_decisions WHERE {FEED_KEY} ORDER BY signal_time DESC LIMIT ?",
                (*self.feed, max(1, min(int(limit), 500))),
            ).fetchall()
        return [_plain(row) for row in found]

    def recorded(self, since: int | None = None) -> dict[int, fl.NewsHit]:
        """What the live news filter did with each candle from ``since`` on, by the candle's close."""
        query, args = f"SELECT {', '.join(COLUMNS)} FROM news_decisions WHERE {FEED_KEY}", list(self.feed)
        if since is not None:
            query, args = query + " AND signal_time >= ?", [*args, int(since)]
        with self._lock:
            found = self._conn().execute(query, args).fetchall()
        hits = {}
        for row in found:
            plain = _plain(row)
            hits[plain["signal_time"]] = fl.NewsHit(
                mode=plain["mode"],
                action=plain["action"],
                checked=plain["checked"],
                decided_at=int(plain["decided_at"]),
                dispatch_at=plain["dispatched_at"],
                event_id=plain["event_id"],
                revision=plain["revision"],
                event_ids=tuple(plain["event_ids"]),
                window_start=plain["window_start"],
                window_end=plain["window_end"],
                event_name=plain.get("event_name") or "",
            )
        return hits


def _plain(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    try:
        ids = json.loads(data.get("event_ids") or "[]")
    except ValueError:
        ids = []
    data["event_ids"] = [str(i) for i in ids] if isinstance(ids, list) else []
    data["announced"] = bool(data.get("announced"))
    return data
