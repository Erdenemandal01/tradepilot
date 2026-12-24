"""The owner's hand-exported daily spot file (data/xauusd_daily_spot.csv): read, checked, never written by the server.

The format is Investing.com's US-English export: "Date","Price","Open","High","Low","Change %"; dates MM/DD/YYYY,
newest first; thousands commas; UTF-8 with or without a BOM. Anything else is refused with a code, never guessed.
The file stays out of git, is not copied by the backups, and no row or price of it leaves the server.
"""

from __future__ import annotations

import csv
import hashlib
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import numpy as np

from backend.app.core import sessions
from backend.app.core import volcone_daily as vd

FILE_NAME = "xauusd_daily_spot.csv"
HEADER = ["Date", "Price", "Open", "High", "Low", "Change %"]
MAX_BYTES = 5_000_000
LIST_ABS_RETURN = 0.10  # listed for the owner by the import script, kept in the sample
_DATE = re.compile(r"(\d{2})/(\d{2})/(\d{4})", re.ASCII)
_NUMBER = re.compile(r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?", re.ASCII)


def iso(day: int) -> str:
    return "%04d-%02d-%02d" % sessions.civil_from_days(int(day))


def read_bytes(path: str | Path) -> bytes:
    """The file's bytes, at most one more than ``parse`` takes: a huge file is refused without being read whole."""
    with open(path, "rb") as stream:
        return stream.read(MAX_BYTES + 1)


@dataclass(frozen=True)
class DailyFile:
    """One accepted file: every row as given (ascending), the usable series and what the page and the log name."""

    sha256: str  # of the file's bytes
    day: np.ndarray
    close: np.ndarray
    daily: vd.Daily

    def facts(self) -> dict[str, Any]:
        """Dates and counts only, never a price."""
        return {"sha256": self.sha256, "rows": len(self.day), "used_rows": len(self.daily),
                "sunday_rows": int(((self.day + 3) % 7 == 6).sum()),
                "first_date": iso(self.daily.day[0]), "last_date": iso(self.daily.day[-1]),
                "first_year": sessions.civil_from_days(int(self.daily.day[1]))[0]}


def parse(raw: bytes, *, today: int) -> DailyFile:
    """The whole file or ``vd.DailyError``. ``today``: the UTC date (days since 1970-01-01) a row may not pass."""
    if len(raw) > MAX_BYTES:
        raise vd.DailyError("too_large")
    try:
        rows = [row for row in csv.reader(raw.decode("utf-8-sig").splitlines()) if row]
    except (UnicodeDecodeError, csv.Error) as error:
        raise vd.DailyError("not_text") from error
    if not rows or [cell.strip() for cell in rows[0]] != HEADER:
        raise vd.DailyError("header")
    day, values = [], []
    for number, row in enumerate(rows[1:], start=2):
        found = _DATE.fullmatch(row[0].strip()) if len(row) == len(HEADER) else None
        if found is None:
            raise vd.DailyError("date_format", f"line {number}")
        month, dom, year = (int(part) for part in found.groups())
        days = sessions.days_from_civil(year, month, dom) if 1 <= month <= 12 and 1 <= dom <= 31 else None
        if days is None or sessions.civil_from_days(days) != (year, month, dom):
            raise vd.DailyError("date_format", f"line {number}")
        cells = [cell.strip() for cell in row[1:5]]
        if not all(_NUMBER.fullmatch(cell) for cell in cells):
            raise vd.DailyError("number_format", f"line {number}")
        day.append(days)
        values.append([float(cell.replace(",", "")) for cell in cells])
    if len(day) < 2:
        raise vd.DailyError("too_few_rows")
    days_asc = np.array(day[::-1], dtype=np.int64)
    price, opening, high, low = np.array(values[::-1], dtype=np.float64).T
    if (np.diff(days_asc) <= 0).any():
        raise vd.DailyError("order", "the export is newest first, one row a day")
    if int(days_asc[-1]) > int(today) + 1:
        raise vd.DailyError("future_date")
    if (opening > high).any() or (opening < low).any():
        raise vd.DailyError("ohlc")
    daily = vd.prepare(days_asc, high, low, price)
    return DailyFile(sha256=hashlib.sha256(raw).hexdigest(), day=days_asc, close=price, daily=daily)


def compare(old: DailyFile, new: DailyFile) -> dict[str, Any]:
    """What a re-export changes in the rows the old file used. Used rows only on both sides: the unfinished newest row
    and a Sunday row that is still to be merged never count as a change."""
    before = dict(zip(old.daily.day.tolist(), old.daily.close.tolist()))
    after = dict(zip(new.daily.day.tolist(), new.daily.close.tolist()))
    edge = int(old.daily.day[-1])
    return {"changed": [d for d, price in before.items() if d in after and after[d] != price],
            "lost": [d for d in before if d not in after],
            "added": [d for d in after if d <= edge and d not in before],
            "new_rows": sum(d > edge for d in after)}


class DailyFileReader:
    """The file seen by the server: re-read when its size or time changes. ``current()`` gives the accepted file or
    None with ``reason`` ("no_file" or a DailyError code) and ``detail``. A refused file never falls back to the one
    before it. ``future_date`` is looked at again every time: the clock may pass the date without the file changing."""

    def __init__(self, path: str | Path, now: Callable[[], float] = time.time) -> None:
        self.path = Path(path)
        self._now = now
        self._lock = threading.Lock()
        self._key: tuple[int, int] | None = None
        self._file: DailyFile | None = None
        self.reason: str | None = "no_file"
        self.detail = ""

    def current(self) -> DailyFile | None:
        with self._lock:
            try:
                st = self.path.stat()
            except (FileNotFoundError, NotADirectoryError):
                self._key, self._file, self.reason, self.detail = None, None, "no_file", ""
                return None
            except OSError:
                return self._file  # there, but not to be looked at just now (Windows, during a replace)
            key = (st.st_size, st.st_mtime_ns)
            if key != self._key:
                try:
                    raw = read_bytes(self.path)
                except OSError:
                    return self._file  # being replaced just now: the next check reads it
                try:
                    self._file, self.reason, self.detail = parse(raw, today=int(self._now()) // vd.DAY), None, ""
                except vd.DailyError as error:
                    self._file, self.reason, self.detail = None, error.code, error.detail
                self._key = None if self.reason == "future_date" else key
            return self._file
