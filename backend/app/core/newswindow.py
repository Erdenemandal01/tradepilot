"""News windows around high-impact USD events (plan 5.2, Phase 5). Pure: no clock, file or network.

The calendar (``backend/app/news``) keeps every event with its revisions: a new
revision whenever the event's time, status, impact, currency or time precision
changed, stamped with ``observed_at``, the moment the system first saw it.
Here those revisions become windows:

- a window is [T - 30 min, T + 15 min) around the event time T;
- only an event that is high impact, in USD, neither cancelled, postponed,
  tentative nor removed, and whose time is exact (not an estimate, not a date
  only) opens one;
- a revision counts from its ``observed_at`` until the event's next revision
  was observed. A decision is checked against the windows known at its own
  moment, so a replay after a restart never uses what was learnt later, and
  the history before the calendar was first observed has no windows.

Windows that overlap or touch are shown as one (``merge``); for a decision
each window's own bounds count.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

BEFORE_SECONDS = 30 * 60
AFTER_SECONDS = 15 * 60
CURRENCY = "USD"

HIGH, MEDIUM, LOW = "high", "medium", "low"
IMPACTS = (HIGH, MEDIUM, LOW)

EXACT = "exact"  # date and time known
ESTIMATED = "estimated"  # date and time estimated by the provider
DATE_ONLY = "date"  # only the day is known
PRECISIONS = (EXACT, ESTIMATED, DATE_ONLY)

SCHEDULED, CONFIRMED, RELEASED = "scheduled", "confirmed", "released"
TENTATIVE, POSTPONED, CANCELLED = "tentative", "postponed", "cancelled"
REMOVED = "removed"  # no longer in the provider's answer for its day
STATUSES = (SCHEDULED, CONFIRMED, RELEASED, TENTATIVE, POSTPONED, CANCELLED, REMOVED)
NO_WINDOW_STATUSES = (TENTATIVE, POSTPONED, CANCELLED, REMOVED)

OFF, SHADOW, ENFORCE = "off", "shadow", "enforce"
MODES = (OFF, SHADOW, ENFORCE)
ALLOW, HOLD = "allow", "hold"  # enforce mode while the calendar is unavailable
POLICIES = (ALLOW, HOLD)


@dataclass(frozen=True)
class EventRevision:
    """One revision of one calendar event, as far as the window needs it."""

    event_id: str
    revision: int
    scheduled_at: int  # UTC seconds
    impact: str
    currency: str | None
    status: str
    time_precision: str
    observed_at: float  # when the system first saw this revision (UTC seconds)
    name: str = ""


@dataclass(frozen=True)
class NewsWindow:
    """[start, end) around one revision of one event, known in [known_from, known_until)."""

    start: int
    end: int
    event_id: str
    revision: int
    scheduled_at: int
    known_from: float
    known_until: float | None = None
    name: str = ""

    def contains(self, at: float) -> bool:
        return self.start <= at < self.end

    def known(self, at: float) -> bool:
        return self.known_from <= at and (self.known_until is None or at < self.known_until)


@dataclass(frozen=True)
class MergedWindow:
    """Windows that overlap or touch, shown as one span."""

    start: int
    end: int
    windows: tuple[NewsWindow, ...]


def opens_window(revision: EventRevision) -> bool:
    """High impact, USD, a time that is exact, and not cancelled, postponed, tentative or removed."""
    return (
        revision.impact == HIGH
        and revision.currency == CURRENCY
        and revision.status not in NO_WINDOW_STATUSES
        and revision.time_precision == EXACT
    )


def news_windows(revisions: Iterable[EventRevision]) -> tuple[NewsWindow, ...]:
    """The windows of every revision that opens one, each known until its event's next revision."""
    events: dict[str, list[EventRevision]] = {}
    for revision in revisions:
        events.setdefault(revision.event_id, []).append(revision)
    windows: list[NewsWindow] = []
    for history in events.values():
        history.sort(key=lambda r: (r.observed_at, r.revision))
        for index, revision in enumerate(history):
            if not opens_window(revision):
                continue
            until = history[index + 1].observed_at if index + 1 < len(history) else None
            windows.append(
                NewsWindow(
                    start=int(revision.scheduled_at) - BEFORE_SECONDS,
                    end=int(revision.scheduled_at) + AFTER_SECONDS,
                    event_id=revision.event_id,
                    revision=int(revision.revision),
                    scheduled_at=int(revision.scheduled_at),
                    known_from=float(revision.observed_at),
                    known_until=None if until is None else float(until),
                    name=revision.name,
                )
            )
    windows.sort(key=lambda w: (w.start, w.event_id, w.revision))
    return tuple(windows)


def known_windows(windows: Sequence[NewsWindow], at: float) -> list[NewsWindow]:
    """The windows known at ``at`` (one revision per event at most)."""
    return [w for w in windows if w.known(at)]


def windows_at(windows: Sequence[NewsWindow], at: float, known_at: float | None = None) -> list[NewsWindow]:
    """The windows that contain ``at``, as known at ``known_at`` (default: ``at`` itself)."""
    moment = at if known_at is None else known_at
    return [w for w in windows if w.known(moment) and w.contains(at)]


def merge(windows: Iterable[NewsWindow]) -> list[MergedWindow]:
    """Windows that overlap or touch, joined into spans, earliest first."""
    spans: list[MergedWindow] = []
    for window in sorted(windows, key=lambda w: (w.start, w.end, w.event_id)):
        if spans and window.start <= spans[-1].end:
            last = spans[-1]
            spans[-1] = MergedWindow(last.start, max(last.end, window.end), (*last.windows, window))
        else:
            spans.append(MergedWindow(window.start, window.end, (window,)))
    return spans


def active_window(windows: Sequence[NewsWindow], now: float) -> MergedWindow | None:
    """The span of the windows known now that contains ``now``, or None."""
    for span in merge(known_windows(windows, now)):
        if span.start <= now < span.end:
            return span
    return None


def next_window(windows: Sequence[NewsWindow], now: float) -> MergedWindow | None:
    """The first span known now that starts after ``now``, or None."""
    for span in merge(known_windows(windows, now)):
        if span.start > now:
            return span
    return None
