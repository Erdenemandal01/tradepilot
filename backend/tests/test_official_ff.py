"""Forex Factory's weekly export: rows read, rows ignored, rows left out, answers refused.

Every row below is written by hand in the export's shape, with made-up dates (2031) and
made-up numbers: no data downloaded from Forex Factory is kept in the repo. No test touches
the network: ``urlopen`` is replaced by a function that fails the test.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import pytest

from backend.app.news.base import BadRow, CalendarError
from backend.app.news.official import common as c
from backend.app.news.official import forexfactory as ff

NY = ZoneInfo("America/New_York")


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a test tried to reach the network")

    monkeypatch.setattr(c, "urlopen", refuse)


def ny(year: int, month: int, day: int, hour: int, minute: int) -> int:
    """UTC seconds of a New York wall time, by zoneinfo (independent of the code under test)."""
    return int(datetime(year, month, day, hour, minute, tzinfo=NY).timestamp())


def row(title: Any, date: Any, country: Any = "USD", forecast: Any = "", previous: Any = "", impact: str = "High") -> dict:
    return {"title": title, "country": country, "date": date, "impact": impact, "forecast": forecast, "previous": previous}


def body(*rows: Any) -> bytes:
    return json.dumps(list(rows)).encode("utf-8")


def filler(count: int = 1) -> list[dict]:
    """Rows of another country: readable, never events."""
    return [row("Retail Sales m/m", "2031-03-04T05:00:00-05:00", country="EUR", impact="Low")] * count


def summary(read: c.SourceRead) -> list[tuple[str, str, int, str]]:
    return [(e.kind, e.et_date, e.scheduled_at, e.title) for e in read.events]


def assert_refused(data: Any, kind: str = "bad_payload") -> CalendarError:
    with pytest.raises(CalendarError) as caught:
        ff.parse_week(data)
    error = caught.value
    assert error.kind == kind
    assert error.__cause__ is None and error.__context__ is None
    return error


# --- address and getter --------------------------------------------------------------------------


def test_the_address_is_the_weekly_json_export_over_https():
    parts = urlsplit(ff.URL)
    assert ff.URL == "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
    assert parts.scheme == "https" and parts.hostname == "nfs.faireconomy.media"
    assert not parts.query and not parts.fragment and parts.port is None
    assert ff.ACCEPT == "application/json"
    assert isinstance(ff.MAX_BYTES, int) and 64 * 1024 <= ff.MAX_BYTES <= 2 * 1024 * 1024
    assert ff.MIN_REFRESH_SECONDS >= 300  # the community-reported limit is about 2 requests per 5 minutes
    assert ff.SOURCE == "ff" and ff.SOURCE in c.SOURCES and ff.SOURCE not in c.OFFICIAL_SOURCES


def test_fetch_week_asks_the_getter_once_and_reads_its_answer():
    calls = []

    def fake_get(url: str, max_bytes: int, timeout: float, accept: str) -> bytes:
        calls.append((url, max_bytes, timeout, accept))
        return body(row("Unemployment Claims", "2031-03-06T08:30:00-05:00", forecast="201K"))

    read = ff.fetch_week(fake_get, timeout=7.5)
    assert calls == [(ff.URL, ff.MAX_BYTES, 7.5, "application/json")]
    assert summary(read) == [("CLAIMS", "2031-03-06", ny(2031, 3, 6, 8, 30), "Unemployment Claims")]


def test_fetch_week_passes_the_getters_error_on():
    def throttled(url: str, max_bytes: int, timeout: float, accept: str) -> bytes:
        raise CalendarError("HTTP 429 from nfs.faireconomy.media: too many requests", kind="throttled", retry_after=60.0)

    with pytest.raises(CalendarError) as caught:
        ff.fetch_week(throttled)
    assert caught.value.kind == "throttled" and caught.value.retry_after == 60.0


def test_fetch_week_uses_common_fetch_bytes_by_default(monkeypatch: pytest.MonkeyPatch):
    seen = []

    def fake_fetch(url: str, max_bytes: int, timeout: float = c.TIMEOUT, accept: str = "*/*") -> bytes:
        seen.append((url, max_bytes, timeout, accept))
        return body(*filler())

    monkeypatch.setattr(c, "fetch_bytes", fake_fetch)
    read = ff.fetch_week()
    assert seen == [(ff.URL, ff.MAX_BYTES, c.TIMEOUT, ff.ACCEPT)]
    assert read.events == () and read.bad_rows == ()


def test_fetch_week_refuses_an_unusable_answer_from_the_getter():
    with pytest.raises(CalendarError) as caught:
        ff.fetch_week(lambda url, max_bytes, timeout, accept: b"<html><body>Request denied</body></html>")
    assert caught.value.kind == "bad_payload"


# --- good rows -----------------------------------------------------------------------------------


def test_a_week_of_us_releases_is_read_with_kinds_dates_and_numbers():
    data = body(
        row("ISM Manufacturing PMI", "2031-03-03T10:00:00-05:00", forecast="51.2", previous="49.8", impact="Medium"),
        row("JOLTS Job Openings", "2031-03-03T10:00:00-05:00", forecast="7.10M", previous="7.25M", impact="Medium"),
        row("Unemployment Claims", "2031-03-06T08:30:00-05:00", forecast="215K", previous="209K", impact="Low"),
        row("ISM Services PMI", "2031-03-05T10:00:00-05:00", forecast="52.0", previous="", impact="Medium"),
        row("Non-Farm Employment Change", "2031-03-07T08:30:00-05:00", forecast="140K", previous="95K"),
        row("Unemployment Rate", "2031-03-07T08:30:00-05:00", forecast="4.3%", previous="4.2%"),
        row("Average Hourly Earnings m/m", "2031-03-07T08:30:00-05:00", forecast="0.3%", previous="-0.1%"),
        *filler(3),
    )
    read = ff.parse_week(data)
    assert read.source == "ff" and read.published is True and read.note is None and read.bad_rows == ()
    assert summary(read) == [
        ("ISM_MFG", "2031-03-03", ny(2031, 3, 3, 10, 0), "ISM Manufacturing PMI"),
        ("JOLTS", "2031-03-03", ny(2031, 3, 3, 10, 0), "JOLTS Job Openings"),
        ("ISM_SERV", "2031-03-05", ny(2031, 3, 5, 10, 0), "ISM Services PMI"),
        ("CLAIMS", "2031-03-06", ny(2031, 3, 6, 8, 30), "Unemployment Claims"),
        ("NFP", "2031-03-07", ny(2031, 3, 7, 8, 30), "Non-Farm Employment Change"),
        ("NFP", "2031-03-07", ny(2031, 3, 7, 8, 30), "Unemployment Rate"),
        ("NFP", "2031-03-07", ny(2031, 3, 7, 8, 30), "Average Hourly Earnings m/m"),
    ]
    assert ny(2031, 3, 7, 8, 30) == int(datetime(2031, 3, 7, 13, 30, tzinfo=timezone.utc).timestamp())
    numbers = {e.title: (e.forecast, e.previous) for e in read.events}
    assert numbers["ISM Manufacturing PMI"] == (51.2, 49.8)
    assert numbers["ISM Services PMI"] == (52.0, None)  # empty text is no number
    assert numbers["JOLTS Job Openings"] == (None, None)  # "7.10M": a unit other than % stays None
    assert numbers["Unemployment Claims"] == (None, None)
    assert numbers["Non-Farm Employment Change"] == (None, None)
    assert numbers["Unemployment Rate"] == (4.3, 4.2)
    assert numbers["Average Hourly Earnings m/m"] == (0.3, -0.1)
    for event in read.events:
        assert isinstance(event, c.SourceEvent) and event.source == "ff" and event.source_revision is None
        assert isinstance(event.scheduled_at, int) and event.kind in c.KIND_BY_KEY


def test_every_designed_title_is_read_as_its_kind():
    titles = {
        "Non-Farm Employment Change": "NFP", "Unemployment Rate": "NFP", "Average Hourly Earnings m/m": "NFP",
        "CPI m/m": "CPI", "Core CPI m/m": "CPI", "CPI y/y": "CPI", "Core CPI y/y": "CPI",
        "PPI m/m": "PPI", "Core PPI m/m": "PPI", "PPI y/y": "PPI",
        "Federal Funds Rate": "FOMC_DECISION", "FOMC Statement": "FOMC_DECISION",
        "FOMC Press Conference": "FOMC_PRESS", "FOMC Meeting Minutes": "FOMC_MINUTES",
        "Advance GDP q/q": "GDP", "Prelim GDP q/q": "GDP", "Final GDP q/q": "GDP", "GDP q/q": "GDP",
        "Advance GDP Price Index q/q": "GDP",
        "Core PCE Price Index m/m": "PCE", "PCE Price Index m/m": "PCE", "Personal Income m/m": "PCE",
        "Personal Spending m/m": "PCE",
        "Retail Sales m/m": "RETAIL", "Core Retail Sales m/m": "RETAIL",
        "Unemployment Claims": "CLAIMS", "ISM Manufacturing PMI": "ISM_MFG", "ISM Services PMI": "ISM_SERV",
        "JOLTS Job Openings": "JOLTS",
    }  # fmt: skip
    rows = [row(title, f"2031-03-{4 + i % 3:02d}T{8 + i % 6:02d}:30:00-05:00") for i, title in enumerate(titles)]
    read = ff.parse_week(body(*rows))
    assert read.bad_rows == () and read.note is None
    assert sorted((e.title, e.kind) for e in read.events) == sorted(titles.items())


def test_the_new_york_date_and_summer_time_come_from_the_moment():
    read = ff.parse_week(
        body(
            row("Non-Farm Employment Change", "2031-07-11T08:30:00-04:00"),  # summer time
            row("FOMC Meeting Minutes", "2031-07-09T18:00:00Z", impact="Medium"),  # written in UTC: 14:00 New York
            row("Unemployment Claims", "2031-11-07T01:30:00Z", impact="Low"),  # still 6 November in New York
        )
    )
    assert summary(read) == [
        ("FOMC_MINUTES", "2031-07-09", ny(2031, 7, 9, 14, 0), "FOMC Meeting Minutes"),
        ("NFP", "2031-07-11", ny(2031, 7, 11, 8, 30), "Non-Farm Employment Change"),
        ("CLAIMS", "2031-11-06", int(datetime(2031, 11, 7, 1, 30, tzinfo=timezone.utc).timestamp()), "Unemployment Claims"),
    ]
    assert read.events[1].scheduled_at == int(datetime(2031, 7, 11, 12, 30, tzinfo=timezone.utc).timestamp())


def test_the_country_is_checked_before_the_title():
    read = ff.parse_week(
        body(
            row("CPI m/m", "2031-03-12T08:30:00-04:00", country="EUR"),
            row("CPI m/m", "2031-03-12T08:30:00-04:00", country="CAD"),
            row("Federal Funds Rate", "2031-03-12T14:00:00-04:00", country="All"),
            row("Unemployment Rate", "2031-03-12T08:30:00-04:00", country="usd "),  # case and spaces do not matter
        )
    )
    assert summary(read) == [("NFP", "2031-03-12", ny(2031, 3, 12, 8, 30), "Unemployment Rate")]
    assert read.bad_rows == ()


def test_look_alike_and_unknown_titles_are_ignored_not_bad_rows():
    titles = (
        "ADP Non-Farm Employment Change", "ISM Manufacturing Prices", "FOMC Member Example Speaks",
        "Prelim UoM Consumer Sentiment", "Prelim UoM Inflation Expectations", "Final Manufacturing PMI",
        "Final Services PMI", "Chicago PMI", "Challenger Job Cuts y/y", "Construction Spending m/m",
        "FOMC Economic Projections", "Core CPI m/m (revised)", "Retail Sales m/m Ex Autos", "Fed Chair Speaks",
        "Crude Oil Inventories", "Bank Holiday", "", "   ",
    )  # fmt: skip
    rows = [row(title, "2031-03-04T08:30:00-05:00") for title in titles]
    read = ff.parse_week(body(*rows, row("Unemployment Claims", "2031-03-06T08:30:00-05:00")))
    assert [e.kind for e in read.events] == ["CLAIMS"]
    assert read.bad_rows == () and read.note is None


# --- one release, several rows -------------------------------------------------------------------


def test_the_headline_row_comes_first_in_each_release():
    read = ff.parse_week(
        body(
            row("Average Hourly Earnings m/m", "2031-03-07T08:30:00-05:00", forecast="0.2%"),
            row("Unemployment Rate", "2031-03-07T08:30:00-05:00", forecast="4.4%"),
            row("Non-Farm Employment Change", "2031-03-07T08:30:00-05:00", forecast="150K"),
            row("Core CPI y/y", "2031-03-12T08:30:00-04:00"),
            row("Core CPI m/m", "2031-03-12T08:30:00-04:00"),
            row("CPI y/y", "2031-03-12T08:30:00-04:00"),
            row("CPI m/m", "2031-03-12T08:30:00-04:00"),
            row("Personal Spending m/m", "2031-03-28T08:30:00-04:00"),
            row("PCE Price Index m/m", "2031-03-28T08:30:00-04:00"),
            row("Core PCE Price Index m/m", "2031-03-28T08:30:00-04:00"),
            row("Core Retail Sales m/m", "2031-03-14T08:30:00-04:00"),
            row("Retail Sales m/m", "2031-03-14T08:30:00-04:00"),
            row("FOMC Statement", "2031-03-19T14:00:00-04:00"),
            row("Federal Funds Rate", "2031-03-19T14:00:00-04:00", forecast="3.25%"),
            row("Advance GDP Price Index q/q", "2031-04-30T08:30:00-04:00"),
            row("Advance GDP q/q", "2031-04-30T08:30:00-04:00"),
        )
    )
    firsts: dict[tuple[str, int], str] = {}
    for event in read.events:
        firsts.setdefault((event.kind, event.scheduled_at), event.title)
    assert firsts == {
        ("NFP", ny(2031, 3, 7, 8, 30)): "Non-Farm Employment Change",
        ("CPI", ny(2031, 3, 12, 8, 30)): "CPI m/m",
        ("RETAIL", ny(2031, 3, 14, 8, 30)): "Retail Sales m/m",
        ("FOMC_DECISION", ny(2031, 3, 19, 14, 0)): "Federal Funds Rate",
        ("PCE", ny(2031, 3, 28, 8, 30)): "Core PCE Price Index m/m",
        ("GDP", ny(2031, 4, 30, 8, 30)): "Advance GDP q/q",
    }
    nfp = [e.title for e in read.events if e.kind == "NFP"]
    assert nfp == ["Non-Farm Employment Change", "Unemployment Rate", "Average Hourly Earnings m/m"]
    cpi = [e.title for e in read.events if e.kind == "CPI"]
    assert cpi == ["CPI m/m", "Core CPI m/m", "CPI y/y", "Core CPI y/y"]
    assert [e.scheduled_at for e in read.events] == sorted(e.scheduled_at for e in read.events)


def test_headline_rank():
    assert ff.headline_rank("NFP", "Non-Farm Employment Change") == 0
    assert ff.headline_rank("NFP", "non-farm  employment CHANGE") == 0  # matched as normalized
    assert ff.headline_rank("NFP", "Unemployment Rate") == 1
    assert ff.headline_rank("CPI", "CPI m/m") == 0 and ff.headline_rank("CPI", "Core CPI m/m") == 1
    assert ff.headline_rank("PCE", "Core PCE Price Index m/m") == 0
    assert ff.headline_rank("RETAIL", "Retail Sales m/m") == 0
    assert ff.headline_rank("FOMC_DECISION", "Federal Funds Rate") == 0
    for title in ("Advance GDP q/q", "Prelim GDP q/q", "Final GDP q/q", "GDP q/q"):
        assert ff.headline_rank("GDP", title) == 0, title
    assert ff.headline_rank("GDP", "Advance GDP Price Index q/q") == len(ff.HEADLINES["GDP"])
    assert ff.headline_rank("NFP", "Something else") == len(ff.HEADLINES["NFP"])
    assert ff.headline_rank("NOT_A_KIND", "CPI m/m") == 0  # a kind without an order: every row ranks the same
    assert ff.headline_rank("CPI", None) == len(ff.HEADLINES["CPI"])  # type: ignore[arg-type]
    assert set(ff.HEADLINES) == set(c.KIND_BY_KEY)
    for kind, titles in ff.HEADLINES.items():
        for title in titles:
            assert c.match_kind("ff", title) == kind, (kind, title)


def test_an_exact_repeat_is_kept_once_but_rows_of_one_release_are_all_kept():
    nfp = row("Non-Farm Employment Change", "2031-03-07T08:30:00-05:00", forecast="140K")
    read = ff.parse_week(body(nfp, nfp, row("Unemployment Rate", "2031-03-07T08:30:00-05:00")))
    assert [e.title for e in read.events] == ["Non-Farm Employment Change", "Unemployment Rate"]


# --- rows without an exact time ------------------------------------------------------------------


def test_rows_without_an_exact_time_are_left_out_and_named_in_the_note():
    read = ff.parse_week(
        body(
            row("Non-Farm Employment Change", "2031-03-07T00:00:00-05:00"),  # midnight New York: all day / tentative
            row("CPI m/m", "2031-03-12"),  # a date without a time
            row("Retail Sales m/m", "2031-03-14T08:30:00-04:00") | {"time": "Tentative"},
            row("PPI m/m", "2031-03-13T00:00:00+00:00"),  # written as midnight in its own offset
            row("Federal Funds Rate", "2031-03-19T04:00:00Z"),  # 00:00 New York summer time, written in UTC
            row("Unemployment Claims", "2031-03-06T08:30:00-05:00", impact="Low"),
        )
    )
    assert [e.kind for e in read.events] == ["CLAIMS"]
    assert read.bad_rows == ()
    assert read.note is not None
    assert read.note.startswith("5 USD row(s) without an exact time")
    for part in ("NFP 2031-03-07", "CPI 2031-03-12", "RETAIL 2031-03-14", "PPI 2031-03-12", "FOMC_DECISION 2031-03-19"):
        assert part in read.note, part


def test_a_time_field_with_a_clock_time_is_not_read_as_inexact():
    read = ff.parse_week(body(row("CPI m/m", "2031-03-12T08:30:00-04:00") | {"time": "8:30am"}))
    assert [e.kind for e in read.events] == ["CPI"]


def test_the_note_names_at_most_a_few_rows():
    rows = [row("Unemployment Claims", f"2031-03-{day:02d}T00:00:00-05:00") for day in range(1, 10)]
    read = ff.parse_week(body(*rows))
    assert read.events == () and read.note is not None
    assert read.note.startswith("9 USD row(s)") and read.note.endswith(", ...")
    assert read.note.count("CLAIMS") == ff.NOTE_ITEMS_MAX


def test_an_impossible_date_without_a_time_is_a_bad_row():
    read = ff.parse_week(body(row("CPI m/m", "2031-02-30"), row("CPI m/m", "1999-03-12"), *filler()))
    assert read.events == () and read.note is None
    assert read.bad_rows == (BadRow(1, "CPI: no such date"), BadRow(2, "CPI: no such date"))


# --- bad rows ------------------------------------------------------------------------------------


def test_rows_that_cannot_be_read_are_bad_rows_and_the_rest_is_kept():
    secret_looking = "<script>alert(1)</script> 2031"
    read = ff.parse_week(
        body(
            "not an object",
            row("CPI m/m", "2031-03-12T08:30:00", country="USD"),  # no offset: never guessed
            row("CPI m/m", "next Wednesday"),
            row("CPI m/m", 1962000000),
            row("CPI m/m", None),
            row("CPI m/m", ""),
            row("CPI m/m", "1999-03-12T08:30:00-05:00"),
            row("CPI m/m", "2101-03-12T08:30:00-05:00"),
            row(42, "2031-03-12T08:30:00-04:00"),
            row("CPI m/m", "2031-03-12T08:30:00-04:00", country=None),
            {"title": "CPI m/m", "date": "2031-03-12T08:30:00-04:00"},
            row("CPI m/m", secret_looking),
            row("CPI m/m", "2031-03-12T08:30:00-04:00" + " " * 10 + "x" * 40),
            row("CPI m/m", "2031-03-12T08:30:00-04:00", forecast="0.4%", previous="0.2%"),
        )
    )
    assert summary(read) == [("CPI", "2031-03-12", ny(2031, 3, 12, 8, 30), "CPI m/m")]
    assert (read.events[0].forecast, read.events[0].previous) == (0.4, 0.2)
    lines = [bad.line for bad in read.bad_rows]
    assert lines == list(range(1, 14))
    reasons = dict((bad.line, bad.reason) for bad in read.bad_rows)
    assert reasons[1] == "an entry that is not an object"
    assert reasons[2] == "CPI: date: time without Z or an offset"
    assert reasons[3] == "CPI: date: not an ISO 8601 time"
    assert reasons[4] == reasons[5] == reasons[6] == "CPI: no date"
    assert reasons[7] == reasons[8] == "CPI: year out of range"
    assert reasons[9] == "a USD row without a title"
    assert reasons[10] == reasons[11] == "no country"
    assert reasons[13] == "CPI: date too long"
    for bad in read.bad_rows:
        assert "<" not in bad.reason and "alert" not in bad.reason and len(bad.reason) <= 120


def test_bad_rows_of_other_countries_or_unknown_titles_are_not_inspected():
    read = ff.parse_week(
        body(
            row("CPI m/m", "garbage", country="EUR"),
            row("Chicago PMI", "garbage"),
            row("Chicago PMI", None, forecast=[1, 2]),
            row("Unemployment Claims", "2031-03-06T08:30:00-05:00"),
        )
    )
    assert read.bad_rows == () and [e.kind for e in read.events] == ["CLAIMS"]


def test_bad_rows_are_capped():
    rows = [row("CPI m/m", "bad") for _ in range(c.MAX_BAD_ROWS + 25)]
    read = ff.parse_week(body(*rows, row("PPI m/m", "2031-03-13T08:30:00-04:00")))
    assert len(read.bad_rows) == c.MAX_BAD_ROWS
    assert [e.kind for e in read.events] == ["PPI"]


def test_forecast_and_previous_are_plain_numbers_or_none():
    cases = [
        ("0.3%", 0.3), ("-0.1%", -0.1), ("51.2", 51.2), ("1,234", 1234.0), (" 4.4% ", 4.4), (2.5, 2.5), (3, 3.0),
        ("140K", None), ("7.10M", None), ("-22B", None), ("", None), (None, None), (True, None), ([1], None),
        ({"v": 1}, None), ("<0.1%", None), ("9" * 200, None), ("1e999", None),
    ]  # fmt: skip
    for value, expected in cases:
        read = ff.parse_week(body(row("CPI m/m", "2031-03-12T08:30:00-04:00", forecast=value, previous=value)))
        assert (read.events[0].forecast, read.events[0].previous) == (expected, expected), value


# --- whole answers refused -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"   ",
        b"not json",
        b"<!DOCTYPE html><html><body>Rate limited</body></html>",
        b'<!DOCTYPE x [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;">]><x>&b;</x>',
        b"{}",
        b'{"events": []}',
        b"null",
        b'"a string"',
        b"42",
        b"[]",
        b"[1, 2, 3]",
        b'[{"title": "CPI m/m"}]',
        b"[\x00]",
        b'[{"title": "CPI m/m\x00", "country": "USD", "date": "2031-03-12T08:30:00-04:00"}]',
        b"\xff\xfe[\x00]\x00",
        b'[{"title": "\xc3\x28"}]',
        b'[{"country": "USD"}',
    ],
)
def test_an_unusable_body_is_refused_as_bad_payload(data: bytes):
    text = str(assert_refused(data))
    assert "Rate limited" not in text and "CPI" not in text and "ENTITY" not in text


def test_a_body_that_is_not_bytes_is_refused():
    assert_refused("[]")
    assert_refused(None)
    assert_refused([row("CPI m/m", "2031-03-12T08:30:00-04:00")])


def test_a_bom_is_allowed():
    read = ff.parse_week(b"\xef\xbb\xbf" + body(row("CPI m/m", "2031-03-12T08:30:00-04:00")))
    assert [e.kind for e in read.events] == ["CPI"]


def test_a_list_with_no_us_rows_is_a_valid_empty_answer():
    read = ff.parse_week(body(*filler(4)))
    assert read.events == () and read.bad_rows == () and read.published is True and read.note is None


def test_the_size_cap_is_enforced_by_the_parser_too():
    payload = body(row("CPI m/m", "2031-03-12T08:30:00-04:00"))
    exact = payload + b" " * (ff.MAX_BYTES - len(payload))
    assert len(exact) == ff.MAX_BYTES
    assert [e.kind for e in ff.parse_week(exact).events] == ["CPI"]
    assert_refused(exact + b" ", kind="too_large")


# --- hostile input -------------------------------------------------------------------------------


def test_deep_nesting_is_refused_without_crashing():
    started = time.perf_counter()
    assert_refused(b"[" * 200_000 + b"]" * 200_000)
    assert_refused(b'[{"a":' * 50_000 + b"1" + b"}]" * 50_000)
    assert time.perf_counter() - started < 5


def test_nesting_inside_a_row_is_only_a_bad_row():
    nested = json.loads("[" * 200 + "]" * 200)
    read = ff.parse_week(
        body(
            row(nested, "2031-03-12T08:30:00-04:00"),
            row("CPI m/m", nested),
            row("CPI m/m", "2031-03-12T08:30:00-04:00", forecast=nested, previous={"a": nested}),
        )
    )
    assert [e.kind for e in read.events] == ["CPI"]
    assert read.events[0].forecast is None and read.events[0].previous is None
    assert [bad.reason for bad in read.bad_rows] == ["a USD row without a title", "CPI: no date"]


def test_huge_strings_and_numbers_do_not_crash_or_hang():
    huge = "x" * 200_000
    data = (
        b'[{"title": "' + huge.encode() + b'", "country": "USD", "date": "2031-03-12T08:30:00-04:00"},'
        b'{"title": "CPI m/m", "country": "USD", "date": "2031-03-12T08:30:00-04:00",'
        b' "forecast": ' + b"9" * 5000 + b', "previous": "' + b"1" * 50_000 + b'"},'
        b'{"title": "PPI m/m", "country": "USD", "date": "2031-03-13T08:30:00-04:00",'
        b' "forecast": NaN, "previous": Infinity},'
        b'{"title": "Retail Sales m/m", "country": "USD", "date": "' + b"2" * 50_000 + b'"},'
        b'{"title": "CPI m/m\\u0000", "country": "USD", "date": "2031-03-12T08:30:00-04:00"},'
        b'{"title": "Core CPI m/m", "country": "' + b"U" * 50_000 + b'", "date": "2031-03-12T08:30:00-04:00"}]'
    )
    assert len(data) < ff.MAX_BYTES
    started = time.perf_counter()
    read = ff.parse_week(data)
    assert time.perf_counter() - started < 2
    assert [(e.kind, e.forecast, e.previous) for e in read.events] == [("CPI", None, None), ("PPI", None, None)]
    assert [(bad.line, bad.reason) for bad in read.bad_rows] == [(4, "RETAIL: date too long"), (6, "no country")]


def test_many_tiny_rows_within_the_cap_are_read_quickly():
    rows = b",".join([b"{}"] * 150_000)
    started = time.perf_counter()
    read = ff.parse_week(b"[" + rows + b',{"title":"CPI m/m","country":"USD","date":"2031-03-12T08:30:00-04:00"}]')
    assert time.perf_counter() - started < 5
    assert [e.kind for e in read.events] == ["CPI"]
    assert len(read.bad_rows) == c.MAX_BAD_ROWS  # {} has no country


def test_a_title_is_cut_to_the_designed_length():
    # a matched title is short by nature; the cut only guards the dataclass
    read = ff.parse_week(body(row("  Non-Farm Employment   Change ", "2031-03-07T08:30:00-05:00")))
    assert [e.title for e in read.events] == ["Non-Farm Employment Change"]
    assert all(len(e.title) <= c.TITLE_MAX for e in read.events)
