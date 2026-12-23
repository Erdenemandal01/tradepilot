"""When the server ran (backend/app/runlog.py, 2026-12-16). Every file here lives in tmp_path."""

from __future__ import annotations

import calendar
import sqlite3

import pytest

from backend.app import notify, runlog
from backend.tests.test_page_text import js_parts, run_node

NOW = float(calendar.timegm((2026, 12, 16, 12, 0, 0)))  # 20:00 at UTC+8
HOUR = 3600.0


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def rows(path, table):
    with sqlite3.connect(path) as db:
        found = db.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()
    db.close()
    return found


def test_the_first_start_has_no_gap_and_the_heartbeat_keeps_the_end(tmp_path):
    clock = Clock(NOW)
    record = runlog.RunLog(tmp_path / "server_runs.db", clock=clock)
    assert record.status() is None and record.beat() is None  # nothing before the start
    assert record.open() is None and record.active
    clock.now += 60
    assert record.beat() is None
    clock.now += 60
    record.beat()
    (run,) = rows(tmp_path / "server_runs.db", "runs")
    assert run[1:] == (NOW, NOW + 120, None)  # started_at, last_seen, stopped_at
    status = record.status()
    assert status["since"] == NOW and status["started_at"] == NOW and status["gaps"] == []
    assert status["week"]["share"] == 1.0 and status["week"]["ran_seconds"] == 120
    record.close()
    assert rows(tmp_path / "server_runs.db", "runs")[0][3] == NOW + 120 and not record.active


def test_a_start_after_a_stop_records_the_time_the_server_was_down(tmp_path):
    clock = Clock(NOW)
    path = tmp_path / "server_runs.db"
    first = runlog.RunLog(path, clock=clock)
    first.open()
    for _ in range(120):  # two hours of heartbeats, then killed: no clean stop
        clock.now += 60
        assert first.beat() is None
    clock.now += 6 * HOUR
    second = runlog.RunLog(path, clock=clock)
    gap = second.open()
    assert gap == {"start": NOW + 2 * HOUR, "end": NOW + 8 * HOUR, "kind": "down"}
    status = second.status()
    assert status["gaps"] == [gap]
    assert status["week"]["seconds"] == 8 * HOUR and status["week"]["ran_seconds"] == 2 * HOUR
    assert status["week"]["share"] == pytest.approx(0.25)
    # A quick restart (under three heartbeats) is no gap.
    clock.now += 60
    second.beat()
    third = runlog.RunLog(path, clock=clock)
    clock.now += 120
    assert third.open() is None and len(rows(path, "gaps")) == 1


def test_a_frozen_process_is_a_sleep_of_the_computer(tmp_path):
    clock = Clock(NOW)
    record = runlog.RunLog(tmp_path / "server_runs.db", clock=clock)
    record.open()
    clock.now += 60
    record.beat()
    clock.now += 3 * HOUR  # the laptop slept: the next beat comes three hours later
    gap = record.beat()
    assert gap == {"start": NOW + 60, "end": NOW + 60 + 3 * HOUR, "kind": "asleep"}
    status = record.status()
    assert status["week"]["ran_seconds"] == pytest.approx(60) and status["gaps"][0]["kind"] == "asleep"


def test_today_counts_from_midnight_of_the_display_zone(tmp_path):
    # 12:00 UTC is 20:00 at UTC+8: today began at 16:00 UTC the day before.
    clock = Clock(NOW)
    path = tmp_path / "server_runs.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE runs (id INTEGER PRIMARY KEY, started_at REAL NOT NULL, last_seen REAL NOT NULL, "
                   "stopped_at REAL)")
        db.execute("INSERT INTO runs (started_at, last_seen) VALUES (?, ?)", (NOW - 30 * HOUR, NOW - 18 * HOUR))
    db.close()
    record = runlog.RunLog(path, clock=clock, offset_hours=8)
    record.open()  # a "down" gap from NOW - 18 h to NOW
    today = record.status()["today"]
    midnight = NOW - 20 * HOUR
    assert today["from"] == midnight and today["seconds"] == 20 * HOUR and today["partial"] is False
    assert today["ran_seconds"] == pytest.approx(2 * HOUR) and today["share"] == pytest.approx(0.1)


def test_a_record_that_began_today_says_so(tmp_path):
    clock = Clock(NOW)  # 20:00 local: the first ever start
    record = runlog.RunLog(tmp_path / "server_runs.db", clock=clock)
    record.open()
    clock.now += 60
    record.beat()
    today = record.status()["today"]
    assert today["from"] == NOW and today["partial"] is True and today["share"] == 1.0
    assert record.status()["week"]["partial"] is True


def test_a_second_copy_that_stops_at_once_makes_up_no_outage(tmp_path):
    # The server runs; a second copy is started (its port is taken: uvicorn runs its lifespan and stops it at once).
    clock = Clock(NOW)
    path = tmp_path / "server_runs.db"
    first = runlog.RunLog(path, clock=clock)
    first.open()
    for _ in range(30):
        clock.now += 60
        first.beat()
    duplicate = runlog.RunLog(path, clock=clock)
    assert duplicate.open() is None  # the first one's heartbeat is fresh
    duplicate.close()
    for _ in range(60):
        clock.now += 60
        first.beat()
    # The first one is killed; the next start comes 6 hours after its last heartbeat.
    last = clock.now
    clock.now += 6 * HOUR
    third = runlog.RunLog(path, clock=clock)
    assert third.open() == {"start": last, "end": last + 6 * HOUR, "kind": "down"}
    assert [gap["kind"] for gap in third.status()["gaps"]] == ["down"]


def test_a_heartbeat_that_cannot_be_written_is_not_a_sleep_and_a_real_sleep_is_kept(tmp_path, monkeypatch):
    clock = Clock(NOW)
    path = tmp_path / "server_runs.db"
    record = runlog.RunLog(path, clock=clock)
    record.open()
    real = record._connect

    def locked():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(record, "_connect", locked)
    for _ in range(10):  # ten minutes of failed writes: the thread still woke every minute
        clock.now += 60
        assert record.beat() is None
    clock.now += 2 * HOUR  # then the laptop slept, still unable to write
    gap = record.beat()
    assert gap == {"start": NOW + 600, "end": NOW + 600 + 2 * HOUR, "kind": "asleep"}
    assert record.status()["gaps"] == [gap]  # shown at once, from memory
    monkeypatch.setattr(record, "_connect", real)
    clock.now += 60
    assert record.beat() is None
    assert rows(path, "gaps") == [(1, gap["start"], gap["end"], "asleep")]  # written with the next good beat


def test_runs_that_overlap_are_counted_once(tmp_path):
    clock = Clock(NOW)
    path = tmp_path / "server_runs.db"
    a = runlog.RunLog(path, clock=clock)
    a.open()
    for _ in range(60):  # A alone for an hour
        clock.now += 60
        a.beat()
    b = runlog.RunLog(path, clock=clock)
    b.open()
    for _ in range(240):  # A and B together for four hours
        clock.now += 60
        a.beat()
        b.beat()
    a.close()
    b.close()
    clock.now += 5 * HOUR
    c = runlog.RunLog(path, clock=clock)
    c.open()
    week = c.status()["week"]
    assert week["seconds"] == 10 * HOUR and week["ran_seconds"] == pytest.approx(5 * HOUR)


def test_a_sleep_happening_now_is_not_counted_as_running(tmp_path):
    clock = Clock(NOW)
    record = runlog.RunLog(tmp_path / "server_runs.db", clock=clock)
    record.open()
    for _ in range(60):
        clock.now += 60
        record.beat()
    clock.now += 8 * HOUR  # asleep right now: the next beat has not run yet
    assert record.status()["week"]["ran_seconds"] == pytest.approx(HOUR)


def test_a_clean_stop_soon_after_a_wake_keeps_the_sleep(tmp_path):
    clock = Clock(NOW)
    path = tmp_path / "server_runs.db"
    record = runlog.RunLog(path, clock=clock)
    record.open()
    for _ in range(60):
        clock.now += 60
        record.beat()
    last = clock.now
    clock.now += 8 * HOUR + 20  # asleep 8 h, then stopped 20 s after the wake, before the next beat
    record.close()
    assert rows(path, "gaps") == [(1, last, last + 8 * HOUR + 20, "asleep")]


def test_a_gap_is_written_once_even_when_the_read_after_the_write_fails(tmp_path, monkeypatch):
    clock = Clock(NOW)
    path = tmp_path / "server_runs.db"
    record = runlog.RunLog(path, clock=clock)
    record.open()
    clock.now += 2 * HOUR  # asleep
    real = runlog.RunLog._read
    calls = {"n": 0}

    def flaky(db):
        calls["n"] += 1
        if calls["n"] == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(db)

    monkeypatch.setattr(runlog.RunLog, "_read", staticmethod(flaky))
    assert record.beat()["kind"] == "asleep"
    clock.now += 60
    record.beat()
    assert len(rows(path, "gaps")) == 1 and len(record.status()["gaps"]) == 1


def test_started_at_is_this_servers_own_start(tmp_path):
    clock = Clock(NOW)
    path = tmp_path / "server_runs.db"
    first = runlog.RunLog(path, clock=clock)
    first.open()
    clock.now += 90
    duplicate = runlog.RunLog(path, clock=clock)
    duplicate.open()
    duplicate.close()
    clock.now += 60
    first.beat()
    assert first.status()["started_at"] == NOW


def test_a_record_that_cannot_be_opened_says_so(tmp_path):
    record = runlog.RunLog(tmp_path / "server_runs.db", clock=Clock(NOW))
    record.fail("not_kept")
    assert record.status() == {"error": "not_kept"} and not record.active


def test_a_file_from_a_newer_program_is_refused(tmp_path):
    path = tmp_path / "server_runs.db"
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version = 99")
    db.close()
    with pytest.raises(RuntimeError):
        runlog.RunLog(path, clock=Clock(NOW)).open()


def test_the_alert_words_are_mongolian_in_the_display_zone():
    words = runlog.gap_words({"start": NOW, "end": NOW + 2 * HOUR + 5 * 60, "kind": "down"}, 8)
    assert words == {"start": "12.16 20:00", "end": "12.16 22:05", "length": "2 цаг 5 мин"}
    assert runlog.gap_words({"start": NOW, "end": NOW + 20, "kind": "asleep"}, 8)["length"] == "1 мин"
    text = notify.alert_text("server_gap", **words)
    assert "12.16 20:00–12.16 22:05" in text and "зарлагдаагүй" in text and "{" not in text
    assert "унтсан" in notify.alert_text("server_asleep", **words)


def test_the_page_words_for_the_record_in_node(tmp_path):
    script = js_parts("DASH", "isNum", "pad2", "shifted", "fmtClock", "fmtDay", "fmtDateTime", "uptimeShare", "fmtHours",
                      "uptimePercent", "uptimeTodayWords", "uptimeFailed", "uptimeWords") + """
const state = {offset: 8};
let failing = false;
function snapshotFailing() { return failing; }
const day = 86400, now = 1797422400;
const week = {from: now - 7 * day, seconds: 7 * day, ran_seconds: 2 * day, share: 2 / 7, partial: false};
const today = (share, extra) => ({from: now - 20 * 3600, seconds: 20 * 3600, ran_seconds: share * 20 * 3600, share,
  partial: false, ...extra});
const out = {
  none: uptimeWords(null),
  off: uptimeWords({uptime: null}),
  notKept: uptimeWords({uptime: {error: 'not_kept'}}),
  old: uptimeWords({}),
  week: uptimeWords({uptime: {week, today: today(0.45),
    gaps: [{start: now - 6 * 3600, end: now - 3600, kind: 'down'}, {start: 1, end: 2, kind: 'asleep'}]}}),
  fresh: uptimeWords({uptime: {week: {from: now - 3600, seconds: 3600, ran_seconds: 3600, share: 1, partial: true}, gaps: []}}),
  todayLow: uptimeTodayWords({uptime: {today: today(0.456), gaps: []}}),
  todayFull: uptimeTodayWords({uptime: {today: today(1), gaps: []}}),
  todayGap: uptimeTodayWords({uptime: {today: today(0.9999), gaps: [{start: now - 3600, end: now - 3000, kind: 'down'}]}}),
  todayAlmost: uptimeTodayWords({uptime: {today: today(0.989), gaps: []}}),
  todayTiny: uptimeTodayWords({uptime: {today: today(0.004), gaps: []}}),
  todayExact: uptimeTodayWords({uptime: {today: today(0.29), gaps: []}}),
  todayPartial: uptimeTodayWords({uptime: {today: today(1, {from: now - 3600, seconds: 3600, partial: true}), gaps: []}}),
  todayNone: uptimeTodayWords({uptime: null}),
  todayNotKept: uptimeTodayWords({uptime: {error: 'not_kept'}}),
  todayBad: uptimeTodayWords({uptime: {today: {seconds: 3600, share: 7}}}),
};
failing = true; out.todayFailing = uptimeTodayWords({uptime: {today: today(1), gaps: []}});
process.stdout.write(JSON.stringify(out));
"""
    got = run_node(tmp_path, "uptime_words.js", script)
    assert got["none"] == "Ачаалж байна" and got["old"] == "\u2014"
    assert got["off"] == "Бүртгэлгүй: энэ серверт ханшийн урсгал ажиллахгүй байна"
    assert got["notKept"] == "Бүртгэл хөтлөгдсөнгүй: бүртгэлийн файлыг нээж чадсангүй (ханшийн урсгал ажиллаж байна)"
    assert got["week"] == "Сүүлийн 7 хоногт 28% (48 цаг) · сүүлд унтарсан 2026.12.16 14:00–2026.12.16 19:00 (5.0 цаг)"
    assert got["fresh"] == "2026.12.16 19:00-аас хойш 100% (1.0 цаг)"
    assert got["todayLow"] == "Сервер өнөөдрийн 45%-д ажилласан: бусад үеийн дохио зарлагдаагүй"
    assert got["todayFull"] == "Сервер өнөөдөр тасралтгүй ажилласан"
    # A gap today, or 98.9%: never «тасралтгүй», and rounded down.
    assert got["todayGap"] == "Сервер өнөөдрийн 99%-д ажилласан: бусад үеийн дохио зарлагдаагүй"
    assert got["todayAlmost"] == "Сервер өнөөдрийн 98%-д ажилласан: бусад үеийн дохио зарлагдаагүй"
    assert got["todayTiny"] == "Сервер өнөөдрийн <1%-д ажилласан: бусад үеийн дохио зарлагдаагүй"
    assert got["todayExact"] == "Сервер өнөөдрийн 29%-д ажилласан: бусад үеийн дохио зарлагдаагүй"
    assert got["todayPartial"] == "Сервер 19:00-аас хойш 100%-д ажилласан (өмнөх нь бүртгэлгүй)"
    assert got["todayNone"] == got["todayNotKept"] == got["todayBad"] == got["todayFailing"] == ""


def test_the_app_keeps_the_record_only_while_the_live_feed_runs():
    from backend.tests.test_page_text import APP, PAGE, ROOT

    main_text = (ROOT / "backend" / "app" / "main.py").read_text(encoding="utf-8")  # never relative: conftest.py
    # Opened, beaten and closed inside the lifespan's «if feed_on:» only: the tests' apps (run_feed=False) never write.
    lifespan = main_text[main_text.index("    async def lifespan("):main_text.index("    app = FastAPI(")]
    assert "        if feed_on:\n            configure_logging()" in lifespan  # before any thread starts
    feed_block = lifespan[lifespan.index("        runlog_thread = None\n        if feed_on:"):]
    assert "gap = runlog.open()" in feed_block and "runlog.beat()" in feed_block and "runlog.close()" in lifespan
    assert 'runlog.fail("not_kept")' in feed_block
    assert 'Path(settings.journal_path).with_name("server_runs.db")' in main_text  # beside the journal, in tmp in tests
    assert '"uptime": runlog.status(),' in main_text
    assert 'id="today-uptime"' in PAGE and "safe(renderUptimeLine);" in APP
    assert "rows.push(['Ажилласан хугацаа', uptimeWords(snap)]);" in APP
