"""The economic calendar and the news window filter (Phase 5).

Providers behind one interface (``base.CalendarProvider``): a CSV file kept by
hand or a fixture (``csv_provider``), Trading Economics (``tradingeconomics``),
the free, keyless official calendar (``official``: BEA, the Federal Reserve
Board, the New York Fed and Forex Factory, combined), and a fake for tests
(``fake``). ``calendar.CalendarService`` keeps the snapshot, its revisions and
its cache, refreshed by a background thread; ``filter.NewsFilter`` gives the
live feed its gate and the API its answer; ``audit.NewsAudit`` keeps every
decision the filter touched. The windows themselves are worked out in
``core/newswindow.py`` (pure).
"""

from __future__ import annotations

from backend.app.config import Settings
from backend.app.news.calendar import CalendarService

PROVIDERS = ("off", "csv", "tradingeconomics", "official")
DEFAULT_REFRESH_HOURS = {"csv": 1.0, "tradingeconomics": 6.0, "official": 3.0}
# official: Forex Factory's export changes hourly and is never asked more often than that.
MIN_REFRESH_HOURS = {"csv": 1.0 / 60.0, "tradingeconomics": 1.0, "official": 1.0}

__all__ = ["CalendarService", "PROVIDERS", "make_calendar", "refresh_hours"]


def refresh_hours(settings: Settings) -> float:
    name = settings.calendar_provider
    hours = settings.calendar_refresh_hours
    if hours is None or hours <= 0:
        hours = DEFAULT_REFRESH_HOURS.get(name, 1.0)
    return max(float(hours), MIN_REFRESH_HOURS.get(name, 1.0 / 60.0))


def make_calendar(settings: Settings) -> CalendarService:
    """The calendar service for TRADEPILOT_CALENDAR_PROVIDER (``off``: a service that reports ``disabled``)."""
    name = settings.calendar_provider
    if name not in PROVIDERS:
        raise ValueError(f"unknown calendar provider {name!r}; choose one of {', '.join(PROVIDERS)}")
    provider = None
    if name == "csv":
        from backend.app.news.csv_provider import CsvCalendar

        provider = CsvCalendar(settings.calendar_csv_path)
    elif name == "tradingeconomics":
        from backend.app.news.tradingeconomics import TradingEconomicsCalendar

        provider = TradingEconomicsCalendar(settings.calendar_api_key)
    elif name == "official":
        from backend.app.news.official.provider import OfficialCalendar

        provider = OfficialCalendar()
    return CalendarService(
        provider,
        cache_path=settings.calendar_cache_path,
        refresh_seconds=refresh_hours(settings) * 3600.0,
        max_requests_per_day=settings.calendar_max_requests_per_day,
        secret=settings.calendar_api_key,
    )
