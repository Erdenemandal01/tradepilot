"""backend/app/volcone_now_service.py: the cone's model version 3 on its thread, over real files of invented prices
(version 1's candle store, the forward log, the daily file, the record), with a fake clock, feed and interlock.

Every answer read here goes through ``check_shape``: the contract of GET /api/vol-cone-now in code. The owner's daily
file and the server's data are never read or looked for, and no test depends on how much real time passes.
"""

from __future__ import annotations

import datetime as dt
import functools
import hashlib
import inspect
import json
import logging
import math
import re
import shutil
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Iterator

import pandas as pd
import pytest

from backend.app import volcone_daily_file as vf
from backend.app import volcone_daily_log as vl
from backend.app import volcone_daily_service as vds
from backend.app import volcone_now_prereg as pr
from backend.app import volcone_now_service as vns
from backend.app import volcone_store
from backend.app.core import sessions
from backend.app.core import volcone_daily as vd
from backend.app.core import volcone_now as vn
from backend.app.volcone_store import CandleStore
from backend.tests.test_volcone import utc, walk_frame
from backend.tests.test_volcone_daily import number, slow_trading
from backend.tests.test_volcone_daily_log import row as log_row
from backend.tests.test_volcone_daily_log import settle
from backend.tests.test_volcone_daily_service import daily_bytes, digest, floats, put
from backend.tests.test_volcone_daily_service import World as DailyWorld
from backend.tests.test_volcone_daily_web import (
    FACT_KINDS,
    INTERLOCK,
    LATE,
    PRICES,
    check_record,
    date,
    fields,
    hexadecimal,
    interval,
    maybe,
    moment,
    nothing,
    only,
    price,
    whole,
    years,
)
from backend.tests.test_volcone_now import record as invented_record
from backend.tests.test_volcone_now import slow_size
from backend.tests.test_volcone_service import FakeSource, frame_at, imported
from backend.tests.test_volcone_service import World as OldWorld
from backend.tests.test_volcone_service import service as version_1

APP_DIR = Path(vns.__file__).resolve().parent
DAY = 86400
FEED, OTHER = ("binance", "XAUUSDT"), ("csv", "XAUUSD")
KEY, OTHER_KEY = "a" * 64, "b" * 64  # KEY: the one ``record`` names
TRUTH_START = utc(2026, 1, 19)
ORIGIN = utc(2026, 5, 13, 4)  # a Wednesday 04:00 UTC: T0, 80 trading days after the feed's first candle
NEXT = ORIGIN + DAY
NO_KEY = [(None, "no_prereg"), (None, "prereg_changed"), (None, "code_changed"), (None, "frozen_later")]

# --- the contract of the answer, in code -----------------------------------------------------------------------------

NO_RECORD = {"no_record", "invalid_record", "other_model", "other_file", "other_prereg"}
SIZE_REASONS = {"not_verified", "no_candle", "too_few_days", "days_missing", "implausible_move", "no_movement"}
REASONS: dict[str, set[str | None]] = {
    **dict.fromkeys(("ready", "market_closed", "warming_up", "not_passed", "taken_off"), {None}),
    "stale": {*LATE, "old_candle"},
    "unavailable": {*INTERLOCK, *NO_RECORD, *SIZE_REASONS, *LATE, "log_unavailable", "no_file", "invalid_file",
                    "no_candles", "failed", "file_expired", "history_too_short"},
}  # fmt: skip
WALK = ("n", "inside68", "inside95", "n_path", "stayed68", "stayed95", "since", "last")
Holds = Callable[[Any], bool]


def flag(x: Any) -> bool:
    return type(x) is bool


def share(x: Any) -> bool:
    return type(x) is float and x > 0


def a_dict(x: Any) -> bool:
    return isinstance(x, dict)


def hits(x: Any) -> bool:
    return set(x) == set(vn.HITS) and all(map(whole, x.values())) and x["inside68"] <= x["inside95"] <= x["n"]


def rival(x: Any) -> bool:
    lo, hi = x["interval"]
    return set(x) == {"n", "ratio", "interval"} and whole(x["n"]) and share(x["ratio"]) and 0 <= lo <= hi


def check_records(parts: dict[str, Any], accepted: bool, why: str | None) -> None:
    assert list(parts) == ["walk", "recent", "transfer", "forward"]
    if not accepted:
        assert parts == dict.fromkeys(parts, {"available": False, "reason": why})
        return
    there: dict[str, Holds] = {"available": only(True), "reason": nothing, **dict.fromkeys(WALK, whole)}
    fields(parts["recent"], there, "recent")
    fields(parts["walk"], {
        **there, "interval68": interval, "interval95": interval, "blocks": whole, "by_year": years,
        "years": lambda x: set(x) == {"held", "judged"} and whole(x["held"]) and x["held"] <= x["judged"],
        "sizes": lambda x: list(x) == ["small", "middle", "large"] and all(map(hits, x.values())),
        "rivals": lambda x: list(x) == ["all", "10y", "late"] and all(map(rival, x.values())),
    }, "walk")  # fmt: skip
    for name in ("transfer", "forward"):  # version 2's shape, its own check
        check_record(name, parts[name])


def check_size(size: dict[str, Any], has: bool) -> None:
    named = size["word"] is not None
    fields(size, {
        "available": only(has), "reason": nothing if has else only(*SIZE_REASONS),
        "t0": lambda x: vd.is_origin("1d", x), "next_t0": lambda x: vd.is_origin("1d", x) and x > size["t0"],
        "value": share if has else nothing, "have": only(75) if has else whole, "need": only(75),
        "ratio": share if named else nothing, "word": only("small", "usual", "large") if named else nothing,
    }, "size")  # fmt: skip
    assert has or not named


def check_shape(answer: dict[str, Any], feed: tuple[str, str] = FEED) -> dict[str, Any]:
    status, reason = answer["status"], answer["reason"]
    assert reason in REASONS[status], (status, reason)
    band = status in ("ready", "stale")  # a band comes with these two only
    key, accepted = answer["prereg"]["sha256"], answer["verdict"] is not None
    fields(answer, {
        "feed": only({"source": feed[0], "symbol": feed[1], "timeframe": "M15"}), "model_version": only(3),
        "model": only("volcone-now"), "calendar": only(sessions.CALENDAR_LABEL), "status": only(status),
        "reason": only(reason), "as_of": moment if band else nothing, "anchor": price if band else nothing,
        "end_time": moment if band else nothing,
        "points": (lambda x: len(x) == 2) if band else only([]), "end": a_dict if band else nothing,
        "samples": (lambda x: whole(x) and x >= 1000) if band else only(0), "first_date": date if band else nothing,
        "last_date": date if band else nothing, "broke": flag if band else nothing,
        "opens_at": moment if status == "market_closed" else nothing,
        "next_origin": maybe(lambda x: vd.is_origin("1d", x)),
        "gate": only({"min_scored": 300, "min_weeks": 52}), "size": maybe(a_dict) if accepted else nothing,
        "verdict": maybe(a_dict), "off": maybe(a_dict) if accepted else nothing,
        **dict.fromkeys(("data", "warnings", "record_file", "prereg", "record"), a_dict),
    }, "answer")  # fmt: skip
    given = answer["data"]["sha256"] is not None
    fields(answer["data"], {
        "source": only("investing.com"), "symbol": only("XAU/USD"), "timeframe": only("D1"),
        "reason": nothing if given else maybe(lambda x: isinstance(x, str)),
        "detail": nothing if given else maybe(lambda x: isinstance(x, str) and x != ""),
        **{name: holds if given else nothing for name, holds in FACT_KINDS.items()},
        "age_days": maybe(lambda x: type(x) is int) if given else nothing, "old": flag if given else nothing,
    }, "data")  # fmt: skip
    fields(answer["prereg"], {"file": only("2026-12-24-volcone-v3-now.md"), "sha256": maybe(hexadecimal),
                              "reason": only(None, *INTERLOCK) if key is None else nothing}, "prereg")  # fmt: skip
    why = answer["prereg"]["reason"] or answer["record_file"]["reason"]
    fields(answer["record_file"], {
        "available": only(accepted), "reason": nothing if accepted else only(None, *INTERLOCK, *NO_RECORD),
        "generated_at": maybe(moment) if accepted else nothing, "data_sha256": hexadecimal if accepted else nothing,
        "data_last_date": maybe(date) if accepted else nothing,
    }, "record_file")  # fmt: skip
    check_records(answer["record"], accepted, why)
    side = only(None, "narrow", "wide") if accepted else nothing
    fields(answer["warnings"], {"recent": side, "transfer": side}, "warnings")
    if accepted:
        fields(answer["verdict"], {"passed": flag, "failed": lambda x: set(x) <= set(vn.CONDITIONS)}, "verdict")
        assert answer["verdict"]["passed"] is (answer["verdict"]["failed"] == []) is (status != "not_passed")
    else:  # nothing of the model at all: no price, size, share or interval
        assert (status, reason) in (("unavailable", why), ("unavailable", "failed"), ("warming_up", None))
        assert floats(answer) == []
    if answer["size"] is not None:
        check_size(answer["size"], answer["size"]["available"])
    if status == "taken_off":
        named = dict.fromkeys(("source", "symbol"), lambda x: isinstance(x, str))
        fields(answer["off"], {"by": only("stop", "gate"), "at": moment, **dict.fromkeys(vn.HITS, whole),
                               **named}, "off")  # fmt: skip
    if band:
        first, last = answer["points"]
        for step, point in enumerate((first, last)):
            fields(point, {"step": only(step), "time": moment, **dict.fromkeys(PRICES, price)}, "point")
        assert (first["time"], last["time"]) == (answer["as_of"], answer["end_time"])
        assert {first[name] for name in PRICES} == {answer["anchor"]}
        assert {name: last[name] for name in PRICES} == answer["end"]
        assert list(answer["end"].values()) == sorted(answer["end"].values()) and list(answer["end"]) == list(PRICES)
        assert answer["size"]["available"] and answer["size"]["t0"] <= answer["as_of"] < answer["size"]["next_t0"]
        assert answer["off"] is None and answer["verdict"]["passed"]
    return answer


def record(*, passed: bool = True) -> dict[str, Any]:
    """An accepted record; its usual size is near the invented feed's."""
    return {**invented_record(passed=passed), "usual": 0.008}


# --- the world -------------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def truth() -> pd.DataFrame:
    """M15 candles of a feed that trades around the clock, 126 days: 80 trading days up to ORIGIN."""
    return walk_frame(126, start=TRUTH_START, seed=71)


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory, truth: pd.DataFrame) -> Path:
    """Version 1's store of that feed, verified up to 03:45 of ORIGIN's day: without the candle that closes at T0."""
    path = tmp_path_factory.mktemp("store") / "volcone_candles.db"
    store = CandleStore(path, FEED)
    store.add_history(truth, (TRUTH_START, ORIGIN - 900), ORIGIN)
    store.close()
    return path


@functools.lru_cache(maxsize=None)
def export_to(newest: int) -> bytes:
    """The invented export as the site gave it on a day: one and the same series, cut after the row dated ``newest``."""
    lines = daily_bytes(ORIGIN // DAY + 7, seed=3).split(b"\n")
    named = b'"%02d/%02d/%04d"' % (lambda y, m, d: (m, d, y))(*sessions.civil_from_days(newest))
    at = next(k for k, line in enumerate(lines) if line.startswith(named))
    return b"\n".join([lines[0], *lines[at:]])


class World:
    """A fake feed, clock, stopwatch and interlock; the five files are real and lie beside each other, named as on the
    server. ``move`` brings the frame and the store (as version 1's service would) to a moment."""

    def __init__(self, folder: Path, truth: pd.DataFrame, template: Path | None, now: float = ORIGIN + 10,
                 *, body: Any = None, store: bool = True) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.folder, self.truth = folder, truth
        self.file, self.log = folder / "xauusd_daily_spot.csv", folder / "volcone_now.db"
        self.record = folder / "volcone_now_record.json"
        self.status, self.live, self.ticks = "ok", True, 0.0
        self.prereg: Any = (KEY, None)
        self.stamp = 0
        if template is not None:
            shutil.copyfile(template, folder / "volcone_candles.db")
        self.candles = CandleStore(folder / "volcone_candles.db", FEED)
        self.stored = ORIGIN - 900 if template is not None else TRUTH_START  # the end of the verified range
        put(self.file, export_to(ORIGIN // DAY - 1))  # its newest used row is T0's day - 2: the last one usable at T0
        self.write(record() if body is None else body)
        self.move(now, store=store)

    def write(self, body: Any) -> None:
        self.stamp += 1
        put(self.record, (body if isinstance(body, str) else json.dumps(body)).encode(), self.stamp)

    def move(self, now: float, *, store: bool = True) -> None:
        self.now = now
        self.frame = frame_at(self.truth, int(now), since=int(now) - 500 * 900)
        if store:
            self.fill(int(now) // 900 * 900)

    def fill(self, until: int) -> None:
        if until > self.stored:
            self.candles.add_history(self.truth, (self.stored, until), int(self.now))
            self.stored = until

    def interlock(self, *, now: float) -> tuple[str | None, str | None]:
        assert now == int(self.now)  # the service's own clock
        if isinstance(self.prereg, Exception):
            raise self.prereg
        return self.prereg(now) if callable(self.prereg) else self.prereg

    def service(self, **changes: Any) -> vns.VolConeNowService:
        given: dict[str, Any] = dict(
            feed_status=lambda: self.status, feed=FEED, candles=self.candles, file_path=self.file, log_path=self.log,
            record_path=self.record, live=lambda: self.live, timer=lambda: self.ticks, prereg=self.interlock,
        )  # fmt: skip
        given.update(changes)
        frame = given.pop("frame", lambda: self.frame)
        return vns.VolConeNowService(frame, given.pop("now", lambda: self.now), **given)

    def rows(self) -> list[dict[str, Any]]:
        return stored_rows(self.log)

    def close_at(self, t: int) -> float:
        return float(self.truth["close"][self.truth["time"] == t - 900].iloc[0])


def stored_rows(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in db.execute("SELECT * FROM forecasts ORDER BY id")]
    finally:
        db.close()


@pytest.fixture()
def world(tmp_path: Path, truth: pd.DataFrame, template: Path) -> Iterator[World]:
    made = World(tmp_path, truth, template)
    yield made
    made.candles.close()


def seen(svc: vns.VolConeNowService) -> dict[str, Any]:
    """The answer while the thread runs: from memory, no check; strict JSON, in the contract's shape."""
    svc.running = True
    try:
        answer = svc.block()
    finally:
        svc.running = False
    assert json.loads(json.dumps(answer, allow_nan=False)) == answer
    return check_shape(answer, svc.feed)


def checked(svc: vns.VolConeNowService, *, ok: bool = True) -> dict[str, Any]:
    svc.refresh()
    assert not ok or svc._failure is None, svc._failure
    return seen(svc)


def said(answer: dict[str, Any]) -> tuple[str, str | None]:
    return answer["status"], answer["reason"]


def feeds_size(world: World, t0: int) -> float:
    """The size at T0 from the words of the rule: the closes at 04:00 UTC of the last 75 trading days, plain loops."""
    day, closes = dt.date(1970, 1, 1) + dt.timedelta(days=t0 // DAY), []
    while len(closes) < 75:
        if slow_trading(day):
            closes.append(world.close_at(number(day) * DAY + 14400))
        day -= dt.timedelta(days=1)
    return slow_size(closes[::-1], 74)


def counted(monkeypatch: pytest.MonkeyPatch, *names: str) -> list[str]:
    """The names of these functions of the core, once per call."""
    calls: list[str] = []
    for name in names:
        real = getattr(vn, name)
        monkeypatch.setattr(vn, name, lambda *a, real=real, name=name, **k: (calls.append(name), real(*a, **k))[1])
    return calls


def forbid(monkeypatch: pytest.MonkeyPatch, where: Any, *names: str) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("nothing of the model may be worked out, read or written here")

    for name in names:
        monkeypatch.setattr(where, name, forbidden)


CORE = ("size", "sizes", "scaled", "shape", "day_prices", "feed_size", "cone", "broke", "ratio", "stop_rule")
LOG = ("record", "settle", "give_up", "due", "summary", "freeze", "_open")


# --- what is served --------------------------------------------------------------------------------------------------


def test_the_constructor_opens_nothing(tmp_path, truth):
    folder = tmp_path / "w"
    options = {name: folder / name for name in ("file_path", "log_path", "record_path")}
    svc = vns.VolConeNowService(lambda: truth, lambda: ORIGIN, feed_status=lambda: "ok", feed=FEED,
                                candles=CandleStore(folder / "c.db", FEED), **options)  # fmt: skip
    svc.close()
    assert list(tmp_path.iterdir()) == []
    assert inspect.signature(vns.VolConeNowService).parameters["prereg"].default is pr.state


def test_a_pass_serves_the_band_of_the_rule_and_writes_that_band_as_the_origins_row(world):
    answer = checked(world.service())
    assert said(answer) == ("ready", None) and answer["prereg"]["sha256"] == KEY
    raw = export_to(ORIGIN // DAY - 1)
    daily = vf.parse(raw, today=ORIGIN // DAY).daily
    size, anchor = feeds_size(world, ORIGIN), world.close_at(ORIGIN)
    shaped = vn.shape(daily, ORIGIN)
    sized = {"available": True, "reason": None, "t0": ORIGIN, "value": answer["size"]["value"]}
    expected = vn.cone(daily, as_of=ORIGIN, anchor=anchor, shaped=shaped, sized=sized)
    for name in ("as_of", "anchor", "end_time", "points", "end", "samples"):
        assert answer[name] == expected[name], name
    assert answer["size"] == {"available": True, "reason": None, "t0": ORIGIN, "next_t0": NEXT, "have": 75, "need": 75,
                              "value": pytest.approx(size, rel=1e-12), "ratio": pytest.approx(size / (0.92 * 0.008)),
                              "word": "usual"}  # fmt: skip
    assert answer["end"]["p84"] == pytest.approx(anchor * math.exp(shaped["quantiles"][3] * size), rel=1e-12)
    assert (answer["as_of"], answer["end_time"], answer["next_origin"], answer["broke"]) == (ORIGIN, NEXT, NEXT, False)
    assert (answer["first_date"], answer["last_date"]) == ("1974-12-31", "2026-05-11")
    file = vf.parse(raw, today=ORIGIN // DAY)
    facts = {"reason": None, "detail": None, **file.facts(), "age_days": 2, "old": False}
    assert answer["data"] == {**vd.DATA_LABEL, **facts}
    assert answer["verdict"] == {"passed": True, "failed": []} and answer["off"] is None
    assert answer["warnings"] == {"recent": None, "transfer": None}

    row, = world.rows()
    assert {name: row[name] for name in PRICES} == answer["end"] and row["anchor"] == anchor
    assert (row["source"], row["source_symbol"], row["timeframe"], row["model_version"]) == (*FEED, "M15", 3)
    assert (row["prereg_sha256"], row["horizon"], row["lookback"], row["sessions"]) == (KEY, "1d", "all", 1)
    assert (row["as_of"], row["made_at"], row["end_time"], row["status"]) == (ORIGIN, ORIGIN + 10, NEXT, "pending")
    assert row["samples"] == row["separate"] == answer["samples"]
    assert row["data_sha256"] == hashlib.sha256(raw).hexdigest()
    assert (vf.iso(row["first_date"]), vf.iso(row["last_date"])) == (answer["first_date"], answer["last_date"])


def test_no_price_of_the_file_leaves_the_server(world):
    """The file's prices are near 40 and the feed's near 3,000: a level of the file would stand out."""
    answer = checked(world.service())
    numbers = [x for x in floats(answer) if x > 2]
    assert len(numbers) == 16 and min(numbers) > 0.5 * answer["anchor"] and max(numbers) < 2 * answer["anchor"]


def test_every_name_and_reason_of_the_answer_is_in_its_description(world):
    doc = vns.VolConeNowService.block.__doc__ or ""

    def names(value: Any) -> Iterator[str]:
        if isinstance(value, dict):
            for name, item in value.items():
                yield from () if re.fullmatch(r"\d{4}", name) else (name,)
                yield from names(item)
        elif isinstance(value, list):
            for item in value:
                yield from names(item)

    reasons = {reason for group in REASONS.values() for reason in group if reason is not None}
    words = {*names(checked(world.service())), *REASONS, *reasons, "not_measured", "other_feed"}
    assert {word for word in words if not re.search(rf"\b{word}\b", doc)} == set()


def test_the_record_is_served_by_name(world):
    """Whatever else the file holds stays in it; the exploratory parts never cost the walk anything."""
    body = record()
    body.update(note="a price: 41.25", last_price=41.25)
    body["walk"]["last_price"] = body["walk"]["by_year"]["1990"]["last_price"] = body["transfer"]["last_price"] = 41.25
    world.write(body)
    svc = world.service()
    answer = checked(svc)
    walk = answer["record"]["walk"]
    for name in (*WALK, "interval68", "interval95", "blocks", "sizes", "rivals"):
        assert walk[name] == body["walk"][name], name
    assert walk["years"] == {"held": 47, "judged": 47} and len(walk["by_year"]) == 47
    assert answer["record"]["recent"] == {**body["recent"], "available": True, "reason": None}
    assert (answer["record"]["transfer"]["n"], answer["record"]["transfer"]["block"]) == (192, "week")
    assert "last_price" not in json.dumps(answer) and 41.25 not in floats(answer)
    assert answer["record_file"] == {"available": True, "reason": None, "generated_at": 1_798_000_500,
                                     "data_sha256": vd.REGISTERED_SHA256, "data_last_date": "2026-12-22"}  # fmt: skip

    lost: dict[str, tuple[Callable[[dict[str, Any]], Any], str]] = {
        "not measured": (lambda b: b.update(candles=None, transfer=None, conversion=None), "not_measured"),
        "another feed": (lambda b: b["candles"].update(source="csv"), "other_feed"),
        "counts that do not add up": (lambda b: b["transfer"].update(pending=7), "invalid_record"),
        "more hits than cases": (lambda b: b["transfer"].update(inside95=193), "invalid_record"),
    }
    for change, why in lost.values():
        body = record()
        change(body)
        world.write(body)
        answer = checked(svc)
        assert answer["record"]["transfer"] == {"available": False, "reason": why}
        assert answer["record"]["walk"]["available"]
        assert said(answer) == ("ready", None) and answer["warnings"]["transfer"] is None
        assert (answer["size"]["ratio"] is None) is (why != "invalid_record")  # the conversion is of the same candles
    for made, given in ((-5, None), ("today", None), (None, None), (1_798_000_501, 1_798_000_501)):
        world.write({**record(), "generated_at": made})
        assert checked(svc)["record_file"]["generated_at"] == given


@pytest.mark.parametrize(("usual", "word"), [(0.003, "large"), (0.03, "small")])
def test_the_size_has_its_word_from_the_measured_conversion_only(world, usual, word):
    world.write({**record(), "usual": usual})
    size = checked(world.service())["size"]
    assert size["word"] == word and size["ratio"] == pytest.approx(size["value"] / (0.92 * usual))
    world.write({**record(), "usual": usual, "conversion": {"value": None, "pairs": 99}})
    again = checked(world.service())["size"]
    assert again == {**size, "ratio": None, "word": None}


# --- nothing without a key, nothing without an accepted record -------------------------------------------------------


def with_a_due_row(world: World) -> None:
    log = vl.ForecastLog(world.log, FEED)
    log.record([log_row(ORIGIN - DAY, prereg=KEY, version=3)])  # ended at this very origin; its candles are verified
    log.close()


@pytest.mark.parametrize("prereg", [*NO_KEY, RuntimeError("the interlock broke")], ids=str)
def test_without_a_key_nothing_is_worked_out_written_or_served(world, monkeypatch, caplog, prereg):
    """Everything else is as good as it can be: a live feed at an origin, a whole store, a record that passed, and a row
    that is due."""
    caplog.set_level(logging.DEBUG)
    with_a_due_row(world)
    before = {path: digest(path) for path in world.folder.iterdir()}
    forbid(monkeypatch, vn, *CORE, "check_record")
    forbid(monkeypatch, vl.ForecastLog, *LOG)
    forbid(monkeypatch, world.candles, "run")
    world.prereg = prereg
    why = prereg[1] if isinstance(prereg, tuple) else "prereg_changed"
    svc = world.service()
    for _ in range(3):
        answer = checked(svc)
        assert said(answer) == ("unavailable", why) and answer["size"] is None and answer["off"] is None
        assert answer["prereg"] == {"file": pr.FILE, "sha256": None, "reason": why}
        world.now += 5
        world.ticks += 5
    assert answer["data"]["last_date"] == "2026-05-11"  # dates and counts only
    assert (svc._size, svc._shape, svc._cone, svc._summary, svc._off, svc._state["record"]) == (None,) * 6
    assert {path: digest(path) for path in world.folder.iterdir()} == before and caplog.records == []


REFUSED: dict[str, tuple[Callable[[World], Any], str]] = {
    "none": (lambda w: w.record.unlink(), "no_record"),
    "of another text": (lambda w: w.write({**record(), "prereg_sha256": OTHER_KEY}), "other_prereg"),
    "of version 2": (lambda w: w.write({**record(), "model_version": 2}), "other_model"),
    "of other bytes": (lambda w: w.write({**record(), "data": {"sha256": "0" * 64}}), "other_file"),
    "a verdict its figures do not give": (
        lambda w: w.write({**record(passed=False), "verdict": {"passed": True, "failed": []}}), "invalid_record"),
    "not JSON": (lambda w: w.write("{not json"), "invalid_record"),
    "NaN": (lambda w: w.write(json.dumps({**record(), "usual": float("nan")})), "invalid_record"),
    "too deep": (lambda w: w.write("[" * 100_000), "invalid_record"),
}  # fmt: skip


@pytest.mark.parametrize("name", REFUSED)
def test_without_an_accepted_record_nothing_is_worked_out_written_or_served(world, monkeypatch, name):
    change, why = REFUSED[name]
    change(world)
    with_a_due_row(world)
    before = {path: digest(path) for path in world.folder.iterdir()}
    with monkeypatch.context() as patch:
        forbid(patch, vn, *CORE)
        forbid(patch, vl.ForecastLog, *LOG)
        forbid(patch, world.candles, "run")
        svc = world.service()
        for _ in range(2):
            answer = checked(svc)
            assert said(answer) == ("unavailable", why) and answer["prereg"]["sha256"] == KEY
            assert answer["size"] is None and answer["record_file"]["reason"] == why
        assert (svc._size, svc._shape, svc._cone, svc._summary, svc._off) == (None,) * 5
    assert {path: digest(path) for path in world.folder.iterdir()} == before
    world.write(record())  # the script has run: the next check has everything, the waiting row too
    assert said(checked(svc)) == ("ready", None)
    assert [(r["as_of"], r["status"]) for r in world.rows()] == [(ORIGIN - DAY, "scored"), (ORIGIN, "pending")]


def test_the_real_interlock_decides_before_and_after_the_freeze(world):
    folder = world.folder / "prereg"
    folder.mkdir()
    for ext in (".md", ".json"):
        shutil.copyfile(pr.FOLDER / (pr.NAME + ext), folder / (pr.NAME + ext))
    world.prereg = lambda now: pr.state(folder, now=now)
    svc = world.service()
    assert said(checked(svc)) == ("unavailable", "no_prereg") and world.rows() == []
    lines = [f"{pr.e1_prereg.lf_sha256(folder / (pr.NAME + ext))}  {pr.NAME + ext}" for ext in (".md", ".json")]
    text = "\n".join([*lines, "frozen 2026-05-12 11:00:00 UTC", ""])
    (folder / (pr.NAME + ".sha256")).write_text(text, encoding="utf-8")
    key = pr.state(folder)[0]
    assert key is not None and said(checked(svc)) == ("unavailable", "other_prereg")  # the record names another key
    world.write({**record(), "prereg_sha256": key})
    assert said(checked(svc)) == ("ready", None) and [r["prereg_sha256"] for r in world.rows()] == [key]
    with (folder / pr.FILE).open("a", encoding="utf-8") as text:
        text.write("one more line\n")
    assert said(seen(svc)) == ("unavailable", "prereg_changed")  # before the thread's next check


# --- the walk did not pass -------------------------------------------------------------------------------------------


def test_not_passed_gives_the_size_and_the_condition_but_no_band_and_no_row(world, monkeypatch):
    world.write(record(passed=False))
    forbid(monkeypatch, vn, "shape", "cone", "broke")  # a band that is never shown is not worked out either
    svc = world.service()
    for now in (ORIGIN + 10, ORIGIN + 3600, NEXT + 10):
        world.move(now)
        answer = checked(svc)
        assert said(answer) == ("not_passed", None) and answer["verdict"] == {"passed": False, "failed": ["rivals"]}
        size = answer["size"]
        assert size["available"] and size["word"] == "usual"
        assert size["value"] == pytest.approx(feeds_size(world, size["t0"]))
        assert (size["t0"], size["next_t0"]) == ((ORIGIN, NEXT) if now < NEXT else (NEXT, NEXT + DAY))
        assert answer["record"]["walk"]["available"] and answer["record"]["forward"]["rows"] == 0
    assert not world.log.exists()
    world.file.unlink()  # the size comes from the feed: it needs no daily file
    assert said(checked(svc)) == ("not_passed", None) and seen(svc)["size"]["available"]


# --- the forward rows ------------------------------------------------------------------------------------------------

CASES = {  # name -> (seconds after the origin, changes, rows expected)
    "at once": (0, {}, 1), "59 s": (59, {}, 1), "exactly 60 s": (60, {}, 1), "half a second more": (60.5, {}, 0),
    "61 s": (61, {}, 0), "the next day": (DAY + 10, {}, 1), "a quarter hour later": (910, {}, 0),
    "a quarter hour earlier": (-890, {}, 0), "the feed is late": (10, {"status": "late"}, 0),
    "the feed is down": (10, {"status": "down"}, 0), "the feed is starting": (10, {"status": "starting"}, 0),
    "the feed does not run": (10, {"live": False}, 0), "a Saturday": (3 * DAY + 10, {}, 0),
    "a Sunday": (4 * DAY + 10, {}, 0),
}  # fmt: skip


@pytest.mark.parametrize("name", CASES)
def test_a_row_is_written_only_within_60_s_of_an_origin_with_a_live_ok_feed(world, name):
    after, changes, expected = CASES[name]
    world.move(ORIGIN + after)
    for key, value in changes.items():
        setattr(world, key, value)
    checked(world.service())
    origin = ORIGIN + after // DAY * DAY
    assert [(r["as_of"], r["made_at"]) for r in world.rows()] == [(origin, ORIGIN + after)] * expected
    assert world.log.exists() is bool(expected)


def test_a_check_every_5_s_writes_the_row_once_and_a_restart_does_not_write_it_again(world, monkeypatch):
    calls = []
    real = vl.ForecastLog.record
    monkeypatch.setattr(vl.ForecastLog, "record", lambda self, rows: calls.append(len(rows)) or real(self, rows))
    svc = world.service()
    for _ in range(4):
        checked(svc)
        world.now += 5
    svc.close()
    checked(world.service())
    assert calls == [1, 1] and [r["made_at"] for r in world.rows()] == [ORIGIN + 10]


def test_the_60_s_take_the_clock_after_the_size_and_the_percentiles(tmp_path, truth, template, monkeypatch):
    """A check that begins 40 s after the origin and works 25 s until the write is 65 s late: no row."""
    real = vn.shape
    for delay, stamps in ((0, [40]), (20, [60]), (25, [])):
        world = World(tmp_path / str(delay), truth, template, ORIGIN + 40)

        def slow(*args: Any) -> Any:
            world.now += delay
            return real(*args)

        monkeypatch.setattr(vn, "shape", slow)
        checked(world.service())
        assert [r["made_at"] - ORIGIN for r in world.rows()] == stamps
        world.candles.close()


def test_a_locked_log_is_tried_again_while_the_60_s_last(world, monkeypatch):
    """The log cannot be written, nor read: no band, since it may have been taken off; 5 s later both are back."""
    monkeypatch.setattr(vl, "BUSY_SECONDS", 0.0)  # do not wait for the lock in real time
    with_a_due_row(world)
    other = sqlite3.connect(world.log, isolation_level=None)
    other.execute("BEGIN EXCLUSIVE")
    svc = world.service()
    assert said(checked(svc, ok=False)) == ("unavailable", "log_unavailable")
    assert "record: OperationalError" in svc._failure
    other.execute("ROLLBACK")
    other.close()
    world.now += 5
    assert said(checked(svc)) == ("ready", None)
    assert [(r["as_of"], r["made_at"] - r["as_of"]) for r in world.rows()][1:] == [(ORIGIN, 15)]


def test_a_request_without_the_thread_checks_at_most_every_5_s_and_never_writes(world):
    asked: list[int] = []
    svc = world.service(feed_status=lambda: "ok", live=lambda: asked.append(1) or True)
    before = {path.name for path in world.folder.iterdir()}
    for _ in range(3):
        assert check_shape(svc.block())["status"] == "ready"
    size = svc._size
    world.ticks += vds.CHECK_SECONDS
    assert svc.block()["status"] == "ready" and svc._size is size
    assert asked == []
    assert {path.name for path in world.folder.iterdir()} == before  # at an origin: the thread would write
    svc.refresh()
    assert len(world.rows()) == 1


def test_a_due_row_is_settled_from_version_1s_store_and_counted(world):
    svc = world.service()
    checked(svc)
    world.move(NEXT + 3, store=False)
    world.fill(NEXT - 900)  # its last quarter hour is not verified yet
    answer = checked(svc)
    assert [r["status"] for r in world.rows()] == ["pending"] and answer["record"]["forward"]["n"] == 0
    world.fill(NEXT)
    world.now += 5
    answer = checked(svc)
    row, new = world.rows()
    close = world.close_at(NEXT)
    assert (row["status"], row["close_price"]) == ("scored", close)
    assert (row["close_time"], row["settled_at"]) == (NEXT, NEXT + 8)
    assert row["inside68"] == (row["p16"] <= close <= row["p84"])
    assert row["inside95"] == (row["p025"] <= close <= row["p975"])
    assert (new["as_of"], new["made_at"], new["status"]) == (NEXT, NEXT + 8, "pending")
    forward = answer["record"]["forward"]
    assert (forward["rows"], forward["n"], forward["pending"], forward["inside68"]) == (2, 1, 1, row["inside68"])
    assert forward["interval68"] is None and forward["evaluation"] is None


# --- T0: the size and the percentiles of a day -----------------------------------------------------------------------


@pytest.mark.parametrize(("caught_up", "rows"), [(25, [25]), (60, [60]), (65, [])])
def test_at_0400_a_store_that_ends_at_0345_gives_no_band_and_no_row_until_it_has_caught_up(
    tmp_path, truth, template, caught_up, rows
):
    """Version 1's thread is some seconds behind the feed. No candle but the one that closed at T0 has T0's price."""
    world = World(tmp_path, truth, template, ORIGIN, store=False)
    svc = world.service()
    for after in (0, 5, 20):
        world.now = ORIGIN + after
        answer = checked(svc)
        assert said(answer) == ("unavailable", "not_verified")
        assert answer["size"] == {"available": False, "reason": "not_verified", "t0": ORIGIN, "next_t0": NEXT,
                                  "value": None, "have": 0, "need": 75, "ratio": None, "word": None}  # fmt: skip
        assert world.rows() == [] and svc._size["value"] is None
    world.now = ORIGIN + caught_up
    world.candles.add_live(world.frame, int(world.now))  # what version 1's service does with the feed's frame
    answer = checked(svc)
    assert said(answer) == ("ready", None) and answer["size"]["value"] == pytest.approx(feeds_size(world, ORIGIN))
    assert [r["made_at"] - ORIGIN for r in world.rows()] == rows
    world.candles.close()


def test_past_0400_the_band_stays_with_the_feeds_last_close_until_the_next_one_is_there(world):
    """T0 belongs to the band's start, not to the clock: the first seconds after 04:00, and a feed that went down
    before it."""
    svc = world.service()
    world.move(NEXT - 890)
    first = checked(svc)
    assert said(first) == ("ready", None) and first["as_of"] == NEXT - 900
    world.now = NEXT + 4  # the candle that closes at 04:00 is not in the feed's frame yet
    answer = checked(svc)
    assert said(answer) == ("ready", None) and answer["as_of"] == NEXT - 900 and answer["size"] == first["size"]
    assert NEXT not in [r["as_of"] for r in world.rows()]
    world.now, world.status = NEXT + 3 * 3600, "down"
    answer = checked(svc)
    assert said(answer) == ("stale", "feed_down") and answer["size"] == first["size"]


def test_a_missing_last_candle_of_t0_is_final_and_nothing_stands_in_for_it(tmp_path, truth):
    """The quarter hour is verified and the source had no candle: no size all day, and the next T0 is a new question."""
    world = World(tmp_path, truth[truth["time"] != ORIGIN - 900].reset_index(drop=True), None, ORIGIN - 890)
    svc = world.service()
    assert said(checked(svc))[0] == "ready"  # Tuesday's T0
    for now in (ORIGIN + 910, ORIGIN + 6 * 3600):
        world.move(now)
        answer = checked(svc)
        assert said(answer) == ("unavailable", "no_candle")
        assert (answer["size"]["t0"], answer["size"]["next_t0"]) == (ORIGIN, NEXT)
    world.move(NEXT + 10)
    answer = checked(svc)
    assert said(answer) == ("ready", None) and [r["as_of"] for r in world.rows()] == [NEXT]
    world.candles.close()


def test_between_two_t0s_only_the_start_moves(world, monkeypatch):
    calls = counted(monkeypatch, "feed_size", "shape")
    looks: list[int] = []
    run = world.candles.run
    monkeypatch.setattr(world.candles, "run", lambda at, **k: looks.append(at) or run(at, **k))
    svc = world.service()
    world.live = False  # no rows to settle: only the size asks the store
    first = checked(svc)
    asked = len(looks)

    def width(answer: dict[str, Any]) -> list[float]:
        return [math.log(answer["end"][name] / answer["anchor"]) for name in PRICES]

    def same_day(answer: dict[str, Any], as_of: int) -> None:
        assert answer["as_of"] == as_of and answer["anchor"] == world.close_at(as_of)
        assert answer["size"] == first["size"] and width(answer) == pytest.approx(width(first), rel=1e-9)
        assert (answer["samples"], answer["last_date"]) == (first["samples"], first["last_date"])

    for as_of in (ORIGIN + 900, ORIGIN + 8 * 3600, NEXT - 900):
        world.move(as_of + 7)
        same_day(checked(svc), as_of)
    assert calls == ["feed_size", "shape"] and len(looks) == asked  # once for the day, and the store is left alone
    same_day(checked(world.service()), NEXT - 900)  # over a restart, from the stored candles alone
    assert calls == ["feed_size", "shape"] * 2
    put(world.file, export_to(ORIGIN // DAY + 1), 2)  # Thursday's row has come: at T0 it was not usable
    answer = checked(svc)
    assert answer["data"]["last_date"] == "2026-05-13" and calls[4:] == ["shape"]
    same_day(answer, NEXT - 900)
    # the next T0: everything is new
    world.move(NEXT + 7)
    answer = checked(svc)
    assert answer["size"]["t0"] == NEXT and answer["size"]["value"] != first["size"]["value"]
    assert answer["size"]["value"] == pytest.approx(feeds_size(world, NEXT))
    assert answer["samples"] == first["samples"] + 1 and answer["last_date"] == "2026-05-12"


def test_the_weekend_keeps_fridays_size_and_monday_brings_a_new_one(world):
    svc = world.service()
    friday, monday = ORIGIN + 2 * DAY, ORIGIN + 5 * DAY
    opening = utc(2026, 5, 17, 22)  # Sunday 18:00 New York
    for now in (friday + 20 * 3600, ORIGIN + 3 * DAY + 10, opening - 100):
        world.move(now)
        answer = checked(svc)
        assert (said(answer), answer["opens_at"]) == (("market_closed", None), opening)
        assert (answer["size"]["t0"], answer["size"]["next_t0"]) == (friday, monday)
        assert answer["record"]["walk"]["available"]
    world.move(monday - 890)  # Monday 03:45: open since Sunday evening, still with Friday's width
    answer = checked(svc)
    assert said(answer) == ("ready", None)
    assert answer["size"]["t0"] == friday and answer["end_time"] == monday - 900 + DAY
    world.move(monday + 10)
    assert checked(svc)["size"]["t0"] == monday and [r["as_of"] for r in world.rows()] == [monday]


def test_a_size_refused_for_too_few_days_is_tried_again_when_the_range_grows(tmp_path, truth, monkeypatch):
    calls = counted(monkeypatch, "feed_size")
    world = World(tmp_path, truth, None, store=False)
    start = ORIGIN - 60 * DAY
    world.candles.add_history(truth, (start, ORIGIN), ORIGIN + 10)
    svc = world.service()
    for _ in range(3):
        answer = checked(svc)
        assert said(answer) == ("unavailable", "too_few_days")
        assert (answer["size"]["have"], answer["size"]["need"]) == (42, 75)
    assert calls == ["feed_size"] and world.rows() == []  # the same range has the same answer: not worked out again
    world.candles.add_history(truth, (start - 14 * DAY, start), ORIGIN + 20)  # version 1's fill, a chunk at a time
    assert checked(svc)["size"]["have"] == 52 and len(calls) == 2
    world.candles.add_history(truth, (TRUTH_START, start - 14 * DAY), ORIGIN + 20)
    world.now = ORIGIN + 20
    answer = checked(svc)
    assert said(answer) == ("ready", None) and answer["size"]["value"] == pytest.approx(feeds_size(world, ORIGIN))
    assert [r["made_at"] - ORIGIN for r in world.rows()] == [20] and len(calls) == 3
    monkeypatch.setattr(world.candles, "run", lambda *a, **k: pytest.fail("a size that is held is not asked for again"))
    assert checked(svc)["size"] == answer["size"]
    world.candles.close()


def test_a_break_since_t0_is_said_until_the_next_t0(world):
    quiet = checked(world.service())
    truth = world.truth.copy()
    spike = truth["time"] == ORIGIN + 3600
    truth.loc[spike, ["high", "close"]] = quiet["end"]["p975"] * 1.0001
    world.truth = truth
    svc = world.service()
    told = {}
    for hours in (1, 1.25, 2, 23.75, 24):  # the spike closes at 05:15
        world.move(ORIGIN + hours * 3600 + 10)
        told[hours] = checked(svc)["broke"]
    assert told == {1: False, 1.25: True, 2: True, 23.75: True, 24: False}
    world.move(ORIGIN + 2 * 3600 + 10)
    checked(svc)
    world.frame = None  # the feed's candles are gone for a moment: what was seen stays seen
    assert checked(svc)["broke"] is True
    # A candle that closes while a check looks: the band's start is still the one before it, and so are the closes.
    world.move(ORIGIN + 1.25 * 3600 + 10)
    later = world.frame
    world.move(ORIGIN + 3600 + 10)
    frames = iter([world.frame, later])
    svc = world.service(frame=lambda: next(frames, later))
    answer = checked(svc)
    assert (answer["as_of"], answer["broke"]) == (ORIGIN + 3600, False)


# --- the band is taken off for good ----------------------------------------------------------------------------------


def fill_log(world: World, inside: list[tuple[int, int]], last: int, *, feed: tuple[str, str] = FEED,
             at: int | None = None) -> None:
    """Scored rows of version 3, one a trading day up to the origin ``last``; ``inside``: (68%, 95%) of each, oldest
    first; settled ``at`` one moment."""
    days, day = [], last
    while len(days) < len(inside):
        if vd.is_trading_day(day // DAY):
            days.append(day)
        day -= DAY
    log = vl.ForecastLog(world.log, feed)
    log.record([log_row(t, prereg=KEY, version=3, end_time=vd.end_time(t, 1)) for t in days[::-1]])
    log.close()
    now = vd.end_time(last, 1) if at is None else at
    db = sqlite3.connect(world.log)  # one transaction: hundreds of the log's own take seconds
    for t, (in68, in95) in zip(days[::-1], inside):
        close = 3000.0 if in68 else 3070.0 if in95 else 3200.0
        db.execute("UPDATE forecasts SET status = 'scored', settled_at = ?, close_price = ?, close_time = end_time, "
                   "inside68 = ?, inside95 = ?, path_complete = 1, path_high = ?, path_low = ?, stayed68 = ?, "
                   "stayed95 = ? "
                   "WHERE as_of = ? AND source = ? AND status = 'pending'",
                   (now, close, in68, in95, close, close, in68, in95, t, feed[0]))  # fmt: skip
    db.commit()
    db.close()


def bad_close(world: World, as_of: int) -> dict[str, float]:
    """A band around another price than the one the feed closes at a day later."""
    close = world.close_at(as_of + DAY)
    return {name: close * k for name, k in zip(PRICES, (1.1, 1.2, 1.3, 1.4, 1.5))}


def test_the_stop_rule_takes_the_band_off_at_once_and_for_good_while_rows_go_on(world):
    """59 rows with 30 closes inside the 68% band; the 60th is settled by the check itself, outside: 30 of 60."""
    fill_log(world, [(1, 1)] * 30 + [(0, 1)] * 29, ORIGIN - 2 * DAY)
    log = vl.ForecastLog(world.log, FEED)
    log.record([log_row(ORIGIN - DAY, prereg=KEY, version=3, **bad_close(world, ORIGIN - DAY))])
    log.close()
    world.live = False
    assert said(checked(world.service())) == ("ready", None)  # the block is not full yet
    world.live = True
    svc = world.service()
    answer = checked(svc)
    assert said(answer) == ("taken_off", None)
    assert answer["off"] == {"by": "stop", "at": ORIGIN + 10, "n": 60, "inside68": 30, "inside95": 59,
                             "source": FEED[0], "symbol": FEED[1]}  # fmt: skip
    assert answer["size"]["available"] and answer["size"]["next_t0"] == NEXT and answer["record"]["walk"]["available"]
    assert (world.rows()[-1]["as_of"], world.rows()[-1]["status"]) == (ORIGIN, "pending")  # the log goes on
    svc.close()
    svc = world.service()  # not a memory of this run: the stored rows say it
    world.move(NEXT + 10)
    assert said(checked(svc)) == ("taken_off", None) and seen(svc)["off"] == answer["off"]
    assert [(r["as_of"], r["status"]) for r in world.rows()[-2:]] == [(ORIGIN, "scored"), (NEXT, "pending")]


def test_31_of_60_leave_the_band_and_an_earlier_pending_row_holds_the_block_back(tmp_path, truth, template):
    world = World(tmp_path / "31", truth, template)
    fill_log(world, [(1, 1)] * 31 + [(0, 1)] * 29, ORIGIN - 2 * DAY)
    assert said(checked(world.service())) == ("ready", None)
    world.candles.close()
    world = World(tmp_path / "pending", truth, template)
    fill_log(world, [(0, 1)] * 60, ORIGIN - 2 * DAY)
    log = vl.ForecastLog(world.log, FEED)
    first = min(r["as_of"] for r in world.rows())
    log.record([log_row(first - DAY, prereg=KEY, version=3)])
    log.close()
    world.live = False  # nobody settles it
    assert said(checked(world.service())) == ("ready", None)
    world.candles.close()


def test_the_stop_rule_of_one_feed_takes_the_band_off_on_every_feed_and_never_mixes_two(tmp_path, truth, template):
    world = World(tmp_path / "off", truth, template)
    fill_log(world, [(0, 0)] * 60, ORIGIN - 30 * DAY, feed=OTHER)
    svc = world.service()
    answer = checked(svc)
    assert said(answer) == ("taken_off", None) and (answer["off"]["source"], answer["off"]["symbol"]) == OTHER
    assert answer["record"]["forward"]["rows"] == 1  # this feed's own: the other feed's rows are not among them
    assert [(r["source"], r["as_of"]) for r in world.rows()[-1:]] == [(FEED[0], ORIGIN)]
    world.candles.close()
    world = World(tmp_path / "two halves", truth, template)
    for feed in (FEED, OTHER):
        fill_log(world, [(0, 0)] * 59, ORIGIN - 30 * DAY, feed=feed)  # 118 rows of two feeds are no block
    assert said(checked(world.service())) == ("ready", None)
    world.candles.close()


def test_rows_of_another_text_or_model_take_nothing_off(world):
    log = vl.ForecastLog(world.log, FEED)
    days = [t for t in range(ORIGIN - 90 * DAY, ORIGIN - 2 * DAY, DAY) if vd.is_trading_day(t // DAY)][-60:]
    log.record([log_row(t, prereg=OTHER_KEY, version=3) for t in days] + [log_row(t, prereg=KEY) for t in days])
    for item in log.due(ORIGIN):
        settle(log, item, 3200.0, at=ORIGIN)
    log.record([log_row(ORIGIN - DAY, prereg=OTHER_KEY, version=3), log_row(ORIGIN - DAY, prereg=KEY)])  # both are due
    log.close()
    answer = checked(world.service())
    assert said(answer) == ("ready", None)
    assert (answer["record"]["forward"]["other_prereg"], answer["record"]["forward"]["other_versions"]) == (61, 61)
    assert [r["status"] for r in world.rows()[-3:]] == ["pending"] * 3  # nor does this service settle them


def with_an_evaluation(world: World, inside: list[tuple[int, int]], feed: tuple[str, str], at: int) -> None:
    fill_log(world, inside, ORIGIN - 30 * DAY, feed=feed)
    log = vl.ForecastLog(world.log, feed)
    assert log.freeze(vn.MODEL_VERSION, KEY, at) == 1
    log.close()


# blocks of 60 with 35 closes inside the 68% band and 55 inside the 95% band: too few, and still above the stop rule
NARROW = [(1, 1), (1, 1), (1, 1), (0, 1), (0, 1), (1, 1), (0, 1), (1, 1), (1, 1), (0, 1), (0, 0), (1, 1)] * 25
WIDE = [(1, 1)] * 300


@pytest.mark.parametrize("feed", [FEED, OTHER], ids="/".join)
def test_a_narrow_gate_takes_the_band_off_on_every_feed_while_rows_go_on(world, feed):
    with_an_evaluation(world, NARROW, feed, ORIGIN - 5 * DAY)
    svc = world.service()
    answer = checked(svc)
    assert said(answer) == ("taken_off", None)
    assert answer["off"] == {"by": "gate", "at": ORIGIN - 5 * DAY, "n": 300, "inside68": 175, "inside95": 275,
                             "source": feed[0], "symbol": feed[1]}  # fmt: skip
    world.move(NEXT + 10)
    checked(svc)
    assert [(r["source"], r["as_of"]) for r in world.rows()[-2:]] == [(FEED[0], ORIGIN), (FEED[0], NEXT)]


def test_the_gate_met_by_this_check_counts_in_the_same_answer(world):
    fill_log(world, NARROW, ORIGIN - 2 * DAY)
    log = vl.ForecastLog(world.log, FEED)
    assert log.summary(3, KEY)["1d"]["all"]["evaluation"] is None
    log.close()
    answer = checked(world.service())
    assert said(answer) == ("taken_off", None) and answer["off"]["by"] == "gate" and answer["off"]["at"] == ORIGIN + 10
    assert answer["record"]["forward"]["evaluation"]["verdict68"] == "narrow"


def test_only_a_running_feed_freezes_the_evaluation(world):
    """A page request on a server whose feed is off writes nothing: no evaluation that would take the band off."""
    fill_log(world, NARROW, ORIGIN - 2 * DAY)
    world.live = False
    answer = check_shape(world.service().block())
    assert said(answer) == ("ready", None) and answer["record"]["forward"]["evaluation"] is None
    with closing(sqlite3.connect(world.log)) as db:
        assert db.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0] == 0


@pytest.mark.parametrize("band", ["68", "95"])
def test_a_gate_that_is_narrow_for_one_of_the_two_bands_is_enough(world, band):
    """Of 60 closes 36 and 57 are inside, or 41 and 53: the other band keeps its promise, the stop rule is not met."""
    in68, in95 = {"68": (36, 57), "95": (41, 53)}[band]
    block = [(int(k * 37 % 60 < in68), int(k * 37 % 60 < in95)) for k in range(60)]  # spread evenly over the weeks
    with_an_evaluation(world, block * 5, FEED, ORIGIN - 5 * DAY)
    answer = checked(world.service())
    found = answer["record"]["forward"]["evaluation"]
    assert {name: found["verdict" + name] for name in ("68", "95")} == {"68": "ok", "95": "ok", band: "narrow"}
    assert said(answer) == ("taken_off", None) and answer["off"]["by"] == "gate"


def test_a_wide_gate_keeps_the_band(world):
    with_an_evaluation(world, WIDE, FEED, ORIGIN - 5 * DAY)
    answer = checked(world.service())
    assert said(answer) == ("ready", None) and answer["off"] is None
    assert answer["record"]["forward"]["evaluation"]["verdict68"] == "wide"


def test_the_earliest_reason_is_the_one_that_is_named(world):
    with_an_evaluation(world, NARROW, OTHER, ORIGIN - 5 * DAY)
    fill_log(world, [(0, 1)] * 60, ORIGIN - 40 * DAY, at=ORIGIN - 20 * DAY)
    svc = world.service()
    assert checked(svc)["off"]["by"] == "stop"
    svc.close()
    world.log.unlink()
    with_an_evaluation(world, NARROW, OTHER, ORIGIN - 25 * DAY)
    fill_log(world, [(0, 1)] * 60, ORIGIN - 40 * DAY, at=ORIGIN - 20 * DAY)
    assert checked(world.service())["off"]["by"] == "gate"


# --- a log that cannot be read ---------------------------------------------------------------------------------------


def of_another_program(path: Path) -> None:
    path.unlink()
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE notes (a)")
    db.close()


def with_a_newer_schema(path: Path) -> None:
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version = 9")
    db.close()


def no_database(path: Path) -> None:
    path.write_bytes(b"not a database at all" * 100)


@pytest.mark.parametrize("damage", [no_database, of_another_program, with_a_newer_schema])
def test_a_log_that_cannot_be_read_shows_no_band(world, damage):
    svc = world.service()
    assert said(checked(svc)) == ("ready", None)
    svc.close()
    good = world.log.read_bytes()
    damage(world.log)
    world.move(ORIGIN + 3600)
    for made in (svc, world.service()):  # on the very next check, and after a restart
        answer = checked(made, ok=False)
        assert said(answer) == ("unavailable", "log_unavailable") and answer["off"] is None
        assert answer["record"]["forward"] == {"available": False, "reason": "log_unavailable"}
        assert answer["record"]["walk"]["available"] and answer["size"]["available"]
        made.close()
    world.log.write_bytes(good)
    assert said(checked(svc)) == ("ready", None)


def test_the_row_is_written_even_while_the_stop_state_is_not_known(world, monkeypatch):
    with_a_due_row(world)
    real = vl.ForecastLog._open

    def only_writing(self: vl.ForecastLog, mode: str) -> sqlite3.Connection:
        if mode == "ro":
            raise sqlite3.OperationalError("a stand-in")
        return real(self, mode)

    monkeypatch.setattr(vl.ForecastLog, "_open", only_writing)
    answer = checked(world.service(), ok=False)
    assert said(answer) == ("unavailable", "log_unavailable")
    assert [r["as_of"] for r in world.rows()] == [ORIGIN - DAY, ORIGIN]


def test_no_log_and_an_empty_log_have_taken_nothing_off(world):
    world.live = False
    svc = world.service()
    assert said(checked(svc)) == ("ready", None) and not world.log.exists()
    world.log.touch()
    assert said(checked(svc)) == ("ready", None) and world.log.stat().st_size == 0


# --- lost between two checks -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("lost", [*NO_KEY, RuntimeError("the interlock broke"), (OTHER_KEY, None)], ids=str)
def test_a_lost_key_takes_everything_away_at_the_next_answer(world, lost):
    svc = world.service()
    assert said(checked(svc)) == ("ready", None)
    rows = world.rows()
    world.prereg = lost
    why = "prereg_changed" if isinstance(lost, Exception) else lost[1] or "other_prereg"
    for answer in (seen(svc), checked(svc)):  # before the next check, and after it
        assert said(answer) == ("unavailable", why)  # check_shape: no size, no price, no record
    world.move(NEXT + 10)
    checked(svc)
    assert world.rows() == rows  # neither settled nor joined by another
    world.prereg = (KEY, None)
    assert said(checked(svc)) == ("ready", None) and len(world.rows()) == 2


@pytest.mark.parametrize("name", REFUSED)
def test_a_lost_record_takes_everything_away_at_the_next_answer(world, name):
    svc = world.service()
    assert said(checked(svc)) == ("ready", None)
    change, why = REFUSED[name]
    change(world)
    for answer in (seen(svc), checked(svc)):
        assert said(answer) == ("unavailable", why)
    assert (svc._size, svc._shape, svc._cone, svc._summary) == (None,) * 4


def test_a_record_that_comes_or_changes_its_verdict_is_believed_at_the_next_answer(world):
    svc = world.service()
    checked(svc)
    world.write(record(passed=False))
    answer = seen(svc)
    assert said(answer) == ("not_passed", None) and answer["size"]["available"]
    world.record.unlink()
    checked(svc)
    world.write(record())
    answer = seen(svc)  # accepted, but nothing has been worked out under it yet
    assert said(answer) == ("warming_up", None) and answer["size"] is None and answer["verdict"]["passed"]
    assert said(checked(svc)) == ("ready", None)


def test_a_key_and_a_record_that_change_together_leave_nothing_of_the_old_key(world):
    svc = world.service()
    checked(svc)
    world.prereg = (OTHER_KEY, None)
    world.write({**record(), "prereg_sha256": OTHER_KEY})
    answer = seen(svc)
    assert said(answer) == ("warming_up", None) and answer["size"] is None and answer["prereg"]["sha256"] == OTHER_KEY
    assert answer["record"]["forward"] == {"available": False, "reason": "log_unavailable"}  # not read for this key yet
    assert said(checked(svc)) == ("ready", None) and [r["prereg_sha256"] for r in world.rows()] == [KEY, OTHER_KEY]


def test_what_took_the_band_off_goes_with_the_key_or_the_record_and_comes_back_with_them(world):
    fill_log(world, [(0, 1)] * 60, ORIGIN - 2 * DAY)
    svc = world.service()
    off = checked(svc)["off"]
    assert off["by"] == "stop"
    world.prereg = NO_KEY[1]
    assert said(seen(svc)) == ("unavailable", "prereg_changed")  # check_shape: nothing of the log either
    world.prereg = (KEY, None)
    world.record.unlink()
    assert said(seen(svc)) == ("unavailable", "no_record")
    checked(svc)
    world.write(record())
    assert said(checked(svc)) == ("taken_off", None) and seen(svc)["off"] == off


def test_a_lost_daily_file_takes_the_band_away_at_the_next_answer(world):
    svc = world.service()
    good = checked(svc)
    raw = world.file.read_bytes()
    other_header = raw.replace(b'"Date"', b'"Day"')
    for change, why, detail in ((world.file.unlink, "no_file", "no_file"),
                                (lambda: put(world.file, other_header, 5), "invalid_file", "header")):
        change()
        for answer in (seen(svc), checked(svc)):
            assert said(answer) == ("unavailable", why) and answer["data"]["reason"] == detail
            assert answer["size"] == good["size"]  # neither this nor the records rest on the file
            assert answer["record"]["walk"]["available"]
        put(world.file, raw, 6)
        assert checked(svc)["end"] == good["end"]


def test_the_file_is_read_by_a_reader_of_its_own(world):
    """Version 2's reader belongs to version 2's thread."""
    other = DailyWorld(world.folder / "2", None).service()
    svc = world.service()
    assert isinstance(svc.reader, vf.DailyFileReader) and svc.reader is not other.reader


# --- the two warnings ------------------------------------------------------------------------------------------------


def with_bad_figures() -> dict[str, Any]:
    body = record()
    body["recent"].update(inside68=140, stayed68=100)  # 55% of 253
    rows = [{"as_of": ORIGIN - k * DAY, "status": "scored", "inside68": k % 6 > 0, "inside95": True,
             "path_complete": False} for k in range(192)]  # fmt: skip
    body["transfer"] = json.loads(json.dumps(vd.tally(rows, block="week")))  # 83%
    return body


def test_the_warnings_last_until_this_feeds_forward_log_has_its_evaluation(tmp_path, truth, template):
    world = World(tmp_path / "w", truth, template, body=with_bad_figures())
    with_an_evaluation(world, WIDE, OTHER, ORIGIN - 5 * DAY)  # another feed's says nothing about this one
    svc = world.service()
    assert checked(svc)["warnings"] == {"recent": "narrow", "transfer": "wide"}
    fill_log(world, WIDE, ORIGIN - 2 * DAY)
    world.ticks += vds.SUMMARY_EVERY
    answer = checked(svc)  # the gate is met and the evaluation frozen by this check
    assert answer["record"]["forward"]["evaluation"] is not None and said(answer) == ("ready", None)
    assert answer["warnings"] == {"recent": None, "transfer": None}
    world.write({**with_bad_figures(), "candles": {"source": "csv", "symbol": "XAUUSD", "timeframe": "M15"}})
    svc.close()
    world.log.unlink()
    assert checked(world.service())["warnings"] == {"recent": "narrow", "transfer": None}  # not a test on this feed
    world.candles.close()


# --- the status, in its order ----------------------------------------------------------------------------------------


def test_the_status_order_first_match_wins(tmp_path, truth):
    """Every problem at once, taken away one by one in the order of the contract."""
    saturday = ORIGIN + 3 * DAY
    world = World(tmp_path, truth, None, saturday)
    raw = world.file.read_bytes()
    world.file.unlink()
    world.record.unlink()
    world.prereg, world.status = (None, "code_changed"), "down"
    frame, world.frame = world.frame, None
    svc = world.service()
    assert said(seen(svc)) == ("warming_up", None) and seen(svc)["next_origin"] is None  # no check has ended yet
    assert said(checked(svc)) == ("unavailable", "code_changed")
    world.prereg = (KEY, None)
    assert said(checked(svc)) == ("unavailable", "no_record")
    world.write(record(passed=False))
    with_an_evaluation(world, NARROW, OTHER, ORIGIN - DAY)
    log = world.log.read_bytes()
    world.log.write_bytes(b"x" * 1000)
    assert said(checked(svc, ok=False)) == ("not_passed", None) and seen(svc)["size"] is None  # no candle yet
    world.write(record())
    assert said(checked(svc, ok=False)) == ("unavailable", "log_unavailable")
    svc.close()
    world.log.write_bytes(log)
    assert said(checked(svc)) == ("taken_off", None) and seen(svc)["size"] is None
    svc.close()
    world.log.unlink()
    assert said(checked(svc)) == ("unavailable", "no_file")
    put(world.file, raw[:-20], 2)
    assert said(checked(svc)) == ("unavailable", "invalid_file")
    put(world.file, raw, 3)
    assert said(checked(svc)) == ("unavailable", "feed_down")
    world.status = "ok"
    assert said(checked(svc)) == ("unavailable", "no_candles")
    world.frame = frame
    assert said(checked(svc)) == ("market_closed", None)
    world.move(ORIGIN + 5 * DAY + 3600, store=False)  # Monday, and the store has stood still since Saturday
    world.status = "late"
    assert said(checked(svc)) == ("unavailable", "not_verified")
    world.fill(int(world.now))
    assert said(checked(svc)) == ("stale", "feed_late")
    world.status = "ok"
    assert said(checked(svc)) == ("ready", None)
    world.now += 900 + vds.FRESH_GRACE
    assert said(checked(svc)) == ("stale", "old_candle")
    assert world.rows() == []
    world.candles.close()


def test_an_expired_file_gives_no_band_and_no_row_but_keeps_the_size(tmp_path, truth, template):
    for age, status, rows in ((100, ("ready", None), 1), (101, ("unavailable", "file_expired"), 0)):
        world = World(tmp_path / str(age), truth, template, NEXT + 10)
        put(world.file, export_to(NEXT // DAY - age + 1), 2)  # the row before its newest is the last one used
        answer = checked(world.service())
        assert said(answer) == status and (answer["data"]["age_days"], answer["data"]["old"]) == (age, True)
        assert len(world.rows()) == rows and answer["size"]["available"]
        world.candles.close()


def test_the_bands_own_reasons_reach_the_answer(tmp_path, truth, monkeypatch):
    def with_day(change: Callable[[float], float]) -> pd.DataFrame:
        frame = truth.copy()
        at = frame["time"] == ORIGIN - 20 * DAY - 900
        frame.loc[at, ["open", "high", "low", "close"]] = change(float(frame["close"][at].iloc[0]))
        return frame

    flat = truth.assign(open=3000.0, high=3000.0, low=3000.0, close=3000.0)
    gone = [t - 900 - 900 * k for t in range(ORIGIN - 34 * DAY, ORIGIN - 28 * DAY, DAY) for k in range(4)]
    holed = truth[~truth["time"].isin(gone)].reset_index(drop=True)
    cases = {"implausible_move": with_day(lambda p: p * 1.4), "no_movement": flat, "days_missing": holed}
    for name, frame in cases.items():
        world = World(tmp_path / name, frame, None)
        world.candles.add_history(frame, (TRUTH_START, ORIGIN), ORIGIN + 10)
        answer = checked(world.service())
        assert said(answer) == ("unavailable", name)
        assert (answer["size"]["reason"], answer["size"]["value"]) == (name, None)
        assert answer["size"]["have"] == 75 and not world.log.exists()
        world.candles.close()
    monkeypatch.setattr(vn, "MIN_SAMPLES", 20_000)
    world = World(tmp_path / "short", truth, None)
    answer = checked(world.service())
    assert said(answer) == ("unavailable", "history_too_short") and answer["size"]["available"] and world.rows() == []
    world.candles.close()


# --- beside versions 1 and 2 -----------------------------------------------------------------------------------------


def test_versions_1_and_2_answer_and_log_as_before_and_no_file_holds_another_models_row(tmp_path, truth, template):
    """The three services in one folder over two origins, against versions 1 and 2 alone."""

    def life(folder: Path, with_3: bool) -> tuple[list[Any], list[Any], list[Any]]:
        world = World(folder, truth, template)
        old_world = OldWorld(ORIGIN + 10)
        answers = []
        old = version_1(folder, old_world, FakeSource(truth), prereg=("f" * 64, None))
        two = DailyWorld(folder, None, candles=old.store)
        two.file, two.log = world.file, folder / "volcone_daily.db"
        put(world.file, export_to(ORIGIN // DAY - 1))
        second, third = two.service(), world.service(candles=old.store)
        for now in (ORIGIN + 10, ORIGIN + 3600, NEXT + 10, NEXT + 20):
            old_world.now = two.now = world.now = now
            old_world.frame = two.frame = world.frame = frame_at(truth, now, since=now - 500 * 900)
            old.refresh()
            second.refresh()
            if with_3:
                assert said(checked(third)) == ("ready", None)
            assert old._failure is None and second._failure is None
            second.running = True
            answers.append([old.block("4h"), old.block("24h"), second.block()])
        second.close()
        third.close()
        old.close()
        world.candles.close()
        return answers, stored_rows(folder / "volcone_daily.db"), stored_rows(folder / "volcone_now.db")

    answers, daily_rows, none = life(tmp_path / "alone", False)
    again, same_rows, now_rows = life(tmp_path / "three", True)
    assert none == [] and answers == again and daily_rows == same_rows and len(daily_rows) == 6
    assert {r["model_version"] for r in same_rows} == {2}
    assert {r["model_version"] for r in now_rows} == {3}
    assert [(r["as_of"], r["status"]) for r in now_rows] == [(ORIGIN, "scored"), (NEXT, "pending")]
    alone, three = ({path.name for path in (tmp_path / name).iterdir()} for name in ("alone", "three"))
    assert three - alone == {"volcone_now.db"}


# --- failures stay in the service ------------------------------------------------------------------------------------


def test_a_failing_store_costs_neither_the_held_size_nor_the_band_but_the_next_days(world, monkeypatch, caplog):
    svc = world.service()
    first = checked(svc)

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patch:
        patch.setattr(world.candles, "run", broken)
        world.move(ORIGIN + 3600)
        answer = checked(svc)  # the size is held: the store is not even asked
        assert said(answer) == ("ready", None) and answer["size"] == first["size"]
        world.move(NEXT + 10)
        answer = checked(svc, ok=False)
        assert said(answer) == ("unavailable", "failed") and answer["size"] is None  # yesterday's never stands in
        assert "size: OperationalError" in svc._failure and [r["as_of"] for r in world.rows()] == [ORIGIN]
    world.now += 20
    answer = checked(svc)
    assert said(answer) == ("ready", None) and answer["size"]["t0"] == NEXT
    rows = [(r["as_of"], r["made_at"] - r["as_of"], r["status"]) for r in world.rows()]
    assert rows == [(ORIGIN, 10, "scored"), (NEXT, 30, "pending")]
    failed = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert {(r.name, r.getMessage()) for r in failed} == {("tradepilot.volcone_now", f"volcone now: {step} failed")
                                                          for step in ("size", "settle_row")}  # fmt: skip


def test_a_failure_is_logged_at_most_every_300_s(world, monkeypatch, caplog):
    monkeypatch.setattr(vn, "cone", lambda *a, **k: (_ for _ in ()).throw(ArithmeticError("the cone broke")))
    svc = world.service()
    for k in range(61):
        world.ticks = 1000.0 + 5 * k
        assert said(checked(svc, ok=False)) == ("unavailable", "failed") and svc._failure == "cone: ArithmeticError"
    assert [r.getMessage() for r in caplog.records] == ["volcone now: cone failed"] * 2 and world.rows() == []


@pytest.mark.parametrize("part", ["frame", "now", "feed_status", "live", "candles", "file", "log", "record", "nothing"])
def test_block_and_refresh_never_raise(world, monkeypatch, part):
    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("broken")

    good = world.service()
    checked(good)
    svc = world.service(**({part: broken} if part in ("frame", "now", "feed_status", "live") else {}))
    targets = {"candles": (world.candles, "run"), "file": (svc.reader, "current"), "log": (vl.ForecastLog, "_conn"),
               "record": (vn, "check_record")}  # fmt: skip
    if part in targets:
        monkeypatch.setattr(*targets[part], broken)
    expected = {"feed_status": ("stale", "feed_down"), "live": ("ready", None), "nothing": ("ready", None),
                "log": ("unavailable", "log_unavailable")}.get(part, ("unavailable", "failed"))  # fmt: skip
    for _ in range(2):
        svc.refresh()
        assert (svc._failure is None) == (part == "nothing")
        assert said(seen(svc)) == expected
        world.ticks += 5
        assert said(check_shape(svc.block())) == expected
    good._now = broken  # one that worked, and then its clock is gone
    assert said(seen(good)) == ("unavailable", "failed") and seen(good)["size"] is None
    good.refresh()


def test_a_frame_without_a_price_is_a_failure_not_an_anchor(world):
    good = world.frame
    for bad in (math.nan, 0.0):
        world.frame = good.copy()
        world.frame.loc[world.frame.index[-2], "close"] = bad
        svc = world.service()
        assert said(checked(svc, ok=False)) == ("unavailable", "failed") and "frame: ValueError" in svc._failure
    assert world.rows() == []


def test_an_answer_never_waits_for_a_check_under_way(world):
    inside, leave = threading.Event(), threading.Event()
    hold = []

    def frame() -> pd.DataFrame:
        if hold:
            inside.set()
            assert leave.wait(30)
        return world.frame

    svc = world.service(frame=frame)
    good = checked(svc)
    hold.append(1)
    svc.running = True
    worker = threading.Thread(target=svc.refresh, daemon=True)
    worker.start()
    try:
        assert inside.wait(30) and svc.block() == good
        svc.refresh()  # a second check is skipped, not queued
    finally:
        leave.set()
        worker.join(30)
    assert not worker.is_alive()


def test_close_leaves_version_1s_store_open(world):
    svc = world.service()
    checked(svc)
    svc.close()
    svc.close()
    assert svc.log._db is None and world.candles._db is not None and len(world.candles.run(ORIGIN - 900)[0]) > 0


def test_the_modules_of_version_3_never_reach_the_signal_rule_and_ask_no_source():
    for name in ("core/signal.py", "core/filters.py", "live.py", "journal.py", "notify.py"):
        assert not any("volcone" in found for found in imported(APP_DIR / name)), name
    forbidden = {"backend.app.live", "backend.app.journal", "backend.app.notify", "backend.app.core.signal",
                 "backend.app.core.filters", "backend.app.core.retdist"}  # fmt: skip
    for name in ("core/volcone_now.py", "volcone_now_prereg.py", "volcone_now_service.py"):
        found, source = imported(APP_DIR / name), (APP_DIR / name).read_text(encoding="utf-8")
        assert not found & forbidden and not any(".datasource" in x for x in found), name
        assert "fetch_" not in source and "сигнал" not in source.casefold(), name
    assert volcone_store.MAX_CALLS_PER_DAY == 120  # version 1's own fill, which this model adds nothing to
