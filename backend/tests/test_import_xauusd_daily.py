"""The import script of the daily spot file: what it takes, what it refuses, and that a failure changes nothing.

Every price is invented (the exports come from test_volcone_daily_file). Everything is written into temporary folders;
the project's own data folder is only asked about, never written.
"""

from __future__ import annotations

import errno
import hashlib
import os
import re
import subprocess
import sys
import threading

import pytest

from backend.app import volcone_daily_file as vf
from backend.app.core import volcone_daily as vd
from backend.scripts import import_xauusd_daily as imp
from backend.tests.test_volcone_daily_file import (
    BAD, FLAT, LAST, TODAY, bad, codes_of, day, export, invented, with_rows,
)  # fmt: skip

OLD = export(invented(last="1976-03-01"))
NEW = export(invented())
PREVIOUS = "xauusd_daily_spot.previous.csv"


class Place:
    """A data folder and one export; ``run`` gives (exit code, output)."""

    def __init__(self, folder, capsys) -> None:
        self.data = folder / "data"
        self.data.mkdir()
        self.target = self.data / vf.FILE_NAME
        self.previous = self.data / PREVIOUS
        self.export = folder / "XAU_USD Historical Data.csv"
        self.capsys = capsys

    def run(self, raw: bytes | None = NEW, *flags: str, to=None, today: str = TODAY) -> tuple[int, str]:
        if raw is not None:
            self.export.write_bytes(raw)
        code = imp.main([str(self.export), "--to", str(to or self.target), *flags], now=lambda: day(today) * vd.DAY + 3600.0)
        out = self.capsys.readouterr()
        assert out.err == ""
        return code, out.out

    def files(self) -> dict[str, bytes]:
        return {path.name: path.read_bytes() for path in self.data.iterdir()}


@pytest.fixture
def place(tmp_path, capsys):
    return Place(tmp_path, capsys)


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    waits: list[float] = []
    monkeypatch.setattr(imp.time, "sleep", waits.append)
    return waits


def register(monkeypatch, raw: bytes) -> None:
    monkeypatch.setattr(vd, "REGISTERED_SHA256", hashlib.sha256(raw).hexdigest())


def refused(code: int, out: str) -> str:
    """The code of a refusal, which also says that nothing was changed."""
    assert code == 2 and out.endswith("Nothing was changed.\n")
    return re.search(r"^REFUSED \(([\w ]+)\): ", out, re.M).group(1)


# --- the first import ------------------------------------------------------------------------------------------------------


def test_the_first_import_takes_the_registered_bytes_unchanged(place, monkeypatch):
    register(monkeypatch, NEW)
    code, out = place.run()
    assert code == 0 and place.files() == {vf.FILE_NAME: NEW}  # no previous file, no temporary one
    assert "(the registered file)" in out and hashlib.sha256(NEW).hexdigest() in out
    assert "used dates: 1974-12-31 to 1976-03-31" in out and "installed: " in out
    assert vf.DailyFileReader(place.target, now=lambda: day(TODAY) * vd.DAY).current() is not None


def test_a_first_import_that_is_not_the_registered_file_is_refused(place):
    code, out = place.run()
    assert refused(code, out) == "not_registered" and "(the registered file)" not in out
    assert place.files() == {}
    code, out = place.run(NEW, "--accept-changes")
    assert code == 0 and "accepted by --accept-changes: not_registered" in out
    assert place.files() == {vf.FILE_NAME: NEW}


def test_one_changed_line_end_is_no_longer_the_registered_file(place, monkeypatch):
    register(monkeypatch, NEW)
    assert refused(*place.run(NEW + b"\n")) == "not_registered"


# --- a new export of the same series --------------------------------------------------------------------------------------------


def test_a_later_export_replaces_the_file_and_keeps_the_one_before_it(place):
    place.target.write_bytes(OLD)
    code, out = place.run()
    assert code == 0 and place.files() == {vf.FILE_NAME: NEW, PREVIOUS: OLD}
    assert "new rows: 23\n" in out and "changed closes: 0\n" in out and "lost rows: 0\n" in out and "inserted rows: 0\n" in out
    later = export(invented(last="1976-04-20"))
    assert place.run(later, today="1976-04-20")[0] == 0
    assert place.files() == {vf.FILE_NAME: later, PREVIOUS: NEW}


@pytest.mark.parametrize("bom", [True, False], ids=["bom", "no-bom"])
@pytest.mark.parametrize("end", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_the_bytes_are_installed_as_they_are(place, bom, end):
    place.target.write_bytes(OLD)
    raw = export(invented(), bom=bom, end=end)
    code, out = place.run(raw)
    assert code == 0 and place.files() == {vf.FILE_NAME: raw, PREVIOUS: OLD}


def test_the_same_file_again_writes_nothing_and_keeps_the_previous_one(place):
    place.target.write_bytes(NEW)
    place.previous.write_bytes(OLD)
    before = place.target.stat().st_mtime_ns
    code, out = place.run()
    assert code == 0 and "already in place" in out
    assert place.files() == {vf.FILE_NAME: NEW, PREVIOUS: OLD} and place.target.stat().st_mtime_ns == before
    assert imp.main([str(place.target), "--to", str(place.target)], now=lambda: day(TODAY) * vd.DAY) == 0  # itself


def test_a_monday_export_with_its_sunday_row_goes_in_and_so_does_the_one_after_it(place):
    monday = export({**invented(last="1976-03-29"), day("1976-03-28"): FLAT})
    place.target.write_bytes(OLD)
    code, out = place.run(monday, today="1976-03-29")
    assert code == 0 and "Sunday rows left out: 1" in out and "to 1976-03-26\n" in out
    code, out = place.run()
    assert code == 0 and "lost rows: 0\n" in out and "Sunday rows left out: 0" in out
    assert place.files() == {vf.FILE_NAME: NEW, PREVIOUS: monday}


def revised(*, changed: int = 0, lost: bool = False, inserted: bool = False) -> tuple[bytes, bytes]:
    """(the file in place, a later export that corrects ``changed`` closes, loses a row and inserts one)."""
    old, new = invented(last="1976-03-01"), invented()
    if inserted:
        del old[day("1975-07-04")]
    if lost:
        del new[day("1975-05-01")]
    for d in [d for d in sorted(new) if d > day("1975-08-01")][:changed]:
        close, opening, high, low = new[d]
        new[d] = (close + 0.01, opening, high, low)
    return export(old), export(new)


@pytest.mark.parametrize(("change", "codes", "words"), [
    ({"lost": True}, "rows_lost", "lost rows: 1 (1975-05-01)"),
    ({"inserted": True}, "rows_inserted", "inserted rows: 1 (1975-07-04)"),
    ({"changed": 6}, "closes_changed", "changed closes: 6 (1975-08-04, 1975-08-05,"),
    ({"changed": 6, "lost": True, "inserted": True}, "rows_lost rows_inserted closes_changed", "changed closes: 6"),
], ids=["lost", "inserted", "changed", "all three"])  # fmt: skip
def test_a_revision_of_the_used_rows_is_refused_until_the_owner_accepts_it(place, change, codes, words):
    old, new = revised(**change)
    place.target.write_bytes(old)
    place.previous.write_bytes(b"older")
    code, out = place.run(new)
    assert refused(code, out) == codes and words in out
    assert place.files() == {vf.FILE_NAME: old, PREVIOUS: b"older"}
    code, out = place.run(new, "--accept-changes")
    assert code == 0 and all(f"accepted by --accept-changes: {one}\n" in out for one in codes.split())
    assert place.files() == {vf.FILE_NAME: new, PREVIOUS: old}


def test_up_to_five_corrected_closes_are_taken_and_named(place):
    old, new = revised(changed=5)
    place.target.write_bytes(old)
    code, out = place.run(new)
    assert code == 0 and "changed closes: 5 (1975-08-04, " in out and "accepted by" not in out
    assert place.files() == {vf.FILE_NAME: new, PREVIOUS: old}


def test_an_older_export_is_a_loss_of_rows(place):
    place.target.write_bytes(NEW)
    assert refused(*place.run(OLD)) == "rows_lost" and place.files() == {vf.FILE_NAME: NEW}


def test_long_lists_of_dates_are_cut(place):
    place.target.write_bytes(NEW)
    code, out = place.run(OLD)
    assert "lost rows: 23 (1976-03-01, 1976-03-02, " in out and ", 1976-03-26 and 3 more)\n" in out


# --- unusable exports --------------------------------------------------------------------------------------------------------


@bad
def test_a_file_the_loader_refuses_is_never_installed(place, raw, code):
    place.target.write_bytes(OLD)
    result, out = place.run(raw, "--accept-changes")
    assert refused(result, out) == code
    assert imp.WHY[code] in out and place.files() == {vf.FILE_NAME: OLD}


def test_every_refusal_code_is_explained():
    assert set(imp.WHY) == codes_of(vf.parse, vd.prepare) - {"shape"} == {case[2] for case in BAD}


@pytest.mark.parametrize("kind", ["missing", "a folder"])
def test_an_export_that_cannot_be_read_is_refused(place, kind):
    place.target.write_bytes(OLD)
    if kind == "a folder":
        place.export.mkdir()
    code, out = place.run(None)
    assert refused(code, out) == "no_export" and place.files() == {vf.FILE_NAME: OLD}


# --- what it prints -------------------------------------------------------------------------------------------------------------


def test_a_large_return_is_named_by_its_date_only_and_no_price_is_ever_printed(place):
    jump = {"d1975_03_04": (1700.0, 1700.0, 1702.0, 1698.0)}  # about 0.12, and as much back the next day
    place.target.write_bytes(OLD)
    old, new = revised(changed=6, lost=True, inserted=True)
    for raw, dates in ((with_rows(**jump), "1975-03-04, 1975-03-05"), (new, "none")):
        code, out = place.run(raw)
        assert f"one-row returns above 0.10 in size (kept): {dates}\n" in out
        shown = out.replace(str(place.target.parent), "")
        assert re.findall(r"\d+\.\d+", shown) == ["0.10"]  # the limit itself
        assert not re.search(r"\b1,?[567]\d\d\b", shown)  # no invented price either, with or without its comma


def test_an_old_export_is_called_old(place):
    place.target.write_bytes(OLD)
    assert "days since the last used date: 1\n" in place.run()[1]
    out = place.run(export(invented(last="1976-04-02")), today="1976-05-17")[1]
    assert "days since the last used date: 46 (old: export it again)\n" in out


# --- --check -----------------------------------------------------------------------------------------------------------------------


def test_check_says_what_would_happen_and_writes_nothing(place, monkeypatch):
    assert refused(*place.run(NEW, "--check")) == "not_registered"
    register(monkeypatch, NEW)
    code, out = place.run(NEW, "--check")
    assert code == 0 and "would be installed" in out and place.files() == {}
    old, new = revised(lost=True)
    place.target.write_bytes(old)
    assert refused(*place.run(new, "--check")) == "rows_lost"
    assert place.run(new, "--check", "--accept-changes")[0] == 0
    assert place.files() == {vf.FILE_NAME: old}


# --- the file in place is not usable ------------------------------------------------------------------------------------------------


def test_a_damaged_file_in_place_is_replaced_only_on_the_owners_word(place, monkeypatch):
    register(monkeypatch, NEW)
    place.target.write_bytes(OLD[:-9])
    code, out = place.run()
    assert refused(code, out) == "in_place_refused" and "(date_format)" in out
    assert place.run(NEW, "--accept-changes")[0] == 0
    assert place.files() == {vf.FILE_NAME: NEW, PREVIOUS: OLD[:-9]}


def test_a_much_larger_file_in_place_is_another_file_and_is_never_replaced(place):
    big = b"time,open,high,low,close,volume\n" * (vf.MAX_BYTES // 30)
    place.target.write_bytes(big)
    assert refused(*place.run(NEW, "--accept-changes")) == "in_place_too_large"
    assert place.files() == {vf.FILE_NAME: big}


def test_a_file_in_place_that_cannot_be_read_stops_the_import(place, monkeypatch):
    place.target.write_bytes(OLD)
    real = vf.read_bytes

    def read(path):
        if path == place.target.resolve():
            raise PermissionError(13, "Permission denied")
        return real(path)

    monkeypatch.setattr(vf, "read_bytes", read)
    assert refused(*place.run(NEW, "--accept-changes")) == "in_place_unreadable"
    assert place.files() == {vf.FILE_NAME: OLD}


# --- a failure changes nothing -------------------------------------------------------------------------------------------------------


@pytest.fixture
def full(place):
    """A folder with a file in place and a previous one, and what it holds."""
    place.target.write_bytes(OLD)
    place.previous.write_bytes(b"older")
    place.before = place.files()
    return place


def blocked(monkeypatch, name: str, times: int, tries: list) -> None:
    """``os.replace`` onto ``name`` refuses ``times`` times, as Windows does while another program has it open."""
    real = os.replace

    def replace(source, target):
        if os.path.basename(target) == name:
            tries.append(name)
            if len(tries) <= times:
                raise PermissionError(13, "Access is denied")
        real(source, target)

    monkeypatch.setattr(imp.os, "replace", replace)


def test_a_target_locked_for_a_moment_is_tried_again(full, monkeypatch, no_waiting):
    tries: list = []
    blocked(monkeypatch, vf.FILE_NAME, 3, tries)
    assert full.run()[0] == 0
    assert len(tries) == 4 and no_waiting == [imp.WAIT_SECONDS] * 3
    assert full.files() == {vf.FILE_NAME: NEW, PREVIOUS: OLD}


def test_a_target_that_stays_locked_leaves_everything_as_it_was(full, monkeypatch, no_waiting):
    tries: list = []
    blocked(monkeypatch, vf.FILE_NAME, 10**6, tries)
    assert refused(*full.run()) == "locked"
    assert len(tries) == imp.TRIES and 4 < sum(no_waiting) < 10  # seconds of patience
    assert full.files() == full.before


def test_a_locked_previous_file_does_not_cost_the_old_bytes(full, monkeypatch):
    blocked(monkeypatch, PREVIOUS, 10**6, [])
    code, out = full.run()
    files = full.files()
    assert code == 0 and files.pop(vf.FILE_NAME) == NEW and files.pop(PREVIOUS) == b"older"
    (name, raw), = files.items()  # the old file, whole, under its temporary name
    assert raw == OLD and re.fullmatch(r"xauusd_daily_spot\.[0-9a-f]{8}\.tmp\.csv", name) and name in out
    assert "xauusd_daily_spot.previous.csv could not be replaced" in out


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows locks an open file")
def test_a_real_windows_lock(full, monkeypatch, no_waiting):
    with open(full.target, "rb"):
        assert refused(*full.run()) == "locked"
        assert full.files() == full.before
    holder = open(full.target, "rb")
    monkeypatch.setattr(imp.time, "sleep", lambda seconds: holder.close())  # the other program lets go
    assert full.run()[0] == 0
    assert full.files() == {vf.FILE_NAME: NEW, PREVIOUS: OLD}


@pytest.mark.skipif(sys.platform != "win32", reason="elsewhere a write-protected file can be replaced")
def test_a_write_protected_target_is_refused(full):
    full.target.chmod(0o444)
    try:
        assert refused(*full.run()) == "locked" and full.files() == full.before
    finally:
        full.target.chmod(0o666)


@pytest.mark.parametrize("fails", [1, 2], ids=["the new file", "the copy of the old one"])
@pytest.mark.parametrize("step", ["write", "fsync"])
def test_a_full_disk_leaves_everything_as_it_was(full, monkeypatch, fails, step):
    seen = []

    def on_the_full_disk(name):
        seen.append(name)
        if len(seen) == fails:
            raise OSError(errno.ENOSPC, "No space left on device")

    if step == "fsync":
        monkeypatch.setattr(imp.os, "fsync", on_the_full_disk)
    else:
        real = open

        def opened(path, mode="r", *args, **kwargs):
            stream = real(path, mode, *args, **kwargs)
            if mode != "xb":
                return stream
            return _HalfWriter(stream, on_the_full_disk)

        monkeypatch.setattr(imp, "open", opened, raising=False)
    code, out = full.run()
    assert refused(code, out) == "write_failed" and "No space left on device" in out
    assert len(seen) == fails and full.files() == full.before


class _HalfWriter:
    """A file on a disk that fills up in the middle of a write."""

    def __init__(self, stream, check) -> None:
        self._stream, self._check = stream, check

    def write(self, data):
        self._stream.write(data[: len(data) // 2])
        self._check("write")
        self._stream.write(data[len(data) // 2 :])

    def flush(self):
        self._stream.flush()

    def fileno(self):
        return self._stream.fileno()

    def __enter__(self):
        return self

    def __exit__(self, *error):
        self._stream.close()


def test_a_file_that_does_not_read_back_the_same_is_not_installed(full, monkeypatch):
    real = os.fsync

    def spoil(handle):
        os.lseek(handle, 100, os.SEEK_SET)
        os.write(handle, b"?")
        real(handle)

    monkeypatch.setattr(imp.os, "fsync", spoil)
    assert refused(*full.run()) == "write_failed" and full.files() == full.before


@pytest.mark.parametrize("error", [KeyboardInterrupt(), OSError(errno.EIO, "I/O error")], ids=["ctrl-c", "I/O error"])
def test_an_interruption_before_the_replace_leaves_everything_as_it_was(full, monkeypatch, error):
    def replace(source, target):
        raise error

    monkeypatch.setattr(imp.os, "replace", replace)
    if isinstance(error, OSError):
        assert refused(*full.run()) == "write_failed"
    else:
        with pytest.raises(KeyboardInterrupt):
            full.run()
    assert full.files() == full.before


def test_an_interruption_after_the_replace_keeps_the_old_bytes(full, monkeypatch):
    real = os.replace

    def replace(source, target):
        real(source, target)
        raise KeyboardInterrupt

    monkeypatch.setattr(imp.os, "replace", replace)
    with pytest.raises(KeyboardInterrupt):
        full.run()
    files = full.files()
    assert files.pop(vf.FILE_NAME) == NEW and files.pop(PREVIOUS) == b"older" and list(files.values()) == [OLD]


def test_the_target_is_never_missing_or_half_written_while_the_server_reads_it(place, monkeypatch):
    monkeypatch.undo()  # real waits: on Windows the reader's open file makes the replace wait
    raws = [export(invented(last=last)) for last in ("1976-03-29", "1976-03-30", "1976-03-31", LAST)]
    shas = {hashlib.sha256(raw).hexdigest() for raw in raws}
    place.target.write_bytes(raws[0])
    reader = vf.DailyFileReader(place.target, now=lambda: day(TODAY) * vd.DAY)
    assert reader.current() is not None
    seen, stop = [], threading.Event()

    def watch():
        while not stop.is_set():
            file = reader.current()
            seen.append(reader.reason if file is None else file.sha256)

    thread = threading.Thread(target=watch)
    thread.start()
    try:
        for _ in range(3):
            for raw in raws:
                assert place.run(raw, "--accept-changes")[0] == 0
    finally:
        stop.set()
        thread.join()
    assert seen and set(seen) <= shas
    assert place.files() == {vf.FILE_NAME: raws[-1], PREVIOUS: raws[-2]}


# --- where it may write ---------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("name", "code"), [
    ("data/signals.db", "not_a_csv_name"), ("data", "not_a_csv_name"), ("folder.csv", "is_a_folder"),
    ("nowhere/xauusd_daily_spot.csv", "no_folder"),
])  # fmt: skip
def test_a_target_that_is_no_csv_file_of_a_folder_is_refused(place, tmp_path, name, code):
    (tmp_path / "folder.csv").mkdir()
    (place.data / "signals.db").write_bytes(b"journal")
    assert refused(*place.run(NEW, "--accept-changes", to=tmp_path / name)) == code
    assert place.files() == {"signals.db": b"journal"} and not (tmp_path / "nowhere").exists()


def git(folder, *args: str) -> None:
    env = {name: value for name, value in os.environ.items() if not name.upper().startswith("GIT_")}
    try:
        subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True, env=env, timeout=60)
    except OSError:
        pytest.skip("git is not installed")


@pytest.fixture
def checkout(tmp_path):
    """A small repository: data/ is ignored except one file that is tracked all the same."""
    root = tmp_path / "checkout"
    (root / "data").mkdir(parents=True)
    (root / "docs").mkdir()
    (root / ".gitignore").write_text("data/*\n*xauusd_daily*.csv\n", encoding="utf-8")
    (root / "data" / "tracked.csv").write_bytes(OLD)
    (root / "data" / "half.previous.csv").write_bytes(b"tracked too")
    git(tmp_path, "init", "-q", str(root))
    git(root, "add", "-f", ".gitignore", "data/tracked.csv", "data/half.previous.csv")
    return root


@pytest.mark.parametrize(("name", "taken"), [
    ("data/xauusd_daily_spot.csv", True), ("data/other.csv", True), ("docs/xauusd_daily_spot.csv", True),
    ("docs/prices.csv", False), ("prices.csv", False), (".git/prices.csv", False),
    ("data/tracked.csv", False),  # tracked, although data/* is ignored
    ("data/half.csv", False),  # its .previous.csv is tracked
])  # fmt: skip
def test_inside_a_checkout_only_an_ignored_place_is_taken(place, checkout, name, taken):
    before = sorted(path for path in checkout.rglob("*") if path.is_file())
    code, out = place.run(NEW, "--accept-changes", to=checkout / name)
    if taken:
        assert code == 0 and (checkout / name).read_bytes() == NEW
        done = subprocess.run(["git", "-C", str(checkout), "status", "--porcelain", "-uall"], capture_output=True, text=True)
        assert "csv" not in done.stdout.replace("data/tracked.csv", "").replace("data/half.previous.csv", "")
    else:
        assert refused(code, out) == "tracked_place"
        assert sorted(path for path in checkout.rglob("*") if path.is_file()) == before
        assert (checkout / "data" / "tracked.csv").read_bytes() == OLD


def test_a_relative_target_is_judged_by_where_it_really_lies(place, checkout, monkeypatch):
    """``--to prices.csv``, called inside docs/: without its whole path no .git would be seen above it."""
    monkeypatch.chdir(checkout / "docs")
    for name in ("prices.csv", "./prices.csv", "../prices.csv", "../data/../docs/prices.csv"):
        assert refused(*place.run(NEW, "--accept-changes", to=name)) == "tracked_place", name
    assert list(checkout.rglob("prices*")) == [] and list((checkout / "docs").iterdir()) == []
    assert place.run(NEW, "--accept-changes", to="../data/xauusd_daily_spot.csv")[0] == 0
    assert (checkout / "data" / vf.FILE_NAME).read_bytes() == NEW


def test_the_place_is_judged_by_its_own_checkout_and_not_by_the_environment(place, checkout, tmp_path, monkeypatch):
    other = tmp_path / "other"
    other.mkdir()
    git(tmp_path, "init", "-q", str(other))
    (other / ".gitignore").write_text("*.csv\n", encoding="utf-8")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))  # as inside a git hook
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    assert refused(*place.run(NEW, "--accept-changes", to=checkout / "docs" / "prices.csv")) == "tracked_place"


def test_a_checkout_that_git_cannot_be_asked_about_is_refused(place, checkout, monkeypatch):
    def missing(*args, **kwargs):
        raise FileNotFoundError(2, "git")

    monkeypatch.setattr(imp.subprocess, "run", missing)
    assert refused(*place.run(NEW, "--accept-changes", to=checkout / "data" / vf.FILE_NAME)) == "tracked_place"
    assert place.run(NEW, "--accept-changes")[0] == 0  # outside a checkout git is not needed


def test_this_repositorys_own_places():
    if not (imp.ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    assert imp.DEFAULT_TARGET == imp.ROOT / "data" / "xauusd_daily_spot.csv"
    imp.check_place(imp.DEFAULT_TARGET)
    for name in ("docs/prices.csv", "backend/tests/fixtures/calendar_fixture.csv", "prices.csv"):
        with pytest.raises(imp.Refused) as caught:
            imp.check_place(imp.ROOT / name)
        assert caught.value.code == "tracked_place"
