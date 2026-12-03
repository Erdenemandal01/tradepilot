"""The economic calendar behind one interface (Phase 5).

A provider answers one question: which events fall in a UTC range. It
reports rows it could not read (``bad_rows``) instead of guessing them. The
service (``calendar.py``) keeps the revisions, the cache and the refresh
schedule; nothing here keeps state.

Secrets: a provider that needs an API key gets it as a ``SecretStr`` and
reads it only to build a request. Every message a provider raises is written
by this code (``CalendarError``): never a server's reply, never a URL with its
query string, and ``redact`` removes the key from it once more.
"""

from __future__ import annotations

import math
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote, quote_plus

from backend.app.core import newswindow as nw


class CalendarError(RuntimeError):
    """The provider gave no usable answer.

    ``kind`` is a short code for the page and the schedule (``network``,
    ``timeout``, ``unauthorized``, ``quota``, ``throttled``, ``bad_request``,
    ``bad_payload``, ``no_key``, ``file_missing``, ``bad_file``, ``http_<code>``);
    ``status`` the HTTP status when there was one; ``retry_after`` the wait the
    service asked for, in seconds.
    """

    def __init__(self, message: str, *, kind: str, status: int | None = None, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.status = status
        self.retry_after = retry_after


@dataclass(frozen=True)
class CalendarEvent:
    """One event as the provider gives it now (one revision's worth of data)."""

    id: str  # the provider's own id, stable when the time changes (Trading Economics: CalendarId)
    provider: str
    name: str
    currency: str | None  # "USD", or None when the provider names none
    impact: str  # nw.HIGH | nw.MEDIUM | nw.LOW
    scheduled_at: int  # UTC seconds
    time_precision: str  # nw.EXACT | nw.ESTIMATED | nw.DATE_ONLY
    status: str  # one of nw.STATUSES
    actual: float | None = None
    forecast: float | None = None
    previous: float | None = None
    source_url: str | None = None  # https only
    provider_revision: str | None = None  # the provider's own change stamp (Trading Economics: LastUpdate)


@dataclass(frozen=True)
class BadRow:
    """A row the provider's answer or the file had that could not be read; it is left out, never guessed."""

    line: int | None  # file line (CSV) or position in the answer (1-based)
    reason: str


@dataclass(frozen=True)
class FetchResult:
    events: tuple[CalendarEvent, ...]
    bad_rows: tuple[BadRow, ...] = field(default_factory=tuple)


class CalendarProvider(ABC):
    name: str = ""
    network: bool = False  # True: each fetch is a request to another host (counted against the daily cap)

    @abstractmethod
    def fetch(self, start: int, end: int) -> FetchResult:
        """Events with ``start <= scheduled_at < end`` (UTC seconds). Raises CalendarError."""

    def file_stamp(self) -> float | None:
        """For a local file: its modification time (a change makes a refresh due). None otherwise."""
        return None

    def not_ready(self) -> CalendarError | None:
        """Why ``fetch`` would fail before sending anything (e.g. no key), or None.

        Checked before a request is counted against the daily cap: a request that is
        never sent is never counted.
        """
        return None


def redact(text: str, *secrets: str) -> str:
    """``text`` with every secret (as typed and URL-encoded) and every URL query string removed."""
    for secret in secrets:
        if secret:
            for form in {secret, quote(secret, safe=""), quote_plus(secret)}:
                text = text.replace(form, "[redacted]")
    return re.sub(r"(https?://[^\s?#]*)\?\S*", r"\1?[redacted]", text)


def parse_time(text: str) -> int:
    """ISO 8601 with ``Z`` or an offset, to UTC seconds. A time without either is refused, never guessed."""
    value = (text or "").strip()
    if not value:
        raise ValueError("empty time")
    if value[-1] in "Zz":
        value = value[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("not an ISO 8601 time") from None
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("time without Z or an offset")
    return int(moment.timestamp())


def parse_utc_naive(text: str) -> int:
    """A time the provider documents as UTC but writes without an offset (Trading Economics' Date)."""
    value = (text or "").strip()
    if not value:
        raise ValueError("empty time")
    try:
        moment = datetime.fromisoformat(value[:-1] + "+00:00" if value[-1] in "Zz" else value)
    except ValueError:
        raise ValueError("not an ISO 8601 time") from None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return int(moment.timestamp())


_NUMBER = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")


def parse_number(value: Any) -> float | None:
    """A plain number (``"0.3"``, ``"0.3%"``, ``-1.2``), or None for empty text and anything with other units."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    text = str(value).strip().replace(",", "")
    if text.endswith("%"):
        text = text[:-1].strip()
    if not text or not _NUMBER.match(text):
        return None
    number = float(text)
    return number if math.isfinite(number) else None


def https_url(value: Any) -> str | None:
    """The address when it is an https URL without spaces or quotes, else None."""
    text = str(value or "").strip()
    if not text.lower().startswith("https://") or len(text) > 500:
        return None
    if any(ch.isspace() or ch in "\"'<>`" for ch in text):
        return None
    return text


def short(text: Any, limit: int = 160) -> str:
    """Printable text, one line, at most ``limit`` characters."""
    value = " ".join(str(text or "").split())
    return value[:limit]


IMPACT_WORDS = {"high": nw.HIGH, "medium": nw.MEDIUM, "low": nw.LOW}
