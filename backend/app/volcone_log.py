"""The forward log of «Хэлбэлзлийн хүрээ» (data/cone_forecasts.db): cones written at fixed origins, settled once.

A row is one cone (feed, model version, pre-registration hash, horizon, lookback, origin) written by the running server
at most MAX_LATE seconds after its origin close, with a fresh feed and a frozen pre-registration; it stores the market
state of the origin, the anchor and the five terminal prices. After its horizon it is settled once from the same
feed's verified candles (core.volcone.settle): scored, or unscorable with a reason. Write once, settle once, never
delete: the table enforces it (UNIQUE key, CHECK on made_at, triggers), not only the caller.

Series are (feed, model version, pre-registration, horizon, lookback, market state of the origin); they are never
pooled. Each series gets one frozen evaluation the first time it passes the gate (core.volcone.gate_met).

One connection, one lock, opened on first use. The constructor touches no file; reading never creates it (and opens
it read-only); only ``record``, ``settle``, ``note_try``, ``give_up`` and a ``freeze`` that has something to freeze
write. The service writes only while the live feed runs.
"""

from __future__ import annotations

import codecs
import hashlib
import json
import logging
import re
import sqlite3
import threading
from pathlib import Path
from typing import Any
from urllib.request import pathname2url

from backend.app.core import volcone as vc

log = logging.getLogger("tradepilot.volcone")

SCHEMA_VERSION = 1
PREREG_NAME = "2026-12-20-volcone-v1"
PREREG_FILE = PREREG_NAME + ".md"
PREREG_DIR = Path(__file__).resolve().parents[2] / "docs" / "prereg"
DUE_ROWS = 200
GIVE_UP_REASONS = ("no_candles", "no_history_call", "source_silent")

SCHEMA = """
CREATE TABLE IF NOT EXISTS forecasts (
  id INTEGER PRIMARY KEY,
  source TEXT NOT NULL, source_symbol TEXT NOT NULL, timeframe TEXT NOT NULL,
  model_version INTEGER NOT NULL,
  prereg_sha256 TEXT NOT NULL,
  horizon TEXT NOT NULL CHECK (horizon IN ('4h', '24h', '7d')),
  lookback TEXT NOT NULL CHECK (lookback IN ('3m', '1y', 'long')),
  origin_state TEXT NOT NULL CHECK (origin_state IN ('open', 'closed')),
  as_of INTEGER NOT NULL,
  end_time INTEGER NOT NULL CHECK (end_time > as_of),
  made_at INTEGER NOT NULL CHECK (made_at >= as_of AND made_at <= as_of + 60),
  anchor REAL NOT NULL,
  samples INTEGER NOT NULL, independent INTEGER NOT NULL, window_start INTEGER NOT NULL,
  p025 REAL NOT NULL, p16 REAL NOT NULL, p50 REAL NOT NULL, p84 REAL NOT NULL, p975 REAL NOT NULL,
  touches_closed INTEGER NOT NULL CHECK (touches_closed IN (0, 1)),
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'scored', 'unscorable')),
  settled_at INTEGER,
  close_price REAL, close_time INTEGER,
  inside68 INTEGER, inside95 INTEGER,
  path_complete INTEGER, path_high REAL, path_low REAL,
  stayed68 INTEGER, stayed95 INTEGER,
  reason TEXT,
  fill_tries INTEGER NOT NULL DEFAULT 0,
  first_try_at INTEGER,
  UNIQUE (source, source_symbol, timeframe, model_version, prereg_sha256, horizon, lookback, as_of)
);
CREATE INDEX IF NOT EXISTS forecasts_due ON forecasts (source, source_symbol, timeframe, status, end_time);
CREATE TRIGGER IF NOT EXISTS forecasts_never_deleted BEFORE DELETE ON forecasts
  BEGIN SELECT RAISE(ABORT, 'a forecast row is never deleted'); END;
CREATE TRIGGER IF NOT EXISTS forecasts_settled_once BEFORE UPDATE ON forecasts WHEN OLD.status <> 'pending'
  BEGIN SELECT RAISE(ABORT, 'a settled row is never changed'); END;
CREATE TRIGGER IF NOT EXISTS forecasts_forecast_kept BEFORE UPDATE OF
  source, source_symbol, timeframe, model_version, prereg_sha256, horizon, lookback, origin_state, as_of, end_time,
  made_at, anchor, samples, independent, window_start, p025, p16, p50, p84, p975, touches_closed ON forecasts
  BEGIN SELECT RAISE(ABORT, 'a forecast is never changed'); END;
CREATE TABLE IF NOT EXISTS evaluations (
  source TEXT NOT NULL, source_symbol TEXT NOT NULL, timeframe TEXT NOT NULL,
  model_version INTEGER NOT NULL, prereg_sha256 TEXT NOT NULL,
  horizon TEXT NOT NULL, lookback TEXT NOT NULL, origin_state TEXT NOT NULL,
  evaluated_at INTEGER NOT NULL, last_as_of INTEGER NOT NULL,
  n INTEGER NOT NULL, weeks INTEGER NOT NULL, inside68 INTEGER NOT NULL, inside95 INTEGER NOT NULL,
  lo68 REAL NOT NULL, hi68 REAL NOT NULL, lo95 REAL NOT NULL, hi95 REAL NOT NULL,
  verdict68 TEXT NOT NULL CHECK (verdict68 IN ('ok', 'narrow', 'wide')),
  verdict95 TEXT NOT NULL CHECK (verdict95 IN ('ok', 'narrow', 'wide')),
  hours TEXT NOT NULL,
  PRIMARY KEY (source, source_symbol, timeframe, model_version, prereg_sha256, horizon, lookback, origin_state)
) WITHOUT ROWID;
CREATE TRIGGER IF NOT EXISTS evaluations_frozen_u BEFORE UPDATE ON evaluations
  BEGIN SELECT RAISE(ABORT, 'an evaluation is never changed'); END;
CREATE TRIGGER IF NOT EXISTS evaluations_frozen_d BEFORE DELETE ON evaluations
  BEGIN SELECT RAISE(ABORT, 'an evaluation is never deleted'); END;
"""

_FEED = "source = ? AND source_symbol = ? AND timeframe = ?"
_ROW_COLUMNS = (
    "model_version", "prereg_sha256", "horizon", "lookback", "origin_state", "as_of", "end_time", "made_at", "anchor",
    "samples", "independent", "window_start", "p025", "p16", "p50", "p84", "p975", "touches_closed",
)  # fmt: skip
_INSERT = (
    f"INSERT INTO forecasts (source, source_symbol, timeframe, {', '.join(_ROW_COLUMNS)}) "
    f"VALUES ({', '.join('?' for _ in range(3 + len(_ROW_COLUMNS)))}) "
    "ON CONFLICT (source, source_symbol, timeframe, model_version, prereg_sha256, horizon, lookback, as_of) DO NOTHING"
)

# --- the pre-registration's hash -----------------------------------------------------------------------------------

_HEX = re.compile(r"[0-9a-fA-F]{64}")
_prereg_lock = threading.Lock()
_prereg_seen: dict[str, tuple[Any, tuple[str | None, str | None]]] = {}


def _stat(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_size, st.st_mtime_ns


def lf_sha256(path: str | Path) -> str:
    """SHA-256 of a file's bytes with CRLF line ends read as LF (line endings are not part of the hash)."""
    return hashlib.sha256(Path(path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _check_prereg(folder: Path) -> tuple[str | None, str | None]:
    sha_file = folder / (PREREG_NAME + ".sha256")
    try:
        raw = sha_file.read_bytes()
    except FileNotFoundError:
        return None, "no_prereg"
    except OSError:
        return None, "prereg_changed"
    try:
        bom = raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))
        text = raw.decode("utf-16") if bom else raw.decode("utf-8-sig")
    except (UnicodeError, ValueError):
        log.warning("volcone: %s is not UTF-8 or UTF-16 text; no forward rows", sha_file.name)
        return None, "prereg_changed"
    lines: dict[str, str] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and _HEX.fullmatch(parts[0]):
            name = parts[1].lstrip("*").replace("\\", "/").rsplit("/", 1)[-1]
            lines.setdefault(name, parts[0].lower())
    hashes = {}
    for name in (PREREG_FILE, PREREG_NAME + ".json"):
        try:
            hashes[name] = lf_sha256(folder / name)
        except OSError:
            return None, "prereg_changed"
        if lines.get(name) != hashes[name]:
            return None, "prereg_changed"
    return hashes[PREREG_FILE], None


def prereg_sha256(folder: str | Path | None = None) -> tuple[str | None, str | None]:
    """(the SHA-256 of the pre-registration's .md, None) when its .sha256 file names both the .md and the .json and
    both still hash to their lines (LF form); else (None, "no_prereg" | "prereg_changed"). Never raises.

    Worked out again whenever the size or modification time of the .sha256, the .md or the .json changes.
    """
    where = Path(folder) if folder is not None else PREREG_DIR
    key = tuple(_stat(where / (PREREG_NAME + ext)) for ext in (".sha256", ".md", ".json"))
    with _prereg_lock:
        seen = _prereg_seen.get(str(where))
        if seen is not None and seen[0] == key:
            return seen[1]
    result = _check_prereg(where)
    with _prereg_lock:
        _prereg_seen[str(where)] = (key, result)
    return result


# --- the log -------------------------------------------------------------------------------------------------------


def _series_keys():
    return ((h, lb, s) for h in vc.HORIZONS for lb in vc.LOOKBACK_DAYS for s in vc.STATES)


def _flag(value: Any) -> int | None:
    return None if value is None else int(bool(value))


class ForecastLog:
    """data/cone_forecasts.db seen through one feed (source, symbol) and timeframe."""

    def __init__(self, path: str | Path, feed: tuple[str, str], timeframe: str = "M15") -> None:
        self.path = Path(path)
        self.feed = (str(feed[0]), str(feed[1]))
        self.timeframe = str(timeframe)
        self._key = (*self.feed, self.timeframe)
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = None
        self._read_only = False
        self._ready = False

    def _conn(self, create: bool) -> sqlite3.Connection | None:
        if self._db is not None and create and self._read_only:
            self._db.close()
            self._db = None
        if self._db is None:
            if not self.path.exists():
                if not create:
                    return None
                self.path.parent.mkdir(parents=True, exist_ok=True)
            if create:
                db = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None, timeout=10.0)
            else:
                uri = "file:" + pathname2url(str(self.path.resolve())) + "?mode=ro"
                db = sqlite3.connect(uri, uri=True, check_same_thread=False, isolation_level=None, timeout=10.0)
            db.row_factory = sqlite3.Row
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                db.close()
                raise RuntimeError(f"{self.path.name} has schema {version}, newer than this program's {SCHEMA_VERSION}")
            self._db, self._read_only, self._ready = db, not create, version == SCHEMA_VERSION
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

    # --- writing ------------------------------------------------------------------------------------------------

    def record(self, rows: list[dict[str, Any]]) -> int:
        """Write forecast rows in one transaction; a row whose key is stored already is left as it is.

        Only the uniqueness conflict is ignored: a row that breaks a CHECK or NOT NULL rule raises, and nothing of
        its batch is written. Returns the rows written.
        """
        if not rows:
            return 0
        with self._lock:
            db = self._conn(create=True)
            assert db is not None
            written = 0
            db.execute("BEGIN IMMEDIATE")
            try:
                for row in rows:
                    values = [row[column] for column in _ROW_COLUMNS]
                    values[_ROW_COLUMNS.index("touches_closed")] = int(bool(row["touches_closed"]))
                    written += db.execute(_INSERT, (*self._key, *values)).rowcount
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
            return written

    def settle(self, row_id: int, verdict: dict[str, Any], at: int) -> bool:
        """Score a pending row once with ``core.volcone.settle``'s verdict. False when it was not pending."""
        if verdict.get("status") != "scored":
            raise ValueError("only a scored verdict settles a row")
        with self._lock:
            db = self._conn(create=True)
            assert db is not None
            cursor = db.execute(
                "UPDATE forecasts SET status = 'scored', settled_at = ?, close_price = ?, close_time = ?, inside68 = ?, "
                "inside95 = ?, path_complete = ?, path_high = ?, path_low = ?, stayed68 = ?, stayed95 = ?, reason = ? "
                f"WHERE id = ? AND status = 'pending' AND {_FEED}",
                (int(at), float(verdict["close_price"]), int(verdict["close_time"]), _flag(verdict["inside68"]),
                 _flag(verdict["inside95"]), _flag(verdict["path_complete"]), float(verdict["path_high"]),
                 float(verdict["path_low"]), _flag(verdict["stayed68"]), _flag(verdict["stayed95"]),
                 verdict.get("reason"), int(row_id), *self._key),
            )
            return cursor.rowcount == 1

    def note_try(self, row_id: int, at: int) -> None:
        """A history call made for this pending row failed: one more try, and the time of the first one."""
        with self._lock:
            db = self._conn(create=True)
            assert db is not None
            db.execute(
                "UPDATE forecasts SET fill_tries = fill_tries + 1, first_try_at = COALESCE(first_try_at, ?) "
                f"WHERE id = ? AND status = 'pending' AND {_FEED}",
                (int(at), int(row_id), *self._key),
            )

    def give_up(self, row_id: int, reason: str, at: int) -> bool:
        """Mark a pending row unscorable, once (``no_candles``, ``no_history_call``, ``source_silent``)."""
        if reason not in GIVE_UP_REASONS:
            raise ValueError(f"unknown reason {reason!r}")
        with self._lock:
            db = self._conn(create=True)
            assert db is not None
            cursor = db.execute(
                f"UPDATE forecasts SET status = 'unscorable', reason = ?, settled_at = ? "
                f"WHERE id = ? AND status = 'pending' AND {_FEED}",
                (reason, int(at), int(row_id), *self._key),
            )
            return cursor.rowcount == 1

    # --- reading ------------------------------------------------------------------------------------------------

    def due(self, now: int) -> list[sqlite3.Row]:
        """Pending rows of this feed whose horizon has ended, oldest end first, at most DUE_ROWS."""
        with self._lock:
            db = self._conn(create=False)
            if db is None:
                return []
            return db.execute(
                f"SELECT * FROM forecasts WHERE {_FEED} AND status = 'pending' AND end_time <= ? "
                "ORDER BY end_time, id LIMIT ?",
                (*self._key, int(now), DUE_ROWS),
            ).fetchall()

    def _rows(self) -> tuple[list[sqlite3.Row], list[sqlite3.Row]]:
        with self._lock:
            db = self._conn(create=False)
            if db is None:
                return [], []
            rows = db.execute(
                "SELECT horizon, lookback, origin_state, as_of, status, inside68, inside95, path_complete, stayed68, "
                f"stayed95, model_version, prereg_sha256 FROM forecasts WHERE {_FEED}",
                self._key,
            ).fetchall()
            evaluations = db.execute(f"SELECT * FROM evaluations WHERE {_FEED}", self._key).fetchall()
            return rows, evaluations

    @staticmethod
    def _evaluation(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "evaluated_at": int(row["evaluated_at"]), "last_as_of": int(row["last_as_of"]), "n": int(row["n"]),
            "weeks": int(row["weeks"]), "inside68": int(row["inside68"]), "inside95": int(row["inside95"]),
            "interval68": [float(row["lo68"]), float(row["hi68"])], "interval95": [float(row["lo95"]), float(row["hi95"])],
            "verdict68": row["verdict68"], "verdict95": row["verdict95"], "hours": json.loads(row["hours"]),
        }  # fmt: skip

    def summary(self, model_version: int, prereg: str | None) -> dict[str, dict[str, dict[str, dict[str, Any]]]]:
        """``[horizon][lookback][state]``: ``core.volcone.tally`` of that series with ``gate_met``, ``evaluation``,
        ``other_versions`` and ``other_prereg``. Only this feed's rows of this model version and pre-registration
        are counted; the others only in the two ``other_*`` counts. Market states are never added together."""
        rows, evaluations = self._rows()
        grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = {key: [] for key in _series_keys()}
        others = {key: [0, 0] for key in grouped}
        for row in rows:
            key = (row["horizon"], row["lookback"], row["origin_state"])
            if key not in grouped:
                continue
            if row["model_version"] != model_version:
                others[key][0] += 1
            elif prereg is None or row["prereg_sha256"] != prereg:
                others[key][1] += 1
            else:
                grouped[key].append(dict(row))
        frozen = {
            (e["horizon"], e["lookback"], e["origin_state"]): self._evaluation(e)
            for e in evaluations
            if e["model_version"] == model_version and prereg is not None and e["prereg_sha256"] == prereg
        }
        out: dict[str, dict[str, dict[str, dict[str, Any]]]] = {}
        for (horizon, lookback, state), series in grouped.items():
            counts = vc.tally(series, horizon=horizon)
            counts.update(
                gate_met=vc.gate_met(counts["n"], counts["weeks"]),
                evaluation=frozen.get((horizon, lookback, state)),
                other_versions=others[(horizon, lookback, state)][0],
                other_prereg=others[(horizon, lookback, state)][1],
            )
            out.setdefault(horizon, {}).setdefault(lookback, {})[state] = counts
        return out

    def freeze(self, model_version: int, prereg: str, at: int) -> int:
        """Write the one frozen evaluation of each series that meets the gate and has none yet. Returns how many."""
        summary = self.summary(model_version, prereg)
        todo = []
        for horizon, lookback, state in _series_keys():
            counts = summary[horizon][lookback][state]
            if counts["gate_met"] and counts["evaluation"] is None:
                if counts["interval68"] is None or counts["interval95"] is None:
                    continue  # cannot happen at the gate (12 weeks); never frozen without its intervals
                todo.append((horizon, lookback, state, counts))
        if not todo:
            return 0
        written = 0
        with self._lock:
            db = self._conn(create=True)
            assert db is not None
            db.execute("BEGIN IMMEDIATE")
            try:
                for horizon, lookback, state, counts in todo:
                    lo68, hi68 = counts["interval68"]
                    lo95, hi95 = counts["interval95"]
                    hours = {hour: item["n"] for hour, item in counts["by_origin_hour"].items()}
                    written += db.execute(
                        "INSERT INTO evaluations (source, source_symbol, timeframe, model_version, prereg_sha256, "
                        "horizon, lookback, origin_state, evaluated_at, last_as_of, n, weeks, inside68, inside95, "
                        "lo68, hi68, lo95, hi95, verdict68, verdict95, hours) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                        "ON CONFLICT (source, source_symbol, timeframe, model_version, prereg_sha256, horizon, "
                        "lookback, origin_state) DO NOTHING",
                        (*self._key, int(model_version), prereg, horizon, lookback, state, int(at), int(counts["last"]),
                         counts["n"], counts["weeks"], counts["inside68"], counts["inside95"], lo68, hi68, lo95, hi95,
                         vc.band_verdict(vc.NOMINAL["68"], (lo68, hi68)), vc.band_verdict(vc.NOMINAL["95"], (lo95, hi95)),
                         json.dumps(hours, sort_keys=True)),
                    ).rowcount
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
        return written
