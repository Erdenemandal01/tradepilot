"""Forex Factory's weekly calendar export, read for the US releases the news window cares about.

The export (read 2026-12-03) is one JSON list for the current week only, regenerated
about once an hour:

    GET https://nfs.faireconomy.media/ff_calendar_thisweek.json

    [{"title": "Non-Farm Employment Change", "country": "USD",
      "date": "2031-03-07T08:30:00-05:00", "impact": "High",
      "forecast": "120K", "previous": "95K"}, ...]

No key, no account. The community-reported limit is about 2 requests per 5 minutes;
since the file changes only hourly, asking more than once an hour (``MIN_REFRESH_SECONDS``)
gains nothing. Forex Factory forbids redistributing its data: it is used only inside
TradePilot's own filter, and nothing it returns is ever copied into the repo (the tests
use hand-written rows with made-up dates).

Field mapping:
- ``country``: only ``"USD"`` is kept. Forex Factory writes the same titles for every
  country ("CPI m/m"), so the country is checked before the title;
- ``title`` -> kind with ``common.match_kind("ff", title)``; a title that matches no kind
  is ignored, not a bad row ("ADP Non-Farm Employment Change", "ISM Manufacturing Prices",
  "FOMC Member ... Speaks", "Prelim UoM Consumer Sentiment" and the like);
- ``date`` -> scheduled_at with ``base.parse_time``: ISO 8601 with its offset (the export
  writes New York time, "-05:00" in winter); a time without an offset is a bad row, never
  guessed. The New York date (``et_date``) comes from ``common.new_york_date``;
- ``forecast`` / ``previous`` -> ``base.parse_number``: "0.3%" is 0.3, "4.1%" is 4.1; a value
  with other units ("120K", "7.44M", "-22B") or none ("") stays None;
- ``impact`` is not used: a kind's impact comes from ``common.KINDS``. Forex Factory has no
  change stamp, so ``source_revision`` is None.

Rows without an exact time
    Forex Factory marks some rows "All Day" or "Tentative" (its XML export writes those words
    in its time field; the JSON export is understood to write such a row at 00:00 New York
    time). The file of 2026-12-03 had no such row, so that form is not confirmed: every way
    below is checked. No US release this filter knows is ever at midnight (they come
    at 08:15-14:30), so a matched row at 00:00 New York time (or written 00:00 in its own
    offset), with a date but no time, or with an "All Day" / "Tentative" time field, is left
    out as not exact: never guessed, and not a bad row either. ``SourceRead.note`` lists them.

One release, several rows
    Forex Factory lists one release as several rows at the same moment (the employment report
    is "Non-Farm Employment Change", "Unemployment Rate" and "Average Hourly Earnings m/m").
    They are all returned; the provider collapses them. Events are sorted by
    ``(scheduled_at, kind order in KINDS, headline_rank, position in the answer)``, so the
    first row of each (kind, scheduled_at) group is the headline row ("Non-Farm Employment
    Change", "CPI m/m", "Core PCE Price Index m/m", "Retail Sales m/m", "Federal Funds Rate",
    "Advance / Prelim / Final GDP q/q", ...): the one whose forecast and previous to show.
    ``headline_rank`` gives the same order to anyone who needs it. A row repeated exactly
    (same title, same moment) is kept once.

Hostile answers
    The body is capped (``MAX_BYTES``), decoded as strict UTF-8 (a BOM is allowed) and read
    with the standard ``json`` module. Deep nesting, a huge integer, NaN, NUL bytes, huge
    strings or entries of the wrong type never crash the parser: the whole body is refused
    (``CalendarError(kind="bad_payload")``) only when it is not a JSON list, is empty, or has
    no row that could be read at all; anything less is a bad row (at most ``MAX_BAD_ROWS``),
    whose reason is written here and never repeats the answer's text.
"""

from __future__ import annotations

import json
import re
from typing import Any

from backend.app.core.sessions import DAY, new_york_offset
from backend.app.news.base import BadRow, CalendarError, parse_number, parse_time, short
from backend.app.news.official import common as c

SOURCE = "ff"
URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
ACCEPT = "application/json"
MAX_BYTES = 512 * 1024  # the real week was about 15 KB
MIN_REFRESH_SECONDS = 3600  # regenerated hourly; community-reported limit about 2 requests per 5 minutes
COUNTRY = "USD"

DATE_TEXT_MAX = 40  # "2031-03-07T08:30:00-05:00" is 25 characters
NUMBER_TEXT_MAX = 32  # a longer forecast or previous is no number Forex Factory writes
INT_DIGITS_MAX = 30  # a longer JSON integer is read as null, not refused with the whole body
NOTE_ITEMS_MAX = 5

# The headline row of each kind first, then the others of the same release (normalized titles).
HEADLINES: dict[str, tuple[str, ...]] = {
    "NFP": ("non-farm employment change", "unemployment rate", "average hourly earnings m/m"),
    "CPI": ("cpi m/m", "core cpi m/m", "cpi y/y", "core cpi y/y"),
    "PPI": ("ppi m/m", "core ppi m/m", "ppi y/y", "core ppi y/y"),
    "FOMC_DECISION": ("federal funds rate", "fomc statement"),
    "FOMC_PRESS": ("fomc press conference",),
    "GDP": ("advance gdp q/q", "prelim gdp q/q", "final gdp q/q", "gdp q/q"),
    "PCE": ("core pce price index m/m", "pce price index m/m", "personal income m/m", "personal spending m/m"),
    "RETAIL": ("retail sales m/m", "core retail sales m/m"),
    "CLAIMS": ("unemployment claims",),
    "ISM_MFG": ("ism manufacturing pmi",),
    "ISM_SERV": ("ism services pmi", "ism non-manufacturing pmi"),
    "JOLTS": ("jolts job openings",),
    "FOMC_MINUTES": ("fomc meeting minutes",),
}
_HEADLINE_SET = {"GDP": frozenset(HEADLINES["GDP"])}  # one of these per release: all are the headline

_DATE_ONLY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", re.ASCII)
_WRITTEN_MIDNIGHT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ]00:00(:00(\.0+)?)?([Zz]|[+-][0-9]{2}:?[0-9]{2})", re.ASCII)
_INEXACT_WORDS = ("all day", "tentative")
_KIND_ORDER = {kind.key: index for index, kind in enumerate(c.KINDS)}
_FIRST_MOMENT = c.new_york_to_utc(c.MIN_YEAR, 1, 1, 0, 0)  # New York dates outside MIN_YEAR-MAX_YEAR are refused
_END_MOMENT = c.new_york_to_utc(c.MAX_YEAR, 12, 31, 23, 59) + 60


def headline_rank(kind: str, title: str) -> int:
    """0 for the headline row of ``kind``, higher for its other rows (the order of ``HEADLINES``)."""
    text = c.normalize_title(title) if isinstance(title, str) else ""
    if text in _HEADLINE_SET.get(kind, ()):
        return 0
    order = HEADLINES.get(kind, ())
    return order.index(text) if text in order else len(order)


def fetch_week(get: c.Get | None = None, timeout: float = c.TIMEOUT) -> c.SourceRead:
    """Ask for this week's export and read it. Raises CalendarError (from the getter or ``parse_week``).

    ``get`` defaults to ``common.fetch_bytes``, looked up at call time; tests hand in a fake.
    """
    body = (get or c.fetch_bytes)(URL, MAX_BYTES, timeout, ACCEPT)
    return parse_week(body)


def parse_week(body: bytes) -> c.SourceRead:
    """The US events of one weekly export. Raises CalendarError only when the whole body is unusable."""
    rows = _load(body)
    events: list[tuple[tuple[int, int, int, int], c.SourceEvent]] = []
    bad: list[BadRow] = []
    inexact: list[str] = []
    seen: set[tuple[str, str, int]] = set()
    readable = 0
    for position, item in enumerate(rows, start=1):
        try:
            outcome = _row(item)
        except ValueError as error:
            if len(bad) < c.MAX_BAD_ROWS:
                bad.append(BadRow(position, short(error, 120)))
            continue
        readable += 1
        if outcome is None:
            continue  # another country, or a title that matches no kind
        if isinstance(outcome, str):
            inexact.append(outcome)
            continue
        key = (outcome.kind, c.normalize_title(outcome.title), outcome.scheduled_at)
        if key in seen:
            continue  # the same row twice: the first is kept
        seen.add(key)
        rank = headline_rank(outcome.kind, outcome.title)
        events.append(((outcome.scheduled_at, _KIND_ORDER[outcome.kind], rank, position), outcome))
    if readable == 0:
        raise CalendarError("the Forex Factory export has no row that could be read", kind="bad_payload")
    ordered = tuple(event for _, event in sorted(events, key=lambda pair: pair[0]))
    return c.SourceRead(SOURCE, ordered, tuple(bad), published=True, note=_note(inexact))


def _load(body: Any) -> list[Any]:
    """The export's list of rows. Raises CalendarError(bad_payload / too_large)."""
    if not isinstance(body, (bytes, bytearray)):
        raise CalendarError("the Forex Factory export is not a byte string", kind="bad_payload")
    if len(body) > MAX_BYTES:
        raise CalendarError("the Forex Factory export is larger than the cap", kind="too_large")
    failure: CalendarError | None = None
    data: Any = None
    try:
        data = json.loads(bytes(body).decode("utf-8-sig"), parse_int=_small_int)
    except (UnicodeDecodeError, ValueError, RecursionError):
        failure = CalendarError("the Forex Factory export is not JSON", kind="bad_payload")
    if failure is not None:
        raise failure  # raised outside the except block: nothing that saw the body is chained to it
    if not isinstance(data, list):
        raise CalendarError("the Forex Factory export is not a list of rows", kind="bad_payload")
    if not data:
        raise CalendarError("the Forex Factory export lists no rows at all", kind="bad_payload")
    return data


def _small_int(text: str) -> int | None:
    """A JSON integer, or None when it is too long to be a value Forex Factory writes."""
    return int(text) if len(text) <= INT_DIGITS_MAX else None


def _row(item: Any) -> c.SourceEvent | str | None:
    """One row: an event, a note about a row without an exact time, or None to ignore it. Raises ValueError."""
    if not isinstance(item, dict):
        raise ValueError("an entry that is not an object")
    country = item.get("country")
    if not isinstance(country, str) or len(country) > 20:
        raise ValueError("no country")
    if country.strip().upper() != COUNTRY:
        return None
    title = item.get("title")
    if not isinstance(title, str):
        raise ValueError("a USD row without a title")
    kind = c.match_kind(SOURCE, title)
    if kind is None:
        return None
    date = item.get("date")
    if not isinstance(date, str) or not date.strip():
        raise ValueError(f"{kind}: no date")
    text = date.strip()
    if len(text) > DATE_TEXT_MAX:
        raise ValueError(f"{kind}: date too long")
    if _DATE_ONLY.fullmatch(text):
        try:
            c.new_york_to_utc(int(text[:4]), int(text[5:7]), int(text[8:10]), 12, 0)
        except ValueError:
            raise ValueError(f"{kind}: no such date") from None
        return f"{kind} {text}"  # a date without a time: all day
    try:
        scheduled_at = parse_time(text)
    except (ValueError, OverflowError) as error:
        raise ValueError(f"{kind}: date: {error}") from None
    if not _FIRST_MOMENT <= scheduled_at < _END_MOMENT:
        raise ValueError(f"{kind}: year out of range")
    et_date = c.new_york_date(scheduled_at)
    if _inexact(item, text, scheduled_at):
        return f"{kind} {et_date}"
    return c.SourceEvent(
        kind=kind,
        source=SOURCE,
        et_date=et_date,
        scheduled_at=scheduled_at,
        title=short(title, c.TITLE_MAX),
        forecast=_number(item.get("forecast")),
        previous=_number(item.get("previous")),
        source_revision=None,
    )


def _inexact(item: dict[str, Any], text: str, scheduled_at: int) -> bool:
    """Whether a row has no real clock time: midnight (New York or as written) or an "All Day" / "Tentative" time."""
    if (scheduled_at + new_york_offset(scheduled_at)) % DAY == 0 or _WRITTEN_MIDNIGHT.fullmatch(text):
        return True
    words = item.get("time")
    return isinstance(words, str) and len(words) <= 40 and " ".join(words.split()).lower() in _INEXACT_WORDS


def _number(value: Any) -> float | None:
    """A forecast or previous as a plain number, or None (units such as "K", empty, too long, not a scalar)."""
    if isinstance(value, str):
        return parse_number(value) if len(value) <= NUMBER_TEXT_MAX else None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return parse_number(value)
    return None


def _note(inexact: list[str]) -> str | None:
    """What was left out for want of an exact time, or None."""
    if not inexact:
        return None
    shown = ", ".join(inexact[:NOTE_ITEMS_MAX]) + (", ..." if len(inexact) > NOTE_ITEMS_MAX else "")
    return f"{len(inexact)} USD row(s) without an exact time (all day or tentative) left out: {shown}"
