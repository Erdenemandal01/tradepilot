"""The official calendar's shared pieces: kinds, title matching, New York time, clock text, the getter.

No test touches the network: ``urlopen`` is replaced by a fake. Titles below are
written by hand in the sources' style; the dates in them are made up.
"""

from __future__ import annotations

import email.message
import io
import re
import socket
import time
from datetime import date, datetime, timedelta, timezone
from email.utils import format_datetime
from http.client import IncompleteRead, RemoteDisconnected
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import pytest

from backend.app.core import newswindow as nw
from backend.app.news.base import BadRow, CalendarError
from backend.app.news.official import common as c

NY = ZoneInfo("America/New_York")
ALLOWED_HOSTS = ("bls.gov", "bea.gov", "census.gov", "dol.gov", "federalreserve.gov", "newyorkfed.org", "ismworld.org")
APP_JS = Path(__file__).resolve().parents[2] / "frontend" / "static" / "app.js"
HIGH_KEYS = {"NFP", "CPI", "PPI", "FOMC_DECISION", "FOMC_PRESS", "GDP", "PCE", "RETAIL"}
MEDIUM_KEYS = {"CLAIMS", "ISM_MFG", "ISM_SERV", "JOLTS", "FOMC_MINUTES"}


# --- KINDS ---------------------------------------------------------------------------------------


def test_kinds_have_unique_keys_and_the_designed_impacts():
    keys = [kind.key for kind in c.KINDS]
    assert len(keys) == len(set(keys))
    assert {k.key for k in c.KINDS if k.impact == nw.HIGH} == HIGH_KEYS
    assert {k.key for k in c.KINDS if k.impact == nw.MEDIUM} == MEDIUM_KEYS
    assert all(kind.impact in (nw.HIGH, nw.MEDIUM) for kind in c.KINDS)
    assert c.KIND_BY_KEY == {kind.key: kind for kind in c.KINDS}
    assert isinstance(c.KINDS, tuple)


def _host_allowed(host: str, hosts: tuple[str, ...]) -> bool:
    return any(host == name or host.endswith("." + name) for name in hosts)


def test_every_source_url_is_https_on_a_host_the_page_opens():
    page_hosts = re.search(r"NEWS_LINK_HOSTS\s*=\s*\[(.*?)\]", APP_JS.read_text(encoding="utf-8"), re.S)
    assert page_hosts, "NEWS_LINK_HOSTS not found in app.js"
    page = tuple(re.findall(r"'([a-z0-9.\-]+)'", page_hosts.group(1)))
    for kind in c.KINDS:
        parts = urlsplit(kind.source_url)
        assert parts.scheme == "https", kind.key
        assert parts.port is None and parts.username is None and parts.password is None, kind.key
        assert _host_allowed(parts.hostname or "", ALLOWED_HOSTS), kind.key
        assert _host_allowed(parts.hostname or "", page), kind.key
        assert not any(ch.isspace() or ch in "\"'<>`" for ch in kind.source_url), kind.key


def test_every_kind_has_names_and_patterns_where_they_matter():
    for kind in c.KINDS:
        assert re.search("[А-Яа-яЁёӨөҮү]", kind.name_mn), kind.key  # Mongolian (Cyrillic)
        assert 0 < len(kind.name_mn) <= 60 and kind.name_en.strip(), kind.key
        assert kind.patterns("ff"), f"{kind.key} has no Forex Factory title"
        assert any(kind.patterns(source) for source in c.OFFICIAL_SOURCES), f"{kind.key} has no official source"
        for source in c.SOURCES:
            for pattern in kind.patterns(source):
                compiled = re.compile(pattern, re.IGNORECASE)
                assert not compiled.fullmatch(""), (kind.key, pattern)
                assert pattern == pattern.lower(), (kind.key, pattern)  # titles are matched in lower case
    assert set(c.SOURCES) == {"bea", "fed", "nyfed", "ff"}
    with pytest.raises(ValueError):
        c.KINDS[0].patterns("bls")


# --- match_kind ----------------------------------------------------------------------------------

POSITIVES = [
    # BEA (ICS SUMMARY, escapes already undone)
    ("bea", "GDP (Advance Estimate), 1st Quarter 2031", "GDP"),
    ("bea", "GDP (Advance Estimate), 4th Quarter and Year 2030", "GDP"),
    ("bea", "GDP (Second Estimate) and Corporate Profits, 2nd Quarter 2031", "GDP"),
    ("bea", "GDP (Second Estimate), 4th Quarter and Year 2030", "GDP"),
    ("bea", "GDP (Third Estimate), Industries, Corporate Profits, State GDP, and State Personal Income, 3rd Quarter 2031", "GDP"),
    ("bea", "GDP (Third Estimate), Industries, Corporate Profits, State GDP, and State Personal Income, 2nd Quarter 2031; State PCE, 2030", "GDP"),
    ("bea", "Gross Domestic Product, 1st Quarter 2031 (Advance Estimate)", "GDP"),
    ("bea", "Gross Domestic Product, 4th Quarter and Year 2030 (Second Estimate)", "GDP"),
    ("bea", "Gross Domestic Product, 3rd Quarter 2031 (Initial Estimate) and Corporate Profits (Preliminary)", "GDP"),
    ("bea", "Gross Domestic Product, 3rd Quarter 2031 (Updated Estimate), GDP by Industry, and Corporate Profits (Revised)", "GDP"),
    ("bea", "Gross Domestic Product, 2nd Quarter 2031 (Third Estimate), GDP by Industry, Corporate Profits (Revised), and Annual Update", "GDP"),
    ("bea", "Personal Income and Outlays, April 2031", "PCE"),
    ("bea", "Personal Income and Outlays, October and November 2030", "PCE"),
    ("bea", "Personal Income and Outlays, July 2031 ", "PCE"),
    ("bea", "personal income and OUTLAYS, May 2031", "PCE"),
    # Federal Reserve Board calendar JSON
    ("fed", "FOMC Meeting", "FOMC_DECISION"),
    ("fed", "FOMC meeting", "FOMC_DECISION"),
    ("fed", " FOMC Press Conference", "FOMC_PRESS"),
    ("fed", "FOMC Press Conference", "FOMC_PRESS"),
    ("fed", "FOMC Minutes", "FOMC_MINUTES"),
    ("fed", " FOMC Minutes", "FOMC_MINUTES"),
    ("fed", "FOMC Statement", "FOMC_DECISION"),
    # New York Fed Economic Indicators Calendar
    ("nyfed", "Employment Situation", "NFP"),
    ("nyfed", "Consumer Price Index", "CPI"),
    ("nyfed", "Consumer Price Index (CPI)", "CPI"),
    ("nyfed", "Producer Price Index (PPI)", "PPI"),
    ("nyfed", "Producer Price Index", "PPI"),
    ("nyfed", "Advance Retail Sales", "RETAIL"),
    ("nyfed", "Gross Domestic Product 3rd Release", "GDP"),
    ("nyfed", "Gross Domestic Product 2nd Release", "GDP"),
    ("nyfed", "Gross Domestic Product Advance Release", "GDP"),
    ("nyfed", "Gross Domestic Product (Advance Estimate)", "GDP"),
    ("nyfed", "Gross Domestic Product", "GDP"),
    ("nyfed", "Personal Income and the PCE Deflator", "PCE"),
    ("nyfed", "Personal Income and Outlays", "PCE"),
    ("nyfed", "Initial Claims", "CLAIMS"),
    ("nyfed", "Initial Jobless Claims", "CLAIMS"),
    ("nyfed", "ISM Manufacturing", "ISM_MFG"),
    ("nyfed", "ISM Non-Manufacturing", "ISM_SERV"),
    ("nyfed", "ISM Services", "ISM_SERV"),
    ("nyfed", "JOLTS", "JOLTS"),
    ("nyfed", "Job Openings and Labor Turnover Survey", "JOLTS"),
    # Forex Factory (country USD; the ff parser filters the country first)
    ("ff", "Non-Farm Employment Change", "NFP"),
    ("ff", "Unemployment Rate", "NFP"),
    ("ff", "Average Hourly Earnings m/m", "NFP"),
    ("ff", "CPI m/m", "CPI"),
    ("ff", "Core CPI m/m", "CPI"),
    ("ff", "CPI y/y", "CPI"),
    ("ff", "Core CPI y/y", "CPI"),
    ("ff", "PPI m/m", "PPI"),
    ("ff", "Core PPI m/m", "PPI"),
    ("ff", "PPI y/y", "PPI"),
    ("ff", "Federal Funds Rate", "FOMC_DECISION"),
    ("ff", "FOMC Statement", "FOMC_DECISION"),
    ("ff", "FOMC Press Conference", "FOMC_PRESS"),
    ("ff", "FOMC Meeting Minutes", "FOMC_MINUTES"),
    ("ff", "Advance GDP q/q", "GDP"),
    ("ff", "Prelim GDP q/q", "GDP"),
    ("ff", "Final GDP q/q", "GDP"),
    ("ff", "GDP q/q", "GDP"),
    ("ff", "Advance GDP Price Index q/q", "GDP"),
    ("ff", "Final GDP Price Index q/q", "GDP"),
    ("ff", "Core PCE Price Index m/m", "PCE"),
    ("ff", "PCE Price Index m/m", "PCE"),
    ("ff", "Personal Income m/m", "PCE"),
    ("ff", "Personal Spending m/m", "PCE"),
    ("ff", "Retail Sales m/m", "RETAIL"),
    ("ff", "Core Retail Sales m/m", "RETAIL"),
    ("ff", "Unemployment Claims", "CLAIMS"),
    ("ff", "ISM Manufacturing PMI", "ISM_MFG"),
    ("ff", "ISM Services PMI", "ISM_SERV"),
    ("ff", "JOLTS Job Openings", "JOLTS"),
    # white space and case do not matter
    ("ff", "  core   cpi M/M ", "CPI"),
    ("nyfed", "Employment Situation", "NFP"),
    ("nyfed", "EMPLOYMENT SITUATION", "NFP"),
    ("bea", "Personal Income and\tOutlays, March 2031", "PCE"),
]

NEGATIVES = [
    # BEA look-alikes
    ("bea", "Gross Domestic Product by State and Personal Income by State, 1st quarter 2031"),
    ("bea", "Gross Domestic Product by State and Personal Income by State, 4th Quarter 2030 and Year 2030 (Preliminary)"),
    ("bea", "Gross Domestic Product by County and Personal Income by County, 2031"),
    ("bea", "Gross Domestic Product by County and Metropolitan Area and Personal Income by County and Metropolitan Area, 2030"),
    ("bea", "GDP by County and Personal Income by County, 2031"),
    ("bea", "Gross Domestic Product by Industry, 1st Quarter 2031"),
    ("bea", "Gross Domestic Product for Puerto Rico, 2030"),
    ("bea", "Personal Income by State, 2nd Quarter 2031"),
    ("bea", "Distribution of U.S. Personal Income, 2030"),
    ("bea", "Prototype Distribution of State Personal Income, 2030"),
    ("bea", "Real Personal Consumption Expenditures by State and Real Personal Income by State, 2030"),
    ("bea", "U.S. International Trade in Goods and Services, April 2031"),
    ("bea", "U.S. International Transactions, 1st Quarter 2031"),
    ("bea", ""),
    # Fed look-alikes
    ("fed", "FOMC Member Speaks"),
    ("fed", "Discount Rate Meeting Minutes"),
    ("fed", "Monetary Policy Report"),
    ("fed", "H.15 - Selected Interest Rates"),
    ("fed", "Beige Book"),
    ("fed", "FOMC Meeting Minutes (draft)"),
    ("fed", "Speech -- Chair at the FOMC meeting dinner"),
    # NY Fed look-alikes
    ("nyfed", "Dallas Fed Texas Retail Outlook Survey"),
    ("nyfed", "Multivariate Core Trend Inflation"),
    ("nyfed", "Core Trend"),
    ("nyfed", "ADP National Employment Report"),
    ("nyfed", "Michigan Consumer Survey (Preliminary)"),
    ("nyfed", "Michigan Consumer Survey (Final)"),
    ("nyfed", "Empire State Manufacturing Survey"),
    ("nyfed", "Philadelphia Fed Manufacturing Survey"),
    ("nyfed", "Philadelphia Fed Non-Manufacturing Survey"),
    ("nyfed", "Richmond Fed Survey of Manufacturing Activity"),
    ("nyfed", "Dallas Fed Manufacturing Survey"),
    ("nyfed", "Advance Durable Goods"),
    ("nyfed", "Advance International Trade in Goods"),
    ("nyfed", "Productivity & Costs (Revised)"),
    ("nyfed", "Labor Market Tightness Index"),
    ("nyfed", "SCE Labor Market Survey"),
    ("nyfed", "Industrial Production and Capacity Utilization"),
    ("nyfed", "New York Fed Staff Nowcast"),
    ("nyfed", "Atlanta Fed GDPNow"),
    ("nyfed", "Gross Domestic Product by State"),
    ("nyfed", "Continuing Claims"),
    ("nyfed", "Consumer Price Index Research Series"),
    ("nyfed", "Weekly Economic Index"),
    # Forex Factory look-alikes
    ("ff", "ADP Non-Farm Employment Change"),
    ("ff", "ISM Manufacturing Prices"),
    ("ff", "ISM Services Prices"),
    ("ff", "Final Manufacturing PMI"),
    ("ff", "Final Services PMI"),
    ("ff", "Chicago PMI"),
    ("ff", "FOMC Member Bowman Speaks"),
    ("ff", "Fed Chair Powell Speaks"),
    ("ff", "FOMC Economic Projections"),
    ("ff", "Prelim UoM Consumer Sentiment"),
    ("ff", "Prelim UoM Inflation Expectations"),
    ("ff", "Continuing Claims"),
    ("ff", "Challenger Job Cuts y/y"),
    ("ff", "Employment Cost Index q/q"),
    ("ff", "Prelim Nonfarm Productivity q/q"),
    ("ff", "Trimmed Mean CPI m/m"),
    ("ff", "Median CPI m/m"),
    ("ff", "Empire State Manufacturing Index"),
    ("ff", "Philly Fed Manufacturing Index"),
    ("ff", "Michigan Consumer Sentiment"),
    ("ff", "Retail Inventories m/m"),
    ("ff", "Atlanta Fed GDPNow"),
    ("ff", "CPI m/m forecast revised"),
    # the right title for another source is not matched
    ("ff", "Employment Situation"),
    ("ff", "FOMC Meeting"),
    ("nyfed", "Non-Farm Employment Change"),
    ("nyfed", "FOMC Meeting"),
    ("bea", "FOMC Meeting"),
    ("bea", "Employment Situation"),
    ("fed", "CPI m/m"),
]


@pytest.mark.parametrize(("source", "title", "expected"), POSITIVES)
def test_match_kind_finds_the_titles_each_source_writes(source, title, expected):
    assert c.match_kind(source, title) == expected


@pytest.mark.parametrize(("source", "title"), NEGATIVES)
def test_match_kind_leaves_look_alikes_alone(source, title):
    assert c.match_kind(source, title) is None


def test_every_source_and_every_kind_is_covered_by_the_samples_above():
    covered = {(source, key) for source, _title, key in POSITIVES}
    for kind in c.KINDS:
        for source in c.SOURCES:
            if kind.patterns(source):
                assert (source, kind.key) in covered, (source, kind.key)
    assert {source for source, _title in NEGATIVES} == set(c.SOURCES)


def test_match_kind_refuses_odd_input_without_crashing():
    with pytest.raises(ValueError):
        c.match_kind("bls", "Employment Situation")
    assert c.match_kind("ff", None) is None  # type: ignore[arg-type]
    assert c.match_kind("ff", 42) is None  # type: ignore[arg-type]
    assert c.match_kind("ff", "CPI m/m" + " " * 1000) is None  # longer than any title: matches nothing
    assert c.match_kind("nyfed", "Employment\x00Situation") is None
    assert c.match_kind("ff", "CPI m/m") == "CPI"  # thin space is white space
    assert c.match_kind("ff", "СPI m/m") is None  # a Cyrillic С is not a C


def test_match_kind_is_fast_on_hostile_titles():
    hostile = [
        "gross domestic product, 1st quarter" + " (" * 180,
        "gdp (advance estimate)" + "x" * 370,
        "gross domestic product, 1st quarter " + "a" * 360 + " (advance",
        "personal income and outlays" + "," * 370,
        "(" * 399,
    ]
    started = time.perf_counter()
    for _ in range(50):
        for title in hostile:
            for source in c.SOURCES:
                c.match_kind(source, title)
    assert time.perf_counter() - started < 2.0


# --- New York time -------------------------------------------------------------------------------


def _zoneinfo_utc(year: int, month: int, day: int, hour: int, minute: int) -> int:
    return int(datetime(year, month, day, hour, minute, tzinfo=NY).timestamp())  # fold=0


def _days(first: date, last: date, step: int = 1):
    current = first
    while current <= last:
        yield current
        current += timedelta(days=step)


def test_new_york_to_utc_matches_zoneinfo_every_day_2026_to_2028():
    checked = 0
    for day in _days(date(2026, 1, 1), date(2028, 12, 31)):
        for hour, minute in ((8, 30), (10, 0), (14, 0), (14, 30)):
            expected = _zoneinfo_utc(day.year, day.month, day.day, hour, minute)
            assert c.new_york_to_utc(day.year, day.month, day.day, hour, minute) == expected, (day, hour, minute)
            checked += 1
    assert checked == 1096 * 4


def _switch_days(year: int) -> tuple[date, date]:
    march = date(year, 3, 1)
    second_sunday = march + timedelta(days=(6 - march.weekday()) % 7 + 7)
    november = date(year, 11, 1)
    first_sunday = november + timedelta(days=(6 - november.weekday()) % 7)
    return second_sunday, first_sunday


def test_new_york_to_utc_matches_zoneinfo_minute_by_minute_on_the_switch_days():
    for year in (2026, 2027, 2028):
        for day in _switch_days(year):
            for minute_of_day in range(0, 24 * 60):
                hour, minute = divmod(minute_of_day, 60)
                expected = _zoneinfo_utc(day.year, day.month, day.day, hour, minute)
                assert c.new_york_to_utc(day.year, day.month, day.day, hour, minute) == expected, (day, hour, minute)


def test_new_york_to_utc_edge_hours_are_deliberate():
    # 2026: summer time starts on Sunday 8 March, ends on Sunday 1 November.
    utc = datetime(2026, 3, 8, 7, 30, tzinfo=timezone.utc).timestamp()
    assert c.new_york_to_utc(2026, 3, 8, 2, 30) == int(utc)  # the gap: winter offset (03:30 summer time)
    utc = datetime(2026, 11, 1, 5, 30, tzinfo=timezone.utc).timestamp()
    assert c.new_york_to_utc(2026, 11, 1, 1, 30) == int(utc)  # the repeated hour: its first (summer) occurrence
    assert c.new_york_to_utc(2026, 11, 1, 2, 0) == int(datetime(2026, 11, 1, 7, 0, tzinfo=timezone.utc).timestamp())
    assert c.new_york_to_utc(2026, 12, 9, 14, 0) == int(datetime(2026, 12, 9, 19, 0, tzinfo=timezone.utc).timestamp())
    assert c.new_york_to_utc(2026, 7, 31, 8, 30) == int(datetime(2026, 7, 31, 12, 30, tzinfo=timezone.utc).timestamp())


def test_new_york_to_utc_matches_zoneinfo_across_the_years_it_accepts():
    for day in _days(date(2007, 1, 1), date(2100, 12, 31), step=5):
        assert c.new_york_to_utc(day.year, day.month, day.day, 8, 30) == _zoneinfo_utc(day.year, day.month, day.day, 8, 30)
    for year in range(2007, 2101):
        for day in _switch_days(year):
            for hour, minute in ((1, 30), (2, 30), (3, 0), (8, 30)):
                assert c.new_york_to_utc(day.year, day.month, day.day, hour, minute) == _zoneinfo_utc(
                    day.year, day.month, day.day, hour, minute
                ), (day, hour, minute)


@pytest.mark.parametrize(
    "args",
    [
        (2026, 2, 29, 8, 30),
        (2028, 2, 30, 8, 30),
        (2026, 4, 31, 8, 30),
        (2026, 13, 1, 8, 30),
        (2026, 0, 1, 8, 30),
        (2026, 1, 0, 8, 30),
        (2026, 1, 1, 24, 0),
        (2026, 1, 1, -1, 0),
        (2026, 1, 1, 8, 60),
        (2006, 12, 31, 8, 30),
        (2101, 1, 1, 8, 30),
        (99999, 1, 1, 8, 30),
        (2026, 1, 1, True, 0),
        (2026, 1, 1, 8.5, 0),
        (2026, "1", 1, 8, 0),
    ],
)
def test_new_york_to_utc_refuses_what_is_not_a_date_and_time(args):
    with pytest.raises(ValueError):
        c.new_york_to_utc(*args)


def test_new_york_to_utc_accepts_leap_days_and_the_year_bounds():
    assert c.new_york_to_utc(2028, 2, 29, 8, 30) == _zoneinfo_utc(2028, 2, 29, 8, 30)
    assert c.new_york_to_utc(2007, 1, 1, 0, 0) == _zoneinfo_utc(2007, 1, 1, 0, 0)
    assert c.new_york_to_utc(2100, 12, 31, 23, 59) == _zoneinfo_utc(2100, 12, 31, 23, 59)


def test_new_york_date_at_the_edges_of_the_day():
    stamp = lambda *a: int(datetime(*a, tzinfo=timezone.utc).timestamp())  # noqa: E731
    assert c.new_york_date(stamp(2026, 12, 9, 4, 59, 59)) == "2026-12-08"  # winter: midnight is 05:00 UTC
    assert c.new_york_date(stamp(2026, 12, 9, 5, 0, 0)) == "2026-12-09"
    assert c.new_york_date(stamp(2026, 7, 1, 3, 59, 59)) == "2026-06-30"  # summer: midnight is 04:00 UTC
    assert c.new_york_date(stamp(2026, 7, 1, 4, 0, 0)) == "2026-07-01"
    assert c.new_york_date(stamp(2027, 1, 1, 4, 0, 0)) == "2026-12-31"
    assert c.new_york_date(stamp(2026, 12, 9, 19, 0, 0) + 0.75) == "2026-12-09"


def test_new_york_date_matches_zoneinfo_every_three_hours_2026_to_2028():
    start = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp())
    end = int(datetime(2029, 1, 1, tzinfo=timezone.utc).timestamp())
    for moment in range(start, end, 3 * 3600 + 7 * 60):
        expected = datetime.fromtimestamp(moment, NY).strftime("%Y-%m-%d")
        assert c.new_york_date(moment) == expected, moment


def test_a_release_round_trips_through_both_functions():
    moment = c.new_york_to_utc(2027, 3, 14, 8, 30)  # the first weekday after the 2027 switch is the 15th
    assert c.new_york_date(moment) == "2027-03-14"


# --- parse_clock ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2:00 p.m.", (14, 0)),
        ("2:30 pm", (14, 30)),
        ("2:30pm", (14, 30)),
        ("10:00 AM", (10, 0)),
        ("10:00 a.m.", (10, 0)),
        ("9:15 a.m.", (9, 15)),
        ("12:00 p.m.", (12, 0)),
        ("12:30 a.m.", (0, 30)),
        ("12 a.m.", (0, 0)),
        ("2 p.m.", (14, 0)),
        ("11:59 P.M.", (23, 59)),
        ("(08:30)", (8, 30)),
        ("( 10:00 )", (10, 0)),
        ("08:30", (8, 30)),
        ("8:30", (8, 30)),
        ("00:00", (0, 0)),
        ("23:59", (23, 59)),
        ("  14:30  ", (14, 30)),
    ],
)
def test_parse_clock_reads_the_forms_the_sources_write(text, expected):
    assert c.parse_clock(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "", " ", "noon", "TBA", "Tentative", "All Day", "8", "830", "0830", "8.30", "8:5", "8:300",
        "24:00", "25:00", "12:60", "13:00 pm", "0:30 am", "0 a.m.", "8:30 xm", "8:30 p", "8:30 ET",
        "((08:30))", "(08:30", "08:30)", "-8:30", "+8:30", "8 : 30", "٨:٣٠", "１０:００",
        "1" * 50, "8:30\x00", None, 830,
    ],
)
def test_parse_clock_refuses_everything_else(text):
    with pytest.raises(ValueError):
        c.parse_clock(text)


# --- fetch_bytes ---------------------------------------------------------------------------------

URL = "https://www.calendar-host.test/data/calendar.json?token=abc123&user=me"
HOST = "www.calendar-host.test"


def _headers(**values: str) -> email.message.Message:
    message = email.message.Message()
    for name, value in values.items():
        message[name.replace("_", "-")] = value
    return message


class FakeResponse:
    def __init__(self, body: bytes = b"", *, endless: bool = False, headers=None, status: int = 200,
                 url: str | None = None, fail_after: int | None = None, failure: BaseException | None = None) -> None:
        self.body = body
        self.endless = endless
        self.headers = headers if headers is not None else _headers()
        self.status = status
        self.url = url
        self.fail_after = fail_after
        self.failure = failure
        self.reads: list[int] = []
        self.given = 0
        self.closed = False

    def read(self, size: int = -1) -> bytes:
        self.reads.append(size)
        if self.fail_after is not None and self.given >= self.fail_after:
            raise self.failure  # type: ignore[misc]
        if self.endless:
            chunk = b"x" * size
        else:
            chunk = self.body[self.given:self.given + size] if size >= 0 else self.body[self.given:]
        self.given += len(chunk)
        return chunk

    def geturl(self) -> str:
        return self.url or URL

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *exc) -> bool:
        self.closed = True
        return False


class FakeOpener:
    def __init__(self, outcome) -> None:
        self.outcome = outcome
        self.calls: list[tuple[object, float]] = []

    def __call__(self, request, timeout=None):
        self.calls.append((request, timeout))
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


def _install(monkeypatch, outcome) -> FakeOpener:
    opener = FakeOpener(outcome)
    monkeypatch.setattr(c, "urlopen", opener)
    return opener


def _http_error(code: int, **headers: str) -> HTTPError:
    return HTTPError(URL, code, "server words", _headers(**headers), io.BytesIO(b"secret reply from the server"))


def _clean_message(error: CalendarError) -> None:
    text = str(error)
    assert HOST in text
    for leak in ("?", "token", "abc123", "user=me", "secret reply", "server words", "/data/calendar.json"):
        assert leak not in text, leak
    assert error.__cause__ is None and error.__context__ is None


def test_fetch_bytes_sends_a_generic_request_and_returns_the_body(monkeypatch):
    response = FakeResponse(b"BEGIN:VCALENDAR")
    opener = _install(monkeypatch, response)
    assert c.fetch_bytes(URL, max_bytes=1000, timeout=7.5, accept="text/calendar") == b"BEGIN:VCALENDAR"
    request, timeout = opener.calls[0]
    assert timeout == 7.5
    assert request.full_url == URL and request.get_method() == "GET" and request.data is None
    assert request.get_header("User-agent") == "Mozilla/5.0 (compatible; economic-calendar-reader/1.0)"
    assert request.get_header("User-agent") == c.USER_AGENT
    assert request.get_header("Accept") == "text/calendar"
    assert request.get_header("Accept-encoding") == "identity"
    assert set(request.header_items()) == {
        ("User-agent", c.USER_AGENT), ("Accept", "text/calendar"), ("Accept-encoding", "identity")
    }  # no cookie, no contact address, nothing else
    assert "@" not in c.USER_AGENT
    assert response.closed


def test_fetch_bytes_is_a_getter_called_positionally(monkeypatch):
    opener = _install(monkeypatch, FakeResponse(b"{}"))
    getter: c.Get = c.fetch_bytes
    assert getter(URL, 100, 3.0, "application/json") == b"{}"
    assert opener.calls[0][1] == 3.0 and opener.calls[0][0].get_header("Accept") == "application/json"


def test_fetch_bytes_keeps_a_body_exactly_at_the_cap(monkeypatch):
    _install(monkeypatch, FakeResponse(b"a" * 100))
    assert c.fetch_bytes(URL, max_bytes=100, timeout=1.0, accept="*/*") == b"a" * 100


def test_fetch_bytes_refuses_one_byte_more_than_the_cap(monkeypatch):
    _install(monkeypatch, FakeResponse(b"a" * 101))
    with pytest.raises(CalendarError) as caught:
        c.fetch_bytes(URL, max_bytes=100, timeout=1.0, accept="*/*")
    assert caught.value.kind == "too_large"
    _clean_message(caught.value)


def test_fetch_bytes_stops_reading_an_endless_answer_at_the_cap(monkeypatch):
    response = FakeResponse(endless=True)
    _install(monkeypatch, response)
    with pytest.raises(CalendarError) as caught:
        c.fetch_bytes(URL, max_bytes=200_000, timeout=1.0, accept="*/*")
    assert caught.value.kind == "too_large"
    assert response.given == 200_001  # never more than one byte past the cap
    assert all(0 < size <= c.CHUNK for size in response.reads)


def test_fetch_bytes_refuses_a_declared_length_above_the_cap_before_reading(monkeypatch):
    response = FakeResponse(b"small", headers=_headers(Content_Length="5000000"))
    _install(monkeypatch, response)
    with pytest.raises(CalendarError) as caught:
        c.fetch_bytes(URL, max_bytes=1000, timeout=1.0, accept="*/*")
    assert caught.value.kind == "too_large"
    assert response.reads == []


def test_fetch_bytes_does_not_trust_a_small_declared_length(monkeypatch):
    _install(monkeypatch, FakeResponse(b"a" * 500, headers=_headers(Content_Length="10")))
    with pytest.raises(CalendarError) as caught:
        c.fetch_bytes(URL, max_bytes=100, timeout=1.0, accept="*/*")
    assert caught.value.kind == "too_large"


@pytest.mark.parametrize(
    ("code", "headers", "kind", "retry_after"),
    [
        (404, {}, "http_404", None),
        (403, {}, "blocked", None),
        (429, {"Retry_After": "120"}, "throttled", 120.0),
        (429, {}, "throttled", None),
        (503, {"Retry_After": "30"}, "throttled", 30.0),
        (503, {}, "http_503", None),
        (500, {}, "http_500", None),
        (410, {}, "http_410", None),
        (429, {"Retry_After": "999999999"}, "throttled", c.MAX_RETRY_AFTER),
        (429, {"Retry_After": "soon"}, "throttled", None),
    ],
)
def test_fetch_bytes_turns_http_errors_into_calendar_errors(monkeypatch, code, headers, kind, retry_after):
    _install(monkeypatch, _http_error(code, **headers))
    with pytest.raises(CalendarError) as caught:
        c.fetch_bytes(URL, max_bytes=1000, timeout=1.0, accept="*/*")
    assert caught.value.kind == kind
    assert caught.value.status == code
    assert caught.value.retry_after == retry_after
    _clean_message(caught.value)


def test_fetch_bytes_reads_a_retry_after_date(monkeypatch):
    when = datetime.now(timezone.utc) + timedelta(seconds=300)
    _install(monkeypatch, _http_error(503, Retry_After=format_datetime(when, usegmt=True)))
    with pytest.raises(CalendarError) as caught:
        c.fetch_bytes(URL, max_bytes=1000, timeout=1.0, accept="*/*")
    assert caught.value.kind == "throttled"
    assert 280 <= caught.value.retry_after <= 301


@pytest.mark.parametrize(
    ("raised", "kind"),
    [
        (TimeoutError("timed out"), "timeout"),
        (socket.timeout("timed out"), "timeout"),
        (URLError(TimeoutError("timed out")), "timeout"),
        (URLError("timed out"), "timeout"),
        (URLError(OSError("getaddrinfo failed")), "network"),
        (URLError("connection refused"), "network"),
        (ConnectionResetError("reset by peer"), "network"),
        (RemoteDisconnected("closed"), "network"),
        (OSError("unreachable"), "network"),
        (RuntimeError("something odd"), "network"),
        (ValueError("bad"), "network"),
    ],
)
def test_fetch_bytes_turns_network_failures_into_calendar_errors(monkeypatch, raised, kind):
    _install(monkeypatch, raised)
    with pytest.raises(CalendarError) as caught:
        c.fetch_bytes(URL, max_bytes=1000, timeout=1.0, accept="*/*")
    assert caught.value.kind == kind
    assert caught.value.status is None
    _clean_message(caught.value)


@pytest.mark.parametrize(
    ("failure", "kind"),
    [(TimeoutError("timed out"), "timeout"), (IncompleteRead(b"part"), "network"), (ConnectionResetError(), "network")],
)
def test_fetch_bytes_handles_a_failure_in_the_middle_of_the_body(monkeypatch, failure, kind):
    _install(monkeypatch, FakeResponse(b"a" * 200_000, fail_after=65536, failure=failure))
    with pytest.raises(CalendarError) as caught:
        c.fetch_bytes(URL, max_bytes=1_000_000, timeout=1.0, accept="*/*")
    assert caught.value.kind == kind
    _clean_message(caught.value)


@pytest.mark.parametrize(
    "final",
    [
        "http://www.calendar-host.test/data/calendar.json",  # downgraded to http
        "https://elsewhere.test/calendar.json",
        "https://calendar-host.test.evil.test/x",
        "not a url at all",
    ],
)
def test_fetch_bytes_refuses_a_redirect_off_the_source(monkeypatch, final):
    _install(monkeypatch, FakeResponse(b"{}", url=final))
    with pytest.raises(CalendarError) as caught:
        c.fetch_bytes(URL, max_bytes=1000, timeout=1.0, accept="*/*")
    assert caught.value.kind == "redirected"
    _clean_message(caught.value)


def test_fetch_bytes_follows_a_redirect_inside_the_source_domain(monkeypatch):
    _install(monkeypatch, FakeResponse(b"{}", url="https://apps.calendar-host.test/calendar.json"))
    assert c.fetch_bytes(URL, max_bytes=1000, timeout=1.0, accept="*/*") == b"{}"


def test_fetch_bytes_refuses_a_non_success_status(monkeypatch):
    _install(monkeypatch, FakeResponse(b"", status=304))
    with pytest.raises(CalendarError) as caught:
        c.fetch_bytes(URL, max_bytes=1000, timeout=1.0, accept="*/*")
    assert caught.value.kind == "http_304"


@pytest.mark.parametrize("url", ["http://www.bea.gov/x.ics", "ftp://www.bea.gov/x", "file:///etc/passwd", "https:///x", ""])
def test_fetch_bytes_fetches_https_only(monkeypatch, url):
    opener = _install(monkeypatch, FakeResponse(b"x"))
    with pytest.raises(ValueError):
        c.fetch_bytes(url, max_bytes=1000, timeout=1.0, accept="*/*")
    assert opener.calls == []


@pytest.mark.parametrize("cap", [0, -1, True, 1.5])
def test_fetch_bytes_needs_a_positive_cap(monkeypatch, cap):
    opener = _install(monkeypatch, FakeResponse(b"x"))
    with pytest.raises(ValueError):
        c.fetch_bytes(URL, max_bytes=cap, timeout=1.0, accept="*/*")
    assert opener.calls == []


@pytest.mark.parametrize(
    ("value", "expected"),
    [("120", 120.0), ("0", 0.0), ("-5", 0.0), ("2.5", 2.5), ("1e12", c.MAX_RETRY_AFTER), ("nan", None),
     ("inf", None), ("", None), (None, None), ("soon", None), ("x" * 100, None),
     ("Wed, 21 Oct 2015 07:28:00 -0000", None)],  # fmt: skip
)
def test_retry_after_seconds(value, expected):
    assert c.retry_after_seconds(value, now=1_000_000.0) == expected


def test_retry_after_seconds_reads_an_http_date_against_now():
    now = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
    assert c.retry_after_seconds(format_datetime(now + timedelta(seconds=90), usegmt=True), now.timestamp()) == 90.0
    assert c.retry_after_seconds(format_datetime(now - timedelta(seconds=90), usegmt=True), now.timestamp()) == 0.0


# --- the shapes parsers return -------------------------------------------------------------------


def test_source_event_and_source_read_are_frozen_with_the_designed_defaults():
    event = c.SourceEvent(kind="CPI", source="nyfed", et_date="2031-01-14", scheduled_at=1_926_000_000, title="Consumer Price Index")
    assert (event.forecast, event.previous, event.source_revision) == (None, None, None)
    read = c.SourceRead(source="nyfed", events=(event,), bad_rows=(BadRow(3, "no time"),))
    assert read.published is True and read.note is None
    assert c.SourceRead("nyfed", ()).bad_rows == ()
    with pytest.raises(AttributeError):
        event.kind = "PPI"  # type: ignore[misc]
    with pytest.raises(AttributeError):
        read.published = False  # type: ignore[misc]
    hash(event), hash(read), hash(c.KINDS[0])
