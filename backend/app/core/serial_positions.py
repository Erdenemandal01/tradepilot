"""Select one M15 signal at a time for the chart's TP/SL-only simulation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

import pandas as pd

from backend.app.core import simulate as sim
from backend.app.core.signal import BUY, CONDITION_IDS


@dataclass(frozen=True)
class PositionCandidate:
    signal: sim.SimSignal
    score: int | None
    outcome: sim.SimResult | None = None
    entry_from: int | None = None


def _uncertain_release(signal: sim.SimSignal, outcome: sim.SimResult, bars: pd.DataFrame) -> int | None:
    """First close proving no possible position is still open, without inventing its P&L."""
    if outcome.uncertain_time is None:
        return None
    unclear_bar = outcome.uncertain_time // sim.BAR_SECONDS * sim.BAR_SECONDS
    if outcome.fill_time is None or outcome.stop_loss is None or outcome.take_profit is None:
        # A missing bar or late dispatch could have filled anywhere inside the zone.
        # After expiry a move beyond *all* possible stops or targets settles occupancy.
        first = max(signal.expires_at, unclear_bar)
        low = signal.zone_low - (signal.sl_distance if signal.side == BUY else signal.tp_distance)
        high = signal.zone_high + (signal.tp_distance if signal.side == BUY else signal.sl_distance)
    else:
        low, high = sorted((outcome.stop_loss, outcome.take_profit))
        fill_bar = outcome.fill_time // sim.BAR_SECONDS * sim.BAR_SECONDS
        if outcome.uncertain_reason == sim.FINE_TIE and outcome.fill_time < outcome.uncertain_time:
            # A later minute touched both levels of a position already open at its start.
            return unclear_bar + sim.BAR_SECONDS
        first = max(unclear_bar, fill_bar + sim.BAR_SECONDS)
        # On the entry candle a touch might precede the fill. Both extremes surrounding the
        # fill guarantee an exit for a full-bar entry, even when its direction is unknowable.
        # A close beyond either barrier also proves an exit after any known fill in that bar.
        if unclear_bar == fill_bar:
            entry = bars[bars["time"] == fill_bar]
            if not entry.empty:
                bar = entry.iloc[0]
                both = bar["low"] <= low and bar["high"] >= high
                full_entry = outcome.fill_time == fill_bar
                if bar["close"] <= low or bar["close"] >= high or (both and full_entry):
                    return fill_bar + sim.BAR_SECONDS
    touched = bars[(bars["time"] >= first) & ((bars["low"] <= low) | (bars["high"] >= high))]
    return None if touched.empty else int(touched["time"].iloc[0]) + sim.BAR_SECONDS


def select_positions(
    candidates: Iterable[PositionCandidate], candles: pd.DataFrame, *, now: int,
    costs: sim.Costs | None = None, fine: sim.FineLookup | None = None,
) -> list[sim.SimResult]:
    """Return accepted signals oldest first. Suppressed signals are never queued.

    All five directional checks must agree before the signal reserves the slot. An unfilled
    order releases it at expiry. A filled order releases it at the close of the M15 candle
    in which a price exit became observable.
    This allows a fresh signal calculated at that very close. An unresolved position holds the
    slot through the end of the known data, including across a missing candle.
    """
    closed = candles[candles["time"].astype("int64") + sim.BAR_SECONDS <= now]
    if "closed" in closed.columns:
        closed = closed[closed["closed"].astype(bool)]
    costs = costs or sim.Costs()
    selected: list[sim.SimResult] = []
    free_at = 0
    for item in sorted(candidates, key=lambda c: (c.signal.signal_time, c.signal.signal_id or "", c.signal.side)):
        signal = item.signal
        if signal.signal_time > now:
            break
        if signal.signal_time < free_at:
            continue
        required_score = len(CONDITION_IDS) if signal.side == BUY else -len(CONDITION_IDS)
        if item.score != required_score:
            continue
        if item.entry_from is not None and (item.entry_from > now or item.entry_from >= signal.expires_at):
            continue  # not yet dispatched, or the order never existed while valid
        outcome = sim.simulate_until_level(signal, closed, costs, now=now, fine=fine,
                                           entry_from=item.entry_from, previous=item.outcome)
        selected.append(outcome)
        if outcome.exit_reason in (sim.EXIT_TP, sim.EXIT_SL) and outcome.exit_time is not None:
            free_at = (outcome.exit_time // sim.BAR_SECONDS + 1) * sim.BAR_SECONDS
        elif outcome.state == sim.NO_ENTRY:
            free_at = signal.expires_at
        elif outcome.state == sim.UNCERTAIN:
            release = _uncertain_release(signal, outcome, closed)
            if release is None:
                break
            free_at = release
        else:
            break
    return selected
