"""BEA's release schedule (an iCalendar file), read for GDP and Personal Income and Outlays.

Source: the Bureau of Economic Analysis' calendar subscription
https://www.bea.gov/news/schedule/ics/online-calendar-subscription.ics (read 2026-12-03:
about 43 KB, every BEA release from January 2025 to December 2027, no key, no login).
Two kinds are kept (``common.KINDS``): GDP (advance, second and third estimate) and PCE
("Personal Income and Outlays", the release that carries the PCE price index).
Everything else BEA lists (trade, GDP or personal income by state, county or industry,
satellite accounts) matches no kind and is ignored without a bad row.

The file as BEA writes it (RFC 5545):
- CRLF line ends; a long line is folded: a line that starts with one space (or tab)
  continues the one before it. A fold may cut through an escape (``State GDP\\`` + CRLF +
  `` , and``), so lines are unfolded first and unescaped afterwards;
- one VEVENT per release with SUMMARY (text with the escapes ``\\,`` ``\\;`` ``\\\\`` ``\\n``),
  DTSTART, DURATION, DTSTAMP, UID, SEQUENCE and DESCRIPTION;
- DTSTART in UTC, ``DTSTART:20310130T133000Z`` or ``DTSTART;VALUE=DATE-TIME:20310130T133000Z``
  (BEA's 8:30 a.m. is 13:30Z in winter and 12:30Z in summer; 10:00 a.m. releases are
  15:00Z / 14:00Z). DTSTAMP comes in the same two forms; SEQUENCE was 0 to 5. The
  calendar carries a ``TZID:America/New_York`` line of its own; UTC times do not use it.

Reading rules. A row that breaks one becomes a ``BadRow`` (line = the line of its
``BEGIN:VEVENT``) with a short reason written here, never quoting the file, and is left
out, never guessed:
- DTSTART with ``Z`` is UTC. ``DTSTART;TZID=America/New_York`` (also ``US/Eastern`` or
  ``US-Eastern``, quoted or not) is New York wall-clock time, turned into UTC with
  ``common.new_york_to_utc`` (the US rules, whatever VTIMEZONE the file may define).
  A time without a zone ("floating"), a date without a time, another zone, TZID
  together with ``Z`` and a year outside 2007-2100 are refused.
- ``source_revision`` is ``"DTSTAMP/SEQUENCE"`` (made up: ``"20310901T100000Z/0"``).
  SEQUENCE is 0 when absent, as RFC 5545 says. Without a readable DTSTAMP or with an unreadable
  SEQUENCE it is None; the event is kept, since the stamp only marks a change.
- SUMMARY, DTSTART, DTSTAMP, UID, SEQUENCE or STATUS given twice, an unreadable line
  inside the event, a repeating event (RRULE, RDATE, RECURRENCE-ID) and an event not
  closed by ``END:VEVENT`` are bad rows. ``STATUS:CANCELLED`` drops the event.
- One UID in several relevant events (RFC 5545 forbids it without RECURRENCE-ID): when
  they all read the same, one is kept; otherwise each is a bad row and none is kept.
- These checks apply only to events whose SUMMARY is GDP or PCE, and to events without
  a SUMMARY (they might be either): a broken row of a release that is ignored anyway is
  no bad row.

The whole answer is refused with ``CalendarError``: kind ``bad_payload`` when it is not an
iCalendar file (its first line is not ``BEGIN:VCALENDAR``), when it ends before
``END:VCALENDAR`` (a cut answer would silently lose releases) or nests components deeper
than ``MAX_DEPTH``; kind ``too_large`` above ``MAX_BYTES`` (the getter refuses those
already). The body is decoded as UTF-8 (a BOM is dropped, bytes that are not UTF-8 are
replaced); NUL bytes, huge lines and long runs of folds are read in linear time.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

from backend.app.news.base import BadRow, CalendarError, short
from backend.app.news.official.common import (
    MAX_BAD_ROWS,
    MAX_YEAR,
    MIN_YEAR,
    TIMEOUT,
    TITLE_MAX,
    Get,
    SourceEvent,
    SourceRead,
    fetch_bytes,
    match_kind,
    new_york_date,
    new_york_to_utc,
)

SOURCE = "bea"
URL = "https://www.bea.gov/news/schedule/ics/online-calendar-subscription.ics"
ACCEPT = "text/calendar, text/plain;q=0.9, */*;q=0.5"
MAX_BYTES = 1_000_000  # the file was 43 KB on 2026-12-03
MAX_DEPTH = 8  # VCALENDAR > VEVENT > VALARM is 3; deeper nesting is no calendar BEA writes
KEEP = ("GDP", "PCE")  # the kinds BEA's calendar is read for
NEW_YORK_TZIDS = frozenset({"america/new_york", "us/eastern", "us-eastern"})
SINGLE = ("SUMMARY", "DTSTART", "DTSTAMP", "UID", "SEQUENCE", "STATUS")  # at most once per event
REPEATS = ("RRULE", "RDATE", "RECURRENCE-ID")  # a repeating event is not read
_WANTED = frozenset(SINGLE + REPEATS)  # the only properties kept while reading

_LINE_END = re.compile(r"\r\n|\r|\n")
_NAME = re.compile(r"[A-Za-z0-9-]{1,64}")
_PARAM = re.compile(r';([A-Za-z0-9-]{1,64})=("[^"]*"|[^";:,]*)((?:,(?:"[^"]*"|[^";:,]*))*)')
_ESCAPE = re.compile(r"\\([\\;,nN])")
_DATE_TIME = re.compile(r"([0-9]{4})([0-9]{2})([0-9]{2})T([0-9]{2})([0-9]{2})([0-9]{2})(Z?)")
_DATE_ONLY = re.compile(r"[0-9]{8}")
_STAMP = re.compile(r"[0-9]{8}T[0-9]{6}Z")
_SEQUENCE = re.compile(r"[0-9]{1,9}")


def _bad_payload(message: str) -> CalendarError:
    return CalendarError(message, kind="bad_payload")


# --- lines ---------------------------------------------------------------------------------------


def unfold(text: str) -> list[tuple[int, str]]:
    """The logical lines of an iCalendar text, each with the (1-based) line it starts on.

    A line that starts with a space or a tab continues the line before it (RFC 5545
    folding; that one character is removed). Empty lines are dropped.
    """
    lines: list[tuple[int, list[str]]] = []
    for number, line in enumerate(_LINE_END.split(text), start=1):
        if line[:1] in (" ", "\t"):
            if lines:
                lines[-1][1].append(line[1:])
            continue
        lines.append((number, [line]))
    joined = ((number, "".join(parts)) for number, parts in lines)
    return [(number, line) for number, line in joined if line]


def content_line(line: str) -> tuple[str, dict[str, str], str] | None:
    """(NAME, {PARAMETER: value}, value) of one unfolded line, or None when it is not one.

    Names are upper case. A parameter value keeps its quotes and commas as written; a
    parameter given twice makes the line unreadable.
    """
    found = _NAME.match(line)
    if found is None:
        return None
    position = found.end()
    params: dict[str, str] = {}
    while line.startswith(";", position):
        param = _PARAM.match(line, position)
        if param is None:
            return None
        key = param.group(1).upper()
        if key in params:
            return None
        params[key] = param.group(2) + param.group(3)
        position = param.end()
    if not line.startswith(":", position):
        return None
    return found.group(0).upper(), params, line[position + 1 :]


def unescape(text: str) -> str:
    """ICS text with ``\\\\``, ``\\,``, ``\\;`` and ``\\n`` undone. Other backslashes are kept as written."""
    return _ESCAPE.sub(lambda m: "\n" if m.group(1) in "nN" else m.group(1), text)


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] == '"':
        return value[1:-1]
    return value


# --- times ---------------------------------------------------------------------------------------


def _utc_seconds(year: int, month: int, day: int, hour: int, minute: int, second: int) -> int:
    try:
        moment = datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)
    except ValueError:
        raise ValueError("DTSTART is not a valid date or time") from None
    return int(moment.timestamp())


def read_start(params: dict[str, str], value: str) -> int:
    """UTC seconds of a DTSTART (its parameters and value). Raises ValueError with a short reason."""
    kind = _unquote(params.get("VALUE", "DATE-TIME")).upper()
    text = value.strip()
    if kind == "DATE" or _DATE_ONLY.fullmatch(text):
        raise ValueError("DTSTART is a date without a time")
    found = _DATE_TIME.fullmatch(text)
    if kind != "DATE-TIME" or found is None:
        raise ValueError("DTSTART is not a date-time")
    year, month, day, hour, minute, second = (int(found.group(i)) for i in range(1, 7))
    utc = found.group(7) == "Z"
    zone = params.get("TZID")
    if zone is not None and utc:
        raise ValueError("DTSTART has both TZID and Z")
    if not MIN_YEAR <= year <= MAX_YEAR:
        raise ValueError(f"DTSTART year outside {MIN_YEAR}-{MAX_YEAR}")
    if second > 59:
        raise ValueError("DTSTART is not a valid date or time")
    if utc:
        return _utc_seconds(year, month, day, hour, minute, second)
    if zone is None:
        raise ValueError("DTSTART has no time zone (floating time)")
    if _unquote(zone).lower() not in NEW_YORK_TZIDS:
        raise ValueError("DTSTART time zone is not New York")
    try:
        return new_york_to_utc(year, month, day, hour, minute) + second
    except ValueError:
        raise ValueError("DTSTART is not a valid date or time") from None


# --- components ----------------------------------------------------------------------------------


@dataclass
class _Event:
    """One VEVENT as read: the properties this module uses, at most two copies of each."""

    line: int
    props: dict[str, list[tuple[dict[str, str], str]]] = field(default_factory=dict)
    unreadable: bool = False
    unclosed: bool = False

    def add(self, name: str, params: dict[str, str], value: str) -> None:
        if name in _WANTED:
            copies = self.props.setdefault(name, [])
            if len(copies) < 2:
                copies.append((params, value))

    def single(self, name: str) -> tuple[dict[str, str], str] | None:
        """The one copy of ``name``, or None. Raises ValueError when it is given twice."""
        copies = self.props.get(name, [])
        if len(copies) > 1:
            raise ValueError(f"{name} appears more than once")
        return copies[0] if copies else None


def components(lines: list[tuple[int, str]]) -> list[_Event]:
    """The VEVENTs directly inside the first VCALENDAR, in order. Raises CalendarError (bad_payload).

    Properties of nested components (VALARM, a VTIMEZONE's STANDARD / DAYLIGHT) are not
    the event's. An ``END`` that closes an outer component while the event is open leaves
    the event unclosed (a bad row later); a stray ``END`` inside an event makes it unreadable.
    """
    stack: list[str] = []
    current: _Event | None = None
    events: list[_Event] = []
    for number, line in lines:
        parsed = content_line(line)
        if parsed is None:
            if current is not None:
                current.unreadable = True
            continue
        name, params, value = parsed
        if name == "BEGIN":
            if len(stack) >= MAX_DEPTH:
                raise _bad_payload("the BEA calendar nests components too deep")
            stack.append(value.strip().upper())
            if len(stack) == 2 and stack[1] == "VEVENT":
                current = _Event(number)
        elif name == "END":
            closing = value.strip().upper()
            if closing not in stack:
                if current is not None:
                    current.unreadable = True
                continue
            while True:
                depth, top = len(stack), stack.pop()
                if depth == 2 and current is not None:
                    current.unclosed = not (top == closing == "VEVENT")
                    events.append(current)
                    current = None
                if top == closing:
                    break
            if not stack:
                return events  # END:VCALENDAR: whatever follows is not read
        elif current is not None and len(stack) == 2:
            current.add(name, params, value)
    raise _bad_payload("the BEA calendar ends before END:VCALENDAR")


# --- events --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Kept:
    line: int
    uid: str | None
    event: SourceEvent | None  # None: cancelled


def revision(event: _Event) -> str | None:
    """``"DTSTAMP/SEQUENCE"`` of an event, or None without a readable DTSTAMP or SEQUENCE."""
    stamp = event.single("DTSTAMP")
    sequence = event.single("SEQUENCE")
    stamp_text = stamp[1].strip() if stamp is not None else ""
    if not _STAMP.fullmatch(stamp_text):
        return None
    if sequence is None:
        return f"{stamp_text}/0"
    sequence_text = sequence[1].strip()
    if not _SEQUENCE.fullmatch(sequence_text):
        return None
    return f"{stamp_text}/{int(sequence_text)}"


def read_event(event: _Event) -> _Kept | None:
    """What one VEVENT gives: a kept (or cancelled) event, or None to ignore it. Raises ValueError (a bad row)."""
    summaries = event.props.get("SUMMARY", [])
    if not summaries:
        raise ValueError("event without SUMMARY")
    titles = [unescape(value) for _, value in summaries]
    kinds = [match_kind(SOURCE, title) for title in titles]
    if not any(kind in KEEP for kind in kinds):
        return None
    if event.unclosed:
        raise ValueError("event not closed by END:VEVENT")
    if event.unreadable:
        raise ValueError("the event has an unreadable line")
    for name in SINGLE:
        event.single(name)  # raises when given twice
    if any(name in event.props for name in REPEATS):
        raise ValueError("repeating events (RRULE, RDATE, RECURRENCE-ID) are not read")
    uid_line = event.single("UID")
    uid = (uid_line[1].strip() or None) if uid_line is not None else None
    status = event.single("STATUS")
    if status is not None and status[1].strip().upper() == "CANCELLED":
        return _Kept(event.line, uid, None)
    start = event.single("DTSTART")
    if start is None:
        raise ValueError("event without DTSTART")
    scheduled_at = read_start(*start)
    kept = SourceEvent(
        kind=str(kinds[0]),
        source=SOURCE,
        et_date=new_york_date(scheduled_at),
        scheduled_at=scheduled_at,
        title=short(titles[0], TITLE_MAX),
        source_revision=revision(event),
    )
    return _Kept(event.line, uid, kept)


def one_per_uid(kept: list[_Kept]) -> tuple[list[_Kept], list[BadRow]]:
    """Kept events with each UID once: identical copies collapse, differing ones all become bad rows."""
    groups: dict[str, list[_Kept]] = {}
    result: list[_Kept] = []
    for item in kept:
        if item.uid is None:
            result.append(item)
        else:
            groups.setdefault(item.uid, []).append(item)
    bad: list[BadRow] = []
    for items in groups.values():
        if len({item.event for item in items}) == 1:
            result.append(items[0])
        else:
            bad.extend(BadRow(item.line, "one UID with different contents") for item in items)
    return result, bad


def parse(body: bytes) -> SourceRead:
    """BEA's GDP and Personal Income and Outlays releases from the calendar file. Raises CalendarError.

    Events come sorted by time; past ones are included (the provider picks its range).
    """
    if not isinstance(body, (bytes, bytearray, memoryview)):
        raise TypeError("the body must be bytes")
    if len(body) > MAX_BYTES:
        raise CalendarError("the BEA calendar is larger than the cap", kind="too_large")
    text = bytes(body).decode("utf-8", errors="replace")
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = unfold(text)
    if not lines or lines[0][1].strip().upper() != "BEGIN:VCALENDAR":
        raise _bad_payload("the BEA answer is not an iCalendar file")
    kept: list[_Kept] = []
    bad: list[BadRow] = []
    for event in components(lines):
        try:
            item = read_event(event)
        except ValueError as error:
            bad.append(BadRow(event.line, short(error, 120)))
            continue
        if item is not None:
            kept.append(item)
    kept, clashes = one_per_uid(kept)
    bad = sorted(bad + clashes, key=lambda row: row.line or 0)
    events = sorted((item.event for item in kept if item.event is not None), key=lambda e: (e.scheduled_at, e.kind, e.title))
    note = None
    if len(bad) > MAX_BAD_ROWS:
        note = f"{len(bad)} unreadable rows; the first {MAX_BAD_ROWS} are listed"
    return SourceRead(source=SOURCE, events=tuple(events), bad_rows=tuple(bad[:MAX_BAD_ROWS]), note=note)


def fetch(get: Get = fetch_bytes, timeout: float = TIMEOUT) -> SourceRead:
    """Download BEA's calendar (one request through ``get``) and read it. Raises CalendarError."""
    return parse(get(URL, MAX_BYTES, timeout, ACCEPT))
