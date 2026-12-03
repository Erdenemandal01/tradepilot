"""The journal per feed: rows, M1 candles and queries kept apart by source + symbol + signal timeframe,
and the migration of a schema-1 file (backup first, one transaction, idempotent).

Every test writes to its own temporary SQLite file.
"""

from __future__ import annotations

import sqlite3

import pandas as pd
import pytest

from backend.app import journal as jr
from backend.app.core import simulate as sim
from backend.app.core.signal import BUY, SELL
from backend.tests.test_journal import STEP, T0, FineSource, candles, decision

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
        assert db.execute("PRAGMA user_version").fetchone()[0] == jr.SCHEMA_VERSION == 4  # schema 1 goes straight to 4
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


def tracker_for(path, feed: jr.Feed, fine: pd.DataFrame | None = None) -> jr.Tracker:
    source = FineSource(fine)
    source.name, source.symbol = feed.source, feed.symbol
    return jr.Tracker(jr.Journal(path), source, cost_usd=0.30, timeframe=feed.timeframe, sleep=lambda s: None)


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
    a.update(both_levels_candles(), [(decision(BUY, T0 + STEP), jr.ORIGIN_LIVE)], now=T0 + 4 * STEP)
    assert a.journal.rows()[0]["state"] == sim.WIN and len(a.journal.fine_candles(tie, tie + STEP)) == 15
    a.journal.close()
    b = tracker_for(path, TWELVE)  # a source that cannot read M1 candles
    b.update(both_levels_candles(), [(decision(BUY, T0 + STEP), jr.ORIGIN_LIVE)], now=T0 + 4 * STEP)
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
