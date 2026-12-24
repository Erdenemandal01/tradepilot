"""GET /api/vol-cone-daily: «Урт хугацаа (spot өдрийн)», the cone's model version 2 with its records, on its own thread.

``VolConeDailyService.refresh`` (every CHECK_SECONDS on the thread started with the live feed; without the thread at
most that often from a request, which never writes) does, in order:

1. asks the interlock (``volcone_daily_prereg.state``) for the key of the frozen pre-registration, with its own clock:
   before the time of the freeze there is no key;
2. reads the owner's daily file when it changed, and the newest closed candle of the feed's M15 frame (shared, never
   changed here);
3. only with a key: works out the cones when that candle, the file or the key changed;
4. only with a key, while the live feed runs and is ``ok``: writes the forward rows of a fixed origin, at most
   core.volcone_daily.MAX_LATE seconds after it (``volcone_daily_log.ForecastLog``);
5. only with a key and while the live feed runs: settles this key's due rows from version 1's candle store (read only:
   version 1's own fill closes its gaps, no history call is made here), then freezes the evaluations whose gate is met;
6. only with a key: reads the log's summary and the registered walk's record file (read, never created).

Without a key nothing of this model exists in memory, in an answer, in a log line or in a file: a band is a percentile of
the file, and nobody may see one before the freeze. ``block`` asks the interlock again before it serves one.

A failure is logged (each step's at most every 300 s) and stays in the service: the last good state is kept, except that
a band never outlives its key or its file. A view only: nothing here reaches the signal rule, the journal or the notifier.
"""

from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Protocol

import pandas as pd

from backend.app import volcone_daily_prereg
from backend.app.core import sessions
from backend.app.core import volcone as v1
from backend.app.core import volcone_daily as vd
from backend.app.volcone_daily_file import DailyFile, DailyFileReader, iso
from backend.app.volcone_daily_log import ForecastLog

log = logging.getLogger("tradepilot.volcone_daily")

CHECK_SECONDS = 5.0
FRESH_GRACE = 180  # seconds after the next quarter hour before a cone is "stale"
LOG_EVERY = 300.0
SUMMARY_EVERY = 300.0
CLOSED_SCAN_MAX = 8 * vd.DAY  # longer than any calendar closure: beyond it a cone is simply old
STALE_REASONS = {"late": "feed_late", "down": "feed_down", "not_started": "feed_not_running",
                 "starting": "feed_not_running"}
FACTS = ("sha256", "rows", "used_rows", "sunday_rows", "first_date", "last_date", "first_year")
# What of a record's part is served: the counts and intervals of core.volcone_daily.tally, by name.
COUNTS = ("rows", "n", "inside68", "inside95", "pending", "unscorable", "n_path", "stayed68", "stayed95", "blocks",
          "since", "last")
YEAR_COUNTS = ("n", "inside68", "inside95")


class Interlock(Protocol):
    """``volcone_daily_prereg.state`` as it is asked here: (key, None) or (None, reason)."""

    def __call__(self, *, now: float) -> tuple[str | None, str | None]: ...


class Candles(Protocol):
    """What is used of version 1's ``volcone_store.CandleStore``: the verified range that holds a candle."""

    def run(
        self, at: int, *, since: int | None = None, before: int | None = None
    ) -> tuple[pd.DataFrame, int, int] | None: ...


def _whole(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} is not a number JSON has")


def _servable(part: dict[str, Any]) -> bool:
    """What core.volcone_daily.check_record leaves open about one part of a record and the page asks for (app.js,
    dayConeRecordOk): every served count is a whole number, the rows add up, the blocks and the two times belong to them,
    each year's counts are in order. The page refuses its whole answer over one that is not, the band with it."""
    counts, times = [part.get(name) for name in COUNTS[:-2]], [part.get("since"), part.get("last")]
    if any(_whole(x) is None or x < 0 for x in counts) or any(x is not None and _whole(x) is None for x in times):
        return False
    rows, n, blocks, (since, last) = part["rows"], part["n"], part["blocks"], times
    return (
        rows == n + part["pending"] + part["unscorable"] and blocks <= n and (blocks == 0) == (n == 0)
        and (since is None) == (rows == 0) and (last is None) == (n == 0) and (last is None or since <= last)
        and all(re.fullmatch("[0-9]{4}", year) and y["inside68"] <= y["inside95"] <= y["n"] for year, y in part["by_year"].items())
    )  # fmt: skip


class RecordFile:
    """data/volcone_daily_record.json (backend/scripts/evaluate_volcone_daily.py), checked again when its size, its
    time or the key changes.

    ``current(key)`` is the body when ``core.volcone_daily.check_record`` accepts it for that key and its time and every
    walk can be served (``_servable``), else None with ``reason``: no_record, invalid_record, other_model, other_file or
    other_prereg. Without a key the file is not opened.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._prereg: str | None = None
        self._stamp: tuple[int, int] | None = None
        self._body: dict[str, Any] | None = None
        self.reason: str | None = "no_record"

    def _set(self, stamp: tuple[int, int] | None, body: dict[str, Any] | None, reason: str | None) -> None:
        self._stamp, self._body, self.reason = stamp, body, reason

    @staticmethod
    def _can_be_served(body: dict[str, Any]) -> bool:
        made = body.get("generated_at")
        return (made is None or (_whole(made) is not None and made >= 0)) and all(
            _servable(body["series"][horizon][lookback]["walk"]) for horizon in vd.HORIZONS for lookback in vd.LOOKBACK_DAYS)

    def current(self, prereg: str | None) -> dict[str, Any] | None:
        if prereg != self._prereg:  # accepted for another key: forgotten before anything is read
            self._prereg = prereg
            self._set(None, None, "no_record")
        if prereg is None:
            return None
        try:
            st = self.path.stat()
        except (FileNotFoundError, NotADirectoryError):
            self._set(None, None, "no_record")
            return None
        except OSError:
            return self._body  # there, but not to be looked at just now
        stamp = (st.st_size, st.st_mtime_ns)
        if stamp != self._stamp:
            try:
                body = json.loads(self.path.read_text(encoding="utf-8"), parse_constant=_no_constant)
            except OSError:
                return self._body  # being replaced just now: the next check reads it
            except (ValueError, RecursionError):
                body, reason = None, "invalid_record"
            else:
                reason = vd.check_record(body, prereg=prereg)
                if reason is None and not self._can_be_served(body):
                    reason = "invalid_record"
            self._set(stamp, body if reason is None else None, reason)
        return self._body


class VolConeDailyService:
    """The cones, the daily file, the forward log and the record file for one feed: ``(source name, symbol)``.

    ``frame()`` is the live feed's M15 frame, ``now()`` its clock, ``feed_status()`` its state (``starting``, ``ok``,
    ``late``, ``down``, ``not_started``), ``live()`` whether the live feed runs (only then is anything written).
    ``candles`` is version 1's candle store; it belongs to version 1's service and is never closed here.
    The constructor opens nothing.

    Shutdown: set the stop event, join the thread of ``run``, then ``close`` this service, all of it before version 1's
    service is closed, because a check may still be reading that service's store. ``close`` waits for a check under way:
    when the thread did not end in time, close neither (it is a daemon thread; main.create_app).
    """

    def __init__(
        self,
        frame: Callable[[], pd.DataFrame | None],
        now: Callable[[], float],
        *,
        feed_status: Callable[[], str],
        feed: tuple[str, str],
        candles: Candles,
        file_path: str | Path,
        log_path: str | Path,
        record_path: str | Path,
        live: Callable[[], bool] = lambda: False,
        timer: Callable[[], float] = time.monotonic,
        prereg: Interlock = volcone_daily_prereg.state,
    ) -> None:
        self._frame = frame
        self._now = now
        self._feed_status = feed_status
        self._live = live
        self._timer = timer
        self._prereg_fn = prereg
        self._candles = candles
        self.feed = (str(feed[0]), str(feed[1]))
        self.reader = DailyFileReader(file_path, now)
        self.log = ForecastLog(log_path, self.feed, v1.BASE_TF)
        self.record_file = RecordFile(record_path)
        self._lock = threading.Lock()  # one refresh at a time
        self._state: dict[str, Any] | None = None  # what block() reads; replaced whole, never changed
        self._file: DailyFile | None = None
        self._facts: dict[str, Any] | None = None
        self._file_reason: str | None = None
        self._anchor: tuple[int, float] | None = None  # (close time, close) of the newest closed candle
        self._cone: dict[str, Any] | None = None
        self._cone_source: tuple[str, str] | None = None  # (key, the daily file's SHA-256) it was made from
        self._cone_anchor: tuple[int, float] | None = None
        self._written: tuple[str, int] | None = None  # (key, origin) of the last rows that went into the log
        self._looks: dict[int, int] = {}  # row id -> how often this run found its candles not verified
        self._summary: dict[str, Any] | None = None
        self._summary_failed = False
        self._summary_key: str | None = None
        self._summary_at = -math.inf
        self._failure: str | None = None
        self._errors: list[str] = []
        self._logged_at: dict[str, float] = {}  # step -> when its last failure was logged
        self._attempted = -math.inf
        self.running = False

    # --- the thread ------------------------------------------------------------------------------------------------

    def run(self, stop: threading.Event) -> None:
        """Refresh every CHECK_SECONDS until ``stop`` is set (started with the live feed)."""
        self.running = True
        try:
            while not stop.is_set():
                self.refresh()
                stop.wait(CHECK_SECONDS)
        finally:
            self.running = False

    def close(self) -> None:
        self.log.close()

    def refresh(self, wait: bool = False) -> None:
        """One check. Never raises: a failure is logged and kept in ``_failure``; the last good state stays.
        Skipped while another check runs, unless ``wait``."""
        self._refresh(wait=wait, write=True)

    def _refresh(self, *, wait: bool, write: bool, every: float = 0.0) -> None:
        """``every``: nothing is done when the last check began less than so many seconds ago."""
        if not self._lock.acquire(blocking=wait):
            return  # a check is under way: its answer will do
        try:
            if self._timer() - self._attempted < every:
                return
            self._attempted = self._timer()
            self._errors = []
            try:
                self._check(write)
            except Exception as error:  # noqa: BLE001 - this panel's failure must stay this panel's
                self._fail("refresh", error)
            self._failure = "; ".join(self._errors) or None
        finally:
            self._lock.release()

    def _report(self, step: str, error: BaseException) -> None:
        if self._timer() - self._logged_at.get(step, -math.inf) >= LOG_EVERY:  # one step never hides another's
            self._logged_at[step] = self._timer()
            log.error("volcone daily: %s failed", step, exc_info=(type(error), error, error.__traceback__))

    def _fail(self, step: str, error: BaseException) -> None:
        self._errors.append(f"{step}: {type(error).__name__}")
        self._report(step, error)

    def _step(self, name: str, function: Callable[..., Any], *args: Any) -> Any:
        try:
            return function(*args)
        except Exception as error:  # noqa: BLE001
            self._fail(name, error)
            return None

    def _interlock(self, now: int) -> tuple[str | None, str | None]:
        try:
            key, reason = self._prereg_fn(now=now)
        except Exception:  # noqa: BLE001 - an interlock that cannot be asked is closed
            return None, "prereg_changed"
        return (key, None) if key else (None, reason or "no_prereg")

    # --- one check ---------------------------------------------------------------------------------------------------

    def _check(self, write: bool) -> None:
        now = int(self._now())
        prereg = self._interlock(now)
        key = prereg[0]
        live = write and bool(self._step("live", self._live))
        feed = self._step("feed_status", self._feed_status)
        self._step("file", self._read_file)
        self._anchor = self._step("frame", self._newest_candle) or self._anchor  # none now: the last one turns stale
        self._step("cones", self._update_cone, key)
        changed = False
        if live and key is not None:
            if feed == "ok":
                changed |= bool(self._step("record", self._write_rows, key))
            changed |= bool(self._step("settle", self._settle, key, now))
        self._update_summary(key, changed, live, now)
        record = self._step("record_file", self.record_file.current, key)
        self._state = {
            "prereg": prereg,
            "file": self._file,
            "facts": self._facts,
            "file_reason": self._file_reason,
            "file_detail": self.reader.detail,
            "anchor": self._anchor,
            "cone": self._cone,
            "summary": self._summary,
            "summary_failed": self._summary_failed,
            "record": record,
            "record_reason": None if record is not None else self.record_file.reason,
        }

    def _read_file(self) -> None:
        found = self.reader.current()
        if found is not self._file:
            self._facts = None if found is None else found.facts()
            self._file = found
        reason = self.reader.reason
        if reason == "no_file" and self.reader.path.exists():
            reason = "unreadable"  # there since the start, but it could not be opened once
        self._file_reason = reason

    def _newest_candle(self) -> tuple[int, float] | None:
        frame = self._frame()
        if frame is None or not len(frame):
            return None
        rows = frame[frame["closed"].astype(bool)]
        if not len(rows):
            return None
        price = float(rows["close"].iloc[-1])
        if not (math.isfinite(price) and price > 0):
            raise ValueError("the newest closed candle has no price")
        return int(rows["time"].iloc[-1]) + v1.BASE_SECONDS, price

    def _update_cone(self, key: str | None) -> None:
        source = None if key is None or self._file is None else (key, self._file.sha256)
        if source is None or source != self._cone_source:
            self._cone, self._cone_source, self._cone_anchor = None, source, None
        if source is None or self._file is None or self._anchor is None or self._anchor == self._cone_anchor:
            return
        self._cone = vd.cones(self._file.daily, as_of=self._anchor[0], anchor=self._anchor[1])
        self._cone_anchor = self._anchor

    def _write_rows(self, key: str) -> bool:
        cone, source = self._cone, self._cone_source
        if cone is None or source is None or not cone["available"] or (key, cone["as_of"]) == self._written:
            return False
        as_of = cone["as_of"]
        rows = [
            {
                "model_version": vd.MODEL_VERSION, "prereg_sha256": key, "horizon": horizon, "lookback": lookback,
                "as_of": as_of, "end_time": int(part["end_time"]), "anchor": float(cone["anchor"]),
                "sessions": int(part["sessions"]), "samples": int(model["samples"]), "separate": int(model["separate"]),
                "first_date": int(model["first_date"]), "last_date": int(model["last_date"]), "data_sha256": source[1],
                **{name: float(model["end"][name]) for name in vd.PRICE_KEYS},
            }
            for horizon, part in cone["horizons"].items() if vd.is_origin(horizon, as_of)
            for lookback, model in part["models"].items() if model["available"]
        ]  # fmt: skip
        # The check's own time was read before the file and the cones: the 60 s and made_at take the clock read again
        # just before the write (as ledger.py and version 1 do), with its fractions of a second.
        moment = float(self._now())
        if not rows or not 0 <= moment - as_of <= vd.MAX_LATE:
            return False
        written = self.log.record([{**row, "made_at": int(moment)} for row in rows]) > 0
        self._written = (key, as_of)  # not after a failure: the next check tries again while the 60 s last
        return written

    def _settle(self, key: str, now: int) -> bool:
        """Settle the due rows of this key and model version. A row of another frozen text waits for its own rule."""
        due = self.log.due(now, (vd.MODEL_VERSION, key))
        changed = False
        for row in due:
            try:
                changed |= self._settle_row(row, now)
            except Exception as error:  # noqa: BLE001 - one bad row never stops the others
                self._fail("settle_row", error)
        waiting = {int(row["id"]) for row in due}
        self._looks = {row_id: looks for row_id, looks in self._looks.items() if row_id in waiting}
        return changed

    def _settle_row(self, row: Any, now: int) -> bool:
        row_id, as_of, end = int(row["id"]), int(row["as_of"]), int(row["end_time"])
        first = as_of - v1.BASE_SECONDS  # the anchor candle
        found = self._candles.run(first, since=first, before=end)
        if found is not None and int(found[2]) >= end:
            verdict = vd.settle(v1.prepare(found[0], until=end), as_of=as_of, end=end, verified_until=int(found[2]),
                                edges={name: float(row[name]) for name in vd.EDGE_KEYS})
            if verdict["status"] == "scored":
                return self.log.settle(row_id, verdict, now)
            return self.log.give_up(row_id, verdict["reason"], now)
        # Not verified yet. A look counts only when the store could be read, and a stopped or sleeping PC looks at
        # nothing: after a long stop version 1's fill closes the gap long before the looks are used up.
        looks = self._looks[row_id] = self._looks.get(row_id, 0) + 1
        return vd.not_verified(end, now, looks) and self.log.give_up(row_id, "not_verified", now, looks=looks)

    def _update_summary(self, key: str | None, changed: bool, live: bool, now: int) -> None:
        if key is None or key != self._summary_key:
            self._summary, self._summary_failed, self._summary_key, self._summary_at = None, False, key, -math.inf
        if key is None:
            return
        if not (changed or self._summary_failed or self._timer() - self._summary_at >= SUMMARY_EVERY):
            return
        self._summary_at = self._timer()
        if live:
            self._step("freeze", self.log.freeze, vd.MODEL_VERSION, key, now)
        try:
            self._summary = self.log.summary(vd.MODEL_VERSION, key)
            self._summary_failed = False
        except Exception as error:  # noqa: BLE001 - locked, damaged, or not this log's file
            self._summary_failed = True
            self._fail("summary", error)

    # --- the answer ----------------------------------------------------------------------------------------------------

    def block(self) -> dict[str, Any]:
        """The answer of GET /api/vol-cone-daily, both horizons in one. Never raises. Every field is always there.

        Times are UTC seconds, dates "YYYY-MM-DD", hashes SHA-256 in hex. ``|``: one of; ``?``: null when not known::

            feed         {source, symbol, timeframe: "M15"}
            model_version 2 · model "volcone-daily" · calendar (the name of the market calendar)
            status       ready | stale | market_closed | warming_up | unavailable    a band comes with the first two only
            reason       null, or why it is stale or unavailable (below)
            data         the daily file: {source, symbol, timeframe: "D1", reason?, detail?, sha256?, rows?, used_rows?,
                         sunday_rows?, first_date?, last_date?, first_year?, age_days?, old?}
            as_of?, anchor?   the band's start and its price on the feed; null without a band
            opens_at?    when the market opens again; with market_closed only
            record_file  the registered walk's file: {available, reason?, generated_at?, data_sha256?, data_last_date?}
            prereg       {file, sha256? (the key), reason?}
            horizons     "1d", "5d": {sessions, end_time? (null without a band), next_origin?,
                         gate {min_scored, min_weeks}, models}
            models       "all", "10y": {available, reason?, first_date?, last_date?, samples, separate, points, end?, record}
            points       [] or one per trading day from the start on: {step, time, p025, p16, p50, p84, p975}; ``end``: the
                         five prices of the last one
            record       {walk, transfer, forward}, each {available: false, reason?} or {available: true, reason: null,
                         block ("year" for walk, else "week"), blocks, rows, n, inside68, inside95, pending, unscorable,
                         n_path, stayed68, stayed95, since?, last?, by_year {year: {n, inside68, inside95}},
                         interval68?, interval95? ([low, high], shares), verdict68?, verdict95? (ok | narrow | wide)}
            forward      also {gate_met, evaluation?, other_versions, other_prereg}. Its own intervals and verdicts are
                         always null (counts only); ``evaluation``, once the gate is met: {evaluated_at, last_as_of, n,
                         weeks, inside68, inside95, pending, unscorable, interval68, interval95, verdict68, verdict95,
                         by_year}. ``transfer`` never has a verdict.

        Reasons:

        - ``reason``, the first that applies: no_prereg, prereg_changed, code_changed, frozen_later (the interlock); no_file,
          invalid_file (``data.reason`` says more; null there: accepted, but too short for any band); feed_down, no_candles
          (never a candle yet); file_expired. With stale: feed_late, feed_down, feed_not_running, old_candle; the first
          three also with unavailable, while the market has opened and its first candle is missing. failed: an error in
          this service, in the server's log.
        - ``data.reason``: no_file, unreadable (it is there but could never be opened) or a code of
          ``volcone_daily_file.parse``; ``data.detail`` then names the line, never a price.
        - ``prereg.reason``: the interlock's four, or null.
        - ``record_file.reason`` and walk: the interlock's four, no_record, invalid_record, other_model, other_file,
          other_prereg. transfer: the same, or not_measured, other_feed. forward: the interlock's four or log_unavailable.
        - a model without a band: with a band beside it history_too_short, too_few_separate or too_few_samples; else the
          answer's ``reason``, or its status when that is null.

        Before the first check has ended the status is warming_up, and only the models have a reason (that status)."""
        try:
            return self._block()
        except Exception as error:  # noqa: BLE001 - an answer without a band, never an error page
            self._report("block", error)
            return self._answer(None, None, None, ("unavailable", "failed"))

    def _block(self) -> dict[str, Any]:
        if not self.running:  # with the thread running a request never checks; without it, at most every 5 s
            self._refresh(wait=self._state is None, write=False, every=CHECK_SECONDS)
        state = self._state
        now = int(self._now())
        try:
            feed = str(self._feed_status())
        except Exception:  # noqa: BLE001
            feed = "down"
        if state is not None and state["prereg"][0] is not None:
            prereg = self._interlock(now)  # a few file times: a lost key takes the band away at once
            if prereg[0] != state["prereg"][0]:
                state = {**state, "prereg": prereg, "cone": None, "summary": None, "record": None, "record_reason": None}
        age = None if state is None else self._age(state["file"], now)
        return self._answer(state, now, age, self._status(state, now, feed, age))

    @staticmethod
    def _age(file: DailyFile | None, now: int) -> int | None:
        """Days from the last row a cone of this moment uses to today (core.volcone_daily's file_age_days)."""
        last = -1 if file is None else vd.last_usable(file.daily, now)
        return None if file is None or last < 0 else now // vd.DAY - int(file.daily.day[last])

    @staticmethod
    def _all_closed(start: int, stop: int) -> bool:
        if stop - start > CLOSED_SCAN_MAX:
            return False
        return all(sessions.calendar_closed(u) for u in range(start, stop, v1.BASE_SECONDS))

    def _status(self, state: dict[str, Any] | None, now: int, feed: str, age: int | None) -> tuple[str, str | None]:
        """(status, reason), the first that applies (``block`` lists them). A band is served with ready and stale only."""
        broken = self._failure is not None
        if state is None:
            return ("unavailable", "failed") if broken else ("warming_up", None)  # the first check has not ended
        key, why = state["prereg"]
        if key is None:
            return "unavailable", why
        if state["file"] is None:
            reason = state["file_reason"]
            return "unavailable", "failed" if reason is None else "no_file" if reason == "no_file" else "invalid_file"
        if state["anchor"] is None:
            if feed == "starting":
                return "warming_up", None
            return "unavailable", "failed" if broken else "feed_down" if feed == "down" else "no_candles"
        as_of, cone = state["anchor"][0], state["cone"]
        from_closed = not vd.market_open(as_of)  # the newest candle closed on a weekend or holiday: no anchor
        if not vd.market_open(now) or (from_closed and sessions.calendar_closed(now)):
            return "market_closed", None
        if age is None or age > vd.FILE_MAX_AGE_DAYS:
            return "unavailable", "file_expired"
        if from_closed:  # the market has opened; its first candle has not closed yet
            if feed in ("ok", "starting"):
                return "warming_up", None
            return "unavailable", STALE_REASONS.get(feed, "feed_down")
        if cone is None or not (cone["available"] or cone["as_of"] == as_of):
            return ("unavailable", "failed") if broken else ("warming_up", None)
        if not cone["available"]:
            return "unavailable", "file_expired" if cone["reason"] == "file_expired" else "invalid_file"
        if feed != "ok":
            return "stale", STALE_REASONS.get(feed, "feed_down")
        made = cone["as_of"]  # older than the newest candle when the cones could not be worked out since
        if now - made < v1.BASE_SECONDS + FRESH_GRACE or self._all_closed(made, now):
            return "ready", None
        return "stale", "old_candle"

    @staticmethod
    def _part(part: dict[str, Any]) -> dict[str, Any]:
        """One part of the record as it is served: named counts and intervals only, whatever else the file holds."""
        if not part.get("available"):
            return {"available": False, "reason": part.get("reason")}
        return {
            "available": True, "reason": None, "block": part["block"],
            **{name: _whole(part.get(name)) for name in COUNTS},
            "by_year": {year: {name: counts[name] for name in YEAR_COUNTS} for year, counts in part["by_year"].items()},
            **{name + band: part.get(name + band) for name in ("interval", "verdict") for band in vd.BANDS},
        }  # fmt: skip

    def _records(self, state: dict[str, Any] | None, horizon: str, lookback: str) -> dict[str, Any]:
        """The three records of one series. Without a key none, with the interlock's reason."""
        key, why = (None, None) if state is None else state["prereg"]
        if state is None or key is None:
            return {name: {"available": False, "reason": why} for name in ("walk", "transfer", "forward")}
        body = state["record"]
        if body is None:
            missing = {"available": False, "reason": state["record_reason"] or "no_record"}
            walk, transfer = missing, dict(missing)
        else:
            walk = self._part({**body["series"][horizon][lookback]["walk"], "available": True})
            transfer = vd.transfer_of(body, horizon, lookback, feed=self.feed)
            if transfer["available"] and not _servable(transfer):  # it never costs the walk anything
                transfer = {"available": False, "reason": "invalid_record"}
            transfer = self._part(transfer)
        if state["summary_failed"] or state["summary"] is None:
            forward = {"available": False, "reason": "log_unavailable"}
        else:
            forward = {**state["summary"][horizon][lookback], "available": True, "reason": None}
        return {"walk": walk, "transfer": transfer, "forward": forward}

    def _horizon(self, state: dict[str, Any] | None, cone: dict[str, Any] | None, horizon: str, now: int | None,
                 without: str) -> dict[str, Any]:
        """``without``: why there is no band, when ``cone`` is None."""
        part = None if cone is None else cone["horizons"][horizon]
        models = {}
        for lookback in vd.LOOKBACK_DAYS:
            model = {"available": False, "reason": without} if part is None else part["models"][lookback]
            first, last = model.get("first_date"), model.get("last_date")
            models[lookback] = {
                "available": model["available"], "reason": model["reason"],
                "first_date": None if first is None else iso(first), "last_date": None if last is None else iso(last),
                "samples": model.get("samples", 0), "separate": model.get("separate", 0),
                "points": model.get("points", []), "end": model.get("end"),
                "record": self._records(state, horizon, lookback),
            }  # fmt: skip
        return {
            "sessions": vd.HORIZONS[horizon],
            "end_time": None if part is None else part["end_time"],
            "next_origin": None if now is None else vd.next_origin(horizon, now),
            "gate": {"min_scored": vd.GATE[horizon][0], "min_weeks": vd.GATE[horizon][1]},
            "models": models,
        }

    def _answer(self, state: dict[str, Any] | None, now: int | None, age: int | None,
                verdict: tuple[str, str | None]) -> dict[str, Any]:
        status, reason = verdict
        served = state if state is not None and status in ("ready", "stale") else None
        cone = None if served is None else served["cone"]
        key, why = (None, None) if state is None else state["prereg"]
        body = None if state is None or key is None else state["record"]
        data = {} if body is None else body["data"]
        file = None if state is None else state["file"]
        facts = (None if state is None else state["facts"]) or {}
        return {
            "feed": {"source": self.feed[0], "symbol": self.feed[1], "timeframe": v1.BASE_TF},
            "model_version": vd.MODEL_VERSION,
            "model": vd.MODEL_NAME,
            "calendar": sessions.CALENDAR_LABEL,
            "status": status,
            "reason": reason,
            "data": {
                **vd.DATA_LABEL,
                "reason": None if state is None or file is not None else state["file_reason"],
                "detail": None if state is None or file is not None else state["file_detail"] or None,
                **{name: facts.get(name) for name in FACTS},
                "age_days": age,
                "old": None if file is None else age is None or age > vd.FILE_OLD_DAYS,
            },
            "as_of": None if cone is None else cone["as_of"],
            "anchor": None if cone is None else cone["anchor"],
            "opens_at": sessions.next_calendar_open(now) if now is not None and status == "market_closed" else None,
            "record_file": {
                "available": body is not None,
                "reason": None if body is not None or state is None else why or state["record_reason"] or "no_record",
                "generated_at": _whole(None if body is None else body.get("generated_at")),
                "data_sha256": _text(data.get("sha256")),
                "data_last_date": _text(data.get("last_date")),
            },
            "prereg": {"file": volcone_daily_prereg.FILE, "sha256": key, "reason": why},
            "horizons": {h: self._horizon(state, cone, h, now, reason or status) for h in vd.HORIZONS},
        }
