"""The Federal Reserve Board's calendar: FOMC statements, press conferences and minutes.

Source (read 2026-12-03): https://www.federalreserve.gov/json/calendar.json, the
JSON behind the Board's public calendar page. UTF-8 with a byte-order mark, one
object::

    {"events": [{"title": "FOMC Meeting", "type": "FOMC", "month": "2026-12", "days": "9",
                 "time": "2:00 p.m.", "description": "&lt;p&gt;Two-day meeting, ...&lt;/p&gt;", ...}, ...],
     "announcement": [{"title": "...", "month": "...", "day": "...", "type": "other"}, ...]}

Field mapping. Only entries whose ``type`` is "FOMC" (stripped, any case) are read;
every other type ("Speeches", "Stat", "Beige", "Board", "events", ...), the
``announcement`` list (office closures) and the extra fields (``location``,
``live``, ``link``) are not:

- ``title``, stripped, HTML character references undone -> the kind, through
  ``common.match_kind("fed", ...)``: "FOMC Meeting" -> FOMC_DECISION (the statement,
  at the given time, normally 2:00 p.m.), "FOMC Press Conference" -> FOMC_PRESS
  (normally 2:30 p.m.), "FOMC Minutes" -> FOMC_MINUTES. Other titles are ignored.
- ``month`` ("YYYY-MM") and ``days`` -> the New York date. On an FOMC entry ``days``
  is one day of the month ("9": for a two-day meeting, the decision day). Other
  types list several ("1, 8, 15, 22, 29"); such a list on an FOMC entry is a bad
  row: which day carries the decision is never guessed.
- ``time`` -> New York wall-clock time with a.m. / p.m. ("2:00 p.m.",
  ``common.parse_clock``), turned into UTC seconds with ``common.new_york_to_utc``.
  An empty or unreadable time is a bad row, never a guessed 2:00 p.m. A time
  without a.m. / p.m. ("2:00") is a bad row too: the Board always writes one, and
  reading "2:00" as 02:00 would move the window by twelve hours.
- ``description`` (HTML, itself HTML-escaped) is read only to spot a strategy
  meeting (below).

Strategy meetings. The Committee may meet to discuss its monetary-policy strategy
without a policy decision: the 2027 schedule lists "October 26-27 Monetary Policy
Strategy Meeting", at which no decision is made (the Board's 2026-11-12 release).
An "FOMC Meeting" whose title or description says "strategy meeting" (and lists no
press conference), or says outright "no policy decision" / "without a policy
statement" / "no statement", gives no FOMC_DECISION: there is no statement to open
a window for. The test is narrow on purpose. "Statement on Longer-Run Goals and
Monetary Policy Strategy" (a January item of a normal meeting) is no strategy
meeting, and a strategy meeting that is missed costs only an extra window, while a
decision wrongly dropped would open none. When a press conference is listed, its
own HIGH window covers the afternoon anyway. The press conference and the minutes
of a strategy meeting are kept when the calendar lists them.

The calendar holds the current year (the 2026-12-03 copy also held 2017-2022 and
2025). ``parse`` returns every FOMC entry it can read; the provider keeps its
range. The file has no change stamp, so ``source_revision`` is None.

Defensive reading: the body is capped (``MAX_BYTES``), decoded as UTF-8 (a broken
byte becomes U+FFFD and spoils only the field it is in), parsed with ``json``
(control characters inside strings are allowed; nesting too deep for the parser
is a bad payload), and a description is read only up to ``DESCRIPTION_SCAN_MAX``
characters with a linear tag stripper: no DTD, no entity declaration is ever
honoured. A body that is not this JSON object, or one without a single FOMC entry
(a renamed ``type`` would otherwise look like "no meetings" and open no window),
raises ``CalendarError(kind="bad_payload")``. Bad-row reasons and notes are written
here and never repeat the server's text.
"""

from __future__ import annotations

import html
import json
import re
from typing import Any

from backend.app.news.base import BadRow, CalendarError, short
from backend.app.news.official.common import (
    MAX_BAD_ROWS,
    TIMEOUT,
    TITLE_MAX,
    TITLE_SCAN_MAX,
    Get,
    SourceEvent,
    SourceRead,
    fetch_bytes,
    match_kind,
    new_york_date,
    new_york_to_utc,
    parse_clock,
)

SOURCE = "fed"
URL = "https://www.federalreserve.gov/json/calendar.json"
ACCEPT = "application/json"
MAX_BYTES = 4 * 1024 * 1024  # the 2026-12-03 copy, ten years of entries, was 0.55 MB
FOMC_TYPE = "fomc"
DESCRIPTION_SCAN_MAX = 4000  # a description is read this far (real ones are a few hundred characters)
NOTE_DATES_MAX = 5

_MONTH = re.compile(r"([0-9]{4})-([0-9]{2})", re.ASCII)
_MERIDIEM = re.compile(r".*[0-9] ?[ap]\.? ?m\.?", re.IGNORECASE | re.ASCII | re.DOTALL)
_PRESS = re.compile(r"(?<!\bno )\bpress[ -]conference\b")  # "no press conference" lists none
_STRATEGY = re.compile(r"\bstrategy[ -](?:review[ -])?(?:meeting|session)\b")
_NO_DECISION = re.compile(
    r"\b(?:no |without (?:a |any )?)(?:(?:monetary )?policy |rate |interest[ -]rate |fomc |post-meeting )?"
    r"(?:decision|statement)s?\b(?! on longer)"
    r"|\bno (?:monetary )?policy (?:action|announcement)s?\b"
)


def read(get: Get = fetch_bytes, timeout: float = TIMEOUT) -> SourceRead:
    """Fetch the Board's calendar with ``get`` and parse it. Raises CalendarError."""
    return parse(get(URL, MAX_BYTES, timeout, ACCEPT))


def parse(body: bytes) -> SourceRead:
    """The FOMC events of one calendar.json answer. Raises CalendarError when the whole body is unusable.

    Rows that cannot be read become ``BadRow`` (1-based position in ``events``) and are
    left out; unknown titles and other types are ignored. Events come sorted by time,
    the same (kind, time) only once.
    """
    if not isinstance(body, (bytes, bytearray, memoryview)):
        raise TypeError("the calendar body must be bytes")
    if len(body) > MAX_BYTES:
        raise CalendarError("the Federal Reserve calendar is larger than the cap", kind="too_large")
    entries = _entries(_load(bytes(body)))
    events: dict[tuple[str, int], SourceEvent] = {}
    bad: list[BadRow] = []
    bad_total = 0
    fomc_total = 0
    strategy_dates: list[str] = []
    for position, item in enumerate(entries, start=1):
        if not isinstance(item, dict):
            bad_total += 1
            if len(bad) < MAX_BAD_ROWS:
                bad.append(BadRow(position, "an entry that is not an object"))
            continue
        if not is_fomc_type(item.get("type")):
            continue
        fomc_total += 1
        try:
            event = _event(item)
        except _StrategyMeeting as skipped:
            strategy_dates.append(skipped.date)
            continue
        except ValueError as error:
            bad_total += 1
            if len(bad) < MAX_BAD_ROWS:
                bad.append(BadRow(position, short(error, 120)))
            continue
        if event is not None:
            events.setdefault((event.kind, event.scheduled_at), event)
    if fomc_total == 0:
        raise CalendarError("the Federal Reserve calendar lists no FOMC entry", kind="bad_payload")
    ordered = tuple(sorted(events.values(), key=lambda e: (e.scheduled_at, e.kind)))
    return SourceRead(SOURCE, ordered, tuple(bad), note=_note(strategy_dates, bad_total - len(bad)))


def is_fomc_type(value: Any) -> bool:
    """Whether an entry's ``type`` is "FOMC" (stripped, any case)."""
    return isinstance(value, str) and len(value) <= 40 and value.strip().lower() == FOMC_TYPE


def description_text(raw: Any) -> str:
    """A description as plain lower-case text: references undone, tags dropped, white space collapsed.

    The field is HTML that was HTML-escaped once more, so references are undone before
    and after the tags are dropped. Only the first ``DESCRIPTION_SCAN_MAX`` characters
    are read; anything that is not text reads as "".
    """
    if not isinstance(raw, str):
        return ""
    text = html.unescape(_strip_tags(html.unescape(raw[:DESCRIPTION_SCAN_MAX])))
    return " ".join(text.split()).lower()


def is_strategy_meeting(title: str, description: Any) -> bool:
    """Whether an "FOMC Meeting" entry says it is a meeting without a policy decision (module docstring)."""
    text = " ".join(f"{title[:TITLE_SCAN_MAX]} {description_text(description)}".split()).lower()
    if _NO_DECISION.search(text):
        return True
    return bool(_STRATEGY.search(text)) and not _PRESS.search(text)


class _StrategyMeeting(Exception):
    """An "FOMC Meeting" without a policy decision: left out on purpose, not a bad row."""

    def __init__(self, date: str) -> None:
        super().__init__(date)
        self.date = date


def _load(body: bytes) -> Any:
    text = body.decode("utf-8-sig", errors="replace")
    failure: CalendarError | None = None
    data: Any = None
    try:
        data = json.loads(text, strict=False)
    except (ValueError, RecursionError):
        failure = CalendarError("the Federal Reserve calendar is not JSON", kind="bad_payload")
    if failure is not None:
        raise failure  # raised outside the except block: nothing that saw the body is chained to it
    return data


def _entries(data: Any) -> list[Any]:
    if not isinstance(data, dict) or not isinstance(data.get("events"), list):
        raise CalendarError("the Federal Reserve calendar has no list of events", kind="bad_payload")
    return data["events"]


def _event(item: dict[str, Any]) -> SourceEvent | None:
    """The event of one FOMC entry, None for a title no kind knows. Raises ValueError or _StrategyMeeting."""
    raw_title = item.get("title")
    if not isinstance(raw_title, str):
        raise ValueError("an FOMC entry without a title")
    if len(raw_title) > TITLE_SCAN_MAX * 4:
        return None  # far longer than any title the Board writes: no kind matches it
    title = html.unescape(raw_title).strip()
    kind = match_kind(SOURCE, title)
    if kind is None:
        return None
    if kind == "FOMC_DECISION" and is_strategy_meeting(title, item.get("description")):
        raise _StrategyMeeting(_date_label(item))
    year, month = _month(item.get("month"))
    day = _day(item.get("days"))
    hour, minute = _clock(item.get("time"))
    try:
        scheduled_at = new_york_to_utc(year, month, day, hour, minute)
    except ValueError as error:
        raise ValueError(f"date: {error}") from None
    return SourceEvent(kind, SOURCE, new_york_date(scheduled_at), scheduled_at, short(title, TITLE_MAX))


def _month(value: Any) -> tuple[int, int]:
    found = _MONTH.fullmatch(value.strip()) if isinstance(value, str) and len(value) <= 20 else None
    if found is None:
        raise ValueError("month is not YYYY-MM")
    return int(found.group(1)), int(found.group(2))


def _day(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError("days is not a day of the month")
    if isinstance(value, int):
        return value  # its range is checked with the date
    if not isinstance(value, str) or len(value) > 200:
        raise ValueError("days is not a day of the month")
    text = value.strip()
    if "," in text:
        raise ValueError("days lists several days for one FOMC entry")
    if not (text.isascii() and text.isdigit() and len(text) <= 2):
        raise ValueError("days is not a day of the month")
    return int(text)


def _clock(value: Any) -> tuple[int, int]:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("no time")
    if len(value) > 20 or not _MERIDIEM.fullmatch(value.strip()):
        raise ValueError("time is not a clock time with a.m. or p.m.")
    try:
        return parse_clock(value)
    except ValueError:
        raise ValueError("time is not a clock time with a.m. or p.m.") from None


def _date_label(item: dict[str, Any]) -> str:
    """The New York date of an entry for a note ("YYYY-MM-DD"), or "?" when it cannot be read."""
    try:
        year, month = _month(item.get("month"))
        day = _day(item.get("days"))
        new_york_to_utc(year, month, day, 12, 0)
    except ValueError:
        return "?"
    return f"{year:04d}-{month:02d}-{day:02d}"


def _strip_tags(text: str) -> str:
    """``text`` without its tags, in one pass (no regular expression that could backtrack).

    Every ``<...>`` becomes a space; an unclosed ``<`` drops the rest of the text.
    """
    parts: list[str] = []
    position = 0
    while True:
        start = text.find("<", position)
        if start < 0:
            parts.append(text[position:])
            break
        parts.append(text[position:start])
        end = text.find(">", start + 1)
        if end < 0:
            break
        parts.append(" ")
        position = end + 1
    return "".join(parts)


def _note(strategy_dates: list[str], unlisted_bad: int) -> str | None:
    """A short note written here: strategy meetings left out, bad rows past the cap."""
    notes = []
    if strategy_dates:
        shown = ", ".join(strategy_dates[:NOTE_DATES_MAX]) + (", ..." if len(strategy_dates) > NOTE_DATES_MAX else "")
        notes.append(f"FOMC strategy meeting without a policy decision, no decision window: {shown}")
    if unlisted_bad > 0:
        notes.append(f"{unlisted_bad} more unreadable FOMC entries not listed")
    return "; ".join(notes) or None
