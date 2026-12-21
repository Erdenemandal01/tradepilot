"""The extra outcome measures in the journal (2026-12-21; core/realistic.py, «Илүү бодит нөхцөлөөр тооцвол»).

The tracker works out, last in each update and only when switched on, three measures of every row from the
archived candles: the order working from 120 s after the decision, broker-hours settlement, and both. They go to
their own tables (no schema bump) with their own M1 candles, budget and back-off, and GET /api/outcomes shows them
beside the stored outcome, paired with it, each origin apart. Nothing the stored outcome, E1, S1, chart positions
or the page already count may change because of them: the twin-journal test is the proof.

Every test writes to its own temporary SQLite file; the M1 candles come from a fake source (no network). The test
candles start on Thursday 2026-11-26 23:00 UTC (the market reopens after Thanksgiving's early close); the market
closes on Friday 2026-11-27 at 19:45 UTC and reopens on Sunday 2026-11-29 at 23:00 UTC (core.sessions).
"""

from __future__ import annotations

import logging
import shutil
import sqlite3
from contextlib import closing
from typing import Any, Callable

import pandas as pd
import pytest

from backend.app import journal as jr
from backend.app.core import realistic as rz
from backend.app.core import sessions
from backend.app.core import simulate as sim
from backend.app.core.signal import BUY, SELL
from backend.app.datasource.base import DataSourceError
from backend.scripts import evaluate_s1
from backend.tests.test_journal import FEED, STEP, T0, FineSource, decision
from backend.tests.test_live import FakeClock
from backend.tests.test_outcomes_web import settled_rows, wait_for
from backend.tests.test_web import site  # noqa: F401 - the fixture

K0 = 482  # candles from T0: Thu 2026-11-26 23:00 UTC, the market open
FRIDAY_CLOSE, REOPEN = 565, 770  # Fri 19:45 UTC closed ... Sun 23:00 UTC open (205 closed candles)
MAIN_TABLES = ("signals", "shadow_outcomes", "signal_diagnostics", "meta", "fine_candles", "fine_windows", "position_candles")
ROW_FIELDS = {
    "state", "entry_from", "fill_price", "fill_time", "exit_price", "exit_time", "exit_reason", "net_r", "resolved_by",
    "uncertain_reason", "uncertain_time", "closed_candles_held",
}  # fmt: skip

Anchors = list[tuple[int, float]]


def at(k: int) -> int:
    return T0 + k * STEP


def quiet(level: float, swing: float = 0.1) -> Anchors:
    return [(0, level), (5, level + swing), (10, level - swing), (15, level)]


def both(level: float = 100.0) -> Anchors:
    """Up 4.5 first, then down 4.5: a BUY at ``level`` meets its TP first, a SELL its SL (M1 tells which)."""
    return [(0, level), (4, level + 4.5), (9, level - 4.5), (15, level)]


def tp_only(level: float = 100.0) -> Anchors:
    """Up 4.5 and stays there: a BUY at ``level`` meets its TP and never its SL."""
    return [(0, level), (6, level + 4.5), (15, level + 4.3)]


def minutes(start: int, anchors: Anchors) -> list[dict[str, Any]]:
    """15 M1 candles through the anchors (minute, price), joined by straight lines."""
    points: list[float] = []
    for (m0, p0), (m1, p1) in zip(anchors, anchors[1:]):
        points += [round(p0 + (p1 - p0) * (m - m0) / (m1 - m0), 6) for m in range(m0, m1)]
    points.append(anchors[-1][1])
    assert len(points) == 16
    return [
        {"time": start + 60 * i, "open": points[i], "high": max(points[i], points[i + 1]), "low": min(points[i], points[i + 1]),
         "close": points[i + 1], "volume": 1.0, "closed": True}
        for i in range(15)
    ]  # fmt: skip


def world(specs: dict[int, Anchors], end: int, level: Callable[[int], float] = lambda k: 100.0) -> tuple[pd.DataFrame, pd.DataFrame]:
    """M15 candles from K0 to ``end`` (exclusive) and their M1 candles, each M15 candle made of its own 15 minutes."""
    fine: list[dict[str, Any]] = []
    bars: list[dict[str, Any]] = []
    for k in range(K0, end):
        part = minutes(at(k), specs.get(k) or quiet(level(k)))
        fine += part
        bars.append({"time": at(k), "open": part[0]["open"], "high": max(b["high"] for b in part),
                     "low": min(b["low"] for b in part), "close": part[-1]["close"], "volume": 15.0, "closed": True})  # fmt: skip
    return pd.DataFrame(bars), pd.DataFrame(fine)


def window(k: int) -> tuple[str, int, int]:
    """The M1 request for the M15 candle ``k``."""
    return ("M1", at(k), at(k + 1))


class Run:
    """One tracker on its own file, source and clock (the clock is also its stopwatch; sleeps take no time)."""

    def __init__(self, path: Any, fine: pd.DataFrame, candles: pd.DataFrame, **options: Any) -> None:
        self.clock = FakeClock(at(K0))
        self.source = FineSource(fine)
        self.candles = candles
        self.tracker = jr.Tracker(
            jr.Journal(path), self.source, cost_usd=0.30, clock=self.clock, timer=self.clock, sleep=lambda s: None, **options
        )
        self.journal = self.tracker.journal
        self.path = path

    def update(self, now: int, sent: list[tuple[Any, str]] | None = None) -> list[tuple[str, int, int]]:
        """One update at ``now`` with the closed candles so far; the M1 requests it made."""
        self.clock.now = float(now)
        before = len(self.source.asked)
        frame = self.candles[self.candles["time"] + STEP <= now].reset_index(drop=True)
        self.tracker.update(frame, sent or [], now)
        return self.source.asked[before:]

    def stored(self, row_id: str, measure: str) -> dict[str, Any] | None:
        return self.journal.realistic_outcomes().get(row_id, {}).get(measure)


def twin_files(tmp_path: Any) -> tuple[Any, Any]:
    """Two copies of one new journal file: twins start alike (migrate stamps ``grades.started_at`` with the wall
    clock when it creates a file)."""
    off, on = tmp_path / "off.db", tmp_path / "on.db"
    first = jr.Journal(off, FEED)
    first.rows()
    first.close()
    shutil.copyfile(off, on)
    return off, on


def table(path: Any, name: str) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(path)) as db:
        return sorted(db.execute(f"SELECT * FROM {name}").fetchall(), key=repr)


def tables(path: Any) -> set[str]:
    with closing(sqlite3.connect(path)) as db:
        return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def without_realistic(body: dict[str, Any]) -> dict[str, Any]:
    plain = {key: value for key, value in body.items() if key != "realistic"}
    plain["rows"] = [{key: value for key, value in row.items() if key != "realistic"} for row in body["rows"]]
    return plain


def check_block(body: dict[str, Any]) -> None:
    """The invariants of the ``realistic`` block (spec 4.4)."""
    real = body["realistic"]
    assert real["label"] == "simulation" and real["announced"] is False and real["measure_version"] == rz.MEASURE_VERSION
    assert real["measures"] == list(rz.MEASURES) and real["reaction_seconds"] == 120 and real["note"] == jr.REALISTIC_NOTE
    assert real["calendar"] == sessions.CALENDAR_LABEL and real["available"] == (real["candles_from"] is not None)
    assert list(real["by_origin"]) == list(jr.ALL_ORIGINS)
    for origin, block in real["by_origin"].items():
        excluded = block["excluded"]
        assert block["rows"] + excluded["no_candles"] + excluded["pre_fix_late_fill"] == body["stats_by_origin"][origin]["total"]
        assert block["main"]["total"] == block["rows"]
        for measure in rz.MEASURES:
            one = block[measure]
            assert one["stats"]["total"] == block["rows"]
            pair = one["paired"]
            assert pair["rows"] + sum(pair["unpaired"].values()) == block["rows"]
            assert pair["main"]["total"] == pair["measure"]["total"] == pair["rows"]
            assert list(pair["unpaired"]) == list(rz.UNPAIRED_KEYS)


# --- the tables ----------------------------------------------------------------------------------------------


def test_the_tables_are_created_without_a_schema_bump_and_an_upgraded_file_gets_no_write(tmp_path, monkeypatch):
    path = tmp_path / "signals.db"
    journal = jr.Journal(path, FEED)
    journal.rows()
    journal.close()
    assert {"realistic_outcomes", "realistic_fine_candles"} <= tables(path)
    # A file of schema 6 written by an older build: without the two tables.
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == jr.SCHEMA_VERSION == 6
        db.execute("DROP TABLE realistic_outcomes")
        db.execute("DROP TABLE realistic_fine_candles")
        db.commit()
    # Creating them can fail: the connection is closed, the error raised, the file left as it was.
    real = jr._transaction

    def broken(db: sqlite3.Connection, steps: list[tuple[str, tuple[Any, ...]]]) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(jr, "_transaction", broken)
    failing = jr.Journal(path, FEED)
    with pytest.raises(sqlite3.OperationalError):
        failing.rows()
    assert failing._db is None and "realistic_outcomes" not in tables(path)
    monkeypatch.setattr(jr, "_transaction", real)
    again = jr.Journal(path, FEED)
    assert again.rows() == [] and again.backup is None  # no migration, no backup copy
    again.close()
    assert {"realistic_outcomes", "realistic_fine_candles"} <= tables(path)
    assert not [p for p in tmp_path.iterdir() if "-backup-" in p.name]
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 6
        assert jr.migrate(db, path, FEED) is None
    # A file that has both: opening it writes nothing at all.
    before = path.read_bytes()
    calls: list[Any] = []
    monkeypatch.setattr(jr, "_transaction", lambda db, steps: calls.append(steps))
    third = jr.Journal(path, FEED)
    assert third.rows() == [] and third.realistic_outcomes() == {} and third.archive_start() is None
    third.close()
    assert calls == [] and path.read_bytes() == before


def test_off_by_default_and_on_it_writes_only_its_own_tables_after_main_and_e1(tmp_path):
    # A live BUY whose second candle touches both levels (main asks its M1), then four replay rows. Each measure
    # starting 120 s late needs the M1 candles of the row's first candle.
    candles, fine = world({503: both()}, 520)
    runs = {}
    paths = dict(zip(("off", "on"), twin_files(tmp_path)))
    for name, options in (("off", {}), ("on", {"realistic": True})):
        run = Run(paths[name], fine, candles, **options)
        assert run.tracker.realistic is (name == "on")
        assert run.update(at(502) + 5, [(decision(BUY, at(502)), jr.ORIGIN_LIVE)]) == []
        replays = [(decision(BUY if i % 2 == 0 else SELL, at(k)), jr.ORIGIN_REPLAY) for i, k in enumerate((490, 493, 496, 499))]
        runs[name] = (run, run.update(at(504) + 5, replays), run.update(at(505) + 5))
    off, first_off, second_off = runs["off"]
    on, first_on, second_on = runs["on"]
    assert first_off == [window(503)] and second_off == []  # main's own request (E1 needs none here)
    # Main first; then the measures' own, at most 3 per update: the live row first, then the replay rows newest first.
    assert first_on == [window(503), window(502), window(499), window(496)]
    assert second_on == [window(493), window(490)]
    assert table(off.path, "realistic_outcomes") == [] and table(off.path, "realistic_fine_candles") == []
    assert len(on.journal.realistic_outcomes()) == 5
    assert len(table(on.path, "realistic_fine_candles")) == 15 * 5  # its own M1 table, never main's
    for name in MAIN_TABLES:
        assert table(on.path, name) == table(off.path, name), name
    assert on.tracker._fine == off.tracker._fine


def test_measures_change_nothing_that_c0_s1_e1_positions_or_the_page_already_count(tmp_path):
    """The proof (spec section 7): twin journals, the same updates, one with the measures on.

    Four replay rows each need main's M1 candles for one candle in the same update: main's budget (3) is spent and
    the newest one waits for the next update, while the measures fetch that very window for themselves first. A
    live SELL needs M1 too, a late row never fills, and a live BUY is held over the weekend: main settles it on the
    feed's Saturday candle, broker hours only at Sunday's reopen."""
    replay_ks = (490, 493, 496, 499)
    sell_k, late_k, buy_k, touch_k = 520, 530, 558, 600

    def level(k: int) -> float:
        return 100.0 if k < buy_k else 100.2 if k < touch_k else 104.35 if k < REOPEN else 104.5

    specs = {k + 1: both() for k in (*replay_ks, sell_k)}
    specs[buy_k] = quiet(101.0)  # above the BUY's zone: it fills at the next candle's open, 100.2
    specs[touch_k] = [(0, 100.2), (6, 104.5), (15, 104.35)]  # Saturday: the feed reaches the TP (104.2)
    candles, fine = world(specs, REOPEN + 3, level)
    sides = (BUY, SELL, BUY, SELL)
    updates: list[tuple[int, list[tuple[Any, str]]]] = [
        (at(503) + 5, [(decision(side, at(k), score=5 if side == BUY else -5), jr.ORIGIN_REPLAY) for side, k in zip(sides, replay_ks)]),
        (at(504) + 5, []),
        (at(sell_k) + 5, [(decision(SELL, at(sell_k)), jr.ORIGIN_LIVE)]),
        (at(sell_k + 2) + 5, []),
        (at(late_k + 3) + 5, [(decision(BUY, at(late_k)), jr.ORIGIN_LATE)]),
        (at(buy_k) + 5, [(decision(BUY, at(buy_k), score=5), jr.ORIGIN_LIVE)]),
        (at(buy_k + 2) + 5, []),
        (at(610) + 5, []),
        (at(REOPEN + 2) + 5, []),
    ]  # fmt: skip
    off_path, on_path = twin_files(tmp_path)
    off = Run(off_path, fine, candles)
    on = Run(on_path, fine.copy(), candles, realistic=True)
    asked: list[tuple[list[Any], list[Any]]] = []
    for now, sent in updates:
        got_off, got_on = off.update(now, sent), on.update(now, sent)
        asked.append((got_off, got_on))
        assert got_on[: len(got_off)] == got_off, now  # main's (and E1's) requests first, the same ones
        for name in MAIN_TABLES:  # row by row, outcome_at included
            assert table(on.path, name) == table(off.path, name), (now, name)
        assert on.tracker._fine == off.tracker._fine
        assert without_realistic(jr.outcomes(on.journal, "all", "all", now, 8, 0.30)) == without_realistic(
            jr.outcomes(off.journal, "all", "all", now, 8, 0.30)
        )
        assert jr.quality_body(on.journal, "all", "all", now) == jr.quality_body(off.journal, "all", "all", now)
        assert on.journal.positions(now, 0.30) == off.journal.positions(now, 0.30)
    # The scenario did what it is for. Main's budget was spent and the newest replay row waited for its window.
    first_off, first_on = asked[0]
    assert first_off == [window(491), window(494), window(497)] and len(first_off) == jr.FINE_PER_UPDATE
    assert first_on[3:] == [window(499), window(500), window(496)]  # the measures fetched 500 before main did
    assert asked[1][0] == [window(500)]  # main asks it itself, an update later, from the source
    assert asked[1][1] == [window(500), window(493), window(490)]
    assert asked[3] == ([window(sell_k + 1)], [window(sell_k + 1), window(sell_k)])
    assert all(got_on == got_off == [] for got_off, got_on in asked[4:])
    assert off.journal.positions(updates[-1][0], 0.30)["rows"]  # chart positions were there to compare
    assert table(off.path, "shadow_outcomes")  # and E1 outcomes
    # The weekend BUY: main exits at the TP on Saturday's feed candle; broker hours waits through the 205 closed
    # candles and exits at Sunday's reopen, which opens above the TP.
    buy_id = jr.signal_id(1, BUY, at(buy_k))
    main_row = off.journal.get(buy_id)
    assert (main_row["state"], main_row["exit_time"], main_row["exit_price"]) == (sim.WIN, at(touch_k), pytest.approx(104.2))
    hours = on.stored(buy_id, rz.HOURS)
    assert (hours["state"], hours["exit_reason"], hours["exit_time"]) == (sim.WIN, sim.EXIT_TP, at(REOPEN))
    assert hours["exit_price"] == pytest.approx(104.5) and hours["closed_candles_held"] == REOPEN - FRIDAY_CLOSE == 205
    assert hours["net_r"] > main_row["net_r"]
    late = on.journal.realistic_outcomes()[jr.signal_id(1, BUY, at(late_k))]
    assert {m: late[m]["state"] for m in rz.MEASURES} == {m: sim.NO_ENTRY for m in rz.MEASURES}
    body = jr.outcomes(on.journal, "all", "all", updates[-1][0], 8, 0.30)
    check_block(body)
    assert body["realistic"]["candles_from"] == at(K0)
    assert all(row["realistic"] is not None for row in body["rows"])


# --- which rows ---------------------------------------------------------------------------------------------


def test_rows_before_the_archive_get_no_measure_and_are_counted_no_candles(tmp_path):
    candles, fine = world({491: tp_only()}, 500)
    run = Run(tmp_path / "signals.db", fine, candles, realistic=True)
    sent = [(decision(SELL, at(K0 - 4)), jr.ORIGIN_REPLAY), (decision(BUY, at(490)), jr.ORIGIN_REPLAY)]
    run.update(at(493) + 5, sent)  # the first frame (and the archive) starts at K0: the SELL is older
    old, kept = jr.signal_id(1, SELL, at(K0 - 4)), jr.signal_id(1, BUY, at(490))
    assert run.journal.archive_start() == at(K0)
    assert set(run.journal.realistic_outcomes()) == {kept}
    body = jr.outcomes(run.journal, "all", "all", at(493) + 5, 8, 0.30)
    check_block(body)
    replay = body["realistic"]["by_origin"]["replay"]
    assert replay["rows"] == 1 and replay["excluded"] == {"no_candles": 1, "pre_fix_late_fill": 0}
    by_id = {row["id"]: row for row in body["rows"]}
    assert by_id[old]["realistic"] is None
    shown = by_id[kept]["realistic"]
    assert set(shown) == set(rz.MEASURES) and all(set(one) == ROW_FIELDS for one in shown.values())
    assert shown[rz.HOURS]["state"] == sim.WIN and shown[rz.HOURS]["closed_candles_held"] == 0
    assert shown[rz.REACT]["closed_candles_held"] is None and shown[rz.REACT]["entry_from"] == at(490) + 120
    # Without any archived candle the block says so, and is still whole.
    empty = jr.outcomes(jr.Journal(tmp_path / "other.db", FEED), "all", "all", at(493), 8, 0.30)
    check_block(empty)
    assert empty["realistic"]["available"] is False and empty["realistic"]["candles_from"] is None


def test_pre_fix_rows_are_left_out_of_the_comparison_and_counted(tmp_path):
    candles, fine = world({491: tp_only(), 495: tp_only()}, 500)
    run = Run(tmp_path / "signals.db", fine, candles, realistic=True)
    run.update(at(486) + 5)
    # A live BUY decided ten minutes late and written before the late-fill fix: no diagnostics, no entry_from.
    pre_fix = run.tracker.row_for(decision(BUY, at(490)), candles, jr.ORIGIN_LIVE, at(490) + 600, diagnose=False)
    assert run.journal.record([pre_fix]) == 1
    # The same lateness after the fix: its diagnostics carry entry_from.
    run.update(at(494) + 600, [(decision(BUY, at(494)), jr.ORIGIN_LIVE)])
    run.update(at(497) + 5)
    fixed = jr.signal_id(1, BUY, at(494))
    assert run.journal.late_fill_ids() == {fixed}
    body = jr.outcomes(run.journal, "all", "all", at(497) + 5, 8, 0.30)
    check_block(body)
    live = body["realistic"]["by_origin"]["live"]
    assert live["rows"] == 1 and live["excluded"] == {"no_candles": 0, "pre_fix_late_fill": 1}
    # Its measures are still worked out and shown on its row; only the comparison leaves it out.
    assert set(run.journal.realistic_outcomes()) == {pre_fix["id"], fixed}
    assert all(row["realistic"] is not None for row in body["rows"])
    hours = run.stored(pre_fix["id"], rz.HOURS)
    assert hours["entry_from"] == at(490) + 600  # the late fill: from its decision, as the stored rule would now
    assert body["stats_by_origin"]["live"]["total"] == 2  # both stay in the figures above


# --- M1 candles: the measures' own, never main's ---------------------------------------------------------------


def test_a_failed_or_refused_m1_request_keeps_the_measure_uncertain_and_it_is_retried(tmp_path):
    candles, fine = world({}, 520)
    run = Run(tmp_path / "signals.db", fine, candles, realistic=True)
    row_id = jr.signal_id(1, BUY, at(490))
    run.source.error = DataSourceError("slow down", status=429, retry_after=120)
    start = at(492) + 5
    # Main needs no M1 here (the zone is touched at the first candle's open); the measure starting late does.
    assert run.update(start, [(decision(BUY, at(490)), jr.ORIGIN_REPLAY)]) == [window(490)]
    react = run.stored(row_id, rz.REACT)
    assert (react["state"], react["uncertain_reason"], react["uncertain_time"]) == (sim.UNCERTAIN, sim.NO_FINE_DATA, at(490))
    assert run.tracker._fine == jr._FineState()  # main's state untouched: no pause, no request
    assert table(run.path, "fine_windows") == [] and table(run.path, "fine_candles") == []
    assert run.tracker._realistic_fine.blocked_until == pytest.approx(start + 120)
    run.source.error = None
    assert run.update(start + 60) == []  # still paused (the measures only)
    assert run.update(start + 121) == []  # the pause is over, the window's own wait (5 min, as main's) is not
    assert run.update(start + jr.FINE_RETRY_FIRST + 1) == [window(490)]
    assert run.stored(row_id, rz.REACT)["state"] == sim.OPEN  # filled from minute 2, still open
    assert run.stored(row_id, rz.BOTH)["state"] == sim.OPEN
    # A plain failure waits 5 minutes (doubling), on the journal's clock.
    other = jr.signal_id(1, SELL, at(500))
    run.source.error = DataSourceError("timed out")
    later = at(502) + 5
    assert run.update(later, [(decision(SELL, at(500)), jr.ORIGIN_REPLAY)]) == [window(500)]
    assert run.tracker._realistic_backoff[at(500)] == (1, later + jr.FINE_RETRY_FIRST)
    run.source.error = None
    assert run.update(later + 60) == []
    # While main is paused (its own refusal), the measures never ask either.
    run.tracker._fine.blocked_until = later + 10_000
    assert run.update(later + jr.FINE_RETRY_FIRST + 1) == []
    run.tracker._fine.blocked_until = 0.0
    assert run.update(later + jr.FINE_RETRY_FIRST + 2) == [window(500)]
    assert run.stored(other, rz.REACT)["state"] != sim.UNCERTAIN and at(500) not in run.tracker._realistic_backoff
    assert table(run.path, "fine_windows") == [] and table(run.path, "fine_candles") == []
    assert len(table(run.path, "realistic_fine_candles")) == 30


def test_another_measure_version_is_worked_out_again(tmp_path, monkeypatch):
    candles, fine = world({491: tp_only()}, 500)
    run = Run(tmp_path / "signals.db", fine, candles, realistic=True)
    run.update(at(493) + 5, [(decision(BUY, at(490)), jr.ORIGIN_REPLAY)])
    row_id = jr.signal_id(1, BUY, at(490))
    assert {one["version"] for one in run.journal.realistic_outcomes()[row_id].values()} == {1}
    monkeypatch.setattr(rz, "MEASURE_VERSION", 2)
    # Until it is worked out again, a measure of another version counts as not worked out.
    body = jr.outcomes(run.journal, "all", "all", at(493) + 5, 8, 0.30)
    check_block(body)
    assert body["rows"][0]["realistic"] is None
    pair = body["realistic"]["by_origin"]["replay"][rz.HOURS]["paired"]
    assert pair["rows"] == 0 and pair["unpaired"]["measure_unsettled"] == 1
    assert jr.realistic_due(run.stored(row_id, rz.HOURS))
    run.update(at(494) + 5)
    assert {one["version"] for one in run.journal.realistic_outcomes()[row_id].values()} == {2}
    again = jr.outcomes(run.journal, "all", "all", at(494) + 5, 8, 0.30)
    assert again["realistic"]["measure_version"] == 2 and again["realistic"]["by_origin"]["replay"][rz.HOURS]["paired"]["rows"] == 1


def test_a_changed_cost_reprices_the_measures_in_the_answer(tmp_path):
    candles, fine = world({491: tp_only()}, 500)
    run = Run(tmp_path / "signals.db", fine, candles, realistic=True)
    run.update(at(493) + 5, [(decision(BUY, at(490)), jr.ORIGIN_REPLAY)])
    row_id = jr.signal_id(1, BUY, at(490))
    for cost in (0.30, 0.60):
        body = jr.outcomes(run.journal, "all", "all", at(493) + 5, 8, cost)
        check_block(body)
        for measure in rz.MEASURES:
            stored = run.stored(row_id, measure)
            assert stored["cost_usd"] == 0.30 and stored["state"] == sim.WIN
            expected = stored["gross_r"] - cost / 3.0  # the SL distance is 3.0
            assert body["rows"][0]["realistic"][measure]["net_r"] == pytest.approx(expected)
            stats = body["realistic"]["by_origin"]["replay"][measure]["stats"]
            assert stats["avg_net_r"] == pytest.approx(expected)
        assert body["realistic"]["by_origin"]["replay"]["main"]["avg_net_r"] == pytest.approx(body["stats"]["avg_net_r"])


def test_a_failing_measure_never_costs_an_update(tmp_path, monkeypatch, caplog):
    candles, fine = world({491: tp_only()}, 500)
    run = Run(tmp_path / "signals.db", fine, candles, realistic=True)

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("a bug")

    monkeypatch.setattr(rz, "measure_outcome", broken)
    with caplog.at_level(logging.WARNING, logger="tradepilot.journal"):
        run.update(at(493) + 5, [(decision(BUY, at(490)), jr.ORIGIN_REPLAY)])
    row = run.journal.get(jr.signal_id(1, BUY, at(490)))
    assert row["state"] == sim.WIN and row["outcome_at"] == at(493) + 5  # the main outcome was saved
    assert run.journal.archive_start() == at(K0)  # and the candles archived
    assert run.journal.realistic_outcomes() == {}
    assert "extra outcome measures could not be worked out" in caplog.text

    def refused(*args: Any, **kwargs: Any) -> Any:
        raise ValueError("candle times must lie on the M15 grid")

    monkeypatch.setattr(rz, "measure_outcome", refused)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="tradepilot.journal"):
        run.update(at(494) + 5, [(decision(SELL, at(492)), jr.ORIGIN_REPLAY)])
    assert run.journal.get(jr.signal_id(1, SELL, at(492)))["state"] is not None
    assert run.journal.realistic_outcomes() == {} and "measure of r1-" in caplog.text


def test_the_s1_script_reads_the_same_rows_with_the_new_tables_in_the_file(tmp_path):
    candles, fine = world({491: tp_only()}, 500)
    run = Run(tmp_path / "signals.db", fine, candles, realistic=True)
    run.update(at(490) + 5, [(decision(BUY, at(490)), jr.ORIGIN_LIVE)])
    run.update(at(493) + 5)
    assert run.journal.realistic_outcomes()  # the file holds measures
    run.journal.close()
    plain = tmp_path / "plain.db"
    shutil.copyfile(run.path, plain)
    with closing(sqlite3.connect(plain)) as db:
        db.execute("DROP TABLE realistic_outcomes")
        db.execute("DROP TABLE realistic_fine_candles")
        db.commit()
    assert "realistic_outcomes" in tables(run.path) and "realistic_outcomes" not in tables(plain)
    with_tables, without = evaluate_s1.read_journal(run.path), evaluate_s1.read_journal(plain)
    assert with_tables == without and with_tables.rows  # never evaluate_s1.main: its one-run guard file is real


# --- the route ------------------------------------------------------------------------------------------------


def test_api_outcomes_carries_realistic_and_api_stats_and_api_state_never_do(site):
    s = site()
    assert s.app.state.tracker.realistic is True  # main.create_app switches the measures on
    s.load()
    journal: jr.Journal = s.app.state.journal
    assert settled_rows(journal)
    member = s.member()
    body = member.get("/api/outcomes", params={"period": "all", "side": "all"}).json()
    check_block(body)
    assert all("realistic" in row for row in body["rows"])
    assert body["rows"][0]["source"] == s.source.name  # the rows as before, the measures beside them
    for path in ("/api/stats", "/api/state"):
        answer = member.get(path)
        assert answer.status_code == 200
        assert "realistic" not in answer.text and "react120" not in answer.text, path


def test_realistic_false_leaves_the_measures_out_and_every_other_figure_as_it_is(site):
    """The page's legs, recent, today and E1 jobs ask with realistic=false (review P2): the answer has neither the
    top-level ``realistic`` block nor any row's own; the default keeps both; stats, shadow and rows are the same."""
    s = site()
    s.load()
    member = s.member()
    assert settled_rows(s.app.state.journal)
    params = {"period": "all", "side": "all", "origin": "all"}

    def same() -> tuple[dict[str, Any], dict[str, Any]] | None:  # polled: the tracker's thread may still be writing
        full = member.get("/api/outcomes", params=params).json()
        lean = member.get("/api/outcomes", params={**params, "realistic": "false"}).json()
        return (full, lean) if without_realistic(full) == lean else None

    full, lean = wait_for(same)
    assert "realistic" in full and full["rows"] and all("realistic" in row for row in full["rows"])
    assert "realistic" not in lean and lean["rows"] and not any("realistic" in row for row in lean["rows"])
    assert lean["stats"] == full["stats"] and lean["shadow"] == full["shadow"]
    assert "realistic" in member.get("/api/outcomes", params={**params, "realistic": "true"}).json()
    assert member.get("/api/outcomes", params={**params, "realistic": "maybe"}).status_code == 422
