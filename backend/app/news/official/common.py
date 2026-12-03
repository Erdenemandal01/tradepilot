"""What the four official-calendar parsers share: event kinds, title matching, New York time, the getter.

Event kinds (``KINDS``)
    One ordered table, easy to edit. Each kind has an impact for the news
    window (``core/newswindow.py``: HIGH opens a window, MEDIUM is shown and
    opens none), a short Mongolian name for a beginner, an English name, the
    official https page about it (always on a host the page's
    ``NEWS_LINK_HOSTS`` allows) and the titles each source writes for it, as
    regular expressions. Everything that matches no kind is ignored.

Title matching (``match_kind``)
    A title is matched per source, whole (``re.fullmatch``), without regard to
    case, after its runs of white space are collapsed to one space. Matching
    the whole title is what keeps look-alikes out: "Gross Domestic Product by
    State and Personal Income by State", "Dallas Fed Texas Retail Outlook
    Survey", "ADP Non-Farm Employment Change", "ISM Manufacturing Prices" or
    "Multivariate Core Trend Inflation" match nothing. Patterns that must
    accept a tail (BEA's "GDP (Advance Estimate), 1st Quarter 2026") say so
    with an explicit ``.*``. The titles were collected from the sources'
    real files on 2026-12-03:

    - ``bea``: SUMMARY lines of https://www.bea.gov/news/schedule/ics/online-calendar-subscription.ics,
      after the parser has undone the ICS escapes (``\\,`` -> ``,``);
    - ``fed``: ``title`` of https://www.federalreserve.gov/json/calendar.json ("FOMC Meeting",
      "FOMC Press Conference", "FOMC Minutes"; some with a leading space or "meeting" in lower case);
    - ``nyfed``: the link texts of https://www.newyorkfed.org/research/calendars/i-dec26.html;
    - ``ff``: ``title`` of https://nfs.faireconomy.media/ff_calendar_thisweek.json. Forex Factory
      uses the same titles for every country ("CPI m/m"): the ff parser must keep only
      ``country == "USD"`` before it asks ``match_kind``.

    A few titles that belong to the same release as a listed one are accepted too
    (FF "Core PPI y/y", "PCE Price Index y/y", "ISM Non-Manufacturing PMI"; NY Fed "Retail Sales"):
    they carry the same time, so they can only repeat a window, never invent one.

New York time
    The sources write New York wall-clock times. ``new_york_to_utc`` turns them
    into UTC seconds with the US daylight-saving rules of ``core/sessions.py``
    (in force since 2007; years outside 2007-2100 are refused). Two wall times
    are deliberate edge cases (releases are at 08:15-14:30, so neither should
    occur, but neither crashes):

    - the spring-forward gap (02:00-02:59 on the second Sunday of March) does not
      exist on New York clocks; it is read with the winter offset, as Python's
      ``zoneinfo`` does with ``fold=0``, so 02:30 becomes 07:30 UTC (03:30 summer time);
    - the fall-back hour (01:00-01:59 on the first Sunday of November) happens
      twice; the first one (summer time) is taken, as ``zoneinfo`` does with ``fold=0``,
      so 01:30 becomes 05:30 UTC.

The getter (``fetch_bytes``)
    Standard library only (``urllib``), https only, a generic User-Agent that
    carries no personal data, ``Accept-Encoding: identity``, a timeout and a size
    cap enforced while reading (a ``Content-Length`` above the cap is refused
    before anything is read). Every error becomes a ``base.CalendarError`` whose
    message is written here and names only the host: never the path's query
    string, never the server's reply. Kinds: ``http_404`` (and ``http_<code>``),
    ``blocked`` (403), ``throttled`` (429 always; 503 when it sends Retry-After),
    ``timeout``, ``network``, ``too_large`` and ``redirected`` (a redirect off
    https or off the source's own domain). Providers take a ``Get`` so tests can
    hand them a fake; tests never touch the network.
"""

from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from backend.app.core import newswindow as nw
from backend.app.core.sessions import DAY, HOUR, civil_from_days, days_from_civil, new_york_offset
from backend.app.news.base import BadRow, CalendarError

SOURCES = ("bea", "fed", "nyfed", "ff")
OFFICIAL_SOURCES = ("bea", "fed", "nyfed")  # the agencies themselves (and the NY Fed's list of their releases)

# --- event kinds -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Kind:
    """One canonical event kind. Patterns are matched whole, case-insensitive, per source."""

    key: str
    impact: str  # nw.HIGH (opens a window) or nw.MEDIUM (shown, opens none)
    name_mn: str
    name_en: str
    source_url: str  # https, on a host in the page's NEWS_LINK_HOSTS
    bea: tuple[str, ...] = ()
    fed: tuple[str, ...] = ()
    nyfed: tuple[str, ...] = ()
    ff: tuple[str, ...] = ()

    def patterns(self, source: str) -> tuple[str, ...]:
        """The title patterns this kind has for ``source`` (one of ``SOURCES``)."""
        if source not in SOURCES:
            raise ValueError(f"unknown calendar source {source!r}")
        return getattr(self, source)


_ISM_REPORT = "https://www.ismworld.org/supply-management-news-and-reports/reports/ism-report-on-business/"
_FOMC_CALENDAR = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
_GDP_STAGE = r"(advance|initial|preliminary|second|2nd|third|3rd|final|updated)"

KINDS: tuple[Kind, ...] = (
    # --- HIGH: opens a news window -------------------------------------------------------------
    Kind(
        "NFP", nw.HIGH, "Ажлын байрны тайлан (NFP)", "Employment Situation (nonfarm payrolls)",
        "https://www.bls.gov/news.release/empsit.toc.htm",
        nyfed=(r"(the )?employment situation",),
        ff=(r"non-farm employment change", r"unemployment rate", r"average hourly earnings m/m"),
    ),
    Kind(
        "CPI", nw.HIGH, "Инфляц (CPI)", "Consumer Price Index",
        "https://www.bls.gov/news.release/cpi.toc.htm",
        nyfed=(r"consumer price index( \(cpi\))?",),
        ff=(r"(core )?cpi (m/m|y/y)",),
    ),
    Kind(
        "PPI", nw.HIGH, "Үйлдвэрлэгчийн үнэ (PPI)", "Producer Price Index",
        "https://www.bls.gov/news.release/ppi.toc.htm",
        nyfed=(r"producer price index( \(ppi\))?",),
        ff=(r"(core )?ppi (m/m|y/y)",),
    ),
    Kind(
        "FOMC_DECISION", nw.HIGH, "FOMC хүүгийн шийдвэр", "FOMC statement (rate decision)",
        _FOMC_CALENDAR,
        fed=(r"fomc meeting", r"fomc statement"),
        ff=(r"federal funds rate", r"fomc statement"),
    ),
    Kind(
        "FOMC_PRESS", nw.HIGH, "FOMC хэвлэлийн бага хурал", "FOMC press conference",
        _FOMC_CALENDAR,
        fed=(r"fomc press conference",),
        ff=(r"fomc press conference",),
    ),
    Kind(
        "GDP", nw.HIGH, "ДНБ (GDP)", "Gross Domestic Product (advance, second, third estimate)",
        "https://www.bea.gov/data/gdp/gross-domestic-product",
        bea=(
            r"gdp \((advance|second|third) estimate\).*",
            r"gross domestic product, (1st|2nd|3rd|4th) quarter[^()]*\((advance|second|third|initial|updated) estimate\).*",
        ),
        nyfed=(rf"(gross domestic product|gdp),? \(?{_GDP_STAGE}( (release|estimate))?\)?", r"gross domestic product|gdp"),
        ff=(r"(advance |prelim |final )?gdp (price index )?q/q",),
    ),
    Kind(
        "PCE", nw.HIGH, "PCE инфляц, хувийн орлого", "Personal Income and Outlays (PCE price index)",
        "https://www.bea.gov/data/income-saving/personal-income",
        bea=(r"personal income and outlays(,.*)?",),
        nyfed=(r"personal income and (the )?(pce deflator|outlays)",),
        ff=(r"(core )?pce price index (m/m|y/y)", r"personal (income|spending) m/m"),
    ),
    Kind(
        "RETAIL", nw.HIGH, "Жижиглэн борлуулалт", "Advance Retail Sales",
        "https://www.census.gov/retail/index.html",
        nyfed=(r"(advance )?retail sales",),
        ff=(r"(core )?retail sales m/m",),
    ),
    # --- MEDIUM: shown, opens no window --------------------------------------------------------
    Kind(
        "CLAIMS", nw.MEDIUM, "Ажилгүйдлийн тэтгэмжийн шинэ хүсэлт", "Initial jobless claims",
        "https://www.dol.gov/ui/data.pdf",
        nyfed=(r"initial (jobless )?claims",),
        ff=(r"unemployment claims",),
    ),
    Kind(
        "ISM_MFG", nw.MEDIUM, "ISM үйлдвэрлэлийн индекс", "ISM Manufacturing PMI",
        _ISM_REPORT,
        nyfed=(r"ism manufacturing( index| pmi)?",),
        ff=(r"ism manufacturing pmi",),
    ),
    Kind(
        "ISM_SERV", nw.MEDIUM, "ISM үйлчилгээний индекс", "ISM Services PMI",
        _ISM_REPORT,
        nyfed=(r"ism (non-manufacturing|services)( index| pmi)?",),
        ff=(r"ism (services|non-manufacturing) pmi",),
    ),
    Kind(
        "JOLTS", nw.MEDIUM, "JOLTS: сул ажлын байр", "Job Openings and Labor Turnover (JOLTS)",
        "https://www.bls.gov/news.release/jolts.toc.htm",
        nyfed=(r"jolts", r"job openings and labor turnover( survey)?( \(jolts\))?"),
        ff=(r"jolts job openings",),
    ),
    Kind(
        "FOMC_MINUTES", nw.MEDIUM, "FOMC хурлын тэмдэглэл", "FOMC minutes",
        _FOMC_CALENDAR,
        fed=(r"fomc minutes",),
        ff=(r"fomc meeting minutes",),
    ),
)  # fmt: skip

KIND_BY_KEY: dict[str, Kind] = {kind.key: kind for kind in KINDS}

TITLE_SCAN_MAX = 400  # a longer "title" is no title any source writes: it matches nothing

_MATCHERS: dict[str, tuple[tuple[str, re.Pattern[str]], ...]] = {
    source: tuple((kind.key, re.compile(p, re.IGNORECASE | re.ASCII)) for kind in KINDS for p in kind.patterns(source))
    for source in SOURCES
}


def normalize_title(title: str) -> str:
    """The title as matched: runs of white space (NBSP included) collapsed to one space, lower case."""
    return " ".join(title.split()).lower()


def match_kind(source: str, title: str) -> str | None:
    """The key of the kind ``title`` (as ``source`` writes it) belongs to, or None to ignore it.

    The first kind in ``KINDS`` whose pattern matches the whole title wins.
    ``title`` is plain text: the parser has already undone ICS escapes and HTML
    character references. Raises ValueError for a source not in ``SOURCES``.
    """
    matchers = _MATCHERS.get(source)
    if matchers is None:
        raise ValueError(f"unknown calendar source {source!r}")
    if not isinstance(title, str) or len(title) > TITLE_SCAN_MAX:
        return None
    text = normalize_title(title)
    for key, pattern in matchers:
        if pattern.fullmatch(text):
            return key
    return None


# --- what a parser returns ---------------------------------------------------------------------


@dataclass(frozen=True)
class SourceEvent:
    """One event one source lists, already matched to a kind."""

    kind: str  # a key of KINDS
    source: str  # one of SOURCES
    et_date: str  # "YYYY-MM-DD", the New York date
    scheduled_at: int  # UTC seconds
    title: str  # short, as the source wrote it
    forecast: float | None = None
    previous: float | None = None
    source_revision: str | None = None  # the source's own change stamp (BEA: DTSTAMP/SEQUENCE), if any


@dataclass(frozen=True)
class SourceRead:
    """What one parser read from one answer.

    ``published`` is False only for a New York Fed month page that does not carry
    the calendar yet: "not published", which is neither an error nor "no events".
    """

    source: str
    events: tuple[SourceEvent, ...]
    bad_rows: tuple[BadRow, ...] = field(default_factory=tuple)
    published: bool = True
    note: str | None = None


MAX_BAD_ROWS = 50  # a parser keeps at most this many BadRows from one answer
TITLE_MAX = 120  # SourceEvent.title is cut to this many characters (base.short)


# --- New York time -----------------------------------------------------------------------------

MIN_YEAR, MAX_YEAR = 2007, 2100  # the US daylight-saving rules core/sessions.py knows hold from 2007
_SUMMER = -4 * HOUR
_WINTER = -5 * HOUR


def _whole(value: Any, low: int, high: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{name} out of range")
    return value


def new_york_to_utc(year: int, month: int, day: int, hour: int, minute: int) -> int:
    """UTC seconds of a New York wall-clock time. Raises ValueError for a date or time that is not valid.

    The spring-forward gap is read with the winter offset (02:30 -> 07:30 UTC) and the
    fall-back hour as its first, summer-time occurrence (01:30 -> 05:30 UTC), both as
    ``zoneinfo`` does with ``fold=0`` (see the module docstring).
    """
    _whole(year, MIN_YEAR, MAX_YEAR, "year")
    _whole(month, 1, 12, "month")
    _whole(day, 1, 31, "day")
    _whole(hour, 0, 23, "hour")
    _whole(minute, 0, 59, "minute")
    days = days_from_civil(year, month, day)
    if civil_from_days(days) != (year, month, day):
        raise ValueError("no such date")
    local = days * DAY + hour * HOUR + minute * 60
    summer = local - _SUMMER
    if new_york_offset(summer) == _SUMMER:
        return summer  # summer time; in the fall-back hour, its first occurrence
    return local - _WINTER  # winter time; in the spring-forward gap, the winter offset


def new_york_date(utc_seconds: int | float) -> str:
    """The New York date ("YYYY-MM-DD") at this moment."""
    moment = math.floor(utc_seconds)
    year, month, day = civil_from_days((moment + new_york_offset(moment)) // DAY)
    return f"{year:04d}-{month:02d}-{day:02d}"


_CLOCK = re.compile(r"([0-9]{1,2})(?::([0-9]{2}))?(?: ?([ap])\.?m\.?)?", re.IGNORECASE | re.ASCII)


def parse_clock(text: str) -> tuple[int, int]:
    """(hour, minute) of "2:00 p.m.", "2:30 pm", "10:00 AM", "2 p.m.", "(08:30)" or "08:30". Raises ValueError.

    With a.m. / p.m. the hour is 1-12 (12 a.m. is 00, 12 p.m. is 12) and the minutes
    may be left out; without, it is a 24-hour time and the minutes are required.
    Anything else ("noon", "TBA", "8.30", "25:00", "13:00 pm") is refused, never guessed.
    """
    if not isinstance(text, str) or len(text) > 20:
        raise ValueError("not a clock time")
    value = " ".join(text.split())
    if value.startswith("(") and value.endswith(")"):
        value = value[1:-1].strip()
    found = _CLOCK.fullmatch(value)
    if found is None:
        raise ValueError("not a clock time")
    hour = int(found.group(1))
    minute = int(found.group(2)) if found.group(2) is not None else None
    half = (found.group(3) or "").lower()
    if minute is not None and minute > 59:
        raise ValueError("minute out of range")
    if half:
        if not 1 <= hour <= 12:
            raise ValueError("hour out of range for a.m./p.m.")
        hour = hour % 12 + (12 if half == "p" else 0)
    elif minute is None or hour > 23:
        raise ValueError("not a 24-hour clock time")
    return hour, minute or 0


# --- the getter --------------------------------------------------------------------------------

USER_AGENT = "Mozilla/5.0 (compatible; economic-calendar-reader/1.0)"  # generic: no personal data
TIMEOUT = 15.0
MAX_RETRY_AFTER = 86400.0  # a longer Retry-After is cut to one day
CHUNK = 65536

Get = Callable[[str, int, float, str], bytes]
"""A getter: ``get(url, max_bytes, timeout, accept) -> bytes``; raises CalendarError. ``fetch_bytes`` is the real one."""


def retry_after_seconds(value: Any, now: float) -> float | None:
    """A Retry-After header (seconds, or an HTTP date) as a wait in seconds within [0, one day], or None."""
    text = str(value or "").strip()
    if not text or len(text) > 64:
        return None
    try:
        wait = float(text)
    except ValueError:
        try:
            moment = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError, OverflowError):
            return None
        if moment is None or moment.tzinfo is None:
            return None
        wait = moment.timestamp() - now
    if not math.isfinite(wait):
        return None
    return min(max(wait, 0.0), MAX_RETRY_AFTER)


def _header(message: Any, name: str) -> str | None:
    """A header of a response or an HTTPError, or None when it has no headers or not this one."""
    headers = getattr(message, "headers", None)
    if headers is None:
        return None
    try:
        value = headers.get(name)
    except Exception:  # noqa: BLE001 - a malformed header block is read as no header
        return None
    return None if value is None else str(value)


def _same_site(final: str, host: str) -> bool:
    """Whether a (redirected) address is still https on the requested host's own domain."""
    try:
        parts = urlsplit(final)
        final_host = (parts.hostname or "").lower()
    except ValueError:
        return False
    site = ".".join(host.split(".")[-2:])
    return parts.scheme == "https" and (final_host == host or final_host == site or final_host.endswith("." + site))


def _http_failure(error: HTTPError, host: str) -> CalendarError:
    code = int(error.code)
    wait = retry_after_seconds(_header(error, "Retry-After"), time.time())
    if code == 403:
        return CalendarError(f"HTTP 403 from {host}: the request was blocked", kind="blocked", status=403)
    if code == 429 or (code == 503 and wait is not None):
        return CalendarError(f"HTTP {code} from {host}: too many requests", kind="throttled", status=code, retry_after=wait)
    if code == 404:
        return CalendarError(f"HTTP 404 from {host}: no such page", kind="http_404", status=404)
    return CalendarError(f"HTTP {code} from {host}", kind=f"http_{code}", status=code)


def _read_capped(response: Any, max_bytes: int, host: str) -> bytes:
    length = str(_header(response, "Content-Length") or "").strip()
    if length.isascii() and length.isdigit() and int(length) > max_bytes:
        raise CalendarError(f"the answer from {host} is larger than the cap", kind="too_large")
    parts: list[bytes] = []
    total = 0
    while total <= max_bytes:
        chunk = response.read(min(CHUNK, max_bytes + 1 - total))
        if not chunk:
            break
        parts.append(chunk)
        total += len(chunk)
    if total > max_bytes:
        raise CalendarError(f"the answer from {host} is larger than the cap", kind="too_large")
    return b"".join(parts)


def fetch_bytes(url: str, max_bytes: int, timeout: float = TIMEOUT, accept: str = "*/*") -> bytes:
    """GET ``url`` (https) and return at most ``max_bytes`` of body. Raises CalendarError.

    Conforms to ``Get``: callable positionally or with keywords. A non-https URL is a
    programming error (ValueError): the sources' addresses are constants in this package.
    """
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host:
        raise ValueError("only https addresses are fetched")
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1:
        raise ValueError("max_bytes must be a positive whole number")
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept, "Accept-Encoding": "identity"})
    failure: CalendarError | None = None
    body = b""
    try:
        with urlopen(request, timeout=timeout) as response:
            status = getattr(response, "status", 200) or 200
            final = getattr(response, "geturl", lambda: url)() or url
            if not 200 <= int(status) < 300:
                failure = CalendarError(f"HTTP {int(status)} from {host}", kind=f"http_{int(status)}", status=int(status))
            elif not _same_site(final, host):
                failure = CalendarError(f"{host} redirected off https or off its own domain", kind="redirected")
            else:
                body = _read_capped(response, max_bytes, host)
    except CalendarError as error:
        failure = error
    except HTTPError as error:
        failure = _http_failure(error, host)
        try:
            error.close()
        except Exception:  # noqa: BLE001 - closing is a courtesy
            pass
    except (TimeoutError, URLError, OSError, HTTPException) as error:
        reason = getattr(error, "reason", error)
        timed_out = isinstance(error, TimeoutError) or isinstance(reason, TimeoutError) or "timed out" in str(reason).lower()
        kind = "timeout" if timed_out else "network"
        failure = CalendarError(f"{host} cannot be reached ({kind})", kind=kind)
    except Exception as error:  # noqa: BLE001 - whatever it was, only its kind leaves this function
        failure = CalendarError(f"the request to {host} failed ({type(error).__name__})", kind="network")
    if failure is not None:
        raise failure  # raised outside the except blocks: nothing that saw the reply is chained to it
    return body
