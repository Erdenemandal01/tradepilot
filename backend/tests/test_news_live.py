"""The news window in the live feed and on the site (Phase 5).

Enforce mode: a signal inside a window gives no card, no browser
notification, no email and no journal row as sent. Shadow mode: it is sent
exactly as before and recorded. A late dispatch is checked at its own moment.
The restart replay keeps what the live filter did and never uses a revision
observed later. The calendar key never reaches a page, an answer or a log.
"""

from __future__ import annotations

import io
import json
import logging
from email.message import Message
from pathlib import Path
from typing import Any
from urllib.error import HTTPError

import pytest
from pydantic import SecretStr

from backend.app import journal as jr
from backend.app import live, notify
from backend.app.core import filters as fl
from backend.app.core import newswindow as nw
from backend.app.datasource import http
from backend.app.live import LiveFeed
from backend.app.news.audit import NewsAudit
from backend.app.news.base import CalendarError, CalendarEvent
from backend.app.news.calendar import CalendarService
from backend.app.news.fake import FakeCalendar
from backend.app.news.filter import NewsFilter
from backend.tests.test_live import (  # noqa: F401 - no_exported_settings is a fixture
    PC_AHEAD,
    UP,
    FakeClock,
    FakeSource,
    World,
    make_settings,
    newest_signal,
    no_exported_settings,
    opens_at,
)
from backend.tests.test_web import site  # noqa: F401 - a fixture

SENTINEL = "SENTINEL-calendar-key-7f3a:9b2c"
START_CURSOR = 1400


def build(tmp_path: Path, monkeypatch, *, mode: str = nw.OFF, policy: str = nw.ALLOW, events=(), name: str = "w",
          notifier: notify.Notifier | None = None, cursor: int = START_CURSOR, calendar_at: float | None = None,
          provider: FakeCalendar | None = None, refresh: bool = True):  # fmt: skip
    """A feed with journal, calendar (fake provider) and audit log, all in tmp_path / name."""
    monkeypatch.setattr(live, "REPLAY", 60)
    folder = tmp_path / name
    folder.mkdir(exist_ok=True)
    clock = FakeClock(opens_at(cursor - 1) + 3)
    pc = FakeClock(clock.now + PC_AHEAD)
    timer = FakeClock(5000.0)
    source = FakeSource(UP, cursor, clock)
    provider = provider if provider is not None else FakeCalendar(list(events))
    calendar_clock = clock if calendar_at is None else FakeClock(calendar_at)
    calendar = CalendarService(
        provider, cache_path=folder / "calendar_cache.json", refresh_seconds=6 * 3600, max_requests_per_day=12,
        clock=calendar_clock,
    )  # fmt: skip
    if refresh:
        calendar.refresh()
    if calendar_at is not None:
        calendar._clock = clock  # observed at calendar_at; from now on it runs with the source
    audit = NewsAudit(folder / "news.db", (source.name, source.symbol, "M15"))
    tracker = jr.Tracker(jr.Journal(folder / "signals.db"), source, cost_usd=0.30, sleep=lambda s: None)
    notifier = notify.MemoryNotifier() if notifier is None else notifier
    feed = LiveFeed(
        source, make_settings(history_candles=1300), notifier, clock=pc, timer=timer, closed_hours=lambda t: False,
        journal=tracker, news=NewsFilter(calendar, mode, policy, audit),
    )  # fmt: skip
    world = World(feed, source, clock, pc, timer, notifier)
    world.tracker, world.audit, world.calendar = tracker, audit, calendar
    return world


@pytest.fixture
def baseline(tmp_path, monkeypatch):
    """Where the first live signal comes without any news filter: (cursor, signal time, subject)."""
    world = build(tmp_path, monkeypatch, name="baseline")
    world.poll()
    snap = world.until_signal()
    (subject, _), = world.signal_emails()
    world.feed.close()
    return world.source.cursor, int(snap["card"]["time"]), subject


def window_over(at: int, minutes: int = 10, **changes: Any) -> CalendarEvent:
    """A high-impact USD event ``minutes`` after ``at``: ``at`` is inside its window."""
    values = dict(
        id="NFP-1", provider="fake", name="Nonfarm Payrolls", currency="USD", impact=nw.HIGH,
        scheduled_at=at + minutes * 60, time_precision=nw.EXACT, status=nw.SCHEDULED,
    )  # fmt: skip
    values.update(changes)
    return CalendarEvent(**values)


def live_rows(world) -> list[dict[str, Any]]:
    return [row for row in world.tracker.journal.rows() if row["origin"] == jr.ORIGIN_LIVE]


# --- enforce and shadow ---------------------------------------------------------------------------


def test_enforce_blocks_without_card_push_email_or_journal_row(tmp_path, monkeypatch, baseline):
    cursor, at, _ = baseline
    world = build(tmp_path, monkeypatch, mode=nw.ENFORCE, events=[window_over(at)])
    world.poll()
    world.walk_to(cursor)
    snap = world.feed.snapshot()
    assert world.signal_emails() == []  # no email
    assert all(row["time"] != at for row in snap["log"])  # no signal row, so no browser notification
    assert snap["card"]["kind"] == "blocked" and snap["card"]["code"] == fl.NEWS_WINDOW
    assert snap["card"]["news"]["event_id"] == "NFP-1" and snap["card"]["news"]["action"] == "blocked"
    assert all(row["signal_time"] != at for row in world.tracker.journal.rows())  # no journal row at all
    assert snap["alerts"][0]["code"] == "news_blocked" and "Nonfarm Payrolls" in snap["alerts"][0]["text"]
    (row,) = [r for r in world.audit.recent() if r["signal_time"] == at]
    assert (row["mode"], row["action"], row["code"], row["event_id"], row["revision"]) == ("enforce", "blocked", "NEWS_WINDOW", "NFP-1", 1)
    assert row["decided_at"] == at and row["dispatched_at"] == pytest.approx(at + 3, abs=1)
    assert (row["checked"], row["origin"], row["announced"]) == ("decision", "live", False)
    assert snap["rules"]["filters_off"] == [] and snap["rules"]["news_filter"] == "enforce"
    assert snap["news"]["active_window"]["events"][0]["id"] == "NFP-1"
    world.feed.close()


def test_shadow_records_but_sends_exactly_as_before(tmp_path, monkeypatch, baseline):
    cursor, at, subject = baseline
    world = build(tmp_path, monkeypatch, mode=nw.SHADOW, events=[window_over(at)])
    world.poll()
    world.walk_to(cursor)
    snap = world.feed.snapshot()
    (mail,) = world.signal_emails()
    assert mail[0] == subject  # the same signal, the same subject
    assert "мэдээний цонхонд байна (Nonfarm Payrolls); shadow горим тул хаагаагүй" in mail[1]
    assert "Мэдээний шүүлтүүр: shadow горим" in mail[1] and "Календарь: бэлэн" in mail[1]
    assert snap["card"]["kind"] == "signal" and snap["card"]["time"] == at
    assert snap["card"]["news"]["action"] == "would_block" and snap["card"]["news"]["revision"] == 1
    assert [row["signal_time"] for row in live_rows(world)] == [at]
    (row,) = [r for r in world.audit.recent() if r["signal_time"] == at]
    assert (row["mode"], row["action"], row["announced"], row["event_id"]) == ("shadow", "would_block", True, "NFP-1")
    assert "news_shadow" in [a["code"] for a in snap["alerts"]]
    assert snap["rules"]["filters_off"] == ["NEWS_WINDOW"]
    world.feed.close()


def test_events_that_open_no_window_change_nothing_even_in_enforce(tmp_path, monkeypatch, baseline):
    cursor, at, subject = baseline
    quiet = [
        window_over(at, impact=nw.MEDIUM), window_over(at, id="EUR", currency="EUR"),
        window_over(at, id="PP", status=nw.POSTPONED), window_over(at, id="CX", status=nw.CANCELLED),
        window_over(at, id="EST", time_precision=nw.ESTIMATED), window_over(at, minutes=31, id="FAR"),
    ]  # fmt: skip
    world = build(tmp_path, monkeypatch, mode=nw.ENFORCE, events=quiet)
    world.poll()
    world.walk_to(cursor)
    assert [m[0] for m in world.signal_emails()] == [subject]
    assert world.audit.recent() == []
    world.feed.close()


def test_a_late_dispatch_is_checked_at_the_moment_it_is_decided(tmp_path, monkeypatch, baseline):
    cursor, at, subject = baseline
    # The event's window opens 5 minutes after the candle closes; the feed decides it 10 minutes late.
    event = window_over(at, minutes=35)

    def late_world(mode: str, name: str) -> World:
        world = build(tmp_path, monkeypatch, mode=mode, events=[event], name=name)
        world.poll()
        world.walk_to(cursor - 1)
        world.source.cursor = cursor
        world.pass_seconds(at + 600 - world.clock.now)
        world.poll()
        return world

    plain = late_world(nw.OFF, "late-off")
    assert [m[0] for m in plain.signal_emails()] == [subject]  # without the filter it is still announced
    plain.feed.close()
    world = late_world(nw.ENFORCE, "late-enforce")
    assert world.signal_emails() == []
    (row,) = world.audit.recent()
    assert (row["signal_time"], row["checked"], row["action"]) == (at, "dispatch", "blocked")
    assert row["dispatched_at"] == pytest.approx(at + 600, abs=1)
    world.feed.close()


@pytest.mark.parametrize("mode", [nw.ENFORCE, nw.SHADOW])
def test_a_catch_up_after_an_outage_checks_the_dispatch_moment_only_for_candles_announced_now(
    tmp_path, monkeypatch, baseline, mode
):
    cursor, at, subject = baseline
    # The feed is silent for about four hours and comes back 5 s after an M15 close while a window is
    # open; the signal that closed four hours earlier was in no window at its close.
    later = cursor + 16
    dispatch = opens_at(later - 1) + 5
    event = window_over(dispatch)
    assert at < event.scheduled_at - 30 * 60 - 3 * 3600  # hours before the window opens
    world = build(tmp_path, monkeypatch, mode=mode, events=[event], name=f"outage-{mode}")
    world.poll()
    world.walk_to(cursor - 1)
    world.source.cursor = later
    world.pass_seconds(dispatch - world.clock.now)
    world.poll()
    rows = [r for r in world.tracker.journal.rows() if r["signal_time"] == at]
    assert [r["origin"] for r in rows] == [jr.ORIGIN_LATE]  # journaled as late, not blocked
    assert all(r["signal_time"] != at for r in world.audit.recent())  # the filter never touched it
    logged = [row for row in world.feed.snapshot()["log"] if row["time"] == at]
    assert logged and not logged[0].get("news")
    world.feed.close()


@pytest.mark.parametrize("policy, sent", [(nw.HOLD, False), (nw.ALLOW, True)])
def test_enforce_with_the_calendar_unavailable_follows_the_policy(tmp_path, monkeypatch, baseline, policy, sent):
    cursor, at, subject = baseline
    provider = FakeCalendar()
    provider.fail(CalendarError("down", kind="network"))
    world = build(tmp_path, monkeypatch, mode=nw.ENFORCE, policy=policy, provider=provider)
    assert world.calendar.status() == "error"
    world.poll()
    world.walk_to(cursor)
    snap = world.feed.snapshot()
    assert snap["news"]["unavailable"] is True and snap["rules"]["calendar"] == "error"
    if sent:
        (mail,) = world.signal_emails()
        assert mail[0] == subject and "мэдээний календарь бэлэн биш байсан; allow бодлогоор илгээв" in mail[1]
        assert snap["card"]["news"]["action"] == "unavailable_allowed"
        assert "news_unavailable" in [a["code"] for a in snap["alerts"]]
        assert [r["signal_time"] for r in live_rows(world)] == [at]
    else:
        assert world.signal_emails() == [] and live_rows(world) == []
        assert snap["card"]["kind"] == "blocked" and snap["card"]["code"] == fl.NEWS_UNAVAILABLE
        assert snap["alerts"][0]["code"] == "news_held"
    rows = [r for r in world.audit.recent() if r["signal_time"] == at]
    assert rows and rows[0]["action"] == ("unavailable_allowed" if sent else "held")
    world.feed.close()


def test_shadow_mode_never_holds_whatever_the_calendar_state(tmp_path, monkeypatch, baseline):
    cursor, at, subject = baseline
    provider = FakeCalendar()
    provider.fail(CalendarError("down", kind="network"))
    world = build(tmp_path, monkeypatch, mode=nw.SHADOW, policy=nw.HOLD, provider=provider)
    world.poll()
    world.walk_to(cursor)
    assert [m[0] for m in world.signal_emails()] == [subject] and world.audit.recent() == []
    world.feed.close()


# --- the restart ------------------------------------------------------------------------------------


def test_a_restart_never_turns_a_blocked_signal_into_a_sent_one(tmp_path, monkeypatch, baseline):
    cursor, at, _ = baseline
    first = build(tmp_path, monkeypatch, mode=nw.ENFORCE, events=[window_over(at)], name="run")
    first.poll()
    first.walk_to(cursor)
    first.feed.close()
    # The server restarts two candles later, now in shadow mode, with the same audit log and journal.
    again = build(tmp_path, monkeypatch, mode=nw.SHADOW, events=[window_over(at)], name="run", cursor=cursor + 2)
    again.poll()
    snap = again.feed.snapshot()
    assert all(row["time"] != at for row in snap["log"])
    assert all(row["signal_time"] != at for row in again.tracker.journal.rows())
    assert again.signal_emails() == []
    again.feed.close()


def test_a_restart_replay_does_not_use_a_revision_observed_later(tmp_path, monkeypatch, baseline):
    cursor, at, _ = baseline
    # The calendar learnt of the event an hour after the candle closed; the server starts later still.
    world = build(
        tmp_path, monkeypatch, mode=nw.ENFORCE, events=[window_over(at)], cursor=cursor + 8, calendar_at=at + 3600
    )
    world.poll()
    snap = world.feed.snapshot()
    assert at in [row["time"] for row in snap["log"]]  # replayed as sent: the window was not known then
    assert [r["signal_time"] for r in world.tracker.journal.rows() if r["signal_time"] == at] == [at]
    assert world.signal_emails() == [] and world.audit.recent() == []  # a replay is never announced or audited
    world.feed.close()


def test_a_restart_replay_applies_windows_that_were_known_at_the_time(tmp_path, monkeypatch, baseline):
    cursor, at, _ = baseline
    world = build(
        tmp_path, monkeypatch, mode=nw.ENFORCE, events=[window_over(at)], cursor=cursor + 8, calendar_at=at - 3600
    )
    world.poll()
    assert at not in [row["time"] for row in world.feed.snapshot()["log"]]
    world.feed.close()


# --- the site ----------------------------------------------------------------------------------------


def test_news_needs_login(site):  # noqa: F811
    made = site()
    response = made.visitor().get("/api/news")
    assert response.status_code == 401 and response.json() == {"detail": "login required"}


def test_api_news_shape_with_a_csv_calendar(site, tmp_path):  # noqa: F811
    path = tmp_path / "calendar.csv"
    made = site(calendar_provider="csv", calendar_csv_path=str(path))
    clock_now = made.feed.now()
    soon = int(clock_now) + 20 * 60
    stamp = __import__("time").strftime("%Y-%m-%dT%H:%M:%SZ", __import__("time").gmtime(soon))
    path.write_text(
        "id,name,currency,impact,scheduled_at,status,source_url\n"
        f"TEST-1,TEST event (not real),USD,high,{stamp},scheduled,https://www.bls.gov/schedule/\n",
        encoding="utf-8",
    )
    calendar = made.app.state.calendar
    calendar._clock = made.feed.now  # the test site's clock
    calendar.refresh()
    member = made.member()
    news = member.get("/api/news").json()
    block = news["calendar"]
    assert set(block) >= {
        "status", "provider", "filter_mode", "fetched_at", "last_success_at", "age_seconds", "coverage", "error",
        "next_event", "active_window", "events", "empty", "unavailable_policy",
    }  # fmt: skip
    assert (block["status"], block["provider"], block["filter_mode"], block["empty"]) == ("ready", "csv", "shadow", False)
    (event,) = block["events"]
    assert set(event) >= {
        "id", "provider", "name", "currency", "impact", "scheduled_at", "time_precision", "status", "actual",
        "forecast", "previous", "source_url", "observed_at", "revision",
    }  # fmt: skip
    assert (event["id"], event["scheduled_at"], event["revision"]) == ("TEST-1", soon, 1)
    assert block["next_event"]["id"] == "TEST-1" and block["active_window"]["events"][0]["id"] == "TEST-1"
    assert news["digest"]["status"] == "disabled" and news["digest"]["error_reason"] == "off"  # the default
    state = member.get("/api/state").json()
    assert state["news"]["calendar"] == "ready" and state["rules"]["filters_off"] == ["NEWS_WINDOW"]


def test_the_key_never_reaches_a_page_an_answer_or_a_log(site, monkeypatch, caplog):  # noqa: F811
    def urlopen(request, timeout):
        raise HTTPError(request.full_url, 401, "Unauthorized", Message(), io.BytesIO(f"bad {SENTINEL}".encode()))

    monkeypatch.setattr(http, "urlopen", urlopen)
    caplog.set_level(logging.DEBUG)
    made = site(calendar_provider="tradingeconomics", calendar_api_key=SENTINEL, news_filter_mode="enforce")
    assert made.app.state.calendar.refresh() is False
    member = made.member()
    texts = [
        member.get("/api/news").text,
        member.get("/api/state").text,
        member.get("/").text,
        member.get("/static/app.js").text,
        caplog.text,
        repr(made.app.state.calendar.provider),
        json.dumps(made.app.state.calendar.block()),
    ]
    page = Path(__file__).resolve().parents[2] / "frontend"
    texts += [(page / "index.html").read_text(encoding="utf-8"), (page / "static" / "app.js").read_text(encoding="utf-8")]
    for text in texts:
        assert SENTINEL not in text and "9b2c" not in text
    news = member.get("/api/news").json()["calendar"]
    assert news["status"] == "error" and news["error"]["kind"] == "unauthorized"
    assert news["filter_mode"] == "enforce" and news["unavailable"] is True


def test_settings_show_no_key_and_refuse_unknown_modes():
    from backend.app.config import Settings

    settings = Settings(_env_file=None, calendar_api_key=SENTINEL)
    assert SENTINEL not in repr(settings) and SENTINEL not in str(settings.model_dump())
    for bad in ({"news_filter_mode": "block"}, {"news_unavailable_policy": "maybe"}, {"calendar_provider": "guest"}):
        with pytest.raises(ValueError):
            Settings(_env_file=None, **bad)
    defaults = Settings(_env_file=None)
    assert (defaults.calendar_provider, defaults.news_filter_mode, defaults.news_unavailable_policy) == ("off", "shadow", "allow")
    assert defaults.calendar_max_requests_per_day == 12


def test_the_env_example_parses_and_its_empty_refresh_means_the_providers_default():
    from backend.app.config import Settings
    from backend.app.news import refresh_hours

    example = Path(__file__).resolve().parents[2] / ".env.example"
    text = example.read_text(encoding="utf-8")
    for name in (
        "TRADEPILOT_CALENDAR_PROVIDER", "TRADEPILOT_CALENDAR_CSV_PATH", "TRADEPILOT_CALENDAR_API_KEY",
        "TRADEPILOT_CALENDAR_REFRESH_HOURS", "TRADEPILOT_CALENDAR_MAX_REQUESTS_PER_DAY",
        "TRADEPILOT_NEWS_FILTER_MODE=shadow", "TRADEPILOT_NEWS_UNAVAILABLE_POLICY=allow",
    ):  # fmt: skip
        assert name in text
    settings = Settings(_env_file=str(example))
    assert settings.calendar_refresh_hours is None and refresh_hours(settings) == 1.0
    assert refresh_hours(Settings(_env_file=None, calendar_provider="tradingeconomics")) == 6.0
    assert refresh_hours(Settings(_env_file=None, calendar_provider="tradingeconomics", calendar_refresh_hours=0.1)) == 1.0
