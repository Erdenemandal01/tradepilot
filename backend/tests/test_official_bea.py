"""BEA's release schedule: GDP and Personal Income and Outlays from its iCalendar subscription.

No test touches the network: ``fetch`` is handed a fake getter. Every calendar here,
the fixture ``fixtures/official/bea.ics`` included, is written by hand in BEA's format;
the releases and dates in it are made up.
"""

from __future__ import annotations

import inspect
import itertools
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import pytest

from backend.app.news.base import BadRow, CalendarError
from backend.app.news.official import bea
from backend.app.news.official import common as c

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "official" / "bea.ics"
NY = ZoneInfo("America/New_York")
PCE_TITLE = r"Personal Income and Outlays\, December 2029"
GDP_TITLE = r"GDP (Advance Estimate)\, 4th Quarter and Year 2029"
HEAD = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID://Synthetic-Release-Calendar//", "TZID:America/New_York"]
_uids = itertools.count(1)


def utc(text: str) -> int:
    """UTC seconds of "YYYY-MM-DD HH:MM" read as UTC."""
    return int(datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp())


def ny(year: int, month: int, day: int, hour: int, minute: int, fold: int = 0) -> int:
    return int(datetime(year, month, day, hour, minute, fold=fold, tzinfo=NY).timestamp())


def vevent(
    summary: str | None = PCE_TITLE,
    start: str | None = "DTSTART:20300131T133000Z",
    *extra: str,
    stamp: str | None = "DTSTAMP:20291001T120000Z",
    uid: str | None = "",
    sequence: str | None = "SEQUENCE:0",
) -> list[str]:
    """One VEVENT as BEA writes it; ``None`` leaves a property out, ``extra`` lines go before END."""
    uid_line = f"UID:{uid or f'synthetic-{next(_uids)}'}" if uid is not None else None
    lines = [
        "BEGIN:VEVENT",
        f"SUMMARY:{summary}" if summary is not None else None,
        start,
        "DURATION:PT30M",
        stamp,
        uid_line,
        sequence,
        "DESCRIPTION:synthetic",
        *extra,
        "END:VEVENT",
    ]
    return [line for line in lines if line is not None]


def ics(*events: list[str], end: bool = True) -> bytes:
    lines = [*HEAD, *(line for event in events for line in event)]
    if end:
        lines.append("END:VCALENDAR")
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")


def event_lines(body: bytes) -> list[int]:
    """The (1-based) line numbers of every BEGIN:VEVENT in a body without folds."""
    text = body.decode("utf-8", errors="replace").replace("\r\n", "\n")
    return [number for number, line in enumerate(text.split("\n"), start=1) if line == "BEGIN:VEVENT"]


def one_bad_row(body: bytes) -> BadRow:
    read = bea.parse(body)
    assert read.events == ()
    assert len(read.bad_rows) == 1, read.bad_rows
    return read.bad_rows[0]


def fixture_bytes(newline: bytes) -> bytes:
    """The fixture with the given line ends (git may have checked it out with either)."""
    return FIXTURE.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", newline)


# --- the address and the getter ------------------------------------------------------------------


def test_url_is_beas_calendar_subscription():
    assert bea.URL == "https://www.bea.gov/news/schedule/ics/online-calendar-subscription.ics"
    parts = urlsplit(bea.URL)
    assert parts.scheme == "https" and parts.hostname == "www.bea.gov"
    assert parts.query == "" and parts.fragment == "" and parts.port is None
    assert bea.SOURCE == "bea" and bea.SOURCE in c.SOURCES
    assert isinstance(bea.MAX_BYTES, int) and 100_000 <= bea.MAX_BYTES <= 5_000_000  # the real file is ~43 KB
    assert "text/calendar" in bea.ACCEPT
    assert bea.KEEP == ("GDP", "PCE")


def test_fetch_makes_one_request_through_the_getter_and_reads_it():
    calls = []

    def fake_get(url: str, max_bytes: int, timeout: float, accept: str) -> bytes:
        calls.append((url, max_bytes, timeout, accept))
        return fixture_bytes(b"\r\n")

    read = bea.fetch(fake_get, timeout=7.5)
    assert calls == [(bea.URL, bea.MAX_BYTES, 7.5, bea.ACCEPT)]
    assert [event.kind for event in read.events] == ["GDP", "PCE", "GDP", "PCE"]


def test_fetch_lets_the_getters_error_through_unchanged():
    error = CalendarError("HTTP 429 from www.bea.gov: too many requests", kind="throttled", retry_after=60.0)

    def fake_get(url: str, max_bytes: int, timeout: float, accept: str) -> bytes:
        raise error

    with pytest.raises(CalendarError) as raised:
        bea.fetch(fake_get)
    assert raised.value is error


def test_fetch_uses_the_real_getter_by_default():
    parameters = inspect.signature(bea.fetch).parameters
    assert parameters["get"].default is c.fetch_bytes
    assert parameters["timeout"].default == c.TIMEOUT


# --- the fixture ---------------------------------------------------------------------------------


def test_fixture_gives_gdp_and_pce_and_nothing_else():
    read = bea.parse(fixture_bytes(b"\r\n"))
    assert read.source == "bea" and read.published is True and read.note is None
    assert read.bad_rows == ()
    got = [(e.kind, e.source, e.et_date, e.scheduled_at, e.title, e.source_revision) for e in read.events]
    assert got == [
        ("GDP", "bea", "2030-01-30", utc("2030-01-30 13:30"),
         "Gross Domestic Product, 4th Quarter and Year 2029 (Advance Estimate)", "20291001T120000Z/0"),
        ("PCE", "bea", "2030-01-31", utc("2030-01-31 13:30"), "Personal Income and Outlays, December 2029",
         "20291115T160000Z/1"),
        ("GDP", "bea", "2030-09-24", utc("2030-09-24 12:30"),
         "GDP (Third Estimate), Industries, Corporate Profits, State GDP, and State Personal Income, 2nd Quarter 2030",
         "20300101T090000Z/3"),
        ("PCE", "bea", "2030-09-24", utc("2030-09-24 12:30"), "Personal Income and Outlays, August 2030",
         "20300101T090000Z/0"),
    ]  # fmt: skip
    assert all(e.forecast is None and e.previous is None for e in read.events)
    assert all(isinstance(e.scheduled_at, int) for e in read.events)


def test_fixture_reads_the_same_with_crlf_lf_or_cr_line_ends():
    crlf = bea.parse(fixture_bytes(b"\r\n"))
    assert bea.parse(fixture_bytes(b"\n")) == crlf
    assert bea.parse(fixture_bytes(b"\r")) == crlf


def test_new_york_releases_land_at_830_new_york_time_in_winter_and_summer():
    for event in bea.parse(fixture_bytes(b"\r\n")).events:
        local = datetime.fromtimestamp(event.scheduled_at, tz=NY)
        assert (local.hour, local.minute) == (8, 30)
        assert local.date().isoformat() == event.et_date


# --- lines, escapes, content lines ---------------------------------------------------------------


def test_unfold_joins_continuations_and_keeps_the_first_line_number():
    text = " stray\r\nA:1\r\n 2\r\n\t3\r\nB:x\r\n\r\nC:y\r\n  z"
    assert bea.unfold(text) == [(2, "A:123"), (5, "B:x"), (7, "C:y z")]
    assert bea.unfold("") == []
    assert bea.unfold("\r\n\r\n") == []


def test_a_continuation_after_an_empty_line_does_not_join_the_line_before_it():
    assert bea.unfold("A:1\r\n\r\n 2\r\nB:3") == [(1, "A:1"), (2, "2"), (4, "B:3")]  # it continues the empty line 2


def test_unescape_undoes_the_ics_escapes_only():
    assert bea.unescape(r"a\, b\; c\\ d\n e\N f") == "a, b; c\\ d\n e\n f"
    assert bea.unescape("\\\\,") == "\\,"  # an escaped backslash, then a plain comma
    assert bea.unescape(r"\x \: end\ ") == r"\x \: end\ "  # not ICS escapes: kept as written
    assert bea.unescape("") == ""


def test_content_line_reads_name_parameters_and_value():
    assert bea.content_line("SUMMARY:GDP (Advance Estimate)") == ("SUMMARY", {}, "GDP (Advance Estimate)")
    assert bea.content_line('dtstart;tzid="America/New_York";Value=DATE-TIME:20300101T083000') == (
        "DTSTART",
        {"TZID": '"America/New_York"', "VALUE": "DATE-TIME"},
        "20300101T083000",
    )
    assert bea.content_line("DESCRIPTION:a:b;c") == ("DESCRIPTION", {}, "a:b;c")
    assert bea.content_line('X-P;A="x:y;z":v') == ("X-P", {"A": '"x:y;z"'}, "v")
    assert bea.content_line("X;A=1,2,\"3\":v") == ("X", {"A": '1,2,"3"'}, "v")
    assert bea.content_line("SUMMARY:") == ("SUMMARY", {}, "")


@pytest.mark.parametrize(
    "line",
    [
        "no colon here", ":value", ";A=1:v", "A;B:c", "A;B=1;B=2:c", 'A;B="open:c', "A B:c", "Ä:c",
        "A" * 65 + ":c", "A;" + "B" * 65 + "=1:c",
    ],
)  # fmt: skip
def test_content_line_refuses_what_is_not_one(line):
    assert bea.content_line(line) is None


# --- DTSTART -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("DTSTART:20301104T133000Z", utc("2030-11-04 13:30")),
        ("DTSTART;VALUE=DATE-TIME:20300612T123000Z", utc("2030-06-12 12:30")),
        ('DTSTART;VALUE="DATE-TIME":20300612T123000Z', utc("2030-06-12 12:30")),
        ("dtstart;value=date-time:20300612T140015Z", utc("2030-06-12 14:00") + 15),
        ("DTSTART: 20300612T123000Z ", utc("2030-06-12 12:30")),
    ],
)
def test_utc_starts_are_read(line, expected):
    (event,) = bea.parse(ics(vevent(PCE_TITLE, line))).events
    assert event.scheduled_at == expected


@pytest.mark.parametrize("zone", ["America/New_York", '"America/New_York"', "america/new_york", "US-Eastern", "US/Eastern"])
@pytest.mark.parametrize(
    "local",
    [
        (2030, 1, 31, 8, 30),  # winter
        (2030, 7, 31, 8, 30),  # summer
        (2030, 3, 10, 8, 30),  # the day clocks go forward
        (2030, 11, 3, 10, 0),  # the day clocks go back
        (2030, 3, 10, 2, 30),  # inside the spring-forward gap: the winter offset, as zoneinfo with fold=0
        (2030, 11, 3, 1, 30),  # inside the fall-back hour: the first (summer) one, as zoneinfo with fold=0
    ],
)
def test_new_york_local_starts_match_zoneinfo(zone, local):
    year, month, day, hour, minute = local
    line = f"DTSTART;TZID={zone}:{year:04d}{month:02d}{day:02d}T{hour:02d}{minute:02d}00"
    (event,) = bea.parse(ics(vevent(PCE_TITLE, line))).events
    assert event.scheduled_at == ny(year, month, day, hour, minute)
    assert event.et_date == f"{year:04d}-{month:02d}-{day:02d}"


@pytest.mark.parametrize(
    ("line", "reason"),
    [
        ("DTSTART:20300131T083000", "floating"),
        ("DTSTART;VALUE=DATE:20300131", "date without a time"),
        ("DTSTART:20300131", "date without a time"),
        ("DTSTART;TZID=Europe/London:20300131T083000", "not New York"),
        ("DTSTART;TZID=/example.org/America/New_York:20300131T083000", "not New York"),
        ('DTSTART;TZID="America/New_York","US/Eastern":20300131T083000', "not New York"),
        ("DTSTART;TZID=America/New_York:20300131T133000Z", "both TZID and Z"),
        ("DTSTART:20300230T133000Z", "not a valid date or time"),
        ("DTSTART:20300131T243000Z", "not a valid date or time"),
        ("DTSTART:20300131T136000Z", "not a valid date or time"),
        ("DTSTART:20300131T133060Z", "not a valid date or time"),
        ("DTSTART;TZID=America/New_York:20300229T083000", "not a valid date or time"),
        ("DTSTART:19990131T133000Z", "year outside 2007-2100"),
        ("DTSTART:21010131T133000Z", "year outside 2007-2100"),
        ("DTSTART;VALUE=PERIOD:20300131T133000Z/PT1H", "not a date-time"),
        ("DTSTART:2030-01-31T13:30:00Z", "not a date-time"),
        ("DTSTART:20300131t133000z", "not a date-time"),
        ("DTSTART:20300131T133000+0000", "not a date-time"),
        ("DTSTART:٢٠٣٠٠١٣١T133000Z", "not a date-time"),
        ("DTSTART:", "not a date-time"),
        ("DTSTART:<script>alert(1)</script>", "not a date-time"),
    ],
)
def test_starts_that_cannot_be_read_are_bad_rows_never_guesses(line, reason):
    body = ics(vevent(PCE_TITLE, line))
    row = one_bad_row(body)
    assert reason in row.reason
    assert row.line == event_lines(body)[0]
    assert "<script>" not in row.reason and "London" not in row.reason  # reasons never quote the file


# --- source_revision -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("stamp", "sequence", "expected"),
    [
        ("DTSTAMP:20291001T120000Z", "SEQUENCE:2", "20291001T120000Z/2"),
        ("DTSTAMP;VALUE=DATE-TIME:20291001T120000Z", "SEQUENCE:0", "20291001T120000Z/0"),
        ("DTSTAMP:20291001T120000Z", None, "20291001T120000Z/0"),  # RFC 5545: SEQUENCE defaults to 0
        ("DTSTAMP:20291001T120000Z", "SEQUENCE:007", "20291001T120000Z/7"),
        (None, "SEQUENCE:1", None),
        ("DTSTAMP:20291001T120000", "SEQUENCE:1", None),
        ("DTSTAMP:yesterday", "SEQUENCE:1", None),
        ("DTSTAMP:20291001T120000Z", "SEQUENCE:-1", None),
        ("DTSTAMP:20291001T120000Z", "SEQUENCE:one", None),
        ("DTSTAMP:20291001T120000Z", "SEQUENCE:1234567890", None),
    ],
)
def test_source_revision_is_dtstamp_slash_sequence(stamp, sequence, expected):
    (event,) = bea.parse(ics(vevent(PCE_TITLE, stamp=stamp, sequence=sequence))).events
    assert event.source_revision == expected
    assert event.scheduled_at == utc("2030-01-31 13:30")  # the event is kept either way


# --- titles --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("summary", "kind"),
    [
        (r"GDP (Advance Estimate)\, 4th Quarter and Year 2029", "GDP"),
        (r"GDP (Second Estimate) and Corporate Profits\, 1st Quarter 2030", "GDP"),
        (r"GDP (Third Estimate)\, Industries\, Corporate Profits\, State GDP\, and State Personal Income\, 1st Quarter 2030", "GDP"),
        (r"Gross Domestic Product\, 3rd Quarter 2029 (Initial Estimate) and Corporate Profits (Preliminary)", "GDP"),
        (r"Gross Domestic Product\, 2nd Quarter 2029 (Third Estimate)\, GDP by Industry\, and Corporate Profits", "GDP"),
        (r"Personal Income and Outlays\, October and November 2029", "PCE"),
        (r"Personal Income and Outlays\, July 2030 ", "PCE"),
        (r"PERSONAL INCOME AND OUTLAYS\, MAY 2030", "PCE"),
        (r"Personal Income and Outlays\,\nMay 2030", "PCE"),
    ],
)
def test_gdp_and_pce_titles_are_kept(summary, kind):
    (event,) = bea.parse(ics(vevent(summary))).events
    assert event.kind == kind
    assert "\\" not in event.title and "\n" not in event.title


@pytest.mark.parametrize(
    "summary",
    [
        r"Gross Domestic Product by State and Personal Income by State\, 3rd Quarter 2029",
        r"GDP by County and Personal Income by County\, 2029",
        r"Gross Domestic Product by County and Metropolitan Area and Personal Income by County and Metropolitan Area\, 2029",
        r"Gross Domestic Product by Industry\, 4th Quarter 2029",
        r"Personal Income by State\, 2nd Quarter 2029",
        r"Real Personal Consumption Expenditures by State and Real Personal Income by State\, 2029",
        r"Distribution of U.S. Personal Income\, 2029",
        r"Prototype Distribution of State Personal Income\, 2029",
        r"Gross Domestic Product for Puerto Rico\, 2029",
        r"U.S. International Trade in Goods and Services\, November 2029",
        r"Corporate Profits\, 3rd Quarter 2029",
        r"Travel and Tourism Satellite Account\, 2029",
        "",
    ],
)
def test_look_alike_and_other_titles_are_ignored_without_bad_rows(summary):
    read = bea.parse(ics(vevent(summary)))
    assert read.events == () and read.bad_rows == ()


def test_title_is_one_short_line():
    summary = PCE_TITLE + r"\, " + "x" * 300  # still matches ("Personal Income and Outlays, ..."), but long
    (event,) = bea.parse(ics(vevent(summary))).events
    assert len(event.title) == c.TITLE_MAX
    assert event.title.startswith("Personal Income and Outlays, December 2029, xxx")


def test_a_title_longer_than_any_source_writes_is_ignored():
    summary = PCE_TITLE + r"\, " + "x" * (c.TITLE_SCAN_MAX + 10)
    read = bea.parse(ics(vevent(summary)))
    assert read.events == () and read.bad_rows == ()


def test_et_date_is_the_new_york_date():
    (event,) = bea.parse(ics(vevent(PCE_TITLE, "DTSTART:20300102T033000Z"))).events
    assert event.et_date == "2030-01-01"  # 22:30 on the 1st in New York
    assert event.et_date == datetime.fromtimestamp(event.scheduled_at, tz=NY).date().isoformat()


def test_events_come_sorted_by_time():
    body = ics(
        vevent(PCE_TITLE, "DTSTART:20300228T133000Z"),
        vevent(GDP_TITLE, "DTSTART:20300130T133000Z"),
        vevent(PCE_TITLE, "DTSTART:20300130T133000Z"),
    )
    got = [(e.scheduled_at, e.kind) for e in bea.parse(body).events]
    assert got == [(utc("2030-01-30 13:30"), "GDP"), (utc("2030-01-30 13:30"), "PCE"), (utc("2030-02-28 13:30"), "PCE")]


# --- bad rows ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("event", "reason"),
    [
        (vevent(PCE_TITLE, None), "event without DTSTART"),
        (vevent(None), "event without SUMMARY"),
        (vevent(PCE_TITLE, "DTSTART:20300131T133000Z", "DTSTART:20300131T143000Z"), "DTSTART appears more than once"),
        (vevent(PCE_TITLE, "DTSTART:20300131T133000Z", "SUMMARY:Corporate Profits"), "SUMMARY appears more than once"),
        (vevent("Corporate Profits", "DTSTART:20300131T133000Z", f"SUMMARY:{PCE_TITLE}"), "SUMMARY appears more than once"),
        (vevent(PCE_TITLE, "DTSTART:20300131T133000Z", "DTSTAMP:20291002T120000Z"), "DTSTAMP appears more than once"),
        (vevent(PCE_TITLE, "DTSTART:20300131T133000Z", "UID:another"), "UID appears more than once"),
        (vevent(PCE_TITLE, "DTSTART:20300131T133000Z", "SEQUENCE:4"), "SEQUENCE appears more than once"),
        (vevent(PCE_TITLE, "DTSTART:20300131T133000Z", "STATUS:CONFIRMED", "STATUS:CANCELLED"), "STATUS appears more than once"),
        (vevent(PCE_TITLE, "DTSTART:20300131T133000Z", "this line is not a property"), "unreadable line"),
        (vevent(PCE_TITLE, "DTSTART:20300131T133000Z", "END:VALARM"), "unreadable line"),
        (vevent(PCE_TITLE, "DTSTART:20300131T133000Z", "RRULE:FREQ=MONTHLY;COUNT=12"), "repeating events"),
        (vevent(PCE_TITLE, "DTSTART:20300131T133000Z", "RDATE:20300228T133000Z"), "repeating events"),
        (vevent(PCE_TITLE, "DTSTART:20300131T133000Z", "RECURRENCE-ID:20300131T133000Z"), "repeating events"),
    ],
)
def test_broken_gdp_or_pce_events_are_bad_rows(event, reason):
    body = ics(event)
    row = one_bad_row(body)
    assert reason in row.reason
    assert row.line == event_lines(body)[0]


def test_broken_rows_of_ignored_releases_are_no_bad_rows():
    trade = r"U.S. International Trade in Goods and Services\, November 2029"
    by_state = r"Gross Domestic Product by State and Personal Income by State\, 3rd Quarter 2029"
    body = ics(
        vevent(trade, "DTSTART:20300108T083000"),
        vevent(by_state, None),
        vevent(by_state, "DTSTART:20300108T133000Z", "RRULE:FREQ=YEARLY", "not a property", "DTSTART:20300109T133000Z"),
        vevent(trade, "DTSTART;TZID=Europe/Paris:20300108T083000"),
    )
    read = bea.parse(body)
    assert read.events == () and read.bad_rows == ()


def test_an_event_left_open_is_a_bad_row_and_the_good_ones_are_kept():
    body = ics(vevent(GDP_TITLE, "DTSTART:20300130T133000Z"), vevent(PCE_TITLE)[:-1])  # no END:VEVENT
    read = bea.parse(body)
    assert [e.kind for e in read.events] == ["GDP"]
    assert [(row.line, row.reason) for row in read.bad_rows] == [(event_lines(body)[1], "event not closed by END:VEVENT")]


def test_an_open_event_of_an_ignored_release_is_no_bad_row():
    read = bea.parse(ics(vevent("Corporate Profits")[:-1]))
    assert read.events == () and read.bad_rows == ()


def test_bad_rows_are_capped_with_a_note():
    floating = (vevent(PCE_TITLE, f"DTSTART:203001{day:02d}T083000") for day in range(1, 29))
    body = ics(*floating, *(vevent(None) for _ in range(40)))
    read = bea.parse(body)
    assert read.events == ()
    assert len(read.bad_rows) == c.MAX_BAD_ROWS
    assert read.note is not None and "68" in read.note
    assert [row.line for row in read.bad_rows] == sorted(row.line for row in read.bad_rows)


def test_a_cancelled_release_is_dropped_without_a_bad_row():
    body = ics(
        vevent(PCE_TITLE, "DTSTART:20300131T133000Z", "STATUS:CANCELLED"),
        vevent(GDP_TITLE, "DTSTART:20300130T133000Z", "STATUS:CONFIRMED"),
    )
    read = bea.parse(body)
    assert [e.kind for e in read.events] == ["GDP"] and read.bad_rows == ()


def test_a_cancelled_release_needs_no_readable_time():
    read = bea.parse(ics(vevent(PCE_TITLE, "DTSTART:tomorrow", "STATUS:cancelled")))
    assert read.events == () and read.bad_rows == ()


# --- one UID, several events ---------------------------------------------------------------------


def test_identical_copies_of_one_uid_collapse_to_one_event():
    body = ics(vevent(PCE_TITLE, uid="same-uid"), vevent(PCE_TITLE, uid="same-uid"))
    read = bea.parse(body)
    assert len(read.events) == 1 and read.bad_rows == ()


def test_differing_copies_of_one_uid_are_all_bad_rows():
    body = ics(
        vevent(PCE_TITLE, "DTSTART:20300131T133000Z", uid="same-uid", sequence="SEQUENCE:0"),
        vevent(PCE_TITLE, "DTSTART:20300207T133000Z", uid="same-uid", sequence="SEQUENCE:1"),
        vevent(GDP_TITLE, "DTSTART:20300130T133000Z", uid="other-uid"),
    )
    read = bea.parse(body)
    assert [e.kind for e in read.events] == ["GDP"]
    assert [row.line for row in read.bad_rows] == event_lines(body)[:2]
    assert all("one UID" in row.reason for row in read.bad_rows)


def test_a_cancelled_and_a_live_copy_of_one_uid_are_bad_rows():
    cancelled = vevent(PCE_TITLE, "DTSTART:20300131T133000Z", "STATUS:CANCELLED", uid="same-uid")
    body = ics(vevent(PCE_TITLE, uid="same-uid"), cancelled)
    read = bea.parse(body)
    assert read.events == () and len(read.bad_rows) == 2


def test_events_without_a_uid_are_kept():
    body = ics(vevent(PCE_TITLE, uid=None), vevent(GDP_TITLE, "DTSTART:20300130T133000Z", uid=None))
    assert [e.kind for e in bea.parse(body).events] == ["GDP", "PCE"]


# --- nested components ---------------------------------------------------------------------------


def test_properties_of_nested_components_are_not_the_events():
    alarm = ["BEGIN:VALARM", "ACTION:DISPLAY", "SUMMARY:Reminder", "DTSTART:20300131T120000Z", "TRIGGER:-PT1H", "END:VALARM"]
    hidden = ["BEGIN:VALARM", f"SUMMARY:{GDP_TITLE}", "DTSTART:20300130T133000Z", "END:VALARM"]
    body = ics(
        vevent(PCE_TITLE, "DTSTART:20300131T133000Z", *alarm),
        vevent("Corporate Profits", "DTSTART:20300130T133000Z", *hidden),
    )
    read = bea.parse(body)
    assert [(e.kind, e.scheduled_at) for e in read.events] == [("PCE", utc("2030-01-31 13:30"))]
    assert read.bad_rows == ()


def test_a_vtimezone_is_not_an_event_and_its_name_is_read_as_new_york():
    zone = [
        "BEGIN:VTIMEZONE", "TZID:US-Eastern",
        "BEGIN:STANDARD", "DTSTART:19671029T020000", "TZOFFSETFROM:-0400", "TZOFFSETTO:-0500", f"SUMMARY:{PCE_TITLE}", "END:STANDARD",
        "BEGIN:DAYLIGHT", "DTSTART:19870405T020000", "TZOFFSETFROM:-0500", "TZOFFSETTO:-0400", "END:DAYLIGHT",
        "END:VTIMEZONE",
    ]  # fmt: skip
    read = bea.parse(ics(zone, vevent(PCE_TITLE, "DTSTART;TZID=US-Eastern:20300731T083000")))
    assert [(e.kind, e.scheduled_at) for e in read.events] == [("PCE", ny(2030, 7, 31, 8, 30))]
    assert read.bad_rows == ()


def test_a_vevent_nested_in_a_vevent_is_not_read_as_one():
    inner = ["BEGIN:VEVENT", f"SUMMARY:{GDP_TITLE}", "DTSTART:20300130T133000Z", "END:VEVENT"]
    read = bea.parse(ics(vevent(PCE_TITLE, "DTSTART:20300131T133000Z", *inner)))
    assert [e.kind for e in read.events] == ["PCE"] and read.bad_rows == ()


def test_nothing_after_end_vcalendar_is_read():
    body = ics(vevent(GDP_TITLE, "DTSTART:20300130T133000Z")) + b"\r\n".join(
        [b"BEGIN:VCALENDAR", *(line.encode() for line in vevent(PCE_TITLE)), b"END:VCALENDAR", b""]
    )
    assert [e.kind for e in bea.parse(body).events] == ["GDP"]


def test_lower_case_names_a_bom_and_bare_lf_are_read():
    text = "﻿begin:vcalendar\nversion:2.0\nbegin:vevent\nsummary:Personal Income and Outlays\\, May 2030\n"
    text += "dtstart:20300529T123000Z\ndtstamp:20291001T120000Z\nuid:x\nend:vevent\nend:vcalendar\n"
    (event,) = bea.parse(text.encode("utf-8")).events
    assert (event.kind, event.scheduled_at, event.source_revision) == ("PCE", utc("2030-05-29 12:30"), "20291001T120000Z/0")


def test_an_empty_calendar_has_no_events():
    read = bea.parse(ics())
    assert read == c.SourceRead(source="bea", events=(), bad_rows=(), published=True, note=None)


# --- answers that are no calendar ----------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"   \r\n\r\n",
        b"<!DOCTYPE html><html><head><title>Page Not Found</title></head><body>BEGIN:VCALENDAR</body></html>",
        b'{"events": []}',
        b"BEGIN:VEVENT\r\nSUMMARY:Personal Income and Outlays\\, May 2030\r\nEND:VEVENT\r\n",
        b"VERSION:2.0\r\nBEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n",
        "BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n".encode("utf-16"),
        b"\x00" * 1000,
        b"\xff\xfe\xfd" * 100,
    ],
)
def test_an_answer_that_is_not_an_ics_is_bad_payload(body):
    with pytest.raises(CalendarError) as raised:
        bea.parse(body)
    assert raised.value.kind == "bad_payload"
    assert str(raised.value) == "the BEA answer is not an iCalendar file"


def test_a_cut_answer_is_bad_payload_not_a_shorter_calendar():
    body = ics(vevent(GDP_TITLE, "DTSTART:20300130T133000Z"), vevent(PCE_TITLE), end=False)
    with pytest.raises(CalendarError) as raised:
        bea.parse(body)
    assert raised.value.kind == "bad_payload" and "END:VCALENDAR" in str(raised.value)
    with pytest.raises(CalendarError):
        bea.parse(ics(vevent(GDP_TITLE)[:3], end=False))


def test_an_answer_above_the_cap_is_refused():
    body = ics() + b"X" * bea.MAX_BYTES
    with pytest.raises(CalendarError) as raised:
        bea.parse(body)
    assert raised.value.kind == "too_large"


def test_deep_nesting_is_bad_payload():
    body = b"BEGIN:VCALENDAR\r\n" + b"BEGIN:X\r\n" * 10_000 + b"END:VCALENDAR\r\n"
    with pytest.raises(CalendarError) as raised:
        bea.parse(body)
    assert raised.value.kind == "bad_payload" and "too deep" in str(raised.value)


def test_nesting_up_to_the_limit_is_read():
    levels = bea.MAX_DEPTH - 2  # VCALENDAR and VEVENT take two
    nested = [f"BEGIN:X{i}" for i in range(levels)] + [f"END:X{i}" for i in reversed(range(levels))]
    (event,) = bea.parse(ics(vevent(PCE_TITLE, "DTSTART:20300131T133000Z", *nested))).events
    assert event.kind == "PCE"


def test_parse_takes_bytes_only():
    with pytest.raises(TypeError):
        bea.parse(ics().decode("utf-8"))  # type: ignore[arg-type]
    assert bea.parse(bytearray(ics(vevent()))).events == bea.parse(ics(vevent())).events


# --- hostile input -------------------------------------------------------------------------------


def _hostile_bodies() -> list[tuple[str, bytes]]:
    room = bea.MAX_BYTES - 2_000
    return [
        ("one huge SUMMARY", ics(vevent("Personal Income and Outlays\\, " + "A" * (room - 200)))),
        ("a parameter bomb", ics(vevent(PCE_TITLE, "DTSTART" + ';A=,"' * (room // 5)))),
        ("an unclosed quote bomb", ics(vevent(PCE_TITLE, 'DTSTART;A="' + ";B=" * (room // 3)))),
        ("many folds", ics(vevent("Personal Income and Outlays" + "\r\n x" * (room // 4)))),
        ("many empty events", ics(*(["BEGIN:VEVENT", "END:VEVENT"] for _ in range(room // 26)))),
        ("many unknown components", ics(*(["BEGIN:X", "END:X"] for _ in range(room // 16)))),
        ("many lines", ics(vevent(PCE_TITLE, "DTSTART:20300131T133000Z", *(["X-A:b"] * (room // 7))))),
        (
            "NUL bytes",
            ics(vevent("Personal Income and Outlays\x00\\, May 2030"), vevent(PCE_TITLE, "DTSTART:20300131\x00T133000Z"))
            + b"\x00" * 1000,
        ),
        ("invalid UTF-8", ics(vevent(PCE_TITLE, "DTSTART:20300131T133000Z")).replace(b"December", b"Dec\xff\xfe\xc3mber")),
        ("a long line of escapes", ics(vevent("\\" * (room - 200)))),
        ("a long name", ics(["BEGIN:VEVENT", "A" * (room - 100) + ":v", "END:VEVENT"])),
    ]


@pytest.mark.parametrize(("name", "body"), _hostile_bodies())
def test_hostile_input_neither_crashes_nor_hangs(name, body):
    assert len(body) <= bea.MAX_BYTES, name
    started = time.perf_counter()
    try:
        read = bea.parse(body)
    except CalendarError as error:
        assert error.kind == "bad_payload", name
    else:
        assert isinstance(read, c.SourceRead)
        assert len(read.bad_rows) <= c.MAX_BAD_ROWS
        assert all(len(row.reason) <= 120 for row in read.bad_rows)
        assert all(len(e.title) <= c.TITLE_MAX for e in read.events)
    assert time.perf_counter() - started < 5.0, name


def test_hostile_rows_give_bad_rows_or_nothing_never_a_guessed_event():
    read = bea.parse(dict(_hostile_bodies())["NUL bytes"])
    assert read.events == ()  # the NUL title matches nothing; the NUL time is refused
    assert [row.reason for row in read.bad_rows] == ["DTSTART is not a date-time"]
