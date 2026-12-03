"""A calendar provider for tests: events and failures set by the test, every call counted."""

from __future__ import annotations

from collections import deque
from typing import Iterable

from backend.app.news.base import BadRow, CalendarError, CalendarEvent, CalendarProvider, FetchResult


class FakeCalendar(CalendarProvider):
    def __init__(self, events: Iterable[CalendarEvent] = (), *, name: str = "fake", network: bool = True) -> None:
        self.name = name
        self.network = network
        self.events = list(events)
        self.bad_rows: list[BadRow] = []
        self.failures: deque[CalendarError] = deque()  # raised first, one per call
        self.calls: list[tuple[int, int]] = []
        self.stamp: float | None = None

    def fail(self, *errors: CalendarError) -> None:
        self.failures.extend(errors)

    def file_stamp(self) -> float | None:
        return self.stamp

    def fetch(self, start: int, end: int) -> FetchResult:
        self.calls.append((start, end))
        if self.failures:
            raise self.failures.popleft()
        chosen = tuple(e for e in self.events if start <= e.scheduled_at < end)
        return FetchResult(chosen, tuple(self.bad_rows))
