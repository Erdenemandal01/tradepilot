"""The prediction ledger: store and service behind GET /api/ledger/latest and GET /api/ledger (docs/WEB.md).

At every closed M15 candle of the live feed this writes, once, what each model says about the price 15 min,
1 h, 4 h and 24 h ahead (the rule is core/ledger.py); after each horizon it records, once, what the same
feed's closed candle really did; it scores each model beside the climatology baseline under the reading rule
frozen in docs/prereg/<PREREG_NAME>.{md,json,sha256}. Without the frozen pre-registration it writes nothing.

Measurement only: nothing here reaches a signal, a card, an e-mail or a chart marker. The service reads the
feed through four read-only callables (its frame, its forecast block, its status word, its clock) and never
calls the feed's tick. It imports nothing of the signal path (journal, live, notify, core.signal,
core.filters). A failure is logged by the error's type only and costs only this panel.

Write-once: the three tables refuse every UPDATE and DELETE statement by trigger, the connection runs with
recursive triggers on (so a replacing insert would fire the delete trigger), inserts use
``ON CONFLICT ... DO NOTHING`` and this module holds no statement that changes or removes a row. That is
"write-once by triggers and a single writer", not tamper-proof: a dropped trigger or a replaced file is not
stopped.
"""

from __future__ import annotations

import codecs
import hashlib
import json
import logging
import math
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

import numpy as np
import pandas as pd

from backend.app.core import ledger as lg
from backend.app.datasource.base import DataSourceError

log = logging.getLogger("tradepilot.ledger")

PREREG_NAME = "2026-12-20-prediction-ledger"
PREREG_DIR = Path(__file__).resolve().parents[2] / "docs" / "prereg"
SCHEMA_VERSION = 1
CHECK_SECONDS = 5.0
STALE_SECONDS = 60.0
HISTORY_MARGIN_S = 172_800
HISTORY_RETRY_S = (60, 900)  # after a failed history load: 60 s, doubling, at most 900 s
REFUSED = (418, 429)
REFUSED_WAIT_S = 900
DIRECT_ASKS_PER_CHECK = 5
DIRECT_RETRY_S = 3600
DIRECT_SPAN_CANDLES = 8
OVERDUE_S = 604_800
PENDING_LIMIT = 500
SUMMARY_SPACING_S = 30
MEMORY_S = 92 * 86_400  # the candle memory keeps the closed candles of the last 92 days

# The writer's states and reasons (docs/WEB.md).
WRITING, WAITING, OFF = "writing", "waiting", "off"
NOT_RUNNING = "not_running"
NO_PREREG, PREREG_MISMATCH, PREREG_CHANGED = "no_prereg", "prereg_mismatch", "prereg_changed"
HISTORY_LOADING, HISTORY_FAILED, HISTORY_UNSUPPORTED = "history_loading", "history_failed", "history_unsupported"
FEED_NOT_OK, NO_CANDLES, NEWER_SCHEMA = "feed_not_ok", "no_candles", "newer_schema"
OFF_REASONS = {NOT_RUNNING, NO_PREREG, PREREG_MISMATCH, PREREG_CHANGED, HISTORY_UNSUPPORTED, NEWER_SCHEMA}
LATE, MARKET_CLOSED, WAITING_FIRST_CLOSE = "late", "market_closed", "waiting_first_close"

# Why a due case is unscorable (a positive finding, never a transient failure).
NO_CANDLE, OUT_OF_REACH, INCONSISTENT_CASE = "no_candle", "out_of_reach", "inconsistent_case"
VIA_FEED, VIA_HISTORY = "feed", "history"

SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS predictions (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL, source_symbol TEXT NOT NULL, timeframe TEXT NOT NULL,
    rule TEXT NOT NULL,
    model TEXT NOT NULL, model_version TEXT NOT NULL,
    horizon_s INTEGER NOT NULL CHECK (horizon_s IN (900, 3600, 14400, 86400)),
    origin_time INTEGER NOT NULL,
    target_time INTEGER NOT NULL,
    written_at REAL NOT NULL,            -- the feed's clock, read just before the write
    written_wall REAL NOT NULL,          -- the PC's clock at the same moment; audit only
    ref_price REAL NOT NULL CHECK (ref_price > 0),
    dead_zone REAL NOT NULL CHECK (dead_zone > 0),
    p_up REAL, p_neutral REAL, p_down REAL,
    q025 REAL, q16 REAL, q50 REAL, q84 REAL, q975 REAL,
    band_low REAL, band_high REAL, band_level REAL,
    n_samples INTEGER, sample_from INTEGER, sample_slots INTEGER,
    detail TEXT,
    CHECK (target_time = origin_time + horizon_s),
    CHECK (written_at >= origin_time AND written_at <= origin_time + 60),
    -- IS NOT NULL is spelled out: a CHECK whose expression is NULL passes in SQLite.
    CHECK ((p_up IS NULL AND p_neutral IS NULL AND p_down IS NULL)
        OR (p_up IS NOT NULL AND p_neutral IS NOT NULL AND p_down IS NOT NULL
            AND p_up >= 0 AND p_neutral >= 0 AND p_down >= 0 AND ABS(p_up + p_neutral + p_down - 1.0) < 1e-9)),
    CHECK ((band_low IS NULL AND band_high IS NULL AND band_level IS NULL)
        OR (band_low IS NOT NULL AND band_high IS NOT NULL AND band_level IS NOT NULL
            AND band_low <= band_high AND band_level > 0 AND band_level < 1)),
    UNIQUE (source, source_symbol, timeframe, model, horizon_s, origin_time)
);
CREATE INDEX IF NOT EXISTS predictions_due ON predictions (source, source_symbol, timeframe, target_time);

CREATE TABLE IF NOT EXISTS outcomes (
    source TEXT NOT NULL, source_symbol TEXT NOT NULL, timeframe TEXT NOT NULL,
    horizon_s INTEGER NOT NULL, origin_time INTEGER NOT NULL, target_time INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('scored', 'unscorable')),
    reason TEXT,                       -- no_candle | out_of_reach | inconsistent_case
    outcome_price REAL, realized_return REAL,
    realized_class TEXT CHECK (realized_class IN ('up', 'neutral', 'down')),
    ref_price REAL NOT NULL, dead_zone REAL NOT NULL,
    settled_at REAL NOT NULL,
    via TEXT CHECK (via IN ('feed', 'history')),      -- where the candle came from; NULL when none was read
    CHECK ((status = 'scored') = (outcome_price IS NOT NULL AND realized_class IS NOT NULL)),
    CHECK (status <> 'scored' OR via IS NOT NULL),
    CHECK (status = 'scored' OR reason IS NOT NULL),
    PRIMARY KEY (source, source_symbol, timeframe, horizon_s, origin_time)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS evaluations (
    source TEXT NOT NULL, source_symbol TEXT NOT NULL, timeframe TEXT NOT NULL,
    rule TEXT NOT NULL, model TEXT NOT NULL, model_version TEXT NOT NULL, horizon_s INTEGER NOT NULL,
    computed_at REAL NOT NULL, prereg_sha256 TEXT, body TEXT NOT NULL,
    PRIMARY KEY (source, source_symbol, timeframe, rule, model, model_version, horizon_s)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;

CREATE TRIGGER IF NOT EXISTS predictions_no_update BEFORE UPDATE ON predictions
BEGIN SELECT RAISE(ABORT, 'predictions are write-once'); END;
CREATE TRIGGER IF NOT EXISTS predictions_no_delete BEFORE DELETE ON predictions
BEGIN SELECT RAISE(ABORT, 'predictions are never deleted'); END;
CREATE TRIGGER IF NOT EXISTS outcomes_no_update BEFORE UPDATE ON outcomes
BEGIN SELECT RAISE(ABORT, 'outcomes are write-once'); END;
CREATE TRIGGER IF NOT EXISTS outcomes_no_delete BEFORE DELETE ON outcomes
BEGIN SELECT RAISE(ABORT, 'outcomes are never deleted'); END;
CREATE TRIGGER IF NOT EXISTS evaluations_no_update BEFORE UPDATE ON evaluations
BEGIN SELECT RAISE(ABORT, 'evaluations are write-once'); END;
CREATE TRIGGER IF NOT EXISTS evaluations_no_delete BEFORE DELETE ON evaluations
BEGIN SELECT RAISE(ABORT, 'evaluations are never deleted'); END;
CREATE TRIGGER IF NOT EXISTS meta_no_update BEFORE UPDATE ON meta
BEGIN SELECT RAISE(ABORT, 'meta keys are written once'); END;
CREATE TRIGGER IF NOT EXISTS meta_no_delete BEFORE DELETE ON meta
BEGIN SELECT RAISE(ABORT, 'meta keys are never deleted'); END;
PRAGMA user_version = 1;
COMMIT;
"""

_PREDICTION_COLUMNS = (
    "source", "source_symbol", "timeframe", "rule", "model", "model_version", "horizon_s", "origin_time",
    "target_time", "written_at", "written_wall", "ref_price", "dead_zone", "p_up", "p_neutral", "p_down", "q025",
    "q16", "q50", "q84", "q975", "band_low", "band_high", "band_level", "n_samples", "sample_from", "sample_slots",
    "detail",
)  # fmt: skip
_OUTCOME_COLUMNS = (
    "source", "source_symbol", "timeframe", "horizon_s", "origin_time", "target_time", "status", "reason",
    "outcome_price", "realized_return", "realized_class", "ref_price", "dead_zone", "settled_at", "via",
)  # fmt: skip
_EVALUATION_COLUMNS = (
    "source", "source_symbol", "timeframe", "rule", "model", "model_version", "horizon_s", "computed_at",
    "prereg_sha256", "body",
)  # fmt: skip
_ROW_FIELDS = (
    "ref_price", "dead_zone", "p_up", "p_neutral", "p_down", "q025", "q16", "q50", "q84", "q975", "band_low",
    "band_high", "band_level", "n_samples", "sample_from", "sample_slots",
)  # fmt: skip


def _insert(table: str, columns: Sequence[str], key: str) -> str:
    names = ", ".join(columns)
    marks = ", ".join("?" for _ in columns)
    return f"INSERT INTO {table} ({names}) VALUES ({marks}) ON CONFLICT ({key}) DO NOTHING"


_INSERT_PREDICTION = _insert("predictions", _PREDICTION_COLUMNS,
                             "source, source_symbol, timeframe, model, horizon_s, origin_time")  # fmt: skip
_INSERT_OUTCOME = _insert("outcomes", _OUTCOME_COLUMNS, "source, source_symbol, timeframe, horizon_s, origin_time")
_INSERT_EVALUATION = _insert("evaluations", _EVALUATION_COLUMNS,
                             "source, source_symbol, timeframe, rule, model, model_version, horizon_s")  # fmt: skip
_INSERT_META = _insert("meta", ("key", "value"), "key")

_FEED_WHERE = "source = ? AND source_symbol = ? AND timeframe = ?"

_JOINED = f"""
SELECT p.origin_time, p.horizon_s, p.ref_price, p.dead_zone, p.p_up, p.p_neutral, p.p_down,
       p.q025, p.q16, p.q50, p.q84, p.q975, p.band_low, p.band_high, p.band_level,
       o.outcome_price, o.realized_return, o.realized_class, o.settled_at,
       b.p_up AS b_up, b.p_neutral AS b_neutral, b.p_down AS b_down
FROM predictions p
JOIN outcomes o ON o.source = p.source AND o.source_symbol = p.source_symbol AND o.timeframe = p.timeframe
               AND o.horizon_s = p.horizon_s AND o.origin_time = p.origin_time AND o.status = 'scored'
JOIN predictions b ON b.source = p.source AND b.source_symbol = p.source_symbol AND b.timeframe = p.timeframe
               AND b.horizon_s = p.horizon_s AND b.origin_time = p.origin_time
               AND b.model = '{lg.BASELINE}' AND b.rule = p.rule
WHERE p.source = ? AND p.source_symbol = ? AND p.timeframe = ? AND p.rule = ?
  AND p.model = ? AND p.model_version = ? AND p.horizon_s = ?
ORDER BY p.origin_time
"""
JOINED_COLUMNS = (
    "origin_time", "horizon_s", "ref_price", "dead_zone", "p_up", "p_neutral", "p_down", "q025", "q16", "q50",
    "q84", "q975", "band_low", "band_high", "band_level", "outcome_price", "realized_return", "realized_class",
    "settled_at", "b_up", "b_neutral", "b_down",
)  # fmt: skip


class NewerSchema(RuntimeError):
    """The ledger file was written by a newer version of this code: it is not read or written."""


class PreregChanged(RuntimeError):
    """The file's rows were written under another pre-registration text of the same rule."""


@dataclass(frozen=True)
class Feed:
    source: str
    symbol: str
    timeframe: str

    @property
    def key(self) -> tuple[str, str, str]:
        return self.source, self.symbol, self.timeframe

    @property
    def label(self) -> str:
        return f"{self.source}/{self.symbol}/{self.timeframe}"


# --- the pre-registration -----------------------------------------------------------------------------

_HASH_LINE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(\S.*)$")
_CALENDAR: list[str] = []
_CALENDAR_LOCK = threading.Lock()


def calendar_sha256() -> str:
    """The SHA-256 of ``core.ledger.calendar_mask()`` packed to bits: the market calendar's behaviour over
    CALENDAR_SPAN. Worked out once per process (about half a second)."""
    with _CALENDAR_LOCK:
        if not _CALENDAR:
            _CALENDAR.append(hashlib.sha256(np.packbits(lg.calendar_mask()).tobytes()).hexdigest())
        return _CALENDAR[0]


def content_hashes(path: Path) -> dict[str, str]:
    """The SHA-256 of a file in its three line-ending forms: as it is, CRLF turned into LF, and every line
    ending turned into CRLF (as the S1 pre-registration's addendum 1, A2)."""
    data = path.read_bytes()
    lf = data.replace(b"\r\n", b"\n")
    return {
        "raw": hashlib.sha256(data).hexdigest(),
        "lf": hashlib.sha256(lf).hexdigest(),
        "crlf": hashlib.sha256(lf.replace(b"\n", b"\r\n")).hexdigest(),
    }


def check_prereg(
    prereg_dir: Path = PREREG_DIR, name: str = PREREG_NAME, *, calendar: Callable[[], str] = calendar_sha256
) -> dict[str, Any]:
    """Whether the frozen pre-registration allows writing: {"ok", "reason", "file", "sha256"}.

    ``no_prereg``: there is no ``<name>.sha256`` (the owner has not frozen the text). ``prereg_mismatch``:
    the hash file does not name the .md, the .json and every addendum with hashes they have (in any
    line-ending form), or the .json's ``frozen`` block is not ``core.ledger.FROZEN``, or its
    ``calendar_sha256`` is not the code's calendar fingerprint. ``sha256`` is the .md's when ok. The fifth
    condition (the hash the file's first row was written under) is the service's. The .sha256 is read as the S1
    and cone readers read theirs: UTF-8 with or without a BOM, or UTF-16 with a BOM (Windows PowerShell 5.1).
    """
    md, js = f"{name}.md", f"{name}.json"
    out: dict[str, Any] = {"ok": False, "reason": NO_PREREG, "file": md, "sha256": None}
    sums = Path(prereg_dir) / f"{name}.sha256"
    if not sums.is_file():
        return out
    out["reason"] = PREREG_MISMATCH
    try:
        files: dict[str, str] = {}
        data_bytes = sums.read_bytes()
        bom16 = data_bytes.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))
        text = data_bytes.decode("utf-16") if bom16 else data_bytes.decode("utf-8-sig")  # UnicodeError is a ValueError
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or line.lower().startswith("frozen"):
                continue
            match = _HASH_LINE.match(line)
            if not match:
                return out
            files[Path(match.group(2).strip()).name] = match.group(1).lower()
        addenda = sorted(p.name for p in Path(prereg_dir).glob(f"{name}.addendum*") if p.is_file())
        if any(needed not in files for needed in (md, js, *addenda)):
            return out
        for file_name, expected in files.items():
            path = Path(prereg_dir) / file_name
            if not path.is_file() or expected not in content_hashes(path).values():
                return out
        data = json.loads((Path(prereg_dir) / js).read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("name") != name or data.get("rule") != lg.RULE:
            return out
        if data.get("frozen") != lg.FROZEN or data.get("calendar_sha256") != calendar():
            return out
    except (OSError, ValueError):
        return out
    out.update(ok=True, reason=None, sha256=files[md])
    return out


# --- the store ------------------------------------------------------------------------------------------


def _plain(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        return float(value)
    return value


class Ledger:
    """data/prediction_ledger.db seen through one feed. One connection, one lock, opened on first use.

    Reading never creates the file; only ``write``, ``settle`` and ``freeze`` do. Every query filters on the
    feed; rows of another feed are only counted (``other_feeds``).
    """

    def __init__(self, path: str | Path, feed: Feed) -> None:
        self.path = Path(path)
        self.feed = feed
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = None
        self._ready = False
        self._closed = False

    # connection

    def _conn(self, create: bool) -> sqlite3.Connection | None:
        """The connection; None when reading and there is no file (or no schema) yet. NewerSchema when the
        file was made by a newer version."""
        if self._closed:
            return None
        if self._db is None:
            if not create and not self.path.is_file():
                return None
            if create:
                self.path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None, timeout=5.0)
            db.execute("PRAGMA recursive_triggers = ON")
            self._db = db
        if not self._ready:
            version = int(self._db.execute("PRAGMA user_version").fetchone()[0])
            if version > SCHEMA_VERSION:
                raise NewerSchema(f"schema {version} is newer than {SCHEMA_VERSION}")
            if version == SCHEMA_VERSION:
                self._ready = True
            elif create:
                self._db.executescript(SCHEMA)
                self._ready = True
            else:
                return None
        return self._db

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._db is not None:
                self._db.close()
                self._db, self._ready = None, False

    def _read(self, sql: str, params: Sequence[Any] = ()) -> list[tuple[Any, ...]]:
        with self._lock:
            db = self._conn(create=False)
            if db is None:
                return []
            return db.execute(sql, tuple(params)).fetchall()

    def _transaction(self, work: Callable[[sqlite3.Connection], int]) -> int:
        with self._lock:
            db = self._conn(create=True)
            if db is None:
                raise RuntimeError("the ledger is closed")
            db.execute("BEGIN IMMEDIATE")
            try:
                result = work(db)
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")
            return result

    # writing

    def write(self, rows: Sequence[lg.Row], written_at: float, written_wall: float, prereg_sha256: str | None) -> int:
        """Insert the rows in one transaction; a row whose case and model are stored already is left as it is.
        Returns the number of new rows. A row the table refuses (a CHECK) raises and nothing is written.
        ``prereg_sha256`` is stored once as ``prereg.<rule>``; a different stored one raises PreregChanged."""
        if not rows:
            return 0

        def work(db: sqlite3.Connection) -> int:
            if prereg_sha256 is not None:
                key = f"prereg.{lg.RULE}"
                db.execute(_INSERT_META, (key, prereg_sha256))
                stored = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()[0]
                if stored != prereg_sha256:
                    raise PreregChanged(key)
            db.execute(_INSERT_META, (f"started.{self.feed.label}", repr(float(written_at))))
            added = 0
            for row in rows:
                values = (
                    *self.feed.key, lg.RULE, row.model, row.model_version, int(row.horizon_s), int(row.origin_time),
                    int(row.target_time), float(written_at), float(written_wall),
                    *(_plain(getattr(row, name)) for name in _ROW_FIELDS),
                    json.dumps(row.detail, sort_keys=True, allow_nan=False),
                )  # fmt: skip
                added += db.execute(_INSERT_PREDICTION, values).rowcount
            return added

        return self._transaction(work)

    def settle(self, outcomes: Sequence[Mapping[str, Any]]) -> int:
        """Insert the outcomes in one transaction; a case settled already is left as it is. New ones counted."""
        if not outcomes:
            return 0

        def work(db: sqlite3.Connection) -> int:
            added = 0
            for item in outcomes:
                values = (*self.feed.key, *(_plain(item.get(name)) for name in _OUTCOME_COLUMNS[3:]))
                added += db.execute(_INSERT_OUTCOME, values).rowcount
            return added

        return self._transaction(work)

    def freeze(self, model: str, model_version: str, horizon_s: int, evaluation: Mapping[str, Any]) -> bool:
        """Store the one evaluation of a record. False when one is stored already (it is never recomputed)."""
        body = json.dumps(dict(evaluation), sort_keys=True, allow_nan=False)

        def work(db: sqlite3.Connection) -> int:
            values = (*self.feed.key, lg.RULE, model, model_version, int(horizon_s),
                      float(evaluation["computed_at"]), evaluation.get("prereg_sha256"), body)  # fmt: skip
            return db.execute(_INSERT_EVALUATION, values).rowcount

        return self._transaction(work) == 1

    # reading

    @staticmethod
    def _row(record: Sequence[Any], names: Sequence[str]) -> lg.Row:
        item = dict(zip(names, record))
        detail = json.loads(item["detail"]) if item.get("detail") else {}
        return lg.Row(
            model=item["model"],
            model_version=item["model_version"],
            horizon=lg.HORIZON_NAMES[int(item["horizon_s"])],
            horizon_s=int(item["horizon_s"]),
            origin_time=int(item["origin_time"]),
            target_time=int(item["target_time"]),
            detail=detail,
            **{name: item[name] for name in _ROW_FIELDS},
        )

    _ROW_SELECT = ("model", "model_version", "horizon_s", "origin_time", "target_time", *_ROW_FIELDS, "detail",
                   "written_at")  # fmt: skip

    def rows_at(self, origin_time: int, model: str | None = None) -> list[tuple[lg.Row, float]]:
        """The stored rows of one origin of this feed and rule (one model or all), with their written_at."""
        sql = f"SELECT {', '.join(self._ROW_SELECT)} FROM predictions WHERE {_FEED_WHERE} AND rule = ? AND origin_time = ?"
        params: list[Any] = [*self.feed.key, lg.RULE, int(origin_time)]
        if model is not None:
            sql += " AND model = ?"
            params.append(model)
        out = []
        for record in self._read(sql + " ORDER BY id", params):
            out.append((self._row(record[:-1], self._ROW_SELECT[:-1]), float(record[-1])))
        return out

    def baseline_at(self, origin_time: int) -> dict[str, lg.Row]:
        """The stored baseline rows of a case, by horizon name."""
        return {row.horizon: row for row, _ in self.rows_at(origin_time, lg.BASELINE)}

    def pending(self, now: float, after: tuple[int, int, int] | None = None,
                limit: int = PENDING_LIMIT) -> list[dict[str, Any]]:  # fmt: skip
        """Due cases of this feed without an outcome, oldest first, from after the key ``after`` =
        (target_time, origin_time, horizon_s), so a case that stays pending never hides a later one."""
        key = after if after is not None else (-1, -1, -1)
        rows = self._read(
            f"""SELECT target_time, origin_time, horizon_s, MIN(ref_price), MAX(ref_price), MIN(dead_zone),
                       MAX(dead_zone), COUNT(*)
                FROM predictions p
                WHERE {_FEED_WHERE} AND target_time <= ?
                  AND NOT EXISTS (SELECT 1 FROM outcomes o WHERE o.source = p.source
                      AND o.source_symbol = p.source_symbol AND o.timeframe = p.timeframe
                      AND o.horizon_s = p.horizon_s AND o.origin_time = p.origin_time)
                  AND (target_time, origin_time, horizon_s) > (?, ?, ?)
                GROUP BY target_time, origin_time, horizon_s
                ORDER BY target_time, origin_time, horizon_s
                LIMIT ?""",
            (*self.feed.key, float(now), *(int(k) for k in key), int(limit)),
        )
        return [
            {"target_time": int(r[0]), "origin_time": int(r[1]), "horizon_s": int(r[2]), "ref_min": r[3], "ref_max": r[4],
             "dz_min": r[5], "dz_max": r[6], "rows": int(r[7])}
            for r in rows
        ]  # fmt: skip

    def joined(self, model: str, model_version: str, horizon_s: int) -> pd.DataFrame:
        """One row per scored case of this model, version and horizon, with the case's stored baseline row."""
        rows = self._read(_JOINED, (*self.feed.key, lg.RULE, model, model_version, int(horizon_s)))
        frame = pd.DataFrame.from_records(rows, columns=list(JOINED_COLUMNS))
        for name in JOINED_COLUMNS:
            if name in ("origin_time", "horizon_s"):
                frame[name] = frame[name].astype("int64")
            elif name != "realized_class":
                frame[name] = pd.to_numeric(frame[name], errors="coerce").astype(float)
        return frame

    def current_models(self) -> list[tuple[str, str]]:
        """Each model of this feed and rule with the version of its newest row (the baseline first)."""
        rows = self._read(
            f"""SELECT model, model_version, MAX(origin_time), MAX(id) FROM predictions
                WHERE {_FEED_WHERE} AND rule = ? GROUP BY model, model_version""",
            (*self.feed.key, lg.RULE),
        )
        newest: dict[str, tuple[int, int, str]] = {}
        for model, version, origin, ident in rows:
            if model not in newest or (origin, ident) > newest[model][:2]:
                newest[model] = (int(origin), int(ident), version)
        return sorted(((m, v[2]) for m, v in newest.items()), key=lambda mv: (mv[0] != lg.BASELINE, mv[0]))

    def newest_case(self) -> dict[str, Any] | None:
        """The rows of this feed and rule's newest origin: {"origin_time", "written_at", "rows"}."""
        found = self._read(f"SELECT MAX(origin_time) FROM predictions WHERE {_FEED_WHERE} AND rule = ?",
                           (*self.feed.key, lg.RULE))  # fmt: skip
        if not found or found[0][0] is None:
            return None
        origin = int(found[0][0])
        rows = self.rows_at(origin)
        return {"origin_time": origin, "written_at": max(at for _, at in rows), "rows": [row for row, _ in rows]}

    def counts(self, now: float | None = None) -> dict[str, Any]:
        """The record's counts for this feed and rule (docs/WEB.md), plus ``by_record``:
        {(model, version, horizon_s): {"scored", "pending", "unscorable"}}."""
        feed, rule = self.feed.key, lg.RULE
        written = self._read(f"SELECT COUNT(*), MIN(origin_time), MAX(origin_time) FROM predictions "
                             f"WHERE {_FEED_WHERE} AND rule = ?", (*feed, rule))  # fmt: skip
        n_written, since, until = written[0] if written else (0, None, None)
        cases = self._read(
            f"""WITH cases AS (SELECT DISTINCT horizon_s, origin_time, target_time FROM predictions
                               WHERE {_FEED_WHERE} AND rule = ?)
                SELECT COUNT(*),
                       COALESCE(SUM(o.status = 'scored'), 0),
                       COALESCE(SUM(o.status IS NULL), 0),
                       COALESCE(SUM(o.status IS NULL AND ? IS NOT NULL AND c.target_time + ? <= ?), 0),
                       COALESCE(SUM(o.status = 'unscorable'), 0),
                       COALESCE(SUM(o.status = 'scored' AND o.via = 'feed'), 0),
                       COALESCE(SUM(o.status = 'scored' AND o.via = 'history'), 0)
                FROM cases c LEFT JOIN outcomes o ON o.source = ? AND o.source_symbol = ? AND o.timeframe = ?
                     AND o.horizon_s = c.horizon_s AND o.origin_time = c.origin_time""",
            (*feed, rule, now, OVERDUE_S, now, *feed),
        )
        n_cases, scored, pending, overdue, unscorable, via_feed, via_history = cases[0] if cases else (0,) * 7
        reasons = self._read(
            f"""SELECT o.reason, COUNT(*) FROM outcomes o
                WHERE o.source = ? AND o.source_symbol = ? AND o.timeframe = ? AND o.status = 'unscorable'
                  AND EXISTS (SELECT 1 FROM predictions p WHERE p.source = o.source
                      AND p.source_symbol = o.source_symbol AND p.timeframe = o.timeframe AND p.rule = ?
                      AND p.horizon_s = o.horizon_s AND p.origin_time = o.origin_time)
                GROUP BY o.reason ORDER BY o.reason""",
            (*feed, rule),
        )
        others = self._read(f"SELECT COUNT(*) FROM predictions WHERE NOT ({_FEED_WHERE})", feed)
        other_rules = self._read(f"SELECT COUNT(*) FROM predictions WHERE {_FEED_WHERE} AND rule <> ?", (*feed, rule))
        by_record: dict[tuple[str, str, int], dict[str, int]] = {}
        for model, version, horizon, status, n in self._read(
            f"""SELECT p.model, p.model_version, p.horizon_s, o.status, COUNT(*) FROM predictions p
                LEFT JOIN outcomes o ON o.source = p.source AND o.source_symbol = p.source_symbol
                     AND o.timeframe = p.timeframe AND o.horizon_s = p.horizon_s AND o.origin_time = p.origin_time
                WHERE p.source = ? AND p.source_symbol = ? AND p.timeframe = ? AND p.rule = ?
                GROUP BY p.model, p.model_version, p.horizon_s, o.status""",
            (*feed, rule),
        ):
            entry = by_record.setdefault((model, version, int(horizon)), {"scored": 0, "pending": 0, "unscorable": 0})
            entry["pending" if status is None else status] += int(n)
        current = set(self.current_models())
        other_versions = sum(sum(v.values()) for (m, ver, _), v in by_record.items() if (m, ver) not in current)
        return {
            "written": int(n_written or 0),
            "cases": int(n_cases or 0),
            "scored": int(scored),
            "pending": int(pending),
            "overdue": int(overdue),
            "unscorable": int(unscorable),
            "unscorable_by_reason": {str(reason): int(n) for reason, n in reasons},
            "via": {VIA_FEED: int(via_feed), VIA_HISTORY: int(via_history)},
            "other_feeds": int(others[0][0]) if others else 0,
            "other_rules": int(other_rules[0][0]) if other_rules else 0,
            "other_versions": int(other_versions),
            "since": None if since is None else int(since),
            "until": None if until is None else int(until),
            "by_record": by_record,
        }

    def evaluation(self, model: str, model_version: str, horizon_s: int) -> dict[str, Any] | None:
        rows = self._read(
            f"SELECT body FROM evaluations WHERE {_FEED_WHERE} AND rule = ? AND model = ? AND model_version = ? "
            "AND horizon_s = ?",
            (*self.feed.key, lg.RULE, model, model_version, int(horizon_s)),
        )
        return json.loads(rows[0][0]) if rows else None

    def prereg_of(self, rule: str) -> str | None:
        rows = self._read("SELECT value FROM meta WHERE key = ?", (f"prereg.{rule}",))
        return str(rows[0][0]) if rows else None


# --- the candle memory ------------------------------------------------------------------------------------


class CandleMemory:
    """The closed M15 candles of this process's feed: its own frame and the history call, never another feed.

    Each candle carries where it came from (``feed`` or ``history``); the feed's value wins.
    """

    def __init__(self) -> None:
        self._candles: dict[int, tuple[float, str]] = {}  # open time -> (close, via)
        self.version = 0  # grows whenever a candle is added or changed

    @staticmethod
    def _clean(frame: pd.DataFrame | None) -> list[tuple[int, float]]:
        if frame is None or len(frame) == 0:
            return []
        times = pd.to_numeric(frame["time"], errors="coerce").to_numpy(dtype=float)
        closes = pd.to_numeric(frame["close"], errors="coerce").to_numpy(dtype=float)
        closed = frame["closed"].to_numpy() == True  # noqa: E712 - a missing flag is not closed
        keep = closed & np.isfinite(times) & np.isfinite(closes) & (closes > 0)
        keep &= np.where(np.isfinite(times), np.mod(times, lg.STEP) == 0, False)
        return list(zip(times[keep].astype(np.int64).tolist(), closes[keep].tolist()))

    def _put(self, items: Iterable[tuple[int, float]], via: str, wins: bool) -> None:
        changed = False
        for t, close in items:
            known = self._candles.get(t)
            if known is None or (wins and known != (close, via)):
                self._candles[t] = (close, via)
                changed = True
        if changed:
            self.version += 1

    def take_history(self, frame: pd.DataFrame | None) -> None:
        """Closed candles from the source's history call; a candle the feed listed keeps the feed's value."""
        self._put(self._clean(frame), VIA_HISTORY, wins=False)

    def take_feed(self, frame: pd.DataFrame | None) -> bool:
        """Closed candles of the feed's own frame (they win). False when they do not join the memory: a hole
        lies between the memory's newest candle and the frame's oldest (the process slept too long)."""
        items = self._clean(frame)
        joins = not items or not self._candles or min(t for t, _ in items) <= max(self._candles) + lg.STEP
        self._put(items, VIA_FEED, wins=True)
        return joins

    def __len__(self) -> int:
        return len(self._candles)

    @property
    def oldest_open(self) -> int | None:
        return min(self._candles) if self._candles else None

    @property
    def newest_close(self) -> int | None:
        return max(self._candles) + lg.STEP if self._candles else None

    def frame(self) -> pd.DataFrame:
        times = sorted(self._candles)
        return pd.DataFrame({
            "time": np.asarray(times, dtype=np.int64),
            "close": np.asarray([self._candles[t][0] for t in times], dtype=float),
            "closed": np.ones(len(times), dtype=bool),
            "via": [self._candles[t][1] for t in times],
        })  # fmt: skip

    def close_at(self, close_time: int) -> tuple[float, str] | None:
        return self._candles.get(int(close_time) - lg.STEP)

    def prune(self, before_close: float) -> None:
        """Forget the candles that closed before ``before_close``."""
        old = [t for t in self._candles if t + lg.STEP < before_close]
        for t in old:
            del self._candles[t]
        if old:
            self.version += 1


# --- the service ----------------------------------------------------------------------------------------

Producer = Callable[[int, Mapping[str, Any]], list[lg.Row]]


def _r(value: Any, places: int) -> float | None:
    if value is None:
        return None
    number = float(value)
    return round(number, places) if math.isfinite(number) else None


def _empty_counts() -> dict[str, int]:
    return {"scored": 0, "pending": 0, "unscorable": 0}


class LedgerService:
    """The ledger's thread (``run``) and its two answers (``payload``). ``frame``, ``prediction``, ``status``
    and ``now`` read the live feed: its candle frame, its forecast block, its status word
    (``feed.health()["feed"]``) and its clock. ``fetch_history`` / ``fetch_range`` are the price source's.
    ``live()`` says whether the live feed runs: only then are rows written and settled, the history loaded
    and evaluations frozen. Without the thread a request makes a read-only check at most every
    ``check_seconds``.
    """

    def __init__(
        self,
        frame: Callable[[], pd.DataFrame | None],
        prediction: Callable[[], Mapping[str, Any]],
        status: Callable[[], str],
        now: Callable[[], float],
        *,
        feed: Feed,
        path: str | Path,
        fetch_history: Callable[..., pd.DataFrame],
        fetch_range: Callable[[str, int, int], pd.DataFrame],
        live: Callable[[], bool] = lambda: False,
        timer: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        check_seconds: float = CHECK_SECONDS,
        prereg: Callable[[], dict[str, Any]] = check_prereg,
        producers: Sequence[Producer] | None = None,
    ) -> None:
        self.feed = feed
        self.ledger = Ledger(path, feed)
        self.memory = CandleMemory()
        self._frame = frame
        self._prediction = prediction
        self._status = status
        self._now = now
        self._fetch_history = fetch_history
        self._fetch_range = fetch_range
        self._live = live
        self._timer = timer
        self._wall = wall
        self._check_seconds = float(check_seconds)
        self._prereg = prereg
        self._producers: list[Producer] = list(producers) if producers is not None else [self._ridge]
        self._lock = threading.Lock()  # one check at a time
        self._state: dict[str, Any] | None = None
        self._attempted = -math.inf
        self._failure: str | None = None
        self._logged_at = -math.inf
        self._closed = False
        self.running = False
        # the history call
        self._history = "none"  # none | loading | loaded | failed | unsupported
        self._history_due = True
        self._history_retry_at = -math.inf
        self._history_failures = 0
        # the writer
        self._newer_schema = False
        self._skipped: dict[str, int] = {}
        self._origin: int | None = None
        self._origin_written = False
        self._origin_blocked: str | None = None  # the last reason this origin was not written
        self._origin_possible = True  # the rule gives this origin at least one row
        self._reasons: dict[str, str] = {}  # the current origin's horizons without a baseline row, and why
        self._computed: tuple[int, int, dict[str, Any]] | None = None  # (origin, memory version, baseline_rows)
        self._wrote_any = False
        # settlement
        self._asked: dict[tuple[int, int], float] = {}
        self._direct_pause_until = -math.inf
        self._first_live = True
        # records
        self._records: dict[str, Any] | None = None
        self._records_dirty = True
        self._records_at = -math.inf
        self._case: dict[str, Any] | None = None
        self._case_dirty = True
        self._case_for: int | None = None  # the feed's origin when the newest case was last read

    # --- the default producer ---------------------------------------------------------------------------

    def _ridge(self, origin: int, baseline: Mapping[str, Any]) -> list[lg.Row]:
        return lg.ridge_rows(self._prediction() or {}, baseline)

    # --- reading -----------------------------------------------------------------------------------------

    def block(self, kind: str) -> dict[str, Any]:
        """The answer of GET /api/ledger/latest ("latest") or GET /api/ledger ("record")."""
        if kind not in ("latest", "record"):
            raise ValueError("kind must be latest or record")
        state = self._ready_state()
        return self._answer(state, kind, self._status_word(state, kind))

    def payload(self, kind: str) -> bytes:
        """``block`` as strict JSON bytes, made once per check, kind and status."""
        if kind not in ("latest", "record"):
            raise ValueError("kind must be latest or record")
        state = self._ready_state()
        status = self._status_word(state, kind)
        bodies = state["bodies"]
        body = bodies.get((kind, status))
        if body is None:
            text = json.dumps(self._answer(state, kind, status), ensure_ascii=False, allow_nan=False,
                              separators=(",", ":"))  # fmt: skip
            body = bodies[(kind, status)] = text.encode("utf-8")
        return body

    def _ready_state(self) -> dict[str, Any]:
        """The last check's state. A request never writes, settles or asks the source: without the thread it
        makes a read-only check at most every ``check_seconds``."""
        if self._state is None or (not self.running and self._timer() - self._attempted >= self._check_seconds):
            self._refresh(wait=not self.running, read_only=True)
        state = self._state
        if state is None:  # the thread's first check is under way
            state = self._starting_state()
        return state

    def _status_word(self, state: dict[str, Any], kind: str) -> str:
        if kind == "record":
            return state["record"]["status"]
        if self._timer() - state["checked"] > STALE_SECONDS or (self._failure is not None and self._state is state):
            return "stale"
        return state["latest"]["status"]

    def _answer(self, state: dict[str, Any], kind: str, status: str) -> dict[str, Any]:
        body = dict(state["record"] if kind == "record" else state["latest"])
        body["status"] = status
        return {**state["head"], **body}

    # --- the thread -------------------------------------------------------------------------------------

    def run(self, stop: threading.Event) -> None:
        """Check every CHECK_SECONDS until ``stop`` is set (started with the live feed)."""
        self.running = True
        try:
            while not stop.is_set() and not self._closed:
                self.refresh()
                stop.wait(self._check_seconds)
        finally:
            self.running = False

    def close(self) -> None:
        self._closed = True
        self.ledger.close()

    def refresh(self, *, wait: bool = True) -> bool:
        """One check. Never raises: a failure is logged, and the last good answer stays. False: skipped."""
        return self._refresh(wait=wait, read_only=False)

    def _refresh(self, *, wait: bool, read_only: bool) -> bool:
        if self._closed or not self._lock.acquire(blocking=wait):
            return False
        try:
            self._attempted = self._timer()
            try:
                self._check(read_only)
                self._failure = None
            except Exception as error:  # noqa: BLE001 - this panel's failure must stay this panel's
                self._failure = type(error).__name__
                if self._timer() - self._logged_at >= 300.0:
                    self._logged_at = self._timer()
                    log.warning("ledger: the check failed (%s)", type(error).__name__)
        finally:
            self._lock.release()
        return True

    # --- one check --------------------------------------------------------------------------------------

    def _check(self, read_only: bool) -> None:
        now = float(self._now())
        status = self._status()
        shared = self._frame()
        frame = None if shared is None else shared.copy()  # the feed's frame is shared: never changed here
        origin, newest_open = self._feed_last(frame)
        if not self.memory.take_feed(frame) and self._history == "loaded":
            self._history_due = True  # the process slept longer than the feed's frame: load the history again
        self.memory.prune(now - MEMORY_S)
        feed_live = bool(self._live())
        acting = feed_live and not read_only  # only the thread's own checks write, settle, load and freeze
        shown = feed_live and (acting or self.running)  # what the writer is doing, as the answers say it
        prereg = self._prereg_state()
        if read_only:
            self._records_dirty = True  # nothing here writes: the records follow the file (at most every 30 s)
        self._publish(now, origin, shown, prereg, status, rebuild=not acting)  # an answer before anything slow
        if not acting or self._closed or self._newer_schema:
            return
        self._ensure_history(now)
        reason = self._writer_reason(acting, prereg, status, origin)
        self._write(origin, newest_open, reason, prereg)
        settled = self._settle(now)
        if settled or self._first_live:
            self._first_live = False
            self._evaluate(now)
        self._publish(float(self._now()), origin, shown, prereg, status)

    @staticmethod
    def _feed_last(frame: pd.DataFrame | None) -> tuple[int | None, int | None]:
        """The origin (close time of the frame's newest closed candle) and the frame's newest open time."""
        if frame is None or len(frame) == 0:
            return None, None
        closed = frame.loc[frame["closed"] == True, "time"]  # noqa: E712
        if closed.empty:
            return None, int(frame["time"].max())
        origin = int(closed.max()) + lg.STEP
        return (origin if origin % lg.STEP == 0 else None), int(frame["time"].max())

    def _prereg_state(self) -> dict[str, Any]:
        prereg = dict(self._prereg())
        try:
            stored = self.ledger.prereg_of(lg.RULE)
            self._newer_schema = False
        except NewerSchema:
            self._newer_schema = True
            return prereg
        if prereg.get("ok") and stored is not None and stored != prereg.get("sha256"):
            prereg.update(ok=False, reason=PREREG_CHANGED)
        return prereg

    def _writer_reason(self, live: bool, prereg: Mapping[str, Any], status: str, origin: int | None) -> str | None:
        if self._newer_schema:
            return NEWER_SCHEMA
        if not live:
            return NOT_RUNNING
        if not prereg.get("ok"):
            return str(prereg.get("reason") or NO_PREREG)
        if self._history == "unsupported":
            return HISTORY_UNSUPPORTED
        if self._history == "failed":
            return HISTORY_FAILED
        if self._history != "loaded":
            return HISTORY_LOADING
        if origin is None or self.feed.timeframe != lg.TIMEFRAME:
            return NO_CANDLES
        if status != "ok":
            return FEED_NOT_OK
        return None

    # step 2: the history

    def _ensure_history(self, now: float) -> None:
        if self._history == "unsupported" or not self._history_due or self._timer() < self._history_retry_at:
            return
        if self._history != "failed":
            self._history = "loading"
        try:
            frame = self._fetch_history(lg.TIMEFRAME, start=int(now) - lg.LOOKBACK_S - HISTORY_MARGIN_S)
            self.memory.take_history(frame)
        except NotImplementedError:
            self._history, self._history_due = "unsupported", False
            log.info("ledger: the price source has no history call; no baseline can be computed")
            return
        except Exception as error:  # noqa: BLE001 - a failed load is retried, it never ends the service
            self._history_failures += 1
            wait = min(HISTORY_RETRY_S[0] * 2 ** (self._history_failures - 1), HISTORY_RETRY_S[1])
            if isinstance(error, DataSourceError) and error.status in REFUSED:
                wait = error.retry_after if error.retry_after and error.retry_after > 0 else REFUSED_WAIT_S
            self._history, self._history_retry_at = "failed", self._timer() + float(wait)
            log.warning("ledger: the history load failed (%s); next try in %d s", type(error).__name__, int(wait))
            return
        self._history, self._history_due, self._history_failures = "loaded", False, 0

    # step 3: writing

    def _new_origin(self, origin: int | None) -> None:
        if origin == self._origin:
            return
        previous = self._origin
        if previous is not None and not self._origin_written and self._origin_possible:
            reason = self._origin_blocked
            if reason is not None and reason not in OFF_REASONS and lg.eligible(previous, lg.STEP) != lg.ORIGIN_CLOSED:
                self._skipped[reason] = self._skipped.get(reason, 0) + 1
        self._origin, self._origin_written, self._origin_blocked, self._origin_possible = origin, False, None, True
        self._reasons = {}
        if origin is not None and self.ledger.rows_at(origin):
            self._origin_written = True

    def _write(self, origin: int | None, newest_open: int | None, reason: str | None, prereg: Mapping[str, Any]) -> None:
        self._new_origin(origin)
        if origin is None:
            return
        if reason is not None:
            self._origin_blocked = reason
            return
        if newest_open is not None and newest_open > origin:
            return  # a candle after the origin's forming one is known: never write from it
        stamp = float(self._now())
        if not 0 <= stamp - origin <= lg.MAX_WRITE_DELAY_S:
            if stamp - origin > lg.MAX_WRITE_DELAY_S:
                self._origin_blocked = LATE
            return
        stored = self.ledger.baseline_at(origin)
        baseline: dict[str, Any] = dict(stored)
        if len(stored) < len(lg.HORIZONS):
            computed = self._computed
            if computed is None or computed[:2] != (origin, self.memory.version):
                computed = self._computed = (origin, self.memory.version, lg.baseline_rows(self.memory.frame(), origin))
            for name in lg.HORIZONS:
                baseline.setdefault(name, computed[2][name])
        self._reasons = {name: value for name, value in baseline.items() if isinstance(value, str)}
        if len(self._reasons) == len(lg.HORIZONS):
            self._origin_possible = False
            return
        rows: list[lg.Row] = [row for name, row in baseline.items() if isinstance(row, lg.Row) and name not in stored]
        for producer in self._producers:
            try:
                rows += producer(origin, baseline)
            except Exception as error:  # noqa: BLE001 - one producer's failure costs only its own rows
                log.warning("ledger: a producer failed (%s)", type(error).__name__)
        done = {(row.model, row.horizon_s) for row, _ in self.ledger.rows_at(origin)}
        rows = [row for row in rows if (row.model, row.horizon_s) not in done and row.origin_time == origin]
        if not rows:
            return
        stamp = float(self._now())  # read again just before the write transaction
        if not 0 <= stamp - origin <= lg.MAX_WRITE_DELAY_S:
            self._origin_blocked = LATE
            return
        try:
            added = self.ledger.write(rows, stamp, float(self._wall()), prereg.get("sha256"))
        except PreregChanged:
            log.warning("ledger: the file's rows were written under another pre-registration text")
            return
        if added:
            self._origin_written = self._wrote_any = True
            self._records_dirty = self._case_dirty = True

    # step 4: settling

    def _settle(self, now: float) -> int:
        added, asks = 0, 0
        after: tuple[int, int, int] | None = None
        for key in [k for k, at in self._asked.items() if self._timer() - at >= DIRECT_RETRY_S]:
            del self._asked[key]
        while not self._closed:
            page = self.ledger.pending(now, after)
            batch = []
            for case in page:
                after = (case["target_time"], case["origin_time"], case["horizon_s"])
                outcome, asked = self._settle_case(case, now, asks)
                asks += asked
                if outcome is not None:
                    batch.append(outcome)
            if batch:
                added += self.ledger.settle(batch)
            if len(page) < PENDING_LIMIT:
                break
        if added:
            self._records_dirty = True
        return added

    def _outcome(self, case: Mapping[str, Any], now: float, status: str, *, reason: str | None = None,
                 price: float | None = None, via: str | None = None) -> dict[str, Any]:  # fmt: skip
        ref, zone = float(case["ref_min"]), float(case["dz_min"])
        r = cls = None
        if price is not None:
            r, cls = lg.classify(ref, zone, price)
        return {"horizon_s": case["horizon_s"], "origin_time": case["origin_time"], "target_time": case["target_time"],
                "status": status, "reason": reason, "outcome_price": price, "realized_return": r,
                "realized_class": cls, "ref_price": ref, "dead_zone": zone, "settled_at": now, "via": via}  # fmt: skip

    def _settle_case(self, case: Mapping[str, Any], now: float, asks: int) -> tuple[dict[str, Any] | None, int]:
        if case["ref_min"] != case["ref_max"] or case["dz_min"] != case["dz_max"]:
            return self._outcome(case, now, "unscorable", reason=INCONSISTENT_CASE), 0
        target = int(case["target_time"])
        found = self.memory.close_at(target)
        if found is not None:
            return self._outcome(case, now, "scored", price=found[0], via=found[1]), 0
        oldest, newest = self.memory.oldest_open, self.memory.newest_close
        older = oldest is not None and target - lg.STEP < oldest
        later = newest is not None and newest > target
        if not (older or later):
            return None, 0  # the outcome candle is not closed yet
        key = (int(case["horizon_s"]), int(case["origin_time"]))
        if asks >= DIRECT_ASKS_PER_CHECK or self._timer() < self._direct_pause_until:
            return None, 0
        if self._timer() - self._asked.get(key, -math.inf) < DIRECT_RETRY_S:
            return None, 0
        self._asked[key] = self._timer()
        start = target - lg.STEP
        try:
            answer = self._fetch_range(lg.TIMEFRAME, start, start + DIRECT_SPAN_CANDLES * lg.STEP)
        except NotImplementedError:
            if older:
                return self._outcome(case, now, "unscorable", reason=OUT_OF_REACH), 1
            return None, 1
        except Exception as error:  # noqa: BLE001 - a failed ask leaves the case pending
            if isinstance(error, DataSourceError) and error.status in REFUSED:
                wait = error.retry_after if error.retry_after and error.retry_after > 0 else REFUSED_WAIT_S
                self._direct_pause_until = self._timer() + float(wait)
            log.warning("ledger: a settlement request failed (%s)", type(error).__name__)
            return None, 1
        try:
            if answer is None or len(answer) == 0:
                return None, 1  # an empty answer is no finding
            listed = pd.to_numeric(answer["time"], errors="coerce").to_numpy(dtype=float)
            self.memory.take_history(answer)
            item = CandleMemory._clean(answer[listed == start])
        except (KeyError, ValueError, TypeError) as error:
            log.warning("ledger: a settlement answer could not be read (%s)", type(error).__name__)
            return None, 1
        if item:
            return self._outcome(case, now, "scored", price=item[0][1], via=VIA_HISTORY), 1
        if (listed == start).any():
            return None, 1  # listed but not closed yet: no finding
        if (listed > start).any():
            return self._outcome(case, now, "unscorable", reason=NO_CANDLE), 1
        return None, 1

    # step 5: the one evaluation

    def _evaluate(self, now: float) -> None:
        sha = self.ledger.prereg_of(lg.RULE)
        counts = self.ledger.counts(now)["by_record"]
        for model, version in self.ledger.current_models():
            if model == lg.BASELINE:
                continue  # the baseline gets no evaluation
            for horizon in lg.HORIZONS.values():
                if (model, version, horizon) not in counts or self.ledger.evaluation(model, version, horizon):
                    continue
                body = lg.evaluate(self.ledger.joined(model, version, horizon), computed_at=now, prereg_sha256=sha)
                if body is not None and self.ledger.freeze(model, version, horizon, body):
                    self._records_dirty = True

    # step 6: the answers

    def _publish(self, now: float, origin: int | None, live: bool, prereg: Mapping[str, Any], status: str,
                 rebuild: bool = True) -> None:  # fmt: skip
        due = self._records_dirty and self._timer() - self._records_at >= SUMMARY_SPACING_S
        if self._records is None or (rebuild and due):
            self._records = self._build_records(now)
            if rebuild:  # a provisional build (before this check writes) does not hold back the real one
                self._records_dirty = False
                self._records_at = self._timer()
        if self._case_dirty or self._case is None or self._case_for != origin:
            try:
                self._case = self.ledger.newest_case() or {}
            except NewerSchema:
                self._newer_schema, self._case = True, {}
            self._case_dirty, self._case_for = False, origin
        reason = self._writer_reason(live, prereg, status, origin)
        head = {
            "updated_at": int(now),
            "feed": {"source": self.feed.source, "symbol": self.feed.symbol, "timeframe": self.feed.timeframe},
            "rule": lg.RULE,
            "prereg": {"file": prereg.get("file"), "sha256": prereg.get("sha256"), "ok": bool(prereg.get("ok"))},
            "writer": {
                "state": WRITING if reason is None else OFF if reason in OFF_REASONS else WAITING,
                "reason": reason,
                "history": {"loaded": self._history == "loaded", "candles": len(self.memory),
                            "from": self.memory.oldest_open},  # fmt: skip
                "skipped": dict(self._skipped),
            },
        }
        self._state = {
            "checked": self._timer(),
            "head": head,
            "latest": self._latest(now, origin, reason),
            "record": self._record_body(),
            "bodies": {},
        }

    def _starting_state(self) -> dict[str, Any]:
        reason = HISTORY_LOADING if self.running else NOT_RUNNING
        return {
            "checked": self._timer(),
            "head": {
                "updated_at": None,
                "feed": {"source": self.feed.source, "symbol": self.feed.symbol, "timeframe": self.feed.timeframe},
                "rule": lg.RULE,
                "prereg": {"file": f"{PREREG_NAME}.md", "sha256": None, "ok": False},
                "writer": {"state": WAITING if self.running else OFF, "reason": reason,
                           "history": {"loaded": False, "candles": len(self.memory), "from": self.memory.oldest_open},
                           "skipped": dict(self._skipped)},  # fmt: skip
            },
            "latest": {"status": "unavailable", "reason": reason, "origin_time": None, "last_close": None,
                       "written_at": None, "horizons": []},  # fmt: skip
            "record": {"status": "empty", "reading_rule": self._reading_rule(), "counts": None, "since": None,
                       "until": None, "horizons": []},  # fmt: skip
            "bodies": {},
        }

    def _build_records(self, now: float) -> dict[str, Any]:
        """Every current (model, version, horizon) record from the store: counts, score and evaluation."""
        try:
            counts = self.ledger.counts(now)
            current = self.ledger.current_models()
        except NewerSchema:
            self._newer_schema = True
            return {"counts": None, "current": [], "records": {}}
        by_record = counts.pop("by_record")
        records: dict[tuple[str, str, int], dict[str, Any]] = {}
        for model, version in current:
            for horizon in lg.HORIZONS.values():
                key = (model, version, horizon)
                if key not in by_record:
                    continue
                records[key] = {
                    "rows": by_record[key],
                    "score": lg.score(self.ledger.joined(model, version, horizon), baseline=model == lg.BASELINE),
                    "evaluation": None if model == lg.BASELINE else self.ledger.evaluation(model, version, horizon),
                }
        return {"counts": counts, "current": current, "records": records}

    @staticmethod
    def _reading_rule() -> dict[str, Any]:
        return {"min_weeks": lg.MIN_WEEKS, "min_scored": lg.MIN_SCORED, "min_slots": lg.MIN_SLOTS,
                "draws": lg.DRAWS, "seed": lg.SEED, "bins": lg.RELIABILITY_BINS, "min_bin_n": lg.MIN_BIN_N}  # fmt: skip

    def _record_body(self) -> dict[str, Any]:
        built = self._records or {"counts": None, "current": [], "records": {}}
        counts = built["counts"]
        horizons = []
        for name, horizon in lg.HORIZONS.items():
            entries = []
            for model, version in built["current"]:
                record = built["records"].get((model, version, horizon))
                if record is not None:
                    entries.append(self._record_entry(model, version, record))
            horizons.append({"horizon": name, "horizon_s": horizon, "records": entries})
        shown = None
        if counts is not None:
            shown = {k: v for k, v in counts.items() if k not in ("since", "until")}
        return {
            "status": "ready" if counts and counts["written"] else "empty",
            "reading_rule": self._reading_rule(),
            "counts": shown,
            "since": counts["since"] if counts else None,
            "until": counts["until"] if counts else None,
            "horizons": horizons,
        }

    @staticmethod
    def _record_entry(model: str, version: str, record: Mapping[str, Any]) -> dict[str, Any]:
        score, evaluation = record["score"], record["evaluation"]
        baseline = model == lg.BASELINE
        return {
            "model": model,
            "model_version": version,
            "baseline": baseline,
            "mapping": lg.RIDGE_MAPPING if model == lg.RIDGE and score["probability"] is not None else None,
            "rows": dict(record["rows"]),
            "since": score["since"],
            "until": score["until"],
            "weeks": score["weeks"],
            "slots": score["slots"],
            "probability": score["probability"],
            "range": score["range"],
            "disagreement": score["disagreement"],
            "gate_met": lg.gate_met(score["n"], score["weeks"], score["slots"]),
            "verdict": None if baseline or not evaluation else evaluation.get("verdict"),
            "evaluation": None if baseline else evaluation,
        }

    @staticmethod
    def _compact(model: str, record: Mapping[str, Any] | None) -> dict[str, Any]:
        """The short record shown beside a live prediction."""
        baseline = model == lg.BASELINE
        rows = dict(record["rows"]) if record else _empty_counts()
        score = record["score"] if record else {"n": 0, "weeks": 0, "slots": 0, "probability": None, "range": None}
        evaluation = None if baseline or not record else record["evaluation"]
        prob, central = score["probability"], score["range"]
        brier = brier_reference = reference = skill = skill_lo = skill_hi = None
        if prob is not None:
            brier = prob["brier"]
            if baseline:
                brier_reference, reference = prob["brier_thirds"], "thirds"
                skill, skill_lo, skill_hi = prob["skill_thirds"], prob["skill_thirds_lo"], prob["skill_thirds_hi"]
            else:
                brier_reference, reference = prob["brier_baseline"], lg.BASELINE
                skill, skill_lo, skill_hi = prob["skill"], prob["skill_lo"], prob["skill_hi"]
        coverage = [{k: c[k] for k in ("level", "n", "inside", "share")} for c in (central or {}).get("coverage", [])]
        return {
            **rows,
            "weeks": score["weeks"],
            "slots": score["slots"],
            "brier": brier,
            "brier_reference": brier_reference,
            "reference": reference,
            "skill": skill,
            "skill_lo": skill_lo,
            "skill_hi": skill_hi,
            "coverage": coverage,
            "gate_met": lg.gate_met(score["n"], score["weeks"], score["slots"]),
            "verdict": evaluation.get("verdict") if evaluation else None,
            "verdict_at": evaluation.get("computed_at") if evaluation else None,
        }

    def _latest(self, now: float, origin: int | None, writer_reason: str | None) -> dict[str, Any]:
        built = self._records or {"current": [], "records": {}}
        case = self._case or {}
        current_case = bool(case) and origin is not None and case.get("origin_time") == origin
        if current_case:
            status, reason = "ready", None
        else:
            status, reason = "unavailable", self._unavailable_reason(now, origin, writer_reason)
        rows = {(row.model, row.horizon_s): row for row in case.get("rows", [])} if current_case else {}
        horizons = []
        for name, horizon in lg.HORIZONS.items():
            models = []
            vectors = []
            listed = [(m, v) for m, v in built["current"] if (m, v, horizon) in built["records"]]
            # a model whose first row came after the records were last built is listed from its row
            listed += [(r.model, r.model_version) for (m, h), r in rows.items()
                       if h == horizon and (r.model, r.model_version) not in listed]  # fmt: skip
            for model, version in listed:  # a model that never has rows at this horizon is not listed there
                record = built["records"].get((model, version, horizon))
                row = rows.get((model, horizon))
                if row is not None and row.model_version != version:
                    row = None
                models.append(self._model_entry(model, version, row, record))
                if row is not None and row.probabilities is not None:
                    vectors.append(row.probabilities)
            entry: dict[str, Any] = {"horizon": name, "horizon_s": horizon, "target_time": None, "eligible": None,
                                     "skip_reason": None, "ref_price": None, "dead_zone": None, "neutral_low": None,
                                     "neutral_high": None, "disagreement": None, "models": models}  # fmt: skip
            if current_case:
                assert origin is not None
                skip = lg.eligible(origin, horizon)
                base = rows.get((lg.BASELINE, horizon))
                known = self._reasons.get(name) if self._origin == origin else None
                entry.update(target_time=origin + horizon, eligible=skip is None,
                             skip_reason=skip or (None if base is not None else known))  # fmt: skip
                if base is not None:
                    entry.update(
                        ref_price=_r(base.ref_price, 2),
                        dead_zone=_r(base.dead_zone, 9),
                        neutral_low=_r(base.ref_price * math.exp(-base.dead_zone), 2),
                        neutral_high=_r(base.ref_price * math.exp(base.dead_zone), 2),
                        disagreement=_r(lg.disagreement(vectors), 6),
                    )
            horizons.append(entry)
        return {
            "status": status,
            "reason": reason,
            "origin_time": case.get("origin_time") if current_case else None,
            "last_close": origin,
            "written_at": case.get("written_at") if current_case else None,
            "horizons": horizons,
        }

    def _unavailable_reason(self, now: float, origin: int | None, writer_reason: str | None) -> str:
        if writer_reason is not None:
            return writer_reason
        if origin is None:
            return NO_CANDLES
        if lg.eligible(origin, lg.STEP) == lg.ORIGIN_CLOSED:
            return MARKET_CLOSED
        if origin == self._origin and self._reasons:
            kinds = set(self._reasons.values())
            if len(self._reasons) == len(lg.HORIZONS):
                for word in (lg.INSUFFICIENT_HISTORY, lg.DEGENERATE_SAMPLE):
                    if word in kinds:
                        return word
                return MARKET_CLOSED
        if now - origin > lg.MAX_WRITE_DELAY_S:
            return LATE if self._wrote_any else WAITING_FIRST_CLOSE
        return WAITING_FIRST_CLOSE

    def _model_entry(self, model: str, version: str, row: lg.Row | None, record: Mapping[str, Any]) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "model": model, "model_version": version, "baseline": model == lg.BASELINE, "p": None, "largest": None,
            "native": None, "range": None, "band": None, "n_samples": None, "sample_from": None, "sample_slots": None,
            "thin_tail": None, "measured": None, "record": self._compact(model, record),
        }  # fmt: skip
        if row is None:
            return entry
        p = row.probabilities
        if p is not None:
            entry["p"] = {"up": _r(p[0], 6), "neutral": _r(p[1], 6), "down": _r(p[2], 6)}
            entry["largest"] = lg.largest_class(*p)
            prob = record["score"]["probability"] if record else None
            entry["measured"] = lg.measured(prob["reliability"] if prob else None, p)
            if row.detail.get("mapping"):
                entry["native"] = {"up_probability": _r(row.detail.get("up_probability"), 6),
                                   "direction": row.detail.get("direction"), "mapping": row.detail.get("mapping")}  # fmt: skip
        quantiles = (row.q025, row.q16, row.q50, row.q84, row.q975)
        if any(q is not None for q in quantiles):
            entry["range"] = {name: _r(q, 2) for name, q in zip(("q025", "q16", "q50", "q84", "q975"), quantiles)}
        if row.band_low is not None and row.band_high is not None:
            entry["band"] = {"low": _r(row.band_low, 2), "high": _r(row.band_high, 2), "level": row.band_level}
        entry.update(n_samples=row.n_samples, sample_from=row.sample_from, sample_slots=row.sample_slots,
                     thin_tail=lg.thin_tail(row.sample_slots))  # fmt: skip
        return entry
