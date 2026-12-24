"""backend/app/volcone_daily_log.py: the forward log of the cone's model version 2 (spec 2026-12-23, section 6).

Every file is in tmp_path and every price is invented; the owner's daily file is never read.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from backend.app import volcone_daily_log as vl
from backend.app import volcone_log as old_log
from backend.app.core import volcone as v1
from backend.app.core import volcone_daily as vd
from backend.tests.test_volcone import drop_closed, utc, walk_frame
from backend.tests.test_volcone_log import row as old_row

ROOT = Path(__file__).resolve().parents[2]
FEED = ("binance", "XAUUSDT")
KEY = "a" * 64
FILE_SHA = "d" * 64
DAY = 86400
FIRST = utc(2027, 1, 4, 4)  # a Monday, 04:00 UTC
FAR = FIRST + 4000 * DAY  # later than every horizon end used here
EDGES = {"p025": 2900.0, "p16": 2950.0, "p84": 3050.0, "p975": 3100.0}
NAME = "volcone_daily.db"


def log_at(folder: Path, feed=FEED) -> vl.ForecastLog:
    return vl.ForecastLog(folder / NAME, feed)


def row(as_of: int, *, horizon="1d", lookback="all", prereg=KEY, version=2, **extra) -> dict:
    out = {
        "model_version": version, "prereg_sha256": prereg, "horizon": horizon, "lookback": lookback, "as_of": as_of,
        "end_time": as_of + {"1d": 1, "5d": 7}[horizon] * DAY, "made_at": as_of + 5, "anchor": 3000.0,
        "sessions": vd.HORIZONS[horizon], "samples": 13000, "separate": 2600, "first_date": vd.FIRST_DATE,
        "last_date": as_of // DAY - vd.USE_LAG_DAYS, "data_sha256": FILE_SHA, "p50": 3000.0, **EDGES,
    }  # fmt: skip
    out.update(extra)
    return out


def scored(close: float, *, high: float | None = None, low: float | None = None, complete: bool = True) -> dict:
    high, low = close if high is None else high, close if low is None else low
    return {
        "status": "scored", "close_price": close, "close_time": 0, "inside68": 2950 <= close <= 3050,
        "inside95": 2900 <= close <= 3100, "path_complete": complete, "path_high": high, "path_low": low,
        "stayed68": (2950 <= low and high <= 3050) if complete else None,
        "stayed95": (2900 <= low and high <= 3100) if complete else None, "reason": None if complete else "path_hole",
    }  # fmt: skip


def settle(log: vl.ForecastLog, due, close: float, at: int = FAR, **extra) -> bool:
    return log.settle(due["id"], {**scored(close, **extra), "close_time": due["end_time"]}, at)


def raw(folder: Path) -> sqlite3.Connection:
    """A connection of its own, as a hand-typed statement would use: no pragma, autocommit."""
    return sqlite3.connect(folder / NAME, isolation_level=None)


def raw_insert(db: sqlite3.Connection, table: str, values: dict, how: str = "INSERT") -> None:
    db.execute(f"{how} INTO {table} ({', '.join(values)}) VALUES ({', '.join('?' for _ in values)})", tuple(values.values()))


def raw_row(origin: int, **extra) -> dict:
    return {"source": FEED[0], "source_symbol": FEED[1], "timeframe": "M15", **row(origin), **extra}


def digest(path: Path) -> tuple[str, int]:
    return hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns


def fill(log: vl.ForecastLog, count: int, *, horizon="1d", step: int = DAY, miss_every: int = 4, **extra) -> None:
    """``count`` rows, all settled; every ``miss_every``-th closes outside both bands."""
    log.record([row(FIRST + k * step, horizon=horizon, **extra) for k in range(count)])
    k = 0
    while due := log.due(FAR):
        for item in due:
            settle(log, item, 3200.0 if k % miss_every == 0 else 3000.0)
            k += 1


# --- nothing is made by looking ------------------------------------------------------------------------------------


def test_the_constructor_and_reading_never_create_the_file(tmp_path):
    folder = tmp_path / "not" / "there"
    log = log_at(folder)
    assert log.due(FAR) == []
    summary = log.summary(2, KEY)
    assert {h: set(models) for h, models in summary.items()} == {"1d": {"all", "10y"}, "5d": {"all", "10y"}}
    for models in summary.values():
        for counts in models.values():
            assert (counts["rows"], counts["n"], counts["gate_met"], counts["evaluation"]) == (0, 0, False, None)
            assert (counts["since"], counts["last"], counts["by_year"], counts["interval68"]) == (None, None, {}, None)
    assert log.freeze(2, KEY, FAR) == 0
    assert log.record([]) == 0
    log.close()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("write_protected", [False, True])
def test_reading_an_existing_file_changes_no_byte_and_cannot_write(tmp_path, write_protected):
    log = log_at(tmp_path)
    log.record([row(FIRST), row(FIRST + DAY)])
    log.close()
    before = digest(tmp_path / NAME)
    if write_protected:
        os.chmod(tmp_path / NAME, stat.S_IREAD)
    try:
        assert len(log.due(FAR)) == 2 and log.summary(2, KEY)["1d"]["all"]["rows"] == 2 and log.freeze(2, KEY, FAR) == 0
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            log._conn(write=False).execute("CREATE TABLE more (a)")
        log.close()
        assert digest(tmp_path / NAME) == before and [p.name for p in tmp_path.iterdir()] == [NAME]
    finally:
        os.chmod(tmp_path / NAME, stat.S_IREAD | stat.S_IWRITE)
    assert log.record([row(FIRST + 2 * DAY)]) == 1  # and the first write after reading works


def test_an_empty_file_holds_nothing_and_is_filled_by_the_first_write(tmp_path):
    (tmp_path / NAME).touch()
    log = log_at(tmp_path)
    assert log.due(FAR) == [] and log.summary(2, KEY)["5d"]["10y"]["rows"] == 0
    assert (tmp_path / NAME).stat().st_size == 0
    other = log_at(tmp_path)
    assert other.record([row(FIRST)]) == 1
    assert len(log.due(FAR)) == 1  # the reader sees what another connection made


# --- one row -------------------------------------------------------------------------------------------------------


def test_a_row_is_stored_as_given_and_written_once(tmp_path):
    log = log_at(tmp_path)
    assert log.record([row(FIRST)]) == 1
    assert log.record([row(FIRST, p50=2999.0, anchor=1.0, made_at=FIRST + 50), row(FIRST, lookback="10y")]) == 1
    assert log.record([row(FIRST), row(FIRST, horizon="5d")]) == 1  # another horizon is another row
    stored = {(r["horizon"], r["lookback"]): dict(r) for r in log.due(FAR)}
    assert set(stored) == {("1d", "all"), ("1d", "10y"), ("5d", "all")}
    first = stored["1d", "all"]
    assert {name: first[name] for name in vl.ROW_COLUMNS} == row(FIRST) and set(vl.ROW_COLUMNS) == set(row(FIRST))
    assert (first["source"], first["source_symbol"], first["timeframe"], first["status"]) == (*FEED, "M15", "pending")
    assert set(first) - set(row(FIRST)) == {
        "id", "source", "source_symbol", "timeframe", "status", "settled_at", "close_price", "close_time", "inside68",
        "inside95", "path_complete", "path_high", "path_low", "stayed68", "stayed95", "reason"}  # fmt: skip


def test_a_bad_row_raises_and_its_whole_batch_is_left_out(tmp_path):
    log = log_at(tmp_path)
    good = row(FIRST)
    for bad, error in (
        (row(FIRST + DAY, anchor=None), sqlite3.IntegrityError),
        (row(FIRST + DAY, lookback="1y"), sqlite3.IntegrityError),
        (row(FIRST + DAY, made_at=FIRST + DAY + vd.MAX_LATE + 1), sqlite3.IntegrityError),
        ({k: v for k, v in row(FIRST + DAY).items() if k != "p975"}, KeyError),
    ):
        with pytest.raises(error):
            log.record([good, bad])
    assert log.due(FAR) == []
    assert log.record([good]) == 1  # no transaction was left open


def test_every_column_is_required_and_keeps_its_type(tmp_path):
    log = log_at(tmp_path)
    log.record([row(FIRST)])
    log.close()
    db = raw(tmp_path)
    for name in ("source", "source_symbol", "timeframe", *vl.ROW_COLUMNS):
        with pytest.raises(sqlite3.IntegrityError, match="NOT NULL"):
            raw_insert(db, "forecasts", raw_row(FIRST + DAY, **{name: None}))
    for name, value in (("as_of", FIRST + DAY + 0.5), ("samples", np.int64(13000)), ("p50", "3000 USD"), ("anchor", b"3")):
        with pytest.raises(sqlite3.IntegrityError, match="cannot store"):
            raw_insert(db, "forecasts", raw_row(FIRST + DAY, **{name: value}))
    assert db.execute("SELECT COUNT(*) FROM forecasts").fetchone()[0] == 1
    db.close()


# --- the table's rules, each through a raw connection too ----------------------------------------------------------

TODAY = FIRST // DAY
FORECAST_CHECKS = [
    ("horizon_known", {"horizon": "24h"}),
    ("horizon_known", {"horizon": "5d"}),  # with the one session of "1d"
    ("horizon_known", {"sessions": 5}),
    ("lookback_known", {"lookback": "long"}),
    ("at_an_origin", {"as_of": FIRST + 900, "made_at": FIRST + 905, "end_time": FIRST + 900 + DAY}),
    ("made_in_time", {"made_at": FIRST - 1}),
    ("made_in_time", {"made_at": FIRST + vd.MAX_LATE + 1}),
    ("ends_days_later", {"end_time": FIRST}),
    ("ends_days_later", {"end_time": FIRST + DAY + 900}),
    ("ends_days_later", {"horizon": "5d", "sessions": 5, "end_time": FIRST + 4 * DAY}),
    ("enough_history", {"separate": vd.MIN_SEPARATE - 1}),
    ("enough_history", {"samples": vd.MIN_SAMPLES - 1}),
    ("dates_usable", {"first_date": vd.FIRST_DATE - 1}),
    ("dates_usable", {"first_date": TODAY - vd.USE_LAG_DAYS}),
    ("dates_usable", {"last_date": TODAY - vd.USE_LAG_DAYS + 1}),  # a file row that was not usable yet
    ("dates_usable", {"last_date": TODAY - vd.FILE_MAX_AGE_DAYS - 1}),
    ("hashes_whole", {"prereg_sha256": "a" * 63}),
    ("hashes_whole", {"prereg_sha256": "None"}),
    ("hashes_whole", {"data_sha256": "D" * 64}),
    ("hashes_whole", {"data_sha256": "g" * 64}),
    ("prices_in_order", {"p025": 2951.0}),
    ("prices_in_order", {"p16": 3001.0}),
    ("prices_in_order", {"p50": 3051.0}),
    ("prices_in_order", {"p84": 3101.0}),
    ("prices_in_order", {"p025": 0.0}),
    ("prices_in_order", {"p975": float("inf")}),
    ("prices_in_order", {"anchor": 0.0}),
    ("prices_in_order", {"anchor": float("inf")}),
]
ON_THE_EDGE = [
    {"made_at": FIRST}, {"made_at": FIRST + vd.MAX_LATE},
    {"separate": vd.MIN_SEPARATE, "samples": vd.MIN_SAMPLES},
    {"last_date": TODAY - vd.FILE_MAX_AGE_DAYS}, {"end_time": FIRST + 4 * DAY},
    {"p025": 3000.0, "p16": 3000.0, "p84": 3000.0, "p975": 3000.0},
]  # fmt: skip

SCORE = (
    "UPDATE forecasts SET status = 'scored', settled_at = end_time, close_price = 3000, close_time = end_time, "
    "inside68 = 1, inside95 = 1, path_complete = 1, path_high = 3060, path_low = 2990, stayed68 = 0, stayed95 = 1"
)
SETTLE_CHECKS = [
    ("status_known", "UPDATE forecasts SET status = 'lost'"),
    ("pending_is_empty", "UPDATE forecasts SET close_price = 3000"),
    ("pending_is_empty", "UPDATE forecasts SET settled_at = end_time"),
    ("pending_is_empty", "UPDATE forecasts SET reason = 'no_candles'"),
    *[("pending_is_empty", f"UPDATE forecasts SET {name} = 1") for name in (
        "close_time", "inside68", "inside95", "path_complete", "path_high", "path_low", "stayed68", "stayed95")],
    ("scored_is_whole", "UPDATE forecasts SET status = 'scored'"),
    *[("scored_is_whole", f"{SCORE}, {change}") for change in (
        "settled_at = NULL", "close_price = NULL", "close_time = NULL", "inside68 = NULL", "inside95 = NULL",
        "path_complete = NULL", "path_high = NULL", "path_low = NULL", "stayed68 = NULL", "stayed95 = NULL",
        "settled_at = end_time - 1", "close_time = end_time + 900", "close_time = as_of - 900", "path_complete = 2",
        "path_high = 2999", "path_low = 3001", "path_low = 0", "path_high = 9e999", "reason = 'path_hole'",
        "inside68 = 0",  # the row's own prices say inside
        "inside95 = 0", "stayed68 = 1", "stayed95 = 0", "close_price = 3051, path_high = 3051",
        "path_complete = 0", "path_complete = 0, reason = 'path_hole'",  # a hole: "stayed" is not known
        "path_complete = 0, stayed68 = NULL, stayed95 = NULL")],
    *[("unscorable_has_reason", f"UPDATE forecasts SET status = 'unscorable', {change}") for change in (
        "reason = 'no_candles'", "settled_at = end_time", "reason = 'source_silent', settled_at = end_time",
        "reason = 'no_candles', settled_at = end_time - 1",
        f"reason = 'not_verified', settled_at = end_time + {vd.GIVE_UP_DAYS} * 86400 - 1",
        *[f"reason = 'no_candles', settled_at = end_time, {name} = 1" for name in (
            "close_price", "close_time", "inside68", "inside95", "path_complete", "path_high", "path_low", "stayed68",
            "stayed95")])],
]  # fmt: skip
SETTLE_ALLOWED = [
    SCORE,
    f"{SCORE}, path_complete = 0, stayed68 = NULL, stayed95 = NULL, reason = 'path_hole'",
    f"{SCORE}, close_price = p84, path_high = p84, stayed68 = 1",  # an edge counts as inside
    f"{SCORE}, close_price = p975, path_high = p975, inside68 = 0",
    "UPDATE forecasts SET status = 'unscorable', reason = 'no_candles', settled_at = end_time",
    f"UPDATE forecasts SET status = 'unscorable', reason = 'not_verified', settled_at = end_time + {vd.GIVE_UP_DAYS} * 86400",
]

EVALUATION = {
    "source": FEED[0], "source_symbol": FEED[1], "timeframe": "M15", "model_version": 2, "prereg_sha256": KEY,
    "horizon": "1d", "lookback": "all", "evaluated_at": FAR, "last_as_of": FIRST, "n": 300, "weeks": 52, "inside68": 200,
    "inside95": 280, "pending": 1, "unscorable": 0, "lo68": 0.6, "hi68": 0.7, "lo95": 0.9, "hi95": 0.96,
    "verdict68": "ok", "verdict95": "ok", "by_year": "{}",
}  # fmt: skip
EVALUATION_CHECKS = [
    ("series_known", {"horizon": "4h"}),
    ("series_known", {"lookback": "1y"}),
    ("gate_reached", {"n": vd.GATE["1d"][0] - 1}),
    ("gate_reached", {"weeks": vd.GATE["1d"][1] - 1}),
    ("gate_reached", {"horizon": "5d", "n": vd.GATE["5d"][0] - 1, "inside68": 1, "inside95": 1}),
    ("counts_in_order", {"inside68": 281}),
    ("counts_in_order", {"inside95": 301}),
    ("counts_in_order", {"inside68": -1}),
    ("counts_in_order", {"pending": -1}),
    ("counts_in_order", {"unscorable": -1}),
    ("counts_in_order", {"evaluated_at": FIRST}),
    ("intervals_in_order", {"lo68": 0.71}),
    ("intervals_in_order", {"lo95": -0.1}),
    ("intervals_in_order", {"hi95": 1.1}),
    ("verdicts_known", {"verdict68": "good"}),
    ("verdicts_known", {"verdict95": "confirmed"}),
]


@pytest.mark.parametrize(("name", "change"), FORECAST_CHECKS)
def test_a_forecast_the_model_cannot_make_is_refused(tmp_path, name, change):
    log = log_at(tmp_path)
    log.record([row(FIRST + 7 * DAY)])
    with pytest.raises(sqlite3.IntegrityError, match=f"CHECK constraint failed: {name}$"):
        log.record([{**row(FIRST), **change}])
    db = raw(tmp_path)
    for how in ("INSERT", "INSERT OR REPLACE"):
        with pytest.raises(sqlite3.IntegrityError, match=f"CHECK constraint failed: {name}$"):
            raw_insert(db, "forecasts", raw_row(FIRST, **change), how)
    assert db.execute("SELECT COUNT(*) FROM forecasts").fetchone()[0] == 1
    db.close()


@pytest.mark.parametrize("change", ON_THE_EDGE)
def test_a_forecast_on_the_edge_of_a_rule_is_kept(tmp_path, change):
    assert log_at(tmp_path).record([{**row(FIRST), **change}]) == 1


def test_a_pending_row_becomes_only_a_whole_verdict(tmp_path):
    log = log_at(tmp_path)
    log.record([row(FIRST)])
    log.close()
    db = raw(tmp_path)
    for name, statement in SETTLE_CHECKS:
        with pytest.raises(sqlite3.IntegrityError, match=f"CHECK constraint failed: {name}$"):
            db.execute(statement)
    for statement in SETTLE_ALLOWED:
        db.execute("BEGIN")
        assert db.execute(statement).rowcount == 1
        db.execute("ROLLBACK")
    assert db.execute("SELECT status FROM forecasts").fetchall() == [("pending",)]
    db.close()


def test_an_evaluation_that_cannot_be_is_refused(tmp_path):
    log = log_at(tmp_path)
    log.record([row(FIRST)])
    log.close()
    db = raw(tmp_path)
    for name, change in EVALUATION_CHECKS:
        with pytest.raises(sqlite3.IntegrityError, match=f"CHECK constraint failed: {name}$"):
            raw_insert(db, "evaluations", {**EVALUATION, **change})
    for name in EVALUATION:
        with pytest.raises(sqlite3.IntegrityError, match="NOT NULL"):
            raw_insert(db, "evaluations", {**EVALUATION, name: None})
    raw_insert(db, "evaluations", EVALUATION)
    raw_insert(db, "evaluations", {**EVALUATION, "horizon": "5d", "n": 150, "inside68": 100, "inside95": 140})
    db.close()


def test_every_named_check_of_the_schema_is_tried_above():
    tried = {name for name, _ in (*FORECAST_CHECKS, *SETTLE_CHECKS, *EVALUATION_CHECKS)}
    assert tried == set(re.findall(r"CONSTRAINT (\w+) CHECK", vl.SCHEMA))
    assert len(re.findall(r"\bCHECK \(", vl.SCHEMA)) == len(tried)  # and there is no unnamed one


def test_every_trigger_stops_a_raw_statement(tmp_path):
    log = log_at(tmp_path)
    log.record([row(FIRST), row(FIRST + DAY), row(FIRST + 2 * DAY)])
    settle(log, log.due(FAR)[0], 3010.0)
    log.give_up(log.due(FAR)[0]["id"], "no_candles", FAR)
    log.close()
    db = raw(tmp_path)
    raw_insert(db, "evaluations", EVALUATION)
    before = [db.execute(f"SELECT * FROM {table}").fetchall() for table in ("forecasts", "evaluations")]
    scored_new = {"status": "scored", "settled_at": FAR, "close_price": 3000.0, "close_time": FIRST + 6 * DAY}

    def refused(message: str, run) -> None:
        with pytest.raises(sqlite3.IntegrityError, match=message):
            run()

    tried = {
        "forecasts_start_pending": ("written before its outcome", [
            lambda: raw_insert(db, "forecasts", {**raw_row(FIRST + 5 * DAY), **scored_new}),
            lambda: raw_insert(db, "forecasts", raw_row(FIRST + 5 * DAY, status="unscorable")),
        ]),
        "forecasts_never_replaced": ("never replaced", [
            *[lambda how=how: raw_insert(db, "forecasts", raw_row(FIRST, anchor=2990.0), how)
              for how in ("INSERT", "INSERT OR REPLACE", "REPLACE", "INSERT OR IGNORE")],
            *[lambda k=k: raw_insert(db, "forecasts", {"id": k, **raw_row(FIRST + 5 * DAY)}, "INSERT OR REPLACE")
              for k in (1, 2, 3)],
        ]),
        "forecasts_never_deleted": ("never deleted", [
            *[lambda s=s: db.execute(f"DELETE FROM forecasts WHERE status = '{s}'") for s in ("pending", "scored", "unscorable")],
            lambda: db.execute("DELETE FROM forecasts"),
        ]),
        "forecasts_settled_once": ("settled row is never changed", [
            lambda: db.execute("UPDATE forecasts SET settled_at = settled_at + 1 WHERE status = 'scored'"),
            lambda: db.execute("UPDATE forecasts SET reason = 'not_verified' WHERE status = 'unscorable'"),
            lambda: db.execute("UPDATE forecasts SET status = 'pending', settled_at = NULL, reason = NULL "
                               "WHERE status = 'unscorable'"),
            lambda: db.execute(f"{SCORE} WHERE status = 'unscorable'"),
            lambda: db.execute(f"{SCORE} WHERE status = 'scored'"),  # a second settlement
        ]),
        "forecasts_forecast_kept": ("forecast is never changed", [
            *[lambda name=name: db.execute(f"UPDATE forecasts SET {name} = {name} WHERE status = 'pending'")
              for name in ("source", "source_symbol", "timeframe", *vl.ROW_COLUMNS)],
        ]),
        "forecasts_id_kept": ("keeps its id", [
            *[lambda name=name: db.execute(f"UPDATE OR REPLACE forecasts SET {name} = 1 WHERE status = 'pending'")
              for name in ("id", "rowid", "_rowid_")],
        ]),
        "evaluations_never_replaced": ("evaluation is never replaced", [
            *[lambda how=how: raw_insert(db, "evaluations", {**EVALUATION, "verdict68": "wide"}, how)
              for how in ("INSERT", "INSERT OR REPLACE", "INSERT OR IGNORE")],
        ]),
        "evaluations_never_changed": ("evaluation is never changed", [
            *[lambda name=name: db.execute(f"UPDATE evaluations SET {name} = {name}") for name in EVALUATION],
        ]),
        "evaluations_never_deleted": ("evaluation is never deleted", [lambda: db.execute("DELETE FROM evaluations")]),
    }  # fmt: skip
    assert set(tried) == {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")}
    for message, runs in tried.values():
        for run in runs:
            refused(message, run)
    assert [db.execute(f"SELECT * FROM {table}").fetchall() for table in ("forecasts", "evaluations")] == before
    db.close()


def test_the_unique_key_holds_without_the_trigger(tmp_path):
    log = log_at(tmp_path)
    log.record([row(FIRST)])
    log.close()
    db = raw(tmp_path)
    db.execute("DROP TRIGGER forecasts_never_replaced")
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
        raw_insert(db, "forecasts", raw_row(FIRST, anchor=2990.0))
    raw_insert(db, "forecasts", raw_row(FIRST, prereg_sha256="b" * 64))
    raw_insert(db, "forecasts", raw_row(FIRST, source="csv"))
    db.close()


# --- settling ------------------------------------------------------------------------------------------------------


def test_a_row_is_settled_once(tmp_path):
    log = log_at(tmp_path)
    log.record([row(FIRST), row(FIRST + DAY)])
    first, second = log.due(FAR)
    assert settle(log, first, 3010.0, at=FAR) is True
    assert settle(log, first, 3500.0, at=FAR + 1) is False
    assert log.give_up(first["id"], "no_candles", FAR + 2) is False
    assert log.give_up(second["id"], "no_candles", FAR + 3) is True
    assert log.give_up(second["id"], "no_candles", FAR + 4) is False and settle(log, second, 3000.0) is False
    assert settle(log, {"id": 99, "end_time": FAR}, 3000.0) is False
    log.close()
    db = raw(tmp_path)
    assert db.execute("SELECT status, settled_at, close_price, inside68, reason FROM forecasts ORDER BY id").fetchall() == [
        ("scored", FAR, 3010.0, 1, None), ("unscorable", FAR + 3, None, None, "no_candles")]
    db.close()


def test_only_a_scored_verdict_that_fits_the_row_settles_it(tmp_path):
    log = log_at(tmp_path)
    log.record([row(FIRST)])
    (due,) = log.due(FAR)
    for status in ("wait", "unscorable", None):
        with pytest.raises(ValueError):
            log.settle(due["id"], {"status": status, "reason": "no_candles"}, FAR)
    with pytest.raises(sqlite3.IntegrityError, match="scored_is_whole"):  # another row's edges
        log.settle(due["id"], {**scored(3080.0), "close_time": due["end_time"], "inside68": True, "stayed68": True}, FAR)
    with pytest.raises(sqlite3.IntegrityError, match="scored_is_whole"):  # before its end
        settle(log, due, 3000.0, at=due["end_time"] - 1)
    assert [r["id"] for r in log.due(FAR)] == [due["id"]]
    assert settle(log, due, 3000.0, at=due["end_time"]) is True


def test_not_verified_needs_thirty_days_and_a_day_of_looks(tmp_path):
    log = log_at(tmp_path)
    log.record([row(FIRST), row(FIRST + DAY)])
    first, second = log.due(FAR)
    late = first["end_time"] + vd.GIVE_UP_DAYS * DAY
    assert log.give_up(first["id"], "not_verified", late) is False  # never without a count of looks
    assert log.give_up(first["id"], "not_verified", late, looks=vd.GIVE_UP_LOOKS - 1) is False
    assert log.give_up(first["id"], "not_verified", late - 1, looks=vd.GIVE_UP_LOOKS) is False
    assert log.give_up(first["id"], "not_verified", late, looks=vd.GIVE_UP_LOOKS) is True
    for reason in ("path_hole", "source_silent", "no_history_call", ""):
        with pytest.raises(ValueError):
            log.give_up(second["id"], reason, FAR)
    counts = log.summary(2, KEY)["1d"]["all"]
    assert (counts["rows"], counts["n"], counts["unscorable"], counts["pending"]) == (2, 0, 1, 1)


def test_rows_are_due_after_their_end_oldest_first_and_only_for_their_feed(tmp_path, monkeypatch):
    log = log_at(tmp_path)
    log.record([row(FIRST + DAY), row(FIRST), row(FIRST, horizon="5d")])
    assert log.due(FIRST + DAY - 1) == []
    assert [r["as_of"] for r in log.due(FIRST + DAY)] == [FIRST]
    assert [(r["horizon"], r["as_of"]) for r in log.due(FIRST + 7 * DAY)] == [
        ("1d", FIRST), ("1d", FIRST + DAY), ("5d", FIRST)]
    other = log_at(tmp_path, ("csv", "XAUUSD"))
    assert other.due(FAR) == []
    first = log.due(FAR)[0]
    assert settle(other, first, 3000.0) is False and other.give_up(first["id"], "no_candles", FAR) is False
    monkeypatch.setattr(vl, "DUE_ROWS", 2)
    assert len(log.due(FAR)) == 2


def test_the_due_rows_of_one_series_are_not_hidden_behind_those_of_another(tmp_path, monkeypatch):
    """Rows of an earlier text are never settled under a new one: as the oldest they would fill the list for good."""
    monkeypatch.setattr(vl, "DUE_ROWS", 2)
    log = log_at(tmp_path)
    log.record([row(FIRST + k * DAY, prereg="b" * 64) for k in range(3)])
    log.record([row(FIRST + 3 * DAY, version=3), row(FIRST + 4 * DAY), row(FIRST + 5 * DAY)])
    assert {r["prereg_sha256"] for r in log.due(FAR)} == {"b" * 64}
    assert [r["as_of"] for r in log.due(FAR, (2, KEY))] == [FIRST + 4 * DAY, FIRST + 5 * DAY]
    assert [r["as_of"] for r in log.due(FAR, (3, KEY))] == [FIRST + 3 * DAY]
    assert len(log.due(FAR, (2, "b" * 64))) == 2 and log.due(FAR, (3, "b" * 64)) == []


@pytest.mark.parametrize("horizon", ["1d", "5d"])
def test_the_core_modules_own_verdict_is_accepted(tmp_path, horizon):
    as_of = vd.next_origin(horizon, FIRST - 1)
    end = vd.end_time(as_of, vd.HORIZONS[horizon])
    frame = drop_closed(walk_frame((end - as_of) / DAY + 0.25, start=as_of - 8 * 900, seed=5, vol=0.0004))
    frame = frame[frame["time"] < end].reset_index(drop=True)
    anchor = float(frame.loc[frame["time"] == as_of - 900, "close"].iloc[0])
    prices = {key: anchor * f for key, f in zip(vd.PRICE_KEYS, (0.97, 0.99, 1.0, 1.01, 1.03))}
    log = log_at(tmp_path)
    log.record([row(as_of, horizon=horizon, lookback=lb, end_time=end, anchor=anchor, **prices) for lb in vd.LOOKBACK_DAYS])
    whole, holed = log.due(end)
    edges = {key: whole[key] for key in vd.EDGE_KEYS}
    assert edges == {key: prices[key] for key in vd.EDGE_KEYS}  # nothing is lost on the way to the disk
    # One candle missing on the way: the path is incomplete, the close still counts.
    for due, part, complete in ((whole, frame, True), (holed, frame.drop(index=[20]), False)):
        verdict = vd.settle(v1.prepare(part, until=end), as_of=as_of, end=end, edges=edges, verified_until=end)
        assert verdict["status"] == "scored" and verdict["path_complete"] is complete
        assert log.settle(due["id"], verdict, end) is True
        counts = log.summary(2, KEY)[horizon][due["lookback"]]
        assert (counts["n"], counts["n_path"], counts["inside68"]) == (1, int(complete), int(verdict["inside68"]))


# --- counting ------------------------------------------------------------------------------------------------------


def test_another_feed_key_or_version_is_never_counted_together(tmp_path):
    log = log_at(tmp_path)
    log.record([row(FIRST), row(FIRST, version=3), row(FIRST, prereg="b" * 64), row(FIRST + DAY)])
    other = log_at(tmp_path, ("csv", "XAUUSD"))
    other.record([row(FIRST), row(FIRST + 2 * DAY)])
    other_frame = vl.ForecastLog(tmp_path / NAME, FEED, "M5")
    other_frame.record([row(FIRST)])
    for item in log.due(FAR):
        settle(log, item, 3000.0)
    counts = log.summary(2, KEY)["1d"]["all"]
    assert (counts["rows"], counts["n"], counts["other_versions"], counts["other_prereg"]) == (2, 2, 1, 1)
    assert [log.summary(2, "b" * 64)["1d"]["all"][k] for k in ("rows", "other_versions", "other_prereg")] == [1, 1, 2]
    assert [log.summary(3, KEY)["1d"]["all"][k] for k in ("rows", "other_versions", "other_prereg")] == [1, 3, 0]
    assert [other.summary(2, KEY)["1d"]["all"][k] for k in ("rows", "n", "pending")] == [2, 0, 2]
    assert other_frame.summary(2, KEY)["1d"]["all"]["rows"] == 1
    unfrozen = log.summary(2, None)["1d"]["all"]
    assert (unfrozen["rows"], unfrozen["other_versions"], unfrozen["other_prereg"]) == (0, 1, 3)


def test_horizons_and_lookbacks_are_counted_apart(tmp_path):
    log = log_at(tmp_path)
    log.record([row(FIRST), row(FIRST, lookback="10y"), row(FIRST + DAY, lookback="10y"), row(FIRST, horizon="5d")])
    summary = log.summary(2, KEY)
    assert {(h, lb): c["rows"] for h, models in summary.items() for lb, c in models.items()} == {
        ("1d", "all"): 1, ("1d", "10y"): 2, ("5d", "all"): 1, ("5d", "10y"): 0}


def test_the_counts_by_year_and_the_path_are_the_core_modules(tmp_path):
    log = log_at(tmp_path)
    december, january = utc(2027, 12, 30, 4), utc(2028, 1, 3, 4)
    log.record([row(t) for t in (december, december + DAY, january, january + DAY, january + 2 * DAY, january + 3 * DAY)])
    due = log.due(FAR)
    settle(log, due[0], 3000.0, high=3060.0)  # closed inside 68, left it on the way
    settle(log, due[1], 3200.0)
    settle(log, due[2], 3080.0)
    settle(log, due[3], 3040.0, complete=False)
    log.give_up(due[4]["id"], "no_candles", FAR)
    counts = log.summary(2, KEY)["1d"]["all"]
    assert counts["by_year"] == {"2027": {"n": 2, "inside68": 1, "inside95": 1}, "2028": {"n": 2, "inside68": 1, "inside95": 2}}
    assert (counts["rows"], counts["n"], counts["pending"], counts["unscorable"]) == (6, 4, 1, 1)
    assert (counts["inside68"], counts["inside95"]) == (2, 3)
    assert (counts["n_path"], counts["stayed68"], counts["stayed95"]) == (3, 0, 2)
    assert (counts["since"], counts["last"], counts["block"], counts["blocks"]) == (december, january + DAY, "week", 2)
    assert counts["interval68"] is None and counts["verdict68"] is None and counts["gate_met"] is False
    assert set(counts) == {
        "rows", "n", "inside68", "inside95", "pending", "unscorable", "n_path", "stayed68", "stayed95", "since", "last",
        "block", "blocks", "by_year", "interval68", "interval95", "verdict68", "verdict95", "gate_met", "evaluation",
        "other_versions", "other_prereg"}  # fmt: skip


# --- the one frozen evaluation ----------------------------------------------------------------------------------------


def test_an_evaluation_is_frozen_once_at_the_gate(tmp_path):
    log = log_at(tmp_path)
    fill(log, 299, step=7 * DAY)
    assert log.freeze(2, KEY, FAR) == 0
    later = [row(FIRST + (400 + k) * 7 * DAY) for k in range(3)]
    log.record(later)
    waiting = log.due(FAR)
    settle(log, waiting[0], 3000.0)
    log.give_up(waiting[1]["id"], "no_candles", FAR)
    at = FAR + 60
    assert log.freeze(2, "b" * 64, at) == 0 and log.freeze(3, KEY, at) == 0  # another key, another version: no rows
    assert log.freeze(2, KEY, at) == 1
    assert log.freeze(2, KEY, at + 1) == 0
    counts = log.summary(2, KEY)["1d"]["all"]
    evaluation = counts["evaluation"]
    assert set(evaluation) == {
        "evaluated_at", "last_as_of", "n", "weeks", "inside68", "inside95", "pending", "unscorable", "interval68",
        "interval95", "verdict68", "verdict95", "by_year"}  # fmt: skip
    assert (evaluation["evaluated_at"], evaluation["last_as_of"]) == (at, later[0]["as_of"])
    assert (evaluation["n"], evaluation["weeks"], evaluation["pending"], evaluation["unscorable"]) == (300, 300, 1, 1)
    assert (evaluation["inside68"], evaluation["inside95"]) == (225, 225)
    db = raw(tmp_path)
    db.row_factory = sqlite3.Row
    whole = vd.tally([dict(r) for r in db.execute("SELECT * FROM forecasts")], block="week")
    db.close()
    for key in ("interval68", "interval95", "by_year"):
        assert evaluation[key] == whole[key]
    assert sum(year["n"] for year in evaluation["by_year"].values()) == 300
    assert evaluation["interval68"][0] > vd.NOMINAL["68"] and evaluation["interval95"][1] < vd.NOMINAL["95"]
    assert (evaluation["verdict68"], evaluation["verdict95"]) == ("wide", "narrow")  # 75% inside both bands
    assert log.summary(2, "b" * 64)["1d"]["all"]["evaluation"] is None
    assert log.summary(2, KEY)["1d"]["10y"]["evaluation"] is None
    # later rows change the running counts, never the frozen evaluation
    settle(log, waiting[2], 3200.0, at=at + 5)
    after = log.summary(2, KEY)["1d"]["all"]
    assert after["n"] == 301 and after["evaluation"] == evaluation and log.freeze(2, KEY, at + 6) == 0


def test_the_running_counts_carry_no_interval_before_or_after_the_gate(tmp_path):
    """The pre-registration, section 6: before the one evaluation counts only. An interval that is read again and again
    is a verdict read again and again."""
    log = log_at(tmp_path)
    fill(log, 299, step=7 * DAY)  # 299 weeks: many times what an interval needs
    for expected in (None, 300):
        counts = log.summary(2, KEY)["1d"]["all"]
        assert [counts[name] for name in ("interval68", "interval95", "verdict68", "verdict95")] == [None] * 4
        assert (None if counts["evaluation"] is None else counts["evaluation"]["n"]) == expected
        log.record([row(FIRST + 299 * 7 * DAY)])
        for due in log.due(FAR):
            settle(log, due, 3000.0)
        log.freeze(2, KEY, FAR)


def test_the_gate_needs_its_weeks_too_and_five_days_has_its_own(tmp_path):
    log = log_at(tmp_path)
    fill(log, 300)  # 300 rows on 300 calendar days: 43 weeks
    assert log.freeze(2, KEY, FAR) == 0
    fill(log, 150, horizon="5d", lookback="10y", step=7 * DAY)
    assert log.freeze(2, KEY, FAR) == 1
    summary = log.summary(2, KEY)
    assert summary["1d"]["all"]["blocks"] == 43 and summary["1d"]["all"]["evaluation"] is None
    assert summary["5d"]["10y"]["gate_met"] is True and summary["5d"]["10y"]["evaluation"]["n"] == 150


def test_the_evaluation_holds_every_row_scored_at_that_moment(tmp_path):
    """A row settled, or an evaluation frozen, by another connection after the first look is not missed."""
    log, other = log_at(tmp_path), log_at(tmp_path)
    fill(log, 150, horizon="5d", step=7 * DAY)
    log.record([row(FIRST + 150 * 7 * DAY, horizon="5d")])
    look = log.summary

    def look_then_settle(version, prereg):
        found = look(version, prereg)
        settle(other, other.due(FAR)[0], 3000.0)
        return found

    log.summary = look_then_settle
    assert log.freeze(2, KEY, FAR) == 1
    assert other.summary(2, KEY)["5d"]["all"]["evaluation"]["n"] == 151

    def look_then_freeze(version, prereg):
        found = look(version, prereg)
        assert other.freeze(version, prereg, FAR + 1) == 1
        return found

    fill(other, 150, horizon="5d", lookback="10y", step=7 * DAY)
    log.summary = look_then_freeze
    assert log.freeze(2, KEY, FAR + 2) == 0
    assert other.summary(2, KEY)["5d"]["10y"]["evaluation"]["evaluated_at"] == FAR + 1


# --- several writers, a locked, a damaged and a foreign file --------------------------------------------------------

WORKER = """
import sys, time
from pathlib import Path
from backend.app import volcone_daily_log as vl
from backend.tests import test_volcone_daily_log as t
folder, name = Path(sys.argv[1]), sys.argv[2]
log = t.log_at(folder)
rows = [t.row(t.FIRST + k * 7 * t.DAY, horizon="5d") for k in range(150)]
(folder / (name + ".ready")).touch()
while not (folder / "go").exists():
    time.sleep(0.005)
written = sum(log.record(rows[k : k + 10]) for k in range(0, 150, 10))
settled = 0
while due := log.due(t.FAR):
    settled += sum(t.settle(log, item, 3000.0) for item in due)
print(written, settled, log.freeze(2, t.KEY, t.FAR))
log.close()
"""


def test_two_processes_write_settle_and_freeze_each_thing_once(tmp_path):
    names = ("one", "two")
    running = [
        subprocess.Popen([sys.executable, "-c", WORKER, str(tmp_path), name], cwd=ROOT, text=True,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        for name in names
    ]  # fmt: skip
    try:
        while not all((tmp_path / f"{name}.ready").exists() for name in names):
            assert all(p.poll() is None for p in running), [p.communicate() for p in running if p.poll() is not None]
            time.sleep(0.01)
        (tmp_path / "go").touch()
        ended = [p.communicate(timeout=120) for p in running]
    finally:
        for p in running:
            p.kill()
    assert [p.returncode for p in running] == [0, 0], ended
    counts = [tuple(int(x) for x in out.split()) for out, _ in ended]
    assert tuple(map(sum, zip(*counts))) == (150, 150, 1), counts
    series = log_at(tmp_path).summary(2, KEY)["5d"]["all"]
    assert (series["rows"], series["n"], series["evaluation"]["n"]) == (150, 150, 150)


def test_a_log_made_by_another_process_while_this_one_looks_at_it_is_not_called_foreign(tmp_path, monkeypatch):
    """The mark, the version and the tables are read as one: tables made between two of the reads would look like
    another program's file (seen once in the test above)."""
    seen = []

    class Between(sqlite3.Connection):
        def execute(self, sql, *args):
            found = super().execute(sql, *args)
            if sql == "PRAGMA application_id" and not seen:
                seen.append(sql)
                value = found.fetchone()[0]
                other = sqlite3.connect(tmp_path / NAME, isolation_level=None, timeout=0.0)
                try:
                    other.executescript(vl.SCHEMA)
                except sqlite3.OperationalError as error:
                    seen.append(str(error))  # it has to wait for this reader
                other.close()
                return super().execute(f"SELECT {value}")
            return found

    real = sqlite3.connect
    monkeypatch.setattr(vl.sqlite3, "connect", lambda *args, **more: real(*args, **{"factory": Between, **more}))
    log = log_at(tmp_path)
    assert log.record([row(FIRST)]) == 1
    assert seen == ["PRAGMA application_id", "database is locked"]


def test_threads_share_one_log(tmp_path):
    log = log_at(tmp_path)
    rows = [row(FIRST + k * DAY) for k in range(40)]
    written, errors = [], []

    def work() -> None:
        try:
            written.append(sum(log.record([item]) for item in rows))
            log.summary(2, KEY)
        except Exception as error:  # noqa: BLE001 - shown by the assert below
            errors.append(error)

    threads = [threading.Thread(target=work) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == [] and sum(written) == 40 and log.summary(2, KEY)["1d"]["all"]["rows"] == 40


def test_a_locked_file_is_an_error_and_nothing_is_lost(tmp_path, monkeypatch):
    monkeypatch.setattr(vl, "BUSY_SECONDS", 0.05)
    log = log_at(tmp_path)
    log.record([row(FIRST)])
    (due,) = log.due(FAR)
    holder = raw(tmp_path)
    holder.execute("BEGIN IMMEDIATE")  # another writer: reading goes on
    assert len(log.due(FAR)) == 1
    for write in (
        lambda: log.record([row(FIRST + DAY)]),
        lambda: settle(log, due, 3000.0),
        lambda: log.give_up(due["id"], "no_candles", FAR),
    ):
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            write()
    holder.execute("ROLLBACK")
    holder.execute("BEGIN EXCLUSIVE")  # nobody else may even read
    fresh = log_at(tmp_path)
    for read in (lambda: log.due(FAR), lambda: log.summary(2, KEY), lambda: log.freeze(2, KEY, FAR), lambda: fresh.due(FAR)):
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            read()
    holder.execute("ROLLBACK")
    holder.close()
    assert log.record([row(FIRST + DAY)]) == 1 and settle(log, due, 3000.0) is True and len(fresh.due(FAR)) == 1


def test_a_write_takes_the_files_lock_before_it_reads(tmp_path):
    """Two writers that both read first would each wait for the other to finish."""
    log = log_at(tmp_path)
    log.record([row(FIRST)])
    other = sqlite3.connect(tmp_path / NAME, isolation_level=None, timeout=0.0)
    with log._transaction():
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            other.execute("BEGIN IMMEDIATE")
    other.execute("BEGIN IMMEDIATE")  # and leaves it again
    other.close()


def test_every_call_waits_for_the_one_under_way(tmp_path):
    """One connection for all threads: a close or a read in the middle of another thread's write would break it."""
    log = log_at(tmp_path)
    log.record([row(FIRST)])
    calls = {"close": log.close, "due": lambda: log.due(FAR), "summary": lambda: log.summary(2, KEY),
             "record": lambda: log.record([row(FIRST + DAY)]), "give_up": lambda: log.give_up(1, "no_candles", FAR)}
    ended: list[str] = []
    threads = [threading.Thread(target=lambda n=name, c=call: (c(), ended.append(n)), daemon=True) for name, call in calls.items()]
    with log._lock:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(0.05)
        assert ended == []
    for thread in threads:
        thread.join(30)
    assert sorted(ended) == sorted(calls)
    log.close()


def shares_reading_only(path: Path):
    """A handle as many Windows tools open a file: others may read it meanwhile, nobody may write. Call it to let go."""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                   wintypes.DWORD, wintypes.HANDLE]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateFileW(str(path), 0x80000000, 1, None, 3, 0x80, None)
    assert handle != wintypes.HANDLE(-1).value, ctypes.get_last_error()
    return lambda: kernel.CloseHandle(handle)


@pytest.mark.parametrize("how", ["simulated", pytest.param("a real handle", marks=pytest.mark.skipif(
    sys.platform != "win32", reason="only Windows refuses to write a file another program reads"))])
def test_a_file_that_could_only_be_opened_for_reading_is_opened_anew_for_the_next_write(tmp_path, monkeypatch, how):
    """SQLite says nothing when it can open a file for reading only: kept, that connection would refuse every row until
    the server is started again."""
    first = log_at(tmp_path)
    first.record([row(FIRST)])
    first.close()
    log = log_at(tmp_path)
    (due,) = log.due(FAR)
    with monkeypatch.context() as patch:
        if how == "simulated":
            real = vl.ForecastLog._open
            patch.setattr(vl.ForecastLog, "_open", lambda self, mode: real(self, "ro"))
            let_go = None
        else:
            let_go = shares_reading_only(tmp_path / NAME)
        try:
            for write in (lambda: log.record([row(FIRST + DAY)]), lambda: settle(log, due, 3000.0)):
                with pytest.raises(sqlite3.OperationalError, match="readonly"):
                    write()
                assert len(log.due(FAR)) == 1  # reading goes on
        finally:
            if let_go is not None:
                let_go()
    assert log.record([row(FIRST + DAY)]) == 1 and settle(log, due, 3000.0) is True
    log.close()


def all_calls(log: vl.ForecastLog):
    return (
        lambda: log.due(FAR), lambda: log.summary(2, KEY), lambda: log.freeze(2, KEY, FAR), lambda: log.record([row(FIRST)]),
        lambda: settle(log, {"id": 1, "end_time": FIRST + DAY}, 3000.0), lambda: log.give_up(1, "no_candles", FAR),
    )  # fmt: skip


def test_a_damaged_file_is_an_error_never_overwritten_and_never_held_open(tmp_path):
    path = tmp_path / NAME
    path.write_bytes(b"this is not a database, but it is somebody's file. " * 100)
    before = digest(path)
    log = log_at(tmp_path)
    for call in all_calls(log):
        with pytest.raises(sqlite3.DatabaseError):
            call()
    assert digest(path) == before
    path.unlink()  # Windows refuses this while a connection is open
    assert log.record([row(FIRST)]) == 1


def test_a_file_damaged_inside_is_an_error_not_a_shorter_log(tmp_path):
    log = log_at(tmp_path)
    log.record([row(FIRST + k * DAY) for k in range(100)])
    log.close()
    path = tmp_path / NAME
    body = bytearray(path.read_bytes())
    middle = len(body) // 4096 // 2 * 4096
    body[middle:] = b"\xa5" * (len(body) - middle)
    path.write_bytes(bytes(body))
    before = digest(path)
    for read in (lambda: log.due(FAR), lambda: log.summary(2, KEY), lambda: log.freeze(2, KEY, FAR)):
        with pytest.raises(sqlite3.DatabaseError):
            read()
    log.close()
    assert digest(path) == before


def test_a_write_cut_off_by_a_crash_is_undone_by_the_first_reader(tmp_path):
    log = log_at(tmp_path)
    log.record([row(FIRST)])
    log.close()
    db = raw(tmp_path)
    db.execute("PRAGMA cache_size = 1")  # so that half of the transaction is on the disk already
    db.execute("BEGIN IMMEDIATE")
    for k in range(1, 300):
        raw_insert(db, "forecasts", raw_row(FIRST + k * DAY))
    crashed = tmp_path / "crashed"
    crashed.mkdir()
    for name in (NAME, NAME + "-journal"):
        shutil.copyfile(tmp_path / name, crashed / name)
    db.execute("ROLLBACK")
    db.close()
    after = log_at(crashed)
    assert [r["as_of"] for r in after.due(FAR)] == [FIRST]
    assert after.record([row(FIRST + DAY)]) == 1
    after.close()
    assert [p.name for p in crashed.iterdir()] == [NAME]


def test_a_newer_schema_is_refused_unchanged(tmp_path):
    log = log_at(tmp_path)
    log.record([row(FIRST)])
    log.close()
    db = raw(tmp_path)
    db.execute(f"PRAGMA user_version = {vl.SCHEMA_VERSION + 1}")
    db.close()
    before = digest(tmp_path / NAME)
    for call in all_calls(log):
        with pytest.raises(RuntimeError, match="newer"):
            call()
    assert digest(tmp_path / NAME) == before


def test_version_1s_file_is_never_opened_for_this_log_and_never_touched(tmp_path):
    old = old_log.ForecastLog(tmp_path / "cone_forecasts.db", FEED)
    old.record([old_row(FIRST)])
    old.close()
    before = digest(tmp_path / "cone_forecasts.db")
    log = log_at(tmp_path)  # its own file beside version 1's
    fill(log, 150, horizon="5d", step=7 * DAY)
    assert log.freeze(2, KEY, FAR) == 1
    log.close()
    assert digest(tmp_path / "cone_forecasts.db") == before
    wrong = vl.ForecastLog(tmp_path / "cone_forecasts.db", FEED)  # a mixed-up path: same table names, same schema number
    for call in all_calls(wrong):
        with pytest.raises(RuntimeError, match="not the forward log"):
            call()
    assert digest(tmp_path / "cone_forecasts.db") == before
    assert old.summary(1, "a" * 64)["4h"]["3m"]["open"]["rows"] == 1
    assert sorted(p.name for p in tmp_path.iterdir()) == ["cone_forecasts.db", NAME]
