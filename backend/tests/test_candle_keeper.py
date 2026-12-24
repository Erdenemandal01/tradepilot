"""backend/app/candle_keeper.py: what fills the local candle store, with a fake feed, a fake source and a moving clock,
then its thread and its shutdown in the web app.

Every price is invented and every file is in tmp_path. What a test expects of another thread is waited for (waits.py),
never slept for.
"""

from __future__ import annotations

import ast
import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from backend.app import candle_keeper as ck
from backend.app import candle_store, main
from backend.app.datasource.base import DataSource, DataSourceError
from backend.tests.test_candle_store import DAY, utc, walk_frame
from backend.tests.test_k1_feed_start import Loop
from backend.tests.test_web import site  # noqa: F401 - the fixture
from backend.tests.waits import PATIENCE, PROMPT, wait_for

APP_DIR = Path(ck.__file__).resolve().parent
TRUTH_START = utc(2025, 1, 6)  # a Monday
NOW = utc(2025, 4, 7, 4)  # Monday 04:00 UTC, 91 days later
FILE = "volcone_candles.db"
THREAD = "candle-store"


@pytest.fixture(scope="module")
def truth():
    return walk_frame(100, start=TRUTH_START, seed=41)


def frame_at(truth: pd.DataFrame, now: int, since: int) -> pd.DataFrame:
    """What a live feed holds at ``now``: every candle opened by then, the last one still forming."""
    part = truth[(truth["time"] <= now) & (truth["time"] >= since)].reset_index(drop=True).copy()
    if int(part["time"].iloc[-1]) + 900 > now:
        part.loc[part.index[-1], "closed"] = False
    return part


class FakeSource(DataSource):
    name, symbol = "binance", "XAUUSDT"

    def __init__(self, truth: pd.DataFrame) -> None:
        self.truth = truth
        self.calls: list[tuple[int, int]] = []
        self.errors: list[Exception] = []  # raised in turn

    def fetch_candles(self, timeframe: str, limit: int = 500) -> pd.DataFrame:
        raise AssertionError("the keeper never polls candles itself")

    def fetch_quote(self):
        raise AssertionError("the keeper never asks for a quote")

    def fetch_history(self, timeframe: str, start: int | None = None, end: int | None = None) -> pd.DataFrame:
        assert timeframe == "M15"
        self.calls.append((int(start), int(end)))
        if self.errors:
            raise self.errors.pop(0)
        rows = self.truth[(self.truth["time"] >= start) & (self.truth["time"] <= end)]
        return rows.reset_index(drop=True)


class NoHistory(FakeSource):
    def fetch_history(self, timeframe: str, start: int | None = None, end: int | None = None) -> pd.DataFrame:
        self.calls.append((int(start), int(end)))
        return DataSource.fetch_history(self, timeframe, start, end)


class World:
    """A fake live feed with its clock, and a stopwatch for the log."""

    def __init__(self, now: int, frame: pd.DataFrame | None, running: bool = True) -> None:
        self.now, self.frame, self.running = now, frame, running
        self.seconds = 0.0


def keeper(tmp_path: Path, world: World, source: DataSource) -> ck.CandleKeeper:
    return ck.CandleKeeper(
        lambda: world.frame, lambda: world.now, source=source, path=tmp_path / FILE, live=lambda: world.running,
        timer=lambda: world.seconds,
    )


def fetches(tmp_path: Path) -> list[tuple[Any, ...]]:
    db = sqlite3.connect(tmp_path / FILE)
    try:
        return db.execute("SELECT asked_at, rows, error, wait_until FROM fetches ORDER BY id").fetchall()
    finally:
        db.close()


# --- one check -----------------------------------------------------------------------------------------------------------


def test_nothing_is_written_or_asked_while_the_live_feed_does_not_run(tmp_path, truth):
    source = FakeSource(truth)
    kept = keeper(tmp_path, World(NOW, frame_at(truth, NOW, NOW - DAY), running=False), source)
    kept.refresh()
    assert kept.store.ranges() == []
    kept.close()
    assert list(tmp_path.iterdir()) == [] and source.calls == []


def test_the_live_candles_are_stored_and_the_fill_brings_the_older_ones_one_call_a_check(tmp_path, truth):
    world, source = World(NOW, frame_at(truth, NOW, NOW - 1500 * 900)), FakeSource(truth)
    kept = keeper(tmp_path, world, source)
    kept.refresh()
    chunk = candle_store.CHUNK_SLOTS * 900
    first = NOW - 1500 * 900
    assert source.calls == [(first - chunk, first - 900)]
    assert kept.store.ranges() == [(first - chunk, NOW)]
    for n in range(2, 12):
        world.now += 5
        kept.refresh()
        assert len(source.calls) <= n
    run, start, stop = kept.store.run(NOW - 900)
    assert start < TRUTH_START and stop == NOW  # back to a chunk without a candle: the source has nothing older
    assert list(run["time"]) == list(truth["time"][truth["time"] < NOW])
    assert list(run["close"]) == list(truth["close"][truth["time"] < NOW])
    # 7252 candles before the frame's first, 1344 a call: six calls, and the empty one that ends the fill.
    assert [error for _, _, error, _ in fetches(tmp_path)] == [None] * 7 and len(source.calls) == 7


def test_after_a_stop_the_missing_candles_come_through_one_history_call(tmp_path, truth):
    world, source = World(NOW, frame_at(truth, NOW, TRUTH_START)), FakeSource(truth)
    kept = keeper(tmp_path, world, source)
    kept.refresh()
    kept.close()
    source.calls.clear()
    world.now = NOW + 30 * 3600
    world.frame = frame_at(truth, world.now, world.now - 7200)
    again = keeper(tmp_path, world, source)
    again.refresh()
    assert source.calls == [(NOW, world.now - 7200 - 900)]
    assert len(again.store.ranges()) == 1 and again.store.ranges()[0][1] == world.now


@pytest.mark.parametrize("status, retry_after, wait", [(429, None, 900), (418, 5000, 3600), (429, 1200, 1200),
                                                       (500, None, 60), (None, 300, 300)])
def test_a_refused_or_failed_call_pauses_the_fill_also_across_a_restart(tmp_path, truth, status, retry_after, wait):
    world, source = World(NOW, frame_at(truth, NOW, NOW - DAY)), FakeSource(truth)
    source.errors = [DataSourceError("refused", status=status, retry_after=retry_after)]
    kept = keeper(tmp_path, world, source)
    kept.refresh()
    assert len(source.calls) == 1
    assert fetches(tmp_path) == [(NOW, None, "refused" if status in (418, 429) else "failed", NOW + wait)]
    world.now = NOW + 50
    kept.refresh()
    kept.close()
    again = keeper(tmp_path, world, source)
    world.now = NOW + wait - 1
    again.refresh()
    assert len(source.calls) == 1
    world.now = NOW + wait
    again.refresh()
    assert len(source.calls) == 2


def test_the_fill_is_capped_and_resumes_the_next_utc_day(tmp_path, truth, monkeypatch):
    monkeypatch.setattr(candle_store, "MAX_CALLS_PER_DAY", 3)
    world, source = World(NOW, frame_at(truth, NOW, NOW - DAY)), FakeSource(truth)
    kept = keeper(tmp_path, world, source)
    for k in range(6):
        world.now = NOW + 3 * k
        kept.refresh()
    assert len(source.calls) == 3
    world.now = (NOW // DAY + 1) * DAY + 60
    kept.refresh()
    assert len(source.calls) == 4


def test_a_source_without_a_history_call_is_asked_once_and_the_live_candles_are_still_stored(tmp_path, truth):
    world, source = World(NOW, frame_at(truth, NOW, NOW - DAY)), NoHistory(truth)
    kept = keeper(tmp_path, world, source)
    kept.refresh()
    world.now = NOW + 3600
    world.frame = frame_at(truth, world.now, world.now - DAY)
    kept.refresh()
    assert len(source.calls) == 1 and fetches(tmp_path) == [(NOW, None, "unsupported", None)]
    assert kept.store.ranges() == [(NOW - DAY, NOW + 3600)]


# --- a failure stays here --------------------------------------------------------------------------------------------------


def test_a_bad_answer_counts_as_a_failed_call_and_is_logged(tmp_path, truth, caplog):
    world, source = World(NOW, frame_at(truth, NOW, NOW - DAY)), FakeSource(truth.drop(columns=["high"]))
    kept = keeper(tmp_path, world, source)
    with caplog.at_level(logging.ERROR, logger="tradepilot.candles"):
        kept.refresh()
        world.now = NOW + 59
        kept.refresh()
    assert len(source.calls) == 1 and fetches(tmp_path) == [(NOW, None, "failed", NOW + 60)]
    assert [r.getMessage() for r in caplog.records] == ["candle store: history failed"]


def test_a_failure_is_logged_at_most_every_300_s_and_never_leaves_the_keeper(tmp_path, truth, caplog):
    world = World(NOW, None)
    kept = keeper(tmp_path, world, FakeSource(truth))

    def broken() -> None:
        raise RuntimeError("the feed broke")

    kept._frame = broken
    with caplog.at_level(logging.ERROR, logger="tradepilot.candles"):
        for world.seconds in (1000.0, 1005.0, 1299.0):
            kept.refresh()
        assert [r.getMessage() for r in caplog.records] == ["candle store: refresh failed"]
        assert caplog.records[0].exc_info[0] is RuntimeError
        world.seconds = 1300.0
        kept.refresh()
        assert len(caplog.records) == 2
    kept._frame = lambda: frame_at(truth, NOW, NOW - DAY)
    kept.refresh()
    assert kept.store.ranges()[-1][1] == NOW


def test_live_candles_that_cannot_be_stored_do_not_stop_the_fill(tmp_path, truth):
    world, source = World(NOW, frame_at(truth, NOW, NOW - DAY)), FakeSource(truth)
    kept = keeper(tmp_path, world, source)
    kept.refresh()
    world.now, world.frame = NOW + 1000, frame_at(truth, NOW + 1000, NOW - DAY).drop(columns=["high"])
    kept.refresh()
    assert len(source.calls) == 2


# --- the boundary to the signal rule ----------------------------------------------------------------------------------------


def imported(path: Path) -> set[str]:
    names = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            names.add(node.module or "")
            names |= {f"{node.module}.{alias.name}" for alias in node.names}
    return names


def test_the_candle_store_never_reaches_the_signal_rule():
    for path in (APP_DIR / "core" / "signal.py", APP_DIR / "core" / "filters.py", APP_DIR / "live.py",
                 APP_DIR / "journal.py", APP_DIR / "notify.py"):
        assert not any("candle_store" in name or "candle_keeper" in name for name in imported(path)), path
    forbidden = {"backend.app.live", "backend.app.journal", "backend.app.notify", "backend.app.core.signal",
                 "backend.app.core.filters"}
    for path in (APP_DIR / "candle_store.py", APP_DIR / "candle_keeper.py"):
        assert not imported(path) & forbidden, path


# --- in the web app ---------------------------------------------------------------------------------------------------------


def running() -> list[threading.Thread]:
    return [thread for thread in threading.enumerate() if thread.name == THREAD]


def live_site(site: Any, monkeypatch: pytest.MonkeyPatch, *real: str) -> tuple[Any, dict[str, Loop]]:
    """A site whose app runs the live feed's start-up path; every loop but the ``real`` ones only waits for the stop."""
    wait_for(lambda: not running())
    create = main.create_app
    monkeypatch.setattr(main, "create_app", lambda *args, **kwargs: create(*args, **{**kwargs, "run_feed": True}))
    monkeypatch.setattr(main, "configure_logging", lambda: None)  # the server's log handlers stay out of the test run
    s = site()
    loops = {}
    for name in {"feed", "timeframe_positions", "analysis", "ledger", "candle_keeper"} - set(real):
        loops[name] = Loop()
        monkeypatch.setattr(getattr(s.app.state, name), "run", loops[name])
    return s, loops


def test_the_store_sits_beside_the_journal_and_neither_a_request_nor_a_start_makes_it(site, tmp_path):
    s = site()
    store = s.app.state.candle_keeper.store
    assert Path(s.app.state.journal.path).parent == tmp_path
    assert store.path == tmp_path / FILE and (store.feed, store.timeframe) == (("fake", "XAUTEST"), "M15")
    s.load()
    with s.member() as client:  # start-up and shutdown of the app (the feed stays off: no thread)
        assert client.get("/api/candles?timeframe=H4").status_code == 200
        assert running() == []
    assert not store.path.exists()


def test_with_the_live_feed_the_thread_fills_the_store(site, monkeypatch):
    s, _ = live_site(site, monkeypatch, "feed", "candle_keeper")
    store = s.app.state.candle_keeper.store
    monkeypatch.setattr(ck, "CHECK_SECONDS", 0.05)
    first = int(s.source.candles["time"].iloc[0])
    with s.member():
        ranges = wait_for(lambda: (r := store.ranges()) and r[0][0] <= first and r)
        assert len(running()) == 1 and running()[0].daemon
    wait_for(lambda: not running())
    closed = s.source.seen().iloc[:-1]
    assert len(ranges) == 1 and ranges[0][1] == int(closed["time"].iloc[-1]) + 900
    kept = candle_store.CandleStore(store.path, store.feed).run(first)[0]
    assert kept["time"].tolist() == closed["time"].tolist() and kept["close"].tolist() == closed["close"].tolist()


def test_the_shutdown_waits_for_the_thread_and_then_closes_the_store(site, monkeypatch):
    s, _ = live_site(site, monkeypatch, "candle_keeper")
    kept = s.app.state.candle_keeper
    events: list[str] = []
    inside, joined = threading.Event(), threading.Event()
    stops: list[threading.Event] = []

    def run(stop: threading.Event) -> None:
        stops.append(stop)
        inside.set()
        stop.wait()
        assert joined.wait(PATIENCE), "the shutdown never waited for the thread"
        kept.store.ranges()
        events.append("the last check has read the store")

    monkeypatch.setattr(kept, "run", run)
    wait = threading.Thread.join

    def join(thread: threading.Thread, timeout: float | None = None) -> None:
        if thread.name == THREAD:
            assert stops[0].is_set(), "waited for before it was told to stop"
            events.append(f"wait {timeout:g} s")
            joined.set()
            timeout = PATIENCE  # the order is tested here, not how fast this PC is
        wait(thread, timeout)

    monkeypatch.setattr(threading.Thread, "join", join)
    monkeypatch.setattr(kept, "close", lambda close=kept.close: (events.append("close"), close()))
    with TestClient(s.app):
        assert inside.wait(PATIENCE) and events == []
    assert events == ["wait 2 s", "the last check has read the store", "close"]


def test_a_thread_stuck_with_the_store_leaves_it_open_and_the_stop_goes_on(site, monkeypatch):
    """Another program holds the file: a check waits for it, 10 s a try, with the store's own lock taken, and ``close``
    would queue for that lock behind it. The thread is a daemon: the shutdown leaves it and the store alone."""
    s, _ = live_site(site, monkeypatch, "candle_keeper")
    kept = s.app.state.candle_keeper
    closed: list[bool] = []
    monkeypatch.setattr(kept, "close", lambda close=kept.close: (closed.append(True), close()))
    holding, leave = threading.Event(), threading.Event()

    def run(stop: threading.Event) -> None:
        with kept.store._lock:
            holding.set()
            leave.wait(PATIENCE)

    monkeypatch.setattr(kept, "run", run)
    left: list[threading.Thread] = []
    try:
        with TestClient(s.app):
            assert holding.wait(PATIENCE)
            left = running()
            started = time.perf_counter()
        took = time.perf_counter() - started
        assert took < PROMPT and len(left) == 1 and left[0].is_alive() and left[0].daemon
        assert closed == []
    finally:
        leave.set()
        for thread in left:
            thread.join(PATIENCE)


def test_the_store_is_closed_without_the_live_feed_too(site, monkeypatch):
    s = site()
    closed: list[bool] = []
    monkeypatch.setattr(s.app.state.candle_keeper, "close", lambda: closed.append(True))
    with s.visitor():
        assert closed == []
    assert closed == [True]


def test_a_check_that_hangs_delays_neither_the_feed_nor_a_page(site, monkeypatch):
    s, _ = live_site(site, monkeypatch, "feed", "candle_keeper")
    hanging, leave = threading.Event(), threading.Event()

    def hang(*args: Any) -> None:
        hanging.set()
        leave.wait(PATIENCE)

    monkeypatch.setattr(s.source, "fetch_history", hang)
    try:
        with s.member() as client:
            assert hanging.wait(PATIENCE)
            wait_for(lambda: client.get("/api/health").json()["feed"] == "ok")
            assert client.get("/api/candles?timeframe=H4").status_code == 200
            assert not leave.is_set() and len(running()) == 1
    finally:
        leave.set()
    wait_for(lambda: not running())
