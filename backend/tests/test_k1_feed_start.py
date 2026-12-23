"""Audit K1 (system audit of 2026-12-16, engineering/1 and signals/6): a failed paper-account cutover never keeps the
live feed from starting.

The lifespan's "live-feed" thread runs the chart paper account's cutover (tracker.prepare_entry_cutoff, then
timeframe_positions.capture_legacy) before feed.run. Only OSError and sqlite3.Error were caught there, and retried
without limit; any other error ended the thread. Either way the feed never started: no signal, no alert, and
/api/health said "not_started". Now a journal that cannot be read (OSError, sqlite3.Error: locked or damaged) is tried
main.CUTOVER_TRIES times. After that, as at once on any other error, the failure is logged with its traceback and
listed as a system alert ("paper_cutover_failed"), the paper account's worker stays off for the run (no position
competes with one the cutover did not adopt; its blocks say "unavailable") and the feed starts.

The real lifespan runs on the site fixture of test_web.py with the feed switched on. feed.run, the paper account's
loop and the other services' loops are stand-ins that only say they started, so no source is polled and nothing
depends on how much real time passes (audit K7), beyond a deliberate budget for a thread to reach its first line.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app import journal as jr
from backend.app import main, notify
from backend.tests.test_web import site  # noqa: F401 - the fixture

CODE = "paper_cutover_failed"
BUDGET = 10.0  # seconds a started thread may take to reach its first line (a deliberate time budget)


class Loop:
    """Stands in for a service's loop: notes the thread it runs on, then waits for the app to stop."""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.threads: list[str] = []

    def __call__(self, stop: threading.Event) -> None:
        self.threads.append(threading.current_thread().name)
        self.started.set()
        stop.wait()


def feed_on(site: Any, monkeypatch: pytest.MonkeyPatch, **settings: Any) -> tuple[Any, Loop, Loop]:
    """A site whose app runs the live feed's start-up path, with stand-in loops."""
    real = main.create_app
    monkeypatch.setattr(main, "create_app", lambda *args, **kwargs: real(*args, **{**kwargs, "run_feed": True}))
    monkeypatch.setattr(main, "configure_logging", lambda: None)  # the server's log handlers stay out of the test run
    s = site(**settings)
    state = s.app.state
    feed, paper = Loop(), Loop()
    monkeypatch.setattr(state.feed, "run", feed)
    monkeypatch.setattr(state.timeframe_positions, "run", paper)
    for service in (state.analysis, state.ledger, state.volcone):
        monkeypatch.setattr(service, "run", Loop())
    return s, feed, paper


def failing(error: type[BaseException], called: threading.Event | None = None) -> Any:
    def step(*args: Any) -> None:
        if called is not None:
            called.set()
        raise error("cutover stand-in")

    return step


def cutover_owner(s: Any, step: str) -> Any:
    return s.app.state.tracker if step == "prepare_entry_cutoff" else s.app.state.timeframe_positions


def cutover_alerts(s: Any) -> list[dict[str, Any]]:
    """The listed alerts of a failed cutover. The report comes before feed.run: once the feed started it is there."""
    return [alert for alert in s.feed.snapshot()["alerts"] if alert["code"] == CODE]


def test_without_a_fault_the_feed_and_the_paper_account_both_start(site, monkeypatch):
    s, feed, paper = feed_on(site, monkeypatch)
    with TestClient(s.app):
        assert feed.started.wait(BUDGET) and paper.started.wait(BUDGET)
        alerts = cutover_alerts(s)
    assert feed.threads == ["live-feed"] and paper.threads == ["timeframe-positions"] and alerts == []


@pytest.mark.parametrize("error", [ValueError, RuntimeError, KeyError])
@pytest.mark.parametrize("step", ["prepare_entry_cutoff", "capture_legacy"])
def test_a_failed_cutover_still_starts_the_feed_logs_it_and_lists_an_alert(site, monkeypatch, caplog, step, error):
    s, feed, paper = feed_on(site, monkeypatch)
    monkeypatch.setattr(cutover_owner(s, step), step, failing(error))
    with caplog.at_level(logging.WARNING, logger="tradepilot.web"), TestClient(s.app):
        assert feed.started.wait(BUDGET)
        alerts = cutover_alerts(s)  # with the words the server really has (notify.ALERT_TEXTS)
    assert feed.threads == ["live-feed"]
    assert not paper.started.is_set()  # the paper account stays off for this run ...
    positions = s.app.state.timeframe_positions
    # ... and says so: «Лааны мэдээлэл авах боломжгүй» on the chart's strip, not a history that is being collected.
    assert positions.block("M15")["status"] == positions.range_cone("H1")["reason"] == "unavailable"
    assert len(alerts) == 1 and alerts[0]["level"] == "warn" and error.__name__ in alerts[0]["text"]
    failed = [r for r in caplog.records if "the cutover failed" in r.getMessage()]
    assert len(failed) == 1 and failed[0].levelno == logging.ERROR and failed[0].exc_info[0] is error


def test_without_the_alerts_words_the_feed_still_starts_and_the_log_says_so(site, monkeypatch, caplog):
    s, feed, paper = feed_on(site, monkeypatch)
    monkeypatch.setattr(s.app.state.timeframe_positions, "capture_legacy", failing(ValueError))
    monkeypatch.delitem(notify.ALERT_TEXTS, CODE)
    with caplog.at_level(logging.WARNING, logger="tradepilot.web"), TestClient(s.app):
        assert feed.started.wait(BUDGET)
        alerts = cutover_alerts(s)
    assert feed.threads == ["live-feed"] and not paper.started.is_set() and alerts == []
    messages = [r.getMessage() for r in caplog.records]
    assert any("the cutover failed" in m for m in messages)
    assert any("the cutover alert could not be listed" in m for m in messages)


@pytest.mark.parametrize("error", [sqlite3.OperationalError, OSError])
def test_a_locked_journal_is_still_waited_for_before_anything_starts(site, monkeypatch, caplog, error):
    s, feed, paper = feed_on(site, monkeypatch)
    tried = threading.Event()
    monkeypatch.setattr(s.app.state.timeframe_positions, "capture_legacy", failing(error, tried))
    with caplog.at_level(logging.WARNING, logger="tradepilot.web"), TestClient(s.app):
        assert tried.wait(BUDGET)  # the first try; its 5 s wait is ended by the shutdown, which joins the thread
    # The lock keeps both off until it ends or the tries run out: no price comes in before the cutover's time is fixed.
    assert not feed.started.is_set() and not paper.started.is_set()
    assert any("waiting for the existing journal at cutover" in r.getMessage() for r in caplog.records)
    assert not any("the cutover failed" in r.getMessage() for r in caplog.records)


def test_a_short_lock_is_waited_for_and_then_both_start(site, monkeypatch):
    s, feed, paper = feed_on(site, monkeypatch)
    monkeypatch.setattr(main, "CUTOVER_RETRY_SECONDS", 0.01)
    calls: list[int] = []

    def step(*args: Any) -> None:
        calls.append(1)
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")

    positions = s.app.state.timeframe_positions
    monkeypatch.setattr(positions, "capture_legacy", step)
    with TestClient(s.app):
        assert feed.started.wait(BUDGET) and paper.started.wait(BUDGET)
        alerts = cutover_alerts(s)
    assert len(calls) == 2 and alerts == [] and positions.block("M15")["status"] == "warming_up"


@pytest.mark.parametrize("selective_only", [False, True])
def test_a_damaged_journal_is_given_up_after_the_tries_and_the_feed_starts(site, monkeypatch, caplog, selective_only):
    s, feed, paper = feed_on(site, monkeypatch, selective_only=selective_only)
    monkeypatch.setattr(main, "CUTOVER_RETRY_SECONDS", 0.01)
    s.app.state.tracker.journal.path.write_bytes(b"not an SQLite file. " * 200)  # the real error on the real path
    with caplog.at_level(logging.WARNING, logger="tradepilot.web"), TestClient(s.app):
        assert feed.started.wait(BUDGET)
        alerts = cutover_alerts(s)
    assert feed.threads == ["live-feed"] and not paper.started.is_set()
    assert len(alerts) == 1 and "DatabaseError" in alerts[0]["text"]
    messages = [r.getMessage() for r in caplog.records]
    waits = [m for m in messages if "waiting for the existing journal at cutover (DatabaseError)" in m]
    assert len(waits) == main.CUTOVER_TRIES - 1
    assert len([m for m in messages if f"the cutover failed (tries: {main.CUTOVER_TRIES})" in m]) == 1


def test_a_journal_of_a_newer_schema_is_refused_at_once_and_the_feed_starts(site, monkeypatch, caplog):
    # The case the audit names (storage 2): a release rolled back past a schema change, with no paper account yet.
    s, feed, paper = feed_on(site, monkeypatch)
    tracker = s.app.state.tracker
    db = tracker.journal._conn()
    db.execute("INSERT INTO position_candles VALUES (?, ?, ?, 0, 1, 1, 1, 1)", tracker.journal._key())
    db.execute(f"PRAGMA user_version = {jr.SCHEMA_VERSION + 1}")
    tracker.journal.close()
    with caplog.at_level(logging.WARNING, logger="tradepilot.web"), TestClient(s.app):
        assert feed.started.wait(BUDGET)
        alerts = cutover_alerts(s)
    assert feed.threads == ["live-feed"] and not paper.started.is_set()
    assert len(alerts) == 1 and "RuntimeError" in alerts[0]["text"]
    assert not any("waiting for the existing journal" in r.getMessage() for r in caplog.records)
    # The feed can announce, but nothing is journalled until the program is updated (docs/WEB.md "Flow"): the alert
    # therefore promises nothing about the signals.
    with pytest.raises(RuntimeError, match="this program knows up to"):
        tracker.update(None, [], s.feed.now())
