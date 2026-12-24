"""Keeps the local M15 candle store (candle_store.CandleStore) filled, on its own thread beside the live feed.

``CandleKeeper.refresh``, every CHECK_SECONDS and only while the live feed runs:

1. stores the closed candles of the feed's M15 frame (shared, never changed here);
2. makes at most one history call for the store's gaps and older days (its caps and waits: ``next_fill``).

A failure is logged (at most every LOG_EVERY seconds) and stays here: the next check tries again. Nothing here reaches
the signal rule, the journal or the notifier.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from backend.app.candle_store import FAIL_WAIT, REFUSED, REFUSED_WAIT, SLOT, WAIT_MAX, CandleStore
from backend.app.datasource.base import DataSource, DataSourceError

log = logging.getLogger("tradepilot.candles")

CHECK_SECONDS = 5.0
LOG_EVERY = 300.0


class CandleKeeper:
    """The candle store of one feed, ``(source.name, source.symbol)``, and what fills it.

    ``frame()`` is the live feed's M15 frame, ``now()`` its clock, ``live()`` whether the live feed runs (only then is
    anything written or asked). The constructor opens nothing.
    """

    def __init__(
        self,
        frame: Callable[[], pd.DataFrame | None],
        now: Callable[[], float],
        *,
        source: DataSource,
        path: str | Path,
        live: Callable[[], bool],
        timer: Callable[[], float] = time.monotonic,
    ) -> None:
        self._frame = frame
        self._now = now
        self._source = source
        self._live = live
        self._timer = timer
        self.store = CandleStore(path, (source.name, source.symbol))
        self._unsupported = False  # the source has no history call (for the life of the process)
        self._logged_at = -math.inf

    def run(self, stop: threading.Event) -> None:
        """Refresh every CHECK_SECONDS until ``stop`` is set (started with the live feed)."""
        while not stop.is_set():
            self.refresh()
            stop.wait(CHECK_SECONDS)

    def close(self) -> None:
        self.store.close()

    def refresh(self) -> None:
        """One check. Never raises: a failed step is logged, and the other one is still taken."""
        self._step("refresh", self._check)

    def _check(self) -> None:
        if not self._live():
            return
        now = int(self._now())
        self._step("store", self.store.add_live, self._frame(), now)
        self._step("fill", self._fill_once, now)

    def _step(self, name: str, function: Callable[..., Any], *args: Any) -> None:
        try:
            function(*args)
        except Exception as error:  # noqa: BLE001 - the store's failure must stay the store's
            self._fail(name, error)

    def _fail(self, step: str, error: BaseException) -> None:
        if self._timer() - self._logged_at >= LOG_EVERY:
            self._logged_at = self._timer()
            log.error("candle store: %s failed", step, exc_info=(type(error), error, error.__traceback__))

    def _fill_once(self, now: int) -> None:
        """At most one history call, for the range the store asks for."""
        if self._unsupported:
            return
        asked = self.store.next_fill(now)
        if asked is None:
            return
        try:
            answer = self._source.fetch_history(self.store.timeframe, asked[0], asked[1] - SLOT)
            stored = self.store.add_history(answer, asked, now)
        except NotImplementedError:
            self._unsupported = True
            self.store.note_call(now, asked, None, "unsupported")
            return
        except DataSourceError as error:
            refused = error.status in REFUSED
            floor = REFUSED_WAIT if refused else FAIL_WAIT
            wait = now + int(min(max(error.retry_after or floor, floor), WAIT_MAX))
            self.store.note_call(now, asked, None, "refused" if refused else "failed", wait_until=wait)
            return
        except Exception as error:  # noqa: BLE001 - a bad answer counts as a failed call, never a tight loop
            self.store.note_call(now, asked, None, "failed", wait_until=now + int(FAIL_WAIT))
            self._fail("history", error)
            return
        self.store.note_call(now, asked, stored, None)
