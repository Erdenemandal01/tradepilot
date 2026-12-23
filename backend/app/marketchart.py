"""The chart as the page sees it: candles of gold's market hours only, standing still while the market is closed.

The price source trades around the clock; gold does not (``core.sessions.calendar_closed``). ``ChartCandles``
(backend/app/chart.py) keeps the 24/7 candles, and everything that calculates with candles goes on reading those.
``MarketChart`` stands between it and the page's two candle routes (GET /api/candles, GET /api/candles/stream):

- candles of closed hours are left out, and one that spans a closure is rebuilt from the M15 candles that open in
  market hours (core/markethours.py). Those come from the chart's own M15 candles and, for older ones, from the
  local candle store of the volatility cone (read only, nothing is downloaded for it);
- while the market is closed and the last candles have their final values, both routes answer from memory: nothing is
  asked of the source, and the source being down changes nothing;
- after a closure most of a short interval's 1,500 candles lie in closed hours. Market candles that leave the raw
  frame are kept, and when too few are there one request asks the source for the stretch before them.

``market_tick`` does the same for the tick that leaves for a page: it adds the ``market`` block and keeps closed hours
out of the tick's own bars. Nothing here reaches the signal path, and no candle is made up.
"""

from __future__ import annotations

import logging
import math
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, NamedTuple

import numpy as np
import pandas as pd

from backend.app.chart import LIVE_BARS, REFUSED, ChartCandles, ChartUnavailable, page_bars
from backend.app.core import candles as cd
from backend.app.core import markethours as mh
from backend.app.datasource.base import DataSource, DataSourceError

log = logging.getLogger("tradepilot.chart")

ENOUGH = 1000  # market candles of a short interval below which older ones are asked for (or 2/3 of the depth)
ASK_MAX = 1499  # candles in one request for older ones
WAIT = 60.0  # seconds before older candles are asked for again: once a minute at most, whatever the answer was
WAIT_MAX = 3600.0
SOON = 2.0  # seconds a page waits when the first candle after a closure is not there yet
PARTS_AGAIN = 60.0  # seconds before the local store is read again for the same stretch

# Older M15 candles from a local store: (start, stop) -> the candles that open in [start, stop), or None.
PartsReader = Callable[[int, int], "pd.DataFrame | None"]


def store_reader(store: Any) -> PartsReader:
    """The M15 candles of the cone's store (volcone_store.CandleStore), through its public read methods only."""

    def read(start: int, stop: int) -> pd.DataFrame | None:
        found = [
            store.run(max(lo, start), since=start, before=stop)
            for lo, hi in store.ranges()
            if lo < stop and hi > start
        ]
        frames = [run[0] for run in found if run is not None]
        return pd.concat(frames, ignore_index=True) if frames else None

    return read


class _Parts:
    """The M15 candles that mixed candles are rebuilt from: the chart's own, and older ones from the local store."""

    def __init__(self, read: PartsReader | None, timer: Callable[[], float]) -> None:
        self._read = read
        self._timer = timer
        self._lock = threading.Lock()
        self._view: pd.DataFrame | None = None  # the chart's M15 frame last taken in
        self._reads: list[tuple[int, int, float]] = []  # the stretches read during the last minute
        self._said = False
        self.table: dict[str, np.ndarray] | None = None  # replaced as a whole, never changed

    def take(self, view: pd.DataFrame) -> None:
        """The chart's M15 candles as they are now. Closed ones that left its frame stay."""
        with self._lock:
            if view is self._view or view.empty:
                return
            fresh = {name: view[name].to_numpy() for name in cd.CANDLE_COLUMNS}
            if self.table is not None:
                older = (self.table["time"] < fresh["time"][0]) & self.table["closed"]
                fresh = {name: np.concatenate([self.table[name][older], fresh[name]]) for name in fresh}
            self._view, self.table = view, fresh

    def _stretch(self, wanted: tuple[int, int]) -> tuple[int, int]:
        """The part of ``wanted`` that lies before the chart's own M15 candles: the store's share."""
        return wanted[0], wanted[1] if self._view is None else min(wanted[1], int(self._view["time"].iloc[0]))

    def _due(self, wanted: tuple[int, int]) -> bool:
        """Whether reading the store for ``wanted`` may bring something: not the same stretch twice in a minute."""
        start, stop = self._stretch(wanted)
        now = self._timer()
        self._reads = [item for item in self._reads if now - item[2] < PARTS_AGAIN]
        return start < stop and not any(lo <= start and stop <= hi for lo, hi, _ in self._reads)

    def fill(self, wanted: tuple[int, int] | None) -> bool:
        """Read the store for ``wanted`` when that is due. True when candles were added."""
        if self._read is None or wanted is None:
            return False
        with self._lock:
            if not self._due(wanted):
                return False
            start, stop = self._stretch(wanted)
            self._reads.append((start, stop, self._timer()))
            try:
                found = self._read(start, stop)
                rows = None if found is None else cd.validate(found, mh.PART)
            except Exception as error:  # noqa: BLE001 - the store is an extra: without it candles stay mixed
                if not self._said:
                    self._said = True
                    log.warning("market chart: older M15 candles could not be read: %s", type(error).__name__)
                return False
            if rows is None or rows.empty:
                return False
            new = {name: rows[name].to_numpy() for name in cd.CANDLE_COLUMNS}
            if self.table is not None:
                missing = ~np.isin(new["time"], self.table["time"])  # a candle already here stays as it is
                if not missing.any():
                    return False
                new = {name: np.concatenate([self.table[name], new[name][missing]]) for name in new}
                order = np.argsort(new["time"])
                new = {name: values[order] for name, values in new.items()}
            self.table = new
            return True


class _Shown(NamedTuple):
    """One interval's market candles as they are sent."""

    frame: pd.DataFrame
    partial: bool
    mixed: np.ndarray
    joined: np.ndarray
    gaps: np.ndarray


@dataclass
class _Market:
    """What is kept of one origin timeframe's market candles."""

    lock: threading.Lock = field(default_factory=threading.Lock)
    view: Any = None  # the raw candles last read (chart.view)
    as_of: float = 0.0  # when they were read, by the clock the market hours are told by
    basis: tuple | None = None  # what ``rows`` was worked out from
    rows: mh.MarketRows | None = None  # the raw frame's market candles
    frame: pd.DataFrame | None = None  # those, with the older ones kept before them
    mixed: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=bool))
    rev: int = 0  # moves when candles older than the newest three changed, came in front, or were replaced
    version: int = 0  # moves with every change of ``frame``
    still: int | None = None  # start of the closure these candles are final for: the source is not asked during it
    # Older candles from the source (short intervals only).
    reach: int = 0  # up to this moment the raw candles behind ``frame`` are final
    ask_at: float = -math.inf  # timer: no request before this
    never: bool = False  # the source cannot read older candles
    empty: int = 0  # answers in a row without one: the second is believed, there are none before the first one
    shown: dict[str, tuple[int, _Shown]] = field(default_factory=dict)


def _same(old: tuple | None, new: tuple) -> bool:
    """Whether two bases are the same: tables by identity (they are replaced, never changed), the rest by value."""
    return old is not None and all(
        a is b or (not isinstance(a, (pd.DataFrame, dict)) and not isinstance(b, (pd.DataFrame, dict)) and a == b)
        for a, b in zip(old, new)
    )


class _Answer(NamedTuple):
    shown: _Shown
    view: Any
    rev: int
    still: int | None


class MarketChart:
    """GET /api/candles and GET /api/candles/stream over market hours (docs/WEB.md "Candles")."""

    def __init__(
        self,
        chart: ChartCandles,
        source: DataSource,
        now: Callable[[], float],
        *,
        parts: PartsReader | None = None,
    ) -> None:
        self._chart = chart
        self._source = source
        self._now = now  # the feed's clock: the source's own time
        self._timer = chart.timer  # one stopwatch for how old the candles are and for the waits
        self._parts = _Parts(parts, self._timer)
        self._kept: dict[str, _Market] = {}
        self._lock = threading.Lock()

    # --- the two routes ---------------------------------------------------------------------------------------------

    def candles(self, timeframe: str, limit: int) -> dict[str, Any]:
        """The newest ``limit`` market candles of ``timeframe`` (``ChartCandles.candles``' answer, plus ``mixed``
        and each joined bar's ``joined``). ValueError and ChartUnavailable as there."""
        origin = self._chart.origin(timeframe)
        if origin is None:
            raise ValueError(f"timeframe {timeframe!r} is not available from this source")
        answer = self._market(origin, timeframe)
        shown, short = answer.shown, answer.view.short
        whole = len(shown.frame) <= limit  # nothing older was cut off by the limit
        return {
            "timeframe": timeframe,
            "source": self._source.name,
            "symbol": self._source.symbol,
            "built_from": None if origin == timeframe else origin,
            "history": "short" if short and whole else "full",
            "partial_first": bool(shown.partial and whole),
            # Market time missing between two of the candles sent. A closure is not missing time.
            "gaps": int(shown.gaps[-limit:][1:].sum()),
            "rev": answer.rev,
            # Candles sent that still hold closed-hours trades: a part to rebuild them from is missing.
            "mixed": int(shown.mixed[-limit:].sum()),
            "bars": self._bars(answer, timeframe, limit),
        }

    def live(self, timeframe: str) -> dict[str, Any]:
        """One chart stream event over market candles (``ChartCandles.live``'s, plus each joined bar's ``joined``).
        While the chart stands still: mode "closed", ``at`` the moment the market closed, ``age`` 0."""
        origin = self._chart.origin(timeframe)
        assert origin is not None, timeframe
        try:
            answer = self._market(origin, timeframe)
        except ChartUnavailable as failure:
            kept = self._market_of(origin)
            _, at, seen_at = self._chart.freshness(origin)
            last = kept.shown.get(timeframe)
            return {
                "timeframe": timeframe,
                "bars": [],
                "mode": self._chart.mode(origin, False),
                "at": at,
                "age": self._age(seen_at),
                "rev": kept.rev,
                "gaps": 0 if last is None else int(last[1].gaps.sum()),
                "error": "unavailable",
                "retry_after": round(failure.retry_after, 1),
            }
        view, still = answer.view, answer.still
        return {
            "timeframe": timeframe,
            "bars": self._bars(answer, timeframe, LIVE_BARS),
            "mode": "closed" if still is not None else self._chart.mode(origin, view.streaming),
            "at": still if still is not None else view.at,
            "age": 0.0 if still is not None else self._age(view.seen_at),
            "rev": answer.rev,
            "gaps": int(answer.shown.gaps.sum()),
            "error": None,
            "retry_after": None,
        }

    def watch(self, timeframe: str) -> None:
        """A page shows ``timeframe`` live now. While the chart stands still no live candle stream is kept for it."""
        origin = self._chart.origin(timeframe)
        if origin is not None and self._stands_still(self._market_of(origin), float(self._now())) is None:
            self._chart.watch(timeframe)

    def _age(self, seen_at: float | None) -> float | None:
        return None if seen_at is None else round(max(self._timer() - seen_at, 0.0), 1)

    def _bars(self, answer: _Answer, timeframe: str, count: int) -> list[dict[str, Any]]:
        shown = answer.shown
        confirm = None if answer.still is not None else answer.view.confirm
        bars = page_bars(shown.frame.iloc[-count:], timeframe, confirm)
        for at in np.flatnonzero(shown.joined[-count:]):
            bars[at]["joined"] = True
        return bars

    # --- one origin's market candles -----------------------------------------------------------------------------------

    def _market_of(self, origin: str) -> _Market:
        with self._lock:
            return self._kept.setdefault(origin, _Market())

    @staticmethod
    def _stands_still(kept: _Market, now: float) -> int | None:
        """The start of the present closure when the kept candles are final for it, else None."""
        if kept.still is None:
            return None
        span = mh.span_at(now)
        return kept.still if span is not None and span.start == kept.still else None

    def _market(self, origin: str, timeframe: str) -> _Answer:
        kept = self._market_of(origin)
        with kept.lock:  # one at a time per origin, however many pages ask
            still = self._stands_still(kept, float(self._now())) is not None
            if not still:
                kept.view = self._chart.view(origin)  # may ask the source; ChartUnavailable goes to the caller
            now = float(self._now())
            if not still:
                seen_at = kept.view.seen_at
                kept.as_of = now - (0.0 if seen_at is None else max(self._timer() - seen_at, 0.0))
            self._work_out(kept, origin, now, still)
            if kept.frame is None or kept.frame.empty:
                raise ChartUnavailable(self._empty_wait(kept, now))
            return _Answer(self._shown(kept, origin, timeframe), kept.view, kept.rev, self._stands_still(kept, now))

    def _empty_wait(self, kept: _Market, now: float) -> float:
        """Seconds until it makes sense to ask again when every candle there is lies in closed hours."""
        if self._older(kept):
            return max(kept.ask_at - self._timer(), 1.0)
        span = mh.span_at(now)
        return SOON if span is None else min(max(span.end - now, SOON), WAIT)

    @staticmethod
    def _older(kept: _Market) -> bool:
        """Whether the source may still have market candles before the first one."""
        return not (kept.view.short or kept.never or kept.empty > 1)

    def _work_out(self, kept: _Market, origin: str, now: float, still: bool) -> None:
        """Bring the market candles up to date. Costs next to nothing when nothing they rest on has changed."""
        raw, span = kept.view.frame, mh.span_at(now)
        length = cd.TIMEFRAME_SECONDS.get(origin, math.inf)
        brief, long = length < mh.QUARTER, length > mh.QUARTER  # only a long candle can hold open and closed hours
        if long:
            # While the chart stands still only when one is missing: a PC that slept over the close, or a server that
            # started in the closure, is asked for its chart before the feed's first poll; the source can list one late.
            if not still or (kept.rows is not None and kept.rows.wanted is not None):
                self._take_parts()
            if kept.rows is not None:
                self._parts.fill(kept.rows.wanted)
        # Another interval's thread may replace the table at any moment: the one the rows are made from is the one noted.
        table = self._parts.table if long else None

        def basis() -> tuple:
            return (raw, table, kept.view.short, None if span is None else span.start,
                    math.floor(kept.as_of) // mh.QUARTER)  # fmt: skip

        def rows() -> mh.MarketRows:
            return mh.market_rows(raw, origin, now, parts=table, as_of=kept.as_of, short=kept.view.short)

        frame, mixed, replaced = kept.frame, kept.mixed, False
        # While the chart stands still only a missing part that has come in can change anything.
        waits = not still or (kept.rows is not None and kept.rows.wanted is not None)
        changed = waits and not _same(kept.basis, basis())
        if changed:
            made = rows()
            if made.wanted is not None:
                self._parts.fill(made.wanted)
                if self._parts.table is not table:  # read now, or by another interval in the meantime
                    table = self._parts.table
                    made = rows()
            kept.basis, kept.rows = basis(), made
            frame, mixed = made.frame, made.mixed
            if brief:
                frame, replaced = self._with_older(kept, origin, raw, made.frame)
                if replaced:
                    kept.empty = 0
        if brief:
            assert frame is not None
            frame = self._deepen(kept, origin, raw, frame)
            mixed = np.zeros(len(frame), dtype=bool)  # a candle shorter than a quarter hour is never mixed
        self._keep(kept, frame, mixed, replaced)
        if changed or not still:
            kept.still = span.start if span is not None and self._final(kept, origin, span.start) else None

    def _take_parts(self) -> None:
        if self._chart.origin(mh.PART) != mh.PART:
            return  # no M15 candles from this source: mixed candles stay as they are
        try:
            self._parts.take(self._chart.view(mh.PART).frame)
        except ChartUnavailable:
            pass  # not there yet, or not now: what is kept is used

    @staticmethod
    def _final(kept: _Market, origin: str, closed_at: int) -> bool:
        """Whether the raw candles reach the closure and the newest market candle has its final values."""
        rows, raw = kept.rows, kept.view.frame
        if rows is None or kept.view.confirm is not None:
            return False
        end = int(cd.following(raw["time"].iloc[-1:], origin).iloc[0])
        reaches = int(mh.open_seconds(end, closed_at)) == 0
        return reaches and (rows.final or rows.frame.empty)

    def _keep(self, kept: _Market, frame: pd.DataFrame, mixed: np.ndarray, replaced: bool) -> None:
        old = kept.frame
        if frame is old:
            return
        in_front = old is not None and len(old) and len(frame) and int(frame["time"].iloc[0]) < int(old["time"].iloc[0])
        if replaced or in_front or cd.older_changed(old, frame):
            kept.rev += 1
        kept.frame, kept.mixed = frame, mixed
        kept.version += 1

    # --- short intervals: candles older than the raw frame ----------------------------------------------------------------

    def _with_older(self, kept: _Market, origin: str, raw: pd.DataFrame, rows: pd.DataFrame) -> tuple[pd.DataFrame, bool]:
        """The raw frame's market candles with the ones before it that are kept, and whether those had to go.

        They go when market time passed between the raw frame they came from and this one: nobody looked for that
        long. A hole of the source's own is no reason: it lay inside the raw candles, or inside the source's answer
        for older ones, and asking again would bring the same.
        """
        before, reach = kept.frame, kept.reach
        first, newest = int(raw["time"].iloc[0]), raw.iloc[-1:]
        # Up to a listed candle that still forms the source has said everything, a missing candle before it included.
        kept.reach = int(cd.following(newest["time"], origin).iloc[0] if newest["closed"].iloc[0] else newest["time"].iloc[0])
        if before is None or before.empty:
            return rows, False
        older = before.iloc[: int(np.searchsorted(before["time"].to_numpy(), first))]
        if older.empty:
            return rows, False
        if int(mh.open_seconds(reach, first)):
            return rows, True  # they are asked for again
        room = self._chart.depth(origin) - len(rows)
        return self._joined(older.iloc[max(len(older) - room, 0) :] if room > 0 else older.iloc[:0], rows), False

    @staticmethod
    def _joined(older: pd.DataFrame, rows: pd.DataFrame) -> pd.DataFrame:
        if older.empty or rows.empty:
            return (rows if older.empty else older).reset_index(drop=True)
        return pd.concat([older, rows], ignore_index=True)

    def _deepen(self, kept: _Market, origin: str, raw: pd.DataFrame, frame: pd.DataFrame) -> pd.DataFrame:
        """``frame`` with older candles in front when too few are there: one request to the source at most."""
        depth = self._chart.depth(origin)
        if len(frame) >= min(ENOUGH, depth * 2 // 3) or not self._older(kept) or self._timer() < kept.ask_at:
            return frame
        first = int(raw["time"].iloc[0])
        end = first if frame.empty else min(first, int(frame["time"].iloc[0]))
        closure = mh.span_at(end - 1)
        if closure is not None:
            end = closure.start  # nothing to ask for in the closed time before the first candle
        start = end - min(ASK_MAX, depth) * cd.timeframe_seconds(origin)
        kept.ask_at = self._timer() + WAIT
        try:
            answer = self._source.fetch_range(origin, start, end)
        except NotImplementedError:
            kept.never = True
            return frame
        except (DataSourceError, ValueError) as error:
            asked = getattr(error, "retry_after", None) if getattr(error, "status", None) in REFUSED else None
            wait = min(float(asked), WAIT_MAX) if asked and asked > 0 else WAIT
            kept.ask_at = self._timer() + wait
            log.info("market chart %s: older candles did not come: %s; again in %.0f s", origin, error, wait)
            return frame
        # They ended before the raw frame's first candle: final, whatever the answer's newest one says.
        older = mh.market_rows(answer[answer["time"] < end].assign(closed=True).reset_index(drop=True), origin, end).frame
        if older.empty:
            kept.empty += 1
            return frame
        kept.empty = 0
        return self._joined(older.iloc[-(depth - len(frame)) :], frame)

    # --- what is sent --------------------------------------------------------------------------------------------------

    def _shown(self, kept: _Market, origin: str, timeframe: str) -> _Shown:
        cached = kept.shown.get(timeframe)
        if cached is not None and cached[0] == kept.version:
            return cached[1]
        frame, partial, mixed = kept.frame, False, kept.mixed
        assert frame is not None
        if origin != timeframe:
            built = mh.market_resample(frame, origin, timeframe, mixed=mixed, history_starts=kept.view.short)
            frame, partial, mixed = built
        joined, gaps = mh.links(frame["time"].to_numpy(), timeframe)
        shown = _Shown(frame, partial, mixed, joined, gaps)
        kept.shown[timeframe] = (kept.version, shown)
        return shown


# --- the tick ------------------------------------------------------------------------------------------------------------


def market_tick(tick: Mapping[str, Any], frame: Callable[[], pd.DataFrame | None], timeframe: str) -> dict[str, Any]:
    """The feed's tick as it leaves for a page: a new dict with the ``market`` block, its bars without closed hours.

    ``market``: {open, closes_at, reopens_at, kind, previous, last_price, last_time}. While the market is open the
    next closure, while it is closed the present one. ``last_price``, ``last_time``: the close and the end of the
    feed's newest candle in market hours (null while there is none), sent as long as the tick's own price is from
    before the last opening: while the market is closed, and after the opening until the feed has a newer price (a
    source that is away then). ``previous`` {closes_at, reopens_at}: the closure before that one, so that a page
    loaded just after an opening knows what was closed. ``frame``: the feed's candles of ``timeframe``. Nothing else
    changes.
    """
    now = float(tick["now"])
    span = mh.span_at(now)
    closure, before = span or mh.next_span(now), mh.last_span(now)
    last_price = last_time = None
    if span is not None or now - float(tick.get("age") or 0.0) < before.end:
        kept = frame()
        if kept is not None and len(kept):
            times = kept["time"].to_numpy()
            traded = np.flatnonzero(mh.open_seconds(times, times + 1))
            if len(traded):
                newest = kept.iloc[int(traded[-1])]
                last_price = float(newest["close"])
                last_time = int(cd.following(pd.Series([int(newest["time"])]), timeframe).iloc[0])
    bars = {} if span is not None else {
        name: [row for row in rows if mh.span_at(row["time"]) is None] for name, rows in tick["bars"].items()
    }
    return {
        **tick,
        "bars": bars,
        "market": {
            "open": span is None,
            "closes_at": closure.start,
            "reopens_at": closure.end,
            "kind": closure.kind,
            "previous": {"closes_at": before.start, "reopens_at": before.end},
            "last_price": last_price,
            "last_time": last_time,
        },
    }
