"""Signal quality in the journal (schema 5, backend/app/journal.py): diagnostics written once with each new
row, the S1 repetition index counted inside the insert transaction, S1 eligibility (NULL, never 0, when a row
cannot be judged), the back-fill, the late fill of the main outcome, GET /api/quality's body and the one
frozen evaluation. S1 is a shadow variant: never announced.

Every test writes to its own temporary SQLite file. No network: M1 candles come from a fake source.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

import numpy as np
import pandas as pd
import pytest

from backend.app import journal as jr
from backend.app import live
from backend.app.core import quality as qa
from backend.app.core import shadow as shd
from backend.app.core import simulate as sim
from backend.app.core import structure as st
from backend.app.core.signal import BUY, SELL
from backend.app.live import LiveFeed
from backend.tests.test_grades import v3_file
from backend.tests.test_journal import STEP, T0, FineSource, decision, m1
from backend.tests.test_journal_feeds import BINANCE, dump, v1_file
from backend.tests.test_live import UP, FakeClock, FakeSource, make_settings, opens_at
from backend.tests.test_shadow import v2_file

START = T0  # the tracker's clock in these tests: the start keys it writes
# Linear legs between turning points: swing lows at candles 4, 12, 20, swing highs at 8, 16, 24 (k = 2).
# A swing at candle i is confirmed by the close of candle i + 2.
ZIGZAG = [(0, 100.0), (4, 90.0), (8, 100.0), (12, 85.0), (16, 95.0), (20, 88.0), (24, 99.0), (28, 92.0)]
KEPT = (
    "swing_def", "swing_time", "swing_price", "swing_since", "swing_hole", "swing_rep_index", "swing_index_complete",
    "s1", "s1_reason", "run_first_close", "any_pivot_since", "any_pivot_rep_index", "leg_rep_index", "entry_from",
)  # fmt: skip
OTHER_FEED = jr.Feed("other", "XAUOTHER", "M15")


def opens(i: int, start: int = T0) -> int:
    """Open time of candle i."""
    return start + i * STEP


def closes(i: int, start: int = T0) -> int:
    """Close time of candle i."""
    return start + (i + 1) * STEP


def zigzag(points: list[tuple[int, float]] = ZIGZAG, start: int = T0) -> pd.DataFrame:
    xs = [p[0] for p in points]
    mids = np.interp(np.arange(xs[-1] + 1), xs, [p[1] for p in points])
    return pd.DataFrame(
        {
            "time": [opens(i, start) for i in range(len(mids))], "open": mids, "high": mids + 1.0, "low": mids - 1.0,
            "close": mids, "volume": 1.0, "closed": True,
        }
    )  # fmt: skip


# A swing low at candle 2 (98.0), confirmed by the close of candle 4; the trade candles follow from candle 5 on.
PREFIX = [
    (100.0, 100.5, 99.5, 100.0), (100.0, 100.4, 99.0, 99.2), (99.2, 99.3, 98.0, 98.2), (98.2, 99.5, 98.5, 99.4),
    (99.4, 100.2, 99.0, 100.0),
]  # fmt: skip


def anchored(rows: list[tuple[float, float, float, float]], start: int = T0) -> pd.DataFrame:
    """Closed candles: the swing-low prefix, then ``rows`` (the first of them is the signal candle, candle 5)."""
    return pd.DataFrame(
        [
            {"time": opens(i, start), "open": o, "high": h, "low": lo, "close": c, "volume": 1.0, "closed": True}
            for i, (o, h, lo, c) in enumerate([*PREFIX, *rows])
        ]
    )


def long_v(n: int = 1400, pivot: int = 1370) -> pd.DataFrame:
    """n flat candles (ATR 1.0, no swing) with one sharp V: a swing low at ``pivot`` and a bullish zone there."""
    frame = pd.DataFrame(
        {
            "time": [opens(i) for i in range(n)], "open": 100.0, "high": 100.5, "low": 99.5, "close": 100.0,
            "volume": 1.0, "closed": True,
        }
    )  # fmt: skip
    frame.loc[pivot, ["open", "high", "low", "close"]] = [100.0, 100.5, 97.0, 97.5]
    frame.loc[pivot + 1, ["open", "high", "low", "close"]] = [99.5, 102.0, 99.5, 101.5]
    frame.loc[pivot + 2, ["open", "high", "low", "close"]] = [101.5, 102.0, 99.5, 100.0]
    return frame


def qtracker(tmp_path, source=None, clock_at: float = START, name: str = "signals.db", **options: Any) -> jr.Tracker:
    return jr.Tracker(
        jr.Journal(tmp_path / name), source or FineSource(), cost_usd=0.30, sleep=lambda s: None,
        clock=lambda: clock_at, **options,
    )  # fmt: skip


def diag_of(t: jr.Tracker, side: str, at: int) -> dict[str, Any] | None:
    return t.journal.diagnostics(jr.signal_id(1, side, at))


def kept(d: dict[str, Any] | None) -> tuple | None:
    return None if d is None else tuple(d[name] for name in KEPT)


def all_diagnostics(path) -> dict[str, dict[str, Any]]:
    with sqlite3.connect(path) as db:
        db.row_factory = sqlite3.Row
        return {row["id"]: dict(row) for row in db.execute("SELECT * FROM signal_diagnostics")}


def meta(path) -> dict[str, str]:
    with sqlite3.connect(path) as db:
        return dict(db.execute("SELECT key, value FROM meta").fetchall())


# --- schema 5: the migration ---------------------------------------------------------------------------------


def v4_file(path) -> None:
    """A schema-4 file (grades, shadow outcomes, meta) with one live row and its grade."""
    with sqlite3.connect(path) as db:
        for sql in (jr._SIGNALS_TABLE.format(name="signals"), jr._FINE_TABLE.format(name="fine_candles"),
                    jr._WINDOWS_TABLE.format(name="fine_windows"), jr._INDEX):  # fmt: skip
            db.execute(sql)
        for sql, args in [*jr._V3_STEPS, *jr._v4_fill(1.0)]:
            db.execute(sql, args)
        db.execute(
            "INSERT INTO signals (source, source_symbol, timeframe, id, rules_version, side, signal_time, decided_at, origin, "
            "entry, zone_low, zone_high, expires_at, sl, tp, sl_distance, tp_distance, atr, state, net_r, grade, grade_reason) "
            "VALUES ('binance', 'XAUUSDT', 'M15', ?, 1, 'BUY', ?, ?, 'live', 100, 99.5, 100.5, ?, 97, 104, 3, 4, 2, 'win', 1.2, "
            "'A', 'aligned')",
            (f"r1-BUY-{T0}", T0, T0 + 2, T0 + 1800),
        )
        db.execute("PRAGMA user_version = 4")


def v5_file(path) -> None:
    v4_file(path)
    with sqlite3.connect(path) as db:
        for sql, args in jr._V5_STEPS:
            db.execute(sql, args)
        db.execute("PRAGMA user_version = 5")


def everything(path) -> dict[str, Any]:
    found = dump(path)
    with sqlite3.connect(path) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        for name in ("meta", "shadow_outcomes", "signal_diagnostics"):
            if name in tables:
                found[name] = sorted(db.execute(f"SELECT * FROM {name}").fetchall(), key=repr)
    return found


@pytest.mark.parametrize("version, build", [(1, v1_file), (2, v2_file), (3, v3_file), (4, v4_file), (5, v5_file)])
def test_every_older_file_migrates_with_one_backup_and_no_back_fill(tmp_path, version, build):
    path = tmp_path / "signals.db"
    build(path)
    original = dump(path)
    journal = jr.Journal(path, BINANCE)
    rows = journal.rows()
    assert rows and journal.backup is not None and journal.backup.name.startswith(f"signals.db.v{version}-backup-")
    assert dump(journal.backup) == original  # the untouched file
    # The migration writes no start key and no diagnostics row: the tracker does that.
    assert journal.diagnostics_started_at() is None and journal.s1_started_at() is None
    assert journal.s1_evaluation() is None
    journal.close()
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == jr.SCHEMA_VERSION
        columns = [r[1] for r in db.execute("PRAGMA table_info(signal_diagnostics)")]
        assert columns == ["source", "source_symbol", "timeframe", "id", *jr.DIAG_COLUMNS]
        assert db.execute("SELECT COUNT(*) FROM signal_diagnostics").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM position_candles").fetchone()[0] == 0
        keys = {r[0] for r in db.execute("SELECT key FROM meta")}
        assert not keys & {jr.DIAG_STARTED_KEY, jr.S1_STARTED_KEY, jr.S1_EVALUATION_KEY}
    after = everything(path)
    again = jr.Journal(path, BINANCE)
    again.rows()
    assert again.backup is None  # idempotent: nothing to migrate, no second copy
    again.close()
    assert everything(path) == after
    assert len([p for p in tmp_path.iterdir() if "-backup-" in p.name]) == 1


def test_the_schema_5_table_has_the_shared_spec_columns():
    for name in (
        "diag_version", "computed_at", "backfilled", "context_complete", "incomplete_reason", "swing_def", "swing_time",
        "swing_price", "swing_since", "swing_rep_index", "swing_index_complete", "s1", "any_pivot_since",
        "any_pivot_rep_index", "leg_rep_index", "swing_formed_closed", "swing_span_closed", "m15_structure",
        "m15_structure_reason", "h1_structure", "bull_zone_dist_atr", "bull_zone_state", "bull_zone_known_at",
        "bear_zone_dist_atr", "bear_zone_state", "bear_zone_known_at", "ny_hour", "ny_session", "atr_baseline",
        "atr_ratio", "atr_regime", "news_window", "news_event_ids", "news_mode", "news_calendar", "entry_from",
        # the look-ahead critic's additions: the reason a row cannot be judged, the hole flag and the single-run mark
        "s1_reason", "swing_hole", "run_first_close",
    ):  # fmt: skip
        assert name in jr.DIAG_COLUMNS, name


def test_a_failed_schema_5_step_leaves_the_schema_4_file_as_it_was(tmp_path, monkeypatch):
    path = tmp_path / "signals.db"
    v4_file(path)
    original = everything(path)
    real = jr._transaction

    def broken(db, steps):
        real(db, steps[:-1] + [("SELECT no_such_column FROM signals", ())] + steps[-1:])

    monkeypatch.setattr(jr, "_transaction", broken)
    with pytest.raises(sqlite3.OperationalError):
        jr.Journal(path, BINANCE).rows()
    assert everything(path) == original
    with sqlite3.connect(path) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert "signal_diagnostics" not in tables


def test_a_file_newer_than_the_current_schema_is_refused(tmp_path):
    path = tmp_path / "signals.db"
    with sqlite3.connect(path) as db:
        db.execute(f"PRAGMA user_version = {jr.SCHEMA_VERSION + 1}")
    with pytest.raises(RuntimeError, match=f"schema {jr.SCHEMA_VERSION + 1}"):
        jr.Journal(path, BINANCE).rows()


# --- the repetition index: counted in the insert transaction -------------------------------------------------


def test_one_replay_batch_gets_indices_1_2_3_in_signal_order(tmp_path):
    t = qtracker(tmp_path)
    w = closes(12) + 5.0  # the start that replays them: within a day of the anchor
    batch = [decision(BUY, closes(i)) for i in (11, 7, 9)]  # handed over out of order: written oldest first
    t.update(zigzag(), [(d, jr.ORIGIN_REPLAY) for d in batch], now=w)
    found = [kept(diag_of(t, BUY, closes(i)))[3:8] for i in (7, 9, 11)]
    # (since, hole, rep_index, index_complete, s1): anchor L4, confirmed by the close of candle 6.
    assert found == [(closes(6), 0, 1, 1, 1), (closes(6), 0, 2, 1, 0), (closes(6), 0, 3, 1, 0)]
    assert all(diag_of(t, BUY, closes(i))["s1_reason"] is None for i in (7, 9, 11))


def test_what_the_index_counts_and_what_it_never_counts(tmp_path):
    t = qtracker(tmp_path)
    frame = zigzag()
    # A legacy row without diagnostics (written before schema 5): it counts.
    assert t.journal.record([t.row_for(decision(BUY, closes(7)), frame, jr.ORIGIN_LIVE, closes(7) + 3, diagnose=False)]) == 1
    assert diag_of(t, BUY, closes(7)) is None
    # Another rules version, the other side and another feed: never counted.
    other_rules = t.row_for(decision(BUY, closes(8)), frame, jr.ORIGIN_LIVE, closes(8) + 3)
    other_rules.update(rules_version=2, id=jr.signal_id(2, BUY, closes(8)))
    t.journal.record([other_rules])
    t.journal.record([t.row_for(decision(SELL, closes(i)), frame, jr.ORIGIN_LIVE, closes(i) + 3) for i in (11, 12)])
    other = jr.Journal(t.journal.path, OTHER_FEED)
    other.record([t.row_for(decision(BUY, closes(i)), frame, jr.ORIGIN_LIVE, closes(i) + 3) for i in (8, 10, 11)])
    other.close()
    # The replay batch: closes(10) is a DUPLICATE of closes(9) (still valid when it closed): no row, no count.
    batch = [decision(BUY, closes(i)) for i in (9, 10, 12)]
    written = t.journal.record(t.row_for(d, frame, jr.ORIGIN_REPLAY, closes(13) + 5.0) for d in batch)
    assert written == 2  # signal rows only: the diagnostics rows are not counted
    assert diag_of(t, BUY, closes(10)) is None and t.journal.get(jr.signal_id(1, BUY, closes(10))) is None
    assert (diag_of(t, BUY, closes(9))["swing_rep_index"], diag_of(t, BUY, closes(9))["s1"]) == (2, 0)  # the legacy row
    assert diag_of(t, BUY, closes(12))["swing_rep_index"] == 3  # closes(7) and closes(9); never the dropped closes(10)
    assert diag_of(t, SELL, closes(12))["swing_rep_index"] == 2  # the SELLs count only each other (anchor H8)


def test_a_swing_confirmed_on_the_signal_candle_starts_a_new_count(tmp_path):
    t = qtracker(tmp_path)
    frame = zigzag()
    for i in (9, 11, 14):  # L12 is confirmed by the close of candle 14: the BUY there is its first signal
        t.update(frame, [(decision(BUY, closes(i)), jr.ORIGIN_LIVE)], now=closes(i) + 3)
    tie = diag_of(t, BUY, closes(14))
    assert (tie["swing_time"], tie["swing_since"], tie["swing_rep_index"], tie["s1"]) == (opens(12), closes(14), 1, 1)
    assert diag_of(t, BUY, closes(11))["swing_rep_index"] == 2  # L4's second signal


def test_signals_between_a_pivot_and_its_confirmation_belong_to_the_previous_anchor(tmp_path):
    t = qtracker(tmp_path)
    frame = zigzag()
    for i in (11, 13):  # candle 12 is the L12 pivot; it is confirmed only by the close of candle 14
        t.update(frame, [(decision(BUY, closes(i)), jr.ORIGIN_LIVE)], now=closes(i) + 3)
    d = diag_of(t, BUY, closes(13))
    assert (d["swing_time"], d["swing_rep_index"], d["s1"]) == (opens(4), 2, 0)


def test_the_leg_and_any_pivot_indices_are_kept_beside_and_never_choose(tmp_path):
    t = qtracker(tmp_path)
    frame = zigzag()
    for i in (7, 9, 11):
        t.update(frame, [(decision(BUY, closes(i)), jr.ORIGIN_LIVE)], now=closes(i) + 3)
    d = diag_of(t, BUY, closes(11))
    assert d["any_pivot_since"] == closes(10)  # H8, the last pivot of either kind
    assert d["any_pivot_rep_index"] == 1  # nothing since H8's confirmation
    row = t.journal.get(jr.signal_id(1, BUY, closes(11)))
    if row["leg_id"] is None:
        assert d["leg_rep_index"] is None
    else:
        same = [r for r in t.journal.rows() if r["leg_id"] == row["leg_id"] and r["signal_time"] < closes(11)]
        assert d["leg_rep_index"] == 1 + len(same)
    assert d["s1"] == 0  # definition A decides; B and C are descriptive


def test_record_writes_each_row_and_its_diagnostics_once_and_leaves_an_existing_id_alone(tmp_path):
    t = qtracker(tmp_path)
    frame = zigzag()
    row = t.row_for(decision(BUY, closes(7)), frame, jr.ORIGIN_LIVE, closes(7) + 3)
    assert t.journal.record([row]) == 1
    before = all_diagnostics(t.journal.path)
    changed = t.row_for(decision(BUY, closes(7), entry=150.0), frame, jr.ORIGIN_REPLAY, closes(20))
    changed["diag"]["swing_since"] = 1  # whatever it says: an existing id gets nothing new
    assert t.journal.record([changed]) == 0
    assert all_diagnostics(t.journal.path) == before


# --- insert once, restarts ---------------------------------------------------------------------------------


def test_recording_again_and_restarting_leave_the_stored_values_byte_identical(tmp_path):
    first = qtracker(tmp_path)
    frame = zigzag()
    sent = [decision(BUY, closes(i)) for i in (7, 9, 11)] + [decision(SELL, closes(i)) for i in (11, 13)]
    for d in sent:
        first.update(frame, [(d, jr.ORIGIN_LIVE)], now=d.result.signal_time + 3)
    stored = all_diagnostics(first.journal.path)
    assert len(stored) == 5
    first.update(frame, [(d, jr.ORIGIN_REPLAY) for d in sent], now=closes(20))  # the same rows again
    first.journal.close()
    again = qtracker(tmp_path, clock_at=START + 10 * 86400)  # a later restart replays them
    again.update(frame, [(d, jr.ORIGIN_REPLAY) for d in sent], now=closes(28) + 5)
    again.update(frame, [], now=closes(28) + 6)
    after = all_diagnostics(again.journal.path)
    assert {k: kept(v) for k, v in after.items()} == {k: kept(v) for k, v in stored.items()}
    assert after == stored  # nothing is ever rewritten, not even computed_at
    with sqlite3.connect(again.journal.path) as db:
        assert db.execute("SELECT COUNT(*), COUNT(DISTINCT id) FROM signals").fetchone() == (5, 5)


def test_a_replay_row_decided_long_after_its_anchor_is_never_judged(tmp_path):
    t = qtracker(tmp_path)
    w = closes(11) + 30 * 3600.0  # a restart 30 h later replays this candle
    t.update(zigzag(), [(decision(BUY, closes(11)), jr.ORIGIN_REPLAY)], now=w)
    d = diag_of(t, BUY, closes(11))
    assert d["swing_since"] == closes(6) and d["swing_rep_index"] == 1
    assert (d["swing_index_complete"], d["s1"], d["s1_reason"]) == (0, None, qa.SPAN)
    # The rejected test on signal_time (t - since < 192 x 900) would have called this row complete:
    assert closes(11) - closes(6) < qa.COVERAGE_SECONDS


def test_the_span_bound_is_strict_on_decided_at(tmp_path):
    since = closes(6)
    inside = qtracker(tmp_path, name="inside.db")
    inside.journal.record([inside.row_for(decision(BUY, closes(7)), zigzag(), jr.ORIGIN_REPLAY, since + 86_399.999)])
    edge = qtracker(tmp_path, name="edge.db")
    edge.journal.record([edge.row_for(decision(BUY, closes(7)), zigzag(), jr.ORIGIN_REPLAY, since + 86_400.0)])
    assert (diag_of(inside, BUY, closes(7))["s1"], diag_of(inside, BUY, closes(7))["s1_reason"]) == (1, None)
    assert (diag_of(edge, BUY, closes(7))["s1"], diag_of(edge, BUY, closes(7))["s1_reason"]) == (None, qa.SPAN)


def test_after_a_downtime_over_48_hours_the_replay_rows_are_not_judged(tmp_path):
    frame = zigzag()
    first = qtracker(tmp_path)
    first.update(frame.iloc[:10], [(decision(BUY, closes(7)), jr.ORIGIN_LIVE)], now=closes(7) + 3)
    first.journal.close()
    # The server was off for over two days; its start replays the candles of the last 48 h. A replay row whose
    # anchor is far older than its decision time cannot be judged, whatever its signal time says.
    w = closes(28) + 50 * 3600.0
    again = qtracker(tmp_path, clock_at=w)
    again.update(frame, [(decision(BUY, closes(i)), jr.ORIGIN_REPLAY) for i in (11, 22, 27)], now=w)
    for i in (11, 22, 27):
        d = diag_of(again, BUY, closes(i))
        assert (d["s1"], d["s1_reason"], d["swing_index_complete"]) == (None, qa.SPAN, 0), i
    assert kept(diag_of(again, BUY, closes(7)))[7] == 1  # the live row's stored s1 stays as written


def test_a_restart_that_replays_a_row_the_live_run_never_sent(tmp_path):
    frame = zigzag()
    first = qtracker(tmp_path)
    for i in (7, 11):
        first.update(frame, [(decision(BUY, closes(i)), jr.ORIGIN_LIVE)], now=closes(i) + 3)
    stored = all_diagnostics(first.journal.path)
    assert diag_of(first, BUY, closes(11))["swing_rep_index"] == 2
    first.journal.close()
    # A restart under 48 h: the replay (another H1 frame start) calls closes(9) "sent"; the live run had not.
    w2 = closes(12) + 10.0
    again = qtracker(tmp_path, clock_at=w2)
    again.update(frame, [(decision(BUY, closes(i)), jr.ORIGIN_REPLAY) for i in (7, 9)], now=w2)
    assert diag_of(again, BUY, closes(9))["swing_rep_index"] == 2
    # The earlier stored rows are unchanged ...
    after = all_diagnostics(again.journal.path)
    assert all(after[k] == v for k, v in stored.items())
    # ... the audit (rows decided by the row's own decision time) gives the stored value back, while a naive
    # re-derivation from the journal as it is now would count the row added later.
    row_id = jr.signal_id(1, BUY, closes(11))
    assert again.journal.audit_rep_index(row_id) == 2 == after[row_id]["swing_rep_index"]
    naive = 1 + sum(1 for r in again.journal.rows(side=BUY) if closes(6) <= r["signal_time"] < closes(11))
    assert naive == 3
    # A later live row counts it.
    again.update(frame, [(decision(BUY, closes(13)), jr.ORIGIN_LIVE)], now=closes(13) + 3)
    assert diag_of(again, BUY, closes(13))["swing_rep_index"] == 4


def test_a_failed_journal_write_makes_the_rows_whose_span_holds_it_not_judged(tmp_path, monkeypatch):
    t = qtracker(tmp_path)
    frame = zigzag()
    t.update(frame, [(decision(BUY, closes(7)), jr.ORIGIN_LIVE)], now=closes(7) + 3)

    def locked(rows):
        list(rows)
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(t.journal, "record", locked)
    with pytest.raises(sqlite3.OperationalError):
        t.update(frame, [(decision(BUY, closes(9)), jr.ORIGIN_LIVE)], now=closes(9) + 3)
    monkeypatch.undo()
    t.update(frame, [(decision(BUY, closes(11)), jr.ORIGIN_LIVE)], now=closes(11) + 3)
    gap = diag_of(t, BUY, closes(11))
    assert (gap["s1"], gap["s1_reason"], gap["swing_rep_index"]) == (None, qa.JOURNAL_GAP, 2)  # closes(9) was lost
    # A row whose span starts after the lost write is judged as usual.
    t.update(frame, [(decision(BUY, closes(15)), jr.ORIGIN_LIVE)], now=closes(15) + 3)
    assert (diag_of(t, BUY, closes(15))["s1"], diag_of(t, BUY, closes(15))["s1_reason"]) == (1, None)


@pytest.mark.parametrize("step", ["shadow_start", "meta_once", "start_s1"])
def test_a_batch_lost_in_a_start_step_before_the_write_is_a_journal_gap_too(tmp_path, monkeypatch, step):
    # The first update of a process runs the start steps (and, on a fresh process, the migration with its
    # backup) before the batch is written: a failure there loses the batch just as a failed record() does.
    t = qtracker(tmp_path)
    frame = zigzag()
    real = getattr(t.journal, step)
    failed: list[int] = []

    def fails_once(*args, **kwargs):
        if not failed:
            failed.append(1)
            raise sqlite3.OperationalError("database is locked")
        return real(*args, **kwargs)

    monkeypatch.setattr(t.journal, step, fails_once)
    replay = [(decision(BUY, closes(7)), jr.ORIGIN_REPLAY), (decision(BUY, closes(9)), jr.ORIGIN_REPLAY)]
    with pytest.raises(sqlite3.OperationalError):
        t.update(frame, replay, now=closes(10))
    assert t.journal.rows() == []  # the first-load batch never reached the file
    t.update(frame, [(decision(BUY, closes(11)), jr.ORIGIN_LIVE)], now=closes(11) + 3)
    lost = diag_of(t, BUY, closes(11))
    # Without the guard this row would be (rep 1, s1 1): the "first" signal of a swing whose earlier rows were lost.
    assert (lost["s1"], lost["s1_reason"], lost["swing_rep_index"]) == (None, qa.JOURNAL_GAP, 1)


def test_a_failure_after_the_batch_was_written_is_no_journal_gap(tmp_path, monkeypatch):
    t = qtracker(tmp_path)
    frame = zigzag()
    t.update(frame, [], now=closes(6) + 3)

    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(t, "_settle", broken)  # the outcomes step fails after the write
    with pytest.raises(sqlite3.OperationalError):
        t.update(frame, [(decision(BUY, closes(7)), jr.ORIGIN_LIVE)], now=closes(7) + 3)
    monkeypatch.undo()
    assert [r["signal_time"] for r in t.journal.rows()] == [closes(7)] and t._gaps == []
    t.update(frame, [(decision(BUY, closes(9)), jr.ORIGIN_LIVE)], now=closes(9) + 3)
    later = diag_of(t, BUY, closes(9))
    assert (later["s1"], later["s1_reason"], later["swing_rep_index"]) == (0, None, 2)  # judged as usual


# --- eligibility: NULL, never 0 ------------------------------------------------------------------------------


def test_s1_is_null_never_0_for_every_reason_and_skipped_holds_only_eligible_rows(tmp_path, monkeypatch):
    t = qtracker(tmp_path)
    frame = zigzag()
    holed = frame.drop(index=[9]).reset_index(drop=True)  # inside [anchor - 2 candles, signal candle] of closes(11)
    t.update(frame, [(decision(BUY, closes(5)), jr.ORIGIN_LIVE)], now=closes(5) + 3)  # L4 is confirmed at closes(6)
    t.journal.record([t.row_for(decision(BUY, closes(11)), holed, jr.ORIGIN_LIVE, closes(11) + 3)])
    graded = {"grade": "B", "reason": "disabled", "digest_id": None, "graded_at": None}
    t.journal.record([t.row_for(decision(BUY, closes(13)), frame, jr.ORIGIN_LIVE, None, graded)])
    t.update(frame, [(decision(SELL, closes(15)), jr.ORIGIN_LIVE)], now=closes(15) + 2 * 86400)  # decided much later
    t.update(frame, [(decision(BUY, closes(16)), jr.ORIGIN_LIVE)], now=closes(16) + 3)  # eligible: L12, first
    t.update(frame, [(decision(BUY, closes(18)), jr.ORIGIN_LIVE)], now=closes(18) + 3)  # eligible: L12, second
    reasons = {
        (side, i): (diag_of(t, side, closes(i))["s1"], diag_of(t, side, closes(i))["s1_reason"])
        for side, i in ((BUY, 5), (BUY, 11), (BUY, 13), (SELL, 15), (BUY, 16), (BUY, 18))
    }
    assert reasons == {
        (BUY, 5): (None, qa.NO_ANCHOR), (BUY, 11): (None, qa.HOLE), (BUY, 13): (None, qa.NO_DECIDED_AT),
        (SELL, 15): (None, qa.SPAN), (BUY, 16): (1, None), (BUY, 18): (0, None),
    }  # fmt: skip
    body = jr.quality_body(t.journal, "all", "all", closes(28) + 3 * 86400)
    assert body["forward"]["c0"]["selected"] == 2
    assert body["forward"]["s1"]["selected"] == 1 and body["forward"]["skipped"]["selected"] == 1
    assert body["excluded"]["index_incomplete"] == 4
    assert body["ineligible_by_reason"] == {qa.NO_ANCHOR: 1, qa.HOLE: 1, qa.NO_DECIDED_AT: 1, qa.SPAN: 1}


def test_run_first_close_is_stored_and_marks_the_single_run_rows(tmp_path):
    t = qtracker(tmp_path)
    frame = zigzag()
    t.update(frame.iloc[:10], [], now=closes(9) + 3)  # this process's first answer ends with the close of candle 9
    assert t.run_first_close == closes(9)
    for i in (11, 15):
        t.update(frame, [(decision(BUY, closes(i)), jr.ORIGIN_LIVE)], now=closes(i) + 3)
    assert diag_of(t, BUY, closes(11))["run_first_close"] == diag_of(t, BUY, closes(15))["run_first_close"] == closes(9)
    rows = t.journal.quality_rows()
    assert [r["signal_time"] for r in jr.single_run(rows)] == [closes(15)]  # L12 confirmed after the first close
    body = jr.quality_body(t.journal, "all", "all", closes(28))
    assert body["single_run"]["rows"] == 1 and body["single_run"]["c0"]["selected"] == 1


def test_s1_never_depends_on_the_other_diagnostics(tmp_path, monkeypatch):
    frame = long_v()
    sent = [decision(BUY, closes(1380), entry=100.0, atr=1.0), decision(BUY, closes(1390), entry=100.0, atr=1.0)]

    def run(name: str) -> list[tuple]:
        t = qtracker(tmp_path, name=name)
        for d in sent:
            t.update(frame, [(d, jr.ORIGIN_LIVE)], now=d.result.signal_time + 3)
        return [kept(diag_of(t, BUY, d.result.signal_time)) for d in sent]

    good = run("good.db")
    assert [g[7] for g in good] == [1, 0]
    with sqlite3.connect(tmp_path / "good.db") as db:
        assert db.execute("SELECT MIN(context_complete) FROM signal_diagnostics").fetchone()[0] == 1

    def boom(*args, **kwargs):
        raise ValueError("zone step failed")

    monkeypatch.setattr(st, "find_zones", boom)  # one context step fails inside core.quality
    assert run("zones.db") == good
    with sqlite3.connect(tmp_path / "zones.db") as db:
        assert db.execute("SELECT DISTINCT incomplete_reason FROM signal_diagnostics").fetchall() == [(qa.CONTEXT_ERROR,)]
    monkeypatch.setattr(qa, "diagnostics", boom)  # the whole of it fails: the anchor is looked for on its own
    assert run("whole.db") == good
    with sqlite3.connect(tmp_path / "whole.db") as db:
        assert db.execute("SELECT DISTINCT incomplete_reason, context_complete FROM signal_diagnostics").fetchall() == [
            ("error", 0)
        ]


def test_the_diagnostics_columns_hold_the_point_in_time_context(tmp_path):
    t = qtracker(tmp_path)
    frame = long_v()
    news = {"news_window": "in_window", "news_event_ids": ["cpi-1", 7], "news_mode": "shadow", "news_calendar": "ok"}
    t.update(frame, [(decision(BUY, closes(1380), entry=100.0, atr=1.0), jr.ORIGIN_LIVE, None, news)], now=closes(1380) + 3)
    d = diag_of(t, BUY, closes(1380))
    expected = qa.diagnostics(frame, closes(1380), BUY, 100.0, 1.0).to_dict()
    for name, value in expected.items():
        if name in jr.DIAG_COLUMNS:
            assert d[name] == (int(value) if isinstance(value, bool) else value), name
    assert (d["news_window"], json.loads(d["news_event_ids"]), d["news_mode"], d["news_calendar"]) == (
        "in_window", ["cpi-1", "7"], "shadow", "ok"
    )  # fmt: skip
    assert d["diag_version"] == qa.DIAG_VERSION and d["swing_def"] == "A" and d["backfilled"] == 0
    assert d["computed_at"] == START and d["entry_from"] is None  # decided 3 s after its close
    # A later candle changes nothing: the same row judged on the frame cut at its close.
    cut = qa.diagnostics(frame.iloc[:1381], closes(1380), BUY, 100.0, 1.0).to_dict()
    assert cut == expected


def test_a_context_value_the_feed_did_not_send_is_left_empty(tmp_path):
    t = qtracker(tmp_path)
    frame = zigzag()
    odd = {"news_window": "maybe", "news_event_ids": "cpi", "news_mode": 3, "news_calendar": "broken"}
    t.update(frame, [(decision(BUY, closes(7)), jr.ORIGIN_LIVE, None, odd)], now=closes(7) + 3)
    t.update(frame, [(decision(BUY, closes(9)), jr.ORIGIN_LIVE)], now=closes(9) + 3)  # two-element entry
    for i in (7, 9):
        d = diag_of(t, BUY, closes(i))
        assert (d["news_window"], d["news_event_ids"], d["news_mode"], d["news_calendar"]) == (None, None, None, None)


# --- the back-fill ---------------------------------------------------------------------------------------


def test_older_rows_in_the_frame_are_back_filled_once_and_never_enter_the_forward_sample(tmp_path):
    frame = zigzag()
    old = qtracker(tmp_path)
    legacy = [
        old.row_for(decision(BUY, closes(7)), frame, jr.ORIGIN_LIVE, closes(7) + 3, diagnose=False),
        old.row_for(decision(BUY, closes(9)), frame, jr.ORIGIN_REPLAY, closes(12), diagnose=False),
        old.row_for(decision(BUY, T0 - 10 * STEP), frame, jr.ORIGIN_LIVE, T0 - 9 * STEP, diagnose=False),  # before the frame
    ]
    old.journal.record(legacy)
    old.journal.close()
    later = closes(28) + 100.0
    t = qtracker(tmp_path, clock_at=later)
    t.update(frame, [], now=later)
    live_row, replay_row = diag_of(t, BUY, closes(7)), diag_of(t, BUY, closes(9))
    assert diag_of(t, BUY, T0 - 10 * STEP) is None  # its signal candle is not in the frame
    assert live_row["backfilled"] == replay_row["backfilled"] == 1
    assert live_row["entry_from"] is None and live_row["news_window"] is None  # never the late-fill change
    assert (live_row["swing_rep_index"], live_row["s1"]) == (1, 1)
    assert (replay_row["swing_rep_index"], replay_row["s1"]) == (2, 0)
    body = jr.quality_body(t.journal, "all", "all", later)
    assert body["forward"]["c0"]["selected"] == 0
    assert body["pre_start"]["rows"] == 1 and body["pre_start"]["s1"]["selected"] == 1
    assert body["excluded"]["replay"] == 1 and body["excluded"]["no_diag"] == 1
    # Once per process: a row added later is left for the next start.
    t.journal.record([t.row_for(decision(BUY, closes(11)), frame, jr.ORIGIN_LIVE, closes(11) + 3, diagnose=False)])
    t.update(frame, [], now=later + 1)
    assert diag_of(t, BUY, closes(11)) is None
    t.journal.close()
    again = qtracker(tmp_path, clock_at=later + 2)
    again.update(frame, [], now=later + 2)
    assert diag_of(again, BUY, closes(11))["backfilled"] == 1


def test_the_back_fill_counts_only_rows_decided_by_the_rows_own_decision(tmp_path):
    frame = zigzag()
    old = qtracker(tmp_path)
    old.journal.record([old.row_for(decision(BUY, closes(11)), frame, jr.ORIGIN_LIVE, closes(11) + 3, diagnose=False)])
    # Inserted later by a restart (decided after the closes(11) row), with an earlier signal time.
    old.journal.record([old.row_for(decision(BUY, closes(9)), frame, jr.ORIGIN_REPLAY, closes(20), diagnose=False)])
    old.journal.close()
    t = qtracker(tmp_path, clock_at=closes(28))
    t.update(frame, [], now=closes(28))
    assert diag_of(t, BUY, closes(11))["swing_rep_index"] == 1  # the closes(9) row was not there when it was decided
    assert diag_of(t, BUY, closes(9))["swing_rep_index"] == 1


def test_existing_rows_never_get_their_diagnostics_worked_out_again(tmp_path, monkeypatch):
    t = qtracker(tmp_path)
    frame = zigzag()
    sent = [decision(BUY, closes(i)) for i in (7, 9)]
    t.update(frame, [(d, jr.ORIGIN_LIVE) for d in sent], now=closes(9) + 3)
    calls = []
    real = qa.diagnostics

    def counted(*args, **kwargs):
        calls.append(args[1])
        return real(*args, **kwargs)

    monkeypatch.setattr(qa, "diagnostics", counted)
    t.update(frame, [(d, jr.ORIGIN_REPLAY) for d in sent], now=closes(12))
    assert calls == []


# --- the late fill of the main outcome (C0); E1 unchanged ------------------------------------------------


# Candle 6 opens in the zone (99.5 - 100.5 for a BUY at 100), touching it in its first minute only.
LATE_TRADE = [
    (100.0, 100.3, 99.9, 100.0),  # candle 5, the signal candle: closes at t
    (100.0, 101.5, 100.0, 101.4),  # candle 6: the old rule fills at its open, 100.0, at t
    (101.4, 101.6, 101.0, 101.2),  # candle 7: above the zone; the window ends with it
    (101.2, 101.4, 101.0, 101.3),
]  # fmt: skip


def late_minutes() -> pd.DataFrame:
    return m1(opens(6), [(100.0, 100.6, 100.0, 100.6), (100.6, 101.5, 100.6, 101.4)] + [(101.4, 101.4, 101.4, 101.4)] * 13)


def test_a_row_announced_late_never_fills_before_it_was_announced_and_e1_is_unchanged(tmp_path):
    frame = anchored(LATE_TRADE)
    t_sig = closes(5)
    on_time = qtracker(tmp_path, FineSource(late_minutes()), name="on_time.db")
    on_time.update(frame, [(decision(BUY, t_sig), jr.ORIGIN_LIVE)], now=t_sig + 5)
    late_source = FineSource(late_minutes())
    late = qtracker(tmp_path, late_source, name="late.db")
    late.update(frame.iloc[:6], [(decision(BUY, t_sig), jr.ORIGIN_LIVE)], now=t_sig + 300)  # announced 5 min late
    late.update(frame, [], now=closes(8))
    on_time.update(frame, [], now=closes(8))
    row_id = jr.signal_id(1, BUY, t_sig)
    plain, fixed = on_time.journal.get(row_id), late.journal.get(row_id)
    assert (plain["state"], plain["fill_price"], plain["fill_time"]) == (sim.OPEN, 100.0, t_sig)  # the old fill
    assert fixed["state"] == sim.NO_ENTRY and fixed["fill_price"] is None  # the touch came before the order existed
    assert late.journal.diagnostics(row_id)["entry_from"] == t_sig + 300
    assert ("M1", opens(6), opens(6) + STEP) in late_source.asked
    # E1 stays exactly as before: computed without entry_from, the same in both files.
    with sqlite3.connect(on_time.journal.path) as a, sqlite3.connect(late.journal.path) as b:
        e1_on_time = a.execute("SELECT * FROM shadow_outcomes").fetchall()
        e1_late = b.execute("SELECT * FROM shadow_outcomes").fetchall()
    assert e1_on_time == e1_late and len(e1_late) == 1
    signal = shd.shadow_signal(jr._sim_signal(fixed), 2.0, shd.E1)
    direct = sim.simulate(signal, frame, sim.Costs(spread=0.30), now=closes(8))
    shadow = jr.shadow_row({**fixed, **{f"sh_{k}": v for k, v in zip(jr.OUTCOME_COLUMNS, e1_late[0][6:])}})
    assert {name: shadow[name] for name in jr.OUTCOME_COLUMNS} == {
        name: value for name, value in direct.to_dict().items() if name in jr.OUTCOME_COLUMNS
    }


def test_the_e1_block_shows_the_late_filled_signals_apart_and_compares_the_rest_like_for_like(tmp_path):
    # A late live row: its main outcome fills only from its decision (no_entry here), its E1 outcome keeps the
    # next-open fill (E1 is tracked as before). The block says how many such rows it holds and compares E1 with
    # the live rule on the other signals only; stats / main_stats_same_signals stay over every counted signal.
    frame = anchored(LATE_TRADE)
    t_sig = closes(5)
    t = qtracker(tmp_path, FineSource(late_minutes()))
    t.update(frame.iloc[:6], [(decision(BUY, t_sig), jr.ORIGIN_LIVE)], now=t_sig + 300)  # announced 5 min late
    t.update(frame.iloc[:7], [(decision(SELL, closes(6), entry=101.0), jr.ORIGIN_LIVE)], now=closes(6) + 3)  # on time
    t.update(frame, [], now=closes(8))
    late_id, on_time_id = jr.signal_id(1, BUY, t_sig), jr.signal_id(1, SELL, closes(6))
    assert t.journal.late_fill_ids() == {late_id}
    e1 = jr.outcomes(t.journal, "all", "all", closes(8), 8, 0.30)["shadow"]["e1"]
    assert e1["stats"]["total"] == e1["main_stats_same_signals"]["total"] == 2  # every counted signal, as before
    assert e1["late_fill_rows"] == 1 and e1["same_fill"]["rows"] == 1
    same = e1["same_fill"]
    assert same["stats"]["total"] == same["main_stats_same_signals"]["total"] == 1
    only_on_time = [r for r in t.journal.shadow_rows("E1") if r["id"] == on_time_id]
    assert same["main_stats_same_signals"] == sim.summarize(
        [jr.priced(r, 0.30) for r in only_on_time], start=None, end=None, side=None
    ).to_dict()
    assert same["stats"] == sim.summarize(
        [jr.priced(jr.shadow_row(r), 0.30) for r in only_on_time], start=None, end=None, side=None
    ).to_dict()
    # A file without late fills: the like-for-like part is the whole block.
    plain = qtracker(tmp_path, FineSource(late_minutes()), name="plain.db")
    plain.update(frame, [(decision(BUY, t_sig), jr.ORIGIN_LIVE)], now=t_sig + 5)
    block = jr.outcomes(plain.journal, "all", "all", closes(8), 8, 0.30)["shadow"]["e1"]
    assert block["late_fill_rows"] == 0 and block["same_fill"] == {
        "rows": 1, "stats": block["stats"], "main_stats_same_signals": block["main_stats_same_signals"],
    }  # fmt: skip


def in_zone_minutes(start: int) -> pd.DataFrame:
    return m1(start, [(100.0, 100.2, 99.9, 100.1)] * 15)


IN_ZONE = [(100.0, 100.3, 99.9, 100.0), (100.0, 100.2, 99.9, 100.1), (100.0, 100.2, 99.9, 100.1), (100.1, 100.3, 99.9, 100.2)]


@pytest.mark.parametrize(
    "origin, late_by",
    [("live", 30), ("live", 60), ("live", 61), ("live", 120), ("live", 300.5), ("live", 899), ("live", 905),
     ("live", 1800), ("late", 2000), ("replay", 5000)],
)  # fmt: skip
def test_the_late_fill_is_never_before_the_decision(tmp_path, origin, late_by):
    frame = anchored(IN_ZONE)
    fine = pd.concat([in_zone_minutes(opens(6)), in_zone_minutes(opens(7))], ignore_index=True)
    t = qtracker(tmp_path, FineSource(fine))
    t_sig = closes(5)
    t.journal.record([t.row_for(decision(BUY, t_sig), frame, origin, t_sig + late_by)])
    t.update(frame, [], now=closes(8))
    row = t.journal.get(jr.signal_id(1, BUY, t_sig))
    entry_from = t.journal.diagnostics(row["id"])["entry_from"]
    if origin == "replay" or late_by <= qa.LATE_FILL_TOLERANCE:
        assert entry_from is None and row["fill_time"] == t_sig  # the plain next-open fill
    else:
        assert entry_from == int(np.ceil(t_sig + late_by))
        if entry_from >= row["expires_at"]:
            assert row["state"] == sim.NO_ENTRY and row["fill_time"] is None
        else:
            assert row["fill_time"] >= entry_from and row["fill_time"] - entry_from < 60


def test_rows_written_before_the_fix_are_never_rewritten(tmp_path):
    frame = anchored(LATE_TRADE)
    t_sig = closes(5)
    t = qtracker(tmp_path, FineSource(late_minutes()))
    # A late live row journaled before schema 5 (no diagnostics row): it keeps the old rule.
    t.journal.record([t.row_for(decision(BUY, t_sig), frame, jr.ORIGIN_LIVE, t_sig + 300, diagnose=False)])
    t._backfilled = True  # (not back-filled in this process)
    t.update(frame, [], now=closes(8))
    row = t.journal.get(jr.signal_id(1, BUY, t_sig))
    assert (row["state"], row["fill_time"]) == (sim.OPEN, t_sig)
    assert jr.pre_fix_late_fill({**row, "entry_from": None})


# --- edge case 3: TP and SL in one candle ---------------------------------------------------------------


BOTH = [(100.0, 100.3, 99.9, 100.0), (100.0, 100.4, 99.8, 100.2), (100.2, 104.5, 96.5, 100.0), (100.0, 100.5, 99.5, 100.1)]


def tp_first(start: int) -> pd.DataFrame:
    path = [(100.2, 100.5, 100.1, 100.4), (100.4, 102.0, 100.3, 101.9), (101.9, 104.5, 101.8, 103.0)]
    path += [(103.0, 103.1, 101.0, 101.2), (101.2, 101.4, 99.0, 99.1), (99.1, 99.3, 96.5, 97.5)]
    path += [(97.5, 99.0, 97.4, 98.9)] + [(98.9, 99.5, 98.8, 99.4)] * 7 + [(99.4, 100.0, 99.3, 100.0)]
    return m1(start, path)


def tie(start: int) -> pd.DataFrame:
    return m1(start, [(100.2, 104.5, 96.5, 100.0)] + [(100.0, 100.0, 100.0, 100.0)] * 14)


def test_tp_and_sl_in_one_candle_are_settled_by_m1_or_stored_uncertain_and_classed_ambiguous(tmp_path):
    frame = anchored(BOTH)
    t_sig = closes(5)
    settled = qtracker(tmp_path, FineSource(tp_first(opens(7))), name="m1.db")
    tied = qtracker(tmp_path, FineSource(tie(opens(7))), name="tie.db")
    for t in (settled, tied):
        t.update(frame, [(decision(BUY, t_sig), jr.ORIGIN_LIVE)], now=t_sig + 5)
        t.update(frame, [], now=closes(8))
        assert diag_of(t, BUY, t_sig)["s1"] == 1  # anchor: the swing low of candle 2
    row = settled.journal.get(jr.signal_id(1, BUY, t_sig))
    assert (row["state"], row["exit_reason"], row["resolved_by"]) == (sim.WIN, "tp", sim.BY_M1)
    row = tied.journal.get(jr.signal_id(1, BUY, t_sig))
    assert (row["state"], row["uncertain_reason"]) == (sim.UNCERTAIN, sim.FINE_TIE)  # never "SL first"
    assert qa.outcome_class(row["state"], row["exit_reason"]) == qa.AMBIGUOUS
    won = jr.quality_body(settled.journal, "all", "all", closes(8))["forward"]["s1"]
    assert (won["tp"], won["closed"], won["ambiguous"], won["win"]) == (1, 1, 0, {"num": 1, "den": 1, "rate": 1.0})
    assert won["avg_net_r"]["0.30"] == pytest.approx(4.0 / 3.0 - 0.30 / 3.0)
    amb = jr.quality_body(tied.journal, "all", "all", closes(8))["forward"]["s1"]
    assert (amb["ambiguous"], amb["closed"], amb["tp"], amb["sl"]) == (1, 0, 0, 0)
    assert amb["avg_net_r"] == {"0.30": None, "0.60": None} and amb["win"]["rate"] is None  # never in R


# --- edge case 4: restarts of the live feed at several points --------------------------------------------


def feed_with_journal(path, cursor: int = 1400) -> tuple[LiveFeed, FakeSource, FakeClock, jr.Tracker]:
    clock = FakeClock(opens_at(cursor - 1) + 3)
    source = FakeSource(UP, cursor, clock)
    t = jr.Tracker(jr.Journal(path), source, cost_usd=0.30, sleep=lambda s: None, clock=lambda: float(clock.now))
    feed = LiveFeed(
        source, make_settings(history_candles=1300), live.notify.MemoryNotifier(), clock=FakeClock(clock.now),
        timer=FakeClock(5000.0), closed_hours=lambda t: False, journal=t,
    )  # fmt: skip
    return feed, source, clock, t


def step(feed: LiveFeed, source: FakeSource, clock: FakeClock) -> None:
    source.cursor += 1
    clock.now = opens_at(source.cursor - 1) + 3
    feed._clock = FakeClock(clock.now)
    feed._timer.now += 900
    feed.poll()


@pytest.mark.parametrize("live_candles", [1, 9, 26])
def test_restarts_of_the_feed_keep_every_row_and_its_diagnostics_once(tmp_path, monkeypatch, live_candles):
    monkeypatch.setattr(live, "REPLAY", 60)
    path = tmp_path / "signals.db"
    feed, source, clock, t = feed_with_journal(path)
    feed.poll()
    for _ in range(live_candles):
        step(feed, source, clock)
    stored = all_diagnostics(path)
    rows = t.journal.rows()
    assert rows and set(stored) == {r["id"] for r in rows}  # every row written with this code has its diagnostics
    feed.close()
    t.journal.close()

    for restart in range(2):  # restart twice on the same file, a few candles apart
        again, source2, clock2, t2 = feed_with_journal(path, cursor=source.cursor)
        again.poll()
        for _ in range(3):
            step(again, source2, clock2)
        source.cursor = source2.cursor
        after = all_diagnostics(path)
        found = t2.journal.rows()
        assert len(found) == len({r["id"] for r in found})  # no duplicate rows
        assert all(after[k] == v for k, v in stored.items())  # identical diagnostics and indices, byte for byte
        for r in found:
            d = after[r["id"]]
            assert (d["s1"] is None) == (d["s1_reason"] is not None)
            assert d["swing_index_complete"] == int(qa.index_complete(r["decided_at"], d["swing_since"]))
            if d["s1"] is not None:
                assert r["decided_at"] - d["swing_since"] < qa.SPAN_SECONDS
        stored = after
        again.close()
        t2.journal.close()


def test_the_feed_never_announces_s1(tmp_path, monkeypatch):
    monkeypatch.setattr(live, "REPLAY", 60)
    feed, source, clock, t = feed_with_journal(tmp_path / "signals.db")
    feed.poll()
    for _ in range(6):
        step(feed, source, clock)
    assert all_diagnostics(t.journal.path)  # S1 is being kept ...
    text = json.dumps([feed.snapshot(), feed.tick()], default=str)
    messages = json.dumps([vars(m) if hasattr(m, "__dict__") else m for m in feed._notifier.sent], default=str)
    for mark in ('"s1"', "S1", "swing_rep_index", "signal_diagnostics", "Swing-ийн эхний"):
        assert mark not in text and mark not in messages  # ... and never shown on the card, log, alerts or mails
    feed.close()


# --- the API body (GET /api/quality) ---------------------------------------------------------------------


STATS_KEYS = {
    "opportunities", "selected", "entered", "tp", "sl", "expired", "no_entry", "open", "ambiguous", "closed", "win",
    "avg_net_r", "r_per_opportunity", "max_drawdown_r",
}  # fmt: skip
TOP_KEYS = {
    "label", "announced", "period", "side", "started_at", "definition", "prereg", "costs", "forward", "pre_start",
    "excluded", "breakdown",
}  # fmt: skip


def test_the_quality_body_has_the_fixed_shape(tmp_path):
    t = qtracker(tmp_path)
    frame = zigzag()
    for side, i in ((BUY, 7), (BUY, 9), (SELL, 11), (BUY, 14)):
        t.update(frame, [(decision(side, closes(i)), jr.ORIGIN_LIVE)], now=closes(i) + 3)
    t.update(frame, [(decision(SELL, closes(13)), jr.ORIGIN_LATE)], now=closes(13) + 2000)
    sha = tmp_path / "prereg.sha256"
    sha.write_text(f"{'ab' * 32}  {qa.PREREG_FILE}\n{'cd' * 32}  {qa.PREREG_NAME}.json\nfrozen 2026-12-10 UTC\n", encoding="utf-8")
    body = jr.quality_body(t.journal, "all", "all", closes(28), prereg_path=sha)
    assert json.loads(json.dumps(body, allow_nan=False)) == body
    assert TOP_KEYS <= set(body) and set(body) - TOP_KEYS == {"ineligible_by_reason", "single_run", "experiment"}  # additive only
    assert body["experiment"] == {
        "feed": {"source": "fake", "source_symbol": "XAUTEST", "timeframe": "M15"}, "rules_version": 1, "feed_matches": True,
    }  # fmt: skip
    assert (body["label"], body["announced"], body["period"], body["side"], body["started_at"]) == (
        "simulation", False, "all", "all", START
    )  # fmt: skip
    assert body["definition"] == {
        "name": "S1", "swing": "A", "k": 2,
        "reset": {"BUY": "new confirmed M15 swing low", "SELL": "new confirmed M15 swing high"},
        "levels": "identical to C0 (entry zone, TP, SL, validity, cost)",
    }  # fmt: skip
    assert body["prereg"] == {"file": "2026-12-10-s1-swing-first.md", "sha256": "ab" * 32, "min_closed_s1": 100}
    assert body["costs"] == [0.3, 0.6]
    forward = body["forward"]
    assert set(forward) == {"c0", "s1", "skipped", "days", "per_day", "progress", "tp_first", "evaluation"}
    for name in ("c0", "s1", "skipped"):
        assert set(forward[name]) == STATS_KEYS
        assert set(forward[name]["avg_net_r"]) == {"0.30", "0.60"}
    assert (forward["c0"]["selected"], forward["s1"]["selected"], forward["skipped"]["selected"]) == (4, 3, 1)
    assert forward["c0"]["opportunities"] == forward["s1"]["opportunities"] == 4
    # 7.25 h since the start: no daily rate from less than a day (and never "two UTC days" for it).
    assert forward["days"] == 0 and forward["per_day"] == {"c0": None, "s1": None}
    assert forward["progress"] == {"n_closed_s1": forward["s1"]["closed"], "needed": 100}
    assert forward["tp_first"] == {"n": forward["s1"]["tp"] + forward["s1"]["sl"], "needed": 100, "rate": None}
    assert forward["evaluation"] is None and body["pre_start"] is None
    assert body["excluded"] == {
        "late": 1, "replay": 0, "no_diag": 0, "index_incomplete": 0, "pre_fix_late_fill": 0, "other_feed": 0, "other_rules": 0,
    }  # fmt: skip
    breakdown = body["breakdown"]
    assert set(breakdown) == {"rep_index", "ny_session", "atr_regime", "news_window", "grade", "h1_structure", "swing_formed_closed"}
    assert breakdown["rep_index"] == {"1": 3, "2": 1, "3+": 0}
    assert set(breakdown["swing_formed_closed"]) == {"0", "1"}
    assert sum(breakdown["ny_session"].values()) == 4 and breakdown["grade"] == {"B": 4}
    # Side and period filter the rows; the gate's progress counts the whole forward sample.
    sells = jr.quality_body(t.journal, "all", SELL, closes(28))
    assert sells["forward"]["c0"]["selected"] == 1 and sells["excluded"]["late"] == 1
    assert jr.quality_body(t.journal, "today", "all", closes(28), offset_hours=8)["period"] == "today"
    for period, side in (("week", "all"), ("all", "buy"), ("7D", "all")):
        with pytest.raises(ValueError):
            jr.quality_body(t.journal, period, side, closes(28))


def test_the_body_before_the_tracker_ever_ran_is_empty_not_failed(tmp_path):
    journal = jr.Journal(tmp_path / "signals.db", BINANCE)
    body = jr.quality_body(journal, "7d", "all", T0, prereg_path=tmp_path / "missing.sha256")
    assert body["started_at"] is None and body["prereg"]["sha256"] is None
    assert body["forward"]["c0"]["selected"] == 0 and body["forward"]["days"] == 0
    assert body["forward"]["per_day"] == {"c0": None, "s1": None} and body["pre_start"] is None


def test_the_prereg_hash_is_read_from_the_line_naming_the_md_file(tmp_path):
    good = tmp_path / "a.sha256"
    good.write_text(f"{'cd' * 32} *{qa.PREREG_NAME}.json\n{'EF' * 32} *docs/prereg/{qa.PREREG_FILE}\n", encoding="utf-8")
    assert jr.prereg_sha256(good) == "ef" * 32
    other = tmp_path / "b.sha256"
    other.write_text(f"{'cd' * 32}  something-else.md\nnot a hash  {qa.PREREG_FILE}\n", encoding="utf-8")
    assert jr.prereg_sha256(other) is None and jr.prereg_sha256(tmp_path / "none.sha256") is None


def test_the_prereg_hash_file_in_any_windows_encoding_never_stops_the_server(tmp_path):
    # The .sha256 file is written by hand on Windows: UTF-8 with a BOM (Notepad), UTF-16 (PowerShell 5.1 ``>``),
    # or something that is no text at all. It is read when it can be and is None otherwise; it never raises.
    text = f"{'ab' * 32}  {qa.PREREG_FILE}\r\n{'cd' * 32}  {qa.PREREG_NAME}.json\r\nfrozen 2026-12-10 UTC\r\n"
    for name, data in (
        ("bom.sha256", text.encode("utf-8-sig")),
        ("utf16.sha256", text.encode("utf-16")),  # with its BOM, as PowerShell writes it
        ("utf16be.sha256", b"\xfe\xff" + text.encode("utf-16-be")),
    ):
        (tmp_path / name).write_bytes(data)
        assert jr.prereg_sha256(tmp_path / name) == "ab" * 32, name
    (tmp_path / "junk.sha256").write_bytes(b"\xff\xfe\x00\xd8 not text \xc3\x28")  # a broken UTF-16 surrogate
    (tmp_path / "latin.sha256").write_bytes(b"\xe9\xe8 " + text.encode("ascii"))  # not UTF-8
    assert jr.prereg_sha256(tmp_path / "junk.sha256") is None
    assert jr.prereg_sha256(tmp_path / "latin.sha256") is None
    assert jr.prereg_sha256(tmp_path) is None  # a folder: an OSError, not a crash


def test_no_other_body_ever_carries_s1(tmp_path):
    t = qtracker(tmp_path)
    frame = zigzag()
    for i in (7, 9):
        t.update(frame, [(decision(BUY, closes(i)), jr.ORIGIN_LIVE)], now=closes(i) + 3)
    bodies = [
        jr.outcomes(t.journal, "all", "all", closes(28), 8, 0.30),
        jr.live_stats(t.journal, closes(28), 8, 0.30),
        jr.by_grade(t.journal, closes(28), 8, 0.30),
    ]
    text = json.dumps(bodies)
    for mark in ('"s1"', "S1", "swing_rep_index", "swing_since", "entry_from", "signal_diagnostics"):
        assert mark not in text


# --- the one frozen evaluation --------------------------------------------------------------------------


def put_closed(path, n: int, *, s1: int, first: int = 0, decided_from: float = START + 10, gross: float = 1.0) -> None:
    """n closed live rows of the forward sample with their diagnostics, written straight into the file
    (one per hour, over several UTC days; older than any frame, so the tracker only reads them)."""
    with sqlite3.connect(path) as db:
        for k in range(first, first + n):
            at = T0 - 30 * 86400 + k * 3600 + s1 * STEP
            row_id = jr.signal_id(1, BUY if s1 else SELL, at)
            won = (k % 3) != 0
            reason, state, g = ("tp", "win", gross) if won else ("sl", "loss", -1.0)
            db.execute(
                "INSERT INTO signals (source, source_symbol, timeframe, id, rules_version, side, signal_time, decided_at, "
                "origin, entry, zone_low, zone_high, expires_at, sl, tp, sl_distance, tp_distance, atr, state, fill_price, "
                "fill_time, stop_loss, take_profit, exit_price, exit_time, exit_reason, gross_r, net_r, cost_usd, ref_kind, "
                "grade, grade_reason) VALUES ('fake', 'XAUTEST', 'M15', ?, 1, ?, ?, ?, 'live', 100, 99.5, 100.5, ?, 97, "
                "104, 3, 4, 2, ?, 100, ?, 97, 104, 100, ?, ?, ?, ?, 0.30, 'tp', 'B', 'disabled')",
                (row_id, BUY if s1 else SELL, at, decided_from + k, at + 1800, state, at, at + 900, reason, g, g - 0.1),
            )
            db.execute(
                "INSERT INTO signal_diagnostics (source, source_symbol, timeframe, id, diag_version, computed_at, backfilled, "
                "context_complete, swing_def, swing_since, swing_hole, swing_rep_index, swing_index_complete, s1, "
                "entry_from) VALUES ('fake', 'XAUTEST', 'M15', ?, 1, ?, 0, 1, 'A', ?, 0, ?, 1, ?, ?)",
                (row_id, START, at - 900, 1 if s1 else 2, s1, int(decided_from + k) + 1),  # decided late: fixed fill
            )


def test_the_evaluation_is_frozen_once_at_the_gate_and_never_recomputed(tmp_path):
    t = qtracker(tmp_path, clock_at=START)
    frame = zigzag()
    t.update(frame, [], now=closes(28))  # the start keys
    put_closed(t.journal.path, 99, s1=1)
    put_closed(t.journal.path, 60, s1=0)
    t.update(frame, [], now=closes(28) + 1)
    assert t.journal.s1_evaluation() is None  # 99 closed S1: before the gate, nothing
    put_closed(t.journal.path, 1, s1=1, first=99)
    t.update(frame, [], now=closes(28) + 2)
    frozen = t.journal.s1_evaluation()
    assert frozen is not None
    assert frozen["n_closed"] == {"c0": 160, "s1": 100} and frozen["cost"] == 0.3
    assert frozen["computed_at"] == START and frozen["prereg_sha256"] == jr.prereg_sha256()
    assert {"c0", "s1", "s1_per_opportunity", "diff", "stress_0.60", "passed", "rule", "days"} <= set(frozen)
    assert frozen["single_run"] is None  # no row of a single run in this file
    assert isinstance(frozen["passed"], bool) and json.loads(meta(t.journal.path)[jr.S1_EVALUATION_KEY]) == frozen
    text = meta(t.journal.path)[jr.S1_EVALUATION_KEY]
    # Later rows never change it, and neither does a restart.
    put_closed(t.journal.path, 50, s1=1, first=100, gross=3.0)
    t.update(frame, [], now=closes(28) + 3)
    t.journal.close()
    again = qtracker(tmp_path, clock_at=START + 86400)
    again.update(frame, [], now=closes(28) + 4)
    assert meta(again.journal.path)[jr.S1_EVALUATION_KEY] == text
    assert again.journal.put_s1_evaluation({"passed": True}) is False
    assert meta(again.journal.path)[jr.S1_EVALUATION_KEY] == text
    body = jr.quality_body(again.journal, "all", "all", closes(28) + 5)
    assert body["forward"]["evaluation"] == frozen
    assert body["forward"]["progress"] == {"n_closed_s1": 150, "needed": 100}
    assert body["forward"]["tp_first"]["n"] == 150 and body["forward"]["tp_first"]["rate"] is not None


def test_the_start_keys_are_written_once_by_the_tracker(tmp_path):
    first = qtracker(tmp_path, clock_at=START)
    first.update(zigzag(), [], now=closes(28))
    keys = meta(first.journal.path)
    assert keys[jr.DIAG_STARTED_KEY] == keys[jr.S1_STARTED_KEY] == repr(float(START))
    assert first.journal.s1_started_at() == first.journal.diagnostics_started_at() == START
    first.journal.close()
    again = qtracker(tmp_path, clock_at=START + 5 * 86400)
    again.update(zigzag(), [], now=closes(28) + 1)
    assert meta(again.journal.path) == keys  # never moved; no evaluation before the gate


# --- days and signals per day -----------------------------------------------------------------------------


def test_signals_per_day_divide_by_the_elapsed_time_not_by_the_utc_days_touched(tmp_path):
    t = qtracker(tmp_path)  # starts at T0, 22:30 UTC
    frame = zigzag()
    for side, i in ((BUY, 7), (BUY, 9), (SELL, 11), (BUY, 14)):
        t.update(frame, [(decision(side, closes(i)), jr.ORIGIN_LIVE)], now=closes(i) + 3)
    # all: 7.5 days since the start (8 or 9 UTC days touched): 4 rows / 7.5 days, 3 of them S1.
    body = jr.quality_body(t.journal, "all", "all", START + 7.5 * 86400)
    assert body["forward"]["days"] == 7
    assert body["forward"]["per_day"] == {"c0": pytest.approx(4 / 7.5), "s1": pytest.approx(3 / 7.5)}
    # 7d at an unaligned moment: the window is 7 days long (it touches 8 UTC days); started 3.25 days ago, so
    # the forward part of it is 3.25 days.
    week = jr.quality_body(t.journal, "7d", "all", START + 3.25 * 86400)
    assert week["forward"]["days"] == 3 and week["forward"]["per_day"]["c0"] == pytest.approx(4 / 3.25)
    later = jr.quality_body(t.journal, "7d", "all", START + 20.6 * 86400)  # the whole window after the start
    assert later["forward"]["days"] == 7 and later["forward"]["per_day"] == {"c0": 0.0, "s1": 0.0}  # a real 0
    # today, and the first hours of a forward sample: no daily rate from less than a day.
    assert jr.quality_body(t.journal, "today", "all", START + 30 * 86400 + 3600)["forward"]["per_day"] == {"c0": None, "s1": None}
    assert jr._elapsed_days(None, 5.0) == jr._elapsed_days(10.0, 5.0) == 0.0
    assert jr._elapsed_days(0.0, 7 * 86400.0) == 7.0


# --- the experiment's feed and rules version (pre-registration section 5) ----------------------------------


def test_rows_of_another_rules_version_are_never_in_a_sample(tmp_path):
    t = qtracker(tmp_path)
    frame = zigzag()
    t.update(frame, [(decision(BUY, closes(7)), jr.ORIGIN_LIVE)], now=closes(7) + 3)
    row = t.row_for(decision(BUY, closes(9)), frame, jr.ORIGIN_LIVE, closes(9) + 3)
    row.update(rules_version=2, id=jr.signal_id(2, BUY, closes(9)))  # a changed live rule
    assert t.journal.record([row]) == 1
    v2 = t.journal.diagnostics(row["id"])
    assert (v2["s1"], v2["swing_rep_index"]) == (1, 1)  # its own rules version counts apart (rule text, item 5)
    body = jr.quality_body(t.journal, "all", "all", closes(28))
    assert body["forward"]["c0"]["selected"] == 1 and body["excluded"]["other_rules"] == 1
    parts = jr.split_samples(t.journal.quality_rows(), START)
    assert [r["rules_version"] for r in parts["forward"]] == [1] and parts["excluded"]["other_rules"] == 1


def test_another_feed_than_the_experiments_own_never_enters_a_sample_or_freezes_the_evaluation(tmp_path):
    path = tmp_path / "signals.db"
    first = jr.Journal(path, OTHER_FEED)  # the experiment started on another feed
    first.start_s1(repr(float(START)))
    first.close()
    t = qtracker(tmp_path, clock_at=START)
    t.update(zigzag(), [], now=closes(28))  # its own start keys: the stored start and feed are kept
    assert t.journal.s1_feed() == {"source": "other", "source_symbol": "XAUOTHER", "timeframe": "M15", "rules_version": 1}
    assert t.journal.s1_feed_matches() is False
    put_closed(t.journal.path, 100, s1=1)
    put_closed(t.journal.path, 60, s1=0)
    t.update(zigzag(), [], now=closes(28) + 1)
    assert t.journal.s1_evaluation() is None  # 100 closed S1 of this feed: still never frozen
    body = jr.quality_body(t.journal, "all", "all", closes(28) + 2)
    assert body["experiment"]["feed_matches"] is False and body["experiment"]["feed"]["source"] == "other"
    assert body["forward"]["c0"]["selected"] == 0 and body["pre_start"] is None
    assert body["excluded"]["other_feed"] == 160 and body["forward"]["progress"]["n_closed_s1"] == 0
    # The experiment's own feed reads the same file as usual.
    own = jr.Journal(path, OTHER_FEED)
    assert own.s1_feed_matches() is True
    assert jr.quality_body(own, "all", "all", closes(28) + 2)["experiment"]["feed_matches"] is True
    own.close()


def test_the_feed_key_is_written_once_with_the_start(tmp_path):
    t = qtracker(tmp_path, clock_at=START)
    t.update(zigzag(), [], now=closes(28))
    keys = meta(t.journal.path)
    assert json.loads(keys[jr.S1_FEED_KEY]) == {
        "source": "fake", "source_symbol": "XAUTEST", "timeframe": "M15", "rules_version": jr.S1_RULES_VERSION,
    }  # fmt: skip
    t.journal.start_s1(repr(float(START + 999)))  # a second call moves nothing
    assert meta(t.journal.path) == keys
    from backend.app.core.signal import RULES_VERSION

    assert jr.S1_RULES_VERSION == RULES_VERSION == 1  # the pre-registered rules version is the live one today
