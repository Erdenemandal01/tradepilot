"""Grade provenance (Phase 8): fixed when a signal is decided, kept in the journal, shown the same everywhere.

- journal schema 4: a backup first, one transaction, legacy rows B 'before_phase8', idempotent;
- a stored grade is never changed by a later digest or a second write;
- the live feed's card, log, alert, email, the journal row and /api/outcomes carry the same value;
- after a restart the replayed log shows the stored grade, not a new one;
- the grade never changes anything else (decisions with and without a digest are identical);
- the Gemini key (a sentinel) never appears in any answer of the web app.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from typing import Any

import pandas as pd
import pytest
from pydantic import SecretStr

from backend.app import journal as jr
from backend.app import live, notify
from backend.app.config import Settings
from backend.app.core.signal import BUY, SELL
from backend.app.live import LiveFeed
from backend.app.news import digest as dg
from backend.app.news.headlines import Headline
from backend.tests.test_journal import T0, STEP, decision, tracker
from backend.tests.test_journal_feeds import BINANCE, dump
from backend.tests.test_live import (  # noqa: F401 - no_exported_settings is a fixture
    PC_AHEAD,
    UP,
    FakeClock,
    FakeSource,
    World,
    make_settings,
    no_exported_settings,
    opens_at,
)
from backend.tests.test_shadow import V2_ONLY
from backend.tests.test_web import site  # noqa: F401 - the fixture

SENTINEL = "SENTINEL-gemini-key-0a1b2c3d4e5f"
GRADE_FIELDS = ("grade", "grade_reason", "digest_id", "graded_at", "outcome_at")  # outcome_at: the wall clock


# --- journal schema 4 ---------------------------------------------------------------------------


def v3_file(path) -> None:
    """A schema-3 file (shadow tables, meta, no grade columns) with one announced row."""
    with sqlite3.connect(path) as db:
        for sql in V2_ONLY:
            db.execute(sql)
        for sql, _ in jr._V3_STEPS:
            db.execute(sql)
        db.execute("INSERT INTO meta (key, value) VALUES ('shadow.E1.started_at', '1.0')")
        db.execute(
            "INSERT INTO signals (source, source_symbol, timeframe, id, rules_version, side, signal_time, decided_at, origin, "
            "entry, zone_low, zone_high, expires_at, sl, tp, sl_distance, tp_distance, atr, state, net_r) "
            "VALUES ('binance', 'XAUUSDT', 'M15', ?, 1, 'BUY', ?, ?, 'live', 100, 99.5, 100.5, ?, 97, 104, 3, 4, 2, 'win', 1.2)",
            (f"r1-BUY-{T0}", T0, T0 + 2, T0 + 1800),
        )
        db.execute("PRAGMA user_version = 3")


def test_a_schema_3_file_is_backed_up_then_its_rows_become_legacy_b(tmp_path):
    path = tmp_path / "signals.db"
    v3_file(path)
    original = dump(path)
    journal = jr.Journal(path, BINANCE)
    (row,) = journal.rows()
    assert (row["grade"], row["grade_reason"], row["digest_id"]) == ("B", "before_phase8", None)
    assert journal.backup is not None and journal.backup.name.startswith("signals.db.v3-backup-")
    assert dump(journal.backup) == original  # the untouched schema-3 file
    started = journal.grades_started_at()
    assert started is not None
    journal.close()
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == jr.SCHEMA_VERSION
        assert db.execute("SELECT value FROM meta WHERE key = 'shadow.E1.started_at'").fetchone()[0] == "1.0"  # kept


def test_the_migration_run_twice_changes_nothing_the_second_time(tmp_path):
    path = tmp_path / "signals.db"
    v3_file(path)
    first = jr.Journal(path, BINANCE)
    first.rows()
    started = first.grades_started_at()
    first.close()
    after = dump(path)
    again = jr.Journal(path, BINANCE)
    again.rows()
    assert again.backup is None and again.grades_started_at() == started
    again.close()
    assert dump(path) == after
    assert len([p for p in tmp_path.iterdir() if "-backup-" in p.name]) == 1
    with sqlite3.connect(path) as db:
        assert jr.migrate(db, path, BINANCE) is None


def test_a_failed_schema_4_step_leaves_the_schema_3_file_as_it_was(tmp_path, monkeypatch):
    path = tmp_path / "signals.db"
    v3_file(path)
    original = dump(path)
    real = jr._transaction

    def broken(db, steps):
        real(db, steps[:-1] + [("SELECT no_such_column FROM signals", ())] + steps[-1:])

    monkeypatch.setattr(jr, "_transaction", broken)
    with pytest.raises(sqlite3.OperationalError):
        jr.Journal(path, BINANCE).rows()
    assert dump(path) == original
    with sqlite3.connect(path) as db:
        columns = {r[1] for r in db.execute("PRAGMA table_info(signals)")}
        assert "grade" not in columns


def test_a_new_file_starts_at_schema_4_with_the_grading_start_written(tmp_path):
    journal = jr.Journal(tmp_path / "new.db", BINANCE)
    assert journal.rows() == [] and journal.grades_started_at() is not None and journal.backup is None
    journal.close()


# --- a stored grade never changes ----------------------------------------------------------------


def graded(letter: str, reason: str, ident: str | None = "dg-1", at: float = T0 + 2) -> dict[str, Any]:
    return {"grade": letter, "reason": reason, "digest_id": ident, "graded_at": at}


def test_a_later_digest_or_a_second_write_never_regrades_a_row(tmp_path):
    t = tracker(tmp_path)
    d = decision(BUY, T0 + STEP)
    frame = pd.DataFrame(columns=["time", "open", "high", "low", "close", "volume", "closed"])
    t.update(frame, [(d, jr.ORIGIN_LIVE, graded("A", "agrees"))], now=T0 + STEP + 2)
    t.update(frame, [(d, jr.ORIGIN_LIVE, graded("C", "against", "dg-2"))], now=T0 + STEP + 900)
    t.update(frame, [(d, jr.ORIGIN_REPLAY)], now=T0 + STEP + 9000)
    (row,) = t.journal.rows()
    assert (row["grade"], row["grade_reason"], row["digest_id"]) == ("A", "agrees", "dg-1")
    t.journal.close()
    reopened = tracker(tmp_path)  # a restart keeps it
    assert reopened.journal.grades([row["id"]]) == {row["id"]: graded("A", "agrees")}
    api = jr.api_row(reopened.journal.rows()[0])
    assert (api["grade"], api["grade_reason"], api["digest_id"], api["graded_at"]) == ("A", "agrees", "dg-1", T0 + 2)


def test_a_row_without_a_grade_from_its_caller_is_graded_by_the_trackers_grader(tmp_path):
    calls = []

    def grader(side, at):
        calls.append((side, at))
        return dg.GradeInfo("C", "against", "dg-x", at)

    t = tracker(tmp_path, grader=grader)
    frame = pd.DataFrame(columns=["time", "open", "high", "low", "close", "volume", "closed"])
    t.update(frame, [(decision(SELL, T0 + STEP), jr.ORIGIN_LATE), (decision(BUY, T0 + 9 * STEP), jr.ORIGIN_REPLAY)], now=T0 + 50 * STEP)
    late, replayed = t.journal.rows()
    assert calls == [("SELL", T0 + 50 * STEP), ("BUY", T0 + 9 * STEP)]  # late: when decided; replay: its close
    assert (late["grade"], late["digest_id"]) == ("C", "dg-x") and replayed["graded_at"] == T0 + 9 * STEP


def test_by_grade_counts_announced_graded_rows_and_leaves_legacy_out(tmp_path):
    path = tmp_path / "signals.db"
    v3_file(path)
    journal = jr.Journal(path, BINANCE)
    rows = []
    for i, (letter, reason) in enumerate([("A", "agrees"), ("C", "against"), ("B", "neutral"), ("B", "expired")]):
        at = T0 + (i + 3) * STEP
        rows.append({
            "id": jr.signal_id(1, BUY, at), "rules_version": 1, "side": BUY, "signal_time": at, "decided_at": at + 2,
            "origin": jr.ORIGIN_LIVE, "entry": 100, "zone_low": 99.5, "zone_high": 100.5, "expires_at": at + 1800,
            "sl": 97, "tp": 104, "sl_distance": 3, "tp_distance": 4, "atr": 2,
            "grade": letter, "grade_reason": reason, "digest_id": "dg", "graded_at": at + 2,
        })  # fmt: skip
    replayed = {**rows[0], "id": jr.signal_id(1, SELL, T0 + 20 * STEP), "side": SELL, "signal_time": T0 + 20 * STEP,
                "origin": jr.ORIGIN_REPLAY}  # fmt: skip
    journal.record([*rows, replayed])
    body = jr.by_grade(journal, T0 + 100 * STEP, 8, 0.30)
    assert body["graded_signals"] == 4 and body["legacy_signals"] == 1  # the schema-3 row
    assert {g: body["grades"][g]["stats"]["total"] for g in "ABC"} == {"A": 1, "B": 2, "C": 1}
    assert body["grades"]["B"]["reasons"] == {"neutral": 1, "expired": 1}
    assert "after grading started" in body["note"] and body["grades_started_at"] is not None
    journal.close()


# --- the live feed --------------------------------------------------------------------------------


@dataclass
class FakeDigest:
    """Stands in for DigestService: one bias for every decision, every call recorded."""

    bias: str | None  # None: no digest (B no_digest)
    calls: list | None = None

    def grade_at(self, side: str, at: float) -> dg.GradeInfo:
        if self.calls is not None:
            self.calls.append((side, at))
        from backend.app.core import grade as gr

        view = None if self.bias is None else gr.DigestView("dg-test", gr.READY, self.bias, at - 60, at + 3600)
        letter, reason = gr.grade(side, view, at)
        return dg.GradeInfo(letter, reason, None if view is None else "dg-test", at)

    def summary(self, now: float | None = None) -> dict[str, Any]:
        return {"status": "ready", "slot": None, "gold_bias": self.bias, "generated_at": None, "expires_at": None,
                "error_reason": None, "id": "dg-test"}  # fmt: skip


def world(tmp_path, monkeypatch, digest: Any, *, cursor: int = 1400, notifier=None, name: str = "signals.db"):
    monkeypatch.setattr(live, "REPLAY", 60)
    clock = FakeClock(opens_at(cursor - 1) + 3)
    pc = FakeClock(clock.now + PC_AHEAD)
    timer = FakeClock(5000.0)
    source = FakeSource(UP, cursor, clock)
    t = jr.Tracker(jr.Journal(tmp_path / name), source, cost_usd=0.30, sleep=lambda s: None)
    notifier = notifier or notify.MemoryNotifier()
    feed = LiveFeed(
        source, make_settings(history_candles=1300), notifier, clock=pc, timer=timer, closed_hours=lambda t: False,
        journal=t, digest=digest,
    )  # fmt: skip
    return World(feed, source, clock, pc, timer, notifier), t


def test_the_card_log_alert_email_journal_and_outcomes_carry_the_same_stored_grade(tmp_path, monkeypatch):
    calls: list = []
    w, t = world(tmp_path, monkeypatch, FakeDigest("bullish", calls))
    w.poll()
    snap = w.until_signal()
    card, row = snap["card"], snap["log"][0]
    assert row["side"] == BUY  # the UP candles give BUY signals
    assert (card["grade"], card["grade_reason"], card["digest_id"]) == ("A", "agrees", "dg-test")
    assert (row["grade"], row["grade_reason"]) == ("A", "agrees")
    assert "A зэрэглэл" in snap["alerts"][0]["text"]
    (subject, body), = [m for m in w.notifier.sent if "зэрэглэл" in m[0]]
    assert " · A зэрэглэл · " in subject and "Зэрэглэл A: AI мэдээний чиглэл сигналтай нийцсэн." in body
    stored = [r for r in t.journal.rows() if r["origin"] == jr.ORIGIN_LIVE][-1]
    assert (stored["grade"], stored["grade_reason"], stored["digest_id"]) == ("A", "agrees", "dg-test")
    assert stored["graded_at"] == calls[-1][1]  # graded once, at the moment it was decided
    outcome = [r for r in jr.outcomes(t.journal, "all", "all", w.clock.now, 8, 0.30)["rows"] if r["origin"] == "live"][0]
    assert (outcome["grade"], outcome["grade_reason"]) == ("A", "agrees")
    w.feed.close()


def test_after_a_restart_the_log_shows_the_stored_grade_not_a_new_one(tmp_path, monkeypatch):
    w, t = world(tmp_path, monkeypatch, FakeDigest("bullish"))
    w.poll()
    snap = w.until_signal()
    at = snap["log"][0]["time"]
    cursor = w.source.cursor
    w.feed.close()
    t.journal.close()
    # The same journal, a new server, and a digest that now says the opposite.
    again, t2 = world(tmp_path, monkeypatch, FakeDigest("bearish"), cursor=cursor + 1)
    again.poll()
    replayed = next(r for r in again.feed.snapshot()["log"] if r["time"] == at)
    assert (replayed["grade"], replayed["grade_reason"]) == ("A", "agrees")
    stored = next(r for r in t2.journal.rows() if r["signal_time"] == at)
    assert (stored["grade"], stored["origin"]) == ("A", jr.ORIGIN_LIVE)
    again.feed.close()


def test_a_grade_that_fails_is_b_error_and_never_costs_the_signal(tmp_path, monkeypatch):
    class Broken:
        def grade_at(self, side, at):
            raise RuntimeError("digest store gone")

        def summary(self, now=None):
            raise RuntimeError("digest store gone")

    w, _ = world(tmp_path, monkeypatch, Broken())
    w.poll()
    snap = w.until_signal()
    assert (snap["card"]["grade"], snap["card"]["grade_reason"]) == ("B", "error")
    assert snap["rules"]["digest"] == "error" and len(w.signal_emails()) == 1
    w.feed.close()


def essentials(snap: dict[str, Any]) -> list[dict[str, Any]]:
    return [{k: v for k, v in row.items() if k not in ("grade", "grade_reason", "digest_id")} for row in snap["log"]]


@pytest.mark.parametrize("bias", ["bullish", "bearish", "neutral", None])
def test_the_grade_never_changes_a_decision_a_level_or_a_filter(tmp_path, monkeypatch, bias):
    plain, _ = world(tmp_path / "plain", monkeypatch, None)
    graded_world, _ = world(tmp_path / "graded", monkeypatch, FakeDigest(bias))
    for w in (plain, graded_world):
        w.poll()
        for _ in range(3):
            w.until_signal()
    assert plain.feed._decisions == graded_world.feed._decisions  # side, levels, validity, blocked, news, run
    assert essentials(plain.feed.snapshot()) == essentials(graded_world.feed.snapshot())
    assert plain.feed.snapshot()["card"]["kind"] == graded_world.feed.snapshot()["card"]["kind"]
    strip = lambda rows: [{k: v for k, v in r.items() if k not in GRADE_FIELDS} for r in rows]  # noqa: E731
    assert strip(plain.feed._journal.journal.rows()) == strip(graded_world.feed._journal.journal.rows())
    for w in (plain, graded_world):
        w.feed.close()


# --- the web app ------------------------------------------------------------------------------------


def digest_site(site, tmp_path, **values):
    return site(
        digest_enabled=True,
        gemini_api_key=SENTINEL,
        digest_path=str(tmp_path / "digests.db"),
        headlines_path=str(tmp_path / "headlines.db"),
        **values,
    )


def test_settings_keep_the_key_secret():
    settings = Settings(_env_file=None, gemini_api_key=SENTINEL)
    assert isinstance(settings.gemini_api_key, SecretStr)
    assert SENTINEL not in repr(settings) and SENTINEL not in str(settings.model_dump())


def test_api_news_has_the_digest_block_and_the_key_never_appears_anywhere(site, tmp_path):
    s = digest_site(site, tmp_path)
    s.load()
    service: dg.DigestService = s.app.state.digest
    assert service.active  # enabled, a key: the thread would run (this site starts none)
    member = s.member()
    block = member.get("/api/news").json()["digest"]
    assert block["status"] == "stale" and block["error_reason"] == "not_generated_yet" and block["model"] == dg.DEFAULT_MODEL
    # One real slot, made with the fake provider (no request to Google).
    now = time.time()
    slot = dg.slot_of(now)
    service.headlines.add([Headline("fed", "g", "FOMC statement", "https://www.federalreserve.gov/a.htm", slot - 600)], slot - 300)
    service.provider = dg.FakeDigestProvider({
        "gold_bias": "bearish", "summary_mn": "Хүүгийн төлөв алтанд дарамт үзүүлж байна.",
        "reasons": ["ХНС хатуу байр суурьтай."], "risks": [], "source_ids": ["H1"],
    })  # fmt: skip
    service.make(slot, now)
    block = member.get("/api/news").json()["digest"]
    assert (block["status"], block["gold_bias"], block["slot"]) == ("ready", "bearish", slot)
    assert block["sources"][0]["link"] == "https://www.federalreserve.gov/a.htm"
    assert block["headlines"]["sources"][0]["name"] == "fed"
    state = member.get("/api/state").json()
    assert state["digest"]["status"] == "ready" and state["rules"]["digest"] == "ready"
    answers = [member.get(path).text for path in ("/", "/api/news", "/api/state", "/api/stats", "/api/outcomes", "/api/signals")]
    answers.append(s.visitor().get("/api/health").text)
    assert all(SENTINEL not in text for text in answers)


def threads_started(site, monkeypatch, tmp_path, **values):
    """A site whose lifespan starts the digest threads (run_digest=True); no request leaves the process:
    the feed GET and the Gemini POST are both replaced by counters."""
    from backend.app import main
    from backend.app.news import headlines as hl

    calls: dict[str, list[str]] = {"rss": [], "gemini": []}

    def feed_get(url, domain, timeout=hl.TIMEOUT, max_bytes=hl.MAX_BYTES):
        calls["rss"].append(url)
        return b'<?xml version="1.0"?><rss version="2.0"><channel><title>t</title></channel></rss>'

    def gemini_post(url, headers, body, timeout):
        calls["gemini"].append(url)
        return 503, b""

    monkeypatch.setattr(hl, "fetch_bytes", feed_get)
    monkeypatch.setattr(dg, "post_json", gemini_post)
    real = main.create_app
    monkeypatch.setattr(main, "create_app", lambda *a, **k: real(*a, run_digest=True, **k))
    return site(digest_enabled=True, digest_path=str(tmp_path / "digests.db"), headlines_path=str(tmp_path / "headlines.db"),
                **values), calls  # fmt: skip


def digest_threads() -> list[str]:
    import threading

    return sorted(t.name for t in threading.enumerate() if t.name in ("headlines", "digest"))


@pytest.mark.parametrize("key", ["", "   "])
def test_switched_on_without_a_key_no_thread_no_request_and_no_file(site, monkeypatch, tmp_path, key):
    s, calls = threads_started(site, monkeypatch, tmp_path, gemini_api_key=key)
    member = s.member()
    with member:  # the lifespan runs: this is where the threads would start
        time.sleep(0.3)
        assert digest_threads() == []
        block = member.get("/api/news").json()["digest"]
        assert (block["status"], block["error_reason"]) == ("disabled", "no_key") and "headlines" not in block
        member.get("/api/state")
    assert calls == {"rss": [], "gemini": []}
    assert not (tmp_path / "digests.db").exists() and not (tmp_path / "headlines.db").exists()


def test_switched_on_with_a_key_both_threads_start(site, monkeypatch, tmp_path):
    s, calls = threads_started(site, monkeypatch, tmp_path, gemini_api_key=SENTINEL)
    member = s.member()
    with member:
        deadline = time.monotonic() + 5
        while not calls["rss"] and time.monotonic() < deadline:
            time.sleep(0.05)
        assert digest_threads() == ["digest", "headlines"]
        assert calls["rss"]  # the fake feed was asked (nothing left the process)
        assert member.get("/api/news").json()["digest"]["headlines"]["sources"][0]["name"] == "fed"
    assert (tmp_path / "headlines.db").exists()


def test_the_digest_input_gets_the_calendar_events_of_its_whole_72_hours(site, tmp_path):
    from backend.app.core import newswindow as nw
    from backend.app.news.base import CalendarEvent
    from backend.app.news.fake import FakeCalendar

    s = digest_site(site, tmp_path)
    now = s.clock.now
    hours = (2, 12, 23, 25, 30, 48, 70, 80)

    def ev(ident: str, at: float) -> CalendarEvent:
        return CalendarEvent(id=ident, provider="fake", name="CPI m/m", currency="USD", impact=nw.HIGH, scheduled_at=int(at),
                             time_precision=nw.EXACT, status=nw.SCHEDULED, actual=0.3)  # fmt: skip

    calendar = s.app.state.calendar
    clock = [now - 60 * 3600]
    calendar.provider, calendar.provider_name, calendar._clock = FakeCalendar([ev(f"ev{h}", now - h * 3600) for h in hours]), "fake", lambda: clock[0]
    calendar.refresh()  # an earlier fetch, while the older events were inside the coverage
    clock[0] = now
    calendar.refresh()
    events = s.app.state.digest.calendar_events()  # exactly what main.py hands the digest
    data = dg.build_input(dg.slot_of(now), [], events)
    released = sorted(int(i.id.split("ev")[1]) for i in data.items if i.kind == "released")
    assert released == [2, 12, 23, 25, 30, 48, 70]  # 80 h is past the 72 h look-back (and past the 3 days kept)


def test_with_the_digest_off_nothing_is_opened(site, tmp_path):
    s = site(digest_path=str(tmp_path / "digests.db"), headlines_path=str(tmp_path / "headlines.db"))
    s.load()
    member = s.member()
    assert member.get("/api/news").json()["digest"]["status"] == "disabled"
    assert not (tmp_path / "digests.db").exists() and not (tmp_path / "headlines.db").exists()
    assert json.dumps(member.get("/api/state").json()["digest"]).count("disabled") == 1
