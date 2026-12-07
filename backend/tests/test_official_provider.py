"""The official calendar provider: the four sources combined, partial failure, the service around it.

Every answer here is SYNTHETIC: small bodies in each source's format, written by the helpers
below with made-up dates (March / April 2032) and made-up numbers, plus the parsers' own
synthetic fixture files. No downloaded content is used, and no test reaches the network
(``common.urlopen`` is replaced by a function that fails the test).
"""

from __future__ import annotations

import calendar as stdcal
import json
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from backend.app.config import Settings
from backend.app.core import newswindow as nw
from backend.app.news import calendar as cal
from backend.app.news import make_calendar, refresh_hours
from backend.app.news.base import BadRow, CalendarError, CalendarEvent, FetchResult, SourceStatus
from backend.app.news.fake import FakeCalendar
from backend.app.news.official import bea, fedboard, forexfactory, nyfed
from backend.app.news.official import common as c
from backend.app.news.official import provider as p
from backend.app.news.official.provider import OfficialCalendar, SourceOutcome

NY = ZoneInfo("America/New_York")
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "official"
NYFED_KINDS = {"NFP", "CPI", "PPI", "GDP", "PCE", "RETAIL", "CLAIMS", "ISM_MFG", "ISM_SERV", "JOLTS"}
FOMC_KINDS = {"FOMC_DECISION", "FOMC_PRESS", "FOMC_MINUTES"}


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a test tried to reach the network")

    monkeypatch.setattr(c, "urlopen", refuse)


def ny(year: int, month: int, day: int, hour: int, minute: int) -> int:
    """UTC seconds of a New York wall time, by zoneinfo (independent of the code under test)."""
    return int(datetime(year, month, day, hour, minute, tzinfo=NY).timestamp())


def utc(*parts: int) -> int:
    return stdcal.timegm((*parts, 0, 0, 0)[:6])


class Clock:
    def __init__(self, now: float) -> None:
        self.now = float(now)

    def __call__(self) -> float:
        return self.now


# --- synthetic bodies in each source's format ---------------------------------------------------


def ics(*events: tuple[str, str, str, str, int]) -> bytes:
    """A BEA-like calendar: (summary, DTSTART, UID, DTSTAMP, SEQUENCE) per event, CRLF line ends."""
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Example//Synthetic release calendar//EN"]
    for summary, start, uid, stamp, sequence in events:
        lines += [
            "BEGIN:VEVENT", f"SUMMARY:{summary}", f"DTSTART:{start}", "DURATION:PT30M", f"DTSTAMP:{stamp}",
            f"UID:{uid}", f"SEQUENCE:{sequence}", "DESCRIPTION:synthetic", "END:VEVENT",
        ]  # fmt: skip
    lines.append("END:VCALENDAR")
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")


def fed_json(*entries: tuple[str, str, str, str]) -> bytes:
    """A Board-like calendar.json: (title, month "YYYY-MM", days, time) per FOMC entry, with a BOM."""
    rows = [{"title": t, "type": "FOMC", "month": m, "days": d, "time": h, "description": ""} for t, m, d, h in entries]
    rows.append({"title": "Example speech", "type": "Speeches", "month": "2032-03", "days": "3", "time": "9:00 a.m."})
    return "\ufeff".encode("utf-8") + json.dumps({"events": rows, "announcement": []}).encode("utf-8")


def nyfed_page(year: int, month: int, releases: dict[int, list[tuple[str, str]]]) -> bytes:
    """A month page in the New York Fed's layout: {day: [(release name, "HH:MM"), ...]}."""
    weeks = []
    for week in stdcal.monthcalendar(year, month):
        cells = []
        for number in week[:5]:
            if number == 0:
                cells.append('<td class="cell"></td>')
                continue
            entries = "".join(f'<a href="https://www.example.org/r">{name}</a><br/>({clock})<br/><br/>' for name, clock in releases.get(number, []))
            cells.append(f'<td class="cell"><div>{number:02d}<br/><br/>{entries}</div></td>')
        weeks.append('<tr><td class="spacer">&nbsp;</td>' + "".join(cells) + '<td class="spacer">&nbsp;</td></tr>\n')
    header = f"{stdcal.month_name[month]} {year}"
    return (
        "<!DOCTYPE html><html><head><title>Example calendar</title></head><body>\n"
        f'<table><tr><td><a href="/x">Previous month</a></td><td><div align="center">{header}</div></td></tr></table>\n'
        '<table class="calendar"><tr><td>&nbsp;</td><td>Monday</td><td>Tuesday</td><td>Wednesday</td>'
        "<td>Thursday</td><td>Friday</td><td>&nbsp;</td></tr>\n" + "".join(weeks) + "</table></body></html>\n"
    ).encode("utf-8")


NOT_FOUND = (
    b"<!DOCTYPE html><html><head><title>Example Bank</title></head><body>"
    b'<div class="article-title">Page Not Found</div><p>Example text.</p></body></html>'
)


def ff_json(*rows: tuple[str, str, str, str]) -> bytes:
    """A Forex-Factory-like week: (title, ISO date with offset, forecast, previous) per USD row, plus filler."""
    data = [{"title": t, "country": "USD", "date": d, "impact": "High", "forecast": f, "previous": v} for t, d, f, v in rows]
    data.append({"title": "CPI m/m", "country": "EUR", "date": "2032-03-24T05:00:00-04:00", "impact": "High", "forecast": "", "previous": ""})
    return json.dumps(data).encode("utf-8")


# The made-up world: Wednesday 2032-03-24 15:00 UTC (New York is on summer time since 2032-03-14).
NOW = utc(2032, 3, 24, 15)
BEA_STAMP = "20310901T100000Z"
BEA_BODY = ics(
    ("GDP (Third Estimate)\\, Corporate Profits\\, 4th Quarter 2031", "20320325T123000Z", "ex-1", BEA_STAMP, 0),
    ("Personal Income and Outlays\\, February 2032", "20320326T123000Z", "ex-2", BEA_STAMP, 2),
    ("Gross Domestic Product by State and Personal Income by State\\, 4th Quarter 2031", "20320330T123000Z", "ex-3", BEA_STAMP, 0),
)
FED_BODY = fed_json(
    ("FOMC Meeting", "2032-03", "17", "2:00 p.m."),
    ("FOMC Press Conference", "2032-03", "17", "2:30 p.m."),
    ("FOMC Minutes", "2032-04", "7", "2:00 p.m."),
)
# A whole month, as a real page has it: every NY Fed kind at least once (a kind a published month
# lists nowhere is a gap: unsure on that month's days). Days before the 22nd are outside the coverage.
MARCH = {
    1: [("ISM Manufacturing", "10:00")],
    3: [("ISM Non-Manufacturing", "10:00")],
    4: [("Initial Claims", "08:30")],
    5: [("Employment Situation", "08:30")],
    11: [("Initial Claims", "08:30"), ("Producer Price Index (PPI)", "08:30")],
    18: [("Initial Claims", "08:30")],
    23: [("Advance Retail Sales", "08:30"), ("Example Regional Survey", "10:00")],
    24: [("Consumer Price Index", "08:30")],
    25: [("Initial Claims", "08:30"), ("Gross Domestic Product 3rd Release", "08:30")],
    26: [("Personal Income and the PCE Deflator", "08:30")],
    30: [("JOLTS", "10:00")],
}
APRIL = {
    1: [("ISM Manufacturing", "10:00"), ("Initial Claims", "08:30")],
    2: [("Employment Situation", "08:30")],
    5: [("ISM Non-Manufacturing", "10:00")],
    6: [("JOLTS", "10:00")],
    8: [("Initial Claims", "08:30")],
    13: [("Consumer Price Index", "08:30")],
    14: [("Producer Price Index (PPI)", "08:30")],
    15: [("Advance Retail Sales", "08:30"), ("Initial Claims", "08:30")],
    22: [("Initial Claims", "08:30")],
    28: [("Gross Domestic Product Advance", "08:30")],
    29: [("Initial Claims", "08:30")],
    30: [("Personal Income and the PCE Deflator", "08:30")],
}
FF_BODY = ff_json(
    ("Retail Sales m/m", "2032-03-23T10:00:00-04:00", "0.5%", "0.1%"),  # disagrees with the NY Fed's 08:30
    ("Core CPI m/m", "2032-03-24T08:30:00-04:00", "0.2%", "0.3%"),
    ("CPI m/m", "2032-03-24T08:30:00-04:00", "0.3%", "0.4%"),
    ("Unemployment Claims", "2032-03-25T08:30:00-04:00", "215K", "220K"),
    ("Final GDP q/q", "2032-03-25T08:30:00-04:00", "2.1%", "2.0%"),
    ("Core PCE Price Index m/m", "2032-03-26T08:30:00-04:00", "0.2%", "0.2%"),
    ("ADP Non-Farm Employment Change", "2032-03-24T08:15:00-04:00", "100K", "90K"),
)


class Web:
    """A fake getter: URL -> body (bytes) or an error to raise; every call recorded."""

    def __init__(self, answers: dict[str, bytes | CalendarError]) -> None:
        self.answers = dict(answers)
        self.calls: list[tuple[str, int, float, str]] = []

    def __call__(self, url: str, max_bytes: int, timeout: float, accept: str) -> bytes:
        self.calls.append((url, max_bytes, timeout, accept))
        if url not in self.answers:
            raise AssertionError(f"unexpected request {url}")
        answer = self.answers[url]
        if isinstance(answer, CalendarError):
            raise answer
        return answer

    def urls(self) -> list[str]:
        return [call[0] for call in self.calls]


def world(**changes: bytes | CalendarError) -> Web:
    answers: dict[str, bytes | CalendarError] = {
        bea.URL: BEA_BODY,
        fedboard.URL: FED_BODY,
        nyfed.month_url(2032, 3): nyfed_page(2032, 3, MARCH),
        nyfed.month_url(2032, 4): NOT_FOUND,
        forexfactory.URL: FF_BODY,
    }
    names = {"bea": bea.URL, "fed": fedboard.URL, "march": nyfed.month_url(2032, 3), "april": nyfed.month_url(2032, 4), "ff": forexfactory.URL}
    for name, answer in changes.items():
        answers[names[name]] = answer
    return Web(answers)


def provider(web: Web, now: float = NOW) -> OfficialCalendar:
    return OfficialCalendar(get=web, clock=Clock(now))


def service(prov: Any, tmp_path: Path, clock: Clock, **options: Any) -> cal.CalendarService:
    values = dict(cache_path=tmp_path / "calendar_cache.json", refresh_seconds=3 * 3600, max_requests_per_day=12, clock=clock)
    values.update(options)
    return cal.CalendarService(prov, **values)


def by_id(events: tuple[CalendarEvent, ...]) -> dict[str, CalendarEvent]:
    return {e.id: e for e in events}


def source_event(kind: str, source: str, at: int, title: str = "x", **values: Any) -> c.SourceEvent:
    return c.SourceEvent(kind, source, c.new_york_date(at), at, title, **values)


def last(svc: cal.CalendarService, event_id: str) -> dict[str, Any]:
    return svc._events[event_id]["revisions"][-1]


def unsure_on(result: FetchResult, kind: str, day: str) -> bool:
    """Whether the service would keep an event of ``kind`` on that New York day that the answer lacks."""
    return cal.unsure(f"{kind}:{day}", frozenset(result.unsure_kinds), frozenset(result.unsure_days))


def removed_now(svc: cal.CalendarService, before: dict[str, str]) -> list[str]:
    """Ids whose newest revision is ``removed`` and was not before."""
    return sorted(k for k, v in svc._events.items() if v["revisions"][-1]["status"] == nw.REMOVED and before.get(k) != nw.REMOVED)


def statuses(svc: cal.CalendarService) -> dict[str, str]:
    return {k: v["revisions"][-1]["status"] for k, v in svc._events.items()}


# A Forex Factory week that lists none of the releases above (one US row no kind knows, plus the filler).
FF_QUIET = ff_json(("ADP Non-Farm Employment Change", "2032-03-24T08:15:00-04:00", "100K", "90K"))


# --- the source order ------------------------------------------------------------------------------


def test_each_kind_has_the_designed_order_of_sources():
    for kind in ("GDP", "PCE"):
        assert p.SOURCE_ORDER[kind] == ("bea", "nyfed", "ff")
    for kind in FOMC_KINDS:
        assert p.SOURCE_ORDER[kind] == ("fed", "ff")
    for kind in ("NFP", "CPI", "PPI", "RETAIL", "CLAIMS", "ISM_MFG", "ISM_SERV", "JOLTS"):
        assert p.SOURCE_ORDER[kind] == ("nyfed", "ff")
    assert set(p.SOURCE_ORDER) == {kind.key for kind in c.KINDS}
    assert p.REPORTS["bea"] == {"GDP", "PCE"} and p.REPORTS["fed"] == FOMC_KINDS
    assert p.REPORTS["nyfed"] == NYFED_KINDS and p.REPORTS["ff"] == set(p.SOURCE_ORDER)


# --- the combination (pure) --------------------------------------------------------------------------


def test_sources_that_agree_give_one_event_with_every_designed_field():
    at = ny(2032, 3, 24, 8, 30)
    events = p.combine(
        [source_event("CPI", "nyfed", at), source_event("CPI", "ff", at, "CPI m/m", forecast=0.3, previous=0.4)],
        at - 3600, at + 3600,
    )  # fmt: skip
    (event,) = events
    kind = c.KIND_BY_KEY["CPI"]
    assert event == CalendarEvent(
        id="CPI:2032-03-24", provider="official", name=kind.name_mn, currency="USD", impact=nw.HIGH, scheduled_at=at,
        time_precision=nw.EXACT, status=nw.SCHEDULED, actual=None, forecast=0.3, previous=0.4,
        source_url=kind.source_url, provider_revision="NY Fed, Forex Factory",
    )  # fmt: skip
    assert event.name == "Инфляц (CPI)" and event.source_url.startswith("https://www.bls.gov/")


def test_a_disagreement_opens_a_window_at_each_time_with_an_alt_event():
    main, other = ny(2032, 3, 23, 8, 30), ny(2032, 3, 23, 10, 0)
    events = p.combine(
        [source_event("RETAIL", "nyfed", main), source_event("RETAIL", "ff", other, "Retail Sales m/m", forecast=0.5)],
        main - 3600, other + 3600,
    )  # fmt: skip
    found = by_id(events)
    assert list(found) == ["RETAIL:2032-03-23", "RETAIL:2032-03-23:alt:1400"]
    first, alt = found["RETAIL:2032-03-23"], found["RETAIL:2032-03-23:alt:1400"]
    assert (first.scheduled_at, first.provider_revision) == (main, "NY Fed")
    assert (alt.scheduled_at, alt.provider_revision, alt.impact) == (other, "Forex Factory", nw.HIGH)
    assert alt.name == "Жижиглэн борлуулалт (өөр эх сурвалжийн цаг)" and alt.forecast == 0.5
    assert all(nw.opens_window(_revision(e)) for e in events)  # a window at both times


def _revision(event: CalendarEvent) -> nw.EventRevision:
    return nw.EventRevision(
        event.id, 1, event.scheduled_at, event.impact, event.currency, event.status, event.time_precision, 0.0, event.name
    )


def test_times_less_than_a_minute_apart_are_the_same_time():
    at = ny(2032, 3, 24, 8, 30)
    events = p.combine([source_event("CPI", "nyfed", at), source_event("CPI", "ff", at + 59)], at - 60, at + 3600)
    assert [e.id for e in events] == ["CPI:2032-03-24"] and events[0].provider_revision == "NY Fed, Forex Factory"
    events = p.combine([source_event("CPI", "nyfed", at), source_event("CPI", "ff", at + 60)], at - 60, at + 3600)
    assert [e.id for e in events] == ["CPI:2032-03-24", "CPI:2032-03-24:alt:1231"]


def test_the_main_time_comes_from_the_first_source_in_the_kinds_order():
    gdp_bea, gdp_nyfed, gdp_ff = ny(2032, 3, 25, 8, 30), ny(2032, 3, 25, 10, 0), ny(2032, 3, 25, 9, 0)
    fomc_fed, fomc_ff = ny(2032, 3, 17, 14, 0), ny(2032, 3, 17, 14, 5)
    events = by_id(p.combine(
        [
            source_event("GDP", "ff", gdp_ff), source_event("GDP", "nyfed", gdp_nyfed),
            source_event("GDP", "bea", gdp_bea, source_revision="20310901T100000Z/0"),
            source_event("FOMC_DECISION", "ff", fomc_ff), source_event("FOMC_DECISION", "fed", fomc_fed),
        ],
        utc(2032, 3, 1), utc(2032, 4, 1),
    ))  # fmt: skip
    assert events["GDP:2032-03-25"].scheduled_at == gdp_bea
    assert events["GDP:2032-03-25"].provider_revision == "BEA 20310901T100000Z/0"
    assert {events["GDP:2032-03-25:alt:1300"].scheduled_at, events["GDP:2032-03-25:alt:1400"].scheduled_at} == {gdp_ff, gdp_nyfed}
    assert events["FOMC_DECISION:2032-03-17"].scheduled_at == fomc_fed
    assert events["FOMC_DECISION:2032-03-17:alt:1805"].provider_revision == "Forex Factory"
    # Without the first source, the next one gives the main time.
    (only,) = p.combine([source_event("GDP", "nyfed", gdp_nyfed)], utc(2032, 3, 1), utc(2032, 4, 1))
    assert (only.id, only.scheduled_at, only.provider_revision) == ("GDP:2032-03-25", gdp_nyfed, "NY Fed")


def test_an_event_only_forex_factory_lists_is_kept_with_its_headline_numbers():
    at = ny(2032, 3, 5, 8, 30)
    events = p.combine(
        [
            source_event("NFP", "ff", at, "Average Hourly Earnings m/m", forecast=0.3, previous=0.4),
            source_event("NFP", "ff", at, "Unemployment Rate", forecast=4.1, previous=4.0),
            source_event("NFP", "ff", at, "Non-Farm Employment Change"),  # the headline: its "K" values are null
        ],
        at - 60, at + 60,
    )  # fmt: skip
    (event,) = events
    assert (event.id, event.provider_revision, event.impact) == ("NFP:2032-03-05", "Forex Factory", nw.HIGH)
    assert (event.forecast, event.previous) == (None, None)  # never another row's number under the NFP name
    (cpi,) = p.combine(
        [source_event("CPI", "ff", at, "Core CPI m/m", forecast=0.2), source_event("CPI", "ff", at, "CPI m/m", forecast=0.3, previous=0.1)],
        at - 60, at + 60,
    )  # fmt: skip
    assert (cpi.forecast, cpi.previous) == (0.3, 0.1)


def test_kinds_outside_the_table_and_sources_outside_a_kinds_order_are_ignored():
    at = ny(2032, 3, 24, 8, 30)
    events = p.combine(
        [source_event("ADP", "ff", at), source_event("CPI", "bea", at), source_event("FOMC_MINUTES", "nyfed", at)],
        at - 60, at + 60,
    )  # fmt: skip
    assert events == ()


def test_only_events_inside_the_range_are_returned_each_on_its_own_time():
    main, other = ny(2032, 3, 23, 8, 30), ny(2032, 3, 23, 10, 0)
    members = [source_event("RETAIL", "nyfed", main), source_event("RETAIL", "ff", other)]
    assert [e.id for e in p.combine(members, main, other)] == ["RETAIL:2032-03-23"]  # end is not inside
    assert [e.id for e in p.combine(members, main + 1, other + 1)] == ["RETAIL:2032-03-23:alt:1400"]
    assert p.combine(members, other + 1, other + 3600) == ()


def test_days_and_months_of_a_range_are_new_york_dates():
    start, end = cal.coverage(NOW)  # 2032-03-23 00:00 UTC to 2032-04-08 00:00 UTC
    days = p.new_york_days(start, end)
    assert days[0] == "2032-03-22" and days[-1] == "2032-04-07" and len(days) == 17
    assert p.months_of(days) == [(2032, 3), (2032, 4)]
    assert p.new_york_days(end, start) == []
    # Across the clock change (2032-03-14) no date is skipped or repeated.
    days = p.new_york_days(utc(2032, 3, 13, 12), utc(2032, 3, 16, 12))
    assert days == ["2032-03-13", "2032-03-14", "2032-03-15", "2032-03-16"]


# --- uncertainty and the error when everything failed (pure) -----------------------------------


def outcome(name: str, ok: bool = True, covers: set[str] | None = None, kind: str | None = None, retry: float | None = None) -> SourceOutcome:
    status = SourceStatus(name, ok=ok, error_kind=None if ok else (kind or "network"))
    return SourceOutcome(status, usable=ok, covers=None if covers is None else frozenset(covers), retry_after=retry)


def test_a_failed_source_makes_every_kind_it_can_report_unsure():
    days = ["2032-03-24"]
    kinds, pairs = p.uncertainty([outcome("bea", covers={"2032"}), outcome("fed", False), outcome("nyfed", covers={"2032-03"}), outcome("ff")], days)
    assert kinds == FOMC_KINDS and pairs == frozenset()
    kinds, _ = p.uncertainty([outcome("ff", False)], days)
    assert kinds == set(p.SOURCE_ORDER)  # Forex Factory can report every kind


def test_a_month_or_year_a_source_does_not_cover_makes_its_kinds_unsure_on_those_days_only():
    days = ["2032-03-31", "2032-04-01"]
    kinds, pairs = p.uncertainty([outcome("nyfed", covers={"2032-03"}), outcome("ff")], days)
    assert kinds == frozenset() and pairs == {f"{kind}:2032-04-01" for kind in NYFED_KINDS}
    days = ["2032-12-31", "2033-01-01"]
    kinds, pairs = p.uncertainty([outcome("fed", covers={"2032"}), outcome("bea", covers={"2032", "2033"})], days)
    assert pairs == {f"{kind}:2033-01-01" for kind in FOMC_KINDS}
    # A kind already unsure everywhere is not listed day by day as well.
    _, pairs = p.uncertainty([outcome("nyfed", covers={"2032-12"}), outcome("bea", False)], days)
    assert pairs == {f"{kind}:2033-01-01" for kind in NYFED_KINDS - {"GDP", "PCE"}}


def test_unreadable_rows_or_a_gap_make_kinds_unsure():
    days = ["2032-03-24", "2032-04-01"]
    both = frozenset({"2032-03", "2032-04"})
    bad = SourceOutcome(SourceStatus("nyfed", ok=True), bad_rows=(BadRow(3, "x"),), usable=True, covers=both)
    assert p.uncertainty([bad], days) == (NYFED_KINDS, frozenset())  # the unreadable row may be any of them
    gap = SourceOutcome(SourceStatus("nyfed", ok=True), usable=True, covers=both, gaps=frozenset({"CPI:2032-03"}))
    assert p.uncertainty([gap], days) == (frozenset(), {"CPI:2032-03-24"})
    year = SourceOutcome(SourceStatus("bea", ok=True), usable=True, covers=frozenset({"2032"}), gaps=frozenset({"GDP:2032"}))
    assert p.uncertainty([year], days) == (frozenset(), {"GDP:2032-03-24", "GDP:2032-04-01"})


def test_gaps_and_stand_ins_are_worked_out_from_the_events():
    cpi, jolts, nfp = ny(2032, 3, 24, 8, 30), ny(2032, 3, 30, 10, 0), ny(2032, 4, 2, 8, 30)
    events = [source_event("CPI", "nyfed", cpi), source_event("NFP", "nyfed", nfp)]
    assert p.gaps_of({"CPI", "NFP"}, events, ["2032-03", "2032-04"]) == {"NFP:2032-03", "CPI:2032-04"}
    assert p.gaps_of({"CPI", "NFP"}, events, ["2032"]) == frozenset()
    kept = [source_event("CPI", "nyfed", cpi), source_event("JOLTS", "nyfed", jolts), source_event("GDP", "bea", cpi, source_revision="S/1")]
    fresh = [source_event("JOLTS", "nyfed", jolts + 3600)]  # the same kind and day, at another time: it speaks for itself
    stand_ins = p.stand_in(kept, fresh, frozenset({"CPI", "JOLTS", "GDP"}))
    assert [(e.kind, e.scheduled_at, e.source_revision) for e in stand_ins] == [("CPI", cpi, "(earlier answer)"), ("GDP", cpi, "S/1 (earlier answer)")]
    assert p.stand_in(kept, fresh, frozenset({"JOLTS"})) == ()  # only the kinds the new answer is unsure about
    assert p.agreement([e for e in stand_ins if e.kind == "GDP"], cpi, ("bea", "nyfed", "ff")) == "BEA S/1 (earlier answer)"


def test_only_a_main_event_whose_time_an_agency_gave_may_leave_tradepilot():
    assert p.shareable_time("CPI:2032-03-24", "NY Fed, Forex Factory")
    assert p.shareable_time("GDP:2032-03-25", f"BEA {BEA_STAMP}/0 (earlier answer), NY Fed")
    assert p.shareable_time("FOMC_DECISION:2032-03-17", "Fed (earlier answer)")
    assert not p.shareable_time("CPI:2032-03-24", "Forex Factory")
    assert not p.shareable_time("CPI:2032-03-24", None)
    assert not p.shareable_time("CPI:2032-03-24:alt:1400", "NY Fed")
    assert not p.shareable_time("CPI:2032-03-24", "Federal Reserve")


def test_the_error_for_all_sources_failing_names_the_most_common_kind():
    error = p.all_failed([outcome("bea", False, kind="network"), outcome("fed", False, kind="timeout"),
                          outcome("nyfed", False, kind="network"), outcome("ff", False, kind="throttled", retry=120.0)])  # fmt: skip
    assert error.kind == "network" and error.retry_after is None
    assert str(error) == "every calendar source failed (BEA: network, Fed: timeout, NY Fed: network, Forex Factory: throttled)"
    assert [s.name for s in error.sources] == ["bea", "fed", "nyfed", "ff"] and not any(s.ok for s in error.sources)
    tie = p.all_failed([outcome("bea", False, kind="bad_payload"), outcome("ff", False, kind="throttled", retry=300.0)])
    assert tie.kind == "throttled" and tie.retry_after == 300.0  # a tie goes by TELLING; the wait comes along


# --- merge_fetch: no false "removed" ------------------------------------------------------------


def stored(event_id: str, at: int) -> dict[str, Any]:
    event = CalendarEvent(event_id, "official", "x", "USD", nw.HIGH, at, nw.EXACT, nw.SCHEDULED)
    return {"provider": "official", "revisions": [cal._revision(event, 1, 0.0)]}


def test_merge_fetch_adds_no_removed_revision_for_an_unsure_kind_or_day():
    at = utc(2032, 4, 2, 12, 30)
    events = {
        "NFP:2032-04-02": stored("NFP:2032-04-02", at),
        "NFP:2032-04-02:alt:1400": stored("NFP:2032-04-02:alt:1400", at + 5400),
        "CPI:2032-04-02": stored("CPI:2032-04-02", at),
        "FOMC_MINUTES:2032-04-02": stored("FOMC_MINUTES:2032-04-02", at),
        "PPI:2032-04-02": stored("PPI:2032-04-02", at),
    }
    cal.merge_fetch(
        events, (), at - 86400, at + 86400, at - 3600,
        unsure_kinds=frozenset({"FOMC_MINUTES"}), unsure_days=frozenset({"NFP:2032-04-02", "CPI:2032-04-03"}),
    )  # fmt: skip
    status = {event_id: entry["revisions"][-1]["status"] for event_id, entry in events.items()}
    assert status == {
        "NFP:2032-04-02": nw.SCHEDULED, "NFP:2032-04-02:alt:1400": nw.SCHEDULED, "FOMC_MINUTES:2032-04-02": nw.SCHEDULED,
        "CPI:2032-04-02": nw.REMOVED, "PPI:2032-04-02": nw.REMOVED,
    }  # fmt: skip
    assert cal.unsure("CPI:2032-04-02", frozenset(), frozenset({"CPI:2032-04-02"}))
    assert not cal.unsure("12345", frozenset({"CPI"}), frozenset({"CPI:2032-04-02"}))  # a Trading Economics id


# --- the provider with a fake getter ------------------------------------------------------------


def test_one_fetch_reads_the_five_files_and_combines_them():
    web = world()
    start, end = cal.coverage(NOW)
    result = provider(web).fetch(start, end)
    assert web.urls() == [bea.URL, fedboard.URL, nyfed.month_url(2032, 3), nyfed.month_url(2032, 4), forexfactory.URL]
    assert [(call[1], call[3]) for call in web.calls] == [
        (bea.MAX_BYTES, bea.ACCEPT), (fedboard.MAX_BYTES, fedboard.ACCEPT), (nyfed.MAX_BYTES, nyfed.ACCEPT),
        (nyfed.MAX_BYTES, nyfed.ACCEPT), (forexfactory.MAX_BYTES, forexfactory.ACCEPT),
    ]  # fmt: skip
    assert all(call[2] == c.TIMEOUT for call in web.calls)
    summary = [(e.id, e.scheduled_at, e.provider_revision) for e in result.events]
    stamp = f"BEA {BEA_STAMP}"
    assert summary == [
        ("RETAIL:2032-03-23", ny(2032, 3, 23, 8, 30), "NY Fed"),
        ("RETAIL:2032-03-23:alt:1400", ny(2032, 3, 23, 10, 0), "Forex Factory"),
        ("CPI:2032-03-24", ny(2032, 3, 24, 8, 30), "NY Fed, Forex Factory"),
        ("CLAIMS:2032-03-25", ny(2032, 3, 25, 8, 30), "NY Fed, Forex Factory"),
        ("GDP:2032-03-25", ny(2032, 3, 25, 8, 30), f"{stamp}/0, NY Fed, Forex Factory"),
        ("PCE:2032-03-26", ny(2032, 3, 26, 8, 30), f"{stamp}/2, NY Fed, Forex Factory"),
        ("JOLTS:2032-03-30", ny(2032, 3, 30, 10, 0), "NY Fed"),
        ("FOMC_MINUTES:2032-04-07", ny(2032, 4, 7, 14, 0), "Fed"),
    ]
    found = by_id(result.events)
    assert (found["CPI:2032-03-24"].forecast, found["CPI:2032-03-24"].previous) == (0.3, 0.4)
    assert (found["CLAIMS:2032-03-25"].forecast, found["CLAIMS:2032-03-25"].impact) == (None, nw.MEDIUM)
    assert found["FOMC_MINUTES:2032-04-07"].impact == nw.MEDIUM
    assert [(s.name, s.ok, s.published, s.events, s.error_kind) for s in result.sources] == [
        ("bea", True, True, 2, None), ("fed", True, True, 1, None), ("nyfed", True, False, 6, None), ("ff", True, True, 6, None),
    ]  # fmt: skip
    assert result.sources[2].message == "not published yet: 2032-04"
    # April is not published yet: the NY Fed kinds are unsure on its days (New York dates), and only there.
    assert result.unsure_kinds == frozenset()
    april = [f"2032-04-{day:02d}" for day in range(1, 8)]
    assert result.unsure_days == {f"{kind}:{day}" for kind in NYFED_KINDS for day in april}
    assert result.bad_rows == ()


def test_the_provider_is_keyless_and_counts_as_a_network_provider():
    prov = OfficialCalendar()
    assert prov.name == "official" and prov.network is True and prov.not_ready() is None
    assert repr(prov) == "OfficialCalendar()"


def test_a_failed_source_leaves_the_others_and_makes_its_kinds_unsure():
    web = world(ff=CalendarError("nfs.faireconomy.media cannot be reached (network)", kind="network"))
    result = provider(web).fetch(*cal.coverage(NOW))
    ff_status = result.sources[3]
    assert (ff_status.ok, ff_status.error_kind, ff_status.message) == (False, "network", "nfs.faireconomy.media cannot be reached (network)")
    assert result.unsure_kinds == set(p.SOURCE_ORDER)
    found = by_id(result.events)
    assert "RETAIL:2032-03-23:alt:1400" not in found and found["CPI:2032-03-24"].provider_revision == "NY Fed"
    assert found["CPI:2032-03-24"].forecast is None


def test_a_parser_bug_costs_only_its_own_source(monkeypatch: pytest.MonkeyPatch):
    def broken(body: bytes) -> c.SourceRead:
        raise TypeError("a bug")

    monkeypatch.setattr(bea, "parse", broken)
    result = provider(world()).fetch(*cal.coverage(NOW))
    assert (result.sources[0].ok, result.sources[0].error_kind, result.sources[0].message) == (False, "internal", "the BEA reader failed (TypeError)")
    assert result.unsure_kinds == {"GDP", "PCE"}
    assert by_id(result.events)["GDP:2032-03-25"].provider_revision == "NY Fed, Forex Factory"


def test_unreadable_rows_are_passed_on_led_by_their_source():
    bad_page = nyfed_page(2032, 3, {**MARCH, 31: [("Consumer Price Index", "TBA")]})
    result = provider(world(march=bad_page)).fetch(*cal.coverage(NOW))
    assert result.bad_rows and all(isinstance(row, BadRow) for row in result.bad_rows)
    assert result.bad_rows[0].reason == "NY Fed: CPI 2032-03-31: unreadable release time"
    assert result.sources[2].ok and NYFED_KINDS <= result.unsure_kinds  # the unreadable row may be any NY Fed kind


def test_every_source_failing_raises_with_the_list_of_sources():
    down = CalendarError("host cannot be reached (network)", kind="network")
    web = world(bea=down, fed=down, march=down, april=down, ff=CalendarError("too many", kind="throttled", retry_after=90.0))
    with pytest.raises(CalendarError) as caught:
        provider(web).fetch(*cal.coverage(NOW))
    error = caught.value
    assert error.kind == "network" and error.__cause__ is None and error.__context__ is None
    assert [(s.name, s.ok, s.error_kind) for s in error.sources] == [
        ("bea", False, "network"), ("fed", False, "network"), ("nyfed", False, "network"), ("ff", False, "throttled"),
    ]  # fmt: skip


# --- the New York Fed's months -------------------------------------------------------------------


def test_the_next_month_answering_404_is_not_published_yet_not_an_error():
    result = provider(world(april=CalendarError("HTTP 404 from www.newyorkfed.org: no such page", kind="http_404", status=404))).fetch(*cal.coverage(NOW))
    status = result.sources[2]
    assert (status.ok, status.published, status.message) == (True, False, "not published yet: 2032-04")
    assert result.unsure_kinds == frozenset() and "NFP:2032-04-02" in result.unsure_days


def test_the_current_month_not_published_is_a_failure_of_the_new_york_fed():
    result = provider(world(march=NOT_FOUND)).fetch(*cal.coverage(NOW))
    status = result.sources[2]
    assert (status.ok, status.error_kind) == (False, "not_published")
    assert status.message.startswith("the New York Fed has not published the current month (2032-03)")
    assert NYFED_KINDS <= result.unsure_kinds
    result = provider(world(march=CalendarError("HTTP 404 from www.newyorkfed.org: no such page", kind="http_404", status=404))).fetch(
        *cal.coverage(NOW)
    )
    assert (result.sources[2].ok, result.sources[2].error_kind) == (False, "http_404")


def test_a_published_next_month_is_read_too_and_covers_its_days():
    result = provider(world(april=nyfed_page(2032, 4, APRIL))).fetch(*cal.coverage(NOW))
    assert result.sources[2].published is True and result.unsure_days == frozenset()
    assert by_id(result.events)["NFP:2032-04-02"].scheduled_at == ny(2032, 4, 2, 8, 30)


def test_one_month_page_failing_keeps_the_other_months_events():
    result = provider(world(april=CalendarError("the New York Fed page has no calendar table", kind="bad_payload"))).fetch(*cal.coverage(NOW))
    status = result.sources[2]
    assert (status.ok, status.error_kind, status.events) == (False, "bad_payload", 6)
    assert "JOLTS:2032-03-30" in by_id(result.events) and NYFED_KINDS <= result.unsure_kinds


def test_a_month_that_has_ended_is_not_asked_for():
    now = utc(2032, 4, 2, 12)  # the coverage starts 2032-04-01 00:00 UTC, still 2032-03-31 in New York
    web = world(april=nyfed_page(2032, 4, APRIL))
    result = provider(web, now).fetch(*cal.coverage(now))
    assert nyfed.month_url(2032, 3) not in web.urls() and nyfed.month_url(2032, 4) in web.urls()
    status = result.sources[2]
    assert (status.ok, status.published, status.error_kind, status.message) == (True, True, None, "ended, not asked: 2032-03")
    assert all(unsure_on(result, kind, "2032-03-31") for kind in NYFED_KINDS)  # its days still say nothing
    assert not any(unsure_on(result, kind, "2032-04-02") for kind in NYFED_KINDS)


def test_a_published_month_that_lists_none_of_its_releases_is_a_failure(tmp_path: Path):
    clock = Clock(NOW)
    web = world(ff=FF_QUIET)
    svc = service(OfficialCalendar(get=web, clock=clock), tmp_path, clock)
    svc.refresh()
    before = statuses(svc)
    web.answers[nyfed.month_url(2032, 3)] = nyfed_page(2032, 3, {})  # the day grid, but not one release
    result = provider(web).fetch(*cal.coverage(NOW))
    status = result.sources[2]
    assert (status.ok, status.error_kind) == (False, "bad_payload")
    assert status.message.startswith("the New York Fed page for 2032-03 lists none of its usual releases")
    assert NYFED_KINDS <= result.unsure_kinds
    clock.now += 3 * 3600
    assert svc.refresh() is True
    assert removed_now(svc, before) == []
    assert last(svc, "CPI:2032-03-24")["provider_revision"] == "NY Fed (earlier answer)"


def test_a_kind_a_published_month_lists_nowhere_is_unsure_on_that_months_days(tmp_path: Path):
    clock = Clock(NOW)
    web = world(ff=FF_QUIET)
    svc = service(OfficialCalendar(get=web, clock=clock), tmp_path, clock)
    svc.refresh()
    before = statuses(svc)
    web.answers[nyfed.month_url(2032, 3)] = nyfed_page(2032, 3, {**MARCH, 24: [("CPI", "08:30")]})  # a title no kind knows
    result = provider(web).fetch(*cal.coverage(NOW))
    status = result.sources[2]
    assert (status.ok, status.error_kind) == (True, None) and "2032-03 lists no CPI" in status.message
    assert "CPI" not in result.unsure_kinds and unsure_on(result, "CPI", "2032-03-24")
    assert not unsure_on(result, "PPI", "2032-03-24")  # March lists PPI (on the 11th)
    clock.now += 3 * 3600
    assert svc.refresh() is True
    assert removed_now(svc, before) == []


def test_a_kind_bea_or_the_fed_lists_nowhere_in_a_year_of_the_range_is_unsure_that_year():
    only_pce = ics(("Personal Income and Outlays\\, February 2032", "20320326T123000Z", "ex-2", BEA_STAMP, 2))
    no_minutes = fed_json(("FOMC Meeting", "2032-03", "17", "2:00 p.m."), ("FOMC Press Conference", "2032-03", "17", "2:30 p.m."))
    result = provider(world(bea=only_pce, fed=no_minutes)).fetch(*cal.coverage(NOW))
    assert result.sources[0].ok and result.sources[1].ok
    assert unsure_on(result, "GDP", "2032-03-25") and not unsure_on(result, "PCE", "2032-03-26")
    assert unsure_on(result, "FOMC_MINUTES", "2032-04-07") and not unsure_on(result, "FOMC_DECISION", "2032-03-31")


def test_a_row_a_source_cannot_read_makes_its_kinds_unsure_and_removes_nothing(tmp_path: Path):
    def fed(decision_time: str) -> bytes:
        return fed_json(
            ("FOMC Meeting", "2032-03", "31", decision_time), ("FOMC Press Conference", "2032-03", "31", "2:30 p.m."),
            ("FOMC Minutes", "2032-04", "7", "2:00 p.m."),
        )  # fmt: skip

    clock = Clock(NOW)
    web = world(fed=fed("2:00 p.m."), ff=FF_QUIET)
    svc = service(OfficialCalendar(get=web, clock=clock), tmp_path, clock)
    svc.refresh()
    before = statuses(svc)
    assert before["CPI:2032-03-24"] == before["FOMC_DECISION:2032-03-31"] == nw.SCHEDULED
    # The NY Fed writes CPI's time as "(TBA)" and the Fed leaves the decision's time empty: rows they cannot
    # read, which Forex Factory does not list either. Absent from the answer, but not gone.
    web.answers[nyfed.month_url(2032, 3)] = nyfed_page(2032, 3, {**MARCH, 24: [("Consumer Price Index", "TBA")]})
    web.answers[fedboard.URL] = fed("")
    result = provider(web).fetch(*cal.coverage(NOW))
    assert NYFED_KINDS | FOMC_KINDS <= result.unsure_kinds and [s.ok for s in result.sources] == [True] * 4
    assert "CPI:2032-03-24" not in by_id(result.events)  # without a kept answer (a new provider)
    clock.now += 3 * 3600
    assert svc.refresh() is True
    assert {row["reason"] for row in svc.block()["bad_rows"]} == {"Fed: no time", "NY Fed: CPI 2032-03-24: unreadable release time"}
    assert removed_now(svc, before) == []
    assert (last(svc, "CPI:2032-03-24")["scheduled_at"], last(svc, "CPI:2032-03-24")["provider_revision"]) == (
        ny(2032, 3, 24, 8, 30), "NY Fed (earlier answer)",
    )  # fmt: skip
    assert last(svc, "FOMC_DECISION:2032-03-31")["provider_revision"] == "Fed (earlier answer)"


def test_the_main_time_stays_while_its_source_says_nothing_for_sure_and_another_disagrees(tmp_path: Path):
    cpi_0830, cpi_1000 = ny(2032, 3, 24, 8, 30), ny(2032, 3, 24, 10, 0)
    clock = Clock(utc(2032, 3, 22, 15))  # Monday; CPI comes on Wednesday
    web = world(ff=ff_json(("CPI m/m", "2032-03-24T10:00:00-04:00", "0.3%", "0.4%")))  # Forex Factory says 10:00
    svc = service(OfficialCalendar(get=web, clock=clock), tmp_path, clock)
    svc.refresh()
    assert (last(svc, "CPI:2032-03-24")["scheduled_at"], last(svc, "CPI:2032-03-24:alt:1400")["scheduled_at"]) == (cpi_0830, cpi_1000)

    def known_at_0830() -> list[str]:
        return [w.event_id for w in nw.windows_at(svc.windows(), cpi_0830 + 60, known_at=clock.now)]

    assert known_at_0830() == ["CPI:2032-03-24"]
    for march in (
        CalendarError("www.newyorkfed.org cannot be reached (network)", kind="network"),  # the page fails
        nyfed_page(2032, 3, {**MARCH, 24: [("Consumer Price Index", "TBA")]}),  # a row it cannot read
        nyfed_page(2032, 3, {**MARCH, 24: [("CPI", "08:30")]}),  # a renamed title: a gap in March
    ):
        web.answers[nyfed.month_url(2032, 3)] = march
        clock.now += 3 * 3600
        assert svc.refresh() is True
        assert len(svc._events["CPI:2032-03-24"]["revisions"]) == 1  # never moved to Forex Factory's 10:00
        assert last(svc, "CPI:2032-03-24")["provider_revision"] == "NY Fed (earlier answer)"
        assert last(svc, "CPI:2032-03-24:alt:1400")["status"] == nw.SCHEDULED
        assert known_at_0830() == ["CPI:2032-03-24"]  # the window at the official time is still known
    assert "stands in for" in svc.block()["sources"][2]["message"]
    web.answers[nyfed.month_url(2032, 3)] = nyfed_page(2032, 3, MARCH)
    clock.now += 3 * 3600
    svc.refresh()
    assert last(svc, "CPI:2032-03-24")["provider_revision"] == "NY Fed" and len(svc._events["CPI:2032-03-24"]["revisions"]) == 1


def test_a_kind_is_kept_from_an_answer_that_was_sure_about_it_even_if_unsure_about_others():
    start, end = cal.coverage(utc(2032, 3, 22, 15))
    clock = Clock(utc(2032, 3, 22, 15))
    sparse = nyfed_page(2032, 3, {24: [("Consumer Price Index", "08:30")]})  # every other NY Fed kind is a gap
    web = world(march=sparse, ff=ff_json(("CPI m/m", "2032-03-24T10:00:00-04:00", "0.3%", "0.4%")))
    prov = OfficialCalendar(get=web, clock=clock)
    first = prov.fetch(start, end)
    assert unsure_on(first, "NFP", "2032-03-24") and not unsure_on(first, "CPI", "2032-03-24")
    web.answers[nyfed.month_url(2032, 3)] = CalendarError("www.newyorkfed.org cannot be reached (network)", kind="network")
    clock.now += 3 * 3600
    found = by_id(prov.fetch(start, end).events)
    assert (found["CPI:2032-03-24"].scheduled_at, found["CPI:2032-03-24"].provider_revision) == (ny(2032, 3, 24, 8, 30), "NY Fed (earlier answer)")
    assert found["CPI:2032-03-24:alt:1400"].provider_revision == "Forex Factory"


def test_a_clean_answer_stands_in_for_at_most_three_days_and_not_after_a_restart():
    start, end = cal.coverage(utc(2032, 3, 22, 15))
    clock = Clock(utc(2032, 3, 22, 15))
    web = world(ff=ff_json(("CPI m/m", "2032-03-24T10:00:00-04:00", "0.3%", "0.4%")))
    prov = OfficialCalendar(get=web, clock=clock)
    prov.fetch(start, end)
    web.answers[nyfed.month_url(2032, 3)] = CalendarError("www.newyorkfed.org cannot be reached (network)", kind="network")
    web.answers[bea.URL] = CalendarError("www.bea.gov cannot be reached (timeout)", kind="timeout")
    clock.now += p.CARRY_SECONDS
    result = prov.fetch(start, end)
    found = by_id(result.events)
    assert (found["CPI:2032-03-24"].scheduled_at, found["CPI:2032-03-24"].provider_revision) == (ny(2032, 3, 24, 8, 30), "NY Fed (earlier answer)")
    assert found["GDP:2032-03-25"].provider_revision == f"BEA {BEA_STAMP}/0 (earlier answer), NY Fed (earlier answer)"
    assert (result.sources[0].ok, result.sources[0].error_kind) == (False, "timeout")
    assert result.sources[0].message.endswith("stands in for 2 events")  # its GDP and PCE (the third is a look-alike)
    assert result.sources[2].events == 0 and {"GDP", "PCE"} | NYFED_KINDS <= result.unsure_kinds  # still failed
    clock.now += 1
    later = by_id(prov.fetch(start, end).events)
    assert (later["CPI:2032-03-24"].scheduled_at, later["CPI:2032-03-24"].provider_revision) == (ny(2032, 3, 24, 10, 0), "Forex Factory")
    assert "GDP:2032-03-25" not in later
    # After a restart nothing is kept: the documented limit.
    fresh = by_id(OfficialCalendar(get=web, clock=Clock(utc(2032, 3, 22, 16))).fetch(start, end).events)
    assert fresh["CPI:2032-03-24"].provider_revision == "Forex Factory"


def test_at_most_two_month_pages_are_asked_and_the_rest_is_unsure():
    web = world()
    result = provider(web).fetch(utc(2032, 3, 20), utc(2032, 5, 3))
    assert [u for u in web.urls() if "newyorkfed" in u] == [nyfed.month_url(2032, 3), nyfed.month_url(2032, 4)]
    assert "not asked: 2032-05" in result.sources[2].message
    assert "CPI:2032-05-01" in result.unsure_days and "CPI:2032-04-15" in result.unsure_days


# --- Forex Factory at most once an hour ---------------------------------------------------------


def test_forex_factory_is_asked_at_most_once_an_hour():
    web = world()
    clock = Clock(NOW)
    prov = OfficialCalendar(get=web, clock=clock)
    prov.fetch(*cal.coverage(NOW))
    clock.now += 900
    again = prov.fetch(*cal.coverage(NOW))
    assert web.urls().count(forexfactory.URL) == 1
    assert again.sources[3].ok and again.sources[3].message == "asked at most once an hour: the answer of 1500 UTC is used again"
    assert "RETAIL:2032-03-23:alt:1400" in by_id(again.events)  # its answer still counts
    clock.now = NOW + 3600
    prov.fetch(*cal.coverage(NOW))
    assert web.urls().count(forexfactory.URL) == 2


def test_after_a_failed_forex_factory_request_it_waits_the_hour_without_its_data():
    web = world(ff=CalendarError("nfs.faireconomy.media cannot be reached (timeout)", kind="timeout"))
    clock = Clock(NOW)
    prov = OfficialCalendar(get=web, clock=clock)
    prov.fetch(*cal.coverage(NOW))
    clock.now += 900
    result = prov.fetch(*cal.coverage(NOW))
    assert web.urls().count(forexfactory.URL) == 1
    assert (result.sources[3].ok, result.sources[3].error_kind) == (False, "skipped")
    assert result.unsure_kinds == set(p.SOURCE_ORDER)


def test_a_failed_forex_factory_request_keeps_its_last_good_answer_for_the_hour():
    web = world()
    clock = Clock(NOW)
    prov = OfficialCalendar(get=web, clock=clock)
    prov.fetch(*cal.coverage(NOW))  # a good answer
    clock.now = NOW + 3600
    web.answers[forexfactory.URL] = CalendarError("nfs.faireconomy.media cannot be reached (timeout)", kind="timeout")
    failed = prov.fetch(*cal.coverage(NOW))
    assert (failed.sources[3].ok, failed.sources[3].error_kind) == (False, "timeout")
    clock.now = NOW + 3600 + 900  # inside the hour after the failed ask: the good answer is used again
    again = prov.fetch(*cal.coverage(NOW))
    assert web.urls().count(forexfactory.URL) == 2
    assert again.sources[3].ok
    assert "RETAIL:2032-03-23:alt:1400" in by_id(again.events)


def test_forex_factory_is_not_asked_again_before_the_retry_after_of_its_429():
    throttled = CalendarError("HTTP 429 from nfs.faireconomy.media: too many requests", kind="throttled", status=429, retry_after=7200.0)
    web = world(ff=throttled)
    clock = Clock(NOW)
    prov = OfficialCalendar(get=web, clock=clock)
    prov.fetch(*cal.coverage(NOW))
    clock.now += 3600  # past the hourly limit, inside the two hours it asked for
    result = prov.fetch(*cal.coverage(NOW))
    assert web.urls().count(forexfactory.URL) == 1
    assert (result.sources[3].ok, result.sources[3].error_kind) == (False, "skipped")
    assert result.sources[3].message == "Forex Factory asked to wait until 2032-03-24 17:00 UTC"
    clock.now = NOW + 7200
    prov.fetch(*cal.coverage(NOW))
    assert web.urls().count(forexfactory.URL) == 2


# --- the service around it ------------------------------------------------------------------------


def test_one_refresh_counts_one_request_against_the_daily_cap(tmp_path: Path):
    web = world()
    clock = Clock(NOW)
    svc = service(provider(web), tmp_path, clock)
    assert svc.refresh() is True
    block = svc.block()
    assert len(web.calls) == 5 and block["requests_today"] == 1 and block["max_requests_per_day"] == 12
    assert block["status"] == cal.READY and block["provider"] == "official"


def test_the_sources_list_is_in_block_and_survives_the_cache(tmp_path: Path):
    clock = Clock(NOW)
    svc = service(provider(world()), tmp_path, clock)
    svc.refresh()
    sources = svc.block()["sources"]
    assert sources == [
        {"name": "bea", "ok": True, "published": True, "events": 2, "error_kind": None, "message": None},
        {"name": "fed", "ok": True, "published": True, "events": 1, "error_kind": None, "message": None},
        {"name": "nyfed", "ok": True, "published": False, "events": 6, "error_kind": None, "message": "not published yet: 2032-04"},
        {"name": "ff", "ok": True, "published": True, "events": 6, "error_kind": None, "message": None},
    ]
    reloaded = service(provider(world()), tmp_path, clock)
    assert reloaded.block()["sources"] == sources and len(reloaded.block()["events"]) == len(svc.block()["events"])


def test_a_cache_without_a_sources_list_or_with_a_broken_one_still_loads(tmp_path: Path):
    clock = Clock(NOW)
    svc = service(provider(world()), tmp_path, clock)
    svc.refresh()
    path = tmp_path / "calendar_cache.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    count = len(svc.block()["events"])
    del data["sources"]  # a cache written before the official provider existed
    path.write_text(json.dumps(data), encoding="utf-8")
    old = service(provider(world()), tmp_path, clock)
    assert old.status() == cal.READY and old.block()["sources"] is None and len(old.block()["events"]) == count
    data["sources"] = [{"name": "bea", "ok": "yes"}]
    path.write_text(json.dumps(data), encoding="utf-8")
    odd = service(provider(world()), tmp_path, clock)
    assert odd.status() == cal.READY and odd.block()["sources"] is None and len(odd.block()["events"]) == count


def test_one_source_providers_show_no_sources_list(tmp_path: Path):
    clock = Clock(NOW)
    svc = service(FakeCalendar([CalendarEvent("ev1", "fake", "x", "USD", nw.HIGH, NOW + 3600, nw.EXACT, nw.SCHEDULED)]), tmp_path, clock)
    assert svc.block()["sources"] is None
    svc.refresh()
    assert svc.block()["sources"] is None and svc.block()["events"][0]["id"] == "ev1"
    assert FetchResult(()).sources == () and FetchResult(()).unsure_kinds == frozenset() and FetchResult(()).unsure_days == frozenset()


def test_a_failed_source_gives_no_removed_revision_until_the_event_is_really_gone(tmp_path: Path):
    clock = Clock(NOW)
    web = world()
    svc = service(OfficialCalendar(get=web, clock=clock), tmp_path, clock)
    svc.refresh()
    assert last(svc, "CPI:2032-03-24")["status"] == nw.SCHEDULED
    # Forex Factory fails and the NY Fed moves CPI to the 31st: Forex Factory could still list the 24th,
    # so nothing is removed.
    moved_cpi = {**{day: rows for day, rows in MARCH.items() if day != 24}, 31: [("Consumer Price Index", "08:30")]}
    web.answers[nyfed.month_url(2032, 3)] = nyfed_page(2032, 3, moved_cpi)
    web.answers[forexfactory.URL] = CalendarError("nfs.faireconomy.media cannot be reached (network)", kind="network")
    clock.now += 3 * 3600
    assert svc.refresh() is True
    assert last(svc, "CPI:2032-03-24")["status"] == nw.SCHEDULED
    assert last(svc, "RETAIL:2032-03-23:alt:1400")["status"] == nw.SCHEDULED  # its source failed: kept
    assert [s["ok"] for s in svc.block()["sources"]] == [True, True, True, False]
    # Both answer again and neither lists CPI: now it is removed.
    web.answers[forexfactory.URL] = ff_json(
        ("Retail Sales m/m", "2032-03-23T10:00:00-04:00", "0.5%", "0.1%"),
        ("Unemployment Claims", "2032-03-25T08:30:00-04:00", "215K", "220K"),
    )
    clock.now += 3 * 3600
    assert svc.refresh() is True
    assert last(svc, "CPI:2032-03-24")["status"] == nw.REMOVED
    assert last(svc, "CPI:2032-03-31")["status"] == nw.SCHEDULED
    assert last(svc, "RETAIL:2032-03-23:alt:1400")["status"] == nw.SCHEDULED
    assert last(svc, "GDP:2032-03-25")["status"] == nw.SCHEDULED  # still listed by BEA and the NY Fed


def test_an_unpublished_month_keeps_its_days_events_but_a_covered_day_can_lose_one(tmp_path: Path):
    clock = Clock(NOW)
    web = world(april=nyfed_page(2032, 4, APRIL))
    svc = service(OfficialCalendar(get=web, clock=clock), tmp_path, clock)
    svc.refresh()
    assert last(svc, "NFP:2032-04-02")["status"] == nw.SCHEDULED
    # The April page is gone again, and JOLTS moved from the 30th to the 31st on the March page.
    web.answers[nyfed.month_url(2032, 4)] = NOT_FOUND
    moved_jolts = {**{day: rows for day, rows in MARCH.items() if day != 30}, 31: [("JOLTS", "10:00")]}
    web.answers[nyfed.month_url(2032, 3)] = nyfed_page(2032, 3, moved_jolts)
    clock.now += 3 * 3600
    assert svc.refresh() is True
    assert last(svc, "NFP:2032-04-02")["status"] == nw.SCHEDULED  # its month says nothing now
    assert last(svc, "JOLTS:2032-03-30")["status"] == nw.REMOVED  # March is published and no longer lists it
    assert last(svc, "JOLTS:2032-03-31")["status"] == nw.SCHEDULED


def test_all_sources_failing_keeps_the_snapshot_and_backs_off(tmp_path: Path):
    clock = Clock(NOW)
    web = world()
    svc = service(OfficialCalendar(get=web, clock=clock), tmp_path, clock)
    svc.refresh()
    before = svc.block()["events"]
    down = CalendarError("host cannot be reached (network)", kind="network")
    for url in list(web.answers):
        web.answers[url] = down
    clock.now += 3 * 3600
    assert svc.refresh() is False
    block = svc.block()
    assert block["status"] == cal.READY and block["events"] == before  # the old snapshot, no "removed"
    assert block["error"]["kind"] == "network" and block["error"]["message"].startswith("every calendar source failed (")
    assert [(s["name"], s["ok"], s["error_kind"]) for s in block["sources"]] == [
        ("bea", False, "network"), ("fed", False, "network"), ("nyfed", False, "network"), ("ff", False, "network"),
    ]  # fmt: skip
    assert svc.next_due() == clock.now + cal.NETWORK_RETRY_FIRST
    assert block["requests_today"] == 2
    reloaded = service(provider(world()), tmp_path, clock)  # the failed list is cached too
    assert [s["ok"] for s in reloaded.block()["sources"]] == [False, False, False, False]


# --- settings and make_calendar ---------------------------------------------------------------------


def test_make_calendar_builds_the_official_provider_with_a_three_hour_refresh(tmp_path: Path):
    settings = Settings(_env_file=None, calendar_provider="official", calendar_cache_path=str(tmp_path / "cache.json"))
    svc = make_calendar(settings)
    assert isinstance(svc.provider, OfficialCalendar) and svc.provider_name == "official"
    assert svc.refresh_seconds == 3 * 3600.0 and refresh_hours(settings) == 3.0
    assert refresh_hours(Settings(_env_file=None, calendar_provider="official", calendar_refresh_hours=0.25)) == 1.0
    assert refresh_hours(Settings(_env_file=None, calendar_provider="official", calendar_refresh_hours=6)) == 6.0
    defaults = Settings(_env_file=None)
    assert (defaults.calendar_provider, defaults.news_filter_mode) == ("off", "shadow")


# --- the parsers' own synthetic fixture files, together -------------------------------------------


def test_the_fixture_files_read_together_through_the_provider():
    ff_week = json.dumps([
        {"title": "Non-Farm Employment Change", "country": "USD", "date": "2030-03-08T08:30:00-05:00", "impact": "High", "forecast": "150K", "previous": "140K"},
        {"title": "Unemployment Rate", "country": "USD", "date": "2030-03-08T08:30:00-05:00", "impact": "High", "forecast": "4.0%", "previous": "4.1%"},
    ]).encode("utf-8")  # fmt: skip
    web = Web({
        bea.URL: (FIXTURES / "bea.ics").read_bytes(),
        fedboard.URL: (FIXTURES / "fed_calendar.json").read_bytes(),
        nyfed.month_url(2030, 3): (FIXTURES / "nyfed_month.html").read_bytes(),
        forexfactory.URL: ff_week,
    })  # fmt: skip
    start, end = utc(2030, 3, 1, 12), utc(2030, 3, 29, 12)
    result = OfficialCalendar(get=web, clock=Clock(utc(2030, 3, 10, 12))).fetch(start, end)
    assert [s.ok for s in result.sources] == [True, True, True, True]
    found = by_id(result.events)
    assert found["NFP:2030-03-08"].scheduled_at == ny(2030, 3, 8, 8, 30)
    assert found["NFP:2030-03-08"].provider_revision == "NY Fed, Forex Factory"
    assert found["CPI:2030-03-12"].scheduled_at == ny(2030, 3, 12, 8, 30)  # summer time from 2030-03-10
    assert found["GDP:2030-03-28"].provider_revision == "NY Fed"  # BEA's fixture lists no March release
    # The Fed's fixture lists only 2031 (and has an unreadable row): the FOMC kinds are unsure on every day.
    days = p.new_york_days(start, end)
    assert all(unsure_on(result, kind, day) for kind in FOMC_KINDS for day in days)
    assert not any(unsure_on(result, kind, day) for kind in ("NFP", "GDP") for day in days)


# --- Forex Factory's data stays inside TradePilot ---------------------------------------------------


def test_forex_factory_data_never_reaches_the_ai_digest(tmp_path: Path):
    from backend.app.news import digest as dg

    assert dg.OFFICIAL_PROVIDER == p.NAME
    slot = utc(2032, 3, 22, 15)
    clock = Clock(slot)
    ff = ff_json(
        ("Retail Sales m/m", "2032-03-23T10:00:00-04:00", "0.7%", "0.6%"),  # not the NY Fed's 08:30: an alt time
        ("PPI m/m", "2032-03-23T08:30:00-04:00", "0.8%", "0.9%"),  # a release only Forex Factory lists that day
    )
    svc = service(OfficialCalendar(get=world(ff=ff), clock=clock), tmp_path, clock)
    svc.refresh()
    rows = {row["id"]: row for row in svc.events_between(slot - dg.EVENT_LOOKBACK, slot + dg.RISK_AHEAD)}
    assert rows["RETAIL:2032-03-23"]["forecast"] == 0.7  # shown on TradePilot's own page
    assert rows["RETAIL:2032-03-23"]["provider_revision"] == "NY Fed"
    assert rows["PPI:2032-03-23"]["provider_revision"] == "Forex Factory" and "RETAIL:2032-03-23:alt:1400" in rows
    data = dg.build_input(slot, [], list(rows.values()))
    assert [(item.id, item.detail) for item in data.items] == [("U:RETAIL:2032-03-23", {"currency": "USD"})]
    text = dg.prompt_text(data)
    assert '"forecast"' not in text and '"previous"' not in text and "0.7" not in text and "PPI" not in text
