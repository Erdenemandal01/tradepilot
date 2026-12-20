"""backend/app/volcone_service.py: the cone's thread logic with a fake feed, a fake source and a moving clock
(spec section 9). Every file is in tmp_path; no network, no thread against the real data folder.
"""

from __future__ import annotations

import ast
import json
import os
import sqlite3
from pathlib import Path

import pandas as pd
import pytest

from backend.app import volcone_service as vsvc
from backend.app import volcone_store
from backend.app.core import sessions
from backend.app.core import volcone as vc
from backend.app.datasource.base import DataSource, DataSourceError
from backend.tests.test_volcone import drop_closed, good_record, utc, walk_frame

HASH = "f" * 64
TRUTH_START = utc(2025, 1, 6)  # a Monday
ORIGIN = utc(2025, 4, 7, 4)  # Monday 04:00 UTC, 91 days later: a 4h, 24h and 7d origin
APP_DIR = Path(vsvc.__file__).resolve().parent


@pytest.fixture(scope="module")
def truth():
    return walk_frame(100, start=TRUTH_START, seed=41)


def frame_at(truth: pd.DataFrame, now: int, since: int | None = None) -> pd.DataFrame:
    """What a live feed holds at ``now``: every candle opened by then, the last one still forming."""
    part = truth[truth["time"] <= now]
    if since is not None:
        part = part[part["time"] >= since]
    part = part.reset_index(drop=True).copy()
    if len(part) and int(part["time"].iloc[-1]) + 900 > now:
        part.loc[part.index[-1], "closed"] = False
    return part


class FakeSource(DataSource):
    def __init__(self, truth: pd.DataFrame | None, name: str = "binance", symbol: str = "XAUUSDT") -> None:
        self.truth = truth
        self.name = name
        self.symbol = symbol
        self.calls: list[tuple[int, int]] = []
        self.errors: list[Exception] = []  # raised in turn; the last one forever when ``sticky``
        self.sticky = False

    def fetch_candles(self, timeframe: str, limit: int = 500) -> pd.DataFrame:
        raise AssertionError("the cone never polls candles itself")

    def fetch_quote(self):
        raise AssertionError("the cone never asks for a quote")

    def fetch_history(self, timeframe: str, start: int | None = None, end: int | None = None) -> pd.DataFrame:
        assert timeframe == "M15"
        self.calls.append((int(start), int(end)))
        if self.errors:
            raise self.errors[0] if self.sticky else self.errors.pop(0)
        rows = self.truth[(self.truth["time"] >= start) & (self.truth["time"] <= end)]
        return rows.reset_index(drop=True)


class NoHistory(FakeSource):
    def fetch_history(self, timeframe: str, start: int | None = None, end: int | None = None) -> pd.DataFrame:
        self.calls.append((int(start), int(end)))
        return DataSource.fetch_history(self, timeframe, start, end)


class World:
    """A fake live feed and clock."""

    def __init__(self, now: int, frame: pd.DataFrame | None = None, status: str = "ok", running: bool = True):
        self.now = now
        self.frame = frame
        self.status = status
        self.running = running
        self.ticks = 0.0

    def timer(self) -> float:
        self.ticks += 1000.0  # every block() may refresh again
        return self.ticks


def service(tmp_path: Path, world: World, source: DataSource, *, prereg=(HASH, None),
            closed=sessions.calendar_closed) -> vsvc.VolConeService:
    return vsvc.VolConeService(
        lambda: world.frame,
        lambda: world.now,
        feed_status=lambda: world.status,
        source=source,
        store_path=tmp_path / "volcone_candles.db",
        log_path=tmp_path / "cone_forecasts.db",
        record_path=tmp_path / "volcone_record.json",
        live=lambda: world.running,
        closed=closed,
        timer=world.timer,
        prereg=lambda: prereg,
    )


def forecasts(tmp_path: Path) -> list[dict]:
    path = tmp_path / "cone_forecasts.db"
    if not path.exists():
        return []
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in db.execute("SELECT * FROM forecasts ORDER BY id")]
    finally:
        db.close()


def written_at_origin(tmp_path: Path, truth: pd.DataFrame, source: FakeSource | None = None) -> list[dict]:
    """A live service that writes the rows of ORIGIN, then stops."""
    world = World(ORIGIN + 10, frame_at(truth, ORIGIN + 10))
    svc = service(tmp_path, world, source or FakeSource(truth))
    svc.refresh()
    assert svc._failure is None, svc._failure
    svc.close()
    return forecasts(tmp_path)


def without_record(model: dict) -> dict:
    return {k: v for k, v in model.items() if k != "record"}


# --- reading and statuses --------------------------------------------------------------------------------------------


def test_nothing_is_written_while_the_live_feed_does_not_run(tmp_path, truth):
    world = World(ORIGIN + 10, frame_at(truth, ORIGIN + 10, since=ORIGIN - 1500 * 900), running=False)
    svc = service(tmp_path, world, FakeSource(truth))
    for horizon in vsvc.HORIZONS:
        answer = svc.block(horizon)
        assert answer["status"] == "ready" and answer["as_of"] == ORIGIN
        assert answer["models"]["3m"]["reason"] == "history_too_short"  # the frame alone: 15.6 days
        assert answer["history"]["candles"] == 1500 and answer["history"]["fill"]["state"] == "idle"
    svc.refresh()
    svc.close()
    assert list(tmp_path.iterdir()) == []
    with pytest.raises(ValueError):
        svc.block("1h")
    world.frame = None
    empty = service(tmp_path, World(ORIGIN, None, running=False), FakeSource(truth)).block("24h")
    assert empty["status"] == "unavailable" and empty["reason"] == "no_candles" and empty["as_of"] is None
    assert all(m["reason"] == "no_candles" and m["points"] == [] for m in empty["models"].values())
    assert list(tmp_path.iterdir()) == []


def test_the_served_cone_is_core_on_the_stored_candles(tmp_path, truth):
    world = World(ORIGIN - 3000, frame_at(truth, ORIGIN - 3000, since=ORIGIN - 3000 - 1500 * 900))
    source = FakeSource(truth)
    svc = service(tmp_path, world, source)
    for _ in range(12):  # the fill brings the older candles, one call per refresh
        world.now += 5
        svc.refresh()
    assert svc._failure is None
    newest = int(world.frame["time"].iloc[-2])
    run, start, stop = svc.store.run(newest)
    assert start < TRUTH_START and stop == newest + 900  # filled back to an empty chunk: exhausted
    assert list(run["time"]) == list(truth["time"][truth["time"] <= newest])
    expected = vc.cones(vc.prepare(run), as_of=stop, horizon="4h")
    world.ticks += 1  # a fresh answer
    svc._cone_key = None
    svc.refresh()
    answer = svc.block("4h")
    assert answer["as_of"] == expected["as_of"] and answer["anchor"] == expected["anchor"]
    for lookback in vc.LOOKBACK_DAYS:
        assert without_record(answer["models"][lookback]) == expected["models"][lookback]
    assert answer["models"]["3m"]["available"] is True
    assert answer["history"]["fill"]["exhausted"] is True
    assert json.loads(json.dumps(answer, allow_nan=False)) == answer  # strict JSON: no NaN, no NumPy scalars
    assert {k: answer["history"][k] for k in expected["history"]} == expected["history"]


def test_every_feed_state_has_a_status_and_closed_market_time_is_not_stale(tmp_path, truth):
    frame = frame_at(truth, ORIGIN + 10, since=ORIGIN - 1500 * 900)
    world = World(ORIGIN + 10, frame, running=False)
    svc = service(tmp_path, world, FakeSource(truth))
    for status, expected in (("ok", ("ready", None)), ("late", ("stale", "feed_late")),
                             ("down", ("stale", "feed_down")), ("not_started", ("stale", "feed_not_running"))):
        world.status = status
        answer = svc.block("4h")
        assert (answer["status"], answer["reason"]) == expected, status
        assert answer["as_of"] == ORIGIN  # the last cone is still served
    world.status = "ok"
    world.now = ORIGIN + 900 + vsvc.FRESH_GRACE - 1
    assert svc.block("4h")["status"] == "ready"
    world.now = ORIGIN + 900 + vsvc.FRESH_GRACE
    assert (svc.block("4h")["status"], svc.block("4h")["reason"]) == ("stale", "old_candle")
    # no cone yet
    for status, expected in (("starting", ("warming_up", None)), ("down", ("unavailable", "feed_down")),
                             ("ok", ("unavailable", "no_candles")), ("not_started", ("unavailable", "no_candles"))):
        empty = service(tmp_path, World(ORIGIN, None, status=status, running=False), FakeSource(truth))
        answer = empty.block("24h")
        assert (answer["status"], answer["reason"]) == expected, status
        assert answer["anchor"] is None and answer["state"] is None and answer["end_time"] is None
    broken = World(ORIGIN, None, running=False)
    failing = vsvc.VolConeService(lambda: (_ for _ in ()).throw(RuntimeError("feed")), lambda: broken.now,
                                  feed_status=lambda: "ok", source=FakeSource(truth), store_path=tmp_path / "a.db",
                                  log_path=tmp_path / "b.db", record_path=tmp_path / "c.json", timer=broken.timer)
    assert (failing.block("4h")["status"], failing.block("4h")["reason"]) == ("unavailable", "failed")
    # a feed with closed-market gaps after the Friday close: every quarter hour since its last close is calendar-closed
    gapped = drop_closed(walk_frame(20, start=utc(2025, 3, 3), seed=42))
    friday = utc(2025, 3, 14, 21)  # 17:00 New York in US summer time
    weekend = World(utc(2025, 3, 15, 12), frame_at(gapped, utc(2025, 3, 15, 12)), running=False)
    assert int(weekend.frame["time"].iloc[-1]) == friday - 900 and bool(weekend.frame["closed"].iloc[-1])
    closed_svc = service(tmp_path / "w", weekend, FakeSource(gapped))
    answer = closed_svc.block("4h")
    assert answer["status"] == "ready" and answer["as_of"] == friday and answer["state"] == "closed"
    weekend.now = utc(2025, 3, 16, 22, 30)  # Sunday after the open, no new candle
    assert closed_svc.block("4h")["reason"] == "old_candle"
    assert not (tmp_path / "w").exists() and not (tmp_path / "a.db").exists()


# --- the forward log ---------------------------------------------------------------------------------------------------


def test_forward_rows_only_at_fixed_origins_within_60_s_with_a_fresh_feed_and_a_valid_preregistration(tmp_path, truth):
    rows = written_at_origin(tmp_path / "ok", truth)
    assert sorted((r["horizon"], r["lookback"]) for r in rows) == [("24h", "3m"), ("4h", "3m")]
    for row in rows:
        assert row["as_of"] == ORIGIN and row["made_at"] == ORIGIN + 10 and row["origin_state"] == "open"
        assert row["prereg_sha256"] == HASH and row["model_version"] == 1 and row["status"] == "pending"
        assert row["p025"] < row["p16"] < row["p50"] < row["p84"] < row["p975"]
    cases = {
        "not_an_origin": dict(now=ORIGIN + 900 + 10),
        "late": dict(now=ORIGIN + 61),
        "feed_late": dict(status="late"),
        "no_prereg": dict(prereg=(None, "no_prereg")),
        "changed": dict(prereg=(None, "prereg_changed")),
        "not_live": dict(running=False),
    }
    for name, case in cases.items():
        folder = tmp_path / name
        now = case.get("now", ORIGIN + 10)
        world = World(now, frame_at(truth, now), status=case.get("status", "ok"), running=case.get("running", True))
        svc = service(folder, world, FakeSource(truth), prereg=case.get("prereg", (HASH, None)))
        svc.refresh()
        assert svc._failure is None
        svc.close()
        assert forecasts(folder) == [], name
    # the state written is the cone's own: a weekend origin is a closed-state row
    saturday = utc(2025, 4, 12, 12)
    world = World(saturday + 5, frame_at(truth, saturday + 5))
    svc = service(tmp_path / "weekend", world, FakeSource(truth))
    svc.refresh()
    svc.close()
    closed_rows = forecasts(tmp_path / "weekend")
    assert closed_rows and {r["origin_state"] for r in closed_rows} == {"closed"}


def test_the_60_s_window_and_made_at_use_the_clock_after_the_history_call(tmp_path, truth):
    """A check that starts 40 s after the origin and spends 45 s in its history call is 85 s late at the write:
    no row; the stored made_at is the clock just before the write, not the check's start."""

    def run(folder: Path, delay: int) -> tuple[FakeSource, list[dict]]:
        # the store already holds history up to ORIGIN - 3 d, so the next check has one history call to make
        world = World(ORIGIN - 3 * 86400, frame_at(truth, ORIGIN - 3 * 86400))
        first = service(folder, world, FakeSource(truth))
        first.refresh()
        first.close()

        class Slow(FakeSource):
            def fetch_history(self, timeframe: str, start: int | None = None, end: int | None = None) -> pd.DataFrame:
                world.now += delay  # the feed's clock moves on while the call runs
                return super().fetch_history(timeframe, start, end)

        world.now = ORIGIN + 40
        world.frame = frame_at(truth, ORIGIN + 40, since=ORIGIN - 86400)
        source = Slow(truth)
        svc = service(folder, world, source)
        svc.refresh()
        assert svc._failure is None, svc._failure
        svc.close()
        return source, [r for r in forecasts(folder) if r["as_of"] == ORIGIN]

    source, rows = run(tmp_path / "quick", 0)
    assert len(source.calls) == 1
    assert sorted((r["horizon"], r["lookback"]) for r in rows) == [("24h", "3m"), ("4h", "3m")]
    assert all(r["made_at"] - r["as_of"] == 40 for r in rows)
    source, rows = run(tmp_path / "slow", 15)
    assert len(source.calls) == 1 and rows
    assert all(r["made_at"] == ORIGIN + 55 for r in rows)  # the clock after the call, still inside the window
    source, rows = run(tmp_path / "late", 45)
    assert len(source.calls) == 1
    assert rows == []  # 85 s after the origin: never written with an understated made_at


def test_settlement_after_downtime_fetches_the_missing_candles_through_the_history_call(tmp_path, truth):
    (row4, row24) = sorted(written_at_origin(tmp_path, truth), key=lambda r: r["end_time"])
    now = ORIGIN + 30 * 3600
    world = World(now, frame_at(truth, now, since=now - 7200))
    source = FakeSource(truth)
    svc = service(tmp_path, world, source)
    svc.refresh()
    assert svc._failure is None
    assert source.calls == [(ORIGIN, ORIGIN + 86400 - 900)]  # the due rows' missing candles, in one call
    rows = {r["horizon"]: r for r in forecasts(tmp_path)}
    for horizon in ("4h", "24h"):
        row = rows[horizon]
        end_candle = truth[truth["time"] == row["end_time"] - 900].iloc[0]
        assert row["status"] == "scored" and row["close_price"] == float(end_candle["close"])
        assert row["close_time"] == row["end_time"] and row["path_complete"] == 1
        path = truth[(truth["time"] >= ORIGIN) & (truth["time"] < row["end_time"])]
        assert row["path_high"] == float(path["high"].max()) and row["path_low"] == float(path["low"].min())
        assert row["inside68"] == int(row["p16"] <= row["close_price"] <= row["p84"])
    forward = svc.block("4h")["models"]["3m"]["record"]["open"]["forward"]
    assert forward["available"] and forward["n"] == 1 and forward["rows"] == 1 and forward["pending"] == 0


def test_settlement_after_downtime_needs_no_call_when_the_frame_reaches_back(tmp_path, truth):
    written_at_origin(tmp_path, truth)
    now = ORIGIN + 30 * 3600
    world = World(now, frame_at(truth, now, since=ORIGIN - 3600))
    source = FakeSource(truth)
    svc = service(tmp_path, world, source)
    svc.refresh()
    assert source.calls == []  # the source was found exhausted before the stop: nothing older to ask either
    assert [r["status"] for r in forecasts(tmp_path)] == ["scored", "scored"]


def test_a_failed_history_call_leaves_the_row_pending_then_unscorable(tmp_path, truth):
    written_at_origin(tmp_path, truth)
    start = ORIGIN + 30 * 3600
    world = World(start, frame_at(truth, start, since=start - 7200))
    source = FakeSource(truth)
    source.errors, source.sticky = [DataSourceError("HTTP 500", status=500)], True
    svc = service(tmp_path, world, source)
    for k in range(3):
        world.now = start + 61 * k
        svc.refresh()
    assert len(source.calls) == 3
    rows = forecasts(tmp_path)
    assert all(r["status"] == "pending" and r["fill_tries"] == 3 and r["first_try_at"] == start for r in rows)
    world.now = start + vsvc.GIVE_UP_SECONDS - 1
    svc.refresh()
    assert all(r["status"] == "pending" for r in forecasts(tmp_path))
    world.now = start + vsvc.GIVE_UP_SECONDS
    svc.refresh()
    rows = forecasts(tmp_path)
    assert all(r["status"] == "unscorable" and r["reason"] == "source_silent" for r in rows)
    forward = svc.block("24h")["models"]["3m"]["record"]["open"]["forward"]
    assert (forward["rows"], forward["n"], forward["unscorable"]) == (1, 0, 1)


def test_a_burst_of_failures_after_a_long_stop_gives_nothing_up(tmp_path, truth):
    written_at_origin(tmp_path, truth)
    start = ORIGIN + 10 * 86400  # the rows ended more than seven days ago
    world = World(start, None)
    source = FakeSource(truth)
    source.errors, source.sticky = [DataSourceError("HTTP 503", status=503, retry_after=1)], True
    svc = service(tmp_path, world, source)
    world.frame = frame_at(walk_frame(1, start=start - 86400, seed=43), start)
    for k in range(5):
        world.now = start + 60 * k
        svc.refresh()
    rows = forecasts(tmp_path)
    assert len(source.calls) == 5 and all(r["fill_tries"] == 5 for r in rows)
    assert all(r["status"] == "pending" for r in rows)  # seven days from the first failed try, not from the end


def test_a_source_without_a_history_call_marks_unreachable_rows_unscorable(tmp_path, truth):
    written_at_origin(tmp_path, truth)
    now = ORIGIN + 30 * 3600
    world = World(now, frame_at(truth, now, since=now - 7200))
    source = NoHistory(truth)
    svc = service(tmp_path, world, source)
    svc.refresh()
    assert len(source.calls) == 1
    assert {r["reason"] for r in forecasts(tmp_path)} == {"no_history_call"}
    assert svc.block("4h")["history"]["fill"]["state"] == "unsupported"
    # a row the frame still covers is settled from it, not given up
    other = tmp_path / "covered"
    written_at_origin(other, truth)
    world = World(now, frame_at(truth, now, since=ORIGIN - 3600))
    svc = service(other, world, NoHistory(truth))
    svc.refresh()
    assert [r["status"] for r in forecasts(other)] == ["scored", "scored"]


def test_a_row_ending_in_a_weekend_settles_when_the_market_reopens(tmp_path):
    gapped = drop_closed(walk_frame(115, start=utc(2024, 10, 21), seed=44))
    friday = utc(2025, 2, 7, 20)  # a 4h origin, two hours before the Friday close (US winter time)
    world = World(friday + 10, frame_at(gapped, friday + 10))
    source = FakeSource(gapped)
    svc = service(tmp_path, world, source)
    svc.refresh()
    rows = forecasts(tmp_path)
    assert [(r["horizon"], r["origin_state"], r["end_time"]) for r in rows] == [("4h", "open", friday + 14400)]
    for now in (friday + 14400 + 10, utc(2025, 2, 9, 12)):  # Saturday 00:00, Sunday noon: no candle yet
        world.now = now
        world.frame = frame_at(gapped, now)
        svc.refresh()
        assert forecasts(tmp_path)[0]["status"] == "pending"
    world.now = utc(2025, 2, 9, 23, 15) + 10  # the first candle after the reopening has closed
    world.frame = frame_at(gapped, world.now)
    svc.refresh()
    row = forecasts(tmp_path)[0]
    last_friday = gapped[gapped["time"] == utc(2025, 2, 7, 21, 45)].iloc[0]
    assert row["status"] == "scored" and row["close_price"] == float(last_friday["close"])
    assert row["close_time"] == utc(2025, 2, 7, 22) and row["path_complete"] == 1


# --- the fill ------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("status, retry_after, wait", [(429, None, 900), (418, 5000, 3600), (429, 1200, 1200)])
def test_a_refused_call_pauses_the_fill_also_across_a_restart(tmp_path, truth, status, retry_after, wait):
    now = ORIGIN
    world = World(now, frame_at(truth, now, since=now - 86400))
    source = FakeSource(truth)
    source.errors = [DataSourceError("refused", status=status, retry_after=retry_after)]
    svc = service(tmp_path, world, source)
    svc.refresh()
    assert len(source.calls) == 1
    world.now = now + 100
    svc.refresh()
    assert svc.block("4h")["history"]["fill"]["state"] == "paused"
    svc.close()
    again = service(tmp_path, world, source)
    world.now = now + wait - 1
    again.refresh()
    assert len(source.calls) == 1
    world.now = now + wait
    again.refresh()
    assert len(source.calls) == 2


def test_the_fill_is_capped_and_resumes(tmp_path, truth, monkeypatch):
    monkeypatch.setattr(volcone_store, "MAX_CALLS_PER_DAY", 3)
    now = ORIGIN
    world = World(now, frame_at(truth, now, since=now - 86400))
    source = FakeSource(truth)
    svc = service(tmp_path, world, source)
    for k in range(6):
        world.now = now + 3 * k
        svc.refresh()
    assert len(source.calls) == 3
    fill = svc.block("4h")["history"]["fill"]
    assert fill["state"] == "capped" and fill["calls_today"] == 3
    world.now = (now // 86400 + 1) * 86400 + 60  # the next UTC day
    svc.refresh()
    assert len(source.calls) == 4


def test_a_feed_change_starts_new_records_and_coming_back_resumes_the_old_ones(tmp_path, truth):
    written_at_origin(tmp_path, truth)
    (tmp_path / "volcone_record.json").write_text(json.dumps(good_record(("binance", "XAUUSDT"))), encoding="utf-8")
    now = ORIGIN + 30 * 3600
    world = World(now, frame_at(truth, now, since=now - 7200))
    other = FakeSource(truth, name="csv", symbol="XAUUSD")
    svc = service(tmp_path, world, other)
    svc.refresh()
    answer = svc.block("4h")
    assert answer["feed"] == {"source": "csv", "symbol": "XAUUSD", "timeframe": "M15"}
    # only this feed's own candles: its frame's 8 and the one older chunk its own fill asked for
    assert len(other.calls) == 1 and answer["history"]["candles"] == 8 + volcone_store.CHUNK_SLOTS
    record = answer["models"]["3m"]["record"]["open"]
    assert record["forward"]["rows"] == 0 and record["backtest"] == {"available": False, "reason": "other_feed"}
    assert answer["record_file"]["reason"] == "other_feed"
    assert {r["status"] for r in forecasts(tmp_path)} == {"pending"}  # the old feed's rows are left as they are
    svc.close()
    back = service(tmp_path, world, FakeSource(truth))
    back.refresh()
    rows = [r for r in forecasts(tmp_path) if r["source"] == "binance"]
    assert {r["status"] for r in rows} == {"scored"}
    assert back.block("4h")["models"]["3m"]["record"]["open"]["backtest"]["available"] is True


def test_the_record_file_is_reread_and_refused_for_another_model_or_calendar(tmp_path, truth):
    world = World(ORIGIN + 10, frame_at(truth, ORIGIN + 10, since=ORIGIN - 86400), running=False)
    svc = service(tmp_path, world, FakeSource(truth))
    path = tmp_path / "volcone_record.json"

    def put(body, stamp):
        path.write_text(body if isinstance(body, str) else json.dumps(body), encoding="utf-8")
        os.utime(path, ns=(stamp, stamp))

    def seen():
        answer = svc.block("4h")
        return answer["record_file"]["reason"], answer["models"]["3m"]["record"]["open"]["backtest"]

    assert seen() == ("no_record", {"available": False, "reason": "no_record"})
    put(good_record(), 10**18)
    reason, backtest = seen()
    assert reason is None and backtest["available"] is True and backtest["n"] == 10
    assert svc.block("7d")["models"]["3m"]["record"]["open"]["backtest"] == {"available": False,
                                                                           "reason": "not_measured"}
    put({**good_record(), "model_version": 2}, 2 * 10**18)
    assert seen()[0] == "other_model"
    put({**good_record(), "calendar": "another"}, 3 * 10**18)
    assert seen()[0] == "other_model"
    put("{not json", 4 * 10**18)
    assert seen()[0] == "invalid_record"
    put(good_record(), 5 * 10**18)
    assert seen()[0] is None
    path.unlink()
    assert seen()[0] == "no_record"


def test_a_failure_stays_in_the_service(tmp_path, truth):
    world = World(ORIGIN + 10, frame_at(truth, ORIGIN + 10, since=ORIGIN - 86400), running=False)
    calls = {"n": 0}

    def frame():
        calls["n"] += 1
        if calls["n"] > 1:
            raise RuntimeError("the feed broke")
        return world.frame

    svc = vsvc.VolConeService(frame, lambda: world.now, feed_status=lambda: "ok", source=FakeSource(truth),
                              store_path=tmp_path / "s.db", log_path=tmp_path / "l.db",
                              record_path=tmp_path / "r.json", timer=world.timer)
    good = svc.block("4h")
    assert good["status"] == "ready" and svc._failure is None
    svc.refresh()  # raises inside, never outside
    assert svc._failure is not None
    again = svc.block("4h")
    assert again["as_of"] == good["as_of"] and again["models"] == good["models"]


# --- the boundary to the signal rule -----------------------------------------------------------------------------------


def imported(path: Path) -> set[str]:
    names = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            names.add(node.module or "")
            names |= {f"{node.module}.{alias.name}" for alias in node.names}
    return names


def test_the_cone_modules_never_reach_the_signal_rule():
    signal_side = [APP_DIR / "core" / "signal.py", APP_DIR / "core" / "filters.py", APP_DIR / "live.py",
                   APP_DIR / "journal.py", APP_DIR / "notify.py"]
    for path in signal_side:
        assert not any("volcone" in name for name in imported(path)), path
    cone_side = [APP_DIR / "core" / "volcone.py", APP_DIR / "volcone_store.py", APP_DIR / "volcone_log.py",
                 APP_DIR / "volcone_service.py", APP_DIR.parent / "scripts" / "evaluate_volcone.py"]
    forbidden = {"backend.app.live", "backend.app.journal", "backend.app.notify", "backend.app.core.signal",
                 "backend.app.core.filters", "backend.app.core.retdist"}
    for path in cone_side:
        assert not imported(path) & forbidden, path
