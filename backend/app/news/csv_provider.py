"""A calendar kept by hand, or a test fixture, as a CSV file.

Header (the first seven columns are required, in any order):

    id,name,currency,impact,scheduled_at,status,source_url[,time_precision,actual,forecast,previous]

- ``id``: stable for the event; change the time, keep the id (a new revision is recorded).
- ``currency``: three letters, e.g. USD.
- ``impact``: high | medium | low.
- ``scheduled_at``: ISO 8601 with ``Z`` or an offset, e.g. ``2026-12-04T13:30:00Z`` or
  ``2026-12-04T08:30:00-05:00`` (New York winter time; ``-04:00`` in summer). A time
  without either is a bad row: it is never guessed.
- ``status``: scheduled | confirmed | released | tentative | postponed | cancelled.
- ``source_url``: empty or an https address.
- ``time_precision`` (optional, default exact): exact | estimated | date.
- ``actual``, ``forecast``, ``previous`` (optional): a number, ``%`` allowed, or empty.

Rows that break a rule are reported (line and reason) and left out; the rest is used.
"""

from __future__ import annotations

import csv
import io
import re
from pathlib import Path

from backend.app.core import newswindow as nw
from backend.app.news.base import (
    IMPACT_WORDS,
    BadRow,
    CalendarError,
    CalendarEvent,
    CalendarProvider,
    FetchResult,
    https_url,
    parse_number,
    parse_time,
    short,
)

REQUIRED = ("id", "name", "currency", "impact", "scheduled_at", "status", "source_url")
OPTIONAL = ("time_precision", "actual", "forecast", "previous")
CSV_STATUSES = tuple(s for s in nw.STATUSES if s != nw.REMOVED)
MAX_BYTES = 2_000_000
MAX_BAD_ROWS = 50


class CsvCalendar(CalendarProvider):
    name = "csv"
    network = False

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def file_stamp(self) -> float | None:
        try:
            return self.path.stat().st_mtime
        except OSError:
            return None

    def fetch(self, start: int, end: int) -> FetchResult:
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            raise CalendarError(f"calendar file {self.path.name} not found", kind="file_missing") from None
        except OSError as error:
            raise CalendarError(f"calendar file {self.path.name} cannot be read ({type(error).__name__})", kind="bad_file") from None
        if len(raw) > MAX_BYTES:
            raise CalendarError(f"calendar file {self.path.name} is larger than {MAX_BYTES} bytes", kind="bad_file")
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise CalendarError(f"calendar file {self.path.name} is not UTF-8", kind="bad_file") from None
        return parse_csv(text, start, end)


def parse_csv(text: str, start: int, end: int) -> FetchResult:
    """The events of a calendar CSV inside [start, end), and the rows that could not be read."""
    reader = csv.DictReader(io.StringIO(text))
    header = [name.strip().lower() for name in (reader.fieldnames or [])]
    missing = [name for name in REQUIRED if name not in header]
    if missing:
        raise CalendarError(f"calendar file header lacks {', '.join(missing)}", kind="bad_file")
    reader.fieldnames = header
    events: list[CalendarEvent] = []
    bad: list[BadRow] = []
    seen: set[str] = set()
    for row in reader:
        line = reader.line_num
        if not any((value or "").strip() for key, value in row.items() if key is not None):
            continue  # an empty line
        try:
            event = _event(row)
        except ValueError as error:
            if len(bad) < MAX_BAD_ROWS:
                bad.append(BadRow(line, short(error, 120)))
            continue
        if event.id in seen:
            if len(bad) < MAX_BAD_ROWS:
                bad.append(BadRow(line, f"id {short(event.id, 40)} appears twice; the first row is used"))
            continue
        seen.add(event.id)
        if start <= event.scheduled_at < end:
            events.append(event)
    return FetchResult(tuple(sorted(events, key=lambda e: (e.scheduled_at, e.id))), tuple(bad))


def _cell(row: dict, name: str) -> str:
    value = row.get(name)
    return "" if value is None else str(value).strip()


def _event(row: dict) -> CalendarEvent:
    if None in row:
        raise ValueError("more cells than the header has columns")
    event_id = _cell(row, "id")
    if not event_id or len(event_id) > 80 or not re.fullmatch(r"[A-Za-z0-9_.:\-]+", event_id):
        raise ValueError("id must be 1-80 letters, digits or _ . : -")
    name = short(_cell(row, "name"), 120)
    if not name:
        raise ValueError("name is empty")
    currency = _cell(row, "currency").upper()
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("currency must be three letters (e.g. USD)")
    impact = IMPACT_WORDS.get(_cell(row, "impact").lower())
    if impact is None:
        raise ValueError("impact must be high, medium or low")
    try:
        scheduled_at = parse_time(_cell(row, "scheduled_at"))
    except ValueError as error:
        raise ValueError(f"scheduled_at: {error}") from None
    status = _cell(row, "status").lower()
    if status not in CSV_STATUSES:
        raise ValueError("status must be one of " + ", ".join(CSV_STATUSES))
    url_text = _cell(row, "source_url")
    source_url = https_url(url_text)
    if url_text and source_url is None:
        raise ValueError("source_url must be empty or an https address")
    precision = _cell(row, "time_precision").lower() or nw.EXACT
    if precision not in nw.PRECISIONS:
        raise ValueError("time_precision must be exact, estimated or date")
    numbers = {}
    for name_ in ("actual", "forecast", "previous"):
        cell = _cell(row, name_)
        number = parse_number(cell)
        if cell and number is None:
            raise ValueError(f"{name_} must be a number or empty")
        numbers[name_] = number
    return CalendarEvent(
        id=event_id,
        provider="csv",
        name=name,
        currency=currency,
        impact=impact,
        scheduled_at=scheduled_at,
        time_precision=precision,
        status=status,
        source_url=source_url,
        **numbers,
    )
