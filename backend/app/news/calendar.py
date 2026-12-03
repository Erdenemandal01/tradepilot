"""The calendar service: one snapshot of the economic calendar, refreshed in the background.

- A thread started from the app's lifespan calls ``step`` (never the 2-second
  price loop). A refresh is due every ``refresh_seconds`` (Trading Economics
  6 h, official 3 h, CSV 1 h by default); a CSV file is also read again as soon as it
  changes. Coverage: from yesterday 00:00 UTC to 14 days ahead.
- Frugal with a paid or trial API: at most ``max_requests_per_day`` requests
  per UTC day (counted before each request, kept in the cache file so a
  restart does not reset it), a growing wait after a failure, a long wait
  after 401 (key refused), until the next UTC day after 403 (download limit)
  or the cap, the service's own wait after 409 / 429. A fresh cache at
  start-up means no request at all until it is due.
- The last good snapshot stays in memory and in the cache file
  (``settings.calendar_cache_path``) and is loaded at start-up; its age is
  judged against the refresh interval.
- Each event keeps its revisions: a new one whenever its time, status, impact,
  currency or time precision changed, stamped ``observed_at`` = when this
  system first saw it. Values (actual, forecast, previous), the name and the
  source link are updated on the newest revision. An event that drops out of
  the provider's answer for its day gets a ``removed`` revision, unless the
  answer says its kind (or kind and day) is unsure this time
  (``FetchResult.unsure_kinds`` / ``unsure_days``: a source that could list it
  did not answer, or not for sure). A combined provider's per-source state (``sources``) is
  kept, cached and shown beside the snapshot.
- Status: ``disabled`` (no provider), ``loading`` (no snapshot yet, nothing
  failed), ``ready`` (a snapshot younger than twice the interval whose
  coverage includes now; ``empty`` says when it has no event), ``stale`` (an
  older snapshot, or now past its coverage), ``error`` (no snapshot and the
  last attempt failed). The last error is shown beside any status.
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

from pydantic import SecretStr

from backend.app.core import newswindow as nw
from backend.app.news.base import CalendarError, CalendarEvent, CalendarProvider, FetchResult, SourceStatus, redact, short

log = logging.getLogger("tradepilot.calendar")

DAY = 86400
COVER_BEFORE_DAYS = 1
COVER_AFTER_DAYS = 14
KEEP_SECONDS = 3 * DAY  # events older than this are dropped (the restart replay looks back 48 h)
WAKE_SECONDS = 60.0  # the thread looks at the schedule (and a CSV file's time stamp) this often
NETWORK_RETRY_FIRST = 900.0  # seconds before the first retry of a failed request
LOCAL_RETRY_FIRST = 60.0
LONG_WAIT = 6 * 3600.0  # after the key was refused or is missing: a restart after fixing .env retries at once
STALE_SLACK = 300.0
CACHE_VERSION = 1
EVENTS_SHOWN = 200
BAD_ROWS_SHOWN = 20
SOURCES_SHOWN = 10  # a combined provider's sources listed in block() (the official calendar has four)

DISABLED, LOADING, READY, STALE, ERROR = "disabled", "loading", "ready", "stale", "error"
WINDOW_FIELDS = ("scheduled_at", "status", "time_precision", "impact", "currency")
DETAIL_FIELDS = ("name", "actual", "forecast", "previous", "source_url", "provider_revision")


def coverage(now: float) -> tuple[int, int]:
    """[yesterday 00:00 UTC, 00:00 UTC of the 15th day from today): today - 1 day to today + 14 days."""
    today = int(now) // DAY * DAY
    return today - COVER_BEFORE_DAYS * DAY, today + (COVER_AFTER_DAYS + 1) * DAY


def utc_day(now: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(now))


def next_midnight(now: float) -> float:
    return float((int(now) // DAY + 1) * DAY)


def _revision(event: CalendarEvent, number: int, observed_at: float) -> dict[str, Any]:
    return {
        "revision": number,
        "name": event.name,
        "currency": event.currency,
        "impact": event.impact,
        "scheduled_at": int(event.scheduled_at),
        "time_precision": event.time_precision,
        "status": event.status,
        "actual": event.actual,
        "forecast": event.forecast,
        "previous": event.previous,
        "source_url": event.source_url,
        "provider_revision": event.provider_revision,
        "observed_at": float(observed_at),
    }


def unsure(event_id: str, unsure_kinds: frozenset[str], unsure_days: frozenset[str]) -> bool:
    """Whether an event's absence proves nothing this time: its kind (id before the first ":"), or kind and day, is unsure."""
    parts = event_id.split(":", 2)
    return parts[0] in unsure_kinds or (len(parts) > 1 and f"{parts[0]}:{parts[1]}" in unsure_days)


def merge_fetch(
    events: dict[str, dict[str, Any]],
    fetched: tuple[CalendarEvent, ...],
    start: int,
    end: int,
    observed_at: float,
    *,
    unsure_kinds: frozenset[str] = frozenset(),
    unsure_days: frozenset[str] = frozenset(),
) -> bool:
    """Lay a fetch over the kept events (in place). Returns whether a revision was added.

    An event of the range missing from ``fetched`` gets a ``removed`` revision, except
    when ``unsure`` says a source that could have listed it did not answer this time
    (``FetchResult.unsure_kinds`` / ``unsure_days``): it then stays as it was.
    """
    changed = False
    seen: set[str] = set()
    for event in fetched:
        seen.add(event.id)
        entry = events.get(event.id)
        if entry is None:
            events[event.id] = {"provider": event.provider, "revisions": [_revision(event, 1, observed_at)]}
            changed = True
            continue
        last = entry["revisions"][-1]
        new = _revision(event, int(last["revision"]) + 1, observed_at)
        if any(last.get(name) != new[name] for name in WINDOW_FIELDS):
            entry["revisions"].append(new)
            changed = True
        else:
            for name in DETAIL_FIELDS:
                last[name] = new[name]
    for event_id, entry in events.items():
        last = entry["revisions"][-1]
        if event_id in seen or last["status"] == nw.REMOVED or not start <= int(last["scheduled_at"]) < end:
            continue
        if (unsure_kinds or unsure_days) and unsure(event_id, unsure_kinds, unsure_days):
            continue  # a source that could list it did not answer: its absence proves nothing
        entry["revisions"].append({**last, "revision": int(last["revision"]) + 1, "status": nw.REMOVED, "observed_at": float(observed_at)})
        changed = True
    for event_id in [k for k, v in events.items() if int(v["revisions"][-1]["scheduled_at"]) < observed_at - KEEP_SECONDS]:
        del events[event_id]
        changed = True
    return changed


def event_revisions(events: dict[str, dict[str, Any]]) -> list[nw.EventRevision]:
    return [
        nw.EventRevision(
            event_id=event_id,
            revision=int(rev["revision"]),
            scheduled_at=int(rev["scheduled_at"]),
            impact=str(rev["impact"]),
            currency=rev.get("currency"),
            status=str(rev["status"]),
            time_precision=str(rev["time_precision"]),
            observed_at=float(rev["observed_at"]),
            name=str(rev.get("name") or ""),
        )
        for event_id, entry in events.items()
        for rev in entry["revisions"]
    ]


class CalendarService:
    """The snapshot, its revisions, its schedule and its cache file. Thread-safe."""

    def __init__(
        self,
        provider: CalendarProvider | None,
        *,
        cache_path: str | Path | None,
        refresh_seconds: float,
        max_requests_per_day: int,
        secret: SecretStr | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.provider = provider
        self.provider_name = provider.name if provider is not None else "off"
        self.cache_path = Path(cache_path) if cache_path else None
        self.refresh_seconds = max(float(refresh_seconds), 60.0)
        self.max_requests_per_day = max(int(max_requests_per_day), 0)
        self.stale_after = 2 * self.refresh_seconds + STALE_SLACK
        self._secret = secret
        self._clock = clock
        self._lock = threading.RLock()
        self._events: dict[str, dict[str, Any]] = {}
        self._coverage: tuple[int, int] | None = None
        self._fetched_at: float | None = None  # end of the last attempt, good or not
        self._last_success_at: float | None = None
        self._error: dict[str, str] | None = None
        self._failures = 0
        self._next_due = -math.inf
        self._requests = {"day": "", "count": 0}
        self._bad_rows: list[dict[str, Any]] = []
        self._sources: list[dict[str, Any]] | None = None  # a combined provider's sources at its last answer
        self._stamp_seen: float | None = None
        self._busy = False
        self._windows: tuple[nw.NewsWindow, ...] | None = None
        if provider is not None:
            self._load_cache()

    # --- schedule ---------------------------------------------------------------------------

    def _now(self) -> float:
        return float(self._clock())

    def next_due(self) -> float:
        with self._lock:
            return self._next_due

    def due(self, now: float | None = None) -> bool:
        if self.provider is None:
            return False
        now = self._now() if now is None else now
        with self._lock:
            if now >= self._next_due:
                return True
            if not self.provider.network:
                stamp = self.provider.file_stamp()
                return stamp is not None and stamp != self._stamp_seen
        return False

    def step(self) -> float:
        """Refresh when due. Returns the seconds to wait before the next look."""
        if self.provider is None:
            return WAKE_SECONDS
        if self.due():
            self.refresh()
        with self._lock:
            wait = self._next_due - self._now()
        return min(max(wait, 1.0), WAKE_SECONDS)

    def run(self, stop: threading.Event) -> None:
        """The background loop: until ``stop`` is set."""
        while not stop.is_set():
            try:
                wait = self.step()
            except Exception:  # noqa: BLE001 - the loop must outlive any single bad refresh
                log.exception("calendar: unexpected error")
                wait = WAKE_SECONDS
            stop.wait(wait)

    # --- refresh ----------------------------------------------------------------------------

    def refresh(self) -> bool:
        """One attempt now (counted against the daily cap for a network provider). True on success."""
        provider = self.provider
        if provider is None:
            return False
        now = self._now()
        try:
            unready = provider.not_ready()
        except Exception as error:  # noqa: BLE001 - only its kind is kept
            unready = CalendarError(f"the calendar provider failed ({type(error).__name__})", kind="internal")
        with self._lock:
            if unready is not None:
                # Nothing would be sent (e.g. no key): not counted against the daily cap, and the
                # real cause is shown rather than "daily cap reached".
                self._fetched_at = now
                self._failed(unready, now)
                return False
            if provider.network:
                today = utc_day(now)
                if self._requests["day"] != today:
                    self._requests = {"day": today, "count": 0}
                if self._requests["count"] >= self.max_requests_per_day:
                    self._error = {"kind": "daily_cap", "message": f"daily request cap ({self.max_requests_per_day}) reached"}
                    self._next_due = next_midnight(now) + 60.0
                    self._save_cache()
                    log.warning("calendar: the daily request cap (%d) is reached; next try after 00:00 UTC", self.max_requests_per_day)
                    return False
                self._requests["count"] += 1
                self._save_cache()  # counted before the request: a crash cannot hide one
            self._busy = True
        start, end = coverage(now)
        stamp = provider.file_stamp()
        failure: CalendarError | None = None
        result: FetchResult | None = None
        try:
            result = provider.fetch(start, end)
        except CalendarError as error:
            failure = error
        except Exception as error:  # noqa: BLE001 - only its kind is kept
            failure = CalendarError(f"the calendar provider failed ({type(error).__name__})", kind="internal")
        observed = self._now()
        with self._lock:
            self._busy = False
            self._fetched_at = observed
            if failure is not None or result is None:
                if failure is not None and failure.sources:
                    self._sources = self._source_rows(failure.sources)  # every source failed: say which way
                self._failed(failure or CalendarError("no answer", kind="internal"), observed)
                return False
            merge_fetch(
                self._events, result.events, start, end, observed,
                unsure_kinds=frozenset(result.unsure_kinds), unsure_days=frozenset(result.unsure_days),
            )  # fmt: skip
            self._sources = self._source_rows(result.sources) if result.sources else None
            self._windows = None
            self._coverage = (start, end)
            self._last_success_at = observed
            self._failures = 0
            self._error = None
            self._bad_rows = [{"line": row.line, "reason": row.reason} for row in result.bad_rows[:BAD_ROWS_SHOWN]]
            self._stamp_seen = stamp
            self._next_due = observed + self.refresh_seconds
            self._save_cache()
        log.info(
            "calendar: %s refreshed, %d events in range, %d rows not readable",
            self.provider_name, len(result.events), len(result.bad_rows),
        )  # fmt: skip
        return True

    def _clean(self, text: str) -> str:
        secret = self._secret.get_secret_value() if self._secret is not None else ""
        return short(redact(str(text), secret), 160)

    def _source_rows(self, sources: tuple[SourceStatus, ...]) -> list[dict[str, Any]]:
        """The ``sources`` list of ``block()``: each source's name, whether it answered, its events, its error kind."""
        return [
            {
                "name": short(s.name, 20),
                "ok": bool(s.ok),
                "published": bool(s.published),
                "events": max(int(s.events), 0),
                "error_kind": None if s.error_kind is None else short(s.error_kind, 40),
                "message": None if not s.message else self._clean(s.message),
            }
            for s in sources[:SOURCES_SHOWN]
        ]

    def _failed(self, error: CalendarError, now: float) -> None:
        self._failures += 1
        kind = error.kind
        first = NETWORK_RETRY_FIRST if self.provider is not None and self.provider.network else LOCAL_RETRY_FIRST
        backoff = min(first * 2 ** (self._failures - 1), max(self.refresh_seconds, first))
        if kind in ("no_key", "unauthorized"):
            wait = max(LONG_WAIT, self.refresh_seconds)
        elif kind == "quota":
            wait = next_midnight(now) + 60.0 - now
        elif kind == "throttled":
            asked = error.retry_after
            wait = max(float(asked), 60.0) if asked is not None and math.isfinite(asked) and asked > 0 else max(backoff, 60.0)
        else:
            wait = backoff
        self._next_due = now + wait
        self._error = {"kind": short(kind, 40), "message": self._clean(str(error))}
        self._save_cache()
        log.warning("calendar: refresh failed (%s): %s; next try in %.0f s", self._error["kind"], self._error["message"], wait)

    # --- what others read -------------------------------------------------------------------

    def status(self, now: float | None = None) -> str:
        if self.provider is None:
            return DISABLED
        now = self._now() if now is None else now
        with self._lock:
            if self._last_success_at is None:
                return ERROR if self._error is not None else LOADING
            if now - self._last_success_at > self.stale_after or self._coverage is None or now >= self._coverage[1]:
                return STALE
            return READY

    def covers(self, at: float) -> bool:
        with self._lock:
            return self._coverage is not None and self._coverage[0] <= at < self._coverage[1]

    def unavailable(self, at: float, now: float | None = None) -> bool:
        """Whether the news filter cannot rely on the calendar for the moment ``at``."""
        return self.status(now) != READY or not self.covers(at)

    def windows(self) -> tuple[nw.NewsWindow, ...]:
        with self._lock:
            if self._windows is None:
                self._windows = nw.news_windows(event_revisions(self._events))
            return self._windows

    def active(self, now: float | None = None) -> dict[str, Any] | None:
        """The window span that contains ``now`` (as known now), or None."""
        now = self._now() if now is None else now
        return window_dict(nw.active_window(self.windows(), now))

    def upcoming(self, now: float | None = None) -> dict[str, Any] | None:
        """The next event that opens a window, or None."""
        now = self._now() if now is None else now
        with self._lock:
            return self._next_event(now)

    def block(self, now: float | None = None) -> dict[str, Any]:
        """The ``calendar`` part of GET /api/news, without the filter's mode."""
        now = self._now() if now is None else now
        status = self.status(now)
        windows = self.windows()
        with self._lock:
            shown = self._shown_events(now)
            in_range = [e for e in shown if self._coverage and self._coverage[0] <= e["scheduled_at"] < self._coverage[1]]
            return {
                "status": status,
                "provider": self.provider_name,
                "empty": status == READY and not in_range,
                "fetched_at": self._fetched_at,
                "last_success_at": self._last_success_at,
                "age_seconds": None if self._last_success_at is None else round(now - self._last_success_at, 1),
                "coverage": None if self._coverage is None else {"start": self._coverage[0], "end": self._coverage[1]},
                "error": None if self._error is None else dict(self._error),
                "refresh_seconds": self.refresh_seconds if self.provider is not None else None,
                "next_refresh_at": None if self.provider is None or not math.isfinite(self._next_due) else self._next_due,
                "requests_today": self._requests["count"] if self._requests["day"] == utc_day(now) else 0,
                "max_requests_per_day": self.max_requests_per_day if self.provider is not None and self.provider.network else None,
                "bad_rows": list(self._bad_rows),
                "sources": None if self._sources is None else [dict(row) for row in self._sources],
                "next_event": self._next_event(now),
                "active_window": window_dict(nw.active_window(windows, now)),
                "events": shown,
            }

    def events_between(self, start: float, end: float) -> list[dict[str, Any]]:
        """Every kept event scheduled in ``[start, end)``, in the shape of ``block()["events"]``, oldest first.

        For the AI digest, whose input looks 72 h back (``block()`` shows events from 24 h back only).
        Events older than ``KEEP_SECONDS`` (3 days) are not kept, so nothing older can come back.
        """
        with self._lock:
            return [row for row in self._event_rows(start) if row["scheduled_at"] < end]

    def _shown_events(self, now: float) -> list[dict[str, Any]]:
        return self._event_rows(now - DAY)[:EVENTS_SHOWN]

    def _event_rows(self, since: float) -> list[dict[str, Any]]:
        rows = []
        for event_id, entry in self._events.items():
            last = entry["revisions"][-1]
            if int(last["scheduled_at"]) < since:
                continue
            revision = nw.EventRevision(
                event_id, int(last["revision"]), int(last["scheduled_at"]), last["impact"], last.get("currency"),
                last["status"], last["time_precision"], float(last["observed_at"]), last.get("name") or "",
            )  # fmt: skip
            opens = nw.opens_window(revision)
            # The time it had before it last moved (the page's "the time moved" note), or None.
            moved_from = next(
                (int(r["scheduled_at"]) for r in reversed(entry["revisions"][:-1]) if int(r["scheduled_at"]) != int(last["scheduled_at"])),
                None,
            )
            rows.append(
                {
                    "id": event_id,
                    "provider": entry.get("provider", self.provider_name),
                    "name": last.get("name") or "",
                    "currency": last.get("currency"),
                    "impact": last["impact"],
                    "scheduled_at": int(last["scheduled_at"]),
                    "time_precision": last["time_precision"],
                    "status": last["status"],
                    "actual": last.get("actual"),
                    "forecast": last.get("forecast"),
                    "previous": last.get("previous"),
                    "source_url": last.get("source_url"),
                    "provider_revision": last.get("provider_revision"),
                    "observed_at": float(last["observed_at"]),
                    "revision": int(last["revision"]),
                    "revisions": len(entry["revisions"]),
                    "previous_scheduled_at": moved_from,
                    "opens_window": opens,
                    "window": {"start": int(last["scheduled_at"]) - nw.BEFORE_SECONDS, "end": int(last["scheduled_at"]) + nw.AFTER_SECONDS}
                    if opens
                    else None,
                }
            )
        rows.sort(key=lambda r: (r["scheduled_at"], r["id"]))
        return rows

    def _next_event(self, now: float) -> dict[str, Any] | None:
        best = None
        for event_id, entry in self._events.items():
            last = entry["revisions"][-1]
            revision = nw.EventRevision(
                event_id, int(last["revision"]), int(last["scheduled_at"]), last["impact"], last.get("currency"),
                last["status"], last["time_precision"], float(last["observed_at"]), last.get("name") or "",
            )  # fmt: skip
            if not nw.opens_window(revision) or revision.scheduled_at <= now:
                continue
            if best is None or (revision.scheduled_at, event_id) < (best.scheduled_at, best.event_id):
                best = revision
        if best is None:
            return None
        return {
            "id": best.event_id,
            "name": best.name,
            "currency": best.currency,
            "impact": best.impact,
            "scheduled_at": best.scheduled_at,
            "revision": best.revision,
            "in_seconds": round(best.scheduled_at - now, 1),
            "window": {"start": best.scheduled_at - nw.BEFORE_SECONDS, "end": best.scheduled_at + nw.AFTER_SECONDS},
        }

    # --- cache file -------------------------------------------------------------------------

    def _save_cache(self) -> None:
        if self.cache_path is None:
            return
        data = {
            "version": CACHE_VERSION,
            "provider": self.provider_name,
            "fetched_at": self._fetched_at,
            "last_success_at": self._last_success_at,
            "coverage": None if self._coverage is None else list(self._coverage),
            "error": self._error,
            "failures": self._failures,
            "next_due": self._next_due if math.isfinite(self._next_due) else None,
            "requests": dict(self._requests),
            "bad_rows": self._bad_rows,
            "sources": self._sources,
            "events": self._events,
        }
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.cache_path.with_name(self.cache_path.name + ".tmp")
            temporary.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False), encoding="utf-8")
            os.replace(temporary, self.cache_path)
        except (OSError, ValueError) as error:
            log.warning("calendar: the cache file could not be written (%s)", type(error).__name__)

    def _load_cache(self) -> None:
        if self.cache_path is None or not self.cache_path.exists():
            return
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("version") != CACHE_VERSION:
                raise ValueError("unknown cache version")
            if data.get("provider") != self.provider_name:
                log.info("calendar: the cache belongs to provider %s; not used", short(data.get("provider"), 30))
                return
            events = data.get("events") or {}
            if not isinstance(events, dict):
                raise ValueError("events")
            for event_id, entry in events.items():
                revisions = entry["revisions"]
                if not isinstance(event_id, str) or not revisions:
                    raise ValueError("event")
                for rev in revisions:
                    int(rev["scheduled_at"]), float(rev["observed_at"]), int(rev["revision"])
                    if rev["impact"] not in nw.IMPACTS or rev["status"] not in nw.STATUSES or rev["time_precision"] not in nw.PRECISIONS:
                        raise ValueError("revision")
            cover = data.get("coverage")
            requests = data.get("requests") or {}
            self._events = events
            self._coverage = (int(cover[0]), int(cover[1])) if cover else None
            self._fetched_at = _float_or_none(data.get("fetched_at"))
            self._last_success_at = _float_or_none(data.get("last_success_at"))
            error = data.get("error")
            self._error = {"kind": short(error.get("kind"), 40), "message": short(error.get("message"), 160)} if isinstance(error, dict) else None
            self._failures = int(data.get("failures") or 0)
            self._requests = {"day": str(requests.get("day") or ""), "count": int(requests.get("count") or 0)}
            self._bad_rows = [r for r in (data.get("bad_rows") or []) if isinstance(r, dict)][:BAD_ROWS_SHOWN]
            self._sources = _cached_sources(data.get("sources"))  # absent in caches written before 2026-12-03
        except (OSError, ValueError, TypeError, KeyError, IndexError) as error:
            log.warning("calendar: the cache file could not be read (%s); starting without it", type(error).__name__)
            self._events, self._coverage, self._last_success_at, self._fetched_at = {}, None, None, None
            self._sources = None
            return
        # The schedule survives a restart: a fresh snapshot is not asked for again, a back-off is kept.
        stored = _float_or_none(data.get("next_due"))
        if self._last_success_at is not None:
            due = self._last_success_at + self.refresh_seconds
            self._next_due = max(due, stored) if stored is not None and self._error is not None else due
        elif stored is not None:
            self._next_due = stored
        if self._coverage is not None and self._now() >= self._coverage[1] - DAY:
            self._next_due = min(self._next_due, self._now())  # the coverage is about to run out
        if self.provider is not None and not self.provider.network:
            self._next_due = -math.inf  # a local file is read at start-up
        self._windows = None


_SOURCE_KEYS = {"name", "ok", "published", "events", "error_kind", "message"}


def _cached_sources(value: Any) -> list[dict[str, Any]] | None:
    """The cache's ``sources`` list when every row has the shape ``_source_rows`` writes; None otherwise.

    A missing or odd list costs only the page's sources line, never the cached snapshot.
    """
    if not isinstance(value, list) or not value:
        return None
    rows: list[dict[str, Any]] = []
    for row in value[:SOURCES_SHOWN]:
        if not isinstance(row, dict) or set(row) != _SOURCE_KEYS:
            return None
        events = row["events"]
        if (
            not isinstance(row["name"], str) or not isinstance(row["ok"], bool) or not isinstance(row["published"], bool)
            or isinstance(events, bool) or not isinstance(events, int)
            or not isinstance(row["error_kind"], (str, type(None))) or not isinstance(row["message"], (str, type(None)))
        ):  # fmt: skip
            return None
        rows.append(
            {
                "name": short(row["name"], 20),
                "ok": row["ok"],
                "published": row["published"],
                "events": max(events, 0),
                "error_kind": None if row["error_kind"] is None else short(row["error_kind"], 40),
                "message": None if row["message"] is None else short(row["message"], 160),
            }
        )
    return rows


def _float_or_none(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def window_dict(span: nw.MergedWindow | None) -> dict[str, Any] | None:
    if span is None:
        return None
    return {
        "start": span.start,
        "end": span.end,
        "events": [
            {"id": w.event_id, "name": w.name, "scheduled_at": w.scheduled_at, "revision": w.revision} for w in span.windows
        ],
    }
