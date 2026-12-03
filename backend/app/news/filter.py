"""The news filter as the live feed and the API see it: mode, policy, calendar, audit log.

``TRADEPILOT_NEWS_FILTER_MODE``:
- ``off``: windows are ignored;
- ``shadow`` (default): a signal inside a window is sent as before, and the
  would-be block is recorded with the event id and revision;
- ``enforce``: a signal inside a window is blocked (NEWS_WINDOW): no card, no
  browser notification, no email, no journal row as sent.

``TRADEPILOT_NEWS_UNAVAILABLE_POLICY`` (enforce mode only, when the calendar
is disabled, loading, stale, in error, or the moment is outside its coverage):
``allow`` lets signals through with a visible warning, ``hold`` holds new
announcements (NEWS_UNAVAILABLE) and records them.
"""

from __future__ import annotations

import logging
from typing import Any

from backend.app.core import filters as fl
from backend.app.core import newswindow as nw
from backend.app.news.audit import NewsAudit
from backend.app.news.calendar import CalendarService

log = logging.getLogger("tradepilot.news")

DECISIONS_SHOWN = 30


class NewsFilter:
    def __init__(self, calendar: CalendarService, mode: str, policy: str, audit: NewsAudit | None = None) -> None:
        if mode not in nw.MODES:
            raise ValueError(f"news filter mode must be one of {', '.join(nw.MODES)}")
        if policy not in nw.POLICIES:
            raise ValueError(f"news unavailable policy must be one of {', '.join(nw.POLICIES)}")
        self.calendar = calendar
        self.mode = mode
        self.policy = policy
        self.audit = audit

    @property
    def enforced(self) -> bool:
        return self.mode == nw.ENFORCE

    def gate(self, at: float | None, *, live: bool) -> fl.NewsGate | None:
        """The gate for a decision. ``live``: the calendar's state counts (only new announcements are held)."""
        if self.mode == nw.OFF:
            return None
        unavailable = bool(live and at is not None and self.calendar.unavailable(at))
        return fl.NewsGate(mode=self.mode, windows=self.calendar.windows(), unavailable=unavailable, policy=self.policy)

    def recorded(self, since: int | None) -> dict[int, fl.NewsHit]:
        """What the live news filter did with each candle since ``since`` (the audit log). {} when it cannot be read."""
        if self.audit is None:
            return {}
        try:
            return self.audit.recorded(since)
        except Exception as error:  # noqa: BLE001 - the replay then judges by the windows alone
            log.warning("news: the audit log could not be read (%s)", type(error).__name__)
            return {}

    def record(self, rows: list[dict[str, Any]]) -> None:
        if self.audit is not None and rows:
            self.audit.record(rows)

    def summary(self, now: float) -> dict[str, Any]:
        """The ``news`` part of /api/state: small, read every tick."""
        status = self.calendar.status()
        return {
            "mode": self.mode,
            "unavailable_policy": self.policy,
            "calendar": status,
            "provider": self.calendar.provider_name,
            "unavailable": self.calendar.unavailable(now),
            "active_window": self.calendar.active(now),
            "next_event": self.calendar.upcoming(now),
        }

    def key(self, now: float) -> tuple:
        """What changes the summary in a way a page must hear about (the snapshot's version)."""
        active = self.calendar.active(now)
        upcoming = self.calendar.upcoming(now)
        return (
            self.calendar.status(),
            None if active is None else (active["start"], active["end"]),
            None if upcoming is None else (upcoming["id"], upcoming["scheduled_at"]),
        )

    def block(self, now: float) -> dict[str, Any]:
        """GET /api/news."""
        calendar = self.calendar.block()
        calendar["filter_mode"] = self.mode
        calendar["unavailable_policy"] = self.policy
        calendar["unavailable"] = self.calendar.unavailable(now)
        decisions: list[dict[str, Any]] | None = []
        if self.audit is not None:
            try:
                decisions = self.audit.recent(DECISIONS_SHOWN)
            except Exception as error:  # noqa: BLE001 - the calendar is still worth showing
                log.warning("news: the audit log could not be read (%s)", type(error).__name__)
                decisions = None
        return {
            "calendar": calendar,
            "decisions": decisions,
            "digest": {"status": "disabled", "reason": "Phase 8"},
        }
