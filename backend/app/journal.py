"""The signal journal: every sent signal with its simulated outcome, kept in SQLite across restarts.

One row per SENT signal (``core.filters``: past the H1, duplicate, stale-feed
and market-hours filters). The id is ``r<rules_version>-<side>-<signal_time>``,
the same as ``backend.scripts.compare_rules.signal_id``, and rows are written
with "insert, or leave the existing row alone": the history the feed replays
after a restart and the candles decided later never make a second row, and a
row once written keeps the levels it was written with.

Each row carries two outcomes that are never mixed:

- the simulated outcome (``core.simulate``, "Симуляц"): an entry only when the
  price touched the entry zone while the signal was valid, SL / TP from that
  fill, the order inside one M15 candle settled with its M1 candles or left
  ``uncertain`` ("Тодорхойгүй"), net R after the estimated round-trip cost
  ``settings.outcome_cost_usd`` ("тооцоолсон зардал"). These are the only
  numbers counted in the statistics;
- the old reference touch (``core.filters.outcome``): which of the feed's SL /
  TP levels, measured from the reference entry, the price touched first, with
  "SL first" on a candle that touched both. Shown as "Жишиг түвшний хүрэлт",
  never counted in any profit or loss.

Open and pending outcomes are worked out again on each newly closed M15
candle from the feed's own candles. When the simulation needs the M1 candles
of one M15 candle, only those 15 minutes are asked from the price source
(one small request), at most a few per candle, paced, with a growing wait
after a failure and a full stop after a refusal (HTTP 418 / 429). They are
kept in the database. Nothing is guessed: without them the outcome stays
``uncertain`` (``no_fine_data``) and is tried again later.

One file, one feed at a time. Every signal row, every kept M1 candle, every
M1 window and every query belongs to one feed: source + source symbol +
signal timeframe (``Feed``). A change of feed never scores old signals with
another source's candles, and the same id (``r1-BUY-<time>``) may exist once
per feed. A file of schema 1 (no feed in the keys) is migrated on first use:
a backup copy first (``<name>.v1-backup-<time>``), then one transaction
that gives the existing rows the current feed where they had none; running
it again changes nothing (``migrate``). Schema 3 adds the shadow outcomes and
a small key / value table (``meta``) the same way: a backup first
(``<name>.v2-backup-<time>``), one transaction, idempotent.

Shadow outcomes (``core.shadow``, E1 = TP 3.0 x ATR, SL 1.5 x ATR): for each
ANNOUNCED signal (origin ``live``) decided at or after the observation start,
a second simulated outcome with the variant's take-profit, worked out with the
same entry zone, validity, stop, costs and M1 settlement as the main one and
kept in ``shadow_outcomes``. The observation start is written once into
``meta`` when the tracker first runs and never moved, so earlier signals are
never back-filled; replayed and late rows never count. A shadow outcome is
never announced: no card, no notification, no email, no chart marker; it is
only read by GET /api/outcomes ("shadow").

Grades (schema 4, Phase 8): every row carries the A / B / C grade of its signal, the reason and
the digest it was graded with (``grade``, ``grade_reason``, ``digest_id``, ``graded_at`` = the decision
time used), written with the row and NEVER changed afterwards (the insert leaves an existing row
alone, and nothing updates these columns): a later digest never regrades an earlier signal. The
live feed works the grade out (``core/grade.py`` via ``news/digest.py``) when it decides the signal
and passes it here; the page, the API, the notification and the email show that same value. A
file of schema 3 is migrated the same way as before (a backup ``<name>.v3-backup-<time>`` first,
one transaction, idempotent): the existing rows become grade B with the reason ``before_phase8``
(legacy, never counted "by grade"), and the moment grades start is written once into ``meta``
(``grades.started_at``).

Email: a live row keeps whether its signal email went out (``email_status``:
``sent`` only after the SMTP server accepted it, ``failed`` with a short
reason that names no address or password, ``pending`` while on its way,
``not_configured`` without SMTP). Replayed and late rows were never emailed
by this run and keep it empty.

Threads: the live feed hands the work to one journal thread (writes); API
requests read. Every database call goes through one connection under one
lock. The file is opened on first use, never at import.

Signals only: this module reads candles and writes a local file. No orders.
"""

from __future__ import annotations

import logging
import math
import queue
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Iterable

import pandas as pd

from backend.app.core import filters as fl
from backend.app.core import shadow as shd
from backend.app.core import simulate as sim
from backend.app.core import swing as sw
from backend.app.core.signal import BUY, SELL
from backend.app.datasource.base import DataSource, DataSourceError

log = logging.getLogger("tradepilot.journal")

SCHEMA_VERSION = 4  # 2: every key carries the feed (source, symbol, signal timeframe); email status. 3: shadow outcomes. 4: grades
FINE_TIMEFRAME = "M1"
FINE_PER_UPDATE = 3  # M1 requests at most per closed M15 candle
FINE_SPACING = 1.0  # seconds between two M1 requests
FINE_RETRY_FIRST = 300.0  # seconds before a window whose M1 candles could not be read is asked again
FINE_RETRY_MAX = 6 * 3600.0
REFUSED = (418, 429)
REFUSED_WAIT = 900.0  # seconds without any M1 request after a refusal that named no wait
# Outcomes worked out again on each closed candle. An uncertain outcome is tried again only for
# reasons that more data can settle; a tie inside one M1 candle or M1 candles that do not add up
# to the M15 candle stay as they are.
RETRY_REASONS = (sim.NO_FINE_DATA, sim.FINE_INCOMPLETE, sim.MISSING_CANDLES)
UNSETTLED = (None, sim.PENDING_ENTRY, sim.OPEN)
COST_LABEL = "тооцоолсон зардал"
COST_TOLERANCE = 1e-9  # USD: a row priced within this of the setting counts as priced at it
REFERENCE_LABEL = "Жишиг түвшний хүрэлт"

ORIGIN_LIVE = "live"  # decided on a candle that closed while this server ran, and announced
ORIGIN_LATE = "late"  # decided while this server ran but already expired when decided (not announced)
ORIGIN_REPLAY = "replay"  # found by the history replay after a (re)start; it may or may not have been announced
# The rows whose signal this server announced (page, browser notification, email): «Зөвхөн зарласан».
# A late row was decided after its validity had run out and was never announced.
ANNOUNCED = (ORIGIN_LIVE,)
ORIGIN_FILTERS: dict[str, tuple[str, ...] | None] = {"announced": ANNOUNCED, "all": None}

EMAIL_SENT = "sent"
EMAIL_FAILED = "failed"
EMAIL_PENDING = "pending"
EMAIL_NOT_CONFIGURED = "not_configured"
EMAIL_STATUSES = (EMAIL_SENT, EMAIL_FAILED, EMAIL_PENDING, EMAIL_NOT_CONFIGURED)
EMAIL_WAITING_KEPT = 200  # email results waiting for their row (the row is written on the journal thread)

SIGNAL_COLUMNS = (
    "id", "rules_version", "side", "signal_time", "candle_time", "decided_at", "origin", "source",
    "source_symbol", "timeframe", "entry", "zone_low", "zone_high", "expires_at", "sl", "tp",
    "sl_distance", "tp_distance", "atr", "score", "h1_score", "run", "leg_id", "f1", "f2",
)  # fmt: skip
OUTCOME_COLUMNS = (
    "state", "fill_price", "fill_time", "stop_loss", "take_profit", "exit_price", "exit_time",
    "exit_reason", "gross_r", "net_r", "costs", "resolved_by", "uncertain_reason", "uncertain_time",
)  # fmt: skip
EXTRA_COLUMNS = ("cost_usd", "outcome_at", "ref_kind", "ref_time")
EMAIL_COLUMNS = ("email_status", "email_reason", "email_at")
GRADE_COLUMNS = ("grade", "grade_reason", "digest_id", "graded_at")
LEGACY_GRADE = ("B", "before_phase8")  # rows journaled before Phase 8 (core/grade.LEGACY_REASON)
GRADES_KEY = "grades.started_at"  # meta key: when this file started keeping grades (UTC seconds)
FEED_KEY = "source = ? AND source_symbol = ? AND timeframe = ?"
FINE_KEY = "source = ? AND source_symbol = ? AND feed_timeframe = ?"


@dataclass(frozen=True)
class Feed:
    """What a journal row belongs to: the price source, its symbol and the signal timeframe."""

    source: str
    symbol: str
    timeframe: str

    def key(self) -> tuple[str, str, str]:
        return (self.source, self.symbol, self.timeframe)

_SIGNALS_TABLE = """
CREATE TABLE {name} (
    source TEXT NOT NULL, source_symbol TEXT NOT NULL, timeframe TEXT NOT NULL, id TEXT NOT NULL,
    rules_version INTEGER NOT NULL, side TEXT NOT NULL, signal_time INTEGER NOT NULL,
    candle_time INTEGER, decided_at REAL, origin TEXT,
    entry REAL NOT NULL, zone_low REAL NOT NULL, zone_high REAL NOT NULL, expires_at INTEGER NOT NULL,
    sl REAL NOT NULL, tp REAL NOT NULL, sl_distance REAL NOT NULL, tp_distance REAL NOT NULL,
    atr REAL, score INTEGER, h1_score INTEGER, run INTEGER, leg_id TEXT, f1 INTEGER, f2 INTEGER,
    state TEXT, fill_price REAL, fill_time INTEGER, stop_loss REAL, take_profit REAL, exit_price REAL,
    exit_time INTEGER, exit_reason TEXT, gross_r REAL, net_r REAL, costs REAL, resolved_by TEXT,
    uncertain_reason TEXT, uncertain_time INTEGER,
    cost_usd REAL, outcome_at REAL, ref_kind TEXT, ref_time INTEGER,
    email_status TEXT, email_reason TEXT, email_at REAL,
    grade TEXT, grade_reason TEXT, digest_id TEXT, graded_at REAL,
    PRIMARY KEY (source, source_symbol, timeframe, id)
)"""
_FINE_TABLE = """
CREATE TABLE {name} (
    source TEXT NOT NULL, source_symbol TEXT NOT NULL, feed_timeframe TEXT NOT NULL,
    time INTEGER NOT NULL, open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL,
    close REAL NOT NULL, volume REAL,
    PRIMARY KEY (source, source_symbol, feed_timeframe, time)
)"""
_WINDOWS_TABLE = """
CREATE TABLE {name} (
    source TEXT NOT NULL, source_symbol TEXT NOT NULL, feed_timeframe TEXT NOT NULL,
    start INTEGER NOT NULL, tries INTEGER NOT NULL, next_try REAL NOT NULL, last_error TEXT,
    PRIMARY KEY (source, source_symbol, feed_timeframe, start)
)"""
_INDEX = "CREATE INDEX IF NOT EXISTS signals_feed_time ON signals (source, source_symbol, timeframe, signal_time)"
# Schema 3: one simulated outcome per (feed, signal id, shadow variant); the variant's TP distance as used.
_SHADOW_TABLE = """
CREATE TABLE shadow_outcomes (
    source TEXT NOT NULL, source_symbol TEXT NOT NULL, timeframe TEXT NOT NULL, id TEXT NOT NULL,
    variant TEXT NOT NULL, tp_distance REAL NOT NULL,
    state TEXT, fill_price REAL, fill_time INTEGER, stop_loss REAL, take_profit REAL, exit_price REAL,
    exit_time INTEGER, exit_reason TEXT, gross_r REAL, net_r REAL, costs REAL, resolved_by TEXT,
    uncertain_reason TEXT, uncertain_time INTEGER, cost_usd REAL, outcome_at REAL,
    PRIMARY KEY (source, source_symbol, timeframe, id, variant)
)"""
_META_TABLE = "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
_V3_STEPS: list[tuple[str, tuple[Any, ...]]] = [(_SHADOW_TABLE, ()), (_META_TABLE, ())]
# Schema 4: the grade columns (a file of schema 1 gets them with the rebuilt table instead).
_V4_COLUMNS: list[tuple[str, tuple[Any, ...]]] = [
    (f"ALTER TABLE signals ADD COLUMN {name} {kind}", ())
    for name, kind in (("grade", "TEXT"), ("grade_reason", "TEXT"), ("digest_id", "TEXT"), ("graded_at", "REAL"))
]


def _v4_fill(now: float) -> list[tuple[str, tuple[Any, ...]]]:
    """Rows without a grade are legacy B ``before_phase8``; the start of grading is written once."""
    return [
        ("UPDATE signals SET grade = ?, grade_reason = ? WHERE grade IS NULL", LEGACY_GRADE),
        ("INSERT OR IGNORE INTO meta (key, value) VALUES (?, ?)", (GRADES_KEY, repr(float(now)))),
    ]


SHADOW_KEY = "shadow.{name}.started_at"  # meta key of a shadow variant's observation start (UTC seconds)
# Schema 1's signal columns other than the feed's, copied as they are.
_V1_KEPT = tuple(
    name for name in (*SIGNAL_COLUMNS, *OUTCOME_COLUMNS, *EXTRA_COLUMNS) if name not in ("source", "source_symbol", "timeframe")
)


def backup_path(path: Path, stamp: float, version: int = 1) -> Path:
    """Where the copy made before a migration goes: ``<name>.v<version>-backup-<UTC time>``, never over another file."""
    name = time.strftime("%Y%m%d-%H%M%S", time.gmtime(stamp))
    candidate = path.with_name(f"{path.name}.v{version}-backup-{name}")
    number = 1
    while candidate.exists():
        number += 1
        candidate = path.with_name(f"{path.name}.v{version}-backup-{name}-{number}")
    return candidate


def _backup(db: sqlite3.Connection, path: Path, stamp: float, version: int) -> Path:
    copy = backup_path(path, stamp, version)
    target = sqlite3.connect(str(copy))
    try:
        db.backup(target)
    finally:
        target.close()
    log.warning("journal: schema %s found; a backup was written to %s before the migration", version, copy.name)
    return copy


def _transaction(db: sqlite3.Connection, statements: list[tuple[str, tuple[Any, ...]]]) -> None:
    db.execute("BEGIN IMMEDIATE")
    try:
        for sql, args in statements:
            db.execute(sql, args)
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise


def migrate(db: sqlite3.Connection, path: Path, feed: Feed, clock: Callable[[], float] = time.time) -> Path | None:
    """Bring the file to schema 4. Returns the backup copy made, or None when nothing had to be copied.

    Schema 1 kept no feed in its keys. Its rows get the current feed where they had none (a signal row
    of schema 1 already names its source, symbol and timeframe and keeps them); a kept M1 candle that
    names another source keeps that source with an unknown symbol (''), so this feed never uses it.
    Schema 3 adds the shadow outcomes and the meta table (empty). Schema 4 adds the grade columns:
    existing rows become legacy B ``before_phase8`` and ``grades.started_at`` is written once. The copy
    is made first (SQLite's backup: a consistent copy); the whole change, 1, 2 or 3 to 4, is one
    transaction, so a failure leaves the file as it was. A file at schema 4 is left alone; a newer one
    is refused.
    """
    version = int(db.execute("PRAGMA user_version").fetchone()[0])
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if version > SCHEMA_VERSION:
        raise RuntimeError(f"the journal file has schema {version}; this program knows up to {SCHEMA_VERSION}")
    if version == SCHEMA_VERSION:
        return None
    if not tables:  # a new, empty file
        _transaction(
            db,
            [
                (_SIGNALS_TABLE.format(name="signals"), ()),
                (_FINE_TABLE.format(name="fine_candles"), ()),
                (_WINDOWS_TABLE.format(name="fine_windows"), ()),
                (_INDEX, ()),
                *_V3_STEPS,
                *_v4_fill(clock()),
                (f"PRAGMA user_version = {SCHEMA_VERSION}", ()),
            ],
        )
        return None
    copy = _backup(db, path, clock(), max(version, 1))
    if version == 3:
        _transaction(db, [*_V4_COLUMNS, *_v4_fill(clock()), (f"PRAGMA user_version = {SCHEMA_VERSION}", ())])
        return copy
    if version == 2:
        _transaction(db, [*_V3_STEPS, *_V4_COLUMNS, *_v4_fill(clock()), (f"PRAGMA user_version = {SCHEMA_VERSION}", ())])
        return copy
    src, sym, tf = feed.key()
    kept = ", ".join(_V1_KEPT)
    steps: list[tuple[str, tuple[Any, ...]]] = [(_SIGNALS_TABLE.format(name="signals_v2"), ())]
    if "signals" in tables:
        steps += [
            (
                f"INSERT INTO signals_v2 (source, source_symbol, timeframe, {kept}) "
                f"SELECT COALESCE(source, ?), COALESCE(source_symbol, ?), COALESCE(timeframe, ?), {kept} FROM signals",
                (src, sym, tf),
            ),
            ("DROP TABLE signals", ()),
        ]
    steps += [("ALTER TABLE signals_v2 RENAME TO signals", ()), (_FINE_TABLE.format(name="fine_v2"), ())]
    if "fine_candles" in tables:
        steps += [
            (
                "INSERT INTO fine_v2 (source, source_symbol, feed_timeframe, time, open, high, low, close, volume) "
                "SELECT COALESCE(source, ?), CASE WHEN COALESCE(source, ?) = ? THEN ? ELSE '' END, ?, "
                "time, open, high, low, close, volume FROM fine_candles",
                (src, src, src, sym, tf),
            ),
            ("DROP TABLE fine_candles", ()),
        ]
    steps += [("ALTER TABLE fine_v2 RENAME TO fine_candles", ()), (_WINDOWS_TABLE.format(name="windows_v2"), ())]
    if "fine_windows" in tables:
        steps += [
            (
                "INSERT INTO windows_v2 (source, source_symbol, feed_timeframe, start, tries, next_try, last_error) "
                "SELECT ?, ?, ?, start, tries, next_try, last_error FROM fine_windows",
                (src, sym, tf),
            ),
            ("DROP TABLE fine_windows", ()),
        ]
    steps += [
        ("ALTER TABLE windows_v2 RENAME TO fine_windows", ()),
        ("DROP INDEX IF EXISTS signals_time", ()),
        (_INDEX, ()),
        *_V3_STEPS,
        *_v4_fill(clock()),
        (f"PRAGMA user_version = {SCHEMA_VERSION}", ()),
    ]
    _transaction(db, steps)
    return copy



def signal_id(rules_version: int, side: str, signal_time: int) -> str:
    """The same id as ``compare_rules.signal_id``: ``r<rules_version>-<side>-<signal_time>``."""
    return f"r{int(rules_version)}-{side}-{int(signal_time)}"


def short_reason(reason: str | None) -> str | None:
    """A failure reason fit to keep and show: its leading run of letters, digits, ``_`` and ``.``, at most 60.

    It is the kind of failure (an exception's class name, ``timeout``), never a server's reply,
    which can quote addresses."""
    if reason is None:
        return None
    match = re.match(r"[A-Za-z0-9_.]+", str(reason))  # the leading name only: what follows may quote an address
    return match.group(0)[:60] if match else "unknown"


def _finite(value: Any) -> float | None:
    if value is None:
        return None
    number = float(value)
    return number if math.isfinite(number) else None


class Journal:
    """The SQLite file, seen through one feed. Thread-safe: one connection, one lock; opened on first use.

    ``feed`` may be given later with ``bind`` (the tracker binds its own source's feed). A journal
    without a feed refuses to open: every row and every query belongs to one feed.
    """

    def __init__(self, path: str | Path, feed: Feed | None = None) -> None:
        self.path = Path(path)
        self.feed = feed
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = None
        self.backup: Path | None = None  # the copy the migration made when the file was opened, if any

    def bind(self, feed: Feed) -> None:
        with self._lock:
            if self.feed is None:
                self.feed = feed
            elif self.feed != feed:
                raise ValueError(f"the journal belongs to {self.feed}, not to {feed}")

    def _key(self) -> tuple[str, str, str]:
        if self.feed is None:
            raise RuntimeError("the journal has no feed (source, symbol, signal timeframe)")
        return self.feed.key()

    def _conn(self) -> sqlite3.Connection:
        if self._db is None:
            key = self._key()
            self.path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
            db.row_factory = sqlite3.Row
            try:
                self.backup = migrate(db, self.path, Feed(*key))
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

    # --- signals --------------------------------------------------------------------------

    def record(self, rows: Iterable[dict[str, Any]]) -> int:
        """Write new signal rows; a row whose id is there already is left exactly as it is. Returns how many were new.

        A row the history replay found (origin ``replay``) is written only when no row of the same
        rules version and side was still valid at its time (``filters.decide``'s DUPLICATE test
        against what was really recorded). The replay after a restart starts without the signal
        sent before its first candle, so it can call "sent" a candle the running feed had blocked
        as DUPLICATE; the journal holds what was sent, and such a candle gets no row.
        """
        rows = sorted(rows, key=lambda row: int(row["signal_time"]))
        if not rows:
            return 0
        columns = (*SIGNAL_COLUMNS, *EMAIL_COLUMNS, *GRADE_COLUMNS)
        names = ", ".join(columns)
        marks = ", ".join(f":{name}" for name in columns)
        insert = (
            f"INSERT INTO signals ({names}) VALUES ({marks}) "
            "ON CONFLICT(source, source_symbol, timeframe, id) DO NOTHING"
        )
        blocking = (
            f"SELECT 1 FROM signals WHERE {FEED_KEY} AND rules_version = ? AND side = ? AND signal_time < ? "
            "AND expires_at > ? AND id != ? LIMIT 1"
        )
        with self._lock:
            key = self._key()
            db = self._conn()
            before = db.total_changes
            db.execute("BEGIN")
            try:
                for row in rows:
                    if row.get("origin") == ORIGIN_REPLAY:
                        at = int(row["signal_time"])
                        args = (*key, int(row["rules_version"]), row["side"], at, at, row["id"])
                        if db.execute(blocking, args).fetchone() is not None:
                            continue  # a DUPLICATE when it closed: never sent
                    values = {name: row.get(name) for name in columns}
                    # The row belongs to this journal's feed, whatever it says.
                    values.update(source=key[0], source_symbol=key[1], timeframe=key[2])
                    db.execute(insert, values)
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
            return db.total_changes - before

    def save_outcome(self, row_id: str, result: sim.SimResult, cost_usd: float, at: float) -> None:
        data = result.to_dict()
        values = {name: data.get(name) for name in OUTCOME_COLUMNS}
        values.update(cost_usd=cost_usd, outcome_at=at, id=row_id)
        sets = ", ".join(f"{name} = :{name}" for name in (*OUTCOME_COLUMNS, "cost_usd", "outcome_at"))
        with self._lock:
            src, sym, tf = self._key()
            values.update(feed_source=src, feed_symbol=sym, feed_timeframe=tf)
            self._conn().execute(
                f"UPDATE signals SET {sets} WHERE source = :feed_source AND source_symbol = :feed_symbol "
                "AND timeframe = :feed_timeframe AND id = :id",
                values,
            )

    def save_reference(self, row_id: str, kind: str, at: int) -> None:
        with self._lock:
            self._conn().execute(
                f"UPDATE signals SET ref_kind = ?, ref_time = ? WHERE {FEED_KEY} AND id = ? AND ref_kind IS NULL",
                (kind, int(at), *self._key(), row_id),
            )

    def save_email(self, row_id: str, status: str, reason: str | None, at: float | None) -> bool:
        """Set a row's email status. False when the row is not there (yet)."""
        if status not in EMAIL_STATUSES:
            raise ValueError(f"email status must be one of {EMAIL_STATUSES}")
        with self._lock:
            cursor = self._conn().execute(
                f"UPDATE signals SET email_status = ?, email_reason = ?, email_at = ? WHERE {FEED_KEY} AND id = ?",
                (status, short_reason(reason), at, *self._key(), row_id),
            )
            return cursor.rowcount > 0

    def rows(
        self,
        start: int | None = None,
        end: int | None = None,
        side: str | None = None,
        origins: Iterable[str] | None = None,
    ) -> list[dict[str, Any]]:
        """This feed's rows with ``signal_time`` in ``[start, end)``, the side and one of ``origins``, oldest first."""
        with self._lock:
            query, args = f"SELECT * FROM signals WHERE {FEED_KEY}", list(self._key())
            if start is not None:
                query, args = query + " AND signal_time >= ?", [*args, int(start)]
            if end is not None:
                query, args = query + " AND signal_time < ?", [*args, int(end)]
            if side is not None:
                query, args = query + " AND side = ?", [*args, side]
            if origins is not None:
                kept = list(origins)
                query += f" AND origin IN ({', '.join('?' for _ in kept)})" if kept else " AND 0"
                args = [*args, *kept]
            found = self._conn().execute(query + " ORDER BY signal_time, id", args).fetchall()
        return [dict(row) for row in found]

    def grades(self, row_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
        """The stored grade of each of these rows that exists: {id: {grade, reason, digest_id, graded_at}}."""
        wanted = list(dict.fromkeys(row_ids))
        found: dict[str, dict[str, Any]] = {}
        with self._lock:
            key = self._key()
            for start in range(0, len(wanted), 400):
                chunk = wanted[start : start + 400]
                rows = self._conn().execute(
                    f"SELECT id, grade, grade_reason, digest_id, graded_at FROM signals WHERE {FEED_KEY} "
                    f"AND id IN ({', '.join('?' for _ in chunk)})",
                    (*key, *chunk),
                ).fetchall()
                for row in rows:
                    if row["grade"] is not None:
                        found[row["id"]] = {
                            "grade": row["grade"], "reason": row["grade_reason"],
                            "digest_id": row["digest_id"], "graded_at": row["graded_at"],
                        }  # fmt: skip
        return found

    def grades_started_at(self) -> float | None:
        """When this file started keeping grades (Phase 8), or None."""
        with self._lock:
            row = self._conn().execute("SELECT value FROM meta WHERE key = ?", (GRADES_KEY,)).fetchone()
        return None if row is None else float(row[0])

    def get(self, row_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn().execute(
                f"SELECT * FROM signals WHERE {FEED_KEY} AND id = ?", (*self._key(), row_id)
            ).fetchone()
        return None if row is None else dict(row)

    def unsettled(self, since: int) -> list[dict[str, Any]]:
        """Rows never worked out, and rows from ``since`` on whose outcome may still change or whose
        reference touch is not known yet."""
        marks = ", ".join("?" for _ in RETRY_REASONS)
        with self._lock:
            found = self._conn().execute(
                f"SELECT * FROM signals WHERE {FEED_KEY} AND (state IS NULL OR (signal_time >= ? AND (state IN (?, ?) "
                f"OR (state = ? AND uncertain_reason IN ({marks})) OR ref_kind IS NULL))) ORDER BY signal_time",
                (*self._key(), int(since), sim.PENDING_ENTRY, sim.OPEN, sim.UNCERTAIN, *RETRY_REASONS),
            ).fetchall()
        return [dict(row) for row in found]

    def priced_otherwise(self, cost_usd: float) -> list[dict[str, Any]]:
        """Rows worked out at another cost than ``cost_usd`` (the setting was changed since)."""
        with self._lock:
            found = self._conn().execute(
                f"SELECT * FROM signals WHERE {FEED_KEY} AND state IS NOT NULL "
                "AND (cost_usd IS NULL OR ABS(cost_usd - ?) > ?) ORDER BY signal_time",
                (*self._key(), float(cost_usd), COST_TOLERANCE),
            ).fetchall()
        return [dict(row) for row in found]

    # --- shadow outcomes (never announced) ------------------------------------------------------

    def shadow_start(self, variant: str, at: float) -> float:
        """The variant's observation start: written once (``at``) the first time, then always the stored one."""
        key = SHADOW_KEY.format(name=variant)
        with self._lock:
            db = self._conn()
            db.execute("INSERT OR IGNORE INTO meta (key, value) VALUES (?, ?)", (key, repr(float(at))))
            return float(db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()[0])

    def shadow_started_at(self, variant: str) -> float | None:
        """The variant's observation start, or None before the tracker first ran."""
        with self._lock:
            row = self._conn().execute("SELECT value FROM meta WHERE key = ?", (SHADOW_KEY.format(name=variant),)).fetchone()
        return None if row is None else float(row[0])

    def _shadow_select(self, variant: str, started_at: float, where: str = "", args: Iterable[Any] = ()) -> list[dict[str, Any]]:
        """This feed's signals a shadow variant counts, each with its shadow outcome as ``sh_<column>``
        (None when not worked out yet): announced (``ANNOUNCED``), decided at or after ``started_at``,
        with a usable ATR."""
        shadow = ", ".join(f"sh.{name} AS sh_{name}" for name in (*OUTCOME_COLUMNS, "cost_usd", "outcome_at", "tp_distance"))
        marks = ", ".join("?" for _ in ANNOUNCED)
        with self._lock:
            src, sym, tf = self._key()
            found = self._conn().execute(
                f"SELECT s.*, {shadow} FROM signals s LEFT JOIN shadow_outcomes sh ON sh.source = s.source "
                "AND sh.source_symbol = s.source_symbol AND sh.timeframe = s.timeframe AND sh.id = s.id AND sh.variant = ? "
                f"WHERE s.source = ? AND s.source_symbol = ? AND s.timeframe = ? AND s.origin IN ({marks}) "
                f"AND s.decided_at IS NOT NULL AND s.decided_at >= ? AND s.atr IS NOT NULL AND s.atr > 0 {where} "
                "ORDER BY s.signal_time, s.id",
                (variant, src, sym, tf, *ANNOUNCED, float(started_at), *args),
            ).fetchall()
        return [dict(row) for row in found]

    def shadow_rows(
        self, variant: str, start: int | None = None, end: int | None = None, side: str | None = None
    ) -> list[dict[str, Any]]:
        """The signals the variant counts with ``signal_time`` in ``[start, end)`` and the side, oldest first.
        Empty before the observation start was written."""
        started = self.shadow_started_at(variant)
        if started is None:
            return []
        where, args = "", []
        if start is not None:
            where, args = where + " AND s.signal_time >= ?", [*args, int(start)]
        if end is not None:
            where, args = where + " AND s.signal_time < ?", [*args, int(end)]
        if side is not None:
            where, args = where + " AND s.side = ?", [*args, side]
        return self._shadow_select(variant, started, where, args)

    def shadow_unsettled(self, variant: str, since: int) -> list[dict[str, Any]]:
        """Counted signals whose shadow outcome was never worked out, and those from ``since`` on whose
        shadow outcome may still change (the same retry rules as the main outcome)."""
        started = self.shadow_started_at(variant)
        if started is None:
            return []
        marks = ", ".join("?" for _ in RETRY_REASONS)
        return self._shadow_select(
            variant,
            started,
            f"AND (sh.state IS NULL OR (s.signal_time >= ? AND (sh.state IN (?, ?) "
            f"OR (sh.state = ? AND sh.uncertain_reason IN ({marks})))))",
            (int(since), sim.PENDING_ENTRY, sim.OPEN, sim.UNCERTAIN, *RETRY_REASONS),
        )

    def shadow_priced_otherwise(self, variant: str, cost_usd: float) -> list[dict[str, Any]]:
        """Counted signals whose shadow outcome was worked out at another cost than ``cost_usd``."""
        started = self.shadow_started_at(variant)
        if started is None:
            return []
        return self._shadow_select(
            variant,
            started,
            "AND sh.state IS NOT NULL AND (sh.cost_usd IS NULL OR ABS(sh.cost_usd - ?) > ?)",
            (float(cost_usd), COST_TOLERANCE),
        )

    def save_shadow(
        self, row_id: str, variant: str, tp_distance: float, result: sim.SimResult, cost_usd: float, at: float
    ) -> None:
        """Write (or replace) one signal's shadow outcome."""
        data = result.to_dict()
        columns = ("source", "source_symbol", "timeframe", "id", "variant", "tp_distance", *OUTCOME_COLUMNS, "cost_usd", "outcome_at")
        with self._lock:
            src, sym, tf = self._key()
            values = (src, sym, tf, row_id, variant, float(tp_distance), *(data.get(n) for n in OUTCOME_COLUMNS), cost_usd, at)
            self._conn().execute(
                f"INSERT OR REPLACE INTO shadow_outcomes ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
                values,
            )

    # --- M1 candles for the order inside one M15 candle -----------------------------------------

    def fine_candles(self, start: int, end: int) -> pd.DataFrame:
        with self._lock:
            found = self._conn().execute(
                f"SELECT time, open, high, low, close, volume FROM fine_candles WHERE {FINE_KEY} "
                "AND time >= ? AND time < ? ORDER BY time",
                (*self._key(), int(start), int(end)),
            ).fetchall()
        frame = pd.DataFrame([dict(row) for row in found], columns=["time", "open", "high", "low", "close", "volume"])
        frame["closed"] = True
        return frame

    def save_fine(self, frame: pd.DataFrame) -> None:
        """Keep M1 candles for this journal's feed."""
        with self._lock:
            key = self._key()
            rows = [
                (*key, int(r.time), float(r.open), float(r.high), float(r.low), float(r.close), _finite(r.volume))
                for r in frame.itertuples()
            ]
            db = self._conn()
            db.execute("BEGIN")
            try:
                db.executemany(
                    "INSERT OR REPLACE INTO fine_candles (source, source_symbol, feed_timeframe, time, open, high, low, "
                    "close, volume) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    rows,
                )
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise

    def fine_window(self, start: int) -> tuple[int, float] | None:
        with self._lock:
            row = self._conn().execute(
                f"SELECT tries, next_try FROM fine_windows WHERE {FINE_KEY} AND start = ?", (*self._key(), int(start))
            ).fetchone()
        return None if row is None else (int(row["tries"]), float(row["next_try"]))

    def fine_failed(self, start: int, tries: int, next_try: float, error: str) -> None:
        with self._lock:
            self._conn().execute(
                "INSERT OR REPLACE INTO fine_windows (source, source_symbol, feed_timeframe, start, tries, next_try, "
                "last_error) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (*self._key(), int(start), int(tries), float(next_try), error[:200]),
            )

    def fine_done(self, start: int) -> None:
        with self._lock:
            self._conn().execute(f"DELETE FROM fine_windows WHERE {FINE_KEY} AND start = ?", (*self._key(), int(start)))


@dataclass
class _FineState:
    blocked_until: float = 0.0  # after a refusal: no M1 request before this (the tracker's clock)
    unsupported: bool = False  # the source cannot read older candles at all
    last_request: float = -math.inf


class Tracker:
    """Records sent signals and keeps their outcomes up to date. Runs on the journal thread."""

    def __init__(
        self,
        journal: Journal,
        source: DataSource,
        *,
        cost_usd: float,
        timeframe: str = "M15",
        clock: Callable[[], float] = time.time,
        timer: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        fine_spacing: float = FINE_SPACING,
        shadow_variants: tuple[shd.ShadowVariant, ...] = shd.VARIANTS,
        grader: Callable[[str, float], Any] | None = None,
    ) -> None:
        if not math.isfinite(cost_usd) or cost_usd < 0:
            raise ValueError("outcome_cost_usd must be a finite, non-negative amount")
        self.journal = journal
        self._source = source
        self.cost_usd = float(cost_usd)
        self._costs = sim.Costs(spread=self.cost_usd)
        self.timeframe = timeframe
        self._clock = clock
        self._timer = timer
        self._sleep = sleep
        self._fine_spacing = fine_spacing
        self._fine = _FineState()
        self._lock = threading.Lock()  # one update at a time
        # Email results that came before their row was written (the row goes on the journal thread).
        self._email_lock = threading.Lock()
        self._email_waiting: dict[str, tuple[str, str | None, float | None]] = {}
        # Shadow variants observed on the announced signals (never announced themselves), and whether
        # their observation start is written (once, on the first update; the file keeps it).
        self.shadow_variants = tuple(shadow_variants)
        self._shadow_ready = False
        # Grades a row that came without one (the live feed always passes the grade it worked out and
        # showed; this is for other callers). None: B "disabled", as when no digest exists.
        self._grader = grader
        journal.bind(Feed(source.name, source.symbol, timeframe))

    # --- writing ---------------------------------------------------------------------------

    def grade_for(self, decision: fl.Decision, at: float) -> dict[str, Any]:
        """A grade for a row that came without one: the tracker's grader, else B ``disabled``."""
        if self._grader is not None:
            try:
                info = self._grader(str(decision.result.signal), at)
                return info.to_dict() if hasattr(info, "to_dict") else dict(info)
            except Exception as error:  # noqa: BLE001 - a grade never costs a row
                log.warning("journal: no grade for %s (%s)", decision.result.signal_time, type(error).__name__)
                return {"grade": "B", "reason": "error", "digest_id": None, "graded_at": float(at)}
        return {"grade": "B", "reason": "disabled", "digest_id": None, "graded_at": float(at)}

    def row_for(
        self, decision: fl.Decision, frame: pd.DataFrame, origin: str, decided_at: float, grade: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """The journal row of a sent decision (levels as decided; leg id and F1 / F2 as of its own time;
        the grade as fixed when it was decided)."""
        result = decision.result
        levels = result.levels
        assert decision.sent and levels is not None and result.signal_time is not None and result.expires_at is not None
        at = int(result.signal_time)
        if grade is None:  # graded at the decision: a replayed row at its close, others when decided
            grade = self.grade_for(decision, float(at) if origin == ORIGIN_REPLAY else float(decided_at))
        leg_id: str | None = None
        f1 = f2 = None
        try:
            leg_id = sw.leg_ids_as_sent(frame, [at])[0]
            state = sw.swing_state(frame, at)
            f1, f2 = int(sw.agrees_f1(str(result.signal), state)), int(sw.agrees_f2(str(result.signal), state))
        except (ValueError, KeyError, IndexError) as error:  # too few candles for the swing view: left empty
            log.info("journal: no swing view for %s: %s", at, error)
        return {
            "id": signal_id(result.rules_version, str(result.signal), at),
            "rules_version": result.rules_version,
            "side": result.signal,
            "signal_time": at,
            "candle_time": result.candle_time,
            "decided_at": decided_at,
            "origin": origin,
            "source": self._source.name,
            "source_symbol": self._source.symbol,
            "timeframe": self.timeframe,
            "entry": levels.entry,
            "zone_low": levels.zone_low,
            "zone_high": levels.zone_high,
            "expires_at": result.expires_at,
            "sl": levels.stop_loss,
            "tp": levels.take_profit,
            "sl_distance": levels.sl_distance,
            "tp_distance": levels.tp_distance,
            "atr": _finite(result.indicators.get("atr")),
            "score": result.score,
            "h1_score": decision.h1_score,
            "run": decision.run,
            "leg_id": leg_id,
            "f1": f1,
            "f2": f2,
            "grade": grade["grade"],
            "grade_reason": grade["reason"],
            "digest_id": grade.get("digest_id"),
            "graded_at": grade.get("graded_at"),
        }

    def update(self, frame: pd.DataFrame, sent: list[tuple[Any, ...]], now: float) -> None:
        """Record the newly sent decisions (``(decision, origin)`` or ``(decision, origin, grade)``), then
        work the open outcomes out again. A row already in the file keeps its grade (never regraded)."""
        with self._lock:
            if not self._shadow_ready:
                # The observation start: the first time the tracker runs on this file, never moved after.
                # A signal decided before it is never given a shadow outcome (no back-filling).
                for variant in self.shadow_variants:
                    self.journal.shadow_start(variant.name, self._clock())
                self._shadow_ready = True
            if sent:
                with self._email_lock:
                    self.journal.record(
                        self.row_for(entry[0], frame, entry[1], now, entry[2] if len(entry) > 2 else None) for entry in sent
                    )
                    for row_id, (status, reason, at) in list(self._email_waiting.items()):
                        if self.journal.save_email(row_id, status, reason, at):
                            del self._email_waiting[row_id]
            self._settle(frame, now)

    def email_result(self, decision: fl.Decision, status: str, reason: str | None, at: float | None) -> None:
        """Keep a signal's email status: ``sent`` only after the mail server took it (docs/WEB.md)."""
        result = decision.result
        row_id = signal_id(result.rules_version, str(result.signal), int(result.signal_time or 0))
        with self._email_lock:
            if not self.journal.save_email(row_id, status, reason, at):
                self._email_waiting[row_id] = (status, reason, at)  # written with the row
                while len(self._email_waiting) > EMAIL_WAITING_KEPT:
                    self._email_waiting.pop(next(iter(self._email_waiting)))

    def _reprice(self) -> None:
        """Rows worked out at an earlier cost setting get the current one: net R and grade from their
        gross R (``sim.reprice``), so every number counted is at the cost the page names. Also rows
        older than the candles in memory, which are never simulated again."""
        for row in self.journal.priced_otherwise(self.cost_usd):
            self.journal.save_outcome(row["id"], priced(row, self.cost_usd), self.cost_usd, self._clock())
        for variant in self.shadow_variants:
            for row in self.journal.shadow_priced_otherwise(variant.name, self.cost_usd):
                shadow = shadow_row(row)
                self.journal.save_shadow(
                    row["id"], variant.name, row["sh_tp_distance"], priced(shadow, self.cost_usd), self.cost_usd, self._clock()
                )

    def _settle(self, frame: pd.DataFrame, now: float) -> None:
        self._reprice()
        closed = frame[frame["closed"].astype(bool)] if "closed" in frame.columns else frame
        if closed.empty:
            return
        first = int(closed["time"].iloc[0])
        budget = [FINE_PER_UPDATE]
        # A row older than the candles in memory stays as it is (once worked out).
        for row in self.journal.unsettled(first):
            if row["ref_kind"] is None and row["signal_time"] >= first:
                kind, at = fl.outcome(_reference_result(row), closed)
                if kind is not None and at is not None:
                    self.journal.save_reference(row["id"], kind, at)
            if row["state"] in UNSETTLED or (row["state"] == sim.UNCERTAIN and row["uncertain_reason"] in RETRY_REASONS):
                try:
                    result = sim.simulate(
                        _sim_signal(row), closed, self._costs, fine=self._lookup(budget), now=int(now)
                    )
                except ValueError as error:
                    log.warning("journal: outcome of %s not worked out: %s", row["id"], error)
                    continue
                if _changed(row, result) or row["cost_usd"] != self.cost_usd:
                    self.journal.save_outcome(row["id"], result, self.cost_usd, self._clock())
        self._settle_shadow(closed, now, budget)

    def _settle_shadow(self, closed: pd.DataFrame, now: float, budget: list[int]) -> None:
        """The shadow outcomes: the same simulation (zone, validity, stop, costs, M1 settlement) with the
        variant's take-profit. Written to the journal only; nothing here is announced."""
        first = int(closed["time"].iloc[0])
        for variant in self.shadow_variants:
            for row in self.journal.shadow_unsettled(variant.name, first):
                try:
                    signal = shd.shadow_signal(_sim_signal(row), float(row["atr"]), variant)
                    result = sim.simulate(signal, closed, self._costs, fine=self._lookup(budget), now=int(now))
                except ValueError as error:
                    log.warning("journal: shadow %s outcome of %s not worked out: %s", variant.name, row["id"], error)
                    continue
                result = sim.SimResult(**{**result.to_dict(), "signal_id": row["id"]})
                if _changed(shadow_row(row), result) or row["sh_cost_usd"] != self.cost_usd:
                    self.journal.save_shadow(row["id"], variant.name, signal.tp_distance, result, self.cost_usd, self._clock())

    def _lookup(self, budget: list[int]) -> sim.FineLookup:
        def fine(start: int, end: int) -> pd.DataFrame | None:
            kept = self.journal.fine_candles(start, end)
            if len(kept) == (end - start) // sim.FINE_SECONDS:
                return kept
            return self._fetch_fine(start, end, budget)

        return fine

    def _fetch_fine(self, start: int, end: int, budget: list[int]) -> pd.DataFrame | None:
        state = self._fine
        now = self._timer()
        if state.unsupported or now < state.blocked_until or budget[0] <= 0:
            return None
        window = self.journal.fine_window(start)
        wall = self._clock()
        if window is not None and wall < window[1]:
            return None  # failed before; its next try is not due yet
        wait = state.last_request + self._fine_spacing - now
        if wait > 0:
            self._sleep(wait)
        budget[0] -= 1
        state.last_request = self._timer()
        try:
            frame = self._source.fetch_range(FINE_TIMEFRAME, start, end)
        except NotImplementedError:
            state.unsupported = True
            return None
        except Exception as error:  # noqa: BLE001 - whatever went wrong, the window is tried again later
            tries = (window[0] if window else 0) + 1
            if not isinstance(error, DataSourceError):
                log.warning("journal: the M1 request failed: %s", type(error).__name__)
                error = DataSourceError(type(error).__name__)
            self.journal.fine_failed(start, tries, wall + min(FINE_RETRY_FIRST * 2 ** (tries - 1), FINE_RETRY_MAX), str(error))
            if error.status in REFUSED:
                pause = error.retry_after if error.retry_after and math.isfinite(error.retry_after) and error.retry_after > 0 else REFUSED_WAIT
                state.blocked_until = self._timer() + min(float(pause), 3600.0)
                log.warning("journal: the source refused an M1 request (HTTP %s); none for %.0f s", error.status, pause)
            return None
        closed = frame[frame["closed"].astype(bool)] if "closed" in frame.columns else frame
        closed = closed[(closed["time"] >= start) & (closed["time"] < end)]
        if len(closed) != (end - start) // sim.FINE_SECONDS:
            tries = (window[0] if window else 0) + 1
            self.journal.fine_failed(start, tries, wall + min(FINE_RETRY_FIRST * 2 ** (tries - 1), FINE_RETRY_MAX), "incomplete")
            return closed if len(closed) else None  # simulate says fine_incomplete; tried again later
        self.journal.save_fine(closed)
        self.journal.fine_done(start)
        return closed.reset_index(drop=True)


class Worker:
    """One daemon thread that runs the journal's work in order, so a slow M1 request never delays the feed.

    A daemon thread: a request that hangs never holds the server's exit up.
    """

    def __init__(self, name: str = "journal") -> None:
        self._jobs: queue.SimpleQueue = queue.SimpleQueue()
        self._thread = threading.Thread(target=self._work, name=name, daemon=True)
        self._started = False
        self._start_lock = threading.Lock()
        self.stopped = False

    def submit(self, function: Callable[..., Any], *args: Any) -> None:
        if self.stopped:
            return
        with self._start_lock:
            if not self._started:
                self._thread.start()
                self._started = True
        self._jobs.put((function, args))

    def _work(self) -> None:
        while True:
            job = self._jobs.get()
            if job is None:
                return
            function, args = job
            try:
                function(*args)
            except Exception:  # noqa: BLE001 - the journal is an extra: it must never stop
                log.exception("journal: an update failed")

    def stop(self, timeout: float = 2.0) -> None:
        self.stopped = True
        if self._started:
            self._jobs.put(None)
            self._thread.join(timeout)


# --- reading ---------------------------------------------------------------------------------


def _sim_signal(row: dict[str, Any]) -> sim.SimSignal:
    return sim.SimSignal(
        side=row["side"],
        signal_time=int(row["signal_time"]),
        entry=float(row["entry"]),
        zone_low=float(row["zone_low"]),
        zone_high=float(row["zone_high"]),
        sl_distance=float(row["sl_distance"]),
        tp_distance=float(row["tp_distance"]),
        expires_at=int(row["expires_at"]),
        signal_id=row["id"],
    )


def _reference_result(row: dict[str, Any]) -> Any:
    """What ``filters.outcome`` reads of a signal result, rebuilt from the row."""
    levels = SimpleNamespace(stop_loss=float(row["sl"]), take_profit=float(row["tp"]))
    return SimpleNamespace(levels=levels, signal_time=int(row["signal_time"]), signal=row["side"])


def _changed(row: dict[str, Any], result: sim.SimResult) -> bool:
    data = result.to_dict()
    return any(row.get(name) != data.get(name) for name in OUTCOME_COLUMNS)


def sim_result(row: dict[str, Any]) -> sim.SimResult:
    """The row's simulated outcome; a row not worked out yet counts as pending."""
    if row.get("state") is None:
        return sim.SimResult(row["id"], row["side"], int(row["signal_time"]), int(row["expires_at"]), sim.PENDING_ENTRY)
    return sim.SimResult(
        signal_id=row["id"],
        side=row["side"],
        signal_time=int(row["signal_time"]),
        expires_at=int(row["expires_at"]),
        **{name: row[name] for name in OUTCOME_COLUMNS},
    )


def priced(row: dict[str, Any], cost_usd: float) -> sim.SimResult:
    """The row's simulated outcome at ``cost_usd``: as stored when it was worked out at that cost,
    else re-priced from its gross R (a row still pending has no cost to change)."""
    result = sim_result(row)
    stored = row.get("cost_usd")
    if row.get("state") is None or (stored is not None and abs(float(stored) - float(cost_usd)) <= COST_TOLERANCE):
        return result
    return sim.reprice(result, sim.Costs(spread=float(cost_usd)), float(row["sl_distance"]))


def api_row(row: dict[str, Any], cost_usd: float | None = None) -> dict[str, Any]:
    """One row for GET /api/outcomes (docs/WEB.md), at ``cost_usd`` when given."""
    result = sim_result(row) if cost_usd is None else priced(row, cost_usd)
    outcome = {name: getattr(result, name) for name in OUTCOME_COLUMNS}
    outcome["costs"] = result.costs if row.get("state") is not None else None
    outcome["updated_at"] = row.get("outcome_at")
    return {
        "id": row["id"],
        "rules_version": row["rules_version"],
        "side": row["side"],
        "signal_time": row["signal_time"],
        "candle_time": row["candle_time"],
        "decided_at": row["decided_at"],
        "origin": row["origin"],
        "source": row["source"],
        # The instrument of the row's feed (additive, 2026-12-04): the page never draws a row on another symbol's chart.
        "source_symbol": row.get("source_symbol"),
        "entry": row["entry"],
        "zone_low": row["zone_low"],
        "zone_high": row["zone_high"],
        "expires_at": row["expires_at"],
        "sl": row["sl"],
        "tp": row["tp"],
        "sl_distance": row["sl_distance"],
        "tp_distance": row["tp_distance"],
        "atr": row["atr"],
        "score": row["score"],
        "h1_score": row["h1_score"],
        "leg_id": row["leg_id"],
        "swing": {
            "f1": None if row["f1"] is None else bool(row["f1"]),
            "f2": None if row["f2"] is None else bool(row["f2"]),
            "experimental": True,
        },
        "outcome": outcome,
        # The grade fixed when the signal was decided (Phase 8); "before_phase8": a legacy row.
        "grade": row.get("grade"),
        "grade_reason": row.get("grade_reason"),
        "digest_id": row.get("digest_id"),
        "graded_at": row.get("graded_at"),
        # Whether the signal email went out (live rows; null for rows this server never emailed).
        "email": {"status": row.get("email_status"), "reason": row.get("email_reason"), "at": row.get("email_at")},
        "reference": {
            "label": "reference",
            "kind": row["ref_kind"],
            "time": row["ref_time"],
            "counted_in_pnl": False,
        },
    }


PERIODS = ("today", "7d", "30d", "all")
SIDES = {"all": None, BUY: BUY, SELL: SELL}


def period_window(period: str, now: float, offset_hours: int) -> tuple[int | None, int | None]:
    """``[start, end)`` of a period; ``today`` is the display day (UTC + offset_hours)."""
    if period == "all":
        return None, None
    end = int(now) + 1
    if period == "today":
        offset = int(offset_hours) * 3600
        start = (int(now) + offset) // 86400 * 86400 - offset
        return start, start + 86400
    if period == "7d":
        return end - 1 - 7 * 86400, end
    if period == "30d":
        return end - 1 - 30 * 86400, end
    raise ValueError(f"period must be one of {PERIODS}")


ALL_ORIGINS = (ORIGIN_LIVE, ORIGIN_LATE, ORIGIN_REPLAY)
PAGE_LIMIT_MAX = 200  # rows per page at most (GET /api/outcomes?limit=)
# The keyset cursor of GET /api/outcomes?before=: "<signal_time>:<id>" of the last row of the previous page.
_CURSOR = re.compile(r"([0-9]{1,12}):([A-Za-z0-9_.\-]{1,64})")  # ASCII digits only (``\d`` is any script's)


def parse_cursor(text: str) -> tuple[int, str]:
    """``(signal_time, id)`` from a ``before`` cursor ``"<signal_time>:<id>"``; ValueError for anything else."""
    match = _CURSOR.fullmatch(text) if isinstance(text, str) else None
    if match is None:
        raise ValueError("before must be '<signal_time>:<id>' as given in next_before")
    return int(match.group(1)), match.group(2)


def cursor_of(row: dict[str, Any]) -> str:
    """The cursor that names ``row``: the next page starts with the row just older than it."""
    return f"{int(row['signal_time'])}:{row['id']}"


def outcomes(
    journal: Journal,
    period: str,
    side: str,
    now: float,
    offset_hours: int,
    cost_usd: float,
    origin: str = "all",
    include_shadow: bool = True,
    limit: int | None = None,
    before: tuple[int, str] | None = None,
) -> dict[str, Any]:
    """The body of GET /api/outcomes. ``origin``: ``announced`` (the signals this server announced) or ``all``.

    ``stats`` always counts every row of the filter (period, side, origin), whatever page is asked
    for; ``stats_by_origin`` counts the period + side rows of each origin apart (``live``, ``late``,
    ``replay``), whatever ``origin`` says, so the announced signals are never blended with the rest.
    ``rows`` are newest first (``signal_time`` DESC, ``id`` DESC): all of them, or the ``limit``
    rows just older than the ``before`` cursor (``(signal_time, id)``, see ``parse_cursor``);
    ``next_before`` names the last row of a page when older rows remain, else None.

    ``shadow`` (``shadow_body``) always counts announced signals only, whatever ``origin`` says."""
    if period not in PERIODS or side not in SIDES or origin not in ORIGIN_FILTERS:
        raise ValueError("bad period, side or origin")
    if limit is not None and not 1 <= int(limit) <= PAGE_LIMIT_MAX:
        raise ValueError(f"limit must be 1 to {PAGE_LIMIT_MAX}")
    start, end = period_window(period, now, offset_hours)
    kept = ORIGIN_FILTERS[origin]
    # One read of the period + side rows (oldest first); the origin filter is applied here, exactly as
    # the SQL ``origin IN (...)`` would (a row without an origin is in no origin's bucket).
    every = journal.rows(start, end, SIDES[side], None)
    # Every number at the cost named in the body: a row worked out under an earlier setting (not yet
    # re-priced by the tracker) is re-priced here from its gross R.
    results = [priced(row, cost_usd) for row in every]
    chosen = [index for index, row in enumerate(every) if kept is None or row.get("origin") in kept]
    found = [every[index] for index in chosen]
    stats = sim.summarize([results[index] for index in chosen], start=start, end=end, side=SIDES[side])
    by_origin = {
        name: sim.summarize(
            [result for row, result in zip(every, results) if row.get("origin") == name], start=start, end=end, side=SIDES[side]
        ).to_dict()
        for name in ALL_ORIGINS
    }
    newest_first = list(reversed(found))
    if before is not None:
        at, row_id = int(before[0]), str(before[1])
        newest_first = [row for row in newest_first if (int(row["signal_time"]), row["id"]) < (at, row_id)]
    page = newest_first if limit is None else newest_first[: int(limit)]
    more = limit is not None and len(newest_first) > len(page)
    return {
        "label": "simulation",
        "cost": {"usd": cost_usd, "label": COST_LABEL},
        "period": {"name": period, "start": start, "end": end, "utc_offset_hours": int(offset_hours)},
        "side": side,
        "origin": origin,
        "origins": list(ALL_ORIGINS if kept is None else kept),  # the origins the counts and the rows include
        "feed": _feed_body(journal.feed),
        "stats": stats.to_dict(),
        "stats_by_origin": by_origin,
        "rows_total": len(found),  # every row of the filter, whatever page this is
        "rows": [api_row(row, cost_usd) for row in page],
        "next_before": cursor_of(page[-1]) if more and page else None,
        "reference_label": REFERENCE_LABEL,
        **({"shadow": shadow_body(journal, start, end, SIDES[side], cost_usd)} if include_shadow else {}),
    }


def shadow_row(row: dict[str, Any]) -> dict[str, Any]:
    """A row of ``Journal._shadow_select`` as a signal row whose outcome is the shadow one (for ``priced``)."""
    shadow = dict(row)
    for name in (*OUTCOME_COLUMNS, "cost_usd", "outcome_at"):
        shadow[name] = row.get(f"sh_{name}")
    return shadow


SHADOW_NOTE = "observed only, never announced; announced signals decided at or after started_at"


def shadow_body(
    journal: Journal,
    start: int | None,
    end: int | None,
    side: str | None,
    cost_usd: float,
    variants: tuple[shd.ShadowVariant, ...] = shd.VARIANTS,
) -> dict[str, Any]:
    """The ``shadow`` block of GET /api/outcomes: per variant, its stats and the live rule's stats on
    exactly the same signals (the announced ones decided at or after its observation start, in the
    period and side asked for). A signal whose shadow outcome is not worked out yet counts as pending."""
    body: dict[str, Any] = {}
    for variant in variants:
        found = journal.shadow_rows(variant.name, start, end, side)
        body[variant.name.lower()] = {
            "label": variant.name,
            "announced": False,
            "note": SHADOW_NOTE,
            "started_at": journal.shadow_started_at(variant.name),
            "tp_atr": variant.tp_atr,
            "sl_atr": variant.sl_atr,
            "stats": sim.summarize([priced(shadow_row(row), cost_usd) for row in found], start=start, end=end, side=side).to_dict(),
            "main_stats_same_signals": sim.summarize(
                [priced(row, cost_usd) for row in found], start=start, end=end, side=side
            ).to_dict(),
        }
    return body


def _feed_body(feed: Feed | None) -> dict[str, str] | None:
    return None if feed is None else {"source": feed.source, "symbol": feed.symbol, "timeframe": feed.timeframe}


BY_GRADE_NOTE = (
    "simulated outcomes of the announced signals by the grade fixed at their decision; grades are measured "
    "only on signals decided after grading started (Phase 8, grades_started_at); older rows are legacy B "
    "'before_phase8' and are not counted here"
)


def by_grade(journal: Journal, now: float, offset_hours: int, cost_usd: float) -> dict[str, Any]:
    """The ``by_grade`` part of GET /api/stats: announced (live) rows graded since Phase 8, per grade."""
    announced = journal.rows(None, None, None, ANNOUNCED)
    found = [r for r in announced if r.get("grade_reason") not in (None, LEGACY_GRADE[1])]
    legacy = len(announced) - len(found)
    grades: dict[str, Any] = {}
    for grade in ("A", "B", "C"):
        rows = [r for r in found if r.get("grade") == grade]
        reasons: dict[str, int] = {}
        for r in rows:
            reasons[str(r.get("grade_reason"))] = reasons.get(str(r.get("grade_reason")), 0) + 1
        grades[grade] = {
            "stats": sim.summarize([priced(r, cost_usd) for r in rows], start=None, end=None, side=None).to_dict(),
            "reasons": reasons,
        }
    return {
        "available": True,
        "label": "simulation",
        "cost": {"usd": cost_usd, "label": COST_LABEL},
        "origins": list(ANNOUNCED),
        "grades_started_at": journal.grades_started_at(),
        "note": BY_GRADE_NOTE,
        "graded_signals": len(found),
        "legacy_signals": legacy,
        "grades": grades,
    }


def live_stats(journal: Journal, now: float, offset_hours: int, cost_usd: float) -> dict[str, Any]:
    """The live part of GET /api/stats: simulated outcomes of the announced signals, all time, and by side."""
    body = outcomes(journal, "all", "all", now, offset_hours, cost_usd, origin="announced", include_shadow=False)
    by_side = {
        side: outcomes(journal, "all", side, now, offset_hours, cost_usd, origin="announced", include_shadow=False)["stats"]
        for side in (BUY, SELL)
    }
    return {
        "available": True,
        "label": body["label"],
        "cost": body["cost"],
        "origins": body["origins"],
        "feed": body["feed"],
        "stats": body["stats"],
        "by_side": by_side,
    }
