"""The forward log of «Урт хугацаа (spot өдрийн)» (data/volcone_daily.db): cones of model version 2, settled once.

A row is one cone (feed, model version, key of the frozen pre-registration, horizon, lookback, origin) written by the
running server at most 60 s after its origin close; it stores the anchor, the five terminal prices, the counts behind
them and which daily file they came from. After its horizon it is settled once from the same feed's verified candles
(core.volcone_daily.settle): scored, or unscorable with a reason. Write once, settle once, never delete: the table
enforces it (UNIQUE key, CHECKs, triggers), not only the caller. That guards against a bug or a hand-typed statement; a
dropped trigger or a replaced file is not stopped.

Series are (feed, model version, key, horizon, lookback); they are never pooled. Each series gets one frozen evaluation
the first time it passes the gate (core.volcone_daily.gate_met), on every row scored at that moment.

Version 1's log (volcone_log.py, data/cone_forecasts.db) is another file with other lookbacks; the two are never counted
together, and this class refuses to open a database that is not its own.

One connection, one lock, opened on first use. The constructor touches no file; reading never creates it (and opens it
read-only); only ``record``, ``settle``, ``give_up`` and a ``freeze`` that has something to freeze write. The service
writes only while the live feed runs and the pre-registration is frozen.

While another program has the file open and lets others only read it, SQLite opens it for reading only and says nothing.
A connection that turns out so at a write is closed again: that write fails, the next one opens the file anew.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Mapping
from urllib.request import pathname2url

from backend.app.core import volcone as v1
from backend.app.core import volcone_daily as vd

SCHEMA_VERSION = 1
APPLICATION_ID = 0x56434432  # "VCD2" in the file's header: version 1's log has the same table names
BUSY_SECONDS = 10.0  # how long a statement waits for another process's lock
DUE_ROWS = 200
GIVE_UP_REASONS = ("no_candles", "not_verified")

# The numbers are the frozen constants of core/volcone_daily.py. IS NOT NULL is spelled out: a CHECK whose expression is
# NULL passes in SQLite.
SCHEMA = f"""
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS forecasts (
  id INTEGER PRIMARY KEY,
  source TEXT NOT NULL, source_symbol TEXT NOT NULL, timeframe TEXT NOT NULL,
  model_version INTEGER NOT NULL,
  prereg_sha256 TEXT NOT NULL,                              -- the key volcone_daily_prereg.state() gives
  horizon TEXT NOT NULL, lookback TEXT NOT NULL,
  as_of INTEGER NOT NULL, end_time INTEGER NOT NULL, made_at INTEGER NOT NULL,
  anchor REAL NOT NULL,
  sessions INTEGER NOT NULL, samples INTEGER NOT NULL, separate INTEGER NOT NULL,
  first_date INTEGER NOT NULL, last_date INTEGER NOT NULL,  -- the daily rows used, days since 1970-01-01
  data_sha256 TEXT NOT NULL,                                -- the daily file
  p025 REAL NOT NULL, p16 REAL NOT NULL, p50 REAL NOT NULL, p84 REAL NOT NULL, p975 REAL NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  settled_at INTEGER,
  close_price REAL, close_time INTEGER,
  inside68 INTEGER, inside95 INTEGER,
  path_complete INTEGER, path_high REAL, path_low REAL,
  stayed68 INTEGER, stayed95 INTEGER,
  reason TEXT,
  CONSTRAINT horizon_known CHECK ((horizon = '1d' AND sessions = 1) OR (horizon = '5d' AND sessions = 5)),
  CONSTRAINT lookback_known CHECK (lookback IN ('all', '10y')),
  CONSTRAINT at_an_origin CHECK (as_of % 86400 = 14400),
  CONSTRAINT made_in_time CHECK (made_at >= as_of AND made_at <= as_of + 60),
  CONSTRAINT ends_days_later CHECK (end_time >= as_of + sessions * 86400 AND (end_time - as_of) % 86400 = 0),
  CONSTRAINT enough_history CHECK (separate >= 200 AND samples >= 1000),
  CONSTRAINT dates_usable CHECK (first_date >= 1825 AND first_date < last_date
    AND last_date <= as_of / 86400 - 2 AND last_date >= as_of / 86400 - 100),
  CONSTRAINT hashes_whole CHECK (length(prereg_sha256) = 64 AND prereg_sha256 NOT GLOB '*[^0-9a-f]*'
    AND length(data_sha256) = 64 AND data_sha256 NOT GLOB '*[^0-9a-f]*'),
  CONSTRAINT prices_in_order CHECK (anchor > 0 AND anchor < 1e9
    AND 0 < p025 AND p025 <= p16 AND p16 <= p50 AND p50 <= p84 AND p84 <= p975 AND p975 < 1e9),
  CONSTRAINT status_known CHECK (status IN ('pending', 'scored', 'unscorable')),
  CONSTRAINT pending_is_empty CHECK (status <> 'pending' OR (settled_at IS NULL AND close_price IS NULL
    AND close_time IS NULL AND inside68 IS NULL AND inside95 IS NULL AND path_complete IS NULL AND path_high IS NULL
    AND path_low IS NULL AND stayed68 IS NULL AND stayed95 IS NULL AND reason IS NULL)),
  -- the verdict is the one the row's own prices give; edges count as inside
  CONSTRAINT scored_is_whole CHECK (status <> 'scored' OR (settled_at IS NOT NULL AND close_price IS NOT NULL
    AND close_time IS NOT NULL AND path_complete IS NOT NULL AND path_high IS NOT NULL AND path_low IS NOT NULL
    AND settled_at >= end_time AND close_time >= as_of AND close_time <= end_time AND path_complete IN (0, 1)
    AND 0 < path_low AND path_low <= close_price AND close_price <= path_high AND path_high < 1e9
    AND inside68 IS (close_price >= p16 AND close_price <= p84)
    AND inside95 IS (close_price >= p025 AND close_price <= p975)
    AND stayed68 IS CASE path_complete WHEN 1 THEN (path_low >= p16 AND path_high <= p84) END
    AND stayed95 IS CASE path_complete WHEN 1 THEN (path_low >= p025 AND path_high <= p975) END
    AND reason IS CASE path_complete WHEN 0 THEN 'path_hole' END)),
  CONSTRAINT unscorable_has_reason CHECK (status <> 'unscorable' OR (settled_at IS NOT NULL AND reason IS NOT NULL
    AND settled_at >= end_time AND (reason = 'no_candles'
      OR (reason = 'not_verified' AND settled_at >= end_time + 30 * 86400))
    AND close_price IS NULL AND close_time IS NULL AND inside68 IS NULL AND inside95 IS NULL AND path_complete IS NULL
    AND path_high IS NULL AND path_low IS NULL AND stayed68 IS NULL AND stayed95 IS NULL)),
  UNIQUE (source, source_symbol, timeframe, model_version, prereg_sha256, horizon, lookback, as_of)
) STRICT;
CREATE INDEX IF NOT EXISTS forecasts_due ON forecasts (source, source_symbol, timeframe, status, end_time);
CREATE TRIGGER IF NOT EXISTS forecasts_start_pending BEFORE INSERT ON forecasts WHEN NEW.status <> 'pending'
  BEGIN SELECT RAISE(ABORT, 'a forecast is written before its outcome'); END;
-- INSERT OR REPLACE removes the old row without firing the delete trigger, so a stored key or id is refused before it
CREATE TRIGGER IF NOT EXISTS forecasts_never_replaced BEFORE INSERT ON forecasts WHEN EXISTS (
  SELECT 1 FROM forecasts WHERE id = NEW.id OR (source = NEW.source AND source_symbol = NEW.source_symbol
    AND timeframe = NEW.timeframe AND model_version = NEW.model_version AND prereg_sha256 = NEW.prereg_sha256
    AND horizon = NEW.horizon AND lookback = NEW.lookback AND as_of = NEW.as_of))
  BEGIN SELECT RAISE(ABORT, 'a stored forecast is never replaced'); END;
CREATE TRIGGER IF NOT EXISTS forecasts_never_deleted BEFORE DELETE ON forecasts
  BEGIN SELECT RAISE(ABORT, 'a forecast row is never deleted'); END;
CREATE TRIGGER IF NOT EXISTS forecasts_settled_once BEFORE UPDATE ON forecasts WHEN OLD.status <> 'pending'
  BEGIN SELECT RAISE(ABORT, 'a settled row is never changed'); END;
CREATE TRIGGER IF NOT EXISTS forecasts_forecast_kept BEFORE UPDATE OF
  source, source_symbol, timeframe, model_version, prereg_sha256, horizon, lookback, as_of, end_time, made_at, anchor,
  sessions, samples, separate, first_date, last_date, data_sha256, p025, p16, p50, p84, p975 ON forecasts
  BEGIN SELECT RAISE(ABORT, 'a forecast is never changed'); END;
CREATE TRIGGER IF NOT EXISTS forecasts_id_kept BEFORE UPDATE ON forecasts WHEN NEW.id IS NOT OLD.id
  BEGIN SELECT RAISE(ABORT, 'a row keeps its id'); END;

CREATE TABLE IF NOT EXISTS evaluations (
  source TEXT NOT NULL, source_symbol TEXT NOT NULL, timeframe TEXT NOT NULL,
  model_version INTEGER NOT NULL, prereg_sha256 TEXT NOT NULL,
  horizon TEXT NOT NULL, lookback TEXT NOT NULL,
  evaluated_at INTEGER NOT NULL, last_as_of INTEGER NOT NULL,
  n INTEGER NOT NULL, weeks INTEGER NOT NULL, inside68 INTEGER NOT NULL, inside95 INTEGER NOT NULL,
  pending INTEGER NOT NULL, unscorable INTEGER NOT NULL,
  lo68 REAL NOT NULL, hi68 REAL NOT NULL, lo95 REAL NOT NULL, hi95 REAL NOT NULL,
  verdict68 TEXT NOT NULL, verdict95 TEXT NOT NULL,
  by_year TEXT NOT NULL,                                    -- JSON: year -> n, inside68, inside95
  CONSTRAINT series_known CHECK (horizon IN ('1d', '5d') AND lookback IN ('all', '10y')),
  CONSTRAINT gate_reached CHECK (weeks >= 52 AND n >= CASE horizon WHEN '1d' THEN 300 ELSE 150 END),
  CONSTRAINT counts_in_order CHECK (0 <= inside68 AND inside68 <= inside95 AND inside95 <= n
    AND pending >= 0 AND unscorable >= 0 AND evaluated_at > last_as_of),
  CONSTRAINT intervals_in_order CHECK (0 <= lo68 AND lo68 <= hi68 AND hi68 <= 1
    AND 0 <= lo95 AND lo95 <= hi95 AND hi95 <= 1),
  CONSTRAINT verdicts_known CHECK (verdict68 IN ('ok', 'narrow', 'wide') AND verdict95 IN ('ok', 'narrow', 'wide')),
  PRIMARY KEY (source, source_symbol, timeframe, model_version, prereg_sha256, horizon, lookback)
) STRICT, WITHOUT ROWID;
CREATE TRIGGER IF NOT EXISTS evaluations_never_replaced BEFORE INSERT ON evaluations WHEN EXISTS (
  SELECT 1 FROM evaluations WHERE source = NEW.source AND source_symbol = NEW.source_symbol
    AND timeframe = NEW.timeframe AND model_version = NEW.model_version AND prereg_sha256 = NEW.prereg_sha256
    AND horizon = NEW.horizon AND lookback = NEW.lookback)
  BEGIN SELECT RAISE(ABORT, 'a stored evaluation is never replaced'); END;
CREATE TRIGGER IF NOT EXISTS evaluations_never_changed BEFORE UPDATE ON evaluations
  BEGIN SELECT RAISE(ABORT, 'an evaluation is never changed'); END;
CREATE TRIGGER IF NOT EXISTS evaluations_never_deleted BEFORE DELETE ON evaluations
  BEGIN SELECT RAISE(ABORT, 'an evaluation is never deleted'); END;
PRAGMA application_id = {APPLICATION_ID};
PRAGMA user_version = {SCHEMA_VERSION};
COMMIT;
"""

_FEED = "source = ? AND source_symbol = ? AND timeframe = ?"
_KEY_COLUMNS = ("model_version", "prereg_sha256", "horizon", "lookback", "as_of")
ROW_COLUMNS = (
    *_KEY_COLUMNS, "end_time", "made_at", "anchor", "sessions", "samples", "separate", "first_date", "last_date",
    "data_sha256", *vd.PRICE_KEYS,
)  # fmt: skip
_STORED = f"SELECT 1 FROM forecasts WHERE {_FEED} AND {' AND '.join(f'{name} = ?' for name in _KEY_COLUMNS)}"
_INSERT = (
    f"INSERT INTO forecasts (source, source_symbol, timeframe, {', '.join(ROW_COLUMNS)}) "
    f"VALUES ({', '.join('?' for _ in range(3 + len(ROW_COLUMNS)))})"
)
_EVALUATION_COLUMNS = (
    "source", "source_symbol", "timeframe", "model_version", "prereg_sha256", "horizon", "lookback", "evaluated_at",
    "last_as_of", "n", "weeks", "inside68", "inside95", "pending", "unscorable", "lo68", "hi68", "lo95", "hi95",
    "verdict68", "verdict95", "by_year",
)  # fmt: skip
_INSERT_EVALUATION = (
    f"INSERT INTO evaluations ({', '.join(_EVALUATION_COLUMNS)}) VALUES ({', '.join('?' for _ in _EVALUATION_COLUMNS)})"
)


def _flag(value: Any) -> int | None:
    return None if value is None else int(bool(value))


class ForecastLog:
    """data/volcone_daily.db seen through one feed (source, symbol) and timeframe."""

    def __init__(self, path: str | Path, feed: tuple[str, str], timeframe: str = v1.BASE_TF) -> None:
        self.path = Path(path)
        self.feed = (str(feed[0]), str(feed[1]))
        self.timeframe = str(timeframe)
        self._key = (*self.feed, self.timeframe)
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = None
        self._writable = False

    # --- the connection -----------------------------------------------------------------------------------------

    def _open(self, mode: str) -> sqlite3.Connection:
        """``mode``: "ro", "rw" (never creates the file) or "rwc"."""
        uri = f"file:{pathname2url(str(self.path.resolve()))}?mode={mode}"
        db = sqlite3.connect(uri, uri=True, check_same_thread=False, isolation_level=None, timeout=BUSY_SECONDS)
        db.row_factory = sqlite3.Row
        return db

    def _has_tables(self, db: sqlite3.Connection) -> bool:
        """False for an empty file. RuntimeError for another program's database or a newer schema."""
        db.execute("BEGIN")  # one read: another process may be creating the tables at this very moment
        try:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            mark = db.execute("PRAGMA application_id").fetchone()[0]
            tables = db.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0]
        finally:
            if db.in_transaction:
                db.execute("ROLLBACK")
        if mark != APPLICATION_ID and tables:
            raise RuntimeError(f"{self.path.name} is not the forward log of model version {vd.MODEL_VERSION}")
        if version > SCHEMA_VERSION:
            raise RuntimeError(f"{self.path.name} has schema {version}, newer than this program's {SCHEMA_VERSION}")
        return version == SCHEMA_VERSION

    def _conn(self, write: bool) -> sqlite3.Connection | None:
        """The connection; None when reading and there is no file, or nothing in it, yet."""
        if self._db is not None and (self._writable or not write):
            return self._db
        self.close()
        if write:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        elif not self.path.exists():
            return None
        db = self._open("rwc" if write else "ro")
        try:
            try:
                ready = self._has_tables(db)
            except sqlite3.OperationalError as error:
                if write or error.sqlite_errorcode != sqlite3.SQLITE_READONLY_ROLLBACK:
                    raise
                # The PC stopped in the middle of a write: only a writable connection can undo it.
                db.close()
                db = self._open("rw")
                ready = self._has_tables(db)
            if not ready and not write:
                db.close()
                return None
            if not ready:
                db.executescript(SCHEMA)
        except BaseException:
            db.close()
            raise
        self._db, self._writable = db, write
        return db

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    # --- writing ------------------------------------------------------------------------------------------------

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        """One write transaction, taken before anything is read in it; undone whole on any error."""
        with self._lock:
            db = self._conn(write=True)
            assert db is not None
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.execute("COMMIT")
            except BaseException as error:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                if getattr(error, "sqlite_errorcode", 0) & 0xFF == sqlite3.SQLITE_READONLY:
                    self.close()  # kept, it would refuse every later write of this run too
                raise

    def record(self, rows: list[dict[str, Any]]) -> int:
        """Write forecast rows (``ROW_COLUMNS``) in one transaction; a row whose key is stored already is left as it is.

        A row that breaks a rule of the table raises, and nothing of its batch is written. Returns the rows written.
        """
        if not rows:
            return 0
        written = 0
        with self._transaction() as db:
            for row in rows:
                values = [row[column] for column in ROW_COLUMNS]
                if db.execute(_STORED, (*self._key, *values[: len(_KEY_COLUMNS)])).fetchone() is None:
                    db.execute(_INSERT, (*self._key, *values))
                    written += 1
        return written

    def settle(self, row_id: int, verdict: Mapping[str, Any], at: int) -> bool:
        """Score a pending row once with ``core.volcone_daily.settle``'s verdict. False when it was not pending."""
        if verdict.get("status") != "scored":
            raise ValueError("only a scored verdict settles a row")
        with self._transaction() as db:
            cursor = db.execute(
                "UPDATE forecasts SET status = 'scored', settled_at = ?, close_price = ?, close_time = ?, inside68 = ?, "
                "inside95 = ?, path_complete = ?, path_high = ?, path_low = ?, stayed68 = ?, stayed95 = ?, reason = ? "
                f"WHERE id = ? AND status = 'pending' AND {_FEED}",
                (int(at), float(verdict["close_price"]), int(verdict["close_time"]), _flag(verdict["inside68"]),
                 _flag(verdict["inside95"]), _flag(verdict["path_complete"]), float(verdict["path_high"]),
                 float(verdict["path_low"]), _flag(verdict["stayed68"]), _flag(verdict["stayed95"]),
                 verdict.get("reason"), int(row_id), *self._key),
            )  # fmt: skip
            return cursor.rowcount == 1

    def give_up(self, row_id: int, reason: str, at: int, *, looks: int = 0) -> bool:
        """Mark a pending row unscorable, once. False when it was not pending or, for ``not_verified``, while
        ``core.volcone_daily.not_verified`` does not hold yet (``looks``: how often this run of the server has looked at
        the row, counted by the caller in memory)."""
        if reason not in GIVE_UP_REASONS:
            raise ValueError(f"unknown reason {reason!r}")
        with self._transaction() as db:
            row = db.execute(
                f"SELECT end_time FROM forecasts WHERE id = ? AND status = 'pending' AND {_FEED}", (int(row_id), *self._key)
            ).fetchone()
            if row is None or (reason == "not_verified" and not vd.not_verified(row["end_time"], at, looks)):
                return False
            db.execute(
                "UPDATE forecasts SET status = 'unscorable', reason = ?, settled_at = ? WHERE id = ?",
                (reason, int(at), int(row_id)),
            )
            return True

    # --- reading ------------------------------------------------------------------------------------------------

    def due(self, now: int, of: tuple[int, str] | None = None) -> list[sqlite3.Row]:
        """Pending rows of this feed whose horizon has ended, oldest end first, at most DUE_ROWS. ``of``: only those of
        this (model version, key), so that rows which wait for another text's rule never fill the list."""
        only, values = ("", ()) if of is None else (" AND model_version = ? AND prereg_sha256 = ?", of)
        with self._lock:
            db = self._conn(write=False)
            if db is None:
                return []
            return db.execute(
                f"SELECT * FROM forecasts WHERE {_FEED} AND status = 'pending' AND end_time <= ?{only} "
                "ORDER BY end_time, id LIMIT ?",
                (*self._key, int(now), *values, DUE_ROWS),
            ).fetchall()

    @staticmethod
    def _evaluation(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "evaluated_at": row["evaluated_at"], "last_as_of": row["last_as_of"], "n": row["n"], "weeks": row["weeks"],
            "inside68": row["inside68"], "inside95": row["inside95"], "pending": row["pending"],
            "unscorable": row["unscorable"], "interval68": [row["lo68"], row["hi68"]],
            "interval95": [row["lo95"], row["hi95"]], "verdict68": row["verdict68"], "verdict95": row["verdict95"],
            "by_year": json.loads(row["by_year"]),
        }  # fmt: skip

    def _count(
        self, db: sqlite3.Connection | None, model_version: int, prereg: str | None
    ) -> dict[str, dict[str, dict[str, Any]]]:
        """``summary`` from an open connection (None: no file yet)."""
        # The evaluations are read first: rows are never deleted, so the rows read next hold all an evaluation counted.
        evaluations, rows = [], []
        if db is not None:
            evaluations = db.execute(f"SELECT * FROM evaluations WHERE {_FEED}", self._key).fetchall()
            rows = db.execute(
                "SELECT horizon, lookback, as_of, status, inside68, inside95, path_complete, stayed68, stayed95, "
                f"model_version, prereg_sha256 FROM forecasts WHERE {_FEED}",
                self._key,
            ).fetchall()
        series = [(horizon, lookback) for horizon in vd.HORIZONS for lookback in vd.LOOKBACK_DAYS]
        grouped: dict[tuple[str, str], list[dict[str, Any]]] = {key: [] for key in series}
        others = {key: [0, 0] for key in series}
        for row in rows:
            key = (row["horizon"], row["lookback"])
            if row["model_version"] != model_version:
                others[key][0] += 1
            elif prereg is None or row["prereg_sha256"] != prereg:
                others[key][1] += 1
            else:
                grouped[key].append(dict(row))
        frozen = {
            (e["horizon"], e["lookback"]): self._evaluation(e)
            for e in evaluations
            if e["model_version"] == model_version and prereg is not None and e["prereg_sha256"] == prereg
        }
        out: dict[str, dict[str, dict[str, Any]]] = {horizon: {} for horizon in vd.HORIZONS}
        for key in series:
            counts = vd.tally(grouped[key], block="week")
            counts.update(
                gate_met=vd.gate_met(key[0], counts["n"], counts["blocks"]),
                evaluation=frozen.get(key),
                other_versions=others[key][0],
                other_prereg=others[key][1],
            )
            out[key[0]][key[1]] = counts
        return out

    def summary(self, model_version: int, prereg: str | None) -> dict[str, dict[str, dict[str, Any]]]:
        """``[horizon][lookback]``: ``core.volcone_daily.tally`` of that series by UTC weeks (``blocks``), with
        ``gate_met``, ``evaluation`` (None before the gate), ``other_versions`` and ``other_prereg``. Only this feed's
        rows of this model version and key are counted; the others only in the two ``other_*`` counts.

        The running ``interval68`` / ``interval95`` are always None: before the one evaluation the pre-registration
        allows counts only (section 6), and afterwards the evaluation has its own."""
        with self._lock:
            found = self._count(self._conn(write=False), model_version, prereg)
        for models in found.values():
            for counts in models.values():
                counts.update(interval68=None, interval95=None)
        return found

    @staticmethod
    def _to_freeze(summary: Mapping[str, Mapping[str, Mapping[str, Any]]]) -> list[tuple[str, str, Mapping[str, Any]]]:
        return [
            (horizon, lookback, counts)
            for horizon, models in summary.items()
            for lookback, counts in models.items()
            if counts["gate_met"] and counts["evaluation"] is None
        ]

    def freeze(self, model_version: int, prereg: str, at: int) -> int:
        """Write the one frozen evaluation of each series that meets the gate and has none yet. Returns how many."""
        if not self._to_freeze(self.summary(model_version, prereg)):
            return 0
        with self._transaction() as db:
            # Counted again inside the transaction: every row scored at this moment, and no second evaluation.
            todo = self._to_freeze(self._count(db, model_version, prereg))
            for horizon, lookback, counts in todo:
                (lo68, hi68), (lo95, hi95) = counts["interval68"], counts["interval95"]
                db.execute(
                    _INSERT_EVALUATION,
                    (*self._key, int(model_version), prereg, horizon, lookback, int(at), counts["last"], counts["n"],
                     counts["blocks"], counts["inside68"], counts["inside95"], counts["pending"], counts["unscorable"],
                     lo68, hi68, lo95, hi95, v1.band_verdict(vd.NOMINAL["68"], (lo68, hi68)),
                     v1.band_verdict(vd.NOMINAL["95"], (lo95, hi95)), json.dumps(counts["by_year"], sort_keys=True)),
                )  # fmt: skip
            return len(todo)
