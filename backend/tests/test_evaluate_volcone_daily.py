"""backend/scripts/evaluate_volcone_daily.py: the registered back-test of the cone's model version 2.

Every price here is invented and every file lies in a temporary folder: the owner's daily file is never opened, and the
real pre-registration is only copied. The copy is frozen inside the test, with an invented file as "the registered one".
"""

from __future__ import annotations

import bisect
import hashlib
import json
import os
import re
import shutil
import sys
from pathlib import Path

import numpy as np
import pytest

from backend.app import volcone_daily_file as vf
from backend.app import volcone_daily_prereg as pr
from backend.app import volcone_store
from backend.app.core import volcone as v1
from backend.app.core import volcone_daily as vd
from backend.scripts import evaluate_volcone_daily as ev
from backend.tests.test_volcone_daily import DAY, m15, number, slow_band, slow_end, slow_settle, slow_trading, utc
from backend.tests.test_volcone_daily import dt, weekdays
from backend.tests.test_volcone_daily_file import export
from backend.tests.test_volcone_daily_prereg import JSON, MD, NAME, edit_json, freeze

FROZEN = "2026-03-31 10:00:00 UTC"
FROZEN_AT = utc(2026, 3, 31, 10)
NOW = utc(2026, 4, 20, 9)
CRASH = -1073741819 if os.name == "nt" else 139  # what Windows gives for an access violation: 0xC0000005
CRASH_WORDS = "exit code 3221225477 (0xC0000005)" if os.name == "nt" else "exit code 139"
ANCHOR_HOLE, PATH_HOLE = utc(2026, 1, 14, 3, 45), utc(2026, 2, 10, 12)
SERIES = [(horizon, lookback) for horizon in vd.HORIZONS for lookback in vd.LOOKBACK_DAYS]

# A process of its own that runs the script on the invented "registered" file. It notes its number and its process id.
CHILD = """
import json, os, sys
from pathlib import Path
from backend.app import volcone_daily_prereg as pr
from backend.app.core import volcone_daily as vd
given = json.loads(sys.argv[1])
vd.REGISTERED_SHA256, vd.EXPECTED_ORIGINS, pr.FOLDER = given["sha256"], given["origins"], Path(given["folder"])
with open(given["log"], "a") as log:
    log.write(f"{os.getpid()}\\n")
from backend.scripts import evaluate_volcone_daily as ev
raise SystemExit(ev.main(sys.argv[2:]))
"""
# A process that only plays one: for call number n it says and does what the plan holds.
PLAYED = """
import json, os, sys
from pathlib import Path
plan, log = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")), Path(sys.argv[2])
with open(log, "a") as stream:
    stream.write("x")
said, wrong, code = plan[len(log.read_text()) - 1]
sys.stdout.write(said); sys.stdout.flush()
sys.stderr.write(wrong); sys.stderr.flush()
os._exit(code)
"""


def daily_rows() -> dict[int, tuple[float, float, float, float]]:
    """An invented row on every second weekday from the first close to 2026-03-30: (close, open, high, low)."""
    days = weekdays((number(dt.date(2026, 3, 30)) - number(dt.date(1974, 12, 31))) * 5 // 7 + 3)
    days = days[days <= number(dt.date(2026, 3, 30))][::-1][::2][::-1]
    if days[0] != number(dt.date(1974, 12, 31)):
        days = np.concatenate([[number(dt.date(1974, 12, 31))], days])
    rng = np.random.default_rng(8)
    level = 0.0
    rows = {}
    for n, day in enumerate(days.tolist()):
        level = 0.999 * level + float(rng.standard_normal()) * (0.012 if n % 900 < 450 else 0.007)
        close = round(700 * float(np.exp(level)), 2)
        rows[day] = (close,) * 4 if n % 211 == 5 else (close, close, round(close * 1.004, 2), round(close * 0.996, 2))
    return rows


def slow_origins(days: list[int], k: int, years10: bool) -> int:
    """The availability rule from the words: 1,000 returns, 200 windows that share no day, a ten-year span."""
    count = 0
    for i in range(0, len(days) - k, k):
        first = 0
        if years10:
            if days[0] > days[i] - 3652:
                continue
            first = bisect.bisect_left(days, days[i] - 3652)
        rows = i - first + 1
        count += rows - k >= 1000 and (rows - 1) // k >= 200
    return count


class Ground:
    """The frozen copy, the invented registered file and its candles; what every run of these tests stands on."""

    def __init__(self, folder: Path, patch: pytest.MonkeyPatch) -> None:
        self.prereg = folder / "prereg"
        self.prereg.mkdir()
        self.rows = daily_rows()
        self.raw = export(self.rows)
        self.file = folder / vf.FILE_NAME
        self.file.write_bytes(self.raw)
        used = sorted(self.rows)[:-1]
        self.origins = {h: {lb: slow_origins(used, k, lb == "10y") for lb in vd.LOOKBACK_DAYS} for h, k in vd.HORIZONS.items()}
        self.sha256 = hashlib.sha256(self.raw).hexdigest()
        self.frame = m15(utc(2025, 12, 12), 125, drop=(ANCHOR_HOLE, PATH_HOLE))
        self.csv = folder / "candles.csv"
        self.frame.to_csv(self.csv, index=False)
        patch.setattr(vd, "REGISTERED_SHA256", self.sha256)
        patch.setattr(vd, "EXPECTED_ORIGINS", self.origins)
        self.freeze(self.prereg)
        patch.setattr(pr, "FOLDER", self.prereg)

    def freeze(self, folder: Path) -> Path:
        """The real text and .json with the constants as they are now, frozen."""
        for path in (MD, JSON):
            shutil.copyfile(path, folder / path.name)
        edit_json(folder, lambda body: body.update(constants=pr.constants()))
        freeze(folder, f"frozen {FROZEN}")
        return folder

    def worker(self, log: Path) -> list[str]:
        given = {"sha256": self.sha256, "origins": self.origins, "folder": str(self.prereg), "log": str(log)}
        return [sys.executable, "-c", CHILD, json.dumps(given)]


@pytest.fixture(scope="module")
def ground(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        yield Ground(tmp_path_factory.mktemp("registered"), patch)


@pytest.fixture(scope="module")
def answer(ground) -> dict:
    """What one calculation gives, worked out in this process and read back from JSON."""
    args = type("Args", (), {"no_transfer": False, "csv": [ground.csv], "store": None, "source": "binance", "symbol": "XAUUSDT"})
    candles = ev.candles_of(args, FROZEN_AT)
    file = vf.parse(ground.raw, today=NOW // DAY)
    return json.loads(json.dumps(ev.work_out(pr.state()[0], FROZEN_AT, file, candles), allow_nan=False))


class Place:
    """An empty data folder with the paths of one run; ``run`` gives (exit code, output)."""

    def __init__(self, folder: Path, ground: Ground, capsys) -> None:
        self.ground, self.capsys = ground, capsys
        self.data = folder / "place"
        self.data.mkdir()
        self.out, self.report = self.data / "volcone_daily_record.json", self.data / "report.md"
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

    def answers(self, patch, *answers) -> None:
        """The two processes answer this (and the slow count of the origins, which has its own tests, is given)."""
        waiting = list(answers)

        def played(given):
            self.asked.append(list(given))
            return waiting.pop(0)

        patch.setattr(ev, "run_walk", played)
        if vd.EXPECTED_ORIGINS == self.ground.origins:
            patch.setattr(ev, "origins_by_dates", lambda daily: self.ground.origins)


@pytest.fixture
def place(tmp_path, ground, capsys) -> Place:
    return Place(tmp_path, ground, capsys)


def refused(result: tuple[int, str]) -> str:
    code, out = result
    assert code == 2 and out.endswith("Nothing was written.\n"), out
    return re.search(r"^REFUSED \((\w+)\): ", out, re.M).group(1)


def altered(answer: dict, change) -> dict:
    body = json.loads(json.dumps(answer))
    change(body)
    return body


@pytest.fixture
def no_figures(monkeypatch):
    """Any step towards a figure fails the test: a refusal must come first."""

    def never(*args, **kwargs):
        raise AssertionError("a figure would have been worked out")

    monkeypatch.setattr(vd, "returns_model", never)
    monkeypatch.setattr(vd, "tally", never)
    monkeypatch.setattr(ev, "run_walk", never)
    monkeypatch.setattr(ev, "work_out", never)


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
        monkeypatch.setattr(vd, "MIN_SEPARATE", 100)
    else:
        monkeypatch.setitem(pr.LOADED, "backend/app/core/volcone_daily.py", "0" * 64)
    monkeypatch.setattr(pr, "FOLDER", folder)
    monkeypatch.setattr(vf, "read_bytes", lambda path: pytest.fail("the daily file was opened"))
    expected = {"no_time": "prereg_changed", "old_process": "code_changed"}.get(reason, reason)
    code, out = place.run()
    assert refused((code, out)) == expected and place.files() == {}
    words = {"no_prereg": "is not frozen", "prereg_changed": f"{NAME}.md has SHA-256", "no_time": "no 'frozen <UTC time>' line",
             "code_changed": "a constant of core/volcone_daily.py differs", "old_process": "restart it"}[reason]
    assert words in out
    # the process that does the calculation checks for itself
    assert ev.main([ev.ONE_WALK, "--file", str(ground.file), "--no-transfer"]) == 2
    assert json.loads(place.capsys.readouterr().out)["refused"][0] == expected


def test_the_real_pre_registration_is_refused_until_the_owner_freezes_it(tmp_path, capsys, monkeypatch, no_figures):
    if (MD.parent / f"{NAME}.sha256").exists():
        pytest.skip("the owner has frozen it")
    monkeypatch.setattr(pr, "FOLDER", MD.parent)
    monkeypatch.setattr(vf, "read_bytes", lambda path: pytest.fail("the daily file was opened"))
    assert refused((ev.main(["--out", str(tmp_path / "r.json")]), capsys.readouterr().out)) == "no_prereg"
    assert list(tmp_path.iterdir()) == []


def test_a_freeze_in_the_future_is_refused(tmp_path, place, ground, monkeypatch, no_figures):
    """Local time written as UTC, for instance: the transfer test would take windows of the forward log."""
    folder = tmp_path / "prereg"
    folder.mkdir()
    ground.freeze(folder)
    freeze(folder, "frozen 2026-04-20 09:00:01 UTC")
    monkeypatch.setattr(pr, "FOLDER", folder)
    code, out = place.run()
    assert refused((code, out)) == "frozen_later" and "2026-04-20 09:00:01 UTC" in out and place.files() == {}


def test_the_script_calls_itself_and_that_process_checks_the_freeze_too(tmp_path):
    """The command as it is used for real, on this checkout's own pre-registration and a file that is not there."""
    with pytest.raises(ev.Refused) as refusal:
        ev.run_walk(["--file", str(tmp_path / "none.csv"), "--no-transfer"])
    expected = "no_file" if (MD.parent / f"{NAME}.sha256").exists() else "no_prereg"
    assert refusal.value.code == expected, (
        "frozen_later: the time in the .sha256's `frozen` line has not come yet; local time written as UTC? (docs/DEPLOY.md, step 4)"
        if refusal.value.code == "frozen_later" else f"{refusal.value.code}: {refusal.value}"
    )


def test_only_the_registered_bytes_are_taken(place, ground, no_figures):
    other = place.data.parent / "other.csv"
    day = sorted(ground.rows)[100]
    close, opened, high, low = ground.rows[day]
    newer = {**ground.rows, max(ground.rows) + 1: ground.rows[max(ground.rows)]}
    for raw in (export({**ground.rows, day: (close, opened, high + 0.01, low)}), export(newer), ground.raw + b"\n", b""):
        other.write_bytes(raw)
        assert refused(place.run(file=other)) == "other_file"
        assert ev.main([ev.ONE_WALK, "--file", str(other), "--no-transfer"]) == 2
        assert json.loads(place.capsys.readouterr().out)["refused"][0] == "other_file"
    assert refused(place.run(file=other.with_name("none.csv"))) == "no_file"
    assert place.files() == {}


def test_a_refusal_of_the_loader_is_passed_on(ground):
    with pytest.raises(ev.Refused) as refusal:
        ev.registered_file(ground.file, utc(2026, 1, 1))  # this PC's clock is behind the file
    assert refusal.value.code == "future_date"
    assert ev.registered_file(ground.file, NOW).sha256 == ground.sha256


def test_candles_that_cannot_be_read_stop_the_run_before_any_figure(tmp_path, place, ground, no_figures):
    store = tmp_path / "volcone_candles.db"
    assert refused(place.run("--store", str(store), transfer=False)) == "no_candles" and not store.exists()
    filled = volcone_store.CandleStore(store, ("tradingview", "XAUUSD"))
    filled.add_live(ground.frame.iloc[:50], NOW)
    filled.close()
    code, out = place.run("--store", str(store), transfer=False)  # another feed's candles
    assert refused((code, out)) == "no_candles" and "--no-transfer" in out
    bad = tmp_path / "bad.csv"
    for text in ("", "time,open\n1,2\n", "time,open,high,low,close\n900,1,1,2,1\n"):
        bad.write_text(text, encoding="utf-8")
        assert refused(place.run("--csv", str(bad), transfer=False)) == "no_candles"
    bad.write_bytes(b"SQLite format 3\x00" + b"\xff" * 200)
    assert refused(place.run("--store", str(bad), transfer=False)) == "no_candles"
    assert place.files() == {}


def test_candles_without_one_window_before_the_freeze_stop_the_run(tmp_path, place, ground, answer, no_figures):
    """The test was asked for: leaving it out without a word would replace a stored transfer part by nothing."""
    place.out.write_text(json.dumps(ev.build_record(answer, NOW)), encoding="utf-8")
    kept = place.files()
    after = ground.frame[ground.frame["time"] >= FROZEN_AT].reset_index(drop=True)
    first = vd.next_origin("1d", FROZEN_AT - 3 * DAY)
    assert vd.end_time(first, 1) < FROZEN_AT < vd.end_time(first, 2)
    parts = {"all after it": after, "one window cut short": ground.frame[(ground.frame["time"] >= first - 900)
                                                                       & (ground.frame["time"] + 900 < first + DAY)]}
    for name, frame in parts.items():
        path = tmp_path / "part.csv"
        frame.to_csv(path, index=False)
        code, out = place.run("--csv", str(path), transfer=False)
        assert refused((code, out)) == "no_windows" and "--no-transfer" in out and place.files() == kept, name
        # the process that does the calculation checks for itself
        assert ev.main([ev.ONE_WALK, "--file", str(ground.file), "--csv", str(path)], now=lambda: float(NOW)) == 2
        assert json.loads(place.capsys.readouterr().out)["refused"][0] == "no_windows"
    # the server's store: only the verified range that holds the newest candle is read, and it may begin after the freeze
    store = volcone_store.CandleStore(tmp_path / "volcone_candles.db", ("binance", "XAUUSDT"))
    early = ground.frame[ground.frame["time"] < FROZEN_AT - DAY]
    for part in (early, after):
        store.add_history(part, (int(part["time"].iloc[0]), int(part["time"].iloc[-1]) + 900), NOW)
    store.close()
    assert refused(place.run("--store", str(tmp_path / "volcone_candles.db"), transfer=False)) == "no_windows"
    assert place.files() == kept
    whole = ground.frame[(ground.frame["time"] >= first - 900) & (ground.frame["time"] < first + DAY)]
    args = type("Args", (), {"no_transfer": False, "csv": [tmp_path / "part.csv"], "store": None, "source": "x", "symbol": "y"})
    whole.to_csv(tmp_path / "part.csv", index=False)
    assert len(ev.candles_of(args, FROZEN_AT).frame) == len(whole)  # one whole window is enough


def test_other_numbers_of_origins_stop_the_run(tmp_path, place, ground, answer, monkeypatch):
    wrong = {**ground.origins, "5d": {**ground.origins["5d"], "10y": ground.origins["5d"]["10y"] + 1}}
    monkeypatch.setattr(vd, "EXPECTED_ORIGINS", wrong)
    folder = tmp_path / "prereg"
    folder.mkdir()
    monkeypatch.setattr(pr, "FOLDER", ground.freeze(folder))
    place.answers(monkeypatch)  # no calculation is started
    assert refused(place.run()) == "other_origins" and place.asked == [] and place.files() == {}


def test_the_origins_come_from_the_dates_alone(ground, monkeypatch):
    daily = vf.parse(ground.raw, today=NOW // DAY).daily
    walked, given = vd.walk, []
    monkeypatch.setattr(vd, "walk", lambda blank, **kwargs: given.append(blank) or walked(blank, **kwargs))
    assert ev.origins_by_dates(daily) == ground.origins
    for blank in given:  # the model is never asked with a price of the file, so it cannot work out a figure of it
        assert all(len(set(column.tolist())) == 1 for column in (blank.high, blank.low, blank.close, blank.logc))
    assert min(count for by_lookback in ground.origins.values() for count in by_lookback.values()) > 500


def test_nothing_but_a_record_of_this_back_test_is_ever_overwritten(place, answer, monkeypatch, no_figures):
    version1 = json.dumps({"kind": "volcone_backtest", "version": 1, "model_version": 1, "series": {}}).encode()
    good = ev.build_record(answer, NOW)
    for raw in (
        version1, b"", b"half a rec", b"[]", b"\xff\xfe", json.dumps(altered(good, lambda b: b.pop("prereg_sha256"))).encode(),
        json.dumps({**good, "model_version": 3}).encode(), json.dumps({**good, "data": {"sha256": "0" * 64}}).encode(),
        json.dumps(altered(good, lambda b: b["series"]["1d"]["all"]["walk"].update(n=1))).encode(),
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


# --- twice, and written only when both agree ----------------------------------------------------------------------------


def test_the_whole_run_in_two_processes(tmp_path, place, ground, answer, monkeypatch):
    log = tmp_path / "log.txt"
    monkeypatch.setattr(ev, "WORKER", ground.worker(log))
    code, out = place.run()
    assert code == 0, out
    pids = log.read_text().split()
    assert len(pids) == len(set(pids)) == 2 and str(os.getpid()) not in pids
    assert sorted(place.files()) == [place.report.name, place.out.name]
    record = json.loads(place.out.read_text(encoding="utf-8"))
    assert record == ev.build_record(answer, NOW)  # the same as worked out in this process
    assert vd.check_record(record, prereg=pr.state()[0]) is None
    assert {key: record[key] for key in ("kind", "version", "model", "model_version", "frozen_at", "generated_at")} == {
        "kind": "volcone_daily_backtest", "version": 1, "model": "volcone-daily", "model_version": 2, "frozen_at": FROZEN_AT,
        "generated_at": NOW}  # fmt: skip
    assert record["data"] == {"source": "investing.com", "symbol": "XAU/USD", "timeframe": "D1", "sha256": ground.sha256,
                              "rows": len(ground.rows), "used_rows": len(ground.rows) - 1, "sunday_rows": 0,
                              "first_date": "1974-12-31", "last_date": vf.iso(sorted(ground.rows)[-2]), "first_year": 1975}
    pinned = json.loads(JSON.read_text(encoding="utf-8"))["code"]
    assert all(record["code"][name] == pinned[name] for name in pr.CODE) and set(record["code"]) == set(ev.CODE_FILES)
    assert set(record["transfer"]) == {"source", "symbol", "timeframe", "from", "until", "candles", "candles_sha256"}
    for horizon, lookback in SERIES:
        part = record["series"][horizon][lookback]
        assert set(part) == {"walk", "transfer"} and part["walk"]["n"] == ground.origins[horizon][lookback]
        assert part["walk"]["block"] == "year" and part["walk"]["verdict68"] in ev.VERDICT_WORDS
        assert vd.transfer_of(record, horizon, lookback, feed=("binance", "XAUUSDT"))["available"]
        assert vd.transfer_of(record, horizon, lookback, feed=("tradingview", "XAUUSD"))["reason"] == "other_feed"


def test_the_walk_is_the_models_walk_tallied_by_year(ground, answer):
    daily = vf.parse(ground.raw, today=NOW // DAY).daily
    for horizon, lookback in SERIES:
        rows = vd.walk(daily, horizon=horizon, lookback=lookback)
        part = answer["series"][horizon][lookback]["walk"]
        assert part == json.loads(json.dumps(vd.tally(rows, block="year")))
        assert part["inside68"] == sum(r["edges"]["p16"] <= r["close_price"] <= r["edges"]["p84"] for r in rows)
        assert part["n_path"] < part["n"]  # the rows with one price


@pytest.mark.parametrize("change", [
    lambda b: b["series"]["5d"]["10y"]["walk"].update(inside95=b["series"]["5d"]["10y"]["walk"]["inside95"] + 1),
    lambda b: b["rows_sha256"].update(walk="0" * 64),  # one edge differs in its last digit: the counts are the same
    lambda b: b["series"]["1d"]["all"]["transfer"].update(n=1), lambda b: b["transfer"].update(candles_sha256="0" * 64),
    lambda b: b.update(prereg_sha256="0" * 64), lambda b: b["data"].update(rows=1),
])  # fmt: skip
def test_two_unequal_calculations_write_nothing(place, answer, monkeypatch, change):
    for pair in ((answer, altered(answer, change)), (altered(answer, change), answer)):
        place.answers(monkeypatch, *pair)
        code, out = place.run()
        assert refused((code, out)) == "walks_differ" and place.files() == {}
        assert not re.search(r"\b\d{3,}", out.split("REFUSED")[1])  # the names of the parts, no figure


@pytest.mark.parametrize("change, code", [
    (lambda b: b.update(prereg_sha256="0" * 64), "changed_meanwhile"), (lambda b: b.update(frozen_at=1), "changed_meanwhile"),
    (lambda b: b["data"].update(rows=1), "changed_meanwhile"),
    (lambda b: b["series"]["1d"]["all"]["walk"].update(n=b["series"]["1d"]["all"]["walk"]["n"] - 1), "invalid_record"),
    (lambda b: b["series"]["5d"]["all"]["walk"].update(interval68=None, verdict68=None), "invalid_record"),
])  # fmt: skip
def test_two_equal_answers_that_cannot_be_write_nothing(place, answer, monkeypatch, change, code):
    both = altered(answer, change)
    place.answers(monkeypatch, both, both)
    assert refused(place.run()) == code and place.files() == {}


def test_a_crash_of_either_process_is_a_refusal_with_its_exit_code(tmp_path, place, answer, monkeypatch):
    good = [json.dumps(answer), "", 0]
    plans = {
        "the first crashes": ([["", "", CRASH]], CRASH_WORDS, 1),
        "the second crashes": ([good, ["", "", CRASH]], CRASH_WORDS, 2),
        "a crash after the answer": ([good, [json.dumps(answer), "", CRASH]], CRASH_WORDS, 2),
        "a crash in the middle of the answer": ([good, [json.dumps(answer)[:500], "", CRASH]], CRASH_WORDS, 2),
        "a Python error": ([["", "Traceback\n  a line\nMemoryError\n", 1]], "exit code 1 and no result (MemoryError)", 1),
        "no answer": ([["", "", 0]], "exit code 0 and no result", 1),
        "half an answer": ([[json.dumps(answer)[:500], "", 0]], "exit code 0 and no result", 1),
    }
    for name, (plan, words, calls) in plans.items():
        (tmp_path / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
        log = tmp_path / f"{name}.log"
        monkeypatch.setattr(ev, "WORKER", [sys.executable, "-c", PLAYED, str(tmp_path / "plan.json"), str(log)])
        code, out = place.run()
        assert refused((code, out)) == "walk_crashed" and words in out, (name, out)
        assert len(log.read_text()) == calls and place.files() == {}, name


def test_a_refusal_of_a_process_is_passed_on_and_a_hanging_one_is_ended(tmp_path, place, monkeypatch):
    (tmp_path / "plan.json").write_text(json.dumps([[json.dumps({"refused": ["no_candles", "words"]}), "", 2]]), encoding="utf-8")
    monkeypatch.setattr(ev, "WORKER", [sys.executable, "-c", PLAYED, str(tmp_path / "plan.json"), str(tmp_path / "log")])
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
    args = [*one, ev.ONE_WALK]
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ev, "work_out", lambda *given: {"asked": len(given)})
    assert ev.main(args) == 0 and json.loads(place.capsys.readouterr().out) == {"asked": 4}


def test_an_interlock_that_closes_during_the_run_writes_nothing(tmp_path, place, ground, answer, monkeypatch):
    folder = tmp_path / "prereg"
    folder.mkdir()
    monkeypatch.setattr(pr, "FOLDER", ground.freeze(folder))
    md = folder / f"{NAME}.md"

    def edited(given):
        md.write_bytes(md.read_bytes() + b"\n")
        return answer

    monkeypatch.setattr(ev, "run_walk", edited)
    assert refused(place.run()) == "prereg_changed" and place.files() == {}


# --- a repeat ------------------------------------------------------------------------------------------------------------


def test_a_repeat_must_give_the_stored_walk(place, answer, monkeypatch):
    place.answers(monkeypatch, answer, answer)
    assert place.run()[0] == 0
    first = place.files()
    # the same walk: the record is written again, with its new time
    place.answers(monkeypatch, answer, answer)
    code, out = place.run(now=NOW + DAY)
    assert code == 0 and "transfer part was another one" not in out
    second = json.loads(place.out.read_text(encoding="utf-8"))
    assert second == {**json.loads(first[place.out.name]), "generated_at": NOW + DAY}
    # another walk, both processes agreeing in it: never over the stored one

    def one_hit_less(body):
        part = body["series"]["1d"]["10y"]["walk"]
        year = next(y for y in part["by_year"].values() if y["inside68"] < y["inside95"])
        year["inside95"] -= 1
        part["inside95"] -= 1

    kept = place.files()
    other = altered(answer, one_hit_less)
    assert vd.check_record(ev.build_record(other, NOW), prereg=pr.state()[0]) is None  # a record that could be
    place.answers(monkeypatch, other, other)
    assert refused(place.run()) == "another_walk" and place.files() == kept


def test_a_stored_walk_counts_whatever_key_it_carries(tmp_path, place, answer, monkeypatch):
    """A text frozen again gets another key and time, but the calculation is the same one: the walk must not change."""
    old = altered(ev.build_record(answer, 1), lambda b: b.update(prereg_sha256="a" * 64, frozen_at=FROZEN_AT - DAY))
    place.out.write_text(json.dumps(old), encoding="utf-8")
    place.answers(monkeypatch, answer, answer)
    assert place.run()[0] == 0
    assert json.loads(place.out.read_text(encoding="utf-8"))["prereg_sha256"] == pr.state()[0] != "a" * 64
    old["series"]["5d"]["all"]["walk"]["stayed68"] -= 1
    place.out.write_text(json.dumps(old), encoding="utf-8")
    kept = place.files()
    place.answers(monkeypatch, answer, answer)
    assert refused(place.run()) == "another_walk" and place.files() == kept


def test_a_freeze_time_edited_after_the_run_is_refused(tmp_path, place, ground, answer, monkeypatch):
    """The time is no part of the key: an edited line would move the end of the transfer test under the same key."""
    place.out.write_text(json.dumps(ev.build_record(answer, NOW)), encoding="utf-8")
    kept = place.files()
    folder = tmp_path / "prereg"
    folder.mkdir()
    ground.freeze(folder)
    key = pr.state(folder)[0]
    freeze(folder, "frozen 2026-03-30 10:00:00 UTC")
    assert pr.state(folder)[0] == key
    monkeypatch.setattr(pr, "FOLDER", folder)
    place.answers(monkeypatch)  # no calculation is started
    code, out = place.run()
    assert refused((code, out)) == "other_freeze" and place.files() == kept
    assert "2026-03-31 10:00:00 UTC" in out and "2026-03-30 10:00:00 UTC" in out  # to the second: a small edit must show


def test_the_exploratory_part_may_change_and_never_spoils_the_walk(place, answer, monkeypatch):
    place.answers(monkeypatch, answer, answer)
    assert place.run()[0] == 0

    def without(body):
        body["transfer"] = None
        for horizon, lookback in SERIES:
            body["series"][horizon][lookback]["transfer"] = None

    bare = altered(answer, without)
    place.answers(monkeypatch, bare, bare)
    code, out = place.run("--no-transfer", transfer=False)
    assert code == 0 and "transfer part was another one and is replaced" in out and place.asked[-1][-1] == "--no-transfer"
    record = json.loads(place.out.read_text(encoding="utf-8"))
    assert record["transfer"] is None
    assert vd.transfer_of(record, "1d", "all", feed=("binance", "XAUUSDT"))["reason"] == "not_measured"
    assert "Энэ удаа хийгээгүй." in place.report.read_text(encoding="utf-8")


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
    assert json.loads(place.out.read_text(encoding="utf-8"))["generated_at"] == NOW + DAY


# --- the transfer test ----------------------------------------------------------------------------------------------------


def slow_starts(k: int, before: int) -> list[int]:
    """04:00 UTC of the trading days (every fifth for k = 5) from 2025-12-15 whose window ends before a moment."""
    days = [dt.date(2025, 12, 15) + dt.timedelta(days=n) for n in range(200)]
    days = [day for day in days if slow_trading(day)][::k]
    return [t for t in (number(day) * DAY + 14400 for day in days) if slow_end(t, k) < before]


def moved(ground: Ground, frame, frozen_at: float = FROZEN_AT, stop: int | None = None) -> dict:
    daily = vf.parse(ground.raw, today=NOW // DAY).daily
    stop = min(int(frame["time"].iloc[-1]) + 900 if stop is None else stop, int(frozen_at))
    candles = ev.Candles("binance", "XAUUSDT", frame[frame["time"] + 900 <= stop].reset_index(drop=True), stop)
    return ev.transfer_rows(daily, candles, frozen_at)


def test_the_transfer_test_equals_a_slow_one_from_the_words(ground):
    rows = moved(ground, ground.frame)
    used = sorted(ground.rows)[:-1]
    closes = [ground.rows[day][0] for day in used]
    price = dict(zip(ground.frame["time"].tolist(), ground.frame["close"].tolist()))
    seen = set()
    for horizon, k in vd.HORIZONS.items():
        for lookback in vd.LOOKBACK_DAYS:
            found = rows[horizon][lookback]
            assert [r["as_of"] for r in found] == slow_starts(k, FROZEN_AT)
            for row in found[:: 9 if k == 1 else 3] + [r for r in found if r["as_of"] - 900 == ANCHOR_HOLE or r.get("reason")]:
                t, end = row["as_of"], slow_end(row["as_of"], k)
                if t - 900 == ANCHOR_HOLE:
                    assert row == {"as_of": t, "status": "unscorable", "reason": "no_candles"}
                    continue
                last = bisect.bisect_right(used, t // DAY - 2) - 1  # a row dated D is used from D + 2 days on
                band = slow_band(used, closes, last, lookback == "10y", k)[1]
                edges = {key: price[t - 900] * float(np.exp(q)) for key, q in band.items()}
                assert row["edges"] == pytest.approx(edges, rel=1e-12)
                outcome = {key: value for key, value in row.items() if key not in ("as_of", "edges")}
                assert outcome == slow_settle(ground.frame, t, end, row["edges"])
                seen.add(row["reason"])
    assert seen == {None, "path_hole", "no_candles"}
    assert len(rows["1d"]["all"]) > 60 and len(rows["5d"]["all"]) > 12


def test_the_transfer_test_stops_at_the_freeze(ground, answer):
    whole = moved(ground, ground.frame)
    end_of_last = max(slow_end(r["as_of"], 1) for r in whole["1d"]["all"])
    assert end_of_last < FROZEN_AT < end_of_last + DAY  # the last full window before it is there
    later = ground.frame.copy()
    after = later["time"] + 900 > FROZEN_AT
    assert after.sum() > 500  # the candles go on for two weeks after the freeze
    later.loc[after, ["open", "high", "low", "close"]] *= 2
    assert moved(ground, later) == whole == moved(ground, ground.frame[~after])
    # a window that ends at the very second of the freeze has not ended before it
    exact = moved(ground, ground.frame, frozen_at=end_of_last)
    assert exact["1d"]["all"] == whole["1d"]["all"][:-1]
    assert moved(ground, ground.frame, frozen_at=end_of_last + 1)["1d"]["all"] == whole["1d"]["all"]
    # and one that the known candles do not reach the end of is no row either
    assert moved(ground, ground.frame, stop=end_of_last - 900)["1d"]["all"] == whole["1d"]["all"][:-1]
    label = answer["transfer"]
    assert (label["from"], label["until"]) == (utc(2025, 12, 15, 4), FROZEN_AT)
    assert (label["source"], label["symbol"], label["timeframe"]) == ("binance", "XAUUSDT", "M15")
    for horizon, lookback in SERIES:
        part = answer["series"][horizon][lookback]["transfer"]
        assert part == json.loads(json.dumps(vd.tally(whole[horizon][lookback], block="week")))
        assert part["block"] == "week" and part["verdict68"] is None and part["verdict95"] is None
    assert answer["series"]["1d"]["all"]["transfer"]["unscorable"] == 2  # the missing anchor also ends the window before it


def test_origins_before_the_first_candle_are_no_rows(ground):
    late = ground.frame[ground.frame["time"] >= utc(2026, 1, 19, 3, 45)].reset_index(drop=True)
    rows = moved(ground, late)["1d"]["all"]
    whole = moved(ground, ground.frame)["1d"]["all"]
    assert rows[0]["as_of"] == utc(2026, 1, 19, 4) and rows == [r for r in whole if r["as_of"] >= utc(2026, 1, 19, 4)]
    assert moved(ground, late.iloc[1:])["1d"]["all"] == rows[1:]
    nothing = moved(ground, ground.frame, frozen_at=utc(2025, 12, 14))
    assert nothing == {h: {lb: [] for lb in vd.LOOKBACK_DAYS} for h in vd.HORIZONS}


def test_too_few_candles_give_no_transfer_part(ground):
    candles = ev.Candles("binance", "XAUUSDT", ground.frame.iloc[:10], int(ground.frame["time"].iloc[9]) + 900)
    out = ev.work_out("a" * 64, FROZEN_AT, vf.parse(ground.raw, today=NOW // DAY), candles)
    assert out["transfer"] is None and all(out["series"][h][lb]["transfer"] is None for h, lb in SERIES)


def test_the_store_is_read_only_and_gives_the_same_as_the_csv(tmp_path, ground):
    path = tmp_path / "volcone_candles.db"
    store = volcone_store.CandleStore(path, ("binance", "XAUUSDT"))
    first = int(ground.frame["time"].iloc[0])
    store.add_history(ground.frame, (first, int(ground.frame["time"].iloc[-1]) + 900), NOW)  # one verified range, holes and all
    store.close()
    before = path.read_bytes()
    args = type("Args", (), {"no_transfer": False, "csv": None, "store": path, "source": "binance", "symbol": "XAUUSDT"})
    candles = ev.candles_of(args, FROZEN_AT)
    assert path.read_bytes() == before and [p.name for p in tmp_path.iterdir()] == [path.name]
    assert candles.stop == FROZEN_AT and int(candles.frame["time"].iloc[-1]) == FROZEN_AT - 900
    daily = vf.parse(ground.raw, today=NOW // DAY).daily
    assert ev.transfer_rows(daily, candles, FROZEN_AT) == moved(ground, ground.frame)


# --- the report -------------------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def text(answer) -> str:
    return ev.report(ev.build_record(answer, NOW), "python -m something")


def table(text: str, heading: str) -> list[list[str]]:
    """The cells of the first table under a heading, without its two head lines."""
    lines = text.split(f"{heading}\n", 1)[1].split("\n")
    start = next(n for n, line in enumerate(lines) if line.startswith("|"))
    rows = []
    for line in lines[start + 2 :]:
        if not line.startswith("|"):
            break
        rows.append([cell.strip() for cell in line.strip("|").split("|")])
    return rows


def test_the_report_lists_all_eight_verdicts(answer, text):
    rows = table(text, "## Найман дүгнэлт")
    assert len(rows) == 8
    expected = []
    for horizon, lookback in SERIES:
        part = answer["series"][horizon][lookback]["walk"]
        for band in ("68", "95"):
            low, high = part["interval" + band]
            hit, n = part["inside" + band], part["n"]
            expected.append([ev.HORIZON_WORDS[horizon], ev.LOOKBACK_WORDS[lookback], f"{band}%", f"{n:,} ({part['blocks']} жил)",
                             f"{vf.iso(part['since'] // DAY)} – {vf.iso(part['last'] // DAY)}", f"{hit:,} ({100 * hit / n:.1f}%)",
                             f"{100 * low:.1f}–{100 * high:.1f}%", ev.VERDICT_WORDS[part["verdict" + band]]])
    assert rows == expected
    counts = [int(found) for found in re.search(r"Найман дүгнэлтээс (\d) нь .*?, (\d) нь .*?, (\d) нь ", text).groups()]
    verdicts = [row[-1] for row in rows]
    assert sum(counts) == 8 and counts == [verdicts.count(words) for words in ev.VERDICT_WORDS.values()]


def test_each_verdict_has_its_word(answer):
    def told(body):
        body["series"]["1d"]["all"]["walk"].update(verdict68="narrow", verdict95="wide")

    rows = table(ev.report(ev.build_record(altered(answer, told), NOW), "x"), "## Найман дүгнэлт")
    assert [rows[0][-1], rows[1][-1]] == ["хүрээ нарийн гарсан", "хүрээ өргөн гарсан"]
    assert ev.VERDICT_WORDS["ok"] == "нэрлэсэн хувиас ялгаа илрээгүй"


def test_the_report_has_the_counts_of_every_year(answer, text):
    for horizon in vd.HORIZONS:
        long, ten = (answer["series"][horizon][lookback]["walk"]["by_year"] for lookback in ("all", "10y"))
        rows = table(text, f"### {ev.HORIZON_WORDS[horizon]}")
        assert [row[0] for row in rows] == sorted(set(long) | set(ten))
        for year, *cells in rows:
            for years, (n, inside68, inside95) in ((long, cells[:3]), (ten, cells[3:])):
                if year not in years:
                    assert (n, inside68, inside95) == ("—", "—", "—")
                    continue
                cell = years[year]
                assert n == str(cell["n"])
                for shown, key in ((inside68, "inside68"), (inside95, "inside95")):
                    rate = f" ({100 * cell[key] / cell['n']:.1f}%)" if cell["n"] >= 20 else ""
                    assert shown == f"{cell[key]}{rate}"
    assert any(row[1] != "—" and "%" not in row[2] for row in rows)  # a year with few windows shows no share


def test_the_report_carries_the_limits_of_the_reading_rules(text):
    limits = text.split("## Энэ дүгнэлтийн хязгаар")[1].split("\n## ")[0]
    for words in ("нэг л үнийн түүхээс гарсан тул бие биеэ батлахгүй", "ядаж нэг нь нарийн эсвэл өргөн гарах нь зохиомол өгөгдөл "
                  "дээр 21–39% байв", "зөвхөн бүртгэлийн хугацаанд хамаарна",
                  "одоогийн хэлбэлзлийг мэддэггүй, өргөн нь түүнийг дагаж өөрчлөгддөггүй", "үед хэтэрхий нарийн, тайван үед хэтэрхий өргөн байна",
                  "загварын тоог өөрчлөхгүй"):  # fmt: skip
        assert words in limits, words
    flat = " ".join(MD.read_text(encoding="utf-8").split())
    assert "at least one of the eight still reads `narrow` or `wide` in 21 to 39% of simulated histories" in flat
    assert "дохио биш" in text and "зорилт биш" in text and "баталсан хэрэг биш" in text and "туршилтын, дүгнэлтгүй" in text
    assert "сигнал" not in text.casefold() and "сигнал" not in Path(ev.__file__).read_text(encoding="utf-8").casefold()


def test_the_transfer_table_has_no_verdict(answer, text):
    heading = "## binance XAUUSDT дээр шалгасан нь (туршилтын, дүгнэлтгүй)"
    rows = table(text, heading)
    assert [row[:2] for row in rows] == [[ev.HORIZON_WORDS[h], ev.LOOKBACK_WORDS[lb]] for h, lb in SERIES]
    for row, (horizon, lookback) in zip(rows, SERIES):
        part = answer["series"][horizon][lookback]["transfer"]
        assert row[2] == str(part["n"]) and row[-1] == str(part["unscorable"]) and row[3].startswith(f"{part['inside68']}")
        assert not any(words in " ".join(row) for words in ev.VERDICT_WORDS.values())
        assert ("%" in "".join(row[3:7])) == (part["n"] >= 20)  # few windows: the counts only
    assert [part["n"] for part in (answer["series"][h]["all"]["transfer"] for h in vd.HORIZONS)] == [72, 12]

    def gone(body):
        body["series"]["5d"]["all"]["transfer"] = None

    rows = table(ev.report(ev.build_record(altered(answer, gone), NOW), "x"), heading)
    assert rows[2][2:] == ["хэмжээгүй", "—", "—", "—", "—", "—"]


def test_report_and_record_hold_no_price_and_no_local_path(place, ground, answer, monkeypatch):
    place.answers(monkeypatch, answer, answer)
    assert place.run()[0] == 0
    record, text = (path.read_text(encoding="utf-8") for path in (place.out, place.report))
    prices = {f"{price:.2f}" for row in ground.rows.values() for price in row}
    prices |= {f"{price:,.2f}" for row in ground.rows.values() for price in row}
    for shown in (record, text):
        assert not prices & set(re.findall(r"\d[\d,]*\.\d\d(?!\d)", shown))
        assert str(ground.file.parent) not in shown and not re.search(r"[A-Za-z]:[\\/]|[\\/]Users[\\/]", shown)
    assert f"    python -m backend.scripts.evaluate_volcone_daily --file {vf.FILE_NAME} --csv candles.csv --source binance" in text


def test_the_command_shows_no_local_folder():
    args = type("Args", (), {"file": Path("../other/data/x.csv"), "no_transfer": False, "csv": None, "store": None,
                             "source": "binance", "symbol": "XAUUSDT"})
    command = ev.shown_command(args, ev.DEFAULT_OUT, ev.ROOT.parent / "a folder" / "my report.md")
    assert command == ("python -m backend.scripts.evaluate_volcone_daily --file ../other/data/x.csv --store data/volcone_candles.db "
                       "--source binance --symbol XAUUSDT --out data/volcone_daily_record.json --report \"my report.md\"")
    args.no_transfer = True
    assert " --no-transfer --out " in ev.shown_command(args, ev.DEFAULT_OUT, ev.DEFAULT_OUT)


def test_the_default_report_is_named_by_the_day_of_the_run(place, ground, answer, monkeypatch, tmp_path):
    monkeypatch.setattr(ev, "REPORT_DIR", place.data)
    place.answers(monkeypatch, answer, answer)
    given = ["--file", str(ground.file), "--out", str(place.out), "--csv", str(ground.csv)]
    assert ev.main(given, now=lambda: float(NOW)) == 0
    assert sorted(place.files()) == ["2026-04-20-volcone-daily-backtest.md", place.out.name]
    assert ev.DEFAULT_OUT == ev.ROOT / "data" / "volcone_daily_record.json" and ev.DEFAULT_FILE.name == vf.FILE_NAME


# --- before the freeze: hashes and structure -----------------------------------------------------------------------------------


def test_the_hash_lines_make_the_owners_freeze(tmp_path, ground, monkeypatch, capsys, no_figures):
    folder = tmp_path / "prereg"
    folder.mkdir()
    ground.freeze(folder)
    (folder / f"{NAME}.sha256").unlink()
    monkeypatch.setattr(pr, "FOLDER", folder)
    assert pr.state() == (None, "no_prereg")
    assert ev.main(["--hashes"], now=lambda: float(NOW)) == 0
    printed = capsys.readouterr().out
    assert printed.endswith("\n# frozen 2026-04-20 09:00:00 UTC\n")
    (folder / f"{NAME}.sha256").write_text(printed, encoding="utf-8")
    assert pr.state() == (None, "prereg_changed")  # what is printed is no freeze by itself: the owner adds his line
    lines = [line for line in printed.splitlines() if not line.startswith("#")]
    assert [line.split("  ")[1] for line in lines] == [f"{NAME}.md", f"{NAME}.json"]
    for encoding in ("utf-8", "utf-16"):  # Windows PowerShell's > writes the second
        (folder / f"{NAME}.sha256").write_text(printed + "frozen 2026-03-31 10:00:00 UTC\n", encoding=encoding)
        assert pr.state()[1] is None and pr.frozen_at() == FROZEN_AT
    extra = folder / f"{NAME}.addendum-1.md"
    extra.write_text("An addendum.\n", encoding="utf-8")
    assert ev.main(["--hashes"]) == 0
    assert capsys.readouterr().out.splitlines()[-3] == f"{hashlib.sha256(b'An addendum.' + bytes([10])).hexdigest()}  {extra.name}"


def test_no_hash_line_is_given_for_a_json_that_does_not_describe_the_code(tmp_path, ground, monkeypatch, capsys):
    folder = tmp_path / "prereg"
    folder.mkdir()
    ground.freeze(folder)
    monkeypatch.setattr(pr, "FOLDER", folder)
    edit_json(folder, lambda body: body["code"].update({"backend/app/core/volcone_daily.py": "0" * 64}))
    code, out = ev.main(["--hashes"]), capsys.readouterr().out
    assert refused((code, out)) == "code_changed" and f"  {NAME}" not in out
    (folder / f"{NAME}.json").unlink()
    assert refused((ev.main(["--hashes"]), capsys.readouterr().out)) == "prereg_unreadable"


def test_the_structure_is_dates_and_counts_only(tmp_path, ground, monkeypatch, capsys):
    def shown(raw: bytes) -> list[str]:
        path = tmp_path / "file.csv"
        path.write_bytes(raw)
        assert ev.main(["--structure", "--file", str(path)], now=lambda: float(NOW)) == 0
        return capsys.readouterr().out.splitlines()

    monkeypatch.setattr(pr, "FOLDER", tmp_path)  # nothing is frozen here
    lines = shown(ground.raw)
    assert lines[0] == f"sha256: {ground.sha256} (the registered file), {len(ground.raw):,} bytes"
    used = sorted(ground.rows)[:-1]
    per_day = [sum((day + 3) % 7 == n for day in ground.rows) for n in range(5)]
    names = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
    assert lines[2] == "rows per weekday: " + ", ".join(f"{name} {count:,}" for name, count in zip(names, [*per_day, 0, 0]))
    span = [day for day in range(used[0], used[-1] + 1) if (day + 3) % 7 < 5]
    assert f"weekdays without a row: {len(span) - len(used)}; longest gap: {max(np.diff(used))} days" in lines[3]
    found = re.search(r"rows on (\d+) of (\d+) full-closure weekdays; trading days without a row: (\d+)", lines[4])
    on_closures, closures, without = (int(count) for count in found.groups())
    assert len(used) == len(span) - closures - without + on_closures  # the counts add up
    assert sum(int(n) for n in re.findall(r"\d{4}s (\d+)", lines[4])) == without
    assert [line.split(": ", 1)[1] for line in lines[5:]] == [
        f"{ground.origins[h][lb]:,} (registered: {ground.origins[h][lb]:,})" for h, lb in SERIES]
    # other prices on the same dates give the same lines: nothing in them comes from a price
    other = {day: (100 + n % 7, 100 + n % 7, 120.0, 90.0) for n, day in enumerate(ground.rows)}
    changed = shown(export(other))
    assert "NOT the registered file" in changed[0]
    assert [line.split(" (registered")[0] for line in lines[1:]] == changed[1:]


def test_the_structure_of_a_file_that_is_no_daily_file(tmp_path, capsys):
    path = tmp_path / "x.csv"
    path.write_bytes(b"<html>")
    assert refused((ev.main(["--structure", "--file", str(path)]), capsys.readouterr().out)) == "header"
    assert refused((ev.main(["--structure", "--file", str(tmp_path / "none")]), capsys.readouterr().out)) == "no_file"


def test_the_two_ways_of_giving_candles_exclude_each_other(capsys):
    for flags in (["--no-transfer", "--store", "x"], ["--csv", "x", "--store", "y"], ["--hashes", "--structure"]):
        with pytest.raises(SystemExit) as stopped:
            ev.main(flags)
        assert stopped.value.code == 2
    capsys.readouterr()


def test_the_constants_the_words_rest_on():
    assert set(ev.HORIZON_WORDS) == set(vd.HORIZONS) and set(ev.LOOKBACK_WORDS) == set(vd.LOOKBACK_DAYS)
    assert set(ev.VERDICT_WORDS) == {v1.band_verdict(0.68, pair) for pair in ((0.6, 0.7), (0.5, 0.6), (0.7, 0.8))}
    assert all((ev.ROOT / name).is_file() for name in ev.CODE_FILES) and set(pr.CODE) < set(ev.CODE_FILES)
    assert ev.WORKER[1:] == ["-m", "backend.scripts.evaluate_volcone_daily"]
