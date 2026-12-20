"""GET /api/vol-cone: «Хэлбэлзлийн хүрээ», the volatility cone with its measured records, on its own thread.

``VolConeService.refresh`` (every CHECK_SECONDS on the thread started with the live feed; without the thread at most
that often from a request) does, in order:

1. reads the clock, the feed's status and its M15 frame (shared, never changed here);
2. only while the live feed runs: stores the frame's closed candles (``volcone_store.CandleStore``);
3. only while the live feed runs: at most one history call for the store's fill (due forward rows first);
4. works out the cones of the three horizons when the newest closed candle changed, or older candles arrived (at
   most every REFILL_RECOMPUTE seconds), from the stored verified run holding the newest candle; when the feed does
   not run, from the frame's closed candles alone (the store file is not opened);
5. only while the live feed runs, with the feed ``ok`` and a frozen pre-registration whose files still match their
   hashes: writes one forward row per available lookback at a fixed origin, at most core.volcone.MAX_LATE seconds
   after it (``volcone_log.ForecastLog``);
6. only while the live feed runs: settles the due rows from the store's verified candles, or gives them up
   (``no_history_call``, ``source_silent``) under the rules below;
7. freezes the evaluations whose gate is met, reads the log's summary and the back-test record file (read, never
   created, also when the feed does not run).

A failure is logged (at most every 300 s) and stays in the service: the last good state is kept. ``block`` answers
from memory. A view only: nothing here reaches the signal rule, the journal or the notifier.
"""

from __future__ import annotations

import json
import logging
import math
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from backend.app.core import sessions
from backend.app.core import volcone as vc
from backend.app.datasource.base import DataSource, DataSourceError
from backend.app.volcone_log import PREREG_FILE, ForecastLog, prereg_sha256
from backend.app.volcone_store import FAIL_WAIT, MAX_CALLS_PER_DAY, REFUSED, REFUSED_WAIT, WAIT_MAX, CandleStore

log = logging.getLogger("tradepilot.volcone")

CHECK_SECONDS = 5.0
FRESH_GRACE = 180  # seconds after the next quarter hour before a cone is "stale"
REFILL_RECOMPUTE = 60.0  # while older candles arrive, cones are recomputed at most this often
GIVE_UP_SECONDS = 7 * 86400
FILL_TRIES_MIN = 3
HORIZONS = tuple(vc.HORIZONS)
LOG_EVERY = 300.0
SUMMARY_EVERY = 300.0
STALE_REASONS = {"late": "feed_late", "down": "feed_down", "not_started": "feed_not_running",
                 "starting": "feed_not_running"}
CLOSED_SCAN_MAX = 8 * 86400  # longer than any calendar closure: beyond it a cone is simply old


def _no_candles_model(lookback: str) -> dict[str, Any]:
    days = vc.LOOKBACK_DAYS[lookback]
    return {
        "lookback": lookback, "lookback_days": None if days is None else float(days), "state": None,
        "available": False, "reason": "no_candles", "window_start": None, "origins": 0, "samples": 0,
        "independent": None, "tail_weak": None, "missing_open_share": None, "points": [], "end": None,
    }  # fmt: skip


class RecordFile:
    """data/volcone_record.json (backend/scripts/evaluate_volcone.py), re-read when its size or mtime changes.

    ``current()`` is the body when ``core.volcone.check_record`` accepts it for this feed and model, else None with
    ``reason``: no_record, invalid_record, other_feed or other_model. Never created here.
    """

    def __init__(self, path: str | Path, feed: tuple[str, str]) -> None:
        self.path = Path(path)
        self._feed = (str(feed[0]), str(feed[1]))
        self._lock = threading.Lock()
        self._key: tuple[int, int] | None = None
        self._body: dict[str, Any] | None = None
        self.reason: str | None = "no_record"

    def current(self) -> dict[str, Any] | None:
        with self._lock:
            try:
                st = self.path.stat()
            except OSError:
                self._key, self._body, self.reason = None, None, "no_record"
                return None
            key = (st.st_size, st.st_mtime_ns)
            if key != self._key:
                try:
                    body = json.loads(self.path.read_text(encoding="utf-8"))
                except OSError:
                    return self._body  # unreadable just now (being replaced): try again next time
                except ValueError:
                    body, reason = None, "invalid_record"
                else:
                    reason = vc.check_record(body, feed=self._feed, calendar=sessions.CALENDAR_LABEL)
                self._key = key
                self._body = body if reason is None else None
                self.reason = reason
            return self._body


class VolConeService:
    """The cones, the candle store, the forward log and the record file of one feed: ``(source.name, source.symbol)``.

    ``frame()`` is the live feed's M15 frame, ``now()`` its clock, ``feed_status()`` its state (``starting``, ``ok``,
    ``late``, ``down``, ``not_started``), ``live()`` whether the live feed runs (only then is anything written).
    The constructor opens nothing.
    """

    def __init__(
        self,
        frame: Callable[[], pd.DataFrame | None],
        now: Callable[[], float],
        *,
        feed_status: Callable[[], str],
        source: DataSource,
        store_path: str | Path,
        log_path: str | Path,
        record_path: str | Path,
        live: Callable[[], bool] = lambda: False,
        closed: Callable[[float], bool] = sessions.calendar_closed,
        timer: Callable[[], float] = time.monotonic,
        prereg: Callable[[], tuple[str | None, str | None]] = prereg_sha256,
    ) -> None:
        self._frame = frame
        self._now = now
        self._feed_status = feed_status
        self._source = source
        self._live = live
        self._closed = closed
        self._timer = timer
        self._prereg_fn = prereg
        self.feed = (str(source.name), str(source.symbol))
        self.store = CandleStore(store_path, self.feed, vc.BASE_TF, closed=closed)
        self.log = ForecastLog(log_path, self.feed, vc.BASE_TF)
        self.record_file = RecordFile(record_path, self.feed)
        self._lock = threading.Lock()  # one refresh at a time
        self._state: dict[str, Any] | None = None  # what block() reads
        self._cones: dict[str, dict[str, Any]] = {}
        self._cone_key: tuple[int, bool] | None = None
        self._cone_at = -math.inf
        self._grew = False  # older candles arrived since the cones were worked out
        self._summary: dict[str, Any] | None = None
        self._summary_failed = False
        self._summary_key: str | None = None
        self._summary_at = -math.inf
        self._prereg: tuple[str | None, str | None] = (None, "no_prereg")
        self._fill: dict[str, Any] = {"state": "idle", "supported": True, "calls_today": 0,
                                      "cap_per_day": MAX_CALLS_PER_DAY, "exhausted": False, "wait_until": None}
        self._unsupported = False  # the source has no history call (for the life of the process)
        self._written: set[tuple[str, int]] = set()
        self._failure: str | None = None
        self._errors: list[str] = []
        self._logged_at = -math.inf
        self._attempted = -math.inf
        self.running = False

    # --- the thread --------------------------------------------------------------------------------------------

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
        self.store.close()
        self.log.close()

    def refresh(self, *, wait: bool = False) -> None:
        """One check. Never raises: a failure is logged and kept in ``_failure``; the last good state stays.
        Skipped while another check runs, unless ``wait`` (the first answer waits for the first check)."""
        if not self._lock.acquire(blocking=wait):
            return  # a check is under way: its answer will do
        try:
            self._attempted = self._timer()
            self._errors = []
            try:
                self._check()
            except Exception as error:  # noqa: BLE001 - this panel's failure must stay this panel's
                self._fail("refresh", error)
            self._failure = "; ".join(self._errors) or None
        finally:
            self._lock.release()

    def _fail(self, step: str, error: BaseException) -> None:
        self._errors.append(f"{step}: {type(error).__name__}")
        if self._timer() - self._logged_at >= LOG_EVERY:
            self._logged_at = self._timer()
            log.error("volcone: %s failed", step, exc_info=(type(error), error, error.__traceback__))

    def _step(self, name: str, function: Callable[..., Any], *args: Any) -> Any:
        try:
            return function(*args)
        except Exception as error:  # noqa: BLE001
            self._fail(name, error)
            return None

    # --- one check -----------------------------------------------------------------------------------------------

    def _check(self) -> None:
        now = int(self._now())
        status = str(self._feed_status())
        frame = self._frame()
        live = bool(self._live())
        self._prereg = self._prereg_fn()
        changed = False
        due: list[Any] = []
        if live:
            self._step("store", self.store.add_live, frame, now)
            due = self._step("due", self.log.due, now) or []
            self._step("fill", self._fill_once, now, due)
        self._step("cones", self._update_cones, live, frame)
        if live and status == "ok" and self._prereg[0] is not None:
            changed |= bool(self._step("record", self._write_rows, self._prereg[0]))
        if live and due:
            changed |= bool(self._step("settle", self._settle, now, due))
        if live and self._prereg[0] is not None:
            changed |= bool(self._step("freeze", self.log.freeze, vc.MODEL_VERSION, self._prereg[0], now))
        self._update_summary(changed)
        record = self._step("record_file", self.record_file.current)
        if live:
            fill = self._step("fill_status", self.store.status, now)
            if fill is not None:
                self._fill = fill
        if self._unsupported:
            self._fill = {**self._fill, "state": "unsupported", "supported": False}
        self._state = {
            "checked_at": now,
            "cones": dict(self._cones),
            "summary": self._summary,
            "summary_failed": self._summary_failed,
            "record": record,
            "record_reason": None if record is not None else self.record_file.reason,
            "prereg": self._prereg,
            "fill": dict(self._fill),
        }

    def _closed_frame(self, frame: pd.DataFrame | None) -> pd.DataFrame | None:
        if frame is None or not len(frame):
            return None
        rows = frame[frame["closed"].astype(bool)]
        return rows if len(rows) else None

    def _update_cones(self, live: bool, frame: pd.DataFrame | None) -> None:
        closed_rows = self._closed_frame(frame)
        newest = self.store.newest() if live else None
        if newest is None and closed_rows is not None:
            newest = int(closed_rows["time"].iloc[-1])
        if newest is None:
            return  # nothing yet: an earlier cone (if any) stays and turns stale
        key = (int(newest), live)
        if key == self._cone_key and not (self._grew and self._timer() - self._cone_at >= REFILL_RECOMPUTE):
            return
        use = closed_rows
        if live:
            found = self.store.run(int(newest))
            if found is not None:
                use = found[0]
        if use is None or not len(use):
            return
        series = vc.prepare(use, closed=self._closed)
        as_of = int(series.time[-1]) + vc.BASE_SECONDS
        self._cones = {h: vc.cones(series, as_of=as_of, horizon=h, closed=self._closed) for h in HORIZONS}
        self._cone_key, self._cone_at, self._grew = key, self._timer(), False

    def _fill_once(self, now: int, due: list[Any]) -> None:
        """At most one history call: due rows' unverified candles first, then the store's own gaps and older days."""
        if self._unsupported:
            return
        asked = self.store.next_fill(now, [(int(r["as_of"]) - vc.BASE_SECONDS, int(r["end_time"])) for r in due])
        if asked is None:
            return
        try:
            answer = self._source.fetch_history(vc.BASE_TF, int(asked[0]), int(asked[1]) - vc.BASE_SECONDS)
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
            self._note_tries(now, asked, due)
            return
        except Exception as error:  # noqa: BLE001 - a bad answer counts as a failed call, never a tight loop
            self.store.note_call(now, asked, None, "failed", wait_until=now + int(FAIL_WAIT))
            self._note_tries(now, asked, due)
            self._fail("history", error)
            return
        self.store.note_call(now, asked, stored, None)
        self._grew = True

    def _note_tries(self, now: int, asked: tuple[int, int], due: list[Any]) -> None:
        for row in due:
            if int(row["as_of"]) - vc.BASE_SECONDS < asked[1] and int(row["end_time"]) > asked[0]:
                self.log.note_try(int(row["id"]), now)

    def _write_rows(self, prereg: str) -> bool:
        # The check's own `now` was read before the history call and the cones, which can take seconds: the window
        # test and made_at use the clock read again just before each write (as ledger.py does).
        written = False
        stamp = int(self._now())
        for horizon, out in self._cones.items():
            if not out.get("available"):
                continue
            as_of = int(out["as_of"])
            stamp = int(self._now())
            if not vc.is_origin(horizon, as_of) or not 0 <= stamp - as_of <= vc.MAX_LATE:
                continue
            if (horizon, as_of) in self._written:
                continue
            rows = []
            for lookback, model in out["models"].items():
                if not model["available"]:
                    continue
                rows.append({
                    "model_version": vc.MODEL_VERSION, "prereg_sha256": prereg, "horizon": horizon,
                    "lookback": lookback, "origin_state": out["state"], "as_of": as_of, "end_time": int(out["end_time"]),
                    "made_at": stamp, "anchor": float(out["anchor"]), "samples": int(model["samples"]),
                    "independent": int(model["independent"]), "window_start": int(model["window_start"]),
                    **{key: float(model["end"][key]) for key in vc.PRICE_KEYS},
                    "touches_closed": bool(out["touches_closed"]),
                })  # fmt: skip
            if rows:
                written |= self.log.record(rows) > 0
            self._written.add((horizon, as_of))
        self._written = {item for item in self._written if item[1] > stamp - 8 * 86400}
        return written

    def _settle(self, now: int, due: list[Any]) -> bool:
        changed = False
        closed_rows = self._closed_frame(self._frame())
        oldest = None if closed_rows is None else int(closed_rows["time"].iloc[0])
        for row in due:
            try:
                changed |= self._settle_row(now, row, oldest)
            except Exception as error:  # noqa: BLE001 - one bad row never stops the others
                self._fail("settle_row", error)
        return changed

    def _settle_row(self, now: int, row: Any, oldest_live: int | None) -> bool:
        as_of, end = int(row["as_of"]), int(row["end_time"])
        found = self.store.run(as_of - vc.BASE_SECONDS, since=as_of - vc.BASE_SECONDS, before=end)
        first_unverified = as_of - vc.BASE_SECONDS
        if found is not None:
            part, _, stop = found
            series = vc.prepare(part, closed=self._closed, until=end)
            edges = {key: float(row[key]) for key in vc.EDGE_KEYS}
            verdict = vc.settle(series, as_of=as_of, horizon=row["horizon"], edges=edges, verified_until=stop)
            if verdict["status"] == "scored":
                return self.log.settle(int(row["id"]), verdict, now)
            if verdict["status"] == "unscorable":
                return self.log.give_up(int(row["id"]), verdict["reason"], now)
            first_unverified = stop
        # waiting: the fill serves it; give up only when it can never come
        if self._unsupported and oldest_live is not None and oldest_live > first_unverified:
            return self.log.give_up(int(row["id"]), "no_history_call", now)
        first_try = row["first_try_at"]
        if int(row["fill_tries"]) >= FILL_TRIES_MIN and first_try is not None and now >= int(first_try) + GIVE_UP_SECONDS:
            return self.log.give_up(int(row["id"]), "source_silent", now)
        return False

    def _update_summary(self, changed: bool) -> None:
        prereg = self._prereg[0]
        if prereg is None:
            self._summary, self._summary_failed, self._summary_key = None, False, None
            return
        due = changed or prereg != self._summary_key or self._summary is None or (
            self._timer() - self._summary_at >= SUMMARY_EVERY)
        if not due:
            return
        self._summary_key, self._summary_at = prereg, self._timer()
        try:
            self._summary = self.log.summary(vc.MODEL_VERSION, prereg)
            self._summary_failed = False
        except (sqlite3.Error, RuntimeError) as error:
            self._summary_failed = True
            self._fail("summary", error)

    # --- the answer ----------------------------------------------------------------------------------------------

    def block(self, horizon: str) -> dict[str, Any]:
        """The answer of GET /api/vol-cone for one horizon. ValueError for an unknown horizon."""
        if horizon not in vc.HORIZONS:
            raise ValueError(f"horizon must be one of {', '.join(HORIZONS)}")
        if not self.running:  # with the thread running a request never checks (a check may call the source)
            if self._state is None:
                self.refresh(wait=True)
            elif self._timer() - self._attempted >= CHECK_SECONDS:
                self.refresh()
        state = self._state or {
            "checked_at": None, "cones": {}, "summary": None, "summary_failed": False, "record": None,
            "record_reason": self.record_file.reason, "prereg": self._prereg, "fill": dict(self._fill),
        }  # fmt: skip
        try:
            feed = str(self._feed_status())
        except Exception:  # noqa: BLE001
            feed = "down"
        return self._answer(state, horizon, int(self._now()), feed)

    def _all_closed(self, start: int, stop: int) -> bool:
        if stop - start > CLOSED_SCAN_MAX:
            return False
        return all(self._closed(u) for u in range(start, stop, vc.BASE_SECONDS))

    def _status(self, cone: dict[str, Any] | None, now: int, feed: str) -> tuple[str, str | None]:
        if cone is not None and cone.get("available"):
            as_of = int(cone["as_of"])
            fresh = now - as_of < vc.BASE_SECONDS + FRESH_GRACE or self._all_closed(as_of, now)
            if feed == "ok":
                return ("ready", None) if fresh else ("stale", "old_candle")
            return "stale", STALE_REASONS.get(feed, "feed_down")
        if feed == "starting":
            return "warming_up", None
        if self._failure is not None:
            return "unavailable", "failed"
        return "unavailable", "feed_down" if feed == "down" else "no_candles"

    def _backtest(self, state: dict[str, Any], horizon: str, lookback: str, side: str) -> dict[str, Any]:
        body = state["record"]
        if body is None:
            return {"available": False, "reason": state["record_reason"] or "no_record"}
        item = body["series"][horizon][lookback][side]
        if not item["available"]:
            return {"available": False, "reason": item.get("reason") or "not_measured"}
        return {**item, "available": True, "reason": None}

    @staticmethod
    def _forward(state: dict[str, Any], horizon: str, lookback: str, side: str) -> dict[str, Any]:
        prereg, reason = state["prereg"]
        if prereg is None:
            return {"available": False, "reason": reason or "no_prereg"}
        if state["summary_failed"] or state["summary"] is None:
            return {"available": False, "reason": "log_unavailable"}
        return {**state["summary"][horizon][lookback][side], "available": True, "reason": None}

    def _answer(self, state: dict[str, Any], horizon: str, now: int, feed: str) -> dict[str, Any]:
        step, steps = vc.HORIZONS[horizon]
        cone = state["cones"].get(horizon)
        status, reason = self._status(cone, now, feed)
        has_cone = cone is not None and bool(cone.get("available"))
        models = {}
        for lookback in vc.LOOKBACK_DAYS:
            model = dict(cone["models"][lookback]) if has_cone else _no_candles_model(lookback)
            model["record"] = {
                side: {"backtest": self._backtest(state, horizon, lookback, side),
                       "forward": self._forward(state, horizon, lookback, side)}
                for side in vc.STATES
            }
            models[lookback] = model
        history = dict(cone["history"]) if has_cone and cone.get("history") else {
            "first_time": None, "last_time": None, "candles": 0, "span_days": None, "missing_open": None}
        history["fill"] = dict(state["fill"])
        body = state["record"]
        record_file = {
            "available": body is not None,
            "reason": None if body is not None else (state["record_reason"] or "no_record"),
            "generated_at": None if body is None else body.get("generated_at"),
            "data_last_time": None if body is None else body.get("data", {}).get("last_time"),
            "explored": None if body is None else {k: body.get("explored", {}).get(k) for k in ("from", "to")},
        }
        prereg, prereg_reason = state["prereg"]
        return {
            "feed": {"source": self.feed[0], "symbol": self.feed[1], "timeframe": vc.BASE_TF},
            "model_version": vc.MODEL_VERSION,
            "status": status,
            "reason": reason,
            "horizon": horizon,
            "horizon_seconds": step * steps,
            "step_seconds": step,
            "steps": steps,
            "as_of": int(cone["as_of"]) if has_cone else None,
            "anchor": float(cone["anchor"]) if has_cone else None,
            "end_time": int(cone["end_time"]) if has_cone else None,
            "state": cone["state"] if has_cone else None,
            "touches_closed": bool(cone["touches_closed"]) if has_cone else None,
            "calendar": sessions.CALENDAR_LABEL,
            "history": history,
            "record_file": record_file,
            "prereg": {"file": PREREG_FILE, "sha256": prereg, "reason": prereg_reason},
            "gate": {"min_scored": vc.GATE_MIN_SCORED, "min_weeks": vc.GATE_MIN_WEEKS},
            "next_origin": vc.next_origin(horizon, now),
            "models": models,
        }
