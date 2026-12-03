"""The Federal Reserve Board calendar parser (``news/official/fedboard.py``).

No test touches the network: ``read`` gets a fake getter. The fixture
(``fixtures/official/fed_calendar.json``) and every body below are written by hand
in the Board's format, with made-up dates; times are checked against ``zoneinfo``.
"""

from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import pytest

from backend.app.news.base import BadRow, CalendarError
from backend.app.news.official import common as c
from backend.app.news.official import fedboard as fb

NY = ZoneInfo("America/New_York")
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "official" / "fed_calendar.json"
BOM = b"\xef\xbb\xbf"
SLOW = 2.0  # seconds: hostile input must be read well within this


def ny(year: int, month: int, day: int, hour: int, minute: int) -> int:
    return int(datetime(year, month, day, hour, minute, tzinfo=NY).timestamp())


def entry(title: str = "FOMC Meeting", month: str = "2031-12", days: object = "10", clock: object = "2:00 p.m.",
          kind: object = "FOMC", **extra: object) -> dict:
    item = {"title": title, "type": kind, "month": month, "days": days, "time": clock}
    item.update(extra)
    return item  # fmt: skip


def body(*entries: object, bom: bool = True, announcement: tuple = ()) -> bytes:
    text = json.dumps({"events": list(entries), "announcement": list(announcement)})
    return (BOM if bom else b"") + text.encode("utf-8")


def kinds_at(read: c.SourceRead) -> list[tuple[str, str, int]]:
    return [(e.kind, e.et_date, e.scheduled_at) for e in read.events]


# --- the address and the getter ------------------------------------------------------------------


def test_url_is_the_boards_calendar_json_over_https():
    parts = urlsplit(fb.URL)
    assert fb.URL == "https://www.federalreserve.gov/json/calendar.json"
    assert parts.scheme == "https" and parts.hostname == "www.federalreserve.gov"
    assert not parts.query and not parts.fragment and parts.port is None
    assert fb.SOURCE == "fed" and fb.SOURCE in c.OFFICIAL_SOURCES
    assert fb.ACCEPT == "application/json"
    assert 1_000_000 <= fb.MAX_BYTES <= 16 * 1024 * 1024


def test_read_asks_the_getter_for_the_url_with_the_cap_and_parses_the_answer():
    calls = []

    def fake_get(url: str, max_bytes: int, timeout: float, accept: str) -> bytes:
        calls.append((url, max_bytes, timeout, accept))
        return FIXTURE.read_bytes()

    read = fb.read(fake_get)
    assert calls == [(fb.URL, fb.MAX_BYTES, c.TIMEOUT, fb.ACCEPT)]
    assert read == fb.parse(FIXTURE.read_bytes())
    fb.read(fake_get, timeout=3.0)
    assert calls[-1][2] == 3.0


def test_read_lets_the_getters_error_through():
    def failing_get(url: str, max_bytes: int, timeout: float, accept: str) -> bytes:
        raise CalendarError("www.federalreserve.gov cannot be reached (timeout)", kind="timeout")

    with pytest.raises(CalendarError) as caught:
        fb.read(failing_get)
    assert caught.value.kind == "timeout"


# --- the fixture: good rows, ignored rows, a bad row, a strategy meeting -------------------------


def test_fixture_gives_the_fomc_events_in_order_with_new_york_times():
    read = fb.parse(FIXTURE.read_bytes())
    assert read.source == "fed" and read.published is True
    assert kinds_at(read) == [
        ("FOMC_DECISION", "2031-03-19", ny(2031, 3, 19, 14, 0)),  # summer time: 18:00 UTC
        ("FOMC_PRESS", "2031-03-19", ny(2031, 3, 19, 14, 30)),
        ("FOMC_MINUTES", "2031-04-09", ny(2031, 4, 9, 14, 0)),
        ("FOMC_DECISION", "2031-12-10", ny(2031, 12, 10, 14, 0)),  # winter time: 19:00 UTC
        ("FOMC_PRESS", "2031-12-10", ny(2031, 12, 10, 14, 30)),
    ]
    assert read.events[0].scheduled_at % 86400 == 18 * 3600
    assert read.events[3].scheduled_at % 86400 == 19 * 3600
    assert read.events[4].scheduled_at % 86400 == 19 * 3600 + 1800
    assert [e.title for e in read.events] == [
        "FOMC Meeting", "FOMC Press Conference", "FOMC Minutes", "FOMC meeting", "FOMC Press Conference",
    ]  # fmt: skip
    assert all(e.source == "fed" for e in read.events)
    assert all(e.forecast is None and e.previous is None and e.source_revision is None for e in read.events)
    assert read.bad_rows == (BadRow(9, "no time"),)  # the minutes without a time: never a guessed 2:00 p.m.
    assert read.note is not None and "strategy meeting" in read.note and "2031-10-29" in read.note


def test_the_fixture_has_a_bom_and_no_real_dates():
    raw = FIXTURE.read_bytes()
    assert raw.startswith(BOM)
    months = {item.get("month") for item in json.loads(raw.decode("utf-8-sig"))["events"]}
    assert months <= {"2031-03", "2031-04", "2031-05", "2031-06", "2031-07", "2031-10", "2031-12", "", None}


# --- good rows ------------------------------------------------------------------------------------


def test_body_with_or_without_a_bom_reads_the_same():
    item = entry()
    assert fb.parse(body(item, bom=True)) == fb.parse(body(item, bom=False))


def test_decision_and_press_conference_match_zoneinfo_across_the_year():
    for month, day in ((1, 28), (3, 8), (3, 18), (6, 17), (10, 28), (11, 4), (12, 9)):
        read = fb.parse(body(
            entry("FOMC Meeting", f"2030-{month:02d}", str(day), "2:00 p.m."),
            entry("FOMC Press Conference", f"2030-{month:02d}", str(day), "2:30 p.m."),
            entry("FOMC Minutes", f"2030-{month:02d}", str(day), "2:00 p.m."),
        ))  # fmt: skip
        date = f"2030-{month:02d}-{day:02d}"
        assert kinds_at(read) == [
            ("FOMC_DECISION", date, ny(2030, month, day, 14, 0)),
            ("FOMC_MINUTES", date, ny(2030, month, day, 14, 0)),
            ("FOMC_PRESS", date, ny(2030, month, day, 14, 30)),
        ]


def test_titles_are_stripped_matched_without_case_and_unescaped():
    read = fb.parse(body(
        entry(" FOMC Minutes ", days="1"),
        entry("fomc MEETING", days="2"),
        entry("FOMC&nbsp;Press&#32;Conference", days="3", clock="2:30 p.m."),
        entry("FOMC Statement", days="4"),
    ))  # fmt: skip
    assert [(e.kind, e.title) for e in read.events] == [
        ("FOMC_MINUTES", "FOMC Minutes"),
        ("FOMC_DECISION", "fomc MEETING"),
        ("FOMC_PRESS", "FOMC Press Conference"),
        ("FOMC_DECISION", "FOMC Statement"),
    ]


def test_type_is_fomc_stripped_and_without_case():
    read = fb.parse(body(entry(kind=" fomc "), entry(kind="Fomc", days="11")))
    assert [e.et_date for e in read.events] == ["2031-12-10", "2031-12-11"]
    assert fb.is_fomc_type("FOMC") and fb.is_fomc_type(" FOMC\t")
    assert not any(fb.is_fomc_type(v) for v in ("FOMC2", "events", "Board", "", None, 1, ["FOMC"], "FOMC" * 20))


def test_clock_shapes_with_a_meridiem_are_read():
    for clock, hour, minute in (("2:00 p.m.", 14, 0), ("2:30 pm", 14, 30), ("2:30PM", 14, 30), ("11:00 a.m.", 11, 0),
                                ("12:00 p.m.", 12, 0), ("2 p.m.", 14, 0)):
        read = fb.parse(body(entry(clock=clock)))
        assert kinds_at(read) == [("FOMC_DECISION", "2031-12-10", ny(2031, 12, 10, hour, minute))], clock


def test_day_shapes_that_name_one_day_are_read():
    for days in ("9", "09", " 9 ", 9):
        read = fb.parse(body(entry(month="2031-12", days=days)))
        assert [e.et_date for e in read.events] == ["2031-12-09"], days


def test_the_same_entry_twice_is_kept_once_and_events_are_sorted():
    read = fb.parse(body(
        entry("FOMC Minutes", "2031-12", "30"),
        entry("FOMC Meeting", "2031-12", "10"),
        entry("FOMC Meeting", "2031-12", "10"),
        entry("FOMC Press Conference", "2031-12", "10", "2:30 p.m."),
        entry("FOMC Meeting", "2031-01", "29"),
    ))  # fmt: skip
    assert [(e.kind, e.et_date) for e in read.events] == [
        ("FOMC_DECISION", "2031-01-29"),
        ("FOMC_DECISION", "2031-12-10"),
        ("FOMC_PRESS", "2031-12-10"),
        ("FOMC_MINUTES", "2031-12-30"),
    ]
    assert read.bad_rows == ()


# --- ignored rows ---------------------------------------------------------------------------------


def test_other_types_are_ignored_even_with_fomc_titles():
    read = fb.parse(body(
        entry("FOMC Minutes", "", "3", kind="events"),
        entry("FOMC Minutes", "2031-05", "20", kind="Board"),
        entry("FOMC Meeting", "2031-05", "21", kind="Speeches"),
        entry("FOMC Meeting", "2031-05", "22", kind=None),
        {"title": "FOMC Meeting", "month": "2031-05", "days": "23", "time": "2:00 p.m."},
        entry("Weekly release", "2031-05", "1, 8, 15, 22, 29", "4:30 p.m.", kind="Stat"),
        entry("Speech - Governor", "2031-05", "6", "", kind="Speeches"),
        entry("FOMC Meeting"),
    ))  # fmt: skip
    assert kinds_at(read) == [("FOMC_DECISION", "2031-12-10", ny(2031, 12, 10, 14, 0))]
    assert read.bad_rows == ()


def test_look_alike_titles_are_ignored_not_bad_rows():
    look_alikes = (
        "FOMC Meeting Minutes", "FOMC Member Speaks", "Joint FOMC Meeting", "FOMC Meeting (unscheduled)",
        "FOMC Press Conference Transcript", "Speech - FOMC", "FOMC", "Meeting", "FOMC Minutes released",
        "FOMC Economic Projections", "Monetary Policy Report", "Beige Book", "FOMC Strategy Meeting",
        "FOMC\u0000Meeting", "FOMC Meeting" + "x" * 2000,
    )  # fmt: skip
    read = fb.parse(body(*(entry(t, clock="") for t in look_alikes), entry("FOMC Meeting")))
    assert [e.kind for e in read.events] == ["FOMC_DECISION"]
    assert read.bad_rows == ()


def test_an_empty_object_is_ignored():
    read = fb.parse(body({}, entry()))
    assert len(read.events) == 1 and read.bad_rows == ()


def test_announcements_are_not_read():
    notice = {"title": "&lt;p&gt;FOMC Meeting moved (made-up)&lt;/p&gt;", "month": "2031-12", "day": "10",
              "type": "FOMC"}
    read = fb.parse(body(entry(), announcement=(notice, {}, "x", None)))
    assert kinds_at(read) == [("FOMC_DECISION", "2031-12-10", ny(2031, 12, 10, 14, 0))]


# --- bad rows -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("clock", "reason"),
    [
        ("", "no time"),
        ("   ", "no time"),
        (None, "no time"),
        (14, "no time"),
        ("TBA", "time is not a clock time with a.m. or p.m."),
        ("2:00", "time is not a clock time with a.m. or p.m."),  # would be 02:00: never read without p.m.
        ("14:00", "time is not a clock time with a.m. or p.m."),
        ("2:00 p.m. ET", "time is not a clock time with a.m. or p.m."),
        ("noon", "time is not a clock time with a.m. or p.m."),
        ("13:00 p.m.", "time is not a clock time with a.m. or p.m."),
        ("2:60 p.m.", "time is not a clock time with a.m. or p.m."),
        ("2:00 p.m." + " " * 30, "time is not a clock time with a.m. or p.m."),
        ("２:00 p.m.", "time is not a clock time with a.m. or p.m."),
    ],
)
def test_a_missing_or_unreadable_time_is_a_bad_row_never_a_guess(clock, reason):
    read = fb.parse(body(entry(), entry("FOMC Press Conference", clock=clock)))
    assert [e.kind for e in read.events] == ["FOMC_DECISION"]
    assert read.bad_rows == (BadRow(2, reason),)


@pytest.mark.parametrize(
    ("days", "reason"),
    [
        ("8, 9", "days lists several days for one FOMC entry"),
        ("9,", "days lists several days for one FOMC entry"),
        ("8-9", "days is not a day of the month"),
        ("", "days is not a day of the month"),
        ("100", "days is not a day of the month"),
        ("nine", "days is not a day of the month"),
        ("٩", "days is not a day of the month"),
        (None, "days is not a day of the month"),
        (True, "days is not a day of the month"),
        (9.0, "days is not a day of the month"),
        (["9"], "days is not a day of the month"),
        ("0", "date: day out of range"),
        ("32", "date: day out of range"),
        (-1, "date: day out of range"),
        (10**30, "date: day out of range"),
    ],
)
def test_a_day_that_is_not_one_day_of_the_month_is_a_bad_row(days, reason):
    read = fb.parse(body(entry(days=days)))
    assert read.events == ()
    assert read.bad_rows == (BadRow(1, reason),)


@pytest.mark.parametrize(
    ("month", "days", "reason"),
    [
        ("", "9", "month is not YYYY-MM"),
        (None, "9", "month is not YYYY-MM"),
        ("2031/12", "9", "month is not YYYY-MM"),
        ("12-2031", "9", "month is not YYYY-MM"),
        ("2031-12-09", "9", "month is not YYYY-MM"),
        ("2031-1", "9", "month is not YYYY-MM"),
        (203112, "9", "month is not YYYY-MM"),
        ("2031-13", "9", "date: month out of range"),
        ("2031-00", "9", "date: month out of range"),
        ("2031-02", "30", "date: no such date"),
        ("2006-12", "13", "date: year out of range"),
        ("2101-01", "27", "date: year out of range"),
    ],
)
def test_an_unreadable_month_or_date_is_a_bad_row(month, days, reason):
    read = fb.parse(body(entry(month=month, days=days)))
    assert read.events == () and read.bad_rows == (BadRow(1, reason),)


def test_an_fomc_entry_without_a_text_title_is_a_bad_row():
    read = fb.parse(body(entry(title=None), entry(title=5), entry()))  # type: ignore[arg-type]
    assert read.bad_rows == (BadRow(1, "an FOMC entry without a title"), BadRow(2, "an FOMC entry without a title"))
    assert len(read.events) == 1


def test_an_entry_that_is_not_an_object_is_a_bad_row():
    read = fb.parse(body("FOMC Meeting", None, 7, ["FOMC"], entry()))
    assert read.bad_rows == tuple(BadRow(n, "an entry that is not an object") for n in (1, 2, 3, 4))
    assert len(read.events) == 1


def test_bad_rows_are_capped_and_the_rest_counted_in_the_note():
    many = [entry("FOMC Minutes", clock="") for _ in range(c.MAX_BAD_ROWS + 7)]
    read = fb.parse(body(*many, entry()))
    assert len(read.bad_rows) == c.MAX_BAD_ROWS
    assert read.bad_rows[-1] == BadRow(c.MAX_BAD_ROWS, "no time")
    assert read.note == "7 more unreadable FOMC entries not listed"
    assert len(read.events) == 1


def test_bad_row_reasons_never_repeat_the_servers_text():
    marker = "<script>alert('x')</script>"
    read = fb.parse(body(
        entry(clock=marker), entry(days=marker), entry(month=marker), entry(title="FOMC Minutes", days="1, " + marker),
    ))  # fmt: skip
    assert len(read.bad_rows) == 4
    assert all("script" not in row.reason and "alert" not in row.reason for row in read.bad_rows)


# --- strategy meetings ----------------------------------------------------------------------------

STRATEGY = (
    "&lt;p&gt;Two-day meeting, October 28 - 29&lt;/p&gt;&#10;&#10;"
    "&lt;p&gt;Monetary Policy Strategy Meeting&lt;/p&gt;"
)


def test_a_strategy_meeting_gives_no_decision_but_keeps_its_press_conference_and_minutes():
    read = fb.parse(body(
        entry("FOMC Meeting", "2031-10", "29", "2:00 p.m.", description=STRATEGY),
        entry("FOMC Press Conference", "2031-10", "29", "2:30 p.m."),
        entry("FOMC Minutes", "2031-11", "19", "2:00 p.m.", description="&lt;p&gt;Meeting of October 28-29&lt;/p&gt;"),
    ))  # fmt: skip
    assert kinds_at(read) == [
        ("FOMC_PRESS", "2031-10-29", ny(2031, 10, 29, 14, 30)),
        ("FOMC_MINUTES", "2031-11-19", ny(2031, 11, 19, 14, 0)),
    ]
    assert read.bad_rows == ()
    assert read.note == "FOMC strategy meeting without a policy decision, no decision window: 2031-10-29"


def test_a_strategy_meeting_without_a_time_is_left_out_not_a_bad_row():
    read = fb.parse(body(entry(month="2031-10", days="29", clock="", description=STRATEGY), entry()))
    assert [e.et_date for e in read.events] == ["2031-12-10"]
    assert read.bad_rows == ()
    assert read.note is not None and "2031-10-29" in read.note


def test_a_strategy_meeting_with_an_unreadable_date_is_noted_with_a_question_mark():
    read = fb.parse(body(entry(month="soon", days="x", description=STRATEGY), entry()))
    assert read.bad_rows == () and read.note is not None and read.note.endswith(": ?")


@pytest.mark.parametrize(
    "description",
    [
        STRATEGY,
        "Monetary Policy Strategy Meeting",
        "&lt;p&gt;&lt;span&gt;Strategy &lt;/span&gt;meeting&lt;/p&gt;",
        "&lt;p&gt;FOMC strategy-review meeting&lt;/p&gt;",
        "&lt;p&gt;Two-day meeting. No policy decision.&lt;/p&gt;&lt;p&gt;Press Conference&lt;/p&gt;",
        "&lt;p&gt;No monetary policy statement will be released&lt;/p&gt;",
        "&lt;p&gt;Held without a policy decision&lt;/p&gt;",
        "&lt;p&gt;No statement&lt;/p&gt;",
        "&lt;p&gt;Monetary Policy Strategy Meeting&lt;/p&gt;&lt;p&gt;No press conference&lt;/p&gt;",
        "&amp;lt;p&amp;gt;Strategy meeting&amp;lt;/p&amp;gt;",
    ],
)
def test_descriptions_that_say_no_decision_drop_the_decision(description):
    assert fb.is_strategy_meeting("FOMC Meeting", description)
    read = fb.parse(body(entry(description=description), entry("FOMC Minutes", days="30")))
    assert [e.kind for e in read.events] == ["FOMC_MINUTES"]


@pytest.mark.parametrize(
    "description",
    [
        None,
        "",
        42,
        "&lt;p&gt;Two-day meeting, December 9 - 10&lt;/p&gt;&#10;&#10;&lt;p&gt;Press Conference&lt;/p&gt;",
        "&lt;p&gt;Statement on Longer-Run Goals and Monetary Policy Strategy&lt;/p&gt;",
        # a press conference is listed: its own window covers the afternoon
        "&lt;p&gt;Monetary Policy Strategy Meeting&lt;/p&gt;&lt;p&gt;Press Conference&lt;/p&gt;",
        "&lt;p&gt;Review of Monetary Policy Strategy, Tools, and Communications&lt;/p&gt;",
        "&lt;p&gt;No statement on longer-run goals this time&lt;/p&gt;",
        "&lt;p&gt;Framework review discussion&lt;/p&gt;",
        "&lt;p&gt;Economic outlook and strategy&lt;/p&gt;",
        "&lt;p&gt;Announcement of the decision&lt;/p&gt;",
    ],
)
def test_ordinary_meeting_descriptions_keep_the_decision(description):
    assert not fb.is_strategy_meeting("FOMC Meeting", description)
    read = fb.parse(body(entry(description=description)))
    assert kinds_at(read) == [("FOMC_DECISION", "2031-12-10", ny(2031, 12, 10, 14, 0))]
    assert read.note is None


def test_description_text_drops_tags_and_undoes_both_layers_of_escaping():
    raw = "&lt;p style=&quot;x&quot;&gt;Two-day&amp;nbsp;meeting,&lt;br /&gt;&#10;Press &amp;amp; Conference&lt;/p&gt;"
    assert fb.description_text(raw) == "two-day meeting, press & conference"
    assert fb.description_text(None) == "" and fb.description_text(7) == ""
    assert fb.description_text("<p>unclosed <b tag strategy meeting") == "unclosed"


# --- hostile input ---------------------------------------------------------------------------------


def test_entity_and_doctype_tricks_in_a_description_are_not_expanded():
    trick = "&lt;!DOCTYPE d [&lt;!ENTITY s &quot;strategy meeting&quot;&gt;]&gt;&lt;p&gt;&amp;s;&lt;/p&gt;"
    assert not fb.is_strategy_meeting("FOMC Meeting", trick)
    read = fb.parse(body(entry(description=trick)))
    assert [e.kind for e in read.events] == ["FOMC_DECISION"]


def test_huge_strings_are_read_quickly():
    huge = 3 * 1024 * 1024
    for item in (
        entry(description="<" * huge),
        entry(description="&lt;" * (huge // 4)),
        entry(description="&lt;p " + "a" * huge),
        entry(description=" " * huge + "Monetary Policy Strategy Meeting"),  # past the scan limit: decision kept
    ):
        started = time.perf_counter()
        read = fb.parse(body(item))
        assert time.perf_counter() - started < SLOW
        assert [e.kind for e in read.events] == ["FOMC_DECISION"]
    started = time.perf_counter()
    quarter = huge // 4
    read = fb.parse(body(
        entry("FOMC Meeting " * (quarter // 13)), entry(days="1, " * (quarter // 3)), entry(clock="9" * quarter),
    ))  # fmt: skip
    assert time.perf_counter() - started < SLOW
    assert read.events == () and len(read.bad_rows) == 2


def test_deep_nesting_is_a_bad_payload_not_a_crash():
    deep_title = b'{"events": [{"title": ' + b'{"a":' * 100_000 + b"1" + b"}" * 100_000 + b"}]}"
    for raw in (b"[" * 200_000, b'{"events": [' + b"[" * 200_000, deep_title):
        started = time.perf_counter()
        try:
            read = fb.parse(raw)
        except CalendarError as error:
            assert error.kind == "bad_payload"
        else:  # nesting the parser could read: an entry without type is ignored, so no FOMC entry at all
            pytest.fail(f"read {read!r}")
        assert time.perf_counter() - started < SLOW


def test_nul_bytes_and_control_characters_do_not_crash():
    read = fb.parse(body(entry("FOMC\u0000Meeting"), entry(clock="2:00\u0000p.m."), entry(days="1\u0000"), entry()))
    assert [e.et_date for e in read.events] == ["2031-12-10"]
    assert [row.line for row in read.bad_rows] == [2, 3]
    raw_control = (
        BOM + b'{"events": [{"title": "FOMC Meeting\t\n", "type": "FOMC", "month": "2031-12", "days": "10",'
        b' "time": "2:00 p.m.", "description": "\x00\x01<p>\x00</p>"},'
        b' {"title": "FOMC Minutes\x00", "type": "FOMC", "month": "2031-12", "days": "30", "time": "2:00 p.m."}]}'
    )  # raw control characters inside strings are read; a title with a NUL matches no kind
    read = fb.parse(raw_control)
    assert [e.kind for e in read.events] == ["FOMC_DECISION"] and read.bad_rows == ()
    with pytest.raises(CalendarError) as caught:
        fb.parse(b'{"events": [\x00]}')
    assert caught.value.kind == "bad_payload"


def test_a_broken_utf8_byte_spoils_only_its_own_field():
    good = body(entry("Speech - Governor", kind="Speeches"), entry())
    broken = good.replace(b"Governor", b"Gover\xffnor")
    assert fb.parse(broken) == fb.parse(good)
    spoiled = good.replace(b'"2:00 p.m."', b'"2:00 p.\xff."')
    read = fb.parse(spoiled)
    assert read.events == () and read.bad_rows == (BadRow(2, "time is not a clock time with a.m. or p.m."),)


def test_many_entries_are_read_quickly():
    items = [entry("Speech - Governor", kind="Speeches", days=str(n % 28 + 1)) for n in range(20_000)]
    items += [entry("FOMC Minutes", days="7", clock="") for _ in range(5_000)] + [entry()]
    raw = body(*items)
    assert len(raw) < fb.MAX_BYTES
    started = time.perf_counter()
    read = fb.parse(raw)
    assert time.perf_counter() - started < SLOW
    assert len(read.events) == 1 and len(read.bad_rows) == c.MAX_BAD_ROWS
    assert read.note == f"{5_000 - c.MAX_BAD_ROWS} more unreadable FOMC entries not listed"


# --- wrong or empty bodies -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        BOM,
        b"   ",
        b"not json",
        b"<!DOCTYPE html><html><body>Maintenance</body></html>",
        b"\xff\xfe{\x00}\x00",
        b"null",
        b"[]",
        b'"events"',
        b"{}",
        b'{"events": {}}',
        b'{"events": null}',
        b'{"announcement": []}',
        b'{"events": []}',
        b'{"events": [{}, {"title": "FOMC Meeting", "month": "2031-12", "days": "10", "time": "2:00 p.m."}]}',
        body(entry(kind="Speeches"), entry(kind="events")),
        body("x", 1, None),
        b'{"events": [1e999999]}',
        b'{"events": [{"days": ' + b"9" * 5000 + b"}]}",
    ],
)
def test_a_body_that_is_not_the_calendar_or_has_no_fomc_entry_is_a_bad_payload(raw):
    with pytest.raises(CalendarError) as caught:
        fb.parse(raw)
    assert caught.value.kind == "bad_payload"
    assert caught.value.__context__ is None and caught.value.__cause__ is None
    assert "Maintenance" not in str(caught.value) and "FOMC Meeting" not in str(caught.value)


def test_a_calendar_whose_fomc_entries_are_all_bad_is_read_with_bad_rows():
    read = fb.parse(body(entry(clock=""), entry(days="8, 9")))
    assert read.events == ()
    assert [row.line for row in read.bad_rows] == [1, 2]


def test_a_body_over_the_cap_is_refused_and_non_bytes_are_a_programming_error():
    with pytest.raises(CalendarError) as caught:
        fb.parse(b" " * (fb.MAX_BYTES + 1))
    assert caught.value.kind == "too_large"
    exactly = body(entry())
    assert fb.parse(exactly + b" " * (fb.MAX_BYTES - len(exactly))).events
    assert fb.parse(bytearray(exactly)) == fb.parse(memoryview(exactly)) == fb.parse(exactly)
    with pytest.raises(TypeError):
        fb.parse(exactly.decode("utf-8"))  # type: ignore[arg-type]
