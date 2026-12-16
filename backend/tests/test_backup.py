"""Backups of the data files (backend/app/backup.py, backend/scripts/backup_data.py; 2026-12-16).

Every file here lives in tmp_path: no test reads or writes the real data folder or a real backup folder.
"""

from __future__ import annotations

import calendar
import json
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from backend.app import backup, notify
from backend.app.config import Settings
from backend.scripts import backup_data
from backend.tests.test_web import site  # noqa: F401 - the fixture

NOW = float(calendar.timegm((2026, 12, 16, 5, 0, 0)))  # a Wednesday, 05:00 UTC
DAY = 86_400.0


def make_db(path: Path, rows: int = 3, version: int = 6) -> None:
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE signals (id INTEGER PRIMARY KEY, side TEXT)")
        db.executemany("INSERT INTO signals (side) VALUES (?)", [("BUY",)] * rows)
        db.execute(f"PRAGMA user_version = {version}")
    db.close()


def data_folder(tmp_path: Path) -> Path:
    data = tmp_path / "data"
    data.mkdir()
    make_db(data / "signals.db", rows=5)
    make_db(data / "signals.timeframes.sqlite3", rows=2, version=0)
    (data / "forecast_model.json").write_text('{"version": 1}', encoding="utf-8")
    (data / "signals.db.v5-backup-20261213-133907").write_bytes(b"old copy")  # a migration copy
    (data / "binance_XAUUSDT_M15_history.csv").write_text("time,open\n1,2\n", encoding="utf-8")  # rebuildable
    (data / "price_compare.csv").write_text("source,bid\nmt5,2650.1\n", encoding="utf-8")  # typed by hand
    (data / "logs").mkdir()
    (data / "logs" / "tradepilot-20261216.log").write_text("log line\n", encoding="utf-8")
    return data


def free_space(_path: Path) -> int:
    return 10**12


def tmp_settings(tmp_path: Path, **paths: str) -> Settings:
    """Settings whose every data path is in tmp_path: the defaults name the real data folder of this PC."""
    absent = tmp_path / "absent"
    values = {name: str(absent / name) for name in backup.PATH_SETTINGS}
    return Settings(_env_file=None, **{**values, **paths})


def test_the_test_settings_name_no_real_data_file(tmp_path):
    settings = tmp_settings(tmp_path)
    for name in backup.PATH_SETTINGS:
        assert Path(getattr(settings, name)).is_relative_to(tmp_path), name


# --- what is copied -----------------------------------------------------------------------------------------


def test_the_plan_takes_databases_json_and_the_named_files_and_leaves_the_rest(tmp_path):
    data = data_folder(tmp_path)
    plan = backup.plan_for(data, [data / "price_compare.csv", data / "signals.db", tmp_path / "missing.json"])
    assert [name for name, _ in plan.databases] == ["signals.db", "signals.timeframes.sqlite3"]
    assert [name for name, _ in plan.files] == ["forecast_model.json", "price_compare.csv"]
    # Never: the migration copy, the price history (downloaded again), the logs, a file that does not exist.


def test_the_plan_from_the_settings_follows_the_journals_folder_and_names_files_elsewhere(tmp_path):
    data = data_folder(tmp_path)
    elsewhere = tmp_path / "other"
    elsewhere.mkdir()
    make_db(elsewhere / "news_decisions.db")
    make_db(elsewhere / "signals.db")  # the same name as the journal: kept apart, with a number in front
    settings = tmp_settings(
        tmp_path,
        journal_path=str(data / "signals.db"),
        news_audit_path=str(elsewhere / "news_decisions.db"),
        level_predictions_path=str(elsewhere / "signals.db"),
        price_compare_path=str(data / "price_compare.csv"),
    )
    plan = backup.plan_from_settings(settings)
    names = [name for name, _ in plan.databases]
    assert names[:2] == ["signals.db", "signals.timeframes.sqlite3"]
    assert "news_decisions.db" in names and any(name.endswith("-signals.db") for name in names)
    assert len({source for _, source in plan.databases}) == len(plan.databases) == 4


# --- one backup -----------------------------------------------------------------------------------------------


def test_a_backup_is_a_whole_checked_copy_and_the_live_files_are_never_written(tmp_path):
    data = data_folder(tmp_path)
    before = {path.name: path.read_bytes() for path in data.iterdir() if path.is_file()}
    dest = tmp_path / "backups"
    manifest = backup.make_backup(backup.plan_for(data, [data / "price_compare.csv"]), dest, NOW,
                                  free_space=free_space)
    assert manifest["ok"] is True and manifest["error"] is None
    folder = Path(manifest["folder"])
    assert folder.name == "20261216T050000Z" and folder.parent == dest
    files = {entry["name"]: entry for entry in manifest["files"]}
    assert files["signals.db"]["check"] == "ok" and files["signals.db"]["user_version"] == 6
    with sqlite3.connect(folder / "signals.db") as copy:
        assert copy.execute("SELECT COUNT(*) FROM signals").fetchone()[0] == 5
    copy.close()
    assert (folder / "price_compare.csv").read_bytes() == (data / "price_compare.csv").read_bytes()
    assert json.loads((folder / backup.MANIFEST).read_text(encoding="utf-8"))["ok"] is True
    assert sorted(path.name for path in folder.iterdir()) == sorted([*files, backup.MANIFEST])
    # The sources: byte for byte as before, and no journal file left beside them.
    assert {path.name: path.read_bytes() for path in data.iterdir() if path.is_file()} == before
    assert not list(dest.glob(backup.PARTIAL + "*"))


def test_a_copy_taken_while_another_connection_writes_is_consistent(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    make_db(data / "signals.db", rows=1)
    writer = sqlite3.connect(data / "signals.db", check_same_thread=False)
    stop = threading.Event()

    def write() -> None:
        while not stop.is_set():
            with writer:
                writer.executemany("INSERT INTO signals (side) VALUES (?)", [("SELL",)] * 50)

    thread = threading.Thread(target=write)
    thread.start()
    try:
        manifest = backup.make_backup(backup.plan_for(data), tmp_path / "backups", NOW, free_space=free_space)
    finally:
        stop.set()
        thread.join()
        writer.close()
    assert manifest["ok"] is True
    with sqlite3.connect(Path(manifest["folder"]) / "signals.db") as copy:
        count = copy.execute("SELECT COUNT(*) FROM signals").fetchone()[0]
    copy.close()
    assert (count - 1) % 50 == 0  # whole transactions only


def test_a_broken_database_is_named_and_the_other_files_are_still_copied(tmp_path):
    data = data_folder(tmp_path)
    (data / "level_predictions.db").write_bytes(b"this is not a database" * 100)
    manifest = backup.make_backup(backup.plan_for(data), tmp_path / "backups", NOW, free_space=free_space)
    assert manifest["ok"] is False and manifest["error"] == "copy_failed"
    files = {entry["name"]: entry for entry in manifest["files"]}
    assert files["level_predictions.db"]["error"] == "copy_failed" and "DatabaseError" in files["level_predictions.db"]["detail"]
    assert files["signals.db"]["check"] == "ok" and (Path(manifest["folder"]) / "signals.db").is_file()


def test_a_json_file_caught_mid_write_is_read_again_once(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    path = data / "calendar_cache.json"
    path.write_text('{"events": [1, 2', encoding="utf-8")  # half written

    def finish_writing(_seconds: float) -> None:
        path.write_text('{"events": [1, 2]}', encoding="utf-8")

    manifest = backup.make_backup(backup.plan_for(data), tmp_path / "backups", NOW, free_space=free_space,
                                  pause=finish_writing)
    assert manifest["ok"] is True
    assert (Path(manifest["folder"]) / "calendar_cache.json").read_text(encoding="utf-8") == '{"events": [1, 2]}'
    path.write_text("{broken", encoding="utf-8")
    later = backup.make_backup(backup.plan_for(data), tmp_path / "backups", NOW + 60, free_space=free_space,
                               pause=lambda _s: None)
    assert later["ok"] is False and later["error"] == "invalid_json"


def test_no_backup_starts_without_room_on_the_disk(tmp_path):
    data = data_folder(tmp_path)
    dest = tmp_path / "backups"
    with pytest.raises(backup.BackupError) as raised:
        backup.make_backup(backup.plan_for(data), dest, NOW, free_space=lambda _p: 1024)
    assert raised.value.code == "disk_full"
    assert list(dest.iterdir()) == []


def test_the_folder_names_read_back_as_utc_times():
    assert backup.stamp(NOW) == "20261216T050000Z" and backup.stamp_time("20261216T050000Z") == NOW
    for name in ("20261216T050000", "notes", "20261316T050000Z", ".partial-20261216T050000Z"):
        assert backup.stamp_time(name) is None


# --- the clean-up ------------------------------------------------------------------------------------------


def fake_backup(dest: Path, at: float, ok: bool = True) -> Path:
    folder = dest / backup.stamp(at)
    folder.mkdir(parents=True)
    (folder / backup.MANIFEST).write_text(json.dumps({"ok": ok}), encoding="utf-8")
    return folder


def test_the_clean_up_keeps_a_backup_per_day_for_14_days_and_per_week_for_8_weeks(tmp_path):
    dest = tmp_path / "backups"
    for day in range(70):  # 70 days, two backups a day
        fake_backup(dest, NOW - day * DAY)
        fake_backup(dest, NOW - day * DAY - 3600)
    deleted = backup.prune(dest, NOW, keep_daily=14, keep_weekly=8)
    left = sorted((backup.stamp_time(path.name) for path in dest.iterdir()), reverse=True)
    days = {time.strftime("%Y-%m-%d", time.gmtime(at)) for at in left}
    assert len(left) == len(days)  # one per day at most, the newest of the day
    assert all(NOW - at < 14 * DAY for at in left[:14])  # the last 14 days
    assert 14 < len(left) <= 14 + 8 and len(deleted) == 140 - len(left)
    assert len({backup._iso_week(at) for at in left}) >= 8  # every one of the last 8 weeks has one


def test_the_clean_up_prefers_a_whole_backup_and_never_touches_other_things(tmp_path):
    dest = tmp_path / "backups"
    whole = fake_backup(dest, NOW - 7200)
    fake_backup(dest, NOW - 3600, ok=False)  # newer but not whole: kept as the newest, beside the whole one
    older_broken = fake_backup(dest, NOW - 5 * 3600, ok=False)
    (dest / "notes.txt").write_text("the owner's own file", encoding="utf-8")
    (dest / "20261201T000000Z").mkdir()  # no manifest: not ours to judge
    stale = dest / (backup.PARTIAL + backup.stamp(NOW - 2 * DAY))
    fresh = dest / (backup.PARTIAL + backup.stamp(NOW - 600))
    stale.mkdir()
    fresh.mkdir()
    backup.prune(dest, NOW, keep_daily=1, keep_weekly=0)
    names = {path.name for path in dest.iterdir()}
    assert whole.name in names and backup.stamp(NOW - 3600) in names and older_broken.name not in names
    assert {"notes.txt", "20261201T000000Z", fresh.name} <= names and stale.name not in names


# --- the server's thread ---------------------------------------------------------------------------------------


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def service(tmp_path: Path, clock: Clock, reports: list, plan=None) -> backup.BackupService:
    data = tmp_path / "data"
    if not data.exists():
        data_folder(tmp_path)
    make_plan = plan or (lambda: backup.plan_for(data))
    return backup.BackupService(make_plan, tmp_path / "backups", clock=clock,
                                report=lambda level, code, email=False, **values: reports.append((level, code, email, values)))


def test_a_backup_is_due_after_a_day_and_a_failure_is_tried_again_an_hour_later(tmp_path, monkeypatch):
    clock, reports = Clock(NOW), []
    keeper = service(tmp_path, clock, reports)
    assert keeper.due() is True
    assert keeper.run_once()["ok"] is True and reports == []
    status = keeper.status()
    assert status["last_ok"] == NOW and status["error"] is None and status["kept"] == 1 and status["enabled"] is True
    clock.now += 23 * 3600
    assert keeper.due() is False
    clock.now += 3600
    assert keeper.due() is True
    # The disk fills up: one alert (e-mailed), retries an hour apart, no second alert.
    monkeypatch.setattr(backup, "SPACE_MARGIN", 10**15)
    assert keeper.run_once() is None
    assert reports == [("warn", "backup_failed", True, {"reason": backup.REASONS["disk_full"]})]
    assert keeper.status()["error"] == "disk_full" and keeper.status()["last_ok"] == NOW
    clock.now += 1800
    assert keeper.due() is False
    clock.now += 1800
    assert keeper.due() is True
    keeper.run_once()
    assert len(reports) == 1
    # Room again: the next backup says so once, by e-mail too, since the failure was e-mailed.
    monkeypatch.setattr(backup, "SPACE_MARGIN", 0)
    clock.now += 3600
    assert keeper.run_once()["ok"] is True
    assert reports[1] == ("ok", "backup_back", True, {}) and keeper.status()["error"] is None


def test_the_last_backup_is_read_from_the_folder_at_start(tmp_path):
    clock, reports = Clock(NOW), []
    fake_backup(tmp_path / "backups", NOW - 3 * 3600)
    fake_backup(tmp_path / "backups", NOW - 3600, ok=False)
    keeper = service(tmp_path, clock, reports)
    keeper.load()
    assert keeper.status()["last_ok"] == NOW - 3 * 3600 and keeper.status()["kept"] == 2
    assert keeper.due() is False


def test_an_unexpected_error_is_an_alert_and_the_thread_goes_on(tmp_path):
    clock, reports = Clock(NOW), []

    def broken_plan() -> backup.Plan:
        raise RuntimeError("boom")

    keeper = service(tmp_path, clock, reports, plan=broken_plan)
    keeper._start_delay = 0
    keeper._check = 0.01
    stop = threading.Event()
    thread = threading.Thread(target=keeper.run, args=(stop,))
    thread.start()
    deadline = time.monotonic() + 5
    while not reports and time.monotonic() < deadline:
        time.sleep(0.01)
    stop.set()
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert reports[0] == ("warn", "backup_failed", True, {"reason": backup.REASONS["unexpected"]})
    assert keeper.status()["error"] == "unexpected"


def test_without_a_folder_the_service_is_off_and_does_nothing(tmp_path):
    keeper = backup.BackupService(lambda: backup.Plan(), None)
    assert keeper.enabled is False and keeper.due() is False and keeper.run_once() is None
    keeper.run(threading.Event())  # returns at once
    assert keeper.status() == {"enabled": False, "folder": None, "every_hours": 24.0, "last_ok": None,
                               "last_attempt": None, "error": None, "kept": 0}


def test_every_failure_reason_has_mongolian_words_and_the_alerts_exist():
    assert set(backup.REASONS) == {"disk_full", "folder", "copy_failed", "check_failed", "invalid_json", "unexpected"}
    for code, words in backup.REASONS.items():
        text = notify.alert_text("backup_failed", reason=words)
        assert words in text and any(0x0400 <= ord(letter) <= 0x04FF for letter in text), code
    assert "{" not in notify.alert_text("backup_back")


# --- the web app ---------------------------------------------------------------------------------------------


def unset_paths(tmp_path: Path) -> dict[str, str]:
    """The data paths the web tests' site fixture leaves at their defaults (the real data folder)."""
    return {name: str(tmp_path / "absent" / name)
            for name in ("level_predictions_path", "selective_model_path", "levelprob_model_path")}


def test_the_state_says_whether_backups_are_on(site, tmp_path):  # noqa: F811 - the fixture
    off = site(**unset_paths(tmp_path))
    with off.member() as client:
        state = client.get("/api/state").json()
    assert state["backup"]["enabled"] is False and state["backup"]["folder"] is None
    on = site(backup_dir=str(tmp_path / "backups"), **unset_paths(tmp_path))
    assert on.app.state.backup.enabled is True
    with on.member() as client:
        body = client.get("/api/state").json()["backup"]
    assert body["enabled"] is True and Path(body["folder"]) == (tmp_path / "backups").resolve()
    assert body["last_ok"] is None and body["error"] is None and body["every_hours"] == 24.0


def test_a_failed_backup_is_listed_with_the_feeds_alerts(site, tmp_path, monkeypatch):  # noqa: F811
    made = site(backup_dir=str(tmp_path / "backups"), **unset_paths(tmp_path))
    plan = made.app.state.backup._make_plan()
    assert all(source.is_relative_to(tmp_path) for _, source in plan.databases + plan.files)  # this test's files only
    monkeypatch.setattr(backup, "SPACE_MARGIN", 10**15)
    assert made.app.state.backup.run_once() is None
    alerts = made.feed.snapshot()["alerts"]
    assert alerts[0]["code"] == "backup_failed" and alerts[0]["level"] == "warn"
    assert backup.REASONS["disk_full"] in alerts[0]["text"]


def test_a_backup_gives_the_feed_a_new_version_so_open_pages_fetch_the_status(site, tmp_path):  # noqa: F811
    made = site(backup_dir=str(tmp_path / "backups"), **unset_paths(tmp_path))
    before = made.feed.tick()["v"]
    assert made.app.state.backup.run_once()["ok"] is True
    assert made.feed.tick()["v"] == before + 1 and made.feed.snapshot()["alerts"] == []  # a whole backup: no alert


# --- the script -------------------------------------------------------------------------------------------------


def test_the_script_makes_a_backup_lists_it_and_needs_a_folder(tmp_path, capsys):
    data = data_folder(tmp_path)
    settings = tmp_settings(tmp_path, journal_path=str(data / "signals.db"),
                            price_compare_path=str(data / "price_compare.csv"))
    assert backup_data.main([], settings) == 2
    dest = tmp_path / "copies"
    assert backup_data.main(["--dest", str(dest)], settings) == 0
    out = capsys.readouterr().out
    assert "signals.db" in out and "price_compare.csv" in out and "Whole:" in out
    copied = {entry["source"] for entry in json.loads(
        (backup.stored(dest)[0].path / backup.MANIFEST).read_text(encoding="utf-8"))["files"]}
    assert copied and all(Path(source).is_relative_to(tmp_path) for source in copied)
    assert backup_data.main(["--dest", str(dest), "--list"], settings) == 0
    assert "1 backups in" in capsys.readouterr().out and len(backup.stored(dest)) == 1
