"""backend/app/volcone_daily_service.py: the thread logic of the cone's model version 2 with a fake clock, feed and
candle store (spec 2026-12-23, section 7).

Every price is invented and every file is in tmp_path; the owner's daily file is never read or looked for. No test
depends on how much real time passes (the one time budget at the end is a stopwatch around ``block``).
"""

from __future__ import annotations

import functools
import hashlib
import inspect
import json
import logging
import math
import os
import shutil
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd
import pytest

from backend.app import volcone_daily_file as vf
from backend.app import volcone_daily_log as vl
from backend.app import volcone_daily_prereg as pr
from backend.app import volcone_daily_service as vds
from backend.app.core import sessions
from backend.app.core import volcone as v1
from backend.app.core import volcone_daily as vd
from backend.app.volcone_store import CandleStore
from backend.tests.test_volcone import drop_closed, utc, walk_frame
from backend.tests.test_volcone_daily import record  # noqa: F401 - a fixture: the record of an invented walk
from backend.tests.test_volcone_daily_file import export
from backend.tests.test_volcone_daily_log import row as log_row
from backend.tests.test_volcone_daily_prereg import JSON, MD, freeze
from backend.tests.test_volcone_service import FakeSource, frame_at, imported
from backend.tests.test_volcone_service import World as OldWorld
from backend.tests.test_volcone_service import service as version_1

APP_DIR = Path(vds.__file__).resolve().parent
DAY = 86400
FEED = ("binance", "XAUUSDT")
KEY = "a" * 64  # the key of the ``record`` fixture
OTHER_KEY = "b" * 64
TRUTH_START = utc(2026, 1, 9)
ORIGIN = utc(2026, 1, 14, 4)  # a Wednesday 04:00 UTC: an origin of both horizons
END = {"1d": utc(2026, 1, 15, 4), "5d": utc(2026, 1, 21, 4)}
LAST_USED = utc(2026, 1, 5) // DAY  # a Monday; the file's newest row is the Tuesday after it and is never used
NO_KEY = [(None, "no_prereg"), (None, "prereg_changed"), (None, "code_changed")]
NO_RECORDS = {"walk", "transfer", "forward"}


@pytest.fixture(scope="module")
def truth() -> pd.DataFrame:
    """M15 candles of a feed that trades around the clock, 50 days."""
    return walk_frame(50, start=TRUTH_START, seed=61)


@functools.lru_cache(maxsize=None)
def daily_bytes(newest: int = LAST_USED + 1, seed: int = 1) -> bytes:
    """An invented export: one row per weekday from the first date to ``newest``, a random walk near 40."""
    days = [d for d in range(vd.FIRST_DATE, newest + 1) if (d + 3) % 7 < 5]
    steps = np.random.default_rng(seed).standard_normal(len(days)) * 0.006
    close = np.round(40.0 * np.exp(np.cumsum(steps - steps.mean())), 2).tolist()
    return export({d: (c, c, round(c * 1.02 + 0.01, 2), round(c * 0.98 - 0.01, 2)) for d, c in zip(days, close)})


def put(path: Path, raw: bytes, stamp: int = 1) -> None:
    path.write_bytes(raw)
    os.utime(path, ns=(stamp * 10**15, stamp * 10**15))


class Candles:
    """Version 1's store as the service uses it: ``run`` alone, over one verified range."""

    def __init__(self, frame: pd.DataFrame | None = None, verified: tuple[int, int] | None = None) -> None:
        self.frame = frame
        self.verified = verified
        self.error: Exception | None = None
        self.calls: list[tuple[int, int | None, int | None]] = []

    def run(self, at: int, *, since: int | None = None, before: int | None = None):
        self.calls.append((at, since, before))
        if self.error is not None:
            raise self.error
        if self.frame is None or self.verified is None or not self.verified[0] <= at < self.verified[1]:
            return None
        start, stop = self.verified
        lo, hi = max(start, since or start), min(stop, before or stop)
        rows = self.frame[(self.frame["time"] >= lo) & (self.frame["time"] < hi)].reset_index(drop=True)
        return rows, start, stop


class World:
    """A fake feed, clock, stopwatch and interlock, and the service's four paths in one folder."""

    def __init__(self, folder: Path, truth: pd.DataFrame | None, now: float = ORIGIN + 10, *, raw: bytes | None = None,
                 candles: Any = None) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.folder = folder
        self.now = now
        self.frame = None if truth is None else frame_at(truth, int(now), since=int(now) - 200 * 900)
        self.status = "ok"
        self.live = True
        self.ticks = 0.0
        self.prereg: Any = (KEY, None)
        self.candles = Candles() if candles is None else candles
        self.file, self.log, self.record = (folder / n for n in ("daily.csv", "volcone_daily.db", "record.json"))
        put(self.file, daily_bytes() if raw is None else raw)

    def interlock(self, *, now: float) -> tuple[str | None, str | None]:
        assert now == int(self.now)  # the service's own clock
        if isinstance(self.prereg, Exception):
            raise self.prereg
        return self.prereg(now) if callable(self.prereg) else self.prereg

    def service(self, **changes: Any) -> vds.VolConeDailyService:
        given: dict[str, Any] = dict(
            feed_status=lambda: self.status, feed=FEED, candles=self.candles, file_path=self.file, log_path=self.log,
            record_path=self.record, live=lambda: self.live, timer=lambda: self.ticks, prereg=self.interlock,
        )  # fmt: skip
        given.update(changes)
        frame = given.pop("frame", lambda: self.frame)
        return vds.VolConeDailyService(frame, given.pop("now", lambda: self.now), **given)

    def move(self, truth: pd.DataFrame, now: float) -> None:
        self.now = now
        self.frame = frame_at(truth, int(now), since=int(now) - 200 * 900)

    def rows(self) -> list[dict[str, Any]]:
        if not self.log.exists():
            return []
        db = sqlite3.connect(self.log)
        db.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in db.execute("SELECT * FROM forecasts ORDER BY id")]
        finally:
            db.close()


FROZEN = "frozen 2026-01-13 11:55:00 UTC"  # the day before ORIGIN


def prereg_copy(folder: Path, line: str | None = FROZEN) -> Path:
    """The real text and .json in a folder of the test, frozen there with ``line`` (None: not frozen)."""
    folder.mkdir()
    for path in (MD, JSON):
        shutil.copyfile(path, folder / path.name)
    if line is not None:
        freeze(folder, line)
    return folder


def seen(svc: vds.VolConeDailyService) -> dict[str, Any]:
    """The answer while the thread runs: from memory, no check; strict JSON (no NaN, no NumPy number)."""
    svc.running = True
    try:
        answer = svc.block()
    finally:
        svc.running = False
    assert json.loads(json.dumps(answer, allow_nan=False)) == answer
    return answer


def checked(svc: vds.VolConeDailyService, *, ok: bool = True) -> dict[str, Any]:
    svc.refresh()
    assert not ok or svc._failure is None, svc._failure
    return seen(svc)


def models(answer: dict[str, Any]) -> list[dict[str, Any]]:
    return [answer["horizons"][h]["models"][lookback] for h in ("1d", "5d") for lookback in ("all", "10y")]


def floats(value: Any) -> list[float]:
    if isinstance(value, dict):
        return [x for item in value.values() for x in floats(item)]
    if isinstance(value, list):
        return [x for item in value for x in floats(item)]
    return [value] if isinstance(value, float) else []


def assert_no_band(answer: dict[str, Any], why: str) -> None:
    assert answer["as_of"] is None and answer["anchor"] is None
    for horizon in answer["horizons"].values():
        assert horizon["end_time"] is None
    for model in models(answer):
        assert {k: v for k, v in model.items() if k != "record"} == {
            "available": False, "reason": why, "first_date": None, "last_date": None, "samples": 0, "separate": 0,
            "points": [], "end": None}  # fmt: skip


def assert_no_record(answer: dict[str, Any], why: str | None) -> None:
    for model in models(answer):
        assert model["record"] == {name: {"available": False, "reason": why} for name in NO_RECORDS}
    assert answer["record_file"] == {"available": False, "reason": why, "generated_at": None, "data_sha256": None,
                                     "data_last_date": None}


def has_band(answer: dict[str, Any]) -> bool:
    return all(m["available"] and m["end"] is not None and len(m["points"]) >= 2 for m in models(answer))


def digest(path: Path) -> tuple[str, int]:
    return hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns


# --- what is served ------------------------------------------------------------------------------------------------------


def test_the_constructor_opens_nothing(tmp_path, truth):
    world = World(tmp_path / "w", truth)
    world.file.unlink()
    svc = world.service()
    svc.close()
    assert list(world.folder.iterdir()) == [] and world.candles.calls == []


def test_the_answer_has_the_contracts_shape_and_the_cones_of_the_core(tmp_path, truth):
    world = World(tmp_path, truth)
    answer = checked(world.service())
    assert set(answer) == {"feed", "model_version", "model", "calendar", "status", "reason", "data", "as_of", "anchor",
                           "opens_at", "record_file", "prereg", "horizons"}  # fmt: skip
    assert (answer["status"], answer["reason"], answer["opens_at"]) == ("ready", None, None)
    assert answer["feed"] == {"source": "binance", "symbol": "XAUUSDT", "timeframe": "M15"}
    assert (answer["model_version"], answer["model"], answer["calendar"]) == (2, "volcone-daily", sessions.CALENDAR_LABEL)
    assert answer["prereg"] == {"file": "2026-12-23-volcone-v2-daily.md", "sha256": KEY, "reason": None}
    file = vf.parse(daily_bytes(), today=LAST_USED + 9)
    assert answer["data"] == {
        "source": "investing.com", "symbol": "XAU/USD", "timeframe": "D1", "reason": None, "detail": None,
        "sha256": hashlib.sha256(daily_bytes()).hexdigest(), "rows": len(file.day), "used_rows": len(file.day) - 1,
        "sunday_rows": 0, "first_date": "1974-12-31", "last_date": "2026-01-05", "first_year": 1975, "age_days": 9,
        "old": False}  # fmt: skip
    anchor = float(truth["close"][truth["time"] == ORIGIN - 900].iloc[0])
    assert (answer["as_of"], answer["anchor"]) == (ORIGIN, anchor)
    expected = vd.cones(file.daily, as_of=ORIGIN, anchor=anchor)
    assert set(answer["horizons"]) == {"1d", "5d"}
    for horizon, k, gate in (("1d", 1, (300, 52)), ("5d", 5, (150, 52))):
        got = answer["horizons"][horizon]
        assert set(got) == {"sessions", "end_time", "next_origin", "gate", "models"}
        assert (got["sessions"], got["end_time"]) == (k, END[horizon])
        assert got["gate"] == {"min_scored": gate[0], "min_weeks": gate[1]}
        assert got["next_origin"] == {"1d": ORIGIN + DAY, "5d": END["5d"]}[horizon]
        assert set(got["models"]) == {"all", "10y"}
        for lookback, model in got["models"].items():
            core = expected["horizons"][horizon]["models"][lookback]
            assert set(model) == {"available", "reason", "first_date", "last_date", "samples", "separate", "points",
                                  "end", "record"}  # fmt: skip
            assert model["available"] is True and model["reason"] is None and len(model["points"]) == k + 1
            for name in ("samples", "separate", "points", "end"):
                assert model[name] == core[name], name
            assert (model["first_date"], model["last_date"]) == (vf.iso(core["first_date"]), "2026-01-05")
            assert set(model["record"]) == NO_RECORDS


def test_no_price_of_the_file_leaves_the_server(tmp_path, truth):
    """The file's prices are near 40 here and the feed's near 3,000: a level of the file would stand out."""
    answer = checked(World(tmp_path, truth).service())
    numbers = [x for x in floats(answer) if x > 1]
    assert len(numbers) > 40 and min(numbers) > 0.5 * answer["anchor"] and max(numbers) < 2 * answer["anchor"]


def test_nothing_is_written_while_the_live_feed_does_not_run(tmp_path, truth):
    world = World(tmp_path, truth)
    world.live = False
    before = digest(world.file)
    svc = world.service()
    assert checked(svc)["status"] == "ready"
    svc.close()
    assert list(tmp_path.iterdir()) == [world.file] and digest(world.file) == before


def test_a_request_without_the_thread_checks_at_most_every_5_s_and_never_writes(tmp_path, truth):
    world = World(tmp_path, truth)  # the feed is live, at an origin: the thread would write here
    asked = []
    svc = world.service(frame=lambda: asked.append(1) or world.frame)
    for _ in range(3):
        assert svc.block()["status"] == "ready"
    assert len(asked) == 1
    world.ticks += vds.CHECK_SECONDS - 0.01
    svc.block()
    assert len(asked) == 1
    world.ticks += 0.01
    svc.block()
    assert len(asked) == 2
    assert list(tmp_path.iterdir()) == [world.file]
    svc.running = True  # with the thread a request never checks at all
    world.ticks += 1000
    svc.block()
    assert len(asked) == 2
    svc.running = False
    svc.refresh()  # the thread's own check does write
    assert len(world.rows()) == 4


def test_a_first_check_that_fails_is_not_repeated_by_every_request(tmp_path, truth):
    world = World(tmp_path, truth)
    calls = []

    def now() -> float:
        calls.append(1)
        if len(calls) < 6:
            raise RuntimeError("no clock")
        return world.now

    svc = world.service(now=now)
    assert (svc.block()["status"], svc.block()["reason"]) == ("unavailable", "failed")
    assert len(calls) == 3  # one check, two answers
    world.ticks += 5
    for _ in range(2):
        svc.block()
    assert len(calls) == 6 and svc._state is None  # the second check failed too
    world.ticks += 5
    assert svc.block()["status"] == "ready"


# --- without a key ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("prereg", [*NO_KEY, RuntimeError("the interlock broke")], ids=str)
def test_without_a_key_there_is_no_band_no_record_and_no_row_anywhere(tmp_path, truth, record, prereg, monkeypatch, caplog):  # noqa: F811
    """Everything else is as good as it can be: a live feed at an origin, an accepted file, a good record, a due row."""
    caplog.set_level(logging.DEBUG)
    world = World(tmp_path, truth)
    world.record.write_text(json.dumps(record), encoding="utf-8")
    old = vl.ForecastLog(world.log, FEED)
    old.record([log_row(ORIGIN - DAY, prereg=KEY)])  # ended at this very origin
    old.close()
    world.candles = Candles(truth, (TRUTH_START, ORIGIN))
    before = {path: digest(path) for path in tmp_path.iterdir()}

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("nothing of the model may be worked out or read before the freeze")

    for name in ("cones", "returns_model", "settle", "check_record", "walk"):
        monkeypatch.setattr(vd, name, forbidden)
    for name in ("due", "summary", "freeze", "record", "settle", "give_up"):
        monkeypatch.setattr(vl.ForecastLog, name, forbidden)
    world.prereg = prereg
    why = prereg[1] if isinstance(prereg, tuple) else "prereg_changed"
    svc = world.service()
    for _ in range(3):
        answer = checked(svc)
        assert (answer["status"], answer["reason"]) == ("unavailable", why)
        assert answer["prereg"] == {"file": pr.FILE, "sha256": None, "reason": why}
        assert_no_band(answer, why)
        assert_no_record(answer, why)
        assert floats(answer) == []  # not one price, share or interval
        world.now += 5
        world.ticks += 5
    assert answer["data"]["last_date"] == "2026-01-05" and answer["data"]["reason"] is None  # dates and counts only
    assert svc._cone is None and svc._summary is None and svc._state["cone"] is None and svc._state["record"] is None
    assert {path: digest(path) for path in tmp_path.iterdir()} == before
    assert world.candles.calls == [] and caplog.records == []


def test_the_real_interlock_decides_before_and_after_the_freeze(tmp_path, truth):
    folder = prereg_copy(tmp_path / "prereg", None)
    world = World(tmp_path / "w", truth)
    world.prereg = lambda now: pr.state(folder, now=now)
    svc = world.service()
    answer = checked(svc)
    assert (answer["status"], answer["reason"]) == ("unavailable", "no_prereg") and world.rows() == []
    assert_no_band(answer, "no_prereg")
    freeze(folder, FROZEN)  # the owner's act, in this test's own folder
    answer = checked(svc)
    key = pr.state(folder)[0]
    assert key is not None and answer["prereg"]["sha256"] == key and answer["status"] == "ready" and has_band(answer)
    assert {r["prereg_sha256"] for r in world.rows()} == {key}
    with (folder / pr.FILE).open("a", encoding="utf-8") as text:
        text.write("one more line\n")
    answer = seen(svc)  # before the thread's next check
    assert (answer["status"], answer["reason"]) == ("unavailable", "prereg_changed")
    assert_no_band(answer, "prereg_changed")
    assert_no_record(answer, "prereg_changed")


def test_a_text_held_for_a_moment_costs_one_check_and_not_the_origin(tmp_path, truth, monkeypatch):
    """Another program holds the text during the first check of the run: 5 s later the rows of the origin are written."""
    folder = prereg_copy(tmp_path / "prereg")
    world = World(tmp_path / "w", truth)
    world.prereg = lambda now: pr.state(folder, now=now)
    svc = world.service()
    real = Path.read_bytes

    def locked(path: Path) -> bytes:
        if path == folder / pr.FILE:
            raise PermissionError(13, "Permission denied")
        return real(path)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", locked)
        answer = checked(svc)
    assert (answer["status"], answer["reason"]) == ("unavailable", "prereg_changed") and world.rows() == []
    world.now += 5
    assert has_band(checked(svc)) and {r["made_at"] for r in world.rows()} == {ORIGIN + 15} and len(world.rows()) == 4


def test_before_the_time_of_the_freeze_there_is_no_band_and_no_row(tmp_path, truth):
    """12:00 in Ulaanbaatar written as UTC: the freeze lies eight hours ahead of the origin it would log."""
    folder = prereg_copy(tmp_path / "prereg", "frozen 2026-01-14 11:55:00 UTC")
    world = World(tmp_path / "w", truth)
    world.prereg = lambda now: pr.state(folder, now=now)
    svc = world.service()
    answer = checked(svc)
    assert (answer["status"], answer["reason"]) == ("unavailable", "frozen_later")
    assert answer["prereg"] == {"file": pr.FILE, "sha256": None, "reason": "frozen_later"}
    assert_no_band(answer, "frozen_later")
    assert_no_record(answer, "frozen_later")
    assert floats(answer) == [] and world.rows() == [] and not world.log.exists()
    world.move(truth, utc(2026, 1, 14, 11, 55))
    assert has_band(checked(svc)) and world.rows() == []  # the time has come: a band, and rows from the next origin on
    world.move(truth, ORIGIN + DAY + 10)
    checked(svc)
    assert {(r["horizon"], r["as_of"]) for r in world.rows()} == {("1d", ORIGIN + DAY)}


def test_the_default_interlock_is_the_real_one():
    assert inspect.signature(vds.VolConeDailyService).parameters["prereg"].default is pr.state


@pytest.mark.parametrize("lost", [*NO_KEY, RuntimeError("the interlock broke")], ids=str)
def test_a_lost_key_takes_the_band_and_the_records_away_at_once(tmp_path, truth, record, lost):  # noqa: F811
    world = World(tmp_path, truth)
    world.record.write_text(json.dumps(record), encoding="utf-8")
    svc = world.service()
    good = checked(svc)
    assert has_band(good) and good["record_file"]["available"]
    world.prereg = lost
    why = lost[1] if isinstance(lost, tuple) else "prereg_changed"
    for answer in (seen(svc), checked(svc)):  # before the next check, and after it
        assert (answer["status"], answer["reason"]) == ("unavailable", why)
        assert_no_band(answer, why)
        assert_no_record(answer, why)
        assert floats(answer) == []
    assert svc._cone is None and svc._state["cone"] is None and svc._state["summary"] is None
    rows = world.rows()
    world.move(truth, ORIGIN + DAY + 10)  # the next origin, and the end of a row
    checked(svc)
    assert world.rows() == rows
    world.prereg = (KEY, None)
    assert has_band(checked(svc))


def test_a_new_key_starts_new_series_and_never_shows_what_the_old_key_made(tmp_path, truth, record):  # noqa: F811
    world = World(tmp_path, truth)
    world.record.write_text(json.dumps(record), encoding="utf-8")
    svc = world.service()
    assert checked(svc)["horizons"]["1d"]["models"]["all"]["record"]["forward"]["rows"] == 1
    world.prereg = (OTHER_KEY, None)
    answer = seen(svc)  # the band in memory was made under the old key
    assert (answer["status"], answer["prereg"]["sha256"]) == ("warming_up", OTHER_KEY)
    assert_no_band(answer, "warming_up")
    assert floats(answer) == [] and not answer["record_file"]["available"]
    world.move(truth, ORIGIN + 20 * 60)  # no origin
    answer = checked(svc)
    assert has_band(answer) and answer["record_file"]["reason"] == "other_prereg"
    forward = answer["horizons"]["1d"]["models"]["all"]["record"]["forward"]
    assert (forward["rows"], forward["other_prereg"]) == (0, 1)
    # a row of the old text is not settled by the new one's rule: it waits for its own
    world.move(truth, END["1d"] + 1000)
    world.candles.frame, world.candles.verified = truth, (TRUTH_START, END["1d"])
    checked(svc)
    assert world.candles.calls == [] and {r["status"] for r in world.rows()} == {"pending"}
    world.prereg = (KEY, None)
    checked(svc)
    assert {r["horizon"]: r["status"] for r in world.rows()} == {"1d": "scored", "5d": "pending"}


# --- the forward rows --------------------------------------------------------------------------------------------------------


def test_the_rows_of_an_origin_are_the_served_band(tmp_path, truth):
    world = World(tmp_path, truth)
    answer = checked(world.service())
    rows = world.rows()
    assert sorted((r["horizon"], r["lookback"]) for r in rows) == [("1d", "10y"), ("1d", "all"), ("5d", "10y"), ("5d", "all")]
    for row in rows:
        model = answer["horizons"][row["horizon"]]["models"][row["lookback"]]
        assert (row["source"], row["source_symbol"], row["timeframe"]) == (*FEED, "M15")
        assert (row["model_version"], row["prereg_sha256"], row["status"]) == (2, KEY, "pending")
        assert (row["as_of"], row["made_at"], row["end_time"]) == (ORIGIN, ORIGIN + 10, END[row["horizon"]])
        assert row["anchor"] == answer["anchor"] and {k: row[k] for k in vd.PRICE_KEYS} == model["end"]
        assert (row["samples"], row["separate"]) == (model["samples"], model["separate"])
        assert (vf.iso(row["first_date"]), vf.iso(row["last_date"])) == (model["first_date"], model["last_date"])
        assert row["data_sha256"] == answer["data"]["sha256"] and row["sessions"] == vd.HORIZONS[row["horizon"]]


CASES = {  # name -> (seconds after the origin, changes, rows expected)
    "at once": (0, {}, 4),
    "59 s": (59, {}, 4),
    "exactly 60 s": (60, {}, 4),
    "half a second more": (60.5, {}, 0),
    "61 s": (61, {}, 0),
    "a day with a 1d origin only": (DAY + 10, {}, 2),
    "a quarter hour later": (910, {}, 0),
    "a quarter hour earlier": (-890, {}, 0),
    "the feed is late": (10, {"status": "late"}, 0),
    "the feed is down": (10, {"status": "down"}, 0),
    "the feed is starting": (10, {"status": "starting"}, 0),
    "the feed does not run": (10, {"live": False}, 0),
    "a Saturday": (3 * DAY + 10, {}, 0),
    "a Sunday": (4 * DAY + 10, {}, 0),
}


@pytest.mark.parametrize("name", CASES)
def test_a_row_is_written_only_within_60_s_of_an_origin_with_a_live_ok_feed(tmp_path, truth, name):
    after, changes, expected = CASES[name]
    world = World(tmp_path, truth, ORIGIN + after)
    for key, value in changes.items():
        setattr(world, key, value)
    checked(world.service())
    rows = world.rows()
    assert len(rows) == expected
    assert all(r["as_of"] == ORIGIN + (DAY if after > DAY else 0) for r in rows)
    assert all(0 <= r["made_at"] - r["as_of"] <= 60 for r in rows)
    if not expected:
        assert not world.log.exists()


def test_no_row_on_a_holiday(tmp_path):
    christmas = utc(2025, 12, 25, 4)
    feed = walk_frame(4, start=christmas - 2 * DAY, seed=62)
    for number, (now, expected) in enumerate(((christmas + 10, 0), (christmas + DAY + 10, 2))):
        world = World(tmp_path / str(number), feed, now, raw=daily_bytes(utc(2025, 12, 23) // DAY))
        answer = checked(world.service())
        assert len(world.rows()) == expected and answer["status"] == ("ready" if expected else "market_closed")


def test_the_60_s_and_made_at_use_the_clock_after_the_file_and_the_cones(tmp_path, truth, monkeypatch):
    """A check that starts 40 s after the origin and takes 25 s until the write is 65 s late: no row, and never a row
    with the time of the check's start."""
    real = vd.cones
    for number, (delay, stamps) in enumerate(((0, {40}), (15, {55}), (20, {60}), (25, set()))):
        world = World(tmp_path / str(number), truth, ORIGIN + 40)

        def slow(*args: Any, **kwargs: Any) -> Any:
            world.now += delay
            return real(*args, **kwargs)

        monkeypatch.setattr(vd, "cones", slow)
        checked(world.service())
        assert {r["made_at"] - ORIGIN for r in world.rows()} == stamps


def test_a_clock_behind_the_candles_writes_when_it_reaches_the_origin(tmp_path, truth):
    world = World(tmp_path, truth, ORIGIN + 1)
    world.now = ORIGIN - 2  # the feed already calls the candle closed
    svc = world.service()
    assert checked(svc)["as_of"] == ORIGIN and world.rows() == []
    world.now = ORIGIN + 3
    checked(svc)
    assert {r["made_at"] - r["as_of"] for r in world.rows()} == {3}


def test_a_check_every_5_s_writes_the_rows_once_and_a_restart_does_not_write_them_again(tmp_path, truth, monkeypatch):
    world = World(tmp_path, truth, ORIGIN + 3)
    calls = []
    real = vl.ForecastLog.record
    monkeypatch.setattr(vl.ForecastLog, "record", lambda self, rows: calls.append(len(rows)) or real(self, rows))
    svc = world.service()
    for _ in range(4):
        checked(svc)
        world.now += 5
    svc.close()
    assert calls == [4]
    first = world.rows()
    checked(world.service())
    assert calls == [4, 4] and world.rows() == first and {r["made_at"] for r in first} == {ORIGIN + 3}


def test_a_locked_log_is_tried_again_while_the_60_s_last(tmp_path, truth, monkeypatch):
    monkeypatch.setattr(vl, "BUSY_SECONDS", 0.0)  # do not wait for the lock in real time
    for number, (free_after, stamps) in enumerate(((ORIGIN + 45, {45}), (ORIGIN + 65, set()))):
        world = World(tmp_path / str(number), truth, ORIGIN + 35)
        vl.ForecastLog(world.log, FEED).record([log_row(ORIGIN - 30 * DAY, prereg=OTHER_KEY)])
        other = sqlite3.connect(world.log, isolation_level=None)
        other.execute("BEGIN IMMEDIATE")
        svc = world.service()
        answer = checked(svc, ok=False)
        assert "OperationalError" in svc._failure and answer["status"] == "ready" and has_band(answer)
        while world.now < free_after:
            world.now += 5
            if world.now >= free_after:
                other.execute("ROLLBACK")
                other.close()
            svc.refresh()
        assert {r["made_at"] - ORIGIN for r in world.rows() if r["prereg_sha256"] == KEY} == stamps


def test_a_log_that_could_only_be_opened_for_reading_is_opened_again_while_the_60_s_last(tmp_path, truth, monkeypatch):
    world = World(tmp_path, truth)
    vl.ForecastLog(world.log, FEED).record([log_row(ORIGIN - 30 * DAY, prereg=OTHER_KEY)])
    svc = world.service()
    real = vl.ForecastLog._open
    with monkeypatch.context() as patch:
        patch.setattr(vl.ForecastLog, "_open", lambda self, mode: real(self, "ro"))  # what SQLite does without a word
        assert has_band(checked(svc, ok=False)) and "record: OperationalError" in svc._failure
    world.now += 5
    checked(svc)
    assert [r["made_at"] - ORIGIN for r in world.rows() if r["prereg_sha256"] == KEY] == [15] * 4


# --- settling ------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("status", ["late", "down", "starting"])
def test_due_rows_are_settled_whatever_the_feed_does_now(tmp_path, truth, status):
    """Their candles lie in version 1's store: only new rows need a feed that is ok."""
    world = World(tmp_path, truth, candles=Candles(truth, (TRUTH_START, END["1d"])))
    svc = world.service()
    checked(svc)
    world.move(truth, END["1d"] + 10)  # also an origin
    world.status = status
    checked(svc)
    assert sorted((r["horizon"], r["status"]) for r in world.rows()) == [("1d", "scored")] * 2 + [("5d", "pending")] * 2


def test_waiting_rows_of_an_earlier_text_do_not_hold_up_the_present_one(tmp_path, truth, monkeypatch):
    monkeypatch.setattr(vl, "DUE_ROWS", 2)
    world = World(tmp_path, truth, ORIGIN + 500, candles=Candles(truth, (TRUTH_START, ORIGIN)))
    log = vl.ForecastLog(world.log, FEED)
    log.record([log_row(ORIGIN - k * DAY, prereg=OTHER_KEY) for k in (5, 6, 7)] + [log_row(ORIGIN - DAY, prereg=KEY)])
    log.close()
    checked(world.service())
    assert {r["prereg_sha256"]: r["status"] for r in world.rows()} == {OTHER_KEY: "pending", KEY: "scored"}


def test_due_rows_are_settled_from_the_verified_candles_and_counted(tmp_path, truth):
    world = World(tmp_path, truth, candles=Candles(truth, (TRUTH_START, ORIGIN)))
    svc = world.service()
    checked(svc)
    assert world.candles.calls == []  # nothing was due
    world.move(truth, END["1d"] + 3)
    world.candles.verified = (TRUTH_START, END["1d"] - 900)  # the last candle is not in the store yet
    checked(svc)
    assert world.candles.calls == [(ORIGIN - 900, ORIGIN - 900, END["1d"])] * 2
    assert {r["status"] for r in world.rows()} == {"pending"}
    world.candles.verified = (TRUTH_START, END["1d"])
    answer = checked(svc)
    path = truth[(truth["time"] >= ORIGIN) & (truth["time"] < END["1d"])]
    for row in world.rows():
        if row["as_of"] != ORIGIN or row["horizon"] == "5d":
            assert row["status"] == "pending"
            continue
        close = float(path["close"].iloc[-1])
        assert (row["status"], row["close_price"], row["close_time"]) == ("scored", close, END["1d"])
        assert row["settled_at"] == END["1d"] + 3 and row["path_complete"] == 1
        assert (row["path_high"], row["path_low"]) == (float(path["high"].max()), float(path["low"].min()))
        assert row["inside68"] == int(row["p16"] <= close <= row["p84"])
        assert row["inside95"] == int(row["p025"] <= close <= row["p975"])
        forward = answer["horizons"]["1d"]["models"][row["lookback"]]["record"]["forward"]
        assert forward["available"] and forward["reason"] is None and forward["evaluation"] is None
        assert (forward["rows"], forward["n"], forward["pending"], forward["unscorable"]) == (2, 1, 1, 0)
        assert (forward["inside68"], forward["inside95"]) == (row["inside68"], row["inside95"])
    checked(svc)
    assert len(world.candles.calls) == 4  # a settled row is not looked at again
    assert svc._looks == {}


def test_a_missing_anchor_or_last_candle_in_a_verified_range_is_unscorable(tmp_path, truth):
    for number, gone in enumerate((ORIGIN - 900, END["1d"] - 900)):
        world = World(tmp_path / str(number), truth, candles=Candles(truth[truth["time"] != gone], (TRUTH_START, END["1d"])))
        svc = world.service()
        checked(svc)
        world.move(truth, END["1d"] + 100)
        answer = checked(svc)
        assert {(r["status"], r["reason"]) for r in world.rows() if r["horizon"] == "1d"} == {("unscorable", "no_candles")}
        forward = answer["horizons"]["1d"]["models"]["all"]["record"]["forward"]
        assert (forward["rows"], forward["n"], forward["unscorable"]) == (1, 0, 1)
    empty = World(tmp_path / "empty", truth, candles=Candles(truth[:0], (TRUTH_START, END["1d"])))
    svc = empty.service()
    checked(svc)
    empty.move(truth, END["1d"] + 100)
    checked(svc)
    assert {r["reason"] for r in empty.rows() if r["horizon"] == "1d"} == {"no_candles"}


def test_a_40_day_stop_gives_no_row_up_and_version_1s_own_fill_brings_the_candles(tmp_path, truth):
    """The defect of the first draft: the row was dropped at the first check after the stop, seconds before version 1's
    real candle store had filled the gap."""
    v1_folder = tmp_path / "v1"

    def both(now: int) -> tuple[Any, World, vds.VolConeDailyService]:
        old_world = OldWorld(now, frame_at(truth, now, since=now - 50 * 900))
        old = version_1(v1_folder, old_world, FakeSource(truth), prereg=(None, "no_prereg"))
        world = World(tmp_path / "v2", truth, now, candles=old.store)
        return (old, old_world), world, world.service()

    (old, _), world, svc = both(ORIGIN + 10)
    old.refresh()
    checked(svc)
    assert len(world.rows()) == 4
    svc.close()
    old.close()

    start = ORIGIN + 40 * DAY  # both horizons ended more than 30 days ago
    assert start > END["5d"] + vd.GIVE_UP_DAYS * DAY
    (old, old_world), world, svc = both(start)
    checked(svc)  # this thread is first: the store holds nothing new yet
    old.refresh()
    checked(svc)
    assert [r["status"] for r in world.rows() if r["as_of"] == ORIGIN] == ["pending"] * 4
    checks = 0
    while any(r["status"] == "pending" for r in world.rows() if r["as_of"] == ORIGIN):
        checks += 1
        assert checks < 10, "version 1's store closes a 40-day gap in a few history calls"
        old_world.now = world.now = world.now + 5
        old.refresh()
        checked(svc)
    rows = {(r["horizon"], r["lookback"]): r for r in world.rows() if r["as_of"] == ORIGIN}
    assert len(rows) == 4 and {r["status"] for r in rows.values()} == {"scored"}
    for (horizon, _), row in rows.items():
        assert row["close_price"] == float(truth["close"][truth["time"] == END[horizon] - 900].iloc[0])
    svc.close()
    old.close()


def test_a_row_is_given_up_only_after_30_days_and_a_day_of_looks_of_one_run(tmp_path, truth, monkeypatch):
    assert vd.GIVE_UP_LOOKS * vds.CHECK_SECONDS == DAY
    monkeypatch.setattr(vd, "GIVE_UP_LOOKS", 6)
    world = World(tmp_path, truth)  # the store never verifies anything
    svc = world.service()
    checked(svc)
    late = END["1d"] + vd.GIVE_UP_DAYS * DAY
    world.move(truth, late - 5)
    for _ in range(10):  # looks enough, but one moment short of the 30 days
        checked(svc)
    assert {r["status"] for r in world.rows()} == {"pending"} and len(svc._looks) == 4
    svc.close()

    asked = []
    real = vl.ForecastLog.give_up
    monkeypatch.setattr(vl.ForecastLog, "give_up", lambda *a, **k: asked.append(a[1]) or real(*a, **k))
    svc = world.service()  # a restart counts from nothing
    world.move(truth, late + 5)
    for _ in range(3):
        checked(svc)
    world.candles.error = sqlite3.OperationalError("database is locked")
    for _ in range(20):  # a store that cannot be read is not looked at
        svc.refresh()
    world.candles.error = None
    for _ in range(2):
        checked(svc)
    assert {r["status"] for r in world.rows()} == {"pending"} and set(svc._looks.values()) == {5}
    assert asked == []  # the log is not even asked before (it would open a write every 5 s)
    checked(svc)
    rows = world.rows()
    assert {(r["horizon"], r["status"], r["reason"]) for r in rows} == {
        ("1d", "unscorable", "not_verified"), ("5d", "pending", None)}  # the 5d rows ended six days later
    assert len(svc._looks) == 4
    checked(svc)
    assert len(svc._looks) == 2


def test_the_stores_failure_costs_neither_the_band_nor_the_rows(tmp_path, truth):
    world = World(tmp_path, truth, candles=Candles(truth, (TRUTH_START, END["1d"] + DAY)))
    svc = world.service()
    checked(svc)
    world.candles.error = RuntimeError("volcone_candles.db has schema 9")
    world.move(truth, END["1d"] + 10)  # rows are due, and the next origin is here
    answer = checked(svc, ok=False)
    assert "settle_row: RuntimeError" in svc._failure
    assert answer["status"] == "ready" and has_band(answer)
    rows = world.rows()
    assert len(rows) == 6 and {r["status"] for r in rows} == {"pending"} and svc._looks == {}
    world.candles.error = None
    checked(svc)
    assert {r["status"] for r in world.rows() if r["end_time"] == END["1d"]} == {"scored"}


def test_one_bad_row_never_stops_the_others(tmp_path, truth):
    class Partly(Candles):
        def run(self, at: int, **limits: int | None):
            if at == ORIGIN - 900:
                raise ValueError("one row's candles cannot be read")
            return super().run(at, **limits)

    world = World(tmp_path, truth, candles=Partly(truth, (TRUTH_START, ORIGIN + 3 * DAY)))
    svc = world.service()
    for k in (0, 1, 2):
        world.move(truth, ORIGIN + k * DAY + 10)
        svc.refresh()
    status = {(r["horizon"], r["as_of"]): r["status"] for r in world.rows()}
    assert status[("1d", ORIGIN)] == "pending" and status[("1d", ORIGIN + DAY)] == "scored"


def test_rows_of_another_feed_are_left_alone(tmp_path, truth):
    world = World(tmp_path, truth, candles=Candles(truth, (TRUTH_START, END["5d"])))
    checked(world.service())
    world.move(truth, END["1d"] + 1000)
    answer = checked(world.service(feed=("csv", "XAUUSD")))
    assert answer["feed"]["source"] == "csv" and world.candles.calls == []
    assert answer["horizons"]["1d"]["models"]["all"]["record"]["forward"]["rows"] == 0
    assert {r["status"] for r in world.rows()} == {"pending"}


def test_the_evaluation_is_frozen_with_the_row_that_meets_the_gate_and_is_served(tmp_path, truth):
    world = World(tmp_path, truth, END["1d"] + 30, candles=Candles(truth, (TRUTH_START, END["1d"])))
    log = vl.ForecastLog(world.log, FEED)
    log.record([log_row(t, prereg=KEY) for t in range(ORIGIN - 419 * DAY, ORIGIN + 1, DAY) if (t // DAY + 3) % 7 < 5])
    assert len(world.rows()) == 300  # sixty weeks, the last row still to end
    while due := log.due(ORIGIN):
        for number, row in enumerate(due):
            close = 3000.0 if number % 10 < 7 else 3080.0
            verdict = vd._verdict(close, close, close, True, {k: row[k] for k in vd.EDGE_KEYS})
            log.settle(row["id"], {**verdict, "close_time": row["end_time"]}, ORIGIN)
    log.close()
    world.live = False
    svc = world.service()
    forward = checked(svc)["horizons"]["1d"]["models"]["all"]["record"]["forward"]
    assert (forward["n"], forward["pending"], forward["gate_met"], forward["evaluation"]) == (299, 1, False, None)
    assert forward["blocks"] >= 52 and floats(forward) == []  # counts only until the one evaluation
    world.live = True
    forward = checked(svc)["horizons"]["1d"]["models"]["all"]["record"]["forward"]
    assert (forward["n"], forward["gate_met"]) == (300, True)
    evaluation = forward["evaluation"]
    assert (evaluation["n"], evaluation["evaluated_at"], evaluation["last_as_of"]) == (300, END["1d"] + 30, ORIGIN)
    assert evaluation["verdict68"] in ("ok", "narrow", "wide") and forward["verdict68"] is None
    assert len(floats(evaluation)) == 4 and floats({**forward, "evaluation": None}) == []  # and none beside it
    world.now += 5
    assert checked(svc)["horizons"]["1d"]["models"]["all"]["record"]["forward"]["evaluation"] == evaluation


def test_no_evaluation_is_frozen_while_the_feed_does_not_run(tmp_path, truth):
    world = World(tmp_path, truth)
    log = vl.ForecastLog(world.log, FEED)
    log.record([log_row(t, prereg=KEY) for t in range(ORIGIN - 430 * DAY, ORIGIN - DAY, DAY) if (t // DAY + 3) % 7 < 5])
    while due := log.due(ORIGIN):
        for row in due:
            verdict = vd._verdict(3000.0, 3000.0, 3000.0, True, {k: row[k] for k in vd.EDGE_KEYS})
            log.settle(row["id"], {**verdict, "close_time": row["end_time"]}, ORIGIN)
    log.close()
    world.live = False
    before = digest(world.log)
    svc = world.service()
    forward = checked(svc)["horizons"]["1d"]["models"]["all"]["record"]["forward"]
    assert forward["n"] >= 300 and forward["gate_met"] is True and forward["evaluation"] is None
    svc.block()
    svc.close()
    assert digest(world.log) == before
    world.live = True
    forward = checked(world.service())["horizons"]["1d"]["models"]["all"]["record"]["forward"]
    assert forward["evaluation"]["n"] == forward["n"] and forward["evaluation"]["verdict68"] == "wide"


def test_a_log_that_cannot_be_read_is_said_and_read_again_at_the_next_check(tmp_path, truth):
    world = World(tmp_path, truth)
    svc = world.service()
    checked(svc)
    svc.close()
    good = world.log.read_bytes()
    db = sqlite3.connect(world.log)
    db.execute("PRAGMA user_version = 9")
    db.close()
    world.ticks += vds.SUMMARY_EVERY
    answer = checked(svc, ok=False)
    assert "summary: RuntimeError" in svc._failure and answer["status"] == "ready" and has_band(answer)
    for model in models(answer):
        assert model["record"]["forward"] == {"available": False, "reason": "log_unavailable"}
    world.log.write_bytes(good)
    assert checked(svc)["horizons"]["5d"]["models"]["10y"]["record"]["forward"]["rows"] == 1


# --- the status, in its order -------------------------------------------------------------------------------------------------


def test_the_status_order_first_match_wins(tmp_path, truth, record):  # noqa: F811
    """Every problem at once, taken away one by one in the order of the specification."""
    saturday = utc(2026, 5, 16, 12)  # 131 days after the file's last used row
    feed = walk_frame(5, start=utc(2026, 5, 14), seed=63)
    world = World(tmp_path, None, saturday)
    world.record.write_text(json.dumps(record), encoding="utf-8")
    raw = world.file.read_bytes()
    world.prereg, world.status = (None, "code_changed"), "down"
    world.file.unlink()
    svc = world.service()

    def status() -> tuple[str, str | None]:
        answer = checked(svc)
        if answer["status"] not in ("ready", "stale"):
            assert_no_band(answer, answer["reason"] or answer["status"])
            assert answer["horizons"]["1d"]["next_origin"] > world.now
        assert (answer["opens_at"] is not None) == (answer["status"] == "market_closed")
        return answer["status"], answer["reason"]

    assert status() == ("unavailable", "code_changed")
    world.prereg = (KEY, None)
    assert status() == ("unavailable", "no_file")
    put(world.file, raw[:-20], 2)
    assert status() == ("unavailable", "invalid_file")
    put(world.file, raw, 3)
    assert status() == ("unavailable", "feed_down")
    world.status = "ok"
    assert status() == ("unavailable", "no_candles")
    world.frame = frame_at(feed, saturday)
    assert status() == ("market_closed", None)
    monday = utc(2026, 5, 18, 12)
    world.now, world.frame, world.status = monday, frame_at(feed, monday), "late"
    assert status() == ("unavailable", "file_expired")
    put(world.file, daily_bytes(utc(2026, 5, 15) // DAY), 4)
    assert status() == ("stale", "feed_late")
    world.status = "ok"
    assert status() == ("ready", None)
    assert world.rows() == []


def test_every_feed_state_and_an_old_candle_have_a_reason(tmp_path, truth):
    world = World(tmp_path, truth)
    svc = world.service()
    checked(svc)
    for status, expected in (("ok", ("ready", None)), ("late", ("stale", "feed_late")), ("down", ("stale", "feed_down")),
                             ("not_started", ("stale", "feed_not_running")), ("starting", ("stale", "feed_not_running"))):
        world.status = status
        for answer in (seen(svc), checked(svc)):
            assert (answer["status"], answer["reason"]) == expected
            assert has_band(answer) and answer["as_of"] == ORIGIN  # the last cone is still served, with its time
    world.status = "ok"
    world.now = ORIGIN + 900 + vds.FRESH_GRACE - 1
    assert checked(svc)["status"] == "ready"
    world.now += 1
    answer = checked(svc)
    assert (answer["status"], answer["reason"]) == ("stale", "old_candle") and has_band(answer)
    world.frame = None
    assert checked(svc)["as_of"] == ORIGIN
    for status, expected in (("starting", ("warming_up", None)), ("down", ("unavailable", "feed_down")),
                             ("ok", ("unavailable", "no_candles")), ("not_started", ("unavailable", "no_candles"))):
        world.status = status
        answer = checked(world.service())
        assert (answer["status"], answer["reason"]) == expected
        assert_no_band(answer, expected[1] or expected[0])


def test_before_the_first_check_has_ended_nothing_is_claimed(tmp_path, truth):
    answer = seen(World(tmp_path, truth).service())
    assert (answer["status"], answer["reason"]) == ("warming_up", None)
    assert_no_band(answer, "warming_up")
    assert_no_record(answer, None)
    assert answer["prereg"] == {"file": pr.FILE, "sha256": None, "reason": None}
    assert answer["data"]["sha256"] is None and answer["data"]["reason"] is None and answer["data"]["old"] is None


def test_a_weekend_has_no_cone_but_keeps_the_records(tmp_path, truth, record):  # noqa: F811
    world = World(tmp_path, truth)
    world.record.write_text(json.dumps(record), encoding="utf-8")
    svc = world.service()
    checked(svc)
    reopening = utc(2026, 1, 18, 23)  # Sunday 18:00 New York
    for now in (utc(2026, 1, 16, 22, 0), utc(2026, 1, 17, 4) + 10, utc(2026, 1, 18, 12), reopening - 1):
        world.move(truth, now)
        answer = checked(svc)
        assert (answer["status"], answer["reason"], answer["opens_at"]) == ("market_closed", None, reopening)
        assert_no_band(answer, "market_closed")
        for model in models(answer):
            assert model["record"]["walk"]["available"] and model["record"]["forward"]["rows"] == 1
        assert answer["record_file"]["available"]
    assert len(world.rows()) == 4  # none at Saturday 04:00
    world.now = reopening + 2  # open again; the candle that ends at the opening is on its way
    world.frame = frame_at(truth, reopening - 1)
    answer = checked(svc)
    assert (answer["status"], answer["reason"], answer["opens_at"]) == ("warming_up", None, None)
    assert_no_band(answer, "warming_up")
    world.status = "late"
    assert (checked(svc)["status"], seen(svc)["reason"]) == ("unavailable", "feed_late")
    world.status = "ok"
    world.move(truth, reopening + 5)
    assert checked(svc)["status"] == "ready" and seen(svc)["as_of"] == reopening


def test_a_feed_that_rests_with_the_market(tmp_path):
    """Its newest candle is Friday's last, its daily break has no candle, and an early close ends its day."""
    feed = drop_closed(walk_frame(16, start=utc(2026, 1, 9), seed=64))
    world = World(tmp_path, None)
    svc = world.service()

    def at(now: int) -> dict[str, Any]:
        world.now = now
        world.frame = frame_at(feed, now)
        return checked(svc)

    answer = at(utc(2026, 1, 14, 22, 40))  # inside Wednesday's daily break (17:00 to 18:00 New York)
    assert answer["status"] == "ready" and answer["as_of"] == utc(2026, 1, 14, 22)
    assert at(utc(2026, 1, 14, 23, 0) + 900 + 200)["status"] == "ready"
    answer = at(utc(2026, 1, 16, 21, 59))
    assert answer["status"] == "ready"
    answer = at(utc(2026, 1, 16, 22, 0))
    assert answer["status"] == "market_closed" and answer["opens_at"] == utc(2026, 1, 18, 23)
    world.frame = frame_at(feed, utc(2026, 1, 16, 21, 59))  # Friday's last candle never came
    for now in (utc(2026, 1, 16, 22) + 30, utc(2026, 1, 17, 12)):
        world.now = now
        answer = checked(world.service())
        assert answer["status"] == "market_closed"
        assert_no_band(answer, "market_closed")
    answer = at(utc(2026, 1, 18, 23, 10))  # open, but the newest candle is still Friday's
    assert (answer["status"], answer["opens_at"]) == ("warming_up", None)
    assert at(utc(2026, 1, 18, 23, 15))["as_of"] == utc(2026, 1, 18, 23, 15)
    closed_at = utc(2026, 1, 19, 19, 30)  # Martin Luther King day: 14:30 New York
    answer = at(closed_at + 60)
    assert answer["status"] == "market_closed" and answer["opens_at"] == utc(2026, 1, 19, 23)
    answer = at(utc(2026, 1, 19, 22, 30))  # the last hour before the opening, by version 1's rule "open"
    assert answer["status"] == "market_closed" and answer["opens_at"] == utc(2026, 1, 19, 23)


# --- the daily file ------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("age", "status", "old", "rows"), [
    (45, ("ready", None), False, 2), (46, ("ready", None), True, 2),
    (100, ("ready", None), True, 2), (101, ("unavailable", "file_expired"), True, 0),
])  # fmt: skip
def test_an_old_file_is_named_and_an_expired_one_gives_no_cone_and_no_row(tmp_path, age, status, old, rows):
    origin = (LAST_USED + age) * DAY + 14400
    assert vd.is_origin("1d", origin) and (age == 101 or not vd.is_origin("5d", origin))
    world = World(tmp_path, walk_frame(2, start=origin - DAY, seed=65), origin + 10)
    answer = checked(world.service())
    assert (answer["status"], answer["reason"]) == status
    assert (answer["data"]["age_days"], answer["data"]["old"], answer["data"]["reason"]) == (age, old, None)
    assert len(world.rows()) == rows and has_band(answer) == bool(rows)
    if not rows:
        assert_no_band(answer, "file_expired")


def test_a_band_from_yesterday_goes_when_its_file_expires_overnight(tmp_path):
    last_day = (LAST_USED + 100) * DAY + 14400
    world = World(tmp_path, walk_frame(2, start=last_day - DAY, seed=66), last_day + 100)
    svc = world.service()
    assert checked(svc)["status"] == "ready"
    world.status, world.now = "down", last_day + DAY
    answer = checked(svc)
    assert (answer["status"], answer["reason"]) == ("unavailable", "file_expired")
    assert_no_band(answer, "file_expired")


def test_a_missing_file_and_one_that_appears(tmp_path, truth):
    world = World(tmp_path, truth)
    raw = world.file.read_bytes()
    world.file.unlink()
    svc = world.service()
    answer = checked(svc)
    assert (answer["status"], answer["reason"]) == ("unavailable", "no_file") and world.rows() == []
    assert (answer["data"]["reason"], answer["data"]["sha256"], answer["data"]["old"]) == ("no_file", None, None)
    assert_no_band(answer, "no_file")
    put(world.file, raw)
    assert checked(svc)["status"] == "ready" and len(world.rows()) == 4
    world.file.unlink()
    answer = checked(svc)
    assert (answer["status"], answer["reason"]) == ("unavailable", "no_file")
    assert_no_band(answer, "no_file")


def test_a_replaced_file_gives_new_cones_and_a_refused_one_never_falls_back(tmp_path, truth):
    world = World(tmp_path, truth, ORIGIN + 1000)
    svc = world.service()
    first = checked(svc)
    other = daily_bytes(LAST_USED + 3, seed=2)
    put(world.file, other, 2)
    second = checked(svc)  # the same candle, another file
    assert second["data"]["sha256"] == hashlib.sha256(other).hexdigest() != first["data"]["sha256"]
    assert second["as_of"] == first["as_of"] and second["data"]["last_date"] == "2026-01-07"
    assert models(second)[0]["end"] != models(first)[0]["end"]
    expected = vd.cones(vf.parse(other, today=LAST_USED + 9).daily, as_of=second["as_of"], anchor=second["anchor"])
    assert models(second)[0]["end"] == expected["horizons"]["1d"]["models"]["all"]["end"]
    put(world.file, other.replace(b'"Date"', b'"Day"'), 3)
    answer = checked(svc)
    assert (answer["status"], answer["reason"]) == ("unavailable", "invalid_file")
    assert (answer["data"]["reason"], answer["data"]["sha256"], answer["data"]["rows"]) == ("header", None, None)
    assert_no_band(answer, "invalid_file")
    assert svc._cone is None
    lines = other.split(b"\n")
    put(world.file, b"\n".join([*lines[:4], lines[4].replace(b"/", b"-"), *lines[5:]]), 4)
    answer = checked(svc)
    assert (answer["data"]["reason"], answer["data"]["detail"]) == ("date_format", "line 5")  # where, never a price
    put(world.file, other, 5)
    assert models(checked(svc))[0]["end"] == models(second)[0]["end"]


def test_a_file_that_cannot_be_opened_is_not_called_missing(tmp_path, truth, monkeypatch):
    world = World(tmp_path, truth)
    world.file.unlink()
    world.file.mkdir()  # there, and never to be read as a file
    svc = world.service()
    answer = checked(svc)
    assert (answer["status"], answer["reason"]) == ("unavailable", "invalid_file")
    assert answer["data"]["reason"] == "unreadable"
    assert_no_band(answer, "invalid_file")
    world.file.rmdir()
    put(world.file, daily_bytes())
    good = checked(svc)
    assert good["status"] == "ready"
    # a replace under way: the accepted file stays until the new one can be read
    real, blocked = vf.read_bytes, []

    def locked(path: Any) -> bytes:
        if blocked:
            raise PermissionError(13, "in use")
        return real(path)

    monkeypatch.setattr(vf, "read_bytes", locked)
    blocked.append(1)
    put(world.file, daily_bytes(LAST_USED + 3, seed=2), 2)
    assert checked(svc)["data"]["sha256"] == good["data"]["sha256"]
    blocked.clear()
    assert checked(svc)["data"]["sha256"] == hashlib.sha256(daily_bytes(LAST_USED + 3, seed=2)).hexdigest()


def test_a_file_from_tomorrow_is_looked_at_again_when_the_clock_passes(tmp_path, truth):
    newest = ORIGIN // DAY + 2  # the Friday; two days after this Wednesday
    world = World(tmp_path, truth, raw=daily_bytes(newest))
    svc = world.service()
    answer = checked(svc)
    assert (answer["reason"], answer["data"]["reason"]) == ("invalid_file", "future_date") and world.rows() == []
    world.move(truth, ORIGIN + DAY + 10)
    assert checked(svc)["status"] == "ready" and len(world.rows()) == 2


# --- the record file ----------------------------------------------------------------------------------------------------------------


def test_the_record_is_served_by_name_and_checked_again_when_it_or_the_key_changes(tmp_path, truth, record):  # noqa: F811
    world = World(tmp_path, truth, ORIGIN + 1000)
    svc = world.service()

    def write(body: Any, stamp: int) -> dict[str, Any]:
        put(world.record, (body if isinstance(body, str) else json.dumps(body)).encode(), stamp)
        return checked(svc)

    def refused(answer: dict[str, Any], reason: str) -> None:
        assert answer["record_file"] == {"available": False, "reason": reason, "generated_at": None, "data_sha256": None,
                                         "data_last_date": None}
        for model in models(answer):
            assert model["record"]["walk"] == model["record"]["transfer"] == {"available": False, "reason": reason}
            assert model["record"]["forward"]["available"] is True

    refused(checked(svc), "no_record")
    rows = [{"status": "scored", "as_of": ORIGIN + n * 7 * DAY, "inside68": n % 3 > 0, "inside95": True,
             "path_complete": False} for n in range(20)]  # fmt: skip
    transfer = {**vd.tally(rows, block="week"), "secret": 1.5}
    body = json.loads(json.dumps(record))
    body.update(generated_at=1798074123, note="a price: 41.25", last_price=41.25)
    body["data"].update(last_date="2026-12-22", last_close=41.25)
    body["transfer"] = {"source": FEED[0], "symbol": FEED[1], "timeframe": "M15", "from": 1, "until": 2}
    body["series"]["1d"]["all"]["transfer"] = transfer
    body["series"]["1d"]["all"]["walk"]["last_price"] = 41.25
    answer = write(body, 1)
    assert answer["record_file"] == {"available": True, "reason": None, "generated_at": 1798074123,
                                     "data_sha256": vd.REGISTERED_SHA256, "data_last_date": "2026-12-22"}
    for horizon in vd.HORIZONS:
        for lookback in vd.LOOKBACK_DAYS:
            walk = record["series"][horizon][lookback]["walk"]
            assert answer["horizons"][horizon]["models"][lookback]["record"]["walk"] == {
                **walk, "available": True, "reason": None}
    served = answer["horizons"]["1d"]["models"]["all"]["record"]["transfer"]
    assert (served["available"], served["n"], served["block"], served["verdict68"]) == (True, 20, "week", None)
    assert "secret" not in json.dumps(answer) and "last_price" not in json.dumps(answer) and 41.25 not in floats(answer)
    assert answer["horizons"]["5d"]["models"]["all"]["record"]["transfer"] == {"available": False, "reason": "not_measured"}

    refused(write({**body, "prereg_sha256": OTHER_KEY}, 2), "other_prereg")
    world.prereg = (OTHER_KEY, None)  # the same file, another key
    assert checked(svc)["record_file"]["available"]
    world.prereg = (KEY, None)
    refused(checked(svc), "other_prereg")
    refused(write({**body, "model_version": 1}, 3), "other_model")
    refused(write({**body, "data": {"sha256": "0" * 64}}, 4), "other_file")
    refused(write("{not json", 5), "invalid_record")
    refused(write("[" * 100_000, 6), "invalid_record")
    refused(write(json.dumps({**body, "generated_at": float("nan")}), 7), "invalid_record")  # NaN is not JSON
    assert write(body, 8)["record_file"]["available"]
    world.record.unlink()
    refused(checked(svc), "no_record")
    assert not world.record.exists()


def test_another_feeds_transfer_is_not_shown_and_does_not_spoil_the_walk(tmp_path, truth, record):  # noqa: F811
    world = World(tmp_path, truth)
    body = json.loads(json.dumps(record))
    body["transfer"] = {"source": "csv", "symbol": "XAUUSD", "timeframe": "M15"}
    put(world.record, json.dumps(body).encode())
    model = models(checked(world.service()))[0]
    assert model["record"]["walk"]["available"]
    assert model["record"]["transfer"] == {"available": False, "reason": "other_feed"}


def test_a_transfer_part_without_intervals_costs_only_its_intervals(tmp_path, truth, record):  # noqa: F811
    """The record's check takes a part that names no interval; the exploratory part never spoils the rest of the answer."""
    world = World(tmp_path, truth)
    rows = [{"status": "scored", "as_of": ORIGIN + n * DAY, "inside68": True, "inside95": True, "path_complete": False}
            for n in range(5)]
    body = json.loads(json.dumps(record))
    body["transfer"] = {"source": FEED[0], "symbol": FEED[1], "timeframe": "M15"}
    body["series"]["1d"]["all"]["transfer"] = {
        name: value for name, value in vd.tally(rows, block="week").items() if not name.startswith(("interval", "verdict"))}
    put(world.record, json.dumps(body).encode())
    answer = checked(world.service())
    assert answer["status"] == "ready" and has_band(answer) and answer["record_file"]["available"]
    transfer = models(answer)[0]["record"]["transfer"]
    assert (transfer["available"], transfer["n"]) == (True, 5)
    assert [transfer[name] for name in ("interval68", "interval95", "verdict68", "verdict95")] == [None] * 4


def test_a_record_that_the_page_could_not_read_is_refused_here_and_never_costs_the_band(tmp_path, truth, record):  # noqa: F811
    """``check_record`` leaves these fields open. The page refuses a whole answer that holds one of them, so a file edited by
    hand or written by another version would take the band away with its two rows."""
    world = World(tmp_path, truth, ORIGIN + 1000)
    svc = world.service()
    rows = [{"status": "scored", "as_of": ORIGIN + n * 7 * DAY, "inside68": n % 3 > 0, "inside95": n % 7 > 0,
             "path_complete": False} for n in range(60)]  # fmt: skip
    whole = json.loads(json.dumps(record))
    whole.update(generated_at=1798074123, transfer={"source": FEED[0], "symbol": FEED[1], "timeframe": "M15"})
    whole["series"]["1d"]["10y"]["transfer"] = json.loads(json.dumps(vd.tally(rows, block="week")))

    def years_out_of_order(part: dict[str, Any]) -> None:
        """The sums stay right, but one year has more closes inside the 68% band than inside the 95% band."""
        one, other = [y for y in part["by_year"].values() if y["n"] > 8][:2]
        extra = one["inside95"] + 1 - one["inside68"]
        one["inside68"] += extra
        other["inside68"] -= extra

    damage: dict[str, Callable[[dict[str, Any]], Any]] = {
        "no pending": lambda t: t.pop("pending"), "pending null": lambda t: t.update(pending=None),
        "unscorable text": lambda t: t.update(unscorable="0"), "pending true": lambda t: t.update(pending=True),
        "pending below 0": lambda t: t.update(pending=-1, unscorable=1),
        "rows": lambda t: t.update(rows=99999), "no since": lambda t: t.pop("since"), "since null": lambda t: t.update(since=None),
        "since a fraction": lambda t: t.update(since=t["since"] + 0.5), "no last": lambda t: t.pop("last"),
        "last before since": lambda t: t.update(last=t["since"] - 1), "blocks": lambda t: t.update(blocks=t["n"] + 1),
        "no blocks": lambda t: t.update(blocks=0), "years out of order": years_out_of_order,
        "a year's name": lambda t: t["by_year"].update(later=t["by_year"].pop(min(t["by_year"]))),
    }  # fmt: skip
    stamp = 0

    def served(body: dict[str, Any]) -> dict[str, Any]:
        nonlocal stamp
        stamp += 1
        assert vd.check_record(body, prereg=KEY) is None  # the core's check is content with it
        put(world.record, json.dumps(body).encode(), stamp)
        answer = checked(svc)
        assert answer["status"] == "ready" and has_band(answer)
        return answer

    assert models(served(whole))[1]["record"]["transfer"]["n"] == 60
    lost = {"available": False, "reason": "invalid_record"}
    for name, change in damage.items():
        body = json.loads(json.dumps(whole))
        change(body["series"]["1d"]["10y"]["walk"])
        answer = served(body)
        assert (answer["record_file"]["available"], answer["record_file"]["reason"]) == (False, "invalid_record"), name
        assert all(m["record"]["walk"] == m["record"]["transfer"] == lost and m["record"]["forward"]["available"]
                   for m in models(answer)), name  # fmt: skip
        body = json.loads(json.dumps(whole))
        change(body["series"]["1d"]["10y"]["transfer"])
        answer = served(body)  # the exploratory part costs only itself
        assert answer["record_file"]["available"] and models(answer)[1]["record"]["transfer"] == lost, name
        assert all(m["record"]["walk"]["available"] for m in models(answer)), name
    for made, taken in ((-5, False), (0.5, False), ("2026-12-24", False), (None, True), (0, True)):
        answer = served({**whole, "generated_at": made})
        assert (answer["record_file"]["available"], answer["record_file"]["generated_at"]) == (taken, made if taken else None), made
    del whole["generated_at"]
    whole["data"]["last_date"] = ""
    answer = served(whole)
    assert answer["record_file"] == {"available": True, "reason": None, "generated_at": None, "data_sha256": vd.REGISTERED_SHA256,
                                     "data_last_date": None}  # fmt: skip


# --- failures stay in the service -------------------------------------------------------------------------------------------------


def test_a_failure_keeps_the_last_good_state_and_is_logged_at_most_every_300_s(tmp_path, truth, monkeypatch, caplog):
    world = World(tmp_path, truth, ORIGIN + 1000)
    svc = world.service()
    good = checked(svc)
    monkeypatch.setattr(vd, "cones", lambda *a, **k: (_ for _ in ()).throw(ArithmeticError("the cones broke")))
    world.move(truth, ORIGIN + 1900)
    for k in range(61):
        world.ticks = 1000.0 + 5 * k
        answer = checked(svc, ok=False)
        assert svc._failure == "cones: ArithmeticError"
        assert answer["as_of"] == good["as_of"] == ORIGIN + 900 and models(answer) == models(good)
    assert [r.levelname for r in caplog.records] == ["ERROR", "ERROR"]  # at 0 and at 300 s
    edges = {f"{x:.2f}" for model in models(good) for x in model["end"].values()} | {f"{good['anchor']:.2f}"}
    assert not any(edge in caplog.text for edge in edges)
    world.now = ORIGIN + 900 + 900 + vds.FRESH_GRACE
    assert (seen(svc)["status"], seen(svc)["reason"]) == ("stale", "old_candle")  # and it does not stay "ready"
    put(world.file, daily_bytes(LAST_USED + 3, seed=2), 2)  # a band never outlives its file
    answer = checked(svc, ok=False)
    assert (answer["status"], answer["reason"]) == ("unavailable", "failed")
    assert_no_band(answer, "failed")
    monkeypatch.undo()
    assert checked(svc)["status"] == "ready"


def test_one_steps_failure_never_hides_anothers_in_the_log(tmp_path, truth, monkeypatch, caplog):
    """A forward row is tried for 60 s only: when its write fails, the log says so whatever else failed just before."""
    world = World(tmp_path, truth)
    svc = world.service()
    checked(svc)
    said = [f"volcone daily: {step} failed" for step in ("frame", "record", "settle_row")]

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise sqlite3.OperationalError("a stand-in")

    world.move(truth, END["1d"] - 5)
    whole, world.frame = world.frame, world.frame.assign(close=float("nan"))
    checked(svc, ok=False)
    world.now, world.frame = END["1d"] + 3, frame_at(truth, int(END["1d"] + 3), since=int(END["1d"]) - 200 * 900)
    monkeypatch.setattr(svc.log, "record", broken)
    monkeypatch.setattr(world.candles, "run", broken)
    for k in range(1, 12):  # the 60 s of this origin, with both rows of the day before due
        world.ticks, world.now = 5.0 * k, END["1d"] + 5 * k
        checked(svc, ok=False)
        assert "record: OperationalError" in svc._failure and "settle_row: OperationalError" in svc._failure
    assert [r.getMessage() for r in caplog.records] == said  # each once
    world.ticks = 5.0 + vds.LOG_EVERY
    checked(svc, ok=False)
    assert [r.getMessage() for r in caplog.records] == [*said, *said[1:]]  # and each again after 300 s of its own


def test_cones_that_fail_after_a_weekend_are_a_failure_not_a_bad_file(tmp_path, truth, monkeypatch):
    world = World(tmp_path, truth, utc(2026, 1, 17, 12))
    svc = world.service()
    assert checked(svc)["status"] == "market_closed"
    monkeypatch.setattr(vd, "cones", lambda *a, **k: (_ for _ in ()).throw(ArithmeticError("the cones broke")))
    world.move(truth, utc(2026, 1, 19, 12))
    answer = checked(svc, ok=False)
    assert (answer["status"], answer["reason"]) == ("unavailable", "failed")
    assert_no_band(answer, "failed")


@pytest.mark.parametrize("part", ["frame", "now", "feed_status", "live", "candles", "file", "log", "timer_free"])
def test_block_and_refresh_never_raise(tmp_path, truth, part, monkeypatch):
    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("broken")

    world = World(tmp_path, truth)
    good = world.service()
    checked(good)
    changes: dict[str, Any] = {}
    if part in ("frame", "now", "feed_status", "live"):
        changes[part] = broken
    svc = world.service(**changes)
    if part == "candles":
        world.move(truth, END["1d"] + 5)
        monkeypatch.setattr(world.candles, "run", broken)
    if part == "file":
        monkeypatch.setattr(svc.reader, "current", broken)
    if part == "log":
        monkeypatch.setattr(vl.ForecastLog, "_conn", broken)
    for _ in range(2):
        svc.refresh()
        answer = seen(svc)
        assert (svc._failure is None) == (part == "timer_free")
        assert answer["status"] in ("ready", "stale", "unavailable")
        world.ticks += 5
        assert svc.block()["status"] == answer["status"]
    if part in ("frame", "now", "file"):
        assert (answer["status"], answer["reason"]) == ("unavailable", "failed")
        assert_no_band(answer, "failed")
    # one that worked, and then its clock is gone
    good._now = broken
    answer = seen(good)
    assert (answer["status"], answer["reason"]) == ("unavailable", "failed")
    assert_no_band(answer, "failed")
    good.refresh()


def test_a_frame_without_a_price_is_a_failure_not_an_anchor(tmp_path, truth):
    for bad in (math.nan, math.inf, 0.0, -1.0):
        world = World(tmp_path / str(bad), truth)
        world.frame = world.frame.copy()
        world.frame.loc[world.frame.index[-2], "close"] = bad
        answer = checked(svc := world.service(), ok=False)
        assert "frame: ValueError" in svc._failure and (answer["status"], answer["reason"]) == ("unavailable", "failed")
        assert world.rows() == []


# --- the thread, the stopwatch, the boundary ----------------------------------------------------------------------------------------


def test_the_thread_checks_every_5_s_until_it_is_stopped(tmp_path, truth):
    world = World(tmp_path, truth)
    svc = world.service()

    class Stop:
        waits: list[float] = []

        def is_set(self) -> bool:
            return len(self.waits) == 3

        def wait(self, seconds: float) -> None:
            assert svc.running
            self.waits.append(seconds)
            world.now += seconds

    svc.run(Stop())
    assert Stop.waits == [5.0] * 3 and not svc.running and len(world.rows()) == 4
    svc.close()
    svc.close()


def test_close_leaves_version_1s_store_open(tmp_path, truth):
    """The store belongs to version 1's service, which still uses it when this one is closed first (main.py's order)."""
    folder = tmp_path / "v1"
    folder.mkdir()
    store = CandleStore(folder / "volcone_candles.db", FEED)
    store.add_history(truth, (TRUTH_START, ORIGIN + DAY), ORIGIN + DAY)
    closed = []
    real = store.close
    store.close = lambda: closed.append(1) or real()
    svc = World(tmp_path / "v2", truth, candles=store).service()
    checked(svc)
    svc.close()
    assert closed == [] and svc.log._db is None and len(store.run(ORIGIN)[0]) > 0
    real()


def test_an_answer_never_waits_for_a_check_under_way(tmp_path, truth):
    """With the thread running ``block`` takes no lock of the service: a check that hangs holds up no request."""
    world = World(tmp_path, truth)
    inside, leave = threading.Event(), threading.Event()
    frames = iter([world.frame])

    def frame() -> pd.DataFrame:
        found = next(frames, None)
        if found is None:
            inside.set()
            assert leave.wait(30)
        return world.frame

    svc = world.service(frame=frame)
    good = checked(svc)
    svc.running = True
    worker = threading.Thread(target=svc.refresh, daemon=True)
    worker.start()
    assert inside.wait(30)
    try:
        assert svc.block() == good  # answered while the check is still inside
        svc.refresh()  # a second check is skipped, not queued
    finally:
        leave.set()
        worker.join(30)
    assert not worker.is_alive()


def test_block_is_fast_with_the_real_interlock(tmp_path, truth, record):  # noqa: F811
    folder = prereg_copy(tmp_path / "prereg")
    world = World(tmp_path / "w", truth)
    world.prereg = lambda now: pr.state(folder, now=now)
    put(world.record, json.dumps({**record, "prereg_sha256": pr.state(folder)[0]}).encode())
    svc = world.service()
    assert has_band(checked(svc)) and seen(svc)["record_file"]["available"]
    svc.running = True
    start = time.perf_counter()
    for _ in range(100):
        svc.block()
    assert time.perf_counter() - start < 2.0  # about 0.03 s here


def test_the_modules_of_version_2_never_reach_the_signal_rule_and_ask_no_source(tmp_path):
    signal_side = [APP_DIR / "core" / "signal.py", APP_DIR / "core" / "filters.py", APP_DIR / "live.py",
                   APP_DIR / "journal.py", APP_DIR / "notify.py"]
    for path in signal_side:
        assert not any("volcone" in name for name in imported(path)), path
    forbidden = {"backend.app.live", "backend.app.journal", "backend.app.notify", "backend.app.core.signal",
                 "backend.app.core.filters", "backend.app.core.retdist"}
    for path in (APP_DIR / "core" / "volcone_daily.py", APP_DIR / "volcone_daily_file.py", APP_DIR / "volcone_daily_log.py",
                 APP_DIR / "volcone_daily_prereg.py", APP_DIR / "volcone_daily_service.py"):
        assert not imported(path) & forbidden, path
        assert not any(".datasource" in name for name in imported(path)), path
        source = path.read_text(encoding="utf-8")
        assert "fetch_" not in source and "сигнал" not in source.casefold(), path
    assert {name for name in vars(CandleStore) if not name.startswith("_")} >= {"run"}
