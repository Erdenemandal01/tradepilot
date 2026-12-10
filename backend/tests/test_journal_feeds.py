"""The journal per feed: rows, M1 candles and queries kept apart by source + symbol + signal timeframe,
and the migration of a schema-1 file (backup first, one transaction, idempotent).

Every test writes to its own temporary SQLite file.
"""

from __future__ import annotations

import sqlite3
from typing import Any

import pandas as pd
import pytest
from pydantic import ValidationError

from backend.app import journal as jr
from backend.app.config import Settings
from backend.app.core import simulate as sim
from backend.app.core.signal import BUY, SELL
from backend.app.datasource.base import DataSourceError
from backend.tests.test_journal import STEP, T0, FineSource, candles, decision, m1
from backend.tests.test_live import FakeClock

BINANCE = jr.Feed("binance", "XAUUSDT", "M15")
TWELVE = jr.Feed("twelvedata", "XAU/USD", "M15")

# Schema 1 exactly as the journal of 2026-11-24 created it (before the feed was in the keys).
V1 = """
CREATE TABLE IF NOT EXISTS signals (
    id TEXT PRIMARY KEY,
    rules_version INTEGER NOT NULL, side TEXT NOT NULL, signal_time INTEGER NOT NULL,
    candle_time INTEGER, decided_at REAL, origin TEXT, source TEXT, source_symbol TEXT, timeframe TEXT,
    entry REAL NOT NULL, zone_low REAL NOT NULL, zone_high REAL NOT NULL, expires_at INTEGER NOT NULL,
    sl REAL NOT NULL, tp REAL NOT NULL, sl_distance REAL NOT NULL, tp_distance REAL NOT NULL,
    atr REAL, score INTEGER, h1_score INTEGER, run INTEGER, leg_id TEXT, f1 INTEGER, f2 INTEGER,
    state TEXT, fill_price REAL, fill_time INTEGER, stop_loss REAL, take_profit REAL, exit_price REAL,
    exit_time INTEGER, exit_reason TEXT, gross_r REAL, net_r REAL, costs REAL, resolved_by TEXT,
    uncertain_reason TEXT, uncertain_time INTEGER,
    cost_usd REAL, outcome_at REAL, ref_kind TEXT, ref_time INTEGER
);
CREATE INDEX IF NOT EXISTS signals_time ON signals (signal_time);
CREATE TABLE IF NOT EXISTS fine_candles (
    time INTEGER PRIMARY KEY, open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL,
    close REAL NOT NULL, volume REAL, source TEXT
);
CREATE TABLE IF NOT EXISTS fine_windows (
    start INTEGER PRIMARY KEY, tries INTEGER NOT NULL, next_try REAL NOT NULL, last_error TEXT
);
PRAGMA user_version = 1;
"""


def v1_file(path) -> None:
    """A schema-1 file with two signal rows (one without a feed), M1 candles of two sources, one window."""
    with sqlite3.connect(path) as db:
        db.executescript(V1)
        row = (
            "INSERT INTO signals (id, rules_version, side, signal_time, candle_time, decided_at, origin, source, "
            "source_symbol, timeframe, entry, zone_low, zone_high, expires_at, sl, tp, sl_distance, tp_distance, state, "
            "net_r, gross_r, cost_usd) VALUES (?, 1, ?, ?, ?, 0, ?, ?, ?, ?, 100, 99.5, 100.5, ?, 97, 104, 3, 4, ?, ?, ?, 0.3)"
        )
        db.execute(row, (f"r1-BUY-{T0}", BUY, T0, T0 - STEP, "live", "binance", "XAUUSDT", "M15", T0 + 1800, sim.WIN, 1.2, 1.3))
        db.execute(row, (f"r1-SELL-{T0 + STEP}", SELL, T0 + STEP, T0, "replay", None, None, None, T0 + 2700, None, None, None))
        db.execute("INSERT INTO fine_candles VALUES (?, 1, 2, 0.5, 1.5, 3, 'binance')", (T0,))
        db.execute("INSERT INTO fine_candles VALUES (?, 1, 2, 0.5, 1.5, 3, 'twelvedata')", (T0 + 60,))
        db.execute("INSERT INTO fine_windows VALUES (?, 2, 123.0, 'HTTP 500')", (T0 + STEP,))


def dump(path) -> dict[str, list[tuple]]:
    with sqlite3.connect(path) as db:
        return {
            name: sorted(db.execute(f"SELECT * FROM {name}").fetchall(), key=repr)
            for name in ("signals", "fine_candles", "fine_windows")
        } | {"version": [db.execute("PRAGMA user_version").fetchone()]}


def test_a_schema_1_file_is_backed_up_then_migrated_and_its_rows_get_the_current_feed(tmp_path):
    path = tmp_path / "signals.db"
    v1_file(path)
    original = dump(path)
    journal = jr.Journal(path, BINANCE)
    rows = journal.rows()
    assert [(r["id"], r["source"], r["source_symbol"], r["timeframe"]) for r in rows] == [
        (f"r1-BUY-{T0}", "binance", "XAUUSDT", "M15"),
        (f"r1-SELL-{T0 + STEP}", "binance", "XAUUSDT", "M15"),  # had none: the current feed
    ]
    assert rows[0]["state"] == sim.WIN and rows[0]["net_r"] == 1.2 and rows[0]["email_status"] is None
    # The kept M1 candle of this source is this feed's; the other source's never is.
    assert list(journal.fine_candles(T0, T0 + 120)["time"]) == [T0]
    assert journal.fine_window(T0 + STEP) == (2, 123.0)
    # The backup is the untouched schema-1 file.
    assert journal.backup is not None and journal.backup.exists() and journal.backup.name.startswith("signals.db.v1-backup-")
    assert dump(journal.backup) == original
    journal.close()
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == jr.SCHEMA_VERSION == 5  # schema 1 goes straight to 5
        other = db.execute("SELECT source, source_symbol FROM fine_candles WHERE time = ?", (T0 + 60,)).fetchone()
        assert other == ("twelvedata", "")


def test_running_the_migration_twice_changes_nothing(tmp_path):
    path = tmp_path / "signals.db"
    v1_file(path)
    first = jr.Journal(path, BINANCE)
    first.rows()
    first.close()
    after_first = dump(path)
    backups = sorted(p.name for p in tmp_path.iterdir() if ".v1-backup-" in p.name)
    again = jr.Journal(path, BINANCE)
    again.rows()
    assert again.backup is None  # nothing to migrate, no second copy
    again.close()
    assert dump(path) == after_first
    assert sorted(p.name for p in tmp_path.iterdir() if ".v1-backup-" in p.name) == backups and len(backups) == 1
    with sqlite3.connect(path) as db:  # the migration itself, run again on the open file, is a no-op
        assert jr.migrate(db, path, BINANCE) is None
    assert dump(path) == after_first


def test_a_failed_migration_leaves_the_file_as_it_was(tmp_path, monkeypatch):
    path = tmp_path / "signals.db"
    v1_file(path)
    original = dump(path)
    real = jr._transaction

    def broken(db, steps):
        real(db, steps[:-2] + [("SELECT no_such_column FROM signals", ())] + steps[-2:])

    monkeypatch.setattr(jr, "_transaction", broken)
    with pytest.raises(sqlite3.OperationalError):
        jr.Journal(path, BINANCE).rows()
    assert dump(path) == original  # rolled back: still schema 1 with every row


def test_a_newer_file_is_refused(tmp_path):
    path = tmp_path / "signals.db"
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version = 9")
    with pytest.raises(RuntimeError, match="schema 9"):
        jr.Journal(path, BINANCE).rows()


def test_a_journal_without_a_feed_refuses_to_open(tmp_path):
    journal = jr.Journal(tmp_path / "signals.db")
    with pytest.raises(RuntimeError, match="no feed"):
        journal.rows()
    assert not (tmp_path / "signals.db").exists()
    journal.bind(BINANCE)
    journal.bind(BINANCE)  # the same feed again is fine
    with pytest.raises(ValueError):
        journal.bind(TWELVE)


def tracker_for(
    path, feed: jr.Feed, fine: pd.DataFrame | None = None, error: Exception | None = None, clock: Any = None
) -> jr.Tracker:
    source = FineSource(fine, error)
    source.name, source.symbol = feed.source, feed.symbol
    extra = {} if clock is None else {"clock": clock}
    return jr.Tracker(jr.Journal(path), source, cost_usd=0.30, timeframe=feed.timeframe, sleep=lambda s: None, **extra)


def test_two_feeds_in_one_file_never_see_each_others_rows_and_may_share_an_id(tmp_path):
    path = tmp_path / "signals.db"
    frame = candles([(100.0, 100.4, 99.8, 100.1)] * 6)
    a = tracker_for(path, BINANCE)
    a.update(frame, [(decision(BUY, T0 + STEP), jr.ORIGIN_LIVE)], now=T0 + 6 * STEP)
    a.journal.close()
    b = tracker_for(path, TWELVE)
    b.update(frame, [(decision(BUY, T0 + STEP), jr.ORIGIN_LIVE), (decision(SELL, T0 + 2 * STEP), jr.ORIGIN_LIVE)], now=T0 + 6 * STEP)
    assert [r["id"] for r in b.journal.rows()] == [f"r1-BUY-{T0 + STEP}", f"r1-SELL-{T0 + 2 * STEP}"]
    assert all(r["source"] == "twelvedata" for r in b.journal.rows())
    b.journal.close()
    a2 = tracker_for(path, BINANCE)
    assert [r["id"] for r in a2.journal.rows()] == [f"r1-BUY-{T0 + STEP}"]  # only its own
    assert jr.outcomes(a2.journal, "all", "all", T0 + 6 * STEP, 8, 0.3)["stats"]["total"] == 1
    assert jr.outcomes(a2.journal, "all", "all", T0 + 6 * STEP, 8, 0.3)["feed"] == {
        "source": "binance", "symbol": "XAUUSDT", "timeframe": "M15"
    }  # fmt: skip
    with sqlite3.connect(path) as db:  # the same id twice in the file, once per feed
        assert db.execute("SELECT COUNT(*) FROM signals WHERE id = ?", (f"r1-BUY-{T0 + STEP}",)).fetchone() == (2,)


def test_the_m1_candles_of_one_feed_never_settle_another_feeds_signal(tmp_path):
    # Binance has M1 candles in which TP came first; the other feed has none: its same-candle order
    # must stay uncertain instead of borrowing Binance's candles from the file.
    from backend.tests.test_journal import both_levels_candles, tp_first_minutes

    path = tmp_path / "signals.db"
    tie = T0 + 2 * STEP
    a = tracker_for(path, BINANCE, tp_first_minutes(tie))
    a.update(both_levels_candles(), [(decision(BUY, T0 + STEP), jr.ORIGIN_LIVE)], now=T0 + STEP + 3)  # announced at its close (late fill)
    a.update(both_levels_candles(), [], now=T0 + 4 * STEP)
    assert a.journal.rows()[0]["state"] == sim.WIN and len(a.journal.fine_candles(tie, tie + STEP)) == 15
    a.journal.close()
    b = tracker_for(path, TWELVE)  # a source that cannot read M1 candles
    b.update(both_levels_candles(), [(decision(BUY, T0 + STEP), jr.ORIGIN_LIVE)], now=T0 + STEP + 3)  # announced at its close (late fill)
    b.update(both_levels_candles(), [], now=T0 + 4 * STEP)
    (row,) = b.journal.rows()
    assert row["state"] == sim.UNCERTAIN and row["uncertain_reason"] == sim.NO_FINE_DATA
    assert len(b.journal.fine_candles(tie, tie + STEP)) == 0


def test_the_origin_filter_keeps_only_announced_signals(tmp_path):
    t = tracker_for(tmp_path / "signals.db", BINANCE)
    frame = candles([(100.0, 100.4, 99.8, 100.1)] * 12)
    t.update(
        frame,
        [
            (decision(BUY, T0 + STEP), jr.ORIGIN_REPLAY),
            (decision(SELL, T0 + 2 * STEP), jr.ORIGIN_LATE),
            (decision(BUY, T0 + 5 * STEP), jr.ORIGIN_LIVE),
        ],
        now=T0 + 12 * STEP,
    )
    announced = jr.outcomes(t.journal, "all", "all", T0 + 12 * STEP, 8, 0.3, origin="announced")
    everything = jr.outcomes(t.journal, "all", "all", T0 + 12 * STEP, 8, 0.3, origin="all")
    assert announced["origins"] == ["live"] and announced["origin"] == "announced"
    assert [r["origin"] for r in announced["rows"]] == ["live"] and announced["stats"]["total"] == 1
    assert everything["origins"] == ["live", "late", "replay"] and everything["stats"]["total"] == 3
    with pytest.raises(ValueError):
        jr.outcomes(t.journal, "all", "all", T0, 8, 0.3, origin="mine")


def test_an_email_result_that_comes_before_its_row_is_written_with_the_row(tmp_path):
    t = tracker_for(tmp_path / "signals.db", BINANCE)
    frame = candles([(100.0, 100.4, 99.8, 100.1)] * 6)
    d = decision(BUY, T0 + STEP)
    t.email_result(d, jr.EMAIL_PENDING, None, None)  # announced; the row goes on the journal thread later
    t.email_result(d, jr.EMAIL_FAILED, "SMTPAuthenticationError: 535 for owner@example.com", T0 + 100)
    t.update(frame, [(d, jr.ORIGIN_LIVE)], now=T0 + 6 * STEP)
    (row,) = t.journal.rows()
    # Only the kind of failure is kept: its leading name (no address, no reply text).
    assert row["email_status"] == "failed" and row["email_reason"] == "SMTPAuthenticationError"
    assert "@" not in row["email_reason"] and " " not in row["email_reason"]
    t.email_result(d, jr.EMAIL_SENT, None, T0 + 200)  # the row is there now: set at once
    assert t.journal.rows()[0]["email_status"] == "sent"
    body = jr.outcomes(t.journal, "all", "all", T0 + 6 * STEP, 8, 0.3)
    assert body["rows"][0]["email"] == {"status": "sent", "reason": None, "at": T0 + 200}
    with pytest.raises(ValueError):
        t.journal.save_email(row["id"], "maybe", None, None)


# --- two feeds with the same M1 timestamps (2026-12-04 inspection) ------------------------------------------

# BUY at 100 (ATR 2): zone 99.5 - 100.5, fill 100.0 at the next candle's open, SL 97, TP 104, E1's TP 106.
# The third candle touches all three: only its M1 candles can tell which came first.
TIE_ROWS = [(100.0, 100.3, 99.9, 100.0), (100.0, 100.4, 99.8, 100.2), (100.2, 106.5, 96.5, 100.0), (100.0, 100.5, 99.5, 100.1)]
# That candle (100.2, 106.5, 96.5, 100.0) in 15 minutes, two ways: up to 106.5 first, or down to 96.5 first.
TP_FIRST = [(100.2, 102.0, 100.1, 101.9), (101.9, 106.5, 101.8, 105.0), (105.0, 105.1, 99.0, 99.2), (99.2, 99.3, 96.5, 97.5)]
TP_FIRST += [(98.9, 99.5, 98.8, 99.4)] * 10 + [(99.4, 100.0, 99.3, 100.0)]
SL_FIRST = [(100.2, 100.3, 98.0, 98.2), (98.2, 98.3, 96.5, 96.8), (96.8, 101.0, 96.7, 100.9), (100.9, 106.5, 100.8, 103.0)]
SL_FIRST += [(103.0, 103.1, 99.9, 100.1)] + [(100.1, 100.2, 100.0, 100.1)] * 9 + [(100.1, 100.2, 99.95, 100.0)]
# Each differs from BINANCE in one part of the feed key or more: source and symbol, source, symbol, timeframe.
OTHER_FEEDS = [TWELVE, jr.Feed("csv", "XAUUSDT", "M15"), jr.Feed("binance", "PAXGUSDT", "M15"), jr.Feed("binance", "XAUUSDT", "M30")]
OHLC = ["open", "high", "low", "close"]


def feed_name(feed: jr.Feed) -> str:
    return "/".join(feed.key())


def ohlc(frame: pd.DataFrame) -> list[tuple[float, ...]]:
    return [tuple(float(v) for v in row) for row in frame[OHLC].itertuples(index=False)]


def test_the_m1_paths_are_one_m15_candle_reached_in_opposite_orders():
    assert len(TP_FIRST) == len(SL_FIRST) == 15
    for path in (TP_FIRST, SL_FIRST):
        assert (path[0][0], max(p[1] for p in path), min(p[2] for p in path), path[-1][3]) == TIE_ROWS[2]


@pytest.mark.parametrize("other", OTHER_FEEDS, ids=feed_name)
def test_two_feeds_with_the_same_m1_timestamps_both_keep_them_and_each_settles_only_its_own_signal(tmp_path, other):
    path = tmp_path / "signals.db"
    tie = T0 + 2 * STEP
    frame = candles(TIE_ROWS)
    row_id = jr.signal_id(1, BUY, T0 + STEP)
    a = tracker_for(path, BINANCE, m1(tie, TP_FIRST), clock=lambda: T0)
    a.update(frame, [(decision(BUY, T0 + STEP), jr.ORIGIN_LIVE)], now=T0 + STEP + 3)  # announced at its close (late fill)
    a.update(frame, [], now=T0 + 4 * STEP)
    b = tracker_for(path, other, m1(tie, SL_FIRST), clock=lambda: T0)
    b.update(frame, [(decision(BUY, T0 + STEP), jr.ORIGIN_LIVE)], now=T0 + STEP + 3)  # announced at its close (late fill)
    b.update(frame, [], now=T0 + 4 * STEP)

    # Both sets of M1 candles are kept, at the very same 15 timestamps: neither replaced the other.
    with sqlite3.connect(path) as db:
        kept = db.execute(
            "SELECT source, source_symbol, feed_timeframe, COUNT(*) FROM fine_candles WHERE time >= ? AND time < ? "
            "GROUP BY source, source_symbol, feed_timeframe",
            (tie, tie + STEP),
        ).fetchall()
        assert db.execute("SELECT COUNT(*) FROM signals WHERE id = ?", (row_id,)).fetchone() == (2,)
    assert sorted(kept) == sorted([(*BINANCE.key(), 15), (*other.key(), 15)])
    assert ohlc(a.journal.fine_candles(tie, tie + STEP)) == TP_FIRST
    assert ohlc(b.journal.fine_candles(tie, tie + STEP)) == SL_FIRST
    # The minute at tie + 60: up to 106.5 in one feed, down to 96.5 in the other.
    assert ohlc(a.journal.fine_candles(tie + 60, tie + 120)) == [TP_FIRST[1]] and TP_FIRST[1][1] == 106.5
    assert ohlc(b.journal.fine_candles(tie + 60, tie + 120)) == [SL_FIRST[1]] and SL_FIRST[1][2] == 96.5

    # Each feed's signal (the same id) is settled by its own candles only.
    (row_a,), (row_b,) = a.journal.rows(), b.journal.rows()
    assert (row_a["state"], row_a["exit_reason"], row_a["resolved_by"]) == (sim.WIN, "tp", sim.BY_M1)
    assert (row_b["state"], row_b["exit_reason"], row_b["resolved_by"]) == (sim.LOSS, "sl", sim.BY_M1)
    # The E1 shadow outcomes too: one row per feed for the id, each from its own candles.
    with sqlite3.connect(path) as db:
        shadows = db.execute(
            "SELECT source, source_symbol, timeframe, state FROM shadow_outcomes WHERE id = ? AND variant = 'E1'", (row_id,)
        ).fetchall()
    assert sorted(shadows) == sorted([(*BINANCE.key(), sim.WIN), (*other.key(), sim.LOSS)])
    (shadow_a,), (shadow_b,) = a.journal.shadow_rows("E1"), b.journal.shadow_rows("E1")
    assert (shadow_a["source"], shadow_a["source_symbol"], shadow_a["timeframe"]) == BINANCE.key()
    assert (shadow_a["sh_state"], shadow_a["sh_exit_reason"], shadow_a["sh_take_profit"]) == (sim.WIN, "tp", 106.0)
    assert (shadow_b["source"], shadow_b["source_symbol"], shadow_b["timeframe"]) == other.key()
    assert (shadow_b["sh_state"], shadow_b["sh_exit_reason"]) == (sim.LOSS, "sl")
    for tracker, state in ((a, sim.WIN), (b, sim.LOSS)):
        body = jr.outcomes(tracker.journal, "all", "all", T0 + 4 * STEP, 8, 0.3)
        assert body["stats"]["total"] == 1 and body["stats"][state] == 1
        assert body["shadow"]["e1"]["stats"]["total"] == 1 and body["shadow"]["e1"]["stats"][state] == 1

    # Worked out again from the file alone, with sources that cannot read M1 candles: each feed reads
    # its own kept candles, never the other feed's at the same timestamps.
    a.journal.close()
    b.journal.close()
    with sqlite3.connect(path) as db:
        db.execute("UPDATE signals SET state = NULL")
        db.execute("DELETE FROM shadow_outcomes")
    a2 = tracker_for(path, BINANCE, clock=lambda: T0)
    b2 = tracker_for(path, other, clock=lambda: T0)
    a2.update(frame, [], now=T0 + 5 * STEP)
    b2.update(frame, [], now=T0 + 5 * STEP)
    assert a2._source.asked == [] and b2._source.asked == []  # nothing asked: 15 kept candles each
    assert [r["state"] for r in a2.journal.rows()] == [sim.WIN] and [r["state"] for r in b2.journal.rows()] == [sim.LOSS]
    assert [r["sh_state"] for r in a2.journal.shadow_rows("E1")] == [sim.WIN]
    assert [r["sh_state"] for r in b2.journal.shadow_rows("E1")] == [sim.LOSS]


@pytest.mark.parametrize("other", OTHER_FEEDS, ids=feed_name)
def test_a_failed_m1_window_of_one_feed_neither_delays_nor_is_cleared_by_another_feed(tmp_path, other):
    path = tmp_path / "signals.db"
    tie = T0 + 2 * STEP
    frame = candles(TIE_ROWS)
    clock = FakeClock(T0 + 4 * STEP)
    a = tracker_for(path, BINANCE, error=DataSourceError("timed out"), clock=clock)
    a.update(frame, [(decision(BUY, T0 + STEP), jr.ORIGIN_LIVE)], now=T0 + STEP + 3)  # announced at its close (late fill)
    a.update(frame, [], now=clock.now)
    window = (1, T0 + 4 * STEP + jr.FINE_RETRY_FIRST)
    assert a.journal.fine_window(tie) == window and a._source.asked == [("M1", tie, tie + STEP)]
    assert (a.journal.rows()[0]["state"], a.journal.rows()[0]["uncertain_reason"]) == (sim.UNCERTAIN, sim.NO_FINE_DATA)

    b = tracker_for(path, other, m1(tie, SL_FIRST), clock=clock)
    b.update(frame, [(decision(BUY, T0 + STEP), jr.ORIGIN_LIVE)], now=T0 + STEP + 3)  # announced at its close (late fill)
    b.update(frame, [], now=clock.now)
    assert b._source.asked == [("M1", tie, tie + STEP)]  # asked at once: A's wait is A's only
    assert b.journal.fine_window(tie) is None and b.journal.rows()[0]["state"] == sim.LOSS
    assert a.journal.fine_window(tie) == window  # B's success did not clear A's window

    a.journal.close()
    again = tracker_for(path, BINANCE, error=DataSourceError("timed out"), clock=clock)
    again.update(frame, [], now=clock.now)
    assert again._source.asked == []  # A's own wait is not over yet
    assert again.journal.fine_window(tie) == window
    (row,) = again.journal.rows()
    assert (row["state"], row["uncertain_reason"]) == (sim.UNCERTAIN, sim.NO_FINE_DATA)  # never settled by B's candles
    assert len(again.journal.fine_candles(tie, tie + STEP)) == 0
    clock.now += jr.FINE_RETRY_FIRST  # its wait is over: A asks again, for itself
    again.update(frame, [], now=clock.now)
    assert again._source.asked == [("M1", tie, tie + STEP)] and again.journal.fine_window(tie)[0] == 2
    assert b.journal.fine_window(tie) is None


def test_the_shadow_start_is_one_per_file_and_each_feed_counts_only_its_own_announced_signals(tmp_path):
    # Known and documented (docs/WEB.md, "Shadow E1"): the meta key carries no feed, so a second feed in the
    # same file reads the first feed's start. Counting stays per feed and never back-fills: a feed's live
    # rows are decided after its own tracker started.
    path = tmp_path / "signals.db"
    frame = candles([(100.0, 100.4, 99.8, 100.1)] * 8)
    a = tracker_for(path, BINANCE, clock=lambda: T0)
    a.update(frame, [(decision(BUY, T0 + STEP), jr.ORIGIN_LIVE)], now=T0 + 2 * STEP)
    b = tracker_for(path, TWELVE, clock=lambda: T0 + 50)
    sent = [(decision(SELL, T0 + 3 * STEP), jr.ORIGIN_LIVE), (decision(BUY, T0 + 5 * STEP), jr.ORIGIN_REPLAY)]
    b.update(frame, sent, now=T0 + 6 * STEP)
    assert a.journal.shadow_started_at("E1") == b.journal.shadow_started_at("E1") == T0
    assert [r["id"] for r in a.journal.shadow_rows("E1")] == [jr.signal_id(1, BUY, T0 + STEP)]
    assert [r["id"] for r in b.journal.shadow_rows("E1")] == [jr.signal_id(1, SELL, T0 + 3 * STEP)]  # not the replay row
    assert jr.outcomes(b.journal, "all", "all", T0 + 6 * STEP, 8, 0.3)["shadow"]["e1"]["stats"]["total"] == 1


# --- the signal timeframe setting -----------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["H1", "M5", "M30", "M1", "", "15", "M15x", 15])
def test_the_signal_timeframe_setting_must_be_m15_the_only_candle_the_simulator_settles(monkeypatch, value):
    monkeypatch.delenv("TRADEPILOT_SIGNAL_TIMEFRAME", raising=False)
    with pytest.raises(ValidationError, match="TRADEPILOT_SIGNAL_TIMEFRAME must be M15"):
        Settings(_env_file=None, signal_timeframe=value)
    if isinstance(value, str):
        monkeypatch.setenv("TRADEPILOT_SIGNAL_TIMEFRAME", value)
        with pytest.raises(ValidationError, match="outcome simulator work on M15 candles only"):
            Settings(_env_file=None)


def test_m15_is_the_default_and_is_read_whatever_its_case_or_spaces(monkeypatch):
    monkeypatch.delenv("TRADEPILOT_SIGNAL_TIMEFRAME", raising=False)
    assert Settings(_env_file=None).signal_timeframe == "M15"
    assert Settings(_env_file=None, signal_timeframe=" m15 ").signal_timeframe == "M15"
    monkeypatch.setenv("TRADEPILOT_SIGNAL_TIMEFRAME", "M15")
    assert Settings(_env_file=None).signal_timeframe == "M15"
