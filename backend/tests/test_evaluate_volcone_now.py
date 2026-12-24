"""backend/scripts/evaluate_volcone_now.py: the registered back-test of the cone's model version 3.

Every price here is invented and every file lies in a temporary folder: the owner's daily file and the server's candles
are never opened, and the real pre-registration is only copied. The copy is frozen inside the test, with an invented
file as "the registered one": one whose size changes over the years (the rule passes) and one whose size never does.
"""

from __future__ import annotations

import bisect
import datetime as dt
import hashlib
import json
import math
import os
import re
import shutil
import sys
from pathlib import Path

import numpy as np
import pytest

from backend.app import volcone_daily_file as vf
from backend.app import volcone_now_prereg as pr
from backend.app import volcone_store
from backend.app.core import volcone_daily as vd
from backend.app.core import volcone_now as vn
from backend.scripts import evaluate_volcone_now as ev
from backend.app.volcone_store import CandleStore
from backend.scripts.evaluate_volcone import read_csv
from backend.tests.test_evaluate_volcone_daily import CRASH, CRASH_WORDS, PLAYED, altered, refused, table
from backend.tests.test_volcone_daily import CLOSED_DATES, DAY, m15, number, slow_end, slow_percentile, slow_settle
from backend.tests.test_volcone_daily import slow_trading, utc, weekdays
from backend.tests.test_volcone_daily_file import export
from backend.tests.test_volcone_now import slow_size

NAME = "2026-12-24-volcone-v3-now"
REAL = Path(__file__).resolve().parents[2] / "docs" / "prereg"
FROZEN = "2026-10-01 10:00:00 UTC"
FROZEN_AT = utc(2026, 10, 1, 10)
NOW = utc(2026, 10, 12, 9)
FIRST_ROW, LAST_ROW = dt.date(1974, 12, 31), dt.date(2026, 9, 30)
FEED = ("binance", "XAUUSDT")
# Candles that never came: one origin's anchor, one in the middle of a day, and the whole hour up to 04:00 UTC of four
# trading days, after which no origin before the freeze has a size (more than 3 of 75 days are missing).
ANCHOR_HOLE, PATH_HOLE = utc(2026, 5, 13, 3, 45), utc(2026, 6, 10, 12)
LOST_DAYS = [utc(2026, 9, day, 4) for day in (14, 15, 16, 17)]
HOLES = (ANCHOR_HOLE, PATH_HOLE, *(t - 900 * k for t in LOST_DAYS for k in (1, 2, 3, 4)))
FIRST_SIZE = utc(2026, 3, 30, 4)  # the 75th trading day from 2025-12-12 on, counted by hand below

# A process of its own that runs the script on the invented "registered" file. It notes its process id.
CHILD = """
import json, os, sys
from pathlib import Path
from backend.app import volcone_now_prereg as pr
from backend.app.core import volcone_daily as vd
from backend.app.core import volcone_now as vn
given = json.loads(sys.argv[1])
vd.REGISTERED_SHA256, vn.EXPECTED, vn.OLDER_COUNTS = given["sha256"], given["expected"], given["older"]
pr.FOLDER = Path(given["folder"])
with open(given["log"], "a") as log:
    log.write(f"{os.getpid()}\\n")
from backend.scripts import evaluate_volcone_now as ev
raise SystemExit(ev.main(sys.argv[2:]))
"""


def freeze(folder: Path, line: str) -> None:
    """The hash file as the owner writes it, for copies in a test folder only."""
    assert folder.resolve() != REAL.resolve()
    lines = [f"{hashlib.sha256((folder / n).read_bytes().replace(bytes([13, 10]), bytes([10]))).hexdigest()}  {n}"
             for n in (f"{NAME}.md", f"{NAME}.json")]
    (folder / f"{NAME}.sha256").write_text("\n".join([*lines, line, ""]), encoding="utf-8", newline="\n")


def edit_json(folder: Path, change) -> None:
    path = folder / f"{NAME}.json"
    body = json.loads(path.read_text(encoding="utf-8"))
    change(body)
    path.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8", newline="\n")


def daily_rows(changing: bool) -> dict[int, tuple[float, float, float, float]]:
    """An invented row (close, open, high, low) on weekdays to 1978 and from June 2025, else on Mondays and Thursdays;
    ``changing``: calm and stormy years by turns."""
    days = weekdays(number(LAST_ROW) - number(FIRST_ROW))
    days = days[days <= number(LAST_ROW)]
    dense = (days < number(dt.date(1979, 1, 1))) | (days >= number(dt.date(2025, 6, 2)))
    rng, level, rows = np.random.default_rng(1), 0.0, {}
    for n, day in enumerate(days[dense | np.isin((days + 3) % 7, (0, 3))].tolist()):
        size = 0.008 * (math.exp(0.9 * math.sin(n / 140)) if changing else 1)
        level = 0.999 * level + float(rng.standard_normal()) * size
        close = round(700 * math.exp(level), 2)
        rows[day] = (close,) * 4 if n % 211 == 5 else (close, close, round(close * 1.004, 2), round(close * 0.996, 2))
    del rows[number(dt.date(2026, 7, 7))]  # a trading day without a row: no pair for test T on the next one
    return rows


class Ground:
    """One invented registered file with its candles, and a frozen copy of the text that calls it registered."""

    def __init__(self, folder: Path, *, changing: bool) -> None:
        folder.mkdir()
        self.folder, self.prereg = folder, folder / "prereg"
        self.prereg.mkdir()
        self.rows = daily_rows(changing)
        self.raw = export(self.rows)
        self.file = folder / vf.FILE_NAME
        self.file.write_bytes(self.raw)
        self.sha256 = hashlib.sha256(self.raw).hexdigest()
        self.daily = vf.parse(self.raw, today=NOW // DAY).daily
        self.used = sorted(self.rows)[:-1]
        self.closes = [self.rows[day][0] for day in self.used]
        # the origins in words: 74 moves for a size, 1,000 scaled moves, a next row; version 2's 10y needs a full span
        judged = [n for n in range(1074, len(self.used) - 1) if self.used[n] <= number(dt.date(2025, 12, 31))]
        ten = [n for n in judged if self.used[0] <= self.used[n] - 3652
               and n - bisect.bisect_left(self.used, self.used[n] - 3652) >= 1000]
        self.expected = {"first_row": 1074, "origins": len(self.used) - 1 - 1074,
                         "judged": len(judged), "all": len(judged),
                         "10y": len(ten), "late": len([n for n in judged if n >= 1134])}
        older = {lookback: vd.walk(self.daily, horizon="1d", lookback=lookback) for lookback in ("all", "10y")}
        self.older = {lookback: {"n": len(rows), "inside68": sum(r["inside68"] for r in rows),
                                 "inside95": sum(r["inside95"] for r in rows)} for lookback, rows in older.items()}
        self.csv = folder / "candles.csv"
        m15(utc(2025, 12, 12), 300, drop=HOLES).to_csv(self.csv, index=False)
        self.frame = read_csv([self.csv])[0]  # as the script reads them: pandas may round the last digit

    def stand(self, patch: pytest.MonkeyPatch) -> None:
        """This file is "the registered one" from here on."""
        patch.setattr(vd, "REGISTERED_SHA256", self.sha256)
        patch.setattr(vn, "EXPECTED", self.expected)
        patch.setattr(vn, "OLDER_COUNTS", self.older)
        patch.setattr(pr, "FOLDER", self.freeze(self.prereg))

    def freeze(self, folder: Path) -> Path:
        """The real text and .json with the constants as they are now, frozen."""
        for ext in (".md", ".json"):
            shutil.copyfile(REAL / (NAME + ext), folder / (NAME + ext))
        edit_json(folder, lambda body: body.update(constants=pr.constants()))
        freeze(folder, f"frozen {FROZEN}")
        return folder

    def worker(self, log: Path) -> list[str]:
        given = {"sha256": self.sha256, "expected": self.expected, "older": self.older, "folder": str(self.prereg),
                 "log": str(log)}  # fmt: skip
        return [sys.executable, "-c", CHILD, json.dumps(given)]

    def candles(self, frame=None, frozen_at: int = FROZEN_AT, stop: int | None = None) -> ev.Candles:
        frame = self.frame if frame is None else frame
        stop = min(int(frame["time"].iloc[-1]) + 900 if stop is None else stop, frozen_at)
        return ev.Candles(*FEED, frame[frame["time"] + 900 <= stop].reset_index(drop=True), stop)

    def answer(self) -> dict:
        """What one calculation gives, worked out in this process and read back from JSON."""
        out = ev.work_out(pr.state()[0], FROZEN_AT, vf.parse(self.raw, today=NOW // DAY), self.candles())
        return json.loads(json.dumps(out, allow_nan=False))


@pytest.fixture(scope="module")
def ground(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        found = Ground(tmp_path_factory.mktemp("registered") / "changing", changing=True)
        found.stand(patch)
        yield found


@pytest.fixture(scope="module")
def answer(ground) -> dict:
    return ground.answer()


def record_of(answer: dict, now: int = NOW) -> dict:
    return json.loads(json.dumps(ev.build_record(answer, now)))


def without_feed(body: dict) -> None:
    """What ``--no-transfer`` gives."""
    body.update(candles=None, transfer=None, without_size=0, conversion=None)
    body["rows_sha256"].update(transfer="0" * 64, sizes="0" * 64)


class Place:
    """An empty data folder with the paths of one run; ``run`` gives (exit code, output)."""

    def __init__(self, folder: Path, ground: Ground, capsys) -> None:
        self.ground, self.capsys = ground, capsys
        self.data = folder / "place"
        self.data.mkdir()
        self.out, self.report = self.data / "volcone_now_record.json", self.data / "report.md"
        self.asked: list[list[str]] = []

    def run(self, *flags: str, file: Path | None = None, transfer: bool = True, now: int = NOW) -> tuple[int, str]:
        given = ["--file", str(file or self.ground.file), "--out", str(self.out), "--report", str(self.report)]
        given += ["--csv", str(self.ground.csv)] if transfer else []
        code = ev.main([*given, *flags], now=lambda: float(now))
        out = self.capsys.readouterr()
        assert out.err == ""
        return code, out.out

    def files(self) -> dict[str, bytes]:
        return {path.name: path.read_bytes() for path in self.data.iterdir()}

    def put(self, record: dict) -> dict[str, bytes]:
        self.out.write_text(json.dumps(record), encoding="utf-8")
        return self.files()

    def stored(self) -> dict:
        return json.loads(self.out.read_text(encoding="utf-8"))

    def answers(self, patch, *answers) -> None:
        """The two processes answer this (and the count of the origins, which has its own tests, is given)."""
        waiting = list(answers)

        def played(given):
            self.asked.append(list(given))
            return waiting.pop(0)

        patch.setattr(ev, "run_walk", played)
        patch.setattr(ev, "counted_origins", lambda daily: dict(self.ground.expected))


@pytest.fixture
def place(tmp_path, ground, capsys) -> Place:
    return Place(tmp_path, ground, capsys)


@pytest.fixture
def no_figures(monkeypatch):
    """Any step towards a figure fails the test: a refusal must come first."""

    def never(*args, **kwargs):
        raise AssertionError("a figure would have been worked out")

    for module, name in ((vn, "size"), (vn, "evaluate"), (vn, "feed_size"), (vd, "tally"), (ev, "run_walk"),
                         (ev, "work_out")):  # fmt: skip
        monkeypatch.setattr(module, name, never)


# --- refusals before anything is computed -----------------------------------------------------------------------------


@pytest.mark.parametrize("reason", ["no_prereg", "prereg_changed", "no_time", "code_changed", "old_process"])
def test_without_the_freeze_not_even_the_file_is_read(tmp_path, place, ground, monkeypatch, no_figures, reason):
    folder = tmp_path / "prereg"
    folder.mkdir()
    ground.freeze(folder)
    sums, md = folder / f"{NAME}.sha256", folder / f"{NAME}.md"
    if reason == "no_prereg":
        sums.unlink()
    elif reason == "prereg_changed":
        md.write_bytes(md.read_bytes() + b"One more line.\n")
    elif reason == "no_time":
        freeze(folder, "# no time")
    elif reason == "code_changed":
        monkeypatch.setattr(vn, "DECAY", 0.97)
    else:
        monkeypatch.setitem(pr.LOADED, "backend/app/core/volcone_now.py", "0" * 64)
    monkeypatch.setattr(pr, "FOLDER", folder)
    monkeypatch.setattr(vf, "read_bytes", lambda path: pytest.fail("the daily file was opened"))
    expected = {"no_time": "prereg_changed", "old_process": "code_changed"}.get(reason, reason)
    code, out = place.run()
    assert refused((code, out)) == expected and place.files() == {}
    words = {"no_prereg": "is not frozen", "prereg_changed": f"{NAME}.md has SHA-256",
             "no_time": "no 'frozen <UTC time>' line",
             "code_changed": "a constant of core/volcone_now.py differs", "old_process": "restart it"}[reason]
    assert words in out
    # the process that does the calculation checks for itself
    assert ev.main([ev.ONE_WALK, "--file", str(ground.file), "--no-transfer"]) == 2
    assert json.loads(place.capsys.readouterr().out)["refused"][0] == expected


def test_the_freeze_of_version_2_opens_nothing_here(tmp_path, place, monkeypatch, no_figures):
    """Version 2 is frozen for real in the same folder: only this model's own text counts."""
    if (REAL / f"{NAME}.sha256").exists():
        pytest.skip("the owner has frozen version 3 too")
    monkeypatch.setattr(pr, "FOLDER", REAL)
    monkeypatch.setattr(vf, "read_bytes", lambda path: pytest.fail("the daily file was opened"))
    assert (REAL / "2026-12-23-volcone-v2-daily.sha256").exists()
    assert refused(place.run()) == "no_prereg" and place.files() == {}


def test_a_freeze_in_the_future_is_refused(tmp_path, place, ground, monkeypatch, no_figures):
    folder = tmp_path / "prereg"
    folder.mkdir()
    ground.freeze(folder)
    freeze(folder, "frozen 2026-10-12 09:00:01 UTC")
    monkeypatch.setattr(pr, "FOLDER", folder)
    code, out = place.run()
    assert refused((code, out)) == "frozen_later" and "2026-10-12 09:00:01 UTC" in out and place.files() == {}


def test_the_script_calls_itself_and_that_process_checks_the_freeze_too(tmp_path):
    """The command as it is used for real, on this checkout's own pre-registration and a file that is not there."""
    with pytest.raises(ev.Refused) as refusal:
        ev.run_walk(["--file", str(tmp_path / "none.csv"), "--no-transfer"])
    assert refusal.value.code == ("no_file" if (REAL / f"{NAME}.sha256").exists() else "no_prereg"), str(refusal.value)


def test_only_the_registered_bytes_are_taken(place, ground, no_figures):
    other = place.data.parent / "other.csv"
    day = sorted(ground.rows)[100]
    close, opened, high, low = ground.rows[day]
    newer = {**ground.rows, max(ground.rows) + 1: ground.rows[max(ground.rows)]}
    changed = export({**ground.rows, day: (close, opened, high + 0.01, low)})
    for raw in (changed, export(newer), ground.raw + b"\n", b""):
        other.write_bytes(raw)
        assert refused(place.run(file=other)) == "other_file"
        assert ev.main([ev.ONE_WALK, "--file", str(other), "--no-transfer"]) == 2
        assert json.loads(place.capsys.readouterr().out)["refused"][0] == "other_file"
    assert refused(place.run(file=other.with_name("none.csv"))) == "no_file"
    assert place.files() == {}


def test_candles_that_cannot_be_read_stop_the_run_before_any_figure(tmp_path, place, ground, no_figures):
    store = tmp_path / "volcone_candles.db"
    assert refused(place.run("--store", str(store), transfer=False)) == "no_candles" and not store.exists()
    filled = volcone_store.CandleStore(store, ("tradingview", "XAUUSD"))
    filled.add_live(ground.frame.iloc[:50], NOW)
    filled.close()
    code, out = place.run("--store", str(store), transfer=False)  # another feed's candles
    assert refused((code, out)) == "no_candles" and "--no-transfer" in out
    bad = tmp_path / "bad.csv"
    bad.write_text("time,open\n1,2\n", encoding="utf-8")
    assert refused(place.run("--csv", str(bad), transfer=False)) == "no_candles"
    after = ground.frame[ground.frame["time"] >= FROZEN_AT]
    after.to_csv(bad, index=False)
    assert refused(place.run("--csv", str(bad), transfer=False)) == "no_windows"  # nothing before the freeze
    assert place.files() == {}


def test_candles_with_too_few_days_for_a_size_are_no_transfer_test(tmp_path, place, ground, answer, monkeypatch):
    """The test was asked for: an empty one would be written as if it were done, and could never be added later. The
    process that finds this out has not begun the walk."""
    monkeypatch.setattr(vn, "evaluate", lambda daily: pytest.fail("the walk was worked out"))
    last = utc(2026, 9, 9, 4)
    days = [t for t in range(last - 150 * DAY, last + 1, DAY) if slow_trading(slow_date(t))]
    opened = ground.frame["time"]
    for count in (74, 75):  # with the 75th there is a size, but its window needs the next day's candles too
        frame = ground.frame[(opened >= days[-count] - 900) & (opened < last)].reset_index(drop=True)
        assert ev.feed_sizes(ground.candles(frame), FROZEN_AT)[last]["available"] == (count == 75)
        with pytest.raises(ev.Refused) as refusal:
            ev.work_out("a" * 64, FROZEN_AT, vf.parse(ground.raw, today=NOW // DAY), ground.candles(frame))
        assert refusal.value.code == "no_windows" and "--no-transfer" in refusal.value.message
    kept = place.put(record_of(answer))
    path = tmp_path / "few.csv"  # up to the freeze, and still too few days
    ground.frame[opened >= FROZEN_AT - 90 * DAY].to_csv(path, index=False)
    monkeypatch.setattr(ev, "counted_origins", lambda daily: dict(ground.expected))
    monkeypatch.setattr(ev, "WORKER", ground.worker(tmp_path / "log.txt"))
    assert refused(place.run("--csv", str(path), transfer=False)) == "no_windows" and place.files() == kept
    one_more = ground.frame[(opened >= days[-75] - 900) & (opened < last + DAY)].reset_index(drop=True)
    rows, without = moved(ground, one_more)  # one whole window is enough
    assert [(r["as_of"], r["status"]) for r in rows] == [(last, "scored")] and without == 0


def test_candles_that_end_before_the_freeze_are_refused(tmp_path, place, ground, no_figures):
    """A2 and T are worked out once: on a store that has not caught up they would lack windows for good."""
    opened = ground.frame["time"]
    path = tmp_path / "candles.csv"
    for until in (FROZEN_AT - 8 * DAY, FROZEN_AT // 900 * 900 - 900):
        ground.frame[opened < until].to_csv(path, index=False)
        ran = place.run("--csv", str(path), transfer=False)
        assert refused(ran) == "candles_end_early" and place.files() == {}
        assert "let the server run" in ran[1] and "--no-transfer" in ran[1]


def test_a_store_with_a_part_not_filled_yet_is_refused(tmp_path, place, ground, no_figures, monkeypatch):
    """The candles before the hole would be left out without a word."""
    first, end = int(ground.frame["time"].iloc[0]), int(ground.frame["time"].iloc[-1]) + 900
    hole = (first + 20 * DAY, first + 22 * DAY)
    path = tmp_path / "тэмдэг #1" / "volcone_candles.db"  # a folder's name may hold anything
    store = CandleStore(path, FEED)
    store.add_history(ground.frame, (hole[1], end), end)
    store.add_history(ground.frame, (first, hole[0]), end)
    ran = place.run("--store", str(path), transfer=False)
    assert refused(ran) == "candles_hole" and place.files() == {}
    assert dt.datetime.fromtimestamp(hole[0], dt.timezone.utc).strftime("%Y-%m-%d") in ran[1]
    store.add_history(ground.frame, hole, end)  # filled, but the source has not said yet that it holds nothing older
    ran = place.run("--store", str(path), transfer=False)
    assert refused(ran) == "candles_hole" and "backwards" in ran[1] and place.files() == {}
    store.add_history(None, (first - volcone_store.CHUNK_SLOTS * 900, first), end)
    store.close()
    for feed, timeframe in ((("csv", FEED[1]), "M15"), ((FEED[0], "XAUUSD"), "M15"), (FEED, "M5")):
        other = CandleStore(path, feed, timeframe)  # another feed's older part in the same file is no hole of this one
        other.add_history(m15(first - 4 * DAY, 2), (first - 4 * DAY, first - 2 * DAY), end)
        assert len(other.ranges()) == 1 and other.ranges()[0][1] < first
        other.close()
    monkeypatch.setattr(ev, "counted_origins", lambda daily: pytest.fail("past the candles"))
    with pytest.raises(pytest.fail.Exception, match="past the candles"):
        place.run("--store", str(path), transfer=False)


def test_a_store_that_locks_between_two_looks_is_a_refusal(tmp_path, place, ground, no_figures, monkeypatch):
    path = tmp_path / "volcone_candles.db"
    path.write_bytes(b"no database")
    monkeypatch.setattr(ev, "candles_of", lambda args, frozen_at: ground.candles())
    assert refused(place.run("--store", str(path), transfer=False)) == "no_candles" and place.files() == {}


@pytest.mark.parametrize("name", ["first_row", "origins", "judged", "all", "10y", "late"])
def test_other_numbers_of_origins_stop_the_run(tmp_path, place, ground, monkeypatch, name):
    monkeypatch.setattr(vn, "EXPECTED", {**ground.expected, name: ground.expected[name] + 1})
    folder = tmp_path / "prereg"
    folder.mkdir()
    monkeypatch.setattr(pr, "FOLDER", ground.freeze(folder))
    place.answers(monkeypatch)  # no calculation is started
    assert refused(place.run()) == "other_origins" and place.asked == [] and place.files() == {}


def test_the_origins_come_from_the_row_numbers_and_dates_alone(ground, monkeypatch):
    for name in ("size", "sizes", "scaled", "walk"):
        monkeypatch.setattr(vn, name, lambda *args, **kwargs: pytest.fail("a size was asked for"))
    counted = ev.counted_origins(ground.daily)
    assert counted == ground.expected and list(counted) == list(ground.expected)
    assert 500 < counted["10y"] < counted["judged"] - 500 and counted["late"] == counted["judged"] - 60
    dates_only = vd.Daily(day=ground.daily.day, high=None, low=None, close=None, logc=None)
    assert ev.counted_origins(dates_only) == counted


def test_the_counted_origins_are_those_of_the_walk(ground, answer):
    walk = answer["walk"]
    assert walk["n"] == ground.expected["judged"] and walk["n"] + answer["recent"]["n"] == ground.expected["origins"]
    assert {name: r["n"] for name, r in walk["rivals"].items()} == {name: ground.expected[name] for name in vn.RIVALS}


def test_nothing_but_a_record_of_this_back_test_is_ever_overwritten(place, answer, no_figures):
    good = record_of(answer)
    version2 = {**good, "kind": "volcone_daily_backtest", "model": "volcone-daily", "model_version": 2}
    for raw in (
        b"", b"half a rec", b"[]", b"\xff\xfe", json.dumps(version2).encode(),
        json.dumps({**good, "model_version": 4}).encode(), json.dumps({**good, "data": {"sha256": "0" * 64}}).encode(),
        json.dumps({**good, "prereg_sha256": None}).encode(),
        json.dumps({**good, "verdict": {"passed": False, "failed": ["rivals"]}}).encode(),
    ):  # fmt: skip
        place.out.write_bytes(raw)
        assert refused(place.run()) == "not_this_record" and place.files() == {place.out.name: raw}
    place.out.unlink()
    place.out.mkdir()
    assert refused(place.run()) == "not_this_record"


@pytest.mark.parametrize("which", ["out", "report"])
def test_a_folder_that_is_not_there_is_not_made(place, no_figures, which):
    setattr(place, which, place.data / "typo" / "x")
    assert refused(place.run()) == "no_folder" and place.files() == {}


def test_a_report_never_goes_over_a_data_file(place, ground, no_figures):
    place.report = ground.file
    assert refused(place.run()) == "not_a_report_name" and ground.file.read_bytes() == ground.raw


def test_a_freeze_time_edited_after_the_run_is_refused(tmp_path, place, ground, answer, monkeypatch, no_figures):
    """The time is no part of the key: an edited line would move the end of A2 and T under the same key."""
    kept = place.put(record_of(answer))
    folder = tmp_path / "prereg"
    folder.mkdir()
    ground.freeze(folder)
    key = pr.state(folder)[0]
    freeze(folder, "frozen 2026-09-30 10:00:00 UTC")
    assert pr.state(folder)[0] == key == answer["prereg_sha256"]
    monkeypatch.setattr(pr, "FOLDER", folder)
    code, out = place.run()
    assert refused((code, out)) == "other_freeze" and place.files() == kept
    assert "2026-10-01 10:00:00 UTC" in out and "2026-09-30 10:00:00 UTC" in out


# --- twice, and written only when both agree --------------------------------------------------------------------------


@pytest.mark.parametrize("changing", [True, False])
def test_the_whole_run_in_two_processes(tmp_path, ground, answer, capsys, monkeypatch, changing):
    """A file on which the rule passes, and one whose size never changes: there version 2 is as good, so it cannot."""
    if not changing:
        ground = Ground(tmp_path / "constant", changing=False)
        ground.stand(monkeypatch)
        answer = ground.answer()
    place, log = Place(tmp_path, ground, capsys), tmp_path / "log.txt"
    monkeypatch.setattr(ev, "WORKER", ground.worker(log))
    code, out = place.run()
    assert code == 0, out
    pids = log.read_text().split()
    assert len(pids) == len(set(pids)) == 2 and str(os.getpid()) not in pids
    assert sorted(place.files()) == [place.report.name, place.out.name]
    record = place.stored()
    assert record == record_of(answer)  # the same as worked out in this process
    assert vn.check_record(record, prereg=pr.state()[0]) is None
    assert record["verdict"] == {"passed": changing, "failed": [] if changing else ["rivals"]}
    first = place.report.read_text(encoding="utf-8").split("\n")[2]
    assert first.startswith("**Шаардлага хангасан:" if changing else "**Шаардлага хангаагүй:")
    assert set(record) == {
        "kind", "version", "model", "model_version", "prereg_sha256", "frozen_at", "generated_at", "code", "data",
        "walk", "recent", "verdict", "older", "usual", "candles", "transfer", "without_size", "conversion"}  # fmt: skip
    assert {key: record[key] for key in ("kind", "version", "model", "model_version", "frozen_at", "generated_at")} == {
        "kind": "volcone_now_backtest", "version": 1, "model": "volcone-now", "model_version": 3,
        "frozen_at": FROZEN_AT,
        "generated_at": NOW}  # fmt: skip
    assert record["data"] == {"source": "investing.com", "symbol": "XAU/USD", "timeframe": "D1",
                              "sha256": ground.sha256, "rows": len(ground.rows), "used_rows": len(ground.used),
                              "sunday_rows": 0, "first_date": "1974-12-31",
                              "last_date": vf.iso(ground.used[-1]), "first_year": 1975}  # fmt: skip
    pinned = json.loads((REAL / f"{NAME}.json").read_text(encoding="utf-8"))["code"]
    assert all(record["code"][name] == pinned[name] for name in pr.CODE) and set(record["code"]) == set(ev.CODE_FILES)
    assert vn.transfer_of(record, feed=FEED)["available"]
    assert vn.conversion_of(record, feed=FEED) == record["conversion"]["value"] > 0
    assert vn.transfer_of(record, feed=("tradingview", "XAUUSD"))["reason"] == "other_feed"


def test_the_figures_are_the_rules_own(ground, answer):
    out, _ = vn.evaluate(ground.daily)
    assert {part: answer[part] for part in out} == json.loads(json.dumps(out))


def test_the_digest_sees_every_single_forecast_and_size(ground, answer, whole, monkeypatch):
    """A fault that moves one figure in its last digit and leaves every count as it is."""
    figures, detail = vn.evaluate(ground.daily)
    sizes, rows = ev.feed_sizes(ground.candles(), FROZEN_AT), whole
    file = vf.parse(ground.raw, today=NOW // DAY)

    def digests(changed=detail, moved=rows, sized=sizes) -> dict:
        with monkeypatch.context() as patch:
            patch.setattr(vn, "evaluate", lambda daily: (figures, changed))
            patch.setattr(ev, "feed_sizes", lambda *args: sized)
            patch.setattr(ev, "transfer_rows", lambda *args: moved)
            return ev.work_out(answer["prereg_sha256"], FROZEN_AT, file, ground.candles())["rows_sha256"]

    assert digests() == answer["rows_sha256"]

    def touched(some_rows: list[dict], at: int) -> list[dict]:
        row = {**some_rows[at], "edges": {**some_rows[at]["edges"]}}
        row["edges"]["p16"] = math.nextafter(row["edges"]["p16"], 0)
        return [*some_rows[:at], row, *some_rows[at + 1 :]]

    for changed in ({**detail, "walk": touched(detail["walk"], 7)}, {**detail, "late": touched(detail["late"], -2)},
                    {**detail, "older": {**detail["older"], "10y": touched(detail["older"]["10y"], 0)}},
                    {**detail, "thirds": detail["thirds"][1:]}):  # fmt: skip
        assert ev.differing(digests(), digests(changed=changed)) == ["walk"]
    assert ev.differing(digests(), digests(moved=(touched(rows[0], 3), rows[1]))) == ["transfer"]
    t0 = next(t for t, s in sizes.items() if s["available"])
    other = {**sizes, t0: {**sizes[t0], "value": math.nextafter(sizes[t0]["value"], 1)}}
    assert ev.differing(digests(), digests(sized=other)) == ["sizes"]


@pytest.mark.parametrize(("change", "name"), [
    (lambda b: b["rows_sha256"].update(walk="0" * 64), "rows_sha256"),  # one edge in its last digit: same counts
    (lambda b: b["walk"].update(inside95=b["walk"]["inside95"] + 1), "walk"),
    (lambda b: b["recent"].update(stayed68=0), "recent"), (lambda b: b.update(usual=b["usual"] + 1e-12), "usual"),
    (lambda b: b.update(verdict={"passed": False, "failed": ["years"]}), "verdict"),
    (lambda b: b["older"]["all"].update(n=1), "older"),
    (lambda b: b["transfer"].update(n=1), "transfer"), (lambda b: b["conversion"].update(pairs=1), "conversion"),
    (lambda b: b.update(without_size=1), "without_size"),
    (lambda b: b["candles"].update(candles_sha256="0" * 64), "candles"),
    (lambda b: b.update(prereg_sha256="0" * 64), "prereg_sha256"), (lambda b: b["data"].update(rows=1), "data"),
    (lambda b: b.pop("transfer"), "transfer"),
])  # fmt: skip
def test_two_unequal_calculations_write_nothing(place, answer, monkeypatch, change, name):
    for pair in ((answer, altered(answer, change)), (altered(answer, change), answer)):
        place.answers(monkeypatch, *pair)
        code, out = place.run()
        assert refused((code, out)) == "walks_differ" and f"({name})" in out and place.files() == {}


@pytest.mark.parametrize("change, code", [
    (lambda b: b.update(prereg_sha256="0" * 64), "changed_meanwhile"),
    (lambda b: b.update(frozen_at=1), "changed_meanwhile"),
    (lambda b: b["data"].update(rows=1), "changed_meanwhile"),
    (lambda b: b["older"]["all"].update(inside68=b["older"]["all"]["inside68"] - 1), "older_differs"),
    (lambda b: b["older"]["10y"].update(inside95=b["older"]["10y"]["inside95"] - 1), "older_differs"),
    (lambda b: b["walk"].update(n=b["walk"]["n"] - 1), "invalid_record"),
    (lambda b: b.update(verdict={"passed": False, "failed": ["years"]}), "invalid_record"),
    (lambda b: b["conversion"].update(pairs=99), "invalid_record"),
])  # fmt: skip
def test_two_equal_answers_that_cannot_be_write_nothing(place, answer, monkeypatch, change, code):
    both = altered(answer, change)
    place.answers(monkeypatch, both, both)
    shown = place.run()
    assert refused(shown) == code and place.files() == {}
    assert str(answer["walk"]["inside68"]) not in shown[1] and "passed" not in shown[1]  # no figure of a refused walk


def test_a_crash_of_either_process_is_a_refusal_with_its_exit_code(tmp_path, place, answer, monkeypatch):
    good = [json.dumps(answer), "", 0]
    plans = {
        "the first crashes": ([["", "", CRASH]], CRASH_WORDS, 1),
        "the second crashes": ([good, ["", "", CRASH]], CRASH_WORDS, 2),
        "a crash after the answer": ([good, [json.dumps(answer), "", CRASH]], CRASH_WORDS, 2),
        "a crash in the middle of the answer": ([good, [json.dumps(answer)[:500], "", CRASH]], CRASH_WORDS, 2),
        "a Python error": ([["", "Traceback\n  a line\nMemoryError\n", 1]],
                           "exit code 1 and no result (MemoryError)", 1),
        "no answer": ([["", "", 0]], "exit code 0 and no result", 1),
    }
    monkeypatch.setattr(ev, "counted_origins", lambda daily: dict(place.ground.expected))
    for name, (plan, words, calls) in plans.items():
        (tmp_path / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
        log = tmp_path / f"{name}.log"
        monkeypatch.setattr(ev, "WORKER", [sys.executable, "-c", PLAYED, str(tmp_path / "plan.json"), str(log)])
        code, out = place.run()
        assert refused((code, out)) == "walk_crashed" and words in out, (name, out)
        assert len(log.read_text()) == calls and place.files() == {}, name


def test_a_refusal_of_a_process_is_passed_on_and_a_hanging_one_is_ended(tmp_path, place, monkeypatch):
    monkeypatch.setattr(ev, "counted_origins", lambda daily: dict(place.ground.expected))
    plan, said = tmp_path / "plan.json", json.dumps({"refused": ["no_candles", "words"]})
    plan.write_text(json.dumps([[said, "", 2]]), encoding="utf-8")
    monkeypatch.setattr(ev, "WORKER", [sys.executable, "-c", PLAYED, str(plan), str(tmp_path / "log")])
    code, out = place.run()
    assert refused((code, out)) == "no_candles" and "words" in out
    monkeypatch.setattr(ev, "WORKER", [sys.executable, "-c", "import time; time.sleep(60)"])
    monkeypatch.setattr(ev, "WALK_TIMEOUT", 0.5)
    code, out = place.run()
    assert refused((code, out)) == "walk_crashed" and "gave no answer in 0.5 s" in out and place.files() == {}


def test_the_processes_are_asked_for_the_same_files_from_any_folder(tmp_path, place, ground, answer, monkeypatch):
    place.answers(monkeypatch, answer, answer)
    monkeypatch.chdir(ground.file.parent)
    assert place.run(file=Path(ground.file.name))[0] == 0
    one, two = place.asked
    assert one == two == ["--file", str(ground.file.resolve()), "--source", "binance", "--symbol", "XAUUSDT", "--csv",
                          str(ground.csv.resolve())]  # fmt: skip
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ev, "work_out", lambda *given: {"asked": len(given)})
    assert ev.main([*one, ev.ONE_WALK]) == 0 and json.loads(place.capsys.readouterr().out) == {"asked": 4}


def test_an_interlock_that_closes_during_the_run_writes_nothing(tmp_path, place, ground, answer, monkeypatch):
    folder = tmp_path / "prereg"
    folder.mkdir()
    monkeypatch.setattr(pr, "FOLDER", ground.freeze(folder))
    md = folder / f"{NAME}.md"

    def edited(given):
        md.write_bytes(md.read_bytes() + b"\n")
        return answer

    place.answers(monkeypatch)
    monkeypatch.setattr(ev, "run_walk", edited)
    assert refused(place.run()) == "prereg_changed" and place.files() == {}


# --- a repeat ---------------------------------------------------------------------------------------------------------


def one_hit_less(body: dict) -> None:
    """One close of one year and one third is no longer inside: every sum of the record still adds up."""
    walk = body["walk"]
    year = next(y for y in walk["by_year"].values() if y["inside68"] < y["inside95"])
    for part in (walk, year, walk["sizes"]["middle"]):
        part["inside95"] -= 1


@pytest.mark.parametrize("change", [
    one_hit_less, lambda b: b["recent"].update(inside95=b["recent"]["inside95"] - 1),
    lambda b: b.update(usual=b["usual"] * 1.001),
    lambda b: b["walk"]["rivals"]["late"].update(ratio=b["walk"]["rivals"]["late"]["ratio"] - 1e-9),
])  # fmt: skip
@pytest.mark.parametrize("same_key", [True, False])
def test_a_stored_walk_is_never_replaced_by_another(place, answer, monkeypatch, change, same_key):
    """Both processes agree in the other result, and the server would take it: the case the rule is about. A text
    frozen again gets another key, but the calculation is the same one."""
    old = record_of(answer)
    if not same_key:
        old.update(prereg_sha256="a" * 64, frozen_at=FROZEN_AT - DAY)
    kept = place.put(old)
    other = altered(answer, change)
    assert vn.check_record(record_of(other), prereg=pr.state()[0]) is None
    place.answers(monkeypatch, other, other)
    assert refused(place.run()) == "another_walk" and place.files() == kept


def test_another_verdict_never_replaces_the_stored_one(place, answer, monkeypatch):
    kept = place.put(record_of(answer))
    other = altered(answer, lambda b: b["walk"]["rivals"]["late"].update(interval=[0.9, 1.01]))
    other["verdict"] = {"passed": False, "failed": ["rivals"]}
    assert vn.check_record(record_of(other), prereg=pr.state()[0]) is None
    place.answers(monkeypatch, other, other)
    assert refused(place.run()) == "another_walk" and place.files() == kept


def test_the_same_result_may_be_written_again(place, answer, monkeypatch):
    place.answers(monkeypatch, answer, answer)
    assert place.run()[0] == 0
    first = place.stored()
    place.answers(monkeypatch, answer, answer)
    assert place.run(now=NOW + DAY)[0] == 0 and place.stored() == first  # the day it was worked out stays
    for wrong in (None, "2026-10-12", True, 1.5, 10**30, FROZEN_AT - 1):  # a damaged file's time is not taken over
        place.put({**first, "generated_at": wrong})
        place.answers(monkeypatch, answer, answer)
        assert place.run(now=NOW + DAY)[0] == 0 and place.stored() == {**first, "generated_at": NOW + DAY}, wrong


def test_the_transfer_test_is_added_once_and_never_changed(place, answer, monkeypatch):
    bare = altered(answer, without_feed)
    place.answers(monkeypatch, bare, bare)
    assert place.run("--no-transfer", transfer=False)[0] == 0 and place.asked[-1][-1] == "--no-transfer"
    assert all(place.stored()[part] is None for part in ("candles", "transfer", "conversion"))
    assert place.stored()["without_size"] == 0
    assert "Энэ удаа хийгээгүй." in place.report.read_text(encoding="utf-8")
    place.answers(monkeypatch, answer, answer)  # filled in two weeks later: the walk is still the first day's
    assert place.run(now=NOW + 14 * DAY)[0] == 0 and place.stored() == record_of(answer)
    kept = place.files()
    changes = {
        "candles": lambda b: b["candles"].update(candles_sha256="0" * 64),
        "transfer": lambda b: b["transfer"].update(unscorable=b["transfer"]["unscorable"] + 1),
        "without_size": lambda b: b.update(without_size=b["without_size"] + 1),
        "conversion": lambda b: b["conversion"].update(value=b["conversion"]["value"] * 1.001),
        "candles, conversion, transfer, without_size": without_feed,  # nor is it taken away again
    }
    for name, change in changes.items():
        other = altered(answer, change)
        assert vn.check_record(record_of(other), prereg=pr.state()[0]) is None
        place.answers(monkeypatch, other, other)
        code, out = place.run()
        assert refused((code, out)) == "another_transfer" and f"({name})" in out and place.files() == kept


def test_too_few_pairs_are_a_result_too(place, answer, monkeypatch):
    """A conversion without a value was worked out: it is not filled in later."""
    few = altered(answer, lambda b: b.update(conversion={"value": None, "pairs": 99}))
    kept = place.put(record_of(few))
    place.answers(monkeypatch, answer, answer)
    assert refused(place.run()) == "another_transfer" and place.files() == kept


def test_a_text_frozen_again_ends_its_transfer_test_at_its_own_freeze(place, answer, monkeypatch):
    earlier = {"prereg_sha256": "a" * 64, "frozen_at": FROZEN_AT - DAY, "without_size": 0}
    old = altered(record_of(answer), lambda b: b.update(earlier))
    place.put(old)
    place.answers(monkeypatch, answer, answer)
    assert place.run(now=NOW + DAY)[0] == 0
    assert place.stored() == record_of(answer, NOW + DAY)  # its own date: the stored one may lie before the new freeze


def test_a_failed_write_leaves_the_stored_record_whole(place, answer, monkeypatch):
    place.answers(monkeypatch, answer, answer)
    assert place.run()[0] == 0
    kept = place.files()

    def full(source, target):
        raise PermissionError(13, "Permission denied")

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", full)
        place.answers(patch, answer, answer)
        assert refused(place.run(now=NOW + DAY)) == "write_failed" and place.files() == kept
    place.report.unlink()
    place.report.mkdir()  # the report cannot be written: the record stays and the words say so
    place.answers(monkeypatch, answer, answer)
    code, out = place.run(now=NOW + DAY)
    assert code == 1 and "The record is in place, but the report could not be written" in out
    assert place.stored()["generated_at"] == NOW


# --- the transfer test and the conversion -----------------------------------------------------------------------------


def slow_date(t: int) -> dt.date:
    return dt.date(1970, 1, 1) + dt.timedelta(days=t // DAY)


def slow_feed(prices: dict[int, float], t0: int) -> tuple[str | None, list[float]]:
    """The rule's section 3, point 6, in plain loops. ``prices``: close time -> close. (why not, day prices found)."""
    if t0 not in prices:
        return "no_candle", []
    found, missing, gap, at, first = [prices[t0]], 0, 0, t0, min(prices)
    while len(found) < 75:
        at -= DAY
        if at < first:
            return "too_few_days", found[::-1]
        if not slow_trading(slow_date(at)):
            continue
        hour = [prices[at - 900 * k] for k in range(4) if at - 900 * k in prices]  # closed after 03:00, up to 04:00
        if hour:
            found.append(hour[0])
            missing, gap = missing + gap, 0
        else:
            gap += 1
    return "days_missing" if missing > 3 else None, found[::-1]


def previous(t0: int) -> int:
    """The trading day before a T0, in days since 1970."""
    return next(d for d in range(t0 // DAY - 1, 0, -1) if slow_trading(slow_date(d * DAY)))


def closes_by_time(frame) -> dict[int, float]:
    """Close time -> close, of the candles that closed before the freeze."""
    return {int(t) + 900: float(c) for t, c in zip(frame["time"], frame["close"]) if t + 900 < FROZEN_AT}


def moved(ground: Ground, frame=None, frozen_at: int = FROZEN_AT, stop: int | None = None) -> tuple[list[dict], int]:
    candles = ground.candles(frame, frozen_at, stop)
    return ev.transfer_rows(ground.daily, candles, ev.feed_sizes(candles, frozen_at), frozen_at)


@pytest.fixture(scope="module")
def whole(ground) -> tuple[list[dict], int]:
    """The transfer test on all of the invented candles before the freeze."""
    return moved(ground)


def test_the_transfer_test_equals_a_slow_one_from_the_words(ground, answer, whole):
    rows, without = whole
    prices = closes_by_time(ground.frame)
    days = [utc(2025, 12, 12, 4) + k * DAY for k in range(300)]
    days = [t for t in days if slow_trading(slow_date(t)) and slow_end(t, 1) < FROZEN_AT]
    why = {t: slow_feed(prices, t) for t in days}
    first = next(t for t in days if why[t][0] is None)
    assert first == FIRST_SIZE and days.index(first) == 74  # 2025-12-12 is the first day price, this day's the 75th
    after = days[74:]
    assert [r["as_of"] for r in rows] == [t for t in after if why[t][0] in (None, "no_candle")]
    assert without == sum(why[t][0] == "days_missing" for t in after) == 9 == answer["without_size"]
    size = [slow_size(ground.closes, j) if j >= 74 else math.nan for j in range(len(ground.closes))]
    z = [math.log(ground.closes[j + 1] / ground.closes[j]) / size[j] for j in range(74, len(ground.closes) - 1)]
    at = {r["as_of"]: r for r in rows}
    chosen = [r for n, r in enumerate(rows) if n % 12 == 0 or r["reason"] is not None]
    for row in chosen:
        t = row["as_of"]
        if why[t][0] == "no_candle":
            assert row == {"as_of": t, "status": "unscorable", "reason": "no_candles"}
            continue
        last = bisect.bisect_right(ground.used, t // DAY - 2) - 1  # a row dated D is used from D + 2 days on
        s = slow_size(why[t][1], 74)
        edges = {key: prices[t] * math.exp(slow_percentile(z[: last - 74], p) * s) for key, p in vd.QUANTILES.items()}
        assert row["edges"] == pytest.approx(edges, rel=1e-9)
        outcome = {key: value for key, value in row.items() if key not in ("as_of", "edges")}
        assert outcome == slow_settle(ground.frame, t, slow_end(t, 1), row["edges"])
    assert {r["reason"] for r in chosen} == {None, "path_hole", "no_candles"}
    # five missing anchors, and the two scored days before them whose window ends on one
    assert [t for t, r in at.items() if r["status"] == "unscorable"] == sorted(
        [ANCHOR_HOLE + 900 - DAY, ANCHOR_HOLE + 900, utc(2026, 9, 11, 4), *LOST_DAYS])
    assert answer["transfer"] == json.loads(json.dumps(vd.tally(rows, block="week")))
    assert answer["transfer"]["unscorable"] == 7 and answer["transfer"]["since"] == FIRST_SIZE


def test_the_transfer_test_knows_nothing_of_the_files_own_size(ground, whole):
    """The width comes from the feed: a feed that moves half as much has a band half as wide."""
    calm = ground.frame.copy()
    for column in ("open", "high", "low", "close"):
        calm[column] = 3000 * (calm[column] / 3000) ** 0.5
    wide, narrow = whole[0], moved(ground, calm, frozen_at=utc(2026, 5, 20))[0]
    for a, b in zip(wide[:40:7], narrow[:40:7]):
        assert a["as_of"] == b["as_of"]
        assert math.log(b["edges"]["p975"] / b["edges"]["p025"]) == pytest.approx(
            math.log(a["edges"]["p975"] / a["edges"]["p025"]) / 2, rel=1e-9)


def test_the_file_is_cut_at_each_origin(ground, whole):
    """A row of the file dated T0 - 1 day or later changes nothing for that origin."""
    t0 = utc(2026, 6, 24, 4)
    keep = int(np.searchsorted(ground.daily.day, t0 // DAY - 1))
    close = ground.daily.close.copy()
    close[keep:] *= np.exp(np.cumsum(np.full(len(close) - keep, 0.05)))
    other = vd.Daily(day=ground.daily.day, high=close, low=close, close=close, logc=np.log(close))
    candles = ground.candles()
    sizes = ev.feed_sizes(candles, FROZEN_AT)
    one, two = whole[0], ev.transfer_rows(other, candles, sizes, FROZEN_AT)[0]
    same = [a["as_of"] for a, b in zip(one, two) if a == b and "edges" in a]
    assert max(same) == t0 and [r["as_of"] for r in one if "edges" in r and r["as_of"] <= t0] == same


def test_the_transfer_test_and_the_sizes_stop_at_the_freeze(ground, answer, whole):
    rows = whole[0]
    later = ground.frame.copy()
    after = later["time"] + 900 > FROZEN_AT
    assert after.sum() > 400  # the candles go on for a week after the freeze
    later.loc[after, ["open", "high", "low", "close"]] *= 2
    assert moved(ground, later) == whole
    # an earlier freeze: a window that ends at the very second of it has not ended before it, and a T0 there is no size
    end = utc(2026, 9, 9, 4)
    for frozen_at, last in ((end, end - 2 * DAY), (end + 1, end - DAY)):
        assert moved(ground, frozen_at=frozen_at)[0] == [r for r in rows if r["as_of"] <= last]
        sizes = ev.feed_sizes(ground.candles(frozen_at=frozen_at), frozen_at)
        assert max(sizes) == last + DAY and sizes[last + DAY]["available"]
    # and one that the known candles do not reach the end of is no row either
    assert moved(ground, stop=end - 900)[0] == [r for r in rows if r["as_of"] <= end - 2 * DAY]
    label = answer["candles"]
    known = ground.frame[~after]
    assert label == {"source": "binance", "symbol": "XAUUSDT", "timeframe": "M15", "from": int(known["time"].iloc[0]),
                     "until": FROZEN_AT, "candles": len(known), "candles_sha256": ev.candles_sha256(known)}  # fmt: skip


def test_an_origin_before_the_first_size_is_neither_a_row_nor_counted(ground, whole):
    """Forty trading days with a price, four without, then the rest: the first origins lack days, not candles."""
    lost = [utc(2026, 4, day, 4) for day in (13, 14, 15, 16)]
    holes = [t - 900 * k for t in lost for k in (1, 2, 3, 4)]
    opened = ground.frame["time"]
    late = ground.frame[(opened >= utc(2026, 2, 9)) & ~opened.isin(holes)].reset_index(drop=True)
    sizes = ev.feed_sizes(ground.candles(late), FROZEN_AT)
    first = next(t for t, s in sizes.items() if s["available"])
    why = [s["reason"] for t, s in sizes.items() if t < first]
    assert why.count("too_few_days") > 60 and why.count("days_missing") > 30 and why.count("no_candle") == 5
    rows, without = moved(ground, late)
    assert rows[0]["as_of"] == first and rows == [r for r in whole[0] if r["as_of"] >= first] and without == 9


def test_the_conversion_takes_every_trading_day_with_a_size(ground, answer):
    prices = closes_by_time(ground.frame)
    row_of = {day: n for n, day in enumerate(ground.used)}
    found = []
    for t in range(utc(2025, 12, 12, 4), FROZEN_AT, DAY):
        if not slow_trading(slow_date(t)) or (feed := slow_feed(prices, t))[0] is not None:
            continue
        if previous(t) in row_of:
            found.append(slow_size(feed[1], 74) / slow_size(ground.closes, row_of[previous(t)]))
    assert answer["conversion"] == {"value": pytest.approx(slow_percentile(found, 0.5), rel=1e-9), "pairs": len(found)}
    sizes = ev.feed_sizes(ground.candles(), FROZEN_AT)
    assert len(found) == sum(s["available"] for s in sizes.values()) - 1 >= 100  # the day after the one without a row


def test_a_feed_older_than_the_forward_grid_gives_sizes_but_no_origins_before_it(ground, monkeypatch):
    """Test T asks for every trading day; A2 for the forward log's origins, which begin on 2025-12-15."""
    frame = m15(utc(2025, 7, 7), 165)
    candles = ground.candles(frame)
    sizes = ev.feed_sizes(candles, FROZEN_AT)
    first = next(t for t, s in sizes.items() if s["available"])
    assert first < utc(2025, 11, 1) and len(sizes) > 110
    rows, without = ev.transfer_rows(ground.daily, candles, sizes, FROZEN_AT)
    assert [r["as_of"] for r in rows] == [utc(2025, 12, 15, 4) + k * DAY for k in range(3)] and without == 0
    monkeypatch.setattr(vn, "evaluate", lambda daily: ({}, {}))
    worked = ev.work_out("a" * 64, FROZEN_AT, vf.parse(ground.raw, today=NOW // DAY), candles)
    paired = [t for t, s in sizes.items() if s["available"] and previous(t) in ground.used]
    assert worked["transfer"]["rows"] == 3 and worked["conversion"]["pairs"] == len(paired) > 30


def test_the_store_is_read_only_and_gives_the_same_as_the_csv(tmp_path, ground, whole):
    path = tmp_path / "volcone_candles.db"
    store = volcone_store.CandleStore(path, FEED)
    first = int(ground.frame["time"].iloc[0])
    verified = (first - 5 * DAY, int(ground.frame["time"].iloc[-1]) + 900)  # from before the first candle on
    store.add_history(ground.frame, verified, NOW)
    store.close()
    before = path.read_bytes()
    args = type("Args", (), {"no_transfer": False, "csv": None, "store": path, "source": "binance",
                             "symbol": "XAUUSDT"})  # fmt: skip
    candles = ev.candles_of(args, FROZEN_AT)
    assert path.read_bytes() == before and [p.name for p in tmp_path.iterdir()] == [path.name]
    sizes = ev.feed_sizes(candles, FROZEN_AT)
    assert sizes == ev.feed_sizes(ground.candles(), FROZEN_AT)
    assert ev.transfer_rows(ground.daily, candles, sizes, FROZEN_AT) == whole
    # the server asks its store for the range itself: the same sizes, although the range began before the first candle
    store = volcone_store.CandleStore(path, FEED)
    for t0 in (first + 4 * 3600, FIRST_SIZE - 3 * DAY, FIRST_SIZE, ANCHOR_HOLE + 900, LOST_DAYS[-1] + DAY):
        assert vn.feed_size(*store.run(t0 - 900), t0) == sizes[t0]
    store.close()


# --- the report -------------------------------------------------------------------------------------------------------


def shown(record: dict) -> str:
    return ev.report(record, "python -m something")


@pytest.fixture(scope="module")
def text(answer) -> str:
    return shown(record_of(answer))


def told(answer: dict, change) -> dict:
    """A record with other figures and the verdict that belongs to them."""
    record = altered(record_of(answer), change)
    failed = vn.failed_conditions(record["walk"])
    record["verdict"] = {"passed": not failed, "failed": failed}
    return record


FAILING = {
    "average": lambda b: b["walk"].update(interval68=[0.6399, 0.70]),
    "sizes": lambda b: b["walk"]["sizes"]["small"].update(n=5000, inside68=2899, inside95=4800),
    "years": lambda b: [y.update(inside68=0) for y in list(b["walk"]["by_year"].values())[1:15]],
    "rivals": lambda b: b["walk"]["rivals"]["10y"].update(interval=[0.95, 1.0]),
}


def headings(text: str) -> list[str]:
    return [line.rsplit(": ", 1)[1] for line in text.split("\n") if re.match(r"### \d\. ", line)]


def test_a_pass_is_said_in_the_first_paragraph(text):
    first = text.split("\n")[2]
    assert first.startswith("**Шаардлага хангасан: ") and "дөрвөн нөхцөл бүгд биелсэн" in first
    assert "хангаагүй" not in first
    assert headings(text) == ["биелсэн"] * 4
    assert not any(words in text for words in ev.FAILED_WORDS.values())


@pytest.mark.parametrize("failed", [*([name] for name in vn.CONDITIONS), ["sizes", "years"], list(vn.CONDITIONS)])
def test_a_walk_that_did_not_pass_names_what_failed(answer, failed):
    record = told(answer, lambda b: [FAILING[name](b) for name in failed])
    assert record["verdict"]["failed"] == failed
    text = shown(record)
    first = text.split("\n")[2]
    assert first.startswith("**Шаардлага хангаагүй: ") and f"дөрвөн нөхцөлийн {len(failed)} нь биелсэнгүй" in first
    assert f"Биелээгүй нь: {'; '.join(ev.FAILED_WORDS[name] for name in failed)}." in first
    assert "харуулахгүй, тоог нь өөрчилж дахин шалгахгүй" in first and "Шаардлага хангасан:" not in text
    assert headings(text) == ["биелээгүй" if name in failed else "биелсэн" for name in vn.CONDITIONS]
    assert not any(words in text for name, words in ev.FAILED_WORDS.items() if name not in failed)


def test_the_conditions_of_the_page_are_named_with_the_contracts_words():
    assert ev.FAILED_WORDS == {
        "average": "бүх өдрийн дундаж хувь тогтоосон хязгаарт байгаа нь батлагдаагүй",
        "sizes": "хөдөлгөөн бага, дунд, их үеийн аль нэгд хувь нь хязгаараас гарсан",
        "years": "хангалттай олон жилд хувь нь хязгаарт байгаагүй",
        "rivals": "өмнөх хүрээнүүдээс, эсвэл хуучирсан хэмжээтэй өөрөөсөө илүү нь батлагдаагүй"}  # fmt: skip
    assert tuple(ev.FAILED_WORDS) == vn.CONDITIONS


@pytest.mark.parametrize(("part", "where"), [
    ("recent", "2026 онд"), ("transfer", "серверийн эх үүсвэрийн үнээр шалгахад")])  # fmt: skip
@pytest.mark.parametrize("passed", [True, False])
def test_bad_figures_stand_in_the_first_paragraph_whatever_the_verdict(answer, part, where, passed):
    def first(counts: tuple[int, int, int]) -> str:
        def change(body):
            body[part].update(zip(("n", "inside68", "inside95"), counts))
            if not passed:
                FAILING["average"](body)

        return shown(told(answer, change)).split("\n")[2]

    for counts, words in (
        ((253, 102, 213), "253 хаалтаас 68%-ийн хүрээнд 102 (40.3%), 95%-ийн хүрээнд 213 (84.2%) нь багтсан: хүрээ "
                          "хэт нарийн байсан."),
        ((200, 160, 199), "200 хаалтаас 68%-ийн хүрээнд 160 (80.0%), 95%-ийн хүрээнд 199 (99.5%) нь багтсан: хүрээ "
                          "хэт өргөн байсан."),
        ((5000, 2899, 4800), "2,899 (57.98%)"),  # not 58.0%, which would be within the limits
    ):
        paragraph = first(counts)
        assert f"Анхаар: {where} " in paragraph and words in paragraph
        assert paragraph.startswith("**Шаардлага хангасан:" if passed else "**Шаардлага хангаагүй:")
    for counts in ((200, 116, 180), (200, 156, 200)):  # the limits themselves are not bad
        assert "Анхаар" not in first(counts)


def test_the_measured_figures_of_each_condition(answer, text):
    walk = answer["walk"]
    average = table(text, "### 1. Бүх өдрийн дунджаар: биелсэн")
    assert average == [
        [f"{band}%", f"{walk['n']:,}", f"{walk['inside' + band]:,} ({100 * walk['inside' + band] / walk['n']:.1f}%)",
         f"{100 * walk['interval' + band][0]:.1f}–{100 * walk['interval' + band][1]:.1f}%", limits, "тийм"]
        for band, limits in (("68", "64–72%"), ("95", "93–97%"))]  # fmt: skip
    sizes = table(text, "### 2. Хөдөлгөөн бага, дунд, их үед: биелсэн")
    assert [row[0] for row in sizes] == ["Бага", "Дунд", "Их"] and [row[-1] for row in sizes] == ["тийм"] * 3
    for row, part in zip(sizes, walk["sizes"].values()):
        assert row[1] == f"{part['n']:,}" and row[2].startswith(f"{part['inside68']:,} (")
        assert row[3].startswith(f"{part['inside95']:,} (")
    held, enough = vn.years_held(walk["by_year"])
    assert f"Ийм {enough} жилийн {held} нь ({100 * held / enough:.1f}%) хязгаарт байсан." in text
    assert "дор хаяж 75%-д" in text
    rivals = table(text, "### 4. Өөр хүрээтэй харьцуулахад: биелсэн")
    assert [row[0] for row in rivals] == [
        "Загвар 2, бүх түүх", "Загвар 2, сүүлийн 10 жил", "Энэ хүрээ өөрөө, 60 өдрийн өмнөх хэмжээтэй"]  # fmt: skip
    for row, rival in zip(rivals, walk["rivals"].values()):
        interval = "{:.3f}–{:.3f}".format(*rival["interval"])
        assert row[1:] == [f"{rival['n']:,}", f"{rival['ratio']:.3f}", interval, "тийм"]
    assert "58–78%" in text and "дор хаяж 90%" in text and "300-аас цөөн" in text


def test_a_figure_beside_a_limit_never_contradicts_its_verdict(answer):
    text = shown(told(answer, lambda b: [change(b) for change in FAILING.values()]))
    assert table(text, "### 1. Бүх өдрийн дунджаар: биелээгүй")[0][3:] == ["63.99–70.0%", "64–72%", "үгүй"]
    sizes = table(text, "### 2. Хөдөлгөөн бага, дунд, их үед: биелээгүй")
    assert sizes[0][2] == "2,899 (57.98%)" and [row[-1] for row in sizes] == ["үгүй", "тийм", "тийм"]
    rivals = table(text, "### 4. Өөр хүрээтэй харьцуулахад: биелээгүй")
    assert rivals[1][3:] == ["0.950–1.000", "үгүй"]
    near = told(answer, lambda b: b["walk"]["rivals"]["late"].update(interval=[0.95, 0.99996]))
    assert table(shown(near), "### 4. Өөр хүрээтэй харьцуулахад: биелсэн")[2][3:] == ["0.950–0.99996", "тийм"]


def test_a_third_or_a_year_with_few_days_is_not_judged(answer):
    def change(body):
        body["walk"]["sizes"]["large"] = {"n": 299, "inside68": 1, "inside95": 1}
        body["walk"]["sizes"]["middle"] = {"n": 0, "inside68": 0, "inside95": 0}
        first = next(iter(body["walk"]["by_year"].values()))
        first.update(n=19, inside68=2, inside95=3)

    text = shown(told(answer, change))
    sizes = table(text, "### 2. Хөдөлгөөн бага, дунд, их үед: биелсэн")
    assert [row[-1] for row in sizes] == ["тийм", "шүүгээгүй", "шүүгээгүй"] and sizes[1][1:4] == ["0", "0", "0"]
    assert table(text, "## Жил бүрээр")[0][1:] == ["19", "2", "3", "шүүгээгүй"]  # few cases: counts, no share


def test_the_report_has_every_judged_year_and_2026_apart(answer, text):
    rows, years = table(text, "## Жил бүрээр"), answer["walk"]["by_year"]
    assert [row[0] for row in rows] == list(years) and rows[-1][0] == "2025" and "2026" not in years
    for year, n, inside68, inside95, held in rows:
        cell = years[year]
        counts = [n, inside68.split(" ")[0], inside95.split(" ")[0]]
        assert counts == [str(cell[key]) for key in ("n", "inside68", "inside95")]
        if cell["n"] >= 20:
            share = cell["inside68"] / cell["n"]
            assert f"({100 * share:.1f}%)" in inside68 and held == ("тийм" if 0.58 <= share <= 0.78 else "үгүй")
    recent = answer["recent"]
    (row,) = table(text, "## 2026 он (дүгнэлтэд ороогүй)")
    assert row[0] == f"{vf.iso(recent['since'] // DAY)} – {vf.iso(recent['last'] // DAY)}"
    assert row[0].startswith("2026-01-01 – 2026-") and row[1] == str(recent["n"])
    assert row[2:] == [f"{recent[key]} ({100 * recent[key] / recent['n']:.1f}%)" for key in ("inside68", "inside95")]
    part = text.split("## 2026 он (дүгнэлтэд ороогүй)")[1].split("\n## ")[0]
    assert "сайн ч, муу ч байсан дүгнэлтийг өөрчлөхгүй" in part


def test_the_transfer_test_and_the_conversion_have_no_verdict(answer, text):
    moved, t = answer["transfer"], answer["conversion"]
    heading = "## binance XAUUSDT дээр шалгасан нь (туршилтын, дүгнэлтгүй)"
    (row,) = table(text, heading)
    assert row[0] == str(moved["n"]) and row[1].startswith(f"{moved['inside68']} (")
    assert row[3].startswith(f"{moved['inside95']} (")
    assert row[2] == "{:.1f}–{:.1f}%".format(*(100 * x for x in moved["interval68"])) and row[5:] == ["7", "9"]
    assert not {"тийм", "үгүй", "биелсэн", "биелээгүй"} & set(row)
    part = text.split("харьцуулсан тоо (дүгнэлтгүй)")[1].split("\n## ")[0]
    assert f"{t['pairs']} өдөр бүрд" in part and f"(медиан) {t['value']:.3f}." in part
    assert "Хүрээ энэ тоог хэрэглэдэггүй." in part
    few = shown(told(answer, lambda b: b.update(conversion={"value": None, "pairs": 99})))
    part = few.split("харьцуулсан тоо (дүгнэлтгүй)")[1].split("\n## ")[0]
    assert "99 буюу 100-аас цөөн тул тоо гаргаагүй" in part and "медиан" not in part
    bare = record_of(altered(answer, without_feed))
    assert "Энэ удаа хийгээгүй." in shown(bare) and "медиан" not in shown(bare) and "Лааны SHA-256" not in shown(bare)


def test_the_way_there_stands_beside_the_closes(answer, text):
    rows = table(text, "## Ханш бүх хугацаанд дотор байсан уу?")
    parts = (answer["walk"], answer["recent"], answer["transfer"])
    assert [row[0] for row in rows] == ["Түүхэн шалгалт (1979–2025 он)", "2026 он", "Серверийн эх үүсвэр"]
    for row, part in zip(rows, parts):
        assert [int(cell.split(" ")[0].replace(",", "")) for cell in row[1:]] == [
            part[key] for key in ("inside68", "stayed68", "inside95", "stayed95", "n_path")]
        assert f"({100 * part['stayed68'] / part['n_path']:.1f}%)" in row[2] and part["n_path"] < part["n"]
    assert len(table(shown(record_of(altered(answer, without_feed))), "## Ханш бүх хугацаанд дотор байсан уу?")) == 2


def test_the_report_says_what_a_pass_does_not_show_and_the_known_limits(text):
    """The figures typed into these lines are the pre-registration's own (sections 7 and 10)."""
    unseen = text.split("## Шаардлага хангасан ч юуг харуулахгүй вэ?")[1].split("\n## ")[0]
    for words in ("гурван сарын өмнөх хэмжээг хэрэглэсэн хүрээнээс илүү",
                  "хангалттай хурдан, бүрэн дагадаг гэсэн үг биш", "Өргөн нь 5%-иар", "20 өдөр хоцордог",
                  "зөвхөн талыг дагадаг", "жил бүрийн дүнг ч урьд нь харсан"):  # fmt: skip
        assert words in unseen, words
    limits = text.split("## Мэдэгдэж байгаа хязгаар")[1].split("\n## ")[0]
    for words in ("урьдчилж мэддэггүй", "40%, арван өдрийн дараа 54%, хорин өдрийн дараа 61%", "75%, 88%, 92%",
                  "1.5 дахин", "1.3 дахин", "баасан гарагийнх", "CME-ийнх", "яг адилхан хөдөлдөггүй"):  # fmt: skip
        assert words in limits, words
    flat = " ".join((REAL / f"{NAME}.md").read_text(encoding="utf-8").split())
    for sentence in (
        "The walk hardly sees a width that is 5% off. A size 20 days old, and a band that follows only half of the "
        "change, often pass too.",
        "the band follows the present better than one three months old",
        "the 68% band holds 40% on the first day, 54% after ten trading days, 61% after twenty",
        "the 95% band 75, 88, 92 and 93%",
        "widens the band 1.5 times the next day and still 1.3 times ten trading days later",
    ):  # fmt: skip
        assert sentence in flat, sentence


def test_the_words_of_the_report(text, answer):
    failed = shown(told(answer, lambda b: [change(b) for change in FAILING.values()]))
    for body in (text, failed, Path(ev.__file__).read_text(encoding="utf-8")):
        for word in ("сигнал", "баталгаатай", "зөв хүрээ"):
            assert word not in body.casefold(), word
    assert "дохио биш" in text and "Зорилт" not in text and "зорилт биш" in text and "зөвлөгөө биш" in text


def numbers(body) -> list[float]:
    if isinstance(body, dict):
        return [x for value in body.values() for x in numbers(value)]
    if isinstance(body, list):
        return [x for value in body for x in numbers(value)]
    return [body] if isinstance(body, float) else []


def test_report_and_record_hold_no_price_and_no_local_path(place, ground, answer, monkeypatch):
    place.answers(monkeypatch, answer, answer)
    assert place.run()[0] == 0
    record, text = (path.read_text(encoding="utf-8") for path in (place.out, place.report))
    assert max(numbers(json.loads(record))) < 2 < min(ground.closes)  # shares, ratios and sizes only
    shares = [float(found.replace(",", "")) for found in re.findall(r"\d[\d,]*\.\d+", text)]
    assert max(shares) <= 100 < min(ground.closes)
    for body in (record, text):
        assert str(ground.folder) not in body and not re.search(r"[A-Za-z]:[\\/]|[\\/]Users[\\/]", body)
    command = f"evaluate_volcone_now --file {vf.FILE_NAME} --csv candles.csv --source binance"
    assert f"    python -m backend.scripts.{command}" in text
    hashes = [ground.sha256, answer["prereg_sha256"], answer["candles"]["candles_sha256"]]
    for found in (*hashes, *json.loads(record)["code"].values()):
        assert f"`{found}`" in text


def test_the_command_and_the_default_names(place, ground, answer, monkeypatch):
    args = type("Args", (), {"file": Path("../evaluate_volcone_daily/x.csv"), "no_transfer": True, "csv": None,
                             "store": None, "source": "binance", "symbol": "XAUUSDT"})  # fmt: skip
    assert ev.shown_command(args, ev.DEFAULT_OUT, ev.ROOT.parent / "a folder" / "my report.md") == (
        "python -m backend.scripts.evaluate_volcone_now --file ../evaluate_volcone_daily/x.csv --no-transfer "
        '--out data/volcone_now_record.json --report "my report.md"')
    assert ev.DEFAULT_OUT == ev.ROOT / "data" / "volcone_now_record.json" and ev.DEFAULT_FILE.name == vf.FILE_NAME
    monkeypatch.setattr(ev, "REPORT_DIR", place.data)
    place.answers(monkeypatch, answer, answer)
    given = ["--file", str(ground.file), "--out", str(place.out), "--csv", str(ground.csv)]
    assert ev.main(given, now=lambda: float(NOW)) == 0
    assert sorted(place.files()) == ["2026-10-12-volcone-now-backtest.md", place.out.name]


# --- before the freeze: hashes and counts -----------------------------------------------------------------------------


def test_the_hash_lines_make_the_owners_freeze(tmp_path, ground, monkeypatch, capsys, no_figures):
    folder = tmp_path / "prereg"
    folder.mkdir()
    ground.freeze(folder)
    sums = folder / f"{NAME}.sha256"
    sums.unlink()
    monkeypatch.setattr(pr, "FOLDER", folder)
    assert pr.state() == (None, "no_prereg")
    assert ev.main(["--hashes"], now=lambda: float(NOW)) == 0
    printed = capsys.readouterr().out
    assert printed.endswith("\n# frozen 2026-10-12 09:00:00 UTC\n") and not sums.exists()
    sums.write_text(printed, encoding="utf-8")
    assert pr.state() == (None, "prereg_changed")  # what is printed is no freeze by itself: the owner adds his line
    lines = [line for line in printed.splitlines() if not line.startswith("#")]
    assert [line.split("  ")[1] for line in lines] == [f"{NAME}.md", f"{NAME}.json"]
    sums.write_text(printed + f"frozen {FROZEN}\n", encoding="utf-16")  # Windows PowerShell's > writes this
    assert pr.state()[1] is None and pr.frozen_at() == FROZEN_AT
    (folder / f"{NAME}.addendum-1.md").write_text("An addendum.\n", encoding="utf-8")
    assert ev.main(["--hashes"]) == 0 and f"  {NAME}.addendum-1.md\n" in capsys.readouterr().out


def test_no_hash_line_is_given_for_a_json_that_does_not_describe_the_code(tmp_path, ground, monkeypatch, capsys):
    folder = tmp_path / "prereg"
    folder.mkdir()
    ground.freeze(folder)
    monkeypatch.setattr(pr, "FOLDER", folder)
    edit_json(folder, lambda body: body["code"].update({"backend/app/core/volcone_now.py": "0" * 64}))
    code, out = ev.main(["--hashes"]), capsys.readouterr().out
    assert refused((code, out)) == "code_changed" and f"  {NAME}" not in out
    (folder / f"{NAME}.json").unlink()
    assert refused((ev.main(["--hashes"]), capsys.readouterr().out)) == "prereg_unreadable"


def test_the_counts_need_no_freeze_and_nothing_from_a_price(tmp_path, ground, monkeypatch, capsys, no_figures):
    def counts(raw: bytes) -> tuple[int, list[str]]:
        path = tmp_path / "file.csv"
        path.write_bytes(raw)
        code = ev.main(["--counts", "--file", str(path)], now=lambda: float(NOW))
        return code, capsys.readouterr().out.splitlines()

    monkeypatch.setattr(pr, "FOLDER", tmp_path)  # nothing is frozen here
    code, lines = counts(ground.raw)
    assert code == 0 and lines[0] == f"sha256: {ground.sha256} (the registered file)"
    assert lines[1] == f"used: {len(ground.used):,}, 1974-12-31 to {vf.iso(ground.used[-1])}"
    assert lines[2:] == [f"{name}: {count:,} (registered: {count:,})" for name, count in ground.expected.items()]
    # other prices on the same dates give the same lines
    code, other = counts(export({day: (100 + n % 7, 100 + n % 7, 120.0, 90.0) for n, day in enumerate(ground.rows)}))
    assert code == 0 and "NOT the registered file" in other[0]
    assert other[1:] == [line.split(" (registered")[0] for line in lines[1:]]
    monkeypatch.setattr(vn, "EXPECTED", {**ground.expected, "late": 1})
    code, lines = counts(ground.raw)
    assert refused((code, "\n".join(lines) + "\n")) == "other_origins"
    assert refused((ev.main(["--counts", "--file", str(tmp_path / "none")]), capsys.readouterr().out)) == "no_file"
    code, lines = counts(b"<html>")
    assert refused((code, "\n".join(lines) + "\n")) == "header"


def test_the_ways_of_calling_that_exclude_each_other(capsys):
    for flags in (["--no-transfer", "--store", "x"], ["--csv", "x", "--store", "y"], ["--hashes", "--counts"]):
        with pytest.raises(SystemExit) as stopped:
            ev.main(flags)
        assert stopped.value.code == 2
    capsys.readouterr()


def test_the_names_the_words_rest_on():
    assert tuple(ev.SIZE_WORDS) == vn.THIRDS and tuple(ev.RIVAL_WORDS) == vn.RIVALS
    assert set(ev.SIDE_WORDS) == {"narrow", "wide"}
    assert set(pr.CODE) < set(ev.CODE_FILES) and len(set(ev.CODE_FILES)) == len(ev.CODE_FILES)
    assert all((ev.ROOT / name).is_file() for name in ev.CODE_FILES)
    assert {"backend/app/core/candles.py", "backend/app/volcone_daily_service.py", "backend/app/volcone_daily_prereg.py",
            "backend/app/e1_prereg.py"} <= set(ev.CODE_FILES)  # what the listed ones rest on  # fmt: skip
    assert ev.WORKER[1:] == ["-m", "backend.scripts.evaluate_volcone_now"]
    assert dt.date(2026, 4, 3) in CLOSED_DATES  # Good Friday: the holiday between the first size and the freeze
