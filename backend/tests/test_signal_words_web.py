"""What the page needs to say about a signal: did this run of the server announce it, how old is it, does it repeat one.

The page (2026-12-23, docs/WEB.md "What the card says about the signal itself") is loud only for a signal whose
``email`` is an object, and silent for an explicit null. So the server must never show a signal with null first and
with its object a moment later, and after a restart the same signal must come back with null. The words themselves
come from the journal's rows in GET /api/outcomes (origin, side, signal_time, decided_at, outcome.state).

The apps are those of test_web (``site``): the fake source, and clocks moved by hand. A restart is a second app over
the same data files, started after the first one was shut down. Nothing here waits for real time to pass.
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
from typing import Any, Callable, Iterator

import pytest
from fastapi.testclient import TestClient

from backend.app import live, notify
from backend.tests.test_live import opens_at
from backend.tests.test_web import (  # noqa: F401 - site is a fixture
    Site,
    data_paths,
    event,
    member_request,
    site,
    stream_endpoint,
)
from backend.tests.waits import PATIENCE, wait_for

SIGNAL_MAIL = "зэрэглэл"  # in the subject of a signal's mail, never in a system alert's
LATE_LINE = "Хоцорсон дохио"


class HeldNotifier(notify.MemoryNotifier):
    """A mail server that takes a signal's mail only once ``release`` is set."""

    def __init__(self) -> None:
        super().__init__()
        self.release = threading.Event()

    def send(self, subject: str, body: str) -> None:
        if SIGNAL_MAIL in subject and not self.release.wait(timeout=PATIENCE):
            raise notify.NotifyError("the test never let the mail go")
        super().send(subject, body)


@pytest.fixture
def held() -> Iterator[HeldNotifier]:
    notifier = HeldNotifier()
    yield notifier
    notifier.release.set()  # whatever failed: no mail thread is left waiting


@pytest.fixture
def server(site) -> Callable[..., Site]:
    """``site`` without the real pause the journal's thread makes between two requests for 1-minute candles (which the
    fake source has none of): a wait for that thread is then a wait for work only."""

    def make(**options: Any) -> Site:
        s = site(**options)
        s.app.state.tracker._sleep = lambda seconds: None
        return s

    return make


# --- moving the fake world -----------------------------------------------------------------------------------


def close_candles(s: Site, count: int = 1) -> None:
    """The source lists ``count`` more candles, three seconds into the newest; one cycle of the feed after them."""
    s.source.cursor += count
    ahead = opens_at(s.source.cursor - 1) + 3 - s.source.clock.now
    assert ahead > 0, "the clock is already past that candle"
    s.source.clock.now += ahead
    s.stopwatch.now += ahead
    s.source.quote_left.clear()  # a new cycle: see FakeSource
    s.feed.poll()


def walk_to(s: Site, cursor: int) -> None:
    while s.source.cursor < cursor:
        close_candles(s)


def journal_done(s: Site) -> None:
    """Everything handed to the journal's thread so far is written."""
    done = threading.Event()
    s.feed._journal_worker.submit(done.set)
    assert done.wait(timeout=PATIENCE), "the journal's thread never got through its work"


def shut_down(s: Site) -> None:
    """The server stops: the app's own shutdown, after the journal has written what it was given."""
    journal_done(s)
    with TestClient(s.app):
        pass
    s.loaded = False  # the fixture need not shut it down again


def state(s: Site) -> dict[str, Any]:
    answer = s.member().get("/api/state")
    assert answer.status_code == 200
    return answer.json()


def outcomes(s: Site) -> dict[str, Any]:
    """The rows the page keeps for its words (app.js panels.legs): 7 days, both sides, every origin."""
    journal_done(s)
    answer = s.member().get("/api/outcomes?period=7d&side=all&origin=all&realistic=false")
    assert answer.status_code == 200
    return answer.json()


def row_of(rows: list[dict[str, Any]], at: int, name: str = "time") -> dict[str, Any]:
    (row,) = [row for row in rows if row[name] == at]
    return row


def signal_mails(s: Site) -> list[str]:
    return [body for subject, body in s.notifier.sent if SIGNAL_MAIL in subject]


_ANNOUNCED_AT: list[int] = []


@pytest.fixture
def cursors(server, tmp_path) -> list[int]:
    """The source's cursor at each of the next three signals a server announces when it runs without a break.

    Found once, with a throwaway server over data files of its own, so no candle number is picked by hand."""
    if not _ANNOUNCED_AT:
        folder = tmp_path / "twin"
        folder.mkdir()
        twin = server(**data_paths(folder))
        twin.load()
        last = 0
        for _ in range(20):
            close_candles(twin)
            card = twin.feed.tick()["card"]
            if card["kind"] == "signal" and card["email"] is not None and card["time"] != last:
                last = card["time"]
                _ANNOUNCED_AT.append(twin.source.cursor)
            if len(_ANNOUNCED_AT) == 3:
                break
        assert len(_ANNOUNCED_AT) == 3, _ANNOUNCED_AT
    return _ANNOUNCED_AT


# --- a signal is never shown before its email object -----------------------------------------------------------


@pytest.mark.parametrize("status", ["pending", "not_configured"])
def test_a_page_that_asks_while_a_signal_is_being_announced_never_gets_it_without_its_email_object(
    server, monkeypatch, held, cursors, status
):
    """The decision and its email status are one step under the feed's lock: an answer has both or neither."""
    s = server(notifier=held if status == "pending" else notify.NullNotifier())
    s.load()
    walk_to(s, cursors[0] - 1)
    member = s.member()
    announce = s.feed._announce
    answers: dict[str, Any] = {}
    asking = [
        threading.Thread(target=lambda: answers.update(tick=s.feed.tick())),
        threading.Thread(target=lambda: answers.update(state=member.get("/api/state").json())),
    ]

    def announce_while_pages_ask(decision: Any) -> None:
        # The worst moment: the signal is in the feed's list already, and its email status is not.
        assert s.feed._last_sent is decision and decision.result.signal_time not in s.feed._emails
        for thread in asking:
            thread.start()
        for thread in asking:
            thread.join(0.3)  # time enough to answer, were there no lock; the result does not depend on it
        assert answers == {}
        announce(decision)

    monkeypatch.setattr(s.feed, "_announce", announce_while_pages_ask)
    close_candles(s)
    for thread in asking:
        thread.join(PATIENCE)
    signal_time = opens_at(cursors[0] - 1)
    card, log = answers["tick"]["card"], answers["state"]["log"]
    assert card["time"] == answers["state"]["card"]["time"] == log[0]["time"] == signal_time
    expected = {"status": status, "reason": None, "at": None}
    assert card["email"] == answers["state"]["card"]["email"] == log[0]["email"] == expected


def test_the_announcing_cycles_tick_carries_the_object_and_it_stays_one_while_the_mail_goes_out(server, held, cursors):
    s = server(notifier=held)
    s.load()
    walk_to(s, cursors[0] - 1)
    signal_time = opens_at(cursors[0] - 1)

    async def pushed() -> tuple[dict[str, Any], dict[str, Any]]:
        response = await stream_endpoint(s.app)(member_request(s))
        events = response.body_iterator
        before = await asyncio.wait_for(anext(events), timeout=PATIENCE)
        await asyncio.to_thread(close_candles, s)  # the cycle that announces the signal, in a thread as the real loop is
        after = await asyncio.wait_for(anext(events), timeout=PATIENCE)
        s.feed.end_streams()
        return event(before)[1], event(after)[1]

    before, after = asyncio.run(pushed())
    assert before["card"].get("time") != signal_time  # the page has not seen it
    waiting = {"status": "pending", "reason": None, "at": None}
    assert after["card"]["time"] == signal_time and after["card"]["email"] == waiting
    first = state(s)
    assert first["v"] >= after["v"] and first["log"][0]["time"] == signal_time and first["log"][0]["email"] == waiting

    held.release.set()  # the mail server takes it
    wait_for(lambda: s.feed.tick()["card"]["email"]["status"] != "pending")
    later = state(s)
    assert later["card"]["email"] == later["log"][0]["email"] and later["log"][0]["email"]["status"] == "sent"
    assert len(signal_mails(s)) == 1


# --- a restart under an open page ------------------------------------------------------------------------------


@pytest.mark.parametrize("candles_later", [0, 1])
def test_after_a_restart_an_announced_signal_comes_back_with_null_and_the_journal_still_says_when(
    server, cursors, candles_later
):
    first = server()
    first.load()
    walk_to(first, cursors[0])
    signal_time = opens_at(cursors[0] - 1)
    wait_for(lambda: first.feed.tick()["card"]["email"]["status"] == "sent")
    seen = state(first)  # what the open page holds
    kept = row_of(outcomes(first)["rows"], signal_time, "signal_time")
    assert seen["card"]["time"] == signal_time and seen["log"][0]["email"]["status"] == "sent"
    assert kept["origin"] == "live" and kept["decided_at"] == first.source.clock.now == signal_time + 3
    shut_down(first)

    second = server(cursor=cursors[0] + candles_later)  # the signal is valid for two candles
    second.load()
    again = state(second)
    before, after = row_of(seen["log"], signal_time), row_of(again["log"], signal_time)
    assert before["side"] == after["side"] and before["entry"] == after["entry"]
    assert "email" in after and after["email"] is None  # an explicit null, not a missing key
    assert again["card"]["kind"] == "signal" and again["card"]["time"] == signal_time
    assert "email" in again["card"] and again["card"]["email"] is None
    assert all(row["email"] is None for row in again["log"])
    # The journal's row is the one the first run wrote: the page takes «... HH:MM-д зарласан» from it.
    row = row_of(outcomes(second)["rows"], signal_time, "signal_time")
    settled_later = ("outcome", "reference")
    assert {k: v for k, v in row.items() if k not in settled_later} == {
        k: v for k, v in kept.items() if k not in settled_later
    }
    assert row["email"]["status"] == "sent" and signal_mails(second) == []


@pytest.mark.parametrize("candles_later", [0, 1])
def test_a_signal_that_closed_while_the_server_was_down_is_a_replay_row_with_null(server, cursors, candles_later):
    """Also when the server is back three seconds after the close: a short restart is silent as well."""
    first = server()
    first.load()
    walk_to(first, cursors[1] - 1)
    shut_down(first)

    second = server(cursor=cursors[1] + candles_later)
    second.load()
    missed = opens_at(cursors[1] - 1)
    now = state(second)
    assert now["card"]["kind"] == "signal" and now["card"]["time"] == missed and now["card"]["email"] is None
    assert row_of(now["log"], missed)["email"] is None
    row = row_of(outcomes(second)["rows"], missed, "signal_time")
    assert row["origin"] == "replay" and row["email"]["status"] is None
    assert row["decided_at"] == second.source.clock.now  # when the replay decided it, not when it closed
    assert signal_mails(second) == []

    # The next signal is this run's own: an object. The ones before it stay null.
    walk_to(second, cursors[2])
    log = state(second)["log"]
    assert log[0]["time"] == opens_at(cursors[2] - 1) and isinstance(log[0]["email"], dict)
    assert all(row["email"] is None for row in log[1:])
    assert row_of(outcomes(second)["rows"], log[0]["time"], "signal_time")["origin"] == "live"


def test_a_replay_can_show_a_signal_the_journal_has_no_row_of(server, monkeypatch, cursors):
    """The replay starts in the middle of a run of signals and decides one that was a duplicate when it closed. The
    journal does not write it, so for this card the page can only say that it does not know."""
    first = server()
    first.load()
    walk_to(first, cursors[0])
    shut_down(first)

    monkeypatch.setattr(live, "REPLAY", 1)  # the replay begins right after the announced signal
    second = server(cursor=cursors[0] + 1)
    second.load()
    card = state(second)["card"]
    assert card["kind"] == "signal" and card["time"] == opens_at(cursors[0]) and card["email"] is None
    rows = outcomes(second)["rows"]
    assert [row for row in rows if row["signal_time"] == card["time"]] == []
    assert row_of(rows, opens_at(cursors[0] - 1), "signal_time")["origin"] == "live"  # the one the owner received


def test_a_replay_row_does_not_prove_that_nobody_was_told(server, cursors):
    """An earlier run announced the signal while it could not write its journal (locked, or it died too soon). After the
    restart the journal knows the signal only as a replay: «may or may not have been announced» (journal.py)."""
    first = server()
    first.load()
    walk_to(first, cursors[0] - 1)
    journal_done(first)

    def locked(*args: Any) -> None:
        raise sqlite3.OperationalError("database is locked")

    first.app.state.tracker.update = locked
    walk_to(first, cursors[0])
    wait_for(lambda: signal_mails(first))
    shut_down(first)
    assert len(signal_mails(first)) == 1  # the owner has it

    second = server(cursor=cursors[0])
    second.load()
    signal_time = opens_at(cursors[0] - 1)
    assert state(second)["card"]["time"] == signal_time and state(second)["card"]["email"] is None
    assert row_of(outcomes(second)["rows"], signal_time, "signal_time")["origin"] == "replay"


# --- a signal decided late ---------------------------------------------------------------------------------------


def test_after_a_pause_the_valid_signal_is_announced_as_late_and_the_expired_one_is_not_announced(server, cursors):
    s = server()
    s.load()
    walk_to(s, cursors[0])
    wait_for(lambda: len(signal_mails(s)) == 1)
    assert LATE_LINE not in signal_mails(s)[0] and ", 30 минут\n" in signal_mails(s)[0]

    close_candles(s, cursors[2] + 1 - cursors[0])  # asleep until a candle after the third signal
    expired, valid = opens_at(cursors[1] - 1), opens_at(cursors[2] - 1)
    now = state(s)
    assert now["now"] == valid + 15 * 60 + 3
    assert now["card"]["time"] == valid and isinstance(now["card"]["email"], dict)
    assert isinstance(row_of(now["log"], valid)["email"], dict) and row_of(now["log"], expired)["email"] is None
    rows = outcomes(s)["rows"]
    announced, late = row_of(rows, valid, "signal_time"), row_of(rows, expired, "signal_time")
    # What «Хоцорч зарласан» on the card is worked out from.
    assert announced["origin"] == "live" and announced["decided_at"] - announced["signal_time"] == 903
    assert late["origin"] == "late" and late["email"]["status"] is None

    # The mail of the late one says so in its second line, at the feed's own time; no mail of the expired one.
    wait_for(lambda: len(signal_mails(s)) == 2)
    lines = signal_mails(s)[1].split("\n")
    assert lines[1] == "Хоцорсон дохио: лаа 15 минутын өмнө хаагдсан, 14 минут үлдсэн."
    (until,) = [line for line in lines if line.startswith("Хүчинтэй:")]
    assert until.endswith(" хүртэл (UTC+8), илгээх үед 14 минут үлдсэн")


# --- a signal that repeats an open position ------------------------------------------------------------------------


def test_the_outcomes_rows_tell_which_announced_positions_of_the_side_are_still_open(server, cursors):
    """Part A's count, on the server's answer alone: announced, this feed, the same side, earlier, open now."""
    s = server()
    s.load()

    def open_before(signal_time: int) -> list[int]:
        body = outcomes(s)
        assert body["feed"] == {"source": "fake", "symbol": "XAUTEST", "timeframe": "M15"}
        card = row_of(body["rows"], signal_time, "signal_time")
        return sorted(
            row["signal_time"]
            for row in body["rows"]
            if (row["source"], row["source_symbol"]) == (body["feed"]["source"], body["feed"]["symbol"])
            and row["origin"] == "live"
            and row["side"] == card["side"]
            and row["signal_time"] < signal_time
            and row["outcome"]["state"] == "open"
        )

    times = [opens_at(cursor - 1) for cursor in cursors]
    walk_to(s, cursors[0])
    assert open_before(times[0]) == []
    replayed = [row for row in outcomes(s)["rows"] if row["origin"] == "replay" and row["outcome"]["state"] == "open"]
    assert replayed and all(row["side"] == "BUY" for row in replayed)  # open as well, and not counted
    walk_to(s, cursors[1])
    card = s.feed.tick()["card"]
    assert (card["time"], card["side"], card["run"] > 1) == (times[1], "BUY", True)
    assert open_before(times[1]) == times[:1]
    assert row_of(outcomes(s)["rows"], times[1], "signal_time")["outcome"]["state"] == "pending_entry"
    walk_to(s, cursors[2])
    assert open_before(times[2]) == times[:2]

    # An exit shows in the rows without a new signal: the count goes down.
    for _ in range(20):
        close_candles(s)
        if len(open_before(times[2])) < 2:
            break
    left = open_before(times[2])
    assert len(left) < 2 and set(left) < set(times[:2])
    closed = [row for row in outcomes(s)["rows"] if row["signal_time"] in times[:2] and row["signal_time"] not in left]
    assert closed and all(row["outcome"]["state"] in ("win", "loss", "breakeven") for row in closed)


def test_positions_announced_before_a_restart_still_count_after_it(server, cursors):
    first = server()
    first.load()
    walk_to(first, cursors[0])
    shut_down(first)
    second = server(cursor=cursors[1] - 1)
    second.load()
    walk_to(second, cursors[1])
    card = state(second)["card"]
    assert card["time"] == opens_at(cursors[1] - 1) and isinstance(card["email"], dict)
    earlier = row_of(outcomes(second)["rows"], opens_at(cursors[0] - 1), "signal_time")
    assert (earlier["origin"], earlier["side"], earlier["outcome"]["state"]) == ("live", card["side"], "open")
