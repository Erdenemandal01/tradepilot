"""Gold's market hours as spans of closed time, and the chart's candles cut down to them.

The price source trades around the clock; gold does not. The rule for "closed" is ``core.sessions.calendar_closed``
(New York hours with US summer time, CME's holidays and early closes). Nothing of it is repeated here: the spans are
put together from the calendar's own building blocks, and the tests compare every quarter hour with it. Every change
of the calendar falls on a quarter hour.

- ``closed_spans``, ``span_at``, ``next_span``, ``last_span``, ``open_seconds``: the calendar as merged spans, quick to ask.
- ``market_rows``: the 24/7 candles of one length, without what was traded in closed hours.
- ``market_resample``: longer candles from those, by ``core.candles.resample``'s rules on market time.
- ``links``: which candle follows the one before it over a closure, and which has market time missing before it.

For the chart only (backend/app/marketchart.py): the signal rule, the journal and every other reader keep the 24/7
candles. Pure: no clock, no I/O. Times are UTC Unix seconds.
"""

from __future__ import annotations

import math
from typing import Any, Mapping, NamedTuple

import numpy as np
import pandas as pd

from backend.app.core import candles as cd
from backend.app.core import sessions as ss

QUARTER = 900  # seconds: the calendar changes only on these, and mixed candles are rebuilt from parts this long
PART = "M15"
BREAK, WEEKEND, HOLIDAY = "break", "weekend", "holiday"
MARGIN = 14  # days worked out on each side of the years asked for: longer than any closure and any open stretch


class ClosedSpan(NamedTuple):
    """Closed time ``[start, end)``: everything that touches is one span."""

    start: int
    end: int
    kind: str  # BREAK (the daily hour), WEEKEND, or HOLIDAY when a holiday's closure adds closed time to it


class _Table(NamedTuple):
    first_year: int
    last_year: int
    spans: tuple[ClosedSpan, ...]
    starts: np.ndarray
    ends: np.ndarray
    before: np.ndarray  # closed seconds in all the spans before each one


# --- the calendar as spans -------------------------------------------------------------------------------------------


def _regular(day: int) -> ClosedSpan | None:
    """The daily break or the weekend that begins on the New York date ``day``."""
    weekday = ss.weekday(day)
    if weekday > ss.FRIDAY:
        return None  # inside the weekend that began on Friday
    until = day + (ss.SUNDAY - ss.FRIDAY if weekday == ss.FRIDAY else 0)
    return ClosedSpan(ss.new_york_utc(day, ss.CLOSE_HOUR), ss.new_york_utc(until, ss.OPEN_HOUR),
                      WEEKEND if weekday == ss.FRIDAY else BREAK)


def _build(first_year: int, last_year: int) -> _Table:
    pieces = [
        piece
        for day in range(ss.days_from_civil(first_year, 1, 1) - MARGIN, ss.days_from_civil(last_year + 1, 1, 1) + MARGIN)
        if (piece := _regular(day)) is not None
    ]
    low, high = pieces[0].start, pieces[-1].end
    for year in range(first_year - 1, last_year + 2):
        pieces += [ClosedSpan(c.start, c.end, HOLIDAY) for c in ss.holidays(year) if c.start >= low and c.end <= high]
    spans: list[ClosedSpan] = []
    regular = 0  # closed seconds of the usual hours in the span being put together
    for start, end, kind in sorted(pieces):
        usual = 0 if kind == HOLIDAY else end - start  # the usual closures never overlap each other
        if spans and start <= spans[-1].end:
            last = spans[-1]
            regular += usual
            end = max(end, last.end)
            named = WEEKEND if WEEKEND in (kind, last.kind) else BREAK
            spans[-1] = ClosedSpan(last.start, end, HOLIDAY if end - last.start > regular else named)
        else:
            regular = usual
            spans.append(ClosedSpan(start, end, kind))
    starts = np.array([span.start for span in spans], dtype=np.int64)
    ends = np.array([span.end for span in spans], dtype=np.int64)
    before = np.concatenate([[0], np.cumsum(ends - starts)[:-1]])
    return _Table(first_year, last_year, tuple(spans), starts, ends, before)


_KEPT: _Table | None = None  # the years asked for so far, without a hole between them


def _table(low: int, high: int) -> _Table:
    """The spans of every year from ``low``'s to ``high``'s, worked out once (about a millisecond a year)."""
    global _KEPT
    first, last = ss.civil_from_days(low // ss.DAY)[0], ss.civil_from_days(high // ss.DAY)[0]
    kept = _KEPT
    if kept is not None and kept.first_year <= first and last <= kept.last_year:
        return kept
    if kept is not None:
        first, last = min(first, kept.first_year), max(last, kept.last_year)
    kept = _KEPT = _build(first, last)  # two threads at once would each build it: the same table
    return kept


def _begun(table: _Table, t: float) -> int:
    """How many of the spans have begun by ``t``."""
    return int(np.searchsorted(table.starts, t, side="right"))


def closed_spans(start: int, end: int) -> list[ClosedSpan]:
    """The closed spans that overlap ``[start, end)``, in order."""
    if end <= start:
        return []
    table = _table(int(start), int(end))
    first = max(_begun(table, start) - 1, 0)
    return [span for span in table.spans[first : _begun(table, end - 1)] if span.end > start]


def span_at(t: float) -> ClosedSpan | None:
    """The closed span that covers this moment; None while the market is open."""
    table = _table(int(t), int(t))
    at = _begun(table, t) - 1
    return table.spans[at] if at >= 0 and t < table.spans[at].end else None


def next_span(t: float) -> ClosedSpan:
    """The first closed span that starts after this moment."""
    table = _table(int(t), int(t))
    return table.spans[_begun(table, t)]


def last_span(t: float) -> ClosedSpan:
    """The last closed span that was over by this moment."""
    table = _table(int(t), int(t))
    return table.spans[int(np.searchsorted(table.ends, t, side="right")) - 1]


def open_seconds(starts: Any, ends: Any) -> np.ndarray:
    """Seconds of market time in each ``[start, end)`` (0 where it ends before it starts)."""
    starts, ends = np.asarray(starts, dtype=np.int64), np.asarray(ends, dtype=np.int64)
    if not starts.size or not ends.size:
        return np.zeros(np.broadcast_shapes(starts.shape, ends.shape), dtype=np.int64)
    table = _table(int(min(starts.min(), ends.min())), int(max(starts.max(), ends.max())))

    def closed_before(t: np.ndarray) -> np.ndarray:
        at = np.searchsorted(table.starts, t, side="right") - 1
        return table.before[at] + np.minimum(t, table.ends[at]) - table.starts[at]

    return np.maximum(ends - starts - (closed_before(ends) - closed_before(starts)), 0)


# --- one length's candles --------------------------------------------------------------------------------------------


class MarketRows(NamedTuple):
    frame: pd.DataFrame  # a candle frame (core/candles.py) of market time only
    mixed: np.ndarray  # True: the candle still holds trades from closed hours (a part to rebuild it from is missing)
    final: bool  # the newest candle keeps these values until the market trades again
    wanted: tuple[int, int] | None  # where the missing parts lie, as [start, stop)


def _following(times: np.ndarray, timeframe: str) -> np.ndarray:
    return cd.following(pd.Series(times, dtype="int64"), timeframe).to_numpy()


def _column(rows: pd.DataFrame | Mapping[str, np.ndarray], name: str) -> np.ndarray:
    return np.asarray(rows[name])


def _in_market(times: np.ndarray) -> np.ndarray:
    """Which candles open in market hours (sorted times). Asked per closure, not per candle: there are fewer."""
    if not len(times):
        return np.zeros(0, dtype=bool)
    spans = closed_spans(int(times[0]), int(times[-1]) + 1)
    if not spans:
        return np.ones(len(times), dtype=bool)
    starts, ends = np.array([span[:2] for span in spans], dtype=np.int64).T
    inside = np.zeros(len(times) + 1, dtype=np.int64)
    np.add.at(inside, np.searchsorted(times, starts), 1)
    np.add.at(inside, np.searchsorted(times, ends), -1)
    return np.cumsum(inside[:-1]) == 0


def _each(ufunc: np.ufunc, values: np.ndarray, first: np.ndarray, stop: np.ndarray) -> np.ndarray:
    """``ufunc`` over ``values[first:stop]`` of each pair (sorted, none empty)."""
    edges = np.column_stack([first, stop]).ravel()
    return ufunc.reduceat(np.append(values, values[-1:]), edges)[::2]


def _sum_known(values: np.ndarray, first: np.ndarray, stop: np.ndarray) -> np.ndarray:
    known = ~np.isnan(values)
    total = _each(np.add, np.where(known, values, 0.0), first, stop)
    return np.where(_each(np.logical_or, known, first, stop), total, np.nan)


def market_rows(
    raw: pd.DataFrame,
    timeframe: str,
    now: float,
    *,
    parts: pd.DataFrame | Mapping[str, np.ndarray] | None = None,
    as_of: float | None = None,
    short: bool = False,
) -> MarketRows:
    """The market candles of the 24/7 candles ``raw``.

    A candle without a second of market time is dropped, one that lies wholly in market hours is kept as it is, and
    a mixed one is rebuilt from the M15 candles ``parts`` that open in market hours inside it. While it forms, its
    own newest price is its close, as long as that price is from market hours.

    ``as_of`` is the moment the raw candles were read (default: ``now``). It says how far the forming candle
    reaches: a candle last read before the market opened holds no market price yet, however late it is now.
    ``short``: nothing older than the first raw candle exists, so its parts count from its first trade on.

    A mixed candle with a part missing stays as the source gave it and is marked in ``mixed``. One part may be
    late: the newest quarter hour, while the M15 candles do not reach it yet. A candle of which nothing but that
    quarter hour is market time is left out until the part is there.
    """
    times = raw["time"].to_numpy(dtype=np.int64)
    count = len(times)
    if not count:
        return MarketRows(raw, np.zeros(0, dtype=bool), False, None)
    closed = raw["closed"].to_numpy(dtype=bool)
    following = _following(times, timeframe)
    read = math.floor(now if as_of is None else as_of) + 1  # the second it was read in counts: it may hold trades
    ends = np.where(closed, following, np.minimum(np.maximum(read, times + 1), following))
    opened = open_seconds(times, ends)
    keep = opened > 0
    split = np.flatnonzero(keep & (opened != ends - times))
    if not len(split):
        frame = raw if keep.all() else raw[keep].reset_index(drop=True)
        return MarketRows(frame, np.zeros(len(frame), dtype=bool), bool(len(frame) and frame["closed"].iloc[-1]), None)

    begin, end = times[split], ends[split]
    quarters_end = -(-end // QUARTER) * QUARTER
    needed = open_seconds(begin, quarters_end) // QUARTER
    trading = open_seconds(end - 1, end) == 1  # the candle's own newest price is a market price
    values = {name: raw[name].to_numpy(dtype=float)[split] for name in (*cd.PRICE_COLUMNS, "volume")}
    done = np.zeros(len(split), dtype=bool)  # every part it needs is there
    built = done.copy()  # and it was rebuilt from them
    shut = closed[split]  # it is closed: its own flag, or all its market time is over and every part closed
    still = shut | ~trading  # its values stay until the market trades again

    at = np.zeros(0, dtype=np.int64) if parts is None else _column(parts, "time").astype(np.int64)
    if len(at):
        if short and split[0] == 0:
            first = int(np.searchsorted(at, begin[0]))
            if first < len(at) and at[first] < end[0] and _column(parts, "open")[first] == values["open"][0]:
                needed[0] = open_seconds(at[first], quarters_end[0]) // QUARTER
        inside = np.flatnonzero(_in_market(at))
        lo, hi = np.searchsorted(at[inside], begin), np.searchsorted(at[inside], end)
        missing = needed - (hi - lo)
        late = np.zeros(len(split), dtype=bool)
        for row in np.flatnonzero((missing == 1) & (quarters_end > at[-1] + QUARTER)):
            over = None if trading[row] else span_at(int(end[row]) - 1)
            newest = int(quarters_end[row] if over is None else over.start) - QUARTER
            late[row] = newest > at[-1]  # the M15 candles have not come that far yet
        done = (missing == 0) | late
        built = done & (hi > lo)
        keep[split[done & ~built]] = False
        if built.any():
            lo, hi, live = lo[built], hi[built], trading[built]
            part = {name: _column(parts, name)[inside] for name in (*cd.PRICE_COLUMNS, "volume", "closed")}
            high, low = _each(np.maximum, part["high"], lo, hi), _each(np.minimum, part["low"], lo, hi)
            own = values["close"][built]
            values["open"][built] = part["open"][lo]
            values["high"][built] = np.where(live, np.maximum(high, own), high)
            values["low"][built] = np.where(live, np.minimum(low, own), low)
            values["close"][built] = np.where(live, own, part["close"][hi - 1])
            values["volume"][built] = _sum_known(part["volume"].astype(float), lo, hi)
            settled = _each(np.logical_and, part["closed"].astype(bool), lo, hi) & ~late[built]
            left = open_seconds(math.floor(now), following[split][built])
            shut[built] |= settled & (left == 0)
            # Final once its parts are and its close is: the source's own flag, or the last part's close (not ``live``).
            # Its own newest price, read a moment before the close, can still lack the last trades.
            still[built] = settled & (closed[split][built] | ~live)

    columns = {name: raw[name].to_numpy(copy=True) for name in cd.CANDLE_COLUMNS}
    for name, column in values.items():
        columns[name][split] = column
    columns["closed"][split] = shut
    final = columns["closed"].copy()
    final[split] = still
    mixed = np.zeros(count, dtype=bool)
    mixed[split] = ~done
    lacking = np.flatnonzero(~done)
    left_out = bool((done & ~built).any())  # a candle that waits for its only part: the one before it is not the last
    return MarketRows(
        pd.DataFrame({name: column[keep] for name, column in columns.items()}),
        mixed[keep],
        bool(keep.any() and final[keep][-1] and not left_out),
        (int(begin[lacking[0]]), int(quarters_end[lacking[-1]])) if len(lacking) else None,
    )


# --- longer candles built from them -------------------------------------------------------------------------------------


class MarketBuilt(NamedTuple):
    frame: pd.DataFrame
    partial: bool  # the first candle lacks its beginning: the history starts inside it
    mixed: np.ndarray  # True: one of the candles it was built from is mixed


def market_resample(
    rows: pd.DataFrame,
    source_timeframe: str,
    target_timeframe: str,
    *,
    mixed: np.ndarray | None = None,
    history_starts: bool = False,
) -> MarketBuilt:
    """Longer candles from market candles, by the rules of ``core.candles.resample`` applied to market time.

    A candle is complete when the candles in it cover all of its market time; closed hours inside it are not
    missing. One over a real hole is left out, the newest is kept while it forms, and the first is kept as partial
    when ``history_starts``. On a stretch without closed hours the result is ``resample``'s own.
    """
    if not cd.can_resample(source_timeframe, target_timeframe):
        raise ValueError(f"cannot build {target_timeframe} candles from {source_timeframe}")
    if rows.empty:
        return MarketBuilt(cd.validate(rows, target_timeframe), False, np.zeros(0, dtype=bool))
    times = rows["time"].to_numpy(dtype=np.int64)
    ends = _following(times, source_timeframe)
    bucket = cd.opens(rows["time"], target_timeframe).to_numpy()
    first = np.flatnonzero(np.concatenate([[True], bucket[1:] != bucket[:-1]]))
    stop = np.append(first[1:], len(times))
    begin = bucket[first]
    # Market time before the first candle of each bucket, inside its candles, and after the last one.
    unbroken = _each(np.add, open_seconds(times, ends), first, stop) == open_seconds(times[first], ends[stop - 1])
    from_open = open_seconds(begin, times[first]) == 0
    to_close = open_seconds(ends[stop - 1], _following(begin, target_timeframe)) == 0
    closed = unbroken & from_open & to_close & _each(np.logical_and, rows["closed"].to_numpy(dtype=bool), first, stop)
    keep = closed.copy()
    keep[-1] |= unbroken[-1] & from_open[-1]
    partial = False
    if history_starts and not keep[0] and unbroken[0] and (to_close[0] or len(first) == 1):
        keep[0], closed[0], partial = True, len(first) > 1, True

    volume = rows["volume"].reset_index(drop=True).groupby(np.repeat(np.arange(len(first)), stop - first)).sum(min_count=1)
    frame = pd.DataFrame({
        "time": begin[keep],
        "open": rows["open"].to_numpy()[first][keep],
        "high": _each(np.maximum, rows["high"].to_numpy(), first, stop)[keep],
        "low": _each(np.minimum, rows["low"].to_numpy(), first, stop)[keep],
        "close": rows["close"].to_numpy()[stop - 1][keep],
        "volume": volume.to_numpy()[keep],  # pandas' own sum, as in resample
        "closed": closed[keep],
    })  # fmt: skip
    held = np.zeros(len(first), dtype=bool) if mixed is None else _each(np.logical_or, np.asarray(mixed), first, stop)
    return MarketBuilt(frame, partial, held[keep])


def links(times: np.ndarray, timeframe: str) -> tuple[np.ndarray, np.ndarray]:
    """Two marks per candle: ``joined`` (only closed time lies between it and the one before it) and ``gap``
    (market time is missing between them)."""
    times = np.asarray(times, dtype=np.int64)
    joined, gaps = np.zeros(len(times), dtype=bool), np.zeros(len(times), dtype=bool)
    if len(times) > 1:
        expected = _following(times[:-1], timeframe)
        gaps[1:] = open_seconds(expected, times[1:]) > 0
        joined[1:] = (times[1:] != expected) & ~gaps[1:]
    return joined, gaps
