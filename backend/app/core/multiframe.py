"""Point-in-time timeframe analysis and a shared, checkpointable M1 paper execution stream."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, fields, replace
from typing import Any, Callable

import pandas as pd

from backend.app.core import candles as cd
from backend.app.core import signal as sg
from backend.app.core import simulate as sim
from backend.app.core import structure
from backend.app.core.sessions import calendar_closed as market_closed  # the live filter's rule (2026-12-17)

ENTRY_TIMEFRAMES = ("M1", "M5", "M15", "M30")
TREND_TIMEFRAMES = ("H1", "H4")
TIMEFRAMES = ENTRY_TIMEFRAMES + TREND_TIMEFRAMES
CONTEXT_TIMEFRAMES = ("M30", *TREND_TIMEFRAMES)  # M30 also confirms shorter entries.
_OHLC = ("open", "high", "low", "close")
ATR_STOP = "atr"
SWING_STOP = "confirmed_swing"
TIMEFRAME_STOP = "by_timeframe"
DEFAULT_STOP = TIMEFRAME_STOP
SWING_K = 2
MAX_PIVOT_AGE = 20  # distance in bars between pivot and decision candle
PIVOT_BUFFER = 0.15  # ATR beyond the pivot
MIN_STOP_ATR = 1.0
MAX_STOP_ATR = 2.0


def _five_vote_side(score: float | None) -> str | None:
    if score == len(sg.CONDITION_IDS):
        return sg.BUY
    if score == -len(sg.CONDITION_IDS):
        return sg.SELL
    return None


@dataclass(frozen=True)
class ScoredFrame:
    timeframe: str
    step: int
    table: pd.DataFrame  # index = candle CLOSE (decision time); time column = candle open

    def summary(self, now: int, *, points: int = 0) -> dict[str, Any]:
        """Latest closed analysis and optional EMA points, from the last uninterrupted run only."""
        end = self.table.index.searchsorted(now, side="right")
        as_of = int(self.table.index[end - 1]) if end else None
        answer = {"timeframe": self.timeframe, "as_of": as_of, "ready": False, "side": None,
                  "score": None, "conditions": [], "levels": None, "ema": [], "reason": "insufficient_bars"}
        if as_of is None:
            return answer
        row = self.table.iloc[end - 1]
        if points > 0:
            start = max(int(row["run_start"]), end - points)
            graph = self.table.iloc[start:end][["time", "ema20", "ema50"]].dropna()
            answer["ema"] = [{"time": int(t), "ema20": float(fast), "ema50": float(mid)}
                             for t, fast, mid in graph.itertuples(index=False, name=None)]
        if as_of != now // self.step * self.step:
            answer["reason"] = "stale"
            return answer
        if not math.isfinite(row["score"]):
            return answer
        score = int(row["score"])
        side = sg.classify(score)
        levels = None
        if side != sg.HOLD:
            levels, basis, pivot = _position_levels(self, as_of, side, DEFAULT_STOP)
            if self.timeframe in ENTRY_TIMEFRAMES:
                answer.update(stop_basis=basis, stop_pivot=pivot)
        answer.update(ready=True, reason=None, score=score, side=side, levels=asdict(levels) if levels else None,
                      conditions=[{"id": name, "value": int(row[name])} for name in sg.CONDITION_IDS])
        return answer

    def score_at(self, at: int) -> int | None:
        """An absent expected close is missing data, never a carry-forward directional vote."""
        if at not in self.table.index:
            return None
        score = self.table.at[at, "score"]
        return int(score) if math.isfinite(score) else None

    def trend_signals(self, *, limit: int) -> list[dict[str, Any]]:
        """Confirmed five-vote episodes of this native series, ordered newest first."""
        events = []
        previous = None
        if self.table.empty or limit <= 0:
            return []
        for at, score in self.table["score"].items():
            side = _five_vote_side(score)
            if side and market_closed(at):
                side = None
            if side and side != previous:
                events.append({"timeframe": self.timeframe, "side": side, "candle_time": int(at) - self.step,
                               "signal_time": int(at), "origin": "trend"})
            previous = side
        return events[-limit:][::-1]


def prepare(frames: dict[str, pd.DataFrame], *, now: int) -> dict[str, ScoredFrame]:
    """Score all six independent frames once, using only their real, already closed bars."""
    result = {}
    for tf in TIMEFRAMES:
        params = sg.params_for(tf)
        bars = frames.get(tf)
        if bars is None or bars.empty:
            result[tf] = ScoredFrame(tf, params.timeframe_seconds, pd.DataFrame())
            continue
        if "closed" in bars:
            bars = bars.loc[bars["closed"].eq(True)]
        bars = cd.validate(bars, tf)
        step = params.timeframe_seconds
        bars = bars.loc[bars["time"] + step <= now, ["time", *_OHLC]].reset_index(drop=True)
        chunks = []
        # Reset the entire indicator warmup after a hole. A future segment cannot affect the old one.
        for _, part in bars.groupby(bars["time"].diff().ne(step).cumsum(), sort=False):
            rule = sg.rule_series(part, params)
            part = part.assign(ema20=rule["ema_fast"], ema50=rule["ema_mid"], atr=rule["atr"],
                               score=rule["score"], run_start=part.index[0])
            part[list(sg.CONDITION_IDS)] = rule["conditions"]
            chunks.append(part)
        table = pd.concat(chunks) if chunks else bars
        table.index = table["time"] + step
        result[tf] = ScoredFrame(tf, step, table)
    return result


def _context(frames: dict[str, ScoredFrame], at: int, side: str, entry_step: int) -> dict[str, int] | None:
    votes = {}
    aligned = False
    for tf in CONTEXT_TIMEFRAMES:
        frame = frames[tf]
        if frame.step <= entry_step:
            continue
        score = frame.score_at(at // frame.step * frame.step)
        if score is None:
            return None
        bias = sg.classify(score)
        if bias not in (sg.HOLD, side):
            return None
        votes[tf] = score
        aligned |= bias == side
    return votes if aligned else None


def _stop(frame: ScoredFrame, at: int, side: str, entry: float, atr: float, default: float,
          policy: str) -> tuple[float, str, dict[str, Any] | None]:
    """Choose distance at the decision close; the simulator then applies it to the real paper fill."""
    if policy == TIMEFRAME_STOP:
        policy = SWING_STOP if frame.timeframe in ("M1", "M5") else ATR_STOP
    if policy == SWING_STOP:
        recent = frame.table.loc[at - (MAX_PIVOT_AGE + SWING_K) * frame.step : at]
        kind = structure.LOW if side == sg.BUY else structure.HIGH
        swings = structure.find_swings(recent, k=SWING_K, tf_seconds=frame.step)
        pivot = next((item for item in reversed(swings) if item.kind == kind), None)
        if pivot and at - frame.step - pivot.time <= MAX_PIVOT_AGE * frame.step:
            distance = (entry - pivot.price) if side == sg.BUY else (pivot.price - entry)
            if distance > 0:
                bounded = min(MAX_STOP_ATR * atr, max(MIN_STOP_ATR * atr, distance + PIVOT_BUFFER * atr))
                return bounded, SWING_STOP, {"time": pivot.time, "confirmed_at": pivot.confirmed_at, "price": pivot.price}
    return default, ATR_STOP, None


def _position_levels(frame: ScoredFrame, at: int, side: str, policy: str) -> tuple[sg.Levels, str, dict[str, Any] | None]:
    row = frame.table.loc[at]
    entry, atr = float(row["close"]), float(row["atr"])
    prices = sg.compute_levels(side, entry, atr)
    distance, basis, pivot = _stop(frame, at, side, entry, atr, prices.sl_distance, policy)
    stop = entry - distance if side == sg.BUY else entry + distance
    return replace(prices, stop_loss=stop, sl_distance=distance), basis, pivot


def _propose(frame: ScoredFrame, at: int, side: str, context: dict[str, int], costs: sim.Costs,
             stop_policy: str) -> dict[str, Any]:
    row = frame.table.loc[at]
    prices, basis, pivot = _position_levels(frame, at, side, stop_policy)
    expires = at + sg.SignalParams().valid_bars * frame.step
    key = f"mt1-{frame.timeframe}-{side}-{at}"
    outcome = sim.SimResult(key, side, at, expires, sim.PENDING_ENTRY, costs=costs.round_trip)
    return {"id": key, "timeframe": frame.timeframe, "side": side, "score": int(row["score"]),
            "candle_time": at - frame.step, "signal_time": at, "expires_at": expires,
            "decided_at": at, "origin": "replay", "entry": prices.entry, "zone_low": prices.zone_low,
            "zone_high": prices.zone_high, "sl": prices.stop_loss, "tp": prices.take_profit,
            "sl_distance": prices.sl_distance, "tp_distance": prices.tp_distance,
            "atr": float(row["atr"]), "stop_basis": basis, "stop_pivot": pivot,
            "h1_score": context["H1"], "context_scores": context, "outcome": outcome.to_dict()}


def _signal(row: dict[str, Any]) -> sim.SimSignal:
    return sim.SimSignal(row["side"], row["signal_time"], row["entry"], row["zone_low"], row["zone_high"],
                         row["sl_distance"], row["tp_distance"], row["expires_at"], row["id"])


def bootstrap_legacy(row: dict[str, Any], observed_at: int) -> dict[str, Any]:
    """Hand the outgoing chart's live M15 reservation to the shared minute stream once."""
    existing = row["outcome"]
    if existing["state"] not in (sim.PENDING_ENTRY, sim.OPEN, sim.UNCERTAIN):
        raise ValueError("only an unresolved chart reservation can be handed over")
    values = {field.name: existing[field.name] for field in fields(sim.SimResult) if field.name in existing}
    values.update(signal_id=row["id"], signal_time=row["signal_time"], expires_at=row["expires_at"], side=row["side"])
    outcome = sim.SimResult(**values)
    active = {**row, "timeframe": "M15", "outcome": outcome.to_dict()}
    return {"at": int(observed_at), "episodes": {"M15": row["side"]}, "active": active}


def replay(
    frames: dict[str, ScoredFrame], *, now: int, checkpoint: dict[str, Any] | None = None,
    cost_usd: float = 0.0, can_enter: Callable[[int], bool] | None = None, stop_policy: str = DEFAULT_STOP,
    entry_timeframes: tuple[str, ...] = ENTRY_TIMEFRAMES,
    on_signal: Callable[[dict[str, Any]], None] | None = None,
    qualify_entry: Callable[[str, int, str], bool] | None = None,
    selective_since: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Settle the previous minute before considering signals at its close.

    Each timeframe gets one chance when its qualification becomes true. Signals suppressed by
    an occupied slot are still published once via on_signal. Simultaneous fresh episodes prefer
    the longest eligible interval for the paper position.
    Historical comparisons can restrict the eligible intervals without changing their context votes.
    In selective mode the caller qualifies a fresh episode before admission. The UTC cutover
    applies after the last pre-cutover minute has settled any previously reserved plan.
    The checkpoint and every changed row are committed together by the caller.
    """
    if stop_policy not in (ATR_STOP, SWING_STOP, TIMEFRAME_STOP):
        raise ValueError("unknown stop policy")
    if any(tf not in ENTRY_TIMEFRAMES for tf in entry_timeframes):
        raise ValueError("unsupported entry timeframe")
    priority = [tf for tf in reversed(ENTRY_TIMEFRAMES) if tf in entry_timeframes]
    checkpoint = checkpoint or {}
    at = checkpoint.get("at")
    active = checkpoint.get("active")
    episodes = dict(checkpoint.get("episodes", {}))
    changed = {}

    def apply_cutover() -> None:
        nonlocal active
        if (selective_since is not None and at is not None and at >= selective_since and active
                and active.get("selective_qualified") is not True and active["outcome"]["state"] == sim.PENDING_ENTRY
                and active["outcome"].get("fill_price") is None and active["outcome"].get("fill_time") is None):
            changed[active["id"]] = {**active, "entry_suppressed_reason": "selective_only",
                                     "outcome": {**active["outcome"], "state": sim.NO_ENTRY}}
            active = None

    apply_cutover()
    costs = sim.Costs(spread=cost_usd)
    minute = frames["M1"].table
    if not minute.empty:
        start = minute.index.searchsorted(at, side="right") if at is not None else 0
        end = minute.index.searchsorted(now, side="right")
        fresh = minute.iloc[start:end][["time", *_OHLC]]
        for bar in fresh.itertuples(index=False, name=None):
            minute_open = int(bar[0])
            if active is not None:
                before = sim.SimResult(**active["outcome"])
                outcome, released = sim.advance_minute(
                    _signal(active), before, bar, costs, missing_at=at if at != minute_open else None,
                )
                if outcome != before:
                    active = {**active, "outcome": outcome.to_dict()}
                    changed[active["id"]] = active
                if released:
                    active = None
            if at is not None and minute_open != at:
                episodes.clear()
            at = minute_open + sim.FINE_SECONDS
            # Settle fully historical candles first. A confirmed pre-cutover
            # fill stays open even when this worker is recovering a backlog.
            apply_cutover()
            for tf in priority:
                frame = frames[tf]
                if at % frame.step:
                    continue
                score = frame.score_at(at)
                side = _five_vote_side(score)
                context = _context(frames, at, side, frame.step) if side and not market_closed(at) else None
                if context is None or (can_enter is not None and not can_enter(at)):
                    episodes.pop(tf, None)
                    continue
                first = episodes.get(tf) != side
                episodes[tf] = side
                if first and frame.table.at[at, "atr"] > 0:
                    if on_signal is not None:
                        on_signal({"timeframe": tf, "side": side, "signal_time": at, "candle_time": at - frame.step})
                    qualified = qualify_entry(tf, at, side) if qualify_entry else selective_since is None
                    if active is None and qualified:
                        active = _propose(frame, at, side, context, costs, stop_policy)
                        if selective_since is not None:
                            active.update(selective_qualified=True, origin="live")
                        changed[active["id"]] = active
    return list(changed.values()), {"at": at, "active": active, "episodes": episodes}
