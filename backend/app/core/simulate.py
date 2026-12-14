"""Simulated outcome of a sent signal on the feed's candles ("Симуляц").

This is a simulated trade on the price feed's M15 candles, not the owner's
trade and not a broker fill. It answers: would a limit order in the entry
zone have filled while the signal was valid, and if so, which exit came
first?

- Entry window: candles that open in ``[signal_time, expires_at)``. Nothing
  before ``signal_time`` is looked at, so a move before the signal counts for
  nothing. With ``entry_from`` (a signal announced late) the window starts
  there instead: nothing that traded before the order existed fills it.
- Entry:the first window candle whose range touches the zone. It fills at
  the candle's open when the open is inside the zone, otherwise at the zone
  edge the price reached first coming from the open.
- Levels: ``sl_distance`` and ``tp_distance`` are applied to the fill price
  (plan section 5.3), not to the reference entry.
- Exit: the first touch of SL or TP; a candle that opens beyond a level exits
  at its open. When neither is touched within ``MAX_HOLD_CANDLES`` candles,
  counted from the entry candle, the trade exits at that candle's close.
- Order inside one M15 candle: when it matters and the candle cannot tell
  (the fill and a level, or SL and TP), the M1 candles of that candle are
  replayed. When they are missing, do not cover the 15 minutes, disagree with
  the M15 candle, or one M1 candle again holds both events, the trade is
  ``uncertain``. Nothing is decided by convention ("SL first" is gone here;
  ``filters.outcome`` keeps it for the old reference display).
- A missing M15 candle while the outcome is still open makes it
  ``uncertain`` too: the price may have touched a level inside it. With
  ``now`` given, a window that is over by ``now`` while some of its candles
  are missing at the end of the frame is ``uncertain`` as well, never
  ``pending_entry`` (pending means the window is still open). Without
  ``now`` the end of the candles is the end of the data, as in a history run.
  A ``missing_candles`` result is not final: run ``simulate`` again when the
  candles arrive.
- Costs are round trip in price units: spread + 2 x slippage + commission.
  Net R = (signed move from fill to exit - costs) / sl_distance.

``MAX_HOLD_CANDLES`` and ``BREAKEVEN_R`` are proposed values, fixed before
any measurement; they are not tuned on results.

Pure: no clock, no I/O. The caller passes the candles, the costs, the M1
lookup and, if wanted, the time up to which candles count (``now``).
Times are UTC Unix seconds.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any, Callable, Iterable, NamedTuple, Union

import pandas as pd

from backend.app.core.signal import BUY, SELL, SignalResult

BAR_SECONDS = 900  # M15: the signal candles
FINE_SECONDS = 60  # M1: only to settle the order of events inside one M15 candle
MAX_HOLD_CANDLES = 96  # 24 h; proposed value
BREAKEVEN_R = 0.05  # |net R| up to this is breakeven; proposed value

# States
PENDING_ENTRY = "pending_entry"  # window still open (by ``now``, or in the candles given), no entry yet
NO_ENTRY = "no_entry"  # the window passed without a touch of the zone
OPEN = "open"  # entered, no exit yet
WIN = "win"
LOSS = "loss"
BREAKEVEN = "breakeven"
UNCERTAIN = "uncertain"  # the candles cannot decide (Тодорхойгүй)
STATES = (PENDING_ENTRY, NO_ENTRY, OPEN, WIN, LOSS, BREAKEVEN, UNCERTAIN)
CLOSED_STATES = (WIN, LOSS, BREAKEVEN)

# Exit reasons
EXIT_TP = "tp"
EXIT_SL = "sl"
EXIT_TIME = "time"

# Which candles settled the result
BY_M15 = "M15"
BY_M1 = "M1"

# Why a result is uncertain
NO_FINE_DATA = "no_fine_data"  # order unknown in the M15 candle and no M1 candles were given
FINE_INCOMPLETE = "fine_incomplete"  # the M1 candles do not cover the 15 minutes
FINE_MISMATCH = "fine_mismatch"  # the M1 candles do not add up to the M15 candle
FINE_TIE = "fine_tie"  # one M1 candle again holds two competing events
MISSING_CANDLES = "missing_candles"  # an M15 candle is missing while the outcome is open (also: window over by now)

FineLookup = Callable[[int, int], Union[pd.DataFrame, None]]
"""``(start, end) -> M1 candles with open time in [start, end)``, or None when there are none."""

_PRICE_TOLERANCE = 1e-6  # M1 candles must add up to the M15 candle within this


@dataclass(frozen=True)
class Costs:
    """Trading costs in price units. ``slippage`` is per side, the others round trip."""

    spread: float = 0.0
    slippage: float = 0.0
    commission: float = 0.0

    def __post_init__(self) -> None:
        for name in ("spread", "slippage", "commission"):
            value = getattr(self, name)
            if not math.isfinite(value) or value < 0:
                raise ValueError(f"{name} must be a finite, non-negative price amount, got {value!r}")

    @property
    def round_trip(self) -> float:
        return self.spread + 2 * self.slippage + self.commission


@dataclass(frozen=True)
class SimSignal:
    """What the simulator needs from a sent signal."""

    side: str  # BUY or SELL
    signal_time: int  # close of the signal candle = open of the next candle
    entry: float  # reference price; the zone, not this, decides the fill
    zone_low: float
    zone_high: float
    sl_distance: float
    tp_distance: float
    expires_at: int  # signal_time + valid_bars * 900
    signal_id: str | None = None
    entry_until: float | None = None  # an earlier cancellation of an outstanding order, exclusive UTC seconds

    def __post_init__(self) -> None:
        if self.side not in (BUY, SELL):
            raise ValueError(f"side must be BUY or SELL, got {self.side!r}")
        prices = (self.entry, self.zone_low, self.zone_high, self.sl_distance, self.tp_distance)
        if not all(math.isfinite(value) for value in prices):
            raise ValueError("prices and distances must be finite")
        if self.zone_low > self.zone_high:
            raise ValueError("zone_low must not be above zone_high")
        if self.sl_distance <= 0 or self.tp_distance <= 0:
            raise ValueError("sl_distance and tp_distance must be positive")
        if self.expires_at <= self.signal_time:
            raise ValueError("expires_at must be after signal_time")
        if self.entry_until is not None and not math.isfinite(self.entry_until):
            raise ValueError("entry_until must be finite")

    @classmethod
    def from_result(cls, result: SignalResult, signal_id: str | None = None) -> SimSignal:
        """The simulator's input from a BUY or SELL of ``signal.evaluate``."""
        levels = result.levels
        if result.signal not in (BUY, SELL) or levels is None:
            raise ValueError("only a BUY or SELL with levels can be simulated")
        if result.signal_time is None or result.expires_at is None:
            raise ValueError("the signal needs signal_time and expires_at")
        return cls(
            side=result.signal,
            signal_time=result.signal_time,
            entry=levels.entry,
            zone_low=levels.zone_low,
            zone_high=levels.zone_high,
            sl_distance=levels.sl_distance,
            tp_distance=levels.tp_distance,
            expires_at=result.expires_at,
            signal_id=signal_id,
        )


@dataclass(frozen=True)
class SimResult:
    """One simulated outcome. Fields that do not apply to the state are None."""

    signal_id: str | None
    side: str
    signal_time: int
    expires_at: int
    state: str
    fill_price: float | None = None
    fill_time: int | None = None  # open time of the candle that filled (M1 when refined)
    stop_loss: float | None = None  # fill - sl_distance for BUY, fill + sl_distance for SELL
    take_profit: float | None = None
    exit_price: float | None = None
    exit_time: int | None = None  # tp / sl: open time of the touching candle; time: the close
    exit_reason: str | None = None  # tp, sl or time
    gross_r: float | None = None
    net_r: float | None = None
    costs: float = 0.0  # round-trip costs used, price units
    resolved_by: str | None = None  # M15 or M1; None while pending and when uncertain
    uncertain_reason: str | None = None
    uncertain_time: int | None = None  # open time of the candle that could not be settled

    def to_dict(self) -> dict[str, Any]:
        """Plain, JSON-serializable form."""
        return asdict(self)


@dataclass(frozen=True)
class SimStats:
    """Counts and rates of simulated outcomes for one filter.

    The count of open trades is the attribute ``open_trades`` (core/ may not
    use the name ``open``); in ``to_dict`` every count is keyed by its state
    name, so it is ``"open"`` there.
    """

    total: int
    pending_entry: int
    no_entry: int
    open_trades: int
    win: int
    loss: int
    breakeven: int
    uncertain: int
    n_closed: int  # win + loss + breakeven: the denominator of win_rate and avg_net_r
    win_rate: float | None  # win / n_closed
    avg_net_r: float | None  # mean net R over the same trades
    no_entry_share: float | None  # no_entry / (total - pending_entry)

    def count(self, state: str) -> int:
        """The count of one state, by its state name."""
        if state not in STATES:
            raise ValueError(f"unknown state {state!r}")
        return getattr(self, "open_trades" if state == OPEN else state)

    def to_dict(self) -> dict[str, Any]:
        """Plain, JSON-serializable form; counts are keyed by state name."""
        data = asdict(self)
        data[OPEN] = data.pop("open_trades")
        return data


class _Bar(NamedTuple):
    time: int
    open_price: float
    high: float
    low: float
    close: float


@dataclass(frozen=True)
class _Position:
    fill_price: float
    fill_time: int
    entry_bar: int  # open time of the M15 candle of the entry
    stop_loss: float
    take_profit: float


class _Ambiguous:
    """The candle cannot tell the order of two events."""


AMBIGUOUS = _Ambiguous()
_Exit = tuple[str, float]  # reason, price
_Event = Union[_Exit, _Ambiguous, None]


# --- one candle -----------------------------------------------------------


def grade(net_r: float) -> str:
    """win, loss or breakeven by net R."""
    if net_r > BREAKEVEN_R:
        return WIN
    if net_r < -BREAKEVEN_R:
        return LOSS
    return BREAKEVEN


def _direction(side: str) -> float:
    return 1.0 if side == BUY else -1.0


def _levels(signal: SimSignal, fill: float) -> tuple[float, float]:
    d = _direction(signal.side)
    return fill - d * signal.sl_distance, fill + d * signal.tp_distance


def exit_in_bar(side: str, stop_loss: float, take_profit: float, bar: _Bar) -> _Event:
    """The exit in a candle when the position was already open at its open."""
    d = _direction(side)
    if (bar.open_price - stop_loss) * d <= 0:
        return EXIT_SL, bar.open_price  # opened at or beyond the stop
    if (bar.open_price - take_profit) * d >= 0:
        return EXIT_TP, bar.open_price
    sl_hit = bar.low <= stop_loss if side == BUY else bar.high >= stop_loss
    tp_hit = bar.high >= take_profit if side == BUY else bar.low <= take_profit
    if sl_hit and tp_hit:
        return AMBIGUOUS
    if sl_hit:
        return EXIT_SL, stop_loss
    if tp_hit:
        return EXIT_TP, take_profit
    return None


def _exit_after_fill(side: str, fill: float, stop_loss: float, take_profit: float, bar: _Bar) -> _Event:
    """The exit in the candle that filled at ``fill``, reached from the candle's open.

    A level on the far side of the fill from the open is reached only after
    the fill. A level on the open's side may have been touched before the
    fill; it counts only when the candle closed at or beyond it, because the
    price then went from the fill to the level later on.
    """
    if bar.open_price == fill:
        return exit_in_bar(side, stop_loss, take_profit, bar)
    came_from = 1.0 if bar.open_price > fill else -1.0

    def after_fill(level: float) -> bool | None:
        if not bar.low <= level <= bar.high:
            return False
        if (level - fill) * came_from < 0 or (bar.close - level) * came_from >= 0:
            return True
        return None  # unknown

    sl, tp = after_fill(stop_loss), after_fill(take_profit)
    if sl is False and tp is False:
        return None
    if sl is True and tp is False:
        return EXIT_SL, stop_loss
    if tp is True and sl is False:
        return EXIT_TP, take_profit
    return AMBIGUOUS


def _entry_in_bar(signal: SimSignal, bar: _Bar) -> tuple[float, _Event] | None:
    """The fill in this candle and the exit after it, or None when the zone is not touched."""
    if bar.low > signal.zone_high or bar.high < signal.zone_low:
        return None
    fill = min(max(bar.open_price, signal.zone_low), signal.zone_high)
    stop_loss, take_profit = _levels(signal, fill)
    return fill, _exit_after_fill(signal.side, fill, stop_loss, take_profit, bar)


def _open(signal: SimSignal, fill: float, fill_time: int, entry_bar: int) -> _Position:
    stop_loss, take_profit = _levels(signal, fill)
    return _Position(fill, fill_time, entry_bar, stop_loss, take_profit)


# --- candles --------------------------------------------------------------


def _bars(candles: pd.DataFrame, start: int, now: int | None) -> list[_Bar]:
    """Closed M15 candles from ``start`` on (and closed by ``now``), checked for order and grid."""
    missing = [c for c in ("time", "open", "high", "low", "close") if c not in candles.columns]
    if missing:
        raise ValueError(f"candles are missing columns: {', '.join(missing)}")
    frame = candles
    if "closed" in frame.columns:
        frame = frame[frame["closed"].astype(bool)]
    frame = frame[frame["time"].astype("int64") >= start]
    if now is not None:
        frame = frame[frame["time"].astype("int64") + BAR_SECONDS <= now]
    bars = [
        _Bar(int(t), float(o), float(h), float(low), float(c))
        for t, o, h, low, c in zip(frame["time"], frame["open"], frame["high"], frame["low"], frame["close"])
    ]
    for earlier, later in zip(bars, bars[1:]):
        if later.time <= earlier.time:
            raise ValueError("candles must be strictly increasing in time (oldest first)")
    if any((bar.time - start) % BAR_SECONDS for bar in bars):
        raise ValueError("candle times must lie on the M15 grid of the signal time")
    return bars


def _fine_bars(fine: FineLookup | None, bar: _Bar) -> tuple[list[_Bar], str | None]:
    """The M1 candles of one M15 candle, or the reason they cannot settle it."""
    end = bar.time + BAR_SECONDS
    found = fine(bar.time, end) if fine is not None else None
    if found is None or found.empty:
        return [], NO_FINE_DATA
    if "closed" in found.columns:
        found = found[found["closed"].astype(bool)]
    found = found[(found["time"] >= bar.time) & (found["time"] < end)].sort_values("time")
    expected = list(range(bar.time, end, FINE_SECONDS))
    if [int(t) for t in found["time"]] != expected:
        return [], FINE_INCOMPLETE
    bars = [
        _Bar(int(t), float(o), float(h), float(low), float(c))
        for t, o, h, low, c in zip(found["time"], found["open"], found["high"], found["low"], found["close"])
    ]
    total = (bars[0].open_price, max(b.high for b in bars), min(b.low for b in bars), bars[-1].close)
    if not all(
        math.isclose(a, b, rel_tol=0.0, abs_tol=_PRICE_TOLERANCE)
        for a, b in zip(total, (bar.open_price, bar.high, bar.low, bar.close))
    ):
        return [], FINE_MISMATCH
    return bars, None


def _replay_fine(
    signal: SimSignal, position: _Position | None, bars: list[_Bar], entry_bar: int
) -> tuple[_Position | None, tuple[str, float, int] | None, int | None]:
    """Replay one M15 candle on its M1 candles: (position, exit, time of a tie)."""
    for bar in bars:
        if position is None:
            if signal.entry_until is not None and bar.time >= signal.entry_until:
                break
            step = _entry_in_bar(signal, bar)
            if step is None:
                continue
            # A wick inside the minute of cancellation has no timestamp. An opening
            # trade in the zone is known to have happened before the cancellation.
            if (signal.entry_until is not None and signal.entry_until < bar.time + FINE_SECONDS
                    and not signal.zone_low <= bar.open_price <= signal.zone_high):
                return None, None, bar.time
            fill, event = step
            position = _open(signal, fill, bar.time, entry_bar)
        else:
            event = exit_in_bar(signal.side, position.stop_loss, position.take_profit, bar)
        if isinstance(event, _Ambiguous):
            return position, None, bar.time
        if event is not None:
            return position, (event[0], event[1], bar.time), None
    return position, None, None


# --- the simulation -------------------------------------------------------


def _record(
    signal: SimSignal,
    costs: Costs,
    state: str,
    position: _Position | None = None,
    *,
    resolved_by: str | None = None,
    uncertain: tuple[str, int] | None = None,
) -> SimResult:
    return SimResult(
        signal_id=signal.signal_id,
        side=signal.side,
        signal_time=signal.signal_time,
        expires_at=signal.expires_at,
        state=state,
        fill_price=None if position is None else position.fill_price,
        fill_time=None if position is None else position.fill_time,
        stop_loss=None if position is None else position.stop_loss,
        take_profit=None if position is None else position.take_profit,
        costs=costs.round_trip,
        resolved_by=resolved_by,
        uncertain_reason=None if uncertain is None else uncertain[0],
        uncertain_time=None if uncertain is None else uncertain[1],
    )


def _closed(
    signal: SimSignal, costs: Costs, position: _Position, exit_: tuple[str, float, int], resolved_by: str
) -> SimResult:
    reason, price, time = exit_
    move = _direction(signal.side) * (price - position.fill_price)
    net_r = (move - costs.round_trip) / signal.sl_distance
    base = _record(signal, costs, grade(net_r), position, resolved_by=resolved_by)
    return SimResult(
        **{
            **asdict(base),
            "exit_price": price,
            "exit_time": time,
            "exit_reason": reason,
            "gross_r": move / signal.sl_distance,
            "net_r": net_r,
        }
    )


def advance_minute(
    signal: SimSignal, previous: SimResult, candle: tuple[int, float, float, float, float],
    costs: Costs, *, missing_at: int | None = None,
) -> tuple[SimResult, bool]:
    """Advance one chart paper position on a closed M1 candle; the bool releases its slot.

    A gap or unknowable order of touches freezes the outcome as uncertain. Later
    price evidence can still prove every possible position is closed, without
    assigning a guessed exit price or profit.
    """
    bar = _Bar(*candle)
    position = None
    if previous.fill_price is not None and previous.fill_time is not None:
        position = _open(signal, previous.fill_price, previous.fill_time, previous.fill_time)
    if missing_at is not None and previous.state != UNCERTAIN:
        previous = _record(signal, costs, UNCERTAIN, position, uncertain=(MISSING_CANDLES, missing_at))
    if previous.state == UNCERTAIN:
        if position is not None:
            low, high = sorted((position.stop_loss, position.take_profit))
            return previous, bar.low <= low or bar.high >= high
        # A fill inside an absent candle could have been anywhere in the zone.
        low = signal.zone_low - (signal.sl_distance if signal.side == BUY else signal.tp_distance)
        high = signal.zone_high + (signal.tp_distance if signal.side == BUY else signal.sl_distance)
        return previous, bar.time >= signal.expires_at and (bar.low <= low or bar.high >= high)
    if position is None:
        step = _entry_in_bar(signal, bar) if bar.time < signal.expires_at else None
        if step is None:
            if bar.time + FINE_SECONDS >= signal.expires_at:
                return _record(signal, costs, NO_ENTRY, resolved_by=BY_M1), True
            return previous, False
        fill, event = step
        position = _open(signal, fill, bar.time, bar.time)
    else:
        event = exit_in_bar(signal.side, position.stop_loss, position.take_profit, bar)
    if event is AMBIGUOUS:
        low, high = sorted((position.stop_loss, position.take_profit))
        certain_exit = (bar.low <= low and bar.high >= high) or bar.close <= low or bar.close >= high
        return _record(signal, costs, UNCERTAIN, position, uncertain=(FINE_TIE, bar.time)), certain_exit
    if event is not None:
        return _closed(signal, costs, position, (event[0], event[1], bar.time), BY_M1), True
    if previous.state == OPEN:
        return previous, False
    return _record(signal, costs, OPEN, position, resolved_by=BY_M1), False


def reprice(result: SimResult, costs: Costs, sl_distance: float) -> SimResult:
    """The same outcome at other costs: net R and the win / loss / breakeven grade of a closed trade
    from its gross R, the costs field of any other state. The fill and the exit stay as they are (the
    costs never move the levels), so this equals simulating again at the new costs."""
    if not (math.isfinite(sl_distance) and sl_distance > 0):
        raise ValueError("sl_distance must be a finite, positive distance")
    if result.state in CLOSED_STATES and result.gross_r is not None:
        net_r = result.gross_r - costs.round_trip / sl_distance
        return SimResult(**{**asdict(result), "state": grade(net_r), "net_r": net_r, "costs": costs.round_trip})
    return SimResult(**{**asdict(result), "costs": costs.round_trip})


def _entry_start(signal: SimSignal, entry_from: int | float | None) -> int | None:
    """``entry_from`` as a whole second (rounded up: an order placed at 75.3 s misses the minute that
    opened at 60 s), or None when it changes nothing (at or before ``signal_time``)."""
    if entry_from is None:
        return None
    value = float(entry_from)
    if not math.isfinite(value):
        raise ValueError("entry_from must be a finite time")
    start = math.ceil(value)
    return start if start > signal.signal_time else None


def simulate(
    signal: SimSignal,
    candles: pd.DataFrame,
    costs: Costs | None = None,
    *,
    fine: FineLookup | None = None,
    now: int | None = None,
    entry_from: int | None = None,
) -> SimResult:
    """Simulate the signal on closed M15 candles (columns time, open, high, low, close[, closed]).

    Candles before ``signal_time`` are dropped, and so are candles not closed
    by ``now`` when it is given. ``fine`` is asked for M1 candles only for a
    candle whose order of events matters and is unknown.

    ``entry_from`` (UTC seconds, e.g. when a late signal was announced): the order exists only from
    then on. Entry-window candles must also open at or after it: M15 candles that end by then are
    skipped (a missing one there changes nothing), and in the M15 candle that holds it a touch of
    the zone is settled with its M1 candles that open at or after ``entry_from`` (the minutes before
    are skipped); without them the outcome is ``uncertain``, never a guessed fill. ``entry_from`` at
    or after ``expires_at`` is ``no_entry``. None, or a time at or before ``signal_time``, changes
    nothing.

    An earlier ``signal.entry_until`` cancels an unfilled order at that instant. Inside a minute,
    a wick alone cannot establish a fill before cancellation. Existing fills can exit normally.
    """
    return _simulate(signal, candles, costs or Costs(), fine, now, entry_from, time_exit=True)


def simulate_until_level(
    signal: SimSignal, candles: pd.DataFrame, costs: Costs, *, now: int, fine: FineLookup | None = None,
    entry_from: int | None = None, previous: SimResult | None = None,
) -> SimResult:
    """Chart position: continue through the journal's time stop until the first TP/SL.

    Reuse known fills and exits (including M1-resolved ones) when they have been observed by
    ``now``. A journal time exit proves the trade was open right up to the end of that candle.
    """
    if (previous is not None and previous.fill_time is not None and entry_from is not None
            and previous.fill_time < entry_from):
        previous = None  # legacy outcome that filled before the order was dispatched
    if previous is not None:
        if previous.state == NO_ENTRY and signal.expires_at <= now:
            return reprice(previous, costs, signal.sl_distance)
        if previous.exit_reason in (EXIT_SL, EXIT_TP) and previous.exit_time is not None:
            if (previous.exit_time // BAR_SECONDS + 1) * BAR_SECONDS <= now:
                return reprice(previous, costs, signal.sl_distance)
        if previous.fill_time is not None and previous.fill_price is not None:
            fill_bar = previous.fill_time // BAR_SECONDS * BAR_SECONDS
            start = fill_bar + BAR_SECONDS if previous.state == OPEN else None
            if previous.exit_reason == EXIT_TIME:
                start = previous.exit_time
            if start is not None and start <= now:
                position = _open(signal, previous.fill_price, previous.fill_time, fill_bar)
                return _simulate(signal, candles, costs, fine, now, entry_from, time_exit=False,
                                 position=position, resume_at=start, used_fine=previous.resolved_by == BY_M1)
    result = _simulate(signal, candles, costs, fine, now, entry_from, time_exit=False)
    # An older candle needed to reproduce the recorded uncertain fill may have left the feed buffer.
    if (result.state == UNCERTAIN and result.uncertain_reason == MISSING_CANDLES and previous is not None
            and previous.state == UNCERTAIN and previous.uncertain_time is not None
            and (previous.uncertain_time // BAR_SECONDS + 1) * BAR_SECONDS <= now
            and result.uncertain_time is not None and result.uncertain_time <= previous.uncertain_time):
        return reprice(previous, costs, signal.sl_distance)
    return result


def _simulate(
    signal: SimSignal, candles: pd.DataFrame, costs: Costs, fine: FineLookup | None, now: int | None,
    entry_from: int | None, *, time_exit: bool, position: _Position | None = None,
    resume_at: int | None = None, used_fine: bool = False,
) -> SimResult:
    entry_start = _entry_start(signal, entry_from)
    deadline = signal.expires_at if signal.entry_until is None else min(signal.entry_until, signal.expires_at)
    earliest = signal.signal_time if entry_start is None else entry_start
    if position is None and earliest >= deadline:
        return _record(signal, costs, NO_ENTRY, resolved_by=BY_M15)  # the order never existed while valid
    first_bar = signal.signal_time
    if entry_start is not None:
        first_bar += (entry_start - signal.signal_time) // BAR_SECONDS * BAR_SECONDS
    if resume_at is not None:
        first_bar = resume_at
    expected = first_bar

    for bar in _bars(candles, first_bar, now):
        if position is None and expected >= deadline:
            break
        if bar.time != expected:
            return _record(signal, costs, UNCERTAIN, position, uncertain=(MISSING_CANDLES, expected))
        expected += BAR_SECONDS

        partial = cut_inside = False
        if position is None:
            step = _entry_in_bar(signal, bar)
            if step is None:
                continue
            fill, event = step
            partial = entry_start is not None and bar.time < entry_start
            cut_inside = (signal.entry_until is not None and deadline < bar.time + BAR_SECONDS
                          and not signal.zone_low <= bar.open_price <= signal.zone_high)
            if partial or cut_inside:
                event = AMBIGUOUS  # only the minutes during which the order existed may fill it
            elif not isinstance(event, _Ambiguous):
                position = _open(signal, fill, bar.time, bar.time)
            exit_at = bar.time
        else:
            event = exit_in_bar(signal.side, position.stop_loss, position.take_profit, bar)
            exit_at = bar.time

        exit_: tuple[str, float, int] | None = None
        if isinstance(event, _Ambiguous):
            fine_bars, problem = _fine_bars(fine, bar)
            if problem is not None:
                known = position if position is not None or partial or cut_inside else _open(signal, fill, bar.time, bar.time)
                return _record(signal, costs, UNCERTAIN, known, uncertain=(problem, bar.time))
            used_fine = True
            if partial:
                fine_bars = [b for b in fine_bars if b.time >= entry_start]
            position, exit_, tie = _replay_fine(signal, position, fine_bars, bar.time)
            if tie is not None:
                return _record(signal, costs, UNCERTAIN, position, uncertain=(FINE_TIE, tie))
        elif event is not None:
            exit_ = (event[0], event[1], exit_at)

        resolved_by = BY_M1 if used_fine else BY_M15
        if position is not None and exit_ is not None:
            return _closed(signal, costs, position, exit_, resolved_by)
        if time_exit and position is not None and (bar.time - position.entry_bar) // BAR_SECONDS + 1 >= MAX_HOLD_CANDLES:
            return _closed(signal, costs, position, (EXIT_TIME, bar.close, bar.time + BAR_SECONDS), resolved_by)

    resolved_by = BY_M1 if used_fine else BY_M15
    if position is not None:
        return _record(signal, costs, OPEN, position, resolved_by=resolved_by)
    if expected >= deadline:
        return _record(signal, costs, NO_ENTRY, resolved_by=resolved_by)
    if now is not None and now >= deadline:
        # The window is over by ``now`` but its last candles are not there (the feed
        # was down, or the frame stops early): a touch in them cannot be ruled out.
        return _record(signal, costs, UNCERTAIN, uncertain=(MISSING_CANDLES, expected))
    return _record(signal, costs, PENDING_ENTRY)


# --- statistics -----------------------------------------------------------


def summarize(
    records: Iterable[SimResult],
    *,
    start: int | None = None,
    end: int | None = None,
    side: str | None = None,
) -> SimStats:
    """Counts and rates for the records whose ``signal_time`` is in ``[start, end)`` and side matches.

    ``side`` None means both. A ``signal_id`` is counted once: its last
    record wins. Uncertain, open, pending and no-entry records never enter
    the win rate or the average R.
    """
    if side not in (None, BUY, SELL):
        raise ValueError(f"side must be BUY, SELL or None, got {side!r}")
    by_id: dict[object, SimResult] = {}
    for index, record in enumerate(records):
        key = ("id", record.signal_id) if record.signal_id is not None else ("row", index)
        by_id.pop(key, None)
        by_id[key] = record
    chosen = [
        r
        for r in by_id.values()
        if (start is None or r.signal_time >= start)
        and (end is None or r.signal_time < end)
        and (side is None or r.side == side)
    ]
    counts = {state: sum(1 for r in chosen if r.state == state) for state in STATES}
    closed = [r.net_r for r in chosen if r.state in CLOSED_STATES and r.net_r is not None]
    n_closed = counts[WIN] + counts[LOSS] + counts[BREAKEVEN]
    decided = len(chosen) - counts[PENDING_ENTRY]
    return SimStats(
        total=len(chosen),
        pending_entry=counts[PENDING_ENTRY],
        no_entry=counts[NO_ENTRY],
        open_trades=counts[OPEN],
        win=counts[WIN],
        loss=counts[LOSS],
        breakeven=counts[BREAKEVEN],
        uncertain=counts[UNCERTAIN],
        n_closed=n_closed,
        win_rate=counts[WIN] / n_closed if n_closed else None,
        avg_net_r=sum(closed) / len(closed) if closed else None,
        no_entry_share=counts[NO_ENTRY] / decided if decided else None,
    )
