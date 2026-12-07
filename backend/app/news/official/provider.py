"""The official calendar: BEA, the Federal Reserve Board, the New York Fed and Forex Factory, combined.

``TRADEPILOT_CALENDAR_PROVIDER=official``. Free and keyless: ``not_ready`` is always None
and nothing secret is ever sent.

One refresh
    reads up to five small files from four hosts, each through ``common.fetch_bytes``
    (capped, generic User-Agent, https only): BEA's release schedule (``bea``, www.bea.gov),
    the Board's calendar.json (``fedboard``, www.federalreserve.gov), the New York Fed's
    month page for the current New York month and the next one when the range reaches it
    (``nyfed``, www.newyorkfed.org; at most ``MAX_NYFED_PAGES`` = 2, enough for the
    service's 16-day range; a month that has ended is never asked for, since the site
    keeps only the current month) and Forex Factory's weekly export (``forexfactory``,
    nfs.faireconomy.media). The service counts the whole refresh once against its daily
    cap (``network = True``). Forex Factory is asked at most once an hour
    (``forexfactory.MIN_REFRESH_SECONDS``) and, after a 429, not before its Retry-After: a
    sooner refresh uses its last good answer again, or goes without it (error kind
    ``skipped``).

Combination (``combine``, pure)
    Events are grouped by (kind, New York date). The main event's time comes from the
    first source in the kind's order that lists it (``SOURCE_ORDER``: GDP and PCE BEA,
    NY Fed, Forex Factory; FOMC_* the Fed, Forex Factory; the others NY Fed, Forex
    Factory); its id is ``"<KIND>:<YYYY-MM-DD>"``. Every other distinct time (60 s or more
    from the main time and from each other) that any source gives for the same kind and
    day becomes an extra event ``"<KIND>:<YYYY-MM-DD>:alt:<HHMM UTC>"`` with the same impact
    and the name plus " (өөр эх сурвалжийн цаг)", so a window opens at both times: when
    the sources disagree, the cautious choice. Name: the kind's short Mongolian name;
    currency USD; impact, source link from ``common.KINDS``; precision exact (every source
    gives a clock time); status scheduled; forecast / previous from Forex Factory's
    headline row when it lists the release (the row ``forexfactory.headline_rank`` puts
    first; its units may leave them null); ``provider_revision`` names the sources that
    agree on that time in plain words ("BEA 20310901T100000Z/0, NY Fed, Forex Factory").
    Only events with ``start <= scheduled_at < end`` are returned.

Partial failure (``uncertainty``, pure): never a false "removed"
    A source that fails leaves the others' events in the answer. Every kind that source
    can report (its titles in ``common.KINDS``) is *unsure* for this refresh
    (``FetchResult.unsure_kinds``): the service then gives no ``removed`` revision to an
    event of that kind, since its absence proves nothing. The same holds for a source that
    answered with unreadable rows (``bad_rows``): the row it could not read may be the
    event that seems to be missing.
    A New York Fed month not published yet (the next month; HTTP 200 with its "Page Not
    Found" page, or HTTP 404) is not a failure, but every NY Fed kind is unsure on the New
    York days of that month (``FetchResult.unsure_days``, written ``"<KIND>:<YYYY-MM-DD>"``);
    so are days of a month the provider did not ask for (one that has ended, or one past
    the two pages). The *current* month (by the provider's clock, New York time) not
    published is unexpected and counts as a failure (kind ``not_published``, or
    ``http_404`` for a 404); so does a published month page that lists none of the NY Fed
    kinds (``bad_payload``: a changed layout, since no real month is without them).
    BEA and the Fed cover only the years their files list (the Fed's holds the current
    year): their kinds are unsure on days of another year.
    Gaps: a kind that a source lists nowhere in a period it covers (a NY Fed month page; a
    BEA or Fed year the range touches) is unsure in that period. Each of these releases
    comes at least once a month (NY Fed) or a year (BEA, the Fed), so a renamed title or a
    changed layout must not read as a cancellation. Forex Factory covers only its week and
    claims no coverage.

Stand-ins: the main time is not moved by a source that said nothing for sure
    For BEA, the Fed and each New York Fed month page the provider keeps, per kind, that
    kind's events from the latest answer that was sure about it (it answered, was published,
    had no unreadable row, and the kind was no gap there), for at most ``CARRY_SECONDS``.
    When a later answer is unsure about a kind (it failed, has an unreadable row, or lists
    the kind nowhere), the kept events of that kind stand in for each (kind, New York date)
    the new answer does not list (``SourceOutcome.carried``; their ``provider_revision``
    part says "(earlier answer)").
    They take part in the combination like fresh events, so the main event keeps the time
    the agency gave and another source's different time becomes an alt event: windows are
    added, never moved. The source still shows as failed in ``sources``, and its kinds stay
    unsure. Known limit: the kept answers live in memory only. In the first refreshes after
    a restart, while an agency fails, the next source in the order gives its main times;
    where the two disagree the main event moves (a revision, never a removal) until the
    agency answers again.

Every source failing
    raises ``CalendarError`` with the most common error kind among them (ties broken by
    ``TELLING``; ``throttled`` carries the longest Retry-After), and the per-source list in
    ``CalendarError.sources``: the service keeps its snapshot, backs off and shows which
    source failed how.

Outside TradePilot
    Forex Factory's data never leaves TradePilot: ``shareable_time`` tells the AI digest
    which events it may pass on (a main event whose time an agency gave), and the digest
    never passes on an official event's forecast or previous (Forex Factory's numbers).
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import Callable, Iterable

from backend.app.core import newswindow as nw
from backend.app.news.base import BadRow, CalendarError, CalendarEvent, CalendarProvider, FetchResult, SourceStatus, short
from backend.app.news.official import bea, fedboard, forexfactory, nyfed
from backend.app.news.official import common as c

NAME = "official"
LABELS = {"bea": "BEA", "fed": "Fed", "nyfed": "NY Fed", "ff": "Forex Factory"}
PRIORITY = ("bea", "fed", "nyfed", "ff")  # the official agencies first, Forex Factory last
ALT_MIN_SECONDS = 60  # times closer than this are the same time
ALT_SUFFIX = " (өөр эх сурвалжийн цаг)"
ALT_MARK = ":alt:"
EARLIER = "(earlier answer)"  # marks a stand-in event's source in provider_revision
MAX_NYFED_PAGES = 2
CARRY_SECONDS = 3 * 86400  # kept events stand in for at most this long (a weekend-long outage)
REVISION_MAX = 120
MESSAGE_MAX = 160
# The order in which a common error kind explains a refresh in which every source failed.
TELLING = (
    "network", "timeout", "throttled", "blocked", "redirected", "too_large", "bad_payload",
    "not_published", "http_404", "skipped", "internal",
)  # fmt: skip

# Which kinds each source can report (it has titles for them), and each kind's order of sources.
REPORTS: dict[str, frozenset[str]] = {
    source: frozenset(kind.key for kind in c.KINDS if kind.patterns(source)) for source in c.SOURCES
}
SOURCE_ORDER: dict[str, tuple[str, ...]] = {
    kind.key: tuple(source for source in PRIORITY if kind.patterns(source)) for kind in c.KINDS
}


# --- New York days and months of a range -------------------------------------------------------


def new_york_days(start: int, end: int) -> list[str]:
    """The New York dates ("YYYY-MM-DD") that [start, end) touches, in order; [] for an empty range."""
    if end <= start:
        return []
    first = date.fromisoformat(c.new_york_date(start))
    last = date.fromisoformat(c.new_york_date(end - 1))
    return [(first + timedelta(days=offset)).isoformat() for offset in range((last - first).days + 1)]


def months_of(days: Iterable[str]) -> list[tuple[int, int]]:
    """The (year, month) of each New York month among ``days``, in order."""
    months: list[tuple[int, int]] = []
    for day in days:
        month = (int(day[:4]), int(day[5:7]))
        if not months or months[-1] != month:
            months.append(month)
    return months


# --- one source's outcome ---------------------------------------------------------------------


@dataclass(frozen=True)
class SourceOutcome:
    """What one source gave in one refresh, as the combination and the uncertainty rules need it."""

    status: SourceStatus
    events: tuple[c.SourceEvent, ...] = ()
    bad_rows: tuple[BadRow, ...] = ()
    usable: bool = False  # it answered at least in part (a failed source with no part read is not)
    covers: frozenset[str] | None = None  # years "YYYY" / months "YYYY-MM" it lists; None: claims no coverage
    retry_after: float | None = None
    gaps: frozenset[str] = frozenset()  # "<KIND>:<YYYY>" / "<KIND>:<YYYY-MM>": a covered period without that kind
    carried: tuple[c.SourceEvent, ...] = ()  # kept events of an earlier answer standing in (module docstring)


def covered(day: str, covers: frozenset[str]) -> bool:
    """Whether a New York date falls in one of the years or months a source lists."""
    return day[:4] in covers or day[:7] in covers


def in_gap(kind: str, day: str, gaps: frozenset[str]) -> bool:
    """Whether a source lists no event of ``kind`` in the year or month of a New York date it covers."""
    return f"{kind}:{day[:4]}" in gaps or f"{kind}:{day[:7]}" in gaps


def gaps_of(kinds: Iterable[str], events: Iterable[c.SourceEvent], periods: Iterable[str]) -> frozenset[str]:
    """``"<KIND>:<period>"`` for each kind with no event in a period ("YYYY" or "YYYY-MM") among ``periods``."""
    periods = tuple(periods)
    lengths = {len(period) for period in periods}
    listed = {(e.kind, e.et_date[:length]) for e in events for length in lengths}
    return frozenset(f"{kind}:{period}" for period in periods for kind in kinds if (kind, period) not in listed)


def failed_outcome(name: str, error: CalendarError) -> SourceOutcome:
    """A source that gave nothing: its kinds become unsure."""
    status = SourceStatus(name, ok=False, error_kind=short(error.kind, 40), message=short(str(error), MESSAGE_MAX) or None)
    return SourceOutcome(status, retry_after=error.retry_after)


def read_outcome(
    name: str, read: c.SourceRead, start: int, end: int, *, years: bool, note: str | None = None
) -> SourceOutcome:
    """A source that answered. ``years``: it covers the years its events fall in (BEA, the Fed); the gaps are
    then the kinds it lists nowhere in a covered year the range touches."""
    events = tuple(read.events)
    message = "; ".join(text for text in (read.note, note) if text) or None
    status = SourceStatus(
        name, ok=True, published=read.published, events=sum(1 for e in events if start <= e.scheduled_at < end),
        message=None if message is None else short(message, MESSAGE_MAX),
    )  # fmt: skip
    covers = frozenset(e.et_date[:4] for e in events) if years else None
    gaps: frozenset[str] = frozenset()
    if covers is not None:
        touched = sorted({day[:4] for day in new_york_days(start, end)} & covers)
        gaps = gaps_of(REPORTS.get(name, frozenset()), events, touched)
    return SourceOutcome(status, events, tuple(read.bad_rows), usable=True, covers=covers, gaps=gaps)


def attempt(label: str, call: Callable[[], c.SourceRead]) -> tuple[c.SourceRead | None, CalendarError | None]:
    """(read, None) or (None, error): one source's read, any failure turned into a CalendarError."""
    failure: CalendarError | None = None
    try:
        return call(), None
    except CalendarError as error:
        failure = error
    except Exception as error:  # noqa: BLE001 - a parser bug costs one source, never the whole refresh
        failure = CalendarError(f"the {label} reader failed ({type(error).__name__})", kind="internal")
    return None, failure


def earlier(stamp: str | None) -> str:
    """A stand-in event's ``source_revision``: its own stamp, if any, marked as an earlier answer."""
    return f"{stamp} {EARLIER}" if stamp else EARLIER


def stand_in(
    kept: Iterable[c.SourceEvent], events: Iterable[c.SourceEvent], kinds: frozenset[str]
) -> tuple[c.SourceEvent, ...]:
    """The kept events of ``kinds`` for each (kind, New York date) ``events`` does not list, marked as earlier."""
    present = {(e.kind, e.et_date) for e in events}
    return tuple(
        replace(e, source_revision=earlier(e.source_revision))
        for e in kept
        if e.kind in kinds and (e.kind, e.et_date) not in present
    )


def with_note(outcome: SourceOutcome, carried: tuple[c.SourceEvent, ...], kept_at: float | None) -> SourceOutcome:
    """``outcome`` with its stand-in events, and a note about them in its message."""
    if not carried or kept_at is None:
        return outcome
    note = f"its answer of {utc_stamp(kept_at)} UTC stands in for {len(carried)} events"
    message = short("; ".join(text for text in (outcome.status.message, note) if text), MESSAGE_MAX)
    return replace(outcome, status=replace(outcome.status, message=message or None), carried=carried)


# --- the rules (pure) -------------------------------------------------------------------------


def uncertainty(outcomes: Iterable[SourceOutcome], days: list[str]) -> tuple[frozenset[str], frozenset[str]]:
    """(unsure kinds, unsure "<KIND>:<YYYY-MM-DD>" days) of one refresh (module docstring)."""
    kinds: set[str] = set()
    pairs: set[str] = set()
    for outcome in outcomes:
        reported = REPORTS.get(outcome.status.name, frozenset())
        if not outcome.status.ok or outcome.bad_rows:
            kinds |= reported  # it failed, or a row it could not read may be the missing event
        elif outcome.covers is not None:
            for day in days:
                if not covered(day, outcome.covers):
                    pairs |= {f"{kind}:{day}" for kind in reported}
                else:
                    pairs |= {f"{kind}:{day}" for kind in reported if in_gap(kind, day, outcome.gaps)}
    return frozenset(kinds), frozenset(p for p in pairs if p.split(":", 1)[0] not in kinds)


def all_failed(outcomes: Iterable[SourceOutcome]) -> CalendarError:
    """The error for a refresh in which no source answered: the most common kind, the per-source list."""
    outcomes = tuple(outcomes)
    kinds = [o.status.error_kind or "internal" for o in outcomes]

    def rank(kind: str) -> tuple[int, int, str]:
        return -kinds.count(kind), TELLING.index(kind) if kind in TELLING else len(TELLING), kind

    kind = min(set(kinds), key=rank) if kinds else "internal"
    waits = [o.retry_after for o in outcomes if o.status.error_kind == "throttled" and o.retry_after is not None]
    retry_after = max(waits) if kind == "throttled" and waits else None
    detail = ", ".join(f"{LABELS.get(o.status.name, o.status.name)}: {o.status.error_kind}" for o in outcomes)
    return CalendarError(
        short(f"every calendar source failed ({detail})", MESSAGE_MAX),
        kind=kind, retry_after=retry_after, sources=tuple(o.status for o in outcomes),
    )  # fmt: skip


def combined_bad_rows(outcomes: Iterable[SourceOutcome]) -> tuple[BadRow, ...]:
    """Every source's unreadable rows, each reason led by the source's name, at most ``common.MAX_BAD_ROWS``."""
    rows = [
        BadRow(row.line, short(f"{LABELS.get(o.status.name, o.status.name)}: {row.reason}", 120))
        for o in outcomes
        for row in o.bad_rows
    ]
    return tuple(rows[: c.MAX_BAD_ROWS])


def utc_hhmm(seconds: int) -> str:
    return time.strftime("%H%M", time.gmtime(seconds))


def utc_stamp(seconds: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.gmtime(int(seconds)))


def agreement(members: list[c.SourceEvent], at: int, order: tuple[str, ...]) -> str:
    """The sources that give this time, in the kind's order, in plain words (BEA with its DTSTAMP/SEQUENCE)."""
    parts = []
    for source in order:
        hits = [e for e in members if e.source == source and abs(e.scheduled_at - at) < ALT_MIN_SECONDS]
        if not hits:
            continue
        stamp = next((e.source_revision for e in hits if e.source_revision), None)
        parts.append(f"{LABELS[source]} {stamp}" if stamp else LABELS[source])
    return short(", ".join(parts), REVISION_MAX)


def headline_values(kind: str, members: list[c.SourceEvent], at: int) -> tuple[float | None, float | None]:
    """(forecast, previous) of Forex Factory's headline row of the release, or (None, None)."""
    rows = [e for e in members if e.source == forexfactory.SOURCE]
    if not rows:
        return None, None
    best = min(rows, key=lambda e: (forexfactory.headline_rank(kind, e.title), abs(e.scheduled_at - at), e.scheduled_at))
    return best.forecast, best.previous


def group_events(kind: str, day: str, members: list[c.SourceEvent]) -> list[CalendarEvent]:
    """The main event of one (kind, New York date) and an alt event for each other distinct time."""
    info = c.KIND_BY_KEY[kind]
    order = SOURCE_ORDER[kind]
    main_source = next(s for s in order if any(e.source == s for e in members))
    main_at = min(e.scheduled_at for e in members if e.source == main_source)
    times = [main_at]
    for at in sorted(e.scheduled_at for e in members):
        if all(abs(at - chosen) >= ALT_MIN_SECONDS for chosen in times):
            times.append(at)
    forecast, previous = headline_values(kind, members, main_at)

    def make(event_id: str, name: str, at: int) -> CalendarEvent:
        return CalendarEvent(
            id=event_id, provider=NAME, name=name, currency="USD", impact=info.impact, scheduled_at=int(at),
            time_precision=nw.EXACT, status=nw.SCHEDULED, forecast=forecast, previous=previous,
            source_url=info.source_url, provider_revision=agreement(members, at, order) or None,
        )  # fmt: skip

    events = [make(f"{kind}:{day}", info.name_mn, main_at)]
    events += [make(f"{kind}:{day}{ALT_MARK}{utc_hhmm(at)}", info.name_mn + ALT_SUFFIX, at) for at in times[1:]]
    return events


def combine(events: Iterable[c.SourceEvent], start: int, end: int) -> tuple[CalendarEvent, ...]:
    """The calendar events of the sources' events (module docstring), inside [start, end), by time then id.

    An event of a kind outside ``common.KINDS``, or from a source that kind's order does
    not name, is ignored.
    """
    groups: dict[tuple[str, str], list[c.SourceEvent]] = {}
    for event in events:
        order = SOURCE_ORDER.get(event.kind)
        if not order or event.source not in order:
            continue
        groups.setdefault((event.kind, event.et_date), []).append(event)
    made = [made for (kind, day), members in groups.items() for made in group_events(kind, day, members)]
    return tuple(sorted((e for e in made if start <= e.scheduled_at < end), key=lambda e: (e.scheduled_at, e.id)))


def shareable_time(event_id: str, provider_revision: str | None) -> bool:
    """Whether an official event may be passed outside TradePilot (to the AI digest): a main event whose time an
    agency gave (BEA, the Fed, the NY Fed lead its ``provider_revision``), never an alt event or a time that only
    Forex Factory gave. Its forecast / previous are Forex Factory's and are never passed on at all."""
    if ALT_MARK in event_id:
        return False
    first = (provider_revision or "").split(",", 1)[0].strip()
    return any(first == LABELS[s] or first.startswith(LABELS[s] + " ") for s in c.OFFICIAL_SOURCES)


# --- the provider -----------------------------------------------------------------------------


class OfficialCalendar(CalendarProvider):
    """The four sources behind ``base.CalendarProvider`` (module docstring)."""

    name = NAME
    network = True

    def __init__(
        self, *, get: c.Get | None = None, timeout: float = c.TIMEOUT, clock: Callable[[], float] = time.time
    ) -> None:
        self._get = get  # None: common.fetch_bytes, looked up at call time
        self._timeout = timeout
        self._clock = clock  # the current New York month, the hourly Forex Factory limit, the stand-ins' age
        self._lock = threading.Lock()
        self._ff_asked_at: float | None = None
        self._ff_last: c.SourceRead | None = None
        self._ff_wait_until: float | None = None  # Forex Factory's own Retry-After, after a 429
        # "bea", "fed", "nyfed:YYYY-MM" -> kind -> (when, its events in the latest answer sure about that kind)
        self._kept: dict[str, dict[str, tuple[float, tuple[c.SourceEvent, ...]]]] = {}

    def __repr__(self) -> str:
        return "OfficialCalendar()"

    def not_ready(self) -> CalendarError | None:
        return None  # keyless

    def fetch(self, start: int, end: int) -> FetchResult:
        get = self._get or c.fetch_bytes
        outcomes = (
            self._read_file(bea.SOURCE, "BEA", lambda: bea.fetch(get, self._timeout), start, end),
            self._read_file(fedboard.SOURCE, "Federal Reserve", lambda: fedboard.read(get, self._timeout), start, end),
            self._read_nyfed(get, start, end),
            self._read_ff(get, start, end),
        )
        if not any(o.usable for o in outcomes):
            raise all_failed(outcomes)
        unsure_kinds, unsure_days = uncertainty(outcomes, new_york_days(start, end))
        return FetchResult(
            combine((e for o in outcomes for e in (*o.events, *o.carried)), start, end),
            combined_bad_rows(outcomes),
            sources=tuple(o.status for o in outcomes),
            unsure_kinds=unsure_kinds,
            unsure_days=unsure_days,
        )

    # --- the kept answers -------------------------------------------------------------------

    def _keep(
        self, key: str, now: float, events: tuple[c.SourceEvent, ...], reported: frozenset[str], unsure: frozenset[str]
    ) -> tuple[tuple[c.SourceEvent, ...], float | None]:
        """Keep this answer's events of each kind it is sure about; return (the kept events that stand in for the
        kinds it is unsure about, the time of the oldest answer they come from)."""
        with self._lock:
            kept = self._kept.setdefault(key, {})
            for kind in reported - unsure:
                kept[kind] = (now, tuple(e for e in events if e.kind == kind))
            usable = {kind: (at, old) for kind, (at, old) in kept.items() if kind in unsure and 0 <= now - at <= CARRY_SECONDS}
            for name, kinds in list(self._kept.items()):
                for kind in [k for k, (at, _) in kinds.items() if not 0 <= now - at <= CARRY_SECONDS]:
                    del kinds[kind]
                if not kinds:
                    del self._kept[name]
        carried = stand_in((e for _, old in usable.values() for e in old), events, unsure)
        return carried, min((usable[e.kind][0] for e in carried), default=None)

    # --- the sources ------------------------------------------------------------------------

    def _read_file(
        self, name: str, label: str, call: Callable[[], c.SourceRead], start: int, end: int
    ) -> SourceOutcome:
        """BEA or the Fed: one file, covering the years it lists."""
        now = float(self._clock())
        reported = REPORTS[name]
        read, error = attempt(label, call)
        if read is None:
            outcome = failed_outcome(name, error or CalendarError("no answer", kind="internal"))
            return with_note(outcome, *self._keep(name, now, (), reported, reported))
        outcome = read_outcome(name, read, start, end, years=True)
        unsure = reported if outcome.bad_rows else frozenset(gap.split(":", 1)[0] for gap in outcome.gaps)
        return with_note(outcome, *self._keep(name, now, outcome.events, reported, unsure))

    def _read_nyfed(self, get: c.Get, start: int, end: int) -> SourceOutcome:
        """The current month's page and the next one's when the range reaches it (module docstring)."""
        now = float(self._clock())
        reported = REPORTS[nyfed.SOURCE]
        current = c.new_york_date(now)[:7]
        months = months_of(new_york_days(start, end))
        past = [f"{y:04d}-{m:02d}" for y, m in months if f"{y:04d}-{m:02d}" < current]
        asked = [(y, m) for y, m in months if f"{y:04d}-{m:02d}" >= current]
        events: list[c.SourceEvent] = []
        carried: list[c.SourceEvent] = []
        kept_at: list[float] = []
        bad: list[BadRow] = []
        covers: set[str] = set()
        gaps: set[str] = set()
        waiting: list[str] = []
        errors: list[CalendarError] = []
        notes: list[str] = []

        def stand_ins(key: str, listed: tuple[c.SourceEvent, ...], unsure: frozenset[str]) -> None:
            more, at = self._keep(f"nyfed:{key}", now, listed, reported, unsure)
            carried.extend(more)
            kept_at.extend([at] if more and at is not None else [])

        for year, month in asked[:MAX_NYFED_PAGES]:
            key = f"{year:04d}-{month:02d}"
            read, error = attempt("New York Fed", lambda: nyfed.fetch_month(year, month, get, self._timeout))
            if read is None or not read.published:
                if read is None and error is not None and error.kind == "http_404" and key != current:
                    waiting.append(key)
                elif read is None:
                    errors.append(error or CalendarError("no answer", kind="internal"))
                elif key == current:
                    errors.append(CalendarError(f"the New York Fed has not published the current month ({key})", kind="not_published"))
                else:
                    waiting.append(key)
                stand_ins(key, (), reported)
                continue
            if not read.events and not read.bad_rows:
                errors.append(CalendarError(f"the New York Fed page for {key} lists none of its usual releases", kind="bad_payload"))
                stand_ins(key, (), reported)
                continue
            covers.add(key)
            events.extend(read.events)
            bad.extend(read.bad_rows)
            missing = gaps_of(reported, read.events, [key])
            gaps |= missing
            if missing:
                notes.append(f"{key} lists no {', '.join(sorted(gap.split(':', 1)[0] for gap in missing))}")
            if read.note:
                notes.append(read.note)
            stand_ins(key, read.events, reported if read.bad_rows else frozenset(gap.split(":", 1)[0] for gap in missing))
        not_asked = [f"{y:04d}-{m:02d}" for y, m in asked[MAX_NYFED_PAGES:]]
        parts = [str(e) for e in errors]
        parts += [f"not published yet: {', '.join(waiting)}"] if waiting else []
        parts += [f"not asked: {', '.join(not_asked)}"] if not_asked else []
        parts += [f"ended, not asked: {', '.join(past)}"] if past else []
        message = short("; ".join(parts + notes), MESSAGE_MAX) or None
        status = SourceStatus(
            nyfed.SOURCE, ok=not errors, published=not waiting,
            events=sum(1 for e in events if start <= e.scheduled_at < end),
            error_kind=short(errors[0].kind, 40) if errors else None, message=message,
        )  # fmt: skip
        outcome = SourceOutcome(
            status, tuple(events), tuple(bad), usable=bool(covers) or not errors, covers=frozenset(covers),
            retry_after=next((e.retry_after for e in errors if e.retry_after is not None), None), gaps=frozenset(gaps),
        )  # fmt: skip
        return with_note(outcome, tuple(carried), min(kept_at) if kept_at else None)

    def _read_ff(self, get: c.Get, start: int, end: int) -> SourceOutcome:
        """This week's export: at most once an hour (its last good answer is used again within the hour), and
        after a 429 not before the Retry-After it asked for."""
        with self._lock:
            now = float(self._clock())
            asked = self._ff_asked_at
            hourly = asked is not None and 0 <= now - asked < forexfactory.MIN_REFRESH_SECONDS
            told = asked is not None and self._ff_wait_until is not None and asked <= now < self._ff_wait_until
            if hourly or told:
                last = self._ff_last
                if last is None:
                    if told and self._ff_wait_until is not None:
                        reason = f"Forex Factory asked to wait until {utc_stamp(self._ff_wait_until)} UTC"
                    else:
                        reason = "Forex Factory is asked at most once an hour; its last answer failed"
                    return failed_outcome(forexfactory.SOURCE, CalendarError(reason, kind="skipped"))
                note = f"asked at most once an hour: the answer of {utc_hhmm(int(asked or now))} UTC is used again"
                return read_outcome(forexfactory.SOURCE, last, start, end, years=False, note=note)
            self._ff_asked_at = now
            self._ff_wait_until = None
        read, error = attempt("Forex Factory", lambda: forexfactory.fetch_week(get, self._timeout))
        with self._lock:
            if read is not None:
                self._ff_last = read  # a failed ask keeps the last good answer for the rest of the hour
            if error is not None and error.kind == "throttled" and error.retry_after is not None and error.retry_after > 0:
                self._ff_wait_until = now + min(float(error.retry_after), c.MAX_RETRY_AFTER)
        if read is None:
            return failed_outcome(forexfactory.SOURCE, error or CalendarError("no answer", kind="internal"))
        return read_outcome(forexfactory.SOURCE, read, start, end, years=False)
