"""backend/app/volcone_store.py: the durable M15 candle store of the volatility cone (spec section 7).

Every file is in tmp_path.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd

from backend.app import volcone_store as vs
from backend.tests.test_volcone import START, candles_from_closes, drop_closed, utc, walk_frame

FEED = ("binance", "XAUUSDT")
DAY = 86400
CHUNK = vs.CHUNK_SLOTS * 900


def store_at(tmp_path: Path, feed=FEED) -> vs.CandleStore:
    return vs.CandleStore(tmp_path / "volcone_candles.db", feed)


def with_forming(frame: pd.DataFrame) -> pd.DataFrame:
    out = frame.copy()
    out.loc[out.index[-1], "closed"] = False
    return out


def test_the_constructor_and_reading_never_create_the_file(tmp_path):
    store = store_at(tmp_path)
    assert store.run(START) is None
    assert store.next_fill(START + 10 * DAY, [(START, START + DAY)]) is None
    assert store.status(START)["state"] == "idle" and store.status(START)["calls_today"] == 0
    assert store.ranges() == [] and store.newest() is None and store.conflicts() == 0
    store.close()
    assert not (tmp_path / "volcone_candles.db").exists()
    assert list(tmp_path.iterdir()) == []


def test_schema_version_and_named_columns(tmp_path):
    store = store_at(tmp_path)
    store.add_live(walk_frame(1), START + DAY)
    store.close()
    db = sqlite3.connect(tmp_path / "volcone_candles.db")
    assert db.execute("PRAGMA user_version").fetchone()[0] == vs.SCHEMA_VERSION == 1
    columns = {name: [r[1] for r in db.execute(f"PRAGMA table_info({name})")]
               for name in ("candles", "verified", "fetches", "meta")}
    db.close()
    assert columns["candles"] == ["source", "source_symbol", "timeframe", "time", "open", "high", "low", "close",
                                  "volume", "stored_at", "origin"]
    assert columns["verified"] == ["source", "source_symbol", "timeframe", "start", "stop"]
    assert columns["fetches"] == ["id", "source", "source_symbol", "timeframe", "asked_at", "day", "start", "stop",
                                  "rows", "error", "wait_until"]
    assert columns["meta"] == ["source", "source_symbol", "timeframe", "key", "value"]
    source = Path(vs.__file__).read_text(encoding="utf-8")
    inserts = re.findall(r"INSERT INTO (\w+) ?(\(?)", source)
    assert inserts and all(paren == "(" for _, paren in inserts)  # every INSERT names its columns
    assert "INSERT OR" not in source and "UPDATE candles" not in source


def test_only_closed_candles_are_stored(tmp_path):
    store = store_at(tmp_path)
    frame = walk_frame(1)
    store.add_live(with_forming(frame), START + DAY)
    newest = int(frame["time"].iloc[-1])
    assert store.newest() == newest - 900
    assert store.ranges() == [(START, newest)]
    store.add_history(with_forming(walk_frame(1, start=START - DAY)), (START - DAY, START), START + DAY)
    stored, start, stop = store.run(START - 3600)
    assert int(stored["time"].min()) == START - DAY and START - 900 not in set(stored["time"])  # the forming one
    assert stored["closed"].all()


def test_a_stored_candle_is_never_overwritten(tmp_path):
    store = store_at(tmp_path)
    frame = walk_frame(1)
    store.add_live(frame, START + DAY)
    changed = frame.copy()
    changed[["open", "high", "low", "close"]] *= 1.01
    assert store.add_history(changed, (START, START + DAY), START + DAY + 10) == 0
    stored = store.run(START)[0]
    assert np.array_equal(stored["close"].to_numpy(), frame["close"].to_numpy())
    assert store.conflicts() == len(frame)
    store.close()
    db = sqlite3.connect(tmp_path / "volcone_candles.db")
    assert {r[0] for r in db.execute("SELECT origin FROM candles")} == {"live"}
    db.close()


def test_feeds_are_kept_apart_in_one_file(tmp_path):
    binance = store_at(tmp_path)
    other = store_at(tmp_path, ("csv", "XAUUSD"))
    binance.add_live(walk_frame(1), START + DAY)
    assert other.run(START) is None and other.newest() is None and other.ranges() == []
    assert other.next_fill(START + DAY) is None  # an empty store of its own
    other.add_live(walk_frame(1, start=START + 5 * DAY, price=2000.0), START + 6 * DAY)
    assert binance.run(START + 5 * DAY) is None
    assert float(other.run(START + 5 * DAY)[0]["close"].iloc[0]) < 2500 < float(binance.run(START)[0]["close"].iloc[0])
    binance.note_call(START + DAY, (START - CHUNK, START), 0, None)
    assert other.status(START + DAY)["calls_today"] == 0 and binance.status(START + DAY)["calls_today"] == 1


def test_live_runs_are_verified_and_cross_only_calendar_closed_gaps(tmp_path):
    gapped = drop_closed(walk_frame(10, start=utc(2025, 3, 3), seed=2))  # weekends and daily breaks missing
    store = store_at(tmp_path)
    store.add_live(gapped, utc(2025, 3, 13))
    assert store.ranges() == [(int(gapped["time"].iloc[0]), int(gapped["time"].iloc[-1]) + 900)]
    holed = walk_frame(2, start=utc(2025, 3, 4), seed=3)
    holed = holed.drop(index=[40, 41]).reset_index(drop=True)  # Tuesday 10:00 and 10:15 UTC: open market
    other = store_at(tmp_path, ("csv", "XAUUSD"))
    other.add_live(holed, utc(2025, 3, 6))
    hole = utc(2025, 3, 4, 10)
    assert other.ranges() == [(utc(2025, 3, 4), hole), (hole + 1800, utc(2025, 3, 6))]
    # later frames continue the run from the last candle taken
    more = walk_frame(3, start=utc(2025, 3, 4), seed=3).drop(index=[40, 41]).reset_index(drop=True)
    assert other.add_live(more, utc(2025, 3, 7)) == 96
    assert other.ranges() == [(utc(2025, 3, 4), hole), (hole + 1800, utc(2025, 3, 7))]


def test_a_history_answer_verifies_what_was_asked_up_to_the_newest_candle(tmp_path):
    store = store_at(tmp_path)
    live = walk_frame(1, start=START + 20 * DAY)
    store.add_live(live, START + 21 * DAY)
    asked = (START + 5 * DAY, START + 19 * DAY)
    answer = walk_frame(14, start=START + 5 * DAY, seed=4)
    answer = answer.drop(index=[100, 101]).reset_index(drop=True)  # the source has no candle there: definitive
    assert store.add_history(answer, asked, START + 21 * DAY) == len(answer)
    assert store.ranges() == [asked, (START + 20 * DAY, START + 21 * DAY)]
    # an answer reaching past the newest stored candle verifies only up to it
    newer = (START + 21 * DAY - 3600, START + 22 * DAY)
    store.add_history(walk_frame(1 / 24, start=newer[0], seed=5), newer, START + 22 * DAY)
    assert store.ranges()[-1] == (START + 20 * DAY, START + 21 * DAY)
    run, start, stop = store.run(START + 6 * DAY)
    assert (start, stop) == asked and len(run) == len(answer)


def test_an_empty_tail_answer_verifies_nothing(tmp_path):
    store = store_at(tmp_path)
    store.add_live(walk_frame(1), START + DAY)
    before = store.ranges()
    store.add_history(walk_frame(1)[:0], (START + 2 * DAY, START + 3 * DAY), START + 3 * DAY)
    assert store.ranges() == before
    assert store.run(START + 2 * DAY) is None


def test_next_fill_serves_due_rows_first_then_inner_gaps_then_older_chunks(tmp_path):
    store = store_at(tmp_path)
    now = START + 40 * DAY
    d = lambda days: START + int(days * DAY)  # noqa: E731
    store.add_live(walk_frame(2, start=d(38)), now)
    store.add_history(walk_frame(1, start=d(20)), (d(20), d(21)), now)
    store.add_history(walk_frame(1, start=d(10)), (d(10), d(11)), now)
    assert store.ranges() == [(d(10), d(11)), (d(20), d(21)), (d(38), d(40))]
    # due rows first: the newest unverified part of a need range (whole when shorter than a chunk)
    assert store.next_fill(now, [(d(5), d(6)), (d(22), d(23) + 3600)]) == (d(22), d(23) + 3600)
    assert store.next_fill(now, [(d(20) + 3600, d(21) + 900)]) == (d(21), d(21) + 900)
    assert store.next_fill(now, [(d(2), d(22))]) == (d(21), d(22))  # the newest part between the ranges
    assert store.next_fill(now, [(d(21), d(37))]) == (d(37) - CHUNK, d(37))  # 16 days: the newer 14
    # a need range already verified, or beyond the newest stored candle (the live feed's own job), asks nothing
    assert store.next_fill(now, [(d(20), d(21)), (d(40) - 900, d(40) + 3600)]) == (d(38) - CHUNK, d(38))
    # then the newest inner gap, cut to one chunk from its newer end
    assert store.next_fill(now) == (d(38) - CHUNK, d(38))
    store.add_history(walk_frame(14, start=d(24)), (d(24), d(38)), now)
    assert store.next_fill(now) == (d(21), d(24))
    store.add_history(walk_frame(3, start=d(21)), (d(21), d(24)), now)
    assert store.next_fill(now) == (d(11), d(20))
    store.add_history(walk_frame(9, start=d(11)), (d(11), d(20)), now)
    assert store.ranges() == [(d(10), d(40))]
    # then the chunk before the oldest verified start
    assert store.next_fill(now) == (d(10) - CHUNK, d(10))
    # never older than TARGET_DAYS before now
    assert store.next_fill(d(10) + vs.TARGET_DAYS * DAY + 1) is None


def test_the_fill_resumes_after_a_restart(tmp_path):
    store = store_at(tmp_path)
    now = START + 60 * DAY
    store.add_live(walk_frame(1, start=START + 59 * DAY), now)
    asked = store.next_fill(now)
    assert asked == (START + 59 * DAY - CHUNK, START + 59 * DAY)
    store.add_history(walk_frame(14, start=asked[0]), asked, now)
    store.note_call(now, asked, 1344, None)
    store.close()
    again = store_at(tmp_path)
    assert again.next_fill(now + 1) is None  # CALL_SPACING after the last call, kept in the file
    assert again.next_fill(now + 3) == (asked[0] - CHUNK, asked[0])
    assert again.status(now + 3)["state"] == "filling"


def test_the_daily_cap_is_kept_across_restarts_and_resets_next_utc_day(tmp_path):
    store = store_at(tmp_path)
    day_start = START + 100 * DAY
    store.add_live(walk_frame(1, start=day_start - DAY), day_start)
    for k in range(vs.MAX_CALLS_PER_DAY):
        store.note_call(day_start + 10 * k, (0, 900), 0, None)
    later = day_start + 10 * vs.MAX_CALLS_PER_DAY + 60
    assert store.next_fill(later) is None
    store.close()
    again = store_at(tmp_path)
    assert again.next_fill(later) is None
    assert again.status(later)["state"] == "capped" and again.status(later)["calls_today"] == 120
    assert again.next_fill(day_start + DAY) is not None  # a new UTC day
    assert again.status(day_start + DAY)["calls_today"] == 0


def test_a_wait_after_a_refusal_outlives_a_restart(tmp_path):
    store = store_at(tmp_path)
    now = START + 50 * DAY
    store.add_live(walk_frame(1, start=now - DAY), now)
    asked = store.next_fill(now)
    store.note_call(now, asked, None, "refused", wait_until=now + 900)
    store.close()
    again = store_at(tmp_path)
    assert again.next_fill(now + 899) is None
    status = again.status(now + 899)
    assert status["state"] == "paused" and status["wait_until"] == now + 900
    assert again.next_fill(now + 900) == asked
    again.note_call(now + 900, asked, None, "failed", wait_until=now + 960)
    assert again.next_fill(now + 959) is None and again.next_fill(now + 960) == asked


def test_an_empty_older_chunk_marks_the_source_exhausted(tmp_path):
    store = store_at(tmp_path)
    now = START + 30 * DAY
    store.add_live(walk_frame(2, start=START), now)  # the source's first candle is START
    asked = store.next_fill(now)
    assert asked == (START - CHUNK, START)
    store.add_history(walk_frame(1)[:0], asked, now)
    assert store.ranges()[0][0] == START - CHUNK
    assert store.next_fill(now + 10) is None
    assert store.status(now + 10)["exhausted"] is True and store.status(now + 10)["state"] == "idle"
    recheck = now + vs.EXHAUSTED_RECHECK
    assert store.next_fill(recheck) == (START - 2 * CHUNK, START - CHUNK)
    assert store.status(recheck)["exhausted"] is False
    # a short answer near the start of the source's history marks nothing
    other = store_at(tmp_path, ("csv", "XAUUSD"))
    other.add_live(walk_frame(2, start=START), now)
    other.add_history(walk_frame(1)[:0], (START - 3600, START), now)
    assert other.status(now)["exhausted"] is False


def test_run_returns_only_the_verified_range_that_holds_the_time(tmp_path):
    store = store_at(tmp_path)
    now = START + 30 * DAY
    store.add_live(walk_frame(1, start=START + 20 * DAY), now)
    store.add_history(walk_frame(1, start=START + 10 * DAY), (START + 10 * DAY, START + 11 * DAY), now)
    run, start, stop = store.run(START + 20 * DAY + 3600)
    assert (start, stop) == (START + 20 * DAY, START + 21 * DAY)
    assert int(run["time"].min()) == START + 20 * DAY and len(run) == 96
    assert list(run.columns) == ["time", "open", "high", "low", "close", "volume", "closed"]
    assert store.run(START + 15 * DAY) is None
    assert store.run(START + 21 * DAY) is None  # stop is not inside
    part, start, stop = store.run(START + 10 * DAY, since=START + 10 * DAY + 3600, before=START + 10 * DAY + 7200)
    assert (start, stop) == (START + 10 * DAY, START + 11 * DAY) and list(part["time"]) == [
        START + 10 * DAY + 3600 + 900 * k for k in range(4)]
    assert candles_from_closes  # the shared helpers are importable
