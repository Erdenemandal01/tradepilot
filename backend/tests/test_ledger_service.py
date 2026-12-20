"""backend/app/ledger.py, the service: writing in the window, settling once, the history call, the interlock."""

from __future__ import annotations

import ast
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd
import pytest

from backend.app import ledger as app_ledger
from backend.app.core import ledger as lg
from backend.app.datasource.base import DataSourceError
from backend.app.ledger import Feed, Ledger, LedgerService, calendar_sha256, check_prereg
from backend.tests.test_ledger_core import T, block, utc, walk
from backend.tests.test_ledger_store import row

FEED = Feed("binance", "XAUUSDT", "M15")
OTHER = Feed("csv", "XAUUSD", "M15")
DAY = 86_400
SHA = "ab" * 32
OK = {"ok": True, "reason": None, "file": "2026-12-20-prediction-ledger.md", "sha256": SHA}


class World:
    """A fake price source and live feed over one 24/7 random walk. ``now`` is the feed's clock; the
    monotonic timer moves with it."""

    def __init__(self, origin: int = T, *, seed: int = 1, before: int = 95, after: int = 25) -> None:
        self.truth = walk(origin - before * DAY, (before + after) * 96, seed)
        self.now = float(origin + 5)
        self.status = "ok"
        self.live = True
        self.prereg: dict[str, Any] = dict(OK)
        self.forecast = True
        self.skip: set[int] = set()  # open times the source never lists
        self.history_calls: list[tuple[str, int | None]] = []
        self.range_calls: list[tuple[int, int]] = []
        self.history_error: Exception | None = None
        self.range_error: Exception | None = None
        self.history_delay = 0.0
        self.range_answer: Callable[[int, int], pd.DataFrame] | None = None
        self.broken: Exception | None = None  # the feed's frame raises this

    def listed(self) -> pd.DataFrame:
        known = self.truth[(self.truth["time"] <= self.now) & ~self.truth["time"].isin(self.skip)].copy()
        known["closed"] = known["time"] + 900 <= self.now
        return known.reset_index(drop=True)

    def frame(self) -> pd.DataFrame:
        if self.broken is not None:
            raise self.broken
        return self.listed().tail(1501).reset_index(drop=True)

    def prediction(self) -> dict[str, Any]:
        closed = self.frame().query("closed")
        if not self.forecast or closed.empty:
            return {"available": False, "points": []}
        return block(int(closed["time"].iloc[-1]) + 900, float(closed["close"].iloc[-1]))

    def fetch_history(self, timeframe: str, start: int | None = None, end: int | None = None) -> pd.DataFrame:
        self.history_calls.append((timeframe, start))
        if self.history_error is not None:
            raise self.history_error
        self.now += self.history_delay
        out = self.listed()
        return out[out["time"] >= (start or 0)].reset_index(drop=True)

    def fetch_range(self, timeframe: str, start: int, end: int) -> pd.DataFrame:
        self.range_calls.append((start, end))
        if self.range_error is not None:
            raise self.range_error
        if self.range_answer is not None:
            return self.range_answer(start, end)
        out = self.listed()
        return out[(out["time"] >= start) & (out["time"] < end)].reset_index(drop=True)

    def service(self, path: Path, feed: Feed = FEED, *, thread: bool = True, **extra: Any) -> LedgerService:
        """The service; ``thread``: the test calls ``refresh`` as the thread would (requests then only read the
        last check's answer)."""
        options: dict[str, Any] = {"prereg": lambda: self.prereg}
        options.update(extra)
        service = LedgerService(self.frame, self.prediction, lambda: self.status, lambda: self.now, feed=feed,
                                path=path, fetch_history=self.fetch_history, fetch_range=self.fetch_range,
                                live=lambda: self.live, timer=lambda: self.now, wall=lambda: 1.9e9, **options)  # fmt: skip
        service.running = thread
        return service

    def close_at(self, close_time: int) -> float:
        return float(self.truth.loc[self.truth["time"] == close_time - 900, "close"].iloc[0])


def rows_of(path: Path, origin: int | None = None) -> list[tuple[str, str, int]]:
    store = Ledger(path, FEED)
    found = store.rows_at(origin) if origin is not None else []
    store.close()
    return sorted((row.model, row.horizon, row.origin_time) for row, _ in found)


def all_rows(path: Path) -> list[tuple[Any, ...]]:
    if not path.exists():
        return []
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
        return db.execute("SELECT source, model, horizon_s, origin_time, written_at FROM predictions ORDER BY id").fetchall()


def outcomes_of(path: Path) -> dict[tuple[int, int], tuple[Any, ...]]:
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
        rows = db.execute("SELECT horizon_s, origin_time, status, reason, outcome_price, realized_class, via "
                          "FROM outcomes").fetchall()  # fmt: skip
    return {(r[0], r[1]): r[2:] for r in rows}


EVERYTHING = [("climatology", h, T) for h in ("15m", "1h", "4h", "24h")] + [("ridge_m15", "15m", T), ("ridge_m15", "1h", T)]


def test_rows_exist_before_any_outcome_candle_and_use_only_candles_closed_by_the_origin(tmp_path):
    world = World()
    path = tmp_path / "ledger.db"
    service = world.service(path)
    assert service.refresh() is True
    assert rows_of(path, T) == sorted(EVERYTHING)
    assert {r[4] for r in all_rows(path)} == {T + 5.0}  # written 5 s after the close, before any horizon ended
    stored = Ledger(path, FEED).baseline_at(T)
    truth = lg.baseline_rows(world.truth, T)  # the whole walk, later candles included: the rule reads none of them
    assert stored == {name: truth[name] for name in lg.HORIZONS}
    assert stored["1h"].ref_price == world.close_at(T)
    assert world.history_calls == [("M15", int(T + 5) - lg.LOOKBACK_S - app_ledger.HISTORY_MARGIN_S)]
    body = json.loads(service.payload("latest"))
    assert body["status"] == "ready" and body["origin_time"] == T and body["written_at"] == T + 5.0
    assert body["writer"] == {"state": "writing", "reason": None, "skipped": {},
                              "history": {"loaded": True, "candles": body["writer"]["history"]["candles"],
                                          "from": body["writer"]["history"]["from"]}}  # fmt: skip
    assert body["writer"]["history"]["candles"] > 8800


def test_the_stamp_is_read_after_a_slow_history_load(tmp_path):
    world = World()
    world.history_delay = 70.0  # the history call takes 70 s of the feed's clock
    service = world.service(tmp_path / "ledger.db")
    service.refresh()
    assert all_rows(tmp_path / "ledger.db") == []
    assert json.loads(service.payload("latest"))["reason"] == "waiting_first_close"
    world.history_delay = 0.0
    world.now = T + 905.0
    service.refresh()
    assert {r[3] for r in all_rows(tmp_path / "ledger.db")} == {T + 900}
    assert json.loads(service.payload("latest"))["writer"]["skipped"] == {"late": 1}


def test_the_origin_is_the_feeds_own_newest_close_not_the_history_calls(tmp_path):
    world = World()
    feed_frame = world.frame()
    world.now = T + 905.0  # the history call already lists the next close...
    service = LedgerService(lambda: feed_frame, world.prediction, lambda: "ok", lambda: T + 5.0, feed=FEED,
                            path=tmp_path / "ledger.db", fetch_history=world.fetch_history,
                            fetch_range=world.fetch_range, live=lambda: True, timer=lambda: 0.0,
                            prereg=lambda: OK, producers=[])  # fmt: skip
    service.refresh()  # ...but the feed's frame ends at T, and so does every row
    assert {r[3] for r in all_rows(tmp_path / "ledger.db")} == {T}
    assert Ledger(tmp_path / "ledger.db", FEED).baseline_at(T)["15m"].ref_price == world.close_at(T)


def test_nothing_is_written_after_the_window_and_nothing_is_backfilled(tmp_path):
    world = World()
    world.now = T + 61.0
    path = tmp_path / "ledger.db"
    service = world.service(path)
    service.refresh()
    assert all_rows(path) == [] and json.loads(service.payload("latest"))["reason"] == "waiting_first_close"
    world.now = T + 900 + 60.0  # the next origin, at the edge of its window
    service.refresh()
    assert {r[3] for r in all_rows(path)} == {T + 900}
    world.now = T + 2 * 900 + 30.0
    service.refresh()
    assert {r[3] for r in all_rows(path)} == {T + 900, T + 1800}
    assert rows_of(path, T) == []  # never written later


def test_nothing_is_written_while_the_feed_is_not_ok_or_not_live(tmp_path):
    world = World()
    path = tmp_path / "ledger.db"
    world.status = "late"
    service = world.service(path)
    service.refresh()
    body = json.loads(service.payload("latest"))
    assert all_rows(path) == [] and body["writer"]["state"] == "waiting" and body["writer"]["reason"] == "feed_not_ok"
    world.status, world.live = "ok", False
    quiet = World()
    quiet.live = False
    other = quiet.service(tmp_path / "quiet.db", thread=False)
    other.refresh()
    body = json.loads(other.payload("latest"))
    assert body["writer"]["state"] == "off" and body["writer"]["reason"] == "not_running"
    assert quiet.history_calls == [] and quiet.range_calls == [] and not (tmp_path / "quiet.db").exists()


def test_a_request_only_reads(tmp_path):
    world = World()
    path = tmp_path / "ledger.db"
    service = world.service(path, thread=False)  # no thread: a request makes a read-only check
    for kind in ("latest", "record"):
        json.loads(service.payload(kind))
    assert not path.exists() and world.history_calls == [] and world.range_calls == []
    assert json.loads(service.payload("latest"))["writer"]["reason"] == "not_running"


class TickingFeed:
    """A feed whose tick() must never be called (it judges the feed, can raise its alert and e-mail)."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.ticked = 0

    def tick(self) -> dict[str, Any]:
        self.ticked += 1
        raise AssertionError("the ledger must not call the feed's tick")

    def frame(self) -> pd.DataFrame:
        return self.world.frame()

    def prediction(self) -> dict[str, Any]:
        return self.world.prediction()

    def health(self) -> dict[str, Any]:
        return {"feed": "ok", "worker": "running", "source": "binance", "last_candle_age": 5.0}

    def now(self) -> float:
        return self.world.now


def test_the_service_never_calls_the_feeds_tick(tmp_path):
    world = World()
    feed = TickingFeed(world)
    service = LedgerService(feed.frame, feed.prediction, lambda: feed.health()["feed"], feed.now, feed=FEED,
                            path=tmp_path / "ledger.db", fetch_history=world.fetch_history,
                            fetch_range=world.fetch_range, live=lambda: True, timer=lambda: world.now,
                            prereg=lambda: OK)  # fmt: skip
    service.refresh()
    world.now = T + 905.0
    service.refresh()
    service.payload("latest"), service.payload("record")
    assert feed.ticked == 0 and len(all_rows(tmp_path / "ledger.db")) == 12


def test_closed_market_origins_and_ends_get_no_rows(tmp_path):
    friday = utc(2026, 3, 20, 20, 30)  # 30 minutes before the weekly close (summer time)
    world = World(friday)
    path = tmp_path / "ledger.db"
    service = world.service(path)
    service.refresh()
    assert rows_of(path, friday) == [("climatology", "15m", friday), ("ridge_m15", "15m", friday)]
    body = json.loads(service.payload("latest"))
    by = {h["horizon"]: h for h in body["horizons"]}
    assert by["15m"]["eligible"] is True and by["1h"]["skip_reason"] == "end_closed" and by["1h"]["eligible"] is False
    saturday = utc(2026, 3, 21, 12)
    world.now = saturday + 5.0
    service.refresh()
    assert rows_of(path, saturday) == []
    assert json.loads(service.payload("latest"))["reason"] == "market_closed"


def test_the_ridge_rows_are_what_the_page_was_shown(tmp_path):
    world = World()
    path = tmp_path / "ledger.db"
    service = world.service(path)
    shown = world.prediction()
    service.refresh()
    store = Ledger(path, FEED)
    baseline = store.baseline_at(T)
    ridge = [row for row, _ in store.rows_at(T, "ridge_m15")]
    assert ridge == lg.ridge_rows(shown, baseline)
    body = json.loads(service.payload("latest"))
    hour = next(h for h in body["horizons"] if h["horizon"] == "1h")
    model = next(m for m in hour["models"] if m["model"] == "ridge_m15")
    assert model["native"] == {"up_probability": 0.55, "direction": "flat", "mapping": "binary_up_with_baseline_neutral"}
    assert model["range"] == {"q025": None, "q16": None, "q50": round(shown["points"][3]["close"], 2), "q84": None,
                              "q975": None}  # fmt: skip
    assert model["band"] == {"low": round(shown["points"][3]["low"], 2), "high": round(shown["points"][3]["high"], 2),
                             "level": 0.8}  # fmt: skip
    assert model["p"]["neutral"] == round(baseline["1h"].p_neutral, 6) and model["baseline"] is False
    assert hour["disagreement"] == round(lg.tv_distance(ridge[1].probabilities, baseline["1h"].probabilities), 6)
    quarter = next(h for h in body["horizons"] if h["horizon"] == "15m")
    assert next(m for m in quarter["models"] if m["model"] == "ridge_m15")["p"] is None
    assert quarter["disagreement"] is None  # one model with probabilities at 15 min


def test_a_later_producer_maps_against_the_stored_baseline_row(tmp_path):
    world = World()
    world.forecast = False  # the forecast is not ready at the first check
    path = tmp_path / "ledger.db"
    service = world.service(path)
    service.refresh()
    assert rows_of(path, T) == [("climatology", h, T) for h in ("15m", "1h", "24h", "4h")]
    stored = Ledger(path, FEED).baseline_at(T)
    closes = world.truth["time"] + 900  # the memory changes between the two checks (older than the feed's frame)
    changed = world.truth[(closes > T - 60 * DAY) & (closes <= T - 30 * DAY)].copy()
    changed["close"] *= 1.01
    service.memory.take_feed(changed)
    assert lg.baseline_rows(service.memory.frame(), T)["1h"].dead_zone != stored["1h"].dead_zone
    world.forecast = True
    world.now = T + 20.0
    service.refresh()
    ridge = {row.horizon: row for row, _ in Ledger(path, FEED).rows_at(T, "ridge_m15")}
    assert set(ridge) == {"15m", "1h"}
    for name, row in ridge.items():
        assert (row.ref_price, row.dead_zone) == (stored[name].ref_price, stored[name].dead_zone)
    assert ridge["1h"].p_neutral == stored["1h"].p_neutral
    assert Ledger(path, FEED).baseline_at(T) == stored


def test_settlement_uses_the_candle_that_closes_at_the_horizon_end_once(tmp_path):
    world = World()
    path = tmp_path / "ledger.db"
    service = world.service(path)
    service.refresh()
    world.now = T + 905.0
    service.refresh()
    settled = outcomes_of(path)
    assert set(settled) == {(900, T)}
    price = world.close_at(T + 900)
    ref, zone = world.close_at(T), Ledger(path, FEED).baseline_at(T)["15m"].dead_zone
    assert settled[(900, T)] == ("scored", None, price, lg.classify(ref, zone, price)[1], "feed")
    world.truth.loc[world.truth["time"] == T, "close"] = price * 1.5  # a later revision is never read
    world.now = T + 3605.0
    service.refresh()
    settled = outcomes_of(path)
    assert settled[(900, T)][2] == price and settled[(3600, T)][2] == world.close_at(T + 3600)
    assert set(settled) == {(900, T), (3600, T), (900, T + 900)}  # rows exist only at T, T + 900 and T + 3600


def test_after_a_gap_longer_than_the_feeds_frame_candles_come_from_the_history_call(tmp_path):
    world = World()
    path = tmp_path / "ledger.db"
    service = world.service(path)
    service.refresh()
    assert len(world.history_calls) == 1
    world.now = T + 20 * DAY + 5.0  # the process slept 20 days; the feed's frame covers 15.6
    service.refresh()
    assert len(world.history_calls) == 2
    settled = outcomes_of(path)
    for horizon in (900, 3600, 14_400, 86_400):
        status, _, price, _, via = settled[(horizon, T)]
        assert (status, price, via) == ("scored", world.close_at(T + horizon), "history")


def test_a_candle_the_source_skipped_makes_the_row_unscorable_and_an_empty_or_unclosed_answer_does_not(tmp_path):
    def run(answer: Callable[[int, int], pd.DataFrame] | None, name: str) -> tuple[World, Path]:
        world = World()
        world.skip = {T}  # the 15-minute outcome candle (opens at T) is never listed
        path = tmp_path / f"{name}.db"
        service = world.service(path)
        service.refresh()
        world.range_answer = answer
        world.now = T + 1805.0
        service.refresh()
        return world, path

    world, path = run(None, "skipped")  # the answer lists later candles but not this one: a positive finding
    assert world.range_calls == [(T, T + 8 * 900)]
    assert outcomes_of(path)[(900, T)] == ("unscorable", "no_candle", None, None, None)

    empty = lambda start, end: World().truth.iloc[0:0]  # noqa: E731
    world, path = run(empty, "empty")
    assert (900, T) not in outcomes_of(path) and len(world.range_calls) == 1

    def forming(start: int, end: int) -> pd.DataFrame:
        candle = World().truth.query(f"time == {start}").copy()
        candle["closed"] = False
        return candle.reset_index(drop=True)

    world, path = run(forming, "forming")
    assert (900, T) not in outcomes_of(path)


def test_a_failed_request_leaves_the_row_pending_and_a_refusal_backs_off(tmp_path):
    world = World()
    world.skip = {T, T + 2700}  # the 15 min and the 1 h outcome candles
    path = tmp_path / "ledger.db"
    service = world.service(path)
    service.refresh()
    world.now = T + 3605.0
    world.range_error = DataSourceError("refused", status=429)
    service.refresh()
    assert len(world.range_calls) == 1 and outcomes_of(path) == {}  # the refusal stops every other ask
    world.now += 600
    service.refresh()
    assert len(world.range_calls) == 1  # still within REFUSED_WAIT_S
    world.now += 301
    world.range_error = DataSourceError("server error", status=500)
    service.refresh()
    assert len(world.range_calls) == 2  # the 1 h case, once a later candle is known; the 15 min case waits its hour
    assert outcomes_of(path) == {}
    asked = list(world.range_calls)
    world.now += 5
    service.refresh()
    assert world.range_calls == asked  # each case is asked at most once an hour
    world.range_error = None
    world.now += app_ledger.DIRECT_RETRY_S
    service.refresh()
    settled = outcomes_of(path)
    assert settled[(900, T)][:2] == ("unscorable", "no_candle") and settled[(3600, T)][:2] == ("unscorable", "no_candle")


def test_a_failed_history_load_is_retried_with_backoff(tmp_path):
    world = World()
    world.history_error = DataSourceError("refused", status=429, retry_after=120.0)
    service = world.service(tmp_path / "ledger.db")
    service.refresh()
    body = json.loads(service.payload("latest"))
    assert body["writer"]["reason"] == "history_failed" and body["writer"]["state"] == "waiting"
    world.now += 60
    service.refresh()
    assert len(world.history_calls) == 1
    world.now += 61
    world.history_error = DataSourceError("server error", status=500)
    service.refresh()
    assert len(world.history_calls) == 2
    world.now += 59
    service.refresh()
    assert len(world.history_calls) == 2  # second failure: 60 s doubled to 120 s
    world.now += 62
    service.refresh()
    assert len(world.history_calls) == 3
    assert all_rows(tmp_path / "ledger.db") == []


def test_without_a_history_call_there_is_no_baseline_and_old_rows_are_out_of_reach(tmp_path):
    world = World()
    path = tmp_path / "ledger.db"
    old = T - 30 * DAY  # a row written long before, by this feed
    Ledger(path, FEED).write([row(origin=old)], old + 5.0, 0.0, SHA)
    world.history_error = NotImplementedError("no history")
    world.range_error = NotImplementedError("no history")
    service = world.service(path)
    service.refresh()
    body = json.loads(service.payload("latest"))
    assert body["writer"]["state"] == "off" and body["writer"]["reason"] == "history_unsupported"
    assert rows_of(path, T) == []
    assert outcomes_of(path)[(3600, old)] == ("unscorable", "out_of_reach", None, None, None)
    service.refresh()
    assert len(world.history_calls) == 1  # never asked again


def test_a_frame_that_does_not_join_the_memory_reloads_the_history(tmp_path):
    world = World()
    service = world.service(tmp_path / "ledger.db")
    service.refresh()
    for step in (905, 1805, 2705):
        world.now = T + step
        service.refresh()
    assert len(world.history_calls) == 1
    world.now = T + 17 * DAY + 5.0
    service.refresh()
    assert len(world.history_calls) == 2
    world.now += 900
    service.refresh()
    assert len(world.history_calls) == 2


def test_a_feed_change_starts_clean_records_and_never_settles_the_old_feeds_rows(tmp_path):
    path = tmp_path / "ledger.db"
    world = World()
    world.service(path).refresh()
    later = World(T + 900)
    later.now = T + 4 * 3600 + 5.0
    other = later.service(path, feed=OTHER)
    other.refresh()
    record = json.loads(other.payload("record"))
    assert record["feed"] == {"source": "csv", "symbol": "XAUUSD", "timeframe": "M15"}
    assert record["counts"]["other_feeds"] == 6 and record["counts"]["written"] > 0
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
        assert db.execute("SELECT COUNT(*) FROM outcomes WHERE source = 'binance'").fetchone()[0] == 0
    mine = json.loads(world.service(path).payload("record"))
    assert mine["counts"]["written"] == 6 and mine["counts"]["other_feeds"] == record["counts"]["written"]


def write_prereg(folder: Path, *, md: str = "# The prediction ledger\n", frozen: dict[str, Any] | None = None,
                 calendar: str | None = None, hashed: bool = True) -> Path:  # fmt: skip
    folder.mkdir(parents=True, exist_ok=True)
    name = app_ledger.PREREG_NAME
    (folder / f"{name}.md").write_text(md, encoding="utf-8", newline="\n")
    body = {"name": name, "rule": lg.RULE, "written": "2026-12-20", "calendar_sha256": calendar or calendar_sha256(),
            "frozen": lg.FROZEN if frozen is None else frozen}  # fmt: skip
    (folder / f"{name}.json").write_text(json.dumps(body, indent=2), encoding="utf-8", newline="\n")
    if hashed:
        lines = [f"{hashlib.sha256((folder / f'{name}.{ext}').read_bytes()).hexdigest()}  {name}.{ext}"
                 for ext in ("md", "json")]  # fmt: skip
        (folder / f"{name}.sha256").write_text("# test\n" + "\n".join(lines) + "\nfrozen 2026-12-20 00:00:00 UTC\n",
                                               encoding="utf-8", newline="\n")  # fmt: skip
    return folder


def test_without_the_frozen_preregistration_nothing_is_written(tmp_path):
    def attempt(folder: Path, name: str, stored: str | None = None) -> dict[str, Any]:
        world = World()
        path = tmp_path / f"{name}.db"
        if stored is not None:
            Ledger(path, FEED).write([row(origin=T - DAY)], T - DAY + 5.0, 0.0, stored)
        service = world.service(path, prereg=lambda: check_prereg(folder))
        service.refresh()
        body = json.loads(service.payload("latest"))
        body["rows_at_origin"] = rows_of(path, T)
        return body

    good = write_prereg(tmp_path / "good")
    body = attempt(good, "good")
    assert body["prereg"]["ok"] is True and len(body["rows_at_origin"]) == 6
    assert body["prereg"]["sha256"] == hashlib.sha256((good / f"{app_ledger.PREREG_NAME}.md").read_bytes()).hexdigest()

    cases = {
        "no_prereg": write_prereg(tmp_path / "none", hashed=False),
        "prereg_mismatch": write_prereg(tmp_path / "constants", frozen={**lg.FROZEN, "MIN_WEEKS": 4}),
        "calendar": write_prereg(tmp_path / "calendar", calendar="0" * 64),
    }
    edited = write_prereg(tmp_path / "edited")
    (edited / f"{app_ledger.PREREG_NAME}.md").write_text("# The prediction ledger, edited\n", encoding="utf-8")
    cases["edited"] = edited
    for name, folder in cases.items():
        body = attempt(folder, name)
        expected = "no_prereg" if name == "no_prereg" else "prereg_mismatch"
        assert body["writer"] == {**body["writer"], "state": "off", "reason": expected}, name
        assert body["rows_at_origin"] == [] and body["prereg"]["ok"] is False, name
    body = attempt(good, "changed", stored="cd" * 32)  # the file's rows were written under another text
    assert body["writer"]["reason"] == "prereg_changed" and body["rows_at_origin"] == []


def test_the_evaluation_is_made_once_at_the_gate_and_later_rows_do_not_change_it(tmp_path):
    path = tmp_path / "ledger.db"
    version = "1.1795369609"
    rng = np.random.default_rng(4)

    def populate(first_week: int, weeks: int) -> None:
        store = Ledger(path, FEED)
        store.write([row(origin=T - 70 * DAY, horizon="15m")], T - 70 * DAY + 5.0, 0.0, SHA)  # makes the schema
        store.close()
        start = utc(2025, 12, 1, 1) + first_week * lg.WEEK
        origins = [start + w * lg.WEEK + k * 900 for w in range(weeks) for k in range(240)]
        predictions, outcomes = [], []
        for origin in origins:
            p = rng.dirichlet([3, 3, 3])
            cls = lg.CLASSES[int(rng.choice(3, p=p))]
            common = ("binance", "XAUUSDT", "M15", "ledger-1")
            predictions.append((*common, "climatology", "1", 3600, origin, origin + 3600, origin + 5.0, 0.0, 3000.0,
                                0.001, 1 / 3, 1 / 3, 1 / 3, None))  # fmt: skip
            predictions.append((*common, "ridge_m15", version, 3600, origin, origin + 3600, origin + 5.0, 0.0, 3000.0,
                                0.001, *p, 3001.0))  # fmt: skip
            outcomes.append(("binance", "XAUUSDT", "M15", 3600, origin, origin + 3600, "scored", 3002.0, 0.0006, cls,
                             3000.0, 0.001, origin + 3630.0, "feed"))  # fmt: skip
        with closing(sqlite3.connect(str(path), isolation_level=None)) as db:
            db.execute("BEGIN")
            db.executemany("INSERT INTO predictions (source, source_symbol, timeframe, rule, model, model_version, "
                           "horizon_s, origin_time, target_time, written_at, written_wall, ref_price, dead_zone, p_up, "
                           "p_neutral, p_down, q50) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           predictions)  # fmt: skip
            db.executemany("INSERT INTO outcomes (source, source_symbol, timeframe, horizon_s, origin_time, target_time, "
                           "status, outcome_price, realized_return, realized_class, ref_price, dead_zone, settled_at, "
                           "via) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", outcomes)  # fmt: skip
            db.execute("COMMIT")

    populate(0, 9)
    world = World()
    world.forecast = False
    service = world.service(path)
    service.refresh()  # the first check of the process evaluates every record past the gate
    store = Ledger(path, FEED)
    first = store.evaluation("ridge_m15", version, 3600)
    assert first is not None and first["n"] == 9 * 240 and first["weeks"] == 9 and first["test"] == "brier_skill"
    assert first["verdict"] == "passed" and first["prereg_sha256"] == SHA and first["computed_at"] == T + 5.0
    assert store.evaluation("climatology", "1", 3600) is None  # the baseline gets no evaluation
    populate(10, 2)  # later rows
    world.service(path).refresh()
    assert Ledger(path, FEED).evaluation("ridge_m15", version, 3600) == first
    record = json.loads(world.service(path).payload("record"))
    hour = next(h for h in record["horizons"] if h["horizon"] == "1h")
    ridge = next(r for r in hour["records"] if r["model"] == "ridge_m15")
    assert ridge["evaluation"] == first and ridge["verdict"] == "passed" and ridge["gate_met"] is True
    assert ridge["rows"]["scored"] == 11 * 240 and ridge["mapping"] == "binary_up_with_baseline_neutral"


def test_a_failure_costs_only_this_panel(tmp_path):
    world = World()
    path = tmp_path / "ledger.db"

    def broken() -> list[lg.Row]:
        raise RuntimeError("a producer broke")

    service = world.service(path, producers=[lambda origin, baseline: broken(), lambda o, b: lg.ridge_rows(
        world.prediction(), b)])  # fmt: skip
    assert service.refresh() is True
    assert len(rows_of(path, T)) == 6  # the broken producer cost only its own rows
    world.broken = RuntimeError("the feed broke")
    service = world.service(path)
    assert service.refresh() is True  # never raises
    body = json.loads(service.payload("latest"))  # no check has succeeded: an answer without numbers
    assert body["status"] == "unavailable" and body["horizons"] == []
    world.broken = None
    service.refresh()
    assert json.loads(service.payload("latest"))["status"] == "ready"
    world.broken = RuntimeError("the feed broke")
    service.refresh()
    assert json.loads(service.payload("latest"))["status"] == "stale"  # the last good answer, marked


def test_the_answers_have_the_documented_shape_as_strict_json(tmp_path):
    world = World()
    service = world.service(tmp_path / "ledger.db")
    service.refresh()
    world.now = T + 3605.0
    service.refresh()
    latest = json.loads(service.payload("latest"), parse_constant=lambda c: pytest.fail(c))
    head = {"updated_at", "feed", "rule", "prereg", "writer"}
    assert set(latest) == head | {"status", "reason", "origin_time", "last_close", "written_at", "horizons"}
    assert [h["horizon"] for h in latest["horizons"]] == ["15m", "1h", "4h", "24h"]
    entry = latest["horizons"][1]
    assert set(entry) == {"horizon", "horizon_s", "target_time", "eligible", "skip_reason", "ref_price", "dead_zone",
                          "neutral_low", "neutral_high", "disagreement", "models"}  # fmt: skip
    model = entry["models"][0]
    assert model["model"] == "climatology" and model["baseline"] is True
    assert set(model) == {"model", "model_version", "baseline", "p", "largest", "native", "range", "band", "n_samples",
                          "sample_from", "sample_slots", "thin_tail", "measured", "record"}  # fmt: skip
    assert set(model["record"]) == {"scored", "pending", "unscorable", "weeks", "slots", "brier", "brier_reference",
                                    "reference", "skill", "skill_lo", "skill_hi", "coverage", "gate_met", "verdict",
                                    "verdict_at"}  # fmt: skip
    assert model["record"]["reference"] == "thirds" and model["record"]["scored"] == 1
    assert entry["neutral_low"] < entry["ref_price"] < entry["neutral_high"]
    record = json.loads(service.payload("record"))
    assert set(record) == head | {"status", "reading_rule", "counts", "since", "until", "horizons"}
    assert record["reading_rule"] == {"min_weeks": 8, "min_scored": 2000, "min_slots": 100, "draws": 10000,
                                      "seed": 20261220, "bins": 20, "min_bin_n": 100}  # fmt: skip
    assert set(record["counts"]) == {"written", "cases", "scored", "pending", "overdue", "unscorable",
                                     "unscorable_by_reason", "via", "other_feeds", "other_rules", "other_versions"}  # fmt: skip
    hour = record["horizons"][1]["records"]
    assert [(r["model"], r["baseline"]) for r in hour] == [("climatology", True), ("ridge_m15", False)]
    assert hour[0]["probability"]["brier_baseline"] is None and hour[0]["disagreement"] is None
    assert hour[1]["disagreement"]["against"] == "climatology" and hour[1]["verdict"] is None
    assert service.payload("record") is service.payload("record")  # made once per check and status
    with pytest.raises(ValueError):
        service.payload("other")


def test_the_ledger_module_imports_nothing_from_the_signal_path():
    tree = ast.parse(Path(app_ledger.__file__).read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            names.add(node.module or "")
            names |= {f"{node.module}.{alias.name}" for alias in node.names}
    forbidden = ("journal", "live", "notify", "core.signal", "core.filters", "core.simulate", "core.quality")
    for name in names:
        for word in forbidden:
            assert not name.endswith(word) and f".{word}." not in f"{name}.", name
    assert "backend.app.core.ledger" in names and "backend.app.datasource.base" in names
