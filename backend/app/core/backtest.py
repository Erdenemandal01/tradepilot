"""Phase 4 backtest engine: the historical test rules of docs/PLAN.md section 6.

This is a simulated trade on the price feed's candles ("Симуляц"): not the
owner's trade, not a broker fill. Past results do not prove future profit.

Rules (PLAN 6, with the levels of PLAN 5.3):

1. A signal is decided at the close of its signal candle (``signal_time``).
   Nothing before ``signal_time`` is read for its entry or its exit.
2. Entry at the OPEN of the next M15 candle, the one that opens at
   ``signal_time``. SL and TP are the signal's distances (1.5 x ATR and
   2.0 x ATR) applied to that fill price.
3. One position at a time. A signal decided while a position is open is
   skipped ("position open"): no reversal, no adding. The slot is free again
   from the close of the exit candle, so a signal decided at that close (its
   entry candle opens after the exit) can enter. The slot is checked at the
   open of the entry candle (the fill time): in the main rule that is the
   decision time itself; with ``delay_candles`` it is the delayed fill.
   If one candle touches both SL and TP, SL counts first. This holds for the
   entry candle too: its whole range comes after the fill at its open.
4. Costs: a round-trip cost in USD per ounce is subtracted from the price
   result. net R = ((exit - fill) x direction - cost) / R, with 1R = the SL
   distance. Costs never change which trades are taken.

Broker hours (``tradable``, from ``core.sessions``, an assumption): no entry
into a candle that is not open for its whole 15 minutes; such a signal is
skipped ("market closed at entry"), not carried to the reopen. While a
position is open, candles in closed hours trigger no exit. At any candle
whose open is already beyond a level (the first open candle after a closed
period, or a jump), a stop exits at that open (a gap loss, possibly worse
than -1R) and a target exits at the target price (conservative). Both are
flagged ``gap``; the outcome says which side.

There is no time exit (PLAN 6 has none). A position still open at the end
of the data is ``open`` and stays out of the closed metrics. Outcomes:
``tp`` (a win), ``sl`` (a loss, gap losses included). Win rate = wins / closed.

Sensitivity options (``EntryRule``), never part of the main result:
``delay_candles`` (enter at the open of a later M15 candle),
``delay_minutes`` (enter at the open of the M1 candle that many minutes
after the entry candle opens; the rest of that candle is followed on M1;
the entry candle's M1 candles must all be there and add up to it),
``zone_only`` (enter only when the fill is still inside the entry zone,
PLAN 5.3: do not chase), ``settle_with_m1`` (when one M15 candle touches
both levels, replay its M1 candles instead of counting SL first) and
``slot_at_decision`` (a comparison only: check the one-position slot at the
decision time instead of the fill time; it differs only with
``delay_candles``). Where M1 candles are needed and missing or do not add up
to the M15 candle, nothing is guessed: the fill is skipped as "not settled",
or the trade's outcome is ``not_settled``.

Pure: no clock, no I/O. Times are UTC Unix seconds.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any, Iterable, NamedTuple, Sequence

import numpy as np
import pandas as pd

from backend.app.core.signal import BUY, SELL

BAR_SECONDS = 900  # M15
FINE_SECONDS = 60  # M1

# Outcomes
TP = "tp"
SL = "sl"
OPEN_AT_END = "open"
NOT_SETTLED = "not_settled"
CLOSED_OUTCOMES = (TP, SL)

# Why a signal was not taken
SKIP_POSITION_OPEN = "position open"
SKIP_MARKET_CLOSED = "market closed at entry"
SKIP_OUTSIDE_ZONE = "outside entry zone at fill"
SKIP_NO_CANDLE = "no entry candle (end of data or hole)"
SKIP_FILL_NOT_SETTLED = "fill not settled (M1 candles missing)"
SKIP_FILL_MISMATCH = "fill not settled (M1 candles do not add up to the M15 candle)"
SKIP_REASONS = (
    SKIP_POSITION_OPEN, SKIP_MARKET_CLOSED, SKIP_OUTSIDE_ZONE, SKIP_NO_CANDLE, SKIP_FILL_NOT_SETTLED, SKIP_FILL_MISMATCH,
)  # fmt: skip

# Why an outcome could not be settled on M1
M1_MISSING = "m1_missing"
M1_MISMATCH = "m1_mismatch"
M1_TIE = "m1_tie"

_PRICE_TOLERANCE = 1e-6


@dataclass(frozen=True)
class BtSignal:
    """What the backtest needs from a sent signal."""

    signal_id: str
    side: str  # BUY or SELL
    signal_time: int  # close of the signal candle: the decision time
    entry: float  # reference price (signal close)
    zone_low: float
    zone_high: float
    sl_distance: float
    tp_distance: float

    def __post_init__(self) -> None:
        if self.side not in (BUY, SELL):
            raise ValueError(f"side must be BUY or SELL, got {self.side!r}")
        if not all(math.isfinite(v) for v in (self.entry, self.zone_low, self.zone_high, self.sl_distance, self.tp_distance)):
            raise ValueError("prices and distances must be finite")
        if self.sl_distance <= 0 or self.tp_distance <= 0:
            raise ValueError("sl_distance and tp_distance must be positive")
        if self.zone_low > self.zone_high:
            raise ValueError("zone_low must not be above zone_high")

    @property
    def direction(self) -> float:
        return 1.0 if self.side == BUY else -1.0


@dataclass(frozen=True)
class EntryRule:
    """How a signal enters. The default is PLAN 6 rule 2; the rest is for sensitivity checks."""

    delay_candles: int = 0
    delay_minutes: int = 0
    zone_only: bool = False
    settle_with_m1: bool = False
    slot_at_decision: bool = False  # comparison only: check the slot at the decision time, not at the fill

    def __post_init__(self) -> None:
        if self.delay_candles < 0 or not 0 <= self.delay_minutes < BAR_SECONDS // FINE_SECONDS:
            raise ValueError("delay_candles must be >= 0 and delay_minutes in [0, 15)")

    @property
    def label(self) -> str:
        parts = []
        if self.delay_candles:
            parts.append(f"+{self.delay_candles} candle")
        if self.delay_minutes:
            parts.append(f"+{self.delay_minutes} min")
        if not parts:
            parts.append("next open")
        if self.zone_only:
            parts.append("zone only")
        if self.settle_with_m1:
            parts.append("M1 settles ties")
        if self.slot_at_decision:
            parts.append("slot checked at decision")
        return ", ".join(parts)


class Bar(NamedTuple):
    time: int
    open_price: float
    high: float
    low: float
    close: float


@dataclass(frozen=True)
class Candles:
    """Closed candles as arrays, oldest first, with whether each is tradable (broker open)."""

    time: np.ndarray
    open_: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    tradable: np.ndarray
    seconds: int = BAR_SECONDS

    @classmethod
    def from_frame(cls, frame: pd.DataFrame, tradable: Sequence[bool] | None = None, seconds: int = BAR_SECONDS) -> Candles:
        if "closed" in frame.columns:
            frame = frame[frame["closed"].astype(bool)]
        times = frame["time"].to_numpy(dtype=np.int64)
        if len(times) > 1 and not (np.diff(times) > 0).all():
            raise ValueError("candles must be strictly increasing in time")
        mask = np.ones(len(times), dtype=bool) if tradable is None else np.asarray(tradable, dtype=bool)
        if len(mask) != len(times):
            raise ValueError("tradable must have one entry per candle")
        return cls(
            times,
            frame["open"].to_numpy(dtype=float),
            frame["high"].to_numpy(dtype=float),
            frame["low"].to_numpy(dtype=float),
            frame["close"].to_numpy(dtype=float),
            mask,
            seconds,
        )

    def __len__(self) -> int:
        return len(self.time)

    def index_at(self, t: int) -> int | None:
        i = int(np.searchsorted(self.time, t, side="left"))
        if i < len(self.time) and int(self.time[i]) == t:
            return i
        return None

    def bar(self, i: int) -> Bar:
        return Bar(int(self.time[i]), float(self.open_[i]), float(self.high[i]), float(self.low[i]), float(self.close[i]))

    def window(self, start: int, end: int) -> list[Bar]:
        """Candles with open time in [start, end)."""
        a = int(np.searchsorted(self.time, start, side="left"))
        b = int(np.searchsorted(self.time, end, side="left"))
        return [self.bar(i) for i in range(a, b)]

    @property
    def end(self) -> int:
        """Close time of the last candle."""
        return int(self.time[-1]) + self.seconds if len(self.time) else 0


@dataclass(frozen=True)
class Trade:
    signal_id: str
    side: str
    signal_time: int
    fill_time: int  # open time of the candle (M15, or M1 with a minute delay) that filled
    fill_price: float
    stop_loss: float
    take_profit: float
    sl_distance: float
    outcome: str  # tp, sl, open, not_settled
    exit_time: int | None = None  # open time of the exit candle (M1 when settled on M1)
    exit_price: float | None = None
    free_at: int | None = None  # close of the M15 exit candle: the slot is free from here; None while open
    gap: bool = False  # the exit candle opened beyond a level: stop at that open (outcome sl), target at the target price (tp)
    both_touched: bool = False  # the M15 exit candle touched both levels (SL first decided it, unless M1 settled it)
    settled_by: str = "M15"  # M15 or M1
    not_settled_reason: str | None = None
    closed_candles_held: int = 0  # candles in closed hours while the position was open
    cost: float = 0.0
    gross_r: float | None = None
    net_r: float | None = None

    @property
    def closed(self) -> bool:
        return self.outcome in CLOSED_OUTCOMES

    @property
    def hold_seconds(self) -> int | None:
        return None if self.free_at is None else self.free_at - self.fill_time

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Skip:
    signal_id: str
    side: str
    signal_time: int
    reason: str


@dataclass(frozen=True)
class BacktestResult:
    trades: tuple[Trade, ...]
    skips: tuple[Skip, ...]
    cost: float
    rule: EntryRule = field(default_factory=EntryRule)

    def skip_counts(self) -> dict[str, int]:
        return {reason: sum(1 for s in self.skips if s.reason == reason) for reason in SKIP_REASONS}


# --- one candle -----------------------------------------------------------------


def levels(side: str, fill: float, sl_distance: float, tp_distance: float) -> tuple[float, float]:
    d = 1.0 if side == BUY else -1.0
    return fill - d * sl_distance, fill + d * tp_distance


def candle_exit(side: str, stop_loss: float, take_profit: float, bar: Bar) -> tuple[str, float, bool, bool] | None:
    """The exit in a candle with the position open at its open: (outcome, price, gap, both touched).

    An open at or beyond the stop exits at the open (gap); an open at or
    beyond the target exits at the target price (also a gap). Otherwise a touch of either
    level exits at that level, and a candle touching both counts SL first.
    """
    d = 1.0 if side == BUY else -1.0
    if (bar.open_price - stop_loss) * d <= 0:
        return SL, bar.open_price, True, False
    if (bar.open_price - take_profit) * d >= 0:
        return TP, take_profit, True, False
    sl_hit = bar.low <= stop_loss if side == BUY else bar.high >= stop_loss
    tp_hit = bar.high >= take_profit if side == BUY else bar.low <= take_profit
    if sl_hit:
        return SL, stop_loss, False, tp_hit
    if tp_hit:
        return TP, take_profit, False, False
    return None


def _fine_window(fine: Candles | None, start: int, end: int) -> list[Bar] | None:
    """The M1 candles of [start, end) when every minute is there, else None."""
    if fine is None:
        return None
    bars = fine.window(start, end)
    if [b.time for b in bars] != list(range(start, end, FINE_SECONDS)):
        return None
    return bars


def _adds_up(bars: Sequence[Bar], bar: Bar) -> bool:
    """Whether M1 candles have the M15 candle's open, high, low and close."""
    total = (bars[0].open_price, max(b.high for b in bars), min(b.low for b in bars), bars[-1].close)
    return all(abs(a - b) <= _PRICE_TOLERANCE for a, b in zip(total, (bar.open_price, bar.high, bar.low, bar.close)))


def _settle_on_m1(
    side: str, stop_loss: float, take_profit: float, bar: Bar, fine: Candles | None
) -> tuple[str, float, int, bool] | str:
    """Replay one M15 candle that touched both levels on its M1 candles.

    Returns (outcome, price, M1 open time, gap) or the reason it cannot be settled.
    """
    bars = _fine_window(fine, bar.time, bar.time + BAR_SECONDS)
    if bars is None:
        return M1_MISSING
    if not _adds_up(bars, bar):
        return M1_MISMATCH
    for m1 in bars:
        found = candle_exit(side, stop_loss, take_profit, m1)
        if found is None:
            continue
        outcome, price, gap, both = found
        if both:
            return M1_TIE
        return outcome, price, m1.time, gap
    return M1_MISMATCH


# --- the engine -----------------------------------------------------------------


def _net(signal: BtSignal, fill: float, exit_price: float, cost: float) -> tuple[float, float]:
    move = signal.direction * (exit_price - fill)
    return move / signal.sl_distance, (move - cost) / signal.sl_distance


def _enter(
    signal: BtSignal, candles: Candles, rule: EntryRule, fine: Candles | None
) -> tuple[int, int, float, list[Bar]] | str:
    """(entry candle index, fill time, fill price, M1 candles from the fill to the candle's close) or a skip reason."""
    k = candles.index_at(signal.signal_time + rule.delay_candles * candles.seconds)
    if k is None:
        return SKIP_NO_CANDLE
    if not bool(candles.tradable[k]):
        return SKIP_MARKET_CLOSED
    start = int(candles.time[k])
    if rule.delay_minutes == 0:
        fill_time, fill, rest = start, float(candles.open_[k]), []
    else:
        fill_time = start + rule.delay_minutes * FINE_SECONDS
        whole = _fine_window(fine, start, start + candles.seconds)
        if whole is None:
            return SKIP_FILL_NOT_SETTLED
        if not _adds_up(whole, candles.bar(k)):
            return SKIP_FILL_MISMATCH
        rest = whole[rule.delay_minutes :]
        fill = rest[0].open_price
    if rule.zone_only and not signal.zone_low <= fill <= signal.zone_high:
        return SKIP_OUTSIDE_ZONE
    return k, fill_time, fill, rest


def follow(
    signal: BtSignal,
    candles: Candles,
    cost: float = 0.0,
    rule: EntryRule | None = None,
    fine: Candles | None = None,
) -> Trade | str:
    """One signal's trade from its entry to its exit, or the reason it does not enter (position aside)."""
    rule = rule or EntryRule()
    entered = _enter(signal, candles, rule, fine)
    if isinstance(entered, str):
        return entered
    k, fill_time, fill, rest = entered
    stop_loss, take_profit = levels(signal.side, fill, signal.sl_distance, signal.tp_distance)
    base = dict(
        signal_id=signal.signal_id,
        side=signal.side,
        signal_time=signal.signal_time,
        fill_time=fill_time,
        fill_price=fill,
        stop_loss=stop_loss,
        take_profit=take_profit,
        sl_distance=signal.sl_distance,
        cost=cost,
    )

    def done(outcome: str, price: float, exit_time: int, free_at: int, gap: bool, both: bool, by: str, held: int) -> Trade:
        gross, net = _net(signal, fill, price, cost)
        return Trade(
            **base, outcome=outcome, exit_time=exit_time, exit_price=price, free_at=free_at, gap=gap,
            both_touched=both, settled_by=by, closed_candles_held=held, gross_r=gross, net_r=net,
        )  # fmt: skip

    def unsettled(reason: str, exit_time: int, free_at: int, held: int) -> Trade:
        return Trade(
            **base, outcome=NOT_SETTLED, exit_time=exit_time, free_at=free_at, both_touched=True,
            not_settled_reason=reason, closed_candles_held=held,
        )  # fmt: skip

    entry_close = int(candles.time[k]) + candles.seconds
    if rule.delay_minutes:
        # The rest of the entry candle on M1: the fill candle's range comes after its open.
        for m1 in rest:
            found = candle_exit(signal.side, stop_loss, take_profit, m1)
            if found is None:
                continue
            outcome, price, gap, both = found
            if both and rule.settle_with_m1:
                return unsettled(M1_TIE, m1.time, entry_close, 0)
            return done(outcome, price, m1.time, entry_close, gap, both, "M1", 0)
        first = k + 1
    else:
        first = k

    held = 0
    for j in range(first, len(candles)):
        if not bool(candles.tradable[j]):
            held += 1
            continue
        bar = candles.bar(j)
        found = candle_exit(signal.side, stop_loss, take_profit, bar)
        if found is None:
            continue
        outcome, price, gap, both = found
        free_at = bar.time + candles.seconds
        if both and rule.settle_with_m1:
            settled = _settle_on_m1(signal.side, stop_loss, take_profit, bar, fine)
            if isinstance(settled, str):
                return unsettled(settled, bar.time, free_at, held)
            outcome, price, m1_time, gap = settled
            return done(outcome, price, m1_time, free_at, gap, True, "M1", held)
        return done(outcome, price, bar.time, free_at, gap, both, "M15", held)
    return Trade(**base, outcome=OPEN_AT_END, closed_candles_held=held)


def run(
    signals: Iterable[BtSignal],
    candles: Candles,
    cost: float = 0.0,
    rule: EntryRule | None = None,
    fine: Candles | None = None,
    start: int | None = None,
    end: int | None = None,
) -> BacktestResult:
    """One position at a time over the signals decided in [start, end), oldest first.

    The run starts flat. Candles after ``end`` are still used to exit a
    position opened before it (it belongs to this run). The slot is checked
    at the entry candle's open (decision time + ``delay_candles``), or at the
    decision time with ``slot_at_decision``. Minute delays need no shift:
    the slot frees at M15 closes, so the decision time and the fill minute
    give the same answer.
    """
    if not math.isfinite(cost) or cost < 0:
        raise ValueError("cost must be a finite, non-negative price amount")
    rule = rule or EntryRule()
    ordered = sorted(
        (s for s in signals if (start is None or s.signal_time >= start) and (end is None or s.signal_time < end)),
        key=lambda s: s.signal_time,
    )
    trades: list[Trade] = []
    skips: list[Skip] = []
    free_at: float = -math.inf
    shift = 0 if rule.slot_at_decision else rule.delay_candles * candles.seconds
    for signal in ordered:
        if signal.signal_time + shift < free_at:
            skips.append(Skip(signal.signal_id, signal.side, signal.signal_time, SKIP_POSITION_OPEN))
            continue
        found = follow(signal, candles, cost, rule, fine)
        if isinstance(found, str):
            skips.append(Skip(signal.signal_id, signal.side, signal.signal_time, found))
            continue
        trades.append(found)
        free_at = math.inf if found.free_at is None else found.free_at
    return BacktestResult(tuple(trades), tuple(skips), cost, rule)


# --- metrics --------------------------------------------------------------------


def closed_in_exit_order(trades: Iterable[Trade]) -> list[Trade]:
    done = [t for t in trades if t.closed and t.net_r is not None]
    return sorted(done, key=lambda t: (t.exit_time or 0, t.signal_time))


def profit_factor(net: Sequence[float]) -> float | None:
    """Sum of positive net R over |sum of negative net R|; None without a loss."""
    gains = sum(x for x in net if x > 0)
    losses = -sum(x for x in net if x < 0)
    if losses == 0:
        return None
    return gains / losses


def max_drawdown(net: Sequence[float]) -> float:
    """Largest fall of the cumulative net R from its running peak (the start is a peak of 0)."""
    peak = total = worst = 0.0
    for x in net:
        total += x
        peak = max(peak, total)
        worst = max(worst, peak - total)
    return worst


def longest_losing_streak(net: Sequence[float]) -> int:
    best = run_ = 0
    for x in net:
        run_ = run_ + 1 if x < 0 else 0
        best = max(best, run_)
    return best


def quantile(values: Sequence[float], q: float) -> float | None:
    if not len(values):
        return None
    return float(np.quantile(np.asarray(values, dtype=float), q))


@dataclass(frozen=True)
class TradeStats:
    trades: int  # entered trades (closed + open at end + not settled)
    n_closed: int
    wins: int
    losses: int
    gap_losses: int
    gap_wins: int  # TP exits at a candle that opened beyond the target (exit at the target price)
    open_at_end: int
    not_settled: int
    win_rate: float | None
    avg_net_r: float | None
    total_net_r: float
    profit_factor: float | None
    max_drawdown_r: float
    longest_losing_streak: int
    avg_win_r: float | None
    avg_loss_r: float | None
    worst_r: float | None
    breakeven_win_rate: float | None  # |avg loss| / (avg win + |avg loss|)
    hold_hours_median: float | None
    hold_hours_p90: float | None
    hold_hours_max: float | None
    held_through_closed_hours: int  # closed trades that sat through at least one closed candle

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def stats(trades: Sequence[Trade]) -> TradeStats:
    ordered = closed_in_exit_order(trades)
    net = [float(t.net_r) for t in ordered if t.net_r is not None]
    wins = [float(t.net_r) for t in ordered if t.outcome == TP and t.net_r is not None]
    losses = [float(t.net_r) for t in ordered if t.outcome == SL and t.net_r is not None]
    avg_win = sum(wins) / len(wins) if wins else None
    avg_loss = sum(losses) / len(losses) if losses else None
    be = None
    if avg_win is not None and avg_loss is not None and avg_win - avg_loss > 0:
        be = -avg_loss / (avg_win - avg_loss)
    holds = [t.hold_seconds / 3600 for t in ordered if t.hold_seconds is not None]
    return TradeStats(
        trades=len(trades),
        n_closed=len(ordered),
        wins=len(wins),
        losses=len(losses),
        gap_losses=sum(1 for t in ordered if t.outcome == SL and t.gap),
        gap_wins=sum(1 for t in ordered if t.outcome == TP and t.gap),
        open_at_end=sum(1 for t in trades if t.outcome == OPEN_AT_END),
        not_settled=sum(1 for t in trades if t.outcome == NOT_SETTLED),
        win_rate=len(wins) / len(ordered) if ordered else None,
        avg_net_r=sum(net) / len(net) if net else None,
        total_net_r=sum(net),
        profit_factor=profit_factor(net),
        max_drawdown_r=max_drawdown(net),
        longest_losing_streak=longest_losing_streak(net),
        avg_win_r=avg_win,
        avg_loss_r=avg_loss,
        worst_r=min(net) if net else None,
        breakeven_win_rate=be,
        hold_hours_median=quantile(holds, 0.5),
        hold_hours_p90=quantile(holds, 0.9),
        hold_hours_max=max(holds) if holds else None,
        held_through_closed_hours=sum(1 for t in ordered if t.closed_candles_held > 0),
    )


def cut_time(candles: Candles, last_share: float = 0.30) -> tuple[int, int]:
    """(index, open time) of the first candle of the last ``last_share`` of the candles."""
    if not 0 < last_share < 1 or not len(candles):
        raise ValueError("need candles and a share between 0 and 1")
    index = int(len(candles) * (1 - last_share))
    return index, int(candles.time[index])
