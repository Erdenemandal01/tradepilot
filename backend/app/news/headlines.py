"""Official RSS / Atom headlines for the AI digest (Phase 8), behind one interface with a fake.

Sources (an allow-list; ``TRADEPILOT_HEADLINE_SOURCES`` picks from it by name):
the Federal Reserve Board's press-release feeds (https://www.federalreserve.gov/feeds/feeds.htm,
read 2026-12-03: ``/feeds/press_monetary.xml``, ``/feeds/press_all.xml``) and the Bureau of
Labor Statistics' news-release feeds (https://www.bls.gov/feed, read 2026-12-03: one feed per
release, e.g. ``/feed/empsit.rss``, ``/feed/cpi.rss``; BLS has no "all releases" feed, and its
``bls_latest.rss`` is one item whose link and title never change, so it is not used). The Fed
serves RSS 2.0, BLS serves Atom (despite the ``.rss`` name); both are read.

Parsing uses the standard library only, defensively:
- the answer is capped (``MAX_BYTES``) and the request has a timeout;
- any document with a DTD (``<!DOCTYPE``) or an entity declaration (``<!ENTITY``) is refused
  before the tree is built: a byte search, then a first expat pass that stops at the DOCTYPE in
  any encoding expat reads (UTF-16 included), so no entity is ever declared or expanded;
- an item needs an id (guid, Atom id, else its link), a title and a time with a zone
  (RSS ``pubDate``, Atom ``published`` / ``updated``, RDF ``dc:date``); an item without one is
  reported as a bad row, never guessed;
- a link is kept only when it is https on the source's own domain; otherwise it is null.

Items are kept in a small SQLite file (``settings.headlines_path``), de-duplicated by
(source, item id): the first copy seen is kept, a repeat is ignored. A background thread
started from the app's lifespan refreshes each source every ``headline_refresh_minutes``
(default 30), never on the price loop, with a cap on requests per UTC day kept in the file
(counted before each request, so a restart cannot reset it) and a growing wait after a failure.
Feed text is data for the digest, never instructions.
"""

from __future__ import annotations

import html
import json
import logging
import math
import re
import sqlite3
import threading
import time
import xml.etree.ElementTree as ET
from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from xml.parsers import expat

log = logging.getLogger("tradepilot.headlines")

MAX_BYTES = 1_000_000  # an answer larger than this is refused
MAX_ITEMS = 200  # items read from one answer at most
TIMEOUT = 15.0
TITLE_MAX = 300
SUMMARY_MAX = 400
ID_MAX = 300
KEEP_DAYS = 60  # older items are dropped from the file
WAKE_SECONDS = 60.0
RETRY_FIRST = 900.0
REFUSED_WAIT = 3600.0
# A plain, descriptive client name that carries no personal data.
USER_AGENT = "rss-headline-reader/1.0 (one request per feed every 30 minutes)"

ATOM = "{http://www.w3.org/2005/Atom}"
DC = "{http://purl.org/dc/elements/1.1/}"
RSS1 = "{http://purl.org/rss/1.0/}"
RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"


@dataclass(frozen=True)
class FeedSpec:
    name: str
    label: str
    url: str
    domain: str  # links are kept only on this domain (or its subdomains), https only


FEEDS: dict[str, FeedSpec] = {
    spec.name: spec
    for spec in (
        FeedSpec("fed", "Federal Reserve: monetary policy press releases",
                 "https://www.federalreserve.gov/feeds/press_monetary.xml", "federalreserve.gov"),
        FeedSpec("fed_all", "Federal Reserve: all press releases",
                 "https://www.federalreserve.gov/feeds/press_all.xml", "federalreserve.gov"),
        FeedSpec("bls_empsit", "BLS: Employment Situation", "https://www.bls.gov/feed/empsit.rss", "bls.gov"),
        FeedSpec("bls_cpi", "BLS: Consumer Price Index", "https://www.bls.gov/feed/cpi.rss", "bls.gov"),
        FeedSpec("bls_ppi", "BLS: Producer Price Index", "https://www.bls.gov/feed/ppi.rss", "bls.gov"),
        FeedSpec("bls_jolts", "BLS: Job Openings and Labor Turnover", "https://www.bls.gov/feed/jolts.rss", "bls.gov"),
    )
}  # fmt: skip
DEFAULT_SOURCES = "fed,bls_empsit,bls_cpi"


class HeadlineError(RuntimeError):
    """A feed gave no usable answer. ``kind``: network, timeout, too_large, dtd_refused, bad_payload,
    redirected, throttled, refused, http_<code>. Messages are written here: never a server's reply."""

    def __init__(self, message: str, *, kind: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.retry_after = retry_after


@dataclass(frozen=True)
class Headline:
    source: str
    item_id: str
    title: str
    link: str | None  # https on the source's domain, else None
    published_at: int  # UTC seconds
    summary: str | None = None  # plain text, short


@dataclass(frozen=True)
class ParseResult:
    items: tuple[Headline, ...]
    bad: tuple[str, ...] = field(default_factory=tuple)  # why each unreadable item was left out


# --- parsing ---------------------------------------------------------------------------------


class _Declared(Exception):
    """Raised from an expat handler: the document declares a DTD, an entity or a notation."""


def _declared(*_args: Any) -> None:
    raise _Declared


def refuse_markup(body: bytes) -> None:
    """Refuse a DTD or an entity declaration before the tree is built, in any encoding expat reads.

    First a byte search (ASCII-compatible encodings), then a pass of expat itself with handlers that
    stop at the ``<!DOCTYPE`` (before its internal subset, so before any entity is declared or expanded).
    The second pass also catches UTF-16 documents, whose bytes the search cannot see.
    """
    head = body.lower()
    if b"<!doctype" in head or b"<!entity" in head:
        raise HeadlineError("the feed declares a DTD or entities; refused", kind="dtd_refused")
    parser = expat.ParserCreate()
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.StartDoctypeDeclHandler = _declared
    parser.EntityDeclHandler = _declared
    parser.UnparsedEntityDeclHandler = _declared
    parser.NotationDeclHandler = _declared
    parser.ExternalEntityRefHandler = _declared
    try:
        parser.Parse(body, True)
    except _Declared:
        raise HeadlineError("the feed declares a DTD or entities; refused", kind="dtd_refused") from None
    except expat.ExpatError:
        raise HeadlineError("the feed is not well-formed XML", kind="bad_payload") from None


def _text(node: ET.Element | None) -> str:
    return "" if node is None else "".join(node.itertext())


def clean(text: str, limit: int) -> str:
    """One line of plain text: tags removed, character references decoded once, at most ``limit``."""
    value = re.sub(r"<[^>]*>", " ", text or "")
    value = html.unescape(value)
    value = "".join(ch if ch.isprintable() else " " for ch in value)
    return " ".join(value.split())[:limit]


def safe_link(value: str | None, domain: str) -> str | None:
    text = (value or "").strip()
    if not text or len(text) > 500 or any(ch.isspace() or ch in "\"'<>`" for ch in text):
        return None
    try:
        parts = urlsplit(text)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not (host == domain or host.endswith("." + domain)):
        return None
    return text


def rfc822(text: str) -> int:
    value = " ".join((text or "").split())
    if not value:
        raise ValueError("no time")
    try:
        moment = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        raise ValueError("unreadable time") from None
    if moment is None or moment.tzinfo is None:
        raise ValueError("a time without a zone")  # "-0000" is read without one: refused, never guessed
    return int(moment.timestamp())


def iso8601(text: str) -> int:
    value = (text or "").strip()
    if not value:
        raise ValueError("no time")
    if value[-1] in "Zz":
        value = value[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("unreadable time") from None
    if moment.tzinfo is None:
        raise ValueError("a time without a zone")
    return int(moment.timestamp())


def parse_feed(body: bytes, spec: FeedSpec) -> ParseResult:
    """The items of an RSS 2.0, RSS 1.0 (RDF) or Atom document. Raises HeadlineError for the whole answer."""
    if len(body) > MAX_BYTES:
        raise HeadlineError("the feed is larger than the cap", kind="too_large")
    refuse_markup(body)
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        raise HeadlineError("the feed is not well-formed XML", kind="bad_payload") from None
    if root.tag == "rss":
        channel = root.find("channel")
        nodes = [] if channel is None else channel.findall("item")
        reader = _rss_item
    elif root.tag == ATOM + "feed":
        nodes, reader = root.findall(ATOM + "entry"), _atom_entry
    elif root.tag == RDF + "RDF":
        nodes, reader = root.findall(RSS1 + "item"), _rdf_item
    else:
        raise HeadlineError("the answer is not an RSS or Atom feed", kind="bad_payload")
    items: list[Headline] = []
    bad: list[str] = []
    seen: set[str] = set()
    for position, node in enumerate(nodes[:MAX_ITEMS], start=1):
        try:
            item = reader(node, spec)
        except ValueError as error:
            bad.append(f"item {position}: {clean(str(error), 80)}")
            continue
        if item.item_id in seen:
            continue
        seen.add(item.item_id)
        items.append(item)
    items.sort(key=lambda h: (h.published_at, h.item_id))
    return ParseResult(tuple(items), tuple(bad))


def _item(spec: FeedSpec, ident: str, title: str, link: str | None, published: int, summary: str) -> Headline:
    ident = " ".join(ident.split())
    if not ident or len(ident) > ID_MAX:
        raise ValueError("no usable id")
    title = clean(title, TITLE_MAX)
    if not title:
        raise ValueError("no title")
    text = clean(summary, SUMMARY_MAX)
    return Headline(spec.name, ident, title, safe_link(link, spec.domain), published, text if text and text != title else None)


def _rss_item(node: ET.Element, spec: FeedSpec) -> Headline:
    link = _text(node.find("link")).strip()
    ident = _text(node.find("guid")).strip() or link
    return _item(spec, ident, _text(node.find("title")), link, rfc822(_text(node.find("pubDate"))), _text(node.find("description")))


def _atom_entry(node: ET.Element, spec: FeedSpec) -> Headline:
    link = None
    for candidate in node.findall(ATOM + "link"):
        if candidate.get("rel") in (None, "alternate"):
            link = candidate.get("href")
            break
    stamp = _text(node.find(ATOM + "published")) or _text(node.find(ATOM + "updated"))
    summary = _text(node.find(ATOM + "summary")) or _text(node.find(ATOM + "content"))
    ident = _text(node.find(ATOM + "id")).strip() or (link or "")
    return _item(spec, ident, _text(node.find(ATOM + "title")), link, iso8601(stamp), summary)


def _rdf_item(node: ET.Element, spec: FeedSpec) -> Headline:
    link = _text(node.find(RSS1 + "link")).strip()
    ident = node.get(RDF + "about") or link
    return _item(spec, ident, _text(node.find(RSS1 + "title")), link, iso8601(_text(node.find(DC + "date"))),
                 _text(node.find(RSS1 + "description")))  # fmt: skip


# --- sources ---------------------------------------------------------------------------------


class HeadlineSource(ABC):
    name: str = ""
    label: str = ""

    @abstractmethod
    def fetch(self) -> ParseResult:
        """The feed's items now. Raises HeadlineError."""


def fetch_bytes(url: str, domain: str, timeout: float = TIMEOUT, max_bytes: int = MAX_BYTES) -> bytes:
    """GET ``url`` (https, the allow-listed feed) with a cap on the answer. Raises HeadlineError."""
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9"})
    failure: HeadlineError | None = None
    body = b""
    try:
        with urlopen(request, timeout=timeout) as response:
            final = response.geturl() or url
            if safe_link(final, domain) is None:
                failure = HeadlineError("the feed redirected off its https domain", kind="redirected")
            else:
                body = response.read(max_bytes + 1)
    except HTTPError as error:
        try:
            wait = float(error.headers.get("Retry-After"))
        except (AttributeError, TypeError, ValueError):
            wait = None
        if error.code in (403, 429):
            failure = HeadlineError(f"HTTP {error.code}: the feed refused the request", kind="throttled" if error.code == 429 else "refused", retry_after=wait)
        else:
            failure = HeadlineError(f"HTTP {int(error.code)} from the feed", kind=f"http_{int(error.code)}")
    except (TimeoutError, URLError, OSError) as error:
        reason = getattr(error, "reason", error)
        kind = "timeout" if isinstance(reason, TimeoutError) or "timed out" in str(reason).lower() else "network"
        failure = HeadlineError(f"the feed cannot be reached ({kind})", kind=kind)
    except Exception as error:  # noqa: BLE001 - only its kind leaves this function
        failure = HeadlineError(f"the feed request failed ({type(error).__name__})", kind="network")
    if failure is not None:
        raise failure
    if len(body) > max_bytes:
        raise HeadlineError("the feed is larger than the cap", kind="too_large")
    return body


class RssHeadlineSource(HeadlineSource):
    def __init__(self, spec: FeedSpec, *, get: Callable[[str, str, float], bytes] | None = None, timeout: float = TIMEOUT) -> None:
        self.spec = spec
        self.name = spec.name
        self.label = spec.label
        self._get = get or fetch_bytes
        self._timeout = timeout

    def fetch(self) -> ParseResult:
        return parse_feed(self._get(self.spec.url, self.spec.domain, self._timeout), self.spec)


class FakeHeadlineSource(HeadlineSource):
    """For tests: items and failures set by the test, every call counted."""

    def __init__(self, name: str = "fake", items: Iterable[Headline] = (), label: str = "Fake feed") -> None:
        self.name = name
        self.label = label
        self.items = list(items)
        self.failures: deque[HeadlineError] = deque()
        self.calls = 0

    def fetch(self) -> ParseResult:
        self.calls += 1
        if self.failures:
            raise self.failures.popleft()
        return ParseResult(tuple(self.items))


def make_sources(names: str) -> list[HeadlineSource]:
    chosen = [part.strip() for part in (names or "").split(",") if part.strip()]
    unknown = [name for name in chosen if name not in FEEDS]
    if unknown:
        raise ValueError(f"unknown headline source(s) {unknown}; choose from {', '.join(FEEDS)}")
    return [RssHeadlineSource(FEEDS[name]) for name in dict.fromkeys(chosen)]


# --- the store -------------------------------------------------------------------------------

_SCHEMA = 1
_TABLES = (
    """CREATE TABLE IF NOT EXISTS headlines (
        id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL, item_id TEXT NOT NULL,
        title TEXT NOT NULL, link TEXT, summary TEXT, published_at INTEGER NOT NULL, fetched_at REAL NOT NULL,
        UNIQUE (source, item_id))""",
    "CREATE INDEX IF NOT EXISTS headlines_published ON headlines (published_at)",
    "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
)


class HeadlineStore:
    """The headlines file. One connection, one lock; opened on first use, never at import."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = None

    def _conn(self) -> sqlite3.Connection:
        if self._db is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None, timeout=5.0)
            db.row_factory = sqlite3.Row
            try:
                version = int(db.execute("PRAGMA user_version").fetchone()[0])
                if version > _SCHEMA:
                    raise RuntimeError(f"the headlines file has schema {version}; this program knows up to {_SCHEMA}")
                for statement in _TABLES:
                    db.execute(statement)
                db.execute(f"PRAGMA user_version = {_SCHEMA}")
            except BaseException:
                db.close()
                raise
            self._db = db
        return self._db

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    def add(self, items: Iterable[Headline], fetched_at: float) -> int:
        """Keep new items; an item already kept (same source and id) is left as it is. Returns how many were new."""
        rows = [(h.source, h.item_id, h.title, h.link, h.summary, int(h.published_at), float(fetched_at)) for h in items]
        if not rows:
            return 0
        with self._lock:
            db = self._conn()
            before = db.total_changes
            db.execute("BEGIN")
            try:
                db.executemany(
                    "INSERT OR IGNORE INTO headlines (source, item_id, title, link, summary, published_at, fetched_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    rows,
                )
                db.execute("DELETE FROM headlines WHERE published_at < ?", (int(fetched_at) - KEEP_DAYS * 86400,))
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
            return db.total_changes - before

    def published_before(self, cutoff: int, since: int, limit: int, known_by: float | None = None) -> list[dict[str, Any]]:
        """Items published in ``[since, cutoff)`` (and fetched by ``known_by``), newest first."""
        query = "SELECT * FROM headlines WHERE published_at < ? AND published_at >= ?"
        args: list[Any] = [int(cutoff), int(since)]
        if known_by is not None:
            query, args = query + " AND fetched_at <= ?", [*args, float(known_by)]
        with self._lock:
            found = self._conn().execute(query + " ORDER BY published_at DESC, id DESC LIMIT ?", (*args, int(limit))).fetchall()
        return [dict(row) for row in found]

    def count(self) -> int:
        with self._lock:
            return int(self._conn().execute("SELECT COUNT(*) FROM headlines").fetchone()[0])

    def meta(self, key: str) -> Any:
        with self._lock:
            row = self._conn().execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else json.loads(row[0])

    def set_meta(self, key: str, value: Any) -> None:
        with self._lock:
            self._conn().execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, json.dumps(value)))

    def take_request(self, day: str, cap: int) -> bool:
        """Count one request against the UTC day's cap (atomically, in the file). False when the cap is reached."""
        with self._lock:
            db = self._conn()
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute("SELECT value FROM meta WHERE key = 'requests'").fetchone()
                stored = json.loads(row[0]) if row else {}
                count = int(stored.get("count") or 0) if stored.get("day") == day else 0
                if count >= cap:
                    db.execute("COMMIT")
                    return False
                db.execute(
                    "INSERT OR REPLACE INTO meta (key, value) VALUES ('requests', ?)", (json.dumps({"day": day, "count": count + 1}),)
                )
                db.execute("COMMIT")
                return True
            except BaseException:
                db.execute("ROLLBACK")
                raise

    def requests_today(self, day: str) -> int:
        stored = self.meta("requests") or {}
        return int(stored.get("count") or 0) if stored.get("day") == day else 0


# --- the service -----------------------------------------------------------------------------


def utc_day(now: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(now))


class HeadlineService:
    """Refreshes every source on its own schedule (a background thread), keeps the items, reports its state."""

    def __init__(
        self,
        sources: Iterable[HeadlineSource],
        store: HeadlineStore,
        *,
        refresh_seconds: float = 1800.0,
        max_requests_per_day: int = 150,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.sources = list(sources)
        self.store = store
        self.refresh_seconds = max(float(refresh_seconds), 300.0)
        self.max_requests_per_day = max(int(max_requests_per_day), 0)
        self._clock = clock
        self._lock = threading.RLock()  # the state; never held during a request
        self._step_lock = threading.Lock()  # one refresh round at a time
        self._state: dict[str, dict[str, Any]] = {}
        self._loaded = False

    def _load(self) -> None:
        if self._loaded:
            return
        stored = {}
        try:
            stored = self.store.meta("sources") or {}
        except (sqlite3.Error, ValueError, RuntimeError) as error:
            log.warning("headlines: the state could not be read (%s)", type(error).__name__)
        for source in self.sources:
            entry = stored.get(source.name) if isinstance(stored, dict) else None
            entry = entry if isinstance(entry, dict) else {}
            self._state[source.name] = {
                "last_success_at": _number(entry.get("last_success_at")),
                "last_attempt_at": _number(entry.get("last_attempt_at")),
                "next_due": _number(entry.get("next_due")) or -math.inf,
                "failures": int(entry.get("failures") or 0),
                "error": entry.get("error") if isinstance(entry.get("error"), dict) else None,
                "new_items": int(entry.get("new_items") or 0),
                "bad": list(entry.get("bad") or [])[:5],
            }
        self._loaded = True

    def _save(self) -> None:
        state = {name: {**entry, "next_due": entry["next_due"] if math.isfinite(entry["next_due"]) else None} for name, entry in self._state.items()}
        try:
            self.store.set_meta("sources", state)
        except (sqlite3.Error, RuntimeError) as error:
            log.warning("headlines: the state could not be written (%s)", type(error).__name__)

    def step(self) -> float:
        """Refresh every source that is due. Returns the seconds to wait before the next look."""
        with self._step_lock:
            with self._lock:
                self._load()
            now = self._clock()
            for source in self.sources:
                with self._lock:
                    due = now >= self._state[source.name]["next_due"]
                if due:
                    self._refresh(source, now)
                    now = self._clock()
            with self._lock:
                nearest = min((entry["next_due"] for entry in self._state.values()), default=now + WAKE_SECONDS)
            return min(max(nearest - now, 1.0), WAKE_SECONDS)

    def _refresh(self, source: HeadlineSource, now: float) -> None:
        entry = self._state[source.name]
        if not self.store.take_request(utc_day(now), self.max_requests_per_day):
            with self._lock:
                entry["error"] = {"kind": "daily_cap", "message": f"daily request cap ({self.max_requests_per_day}) reached"}
                entry["next_due"] = (int(now) // 86400 + 1) * 86400 + 60.0
                self._save()
            return
        with self._lock:
            entry["last_attempt_at"] = now
        failure: HeadlineError | None = None
        try:
            result = source.fetch()
        except HeadlineError as error:
            failure = error
        except Exception as error:  # noqa: BLE001 - only its kind is kept
            failure = HeadlineError(f"the feed failed ({type(error).__name__})", kind="internal")
        if failure is not None:
            with self._lock:
                self._failed(entry, failure, now)
            return
        fetched = self._clock()
        added = self.store.add(result.items, fetched)
        with self._lock:
            entry["new_items"] = added
            entry["last_success_at"] = fetched
            entry["failures"] = 0
            entry["error"] = None
            entry["bad"] = list(result.bad[:5])
            entry["next_due"] = fetched + self.refresh_seconds
            self._save()
        log.info("headlines: %s read, %d items, %d new, %d unreadable", source.name, len(result.items), entry["new_items"], len(result.bad))

    def _failed(self, entry: dict[str, Any], error: HeadlineError, now: float) -> None:
        entry["failures"] += 1
        if error.kind in ("throttled", "refused"):
            asked = error.retry_after
            wait = max(float(asked), REFUSED_WAIT) if asked is not None and math.isfinite(asked) and asked > 0 else REFUSED_WAIT
        else:
            wait = min(RETRY_FIRST * 2 ** (entry["failures"] - 1), max(self.refresh_seconds, RETRY_FIRST))
        entry["next_due"] = now + wait
        entry["error"] = {"kind": clean(error.kind, 40), "message": clean(str(error), 160)}
        self._save()
        log.warning("headlines: refresh failed (%s); next try in %.0f s", entry["error"]["kind"], wait)

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                wait = self.step()
            except Exception:  # noqa: BLE001 - the loop must outlive any single bad refresh
                log.exception("headlines: unexpected error")
                wait = WAKE_SECONDS
            stop.wait(wait)

    def block(self, now: float | None = None) -> dict[str, Any]:
        """The ``headlines`` part of the digest block of GET /api/news."""
        now = self._clock() if now is None else now
        with self._lock:
            self._load()
            try:
                count: int | None = self.store.count()
                today: int | None = self.store.requests_today(utc_day(now))
            except (sqlite3.Error, RuntimeError):
                count = today = None
            return {
                "sources": [
                    {
                        "name": source.name,
                        "label": source.label,
                        "last_success_at": self._state[source.name]["last_success_at"],
                        "error": self._state[source.name]["error"],
                        "bad_items": self._state[source.name]["bad"],
                    }
                    for source in self.sources
                ],
                "items_kept": count,
                "refresh_seconds": self.refresh_seconds,
                "requests_today": today,
                "max_requests_per_day": self.max_requests_per_day,
            }


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def published_iso(seconds: int) -> str:
    return datetime.fromtimestamp(int(seconds), tz=timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
