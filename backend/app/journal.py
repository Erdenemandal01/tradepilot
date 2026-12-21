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
only read by GET /api/outcomes ("shadow"). E1's block also counts toward its
pre-registered decision rule (``e1_block``; docs/prereg/2026-12-21-e1-decision.*),
evaluated once offline by backend/scripts/evaluate_e1.py, never by the server.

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

Signal quality (schema 5, ``core/quality.py``): every row newly written gets one row in
``signal_diagnostics``, in the same transaction and never rewritten: point-in-time context of the
signal (closed candles by its own close only) and the shadow variant S1 «Swing-ийн эхний дохио»
(definition A, frozen in docs/prereg/2026-12-10-s1-swing-first.md). The anchor of a BUY is the last
M15 swing low (k = 2) confirmed by the signal's close, of a SELL the last swing high; ``rep_index``
= 1 + the rows of the same feed, rules version and side (any origin) with ``since <= signal_time <
t``, counted inside the insert's transaction (a replay row dropped as DUPLICATE is never written and
never counted). ``s1`` = 1 for the first signal after the swing is confirmed, 0 for a later one, and
NULL when the row cannot be judged (``s1_reason``: ``no_anchor``, ``hole`` = a missing candle from
two candles before the pivot to the signal candle, ``no_decided_at``, ``span`` = decided too long
after the anchor for the journal to hold every row since, ``journal_gap`` = a write of this feed
failed in this process inside the span). S1 is never announced: no card, notification, email,
marker or tab title; it is read only by GET /api/quality. A file of schema 4 (or older) is migrated
as before (a backup ``<name>.v4-backup-<time>`` first, one transaction, idempotent) and gets the
empty table; the tracker writes ``diagnostics.started_at`` and ``selection.S1.started_at`` once into
``meta``, back-fills the rows inside its first frame (``backfilled`` = 1, never in the forward
sample) and writes ``selection.S1.evaluation`` once, frozen, when the forward sample first holds
the pre-registered number of closed S1 trades.

Late fill: a live or late row decided more than ``quality.LATE_FILL_TOLERANCE`` seconds after its
close is simulated with ``entry_from`` = its decision time (stored in its diagnostics row): nothing
that traded before the signal was announced fills it. Rows written before schema 5 keep the old
rule (not rewritten); the E1 shadow outcome is computed exactly as before.

Extra outcome measures (``core/realistic.py``, «Илүү бодит нөхцөлөөр тооцвол», 2026-12-21; never announced): the
same signal simulated with the order working only from 120 s after its decision (``react120``), on broker hours
(``hours``: ``core.sessions.calendar_closed``) and both, from the archived candles (``position_candles``), each kept
in ``realistic_outcomes`` and shown beside the stored outcome, paired with it, each origin apart, never in place of
it. Its own M1 candles go to ``realistic_fine_candles``; both tables are created when missing, without a schema bump
(``user_version`` stays 6, an older build ignores them). The tracker works them out last in each update, only when
switched on (``Tracker(realistic=True)``), with its own M1 budget, back-off and pause: it reads main's M1 candles and
pause, and never writes ``fine_candles``, ``fine_windows`` or the main M1 state, so no main or E1 outcome, no
``outcome_at`` and no chart position moves because of it. S1, E1, chart positions and the existing statistics never
read these tables; GET /api/outcomes shows them as ``realistic``.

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

import codecs
import functools
import json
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

from backend.app import e1_prereg
from backend.app.core import e1rule as er
from backend.app.core import filters as fl
from backend.app.core import outcome_record as orc
from backend.app.core import quality as qa
from backend.app.core import realistic as rz
from backend.app.core import serial_positions
from backend.app.core import sessions
from backend.app.core import shadow as shd
from backend.app.core import simulate as sim
from backend.app.core import swing as sw
from backend.app.core.signal import BUY, SELL
from backend.app.datasource.base import DataSource, DataSourceError

log = logging.getLogger("tradepilot.journal")

# 2: every key carries the feed (source, symbol, signal timeframe); email status. 3: shadow outcomes. 4: grades.
# 5: signal diagnostics and the S1 shadow selection. 6: closed candles for the chart's TP/SL simulation.
SCHEMA_VERSION = 6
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


# Schema 5: one diagnostics row per (feed, signal id), written with the signal row and never changed.
# The columns a diagnostics row holds, in table order (the key columns come first in the table).
DIAG_COLUMNS = (
    "diag_version", "computed_at", "backfilled", "context_complete", "incomplete_reason",
    "swing_def", "swing_time", "swing_price", "swing_since", "swing_hole", "swing_rep_index", "swing_index_complete",
    "s1", "s1_reason", "run_first_close",
    "any_pivot_since", "any_pivot_rep_index", "leg_rep_index", "swing_formed_closed", "swing_span_closed",
    "m15_structure", "m15_structure_reason", "h1_structure",
    "bull_zone_dist_atr", "bull_zone_state", "bull_zone_known_at",
    "bear_zone_dist_atr", "bear_zone_state", "bear_zone_known_at",
    "ny_hour", "ny_session", "atr_baseline", "atr_ratio", "atr_regime",
    "news_window", "news_event_ids", "news_mode", "news_calendar", "entry_from",
)  # fmt: skip
_DIAG_KINDS = {
    "diag_version": "INTEGER NOT NULL", "computed_at": "REAL NOT NULL", "backfilled": "INTEGER NOT NULL",
    "context_complete": "INTEGER NOT NULL", "swing_def": "TEXT NOT NULL", "swing_price": "REAL",
    "bull_zone_dist_atr": "REAL", "bear_zone_dist_atr": "REAL", "atr_baseline": "REAL", "atr_ratio": "REAL",
}  # fmt: skip
_DIAG_TEXT = (
    "incomplete_reason", "s1_reason", "m15_structure", "m15_structure_reason", "h1_structure", "bull_zone_state",
    "bear_zone_state", "ny_session", "atr_regime", "news_window", "news_event_ids", "news_mode", "news_calendar",
)  # fmt: skip
_DIAG_TABLE = (
    "CREATE TABLE signal_diagnostics (\n"
    "    source TEXT NOT NULL, source_symbol TEXT NOT NULL, timeframe TEXT NOT NULL, id TEXT NOT NULL,\n    "
    + ",\n    ".join(
        f"{name} {_DIAG_KINDS.get(name, 'TEXT' if name in _DIAG_TEXT else 'INTEGER')}" for name in DIAG_COLUMNS
    )
    + ",\n    PRIMARY KEY (source, source_symbol, timeframe, id)\n)"
)
_V5_STEPS: list[tuple[str, tuple[Any, ...]]] = [(_DIAG_TABLE, ())]
_POSITION_CANDLES = """
CREATE TABLE position_candles (
    source TEXT NOT NULL, source_symbol TEXT NOT NULL, timeframe TEXT NOT NULL,
    time INTEGER NOT NULL, open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL, close REAL NOT NULL,
    PRIMARY KEY (source, source_symbol, timeframe, time)
) WITHOUT ROWID"""
# The extra outcome measures (core/realistic.py): two tables created when missing, no schema bump (see _conn).
REALISTIC_FINE_PER_UPDATE = 3  # the measures' own M1 requests at most per update (main's budget is apart)
# Archived candles from a signal's time handed to a measure: the worst 96-open-candle span of 2020-2035 on the
# calendar is 4.22 days (the longest closure is 305 candles = 76.25 h).
REALISTIC_SPAN = 10 * 86_400
REALISTIC_BACKOFF_KEPT = 10_000  # failed M1 windows of the measures remembered in memory at most
REALISTIC_NOTE = (
    "additional measures beside the stored outcome (fill from the close); never replace it, never "
    "announced; each origin apart; descriptive, not a test"
)
_REALISTIC_TABLE = """CREATE TABLE IF NOT EXISTS realistic_outcomes (
    source TEXT NOT NULL, source_symbol TEXT NOT NULL, timeframe TEXT NOT NULL, id TEXT NOT NULL,
    measure TEXT NOT NULL, version INTEGER NOT NULL, entry_from INTEGER,
    state TEXT, fill_price REAL, fill_time INTEGER, stop_loss REAL, take_profit REAL, exit_price REAL,
    exit_time INTEGER, exit_reason TEXT, gross_r REAL, net_r REAL, costs REAL, resolved_by TEXT,
    uncertain_reason TEXT, uncertain_time INTEGER, closed_candles_held INTEGER, cost_usd REAL, outcome_at REAL,
    PRIMARY KEY (source, source_symbol, timeframe, id, measure)) WITHOUT ROWID"""
_REALISTIC_FINE_TABLE = """CREATE TABLE IF NOT EXISTS realistic_fine_candles (
    source TEXT NOT NULL, source_symbol TEXT NOT NULL, feed_timeframe TEXT NOT NULL, time INTEGER NOT NULL,
    open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL, close REAL NOT NULL,
    PRIMARY KEY (source, source_symbol, feed_timeframe, time)) WITHOUT ROWID"""
_REALISTIC_TABLES = (("realistic_outcomes", _REALISTIC_TABLE), ("realistic_fine_candles", _REALISTIC_FINE_TABLE))
# What's stored of one measure (besides its key): its version and order start, the outcome columns as the main
# outcome's, the closed candles a broker-hours trade waited through (None for react120), the cost and the moment.
REALISTIC_COLUMNS = ("version", "entry_from", *OUTCOME_COLUMNS, "closed_candles_held", "cost_usd", "outcome_at")
# What's shown of one measure per row (GET /api/outcomes rows[i].realistic), priced at the answer's cost.
REALISTIC_API_COLUMNS = (
    "state", "entry_from", "fill_price", "fill_time", "exit_price", "exit_time", "exit_reason", "net_r", "resolved_by",
    "uncertain_reason", "uncertain_time", "closed_candles_held",
)  # fmt: skip
# What ``core.quality.diagnostics`` gives, by column (everything else is the journal's own).
_FROM_QUALITY = (
    "diag_version", "context_complete", "incomplete_reason", "swing_def", "swing_time", "swing_price", "swing_since",
    "swing_hole", "any_pivot_since", "swing_formed_closed", "swing_span_closed", "m15_structure", "m15_structure_reason",
    "bull_zone_dist_atr", "bull_zone_state", "bull_zone_known_at", "bear_zone_dist_atr", "bear_zone_state",
    "bear_zone_known_at", "ny_hour", "ny_session", "atr_baseline", "atr_ratio", "atr_regime",
)  # fmt: skip
DIAG_STARTED_KEY = "diagnostics.started_at"  # meta: when this file started keeping diagnostics (written once)
S1_STARTED_KEY = "selection.S1.started_at"  # meta: the start of S1's forward sample (written once)
# meta: when this file's live filter started using core.sessions.calendar_closed (gold's hours with US summer time and
# holidays) in place of pricecheck.probably_closed (written once; S1 pre-registration addendum 2)
MARKET_HOURS_KEY = "market_hours.calendar_since"
S1_EVALUATION_KEY = "selection.S1.evaluation"  # meta: the one frozen evaluation (JSON, written once, never recomputed)
# meta: the feed S1's forward sample belongs to (JSON, written once with the start). The pre-registration covers one
# feed and C0 rules_version 1 (its section 5): rows of another feed or rules version are never pooled with these.
S1_FEED_KEY = "selection.S1.feed"
S1_RULES_VERSION = 1
# Why a row's s1 is NULL (it cannot be judged): ``quality.ineligible_reason`` in its frozen order (no_anchor,
# hole, no_decided_at, span = decided_at - since >= quality.SPAN_SECONDS, journal_gap), or ``error`` when the
# frame's swings could not be read at all.
S1_ERROR = "error"
S1_REASONS = (*qa.INELIGIBLE_REASONS, S1_ERROR)
NEWS_WINDOWS = ("in_window", "clear", "unknown")
NEWS_CALENDARS = ("ok", "unavailable", "off")
GAPS_KEPT = 10_000  # signal times of failed journal writes remembered by one process
PREREG_FILE = qa.PREREG_FILE
PREREG_SHA_PATH = Path(__file__).resolve().parents[2] / "docs" / "prereg" / f"{qa.PREREG_NAME}.sha256"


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
    """Bring the file to the current schema. Return the backup copy, or None when no copy was needed.

    Schema 1 kept no feed in its keys. Its rows get the current feed where they had none (a signal row
    of schema 1 already names its source, symbol and timeframe and keeps them); a kept M1 candle that
    names another source keeps that source with an unknown symbol (''), so this feed never uses it.
    Schema 3 adds the shadow outcomes and the meta table (empty). Schema 4 adds the grade columns:
    existing rows become legacy B ``before_phase8`` and ``grades.started_at`` is written once. Schema 5
    adds the empty ``signal_diagnostics`` table (no back-fill here, no meta key: the tracker writes
    those). Schema 6 retains same-feed closed candles for chart positions that can outlive the
    rolling feed. One transaction follows the SQLite backup. A newer schema is refused.
    """
    version = int(db.execute("PRAGMA user_version").fetchone()[0])
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if version > SCHEMA_VERSION:
        raise RuntimeError(f"the journal file has schema {version}; this program knows up to {SCHEMA_VERSION}")
    if version == SCHEMA_VERSION:
        return None
    finish = [(_POSITION_CANDLES, ()), (f"PRAGMA user_version = {SCHEMA_VERSION}", ())]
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
                *_V5_STEPS,
                *finish,
            ],
        )
        return None
    copy = _backup(db, path, clock(), max(version, 1))
    if version == 5:
        _transaction(db, finish)
        return copy
    if version == 4:
        _transaction(db, [*_V5_STEPS, *finish])
        return copy
    if version == 3:
        _transaction(db, [*_V4_COLUMNS, *_v4_fill(clock()), *_V5_STEPS, *finish])
        return copy
    if version == 2:
        _transaction(db, [*_V3_STEPS, *_V4_COLUMNS, *_v4_fill(clock()), *_V5_STEPS, *finish])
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
        *_V5_STEPS,
        *finish,
    ]
    _transaction(db, steps)
    return copy


def add_realistic_tables(db: sqlite3.Connection) -> bool:
    """The extra measures' two tables, created in one transaction when ``sqlite_master`` lacks one (no schema bump:
    an older build ignores them). A file that has both gets no write. True when something was created."""
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    missing = [(sql, ()) for name, sql in _REALISTIC_TABLES if name not in tables]
    if missing:
        _transaction(db, missing)
    return bool(missing)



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
        self._positions_cache: tuple[tuple[int, int, int, float], dict[str, Any]] | None = None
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

    def _entry_cutoff_prefix(self) -> str:
        return "selective.entry_until." + json.dumps(self._key(), separators=(",", ":")) + "."

    def entry_cut_ids(self) -> set[str]:
        """Ids of this feed's rows whose main (C0) outcome has an entry deadline: a meta key
        ``_entry_cutoff_prefix() + id``, written when the selective mode cancels a waiting order."""
        prefix = self._entry_cutoff_prefix()
        with self._lock:
            found = self._conn().execute(
                "SELECT key FROM meta WHERE substr(key, 1, ?) = ?", (len(prefix), prefix)
            ).fetchall()
        return {row[0][len(prefix):] for row in found}

    def cancel_pending_entries(self, at: float) -> None:
        """Persist the first strict-mode cancellation of each legacy reservation on this feed."""
        with self._lock:
            self._conn().execute(
                f"INSERT OR IGNORE INTO meta (key,value) SELECT ? || id, ? FROM signals WHERE {FEED_KEY} "
                "AND expires_at > ? AND fill_time IS NULL AND (state IS NULL OR state IN (?,?))",
                (self._entry_cutoff_prefix(), repr(at), *self._key(), at, sim.PENDING_ENTRY, sim.UNCERTAIN),
            )

    def _conn(self) -> sqlite3.Connection:
        if self._db is None:
            key = self._key()
            self.path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
            db.row_factory = sqlite3.Row
            try:
                self.backup = migrate(db, self.path, Feed(*key))
                add_realistic_tables(db)  # the extra measures' tables, only when missing (no schema bump)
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
                self._positions_cache = None

    # --- signals --------------------------------------------------------------------------

    def record(self, rows: Iterable[dict[str, Any]]) -> int:
        """Write new signal rows; a row whose id is there already is left exactly as it is. Returns how many were new.

        A row the history replay found (origin ``replay``) is written only when no row of the same
        rules version and side was still valid at its time (``filters.decide``'s DUPLICATE test
        against what was really recorded). The replay after a restart starts without the signal
        sent before its first candle, so it can call "sent" a candle the running feed had blocked
        as DUPLICATE; the journal holds what was sent, and such a candle gets no row.

        A row that carries ``diag`` (``Tracker.row_for``) and is newly written also gets its diagnostics
        row, in the same transaction: the S1 / any-pivot / leg repetition indices are counted here, after
        the DUPLICATE test, so a row never written is never counted, and rows of the same batch with an
        earlier ``signal_time`` count (the batch is written oldest first). An existing id gets nothing new.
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
            written = 0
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
                    if db.execute(insert, values).rowcount != 1:
                        continue  # the id is there already: left exactly as it is, diagnostics too
                    written += 1
                    if row.get("diag") is not None:
                        self._insert_diagnostics(db, key, row, row["diag"], decided_by=None)
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
            return written

    @staticmethod
    def _times(db: sqlite3.Connection, key: tuple[str, str, str], row: dict[str, Any], where: str, args: tuple[Any, ...],
               decided_by: float | None) -> list[int]:  # fmt: skip
        """``signal_time`` of the rows of the feed, the row's rules version and side that match ``where`` (any
        origin); with ``decided_by`` only those decided by then (or with no decision time: legacy rows)."""
        query = f"SELECT signal_time FROM signals WHERE {FEED_KEY} AND rules_version = ? AND side = ? AND {where}"
        values: tuple[Any, ...] = (*key, int(row["rules_version"]), row["side"], *args)
        if decided_by is not None:
            query += " AND (decided_at IS NULL OR decided_at <= ?)"
            values = (*values, float(decided_by))
        return [int(found[0]) for found in db.execute(query, values).fetchall()]

    def _rep_index(self, db: sqlite3.Connection, key: tuple[str, str, str], row: dict[str, Any], since: Any,
                   decided_by: float | None) -> int | None:  # fmt: skip
        """``quality.rep_index``: 1 + the same-side rows with ``since <= signal_time < t``; None without ``since``."""
        if since is None:
            return None
        t = int(row["signal_time"])
        found = self._times(db, key, row, "signal_time >= ? AND signal_time < ?", (int(since), t), decided_by)
        return qa.rep_index(int(since), t, found)

    def _insert_diagnostics(
        self, db: sqlite3.Connection, key: tuple[str, str, str], row: dict[str, Any], diag: dict[str, Any],
        decided_by: float | None,
    ) -> bool:  # fmt: skip
        """Write one row's diagnostics (insert once: an existing one is never changed). The repetition
        indices are 1 + the rows with ``since <= signal_time < t`` (S1: the swing anchor, B: the last pivot
        of either kind) or of the same ``leg_id`` before ``t`` (C). ``decided_by``: count only rows
        decided by then (the back-fill and the audit; None for a row being inserted now). ``s1`` is
        ``quality.s1_value``: NULL for a row that cannot be judged, never 0."""
        t = int(row["signal_time"])
        values = {name: diag.get(name) for name in DIAG_COLUMNS}
        values["swing_rep_index"] = self._rep_index(db, key, row, values.get("swing_since"), decided_by)
        values["any_pivot_rep_index"] = self._rep_index(db, key, row, values.get("any_pivot_since"), decided_by)
        leg = row.get("leg_id")
        values["leg_rep_index"] = (
            None if leg is None else 1 + len(self._times(db, key, row, "leg_id = ? AND signal_time < ?", (leg, t), decided_by))
        )
        reason = values.get("s1_reason")
        if reason is None and values["swing_rep_index"] is None:
            reason = values["s1_reason"] = qa.NO_ANCHOR
        values["s1"] = None if reason is not None else qa.s1_value(None, values["swing_rep_index"])
        columns = ("source", "source_symbol", "timeframe", "id", *DIAG_COLUMNS)
        cursor = db.execute(
            f"INSERT INTO signal_diagnostics ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)}) "
            "ON CONFLICT(source, source_symbol, timeframe, id) DO NOTHING",
            (*key, row["id"], *(values[name] for name in DIAG_COLUMNS)),
        )
        return cursor.rowcount == 1

    def record_diagnostics(self, pairs: Iterable[tuple[dict[str, Any], dict[str, Any]]]) -> int:
        """The back-fill: diagnostics for rows already in the file that have none (``(row, diag)``, the row
        as stored). Indices count only rows decided by the row's own ``decided_at`` (the audit rule). Rows
        that have diagnostics already are left alone. Returns how many were written."""
        pairs = sorted(pairs, key=lambda pair: int(pair[0]["signal_time"]))
        if not pairs:
            return 0
        with self._lock:
            key = self._key()
            db = self._conn()
            written = 0
            db.execute("BEGIN")
            try:
                for row, diag in pairs:
                    decided = row.get("decided_at")
                    written += self._insert_diagnostics(
                        db, key, row, diag, decided_by=math.inf if decided is None else float(decided)
                    )
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
            return written

    def existing_ids(self, row_ids: Iterable[str]) -> set[str]:
        """Which of these ids this feed has already."""
        wanted = list(dict.fromkeys(row_ids))
        found: set[str] = set()
        with self._lock:
            key = self._key()
            for start in range(0, len(wanted), 400):
                chunk = wanted[start : start + 400]
                rows = self._conn().execute(
                    f"SELECT id FROM signals WHERE {FEED_KEY} AND id IN ({', '.join('?' for _ in chunk)})", (*key, *chunk)
                ).fetchall()
                found.update(row[0] for row in rows)
        return found

    def diagnostics(self, row_id: str) -> dict[str, Any] | None:
        """One row's stored diagnostics, or None."""
        with self._lock:
            row = self._conn().execute(
                f"SELECT * FROM signal_diagnostics WHERE {FEED_KEY} AND id = ?", (*self._key(), row_id)
            ).fetchone()
        return None if row is None else dict(row)

    def missing_diagnostics(self, start: int, end: int) -> list[dict[str, Any]]:
        """This feed's rows with ``signal_time`` in ``[start, end]`` that have no diagnostics row, oldest first."""
        with self._lock:
            src, sym, tf = self._key()
            found = self._conn().execute(
                "SELECT s.* FROM signals s LEFT JOIN signal_diagnostics d ON d.source = s.source "
                "AND d.source_symbol = s.source_symbol AND d.timeframe = s.timeframe AND d.id = s.id "
                "WHERE s.source = ? AND s.source_symbol = ? AND s.timeframe = ? AND d.id IS NULL "
                "AND s.signal_time >= ? AND s.signal_time <= ? ORDER BY s.signal_time, s.id",
                (src, sym, tf, int(start), int(end)),
            ).fetchall()
        return [dict(row) for row in found]

    def audit_rep_index(self, row_id: str) -> int | None:
        """The S1 repetition index of a stored row worked out again from the file as it is now, counting only
        rows decided by the row's own decision time (the pre-registered audit). None without an anchor.
        A difference from the stored value is reported by the caller and never written back."""
        with self._lock:
            key = self._key()
            db = self._conn()
            row = db.execute(f"SELECT * FROM signals WHERE {FEED_KEY} AND id = ?", (*key, row_id)).fetchone()
            diag = db.execute(
                f"SELECT swing_since FROM signal_diagnostics WHERE {FEED_KEY} AND id = ?", (*key, row_id)
            ).fetchone()
            if row is None or diag is None or diag[0] is None:
                return None
            decided = row["decided_at"]
            return self._rep_index(db, key, dict(row), diag[0], math.inf if decided is None else float(decided))

    def quality_rows(self, start: int | None = None, end: int | None = None, side: str | None = None) -> list[dict[str, Any]]:
        """This feed's rows with ``signal_time`` in ``[start, end)`` and the side, oldest first, each with its
        diagnostics columns (None without a diagnostics row) and ``has_diag``."""
        diag = ", ".join(f"d.{name} AS {name}" for name in DIAG_COLUMNS)
        where, args = "", []
        if start is not None:
            where, args = where + " AND s.signal_time >= ?", [*args, int(start)]
        if end is not None:
            where, args = where + " AND s.signal_time < ?", [*args, int(end)]
        if side is not None:
            where, args = where + " AND s.side = ?", [*args, side]
        with self._lock:
            src, sym, tf = self._key()
            found = self._conn().execute(
                f"SELECT s.*, {diag}, d.id IS NOT NULL AS has_diag FROM signals s LEFT JOIN signal_diagnostics d "
                "ON d.source = s.source AND d.source_symbol = s.source_symbol AND d.timeframe = s.timeframe AND d.id = s.id "
                f"WHERE s.source = ? AND s.source_symbol = ? AND s.timeframe = ?{where} ORDER BY s.signal_time, s.id",
                (src, sym, tf, *args),
            ).fetchall()
        return [dict(row) for row in found]

    # --- meta keys written once ------------------------------------------------------------------

    def meta_once(self, key: str, value: str) -> str:
        """Write ``key`` once (the first time); always return the stored value."""
        with self._lock:
            db = self._conn()
            db.execute("INSERT OR IGNORE INTO meta (key, value) VALUES (?, ?)", (key, value))
            return str(db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()[0])

    def meta_value(self, key: str) -> str | None:
        with self._lock:
            row = self._conn().execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row[0])

    def diagnostics_started_at(self) -> float | None:
        """When this file started keeping diagnostics, or None before the tracker first ran with schema 5."""
        value = self.meta_value(DIAG_STARTED_KEY)
        return None if value is None else float(value)

    def s1_started_at(self) -> float | None:
        """The start of S1's forward sample, or None before the tracker first ran with schema 5."""
        value = self.meta_value(S1_STARTED_KEY)
        return None if value is None else float(value)

    def start_s1(self, at: str) -> None:
        """S1's start and the feed its forward sample belongs to (this journal's feed, rules version
        ``S1_RULES_VERSION``): each written once, in one transaction, never moved. A file whose start was
        written without the feed key (an earlier run of this build) gets the feed of this run."""
        source, symbol, timeframe = self._key()
        feed = json.dumps(
            {"source": source, "source_symbol": symbol, "timeframe": timeframe, "rules_version": S1_RULES_VERSION},
            sort_keys=True,
        )
        with self._lock:
            db = self._conn()
            db.execute("BEGIN")
            try:
                db.execute("INSERT OR IGNORE INTO meta (key, value) VALUES (?, ?)", (S1_STARTED_KEY, at))
                db.execute("INSERT OR IGNORE INTO meta (key, value) VALUES (?, ?)", (S1_FEED_KEY, feed))
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise

    def s1_feed(self) -> dict[str, Any] | None:
        """The feed S1's forward sample belongs to (``source``, ``source_symbol``, ``timeframe``,
        ``rules_version``), or None before the tracker first ran with schema 5."""
        value = self.meta_value(S1_FEED_KEY)
        return None if value is None else dict(json.loads(value))

    def s1_feed_matches(self) -> bool | None:
        """Whether this journal's feed is the one S1's forward sample belongs to; None while none is stored."""
        stored = self.s1_feed()
        if stored is None:
            return None
        return (stored.get("source"), stored.get("source_symbol"), stored.get("timeframe")) == self._key()

    def late_fill_ids(self) -> set[str]:
        """Ids of this feed's rows whose main outcome fills only from their decision (diagnostics ``entry_from``)."""
        with self._lock:
            found = self._conn().execute(
                f"SELECT id FROM signal_diagnostics WHERE {FEED_KEY} AND entry_from IS NOT NULL", self._key()
            ).fetchall()
        return {row[0] for row in found}

    def s1_evaluation(self) -> dict[str, Any] | None:
        """The frozen S1 evaluation, or None before the gate was reached."""
        value = self.meta_value(S1_EVALUATION_KEY)
        return None if value is None else json.loads(value)

    def put_s1_evaluation(self, evaluation: dict[str, Any]) -> bool:
        """Freeze the evaluation: written once; False (and nothing changed) when one is there already."""
        text = json.dumps(evaluation, sort_keys=True, allow_nan=False)
        with self._lock:
            cursor = self._conn().execute(
                "INSERT OR IGNORE INTO meta (key, value) VALUES (?, ?)", (S1_EVALUATION_KEY, text)
            )
            return cursor.rowcount == 1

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

    def save_position_candles(self, frame: pd.DataFrame, now: float) -> None:
        """Archive closed bars while the feed still has them, including late corrections and hole repairs."""
        if frame.empty:
            return
        bars = frame[frame["time"] + sim.BAR_SECONDS <= now]
        if "closed" in bars.columns:
            bars = bars[bars["closed"].astype(bool)]
        if bars.empty:
            return
        key = self._key()
        prices = bars[["time", "open", "high", "low", "close"]].itertuples(index=False, name=None)
        with self._lock:
            db = self._conn()
            db.execute("BEGIN")
            try:
                db.executemany(
                    "INSERT INTO position_candles VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT (source, source_symbol, timeframe, time) DO UPDATE SET "
                    "open=excluded.open, high=excluded.high, low=excluded.low, close=excluded.close "
                    "WHERE (open, high, low, close) != (excluded.open, excluded.high, excluded.low, excluded.close)",
                    ((*key, int(t), float(o), float(h), float(low), float(c)) for t, o, h, low, c in prices),
                )
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise

    def positions(self, now: float, cost_usd: float) -> dict[str, Any]:
        """Chart positions across this feed's entire journal, newest first, observed on closed M15 bars."""
        with self._lock:
            db = self._conn()
            last_close = int(now) // sim.BAR_SECONDS * sim.BAR_SECONDS
            # total_changes covers this connection, data_version catches writes by another process.
            version = (db.total_changes, db.execute("PRAGMA data_version").fetchone()[0], last_close, cost_usd)
            if self._positions_cache and self._positions_cache[0] == version:
                return self._positions_cache[1]
            columns = ["time", "open", "high", "low", "close"]
            data = db.execute(
                f"SELECT time, open, high, low, close FROM position_candles WHERE {FEED_KEY} AND time < ? ORDER BY time",
                (*self._key(), last_close),
            )
            bars = pd.DataFrame.from_records(data.fetchall(), columns=columns)
            observed_at = int(bars["time"].iat[-1]) + sim.BAR_SECONDS if not bars.empty else None
            rows = [dict(row) for row in db.execute(
                "SELECT signals.*, d.entry_from, CAST(m.value AS REAL) AS entry_until FROM signals LEFT JOIN signal_diagnostics AS d "
                "USING (source, source_symbol, timeframe, id) "
                "LEFT JOIN meta m ON m.key = ? || signals.id "
                f"WHERE {FEED_KEY} AND signal_time <= ? ORDER BY signal_time, id",
                (self._entry_cutoff_prefix(), *self._key(), observed_at or 0),
            )]
            candidates = (
                serial_positions.PositionCandidate(
                    signal=_sim_signal(row), score=row["score"],
                    outcome=None if pre_fix_late_fill(row) else priced(row, cost_usd),
                    entry_from=late_fill_from(row["origin"], row["decided_at"], row["signal_time"]),
                )
                for row in rows
            )
            selected = serial_positions.select_positions(
                candidates, bars, now=int(now), costs=sim.Costs(spread=cost_usd), fine=self.fine_candles
            )
            by_id = {row["id"]: row for row in rows}
            body = {
                "feed": _feed_body(self.feed),
                "observed_at": observed_at,
                "rows": [
                    api_row(by_id[result.signal_id], position=result, observed_at=observed_at)
                    for result in reversed(selected[-PAGE_LIMIT_MAX:])
                ],
            }
            self._positions_cache = (version, body)
            return body

    def position_bars(self, before: int) -> pd.DataFrame:
        """This feed's archived M15 candles (``position_candles``) that open before the M15 candle holding
        ``before``, oldest first: columns time, open, high, low, close, as ``positions`` reads them (GET
        /api/outcomes/record proves an uncertain row's slot free on them)."""
        with self._lock:
            found = self._conn().execute(
                f"SELECT time, open, high, low, close FROM position_candles WHERE {FEED_KEY} AND time < ? ORDER BY time",
                (*self._key(), int(before) // sim.BAR_SECONDS * sim.BAR_SECONDS),
            ).fetchall()
        return pd.DataFrame.from_records([tuple(row) for row in found], columns=["time", "open", "high", "low", "close"])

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
        reference touch is not known yet. Each carries ``entry_from`` from its diagnostics row (the late
        fill; None for a row written before schema 5 or without one)."""
        marks = ", ".join("?" for _ in RETRY_REASONS)
        with self._lock:
            src, sym, tf = self._key()
            found = self._conn().execute(
                "SELECT s.*, d.entry_from, CAST(m.value AS REAL) AS entry_until FROM signals s LEFT JOIN signal_diagnostics d "
                "ON d.source = s.source AND d.source_symbol = s.source_symbol AND d.timeframe = s.timeframe AND d.id = s.id "
                "LEFT JOIN meta m ON m.key = ? || s.id "
                "WHERE s.source = ? AND s.source_symbol = ? AND s.timeframe = ? AND (s.state IS NULL OR "
                "(s.signal_time >= ? AND (s.state IN (?, ?) "
                f"OR (s.state = ? AND s.uncertain_reason IN ({marks})) OR s.ref_kind IS NULL))) ORDER BY s.signal_time",
                (self._entry_cutoff_prefix(), src, sym, tf, int(since), sim.PENDING_ENTRY, sim.OPEN,
                 sim.UNCERTAIN, *RETRY_REASONS),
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

    # --- extra outcome measures (core/realistic.py; never announced, never read by S1, E1 or positions) ------------

    def archive_start(self) -> int | None:
        """The open time of this feed's first archived M15 candle (``position_candles``), or None without any."""
        with self._lock:
            row = self._conn().execute(f"SELECT MIN(time) FROM position_candles WHERE {FEED_KEY}", self._key()).fetchone()
        return None if row is None or row[0] is None else int(row[0])

    def archive_candles(self) -> pd.DataFrame:
        """This feed's archived M15 candles, oldest first: time, open, high, low, close, ``closed`` = True."""
        with self._lock:
            found = self._conn().execute(
                f"SELECT time, open, high, low, close FROM position_candles WHERE {FEED_KEY} ORDER BY time", self._key()
            ).fetchall()
        frame = pd.DataFrame([tuple(row) for row in found], columns=["time", "open", "high", "low", "close"])
        frame = frame.astype({"time": "int64", "open": "float64", "high": "float64", "low": "float64", "close": "float64"})
        frame["closed"] = True
        return frame

    def realistic_candidates(self, since: int) -> list[dict[str, Any]]:
        """This feed's live, late and replay rows from ``since`` on, each with ``entry_from`` (its diagnostics) and
        ``entry_until`` (as ``unsettled``): live first, then late, then replay, each newest first."""
        with self._lock:
            src, sym, tf = self._key()
            found = self._conn().execute(
                "SELECT s.*, d.entry_from, CAST(m.value AS REAL) AS entry_until FROM signals s LEFT JOIN signal_diagnostics d "
                "ON d.source = s.source AND d.source_symbol = s.source_symbol AND d.timeframe = s.timeframe AND d.id = s.id "
                "LEFT JOIN meta m ON m.key = ? || s.id "
                "WHERE s.source = ? AND s.source_symbol = ? AND s.timeframe = ? AND s.signal_time >= ? "
                "AND s.origin IN (?, ?, ?) "
                "ORDER BY CASE s.origin WHEN ? THEN 0 WHEN ? THEN 1 ELSE 2 END, s.signal_time DESC, s.id DESC",
                (self._entry_cutoff_prefix(), src, sym, tf, int(since), ORIGIN_LIVE, ORIGIN_LATE, ORIGIN_REPLAY,
                 ORIGIN_LIVE, ORIGIN_LATE),
            ).fetchall()  # fmt: skip
        return [dict(row) for row in found]

    def realistic_outcomes(self) -> dict[str, dict[str, dict[str, Any]]]:
        """Every stored measure of this feed: ``{id: {measure: {REALISTIC_COLUMNS}}}``."""
        with self._lock:
            found = self._conn().execute(
                f"SELECT id, measure, {', '.join(REALISTIC_COLUMNS)} FROM realistic_outcomes WHERE {FEED_KEY}", self._key()
            ).fetchall()
        stored: dict[str, dict[str, dict[str, Any]]] = {}
        for row in found:
            stored.setdefault(row["id"], {})[row["measure"]] = {name: row[name] for name in REALISTIC_COLUMNS}
        return stored

    def save_realistic(self, row_id: str, found: rz.MeasureOutcome, cost_usd: float, at: float) -> None:
        """Write (or replace) one signal's measure, as of ``rz.MEASURE_VERSION``."""
        self.save_realistic_many([(row_id, found, cost_usd, at)])

    def save_realistic_many(self, items: Iterable[tuple[str, rz.MeasureOutcome, float, float]]) -> int:
        """``save_realistic`` for many measures (``(row_id, found, cost_usd, at)``) in one transaction (a first pass
        writes about 1,200 of them: one commit each would take a minute). Returns how many were written."""
        columns = ("source", "source_symbol", "timeframe", "id", "measure", *REALISTIC_COLUMNS)
        sql = f"INSERT OR REPLACE INTO realistic_outcomes ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})"
        with self._lock:
            key = self._key()
            values = []
            for row_id, found, cost_usd, at in items:
                data = found.result.to_dict()
                values.append((
                    *key, row_id, found.measure, rz.MEASURE_VERSION, None if found.entry_from is None else int(found.entry_from),
                    *(data.get(n) for n in OUTCOME_COLUMNS),
                    None if found.closed_candles_held is None else int(found.closed_candles_held), float(cost_usd), float(at),
                ))  # fmt: skip
            if not values:
                return 0
            db = self._conn()
            db.execute("BEGIN")
            try:
                db.executemany(sql, values)
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
            return len(values)

    def realistic_fine(self, start: int, end: int) -> pd.DataFrame:
        """The measures' own M1 candles in ``[start, end)`` (``realistic_fine_candles``), ``closed`` = True."""
        with self._lock:
            found = self._conn().execute(
                f"SELECT time, open, high, low, close FROM realistic_fine_candles WHERE {FINE_KEY} "
                "AND time >= ? AND time < ? ORDER BY time",
                (*self._key(), int(start), int(end)),
            ).fetchall()
        frame = pd.DataFrame([tuple(row) for row in found], columns=["time", "open", "high", "low", "close"])
        frame["closed"] = True
        return frame

    def save_realistic_fine(self, frame: pd.DataFrame) -> None:
        """Keep M1 candles fetched for the measures (never main's ``fine_candles``)."""
        with self._lock:
            key = self._key()
            rows = [(*key, int(r.time), float(r.open), float(r.high), float(r.low), float(r.close)) for r in frame.itertuples()]
            db = self._conn()
            db.execute("BEGIN")
            try:
                db.executemany(
                    "INSERT OR REPLACE INTO realistic_fine_candles (source, source_symbol, feed_timeframe, time, open, "
                    "high, low, close) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    rows,
                )
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise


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
        selective_only: bool = False,
        realistic: bool = False,
        realistic_closed: Callable[[float], bool] = sessions.calendar_closed,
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
        self._entry_cutoff = clock() if selective_only else None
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
        # Signal quality (schema 5): the start keys are written once on the first update; the close of the
        # newest candle of this process's first frame (single-run sensitivity); the signal times of journal
        # writes that failed in this process (S1 ``journal_gap``); the back-fill runs once per process; the
        # frozen evaluation is looked for until it exists.
        self._quality_ready = False
        self.run_first_close: int | None = None
        self._gaps: list[int] = []
        self._backfilled = False
        self._evaluated = False
        # The extra outcome measures (core/realistic.py), off unless asked for: worked out last in each update on the
        # archived candles, with their own M1 state, budget and in-memory back-off ({window start: (tries, next try)});
        # main's M1 state is read (its pause, its last request), never written. ``realistic_closed`` is the calendar.
        self.realistic = bool(realistic)
        self._realistic_closed = realistic_closed
        self._realistic_fine = _FineState()
        self._realistic_backoff: dict[int, tuple[int, float]] = {}
        journal.bind(Feed(source.name, source.symbol, timeframe))

    # --- writing ---------------------------------------------------------------------------

    def prepare_entry_cutoff(self) -> None:
        """Cancel existing unfilled legacy orders before refreshing prices, even if the feed is offline."""
        cutoff = self._entry_cutoff
        if cutoff is not None:
            if self.journal.path.is_file():
                self.journal.cancel_pending_entries(cutoff)
            self._entry_cutoff = None  # each affected reservation now carries its own durable deadline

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
        self,
        decision: fl.Decision,
        frame: pd.DataFrame,
        origin: str,
        decided_at: float,
        grade: dict[str, Any] | None = None,
        news: dict[str, Any] | None = None,
        *,
        diagnose: bool = True,
    ) -> dict[str, Any]:
        """The journal row of a sent decision (levels as decided; leg id and F1 / F2 as of its own time;
        the grade as fixed when it was decided). With ``diagnose`` it also carries ``diag``: the point-in-time
        diagnostics written with the row when it is new (``core.quality``, the H1 structure, the news
        context as known at the decision, the S1 eligibility and the late-fill ``entry_from``)."""
        result = decision.result
        levels = result.levels
        assert decision.sent and levels is not None and result.signal_time is not None and result.expires_at is not None
        at = int(result.signal_time)
        if grade is None:  # graded at the decision: a replayed row at its close, others when decided
            grade = self.grade_for(decision, float(at) if origin == ORIGIN_REPLAY else float(decided_at))
        leg_id: str | None = None
        f1 = f2 = None
        state: sw.SwingState | None = None
        try:
            leg_id = sw.leg_ids_as_sent(frame, [at])[0]
            state = sw.swing_state(frame, at)
            f1, f2 = int(sw.agrees_f1(str(result.signal), state)), int(sw.agrees_f2(str(result.signal), state))
        except (ValueError, KeyError, IndexError) as error:  # too few candles for the swing view: left empty
            log.info("journal: no swing view for %s: %s", at, error)
        extra: dict[str, Any] = {}
        if diagnose:
            extra["diag"] = self.diagnostics_for(
                frame, at, str(result.signal), float(levels.entry), _finite(result.indicators.get("atr")),
                origin=origin, decided_at=decided_at, h1=None if state is None else state.h1.state, news=news,
            )  # fmt: skip
        return {
            **extra,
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

    # --- signal quality (schema 5; never announced) ----------------------------------------------

    def diagnostics_for(
        self,
        frame: pd.DataFrame,
        t: int,
        side: str,
        entry: float,
        atr: float | None,
        *,
        origin: str | None,
        decided_at: float | None,
        h1: str | None,
        news: dict[str, Any] | None,
        backfilled: bool = False,
    ) -> dict[str, Any]:
        """One row's diagnostics columns (the repetition indices and ``s1`` are added by ``Journal.record``).

        Everything is judged at ``t`` from the frame's candles closed by then (``core.quality``). A field
        that cannot be worked out stays None and never costs the row; the S1 anchor is looked for on its
        own when the rest fails, so S1 eligibility never depends on the other diagnostics."""
        diag: dict[str, Any] = {name: None for name in DIAG_COLUMNS}
        diag.update(
            diag_version=qa.DIAG_VERSION, computed_at=float(self._clock()), backfilled=int(bool(backfilled)),
            context_complete=0, swing_def=qa.SWING_DEF, run_first_close=self.run_first_close, h1_structure=h1,
        )  # fmt: skip
        diag.update(_news_columns(news))
        if not backfilled:
            diag["entry_from"] = late_fill_from(origin, decided_at, t)
        swing_failed = False
        try:
            found = qa.diagnostics(frame, t, side, entry, atr).to_dict()
            for name in _FROM_QUALITY:
                if name in found:
                    diag[name] = _plain(found[name])
        except Exception as error:  # noqa: BLE001 - a diagnostic never costs a row
            log.warning("journal: no diagnostics for %s (%s)", t, type(error).__name__)
            diag["incomplete_reason"] = S1_ERROR
            try:
                diag.update(_anchor_only(frame, t, side))
            except Exception as error2:  # noqa: BLE001
                log.warning("journal: no swing anchor for %s (%s)", t, type(error2).__name__)
                swing_failed = True
        diag["context_complete"] = int(bool(diag["context_complete"]))
        diag["swing_def"] = diag["swing_def"] or qa.SWING_DEF
        since = diag["swing_since"]
        diag["swing_index_complete"] = int(bool(qa.index_complete(decided_at, since)))
        if swing_failed:
            diag["s1_reason"] = S1_ERROR
        else:
            gap = since is not None and any(int(since) <= at < int(t) for at in self._gaps)
            diag["s1_reason"] = qa.ineligible_reason(since, diag["swing_hole"], decided_at, journal_gap=gap)
        return diag

    def _start_quality(self, frame: pd.DataFrame) -> None:
        """The first update of this process: the start keys (written once into the file, never moved) and the
        close of the newest candle of the first frame."""
        at = repr(float(self._clock()))
        self.journal.meta_once(DIAG_STARTED_KEY, at)
        self.journal.start_s1(at)  # with the feed S1's forward sample belongs to
        self.journal.meta_once(MARKET_HOURS_KEY, at)  # this build's live filter: core.sessions.calendar_closed
        closed = _closed_times(frame)
        self.run_first_close = int(closed[-1]) + qa.BAR if len(closed) else None
        self._quality_ready = True

    def _backfill(self, frame: pd.DataFrame) -> None:
        """Once per process: diagnostics for this feed's rows that have none and whose signal candle is in the
        frame (``backfilled`` = 1, no late-fill change, news unknown). Their decided_at is before the start,
        so they never enter the forward sample."""
        closed = _closed_times(frame)
        if not len(closed):
            return
        missing = self.journal.missing_diagnostics(int(closed[0]) + qa.BAR, int(closed[-1]) + qa.BAR)
        pairs = []
        for row in missing:
            at = int(row["signal_time"])
            h1: str | None = None
            try:
                h1 = sw.swing_state(frame, at).h1.state
            except (ValueError, KeyError, IndexError):
                pass
            decided = _finite(row.get("decided_at"))
            diag = self.diagnostics_for(
                frame, at, row["side"], float(row["entry"]), _finite(row.get("atr")), origin=row.get("origin"),
                decided_at=decided if decided is not None and decided > 0 else None,  # schema 1 kept 0 for "unknown"
                h1=h1, news=None, backfilled=True,
            )  # fmt: skip
            pairs.append((row, diag))
        if pairs:
            written = self.journal.record_diagnostics(pairs)
            log.info("journal: diagnostics back-filled for %s of %s older rows", written, len(pairs))

    def _freeze_evaluation(self) -> None:
        """Write the one S1 evaluation when the forward sample first holds ``MIN_CLOSED_S1`` closed S1 trades.
        Never recomputed: once it is in the file it stays as written."""
        if self._evaluated:
            return
        if self.journal.s1_evaluation() is not None:
            self._evaluated = True
            return
        started = self.journal.s1_started_at()
        if started is None:
            return
        # Another feed than S1's own: its rows are never in the forward sample, so nothing is ever frozen here.
        matches = self.journal.s1_feed_matches() is not False
        forward = split_samples(self.journal.quality_rows(), started, feed_matches=matches)["forward"]
        if _closed_count([row for row in forward if row.get("s1") == 1]) < qa.MIN_CLOSED_S1:
            return
        self.journal.put_s1_evaluation(frozen_evaluation(forward, self._clock(), prereg_sha256()))
        self._evaluated = True

    def update(self, frame: pd.DataFrame, sent: list[tuple[Any, ...]], now: float) -> None:
        """Record the newly sent decisions (``(decision, origin)``, ``(decision, origin, grade)`` or
        ``(decision, origin, grade, news context)``), then work the open outcomes out again. A row already
        in the file keeps its grade (never regraded) and its diagnostics (never recomputed).

        A batch that never reaches the file, whatever step failed before it was written (the start steps
        included: on a fresh process the first journal call also runs the migration), is remembered by its
        signal times: S1 ``journal_gap`` for later rows whose span holds one of them."""
        with self._lock:
            written = not sent
            try:
                self.prepare_entry_cutoff()
                if not self._shadow_ready:
                    # The observation start: the first time the tracker runs on this file, never moved after.
                    # A signal decided before it is never given a shadow outcome (no back-filling).
                    for variant in self.shadow_variants:
                        self.journal.shadow_start(variant.name, self._clock())
                    self._shadow_ready = True
                if not self._quality_ready:
                    self._start_quality(frame)
                if sent:
                    with self._email_lock:
                        self._record(frame, sent, now)
                        written = True
                        for row_id, (status, reason, at) in list(self._email_waiting.items()):
                            if self.journal.save_email(row_id, status, reason, at):
                                del self._email_waiting[row_id]
            except BaseException:
                if not written:
                    self._gaps = (self._gaps + _signal_times(sent))[-GAPS_KEPT:]
                raise
            if not self._backfilled:
                self._backfilled = True  # once per process, whatever happens
                try:
                    self._backfill(frame)
                except Exception:  # noqa: BLE001 - descriptive only: it never costs an update
                    log.exception("journal: the diagnostics back-fill failed")
            self._settle(frame, now)
            try:
                self.journal.save_position_candles(frame, now)
            except Exception:  # noqa: BLE001 - the next closed frame will include recent missing bars again
                log.exception("journal: could not archive candles for chart positions")
            try:
                self._freeze_evaluation()
            except Exception:  # noqa: BLE001 - tried again on the next update
                log.exception("journal: the S1 evaluation could not be frozen")
            if self.realistic:  # last: nothing above waits for it or reads what it writes
                try:
                    self._settle_realistic(now)
                except Exception:  # noqa: BLE001 - an extra measure never costs an update; tried again on the next one
                    log.exception("journal: the extra outcome measures could not be worked out")

    def _record(self, frame: pd.DataFrame, sent: list[tuple[Any, ...]], now: float) -> None:
        """Write one batch. Diagnostics are worked out only for ids not in the file yet (an existing row keeps
        its own). A batch that fails is remembered by ``update`` (S1 ``journal_gap``)."""
        known = self.journal.existing_ids(
            signal_id(entry[0].result.rules_version, str(entry[0].result.signal), int(entry[0].result.signal_time or 0))
            for entry in sent
        )
        rows = []
        for entry in sent:
            result = entry[0].result
            row_id = signal_id(result.rules_version, str(result.signal), int(result.signal_time or 0))
            rows.append(
                self.row_for(
                    entry[0], frame, entry[1], now, entry[2] if len(entry) > 2 else None,
                    entry[3] if len(entry) > 3 else None, diagnose=row_id not in known,
                )  # fmt: skip
            )
        self.journal.record(rows)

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
                    # The late fill: a row decided late (stored entry_from) fills only after its decision.
                    result = sim.simulate(
                        _sim_signal(row), closed, self._costs, fine=self._lookup(budget), now=int(now),
                        entry_from=row.get("entry_from"),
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

    # --- extra outcome measures (core/realistic.py; never announced) ------------------------------------------------

    def _settle_realistic(self, now: float) -> None:
        """Work out the extra measures still due (``realistic_due``) of the rows from the first archived candle on,
        live first, then late, then replay, each newest first (they get the M1 budget first), on the archived
        candles closed by ``now``. A measure is written only when it is new or differs from the stored one; the
        writes of one update go in one transaction at its end (also when a later row failed)."""
        archive = self.journal.archive_candles()
        archive = archive[archive["time"] + sim.BAR_SECONDS <= now].reset_index(drop=True)
        if archive.empty:
            return
        stored = self.journal.realistic_outcomes()
        budget = [REALISTIC_FINE_PER_UPDATE]
        lookup = self._realistic_lookup(budget)
        changed: list[tuple[str, rz.MeasureOutcome, float, float]] = []
        try:
            for row in self.journal.realistic_candidates(int(archive["time"].iloc[0])):
                kept = stored.get(row["id"], {})
                todo = [measure for measure in rz.MEASURES if realistic_due(kept.get(measure))]
                if not todo:
                    continue
                span = realistic_span(archive, int(row["signal_time"]))
                for measure in todo:
                    try:
                        found = realistic_measure(
                            measure, row, span, self._costs, closed=self._realistic_closed, fine=lookup, now=int(now)
                        )
                    except ValueError as error:
                        log.warning("journal: the %s measure of %s not worked out: %s", measure, row["id"], error)
                        continue
                    if _realistic_changed(kept.get(measure), found):
                        changed.append((row["id"], found, self.cost_usd, self._clock()))
        finally:
            self.journal.save_realistic_many(changed)

    def _realistic_lookup(self, budget: list[int]) -> sim.FineLookup:
        """M1 candles for the measures: main's kept ones (read only), else the measures' own, else one request of the
        measures' own (``_fetch_realistic_fine``)."""
        def fine(start: int, end: int) -> pd.DataFrame | None:
            whole = (end - start) // sim.FINE_SECONDS
            kept = self.journal.fine_candles(start, end)
            if len(kept) == whole:
                return kept
            own = self.journal.realistic_fine(start, end)
            if len(own) == whole:
                return own
            return self._fetch_realistic_fine(start, end, budget)

        return fine

    def _fetch_realistic_fine(self, start: int, end: int, budget: list[int]) -> pd.DataFrame | None:
        """``_fetch_fine`` for the measures, never touching main's tables or state: nothing is asked while main or the
        measures are paused or unsupported, past the budget, or before the window's own next try (in memory); the
        spacing counts from main's last request too. A failure backs off (5 min doubling to 6 h), a refusal pauses
        the measures only; a full window is kept in ``realistic_fine_candles``."""
        main, own = self._fine, self._realistic_fine
        now = self._timer()
        if main.unsupported or own.unsupported or now < main.blocked_until or now < own.blocked_until or budget[0] <= 0:
            return None
        window = self._realistic_backoff.get(int(start))
        wall = self._clock()
        if window is not None and wall < window[1]:
            return None  # failed before; its next try is not due yet
        wait = max(main.last_request, own.last_request) + self._fine_spacing - now
        if wait > 0:
            self._sleep(wait)
        budget[0] -= 1
        own.last_request = self._timer()
        try:
            frame = self._source.fetch_range(FINE_TIMEFRAME, start, end)
        except NotImplementedError:
            own.unsupported = True
            return None
        except Exception as error:  # noqa: BLE001 - whatever went wrong, the window is tried again later
            if not isinstance(error, DataSourceError):
                log.warning("journal: an M1 request of the extra measures failed: %s", type(error).__name__)
                error = DataSourceError(type(error).__name__)
            self._realistic_failed(int(start), window, wall)
            if error.status in REFUSED:
                pause = error.retry_after if error.retry_after and math.isfinite(error.retry_after) and error.retry_after > 0 else REFUSED_WAIT
                own.blocked_until = self._timer() + min(float(pause), 3600.0)
                log.warning("journal: the source refused an M1 request of the extra measures (HTTP %s); none for %.0f s",
                            error.status, pause)  # fmt: skip
            return None
        closed = frame[frame["closed"].astype(bool)] if "closed" in frame.columns else frame
        closed = closed[(closed["time"] >= start) & (closed["time"] < end)]
        if len(closed) != (end - start) // sim.FINE_SECONDS:
            self._realistic_failed(int(start), window, wall)
            return closed if len(closed) else None  # the measure says fine_incomplete; tried again later
        self.journal.save_realistic_fine(closed)
        self._realistic_backoff.pop(int(start), None)
        return closed.reset_index(drop=True)

    def _realistic_failed(self, start: int, window: tuple[int, float] | None, wall: float) -> None:
        tries = (window[0] if window else 0) + 1
        self._realistic_backoff.pop(start, None)  # re-inserted last: the oldest failure is dropped first
        self._realistic_backoff[start] = (tries, wall + min(FINE_RETRY_FIRST * 2 ** (tries - 1), FINE_RETRY_MAX))
        while len(self._realistic_backoff) > REALISTIC_BACKOFF_KEPT:
            self._realistic_backoff.pop(next(iter(self._realistic_backoff)))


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
        entry_until=row.get("entry_until"),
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


def api_row(
    row: dict[str, Any], cost_usd: float | None = None, *,
    position: sim.SimResult | None = None, observed_at: int | None = None,
) -> dict[str, Any]:
    """One row for GET /api/outcomes (docs/WEB.md), at ``cost_usd`` when given."""
    result = position or (sim_result(row) if cost_usd is None else priced(row, cost_usd))
    outcome = {name: getattr(result, name) for name in OUTCOME_COLUMNS}
    outcome["costs"] = result.costs if position is not None or row.get("state") is not None else None
    outcome["updated_at"] = observed_at if position is not None else row.get("outcome_at")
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
    include_realistic: bool = True,
) -> dict[str, Any]:
    """The body of GET /api/outcomes. ``origin``: ``announced`` (the signals this server announced) or ``all``.

    ``stats`` always counts every row of the filter (period, side, origin), whatever page is asked
    for; ``stats_by_origin`` counts the period + side rows of each origin apart (``live``, ``late``,
    ``replay``), whatever ``origin`` says, so the announced signals are never blended with the rest.
    ``rows`` are newest first (``signal_time`` DESC, ``id`` DESC): all of them, or the ``limit``
    rows just older than the ``before`` cursor (``(signal_time, id)``, see ``parse_cursor``);
    ``next_before`` names the last row of a page when older rows remain, else None.

    ``shadow`` (``shadow_body``) always counts announced signals only, whatever ``origin`` says.

    ``realistic`` (``realistic_body``; with ``include_realistic``, additive, 2026-12-21) holds the extra measures of
    every row of the period and side, each origin apart, paired with the stored outcome; each row of the page then
    also carries its own measures (``realistic_api``). The stored outcome and every count above are unchanged."""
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
    # The same per origin, split by BUY and SELL (2026-12-16, the owner's request: how many of each side won and lost).
    # Still each origin apart; with a side filter the other side counts 0.
    def side_counts(name: str, one: str) -> dict[str, Any]:
        if SIDES[side] not in (None, one):
            return sim.summarize([]).to_dict()
        rows_of = [result for row, result in zip(every, results) if row.get("origin") == name]
        return sim.summarize(rows_of, start=start, end=end, side=one).to_dict()

    by_origin_side = {name: {one: side_counts(name, one) for one in (sim.BUY, sim.SELL)} for name in ALL_ORIGINS}
    newest_first = list(reversed(found))
    if before is not None:
        at, row_id = int(before[0]), str(before[1])
        newest_first = [row for row in newest_first if (int(row["signal_time"]), row["id"]) < (at, row_id)]
    page = newest_first if limit is None else newest_first[: int(limit)]
    more = limit is not None and len(newest_first) > len(page)
    shown = [api_row(row, cost_usd) for row in page]
    realistic: dict[str, Any] = {}
    if include_realistic:
        stored = journal.realistic_outcomes()
        shown = [{**item, "realistic": realistic_api(stored.get(row["id"]), row, cost_usd)} for item, row in zip(shown, page)]
        realistic["realistic"] = realistic_body(
            every, start, end, SIDES[side], cost_usd, results, stored, journal.late_fill_ids(), journal.archive_start()
        )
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
        "stats_by_origin_side": by_origin_side,
        "rows_total": len(found),  # every row of the filter, whatever page this is
        "rows": shown,
        "next_before": cursor_of(page[-1]) if more and page else None,
        "reference_label": REFERENCE_LABEL,
        **({"shadow": shadow_body(journal, start, end, SIDES[side], cost_usd)} if include_shadow else {}),
        **realistic,
    }


def shadow_row(row: dict[str, Any]) -> dict[str, Any]:
    """A row of ``Journal._shadow_select`` as a signal row whose outcome is the shadow one (for ``priced``)."""
    shadow = dict(row)
    for name in (*OUTCOME_COLUMNS, "cost_usd", "outcome_at"):
        shadow[name] = row.get(f"sh_{name}")
    return shadow


SHADOW_NOTE = "observed only, never announced; announced signals decided at or after started_at"


def e1_block(journal: Journal) -> dict[str, Any]:
    """The E1 decision rule's counter (``shadow.e1.prereg``; docs/prereg/2026-12-21-e1-decision.md): over all of
    E1's counted rows, all time and both sides (never the period or side asked for), the closed E1 trades of the
    on-time sample (``core.e1rule.split``) against the gate, the kept-out rows by reason, and the pre-registration's
    state (``e1_prereg.status``: draft / frozen / changed, and the one evaluation's guard). Counts only.

    Only the rule's feed (``e1_prereg.RULE_FEED``, binance XAUUSDT M15; pre-registration section 3) is counted: for
    another feed ``closed`` and ``excluded`` are None (its rows never enter the rule, and the page shows no line)."""
    if journal.feed is None or journal.feed.key() != e1_prereg.RULE_FEED:
        return {"name": er.PREREG_NAME, "gate": er.GATE, "closed": None, "excluded": None, **e1_prereg.status()}
    cut = journal.entry_cut_ids()
    rows = [{**row, "entry_cut": True if row["id"] in cut else None} for row in journal.shadow_rows(er.VARIANT)]
    sample, counts = er.split(rows)
    return {
        "name": er.PREREG_NAME,
        "gate": er.GATE,
        "closed": er.closed_count(sample),
        "excluded": counts,
        **e1_prereg.status(),
    }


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
    period and side asked for). A signal whose shadow outcome is not worked out yet counts as pending.

    The late fill (schema 5) applies to the main outcome only: a live row decided late fills from its decision,
    while its shadow outcome keeps the next-open fill (E1 is tracked exactly as before). ``late_fill_rows``
    counts the signals of the block where the two fill rules differ, and ``same_fill`` compares the variant
    with the live rule on the other signals only (like for like); ``stats`` and ``main_stats_same_signals``
    stay over every counted signal.

    E1's block also carries ``prereg`` (``e1_block``, 2026-12-21): the pre-registered decision rule's count of closed
    E1 trades in the on-time sample against its gate of 101, all time and both sides, whatever period and side the
    rest of the block is for; it never changes the figures above."""
    def summary(rows: list[dict[str, Any]], shadow: bool) -> dict[str, Any]:
        results = [priced(shadow_row(row) if shadow else row, cost_usd) for row in rows]
        return sim.summarize(results, start=start, end=end, side=side).to_dict()

    body: dict[str, Any] = {}
    late: set[str] | None = None
    for variant in variants:
        found = journal.shadow_rows(variant.name, start, end, side)
        if late is None and found:
            late = journal.late_fill_ids()
        same = [row for row in found if row["id"] not in (late or ())]
        body[variant.name.lower()] = {
            "label": variant.name,
            "announced": False,
            "note": SHADOW_NOTE,
            "started_at": journal.shadow_started_at(variant.name),
            "tp_atr": variant.tp_atr,
            "sl_atr": variant.sl_atr,
            "stats": summary(found, True),
            "main_stats_same_signals": summary(found, False),
            "late_fill_rows": len(found) - len(same),
            "same_fill": {"rows": len(same), "stats": summary(same, True), "main_stats_same_signals": summary(same, False)},
        }
        if variant.name == er.VARIANT:
            try:
                body[variant.name.lower()]["prereg"] = e1_block(journal)
            except ValueError as error:  # er.BadRow: a counted row the rule cannot read; the line is left out, the route still answers
                log.warning("journal: the E1 rule's counter could not be worked out: %s", error)
    return body


# --- extra outcome measures (core/realistic.py; never announced) -------------------------------------------------


def realistic_due(stored: dict[str, Any] | None) -> bool:
    """Whether a measure is (still) to be worked out: none stored, another version, not settled yet, or uncertain for
    a reason more data can settle (``RETRY_REASONS``, as the main outcome)."""
    if stored is None or stored.get("version") != rz.MEASURE_VERSION:
        return True
    state = stored.get("state")
    return state in UNSETTLED or (state == sim.UNCERTAIN and stored.get("uncertain_reason") in RETRY_REASONS)


def realistic_span(archive: pd.DataFrame, signal_time: int) -> pd.DataFrame:
    """The archived candles a measure of a signal reads: ``[signal_time, signal_time + REALISTIC_SPAN)``."""
    times = archive["time"]
    first = int(times.searchsorted(int(signal_time), side="left"))
    last = int(times.searchsorted(int(signal_time) + REALISTIC_SPAN, side="left"))
    return archive.iloc[first:last]


def realistic_measure(
    measure: str, row: dict[str, Any], span: pd.DataFrame, costs: sim.Costs, *,
    closed: Callable[[float], bool], fine: sim.FineLookup | None, now: int,
) -> rz.MeasureOutcome:  # fmt: skip
    """One measure of one journal row (a ``realistic_candidates`` row): the reaction counts from its decision
    (``decided_at`` when finite), broker hours start where its stored outcome does (``late_fill_from``). The tracker
    and backend/scripts/measure_realistic.py both call this. ValueError as ``core.realistic.measure_outcome``."""
    return rz.measure_outcome(
        measure, _sim_signal(row), span, costs, origin=row["origin"], decided_at=_finite(row["decided_at"]),
        late_entry_from=late_fill_from(row["origin"], row["decided_at"], row["signal_time"]), closed=closed,
        fine=fine, now=int(now),
    )  # fmt: skip


def _realistic_changed(stored: dict[str, Any] | None, found: rz.MeasureOutcome) -> bool:
    if stored is None or stored.get("version") != rz.MEASURE_VERSION:
        return True
    data = found.result.to_dict()
    return (
        any(stored.get(name) != data.get(name) for name in OUTCOME_COLUMNS)
        or stored.get("entry_from") != found.entry_from
        or stored.get("closed_candles_held") != found.closed_candles_held
    )


def realistic_row(row: dict[str, Any], stored: dict[str, Any] | None) -> dict[str, Any]:
    """A signal row whose outcome is one stored measure (for ``priced``), as ``shadow_row``: the outcome columns,
    ``cost_usd`` and ``outcome_at`` are all None (a pending outcome) when none is stored or one of another version."""
    measured = dict(row)
    usable = stored is not None and stored.get("version") == rz.MEASURE_VERSION
    for name in (*OUTCOME_COLUMNS, "cost_usd", "outcome_at"):
        measured[name] = stored.get(name) if usable and stored is not None else None
    return measured


def realistic_api(found: dict[str, dict[str, Any]] | None, row: dict[str, Any], cost_usd: float) -> dict[str, Any] | None:
    """One row's measures for GET /api/outcomes (``rows[i].realistic``): None when none of this version is stored,
    else ``{measure: None | {REALISTIC_API_COLUMNS}}`` priced at ``cost_usd``."""
    current = {
        name: one for name, one in (found or {}).items() if one is not None and one.get("version") == rz.MEASURE_VERSION
    }
    if not current:
        return None
    shown: dict[str, Any] = {}
    for measure in rz.MEASURES:
        one = current.get(measure)
        if one is None:
            shown[measure] = None
            continue
        result = priced(realistic_row(row, one), cost_usd)
        shown[measure] = {
            name: one.get(name) if name in ("entry_from", "closed_candles_held") else getattr(result, name)
            for name in REALISTIC_API_COLUMNS
        }
    return shown


def realistic_body(
    every: list[dict[str, Any]],
    start: int | None,
    end: int | None,
    side: str | None,
    cost_usd: float,
    main_results: list[sim.SimResult],
    stored: dict[str, dict[str, dict[str, Any]]],
    late_ids: set[str],
    candles_from: int | None,
) -> dict[str, Any]:
    """The ``realistic`` block of GET /api/outcomes: every row of the filter (``every``, period and side; never only
    the page), each origin apart, never pooled. A row is ``no_candles`` when it is older than the first archived
    candle (``candles_from``), ``pre_fix_late_fill`` when it was decided late but worked out before the late-fill fix
    (not in ``late_ids``); every other row is kept. Per origin: the kept rows' stored outcomes (``main``, the results
    already priced for the answer) and, per measure, its stats and ``core.realistic.paired`` with the stored outcome
    (a measure not worked out, or of another version, counts as pending). No interval."""
    by_origin: dict[str, Any] = {}
    for origin in ALL_ORIGINS:
        rows: list[dict[str, Any]] = []
        main: list[sim.SimResult] = []
        excluded = {"no_candles": 0, "pre_fix_late_fill": 0}
        for row, result in zip(every, main_results):
            if row.get("origin") != origin:
                continue
            if candles_from is None or int(row["signal_time"]) < int(candles_from):
                excluded["no_candles"] += 1
            elif late_fill_from(row.get("origin"), row.get("decided_at"), row["signal_time"]) is not None and row["id"] not in late_ids:
                excluded["pre_fix_late_fill"] += 1
            else:
                rows.append(row)
                main.append(result)
        block: dict[str, Any] = {
            "rows": len(rows),
            "excluded": excluded,
            "main": sim.summarize(main, start=start, end=end, side=side).to_dict(),
        }
        for measure in rz.MEASURES:
            measured = [priced(realistic_row(row, stored.get(row["id"], {}).get(measure)), cost_usd) for row in rows]
            block[measure] = {
                "stats": sim.summarize(measured, start=start, end=end, side=side).to_dict(),
                "paired": rz.paired(main, measured),
            }
        by_origin[origin] = block
    return {
        "label": "simulation",
        "announced": False,
        "measure_version": rz.MEASURE_VERSION,
        "note": REALISTIC_NOTE,
        "available": candles_from is not None,
        "reaction_seconds": rz.REACTION_SECONDS,
        "calendar": sessions.CALENDAR_LABEL,
        "candles_from": candles_from,
        "measures": list(rz.MEASURES),
        "by_origin": by_origin,
    }


def _feed_body(feed: Feed | None) -> dict[str, str] | None:
    return None if feed is None else {"source": feed.source, "symbol": feed.symbol, "timeframe": feed.timeframe}


def record_body(journal: Journal, period: str, side: str, now: float, offset_hours: int, cost_usd: float) -> dict[str, Any]:
    """The body of GET /api/outcomes/record («Нэмэлт хэмжүүр», docs/WEB.md): for the period and side of GET
    /api/outcomes, at ``cost_usd``, each origin apart (``live``, ``late``, ``replay``; never blended), the cards' own
    counts (equal to ``outcomes()``'s ``stats_by_origin`` and, per side, ``stats_by_origin_side``) with the extra
    measures of ``core.outcome_record``: the break-even win rate, mean net R with a UTC-day block bootstrap 95%
    interval (approximate; only from ``MIN_DAYS`` days), the runs and the one-position-at-a-time result.

    Run keys are worked out over the feed's whole journal (every origin, time and rules version), each from the rows
    known when the row was decided, so a row's run never depends on the filter. The archived candles are read only
    when an uncertain row has to be proved free. Additive: ``outcomes()``, ``live_stats()`` and ``by_grade()`` are
    unchanged. Raises ValueError for a bad period or side and sqlite3.Error when the file cannot be read."""
    if period not in PERIODS or side not in SIDES:
        raise ValueError("bad period or side")
    start, end = period_window(period, now, offset_hours)
    wanted = SIDES[side]
    every = journal.rows(None, None, None, None)  # the whole feed, oldest first
    keys = orc.run_keys(
        orc.RunRow(
            row["id"], int(row["rules_version"]), row["side"], int(row["signal_time"]), int(row["expires_at"]),
            row.get("decided_at"),
        )  # fmt: skip
        for row in every
    )
    # The rows of the filter in the journal's order (as GET /api/outcomes reads them), so the counts are the cards' own.
    chosen = [
        row for row in every
        if (start is None or int(row["signal_time"]) >= start) and (end is None or int(row["signal_time"]) < end)
        and (wanted is None or row["side"] == wanted)
    ]  # fmt: skip
    pairs = [(_sim_signal(row), priced(row, cost_usd)) for row in chosen]
    bars = journal.position_bars(int(now)) if any(result.state == sim.UNCERTAIN for _, result in pairs) else None
    by_origin: dict[str, Any] = {}
    for origin in ALL_ORIGINS:  # a row without an origin is in no block
        mine = [pair for row, pair in zip(chosen, pairs) if row.get("origin") == origin]
        by_side = {
            one: orc.side_block(
                [] if wanted not in (None, one) else [result for _, result in mine if result.side == one], keys
            )
            for one in (BUY, SELL)
        }
        by_origin[origin] = {**orc.origin_block(mine, keys, bars), "by_side": by_side}
    return {
        "label": "simulation",
        "cost": {"usd": cost_usd, "label": COST_LABEL},
        "period": {"name": period, "start": start, "end": end, "utc_offset_hours": int(offset_hours)},
        "side": side,
        "feed": _feed_body(journal.feed),
        "computed_at": int(now),
        "method": orc.method(),
        "by_origin": by_origin,
    }


# --- signal quality: S1 shadow selection and diagnostics (schema 5; never announced) ---------------------


def _signal_times(sent: Iterable[tuple[Any, ...]]) -> list[int]:
    """The signal times of a batch of sent entries (an entry that has none is skipped: this runs while an
    exception is handled and must not raise)."""
    times: list[int] = []
    for entry in sent:
        try:
            times.append(int(entry[0].result.signal_time))
        except Exception:  # noqa: BLE001
            continue
    return times


def late_fill_from(origin: str | None, decided_at: float | None, signal_time: int) -> int | None:
    """``entry_from`` of a row's main outcome (``quality.late_entry_from``: the decision time of a live or late
    row decided more than ``LATE_FILL_TOLERANCE`` seconds after its close), rounded up to a whole second as
    stored; else None."""
    entry = qa.late_entry_from(origin, signal_time, decided_at)
    return None if entry is None else int(math.ceil(entry))


def pre_fix_late_fill(row: dict[str, Any]) -> bool:
    """A live or late row decided late whose outcome was worked out without ``entry_from`` (written before
    the late-fill fix): it may have been filled before it was announced."""
    return late_fill_from(row.get("origin"), row.get("decided_at"), row["signal_time"]) is not None and row.get("entry_from") is None


def _plain(value: Any) -> Any:
    """A value fit for SQLite and JSON: numpy scalars as Python numbers, booleans as 0 / 1, NaN as None."""
    if value is None:
        return None
    if hasattr(value, "item") and not isinstance(value, (str, bytes)):
        value = value.item()
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _jsonable(value: Any) -> Any:
    """Plain JSON: dicts, lists, str, int, float, bool (kept as bool) and None; numpy scalars as Python ones."""
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if hasattr(value, "item") and not isinstance(value, (str, bytes)):
        value = value.item()
    if isinstance(value, bool):
        return value
    plain = _plain(value)
    return plain if plain is None or isinstance(plain, (str, int, float)) else str(plain)


def _news_columns(news: dict[str, Any] | None) -> dict[str, Any]:
    """The news context the live feed knew at the decision, as columns (None when none was given)."""
    if not isinstance(news, dict):
        return {"news_window": None, "news_event_ids": None, "news_mode": None, "news_calendar": None}
    window = news.get("news_window")
    calendar = news.get("news_calendar")
    ids = news.get("news_event_ids")
    mode = news.get("news_mode")
    return {
        "news_window": window if window in NEWS_WINDOWS else None,
        "news_event_ids": json.dumps([str(i) for i in ids]) if isinstance(ids, (list, tuple)) else None,
        "news_mode": str(mode)[:40] if isinstance(mode, str) else None,
        "news_calendar": calendar if calendar in NEWS_CALENDARS else None,
    }


def _closed_times(frame: pd.DataFrame) -> Any:
    """Open times of the frame's closed candles (all of them when the frame has no ``closed`` column)."""
    times = frame["time"].to_numpy(dtype="int64")
    if "closed" in frame.columns:
        times = times[frame["closed"].to_numpy(dtype=bool)]
    return times


def _anchor_only(frame: pd.DataFrame, t: int, side: str) -> dict[str, Any]:
    """The S1 anchor, its hole flag and the any-pivot anchor alone, from ``core.quality``'s own functions (used
    only when the full diagnostics could not be worked out, so S1 never depends on the other fields)."""
    from backend.app.core import structure as st

    closed = qa.closed_by(frame, t)
    swings = st.find_swings(closed, k=qa.SWING_K, tf_seconds=qa.BAR)
    anchor = qa.swing_anchor(swings, t, side)
    pivot = qa.any_pivot_anchor(swings, t)
    found: dict[str, Any] = {"any_pivot_since": None if pivot is None else int(pivot.confirmed_at)}
    if anchor is None:
        return {**found, "swing_time": None, "swing_price": None, "swing_since": None, "swing_hole": None}
    hole = qa.swing_hole([int(x) for x in closed["time"]], int(anchor.time), int(t))
    return {
        **found, "swing_time": int(anchor.time), "swing_price": float(anchor.price),
        "swing_since": int(anchor.confirmed_at), "swing_hole": int(bool(hole)),
    }  # fmt: skip


@functools.lru_cache(maxsize=8)
def _read_prereg_sha(path: str) -> str | None:
    """Never raises: a missing, unreadable or undecodable file is None (the server starts and the route answers).
    UTF-8 with or without a BOM, and UTF-16 with a BOM (Windows PowerShell's ``>``), are read."""
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return None
    try:
        text = raw.decode("utf-16") if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else raw.decode("utf-8-sig")
    except (UnicodeError, ValueError):
        log.warning("journal: %s is not UTF-8 or UTF-16 text; the pre-registration hash is not known", path)
        return None
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            name = parts[1].lstrip("*").replace("\\", "/").rsplit("/", 1)[-1]
            if name == PREREG_FILE:
                return parts[0].lower()
    log.warning("journal: %s has no SHA-256 line naming %s; the pre-registration hash is not known", path, PREREG_FILE)
    return None


def prereg_sha256(path: str | Path | None = None) -> str | None:
    """The SHA-256 of the pre-registration (docs/prereg/<name>.sha256, the line naming the .md file), read
    once per process (at start-up, by the first caller); None when the file or the line is missing."""
    return _read_prereg_sha(str(path or PREREG_SHA_PATH))


def _closed_count(rows: Iterable[dict[str, Any]]) -> int:
    """Closed trades (``quality.CLOSED_CLASSES``: tp, sl, expired); a row never worked out is open."""
    return sum(1 for row in rows if qa.outcome_class(row.get("state"), row.get("exit_reason")) in qa.CLOSED_CLASSES)


def split_samples(rows: Iterable[dict[str, Any]], started_at: float | None, *, feed_matches: bool = True) -> dict[str, Any]:
    """The samples of ``quality_rows`` rows, never blended (docs/prereg/2026-12-10-s1-swing-first.md):

    - ``forward``: origin live, decided at or after ``selection.S1.started_at``, not back-filled, s1 known;
    - ``pre_start``: the other live rows with diagnostics and s1 known, not filled before the late-fill fix
      (descriptive): decided before the start, back-filled, or every such row while no start is written;
    - ``excluded``: rows of another feed than S1's own (``other_feed``, ``feed_matches`` False: every row) or
      of another rules version than ``S1_RULES_VERSION`` (``other_rules``; the pre-registration's section 5);
      late and replay rows; live rows without diagnostics (``no_diag``); live rows whose s1 is NULL
      (``index_incomplete``, and ``ineligible_by_reason``); live rows filled before the late-fill fix
      (``pre_fix_late_fill``). Each row lands in one place only, in that order."""
    forward: list[dict[str, Any]] = []
    pre_start: list[dict[str, Any]] = []
    excluded = {
        "late": 0, "replay": 0, "no_diag": 0, "index_incomplete": 0, "pre_fix_late_fill": 0,
        "other_feed": 0, "other_rules": 0,
    }  # fmt: skip
    reasons: dict[str, int] = {}
    for row in rows:
        origin = row.get("origin")
        if origin not in ALL_ORIGINS:
            continue  # a legacy row without an origin is in no sample
        rules = row.get("rules_version")
        if not feed_matches:
            excluded["other_feed"] += 1
        elif rules is None or int(rules) != S1_RULES_VERSION:
            excluded["other_rules"] += 1
        elif origin == ORIGIN_LATE:
            excluded["late"] += 1
        elif origin == ORIGIN_REPLAY:
            excluded["replay"] += 1
        elif not row.get("has_diag"):
            excluded["no_diag"] += 1
        elif row.get("s1") is None:
            excluded["index_incomplete"] += 1
            reason = str(row.get("s1_reason") or "unknown")
            reasons[reason] = reasons.get(reason, 0) + 1
        elif pre_fix_late_fill(row):
            excluded["pre_fix_late_fill"] += 1
        elif (
            started_at is not None
            and row.get("decided_at") is not None
            and float(row["decided_at"]) >= float(started_at)
            and not row.get("backfilled")
        ):
            forward.append(row)
        else:
            pre_start.append(row)
    return {"forward": forward, "pre_start": pre_start, "excluded": excluded, "ineligible_by_reason": reasons}


def single_run(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The pre-registered single-run sensitivity: rows whose anchor was confirmed after the close of the
    newest candle of the first frame of the process that wrote them (no restart inside their span)."""
    return [
        row for row in rows
        if row.get("run_first_close") is not None and row.get("swing_since") is not None
        and int(row["swing_since"]) > int(row["run_first_close"])
    ]  # fmt: skip


def frozen_evaluation(forward: list[dict[str, Any]], computed_at: float, sha256: str | None) -> dict[str, Any]:
    """The one S1 evaluation as written into meta: ``core.quality.evaluate`` at the primary cost, with the
    moment, the pre-registration's SHA-256 and the pre-registered single-run sensitivity."""
    rows = list(forward)
    evaluation = dict(qa.evaluate(rows, qa.COSTS[0], computed_at=float(computed_at), prereg_sha256=sha256))
    sensitivity = single_run(rows)
    try:
        evaluation["single_run"] = (
            dict(qa.evaluate(sensitivity, qa.COSTS[0], computed_at=float(computed_at), prereg_sha256=sha256))
            if sensitivity else None
        )  # fmt: skip
    except Exception as error:  # noqa: BLE001 - the sensitivity never blocks the evaluation
        log.warning("journal: the single-run sensitivity could not be evaluated (%s)", type(error).__name__)
        evaluation["single_run"] = None
    return _jsonable(evaluation)


def _stats(rows: list[dict[str, Any]], opportunities: int, costs: tuple[float, ...]) -> dict[str, Any]:
    stats = qa.variant_stats(rows, opportunities, costs)
    return _jsonable(stats.to_dict() if hasattr(stats, "to_dict") else dict(stats))


def _elapsed_days(start: float | None, end: float | None) -> float:
    """The length of ``[start, end)`` in days (0 when empty): elapsed time, not the UTC days it touches."""
    if start is None or end is None or end <= start:
        return 0.0
    return (float(end) - float(start)) / 86400.0


def _variants(rows: list[dict[str, Any]], costs: tuple[float, ...]) -> dict[str, Any]:
    """C0 (every sample row), S1 (s1 = 1) and the skipped rows (s1 = 0), each over C0's opportunities."""
    rows, chosen, skipped = qa.split_sample(rows)
    return {
        "c0": _stats(rows, len(rows), costs),
        "s1": _stats(chosen, len(rows), costs),
        "skipped": _stats(skipped, len(rows), costs),
    }


def _per_day(rows: list[dict[str, Any]], elapsed: float) -> dict[str, float | None]:
    """Signals per day over ``elapsed`` days (the window's exact length, as the history's per-calendar-day
    figure); None for a window shorter than one day (no daily rate from less than a day)."""
    if elapsed < 1.0:
        return {"c0": None, "s1": None}
    return {"c0": len(rows) / elapsed, "s1": sum(1 for row in rows if row.get("s1") == 1) / elapsed}


def _count_by(rows: Iterable[dict[str, Any]], name: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        value = row.get(name)
        label = "unknown" if value is None else str(value)
        counts[label] = counts.get(label, 0) + 1
    return counts


def _breakdown(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Descriptive counts of the forward C0 sample (never used to choose rows)."""
    reps = [row.get("swing_rep_index") for row in rows]
    return {
        "rep_index": {
            "1": sum(1 for r in reps if r == 1),
            "2": sum(1 for r in reps if r == 2),
            "3+": sum(1 for r in reps if r is not None and r >= 3),
        },
        "ny_session": _count_by(rows, "ny_session"),
        "atr_regime": _count_by(rows, "atr_regime"),
        "news_window": _count_by(rows, "news_window"),
        "grade": _count_by(rows, "grade"),
        "h1_structure": _count_by(rows, "h1_structure"),
        "swing_formed_closed": {
            "0": sum(1 for row in rows if row.get("swing_formed_closed") == 0),
            "1": sum(1 for row in rows if row.get("swing_formed_closed") == 1),
        },
    }


QUALITY_DEFINITION = {
    "name": "S1",
    "swing": qa.SWING_DEF,
    "k": qa.SWING_K,
    "reset": {BUY: "new confirmed M15 swing low", SELL: "new confirmed M15 swing high"},
    "levels": "identical to C0 (entry zone, TP, SL, validity, cost)",
}


def quality_body(
    journal: Journal,
    period: str,
    side: str,
    now: float,
    costs: Iterable[float] = qa.COSTS,
    offset_hours: int = 8,
    *,
    prereg_path: str | Path | None = None,
) -> dict[str, Any]:
    """The body of GET /api/quality (docs/WEB.md): S1 beside C0, a simulation, never announced.

    ``period`` (``today`` is the display day, UTC + ``offset_hours``; main passes
    ``settings.display_utc_offset_hours``) and ``side`` filter the rows by ``signal_time`` and side. The
    forward sample, the pre-start block and the excluded counts follow ``split_samples``; origins are never
    blended. ``progress`` and ``tp_first`` count the whole forward sample (every period and side): they
    follow the pre-registered gate. ``evaluation`` is the frozen one as stored (None before the gate).
    Additive keys: ``ineligible_by_reason`` (the s1 NULL rows by reason), ``single_run`` (the
    pre-registered single-run sensitivity on the forward sample) and ``experiment`` (the feed and rules
    version the experiment covers, and whether this journal's feed is that one; ``excluded`` also counts
    ``other_feed`` and ``other_rules``). ``days`` is the window's elapsed length in whole days and
    ``per_day`` divides by its exact length (None under one day). Raises ValueError for a bad period or
    side and sqlite3.Error when the file cannot be read."""
    if period not in PERIODS or side not in SIDES:
        raise ValueError("bad period or side")
    costs = tuple(float(cost) for cost in costs)
    start, end = period_window(period, now, offset_hours)
    started = journal.s1_started_at()
    s1_feed = journal.s1_feed()
    matches = journal.s1_feed_matches()  # another feed than S1's own: none of its rows is in a sample
    rows = journal.quality_rows(start, end, SIDES[side])
    parts = split_samples(rows, started, feed_matches=matches is not False)
    forward, pre = parts["forward"], parts["pre_start"]
    whole = (
        forward if period == "all" and side == "all"
        else split_samples(journal.quality_rows(), started, feed_matches=matches is not False)["forward"]
    )  # fmt: skip
    whole_c0, whole_s1, _ = qa.split_sample(whole)
    gate = qa.variant_stats(whole_s1, len(whole_c0), costs)  # the gate counts the whole forward sample
    # Days: the window's elapsed length (whole days in ``days``; ``per_day`` divides by the exact length).
    window_end = float(now) if end is None else min(float(now), float(end))
    forward_elapsed = 0.0 if started is None else _elapsed_days(max(float(started), float(start or started)), window_end)
    pre_block = None
    if pre:
        # From the first pre-start row's close to the start (or the end of the period), and never shorter than
        # the rows themselves.
        first, last = min(int(r["signal_time"]) for r in pre), max(int(r["signal_time"]) for r in pre)
        pre_end = window_end if started is None else min(window_end, float(started))
        pre_elapsed = _elapsed_days(first, max(pre_end, last + 1))
        pre_block = {
            **_variants(pre, costs), "days": int(pre_elapsed), "per_day": _per_day(pre, pre_elapsed), "rows": len(pre),
        }  # fmt: skip
    single = single_run(forward)
    return {
        "label": "simulation",
        "announced": False,
        "period": period,
        "side": side,
        "started_at": started,
        "definition": QUALITY_DEFINITION,
        "prereg": {"file": PREREG_FILE, "sha256": prereg_sha256(prereg_path), "min_closed_s1": qa.MIN_CLOSED_S1},
        "costs": list(costs),
        "forward": {
            **_variants(forward, costs),
            "days": int(forward_elapsed),
            "per_day": _per_day(forward, forward_elapsed),
            "progress": {"n_closed_s1": int(gate["closed"]), "needed": qa.MIN_CLOSED_S1},
            "tp_first": _jsonable(qa.tp_first(gate)),
            "evaluation": journal.s1_evaluation(),
        },
        "pre_start": pre_block,
        "excluded": parts["excluded"],
        "breakdown": _breakdown(forward),
        "ineligible_by_reason": parts["ineligible_by_reason"],
        "single_run": {**_variants(single, costs), "rows": len(single)},
        # The experiment's scope (pre-registration section 5): its feed as stored with the start (None before it),
        # the rules version it covers, and whether this journal's feed is that one (None while none is stored).
        "experiment": {
            "feed": None if s1_feed is None else {
                "source": s1_feed.get("source"), "source_symbol": s1_feed.get("source_symbol"),
                "timeframe": s1_feed.get("timeframe"),
            },
            "rules_version": S1_RULES_VERSION,
            "feed_matches": matches,
        },  # fmt: skip
    }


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
    body = outcomes(
        journal, "all", "all", now, offset_hours, cost_usd, origin="announced", include_shadow=False, include_realistic=False
    )
    by_side = {
        side: outcomes(
            journal, "all", side, now, offset_hours, cost_usd, origin="announced", include_shadow=False,
            include_realistic=False,
        )["stats"]
        for side in (BUY, SELL)
    }  # fmt: skip
    return {
        "available": True,
        "label": body["label"],
        "cost": body["cost"],
        "origins": body["origins"],
        "feed": body["feed"],
        "stats": body["stats"],
        "by_side": by_side,
    }
