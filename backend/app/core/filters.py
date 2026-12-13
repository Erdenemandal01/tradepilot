"""Filters that can stop a proposal of ``signal.py``, and what follows a sent signal.

``signal.evaluate`` proposes BUY, SELL or HOLD for one closed candle. Here a
BUY or SELL proposal is checked against the plan's filters (section 5.2):

- stale feed, market closed (both decided by the caller and passed in),
- H1 trend: BUY needs an H1 score of +1 or more, SELL of -1 or less,
- duplicate: a signal of the same side is still valid,
- news window (Phase 5): [T - 30 min, T + 15 min) around a high-impact USD
  event (``core/newswindow.py``). The windows come in precomputed
  (``NewsGate``), each known from the moment its revision was observed. The
  mode decides what a hit does: ``off`` ignores it, ``shadow`` sends the signal
  and records the would-be block (``NewsHit``), ``enforce`` blocks it as
  NEWS_WINDOW. In enforce mode an unavailable calendar (stale, error, outside
  its coverage) either lets the signal through with a note (policy ``allow``)
  or holds it as NEWS_UNAVAILABLE (``hold``). Only a proposal that every other
  filter let through is checked, so for that one decision the news filter
  never changes a side, a level or another filter's code. In enforce mode a
  blocked or held signal is not sent, so it is not the previous signal for
  the candles after it: a later same-side proposal that would have been a
  DUPLICATE of it can be sent, and later DUPLICATE codes and run counts can
  differ from the ``off`` and ``shadow`` modes (which change nothing).

``replay`` runs proposal and filters over the last closed candles exactly as
the live feed does one candle at a time, so the history shown after a restart
is what would have been sent. Nothing here reads a clock, a file or the
network: the caller passes times and prices in.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Callable, Collection, Mapping

import pandas as pd

from backend.app.core import newswindow as nw
from backend.app.core.candles import aggregate, timeframe_seconds
from backend.app.core.signal import BUY, SELL, INSUFFICIENT_BARS, SignalParams, SignalResult, evaluate, params_for

HTF_CONFLICT = "HTF_CONFLICT"
NEWS_WINDOW = "NEWS_WINDOW"  # inside a news window, enforce mode
NEWS_UNAVAILABLE = "NEWS_UNAVAILABLE"  # enforce mode, calendar unavailable, policy "hold"
MARKET_CLOSED = "MARKET_CLOSED"
STALE_FEED = "STALE_FEED"
DUPLICATE = "DUPLICATE"

HIGHER_TIMEFRAME = "H1"

# What the news filter did with a proposal that every other filter let through.
BLOCKED = "blocked"  # enforce: inside a window, not sent
WOULD_BLOCK = "would_block"  # shadow: inside a window, sent anyway, recorded
HELD = "held"  # enforce, calendar unavailable, policy hold: not sent
UNAVAILABLE_ALLOWED = "unavailable_allowed"  # enforce, calendar unavailable, policy allow: sent with a note
AT_DECISION = "decision"  # the candle's close fell in the window
AT_DISPATCH = "dispatch"  # the close did not, the (late) moment it was decided did

VALID = "valid"
OUTSIDE_ZONE = "outside_zone"
EXPIRED = "expired"


@dataclass(frozen=True)
class NewsGate:
    """What the news filter needs for a decision: the mode, the windows, and the calendar's state."""

    mode: str = nw.OFF
    windows: tuple[nw.NewsWindow, ...] = ()
    unavailable: bool = False  # the calendar is stale, in error, disabled, or the moment is outside its coverage
    policy: str = nw.ALLOW


@dataclass(frozen=True)
class NewsHit:
    """The news filter touched this decision: what it did and why (kept in the audit log)."""

    mode: str
    action: str  # BLOCKED | WOULD_BLOCK | HELD | UNAVAILABLE_ALLOWED
    checked: str | None  # AT_DECISION | AT_DISPATCH; None when no window was hit (calendar unavailable)
    decided_at: int  # the candle's close
    dispatch_at: float | None  # the moment the live feed decided it; None in a replay
    event_id: str | None = None  # the earliest window hit
    revision: int | None = None
    event_ids: tuple[str, ...] = ()  # every window hit
    window_start: int | None = None  # the span of the windows hit
    window_end: int | None = None
    event_name: str = ""  # the earliest window's event name, for the alert and the email

    @property
    def code(self) -> str:
        return NEWS_WINDOW if self.action in (BLOCKED, WOULD_BLOCK) else NEWS_UNAVAILABLE

    @property
    def blocks(self) -> bool:
        return self.action in (BLOCKED, HELD)


@dataclass(frozen=True)
class Decision:
    """One closed candle's proposal after the filters."""

    result: SignalResult
    h1_score: int | None
    blocked: str | None  # reason code when the evaluation or a BUY / SELL proposal was stopped
    run: int = 0  # position in a run of back-to-back sent signals of one side; 0 when not sent
    news: NewsHit | None = None  # what the news filter did, when it touched this decision

    @property
    def sent(self) -> bool:
        return self.blocked is None and self.result.signal in (BUY, SELL)


def htf_conflict(side: str, h1_score: int) -> bool:
    """BUY while the H1 score is below +1, SELL while it is above -1."""
    return h1_score < 1 if side == BUY else h1_score > -1


def news_check(gate: NewsGate | None, decided_at: int, dispatch_at: float | None = None) -> NewsHit | None:
    """What the news filter does with a proposal decided at ``decided_at`` (and dispatched at ``dispatch_at``).

    The candle's close is checked against the windows known at the close.
    When the live feed decides it later than that, the dispatch moment is
    checked too, against the windows known then. None: the filter is off or
    nothing applies.
    """
    if gate is None or gate.mode == nw.OFF:
        return None
    checked = AT_DECISION
    hits = nw.windows_at(gate.windows, decided_at)
    if not hits and dispatch_at is not None and dispatch_at > decided_at:
        hits = nw.windows_at(gate.windows, dispatch_at)
        checked = AT_DISPATCH
    if hits:
        first = min(hits, key=lambda w: (w.start, w.event_id, w.revision))
        return NewsHit(
            mode=gate.mode,
            action=BLOCKED if gate.mode == nw.ENFORCE else WOULD_BLOCK,
            checked=checked,
            decided_at=int(decided_at),
            dispatch_at=dispatch_at,
            event_id=first.event_id,
            revision=first.revision,
            event_ids=tuple(sorted({w.event_id for w in hits}, key=lambda e: min(w.start for w in hits if w.event_id == e))),
            window_start=min(w.start for w in hits),
            window_end=max(w.end for w in hits),
            event_name=first.name,
        )
    if gate.mode == nw.ENFORCE and gate.unavailable:
        return NewsHit(
            mode=gate.mode,
            action=HELD if gate.policy == nw.HOLD else UNAVAILABLE_ALLOWED,
            checked=None,
            decided_at=int(decided_at),
            dispatch_at=dispatch_at,
        )
    return None


def decide(
    result: SignalResult,
    *,
    h1_score: int | None,
    previous: Decision | None,
    market_closed: bool = False,
    stale: bool = False,
    news: NewsGate | None = None,
    dispatch_at: float | None = None,
    recorded: NewsHit | None = None,
) -> Decision:
    """Apply the filters to one proposal. ``previous`` is the last sent signal.

    ``news`` and ``dispatch_at`` feed the news filter (``news_check``);
    ``recorded`` is what the live feed's news filter did with this very candle
    (from the audit log): it is kept as it was, whatever ``news`` says now.
    """
    decision = _decide(result, h1_score=h1_score, previous=previous, market_closed=market_closed, stale=stale)
    if not decision.sent:
        return decision
    hit = recorded if recorded is not None else news_check(news, int(result.signal_time or 0), dispatch_at)
    if hit is None:
        return decision
    if hit.blocks:
        return Decision(result, h1_score, hit.code, 0, hit)
    return replace(decision, news=hit)


def _decide(
    result: SignalResult,
    *,
    h1_score: int | None,
    previous: Decision | None,
    market_closed: bool,
    stale: bool,
) -> Decision:
    if result.signal is None:
        return Decision(result, h1_score, result.reason)
    if result.signal not in (BUY, SELL):
        return Decision(result, h1_score, None)
    side = result.signal
    if stale:
        return Decision(result, h1_score, STALE_FEED)
    if market_closed:
        return Decision(result, h1_score, MARKET_CLOSED)
    if h1_score is None:
        # The H1 trend cannot be confirmed, so it is not treated as confirmed.
        return Decision(result, h1_score, INSUFFICIENT_BARS)
    if htf_conflict(side, h1_score):
        return Decision(result, h1_score, HTF_CONFLICT)

    run = 1
    if previous is not None and previous.sent and previous.result.signal == side:
        expires = previous.result.expires_at
        if result.signal_time is not None and expires is not None:
            if expires > result.signal_time:
                return Decision(result, h1_score, DUPLICATE)
            validity = expires - (previous.result.signal_time or expires)
            if result.signal_time <= expires + validity:
                run = previous.run + 1
    return Decision(result, h1_score, None, run)


def signal_state(decision: Decision, price: float | None, now: float) -> str:
    """Where a sent signal stands: valid, outside the entry zone, or expired.

    Without a price the zone cannot be judged, so only the clock decides.
    """
    result = decision.result
    if result.expires_at is None or now >= result.expires_at:
        return EXPIRED
    levels = result.levels
    if price is not None and levels is not None and not levels.zone_low <= price <= levels.zone_high:
        return OUTSIDE_ZONE
    return VALID


def outcome(result: SignalResult, candles: pd.DataFrame) -> tuple[str | None, int | None]:
    """Which level the feed's price reached first after a signal: ``tp`` or ``sl``.

    Looks at closed candles that opened at or after the signal time and
    returns the level with that candle's open time, or ``(None, None)``.
    When one candle touches both levels the stop counts first. The levels
    are the feed's, measured from the reference entry, not a real fill.
    """
    levels = result.levels
    if levels is None or result.signal_time is None or candles.empty:
        return None, None
    frame = candles[candles["time"] >= result.signal_time]
    if "closed" in frame.columns:
        frame = frame[frame["closed"].astype(bool)]
    if frame.empty:
        return None, None
    if result.signal == BUY:
        stopped = frame["low"] <= levels.stop_loss
        reached = frame["high"] >= levels.take_profit
    else:
        stopped = frame["high"] >= levels.stop_loss
        reached = frame["low"] <= levels.take_profit
    touched = frame[stopped | reached]
    if touched.empty:
        return None, None
    first = touched.index[0]
    return ("sl" if bool(stopped.loc[first]) else "tp"), int(touched.loc[first, "time"])


def replay(
    candles: pd.DataFrame,
    timeframe: str,
    count: int,
    *,
    params: SignalParams | None = None,
    previous: Decision | None = None,
    closed_hours: Callable[[float], bool] | None = None,
    stale_times: Collection[int] = (),
    news: NewsGate | None = None,
    dispatch_at: float | None = None,
    dispatch_from: int | None = None,
    recorded: Mapping[int, NewsHit] | None = None,
) -> list[Decision]:
    """Decisions for the last ``count`` closed candles, oldest first.

    Each candle is judged on the candles up to it only, and on the H1 candles
    that had closed by its close. If the expected H1 candle is missing,
    the H1 trend is unknown for that decision. ``previous`` is the last signal sent
    before this stretch; ``closed_hours`` checks the broker's market at the
    candle close and, for a live dispatch, at dispatch time.
    ``stale_times`` are the close times of
    candles that closed while the price feed was stale: a proposal there is
    stopped as STALE_FEED and does not count as a sent signal for the
    candles after it.

    ``news`` is the news filter's gate: each candle is checked against the
    windows known at its own close (``dispatch_at``, given by the live feed
    for the candles it decides now, is checked too). ``dispatch_from``: only
    candles that closed at or after it are dispatched now (announced late),
    so only they are checked at ``dispatch_at`` and only they can be held
    for an unavailable calendar; an older candle, decided in a catch-up but
    never announced, is judged at its own close alone. None: every candle
    is dispatched. ``recorded`` maps a
    candle's close to what the live feed's news filter did with it (the audit
    log): such a candle keeps that outcome, so a restart never turns a held or
    blocked signal into a sent one, nor a signal sent in shadow mode into a
    blocked one.
    """
    params = params_for(timeframe, params)
    step = timeframe_seconds(timeframe)
    closed = candles[candles["closed"].astype(bool)] if "closed" in candles.columns else candles
    closed = closed.reset_index(drop=True)
    if closed.empty or count < 1:
        return []

    higher_step = timeframe_seconds(HIGHER_TIMEFRAME)
    higher_params = params_for(HIGHER_TIMEFRAME, params)
    higher = aggregate(closed, timeframe, HIGHER_TIMEFRAME)
    higher = higher[higher["closed"]]
    higher_close = (higher["time"] + higher_step).to_numpy()
    cache: dict[int, int | None] = {}

    def h1_score(at: int) -> int | None:
        expected = at // higher_step * higher_step
        index = int(higher_close.searchsorted(expected))
        if index == len(higher_close) or higher_close[index] != expected:
            return None
        if expected not in cache:
            cache[expected] = evaluate(higher.iloc[: index + 1], higher_params).score
        return cache[expected]

    # A candle that is not dispatched now: its own close only, and no hold for the calendar's state now.
    undispatched = replace(news, unavailable=False) if news is not None and news.unavailable else news
    closed_at_dispatch = closed_hours(dispatch_at) if closed_hours is not None and dispatch_at is not None else False

    decisions: list[Decision] = []
    for end in range(max(len(closed) - count, 0) + 1, len(closed) + 1):
        result = evaluate(closed.iloc[:end], params)
        at = int(closed["time"].iloc[end - 1]) + step
        dispatched = dispatch_from is None or at >= dispatch_from
        decision = decide(
            result,
            h1_score=h1_score(at),
            previous=previous,
            market_closed=(dispatched and closed_at_dispatch) or (closed_hours is not None and closed_hours(at)),
            stale=at in stale_times,
            news=news if dispatched else undispatched,
            dispatch_at=dispatch_at if dispatched else None,
            recorded=recorded.get(at) if recorded else None,
        )
        if decision.sent:
            previous = decision
        decisions.append(decision)
    return decisions
