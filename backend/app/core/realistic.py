"""Additional outcome measures beside the stored simulated outcome («Илүү бодит нөхцөлөөр тооцвол»).

The stored outcome (core/simulate.py, the journal's ``signals`` row) assumes two things: the limit order works
from the second the signal candle closed (or from the decision of a row decided late), and the trade can fill,
exit and count toward the 24 h time exit on the feed's candles while gold is closed at the broker. These measures
drop one assumption, the other, or both, on the same signals and the same candles:

- ``react120``: the order works only from ``REACTION_SECONDS`` after the decision (a replay row: after the
  close of its candle, as if announced then), rounded up to a whole second; in effect from the first whole
  minute at or after that moment. Minutes before it never fill the order; without the M1 candles of that
  candle the result is ``uncertain``, never a guessed fill. Everything else is ``simulate`` itself.
- ``hours``: broker-hours settlement on a calendar given as ``closed(t)`` for the M15 candle that opens at t
  (the journal passes ``core.sessions.calendar_closed``; the calendar changes only on quarter hours). A closed
  candle neither fills nor exits the trade and does not count toward the 96 candles of the time exit; a candle
  that opens beyond the stop or the target exits at its open (so a loss can exceed 1 R and a gain the target);
  a missing closed candle changes nothing. The order's validity is never extended: closed window candles are
  lost to it. The order starts as the stored outcome's does (``late_entry_from``).
- ``react120_hours``: both together.

Each measure is additional and labelled. It never replaces, changes or feeds the stored outcome, E1, S1,
chart positions or anything announced; it is a simulation on the feed's prices, not a broker fill. ``paired``
compares a measure with the stored outcome on the same signals, where both are settled, and counts the rest by
reason; no interval is computed here.

Pure: no clock, no I/O. Times are UTC Unix seconds.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Callable, Sequence

import pandas as pd

from backend.app.core import simulate as sim

MEASURE_VERSION = 1  # any change of a rule or constant below needs a new version (stored measures are redone)
REACTION_SECONDS = 120  # owner question 1's default; fixed before any measured result was seen
REACT, HOURS, BOTH = "react120", "hours", "react120_hours"
MEASURES = (REACT, HOURS, BOTH)
SETTLED_STATES = (sim.WIN, sim.LOSS, sim.BREAKEVEN, sim.NO_ENTRY)
UNPAIRED_KEYS = ("main_uncertain", "main_unsettled", "measure_uncertain", "measure_unsettled")
ClosedAt = Callable[[float], bool]
"""``closed(t)``: whether the market is closed for the M15 candle that opens at ``t`` (UTC seconds)."""

_DECIDED_ORIGINS = ("live", "late")  # rows decided while the server ran: their decision time is known


@dataclass(frozen=True)
class HoursResult:
    """A broker-hours outcome and the closed M15 candles the open trade waited through."""

    result: sim.SimResult
    closed_candles_held: int


@dataclass(frozen=True)
class MeasureOutcome:
    """One measure of one signal. ``entry_from`` is the order start used (None: from the close);
    ``closed_candles_held`` is None for ``react120`` (no calendar)."""

    measure: str
    entry_from: int | None
    result: sim.SimResult
    closed_candles_held: int | None


def reaction_anchor(origin: str | None, signal_time: int, decided_at: float | None) -> float:
    """The moment the reaction time counts from: the decision of a live or late row (when it is a finite,
    positive time), else the close of the signal candle; never before the close."""
    anchor = float(signal_time)
    if origin in _DECIDED_ORIGINS and decided_at is not None:
        decided = float(decided_at)
        if math.isfinite(decided) and decided > 0:
            anchor = decided
    return max(anchor, float(signal_time))


def reaction_entry_from(
    origin: str | None, signal_time: int, decided_at: float | None, seconds: int = REACTION_SECONDS
) -> int:
    """The order start of ``react120``: the anchor plus ``seconds``, rounded up to a whole second."""
    wait = float(seconds)
    if not math.isfinite(wait) or wait < 0:
        raise ValueError(f"the reaction time must be a finite, non-negative number of seconds, got {seconds!r}")
    return int(math.ceil(reaction_anchor(origin, signal_time, decided_at) + wait))


def simulate_broker_hours(
    signal: sim.SimSignal,
    candles: pd.DataFrame,
    costs: sim.Costs | None = None,
    *,
    closed: ClosedAt,
    fine: sim.FineLookup | None = None,
    now: int | None = None,
    entry_from: int | float | None = None,
) -> HoursResult:
    """``simulate`` on broker hours: closed candles are skipped (see the module text).

    On a calendar that is never closed this is ``simulate`` exactly, with 0 candles held. The window,
    the fill, the levels from the fill, the M1 replay, ``entry_from`` and ``entry_until`` work as there.
    After the candles: a position is ``open``; a window whose remaining candles are all closed is
    ``no_entry``; a window over by ``now`` with an open candle missing is ``uncertain``
    (``missing_candles``, at that candle); else ``pending_entry``.
    """
    costs = costs or sim.Costs()
    step_seconds = sim.BAR_SECONDS
    entry_start = sim._entry_start(signal, entry_from)
    deadline = signal.expires_at if signal.entry_until is None else min(signal.entry_until, signal.expires_at)
    earliest = signal.signal_time if entry_start is None else entry_start
    if earliest >= deadline:
        return HoursResult(sim._record(signal, costs, sim.NO_ENTRY, resolved_by=sim.BY_M15), 0)
    first_bar = signal.signal_time
    if entry_start is not None:
        first_bar += (entry_start - signal.signal_time) // step_seconds * step_seconds
    expected = first_bar
    position = None
    used_fine = False
    held = 0  # closed candles waited through while the position was open
    counted = 0  # open candles of the position, from the entry candle on (the time exit counts these)

    for bar in sim._bars(candles, first_bar, now):
        while bar.time > expected and closed(expected) and not (position is None and expected >= deadline):
            if position is not None:
                held += 1  # a missing closed candle: nothing could happen in it
            expected += step_seconds
        if position is None and expected >= deadline:
            break
        if bar.time != expected:
            return HoursResult(
                sim._record(signal, costs, sim.UNCERTAIN, position, uncertain=(sim.MISSING_CANDLES, expected)), held
            )
        expected += step_seconds
        if closed(bar.time):
            if position is not None:
                held += 1
            continue

        # From here on: simulate's step for one candle, unchanged.
        partial = cut_inside = False
        fill = 0.0
        if position is None:
            step = sim._entry_in_bar(signal, bar)
            if step is None:
                continue
            fill, event = step
            partial = entry_start is not None and bar.time < entry_start
            cut_inside = (signal.entry_until is not None and deadline < bar.time + step_seconds
                          and not signal.zone_low <= bar.open_price <= signal.zone_high)
            if partial or cut_inside:
                event = sim.AMBIGUOUS  # only the minutes during which the order existed may fill it
            elif not isinstance(event, sim._Ambiguous):
                position = sim._open(signal, fill, bar.time, bar.time)
        else:
            event = sim.exit_in_bar(signal.side, position.stop_loss, position.take_profit, bar)

        exit_: tuple[str, float, int] | None = None
        if isinstance(event, sim._Ambiguous):
            fine_bars, problem = sim._fine_bars(fine, bar)
            if problem is not None:
                known = position if position is not None or partial or cut_inside else sim._open(signal, fill, bar.time, bar.time)
                return HoursResult(sim._record(signal, costs, sim.UNCERTAIN, known, uncertain=(problem, bar.time)), held)
            used_fine = True
            if partial:
                fine_bars = [b for b in fine_bars if b.time >= entry_start]
            position, exit_, tie = sim._replay_fine(signal, position, fine_bars, bar.time)
            if tie is not None:
                return HoursResult(sim._record(signal, costs, sim.UNCERTAIN, position, uncertain=(sim.FINE_TIE, tie)), held)
        elif event is not None:
            exit_ = (event[0], event[1], bar.time)

        resolved_by = sim.BY_M1 if used_fine else sim.BY_M15
        if position is not None and exit_ is not None:
            return HoursResult(sim._closed(signal, costs, position, exit_, resolved_by), held)
        if position is not None:
            counted += 1
            if counted >= sim.MAX_HOLD_CANDLES:
                time_exit = (sim.EXIT_TIME, bar.close, bar.time + step_seconds)
                return HoursResult(sim._closed(signal, costs, position, time_exit, resolved_by), held)

    resolved_by = sim.BY_M1 if used_fine else sim.BY_M15
    if position is not None:
        return HoursResult(sim._record(signal, costs, sim.OPEN, position, resolved_by=resolved_by), held)
    if expected >= deadline:
        return HoursResult(sim._record(signal, costs, sim.NO_ENTRY, resolved_by=resolved_by), held)
    t = expected
    while t < deadline and closed(t):  # a while loop: ``deadline`` can be a float (``entry_until``)
        t += step_seconds
    if t >= deadline:  # every remaining window candle is closed: the order can no longer fill
        return HoursResult(sim._record(signal, costs, sim.NO_ENTRY, resolved_by=resolved_by), held)
    if now is not None and now >= deadline:
        # The window is over by ``now`` but an open candle of it is not there: a touch cannot be ruled out.
        return HoursResult(sim._record(signal, costs, sim.UNCERTAIN, uncertain=(sim.MISSING_CANDLES, t)), held)
    return HoursResult(sim._record(signal, costs, sim.PENDING_ENTRY), held)


def measure_outcome(
    measure: str,
    signal: sim.SimSignal,
    candles: pd.DataFrame,
    costs: sim.Costs | None,
    *,
    origin: str | None,
    decided_at: float | None,
    late_entry_from: int | None,
    closed: ClosedAt,
    fine: sim.FineLookup | None = None,
    now: int | None = None,
) -> MeasureOutcome:
    """One measure of one signal: ``react120`` (``simulate`` from the reaction start), ``hours`` (broker hours from
    the stored outcome's start ``late_entry_from``) or ``react120_hours`` (broker hours from the reaction start)."""
    if measure == REACT:
        start = reaction_entry_from(origin, signal.signal_time, decided_at)
        result = sim.simulate(signal, candles, costs, fine=fine, now=now, entry_from=start)
        return MeasureOutcome(measure, start, result, None)
    if measure == HOURS:
        start = None if late_entry_from is None else int(late_entry_from)
    elif measure == BOTH:
        start = reaction_entry_from(origin, signal.signal_time, decided_at)
    else:
        raise ValueError(f"unknown measure {measure!r}; expected one of {MEASURES}")
    found = simulate_broker_hours(signal, candles, costs, closed=closed, fine=fine, now=now, entry_from=start)
    return MeasureOutcome(measure, start, found.result, found.closed_candles_held)


def paired(main: Sequence[sim.SimResult], measured: Sequence[sim.SimResult]) -> dict[str, Any]:
    """A measure beside the stored outcome on the same signals.

    Both lists hold the same signals (by ``signal_id``) in the same order; a measure not worked out (missing,
    another version) is passed as pending. A signal is paired when both states are settled (``SETTLED_STATES``);
    every other one is counted under the first reason that fits: ``main_uncertain``, ``main_unsettled`` (pending
    or open), ``measure_uncertain``, ``measure_unsettled``. Returns {"rows": paired count, "main": SimStats of the
    paired stored outcomes, "measure": SimStats of the paired measures, "unpaired": {reason: count}}.
    """
    main_ids = [r.signal_id for r in main]
    if main_ids != [r.signal_id for r in measured]:
        raise ValueError("the stored outcomes and the measures must hold the same signal ids in the same order")
    named = [i for i in main_ids if i is not None]
    if len(set(named)) != len(named):
        raise ValueError("a signal id is there twice")
    kept_main: list[sim.SimResult] = []
    kept_measure: list[sim.SimResult] = []
    unpaired = {key: 0 for key in UNPAIRED_KEYS}
    for a, b in zip(main, measured):
        if a.state in SETTLED_STATES and b.state in SETTLED_STATES:
            kept_main.append(a)
            kept_measure.append(b)
        elif a.state == sim.UNCERTAIN:
            unpaired["main_uncertain"] += 1
        elif a.state not in SETTLED_STATES:
            unpaired["main_unsettled"] += 1
        elif b.state == sim.UNCERTAIN:
            unpaired["measure_uncertain"] += 1
        else:
            unpaired["measure_unsettled"] += 1
    return {
        "rows": len(kept_main),
        "main": sim.summarize(kept_main).to_dict(),
        "measure": sim.summarize(kept_measure).to_dict(),
        "unpaired": unpaired,
    }
