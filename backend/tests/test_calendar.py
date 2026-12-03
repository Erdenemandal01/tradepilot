"""The economic calendar (Phase 5): CSV provider, Trading Economics adapter, the service around them.

No test talks to a real service. The Trading Economics answers are the
fixture backend/tests/fixtures/tradingeconomics_calendar.json, written by hand
in the shape the official schema page documents
(https://docs.tradingeconomics.com/economic_calendar/schema/); nothing in it
was recorded from the real service (a keyless request was refused with 401 on
2026-11-24, and no key was used).
"""

from __future__ import annotations

import calendar as stdcal
import io
import json
import logging
import os
from email.message import Message
from pathlib import Path
from urllib.error import HTTPError

import pytest
from pydantic import SecretStr

from backend.app.core import newswindow as nw
from backend.app.datasource import http
from backend.app.datasource.base import DataSourceError
from backend.app.news import base, calendar as cal
from backend.app.news.base import CalendarError, CalendarEvent
from backend.app.news.csv_provider import CsvCalendar, parse_csv
from backend.app.news.fake import FakeCalendar
from backend.app.news.tradingeconomics import BASE_URL, TradingEconomicsCalendar, parse_events

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SENTINEL = "SENTINEL-calendar-key-7f3a:9b2c"  # never a real key; must never leave the provider
DEC = stdcal.timegm((2026, 12, 1, 0, 0, 0))
YEAR = (DEC - 400 * 86400, DEC + 400 * 86400)


def utc(*parts: int) -> int:
    return stdcal.timegm((*parts, 0)[:6] if len(parts) == 5 else parts)


class Clock:
    def __init__(self, now: float) -> None:
        self.now = float(now)

    def __call__(self) -> float:
        return self.now


def event(event_id: str = "ev1", at: int = DEC + 3 * 86400, **changes) -> CalendarEvent:
    values = dict(
        id=event_id, provider="fake", name="Nonfarm Payrolls", currency="USD", impact=nw.HIGH, scheduled_at=at,
        time_precision=nw.EXACT, status=nw.SCHEDULED,
    )  # fmt: skip
    values.update(changes)
    return CalendarEvent(**values)


def service(provider, tmp_path, clock, **options) -> cal.CalendarService:
    values = dict(cache_path=tmp_path / "calendar_cache.json", refresh_seconds=6 * 3600, max_requests_per_day=12, clock=clock)
    values.update(options)
    return cal.CalendarService(provider, **values)


# --- parsing times -------------------------------------------------------------------------------


def test_iso_times_with_z_or_an_offset_are_utc_seconds():
    assert base.parse_time("2026-12-04T13:30:00Z") == utc(2026, 12, 4, 13, 30, 0)
    assert base.parse_time("2026-12-04T21:30:00+08:00") == utc(2026, 12, 4, 13, 30, 0)


def test_new_york_times_with_their_offset_cross_daylight_saving_correctly():
    # US daylight saving began 2026-03-08: 08:30 New York is 13:30 UTC before, 12:30 UTC after.
    assert base.parse_time("2026-03-06T08:30:00-05:00") == utc(2026, 3, 6, 13, 30, 0)
    assert base.parse_time("2026-03-13T08:30:00-04:00") == utc(2026, 3, 13, 12, 30, 0)
    # And it ended 2026-11-01.
    assert base.parse_time("2026-11-06T08:30:00-05:00") == utc(2026, 11, 6, 13, 30, 0)


@pytest.mark.parametrize("text", ["2026-12-04T13:30:00", "2026-12-04", "", "tomorrow", "2026-13-01T00:00:00Z"])
def test_a_time_without_z_or_offset_or_that_is_not_iso_is_refused(text):
    with pytest.raises(ValueError):
        base.parse_time(text)


def test_numbers_are_plain_or_null():
    assert base.parse_number("0.3%") == 0.3 and base.parse_number("-1.5") == -1.5 and base.parse_number(64) == 64.0
    for text in ("", None, "$-70.5B", "64K", "n/a", float("nan"), True):
        assert base.parse_number(text) is None


# --- CSV ----------------------------------------------------------------------------------------


def test_the_fixture_csv_parses_with_its_bad_rows_reported():
    result = CsvCalendar(FIXTURES / "calendar_fixture.csv").fetch(*YEAR)
    by_id = {e.id: e for e in result.events}
    assert set(by_id) == {
        "TEST-NFP-2026-12", "TEST-CPI-2026-12", "TEST-FOMC-2026-12", "TEST-PPI-2026-12", "TEST-ECB-2026-12",
        "TEST-GDP-2026-12", "TEST-PCE-2026-12", "TEST-CPI-2027-03",
    }  # fmt: skip
    assert [(row.line, row.reason.split(":")[0]) for row in result.bad_rows] == [(10, "scheduled_at"), (11, "impact must be high, medium or low")]
    assert by_id["TEST-CPI-2026-12"].scheduled_at == utc(2026, 12, 10, 13, 30, 0)  # -05:00
    assert by_id["TEST-CPI-2027-03"].scheduled_at == utc(2027, 3, 16, 12, 30, 0)  # -04:00
    nfp = by_id["TEST-NFP-2026-12"]
    assert (nfp.forecast, nfp.previous, nfp.actual, nfp.currency) == (50.0, 64.0, None, "USD")
    assert nfp.source_url == "https://www.bls.gov/schedule/news_release/empsit.htm"
    assert by_id["TEST-PCE-2026-12"].time_precision == nw.ESTIMATED
    opens = {e.id for e in result.events if nw.opens_window(_rev(e))}
    assert opens == {"TEST-NFP-2026-12", "TEST-CPI-2026-12", "TEST-FOMC-2026-12", "TEST-CPI-2027-03"}


def _rev(e: CalendarEvent) -> nw.EventRevision:
    return nw.EventRevision(e.id, 1, e.scheduled_at, e.impact, e.currency, e.status, e.time_precision, 0.0)


def test_csv_rows_outside_the_range_are_left_out():
    result = CsvCalendar(FIXTURES / "calendar_fixture.csv").fetch(utc(2026, 12, 4, 0, 0, 0), utc(2026, 12, 5, 0, 0, 0))
    assert [e.id for e in result.events] == ["TEST-NFP-2026-12"]


@pytest.mark.parametrize(
    "row, reason",
    [
        ("a1,X,USD,high,2026-12-04T13:30:00,scheduled,", "scheduled_at"),
        ("a1,X,US,high,2026-12-04T13:30:00Z,scheduled,", "currency"),
        ("a1,X,USD,huge,2026-12-04T13:30:00Z,scheduled,", "impact"),
        ("a1,X,USD,high,2026-12-04T13:30:00Z,maybe,", "status"),
        ("a1,X,USD,high,2026-12-04T13:30:00Z,removed,", "status"),
        ("a1,X,USD,high,2026-12-04T13:30:00Z,scheduled,http://example.com", "source_url"),
        ("a1,X,USD,high,2026-12-04T13:30:00Z,scheduled,javascript:alert(1)", "source_url"),
        ("a 1,X,USD,high,2026-12-04T13:30:00Z,scheduled,", "id"),
        (",X,USD,high,2026-12-04T13:30:00Z,scheduled,", "id"),
        ("a1,,USD,high,2026-12-04T13:30:00Z,scheduled,", "name"),
        ("a1,X,USD,high,2026-12-04T13:30:00Z,scheduled,,soon", "time_precision"),
        ("a1,X,USD,high,2026-12-04T13:30:00Z,scheduled,,exact,big", "actual"),
        ("a1,X,USD,high,2026-12-04T13:30:00Z,scheduled,,exact,,,,extra", "more cells"),
    ],
)
def test_a_bad_csv_row_is_reported_never_guessed(row, reason):
    header = "id,name,currency,impact,scheduled_at,status,source_url,time_precision,actual,forecast,previous\n"
    result = parse_csv(header + row + "\nok1,Fine,USD,high,2026-12-04T15:00:00Z,scheduled,\n", *YEAR)
    assert [e.id for e in result.events] == ["ok1"]
    assert len(result.bad_rows) == 1 and result.bad_rows[0].line == 2 and reason in result.bad_rows[0].reason


def test_a_duplicate_id_keeps_the_first_row_and_reports_the_second():
    header = "id,name,currency,impact,scheduled_at,status,source_url\n"
    text = header + "a,One,USD,high,2026-12-04T13:30:00Z,scheduled,\na,Two,USD,high,2026-12-05T13:30:00Z,scheduled,\n"
    result = parse_csv(text, *YEAR)
    assert [e.name for e in result.events] == ["One"] and "twice" in result.bad_rows[0].reason


def test_the_optional_columns_may_be_absent_and_precision_is_then_exact():
    header = "source_url,status,scheduled_at,impact,currency,name,id\n"  # any order
    result = parse_csv(header + ",scheduled,2026-12-04T13:30:00Z,HIGH,usd,Payrolls,p1\n", *YEAR)
    (only,) = result.events
    assert (only.time_precision, only.impact, only.currency) == (nw.EXACT, nw.HIGH, "USD")


def test_a_csv_without_the_required_header_or_file_is_an_error(tmp_path):
    with pytest.raises(CalendarError) as missing_column:
        parse_csv("id,name,currency,impact,scheduled_at,status\n", *YEAR)
    assert missing_column.value.kind == "bad_file" and "source_url" in str(missing_column.value)
    with pytest.raises(CalendarError) as no_file:
        CsvCalendar(tmp_path / "none.csv").fetch(*YEAR)
    assert no_file.value.kind == "file_missing"


# --- Trading Economics ---------------------------------------------------------------------------


def fixture_answer() -> list:
    return json.loads((FIXTURES / "tradingeconomics_calendar.json").read_text(encoding="utf-8"))


def test_the_documented_fields_map_as_the_schema_says():
    result = parse_events(fixture_answer(), *YEAR)
    by_id = {e.id: e for e in result.events}
    assert set(by_id) == {"900001", "900002", "900003", "900004", "900005", "900006"}
    nfp = by_id["900001"]
    assert nfp.scheduled_at == utc(2026, 12, 4, 13, 30, 0)  # Date is UTC without an offset
    assert (nfp.currency, nfp.impact, nfp.time_precision, nfp.status) == ("USD", nw.HIGH, nw.EXACT, nw.SCHEDULED)
    assert (nfp.actual, nfp.forecast, nfp.previous) == (None, 50.0, 64.0)  # the *Value numbers (values=true)
    assert nfp.provider_revision == "2026-11-24T09:00:00.123" and nfp.source_url == "https://www.bls.gov"
    cpi = by_id["900002"]
    assert (cpi.forecast, cpi.previous) == (0.3, 0.2)  # from "0.3%" text when no *Value is given
    fed = by_id["900003"]
    assert fed.time_precision == nw.ESTIMATED  # DateSpan "1": not an exact time, so no window
    assert fed.source_url is None  # http is not shown
    assert by_id["900004"].status == nw.RELEASED and by_id["900004"].actual == 51.0
    assert by_id["900005"].currency == "EUR"  # Country Euro Area: its Currency field
    assert by_id["900006"].impact == nw.MEDIUM and by_id["900006"].previous is None  # "$-1.2B": units, no number
    assert sorted(row.line for row in result.bad_rows) == [7, 8]


@pytest.mark.parametrize("payload", [{"message": "no"}, "text", None, 3])
def test_an_answer_that_is_not_a_list_is_a_bad_payload(payload):
    with pytest.raises(CalendarError) as error:
        parse_events(payload, *YEAR)
    assert error.value.kind == "bad_payload"


def test_the_request_is_one_documented_call_for_the_whole_range():
    calls = []

    def get(url, params, timeout):
        calls.append((url, dict(params), timeout))
        return fixture_answer()

    provider = TradingEconomicsCalendar(SecretStr(SENTINEL), get=get)
    start, end = cal.coverage(utc(2026, 11, 24, 10, 0, 0))
    provider.fetch(start, end)
    (url, params, timeout), = calls
    assert url == f"{BASE_URL}/2026-11-23/2026-12-08"
    assert params == {"c": SENTINEL, "importance": "3", "values": "true", "f": "json"} and timeout == 15.0
    assert SENTINEL not in repr(provider)


def test_nothing_is_sent_without_a_key():
    calls = []
    provider = TradingEconomicsCalendar(SecretStr("  "), get=lambda *a: calls.append(a))
    with pytest.raises(CalendarError) as error:
        provider.fetch(*YEAR)
    assert error.value.kind == "no_key" and calls == []
    with pytest.raises(TypeError):
        TradingEconomicsCalendar(SENTINEL)  # a plain string is refused: the key travels as a SecretStr


@pytest.mark.parametrize(
    "status, kind",
    [(401, "unauthorized"), (403, "quota"), (409, "throttled"), (429, "throttled"), (400, "bad_request"), (500, "http_500")],
)
def test_http_failures_name_their_kind_and_never_the_key(status, kind):
    def get(url, params, timeout):
        # Worst case: an error that quotes the full URL and a reply that echoes the key.
        raise DataSourceError(f"HTTP {status} from {url}?c={params['c']}: key {params['c']} refused", status=status, retry_after=30.0)

    with pytest.raises(CalendarError) as error:
        TradingEconomicsCalendar(SecretStr(SENTINEL), get=get).fetch(*YEAR)
    assert error.value.kind == kind and error.value.status == status
    assert_clean_exception(error.value)


def test_timeouts_and_network_errors_never_carry_the_key():
    for message, kind in ((f"cannot reach {BASE_URL}?c={SENTINEL}: timed out", "timeout"), (f"cannot reach x?c={SENTINEL}: refused", "network")):
        def get(url, params, timeout, message=message):
            raise DataSourceError(message)

        with pytest.raises(CalendarError) as error:
            TradingEconomicsCalendar(SecretStr(SENTINEL), get=get).fetch(*YEAR)
        assert error.value.kind == kind
        assert_clean_exception(error.value)


def test_the_real_http_client_path_keeps_the_key_out_of_every_message(monkeypatch, caplog):
    """The project's stdlib client with urlopen faked: a 401 whose URL and body both hold the key."""

    def urlopen(request, timeout):
        assert SENTINEL.replace(":", "%3A") in request.full_url  # the key is sent, as documented (?c=)
        raise HTTPError(request.full_url, 401, "Unauthorized", Message(), io.BytesIO(f"bad key {SENTINEL}".encode()))

    monkeypatch.setattr(http, "urlopen", urlopen)
    caplog.set_level(logging.DEBUG)
    clock = Clock(utc(2026, 11, 24, 10, 0, 0))
    svc = cal.CalendarService(
        TradingEconomicsCalendar(SecretStr(SENTINEL)), cache_path=None, refresh_seconds=6 * 3600,
        max_requests_per_day=12, secret=SecretStr(SENTINEL), clock=clock,
    )  # fmt: skip
    assert svc.refresh() is False
    block = svc.block()
    assert block["status"] == cal.ERROR and block["error"]["kind"] == "unauthorized"
    text = json.dumps(block) + caplog.text
    for form in (SENTINEL, SENTINEL.replace(":", "%3A"), "9b2c"):
        assert form not in text


def assert_clean_exception(error: BaseException) -> None:
    seen = error
    while seen is not None:
        for text in (str(seen), repr(seen), repr(getattr(seen, "args", ()))):
            assert SENTINEL not in text and "9b2c" not in text
        seen = seen.__cause__ or seen.__context__


def test_redact_removes_secrets_and_query_strings():
    text = f"failed https://api.example/x?c={SENTINEL}&f=json and {SENTINEL} and SENTINEL-calendar-key-7f3a%3A9b2c"
    cleaned = base.redact(text, SENTINEL)
    assert SENTINEL not in cleaned and "9b2c" not in cleaned and "https://api.example/x?[redacted]" in cleaned


# --- the service: states, revisions, cache ------------------------------------------------------------


def test_states_disabled_loading_error_ready_empty_stale(tmp_path):
    clock = Clock(DEC)
    assert service(None, tmp_path, clock).status() == cal.DISABLED
    assert service(None, tmp_path, clock).block()["provider"] == "off"
    fake = FakeCalendar()
    svc = service(fake, tmp_path / "a", clock)
    assert svc.status() == cal.LOADING and svc.block()["empty"] is False
    fake.fail(CalendarError("down", kind="network"))
    svc.refresh()
    assert svc.status() == cal.ERROR and svc.block()["error"] == {"kind": "network", "message": "down"}
    svc.refresh()  # no event at all in range: ready, and said to be empty
    assert svc.status() == cal.READY and svc.block()["empty"] is True and svc.block()["error"] is None
    fake.events = [event()]
    svc.refresh()
    block = svc.block()
    assert block["status"] == cal.READY and block["empty"] is False and len(block["events"]) == 1
    clock.now += svc.stale_after + 1
    assert svc.status() == cal.STALE
    assert svc.unavailable(clock.now)


def test_ready_needs_the_moment_inside_the_coverage(tmp_path):
    clock = Clock(DEC + 3600)
    svc = service(FakeCalendar([event()]), tmp_path, clock)
    svc.refresh()
    start, end = cal.coverage(clock.now)
    assert (start, end) == (DEC - 86400, DEC + 15 * 86400)
    assert not svc.unavailable(clock.now) and not svc.unavailable(end - 1)
    assert svc.unavailable(start - 1) and svc.unavailable(end)


def test_a_time_change_keeps_the_id_and_records_a_revision_with_when_it_was_seen(tmp_path):
    clock = Clock(DEC)
    fake = FakeCalendar([event(at=DEC + 3 * 86400)])
    svc = service(fake, tmp_path, clock)
    svc.refresh()
    first_seen = clock.now
    clock.now += 7200
    fake.events = [event(at=DEC + 3 * 86400 + 3600, forecast=55.0)]
    svc.refresh()
    entry = svc._events["ev1"]["revisions"]
    assert [(r["revision"], r["scheduled_at"], r["observed_at"]) for r in entry] == [
        (1, DEC + 3 * 86400, first_seen), (2, DEC + 3 * 86400 + 3600, clock.now),
    ]  # fmt: skip
    windows = svc.windows()
    assert [(w.event_id, w.revision, w.known_from, w.known_until) for w in windows] == [
        ("ev1", 1, first_seen, clock.now), ("ev1", 2, clock.now, None),
    ]  # fmt: skip
    shown = svc.block()["events"][0]
    assert (shown["id"], shown["revision"], shown["revisions"], shown["observed_at"]) == ("ev1", 2, 2, clock.now)
    assert shown["previous_scheduled_at"] == DEC + 3 * 86400  # the page says the time moved, and from when
    clock.now += 60
    fake.events = [event(at=DEC + 3 * 86400 + 3600, status=nw.CONFIRMED)]
    svc.refresh()  # a status change is a revision too, but the time it moved from stays the earlier one
    shown = svc.block()["events"][0]
    assert (shown["revision"], shown["previous_scheduled_at"]) == (3, DEC + 3 * 86400)


def test_a_new_value_updates_the_newest_revision_without_a_new_one(tmp_path):
    clock = Clock(DEC)
    fake = FakeCalendar([event()])
    svc = service(fake, tmp_path, clock)
    svc.refresh()
    fake.events = [event(actual=120.0, status=nw.SCHEDULED, name="Nonfarm Payrolls (Nov)")]
    clock.now += 60
    svc.refresh()
    revisions = svc._events["ev1"]["revisions"]
    assert len(revisions) == 1 and revisions[0]["actual"] == 120.0 and revisions[0]["observed_at"] == DEC


def test_status_changes_and_disappearance_are_revisions(tmp_path):
    clock = Clock(DEC)
    fake = FakeCalendar([event("a"), event("b", DEC + 4 * 86400)])
    svc = service(fake, tmp_path, clock)
    svc.refresh()
    clock.now += 600
    fake.events = [event("a", status=nw.POSTPONED)]
    svc.refresh()
    assert svc._events["a"]["revisions"][-1]["status"] == nw.POSTPONED
    assert svc._events["b"]["revisions"][-1]["status"] == nw.REMOVED
    assert {w.event_id for w in nw.known_windows(svc.windows(), clock.now)} == set()
    assert {w.event_id for w in nw.known_windows(svc.windows(), clock.now - 1)} == {"a", "b"}


def test_next_event_and_active_window_come_from_the_same_snapshot(tmp_path):
    clock = Clock(DEC)
    svc = service(FakeCalendar([event("a", DEC + 3600), event("low", DEC + 1800, impact=nw.LOW)]), tmp_path, clock)
    svc.refresh()
    block = svc.block()
    assert block["next_event"]["id"] == "a" and block["next_event"]["in_seconds"] == 3600
    assert block["active_window"] is None
    clock.now = DEC + 3600 - 20 * 60
    block = svc.block()
    assert block["active_window"]["start"] == DEC + 1800 and block["active_window"]["events"][0]["id"] == "a"
    assert [e["opens_window"] for e in block["events"]] == [False, True]


def test_the_cache_is_reloaded_and_its_age_judged(tmp_path):
    clock = Clock(DEC)
    fake = FakeCalendar([event()])
    svc = service(fake, tmp_path, clock)
    svc.refresh()
    assert (tmp_path / "calendar_cache.json").exists()
    clock.now += 3600
    again = service(fake, tmp_path, clock)  # a restart an hour later
    assert again.status() == cal.READY and again.block()["events"][0]["id"] == "ev1"
    assert again.step() > 0 and len(fake.calls) == 1  # fresh enough: no request at start-up
    assert again.next_due() == DEC + 6 * 3600
    clock.now = DEC + 13 * 3600
    late = service(fake, tmp_path, clock)  # a restart after 13 hours: stale, and a refresh is due
    assert late.status() == cal.STALE and late.due()
    late.step()
    assert len(fake.calls) == 2 and late.status() == cal.READY


def test_a_cache_of_another_provider_or_a_broken_cache_is_not_used(tmp_path):
    clock = Clock(DEC)
    svc = service(FakeCalendar([event()], name="one"), tmp_path, clock)
    svc.refresh()
    assert service(FakeCalendar(name="two"), tmp_path, clock).status() == cal.LOADING
    (tmp_path / "calendar_cache.json").write_text("{not json", encoding="utf-8")
    assert service(FakeCalendar(name="one"), tmp_path, clock).status() == cal.LOADING


def test_revisions_survive_a_restart_with_their_observed_times(tmp_path):
    clock = Clock(DEC)
    fake = FakeCalendar([event()])
    service(fake, tmp_path, clock).refresh()
    clock.now += 600
    fake.events = [event(at=DEC + 3 * 86400 + 900)]
    service(fake, tmp_path, clock).refresh()
    reloaded = service(fake, tmp_path, clock)
    assert [(w.revision, w.known_from) for w in reloaded.windows()] == [(1, DEC), (2, DEC + 600)]


# --- frugality: back-off and the daily cap -------------------------------------------------------------


def test_back_off_grows_and_each_kind_waits_as_it_should(tmp_path):
    clock = Clock(DEC + 3600)
    fake = FakeCalendar()
    svc = service(fake, tmp_path, clock, max_requests_per_day=100)
    waits = []
    for error in (
        CalendarError("x", kind="network"),
        CalendarError("x", kind="timeout"),
        CalendarError("x", kind="network"),
        CalendarError("x", kind="throttled", retry_after=120.0),
        CalendarError("x", kind="unauthorized"),
        CalendarError("x", kind="quota"),
    ):
        fake.fail(error)
        svc.refresh()
        waits.append(svc.next_due() - clock.now)
    assert waits[:3] == [900.0, 1800.0, 3600.0]
    assert waits[3] == 120.0
    assert waits[4] == 6 * 3600.0
    assert waits[5] == DEC + 86400 + 60 - clock.now  # after 00:00 UTC
    svc.refresh()  # a success resets the back-off
    fake.fail(CalendarError("x", kind="network"))
    svc.refresh()
    assert svc.next_due() - clock.now == 900.0


def test_step_waits_for_the_due_time_and_never_polls_the_provider_in_between(tmp_path):
    clock = Clock(DEC)
    fake = FakeCalendar([event()])
    svc = service(fake, tmp_path, clock)
    for _ in range(5):
        svc.step()
        clock.now += 60
    assert len(fake.calls) == 1
    clock.now = DEC + 6 * 3600
    svc.step()
    assert len(fake.calls) == 2


def test_the_daily_request_cap_holds_across_restarts_and_resets_the_next_day(tmp_path):
    clock = Clock(DEC + 3600)
    fake = FakeCalendar()
    svc = service(fake, tmp_path, clock, max_requests_per_day=2)
    for _ in range(4):
        svc.refresh()
    assert len(fake.calls) == 2 and svc.block()["error"]["kind"] == "daily_cap"
    assert svc.block()["requests_today"] == 2 and svc.block()["max_requests_per_day"] == 2
    assert svc.next_due() == DEC + 86400 + 60
    restarted = service(fake, tmp_path, clock, max_requests_per_day=2)
    restarted.refresh()
    assert len(fake.calls) == 2  # the count came back from the cache file
    clock.now = DEC + 86400 + 61
    restarted.refresh()
    assert len(fake.calls) == 3 and restarted.block()["requests_today"] == 1


def test_a_request_never_sent_for_want_of_a_key_is_not_counted_and_keeps_its_cause(tmp_path):
    clock = Clock(DEC + 3600)
    calls = []
    provider = TradingEconomicsCalendar(SecretStr(""), get=lambda *a: calls.append(a))
    svc = service(provider, tmp_path, clock, max_requests_per_day=2)
    kinds = []
    for _ in range(3):
        svc.refresh()
        kinds.append(svc.block()["error"]["kind"])
    assert kinds == ["no_key", "no_key", "no_key"] and calls == []
    assert svc.block()["requests_today"] == 0
    assert svc.next_due() - clock.now == 6 * 3600.0  # the long wait of a missing key, not the cap's midnight
    restarted = service(provider, tmp_path, clock, max_requests_per_day=2)
    assert restarted.block()["requests_today"] == 0  # the cache file holds no phantom requests either


def test_a_failed_request_counts_too_and_the_back_off_survives_a_restart(tmp_path):
    clock = Clock(DEC + 3600)
    fake = FakeCalendar()
    fake.fail(CalendarError("x", kind="unauthorized"))
    svc = service(fake, tmp_path, clock)
    svc.refresh()
    assert svc.block()["requests_today"] == 1
    restarted = service(fake, tmp_path, clock)
    assert not restarted.due() and restarted.next_due() == DEC + 3600 + 6 * 3600


def test_a_local_file_is_not_capped_and_is_read_again_when_it_changes(tmp_path):
    path = tmp_path / "calendar.csv"
    path.write_text("id,name,currency,impact,scheduled_at,status,source_url\n", encoding="utf-8")
    clock = Clock(DEC)
    svc = service(CsvCalendar(path), tmp_path, clock, refresh_seconds=3600, max_requests_per_day=0)
    svc.step()
    assert svc.status() == cal.READY and svc.block()["empty"] is True and svc.block()["max_requests_per_day"] is None
    assert not svc.due()
    path.write_text(
        "id,name,currency,impact,scheduled_at,status,source_url\nt1,TEST,USD,high,2026-12-01T00:20:00Z,scheduled,\n",
        encoding="utf-8",
    )
    stamp = os.stat(path).st_mtime + 5
    os.utime(path, (stamp, stamp))
    assert svc.due()
    svc.step()
    assert [e["id"] for e in svc.block()["events"]] == ["t1"]
    assert svc.block()["next_event"]["in_seconds"] == 20 * 60


def test_a_missing_csv_is_an_error_until_the_file_appears(tmp_path):
    path = tmp_path / "later.csv"
    clock = Clock(DEC)
    svc = service(CsvCalendar(path), tmp_path, clock, refresh_seconds=3600)
    svc.step()
    assert svc.status() == cal.ERROR and svc.block()["error"]["kind"] == "file_missing"
    path.write_text("id,name,currency,impact,scheduled_at,status,source_url\n", encoding="utf-8")
    assert svc.due()  # the file appeared: read at the next look, not after the back-off
    svc.step()
    assert svc.status() == cal.READY


def test_an_unexpected_provider_failure_is_kept_as_its_kind_only(tmp_path):
    class Broken(FakeCalendar):
        def fetch(self, start, end):
            raise RuntimeError(f"boom {SENTINEL}")

    svc = service(Broken(), tmp_path, Clock(DEC), secret=SecretStr(SENTINEL))
    svc.refresh()
    assert svc.block()["error"] == {"kind": "internal", "message": "the calendar provider failed (RuntimeError)"}


# --- the test-event script ---------------------------------------------------------------------------


def test_the_test_event_script_adds_a_row_twenty_minutes_ahead_that_opens_a_window(tmp_path):
    from backend.scripts import calendar_test_event as script

    path = tmp_path / "data" / "calendar_fixture.csv"
    now = float(DEC + 3600)
    script.add(path, script.test_row(now, 20))
    script.add(path, script.test_row(now, 90, impact="medium"))
    result = CsvCalendar(path).fetch(*cal.coverage(now))
    assert result.bad_rows == ()
    first, second = result.events
    assert first.scheduled_at == now + 1200 and first.name == "TEST event (not real)" and first.id.startswith("TEST-")
    svc = service(CsvCalendar(path), tmp_path, Clock(now), refresh_seconds=3600)
    svc.step()
    assert svc.block()["active_window"]["events"][0]["id"] == first.id  # 20 minutes ahead: inside [T-30, T+15)
    assert second.impact == nw.MEDIUM


def test_the_test_event_script_refuses_a_file_that_is_not_a_calendar(tmp_path):
    from backend.scripts import calendar_test_event as script

    path = tmp_path / "other.csv"
    path.write_text("time,open,close\n1,2,3\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        script.add(path, script.test_row(DEC, 20))
    assert path.read_text(encoding="utf-8") == "time,open,close\n1,2,3\n"


def test_events_between_reaches_back_past_the_pages_24_hours(tmp_path):
    now = DEC + 12 * 3600
    hours = (2, 12, 23, 25, 30, 48, 70)
    fake = FakeCalendar([event(f"ev{h}", now - h * 3600, actual=1.0) for h in hours] + [event("ahead", now + 3600)])
    clock = Clock(now - 60 * 3600)
    svc = service(fake, tmp_path, clock)
    svc.refresh()  # an earlier fetch, when the older events were still inside the coverage
    clock.now = now
    svc.refresh()
    shown = {e["id"] for e in svc.block()["events"]}
    assert shown == {"ev2", "ev12", "ev23", "ahead"}  # the page: from 24 h back only (unchanged)
    got = svc.events_between(now - 72 * 3600, now + 24 * 3600)
    assert [e["id"] for e in got] == ["ev70", "ev48", "ev30", "ev25", "ev23", "ev12", "ev2", "ahead"]
    assert got[0].keys() == svc.block()["events"][0].keys()  # the same row shape
    assert [e["id"] for e in svc.events_between(now - 26 * 3600, now)] == ["ev25", "ev23", "ev12", "ev2"]
