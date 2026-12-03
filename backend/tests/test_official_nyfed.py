"""The New York Fed's monthly Economic Indicators Calendar page (official calendar): the address and the parser.

No test touches the network: ``fetch_month`` is given a fake getter. The pages are
written by hand in the page's layout (fixtures/official/nyfed_month.html and the small
builders below); their months, days, times and unmatched names are made up.
"""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import pytest

from backend.app.news.base import CalendarError
from backend.app.news.official import common as c
from backend.app.news.official import nyfed

NY = ZoneInfo("America/New_York")
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "official" / "nyfed_month.html"


def ny(year: int, month: int, day: int, hour: int, minute: int) -> int:
    """UTC seconds of a New York wall time, from zoneinfo (independent of core/sessions.py)."""
    return int(datetime(year, month, day, hour, minute, tzinfo=NY).timestamp())


# --- small pages in the calendar's layout ---------------------------------------------------------


def entry(name: str, clock: str | None = "(08:30)") -> str:
    """One release as the page writes it: a link, then a line break and the time in brackets."""
    tail = "" if clock is None else f"<br/>{clock}"
    return f'<a href="https://www.example.org/r" target="_blank">{name}</a>{tail}<br/><br/>'


def day(number: str, *entries: str) -> str:
    return f'<td class="cell">\n<div>{number}\n<br/><br/><span class="entries">{"".join(entries)}</span>\n</div>\n</td>\n'


def week(mon: str = "", tue: str = "", wed: str = "", thu: str = "", fri: str = "") -> str:
    """One calendar row: a spacer, Monday to Friday (empty cells where a day is not given), a spacer."""
    cells = "".join(cell or '<td class="cell"></td>\n' for cell in (mon, tue, wed, thu, fri))
    return f'<tr valign="top">\n<td class="spacer">&nbsp;</td>\n{cells}<td class="spacer">&nbsp;</td>\n</tr>\n'


WEEKDAY_ROW = (
    "<tr>\n<td>&nbsp;</td>\n<td>Monday</td>\n<td>Tuesday</td>\n<td>Wednesday</td>\n"
    "<td>Thursday</td>\n<td>Friday</td>\n<td>&nbsp;</td>\n</tr>\n"
)


def page(*weeks: str, header: str = "March 2030", before: str = "", after: str = "") -> str:
    """A month page: the header table, then the calendar table with its weekday row and the given weeks."""
    return (
        "<!DOCTYPE html>\n<html>\n<head><title>Example</title></head>\n<body>\n"
        f"{before}"
        f'<table>\n<tr>\n<td><div align="center">{header}</div></td>\n</tr>\n</table>\n'
        f'<table class="calendar">\n{WEEKDAY_ROW}{"".join(weeks)}</table>\n'
        f"{after}</body>\n</html>\n"
    )


def parse(text: str, year: int = 2030, month: int = 3) -> c.SourceRead:
    return nyfed.parse_month(text.encode("utf-8"), year, month)


def line_of(text: str, needle: str) -> int:
    return text[: text.index(needle)].count("\n") + 1


NOT_FOUND_PAGE = (
    "<!DOCTYPE html>\n<html>\n<head><title>Example Bank</title></head>\n<body>\n"
    '<div class="nav"><a href="/example/calendar">Economic Indicators Calendar</a></div>\n'
    '<div class="grid">\n  <div class="article-title">Page Not Found</div>\n'
    '  <div class="article-text"><p>Example text: the page you asked for is not here.</p></div>\n</div>\n'
    "</body>\n</html>\n"
)


# --- the address ---------------------------------------------------------------------------------


def test_month_url_is_the_month_page_on_the_new_york_fed_site():
    assert nyfed.month_url(2026, 12) == "https://www.newyorkfed.org/research/calendars/i-dec26.html"
    assert nyfed.month_url(2027, 1) == "https://www.newyorkfed.org/research/calendars/i-jan27.html"
    assert nyfed.month_url(2030, 3) == "https://www.newyorkfed.org/research/calendars/i-mar30.html"
    assert nyfed.month_url(2007, 5).endswith("/i-may07.html")
    assert nyfed.month_url(2100, 6).endswith("/i-jun00.html")
    keys = [urlsplit(nyfed.month_url(2031, m)).path.rsplit("/", 1)[1] for m in range(1, 13)]
    assert keys == [f"i-{k}31.html" for k in "jan feb mar apr may jun jul aug sep oct nov dec".split()]
    parts = urlsplit(nyfed.month_url(2026, 12))
    assert (parts.scheme, parts.hostname, parts.query) == ("https", "www.newyorkfed.org", "")
    assert nyfed.MAX_BYTES >= 500_000 and nyfed.ACCEPT == "text/html" and nyfed.SOURCE == "nyfed"


@pytest.mark.parametrize("year, month", [(2026, 0), (2026, 13), (2006, 12), (2101, 1), (True, 1), ("2026", 1), (2026, 1.0), (2026, None)])
def test_month_url_refuses_a_month_that_is_not_one(year, month):
    with pytest.raises(ValueError):
        nyfed.month_url(year, month)
    with pytest.raises(ValueError):
        nyfed.parse_month(b"<html></html>", year, month)


# --- the synthetic month page --------------------------------------------------------------------


EXPECTED_FIXTURE = [
    ("ISM_MFG", "2030-03-01", ny(2030, 3, 1, 10, 0), "ISM Manufacturing"),
    ("ISM_SERV", "2030-03-05", ny(2030, 3, 5, 10, 0), "ISM Non-Manufacturing"),
    ("JOLTS", "2030-03-05", ny(2030, 3, 5, 10, 0), "JOLTS"),
    ("CLAIMS", "2030-03-07", ny(2030, 3, 7, 8, 30), "Initial Claims"),
    ("NFP", "2030-03-08", ny(2030, 3, 8, 8, 30), "Employment Situation"),
    ("CPI", "2030-03-12", ny(2030, 3, 12, 8, 30), "Consumer Price Index"),
    ("PPI", "2030-03-13", ny(2030, 3, 13, 8, 30), "Producer Price Index (PPI)"),
    ("RETAIL", "2030-03-14", ny(2030, 3, 14, 8, 30), "Advance Retail Sales"),
    ("CLAIMS", "2030-03-14", ny(2030, 3, 14, 8, 30), "Initial Claims"),
    ("CLAIMS", "2030-03-21", ny(2030, 3, 21, 8, 30), "Initial Claims"),
    ("GDP", "2030-03-28", ny(2030, 3, 28, 8, 30), "Gross Domestic Product 3rd Release"),
    ("CLAIMS", "2030-03-28", ny(2030, 3, 28, 8, 30), "Initial Claims"),
    ("PCE", "2030-03-29", ny(2030, 3, 29, 10, 0), "Personal Income and the PCE Deflator"),
]


def test_the_month_page_gives_each_matched_release_at_its_new_york_time():
    read = nyfed.parse_month(FIXTURE.read_bytes(), 2030, 3)
    assert read.source == "nyfed" and read.published is True
    assert read.bad_rows == () and read.note is None
    assert [(e.kind, e.et_date, e.scheduled_at, e.title) for e in read.events] == EXPECTED_FIXTURE
    for event in read.events:
        assert event.source == "nyfed"
        assert (event.forecast, event.previous, event.source_revision) == (None, None, None)
        assert event.et_date == c.new_york_date(event.scheduled_at)


def test_the_daylight_saving_switch_inside_the_month_moves_the_utc_hour():
    events = {e.kind: e for e in nyfed.parse_month(FIXTURE.read_bytes(), 2030, 3).events}
    assert events["NFP"].scheduled_at == int(datetime.fromisoformat("2030-03-08T13:30:00+00:00").timestamp())  # EST
    assert events["CPI"].scheduled_at == int(datetime.fromisoformat("2030-03-12T12:30:00+00:00").timestamp())  # EDT


def test_the_month_page_is_refused_for_another_month():
    with pytest.raises(CalendarError) as caught:
        nyfed.parse_month(FIXTURE.read_bytes(), 2030, 4)
    assert caught.value.kind == "bad_payload"
    assert str(caught.value) == "the New York Fed calendar is for March 2030, not April 2030"
    with pytest.raises(CalendarError) as caught:
        nyfed.parse_month(FIXTURE.read_bytes(), 2031, 3)
    assert caught.value.kind == "bad_payload"


def test_fetch_month_asks_the_getter_for_the_month_page_once():
    calls = []

    def fake_get(url: str, max_bytes: int, timeout: float, accept: str) -> bytes:
        calls.append((url, max_bytes, timeout, accept))
        return FIXTURE.read_bytes()

    read = nyfed.fetch_month(2030, 3, get=fake_get)
    assert calls == [("https://www.newyorkfed.org/research/calendars/i-mar30.html", nyfed.MAX_BYTES, c.TIMEOUT, "text/html")]
    assert len(read.events) == len(EXPECTED_FIXTURE)
    nyfed.fetch_month(2030, 3, get=fake_get, timeout=3.0)
    assert calls[-1][2] == 3.0


def test_fetch_month_lets_the_getters_error_through():
    def throttled(url: str, max_bytes: int, timeout: float, accept: str) -> bytes:
        raise CalendarError("HTTP 429 from www.newyorkfed.org: too many requests", kind="throttled", status=429, retry_after=60.0)

    with pytest.raises(CalendarError) as caught:
        nyfed.fetch_month(2030, 3, get=throttled)
    assert (caught.value.kind, caught.value.retry_after) == ("throttled", 60.0)


# --- not published yet ---------------------------------------------------------------------------


def test_the_generic_page_not_found_page_means_not_published_yet():
    read = nyfed.parse_month(NOT_FOUND_PAGE.encode("utf-8"), 2031, 1)
    assert read.published is False
    assert read.events == () and read.bad_rows == ()
    assert read.note == "the New York Fed has not published its calendar for January 2031 yet"


def test_not_published_needs_the_page_not_found_text_and_no_calendar():
    with_month = NOT_FOUND_PAGE.replace("<body>", "<body><div>December 2030</div>")
    assert nyfed.parse_month(with_month.encode("utf-8"), 2031, 1).published is False
    # A real calendar wins over a stray "Page Not Found" text.
    text = page(week(fri=day("01", entry("Employment Situation"))), after="<div>Page Not Found</div>")
    read = parse(text)
    assert read.published is True and [e.kind for e in read.events] == ["NFP"]
    # Without the text, a page without the calendar is not "not published": it is refused.
    with pytest.raises(CalendarError) as caught:
        nyfed.parse_month(NOT_FOUND_PAGE.replace("Page Not Found", "Welcome").encode("utf-8"), 2031, 1)
    assert caught.value.kind == "bad_payload"


# --- answers refused as a whole ------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"   \r\n\t ",
        b'{"events": []}',
        b"BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n",
        b"<html><body><p>Nothing here.</p></body></html>",
        b"<html><body><table><tr><td>March 2030</td></tr></table></body></html>",
        b"\xff\xfe<\x00h\x00t\x00m\x00l\x00>\x00",
    ],
)
def test_an_answer_without_the_calendar_or_the_404_text_is_refused(body):
    with pytest.raises(CalendarError) as caught:
        nyfed.parse_month(body, 2030, 3)
    assert caught.value.kind == "bad_payload"


def test_the_month_header_must_be_plain_text_above_the_weekday_row():
    weeks = week(fri=day("01", entry("Employment Situation")))
    # Only the navigation links name a month: no header.
    nav_only = page(weeks, header='<a href="/x">March 2030</a>')
    with pytest.raises(CalendarError, match="no month header") as caught:
        parse(nav_only)
    assert caught.value.kind == "bad_payload"
    # A header below the calendar does not count.
    below = page(weeks, header="Economic Indicators", after="<div>March 2030</div>")
    with pytest.raises(CalendarError, match="no month header"):
        parse(below)
    # The nearest plain-text header wins over an older one higher up, and links around it do not count.
    nearest = page(weeks, before="<p>February 2030</p>", header='<a href="#">February 2030</a></div><div>March 2030</div><div><a href="#">April 2030</a>')
    assert [e.kind for e in parse(nearest).events] == ["NFP"]
    stale = page(weeks, before="<p>March 2030</p>", header="February 2030")
    with pytest.raises(CalendarError, match="is for February 2030, not March 2030"):
        parse(stale)
    # White space and case do not matter.
    spaced = page(weeks, header="\n  march&nbsp;&nbsp;2030 \n")
    assert [e.kind for e in parse(spaced).events] == ["NFP"]


def test_a_calendar_without_day_numbers_is_refused():
    blank = page(week(), week(mon=day("&nbsp;")))
    with pytest.raises(CalendarError, match="no day numbers") as caught:
        parse(blank)
    assert caught.value.kind == "bad_payload"


def test_an_oversized_or_non_bytes_body_is_refused():
    with pytest.raises(CalendarError) as caught:
        nyfed.parse_month(b" " * (nyfed.MAX_BYTES + 1), 2030, 3)
    assert caught.value.kind == "too_large"
    with pytest.raises(TypeError):
        nyfed.parse_month(FIXTURE.read_text(encoding="utf-8"), 2030, 3)  # type: ignore[arg-type]
    text = page(week(fri=day("01", entry("Employment Situation"))))
    assert len(nyfed.parse_month(bytearray(text.encode("utf-8")), 2030, 3).events) == 1


# --- rows that cannot be read ----------------------------------------------------------------------


def test_a_matched_release_without_a_time_is_a_bad_row_at_its_page_line():
    text = page(
        week(
            thu=day("07", entry("Employment Situation", None), entry("Consumer Price Index")),
            fri=day("08", entry("Producer Price Index (PPI)", None)),
        )
    )
    read = parse(text)
    assert [(e.kind, e.et_date) for e in read.events] == [("CPI", "2030-03-07")]
    assert [(r.line, r.reason) for r in read.bad_rows] == [
        (line_of(text, "Employment Situation"), "NFP 2030-03-07: no release time"),
        (line_of(text, "Producer Price Index"), "PPI 2030-03-08: no release time"),
    ]


def test_bad_row_lines_survive_dropped_comments_and_scripts():
    filler = "<!-- one\ntwo\nthree -->\n<script>\nvar a = '<td>';\n</script>\n<style>\np {}\n</style>\n"
    text = page(week(fri=day("01", entry("Employment Situation", None))), before=filler)
    read = parse(text)
    assert [r.line for r in read.bad_rows] == [line_of(text, "Employment Situation")]


@pytest.mark.parametrize("clock", ["(TBA)", "(8.30)", "(25:00)", "(Noon)", "(8:30 ET)"])
def test_a_matched_release_with_an_unreadable_time_is_a_bad_row(clock):
    read = parse(page(week(fri=day("01", entry("Employment Situation", clock)))))
    assert read.events == ()
    assert [r.reason for r in read.bad_rows] == ["NFP 2030-03-01: unreadable release time"]


@pytest.mark.parametrize("clock", ["(02:00)", "(00:30)", "(07:59)", "(7:45)"])
def test_a_time_without_am_pm_before_eight_is_ambiguous_and_a_bad_row(clock):
    read = parse(page(week(fri=day("01", entry("Employment Situation", clock)))))
    assert read.events == ()
    assert len(read.bad_rows) == 1 and "has no a.m./p.m. and could be either" in read.bad_rows[0].reason


@pytest.mark.parametrize(
    "clock, hour, minute",
    [("(08:00)", 8, 0), ("(08:30)", 8, 30), ("(12:45)", 12, 45), ("(14:00)", 14, 0), ("(2:00 p.m.)", 14, 0), ("(7:30 am)", 7, 30), ("08:30", 8, 30)],
)
def test_times_that_can_be_read(clock, hour, minute):
    read = parse(page(week(fri=day("01", entry("Employment Situation", clock)))))
    assert read.bad_rows == ()
    assert [e.scheduled_at for e in read.events] == [ny(2030, 3, 1, hour, minute)]


def test_a_day_that_does_not_exist_is_a_bad_row():
    # April 2030 has 30 days; the 31st would fall on a Wednesday.
    text = page(week(tue=day("30", entry("Initial Claims")), wed=day("31", entry("Employment Situation"))), header="April 2030")
    read = parse(text, 2030, 4)
    assert [(e.kind, e.et_date) for e in read.events] == [("CLAIMS", "2030-04-30")]
    assert [r.reason for r in read.bad_rows] == ["NFP: day 31 does not exist in 2030-04"]
    read = parse(page(week(fri=day("00", entry("Employment Situation")))))
    assert [r.reason for r in read.bad_rows] == ["NFP: day 0 does not exist in 2030-03"]


def test_a_day_under_another_weekdays_column_is_a_bad_row():
    # 26 March 2030 is a Tuesday, not a Monday: a leftover from another month must not be dated.
    text = page(week(mon=day("26", entry("Employment Situation"), entry("Initial Claims")), fri=day("01", entry("Consumer Price Index"))))
    read = parse(text)
    assert [e.kind for e in read.events] == ["CPI"]
    assert [r.reason for r in read.bad_rows] == [
        "NFP 2030-03-26: the day is under another weekday's column",
        "CLAIMS 2030-03-26: the day is under another weekday's column",
    ]


def test_column_spans_are_counted_for_the_weekday_check():
    row = '<tr><td>&nbsp;</td><td colspan="4"></td>' + day("01", entry("Employment Situation")) + "</tr>"
    assert [e.et_date for e in parse(page(row)).events] == ["2030-03-01"]
    without_span = '<tr><td>&nbsp;</td><td></td>' + day("01", entry("Employment Situation")) + "</tr>"
    assert [r.reason for r in parse(page(without_span)).bad_rows] == ["NFP 2030-03-01: the day is under another weekday's column"]


def test_a_cell_without_a_day_number_makes_its_matched_releases_bad_rows():
    text = page(week(mon=day("Holiday", entry("Employment Situation"), entry("Example Survey")), fri=day("01", entry("JOLTS", "(10:00)"))))
    read = parse(text)
    assert [e.kind for e in read.events] == ["JOLTS"]
    assert [r.reason for r in read.bad_rows] == ["NFP: its cell has no day number"]
    no_text = page(week(mon=f'<td><a href="#">Consumer Price Index</a><br/>(08:30)</td>', fri=day("01")))
    assert [r.reason for r in parse(no_text).bad_rows] == ["CPI: its cell has no day number"]


def test_bad_row_reasons_are_written_here_not_copied_from_the_page():
    text = page(week(fri=day("01", entry("Employment Situation", "(<b>soon</b>)"))))
    reasons = " ".join(r.reason for r in parse(text).bad_rows)
    assert reasons and "Employment" not in reasons and "soon" not in reasons


def test_bad_rows_are_capped_with_a_note():
    text = page(week(fri=day("01", *[entry("Employment Situation", None)] * 60)))
    read = parse(text)
    assert len(read.bad_rows) == c.MAX_BAD_ROWS
    assert read.note == f"60 unreadable rows; the first {c.MAX_BAD_ROWS} are listed"


# --- names: look-alikes, notes, plain text, duplicates ----------------------------------------------


LOOK_ALIKES = [
    "Dallas Fed Texas Retail Outlook Survey",
    "Multivariate Core Trend Inflation",
    "Core Trend",
    "ADP National Employment Report",
    "Michigan Consumer Survey (Preliminary)",
    "Gross Domestic Product by State",
    "Personal Income by State",
    "Advance Durable Goods",
    "Advance International Trade in Goods",
    "Consumer Price Index Research Series",
    "Employment Situation of Veterans",
    "Retail Sales Outlook",
    "ISM Manufacturing Prices",
    "Real Earnings",
    "Philadelphia Fed Manufacturing Survey",
]


def test_look_alike_titles_are_ignored_without_bad_rows_whatever_their_time():
    for name in LOOK_ALIKES:
        assert c.match_kind("nyfed", name) is None, name
    entries = [entry(name, clock) for name in LOOK_ALIKES for clock in ("(08:30)", None, "(TBA)", "(02:00)")]
    read = parse(page(week(tue=day("05", *entries), fri=day("01"))))
    assert read.events == () and read.bad_rows == () and read.published is True


def test_a_note_on_the_release_line_does_not_hide_its_time():
    text = page(week(fri=day("01", '<a href="#">Employment Situation</a> (P)<img src="x.gif"><br/>(08:30)<br/><br/>')))
    assert [(e.kind, e.scheduled_at) for e in parse(text).events] == [("NFP", ny(2030, 3, 1, 8, 30))]


def test_a_release_written_without_a_link_is_read_too():
    text = page(week(fri=day("01", "Consumer Price Index<br/>(08:30)<br/><br/>", entry("JOLTS", "(10:00)"))))
    assert [(e.kind, e.title) for e in parse(text).events] == [("CPI", "Consumer Price Index"), ("JOLTS", "JOLTS")]


def test_one_kind_at_one_moment_is_kept_once():
    text = page(
        week(
            thu=day("07", entry("Gross Domestic Product 3rd Release"), entry("GDP"), entry("Initial Claims"), entry("Initial Claims")),
            fri=day("08", entry("Initial Claims", "(10:00)")),
        )
    )
    read = parse(text)
    assert [(e.kind, e.et_date, e.title) for e in read.events] == [
        ("GDP", "2030-03-07", "Gross Domestic Product 3rd Release"),
        ("CLAIMS", "2030-03-07", "Initial Claims"),
        ("CLAIMS", "2030-03-08", "Initial Claims"),
    ]


def test_markup_quirks_are_read_like_a_browser_reads_them():
    cells = week(
        mon='<TD CLASS=cell><DIV>04<BR><A HREF=https://www.example.org/x?a=b>Producer&nbsp;Price&nbsp;Index (PPI)</A><BR>(08:30)</DIV></TD>',
        tue=day("05", '<a href="#"><span>Consumer</span> Price <b>Index</b></a></br>(08:30)'),
        wed=day("06", '<a href="#">&#69;mployment Situation</a><!-- (09:00) --><br/>(08:30)'),
        thu=day("07", '<a href="#">Initial Claims</a><script>document.write("(09:00)")</script><br/>(08:30)'),
        fri=day("08", '<a href="#" title="a > b">JOLTS</a><br/>(10:00)'),
    )
    read = parse(page(cells))
    assert read.bad_rows == ()
    assert [(e.kind, e.et_date, e.title) for e in read.events] == [
        ("PPI", "2030-03-04", "Producer Price Index (PPI)"),
        ("CPI", "2030-03-05", "Consumer Price Index"),
        ("NFP", "2030-03-06", "Employment Situation"),
        ("CLAIMS", "2030-03-07", "Initial Claims"),
        ("JOLTS", "2030-03-08", "JOLTS"),
    ]


def test_a_byte_order_mark_and_invalid_utf8_are_tolerated():
    text = page(week(fri=day("01", entry("Employment Situation"), entry("Example \xe9 Survey"))))
    body = b"\xef\xbb\xbf" + text.encode("utf-8").replace("\xe9".encode("utf-8"), b"\xff\xfe")
    assert [e.kind for e in nyfed.parse_month(body, 2030, 3).events] == ["NFP"]


# --- the linear first pass -------------------------------------------------------------------------


def test_canonical_markup_keeps_needed_tags_and_line_breaks_only():
    source = (
        '<TD COLSPAN=2 class="x">a</td>\n<!-- c\nd -->\n<script>\nvar t = "<td>";\n</script>'
        '<img src=x alt="<b>">&amp;<br/></br><P>b</p><span>c</span><a href="#"\n target=_blank>d</a>'
    )
    # A dropped or rebuilt part leaves its line breaks right after it: "<a>" stays on the line it starts on.
    assert nyfed.canonical_markup(source) == '<td colspan="2">a</td>\n\n\n\n\n&amp;<br><br><p>b</p>c<a>\nd</a>'


@pytest.mark.parametrize(
    "source, expected",
    [
        ("a<!-- never closed <td>b</td>", "a"),
        ("a<script>never closed", "a"),
        ("a<!DOCTYPE never closed", "a"),
        ("<a <a <a", "&lt;a &lt;a &lt;a"),
        ("1 < 2 and 3 <= 4", "1 &lt; 2 and 3 &lt;= 4"),
        ('<!DOCTYPE x [<!ENTITY e "boom">]>&e;', "]>&e;"),
        ("<?xml version='1.0'?><td>x", "<td>x"),
        ("<td colspan=99>x", '<td colspan="20">x'),
        ("<a\x00b>x", "&lt;a\x00b>x"),
    ],
)
def test_canonical_markup_never_leaves_an_open_construct(source, expected):
    assert nyfed.canonical_markup(source) == expected


# --- hostile input ---------------------------------------------------------------------------------


SIZE = 250_000  # plain html.parser needs more than 20 s for 40 000 characters of "<a " here
HOSTILE = {
    "unclosed tags": "<a " * (SIZE // 3),
    "unclosed tags with values": "<a b=c " * (SIZE // 7),
    "open quotes": "<a b='" * (SIZE // 6),
    "lone brackets": "x<" * (SIZE // 2),
    "end tag starts": "</a" * (SIZE // 3),
    "comment starts": "<!--" * (SIZE // 4),
    "processing instructions": "<?" * (SIZE // 2),
    "deep nesting": "<div><table><tr><td>" * (SIZE // 20),
    "cell flood": "<table><tr>" + "<td>01<a>x</a>" * (SIZE // 14),
    "line break flood": "<table><tr><td>01" + "<br>" * (SIZE // 4),
    "huge text": "<table><tr><td>01 " + "Employment Situation " * (SIZE // 21),
    "huge attribute": '<a href="' + "x" * SIZE + '">y</a>',
    "nul bytes": "\x00" * SIZE,
    "character references": "&#99999999999;&#x110000;&bogus;" * (SIZE // 31),
    "entity tricks": '<!DOCTYPE x [<!ENTITY a "' + "b" * 1000 + '"><!ENTITY c "&a;&a;&a;">]>' + "&c;" * (SIZE // 3),
    "month headers": "<p>March 2030</p>" * (SIZE // 17),
    "closed tables inside open ones": "<table>" * 199 + "<table><tr><td>x</td></tr></table>" * (SIZE // 34),
}


@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_hostile_markup_neither_crashes_nor_hangs(name):
    started = time.perf_counter()
    try:
        read = nyfed.parse_month(HOSTILE[name].encode("utf-8"), 2030, 3)
    except CalendarError as error:
        assert error.kind == "bad_payload"
    else:
        assert read.events == ()
    assert time.perf_counter() - started < 5.0


def test_hostile_markup_around_a_real_calendar_does_not_change_it():
    text = FIXTURE.read_text(encoding="utf-8")
    noise = '<!DOCTYPE x [<!ENTITY e "Employment Situation">]>' + "<a " * 2000 + "&e;\x00<td>" + "<div>" * 2000
    hostile = text.replace("<body>", "<body>" + noise.replace("<td>", "") + "</div>" * 2000, 1)
    read = nyfed.parse_month(hostile.encode("utf-8"), 2030, 3)
    assert [(e.kind, e.et_date, e.scheduled_at, e.title) for e in read.events] == EXPECTED_FIXTURE


def test_many_tables_before_the_calendar_do_not_push_it_out():
    filler = "<table><tr><td>Example</td></tr></table>\n" * (nyfed.MAX_TABLES + 100)
    read = nyfed.parse_month(FIXTURE.read_text(encoding="utf-8").replace("<body>", "<body>" + filler, 1).encode("utf-8"), 2030, 3)
    assert len(read.events) == len(EXPECTED_FIXTURE)
    # Tables that stay open count against the cap: past it, the page is refused, never misread.
    unclosed = "<table><tr><td>" * (nyfed.MAX_TABLES + 1)
    with pytest.raises(CalendarError) as caught:
        nyfed.parse_month(FIXTURE.read_text(encoding="utf-8").replace("<body>", "<body>" + unclosed, 1).encode("utf-8"), 2030, 3)
    assert caught.value.kind == "bad_payload"


def test_a_table_nested_in_a_day_cell_leaves_the_cell_readable():
    nested = day("08", entry("Employment Situation"), "<table><tr><td>Note</td></tr></table>", entry("JOLTS", "(10:00)"))
    read = parse(page(week(fri=nested.replace("08", "01", 1))))
    assert [(e.kind, e.et_date) for e in read.events] == [("NFP", "2030-03-01"), ("JOLTS", "2030-03-01")]


def test_entities_are_never_expanded_into_release_names():
    text = page(
        week(fri=day("01", entry("&nfp;"), entry("&#69;&#109;ployment Situation", "(10:00)"))),
        before='<!DOCTYPE html [<!ENTITY nfp "Employment Situation">]>\n',
    )
    read = parse(text)
    assert [(e.kind, e.scheduled_at) for e in read.events] == [("NFP", ny(2030, 3, 1, 10, 0))]
    assert read.bad_rows == ()
