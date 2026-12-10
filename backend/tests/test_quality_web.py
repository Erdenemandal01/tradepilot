"""GET /api/quality («Дохионы чанар», the shadow variant S1 beside C0) and the news context the feed journals.

The route runs on the fake source and clock of test_web (``site``), over a temporary journal; the
body itself is the journal's (``journal.quality_body``, docs/WEB.md "Signal quality"). S1 is a
simulation that is never announced: /api/state, /api/stats, the alerts and the e-mails never carry it.

The news context is the fourth element of every row the live feed hands the journal
(``live.LiveFeed._news_context``): the calendar windows known at the decision, never later. It is
read here from the rows handed to the tracker (a spy around ``Tracker.update``), whatever the journal
then stores. It never changes a decision: every signal is sent and e-mailed exactly as without it.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

import pytest

from backend.app import journal as jr
from backend.app.core import newswindow as nw
from backend.app.core import quality as qual
from backend.app.news.base import CalendarError
from backend.app.news.fake import FakeCalendar
from backend.tests.test_live import no_exported_settings, opens_at  # noqa: F401 - no_exported_settings is a fixture
from backend.tests.test_news_live import baseline, build, window_over  # noqa: F401 - baseline is a fixture
from backend.tests.test_outcomes_web import wait_for
from backend.tests.test_web import site  # noqa: F401 - a fixture

# --- the fixed contract (docs/WEB.md "Signal quality") ---------------------------------------------

BODY_KEYS = {
    "label", "announced", "period", "side", "started_at", "definition", "prereg", "costs", "forward", "pre_start",
    "excluded", "breakdown",
}  # fmt: skip
STATS_COUNTS = ("opportunities", "selected", "entered", "tp", "sl", "expired", "no_entry", "open", "ambiguous", "closed")
COST_KEYS = {"0.30", "0.60"}
EXCLUDED_KEYS = {"late", "replay", "no_diag", "index_incomplete", "pre_fix_late_fill"}
BREAKDOWN_KEYS = {"rep_index", "ny_session", "atr_regime", "news_window", "grade", "h1_structure", "swing_formed_closed"}
INTERVAL_KEYS = {"mean", "lo", "hi"}
DEFINITION = {
    "name": "S1",
    "swing": "A",
    "k": 2,
    "reset": {"BUY": "new confirmed M15 swing low", "SELL": "new confirmed M15 swing high"},
    "levels": "identical to C0 (entry zone, TP, SL, validity, cost)",
}
# What /api/state and /api/stats must never carry (S1 is shadow only).
NEVER_IN_STATE = {"s1", "S1", "quality", "selection", "rep_index", "swing_rep_index", "diag", "diagnostics", "signal_quality"}
S1_WORDS = ('"S1"', "Swing-ийн эхний", "swing_rep_index", "selection.S1")


def is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def number_or_null(value: Any) -> bool:
    return value is None or is_number(value)


def check_stats(stats: Any, where: str) -> None:
    assert isinstance(stats, dict), where
    missing = set(STATS_COUNTS) | {"win", "avg_net_r", "r_per_opportunity", "max_drawdown_r"}
    assert missing <= set(stats), f"{where}: missing {sorted(missing - set(stats))}"
    for name in STATS_COUNTS:
        assert is_int(stats[name]) and stats[name] >= 0, f"{where}.{name}"
    assert stats["closed"] == stats["tp"] + stats["sl"] + stats["expired"], where  # closed = tp + sl + expired
    win = stats["win"]
    assert set(win) >= {"num", "den", "rate"} and is_int(win["num"]) and is_int(win["den"]), where
    assert win["num"] == stats["tp"] and win["den"] == stats["closed"], where  # win rate = tp / closed
    assert (win["rate"] is None) == (win["den"] == 0), where
    if win["rate"] is not None:
        assert win["rate"] == pytest.approx(win["num"] / win["den"]), where
    for block in ("avg_net_r", "r_per_opportunity", "max_drawdown_r"):
        values = stats[block]
        assert isinstance(values, dict) and COST_KEYS <= set(values), f"{where}.{block}"
        assert all(number_or_null(values[key]) for key in COST_KEYS), f"{where}.{block}"
    if stats["closed"] == 0:
        assert stats["avg_net_r"] == {"0.30": None, "0.60": None}, where  # never 0 for "no trade"


def check_interval(value: Any, where: str) -> None:
    assert isinstance(value, dict) and INTERVAL_KEYS <= set(value), where
    assert all(is_number(value[key]) for key in INTERVAL_KEYS), where
    assert value["lo"] <= value["hi"], where


def check_evaluation(value: Any) -> None:
    assert set(value) >= {
        "computed_at", "prereg_sha256", "cost", "days", "n_closed", "c0", "s1", "s1_per_opportunity", "diff",
        "stress_0.60", "passed", "rule",
    }  # fmt: skip
    assert is_number(value["computed_at"]) and value["cost"] == pytest.approx(0.30) and is_int(value["days"])
    assert value["prereg_sha256"] is None or isinstance(value["prereg_sha256"], str)
    assert is_int(value["n_closed"]["c0"]) and is_int(value["n_closed"]["s1"])
    for name in ("c0", "s1", "s1_per_opportunity", "diff"):
        check_interval(value[name], f"evaluation.{name}")
    for name in ("c0", "s1", "diff"):
        check_interval(value["stress_0.60"][name], f"evaluation.stress_0.60.{name}")
    assert isinstance(value["passed"], bool) and isinstance(value["rule"], str)


def check_sample(block: Any, where: str) -> None:
    assert isinstance(block, dict) and {"c0", "s1", "skipped", "days", "per_day"} <= set(block), where
    for name in ("c0", "s1", "skipped"):
        check_stats(block[name], f"{where}.{name}")
    assert is_int(block["days"]) and block["days"] >= 0, where
    assert set(block["per_day"]) >= {"c0", "s1"} and all(number_or_null(v) for v in block["per_day"].values()), where
    # S1 and the skipped rows split the sample: every C0 opportunity is one or the other.
    assert block["s1"]["opportunities"] == block["c0"]["opportunities"], where
    assert block["s1"]["selected"] + block["skipped"]["selected"] == block["c0"]["selected"], where


def check_body(body: Any) -> None:
    """The fixed contract of GET /api/quality: every key, every type, the constants."""
    assert isinstance(body, dict) and BODY_KEYS <= set(body), f"missing {sorted(BODY_KEYS - set(body))}"
    assert body["label"] == "simulation" and body["announced"] is False
    assert body["period"] in jr.PERIODS and body["side"] in jr.SIDES
    assert number_or_null(body["started_at"])
    assert body["definition"] == DEFINITION
    prereg = body["prereg"]
    assert prereg["file"] == "2026-12-10-s1-swing-first.md" and prereg["min_closed_s1"] == 100
    assert prereg["sha256"] is None or (isinstance(prereg["sha256"], str) and len(prereg["sha256"]) == 64)
    assert body["costs"] == [0.3, 0.6]
    forward = body["forward"]
    check_sample(forward, "forward")
    progress = forward["progress"]
    assert set(progress) >= {"n_closed_s1", "needed"} and is_int(progress["n_closed_s1"]) and progress["needed"] == 100
    tp_first = forward["tp_first"]
    assert set(tp_first) >= {"n", "needed", "rate"} and is_int(tp_first["n"]) and tp_first["needed"] == 100
    assert tp_first["rate"] is None if tp_first["n"] < 100 else is_number(tp_first["rate"])  # no rate before n = 100
    if (body["period"], body["side"]) == ("all", "all"):  # the gate counts the whole forward sample
        assert progress["n_closed_s1"] == forward["s1"]["closed"]
        assert tp_first["n"] == forward["s1"]["tp"] + forward["s1"]["sl"]
    if forward["evaluation"] is not None:
        check_evaluation(forward["evaluation"])
    if body["pre_start"] is not None:
        check_sample(body["pre_start"], "pre_start")
        assert is_int(body["pre_start"]["rows"])
    assert EXCLUDED_KEYS <= set(body["excluded"]) and all(is_int(body["excluded"][k]) for k in EXCLUDED_KEYS)
    breakdown = body["breakdown"]
    assert BREAKDOWN_KEYS <= set(breakdown)
    for name in BREAKDOWN_KEYS:
        assert isinstance(breakdown[name], dict), name
        assert all(isinstance(k, str) and is_int(v) for k, v in breakdown[name].items()), name
    assert set(breakdown["rep_index"]) == {"1", "2", "3+"}
    assert set(breakdown["swing_formed_closed"]) == {"0", "1"}


def keys_of(value: Any) -> set[str]:
    """Every key anywhere inside a JSON value."""
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in keys_of(v)}
    if isinstance(value, list):
        return {k for v in value for k in keys_of(v)}
    return set()


# --- the route ---------------------------------------------------------------------------------------


def test_quality_needs_login(site):  # noqa: F811
    s = site()
    for params in ({}, {"period": "all", "side": "all"}, {"period": "bad"}):
        response = s.visitor().get("/api/quality", params=params)
        assert response.status_code == 401 and response.json() == {"detail": "login required"}


def test_quality_refuses_other_periods_and_sides(site):  # noqa: F811
    member = site().member()
    for bad in ({"period": "week"}, {"period": "ALL"}, {"period": "1d"}, {"side": "buy"}, {"side": "both"}, {"side": ""}):
        assert member.get("/api/quality", params=bad).status_code == 422, bad


@pytest.mark.parametrize("offset", [8, -5])
def test_quality_hands_the_choice_the_clock_the_costs_and_the_display_day_to_the_journal(site, monkeypatch, offset):  # noqa: F811
    s = site(display_utc_offset_hours=offset)
    calls: list[tuple[Any, ...]] = []

    def body(journal: Any, period: str, side: str, now: float, costs: Any, offset_hours: int = 99) -> dict[str, Any]:
        calls.append((journal, period, side, now, tuple(costs), offset_hours))
        return {"label": "simulation", "announced": False, "period": period, "side": side}

    monkeypatch.setattr(jr, "quality_body", body)
    member = s.member()
    assert member.get("/api/quality").json()["period"] == "all"  # defaults: period all, side all
    for period in jr.PERIODS:
        for side in jr.SIDES:
            assert member.get("/api/quality", params={"period": period, "side": side}).status_code == 200
    assert calls[0][1:3] == ("all", "all")
    assert {(c[1], c[2]) for c in calls[1:]} == {(p, side) for p in jr.PERIODS for side in jr.SIDES}
    assert all(c[0] is s.app.state.journal for c in calls)
    assert all(c[3] == pytest.approx(s.feed.now()) for c in calls)  # the feed's clock, not the PC's
    assert all(c[4] == qual.COSTS == (0.30, 0.60) for c in calls)  # the pre-registered costs, not the setting
    assert all(c[5] == offset for c in calls)  # «today» is the display day, as in /api/outcomes


def test_quality_answers_503_when_sqlite_fails(site, monkeypatch):  # noqa: F811
    def broken(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(jr, "quality_body", broken)
    answer = site().member().get("/api/quality", params={"period": "all", "side": "all"})
    assert answer.status_code == 503 and answer.json()["detail"] == {"code": "journal_unavailable"}
    assert answer.headers["retry-after"] == "10"


def test_quality_answers_503_while_another_program_holds_the_journal(site, monkeypatch):  # noqa: F811
    s = site()
    s.load()
    journal: jr.Journal = s.app.state.journal
    wait_for(lambda: journal.rows())
    other = sqlite3.connect(str(journal.path), isolation_level=None)
    member = s.member()
    try:
        journal.close()  # a fresh connection, with a short wait, so the test is quick
        connect = sqlite3.connect
        monkeypatch.setattr(jr.sqlite3, "connect", lambda *a, **k: connect(*a, **{**k, "timeout": 0.2}))
        other.execute("BEGIN EXCLUSIVE")
        answer = member.get("/api/quality", params={"period": "all", "side": "all"})
        assert answer.status_code == 503 and answer.json()["detail"] == {"code": "journal_unavailable"}
        assert answer.headers["retry-after"] == "10"
    finally:
        other.execute("ROLLBACK")
        other.close()
    assert member.get("/api/quality").status_code == 200


def test_quality_body_has_the_documented_shape(site):  # noqa: F811
    s = site()
    s.load()
    journal: jr.Journal = s.app.state.journal
    rows = wait_for(lambda: journal.rows())  # the first load's replay rows, written on the journal's thread
    member = s.member()
    body = member.get("/api/quality", params={"period": "all", "side": "all"}).json()
    for period in jr.PERIODS:
        for side in jr.SIDES:
            response = member.get("/api/quality", params={"period": period, "side": side})
            assert response.status_code == 200
            chosen = json.loads(response.text)  # strict JSON: no NaN, no Infinity
            check_body(chosen)
            assert (chosen["period"], chosen["side"]) == (period, side)
            # The gate, the frozen evaluation and the start never depend on the choice.
            for name in ("progress", "tp_first", "evaluation"):
                assert chosen["forward"][name] == body["forward"][name], name
            assert (chosen["started_at"], chosen["prereg"], chosen["definition"]) == (
                body["started_at"], body["prereg"], body["definition"]
            )  # fmt: skip
    # Only replay rows so far: nothing enters the forward sample, nothing is evaluated.
    assert {row["origin"] for row in rows} == {jr.ORIGIN_REPLAY}
    assert body["forward"]["c0"]["opportunities"] == 0 and body["forward"]["s1"]["selected"] == 0
    assert body["forward"]["progress"]["n_closed_s1"] == 0 and body["forward"]["evaluation"] is None
    assert body["forward"]["tp_first"]["rate"] is None
    assert body["excluded"]["replay"] == len(rows) and body["excluded"]["late"] == 0  # reported apart, not blended
    assert body["pre_start"] is None  # no live row before the start
    assert isinstance(body["started_at"], float)  # written by the tracker on its first run with schema 5


def test_state_stats_alerts_and_emails_never_carry_s1(site):  # noqa: F811
    s = site()
    s.load()
    journal: jr.Journal = s.app.state.journal
    wait_for(lambda: journal.rows())
    member = s.member()
    assert member.get("/api/quality").status_code == 200
    for path in ("/api/state", "/api/stats", "/api/signals", "/api/signal/latest"):
        response = member.get(path)
        assert response.status_code == 200, path
        assert not keys_of(response.json()) & NEVER_IN_STATE, path
        assert not any(word in response.text for word in S1_WORDS), path
    outcomes = member.get("/api/outcomes", params={"period": "all", "side": "all"}).json()
    assert not keys_of(outcomes) & {"s1", "S1", "selection", "swing_rep_index"}  # outcomes rows carry no S1 mark
    snap = s.feed.snapshot()
    assert not any(word in alert["text"] for alert in snap["alerts"] for word in S1_WORDS)
    for subject, text in s.notifier.sent:
        assert not any(word in subject or word in text for word in S1_WORDS)


# --- the news context the feed journals ----------------------------------------------------------------


def spy(world: Any, monkeypatch: Any) -> list[tuple[Any, ...]]:
    """Every row the feed hands the tracker, as handed (the tracker still writes them)."""
    seen: list[tuple[Any, ...]] = []
    original = world.tracker.update

    def update(frame: Any, rows: Any, now: float) -> None:
        seen.extend(rows)
        return original(frame, rows, now)

    monkeypatch.setattr(world.tracker, "update", update)
    return seen


def context(seen: list[tuple[Any, ...]], origin: str, at: int) -> dict[str, Any]:
    found = [entry for entry in seen if entry[1] == origin and int(entry[0].result.signal_time) == at]
    assert found, f"no {origin} row at {at}"
    entry = found[-1]
    assert len(entry) == 4 and isinstance(entry[2], dict)  # (decision, origin, grade, news context)
    return entry[3]


def ctx(window: str, ids: list[str] | None, mode: str | None, calendar: str | None) -> dict[str, Any]:
    return {"news_window": window, "news_event_ids": ids, "news_mode": mode, "news_calendar": calendar}


def test_every_row_carries_the_context_and_no_decision_changes(tmp_path, monkeypatch, baseline):  # noqa: F811
    cursor, at, subject = baseline
    world = build(tmp_path, monkeypatch, mode=nw.SHADOW, name="all-rows")
    seen = spy(world, monkeypatch)
    world.poll()
    world.walk_to(cursor)
    assert seen and all(len(entry) == 4 for entry in seen)
    origins = {entry[1] for entry in seen}
    assert {jr.ORIGIN_REPLAY, jr.ORIGIN_LIVE} <= origins
    for entry in seen:
        news = entry[3]
        assert set(news) == {"news_window", "news_event_ids", "news_mode", "news_calendar"}
        assert news["news_window"] in ("in_window", "clear", "unknown")
        assert news["news_calendar"] in ("ok", "unavailable", "off", None)
        json.dumps(news, allow_nan=False)  # plain JSON values
    assert [m[0] for m in world.signal_emails()] == [subject]  # the same signal, the same subject
    world.feed.close()


def test_a_live_row_inside_a_window_known_at_its_close(tmp_path, monkeypatch, baseline):  # noqa: F811
    cursor, at, subject = baseline
    world = build(tmp_path, monkeypatch, mode=nw.SHADOW, events=[window_over(at)], name="in-window")
    seen = spy(world, monkeypatch)
    world.poll()
    world.walk_to(cursor)
    assert context(seen, jr.ORIGIN_LIVE, at) == ctx("in_window", ["NFP-1"], "shadow", "ok")
    assert [m[0] for m in world.signal_emails()] == [subject]
    world.feed.close()


def test_a_live_row_with_a_ready_calendar_and_no_window_is_clear(tmp_path, monkeypatch, baseline):  # noqa: F811
    cursor, at, _ = baseline
    world = build(tmp_path, monkeypatch, mode=nw.SHADOW, events=[window_over(at, minutes=31)], name="clear")
    seen = spy(world, monkeypatch)
    world.poll()
    world.walk_to(cursor)
    assert context(seen, jr.ORIGIN_LIVE, at) == ctx("clear", [], "shadow", "ok")
    world.feed.close()


def test_mode_off_still_describes_the_window_and_sends_as_before(tmp_path, monkeypatch, baseline):  # noqa: F811
    cursor, at, subject = baseline
    world = build(tmp_path, monkeypatch, mode=nw.OFF, events=[window_over(at)], name="off")
    seen = spy(world, monkeypatch)
    world.poll()
    world.walk_to(cursor)
    assert context(seen, jr.ORIGIN_LIVE, at) == ctx("in_window", ["NFP-1"], "off", "ok")
    assert [m[0] for m in world.signal_emails()] == [subject] and world.audit.recent() == []
    world.feed.close()


@pytest.mark.parametrize("mode", [nw.SHADOW, nw.ENFORCE])
def test_an_unavailable_calendar_gives_unknown_not_clear(tmp_path, monkeypatch, baseline, mode):  # noqa: F811
    cursor, at, subject = baseline
    provider = FakeCalendar()
    provider.fail(CalendarError("down", kind="network"))
    world = build(tmp_path, monkeypatch, mode=mode, policy=nw.ALLOW, provider=provider, name=f"unavailable-{mode}")
    assert world.calendar.status() == "error"
    seen = spy(world, monkeypatch)
    world.poll()
    world.walk_to(cursor)
    assert context(seen, jr.ORIGIN_LIVE, at) == ctx("unknown", None, mode, "unavailable")
    assert [m[0] for m in world.signal_emails()] == [subject]  # allow: sent as before
    world.feed.close()


def test_a_stale_calendar_with_a_known_window_is_in_window_and_unavailable(tmp_path, monkeypatch, baseline):  # noqa: F811
    cursor, at, _ = baseline
    world = build(
        tmp_path, monkeypatch, mode=nw.SHADOW, events=[window_over(at)], calendar_at=at - 2 * 86400, name="stale"
    )  # fmt: skip
    assert world.calendar.status() == "stale"
    seen = spy(world, monkeypatch)
    world.poll()
    world.walk_to(cursor)
    assert context(seen, jr.ORIGIN_LIVE, at) == ctx("in_window", ["NFP-1"], "shadow", "unavailable")
    world.feed.close()


def test_a_disabled_calendar_is_off(tmp_path, monkeypatch, baseline):  # noqa: F811
    cursor, at, subject = baseline
    world = build(tmp_path, monkeypatch, mode=nw.SHADOW, refresh=False, name="disabled")
    world.calendar.provider = None  # TRADEPILOT_CALENDAR_PROVIDER=off
    assert world.calendar.status() == "disabled"
    seen = spy(world, monkeypatch)
    world.poll()
    world.walk_to(cursor)
    assert context(seen, jr.ORIGIN_LIVE, at) == ctx("unknown", None, "shadow", "off")
    assert [m[0] for m in world.signal_emails()] == [subject]
    world.feed.close()


def test_a_revision_observed_after_the_decision_never_counts(tmp_path, monkeypatch, baseline):  # noqa: F811
    cursor, at, _ = baseline
    # The calendar first learns of the event an hour after the candle closes (the feed decides it at once).
    world = build(
        tmp_path, monkeypatch, mode=nw.SHADOW, events=[window_over(at)], calendar_at=at + 3600, name="learnt-later"
    )  # fmt: skip
    seen = spy(world, monkeypatch)
    world.poll()
    world.walk_to(cursor)
    assert context(seen, jr.ORIGIN_LIVE, at)["news_window"] != "in_window"
    assert context(seen, jr.ORIGIN_LIVE, at)["news_event_ids"] in ([], None)
    world.feed.close()


def test_a_live_row_decided_late_is_checked_at_its_decision_too(tmp_path, monkeypatch, baseline):  # noqa: F811
    cursor, at, subject = baseline
    # The window opens 5 minutes after the close; the feed decides the candle 10 minutes late (still valid).
    world = build(tmp_path, monkeypatch, mode=nw.OFF, events=[window_over(at, minutes=35)], name="late-dispatch")
    seen = spy(world, monkeypatch)
    world.poll()
    world.walk_to(cursor - 1)
    world.source.cursor = cursor
    world.pass_seconds(at + 600 - world.clock.now)
    world.poll()
    assert [m[0] for m in world.signal_emails()] == [subject]  # announced as without the context
    assert context(seen, jr.ORIGIN_LIVE, at) == ctx("in_window", ["NFP-1"], "off", "ok")
    world.feed.close()


def test_a_late_row_is_judged_at_its_own_close_only(tmp_path, monkeypatch, baseline):  # noqa: F811
    cursor, at, _ = baseline
    # About four hours of silence; the feed comes back inside a window that opened long after the close.
    later = cursor + 16
    dispatch = opens_at(later - 1) + 5
    world = build(tmp_path, monkeypatch, mode=nw.SHADOW, events=[window_over(dispatch)], name="catch-up")
    seen = spy(world, monkeypatch)
    world.poll()
    world.walk_to(cursor - 1)
    world.source.cursor = later
    world.pass_seconds(dispatch - world.clock.now)
    world.poll()
    assert context(seen, jr.ORIGIN_LATE, at) == ctx("clear", [], "shadow", "ok")
    world.feed.close()


def test_a_replay_row_inside_a_window_known_at_its_close(tmp_path, monkeypatch, baseline):  # noqa: F811
    cursor, at, _ = baseline
    world = build(
        tmp_path, monkeypatch, mode=nw.SHADOW, events=[window_over(at)], cursor=cursor + 8, calendar_at=at - 3600,
        name="replay-known",
    )  # fmt: skip
    seen = spy(world, monkeypatch)
    world.poll()
    # The mode and the calendar's state at that close are not known (no audit row): only the window is.
    assert context(seen, jr.ORIGIN_REPLAY, at) == ctx("in_window", ["NFP-1"], None, None)
    world.feed.close()


def test_a_replay_row_without_a_window_is_unknown_even_with_a_ready_calendar(tmp_path, monkeypatch, baseline):  # noqa: F811
    cursor, at, _ = baseline
    world = build(tmp_path, monkeypatch, mode=nw.SHADOW, cursor=cursor + 8, name="replay-plain")
    assert world.calendar.status() == "ready"
    seen = spy(world, monkeypatch)
    world.poll()
    replayed = [entry for entry in seen if entry[1] == jr.ORIGIN_REPLAY]
    assert replayed and all(entry[3] == ctx("unknown", None, None, None) for entry in replayed)
    world.feed.close()


def test_a_replay_row_never_uses_a_revision_observed_later(tmp_path, monkeypatch, baseline):  # noqa: F811
    cursor, at, _ = baseline
    world = build(
        tmp_path, monkeypatch, mode=nw.SHADOW, events=[window_over(at)], cursor=cursor + 8, calendar_at=at + 3600,
        name="replay-later",
    )  # fmt: skip
    seen = spy(world, monkeypatch)
    world.poll()
    assert context(seen, jr.ORIGIN_REPLAY, at) == ctx("unknown", None, None, None)
    world.feed.close()


def test_a_replay_row_keeps_what_the_audit_log_recorded_then(tmp_path, monkeypatch, baseline):  # noqa: F811
    cursor, at, _ = baseline
    first = build(tmp_path, monkeypatch, mode=nw.SHADOW, events=[window_over(at)], name="run")
    first.poll()
    first.walk_to(cursor)
    first.feed.close()
    # The server restarts two candles later in mode off, with the same audit log and journal.
    again = build(tmp_path, monkeypatch, mode=nw.OFF, events=[window_over(at)], name="run", cursor=cursor + 2)
    seen = spy(again, monkeypatch)
    again.poll()
    assert context(seen, jr.ORIGIN_REPLAY, at) == ctx("in_window", ["NFP-1"], "shadow", None)
    again.feed.close()


def test_a_failing_context_costs_nothing(tmp_path, monkeypatch, baseline):  # noqa: F811
    cursor, at, subject = baseline
    world = build(tmp_path, monkeypatch, mode=nw.OFF, events=[window_over(at)], name="broken")

    def broken() -> Any:
        raise RuntimeError("calendar windows broke")

    monkeypatch.setattr(world.calendar, "windows", broken)  # mode off: the gate never reads them
    seen = spy(world, monkeypatch)
    world.poll()
    world.walk_to(cursor)
    assert context(seen, jr.ORIGIN_LIVE, at) == ctx("unknown", None, "off", None)
    assert [m[0] for m in world.signal_emails()] == [subject]
    assert [row["signal_time"] for row in world.tracker.journal.rows() if row["signal_time"] == at] == [at]
    world.feed.close()


def test_the_journal_keeps_the_context_the_feed_handed_it(tmp_path, monkeypatch, baseline):  # noqa: F811
    cursor, at, _ = baseline
    world = build(tmp_path, monkeypatch, mode=nw.SHADOW, events=[window_over(at)], name="stored")
    world.poll()
    world.walk_to(cursor)
    stored = world.tracker.journal.diagnostics(jr.signal_id(1, "BUY", at))
    assert stored is not None
    assert (stored["news_window"], json.loads(stored["news_event_ids"])) == ("in_window", ["NFP-1"])
    assert (stored["news_mode"], stored["news_calendar"]) == ("shadow", "ok")
    world.feed.close()
