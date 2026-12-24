"""FastAPI application: login, the dashboard pages, the API and the live stream.

Everything except ``/api/health``, the login page and what that page needs
to render requires a valid session cookie. The interactive API docs stay
switched off. There is no route that sends, changes or closes an order.

The pages and their static files are read once, when the app is made, and
served from memory as one build (``read_frontend``, docs/WEB.md "One build").
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import math
import os
import queue
import re
import signal
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator, Callable
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response, StreamingResponse
from pydantic import BaseModel, StrictBool, StrictFloat, StrictInt, StrictStr

from backend.app import __version__, auth
from backend.app import journal as jr
from backend.app import mt5check
from backend.app.analysis import WINDOW_SECONDS, AnalysisService, level_window
from backend.app.backup import BackupService, plan_from_settings
from backend.app.chart import ChartCandles, ChartUnavailable
from backend.app.config import Settings, get_settings
from backend.app.core import quality as qual
from backend.app.core import rangecone
from backend.app.datasource import DataSource, DataSourceError, make_source
from backend.app.forecast import Forecaster
from backend.app.ledger import Feed as LedgerFeed, LedgerService
from backend.app.live import HIGHER, LiveFeed
from backend.app.marketchart import MarketChart, market_tick, store_reader
from backend.app.news import make_calendar
from backend.app.news.audit import NewsAudit
from backend.app.news.digest import EVENT_LOOKBACK, RISK_AHEAD, SLOT_SECONDS, make_digest
from backend.app.news.filter import NewsFilter
from backend.app.news.headlines import HeadlineService, HeadlineStore, make_sources
from backend.app.notify import Notifier, make_notifier
from backend.app.panels import BacktestView, SwingView, backtest_status, stats_backtest
from backend.app.position_cutover import legacy_position
from backend.app.runlog import BEAT_SECONDS, RunLog, gap_words
from backend.app.timeframe_positions import TimeframePositions
from backend.app.volcone_daily_service import VolConeDailyService
from backend.app.volcone_now_service import VolConeNowService
from backend.app.volcone_service import HORIZONS as VOLCONE_HORIZONS, VolConeService

FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"
STATIC_DIR = FRONTEND_DIR / "static"
# What the login page needs before anyone has logged in. Nothing else is public.
PUBLIC_STATIC = {"styles.css", "login.js", "favicon.svg"}
MEDIA_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".txt": "text/plain; charset=utf-8",
}
# The largest request body any route reads (the login and the MT5 reading are a few hundred bytes). Larger ones
# are refused with 413 before a route reads them, so a stranger cannot fill the laptop's memory (2026-12-17 audit).
MAX_BODY_BYTES = 64 * 1024
# Writes a browser sends from another site, or from another port of this host (Sec-Fetch-Site), are refused.
WRITE_METHODS = {b"POST", b"PUT", b"PATCH", b"DELETE"}
ALLOWED_FETCH_SITES = {b"same-origin", b"none"}
TEST_EMAIL_SPACING = 60.0  # seconds between two test e-mails
HSTS_NAME, HSTS_VALUE = "strict-transport-security", "max-age=31536000"
SECURITY_HEADERS = {
    "content-security-policy": (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
    "cache-control": "no-store",  # prices and the session must never be served from a cache
}
KEEP_ALIVE_SECONDS = 15.0
# The chart's candle stream (GET /api/candles/stream).
CHART_STREAMS_MAX = 8  # open chart streams at once; one more is answered 503
CHART_EVENT_SPACING = 0.2  # seconds: at most about five events a second per page, the newest state wins
CHART_HEARTBEAT = 5.0  # seconds: an event at least this often, so a page can tell "late" from "live"
CHART_CHECK = 0.5  # seconds between looks at the candles when nothing woke the stream
MT5_CHECK_SPACING = 2.0  # seconds: at most one MT5 check (one bookTicker request) this often
MT5_REFUSED = (418, 429)  # the source asks us to slow down (418: an IP ban for not doing so)
MT5_REFUSED_WAIT = 900.0  # seconds without a check after a refusal that named no wait
MT5_REFUSED_MAX = 3600.0
# One build for the pages and their files (docs/WEB.md "One build"): the served frontend is read
# into memory once, when the app is made, and hashed into a build id.
PAGES = ("index.html", "login.html")
BUILD_META = "tp-build"  # <meta name="tp-build" content="<build>"> in both pages; /api/state "build"
BUILD_LENGTH = 12  # hex characters of the build id
# A /static link in a page: src="/static/<path>" or href='/static/<path>' (no query, no fragment yet).
_STATIC_LINK = re.compile(r"""(\b(?:src|href)=)(["'])(/static/[^"'?#\s]+)\2""", re.IGNORECASE)
_BUILD_META_TAG = re.compile(r"""<meta\b[^>]*\bname\s*=\s*["']tp-build["'][^>]*>""", re.IGNORECASE)
_PAGE_ANCHORS = (  # where the build meta goes when a page has none: after the first of these
    re.compile(r"<meta\s+charset\s*=[^>]*>", re.IGNORECASE),
    re.compile(r"<head(?:\s[^>]*)?>", re.IGNORECASE),
    re.compile(r"<!doctype[^>]*>", re.IGNORECASE),
)
JOURNAL_RETRY_SECONDS = 10  # Retry-After of a 503 when the journal file is held by another program
READINGS_RETRY_SECONDS = 10  # the same when the readings CSV is (Excel on Windows)
# At start-up a journal that cannot be read (OSError, sqlite3.Error: locked or damaged) is tried this often, this many
# times, before the live feed starts without the chart paper account (audit K1): about 1 minute for a damaged file, 2 to
# 3 for a locked one, since each try on a locked file waits a few seconds itself.
CUTOVER_RETRY_SECONDS = 5
CUTOVER_TRIES = 12
_monotonic = time.monotonic  # kept apart from ``time``, which the tests replace with a clock they move

log = logging.getLogger("tradepilot.web")
LOG_FORMAT = "%(asctime)s UTC %(levelname)s %(name)s: %(message)s"
LOG_HANDLER = "tradepilot-utc"


def configure_logging() -> None:
    """The server's log lines with their UTC time from the app's start-up on (2026-12-16, the system audit: the info
    lines were lost and the warnings and tracebacks carried no time). The app's own loggers get one handler at INFO;
    uvicorn's handlers, where uvicorn set them up, get the same time stamp. Called at the top of the lifespan while the
    live feed runs. Safe to call again."""
    formatter = logging.Formatter(LOG_FORMAT, "%Y-%m-%d %H:%M:%S")
    formatter.converter = time.gmtime
    # "tradepilot.*" and the two modules that log under their module name ("backend.app.timeframe_positions",
    # "backend.app.projection_history").
    for tree in ("tradepilot", "backend"):
        root = logging.getLogger(tree)
        if not any(getattr(handler, "name", None) == LOG_HANDLER for handler in root.handlers):
            handler = logging.StreamHandler()
            handler.set_name(LOG_HANDLER)
            handler.setFormatter(formatter)
            root.addHandler(handler)
            root.setLevel(logging.INFO)
    # uvicorn logs its normal start and stop under "uvicorn.error": no logger name there, so that a search of the
    # log for "error" finds errors only.
    plain = logging.Formatter("%(asctime)s UTC %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
    plain.converter = time.gmtime
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        for handler in logging.getLogger(name).handlers:
            handler.setFormatter(plain)


class DaemonPool:
    """A few daemon threads that run blocking calls for the event loop and hand back the results.

    Not the event loop's default pool: the interpreter waits for those
    threads at exit, and a REST request that hangs would then hold Ctrl-C up
    for its whole timeout. Not a new thread per call either: an open chart
    stream asks several times a second. Threads are started as needed, never
    fewer than the calls waiting (up to ``size``), so one call that waits on
    the source does not hold up another page's.
    """

    def __init__(self, size: int, name: str) -> None:
        self._size = max(int(size), 1)
        self._name = name
        self._jobs: queue.SimpleQueue = queue.SimpleQueue()
        self._lock = threading.Lock()
        self._threads = 0
        self._waiting = 0  # calls handed in and not finished

    def run(self, function: Callable[..., Any], *args: Any) -> asyncio.Future:
        """Run ``function(*args)`` on one of the threads; await the returned future for its result."""
        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        with self._lock:
            self._waiting += 1
            start = self._threads < min(self._size, self._waiting)
            if start:
                self._threads += 1
        if start:
            threading.Thread(target=self._work, name=f"{self._name}-{self._threads}", daemon=True).start()
        self._jobs.put((loop, future, function, args))
        return future

    def _work(self) -> None:
        while True:
            loop, future, function, args = self._jobs.get()
            try:
                result, error = function(*args), None
            except BaseException as failure:  # noqa: BLE001 - handed to the awaiting side
                result, error = None, failure
            with self._lock:
                self._waiting -= 1
            try:
                loop.call_soon_threadsafe(_settle, future, result, error)
            except RuntimeError:  # the loop is gone: the server stopped
                pass


def _settle(future: asyncio.Future, result: Any, error: BaseException | None) -> None:
    if future.done():
        return
    if error is not None:
        future.set_exception(error)
    else:
        future.set_result(result)


class ChartStreamResponse(StreamingResponse):
    """The chart stream's response: its slot among the open chart streams is given back however it ends.

    The slot is taken when the request is accepted (so that streams opened at
    the same moment cannot pass the limit together) and released here, also
    when the stream never starts (the page left before the first byte).
    """

    def __init__(self, content: Any, release: Callable[[], None], **options: Any) -> None:
        super().__init__(content, **options)
        self._release = release

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._release()


class SecurityHeaders:
    """Adds the security headers to every response (plain ASGI, safe for streams).

    An error nothing else handled is answered here as well, so that even a 500
    leaves with the headers.
    """

    def __init__(self, app: Any, https: bool = False) -> None:
        self.app = app
        # Served over HTTPS (TRADEPILOT_COOKIE_SECURE): browsers are also told to use HTTPS only (HSTS, one year).
        self.headers = {**SECURITY_HEADERS, **({HSTS_NAME: HSTS_VALUE} if https else {})}

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = False

        async def send_with_headers(message: Any) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                present = {name.lower() for name, _ in message.get("headers", [])}
                extra = [
                    (name.encode(), value.encode())
                    for name, value in self.headers.items()
                    if name.encode() not in present
                ]
                message = {**message, "headers": [*message.get("headers", []), *extra]}
            await send(message)

        try:
            await self.app(scope, receive, send_with_headers)
        except Exception:
            if started:  # too late to answer: the connection is cut by the server
                raise
            log.exception("unhandled error on %s %r", scope.get("method"), scope.get("path"))
            headers = [(b"content-type", b"text/plain; charset=utf-8")]
            headers += [(name.encode(), value.encode()) for name, value in self.headers.items()]
            await send({"type": "http.response.start", "status": 500, "headers": headers})
            await send({"type": "http.response.body", "body": b"Internal Server Error"})


class RequestGuard:
    """Pure ASGI, inside SecurityHeaders (its answers carry those headers):

    - a body over ``MAX_BODY_BYTES`` is refused with 413: by its Content-Length before the route runs, or, when the
      body comes in chunks, as soon as the route has read more than that;
    - a write (POST, PUT, PATCH, DELETE) whose Sec-Fetch-Site says another site or another origin (such as another
      port of this host) is refused with 403. Browsers send the header with every request; requests without it (a
      script on this machine, an old browser) go on to the routes' own checks.
    """

    def __init__(self, app: Any, limit: int = MAX_BODY_BYTES) -> None:
        self.app = app
        self.limit = limit

    async def _refuse(self, send: Any, status: int, detail: str) -> None:
        body = json.dumps({"detail": detail}).encode()
        headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers") or [])
        if scope.get("method", "").encode() in WRITE_METHODS:
            site = headers.get(b"sec-fetch-site")
            if site is not None and site.lower() not in ALLOWED_FETCH_SITES:
                await self._refuse(send, 403, "cross-site request")
                return
        length = headers.get(b"content-length")
        if length is not None:
            try:
                size = int(length)
            except ValueError:
                await self._refuse(send, 400, "bad content-length")
                return
            if size > self.limit:
                await self._refuse(send, 413, "request too large")
                return
        read = 0

        async def counted() -> Any:
            nonlocal read
            message = await receive()
            if message.get("type") == "http.request":
                read += len(message.get("body", b""))
                if read > self.limit:
                    # An HTTPException passes FastAPI's body reading unchanged and becomes the 413 answer.
                    raise HTTPException(status_code=413, detail="request too large")
            return message

        await self.app(scope, counted, send)


class LoginBody(BaseModel):
    password: str


class Mt5CheckBody(BaseModel):
    # Strict: JSON true or a list is never read as a price. Text may use a decimal comma (mt5check).
    bid: StrictFloat | StrictInt | StrictStr
    ask: StrictFloat | StrictInt | StrictStr
    confirm: StrictBool = False


def same_origin(request: Request) -> bool:
    """Whether the request's Origin header names the host it was sent to (scheme http or https)."""
    origin = request.headers.get("origin")
    host = request.headers.get("host")
    if not origin or not host:
        return False
    try:
        parts = urlsplit(origin)
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.netloc) and parts.netloc.lower() == host.strip().lower()


def client_address(request: Any, trust_proxy: bool) -> str:
    """The address a login attempt is counted under.

    The direct peer, or, when ``trust_proxy`` is on and the peer is a loopback
    address (the proxy on this PC: Tailscale Funnel), the LAST entry of
    X-Forwarded-For: the one the proxy itself added. Entries before it come
    from the client and can say anything. A last entry that is not an IP
    address is counted under one shared name.
    """
    peer = request.client.host if getattr(request, "client", None) else ""
    if trust_proxy:
        try:
            loopback = ipaddress.ip_address(peer).is_loopback
        except ValueError:
            loopback = False
        forwarded = request.headers.get("x-forwarded-for")
        if loopback and forwarded:
            last = forwarded.split(",")[-1].strip()
            try:
                address = ipaddress.ip_address(last)
            except ValueError:
                return "forwarded:invalid"
            # A scoped IPv6 address ("fe80::1%<any text>") is never what a proxy forwards: its text would reach the
            # log as is (2026-12-17 review).
            return "forwarded:invalid" if getattr(address, "scope_id", None) else str(address)
    return peer or "unknown"


def end_streams_on_exit(*owners: Any) -> Callable[[], None]:
    """End the open streams the moment the server is asked to stop.

    The server waits for open connections before it runs any shutdown code,
    and a dashboard's streams (the feed's ticks, the chart's candles) never
    end by themselves: without this, Ctrl-C would hang for as long as a page
    is open. ``owners`` are the objects whose ``end_streams`` ends them.
    Returns the call that undoes it.
    """
    previous: dict[int, Any] = {}

    def on_signal(number: int, frame: Any) -> None:
        for owner in owners:
            try:
                owner.end_streams()
            except Exception:  # noqa: BLE001 - the server must stop whatever happens here
                log.exception("ending the open streams failed")
        earlier = previous.get(number)
        if callable(earlier):
            earlier(number, frame)  # the server's own handler: it starts the shutdown

    if threading.current_thread() is threading.main_thread():  # signals can only be set from there
        for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
            number = getattr(signal, name, None)
            if number is not None:
                try:
                    previous[number] = signal.signal(number, on_signal)
                except (ValueError, OSError):
                    pass

    def undo() -> None:
        for number, earlier in previous.items():
            if signal.getsignal(number) is on_signal:
                signal.signal(number, earlier)

    return undo


def plain_static_name(path: str) -> bool:
    """Whether ``path`` is plain ``name`` or ``folder/name`` text.

    Checked before any file call: a backslash, a drive or a network path must
    never reach the file system, where Windows would act on it.
    """
    if not path or any(mark in path for mark in ("\\", ":", "\0")):
        return False
    return all(part not in ("", ".", "..") for part in path.split("/"))


@dataclass(frozen=True)
class FrontendBuild:
    """The served frontend as read once at start-up: the build id, the stamped pages, the static files.

    Nothing is read from the disk after this: a checkout or an edit under a running server changes
    neither what it serves nor its build id (only a restart does), so a page and its files always
    come from one build.
    """

    build: str
    pages: dict[str, bytes]  # "index.html" / "login.html" -> the page with ?v=<build> links and the build meta
    files: dict[str, tuple[bytes, str]]  # "app.js", "vendor/x.js" -> (bytes, media type)


def build_id(contents: dict[str, bytes]) -> str:
    """The build id: sha256 over the sorted (name, sha256 of the bytes) pairs, first BUILD_LENGTH hex characters.

    Content only (never a file time): the same files give the same id, one changed byte another."""
    digest = hashlib.sha256()
    for name in sorted(contents):
        digest.update(f"{name}\0{hashlib.sha256(contents[name]).hexdigest()}\n".encode("utf-8"))
    return digest.hexdigest()[:BUILD_LENGTH]


def stamp_page(text: str, build: str) -> str:
    """The page with ``?v=<build>`` on each /static src / href and one ``<meta name="tp-build">``.

    An existing build meta (a placeholder in the page) is replaced; else the meta goes after the
    charset meta, the head tag or the doctype, whichever comes first in that order. No script is
    added: the content security policy stays as it is."""
    text = _STATIC_LINK.sub(lambda m: f"{m.group(1)}{m.group(2)}{m.group(3)}?v={build}{m.group(2)}", text)
    tag = f'<meta name="{BUILD_META}" content="{build}">'
    if _BUILD_META_TAG.search(text):
        return _BUILD_META_TAG.sub(lambda m: tag, text)
    for anchor in _PAGE_ANCHORS:
        match = anchor.search(text)
        if match:
            return f"{text[: match.end()]}\n{tag}{text[match.end() :]}"
    return f"{tag}\n{text}"


def read_frontend(frontend_dir: Path, static_dir: Path) -> FrontendBuild:
    """Read the two pages and every static file the static route may serve, once.

    A static file is kept when its path under ``static_dir`` is plain text (``plain_static_name``),
    its suffix is in MEDIA_TYPES and it really lies inside the folder (a link out of it is left
    out). A missing page is left out (its route answers 404). A file that exists but cannot be
    read stops the start: better no server than a half-read build."""
    files: dict[str, tuple[bytes, str]] = {}
    root = static_dir.resolve() if static_dir.is_dir() else None
    if root is not None:
        for folder, _subfolders, names in os.walk(root, followlinks=False):
            for name in names:
                path = Path(folder) / name
                relative = path.relative_to(root).as_posix()
                suffix = Path(name).suffix
                if not plain_static_name(relative) or suffix not in MEDIA_TYPES:
                    continue
                try:
                    target = path.resolve()
                    inside = root in target.parents and target.is_file()
                except (OSError, ValueError):
                    inside = False
                if inside:
                    files[relative] = (target.read_bytes(), MEDIA_TYPES[suffix])
    raw = {name: (frontend_dir / name).read_bytes() for name in PAGES if (frontend_dir / name).is_file()}
    build = build_id({**{f"static/{name}": body for name, (body, _media) in files.items()}, **raw})
    pages = {name: stamp_page(body.decode("utf-8"), build).encode("utf-8") for name, body in raw.items()}
    return FrontendBuild(build=build, pages=pages, files=files)


def create_app(
    settings: Settings | None = None,
    *,
    source: DataSource | None = None,
    notifier: Notifier | None = None,
    run_feed: bool | None = None,
    run_calendar: bool | None = None,
    run_digest: bool | None = None,
    run_backup: bool | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    # The pages and their files, read once (one build); every later request is served from memory.
    frontend = read_frontend(FRONTEND_DIR, STATIC_DIR)
    log.info("frontend build %s: %d pages, %d static files", frontend.build, len(frontend.pages), len(frontend.files))
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="email")
    price_source = source or make_source(settings)
    # The signal journal: opened on first use (never at import), written on its own thread. Every row
    # and every query belongs to this feed (source, symbol, signal timeframe).
    journal = jr.Journal(
        settings.journal_path, jr.Feed(price_source.name, price_source.symbol, settings.signal_timeframe)
    )
    journal_worker = jr.Worker()
    # The S1 pre-registration's SHA-256 (docs/prereg/*.sha256), read once at start-up for GET /api/quality.
    jr.prereg_sha256()
    backtest_view = BacktestView(settings.backtest_summary_path)
    # The economic calendar (refreshed by its own thread, never by the price loop) and the news filter.
    calendar = make_calendar(settings)
    # The hourly AI digest (Phase 8): official headlines (their own thread) + released calendar numbers.
    # It only grades sent signals. Off by default, or on without a key: then nothing is opened, read or sent
    # (no headlines thread, no headlines file; the headlines exist only for the digest).
    headline_store = HeadlineStore(settings.headlines_path)
    headlines = HeadlineService(
        make_sources(settings.headline_sources),
        headline_store,
        refresh_seconds=settings.headline_refresh_minutes * 60.0,
        max_requests_per_day=settings.headline_max_requests_per_day,
    )
    digest = make_digest(
        settings,
        headline_store,
        # Events of the digest's whole look-back (72 h back, the next 24 h): calendar.block() shows 24 h back only.
        lambda: calendar.events_between(
            time.time() - EVENT_LOOKBACK - 2 * SLOT_SECONDS, time.time() + RISK_AHEAD + 2 * SLOT_SECONDS
        ),
        headline_block=headlines.block,  # read only while the digest is active (switched on, with a key)
    )
    tracker = jr.Tracker(
        journal, price_source, cost_usd=settings.outcome_cost_usd, timeframe=settings.signal_timeframe,
        grader=digest.grade_at, selective_only=settings.selective_only,
        realistic=True,  # the extra outcome measures (core/realistic.py), last in each update, never announced
    )
    news_audit = NewsAudit(
        settings.news_audit_path, (price_source.name, price_source.symbol, settings.signal_timeframe)
    )
    news_filter = NewsFilter(calendar, settings.news_filter_mode, settings.news_unavailable_policy, news_audit)
    feed = LiveFeed(
        price_source,
        settings,
        notifier if notifier is not None else make_notifier(settings),
        executor=executor,
        # The fitted forecast model, when the training script has written one.
        # Only a model fitted on this very source and instrument is used.
        forecaster=Forecaster.from_file(
            settings.forecast_model_path, settings.signal_timeframe, (price_source.name, price_source.symbol)
        ),
        journal=tracker,
        journal_worker=journal_worker,
        backtest_status=lambda: backtest_status(backtest_view.block()),
        news=news_filter,
        digest=digest,
    )
    chart = ChartCandles(
        price_source,
        feed,
        refresh_seconds=settings.poll_seconds,
        history=settings.history_candles,
        # The chart's own live stream. The feed never reads it: signals stay on REST polling.
        stream=settings.chart_stream,
    )
    timeframe_positions = TimeframePositions(
        chart, feed.now, settings.journal_path, (price_source.name, price_source.symbol),
        cost_usd=settings.outcome_cost_usd, news=news_filter, feed_status=lambda: feed.health()["feed"],
        model_path=settings.selective_model_path, selective_only=settings.selective_only, on_selected=feed.announce_selected,
        fetch_history=getattr(price_source, "fetch_history", None),
    )
    # The «Зах зээлийн шинжилгээ» panel: worked out on its own thread from the chart's candle stores, never
    # inside the feed's loop; predictions are written and settled only while the live feed runs.
    analysis = AnalysisService(
        chart.candles,
        chart.timeframes,
        feed.tick,
        feed.now,
        source=(price_source.name, price_source.symbol),
        model_path=settings.levelprob_model_path,
        log_path=settings.level_predictions_path,
        live=lambda: feed.running,
        # The M15 candles the levels come from (the feed keeps history_candles): a model fitted on another window is refused.
        level_window=level_window(settings.history_candles),
    )
    # The prediction ledger («Таамаг», «Таамгийн бүртгэл»; GET /api/ledger/latest, GET /api/ledger): its own thread
    # and file. It reads the feed through four read-only callables (never feed.tick) and writes only while the live
    # feed runs and the pre-registration is frozen. Measurement only: it never reaches a signal, card or e-mail.
    ledger = LedgerService(
        feed.frame, feed.prediction, lambda: feed.health()["feed"], feed.now,
        feed=LedgerFeed(price_source.name, price_source.symbol, settings.signal_timeframe),
        path=settings.prediction_ledger_path,
        fetch_history=price_source.fetch_history, fetch_range=price_source.fetch_range,
        live=lambda: feed.running,
    )
    # «Хэлбэлзлийн хүрээ» (GET /api/vol-cone): its own thread and files beside the journal. A view only: it reads
    # the feed's candles and never reaches the signal rule, the journal or the notifier.
    cone_dir = Path(settings.journal_path).parent
    volcone = VolConeService(
        feed.frame,
        feed.now,
        feed_status=lambda: feed.health()["feed"],
        source=price_source,
        store_path=cone_dir / "volcone_candles.db",
        log_path=cone_dir / "cone_forecasts.db",
        record_path=cone_dir / "volcone_record.json",
        live=lambda: feed.running,
    )
    # «Урт хугацаа (spot өдрийн)» (GET /api/vol-cone-daily): the cone's model version 2 on the owner's daily file, its
    # own thread, log and record beside the journal. A view only, like version 1's; it asks the source for nothing (its
    # forward rows are settled from version 1's candle store, read only) and shows no band before its pre-registration
    # is frozen.
    volcone_daily = VolConeDailyService(
        feed.frame,
        feed.now,
        feed_status=lambda: feed.health()["feed"],
        feed=(price_source.name, price_source.symbol),
        candles=volcone.store,
        file_path=cone_dir / "xauusd_daily_spot.csv",
        log_path=cone_dir / "volcone_daily.db",
        record_path=cone_dir / "volcone_daily_record.json",
        live=lambda: feed.running,
    )
    # «Одоогийн хэлбэлзэл» (GET /api/vol-cone-now): the cone's model version 3, the daily file's percentiles at the size
    # of the feed's own last 74 trading days (version 1's candle store, read only), with its own thread, log and record
    # beside the journal. A view only; it shows and writes nothing before its pre-registration is frozen and its walk
    # recorded.
    volcone_now = VolConeNowService(
        feed.frame,
        feed.now,
        feed_status=lambda: feed.health()["feed"],
        feed=(price_source.name, price_source.symbol),
        candles=volcone.store,
        file_path=cone_dir / "xauusd_daily_spot.csv",
        log_path=cone_dir / "volcone_now.db",
        record_path=cone_dir / "volcone_now_record.json",
        live=lambda: feed.running,
    )
    # What the page's two candle routes send: the chart's candles without gold's closed hours, standing still while
    # the market is closed (backend/app/marketchart.py). Everything above keeps reading the 24/7 candles of ``chart``.
    # Older M15 candles to rebuild long candles from come out of the cone's store, read only.
    market_chart = MarketChart(chart, price_source, feed.now, parts=store_reader(volcone.store))

    def page_tick(tick: dict[str, Any]) -> dict[str, Any]:
        """A tick as it leaves for a page: with the market block, without bars of closed hours."""
        return market_tick(tick, feed.frame, feed.timeframe)

    # Backups of the data files that cannot be rebuilt, on their own thread (TRADEPILOT_BACKUP_DIR; empty: off).
    # A failed backup is a system alert of the feed: on the page and, with SMTP set up, by e-mail.
    backup = BackupService(
        lambda: plan_from_settings(settings),
        settings.backup_dir.strip() or None,
        every_hours=settings.backup_hours,
        keep_daily=settings.backup_keep_daily,
        keep_weekly=settings.backup_keep_weekly,
        report=feed.report,
        changed=feed.touch,
    )
    # When the server ran and when not (backend/app/runlog.py): its own file beside the journal, opened and written
    # only while the live feed runs (so never by the tests' apps). A gap is a system alert of the feed.
    runlog = RunLog(
        Path(settings.journal_path).with_name("server_runs.db"), offset_hours=settings.display_utc_offset_hours
    )
    throttle = auth.Throttle()
    login_lock = threading.Lock()
    secret = settings.session_secret.get_secret_value()
    password_hash = settings.password_hash.get_secret_value()
    # Sessions ended by "log out" before their time, with that time. Kept in memory: a restart of the
    # server forgets them (docs/WEB.md, known limits). Pruned as they run out.
    revoked: dict[str, float] = {}
    revoked_lock = threading.Lock()
    chart_pool = DaemonPool(CHART_STREAMS_MAX, "chart-live")
    swing_view = SwingView(feed.frame)
    checks = mt5check.PriceChecks(settings.price_compare_path, price_source.name, price_source.symbol)
    mt5_lock = threading.Lock()
    mt5_last = [-math.inf]  # monotonic time of the last MT5 check
    mt5_refused_until = [-math.inf]  # monotonic: after a refusal by the source, no check before this

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        stop = threading.Event()
        thread = None
        feed_on = settings.live_enabled if run_feed is None else run_feed
        if feed_on:
            configure_logging()  # before any thread starts; uvicorn's handlers exist by now
        calendar_thread = None
        if calendar.provider is not None and (feed_on if run_calendar is None else run_calendar):
            calendar_thread = threading.Thread(target=calendar.run, args=(stop,), name="calendar", daemon=True)
            calendar_thread.start()
        digest_threads: list[threading.Thread] = []
        # Off, or on without a key: no headlines thread and no digest thread, so no request and no file.
        if digest.active and (feed_on if run_digest is None else run_digest):
            digest_threads.append(threading.Thread(target=headlines.run, args=(stop,), name="headlines", daemon=True))
            digest_threads.append(threading.Thread(target=digest.run, args=(stop,), name="digest", daemon=True))
            for worker in digest_threads:
                worker.start()
        analysis_thread = None
        ledger_thread = None
        volcone_thread = None
        volcone_daily_thread = None
        volcone_now_thread = None
        if feed_on:
            def run_feed_with_positions() -> None:
                # Fix the cutover time before starting ingestion. On a temporary old-journal lock
                # the web app stays available and no competing position can be created.
                cutoff = feed.now()
                paper, tries = True, 0
                while not stop.is_set():
                    try:
                        tracker.prepare_entry_cutoff()
                        timeframe_positions.capture_legacy(lambda: legacy_position(journal, cutoff, settings.outcome_cost_usd))
                        break
                    except Exception as error:  # noqa: BLE001 - audit K1: the cutover never keeps the price feed from starting
                        tries += 1
                        if isinstance(error, (OSError, sqlite3.Error)) and tries < CUTOVER_TRIES:
                            log.warning("timeframe positions: waiting for the existing journal at cutover (%s)", type(error).__name__)
                            stop.wait(CUTOVER_RETRY_SECONDS)
                            continue
                        # The M15 signals do not need the chart paper account; in selective mode nothing is announced this
                        # run. Its worker stays off, so no position competes with one the cutover did not adopt; the feed
                        # starts and the page lists the alert.
                        log.exception(
                            "timeframe positions: the cutover failed (tries: %d); the live feed starts without the chart "
                            "paper account", tries,
                        )
                        paper = False
                        timeframe_positions.fail()
                        try:
                            feed.report("warn", "paper_cutover_failed", reason=type(error).__name__)
                        except Exception:  # noqa: BLE001 - an alert never keeps the feed from starting either
                            log.exception("timeframe positions: the cutover alert could not be listed")
                        break
                if stop.is_set():
                    return
                worker = None
                if paper:
                    worker = threading.Thread(target=timeframe_positions.run, args=(stop,), name="timeframe-positions", daemon=True)
                    worker.start()
                try:
                    feed.run(stop)
                finally:
                    if worker is not None:
                        worker.join(timeout=2)

            thread = threading.Thread(target=run_feed_with_positions, name="live-feed", daemon=True)
            thread.start()
            analysis_thread = threading.Thread(target=analysis.run, args=(stop,), name="analysis", daemon=True)
            analysis_thread.start()
            ledger_thread = threading.Thread(target=ledger.run, args=(stop,), name="ledger", daemon=True)
            ledger_thread.start()
            volcone_thread = threading.Thread(target=volcone.run, args=(stop,), name="volcone", daemon=True)
            volcone_thread.start()
            volcone_daily_thread = threading.Thread(
                target=volcone_daily.run, args=(stop,), name="volcone-daily", daemon=True)
            volcone_daily_thread.start()
            volcone_now_thread = threading.Thread(target=volcone_now.run, args=(stop,), name="volcone-now", daemon=True)
            volcone_now_thread.start()
        runlog_thread = None
        if feed_on:
            try:
                gap = runlog.open()
            except (sqlite3.Error, OSError, RuntimeError) as error:
                log.warning("run log: not kept this run: %s", error)
                runlog.fail("not_kept")
                gap = None
            if gap is not None:
                feed.report("warn", "server_gap", **gap_words(gap, settings.display_utc_offset_hours))
            if runlog.active:
                def keep_run_log() -> None:
                    while not stop.wait(BEAT_SECONDS):
                        try:
                            asleep = runlog.beat()  # a failed write is logged there once and kept in memory
                        except Exception:  # noqa: BLE001 - the record stops, the server goes on
                            log.exception("run log: unexpected error in the heartbeat")
                            continue
                        if asleep is not None:
                            feed.report("warn", "server_asleep", **gap_words(asleep, settings.display_utc_offset_hours))

                runlog_thread = threading.Thread(target=keep_run_log, name="run-log", daemon=True)
                runlog_thread.start()
        backup_thread = None
        if backup.enabled and run_backup is not False:
            backup_thread = threading.Thread(target=backup.run, args=(stop,), name="backup", daemon=True)
            backup_thread.start()
        undo = end_streams_on_exit(feed, chart)
        try:
            yield
        finally:
            undo()
            stop.set()
            if backup_thread is not None:
                backup_thread.join(timeout=2)  # a copy in progress finishes on its own (daemon thread)
            if runlog_thread is not None:
                runlog_thread.join(timeout=2)
            runlog.close()
            timeframe_positions.projection_history.close()
            chart.close(timeout=0.5)  # a stream thread stuck in a connect does not hold Ctrl-C up
            feed.close()
            if thread is not None:
                thread.join(timeout=5)
            if analysis_thread is not None:
                analysis_thread.join(timeout=2)  # a candle request in flight ends by its own timeout (daemon thread)
            analysis.close()
            if ledger_thread is not None:
                ledger_thread.join(timeout=2)  # a history load in flight ends by its own timeout (daemon thread)
            ledger.close()
            # All three cones' threads read version 1's candle store. One that is still at work after its 2 s (a history
            # call, or a store that another program holds: 10 s a try) keeps the lock its close() would queue for, so it
            # is left alone: it is a daemon thread, and its connections end with the process.
            readers_ended = True
            for worker, reader in ((volcone_daily_thread, volcone_daily), (volcone_now_thread, volcone_now)):
                if worker is not None:
                    worker.join(timeout=2)
                if worker is None or not worker.is_alive():
                    reader.close()  # before version 1's, whose store it reads
                else:
                    readers_ended = False
            if volcone_thread is not None:
                volcone_thread.join(timeout=2)
            if readers_ended and (volcone_thread is None or not volcone_thread.is_alive()):
                volcone.close()
            if calendar_thread is not None:
                calendar_thread.join(timeout=2)  # a request in flight ends by its own timeout (daemon thread)
            for worker in digest_threads:
                worker.join(timeout=2)  # the same: daemon threads, requests with timeouts
            journal_worker.stop(timeout=2.0)
            journal.close()
            news_audit.close()
            headline_store.close()
            if digest.store is not None:
                digest.store.close()
            executor.shutdown(wait=False, cancel_futures=True)

    app = FastAPI(
        title="TradePilot AI",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.add_middleware(RequestGuard)  # inside SecurityHeaders: its 403 / 413 answers carry the security headers
    app.add_middleware(SecurityHeaders, https=settings.cookie_secure)
    app.state.feed = feed
    app.state.chart = chart
    app.state.market_chart = market_chart
    app.state.journal = journal
    app.state.tracker = tracker
    app.state.calendar = calendar
    app.state.news = news_filter
    app.state.digest = digest
    app.state.headlines = headlines
    app.state.analysis = analysis
    app.state.ledger = ledger
    app.state.volcone = volcone
    app.state.volcone_daily = volcone_daily
    app.state.volcone_now = volcone_now
    app.state.timeframe_positions = timeframe_positions
    app.state.backup = backup
    app.state.runlog = runlog
    app.state.build = frontend.build

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, error: RequestValidationError) -> JSONResponse:
        # The default answer repeats what was sent, and on the login route that is
        # the typed password. Say what is wrong and where, never the value.
        details = [{"type": str(item.get("type")), "loc": list(item.get("loc", ()))} for item in error.errors()]
        return JSONResponse({"detail": details}, status_code=422)

    def logged_in(request: Request) -> bool:
        token = request.cookies.get(auth.COOKIE)
        if not auth.token_valid(token, secret, time.time()):
            return False
        with revoked_lock:
            return token not in revoked

    def require_login(request: Request) -> None:
        if not logged_in(request):
            raise HTTPException(status_code=401, detail="login required")

    # --- public ---------------------------------------------------------------

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        """Liveness check: the only API route that needs no login."""
        return {"status": "ok", "version": __version__, "symbol": settings.symbol, **feed.health()}

    @app.post("/api/login")
    def login(body: LoginBody, request: Request) -> Response:
        if not secret or not password_hash:
            raise HTTPException(status_code=503, detail="no password is set on the server")
        # One password is checked at a time. Without the lock, tries sent together
        # would all pass the brake before any of them is counted.
        address = client_address(request, settings.trust_proxy_headers)
        with login_lock:
            now = time.time()
            # A browser that logged in before is not held by the global net (auth.Throttle): a guesser
            # with many addresses can keep that net busy, never this browser out.
            trusted = auth.device_token_valid(request.cookies.get(auth.DEVICE_COOKIE), secret, now)
            wait = throttle.wait(now, address, trusted)
            if wait > 0:
                log.warning("login refused for %s: too many wrong tries, %d s to wait", address, int(wait) + 1)
                raise HTTPException(
                    status_code=429, detail="too many attempts", headers={"Retry-After": str(int(wait) + 1)}
                )
            if not auth.verify_password(body.password, password_hash):
                throttle.failed(now, address)
                # Never the password: who tried and when (the line's own time), so guessing shows in the log.
                log.warning("wrong password from %s", address)
                raise HTTPException(status_code=401, detail="wrong password")
            throttle.succeeded(address)
            log.info("login from %s", address)
        token = auth.new_token(secret, now, settings.session_hours)
        with revoked_lock:
            # A token names its expiry second: logged out and in again within one second, the new
            # session has the very token that was logged out. The new login counts.
            revoked.pop(token, None)
        response = JSONResponse({"ok": True})
        response.set_cookie(
            auth.COOKIE,
            token,
            max_age=int(settings.session_hours * 3600),
            httponly=True,
            samesite="strict",
            secure=settings.cookie_secure,
            path="/",
        )
        # Opens nothing; sent only with a login, it lets this browser's next login pass the global net.
        response.set_cookie(
            auth.DEVICE_COOKIE,
            auth.new_device_token(secret, now),
            max_age=int(auth.DEVICE_DAYS * 86400),
            httponly=True,
            samesite="strict",
            secure=settings.cookie_secure,
            path="/api/login",
        )
        return response

    @app.post("/api/logout")
    def logout(request: Request) -> Response:
        response = JSONResponse({"ok": True})
        # Only the browser that holds the session can end it. A form on another
        # site is sent without the SameSite=Strict cookie and changes nothing.
        if logged_in(request):
            token = request.cookies.get(auth.COOKIE) or ""
            now = time.time()
            with revoked_lock:
                for old in [old for old, until in revoked.items() if until <= now]:
                    del revoked[old]
                # Ended on the server too: a copy of the token, and the streams opened with it, stop working.
                revoked[token] = float(token.split(".", 1)[0])
            response.delete_cookie(
                auth.COOKIE, path="/", httponly=True, samesite="strict", secure=settings.cookie_secure
            )
        return response

    def page(name: str) -> Response:
        """A page from the start-up snapshot, its /static links stamped with this build (no-store, as every answer)."""
        body = frontend.pages.get(name)
        if body is None:
            raise HTTPException(status_code=404, detail="not found")
        return Response(body, media_type="text/html; charset=utf-8")

    @app.get("/login")
    def login_page(request: Request) -> Response:
        if logged_in(request):
            return RedirectResponse("/", status_code=303)
        return page("login.html")

    @app.get("/")
    def dashboard(request: Request) -> Response:
        if not logged_in(request):
            return RedirectResponse("/login", status_code=303)
        return page("index.html")

    @app.get("/static/{path:path}")
    def static(path: str, request: Request) -> Response:
        """A static file from the start-up snapshot (never from the disk).

        Without ``v``: the file of this build. With ``v`` equal to this build: the same. With any
        other ``v`` (a page of another build, e.g. loaded before a restart): 404, so that page fails
        visibly instead of running with files of another build; a reload fixes it. Every answer
        keeps ``Cache-Control: no-store``."""
        if path not in PUBLIC_STATIC:
            require_login(request)
        if not plain_static_name(path):
            raise HTTPException(status_code=404, detail="not found")
        kept = frontend.files.get(path)
        if kept is None:
            raise HTTPException(status_code=404, detail="not found")
        if any(asked != frontend.build for asked in request.query_params.getlist("v")):
            raise HTTPException(status_code=404, detail={"code": "other_build"})
        body, media = kept
        return Response(body, media_type=media)

    # --- behind login -----------------------------------------------------------

    api = APIRouter(prefix="/api", dependencies=[Depends(require_login)])

    @api.get("/state")
    def state() -> dict[str, Any]:
        return {
            **page_tick(feed.snapshot()),
            # What the chart can show. Its timeframe is a view: signals stay on
            # the signal timeframe with the higher one as their filter.
            "chart": {
                "timeframes": chart.timeframes(),
                "signal_timeframe": feed.timeframe,
                "filter_timeframe": HIGHER,
                # Each menu timeframe this source cannot show, with the reason as a code.
                "missing": chart.missing(),
                "shortest": chart.shortest(),
                # Whether the chart has a live candle stream here, and which timeframes it moves.
                "stream": chart.stream_info(),
            },
            # The forecast of the next four M15 closes with its measured record, or why there is none.
            "prediction": feed.prediction(),
            # The data backups (docs/WEB.md): {enabled, folder, every_hours, last_ok, last_attempt, error, kept}.
            "backup": backup.status(),
            # When the server ran (docs/WEB.md): null while the live feed does not run here.
            "uptime": runlog.status(),
            # The build of the pages and files this server serves (the page compares it with its
            # <meta name="tp-build">: another value means a newer build is live, reload).
            "build": frontend.build,
        }

    @api.get("/quote")
    def quote() -> dict[str, Any]:
        snap = feed.snapshot()
        return {key: snap[key] for key in ("price", "bid", "ask", "now", "feed", "age", "source")}

    @api.get("/candles")
    def candles(timeframe: str = feed.timeframe, limit: int = 500) -> dict[str, Any]:
        """The chart's candles of gold's market hours (docs/WEB.md "Candles")."""
        if timeframe not in chart.timeframes() or not 1 <= limit <= 1500:
            raise HTTPException(status_code=422, detail="a timeframe this source can show, limit 1 to 1500")
        try:
            return market_chart.candles(timeframe, limit)
        except ChartUnavailable as error:
            raise HTTPException(
                status_code=503,
                detail="the price source gave no candles",
                headers={"Retry-After": str(int(error.retry_after) + 1)},
            ) from None

    @api.get("/candles/stream")
    async def candle_stream(request: Request, timeframe: str = feed.timeframe) -> StreamingResponse:
        """Server-sent events: the chart timeframe's newest bars, live, for as long as the session lasts.

        One ``candles`` event at once, then one whenever the bars (or the
        history counter, the gaps, the mode) changed, at most one every
        CHART_EVENT_SPACING seconds with the newest state, and at least one
        every CHART_HEARTBEAT seconds. While gold's market is closed the bars stand
        still (mode "closed"): heartbeats only. Signals never depend on any of this.
        """
        if timeframe not in chart.timeframes():
            raise HTTPException(status_code=422, detail="a timeframe this source can show")
        loop = asyncio.get_running_loop()
        # The slot is taken here, counted and checked in one step, and given back when the response
        # ends however it ends (ChartStreamResponse), also when it never starts.
        subscriber = chart.subscribe(loop, timeframe, limit=CHART_STREAMS_MAX)
        if subscriber is None:
            raise HTTPException(
                status_code=503, detail="too many open chart streams", headers={"Retry-After": "10"}
            )

        def release() -> None:
            chart.unsubscribe(subscriber)

        async def compute(subscriber: Any) -> dict[str, Any] | None:
            """The event's data, or None when the server began to stop while it was being made."""
            work = asyncio.ensure_future(chart_pool.run(market_chart.live, timeframe))
            ending = asyncio.ensure_future(subscriber.end.wait())
            try:
                await asyncio.wait({work, ending}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                ending.cancel()
            if not work.done():
                work.cancel()  # the thread finishes on its own; nobody waits for it
                return None
            return work.result()

        async def events() -> AsyncIterator[str]:
            last: Any = None
            sent_at = -math.inf
            try:
                # Checked on every turn: an open stream must not outlive its session or the server.
                while logged_in(request) and not chart.ending:
                    market_chart.watch(timeframe)
                    subscriber.wake.clear()
                    data = await compute(subscriber)
                    if data is None:
                        break
                    key = [data[name] for name in ("bars", "mode", "rev", "gaps", "error")]
                    if key != last or loop.time() - sent_at >= CHART_HEARTBEAT:
                        spare = CHART_EVENT_SPACING - (loop.time() - sent_at)
                        if spare > 0:  # too soon after the last event: wait, then send the newest state
                            await asyncio.sleep(spare)
                            data = await compute(subscriber)
                            if data is None:
                                break
                            key = [data[name] for name in ("bars", "mode", "rev", "gaps", "error")]
                        try:
                            # Strict JSON: a number that is not finite would leave as bare NaN or
                            # Infinity, which no page can read. Never expected (the candles are checked).
                            chunk: str | None = f"event: candles\ndata: {json.dumps(data, allow_nan=False)}\n\n"
                        except ValueError:
                            log.warning("chart stream %s: an event with a number that is not finite was not sent", timeframe)
                            chunk = None
                        if chunk is not None:
                            yield chunk
                        last, sent_at = key, loop.time()
                    pause = min(CHART_CHECK, max(CHART_HEARTBEAT - (loop.time() - sent_at), 0.0))
                    try:
                        await asyncio.wait_for(subscriber.wake.wait(), timeout=pause)
                    except asyncio.TimeoutError:
                        pass
            finally:
                release()

        return ChartStreamResponse(events(), release, media_type="text/event-stream")

    @api.get("/signal/latest")
    def latest_signal() -> dict[str, Any]:
        return feed.snapshot()["card"]

    @api.get("/signals")
    def signals(limit: int = 100) -> list[dict[str, Any]]:
        return feed.snapshot()["log"][: max(1, min(limit, 100))]

    @api.get("/news")
    def news() -> dict[str, Any]:
        """The economic calendar's snapshot, the news filter's recent decisions, the AI digest (Phase 8)."""
        body = news_filter.block(feed.now())
        body["digest"] = digest.block()
        return body

    def journal_unavailable(error: Exception) -> HTTPException:
        log.warning("the journal could not be read: %s", type(error).__name__)
        return HTTPException(
            status_code=503,
            detail={"code": "journal_unavailable"},
            headers={"Retry-After": str(JOURNAL_RETRY_SECONDS)},
        )

    @api.get("/stats")
    def stats() -> dict[str, Any]:
        """Backtest and live metrics (PLAN 7), and the announced signals' outcomes by grade (Phase 8)."""
        try:
            live = jr.live_stats(journal, feed.now(), settings.display_utc_offset_hours, settings.outcome_cost_usd)
            grades = jr.by_grade(journal, feed.now(), settings.display_utc_offset_hours, settings.outcome_cost_usd)
        except sqlite3.Error as error:
            log.warning("stats: the journal could not be read: %s", type(error).__name__)
            live = {"available": False, "reason": "journal_unavailable"}
            grades = {"available": False, "reason": "journal_unavailable"}
        return {
            "available": True,
            "backtest": stats_backtest(backtest_view.block()),
            "live": live,
            "by_grade": grades,
        }

    @api.get("/positions")
    def positions() -> dict[str, Any]:
        """The chart's sequential TP/SL positions, with one pending entry or filled trade at a time."""
        try:
            return journal.positions(feed.now(), settings.outcome_cost_usd)
        except sqlite3.Error as error:
            raise journal_unavailable(error) from None

    def history_cursor(limit: int | None, before: str | None) -> tuple[int, str] | None:
        if limit is not None and not 1 <= limit <= jr.PAGE_LIMIT_MAX:
            raise HTTPException(status_code=422, detail=f"limit 1 to {jr.PAGE_LIMIT_MAX}")
        try:
            return jr.parse_cursor(before) if before is not None else None
        except ValueError:
            raise HTTPException(status_code=400, detail={"code": "bad_cursor"}) from None

    @api.get("/paper-history")
    def paper_history(limit: int = 20, before: str | None = None) -> dict[str, Any]:
        """Filled selective paper trades across entry intervals and their all-time TP / (TP + SL)."""
        cursor = history_cursor(limit, before)
        try:
            return timeframe_positions.paper_history(limit, cursor)
        except (sqlite3.Error, OSError, json.JSONDecodeError) as error:
            raise journal_unavailable(error) from None

    @api.get("/timeframe-positions")
    def selected_positions(tf: str = "M15") -> dict[str, Any]:
        """Per-timeframe studies and the paper trades opened by that timeframe."""
        try:
            return timeframe_positions.block(tf)
        except ValueError as error:
            raise HTTPException(status_code=400, detail="unsupported analysis timeframe") from error

    @api.get("/range-cone")
    def range_cone(tf: str = "H1", horizon: str | None = None) -> dict[str, Any]:
        """Closing-price bands and historical target touches for the selected chart interval."""
        if tf not in chart.timeframes():
            raise HTTPException(status_code=422, detail="a timeframe this source can show")
        if horizon is not None and (horizon != "4h" or tf not in rangecone.FOUR_HOUR_STEPS):
            raise HTTPException(status_code=422, detail="4h is supported on minute charts only")
        return timeframe_positions.range_cone(tf, four_hour=horizon == "4h")

    @api.get("/vol-cone")
    def vol_cone(horizon: str = "4h") -> dict[str, Any]:
        """«Хэлбэлзлийн хүрээ»: every lookback's cone for one horizon with its measured records (docs/WEB.md
        "The volatility cone"). It never changes a signal."""
        if horizon not in VOLCONE_HORIZONS:
            raise HTTPException(status_code=422, detail="horizon 4h, 24h or 7d")
        return volcone.block(horizon)

    @api.get("/vol-cone-daily")
    def vol_cone_daily() -> dict[str, Any]:
        """«Урт хугацаа (spot өдрийн)»: the bands of 1 and 5 trading days from the owner's daily file with their
        measured records, both horizons in one answer (docs/WEB.md "The long-lookback cone"). It never changes a
        signal."""
        return volcone_daily.block()

    @api.get("/vol-cone-now")
    def vol_cone_now() -> dict[str, Any]:
        """«Одоогийн хэлбэлзэл»: the band of 1 trading day whose width follows the last 74 trading days, with its
        measured records (docs/WEB.md "The cone that follows the present"). It never changes a signal."""
        return volcone_now.block()

    @api.get("/outcomes")
    def outcomes(
        period: str = "7d",
        side: str = "all",
        origin: str = "all",
        limit: int | None = None,
        before: str | None = None,
        realistic: bool = True,
    ) -> dict[str, Any]:
        """Simulated outcomes of the sent signals ("Симуляц"), from the journal (docs/WEB.md).

        ``limit`` (1 to 200; absent: every row, as before) and ``before`` (the keyset cursor
        ``"<signal_time>:<id>"`` from ``next_before``) page the rows only: ``stats``,
        ``stats_by_origin`` and ``rows_total`` always cover every row of the filter. ``realistic=false`` leaves out
        the extra measures (the top-level ``realistic`` block and each row's own): the page's jobs that never show them
        ask so; every other figure is the same."""
        if period not in jr.PERIODS or side not in jr.SIDES or origin not in jr.ORIGIN_FILTERS:
            raise HTTPException(
                status_code=422, detail="period today, 7d, 30d or all; side BUY, SELL or all; origin announced or all"
            )
        cursor = history_cursor(limit, before)
        try:
            return jr.outcomes(
                journal,
                period,
                side,
                feed.now(),
                settings.display_utc_offset_hours,
                settings.outcome_cost_usd,
                origin,
                limit=limit,
                before=cursor,
                include_realistic=realistic,
            )
        except sqlite3.Error as error:  # e.g. the file held by another program ("database is locked")
            raise journal_unavailable(error) from None

    @api.get("/outcomes/record")
    def outcomes_record(period: str = "7d", side: str = "all") -> dict[str, Any]:
        """«Нэмэлт хэмжүүр»: per origin, apart: break-even win rate, mean net R with a UTC-day bootstrap 95% interval,
        runs and the one-position-at-a-time result, for the filter of GET /api/outcomes (docs/WEB.md)."""
        if period not in jr.PERIODS or side not in jr.SIDES:
            raise HTTPException(status_code=422, detail="period today, 7d, 30d or all; side BUY, SELL or all")
        try:
            return jr.record_body(
                journal, period, side, feed.now(), settings.display_utc_offset_hours, settings.outcome_cost_usd
            )
        except sqlite3.Error as error:  # e.g. the file held by another program ("database is locked")
            raise journal_unavailable(error) from None

    @api.get("/quality")
    def signal_quality(period: str = "all", side: str = "all") -> dict[str, Any]:
        """«Дохионы чанар»: the shadow variant S1 beside the live rule C0, from the journal (docs/WEB.md
        "Signal quality"). A simulation, never announced: no card, push, email, marker or tab title, and
        /api/state and /api/stats never carry it."""
        if period not in jr.PERIODS or side not in jr.SIDES:
            raise HTTPException(status_code=422, detail="period all, 30d, 7d or today; side all, BUY or SELL")
        try:
            return jr.quality_body(
                journal, period, side, feed.now(), qual.COSTS, offset_hours=settings.display_utc_offset_hours
            )
        except sqlite3.Error as error:  # e.g. the file held by another program ("database is locked")
            raise journal_unavailable(error) from None

    @api.get("/swing")
    def swing() -> dict[str, Any]:
        """The next-swing view of the last closed M15 candle. It never changes a signal."""
        return swing_view.block(feed.snapshot()["card"])

    @api.get("/backtest")
    def backtest() -> dict[str, Any]:
        """The Phase 4 backtest summary for the dashboard, or {available: false}."""
        return backtest_view.block()

    @api.get("/analysis")
    def market_analysis(window: str = "1h") -> Response:
        """The «Зах зээлийн шинжилгээ» panel (docs/WEB.md "Market analysis"). It never changes a signal.

        Read from the answer the analysis thread made last (strict JSON bytes); a failure here costs this
        route only: 503 analysis_unavailable while no analysis has succeeded yet."""
        if window not in WINDOW_SECONDS:
            raise HTTPException(status_code=422, detail="window 30m, 1h or 4h")
        try:
            body = analysis.payload(window)
        except Exception as error:  # noqa: BLE001 - never another route's problem
            log.warning("analysis: not available: %s", type(error).__name__)
            raise HTTPException(
                status_code=503, detail={"code": "analysis_unavailable"}, headers={"Retry-After": "10"}
            ) from None
        return Response(body, media_type="application/json")

    def ledger_answer(kind: str) -> Response:
        # Strict JSON bytes from the ledger's last check: 200 in every state it knows, including no file. Only an
        # unexpected error costs this route a 503 ledger_unavailable; a request never writes or asks the source.
        try:
            body = ledger.payload(kind)
        except Exception as error:  # noqa: BLE001 - never another route's problem
            log.warning("ledger: not available: %s", type(error).__name__)
            raise HTTPException(
                status_code=503, detail={"code": "ledger_unavailable"}, headers={"Retry-After": "10"}
            ) from None
        return Response(body, media_type="application/json")

    @api.get("/ledger/latest")
    def ledger_latest() -> Response:
        """«Таамаг»: what each model says now at 15 min, 1 h, 4 h and 24 h, with its record (docs/WEB.md "The
        prediction ledger"). Measurement only: it never changes a signal."""
        return ledger_answer("latest")

    @api.get("/ledger")
    def ledger_record() -> Response:
        """«Таамгийн бүртгэл»: every model's scored record per horizon beside the climatology baseline, under the
        frozen reading rule (docs/WEB.md "The prediction ledger"). Measurement only: it never changes a signal."""
        return ledger_answer("record")

    @api.post("/mt5-check")
    def mt5_check(body: Mt5CheckBody, request: Request) -> Any:
        """Compare MT5 prices typed by hand with the source's bid and ask at this moment (docs/WEB.md)."""
        if not same_origin(request):
            raise HTTPException(status_code=403, detail="the Origin header must name this site")
        try:
            bid, ask = mt5check.parse_typed(body.bid, body.ask)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from None
        try:
            checks.rows()  # the readings file must be readable before the source is asked
        except mt5check.ReadingsUnavailable:
            raise readings_unavailable() from None
        with mt5_lock:
            banned = mt5_refused_until[0] - _monotonic()
            if banned > 0:
                # The source refused (HTTP 418 / 429): no request is sent until its wait is over, as
                # the feed and the journal also stay away. The reading typed is not lost on the page.
                raise HTTPException(
                    status_code=503,
                    detail={"code": "source_refused", "retry_after": math.ceil(banned)},
                    headers={"Retry-After": str(math.ceil(banned))},
                )
            waited = _monotonic() - mt5_last[0]
            if waited < MT5_CHECK_SPACING:
                raise HTTPException(
                    status_code=429,
                    detail="one check every 2 seconds",
                    headers={"Retry-After": str(math.ceil(MT5_CHECK_SPACING - waited))},
                )
            mt5_last[0] = _monotonic()
        began = _monotonic()
        try:
            quote = price_source.fetch_quote()
        except DataSourceError as error:
            if error.status in MT5_REFUSED:
                asked = error.retry_after
                pause = float(asked) if asked is not None and math.isfinite(asked) and asked > 0 else MT5_REFUSED_WAIT
                pause = min(pause, MT5_REFUSED_MAX)
                with mt5_lock:
                    mt5_refused_until[0] = max(mt5_refused_until[0], _monotonic() + pause)
                log.warning("MT5 check: the source refused (HTTP %s); no check for %.0f s", error.status, pause)
                raise HTTPException(
                    status_code=503,
                    detail={"code": "source_refused", "retry_after": math.ceil(pause)},
                    headers={"Retry-After": str(math.ceil(pause))},
                ) from None
            raise HTTPException(
                status_code=503, detail={"code": "no_quote", "source": price_source.name}
            ) from None
        seconds = _monotonic() - began
        if quote.bid is None or quote.ask is None:
            # Twelve Data's /price, for one, gives one price and no bid / ask: nothing to compare with.
            raise HTTPException(status_code=503, detail={"code": "no_bid_ask", "source": price_source.name})
        now = time.time()
        if quote.timed_by_source and now - quote.time > settings.stale_after_seconds:
            raise HTTPException(
                status_code=503,
                detail={"code": "quote_too_old", "source": price_source.name, "age": round(now - quote.time, 1)},
            )
        try:
            return checks.evaluate(bid, ask, quote, now, seconds, mt5check.zone_half_width(feed.frame()), body.confirm)
        except mt5check.NeedsConfirm as need:
            return JSONResponse(
                {"detail": {"code": "confirm_needed", "reasons": need.reasons, "reading": need.reading}},
                status_code=409,
            )
        except mt5check.ReadingsUnavailable:
            raise readings_unavailable() from None

    def readings_unavailable() -> HTTPException:
        log.warning("MT5 check: the readings file %s cannot be read or written now", checks.path.name)
        return HTTPException(
            status_code=503,
            detail={"code": "readings_unavailable"},
            headers={"Retry-After": str(READINGS_RETRY_SECONDS)},
        )

    @api.get("/mt5-checks")
    def mt5_checks() -> dict[str, Any]:
        try:
            return {"readings": checks.recent(), "progress": checks.progress()}
        except mt5check.ReadingsUnavailable:
            raise readings_unavailable() from None

    test_email_last = [-math.inf]  # monotonic time of the last test e-mail
    test_email_lock = threading.Lock()

    @api.post("/notify/test")
    def notify_test() -> dict[str, Any]:
        snap = feed.snapshot()
        if not snap["email"]:
            raise HTTPException(status_code=409, detail="email is not configured")
        # One test e-mail a minute at most: a button pressed again, or a script, never fills the inbox.
        with test_email_lock:
            now = _monotonic()
            wait = test_email_last[0] + TEST_EMAIL_SPACING - now
            if wait > 0:
                raise HTTPException(
                    status_code=429, detail="wait before the next test e-mail", headers={"Retry-After": str(int(wait) + 1)}
                )
            test_email_last[0] = now
        return {"ok": feed.send_test_email()}

    @api.get("/stream")
    async def stream(request: Request) -> StreamingResponse:
        """Server-sent events: one ``tick`` per feed cycle, for as long as the session lasts."""
        queue = feed.subscribe(asyncio.get_running_loop())

        async def events() -> AsyncIterator[str]:
            try:
                yield f"event: tick\ndata: {json.dumps(page_tick(feed.tick()))}\n\n"
                # Checked on every turn: an open stream must not outlive its session.
                while logged_in(request):
                    try:
                        item = await asyncio.wait_for(queue.get(), timeout=KEEP_ALIVE_SECONDS)
                    except asyncio.TimeoutError:
                        if not logged_in(request):
                            break
                        yield ": keep-alive\n\n"
                        continue
                    if item is None:  # the server is shutting down
                        break
                    if not logged_in(request):  # logged out while waiting: not one more tick
                        break
                    yield f"event: tick\ndata: {json.dumps(page_tick(item))}\n\n"
            finally:
                feed.unsubscribe(queue)

        return StreamingResponse(events(), media_type="text/event-stream")

    app.include_router(api)
    return app


app = create_app()
