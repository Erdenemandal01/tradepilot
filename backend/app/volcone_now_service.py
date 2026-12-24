"""GET /api/vol-cone-now: «Одоогийн хэлбэлзэл», the cone's model version 3 with its records, on its own thread.

``VolConeNowService`` is version 2's service (volcone_daily_service.py: the thread, its lock, the failures, the daily
file, the anchor and the settlement hold here word for word) with this model's own band, rows and answer. A check does,
in order:

1. asks the interlock (``volcone_now_prereg.state``) for the key;
2. reads the daily file (an own reader), the newest closed candle and the closes since T0, and the registered walk's
   record;
3. only with a key and an accepted record: the feed's size at T0 from version 1's candle store (read only), once per T0.
   A refused size is asked for again only while T0 is not verified or when the verified range has grown to the past;
4. only when that record passed: the percentiles that hold for T0 (once per key, T0 and file) and the band from the
   newest close;
5. while the live feed runs: writes the forward row of an origin at most 60 s after it (the record passed, the feed is
   ``ok``), settles the due rows and freezes the evaluation whose gate is met. The rows go on after the band is gone;
6. asks the stored rows of every feed whether the stop rule or a gate has taken the band off, on every check.

Without a key or without an accepted record nothing of this model is worked out, served or written. ``block`` looks at
the key, the record and the daily file again before it serves what the last check left. No rule is made here: every one
is in core/volcone_now.py. A view only: nothing here reaches the signal rule, the journal or the notifier.
"""

from __future__ import annotations

import json
import logging
import math
import threading
from contextlib import closing
from pathlib import Path
from typing import Any

from backend.app import volcone_now_prereg
from backend.app.core import sessions
from backend.app.core import volcone as v1
from backend.app.core import volcone_daily as vd
from backend.app.core import volcone_now as vn
from backend.app.volcone_daily_file import iso
from backend.app.volcone_daily_service import (
    CHECK_SECONDS,
    FACTS,
    LOG_EVERY,
    SUMMARY_EVERY,
    Interlock,
    VolConeDailyService,
    _no_constant,
    _servable,
    _text,
    _whole,
)

log = logging.getLogger("tradepilot.volcone_now")

PART = (*vn.HITS, *vn.PATHS, "since", "last")  # what of the walk and of its 2026 part is served, by name
_SERIES = "model_version = ? AND prereg_sha256 = ? AND horizon = ? AND lookback = ?"


class RecordFile:
    """data/volcone_now_record.json (backend/scripts/evaluate_volcone_now.py), checked again when its size, its time or
    the key changes. Without a key the file is not opened. The service's thread and the requests both ask it."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._prereg: str | None = None
        self._stamp: tuple[int, int] | None = None
        self._found: tuple[dict[str, Any] | None, str | None] = (None, "no_record")

    def current(self, prereg: str | None) -> tuple[dict[str, Any] | None, str | None]:
        """(the body that ``vn.check_record`` accepts for this key, None), else (None, its reason or ``no_record``)."""
        with self._lock:
            if prereg != self._prereg:  # accepted for another key: forgotten before anything is read
                self._prereg, self._stamp, self._found = prereg, None, (None, "no_record")
            if prereg is None:
                return None, None
            try:
                st = self.path.stat()
            except (FileNotFoundError, NotADirectoryError):
                self._stamp, self._found = None, (None, "no_record")
                return self._found
            except OSError:
                return self._found  # there, but not to be looked at just now
            stamp = (st.st_size, st.st_mtime_ns)
            if stamp != self._stamp:
                try:
                    body = json.loads(self.path.read_text(encoding="utf-8"), parse_constant=_no_constant)
                    reason = vn.check_record(body, prereg=prereg)
                except OSError:
                    return self._found  # being replaced just now: the next look reads it
                except (ValueError, RecursionError):
                    body, reason = None, "invalid_record"
                self._stamp, self._found = stamp, (body if reason is None else None, reason)
            return self._found


class VolConeNowService(VolConeDailyService):
    """The band, the daily file, the forward log and the record file for one feed. The arguments are version 2's; the
    constructor opens nothing.

    Shutdown: as version 2's service. It reads version 1's candle store too: that one is closed only when the threads of
    both have ended (main.create_app)."""

    def __init__(self, *args: Any, prereg: Interlock = volcone_now_prereg.state, **options: Any) -> None:
        super().__init__(*args, prereg=prereg, **options)
        self.record_file = RecordFile(self.record_file.path)
        self._closes: Any = ()  # the feed's closes after T0, up to the anchor's
        self._size: dict[str, Any] | None = None  # vn.feed_size of the anchor's T0
        self._size_start: int | None = None  # where the range began that ``_size`` came from; None: T0 not verified
        self._shape: dict[str, Any] | None = None  # vn.shape of the same T0
        self._shape_source: tuple[str, int, str] | None = None  # (key, T0, the daily file's SHA-256) it was made from
        self._broke: bool | None = None
        self._off: dict[str, Any] | None = None  # why the band is gone for good
        self._off_failed = False  # the log is there and could not be read: whether it is gone is not known

    def _report(self, step: str, error: BaseException) -> None:
        if self._timer() - self._logged_at.get(step, -math.inf) >= LOG_EVERY:
            self._logged_at[step] = self._timer()
            log.error("volcone now: %s failed", step, exc_info=(type(error), error, error.__traceback__))

    # --- one check ---------------------------------------------------------------------------------------------------

    def _check(self, write: bool) -> None:
        now = int(self._now())
        prereg = self._interlock(now)
        key = prereg[0]
        live = write and bool(self._step("live", self._live))
        feed = self._step("feed_status", self._feed_status)
        self._step("file", self._read_file)
        self._anchor = self._step("frame", self._newest_candle) or self._anchor  # none now: the last one turns stale
        record, reason = self._step("record_file", self.record_file.current, key) or (None, "invalid_record")
        passed = record is not None and record["verdict"]["passed"]
        self._step("size", self._update_size, record is not None)
        self._step("cone", self._update_cone, key if passed else None)
        used = None if record is None else key  # without an accepted record the log is left alone
        changed = False
        if live and used is not None:
            if passed and feed == "ok":
                changed |= bool(self._step("record", self._write_rows, used))
            changed |= bool(self._step("settle", self._settle, used, now))
        self._update_summary(used, changed, live, now)
        self._step("stop", self._update_off, used)  # last: what was settled or frozen just now counts at once
        self._state = {
            "prereg": prereg,
            "file": self._file,
            "facts": self._facts,
            "file_reason": self._file_reason,
            "file_detail": self.reader.detail,
            "anchor": self._anchor,
            "size": self._size,
            "cone": self._cone,
            "broke": self._broke,
            "off": self._off,
            "log_failed": self._off_failed or self._summary_failed,
            "summary": self._summary,
            "record": record,
            "record_reason": reason,
        }

    def _newest_candle(self) -> tuple[int, float] | None:
        """Version 2's look, and the closes after T0 with it: both of one moment, or neither."""
        found, frame = super()._newest_candle(), self._frame()
        if found is None or frame is None:
            return None
        rows = frame[frame["closed"].astype(bool)]
        ended = rows["time"] + v1.BASE_SECONDS
        self._closes = rows["close"][(ended > vn.size_time(found[0])) & (ended <= found[0])].to_numpy()
        return found

    def _update_size(self, accepted: bool) -> None:
        t0 = vn.size_time(self._anchor[0]) if accepted and self._anchor is not None else None
        if t0 is None or self._size is None or self._size["t0"] != t0:
            self._size, self._size_start = None, None  # another day's size never stands in, whatever happens below
        if t0 is None:
            return
        held, first = self._size, t0 - v1.BASE_SECONDS
        if held is not None and held["available"]:
            return
        look = self._candles.run(first, since=t0, before=t0)  # reads no candle: is T0 verified, and since when?
        if look is None:
            self._size, self._size_start = vn.no_size(t0, "not_verified"), None
        elif look[1] != self._size_start:
            candles, start, stop = self._candles.run(first, before=t0)
            self._size, self._size_start = vn.feed_size(candles, start, stop, t0), start

    def _update_cone(self, key: str | None) -> None:
        """The band from the anchor with the size and the percentiles of its T0. None of them, or a failure: no band."""
        self._cone = self._broke = None
        file, sized, anchor = self._file, self._size, self._anchor
        if key is None or file is None or sized is None or anchor is None:
            self._shape = self._shape_source = None
            return
        source = (key, sized["t0"], file.sha256)
        if self._shape is None or source != self._shape_source:
            self._shape = None
            self._shape, self._shape_source = vn.shape(file.daily, sized["t0"]), source
        cone = vn.cone(file.daily, as_of=anchor[0], anchor=anchor[1], shaped=self._shape, sized=sized)
        self._broke = vn.broke(self._closes, self._shape, sized) if cone["available"] else None
        self._cone = cone

    def _write_rows(self, key: str) -> bool:
        cone, file = self._cone, self._file
        if cone is None or file is None or not cone["available"] or not vd.is_origin(vn.HORIZON, cone["as_of"]):
            return False
        as_of = cone["as_of"]
        moment = float(self._now())  # read again just before the write, with its fractions of a second (as version 2)
        if (key, as_of) == self._written or not 0 <= moment - as_of <= vd.MAX_LATE:
            return False
        row = {
            "model_version": vn.MODEL_VERSION, "prereg_sha256": key, "horizon": vn.HORIZON, "lookback": vn.LOOKBACK,
            "as_of": as_of, "end_time": cone["end_time"], "made_at": int(moment), "anchor": cone["anchor"],
            "sessions": vd.HORIZONS[vn.HORIZON], "samples": cone["samples"], "separate": cone["samples"],
            "first_date": cone["first_date"], "last_date": cone["last_date"], "data_sha256": file.sha256, **cone["end"],
        }  # fmt: skip
        written = self.log.record([row]) > 0
        self._written = (key, as_of)  # not after a failure: the next check tries again while the 60 s last
        return written

    def _settle(self, key: str, now: int) -> bool:
        """Version 2's, for this model's rows."""
        due = self.log.due(now, (vn.MODEL_VERSION, key))
        changed = False
        for row in due:
            try:
                changed |= self._settle_row(row, now)
            except Exception as error:  # noqa: BLE001 - one bad row never stops the others
                self._fail("settle_row", error)
        waiting = {int(row["id"]) for row in due}
        self._looks = {row_id: looks for row_id, looks in self._looks.items() if row_id in waiting}
        return changed

    def _update_summary(self, key: str | None, changed: bool, live: bool, now: int) -> None:
        """Version 2's, for this model's rows."""
        if key is None or key != self._summary_key:
            self._summary, self._summary_failed, self._summary_key, self._summary_at = None, False, key, -math.inf
        if key is None:
            return
        if not (changed or self._summary_failed or self._timer() - self._summary_at >= SUMMARY_EVERY):
            return
        self._summary_at = self._timer()
        if live:
            self._step("freeze", self.log.freeze, vn.MODEL_VERSION, key, now)
        try:
            self._summary = self.log.summary(vn.MODEL_VERSION, key)
            self._summary_failed = False
        except Exception as error:  # noqa: BLE001 - locked, damaged, or not this log's file
            self._summary_failed = True
            self._fail("summary", error)

    def _update_off(self, key: str | None) -> None:
        self._off, self._off_failed = None, key is not None  # until the log has been read
        if key is not None:
            self._off = self._tripped(key)
            self._off_failed = False

    def _tripped(self, key: str) -> dict[str, Any] | None:
        """What has taken the band off first, on any feed: a full block under the stop rule or an evaluation that says
        ``narrow``. None: nothing has (or there is no log yet). An error: the log is there and cannot be read."""
        if not self.log.path.exists():
            return None
        with closing(self.log._open("ro")) as db:
            if not self.log._has_tables(db):
                return None
            series = (vn.MODEL_VERSION, key, vn.HORIZON, vn.LOOKBACK)
            rows = db.execute("SELECT source, source_symbol, timeframe, as_of, status, inside68, inside95, settled_at "
                              f"FROM forecasts WHERE {_SERIES}", series).fetchall()  # fmt: skip
            evaluations = db.execute(f"SELECT * FROM evaluations WHERE {_SERIES}", series).fetchall()
        feeds: dict[tuple[str, str, str], list[Any]] = {}
        for row in rows:
            feeds.setdefault((row["source"], row["source_symbol"], row["timeframe"]), []).append(row)
        blocks = {feed: vn.stop_rule(of_feed) for feed, of_feed in feeds.items()}
        trips = [{"by": "stop", "at": block["at"], **{name: block[name] for name in vn.HITS}, "source": feed[0],
                  "symbol": feed[1]} for feed, block in blocks.items() if block is not None]  # fmt: skip
        trips += [{"by": "gate", "at": e["evaluated_at"], **{name: e[name] for name in vn.HITS}, "source": e["source"],
                   "symbol": e["source_symbol"]}
                  for e in evaluations if "narrow" in (e["verdict68"], e["verdict95"])]  # fmt: skip
        return min(trips, key=lambda trip: trip["at"], default=None)

    # --- the answer --------------------------------------------------------------------------------------------------

    def block(self) -> dict[str, Any]:
        """The answer of GET /api/vol-cone-now. Never raises. Every field is always there.

        Times are UTC seconds, dates "YYYY-MM-DD", hashes SHA-256 in hex. ``|``: one of; ``?``: null when not known::

            feed         {source, symbol, timeframe: "M15"}
            model_version 3 · model "volcone-now" · calendar (the name of the market calendar)
            status       ready | stale | market_closed | warming_up | unavailable | not_passed | taken_off
                         a band comes with the first two only
            reason       null, or why it is stale or unavailable (below)
            data         the daily file: {source, symbol, timeframe: "D1", reason?, detail?, sha256?, rows?, used_rows?,
                         sunday_rows?, first_date?, last_date?, first_year?, age_days?, old?}
            as_of?, anchor?, end_time?   the band's start, its price on the feed and its end; null without a band
            points       [] or the band's two: {step, time, p025, p16, p50, p84, p975}
            end?         the five prices of the second
            samples      the scaled moves behind the percentiles (0 without a band)
            first_date?, last_date?   of the rows used
            broke?       with a band: whether the feed closed outside the 95% band drawn from T0's own price since T0
            opens_at?    when the market opens again; with market_closed only
            next_origin? the next 04:00 UTC of a trading day; null before the first check
            gate         {min_scored, min_weeks}
            size?        {available, reason?, t0, next_t0, value? (0.0123: 1.23% a day), have, need, ratio?, word?}:
                         null without an accepted record, before the first candle, and when the candle store failed.
                         ``have``: the day prices found of the ``need``. ``ratio`` to the usual size and its word
                         (small | usual | large) only with a size and a conversion measured on this feed
            verdict?     {passed, failed: [average | sizes | years | rivals]} of the accepted record
            off?         why the band is gone for good, the earliest on any feed: {by: "stop" | "gate", at, n, inside68,
                         inside95, source, symbol}
            warnings     {recent?, transfer?}: narrow | wide when the figures of 2026 or of the transfer test are bad;
                         both null once this feed's forward log has its evaluation
            record_file  the registered walk's file: {available, reason?, generated_at?, data_sha256?, data_last_date?}
            prereg       {file, sha256? (the key), reason?}
            record       {walk, recent, transfer, forward}, each {available: false, reason?} or {available: true,
                         reason: null, ...}
            walk         n, inside68, inside95, n_path, stayed68, stayed95, since, last, interval68, interval95, blocks,
                         years {held, judged}, by_year {year: {n, inside68, inside95}}, sizes {small | middle | large:
                         the same three}, rivals {all | 10y | late: {n, ratio, interval}}
            recent       n, inside68, inside95, n_path, stayed68, stayed95, since, last (2026: beside the verdict)
            transfer     version 2's transfer part: block ("week"), blocks, rows, n, inside68, inside95, pending,
                         unscorable, n_path, stayed68, stayed95, since?, last?, by_year, interval68?, interval95?,
                         verdict68 and verdict95 (always null)
            forward      the same names, its own intervals and verdicts always null, and {gate_met, evaluation?,
                         other_versions, other_prereg}; ``evaluation``: {evaluated_at, last_as_of, n, weeks, inside68,
                         inside95, pending, unscorable, interval68, interval95, verdict68, verdict95 (ok | narrow |
                         wide), by_year}

        The status and its ``reason``, the first that applies:

        - before the first check has ended: warming_up, or unavailable with failed (an error in this service, in the
          server's log);
        - unavailable: no_prereg, prereg_changed, code_changed, frozen_later (the interlock); no_record, invalid_record,
          other_model, other_file, other_prereg (no accepted record);
        - not_passed; unavailable with log_unavailable (the log is there and cannot be read: whether the band is gone is
          not known); taken_off;
        - version 2's: no_file, invalid_file, feed_down, no_candles, failed; market_closed; file_expired; warming_up;
          with an open market whose first candle is missing also feed_late and feed_not_running;
        - unavailable with the band's own: history_too_short, or the size's: not_verified, no_candle, too_few_days,
          days_missing, implausible_move, no_movement;
        - stale with feed_late, feed_down, feed_not_running or old_candle; ready.

        ``record_file.reason`` and the reason of walk, recent and forward: the interlock's or the record's. transfer
        also: not_measured, other_feed; forward also: log_unavailable."""
        return super().block()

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
            state = self._still_there(state, now)
        age = None if state is None else self._age(state["file"], now)
        return self._answer(state, now, age, self._status(state, now, feed, age))

    def _still_there(self, state: dict[str, Any], now: int) -> dict[str, Any]:
        """The last check's state without what a key, a record or a daily file that has been lost since stood for."""
        prereg = self._interlock(now)
        record, reason = self.record_file.current(prereg[0])
        if record is None or prereg[0] != state["prereg"][0]:
            state = {**state, **dict.fromkeys(("size", "cone", "broke", "off", "summary")), "log_failed": False}
        state = {**state, "prereg": prereg, "record": record, "record_reason": reason}
        if state["file"] is not None and self.reader.current() is None:
            state.update(file=None, facts=None, file_reason=self.reader.reason, file_detail=self.reader.detail)
        return state

    def _status(self, state: dict[str, Any] | None, now: int, feed: str, age: int | None) -> tuple[str, str | None]:
        """(status, reason), the first that applies (``block`` lists them)."""
        if state is not None and state["prereg"][0] is not None:
            if state["record"] is None:
                return "unavailable", state["record_reason"]
            if not state["record"]["verdict"]["passed"]:
                return "not_passed", None
            if state["log_failed"]:
                return "unavailable", "log_unavailable"
            if state["off"] is not None:
                return "taken_off", None
        status, reason = super()._status(state, now, feed, age)
        if reason == "invalid_file" and state is not None and state["file"] is not None:
            reason = state["cone"]["reason"]  # version 2's last word for a cone without a band: here it has its own
        return status, reason

    def _size_part(self, state: dict[str, Any] | None) -> dict[str, Any] | None:
        body, sized = (None, None) if state is None else (state["record"], state["size"])
        if body is None or sized is None:
            return None
        conversion = vn.conversion_of(body, feed=self.feed) if sized["available"] else None
        ratio, word = (None, None) if conversion is None else vn.ratio(sized["value"], body["usual"], conversion)
        return {
            **{name: sized[name] for name in ("available", "reason", "t0", "value", "have")},
            "next_t0": vd.next_origin(vn.HORIZON, sized["t0"]), "need": vn.WINDOW + 1, "ratio": ratio, "word": word,
        }  # fmt: skip

    def _record_parts(self, state: dict[str, Any] | None) -> dict[str, Any]:
        """The four records. Without a key or an accepted record none, with the reason of that."""
        body = None if state is None else state["record"]
        if state is None or body is None:
            why = None if state is None else state["prereg"][1] or state["record_reason"]
            return {name: {"available": False, "reason": why} for name in ("walk", "recent", "transfer", "forward")}
        walk, there = body["walk"], {"available": True, "reason": None}
        held, judged = vn.years_held(walk["by_year"])
        transfer = vn.transfer_of(body, feed=self.feed)
        if transfer["available"] and not _servable(transfer):  # it never costs the walk anything
            transfer = {"available": False, "reason": "invalid_record"}
        forward: dict[str, Any] = {"available": False, "reason": "log_unavailable"}
        if state["summary"] is not None and not state["log_failed"]:
            forward = {**state["summary"][vn.HORIZON][vn.LOOKBACK], **there}
        return {
            "walk": {
                **there, **{name: walk[name] for name in (*PART, "interval68", "interval95", "blocks")},
                "years": {"held": held, "judged": judged},
                **{group: {part: {name: counts[name] for name in vn.HITS} for part, counts in walk[group].items()}
                   for group in ("by_year", "sizes")},
                "rivals": {rival: {name: walk["rivals"][rival][name] for name in ("n", "ratio", "interval")}
                           for rival in vn.RIVALS},
            },
            "recent": {**there, **{name: body["recent"][name] for name in PART}},
            "transfer": self._part(transfer),
            "forward": forward,
        }  # fmt: skip

    def _answer(self, state: dict[str, Any] | None, now: int | None, age: int | None,
                verdict: tuple[str, str | None]) -> dict[str, Any]:
        status, reason = verdict
        band = state["cone"] if state is not None and status in ("ready", "stale") else None
        key, why = (None, None) if state is None else state["prereg"]
        body = None if state is None else state["record"]
        file = None if state is None else state["file"]
        facts = (None if state is None else state["facts"]) or {}
        label = {} if body is None else body["data"]
        made = None if body is None else _whole(body.get("generated_at"))
        records = self._record_parts(state)
        warn = body is not None and records["forward"].get("evaluation") is None  # until the log speaks for itself
        transfer = records["transfer"]
        return {
            "feed": {"source": self.feed[0], "symbol": self.feed[1], "timeframe": v1.BASE_TF},
            "model_version": vn.MODEL_VERSION,
            "model": vn.MODEL_NAME,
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
            **{name: None if band is None else band[name] for name in ("as_of", "anchor", "end_time", "end")},
            "points": [] if band is None else band["points"],
            "samples": 0 if band is None else band["samples"],
            **{name: None if band is None else iso(band[name]) for name in ("first_date", "last_date")},
            "broke": None if state is None or band is None else state["broke"],
            "opens_at": sessions.next_calendar_open(now) if now is not None and status == "market_closed" else None,
            "next_origin": None if state is None or now is None else vd.next_origin(vn.HORIZON, now),
            "gate": {"min_scored": vd.GATE[vn.HORIZON][0], "min_weeks": vd.GATE[vn.HORIZON][1]},
            "size": self._size_part(state),
            "verdict": None if body is None else {name: body["verdict"][name] for name in ("passed", "failed")},
            "off": None if state is None else state["off"],
            "warnings": {
                "recent": vn.off_side(body["recent"]) if warn else None,
                "transfer": vn.off_side(transfer) if warn and transfer["available"] else None,
            },
            "record_file": {
                "available": body is not None,
                "reason": None if state is None else why or state["record_reason"],
                "generated_at": made if made is not None and made >= 0 else None,
                "data_sha256": _text(label.get("sha256")),
                "data_last_date": _text(label.get("last_date")),
            },
            "prereg": {"file": volcone_now_prereg.FILE, "sha256": key, "reason": why},
            "record": records,
        }
