"""The New York Fed's monthly Economic Indicators Calendar (one HTML page per month) for the official calendar.

Source
    https://www.newyorkfed.org/research/calendars/i-<mon><yy>.html (``i-dec26.html`` for
    December 2026; read 2026-12-03). The page lists the main US data releases with their
    New York times; the bank's terms allow automated access. Only the current month is
    there. A month that is not published yet (``i-jan27.html`` on 2026-12-03), like the
    page's own "Printer version" link (``i-dec26print.html``), answers HTTP 200 with the
    site's generic "Page Not Found" page. That page is read as *not published yet*
    (``SourceRead.published`` False, no events): neither an error nor "no events".

Format (as seen 2026-12-03)
    A small table carries the month header ("December 2026") between the PREVIOUS MONTH
    and NEXT MONTH links. The next table is the calendar: a header row of weekday names
    (Monday to Friday, with a narrow spacer column at each end), then one row per week.
    A day cell starts with the day number ("04"), then one entry per release: a link whose
    text is the release name, sometimes an icon, a line break and the New York time in
    brackets, as in ``<a href="...">Employment Situation</a><br/>(08:30)``.

Reading
    - The month header is the last plain-text (not link) "<Month> <YYYY>" above the
      calendar's weekday row. It must be the month asked for, else the whole answer is
      refused (``bad_payload``), as is a page with neither the calendar nor the "Page Not
      Found" text, and a calendar without a single day number.
    - Release names go through ``common.match_kind("nyfed", ...)``; a name that matches no
      kind is ignored silently, whatever its time.
    - A matched release becomes a ``BadRow`` (written here, naming the kind, never page
      text) instead of a guess when its cell has no day number, the day does not exist in
      the month, the day sits under another weekday's column, it has no time or an
      unreadable one, or its time is ambiguous.
    - The page writes no a.m./p.m. Hours 08-23 are read as written (12:45 is a quarter to
      one in the afternoon). Hours 00-07 could be either: the December 2026 page lists an
      unmatched model update at "(02:00)", most likely 2 p.m. A matched release at such a
      time is therefore a ``BadRow``. Every release this module matched on that page is at
      08:30 or 10:00.
    - One kind at one moment is kept once (the page's first entry).

Hostile input
    The ``html.parser`` of Python 3.11.6 (this project's) takes quadratic time or worse on
    some malformed markup (measured here: an unclosed start tag repeated over 10 000
    characters takes about 2 s, over 40 000 more than 20 s). So the page first goes through
    a linear pass
    (``canonical_markup``) that keeps only the complete tags the reader needs, rebuilt
    without attributes (``colspan`` excepted), drops comments, declarations (DOCTYPE,
    ENTITY), processing instructions, scripts and styles, and escapes every other "<".
    ``html.parser`` then reads markup it handles in linear time. Dropped parts leave their
    line breaks, so a ``BadRow`` names the page's own line. No entity is ever declared or
    expanded beyond HTML's own character references (``html.unescape``). Tables, cells and
    tokens per cell are capped, and the body is refused above ``MAX_BYTES``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from html.parser import HTMLParser

from backend.app.news.base import BadRow, CalendarError, short
from backend.app.news.official.common import (
    KINDS,
    MAX_BAD_ROWS,
    MAX_YEAR,
    MIN_YEAR,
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

SOURCE = "nyfed"
BASE_URL = "https://www.newyorkfed.org/research/calendars/"
MONTH_KEYS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
MONTH_NAMES = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)  # fmt: skip
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
MAX_BYTES = 1_000_000  # the December 2026 page is 112 kB
ACCEPT = "text/html"
EARLIEST_HOUR = 8  # a time without a.m./p.m. before 08:00 could be morning or afternoon: refused
NOT_PUBLISHED_TEXTS = ("page not found",)  # the whole text of one element of the site's generic page

MAX_TAG = 4096  # a "tag" longer than this is read as text
MAX_TABLES = 200  # tables kept at once (open, or closed with a weekday row); the December 2026 page has 3
MAX_CELLS = 1000  # cells kept per table; a month needs at most 6 x 7
MAX_CELL_TOKENS = 500  # texts, links and line breaks kept per cell; a busy day has about 30

_KIND_ORDER = {kind.key: index for index, kind in enumerate(KINDS)}


def _check_month(year: int, month: int) -> None:
    if isinstance(year, bool) or not isinstance(year, int) or not MIN_YEAR <= year <= MAX_YEAR:
        raise ValueError("year out of range")
    if isinstance(month, bool) or not isinstance(month, int) or not 1 <= month <= 12:
        raise ValueError("month out of range")


def month_url(year: int, month: int) -> str:
    """The page of one month: ``month_url(2026, 12)`` is ``.../i-dec26.html``. Raises ValueError."""
    _check_month(year, month)
    return f"{BASE_URL}i-{MONTH_KEYS[month - 1]}{year % 100:02d}.html"


# --- a linear first pass over the markup -------------------------------------------------------

_TAG = re.compile(
    r"""<(/?)([A-Za-z][A-Za-z0-9:_-]{0,31})"""
    r"""((?:(?:\s+|(?<=["']))[^\s/<>"'=]{1,64}(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s<>"'=`][^\s<>"'`]*))?)*)"""
    r"""\s*/?>"""
)
_COLSPAN = re.compile(r"""(?:^|[\s"'])colspan\s*=\s*["']?\s*([0-9]{1,3})""", re.IGNORECASE | re.ASCII)
_KEPT = frozenset({"table", "tr", "td", "th", "a", "br", "p", "div", "li"})
_RAW_END = {
    "script": re.compile("</script", re.IGNORECASE),
    "style": re.compile("</style", re.IGNORECASE),
}


def _rebuilt(closing: bool, name: str, attributes: str) -> str:
    """A kept tag without its attributes (a cell keeps its colspan); "" for a tag the reader does not need."""
    if name not in _KEPT:
        return ""
    if name == "br":
        return "<br>"  # browsers read a stray </br> as <br> too
    if closing:
        return f"</{name}>"
    if name in ("td", "th"):
        span = _COLSPAN.search(attributes)
        if span is not None:
            return f'<{name} colspan="{min(max(int(span.group(1)), 1), 20)}">'
    return f"<{name}>"


def _markup_at(text: str, start: int) -> tuple[int | None, str]:
    """(end, replacement) of the markup at ``text[start] == "<"``; end None: it runs to the end of the page."""
    if text.startswith("<!--", start):
        close = text.find("-->", start + 4)
        return (None, "") if close < 0 else (close + 3, "")
    if text.startswith(("<!", "<?"), start):  # DOCTYPE, ENTITY, CDATA, processing instructions
        close = text.find(">", start + 2)
        return (None, "") if close < 0 else (close + 1, "")
    found = _TAG.match(text, start, min(len(text), start + MAX_TAG))
    if found is None:
        return start + 1, "&lt;"
    closing, name = found.group(1) == "/", found.group(2).lower()
    if not closing and name in _RAW_END:
        close = _RAW_END[name].search(text, found.end())
        end = -1 if close is None else text.find(">", close.end())
        return (None, "") if end < 0 else (end + 1, "")
    return found.end(), _rebuilt(closing, name, found.group(3))


def canonical_markup(text: str) -> str:
    """The page as markup ``html.parser`` reads in linear time: text, plus complete, attribute-free tags it needs.

    Comments, declarations, processing instructions, scripts and styles are dropped;
    every other "<" that does not open a complete tag becomes ``&lt;``. Each dropped part
    leaves its line breaks behind, so line numbers stay those of the page. Each search
    starts where the previous one ended, and a construct that never closes ends the page.
    """
    out: list[str] = []
    position, size = 0, len(text)
    while position < size:
        start = text.find("<", position)
        if start < 0:
            out.append(text[position:])
            break
        out.append(text[position:start])
        end, replacement = _markup_at(text, start)
        if end is None:
            break
        out.append(replacement)
        out.append("\n" * text.count("\n", start, end))
        position = end
    return "".join(out)


# --- the reader --------------------------------------------------------------------------------

TEXT, LINK, BREAK = "text", "link", "break"
Token = tuple[str, str, int]  # (TEXT | LINK | BREAK, normalized text, page line)


@dataclass(slots=True, eq=False)
class _Cell:
    column: int
    tokens: list[Token] = field(default_factory=list)

    def add(self, token: Token) -> None:
        if len(self.tokens) < MAX_CELL_TOKENS:
            self.tokens.append(token)


@dataclass(slots=True, eq=False)
class _Row:
    order: int  # how many start tags came before it: places it among the month headers
    cells: list[_Cell] = field(default_factory=list)


@dataclass(slots=True, eq=False)  # compared by identity
class _Table:
    rows: list[_Row] = field(default_factory=list)
    cell: _Cell | None = None
    row_open: bool = False
    next_column: int = 0
    cells: int = 0


_IGNORED_TABLE = _Table()  # stands in for a table opened while MAX_TABLES are kept; never holds a cell
_BREAK_TAGS = frozenset({"br", "p", "div", "li"})
_MONTH_YEAR = re.compile(
    r"(january|february|march|april|may|june|july|august|september|october|november|december) ([0-9]{4})",
    re.IGNORECASE | re.ASCII,
)
_MONTH_NUMBER = {name.lower(): number for number, name in enumerate(MONTH_NAMES, start=1)}


def _clean(text: str) -> str:
    """Runs of white space (NBSP included) collapsed to one space, cut just past what a title can be."""
    return " ".join(text.lstrip()[: 4 * TITLE_SCAN_MAX].split())[: TITLE_SCAN_MAX + 1]


class _PageReader(HTMLParser):
    """Collects tables (rows, cells, their texts, links and line breaks), plain-text month headers and the 404 text.

    Fed with ``canonical_markup`` output only. A link ends at its ``</a>``, at the next
    ``<a>``, and at any table or cell boundary.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[_Table] = []  # in the order they start
        self.months: list[tuple[int, int, int]] = []  # (order, year, month) of plain-text month headers
        self.not_published = False
        self._open: list[_Table] = []
        self._order = 0  # start tags so far
        self._text: list[str] = []
        self._text_line = 1
        self._anchor = False  # inside a link, in a cell or not: its text is no month header
        self._link: list[str] | None = None  # the text of a link inside a cell
        self._link_cell: _Cell | None = None
        self._link_line = 1
        self._link_size = 0

    # html.parser hooks

    def handle_data(self, data: str) -> None:
        if not self._text:
            self._text_line = self.getpos()[0]
        self._text.append(data)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._flush()
        self._order += 1
        if tag == "a":
            self._end_link()
            self._anchor = True
            cell = self._cell()
            if cell is not None:
                self._link, self._link_cell, self._link_line, self._link_size = [], cell, self.getpos()[0], 0
        elif tag in _BREAK_TAGS:
            self._line_break()
        elif tag == "table":
            self._end_link()
            table = _Table() if len(self.tables) < MAX_TABLES else _IGNORED_TABLE
            if table is not _IGNORED_TABLE:
                self.tables.append(table)
            self._open.append(table)
        elif self._open:  # tr, td, th
            table = self._open[-1]
            if tag == "tr":
                self._close_cell(table)
                self._new_row(table)
            else:
                self._open_cell(table, _span(attrs))

    def handle_endtag(self, tag: str) -> None:
        self._flush()
        if tag == "a":
            self._end_link()
        elif tag in _BREAK_TAGS:
            self._line_break()
        elif self._open:  # table, tr, td, th
            table = self._open[-1]
            self._close_cell(table)
            if tag == "table":
                self._open.pop()
                if table is not _IGNORED_TABLE and _find_calendar([table]) is None:
                    self.tables.remove(table)  # no weekday row: never the calendar; frees its place
            elif tag == "tr" and table is not _IGNORED_TABLE:
                table.row_open = False

    def close(self) -> None:
        super().close()
        self._flush()
        self._end_link()

    # helpers

    def _cell(self) -> _Cell | None:
        return self._open[-1].cell if self._open else None

    def _flush(self) -> None:
        if not self._text:
            return
        text = _clean("".join(self._text))
        self._text = []
        if not text:
            return
        if text.lower() in NOT_PUBLISHED_TEXTS:
            self.not_published = True
        found = None if self._anchor else _MONTH_YEAR.fullmatch(text)
        if found is not None:
            self.months.append((self._order, int(found.group(2)), _MONTH_NUMBER[found.group(1).lower()]))
        if self._link is not None:
            self._link_add(text)
        else:
            cell = self._cell()
            if cell is not None:
                cell.add((TEXT, text, self._text_line))

    def _line_break(self) -> None:
        if self._link is not None:
            self._link_add(" ")
            return
        cell = self._cell()
        if cell is not None:
            cell.add((BREAK, "", self.getpos()[0]))

    def _link_add(self, text: str) -> None:
        if self._link is not None and self._link_size <= TITLE_SCAN_MAX:
            self._link.append(text)
            self._link_size += len(text) + 1

    def _end_link(self) -> None:
        if self._link is not None and self._link_cell is not None:
            self._link_cell.add((LINK, _clean(" ".join(self._link)), self._link_line))
        self._link, self._link_cell, self._anchor = None, None, False

    def _new_row(self, table: _Table) -> None:
        if table is _IGNORED_TABLE:  # shared by every page: never changed
            return
        table.rows.append(_Row(self._order))
        table.row_open, table.next_column = True, 0

    def _open_cell(self, table: _Table, span: int) -> None:
        self._close_cell(table)
        if table is _IGNORED_TABLE:
            return
        if not table.row_open:
            self._new_row(table)
        if table.cells >= MAX_CELLS:
            return
        table.cell = _Cell(table.next_column)
        table.rows[-1].cells.append(table.cell)
        table.next_column += span
        table.cells += 1

    def _close_cell(self, table: _Table) -> None:
        self._end_link()
        if table is not _IGNORED_TABLE:
            table.cell = None


def _span(attrs: list[tuple[str, str | None]]) -> int:
    for name, value in attrs:
        if name == "colspan" and value is not None and value.isascii() and value.isdigit():
            return min(max(int(value), 1), 20)
    return 1


def _read_page(text: str) -> _PageReader:
    """The page's tables, month headers and not-published flag (the text goes through ``canonical_markup``)."""
    reader = _PageReader()
    reader.feed(canonical_markup(text))
    reader.close()
    return reader


# --- from tables to events ---------------------------------------------------------------------


def _cell_text(cell: _Cell) -> str:
    return " ".join(text for kind, text, _ in cell.tokens if kind != BREAK).lower()


def _weekday_columns(row: _Row) -> dict[int, int]:
    """Column -> weekday (0 Monday) for the cells of ``row`` whose whole text is a weekday's name."""
    return {cell.column: WEEKDAYS.index(text) for cell in row.cells if (text := _cell_text(cell)) in WEEKDAYS}


def _find_calendar(tables: list[_Table]) -> tuple[_Table, int, dict[int, int]] | None:
    """(table, index of its weekday row, column -> weekday) of the first table with a Monday-to-Friday row."""
    for table in tables:
        for index, row in enumerate(table.rows):
            weekdays = _weekday_columns(row)
            if set(range(5)) <= set(weekdays.values()):
                return table, index, weekdays
    return None


def _month_above(months: list[tuple[int, int, int]], order: int) -> tuple[int, int] | None:
    """(year, month) of the last plain-text month header before the start tag numbered ``order``."""
    shown = None
    for seen, year, month in months:
        if seen < order:
            shown = (year, month)
    return shown


_DAY = re.compile(r"([0-9]{1,2})(?: (.*))?", re.ASCII | re.DOTALL)


def _cell_day(tokens: list[Token]) -> tuple[int | None, list[Token]]:
    """(day number, the tokens after it); (None, tokens) when the cell does not start with a day number."""
    for index, (kind, text, line) in enumerate(tokens):
        if kind == BREAK:
            continue
        found = _DAY.fullmatch(text) if kind == TEXT else None
        if found is None:
            return None, tokens[index:]
        rest = tokens[index + 1 :]
        if found.group(2):
            rest = [(TEXT, found.group(2), line), *rest]
        return int(found.group(1)), rest
    return None, []


@dataclass
class _Release:
    """One entry of a day cell: the name, its page line and its time (hour, minute, a.m./p.m. written)."""

    name: str
    line: int
    clock: tuple[int, int, bool] | None = None
    bad_time: bool = False  # the time slot holds something that is not a time ("(TBA)")
    broken: bool = False  # a line break came after the name


def _clock(text: str) -> tuple[int, int, bool] | None:
    try:
        hour, minute = parse_clock(text)
    except ValueError:
        return None
    return hour, minute, any(ch in "aApP" for ch in text)


def _releases(tokens: list[Token]) -> list[_Release]:
    """The entries of a day cell (after its day number), in page order.

    Each link starts an entry; so does plain text that is not a time and not a note on
    the line of an entry still waiting for its time. The first time after an entry's name
    is its time. A bracketed text on a later line where the time belongs ("(TBA)") marks
    the time unreadable. A time with no entry waiting for it is ignored.
    """
    found: list[_Release] = []
    current: _Release | None = None
    for kind, text, line in tokens:
        if kind == LINK:
            current = _Release(text, line)
            found.append(current)
            continue
        if kind == BREAK:
            if current is not None:
                current.broken = True
            continue
        clock = _clock(text)
        waiting = current if current is not None and current.clock is None and not current.bad_time else None
        if clock is not None:
            if waiting is not None:
                waiting.clock = clock
        elif waiting is not None and not waiting.broken:
            pass  # a note on the entry's own line, e.g. "(P)"
        elif waiting is not None and text.startswith("(") and text.endswith(")") and len(text) <= 20:
            waiting.bad_time = True
        else:
            current = _Release(text, line)
            found.append(current)
    return found


def _event(
    kind: str, release: _Release, day: int | None, column: int, weekdays: dict[int, int], year: int, month: int
) -> SourceEvent | BadRow:
    """The event of one matched entry, or the BadRow that says why it cannot be read."""
    line = release.line
    if day is None:
        return BadRow(line, f"{kind}: its cell has no day number")
    try:
        weekday = date(year, month, day).weekday()
    except ValueError:
        return BadRow(line, f"{kind}: day {day} does not exist in {year:04d}-{month:02d}")
    on = f"{year:04d}-{month:02d}-{day:02d}"
    if column in weekdays and weekdays[column] != weekday:
        return BadRow(line, f"{kind} {on}: the day is under another weekday's column")
    if release.clock is None:
        return BadRow(line, f"{kind} {on}: {'unreadable' if release.bad_time else 'no'} release time")
    hour, minute, written_half = release.clock
    if not written_half and hour < EARLIEST_HOUR:
        return BadRow(line, f"{kind} {on}: {hour:02d}:{minute:02d} has no a.m./p.m. and could be either")
    scheduled = new_york_to_utc(year, month, day, hour, minute)
    return SourceEvent(kind, SOURCE, new_york_date(scheduled), scheduled, short(release.name, TITLE_MAX))


def _read_days(
    rows: list[_Row], weekdays: dict[int, int], year: int, month: int
) -> tuple[list[SourceEvent], list[BadRow], int]:
    """(events, bad rows, how many cells had a day number) of the calendar's week rows."""
    events: list[SourceEvent] = []
    bad: list[BadRow] = []
    days = 0
    for row in rows:
        for cell in row.cells:
            day, rest = _cell_day(cell.tokens)
            days += day is not None
            for release in _releases(rest):
                kind = match_kind(SOURCE, release.name)
                if kind is None:
                    continue
                outcome = _event(kind, release, day, cell.column, weekdays, year, month)
                (events if isinstance(outcome, SourceEvent) else bad).append(outcome)
    return events, bad, days


def _bad_payload(message: str) -> CalendarError:
    return CalendarError(message, kind="bad_payload")


def parse_month(body: bytes, year: int, month: int) -> SourceRead:
    """The matched releases of the month page asked for. Raises CalendarError (bad_payload, too_large).

    A "Page Not Found" page without a calendar gives ``published=False`` and no events.
    Events come sorted by time, past days included (the provider picks its range).
    """
    _check_month(year, month)
    if not isinstance(body, (bytes, bytearray, memoryview)):
        raise TypeError("the body must be bytes")
    data = bytes(body)
    if len(data) > MAX_BYTES:
        raise CalendarError("the New York Fed page is larger than the cap", kind="too_large")
    text = data.decode("utf-8", errors="replace").replace("\x00", "\ufffd")
    if text.startswith("\ufeff"):
        text = text[1:]
    if not text.strip():
        raise _bad_payload("the New York Fed answer is empty")
    page = _read_page(text)
    wanted = f"{MONTH_NAMES[month - 1]} {year}"
    found = _find_calendar(page.tables)
    if found is None:
        if page.not_published:
            note = f"the New York Fed has not published its calendar for {wanted} yet"
            return SourceRead(SOURCE, (), published=False, note=note)
        raise _bad_payload("the New York Fed page has no calendar table")
    table, header, weekdays = found
    shown = _month_above(page.months, table.rows[header].order)
    if shown is None:
        raise _bad_payload("the New York Fed calendar has no month header")
    if shown != (year, month):
        raise _bad_payload(f"the New York Fed calendar is for {MONTH_NAMES[shown[1] - 1]} {shown[0]}, not {wanted}")
    events, bad, days = _read_days(table.rows[header + 1 :], weekdays, year, month)
    if days == 0:
        raise _bad_payload("the New York Fed calendar has no day numbers")
    unique: dict[tuple[str, int], SourceEvent] = {}
    for event in events:
        unique.setdefault((event.kind, event.scheduled_at), event)
    ordered = tuple(sorted(unique.values(), key=lambda e: (e.scheduled_at, _KIND_ORDER[e.kind])))
    note = f"{len(bad)} unreadable rows; the first {MAX_BAD_ROWS} are listed" if len(bad) > MAX_BAD_ROWS else None
    return SourceRead(SOURCE, ordered, tuple(bad[:MAX_BAD_ROWS]), note=note)


def fetch_month(year: int, month: int, get: Get = fetch_bytes, timeout: float = TIMEOUT) -> SourceRead:
    """Download one month's page (one request through ``get``) and read it. Raises CalendarError."""
    return parse_month(get(month_url(year, month), MAX_BYTES, timeout, ACCEPT), year, month)
