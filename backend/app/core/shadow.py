"""Shadow variants: other exit levels for the same sent signals, measured and never announced.

A shadow variant takes a signal exactly as it was sent (side, signal time,
entry zone, validity, stop distance) and only moves the take-profit, as a
multiple of the signal's own ATR. Its outcome is simulated by
``core.simulate.simulate`` with the same costs and the same M1 settlement of
a candle that holds two events as the live rule's outcome, so the two can be
compared on exactly the same signals.

E1 is the variant of the pre-registered rule search of 2026-11-24
(docs/reports/2026-11-24-signal-research.md): TP 3.0 x ATR, SL 1.5 x ATR (the
live rule's stop). It had the best out-of-sample average of the candidates
and still failed the search's test, so it is only observed on new data: it
never creates, changes, blocks or announces a signal.

Pure: no clock, no I/O.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

from backend.app.core.simulate import SimSignal

_SL_TOLERANCE = 1e-6  # relative: the signal's stop must be sl_atr x ATR within this


@dataclass(frozen=True)
class ShadowVariant:
    """A take-profit at ``tp_atr`` x ATR; the stop stays the sent signal's (``sl_atr`` x ATR)."""

    name: str
    tp_atr: float
    sl_atr: float

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("a shadow variant needs a name")
        for value in (self.tp_atr, self.sl_atr):
            if not math.isfinite(value) or value <= 0:
                raise ValueError("tp_atr and sl_atr must be finite and positive")


E1 = ShadowVariant(name="E1", tp_atr=3.0, sl_atr=1.5)
VARIANTS = (E1,)


def shadow_signal(signal: SimSignal, atr: float, variant: ShadowVariant) -> SimSignal:
    """The same signal with the variant's take-profit distance (``tp_atr`` x ``atr``).

    Everything else is the signal's own: side, times, entry zone, validity and the stop distance.
    The stop must be the variant's ``sl_atr`` x ``atr`` (the live rule's stop); a signal written with
    another stop or without a usable ATR is refused, so a shadow outcome is never computed on levels
    that are not the variant's.
    """
    if atr is None or not math.isfinite(atr) or atr <= 0:
        raise ValueError("the signal needs a finite, positive ATR")
    expected_sl = variant.sl_atr * atr
    if abs(signal.sl_distance - expected_sl) > _SL_TOLERANCE * max(1.0, expected_sl):
        raise ValueError(
            f"the signal's stop distance {signal.sl_distance!r} is not {variant.sl_atr} x ATR ({expected_sl!r})"
        )
    shadow_id = None if signal.signal_id is None else f"{signal.signal_id}:{variant.name}"
    return replace(signal, tp_distance=variant.tp_atr * atr, signal_id=shadow_id)
