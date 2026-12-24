"""GET /api/vol-cone-daily («Урт хугацаа (spot өдрийн)», the cone's model version 2) in the web app, on the site fixture
of test_web.py: the route, the three files beside the journal, the thread "volcone-daily", the shutdown and the backup.

Every answer read here goes through ``check_shape``, written from the docstring of ``VolConeDailyService.block``. Every
price is invented and every file lies in tmp_path: the owner's daily file is never read or looked for, and no test
writes a hash file of the pre-registration (an open interlock is a stand-in for the service's default one). What a test
expects of another thread is waited for (waits.py), never slept for.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterator

import pytest
from fastapi.testclient import TestClient

from backend.app import backup, main, notify, volcone_service
from backend.app import volcone_daily_file as vf
from backend.app import volcone_daily_log as vl
from backend.app import volcone_daily_prereg as pr
from backend.app import volcone_daily_service as vds
from backend.app.config import Settings
from backend.app.core import sessions
from backend.app.core import volcone_daily as vd
from backend.app.volcone_store import CandleStore
from backend.tests.test_k1_feed_start import Loop
from backend.tests.test_live import opens_at, strict_json
from backend.tests.test_volcone_daily import KEY, altered, record, scored, utc  # noqa: F401 - record is a fixture
from backend.tests.test_volcone_daily_log import row as log_row
from backend.tests.test_volcone_daily_service import (
    assert_no_band,
    assert_no_record,
    daily_bytes,
    digest,
    floats,
    has_band,
    models,
    put,
)
from backend.tests.test_web import (
    FRIDAY,
    PUBLIC_FILES,
    PUBLIC_ROUTES,
    SATURDAY,
    data_paths,
    event,
    member_request,
    site,  # noqa: F401 - the fixture
    stream_endpoint,
    walk,
)
from backend.tests.waits import PATIENCE, PROMPT, wait_for

ROUTE = "/api/vol-cone-daily"
THREAD = "volcone-daily"
FEED = ("fake", "XAUTEST")  # test_live.FakeSource
CSV, LOG, RECORD = "xauusd_daily_spot.csv", "volcone_daily.db", "volcone_daily_record.json"
REAL_DATA = Path(__file__).resolve().parents[2] / "data"
DAY = 86400
THURSDAY = 1181  # the source's cursor at Thursday 19 November 2026, 04:00:03 UTC: an origin of both horizons ...
NEXT_DAY = 1277  # ... and a day later: the end of that 1d row, and an origin of 1d only
ORIGIN = utc(2026, 11, 19, 4)
NEWEST = utc(2026, 11, 18) // DAY  # the invented file's newest row, which no cone uses
# What the page asks beside the new card, with the feed's own answers first.
OTHER_ROUTES = (
    "/api/state", "/api/quote", "/api/vol-cone", "/api/vol-cone?horizon=24h", "/api/vol-cone?horizon=7d",
    "/api/range-cone", "/api/range-cone?tf=M15&horizon=4h", "/api/candles?timeframe=M15&limit=300", "/api/ledger/latest",
)  # fmt: skip

# --- the contract: the docstring of VolConeDailyService.block, in code ---------------------------------------------------

INTERLOCK = {"no_prereg", "prereg_changed", "code_changed", "frozen_later"}
LATE = {"feed_late", "feed_down", "feed_not_running"}
REASONS: dict[str, set[str | None]] = {
    "ready": {None}, "market_closed": {None}, "warming_up": {None}, "stale": {*LATE, "old_candle"},
    "unavailable": {*INTERLOCK, *LATE, "no_file", "invalid_file", "no_candles", "file_expired", "failed"},
}  # fmt: skip
NO_RECORD = {*INTERLOCK, "no_record", "invalid_record", "other_model", "other_file", "other_prereg"}
WITHOUT = {"walk": NO_RECORD, "transfer": {*NO_RECORD, "not_measured", "other_feed"}, "forward": {*INTERLOCK, "log_unavailable"}}
THIN = {"history_too_short", "too_few_separate", "too_few_samples"}  # a model without a band beside one with a band
COUNTS = ("rows", "n", "inside68", "inside95", "pending", "unscorable", "n_path", "stayed68", "stayed95", "blocks")
VERDICTS = ("ok", "narrow", "wide")
PRICES = ("p025", "p16", "p50", "p84", "p975")
FACTS = ("sha256", "rows", "used_rows", "sunday_rows", "first_date", "last_date", "first_year")
Holds = Callable[[Any], bool]


def only(*values: Any) -> Holds:
    return lambda x: x in values


def maybe(holds: Holds) -> Holds:
    return lambda x: x is None or holds(x)


def whole(x: Any) -> bool:
    return type(x) is int and x >= 0


def moment(x: Any) -> bool:
    return whole(x) and x > 200_000_000  # UTC seconds (a walk's first origins are of the 1970s)


def price(x: Any) -> bool:
    return type(x) is float and x > 0


def hexadecimal(x: Any) -> bool:
    return isinstance(x, str) and re.fullmatch(r"[0-9a-f]{64}", x) is not None


def date(x: Any) -> bool:
    return isinstance(x, str) and re.fullmatch(r"\d{4}-\d\d-\d\d", x) is not None


def interval(x: Any) -> bool:
    return isinstance(x, list) and len(x) == 2 and all(type(v) is float for v in x) and 0 <= x[0] <= x[1] <= 1


def years(x: Any) -> bool:
    return all(re.fullmatch(r"\d{4}", y) and set(c) == {"n", "inside68", "inside95"} and all(map(whole, c.values()))
               for y, c in x.items())  # fmt: skip


nothing = only(None)
FACT_KINDS: dict[str, Holds] = {
    "sha256": hexadecimal, "rows": whole, "used_rows": whole, "sunday_rows": whole, "first_date": date, "last_date": date,
    "first_year": whole,
}  # fmt: skip


def fields(part: dict[str, Any], expected: dict[str, Holds], where: str) -> None:
    """Exactly these names, each with a value of its kind."""
    assert set(part) == set(expected), (where, set(part) ^ set(expected))
    for name, holds in expected.items():
        assert holds(part[name]), (where, name, part[name])


def check_record(name: str, part: dict[str, Any]) -> None:
    if not part["available"]:
        return fields(part, {"available": only(False), "reason": only(None, *WITHOUT[name])}, name)
    walk_, forward = name == "walk", name == "forward"
    expected: dict[str, Holds] = {
        "available": only(True), "reason": nothing, "block": only("year" if walk_ else "week"),
        **{count: whole for count in COUNTS}, "since": maybe(moment), "last": maybe(moment), "by_year": years,
        **{f"interval{band}": nothing if forward else maybe(interval) for band in ("68", "95")},
        **{f"verdict{band}": only(None, *VERDICTS) if walk_ else nothing for band in ("68", "95")},
    }  # fmt: skip
    if forward:
        expected |= {"gate_met": lambda x: type(x) is bool, "evaluation": maybe(lambda x: isinstance(x, dict)),
                     "other_versions": whole, "other_prereg": whole}  # fmt: skip
        if part["evaluation"] is not None:
            assert part["gate_met"] is True
            fields(part["evaluation"], {
                "evaluated_at": moment, "last_as_of": moment, "by_year": years,
                **{count: whole for count in ("n", "weeks", "inside68", "inside95", "pending", "unscorable")},
                **{f"interval{band}": interval for band in ("68", "95")},
                **{f"verdict{band}": only(*VERDICTS) for band in ("68", "95")},
            }, "evaluation")  # fmt: skip
    fields(part, expected, name)


def check_model(model: dict[str, Any], steps: int, start: Any, end_time: Any, band: bool, without: str) -> None:
    has = model["available"]
    assert type(has) is bool and (band or not has)
    fields(model, {
        "available": only(has), "reason": nothing if has else only(*THIN) if band else only(without),
        "first_date": date if has else maybe(date) if band else nothing,
        "last_date": date if has else maybe(date) if band else nothing,
        "samples": whole if band else only(0), "separate": whole if band else only(0),
        "points": (lambda x: len(x) == steps + 1) if has else only([]),
        "end": (lambda x: set(x) == set(PRICES)) if has else nothing, "record": lambda x: isinstance(x, dict),
    }, "model")  # fmt: skip
    for step, point in enumerate(model["points"]):
        fields(point, {"step": only(step), "time": moment, **{name: price for name in PRICES}}, "point")
        assert [point[name] for name in PRICES] == sorted(point[name] for name in PRICES)
    if has:
        assert (model["points"][0]["time"], model["points"][-1]["time"]) == (start, end_time)
        assert {name: model["points"][-1][name] for name in PRICES} == model["end"]
    assert list(model["record"]) == ["walk", "transfer", "forward"]
    for name, part in model["record"].items():
        check_record(name, part)


def check_shape(answer: dict[str, Any]) -> dict[str, Any]:
    status, reason = answer["status"], answer["reason"]
    assert reason in REASONS[status], (status, reason)
    band = status in ("ready", "stale")  # a band comes with these two only
    fields(answer, {
        "feed": only({"source": FEED[0], "symbol": FEED[1], "timeframe": "M15"}), "model_version": only(2),
        "model": only("volcone-daily"), "calendar": only(sessions.CALENDAR_LABEL), "status": only(status),
        "reason": only(reason), "as_of": moment if band else nothing, "anchor": price if band else nothing,
        "opens_at": moment if status == "market_closed" else nothing,
        **{name: lambda x: isinstance(x, dict) for name in ("data", "record_file", "prereg", "horizons")},
    }, "answer")  # fmt: skip
    accepted = answer["data"]["sha256"] is not None
    fields(answer["data"], {
        "source": only("investing.com"), "symbol": only("XAU/USD"), "timeframe": only("D1"),
        "reason": nothing if accepted else maybe(lambda x: isinstance(x, str)),
        "detail": nothing if accepted else maybe(lambda x: isinstance(x, str) and x != ""),
        **{name: FACT_KINDS[name] if accepted else nothing for name in FACTS},
        "age_days": maybe(lambda x: type(x) is int) if accepted else nothing,
        "old": (lambda x: type(x) is bool) if accepted else nothing,
    }, "data")  # fmt: skip
    key = answer["prereg"]["sha256"]
    fields(answer["prereg"], {"file": only("2026-12-23-volcone-v2-daily.md"), "sha256": maybe(hexadecimal),
                              "reason": only(None, *INTERLOCK) if key is None else nothing}, "prereg")  # fmt: skip
    kept = answer["record_file"]["available"]
    fields(answer["record_file"], {
        "available": only(True, False), "reason": nothing if kept else only(None, *NO_RECORD),
        "generated_at": maybe(moment) if kept else nothing, "data_sha256": hexadecimal if kept else nothing,
        "data_last_date": maybe(date) if kept else nothing,
    }, "record_file")  # fmt: skip
    assert list(answer["horizons"]) == ["1d", "5d"]
    for name, horizon in answer["horizons"].items():
        steps, scored_rows = {"1d": (1, 300), "5d": (5, 150)}[name]
        fields(horizon, {
            "sessions": only(steps), "end_time": moment if band else nothing, "next_origin": maybe(moment),
            "gate": only({"min_scored": scored_rows, "min_weeks": 52}), "models": lambda x: list(x) == ["all", "10y"],
        }, name)  # fmt: skip
        for model in horizon["models"].values():
            check_model(model, steps, answer["as_of"], horizon["end_time"], band, reason or status)
    if key is None:  # without a key nothing of the model: no price, share or interval anywhere
        assert not band and not kept and floats(answer) == []
        assert_no_record(answer, answer["prereg"]["reason"])
    return answer


def names(value: Any) -> Iterator[str]:
    """Every field name of an answer; the years of a ``by_year`` are data."""
    if isinstance(value, dict):
        for name, item in value.items():
            if not re.fullmatch(r"\d{4}", name):
                yield name
            yield from names(item)
    elif isinstance(value, list):
        for item in value:
            yield from names(item)


# --- the app -----------------------------------------------------------------------------------------------------------------


def daily(client: TestClient, query: str = "") -> dict[str, Any]:
    """The route's answer: 200, strict JSON, in the shape of the contract."""
    response = client.get(ROUTE + query)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/json")
    return check_shape(strict_json(response.json()))


def looked(s: Any, client: TestClient) -> dict[str, Any]:
    """The answer after a new check (without the thread a request makes one only every 5 s)."""
    s.app.state.volcone_daily.refresh()
    return daily(client)


def open_interlock(monkeypatch: pytest.MonkeyPatch, since: float = 0.0) -> None:
    """For the apps built from here on: the pre-registration is frozen, from ``since`` on by the service's own clock.
    Only the interlock is a stand-in: main.py builds the service as it does on the server, with its default one."""
    given = vds.VolConeDailyService.__init__.__kwdefaults__
    assert given["prereg"] is pr.state
    monkeypatch.setitem(given, "prereg", lambda *, now: (KEY, None) if now >= since else (None, "frozen_later"))


def live_site(site: Any, monkeypatch: pytest.MonkeyPatch, *real: str, **values: Any) -> tuple[Any, dict[str, Loop]]:
    """A site whose app runs the live feed's start-up path; every loop but the ``real`` ones only waits for the stop."""
    all_gone()
    create = main.create_app
    monkeypatch.setattr(main, "create_app", lambda *args, **kwargs: create(*args, **{**kwargs, "run_feed": True}))
    monkeypatch.setattr(main, "configure_logging", lambda: None)  # the server's log handlers stay out of the test run
    s = site(**values)
    loops = {}
    every = {"feed", "timeframe_positions", "analysis", "ledger", "volcone", "volcone_daily", "volcone_now"}
    for name in every - set(real):
        loops[name] = Loop()
        monkeypatch.setattr(getattr(s.app.state, name), "run", loops[name])
    return s, loops


def running(name: str = THREAD) -> list[threading.Thread]:
    return [thread for thread in threading.enumerate() if thread.name == name]


def all_gone() -> None:
    """No daily thread is left: a check under way on a slow PC may outlive the 2 s its app waits for it."""
    wait_for(lambda: not running())


def beside_the_others(client: TestClient) -> None:
    """The feed is up and every other panel answers."""
    wait_for(lambda: client.get("/api/health").json()["feed"] == "ok")
    for path in OTHER_ROUTES:
        response = client.get(path)
        assert response.status_code == 200, (path, response.text)
    assert client.get("/api/state").json()["price"] > 0


# --- who may see it ------------------------------------------------------------------------------------------------------------


def test_the_route_needs_a_session_and_is_in_no_public_list(site, monkeypatch, tmp_path):
    open_interlock(monkeypatch)
    put(tmp_path / CSV, daily_bytes(NEWEST))
    s = site()
    s.load()
    assert has_band(daily(s.member()))  # there is a band to protect
    strangers = (s.visitor(), s.with_token("nonsense"), s.with_token("1.1.1"))
    for query in ("", "?horizon=1d", "?horizon=", "?key=" + KEY, "?horizon=1d&horizon=5d", "?%00", "?[]=%FF", "??", "?token=1"):
        for stranger in strangers:
            response = stranger.get(ROUTE + query)
            assert response.status_code == 401 and response.json() == {"detail": "login required"}, query
    assert [method for method, path, _ in walk(s.app.routes) if path == ROUTE] == ["GET"]
    # The answer asks the interlock, which reads files: it belongs on a worker thread, never on the event loop.
    assert [inspect.iscoroutinefunction(route.endpoint) for _, path, route in walk(s.app.routes) if path == ROUTE] == [False]
    assert ("GET", ROUTE) not in PUBLIC_ROUTES and not any("cone" in name for name in {*PUBLIC_FILES, *main.PUBLIC_STATIC})


def test_the_route_takes_no_parameter(site):
    s = site()
    s.load()
    member = s.member()
    plain = daily(member)
    for query in ("?horizon=1d", "?horizon=nonsense", "?horizon=", "?lookback=10y&now=1", "?%00", "??"):
        assert daily(member, query) == plain, query


# --- before the freeze ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("folder", ["as it is", "frozen on 2026-12-20"])
def test_without_a_key_nothing_of_a_band_or_a_record_is_served(site, monkeypatch, tmp_path, record, folder):  # noqa: F811
    """``as it is``: the service main.py builds asks the real docs/prereg, before the owner's freeze and after it. The
    other case is what the freeze will be like: the site's candles are of November, so with them there is no key yet."""
    state = pr.state
    if folder != "as it is":
        since = float(utc(2026, 12, 20))
        open_interlock(monkeypatch, since)
        state = lambda *, now: (KEY, None) if now >= since else (None, "frozen_later")  # noqa: E731
    put(tmp_path / CSV, daily_bytes(NEWEST))
    (tmp_path / RECORD).write_text(json.dumps(record), encoding="utf-8")
    s = site()
    member = s.member()
    seen = []
    for step in (lambda: None, s.load):  # by this PC's clock without a candle, then by the source's with a full frame
        step()
        key, why = state(now=int(s.feed.now()))
        answer = looked(s, member)
        assert answer["prereg"] == {"file": pr.FILE, "sha256": key, "reason": why}
        assert (answer["data"]["last_date"], answer["data"]["reason"]) == ("2026-11-17", None)  # dates and counts only
        assert_no_band(answer, answer["reason"])
        if key is None:
            assert (answer["status"], answer["reason"]) == ("unavailable", why)
            assert_no_record(answer, why)
            assert floats(answer) == []
        else:  # frozen, but there is no candle to start a band from
            assert (answer["status"], answer["reason"]) == ("unavailable", "no_candles")
            for model in models(answer):
                assert model["record"]["forward"]["rows"] == 0
                assert model["record"]["walk"]["available"] is (key == KEY)  # the record file names one key
        seen.append((key, why))
    assert folder == "as it is" or seen == [(KEY, None), (None, "frozen_later")]
    assert not (tmp_path / LOG).exists()


# --- the files -----------------------------------------------------------------------------------------------------------------


def test_the_paths_sit_beside_the_journal_and_neither_a_request_nor_a_start_makes_a_file(site, monkeypatch, tmp_path):
    before = {name: (REAL_DATA / name).exists() for name in (LOG, RECORD)}
    open_interlock(monkeypatch)
    s = site(cursor=THURSDAY)  # at an origin: with the live feed the rows of the log would be written now
    service = s.app.state.volcone_daily
    assert Path(s.app.state.journal.path).parent == tmp_path
    assert (service.reader.path, service.log.path, service.record_file.path) == (tmp_path / CSV, tmp_path / LOG, tmp_path / RECORD)
    member = s.member()
    answer = daily(member)
    assert (answer["reason"], answer["data"]["reason"]) == ("no_file", "no_file")
    s.load()
    looked(s, member)
    assert not any(tmp_path.glob("*daily*"))
    put(tmp_path / CSV, daily_bytes(NEWEST))
    csv = digest(tmp_path / CSV)
    assert has_band(looked(s, member))
    with s.member() as client:  # start-up and shutdown of the app (the feed stays off: no thread)
        assert has_band(daily(client)) and not service.running
    assert has_band(daily(member))
    assert [path.name for path in tmp_path.glob("*daily*")] == [CSV] and digest(tmp_path / CSV) == csv
    assert not any(tmp_path.glob("volcone*"))  # version 1's store was read for nothing and not made either
    assert {name: (REAL_DATA / name).exists() for name in (LOG, RECORD)} == before


def test_without_the_live_feed_a_row_that_has_ended_waits(site, monkeypatch, tmp_path):
    """Its candles are there and verified: only the feed that does not run keeps this app from writing."""
    open_interlock(monkeypatch)
    put(tmp_path / CSV, daily_bytes(NEWEST))
    log = vl.ForecastLog(tmp_path / LOG, FEED)
    log.record([log_row(ORIGIN - DAY, prereg=KEY)])
    log.close()
    before = digest(tmp_path / LOG)
    s = site()
    s.load()
    s.app.state.volcone.store.add_history(s.feed.frame(), (ORIGIN - 2 * DAY, ORIGIN + DAY), int(s.feed.now()))
    forward = looked(s, s.member())["horizons"]["1d"]["models"]["all"]["record"]["forward"]
    assert (forward["rows"], forward["pending"], forward["n"]) == (1, 1, 0) and digest(tmp_path / LOG) == before


# --- the band and the shape of the answer --------------------------------------------------------------------------------------


def test_with_a_key_and_a_file_the_route_gives_the_bands_of_both_horizons_and_both_histories(site, monkeypatch, tmp_path):
    open_interlock(monkeypatch)
    raw = daily_bytes(NEWEST)
    put(tmp_path / CSV, raw)
    s = site()
    s.load()
    answer = daily(s.member())  # one request, and nothing by hand
    # The feed's thread never runs on this app: the cone of its closed candles is served as stale.
    assert (answer["status"], answer["reason"]) == ("stale", "feed_not_running")
    frame = s.feed.frame()
    newest = frame[frame["closed"].astype(bool)].iloc[-1]
    as_of = int(newest["time"]) + 900
    assert (answer["as_of"], answer["anchor"]) == (as_of, float(newest["close"])) and as_of == opens_at(FRIDAY - 1)
    assert answer["prereg"]["sha256"] == KEY and answer["data"]["age_days"] == 3 and answer["data"]["old"] is False
    file = vf.parse(raw, today=as_of // DAY)
    expected = vd.cones(file.daily, as_of=as_of, anchor=float(newest["close"]))
    for horizon, days, end in (("1d", 1, as_of + 3 * DAY), ("5d", 5, as_of + 7 * DAY)):  # from a Friday, over a weekend
        got = answer["horizons"][horizon]
        assert got["end_time"] == end and got["next_origin"] > s.feed.now()
        for lookback in ("all", "10y"):
            model, core = got["models"][lookback], expected["horizons"][horizon]["models"][lookback]
            assert model["available"] and len(model["points"]) == days + 1
            for name in ("samples", "separate", "points", "end"):
                assert model[name] == core[name], name
            assert model["end"]["p025"] < model["end"]["p16"] < answer["anchor"] < model["end"]["p84"] < model["end"]["p975"]
        assert got["models"]["all"]["samples"] > got["models"]["10y"]["samples"] > 2500
    # The file's prices are near 40 and the feed's above 4,000: no level of the file is in the answer.
    assert min(x for x in floats(answer) if x > 1) > 0.5 * answer["anchor"]


def full_record(record: dict[str, Any]) -> dict[str, Any]:  # noqa: F811
    """The invented record with everything a real one has: its time, its file's last date and a transfer on this feed."""

    def change(body: dict[str, Any]) -> None:
        body["generated_at"] = utc(2026, 11, 1)
        body["data"]["last_date"] = "2026-10-29"
        body["transfer"] = {"source": FEED[0], "symbol": FEED[1], "timeframe": "M15"}
        rows = [scored(utc(2026, 1, 5, 4) + week * 7 * DAY, week % 3 > 0, week % 9 > 0) for week in range(40)]
        for lookbacks in body["series"].values():
            for part in lookbacks.values():
                part["transfer"] = json.loads(json.dumps(vd.tally(rows, block="week")))

    return altered(record, change)


def evaluated_log(path: Path) -> None:
    """A forward log of this feed whose series 1d / all has met its gate and has its one evaluation."""
    log = vl.ForecastLog(path, FEED)
    starts = [t for t in range(ORIGIN - 440 * DAY, ORIGIN, DAY) if (t // DAY + 3) % 7 < 5]
    log.record([log_row(t, prereg=KEY) for t in starts])
    log.close()
    db = sqlite3.connect(path)
    db.execute(
        "UPDATE forecasts SET status = 'scored', settled_at = end_time + 5, close_time = end_time, close_price = 3000.0, "
        "path_low = 3000.0, path_high = 3000.0, path_complete = 1, inside68 = 1, inside95 = 1, stayed68 = 1, stayed95 = 1"
    )
    db.commit()
    db.close()
    assert log.freeze(vd.MODEL_VERSION, KEY, ORIGIN + 5) == 1
    log.close()


def test_the_answer_has_the_contracts_shape_in_every_state(site, monkeypatch, tmp_path, record):  # noqa: F811
    """``check_shape`` runs on each answer; ``ready``, ``warming_up`` and ``failed`` are met in the live tests below."""
    open_interlock(monkeypatch)
    s = site()
    member = s.member()

    def state() -> tuple[str, str | None]:
        answer = looked(s, member)
        return answer["status"], answer["reason"]

    assert state() == ("unavailable", "no_file")
    put(tmp_path / CSV, b"<!DOCTYPE html>")
    assert state() == ("unavailable", "invalid_file") and daily(member)["data"]["reason"] == "header"
    put(tmp_path / CSV, daily_bytes(NEWEST), 2)
    assert state() == ("unavailable", "no_candles")
    s.load()
    assert state() == ("stale", "feed_not_running")
    for model in models(daily(member)):  # nothing recorded yet
        assert model["record"]["walk"] == model["record"]["transfer"] == {"available": False, "reason": "no_record"}
        assert model["record"]["forward"]["rows"] == 0 and model["record"]["forward"]["evaluation"] is None
    s.app.state.volcone_daily.log.close()

    (tmp_path / RECORD).write_text(json.dumps(full_record(record)), encoding="utf-8")
    evaluated_log(tmp_path / LOG)
    weekend = site(cursor=SATURDAY)
    weekend.load()
    for made, expected in ((site(), "stale"), (weekend, "market_closed")):  # an app that starts with all of it there
        if not made.loaded:
            made.load()
        answer = daily(made.member())
        assert answer["status"] == expected and has_band(answer) is (expected == "stale")
        assert answer["record_file"]["available"] and answer["record_file"]["generated_at"] == utc(2026, 11, 1)
        for model in models(answer):  # the records stay on a weekend, a band does not
            assert model["record"]["walk"]["available"] and model["record"]["transfer"]["n"] == 40
        forward = answer["horizons"]["1d"]["models"]["all"]["record"]["forward"]
        assert forward["evaluation"]["n"] == forward["n"] >= 300 and forward["evaluation"]["verdict68"] == "wide"
        if expected == "market_closed":
            assert_no_band(answer, "market_closed")
            assert answer["opens_at"] == utc(2026, 11, 22, 23)  # Sunday 18:00 New York
        doc = vds.VolConeDailyService.block.__doc__ or ""
        assert {name for name in names(answer) if not re.search(rf"\b{name}\b", doc)} == set()


def test_every_reason_checked_here_is_in_the_contract():
    doc = vds.VolConeDailyService.block.__doc__ or ""
    codes = {code for group in (*REASONS.values(), *WITHOUT.values(), THIN) for code in group if code is not None}
    assert {code for code in {*codes, *REASONS} if not re.search(rf"\b{code}\b", doc)} == set()


# --- beside the others ---------------------------------------------------------------------------------------------------------


class Nothing:
    """In the place of the new service: the app as it was before it."""

    running = False

    def __init__(self, *args: Any, **kwargs: Any) -> None: ...

    def close(self) -> None: ...


def first_tick(s: Any) -> dict[str, Any]:
    """The tick as it leaves for a page: the first event of /api/stream."""

    async def scenario() -> str:
        response = await stream_endpoint(s.app)(member_request(s))
        events = response.body_iterator
        try:
            return await asyncio.wait_for(anext(events), timeout=PATIENCE)
        finally:
            await events.aclose()

    name, tick = event(asyncio.run(scenario()))
    assert name == "tick"
    return tick


def test_every_other_answer_and_the_tick_are_what_they_were_without_it(site, monkeypatch, tmp_path):
    open_interlock(monkeypatch)
    put(tmp_path / CSV, daily_bytes(NEWEST))
    with monkeypatch.context() as patch:
        patch.setattr(main, "VolConeDailyService", Nothing)
        (tmp_path / "plain").mkdir()
        plain = site(notify.NullNotifier(), **data_paths(tmp_path / "plain"))
    s = site(notify.NullNotifier())  # no e-mail thread, which would change an alert's words at a moment of its own

    def answers(made: Any) -> dict[str, Any]:
        member = made.member()
        found = {path: member.get(path) for path in OTHER_ROUTES}
        assert {path: response.status_code for path, response in found.items()} == dict.fromkeys(OTHER_ROUTES, 200)
        return {"tick": first_tick(made), **{path: response.json() for path, response in found.items()}}

    for made in (plain, s):
        made.load()
    without = answers(plain)
    assert answers(s) == without  # before anybody asked for the new cone
    assert has_band(daily(s.member()))
    again = answers(s)
    assert again == without  # and after a band was worked out and served
    assert not {"data", "horizons", "record_file", "opens_at"} & set(again["/api/state"])
    assert ROUTE.rsplit("/", 1)[1] not in json.dumps(again) and "volcone-daily" not in json.dumps(again)
    assert s.member().get("/api/vol-cone?horizon=1d").status_code == 422  # version 1 keeps its own horizons
    assert s.member().get("/api/range-cone?tf=M15&horizon=5d").status_code == 422


# --- the thread ----------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("selective_only", [False, True])
def test_the_thread_runs_only_with_the_live_feed(site, monkeypatch, selective_only):
    all_gone()
    s = site(selective_only=selective_only)
    with s.member() as client:
        assert running() == [] and not s.app.state.volcone_daily.running
        daily(client)
        assert running() == []
    s, loops = live_site(site, monkeypatch, selective_only=selective_only)
    asked: list[str] = []
    service = s.app.state.volcone_daily
    check = service._refresh
    monkeypatch.setattr(service, "refresh", lambda *args, **kwargs: asked.append("a whole check"))
    monkeypatch.setattr(service, "_refresh", lambda *, write, **kwargs: (asked.append(f"write={write}"), check(write=write, **kwargs)))
    with s.member() as client:
        assert loops["volcone_daily"].started.wait(PATIENCE)
        assert len(running()) == 1 and running()[0].daemon
        daily(client)
        assert set(asked) <= {"write=False"}  # rows are written by the thread, never by a request
    all_gone()
    assert loops["volcone_daily"].threads == [THREAD]


def test_with_the_live_feed_an_origins_rows_are_written_and_settled_from_version_1s_store(site, monkeypatch, tmp_path):
    """The whole wiring once: the feed's clock, state and frame, the three files, the thread and version 1's candles."""
    open_interlock(monkeypatch)
    monkeypatch.setattr(vds, "CHECK_SECONDS", 0.05)
    monkeypatch.setattr(volcone_service, "CHECK_SECONDS", 0.05)
    put(tmp_path / CSV, daily_bytes(NEWEST))
    s, _ = live_site(site, monkeypatch, "feed", "volcone", "volcone_daily", cursor=THURSDAY)

    def forward(client: TestClient) -> dict[str, list[tuple[int | None, int | None]]]:
        """(rows, scored) of both series of each horizon, as the page is told."""
        parts = {name: [m["record"]["forward"] for m in horizon["models"].values()]
                 for name, horizon in daily(client)["horizons"].items()}  # fmt: skip
        return {name: [(part.get("rows"), part.get("n")) for part in both] for name, both in parts.items()}

    with s.member() as client:
        answer = wait_for(lambda: (a := daily(client))["status"] == "ready" and a)
        assert (answer["as_of"], answer["reason"]) == (ORIGIN, None) and has_band(answer)
        wait_for(lambda: forward(client) == {"1d": [(1, 0)] * 2, "5d": [(1, 0)] * 2})
        assert s.app.state.volcone_daily.running and len(running()) == 1
        s.source.cursor, s.source.clock.now = NEXT_DAY, float(ORIGIN + DAY + 3)
        s.feed.poll()  # a day later: the end of the 1d rows, and the next origin of 1d
        wait_for(lambda: forward(client) == {"1d": [(2, 1)] * 2, "5d": [(1, 0)] * 2})
        assert client.get("/api/vol-cone").json()["model_version"] == 1  # version 1 beside it, on its own files
    all_gone()
    assert not s.app.state.volcone_daily.running
    db = sqlite3.connect(tmp_path / LOG)
    rows = db.execute("SELECT horizon, lookback, as_of, made_at - as_of, source, source_symbol, prereg_sha256, status, close_time "
                      "FROM forecasts ORDER BY as_of, horizon, lookback DESC").fetchall()  # fmt: skip
    db.close()
    head = (3, *FEED, KEY)
    assert rows == [
        *(("1d", lookback, ORIGIN, *head, "scored", ORIGIN + DAY) for lookback in ("all", "10y")),
        *(("5d", lookback, ORIGIN, *head, "pending", None) for lookback in ("all", "10y")),
        *(("1d", lookback, ORIGIN + DAY, *head, "pending", None) for lookback in ("all", "10y")),
    ]  # fmt: skip


# --- the shutdown --------------------------------------------------------------------------------------------------------------


def test_the_shutdown_ends_the_daily_service_before_version_1s_store_is_closed(site, monkeypatch):
    """A check is under way when the server stops. The shutdown waits for its thread, then closes this service, and only
    then stops and closes version 1's, whose store that check still reads."""
    s, loops = live_site(site, monkeypatch, "volcone_daily")
    service, version_1 = s.app.state.volcone_daily, s.app.state.volcone
    events: list[str] = []
    inside, joined = threading.Event(), threading.Event()
    stops: list[threading.Event] = []

    def run(stop: threading.Event) -> None:
        stops.append(stop)
        inside.set()
        stop.wait()
        assert joined.wait(PATIENCE), "the shutdown never waited for the daily thread"
        version_1.store.run(0)
        events.append("the last check has read version 1's store")

    monkeypatch.setattr(service, "run", run)
    wait = threading.Thread.join

    def join(thread: threading.Thread, timeout: float | None = None) -> None:
        if thread.name in (THREAD, "volcone"):
            assert stops[0].is_set(), "waited for before it was told to stop"
            events.append(f"wait {timeout:g} s for {thread.name}")
            if thread.name == THREAD:
                joined.set()
            timeout = PATIENCE  # the order is tested here, not how fast this PC is
        wait(thread, timeout)

    monkeypatch.setattr(threading.Thread, "join", join)
    for made, name in ((service, "the daily service"), (version_1, "version 1's service")):
        monkeypatch.setattr(made, "close", lambda close=made.close, name=name: (events.append(f"close {name}"), close()))
    with TestClient(s.app):
        assert inside.wait(PATIENCE) and loops["volcone"].started.wait(PATIENCE)
        assert events == []
    assert events == [
        "wait 2 s for volcone-daily", "the last check has read version 1's store", "close the daily service",
        "wait 2 s for volcone", "close version 1's service",
    ]  # fmt: skip


@pytest.mark.parametrize("stuck", ["volcone_daily", "volcone"])
def test_a_thread_stuck_with_version_1s_store_does_not_hold_up_the_stop(site, monkeypatch, stuck):
    """Another program holds volcone_candles.db: a check waits for it, 10 s a try, with the store's own lock taken, and
    ``close`` would queue for that lock behind it. The thread is a daemon: the shutdown leaves it and the store alone."""
    s, _ = live_site(site, monkeypatch, stuck)
    closed: list[str] = []
    for name in ("volcone_daily", "volcone"):
        made = getattr(s.app.state, name)
        monkeypatch.setattr(made, "close", lambda close=made.close, name=name: (closed.append(name), close()))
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
        assert closed == ([] if stuck == "volcone_daily" else ["volcone_daily"])
    finally:
        leave.set()
        for thread in left:
            thread.join(PATIENCE)
    all_gone()


def test_both_services_are_closed_in_that_order_without_the_live_feed_too(site, monkeypatch):
    s = site()
    events: list[str] = []
    for name in ("volcone", "volcone_daily"):
        made = getattr(s.app.state, name)
        monkeypatch.setattr(made, "close", lambda close=made.close, name=name: (events.append(name), close()))
    with s.visitor():
        assert events == []
    assert events == ["volcone_daily", "volcone"]


# --- a daily service that is broken --------------------------------------------------------------------------------------------


def test_a_daily_check_that_raises_stays_its_own_failure(site, monkeypatch, caplog):
    monkeypatch.setattr(vds, "CHECK_SECONDS", 0.01)
    s, _ = live_site(site, monkeypatch, "feed", "volcone", "volcone_daily")
    checks: list[bool] = []

    def broken(write: bool) -> None:
        checks.append(write)
        raise RuntimeError("a stand-in that must not reach a page")

    monkeypatch.setattr(s.app.state.volcone_daily, "_check", broken)
    with caplog.at_level(logging.ERROR, logger="tradepilot.volcone_daily"), s.member() as client:
        beside_the_others(client)
        wait_for(lambda: len(checks) >= 3)  # the thread goes on after a failure
        answer = daily(client)
        assert (answer["status"], answer["reason"]) == ("unavailable", "failed")
        assert "stand-in" not in client.get(ROUTE).text + client.get("/api/state").text
        assert len(running()) == 1
    all_gone()
    failed = [r for r in caplog.records if r.name == "tradepilot.volcone_daily"]
    assert [r.getMessage() for r in failed] == ["volcone daily: refresh failed"]  # once, not once a check
    assert failed[0].exc_info[0] is RuntimeError


@pytest.mark.parametrize("where", ["the whole check", "the file's drive"])
def test_a_daily_check_that_hangs_delays_neither_the_feed_nor_a_page_nor_the_stop(site, monkeypatch, where):
    s, _ = live_site(site, monkeypatch, "feed", "volcone", "volcone_daily")
    service = s.app.state.volcone_daily
    hanging, leave, ended = threading.Event(), threading.Event(), threading.Event()

    def hang(*args: Any) -> None:
        hanging.set()
        leave.wait(PATIENCE)
        ended.set()

    monkeypatch.setattr(*((service, "_check") if where == "the whole check" else (service.reader, "current")), hang)
    waited: list[float | None] = []
    wait = threading.Thread.join

    def join(thread: threading.Thread, timeout: float | None = None) -> None:
        if thread.name == THREAD:
            waited.append(timeout)
        wait(thread, timeout)

    monkeypatch.setattr(threading.Thread, "join", join)
    left: list[threading.Thread] = []
    try:
        with s.member() as client:
            assert hanging.wait(PATIENCE)
            left = running()
            beside_the_others(client)
            answer = daily(client)
            assert (answer["status"], answer["reason"]) == ("warming_up", None)  # nothing is claimed
            assert not ended.is_set()  # the feed came up and every page was answered while the check hung
            started = time.perf_counter()
        took = time.perf_counter() - started
        assert not ended.is_set() and waited == [2]  # the server stopped without it: its thread is a daemon
        assert took < PROMPT and len(left) == 1 and left[0].is_alive() and left[0].daemon
    finally:
        leave.set()
        for thread in left:
            wait(thread, PATIENCE)
    all_gone()


# --- the backup ----------------------------------------------------------------------------------------------------------------


def test_the_backup_takes_the_log_and_the_record_and_leaves_the_vendors_prices(tmp_path, record):  # noqa: F811
    """What it does today, pinned: every database and JSON file beside the journal is copied, a CSV only when a setting
    names it, and none names the daily file. After a restore the owner puts the export in place again (the import
    script); the log and the record are what could not be made a second time."""
    prices = daily_bytes(NEWEST)
    for name in (CSV, "xauusd_daily_spot.previous.csv", "xauusd_daily_spot.1a2b.tmp.csv"):  # the import script's names
        (tmp_path / name).write_bytes(prices)
    (tmp_path / RECORD).write_text(json.dumps(record), encoding="utf-8")
    CandleStore(tmp_path / "volcone_candles.db", FEED).note_call(ORIGIN, (0, 900), 0, None)
    log = vl.ForecastLog(tmp_path / LOG, FEED)
    log.record([log_row(ORIGIN, prereg=KEY)])  # and the connection stays open, as on the running server
    try:
        plan = backup.plan_from_settings(Settings(_env_file=None, **data_paths(tmp_path)))
        assert [name for name, _ in plan.databases] == ["volcone_candles.db", LOG]
        assert [name for name, _ in plan.files] == [RECORD]
        manifest = backup.make_backup(plan, tmp_path / "backups", float(ORIGIN), free_space=lambda _path: 10**12)
        assert manifest["ok"] is True
        folder = Path(manifest["folder"])
        assert {path.name for path in folder.iterdir()} == {"volcone_candles.db", LOG, RECORD, backup.MANIFEST}
        assert not any(b'"Change %"' in path.read_bytes() for path in folder.iterdir())
        assert json.loads((folder / RECORD).read_text(encoding="utf-8")) == record
        copy = vl.ForecastLog(folder / LOG, FEED)
        assert copy.summary(vd.MODEL_VERSION, KEY)["1d"]["all"]["rows"] == 1
        copy.close()
    finally:
        log.close()
