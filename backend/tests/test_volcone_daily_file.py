"""The loader of the daily spot file (backend/app/volcone_daily_file.py) and what keeps that file out of git.

Every price here is invented. The owner's file is never opened, and no test holds a row of it.
"""

from __future__ import annotations

import csv
import hashlib
import inspect
import os
import re
import subprocess
from pathlib import Path

import numpy as np
import pytest

from backend.app import volcone_daily_file as vf
from backend.app.core import sessions
from backend.app.core import volcone_daily as vd

ROOT = Path(__file__).resolve().parents[2]
TODAY = "1976-04-01"  # a Thursday; the clock of these tests
LAST = "1976-04-01"

Row = tuple[float, float, float, float]  # close, open, high, low


def day(text: str) -> int:
    return sessions.days_from_civil(*(int(part) for part in text.split("-")))


def invented(last: str = LAST, first: str = "1974-12-26") -> dict[int, Row]:
    """One row per weekday from ``first`` to ``last``: a small saw of invented prices."""
    rows = {}
    for d in range(day(first), day(last) + 1):
        if (d + 3) % 7 < 5:
            close = 1500 + (d * 37 % 11) / 4
            rows[d] = (close, close - 0.5, close + 2, close - 2)
    return rows


def line(d: int, row: Row) -> str:
    year, month, dom = sessions.civil_from_days(d)
    return ",".join([f'"{month:02d}/{dom:02d}/{year}"', *(f'"{price:,.2f}"' for price in row), '"0.00%"'])


HEAD = ",".join(f'"{name}"' for name in vf.HEADER)


def export(rows: dict[int, Row], *, bom: bool = True, end: str = "\n", last_end: bool = False) -> bytes:
    """The rows as the site exports them: newest first, every cell quoted, no line end after the last one."""
    lines = [HEAD, *(line(d, rows[d]) for d in sorted(rows, reverse=True))]
    return (b"\xef\xbb\xbf" if bom else b"") + (end.join(lines) + (end if last_end else "")).encode()


def edited(change, rows: dict[int, Row] | None = None) -> bytes:
    """An export whose lines went through ``change`` (a list in, a list out)."""
    lines = export(rows or invented(), bom=False).decode().split("\n")
    return "\n".join(change(lines)).encode()


def with_cell(column: int, text: str, at: int = 5) -> bytes:
    """An export with another text in one cell of line ``at``."""

    def change(lines):
        cells = next(csv.reader([lines[at]]))
        cells[column] = text
        return [*lines[:at], ",".join(f'"{cell}"' for cell in cells), *lines[at + 1 :]]

    return edited(change)


def with_rows(**changes: Row | None) -> bytes:
    """An export with rows replaced, added or (None) taken away; keys like d1975_03_04."""
    rows = invented()
    for key, row in changes.items():
        d = day(key[1:].replace("_", "-"))
        if row is None:
            del rows[d]
        else:
            rows[d] = row
    return export(rows)


def day_first(lines: list[str]) -> list[str]:
    return [lines[0], *(re.sub(r'^"(\d\d)/(\d\d)/', r'"\2/\1/', text) for text in lines[1:])]


def without(first: str, last: str) -> dict[int, Row]:
    return {d: row for d, row in invented().items() if not day(first) <= d <= day(last)}


FLAT: Row = (1500.0, 1500.0, 1500.0, 1500.0)
BAD = [  # (what is wrong, the bytes, the code)
    ("too large", export(invented()) + b"\n" * vf.MAX_BYTES, "too_large"),
    ("UTF-16", export(invented(), bom=False).decode().encode("utf-16"), "not_text"),
    ("an Excel file", b"PK\x03\x04\x14\x00\x06\x00\x08\x00\xff\xfe\x9d", "not_text"),
    ("empty", b"", "header"),
    ("a web page", b"<!DOCTYPE html>\n<html><body>Sign in</body></html>", "header"),
    ("semicolons", edited(lambda lines: [text.replace('","', '";"') for text in lines]), "header"),
    ("no header", edited(lambda lines: lines[1:]), "header"),
    ("another column", edited(lambda lines: [lines[0].replace('"Change %"', '"Vol.","Change %"'), *lines[1:]]), "header"),
    ("day first", edited(day_first), "date_format"),
    ("ISO date", with_cell(0, "1976-03-29"), "date_format"),
    ("30 February", with_cell(0, "02/30/1976"), "date_format"),
    ("month 13", with_cell(0, "13/01/1976"), "date_format"),
    ("digits of another script", with_cell(0, "٠٣/٢٩/١٩٧٦"), "date_format"),
    ("a cut line", edited(lambda lines: [*lines[:-1], lines[-1][:20]]), "date_format"),
    ("a cell too many", edited(lambda lines: [*lines[:4], lines[4] + ',"x"', *lines[5:]]), "date_format"),
    ("decimal comma", with_cell(1, "1500,25"), "number_format"),
    ("European thousands", with_cell(1, "1.500,25"), "number_format"),
    ("no price", with_cell(1, ""), "number_format"),
    ("a dash", with_cell(4, "-"), "number_format"),
    ("negative", with_cell(4, "-1500.00"), "number_format"),
    ("exponent", with_cell(1, "1.5e3"), "number_format"),
    ("not a number", with_cell(1, "nan"), "number_format"),
    ("wide digits", with_cell(1, "１５００.25"), "number_format"),
    ("header only", edited(lambda lines: lines[:1]), "too_few_rows"),
    ("one row", edited(lambda lines: lines[:2]), "too_few_rows"),
    ("one used row", export(invented(last="1975-01-01")), "too_few_rows"),
    ("oldest first", edited(lambda lines: [lines[0], *lines[:0:-1]]), "order"),
    ("a day twice", edited(lambda lines: [*lines[:3], lines[2], *lines[3:]]), "order"),
    ("later than tomorrow", export(invented(last="1976-04-05")), "future_date"),
    ("open above the high", with_rows(d1975_03_04=(1500.0, 1503.0, 1502.0, 1498.0)), "ohlc"),
    ("open below the low", with_rows(d1975_03_04=(1500.0, 1497.0, 1502.0, 1498.0)), "ohlc"),
    ("close above the high", with_rows(d1975_03_04=(1503.0, 1500.0, 1502.0, 1498.0)), "ohlc"),
    ("close below the low", with_rows(d1975_03_04=(1497.0, 1500.0, 1502.0, 1498.0)), "ohlc"),
    ("a Saturday", with_rows(d1976_03_27=FLAT), "weekend_row"),
    ("a Sunday of an older week", with_rows(d1976_03_21=FLAT), "weekend_row"),
    ("zero", with_rows(d1975_03_04=(1500.0, 1500.0, 1502.0, 0.0)), "price"),
    ("no first close", with_rows(d1974_12_31=None), "start_missing"),
    ("starts later", export(invented(first="1975-02-03")), "start_missing"),
    ("a hole of two weeks", export(without("1975-06-02", "1975-06-13")), "gap"),
    ("a lost digit", with_rows(d1975_03_04=(150.0, 150.0, 151.0, 149.0)), "implausible_return"),
]
bad = pytest.mark.parametrize(("raw", "code"), [case[1:] for case in BAD], ids=[case[0] for case in BAD])


def codes_of(*functions) -> set[str]:
    return {code for f in functions for code in re.findall(r'DailyError\("(\w+)"', inspect.getsource(f))}


# --- reading ------------------------------------------------------------------------------------------------------------


def test_an_export_is_read_whole_and_used_from_the_first_close_to_the_row_before_the_newest():
    rows, raw = invented(), export(invented())
    file = vf.parse(raw, today=day(TODAY))
    assert file.sha256 == hashlib.sha256(raw).hexdigest()
    assert file.day.tolist() == sorted(rows)
    assert file.close.tolist() == [rows[d][0] for d in sorted(rows)]
    used = [d for d in sorted(rows) if d >= vd.FIRST_DATE][:-1]
    assert file.daily.day.tolist() == used
    for column, name in ((0, "close"), (2, "high"), (3, "low")):
        assert getattr(file.daily, name).tolist() == [rows[d][column] for d in used]
    assert file.facts() == {"sha256": file.sha256, "rows": len(rows), "used_rows": len(used), "sunday_rows": 0,
                            "first_date": "1974-12-31", "last_date": "1976-03-31", "first_year": 1975}  # fmt: skip


def test_the_facts_hold_no_price():
    assert not any(isinstance(value, float) for value in vf.parse(export(invented()), today=day(TODAY)).facts().values())


@pytest.mark.parametrize("bom", [True, False], ids=["bom", "no-bom"])
@pytest.mark.parametrize("end", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("last_end", [True, False], ids=["ended", "not-ended"])
def test_line_ends_and_the_byte_order_mark_do_not_matter(bom, end, last_end):
    given = vf.parse(export(invented(), bom=bom, end=end, last_end=last_end), today=day(TODAY))
    plain = vf.parse(export(invented()), today=day(TODAY))
    assert np.array_equal(given.day, plain.day) and np.array_equal(given.close, plain.close)
    assert len(given.daily) == len(plain.daily)


def test_numbers_with_and_without_a_thousands_comma_or_decimals():
    for text in ("1,500.25", "1500.25", "01500.250"):
        file = vf.parse(with_cell(1, text), today=day(TODAY))
        assert 1500.25 in file.close.tolist()
    assert vf.parse(with_cell(1, "1,501"), today=day(TODAY)).close[-5] == 1501.0


@bad
def test_a_wrong_file_is_refused_with_its_code(raw, code):
    with pytest.raises(vd.DailyError) as caught:
        vf.parse(raw, today=day(TODAY))
    assert caught.value.code == code
    assert not re.search(r"\d\.\d", str(caught.value))  # a line number or words, never a price


def test_every_refusal_code_has_a_case():
    known = codes_of(vf.parse, vd.prepare) - {"shape"}  # "shape": columns of unequal length, impossible from a file
    assert {case[2] for case in BAD} == known


def test_a_row_dated_tomorrow_is_taken_because_the_export_may_come_from_an_eastern_clock():
    raw = export(invented(last="1976-04-01"))
    assert vf.parse(raw, today=day("1976-03-31")).facts()["last_date"] == "1976-03-31"
    with pytest.raises(vd.DailyError, match="future_date"):
        vf.parse(raw, today=day("1976-03-30"))


def test_a_gap_of_seven_days_is_taken_and_eight_are_not():
    assert len(vf.parse(export(without("1975-06-03", "1975-06-06")), today=day(TODAY)).daily)  # Monday to Monday
    with pytest.raises(vd.DailyError, match="gap"):
        vf.parse(export(without("1975-06-03", "1975-06-09")), today=day(TODAY))


# --- the Sunday row ------------------------------------------------------------------------------------------------------


def test_a_monday_export_with_its_sunday_row_is_taken_and_the_sunday_left_out():
    monday = invented(last="1976-03-29")
    plain = vf.parse(export(monday), today=day("1976-03-29"))
    file = vf.parse(export({**monday, day("1976-03-28"): FLAT}), today=day("1976-03-29"))
    assert file.facts() == {**plain.facts(), "sha256": file.sha256, "rows": plain.facts()["rows"] + 1, "sunday_rows": 1}
    assert file.daily.day.tolist() == plain.daily.day.tolist() and file.facts()["last_date"] == "1976-03-26"
    # The next export, in which the source has merged the Sunday into the Monday, changes no used row.
    later = vf.parse(export(invented()), today=day(TODAY))
    assert vf.compare(file, later) == {"changed": [], "lost": [], "added": [], "new_rows": 3}


def test_a_sunday_row_may_be_the_newest_and_is_a_weekend_row_from_the_seventh_day_on():
    sunday = {**invented(last="1976-03-26"), day("1976-03-28"): FLAT}
    assert vf.parse(export(sunday), today=day("1976-03-28")).facts()["last_date"] == "1976-03-26"
    kept = {**invented(last="1976-04-02"), day("1976-03-28"): FLAT}  # the Friday after it
    assert vf.parse(export(kept), today=day("1976-04-02")).facts()["sunday_rows"] == 1
    for newest in ("1976-04-04", "1976-04-05"):  # the Sunday after it, and that Monday
        with pytest.raises(vd.DailyError, match="weekend_row"):
            vf.parse(export({**kept, day(newest): FLAT}), today=day(newest))


# --- what a new export changes ----------------------------------------------------------------------------------------------


def test_compare_names_the_changed_lost_and_inserted_days_of_the_used_rows():
    rows = invented(last="1976-03-01")
    del rows[day("1975-07-04")]
    old = vf.parse(export(rows), today=day("1976-03-01"))
    new_rows = invented()
    new_rows[day("1975-03-04")] = (1500.01, 1500.0, 1502.0, 1498.0)
    del new_rows[day("1975-05-01")]
    diff = vf.compare(old, vf.parse(export(new_rows), today=day(TODAY)))
    assert diff["changed"] == [day("1975-03-04")] and diff["lost"] == [day("1975-05-01")]
    assert diff["added"] == [day("1975-07-04")]
    assert diff["new_rows"] == len([d for d in invented() if day("1976-02-27") < d < day(LAST)])


def test_compare_does_not_count_the_unfinished_newest_row_or_the_years_before_the_first_close():
    rows = invented(last="1976-03-01")
    rows[day("1976-03-01")] = (1499.0, 1499.0, 1499.0, 1499.0)  # an unfinished day
    rows[day("1974-12-27")] = FLAT
    del rows[day("1974-12-30")]
    diff = vf.compare(vf.parse(export(rows), today=day("1976-03-01")), vf.parse(export(invented()), today=day(TODAY)))
    assert (diff["changed"], diff["lost"], diff["added"]) == ([], [], [])


def test_an_older_export_loses_rows():
    old, new = (vf.parse(export(invented(last=last)), today=day(TODAY)) for last in (LAST, "1976-03-30"))
    assert vf.compare(old, new)["lost"] == [day("1976-03-30"), day("1976-03-31")]


# --- the server's reader -------------------------------------------------------------------------------------------------


@pytest.fixture
def clock():
    return {"now": float(day(TODAY) * vd.DAY + 3600)}


@pytest.fixture
def reader(tmp_path, clock):
    return vf.DailyFileReader(tmp_path / vf.FILE_NAME, now=lambda: clock["now"])


def put(path: Path, raw: bytes, stamp: int) -> None:
    path.write_bytes(raw)
    os.utime(path, ns=(stamp * 10**9, stamp * 10**9))


def test_the_reader_says_no_file_reads_one_that_arrives_and_forgets_one_that_goes(reader):
    assert reader.current() is None and reader.reason == "no_file"
    raw = export(invented())
    put(reader.path, raw, 1000)
    assert reader.current().sha256 == hashlib.sha256(raw).hexdigest()
    assert (reader.reason, reader.detail) == (None, "")
    reader.path.unlink()
    assert reader.current() is None and reader.reason == "no_file"
    put(reader.path, raw, 1000)  # the same size and time again
    assert reader.current() is not None and reader.reason is None


def test_the_reader_parses_only_when_the_size_or_the_time_changes(reader, monkeypatch):
    calls = []
    real = vf.parse
    monkeypatch.setattr(vf, "parse", lambda raw, *, today: calls.append(today) or real(raw, today=today))
    put(reader.path, export(invented()), 1000)
    assert reader.current() is reader.current() and len(calls) == 1
    put(reader.path, export(invented()), 2000)  # another time
    assert reader.current() is reader.current() and len(calls) == 2
    put(reader.path, export(invented(last="1976-03-31")), 2000)  # another size
    assert reader.current().facts()["last_date"] == "1976-03-30" and len(calls) == 3
    assert calls[0] == day(TODAY)


def test_a_refused_file_never_falls_back_to_the_one_before_it(reader):
    put(reader.path, export(invented()), 1000)
    assert reader.current() is not None
    put(reader.path, with_cell(0, "1976-03-29"), 2000)
    assert reader.current() is None and (reader.reason, reader.detail) == ("date_format", "line 6")
    assert reader.current() is None and reader.reason == "date_format"
    put(reader.path, export(invented()), 3000)
    assert reader.current() is not None and (reader.reason, reader.detail) == (None, "")


def test_a_future_date_is_looked_at_again_when_the_clock_has_moved(reader, clock):
    put(reader.path, export(invented()), 1000)
    clock["now"] -= 3 * vd.DAY  # the PC's clock is behind
    assert reader.current() is None and reader.reason == "future_date"
    assert reader.current() is None and reader.reason == "future_date"
    clock["now"] += 3 * vd.DAY
    assert reader.current() is not None and reader.reason is None  # the file itself did not change


@pytest.mark.parametrize("broken", ["stat", "read"])
def test_a_file_that_is_being_replaced_just_now_keeps_the_state_for_one_check(reader, monkeypatch, broken):
    first, second = export(invented()), export(invented(last="1976-03-31"))
    put(reader.path, first, 1000)
    before = reader.current()
    put(reader.path, second, 2000)

    def busy(*args, **kwargs):
        raise PermissionError(13, "Permission denied")  # what Windows gives

    with monkeypatch.context() as m:
        if broken == "stat":
            m.setattr(type(reader.path), "stat", busy)
        else:
            m.setattr(vf, "read_bytes", busy)
        assert reader.current() is before and reader.reason is None
    assert reader.current().sha256 == hashlib.sha256(second).hexdigest()


def test_a_file_replaced_while_it_is_read_is_read_again(reader, monkeypatch):
    """The size and the time are taken before the bytes: taken after them, the old bytes would pass for the new file."""
    first, second = export(invented()), export(invented(last="1976-03-31"))
    put(reader.path, first, 1000)
    real = vf.read_bytes

    def slow(path: Path) -> bytes:
        raw = real(path)
        put(reader.path, second, 2000)
        return raw

    with monkeypatch.context() as m:
        m.setattr(vf, "read_bytes", slow)
        assert reader.current().sha256 == hashlib.sha256(first).hexdigest()
    assert reader.current().sha256 == hashlib.sha256(second).hexdigest()


def test_a_huge_file_is_refused_without_being_read_whole(reader):
    with open(reader.path, "wb") as stream:
        stream.truncate(vf.MAX_BYTES * 3)
    assert len(vf.read_bytes(reader.path)) == vf.MAX_BYTES + 1
    assert reader.current() is None and reader.reason == "too_large"


# --- the prices stay out of the repository -----------------------------------------------------------------------------------

_HEAD = re.compile(r'"?Date"?[,;\t]"?Price"?[,;\t]"?Open"?[,;\t]"?High"?[,;\t]"?Low"?[,;\t]')
_CELL = r'"?\d[\d,]*\.\d+"?'
_ROW = re.compile(rf'^\W*\d\d/\d\d/\d{{4}}"?[,;\t]{_CELL}[,;\t]{_CELL}[,;\t]{_CELL}[,;\t]{_CELL}', re.M)


def holds_vendor_rows(raw: bytes) -> bool:
    """Whether these bytes hold the site's header line together with a price row, or a run of such rows without it."""
    text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8", errors="replace")
    rows = len(_ROW.findall(text))
    return rows >= 5 or (rows > 0 and _HEAD.search(text) is not None)


def git(*args: str) -> subprocess.CompletedProcess:
    env = {name: value for name, value in os.environ.items() if not name.upper().startswith("GIT_")}
    try:
        return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, env=env, timeout=60)
    except OSError:
        pytest.skip("git is not installed")


def test_the_search_for_vendor_rows_finds_them():
    raw = export(invented())
    lines = raw.decode("utf-8-sig").split("\n")
    assert holds_vendor_rows(raw) and holds_vendor_rows(export(invented(), end="\r\n"))
    assert holds_vendor_rows(raw.decode("utf-8-sig").encode("utf-16"))
    assert holds_vendor_rows("\n".join(lines[:2]).encode())  # the header and one row
    assert holds_vendor_rows("\n".join(lines[1:6]).encode())  # rows without the header
    assert holds_vendor_rows(("# A note\n\n" + "\n".join("    " + text for text in lines[:3])).encode())  # inside a text
    assert not holds_vendor_rows(HEAD.encode()) and not holds_vendor_rows(lines[1].encode())
    assert not holds_vendor_rows(Path(vf.__file__).read_bytes()) and not holds_vendor_rows(Path(__file__).read_bytes())


def test_no_file_of_the_repository_holds_the_vendors_header_with_price_rows():
    listed = git("ls-files", "-z", "--cached", "--others", "--exclude-standard")  # new files too: before they are committed
    if listed.returncode:
        pytest.skip("not a git checkout")
    names = [name for name in listed.stdout.decode("utf-8").split("\0") if name]
    assert "backend/app/main.py" in names
    found = [name for name in names if (ROOT / name).is_file() and holds_vendor_rows((ROOT / name).read_bytes())]
    assert found == []


@pytest.mark.parametrize("folder", ["", "docs/", "backend/tests/fixtures/", "data/"])
@pytest.mark.parametrize("name", [
    "XAU_USD Historical Data.csv", "XAU_USD Historical Data (1).csv", vf.FILE_NAME, "xauusd_daily_spot.previous.csv",
    "xauusd_daily_spot.0a1b2c3d.tmp.csv", "2026-12-23-xauusd_daily.csv",
])  # fmt: skip
def test_git_ignores_the_price_files_wherever_they_lie(folder, name):
    done = git("check-ignore", "-q", "--", folder + name)
    if done.returncode == 128:
        pytest.skip("not a git checkout")
    assert done.returncode == 0


def test_the_ignore_rules_hide_no_file_of_the_repository():
    done = git("ls-files", "-ci", "--exclude-standard")
    if done.returncode:
        pytest.skip("not a git checkout")
    assert done.stdout == b""
