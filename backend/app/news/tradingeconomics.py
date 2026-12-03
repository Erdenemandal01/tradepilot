"""Trading Economics economic calendar (the owner's choice), one frugal request per refresh.

Documented at https://docs.tradingeconomics.com/economic_calendar/country/ and
https://docs.tradingeconomics.com/economic_calendar/schema/ (read 2026-11-24):

    GET https://api.tradingeconomics.com/calendar/country/united%20states/{yyyy-mm-dd}/{yyyy-mm-dd}
        ?c=<key>&importance=3&values=true&f=json

One request covers the whole range (at most 1,000 rows per call; a US
high-impact fortnight is far fewer). Only high importance is asked for: the
filter needs nothing else and the trial's request budget is small.

Field mapping (schema page):
- ``CalendarId`` -> id: TE's unique id of the event, kept when its time moves;
- ``Date`` -> scheduled_at: "Release date and time of the data in UTC", written
  without an offset (e.g. ``2023-04-03T13:45:00``), read as UTC;
- ``Importance`` 3 / 2 / 1 -> high / medium / low;
- ``DateSpan`` "0" (date and time known) -> exact; "1" (estimated) -> estimated;
  anything else -> estimated: a time that is not known exactly opens no window;
- ``Country`` "United States" -> USD (``Currency`` is often empty); otherwise
  ``Currency`` when it is three letters, else none;
- ``ActualValue`` / ``ForecastValue`` / ``PreviousValue`` (numbers with
  ``values=true``), else ``Actual`` / ``Forecast`` / ``Previous`` when the text is
  a plain number (``"0.3%"``); text with other units (``"$-70.5B"``) -> null;
- ``LastUpdate`` -> provider_revision (its zone is not documented: kept as text,
  never used as a time); ``Revised`` is a value (the previous release before
  revision), not a change stamp, and is not used;
- ``SourceURL`` -> source_url when it is https;
- status: ``released`` once an actual value is there, else ``scheduled`` (TE has
  no status field).

Response codes (https://docs.tradingeconomics.com/get_started/response-status/):
401 key missing or wrong, 403 download limit reached or blocked, 409 throttling
(too many requests per second); 429 is handled like 409. A request without a
key was answered 401 on 2026-11-24, so nothing is ever sent without one.

The key comes only from settings as a ``SecretStr`` and is read only to build
the request. No message, log line or exception carries it, a URL with its query
string, or the server's reply.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from pydantic import SecretStr

from backend.app.core import newswindow as nw
from backend.app.datasource.base import DataSourceError
from backend.app.datasource.http import get_json
from backend.app.news.base import (
    BadRow,
    CalendarError,
    CalendarEvent,
    CalendarProvider,
    FetchResult,
    https_url,
    parse_number,
    parse_utc_naive,
    redact,
    short,
)

BASE_URL = "https://api.tradingeconomics.com/calendar/country/united%20states"
IMPORTANCE = {3: nw.HIGH, 2: nw.MEDIUM, 1: nw.LOW}
COUNTRY_CURRENCY = {"united states": "USD"}
TIMEOUT = 15.0
MAX_BAD_ROWS = 50


def day(seconds: int) -> str:
    return datetime.fromtimestamp(int(seconds), tz=timezone.utc).strftime("%Y-%m-%d")


class TradingEconomicsCalendar(CalendarProvider):
    name = "tradingeconomics"
    network = True

    def __init__(
        self,
        api_key: SecretStr,
        *,
        get: Callable[[str, Mapping[str, str], float], Any] | None = None,
        timeout: float = TIMEOUT,
    ) -> None:
        if not isinstance(api_key, SecretStr):
            raise TypeError("the Trading Economics key must be a SecretStr")
        self._key = api_key
        self._get = get  # None: the project's stdlib JSON client (datasource/http.py), looked up at call time
        self._timeout = timeout

    def __repr__(self) -> str:
        return "TradingEconomicsCalendar(key=**********)"

    @property
    def has_key(self) -> bool:
        return bool(self._key.get_secret_value().strip())

    def not_ready(self) -> CalendarError | None:
        if not self.has_key:
            return CalendarError("no Trading Economics key is set (TRADEPILOT_CALENDAR_API_KEY)", kind="no_key")
        return None

    def fetch(self, start: int, end: int) -> FetchResult:
        key = self._key.get_secret_value().strip()
        if not key:
            raise self.not_ready() or CalendarError("no key", kind="no_key")
        url = f"{BASE_URL}/{day(start)}/{day(max(end - 1, start))}"
        params = {"c": key, "importance": "3", "values": "true", "f": "json"}
        failure: CalendarError | None = None
        data: Any = None
        try:
            data = (self._get or get_json)(url, params, self._timeout)
        except DataSourceError as error:
            failure = _from_source_error(error, key)
        except Exception as error:  # noqa: BLE001 - whatever it was, only its kind leaves this function
            failure = CalendarError(f"request failed ({type(error).__name__})", kind="network")
        if failure is not None:
            raise failure  # raised outside the except block: no exception that saw the URL is chained to it
        return parse_events(data, start, end)


def _from_source_error(error: DataSourceError, key: str) -> CalendarError:
    status = error.status
    if status == 401:
        return CalendarError("HTTP 401: the key was refused", kind="unauthorized", status=401)
    if status == 403:
        return CalendarError("HTTP 403: the download limit is reached or the account is blocked", kind="quota", status=403)
    if status in (409, 429):
        return CalendarError(f"HTTP {status}: too many requests", kind="throttled", status=status, retry_after=error.retry_after)
    if status == 400:
        return CalendarError("HTTP 400: the request was refused as malformed", kind="bad_request", status=400)
    if status is not None:
        return CalendarError(f"HTTP {int(status)} from the calendar service", kind=f"http_{int(status)}", status=status)
    text = redact(str(error), key)
    if "not JSON" in text:
        return CalendarError("the calendar service answered with something that is not JSON", kind="bad_payload")
    kind = "timeout" if "timed out" in text.lower() or "Timeout" in text else "network"
    return CalendarError(f"the calendar service cannot be reached ({kind})", kind=kind)


def parse_events(data: Any, start: int, end: int) -> FetchResult:
    """The events of a Trading Economics calendar answer inside [start, end)."""
    if not isinstance(data, list):
        raise CalendarError("the calendar answer is not a list of events", kind="bad_payload")
    events: list[CalendarEvent] = []
    bad: list[BadRow] = []
    seen: set[str] = set()
    for position, item in enumerate(data, start=1):
        try:
            event = _event(item)
        except ValueError as error:
            if len(bad) < MAX_BAD_ROWS:
                bad.append(BadRow(position, short(error, 120)))
            continue
        if event.id in seen:
            continue  # the same event twice in one answer: the first is kept
        seen.add(event.id)
        if start <= event.scheduled_at < end:
            events.append(event)
    return FetchResult(tuple(sorted(events, key=lambda e: (e.scheduled_at, e.id))), tuple(bad))


def _text(item: Mapping[str, Any], *names: str) -> str:
    for name in names:
        value = item.get(name)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _event(item: Any) -> CalendarEvent:
    if not isinstance(item, dict):
        raise ValueError("an entry that is not an object")
    event_id = _text(item, "CalendarId", "CalendarID")
    if not event_id or len(event_id) > 80 or not re.fullmatch(r"[A-Za-z0-9_.:\-]+", event_id):
        raise ValueError("no usable CalendarId")
    try:
        scheduled_at = parse_utc_naive(_text(item, "Date"))
    except ValueError as error:
        raise ValueError(f"Date: {error}") from None
    try:
        importance = int(item.get("Importance"))
    except (TypeError, ValueError):
        raise ValueError("Importance is not 1, 2 or 3") from None
    impact = IMPORTANCE.get(importance)
    if impact is None:
        raise ValueError("Importance is not 1, 2 or 3")
    span = _text(item, "DateSpan")
    precision = nw.EXACT if span == "0" else nw.ESTIMATED
    country = _text(item, "Country").lower()
    currency = COUNTRY_CURRENCY.get(country)
    if currency is None:
        code = _text(item, "Currency").upper()
        currency = code if re.fullmatch(r"[A-Z]{3}", code) else None
    name = short(_text(item, "Event", "Category"), 120) or "(нэргүй)"
    actual = _number(item, "ActualValue", "Actual")
    return CalendarEvent(
        id=event_id,
        provider="tradingeconomics",
        name=name,
        currency=currency,
        impact=impact,
        scheduled_at=scheduled_at,
        time_precision=precision,
        status=nw.RELEASED if actual is not None else nw.SCHEDULED,
        actual=actual,
        forecast=_number(item, "ForecastValue", "Forecast"),
        previous=_number(item, "PreviousValue", "Previous"),
        source_url=https_url(item.get("SourceURL")),
        provider_revision=short(_text(item, "LastUpdate"), 40) or None,
    )


def _number(item: Mapping[str, Any], value_name: str, text_name: str) -> float | None:
    number = parse_number(item.get(value_name))
    return number if number is not None else parse_number(item.get(text_name))
