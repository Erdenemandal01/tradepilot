"""GET /api/vol-cone-now («Одоогийн хэлбэлзэл», the cone's model version 3) in the web app, on the site fixture of
test_web.py: the route, the files beside the journal, the thread "volcone-now", the shutdown of the three cones and the
backup.

Every answer read here goes through ``check_shape`` of test_volcone_now_service.py. Every price is invented and every
file lies in tmp_path; an open interlock is a stand-in for the service's default one, so no test writes a hash file of
the pre-registration. What a test expects of another thread is waited for (waits.py), never slept for.
"""

from __future__ import annotations

import inspect
import json
import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from backend.app import backup, main, notify, volcone_service
from backend.app import volcone_daily_log as vl
from backend.app import volcone_daily_service as vds
from backend.app import volcone_now_prereg as pr
from backend.app import volcone_now_service as vns
from backend.app.config import Settings
from backend.app.volcone_store import CandleStore
from backend.tests import test_volcone_daily_web as web_2
from backend.tests.test_live import UP, opens_at, strict_json
from backend.tests.test_volcone import utc, walk_frame
from backend.tests.test_volcone_daily_log import row as log_row
from backend.tests.test_volcone_daily_service import daily_bytes, digest, floats, put
from backend.tests.test_volcone_daily_web import (
    CSV,
    NEWEST,
    NEXT_DAY,
    ORIGIN,
    THURSDAY,
    Nothing,
    beside_the_others,
    first_tick,
)
from backend.tests.test_volcone_now_service import KEY, check_shape, record, stored_rows
from backend.tests.test_web import (
    FRIDAY,
    PUBLIC_FILES,
    PUBLIC_ROUTES,
    SATURDAY,
    data_paths,
    site,  # noqa: F401 - the fixture
    walk,
)
from backend.tests.waits import PATIENCE, PROMPT, wait_for

ROUTE = "/api/vol-cone-now"
THREAD = "volcone-now"
FEED = ("fake", "XAUTEST")  # test_live.FakeSource
LOG, RECORD = "volcone_now.db", "volcone_now_record.json"
REAL_DATA = Path(__file__).resolve().parents[2] / "data"
DAY = 86400
OLDER = opens_at(0) - 110 * DAY  # with these days before the source's first candle there are 75 day prices at every T0
OTHER_ROUTES = (*web_2.OTHER_ROUTES, web_2.ROUTE)


def now_cone(client: TestClient, query: str = "") -> dict[str, Any]:
    """The route's answer: 200, strict JSON, in the shape of the contract."""
    response = client.get(ROUTE + query)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/json")
    return check_shape(strict_json(response.json()), FEED)


def looked(s: Any, client: TestClient) -> dict[str, Any]:
    """The answer after a new check (without the thread a request makes one only every 5 s)."""
    s.app.state.volcone_now.refresh()
    return now_cone(client)


def said(answer: dict[str, Any]) -> tuple[str, str | None]:
    return answer["status"], answer["reason"]


def open_interlock(monkeypatch: pytest.MonkeyPatch) -> None:
    """For the apps built from here on: the text is frozen. main.py builds the service as on the server, with its
    default interlock."""
    given = vns.VolConeNowService.__init__.__kwdefaults__
    assert given["prereg"] is pr.state
    monkeypatch.setitem(given, "prereg", lambda *, now: (KEY, None))


def put_files(folder: Path, **changes: Any) -> None:
    put(folder / CSV, daily_bytes(NEWEST))
    (folder / RECORD).write_text(json.dumps({**record(), **changes}), encoding="utf-8")


def fill_store(s: Any, cursor: int = FRIDAY) -> None:
    """Version 1's store as its own thread would have filled it: up to the source's newest closed candle."""
    older = walk_frame(110, start=OLDER, seed=9, price=4000.0)
    older[["open", "high", "low", "close"]] *= 4000.0 / float(older["close"].iloc[-1])
    until = opens_at(cursor - 1)
    frame = pd.concat([older, UP[UP["time"] < until]], ignore_index=True)
    s.app.state.volcone.store.add_history(frame, (OLDER, until), until + 3)


def live_site(site: Any, monkeypatch: pytest.MonkeyPatch, *real: str, **values: Any) -> tuple[Any, dict[str, Any]]:
    all_gone()
    return web_2.live_site(site, monkeypatch, *real, **values)


def running(name: str = THREAD) -> list[threading.Thread]:
    return web_2.running(name)


def all_gone() -> None:
    wait_for(lambda: not any(map(running, (THREAD, web_2.THREAD, "volcone"))))


# --- who may see it --------------------------------------------------------------------------------------------------


def test_the_route_needs_a_session_is_read_only_and_takes_no_parameter(site, monkeypatch, tmp_path):
    open_interlock(monkeypatch)
    put_files(tmp_path)
    s = site()
    s.load()
    fill_store(s)
    member = s.member()
    plain = now_cone(member)
    assert plain["points"]  # there is a band to protect
    for query in ("", "?horizon=1d", "?key=" + KEY, "?%00", "?token=1"):
        for stranger in (s.visitor(), s.with_token("nonsense"), s.with_token("1.1.1")):
            response = stranger.get(ROUTE + query)
            assert response.status_code == 401 and response.json() == {"detail": "login required"}, query
    for query in ("?horizon=5d", "?horizon=nonsense", "?lookback=10y&now=1", "?%00", "??"):
        assert now_cone(member, query) == plain, query
    assert [method for method, path, _ in walk(s.app.routes) if path == ROUTE] == ["GET"]
    # The answer asks the interlock, which reads files: it belongs on a worker thread, never on the event loop.
    endpoint, = (route.endpoint for _, path, route in walk(s.app.routes) if path == ROUTE)
    assert not inspect.iscoroutinefunction(endpoint)
    assert ("GET", ROUTE) not in PUBLIC_ROUTES
    assert not any("cone" in name for name in {*PUBLIC_FILES, *main.PUBLIC_STATIC})


# --- before the freeze -----------------------------------------------------------------------------------------------


def test_with_the_real_interlock_nothing_of_the_model_is_served(site, tmp_path):
    """The service main.py builds asks the real docs/prereg, before the owner's freeze and after it: the record here
    names an invented key, so it opens nothing either way."""
    put_files(tmp_path)
    s = site()
    member = s.member()
    for step in (lambda: None, lambda: (s.load(), fill_store(s))):  # by this PC's clock, then by the source's
        step()
        key, why = pr.state(now=int(s.feed.now()))
        answer = looked(s, member)
        assert answer["prereg"] == {"file": pr.FILE, "sha256": key, "reason": why}
        assert said(answer) == ("unavailable", why or "other_prereg")
        assert floats(answer) == [] and answer["size"] is None
        assert answer["data"]["last_date"] == "2026-11-17"  # dates and counts only
    assert not (tmp_path / LOG).exists()


# --- the files and the band ------------------------------------------------------------------------------------------


def test_the_paths_sit_beside_the_journal_and_neither_a_request_nor_a_start_makes_a_file(site, monkeypatch, tmp_path):
    before = {name: (REAL_DATA / name).exists() for name in (LOG, RECORD)}
    open_interlock(monkeypatch)
    s = site(cursor=THURSDAY)  # at an origin: with the live feed the row would be written now
    service = s.app.state.volcone_now
    assert Path(s.app.state.journal.path).parent == tmp_path
    assert (service.reader.path, service.log.path) == (tmp_path / CSV, tmp_path / LOG)
    assert service.record_file.path == tmp_path / RECORD
    assert service._candles is s.app.state.volcone.store and service.reader is not s.app.state.volcone_daily.reader
    assert service._live() is False  # the feed is not running: nothing may be written or evaluated for good
    member = s.member()
    assert said(now_cone(member)) == ("unavailable", "no_record")
    s.load()
    looked(s, member)
    assert not any(tmp_path.glob("*cone*")) and not (tmp_path / CSV).exists()  # version 1's store was not made either
    put_files(tmp_path)
    fill_store(s, THURSDAY)
    held = {name: digest(tmp_path / name) for name in (CSV, RECORD)}
    assert looked(s, member)["points"]
    with s.member() as client:  # start-up and shutdown of the app (the feed stays off: no thread)
        assert now_cone(client)["points"] and not service.running
    assert now_cone(member)["points"]
    assert [path.name for path in tmp_path.glob("*now*")] == [RECORD]
    assert {name: digest(tmp_path / name) for name in held} == held
    assert {name: (REAL_DATA / name).exists() for name in (LOG, RECORD)} == before


def test_with_a_key_a_record_and_the_stored_candles_the_route_gives_the_band(site, monkeypatch, tmp_path):
    open_interlock(monkeypatch)
    put_files(tmp_path)
    s = site()
    s.load()
    fill_store(s)
    answer = now_cone(s.member())  # one request, and nothing by hand
    # The feed's thread never runs on this app: the band of its closed candles is served as stale.
    assert said(answer) == ("stale", "feed_not_running")
    frame = s.feed.frame()
    newest = frame[frame["closed"].astype(bool)].iloc[-1]
    as_of = int(newest["time"]) + 900
    assert (answer["as_of"], answer["anchor"]) == (as_of, float(newest["close"]))
    assert answer["end_time"] == as_of + 3 * DAY  # from a Friday, over a weekend
    assert (answer["size"]["t0"], answer["size"]["next_t0"]) == (ORIGIN + DAY, ORIGIN + 4 * DAY)
    end = answer["end"]
    assert end["p025"] < end["p16"] < answer["anchor"] < end["p84"] < end["p975"]
    assert min(x for x in floats(answer) if x > 2) > 0.5 * answer["anchor"]  # the file's prices are near 40
    put_files(tmp_path, **record(passed=False))
    assert said(looked(s, s.member())) == ("not_passed", None)
    weekend = site(cursor=SATURDAY)
    weekend.load()
    put_files(tmp_path)
    answer = now_cone(weekend.member())
    assert said(answer) == ("market_closed", None)
    assert answer["opens_at"] == utc(2026, 11, 22, 23)  # Sunday 18:00 New York


# --- beside the others -----------------------------------------------------------------------------------------------


def test_every_other_answer_and_the_tick_are_what_they_were_without_it(site, monkeypatch, tmp_path):
    web_2.open_interlock(monkeypatch)
    open_interlock(monkeypatch)
    (tmp_path / "plain").mkdir()
    with monkeypatch.context() as patch:
        patch.setattr(main, "VolConeNowService", Nothing)
        plain = site(notify.NullNotifier(), **data_paths(tmp_path / "plain"))
    s = site(notify.NullNotifier())  # no e-mail thread, which would change an alert's words at a moment of its own

    def answers(made: Any) -> dict[str, Any]:
        member = made.member()
        found = {path: member.get(path) for path in OTHER_ROUTES}
        assert {path: response.status_code for path, response in found.items()} == dict.fromkeys(OTHER_ROUTES, 200)
        return {"tick": first_tick(made), **{path: response.json() for path, response in found.items()}}

    for made, folder in ((plain, tmp_path / "plain"), (s, tmp_path)):
        put_files(folder)
        made.load()
        fill_store(made)
    without = answers(plain)
    assert without[web_2.ROUTE]["horizons"]["1d"]["models"]["all"]["available"]  # version 2 has a band to lose
    assert answers(s) == without  # before anybody asked for the new cone
    assert now_cone(s.member())["points"]
    again = answers(s)
    assert again == without  # and after a band was worked out and served
    assert "vol-cone-now" not in json.dumps(again) and "volcone-now" not in json.dumps(again)


# --- the thread ------------------------------------------------------------------------------------------------------


def test_the_thread_runs_only_with_the_live_feed(site, monkeypatch):
    all_gone()
    s = site()
    with s.member() as client:
        now_cone(client)
        assert running() == [] and not s.app.state.volcone_now.running
    s, loops = live_site(site, monkeypatch)
    asked: list[str] = []
    service = s.app.state.volcone_now
    check = service._refresh
    monkeypatch.setattr(service, "refresh", lambda *args, **kwargs: asked.append("a whole check"))

    def look(*, write: bool, **kwargs: Any) -> None:
        asked.append(f"write={write}")
        check(write=write, **kwargs)

    monkeypatch.setattr(service, "_refresh", look)
    with s.member() as client:
        assert loops["volcone_now"].started.wait(PATIENCE)
        assert len(running()) == 1 and running()[0].daemon
        now_cone(client)
        assert set(asked) <= {"write=False"}  # rows are written by the thread, never by a request
    all_gone()
    assert loops["volcone_now"].threads == [THREAD]


def test_with_the_live_feed_an_origins_row_is_written_and_settled_from_version_1s_store(site, monkeypatch, tmp_path):
    """The whole wiring once: the feed's clock, state and frame, the files, the three threads and version 1's candles,
    whose store ends at 03:45 when the origin comes: the size waits for version 1's own thread."""
    web_2.open_interlock(monkeypatch)
    open_interlock(monkeypatch)
    monkeypatch.setattr(vds, "CHECK_SECONDS", 0.05)
    monkeypatch.setattr(volcone_service, "CHECK_SECONDS", 0.05)
    put_files(tmp_path)
    s, _ = live_site(site, monkeypatch, "feed", "volcone", "volcone_daily", "volcone_now", cursor=THURSDAY)
    fill_store(s, THURSDAY - 1)

    def forward(client: TestClient) -> tuple[int | None, int | None]:
        part = now_cone(client)["record"]["forward"]
        return part.get("rows"), part.get("n")

    with s.member() as client:
        answer = wait_for(lambda: (a := now_cone(client))["status"] == "ready" and a)
        assert (answer["as_of"], answer["size"]["t0"]) == (ORIGIN, ORIGIN)
        wait_for(lambda: forward(client) == (1, 0))
        assert s.app.state.volcone_now.running and len(running()) == 1
        s.source.cursor, s.source.clock.now = NEXT_DAY, float(ORIGIN + DAY + 3)
        s.feed.poll()  # a day later: the end of that row, and the next origin
        wait_for(lambda: forward(client) == (2, 1))
        assert client.get("/api/vol-cone").json()["model_version"] == 1
        assert client.get(web_2.ROUTE).json()["model_version"] == 2
    all_gone()
    assert not s.app.state.volcone_now.running
    rows = stored_rows(tmp_path / LOG)
    assert [(r["as_of"], r["made_at"], r["status"], r["close_time"]) for r in rows] == [
        (ORIGIN, ORIGIN + 3, "scored", ORIGIN + DAY), (ORIGIN + DAY, ORIGIN + DAY + 3, "pending", None),
    ]  # fmt: skip
    series = ("model_version", "horizon", "lookback", "source", "source_symbol", "prereg_sha256")
    assert {tuple(r[name] for name in series) for r in rows} == {(3, "1d", "all", *FEED, KEY)}
    others = stored_rows(tmp_path / web_2.LOG)
    assert len(others) == 6 and {r["model_version"] for r in others} == {2}  # version 2 wrote its own, and only its own


# --- the shutdown ----------------------------------------------------------------------------------------------------


def test_the_shutdown_ends_versions_2_and_3_before_version_1s_store_is_closed(site, monkeypatch):
    """A check of version 3 is under way when the server stops. The shutdown waits for its thread, closes this service,
    and only then stops and closes version 1's, whose store that check still reads."""
    s, loops = live_site(site, monkeypatch, "volcone_now")
    service, version_1 = s.app.state.volcone_now, s.app.state.volcone
    events: list[str] = []
    inside, joined = threading.Event(), threading.Event()
    stops: list[threading.Event] = []

    def run(stop: threading.Event) -> None:
        stops.append(stop)
        inside.set()
        stop.wait()
        assert joined.wait(PATIENCE), "the shutdown never waited for the thread"
        version_1.store.run(0)
        events.append("the last check has read version 1's store")

    monkeypatch.setattr(service, "run", run)
    wait = threading.Thread.join

    def join(thread: threading.Thread, timeout: float | None = None) -> None:
        if thread.name in (web_2.THREAD, THREAD, "volcone"):
            assert stops[0].is_set(), "waited for before it was told to stop"
            events.append(f"wait {timeout:g} s for {thread.name}")
            if thread.name == THREAD:
                joined.set()
            timeout = PATIENCE  # the order is tested here, not how fast this PC is
        wait(thread, timeout)

    monkeypatch.setattr(threading.Thread, "join", join)
    for name in ("volcone", "volcone_daily", "volcone_now"):
        made = getattr(s.app.state, name)
        monkeypatch.setattr(made, "close",
                            lambda close=made.close, name=name: (events.append(f"close {name}"), close()))  # fmt: skip
    with TestClient(s.app):
        assert inside.wait(PATIENCE) and loops["volcone"].started.wait(PATIENCE)
        assert events == []
    assert events == [
        "wait 2 s for volcone-daily", "close volcone_daily", "wait 2 s for volcone-now",
        "the last check has read version 1's store", "close volcone_now", "wait 2 s for volcone", "close volcone",
    ]  # fmt: skip


@pytest.mark.parametrize(("stuck", "closed"), [("volcone_now", ["volcone_daily"]), ("volcone_daily", ["volcone_now"]),
                                               ("volcone", ["volcone_daily", "volcone_now"])])  # fmt: skip
def test_a_thread_stuck_with_version_1s_store_leaves_it_open_and_the_stop_goes_on(site, monkeypatch, stuck, closed):
    """``close`` would queue for the store's lock behind it. The thread is a daemon: the shutdown leaves it and the
    store alone."""
    s, _ = live_site(site, monkeypatch, stuck)
    done: list[str] = []
    for name in ("volcone", "volcone_daily", "volcone_now"):
        made = getattr(s.app.state, name)
        monkeypatch.setattr(made, "close", lambda close=made.close, name=name: (done.append(name), close()))
    holding, leave = threading.Event(), threading.Event()

    def run(stop: threading.Event) -> None:
        with s.app.state.volcone.store._lock:
            holding.set()
            leave.wait(PATIENCE)

    monkeypatch.setattr(getattr(s.app.state, stuck), "run", run)
    left: list[threading.Thread] = []
    try:
        with TestClient(s.app):
            assert holding.wait(PATIENCE)
            left = running(stuck.replace("_", "-"))
            started = time.perf_counter()
        took = time.perf_counter() - started
        assert took < PROMPT and len(left) == 1 and left[0].is_alive() and left[0].daemon
        assert done == closed
    finally:
        leave.set()
        for thread in left:
            thread.join(PATIENCE)
    all_gone()


def test_the_three_services_are_closed_in_that_order_without_the_live_feed_too(site, monkeypatch):
    s = site()
    events: list[str] = []
    for name in ("volcone", "volcone_daily", "volcone_now"):
        made = getattr(s.app.state, name)
        monkeypatch.setattr(made, "close", lambda close=made.close, name=name: (events.append(name), close()))
    with s.visitor():
        assert events == []
    assert events == ["volcone_daily", "volcone_now", "volcone"]


# --- a service that is broken ----------------------------------------------------------------------------------------


def test_a_check_that_raises_stays_its_own_failure(site, monkeypatch, caplog):
    monkeypatch.setattr(vds, "CHECK_SECONDS", 0.01)
    s, _ = live_site(site, monkeypatch, "feed", "volcone", "volcone_daily", "volcone_now")
    checks: list[bool] = []

    def broken(write: bool) -> None:
        checks.append(write)
        raise RuntimeError("a stand-in that must not reach a page")

    monkeypatch.setattr(s.app.state.volcone_now, "_check", broken)
    with caplog.at_level(logging.ERROR, logger="tradepilot.volcone_now"), s.member() as client:
        beside_the_others(client)
        wait_for(lambda: len(checks) >= 3)  # the thread goes on after a failure
        assert said(now_cone(client)) == ("unavailable", "failed")
        assert "stand-in" not in client.get(ROUTE).text + client.get("/api/state").text
        assert client.get(web_2.ROUTE).json()["reason"] != "failed"  # version 2, whose class this service builds on
        assert len(running()) == 1
    all_gone()
    failed = [r for r in caplog.records if r.name == "tradepilot.volcone_now"]
    assert [r.getMessage() for r in failed] == ["volcone now: refresh failed"]  # once, not once a check
    assert failed[0].exc_info[0] is RuntimeError


def test_a_check_that_hangs_delays_neither_the_feed_nor_a_page_nor_the_stop(site, monkeypatch):
    s, _ = live_site(site, monkeypatch, "feed", "volcone", "volcone_daily", "volcone_now")
    hanging, leave, ended = threading.Event(), threading.Event(), threading.Event()

    def hang(*args: Any) -> None:
        hanging.set()
        leave.wait(PATIENCE)
        ended.set()

    monkeypatch.setattr(s.app.state.volcone_now, "_check", hang)
    left: list[threading.Thread] = []
    try:
        with s.member() as client:
            assert hanging.wait(PATIENCE)
            left = running()
            beside_the_others(client)
            assert said(now_cone(client)) == ("warming_up", None)  # nothing is claimed
            assert not ended.is_set()  # the feed came up and every page was answered while the check hung
            started = time.perf_counter()
        took = time.perf_counter() - started
        assert not ended.is_set() and took < PROMPT and len(left) == 1 and left[0].is_alive() and left[0].daemon
    finally:
        leave.set()
        for thread in left:
            thread.join(PATIENCE)
    all_gone()


# --- the backup ------------------------------------------------------------------------------------------------------


def test_the_backup_takes_the_log_and_the_record(tmp_path):
    """Neither could be made a second time. The daily file stays out, as before."""
    put_files(tmp_path)
    CandleStore(tmp_path / "volcone_candles.db", FEED).note_call(ORIGIN, (0, 900), 0, None)
    logs = {name: vl.ForecastLog(tmp_path / name, FEED) for name in (web_2.LOG, LOG)}
    logs[web_2.LOG].record([log_row(ORIGIN, prereg=KEY)])
    logs[LOG].record([log_row(ORIGIN, prereg=KEY, version=3)])  # and both stay open, as on the running server
    try:
        plan = backup.plan_from_settings(Settings(_env_file=None, **data_paths(tmp_path)))
        assert [name for name, _ in plan.databases] == ["volcone_candles.db", web_2.LOG, LOG]
        assert [name for name, _ in plan.files] == [RECORD]
        manifest = backup.make_backup(plan, tmp_path / "backups", float(ORIGIN), free_space=lambda _path: 10**12)
        assert manifest["ok"] is True
        folder = Path(manifest["folder"])
        assert json.loads((folder / RECORD).read_text(encoding="utf-8")) == record()
        db = sqlite3.connect(folder / LOG)
        assert db.execute("SELECT model_version, as_of FROM forecasts").fetchall() == [(3, ORIGIN)]
        db.close()
    finally:
        for log in logs.values():
            log.close()
