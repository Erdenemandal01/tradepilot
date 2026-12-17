"""Phase 4 backtest (docs/PLAN.md section 6): current rule, F1 and F2, one position at a time.

    .venv/Scripts/python -m backend.scripts.backtest

Every number is a simulated trade ("Симуляц") on the price feed's candles
(Binance XAUUSDT perpetual, M15) made by ``core.backtest``. It is not the
owner's trade, not a broker fill, and past results do not prove future
profit. It sends no orders.

Inputs (in ``--data``, downloaded only when missing, public market data):
- ``binance_XAUUSDT_M15_history.csv``: the M15 history (as compare_rules).
- ``compare_rules/decisions.json``: the cached replay of the current rule
  (``compare_rules.cached_replay``: filters.replay per closed candle on the
  last 1499 closed candles, the market-hours rule ``probably_closed``, live until
  2026-12-17). Recomputed when the
  candles changed.
- ``binance_XAUUSDT_M1_history.csv``: M1 history, for the sensitivity checks
  only (``backtest_data.download_m1`` when missing).
- ``measured_delay.json``: the measured feed delay (``backtest_data``
  ``--measure-delay``); without it the measured-delay row is left out.
- ``compare_rules/summary.json``: the earlier zone-fill simulation, for the
  side-by-side table (optional).

Outputs:
- ``docs/reports/2026-11-24-phase4-backtest.md`` (``--report``).
- ``data/backtest_trades.csv``: one row per (variant, period, signal) of the
  main runs: the trade (fill, levels, exit, outcome, net R at every cost) or
  the reason the signal was skipped. ``gap`` is True when the exit candle
  opened beyond a level; ``gap_side`` says which (``stop``: exit at that
  open, ``target``: exit at the target price). Costs never change which trades are
  taken (checked), so one row carries every cost's net R.
- ``data/backtest_summary.json`` for the dashboard. Shape::

    {
      "generated_at": "YYYY-MM-DD HH:MM UTC",
      "label": "Симуляц ...",
      "rules_version": 1,
      "engine": "PLAN 6: next open, one position, SL first, no time exit",
      "data": {"source", "first", "end", "candles", "holes", "sent_signals", "cut_time", "cut_index"},
      "hours_model": "<sessions.HOURS_LABEL>",
      "costs": [{"usd_per_oz": 0.13, "label": "..."}, ...],
      "periods": {"whole": "...", "first_70": "...", "last_30": "..."},
      "results": {"<variant>": {"<cost as 0.30>": {"<period>": {
          "trades", "n_closed", "wins", "losses", "gap_losses", "gap_wins", "open_at_end",
          "win_rate", "win_rate_ci", "avg_net_r", "avg_net_r_ci", "avg_net_r_ci_days",
          "profit_factor", "total_net_r", "max_drawdown_r", "longest_losing_streak",
          "hold_hours_median", "hold_hours_p90", "hold_hours_max", "skipped": {reason: n}}}}},
      "gate": {"<variant>": {"<cost>": {"closed_last_30", "avg_net_r", "met", "interval"}}},
      "status": {"current": "experimental", "F1": "experimental", "F2": "experimental"},
      "sensitivity": {
        "m1_ties": {"<variant>|<cost>|<period>": {...}},  # current: whole and last_30; F1, F2: last_30 only
        "delay_last_30": {"<rule label>|<variant>|<cost>|last_30": {...}},
        "measured_delay": {...}
      }
    }

Sensitivity intervals are seeded per row from the row's key, so adding a rule set does not move
the intervals of the other rows.

Intervals are 95%: Wilson for the win rate, percentile bootstrap of the mean
net R over trades and over whole UTC days (``compare_rules`` helpers),
10,000 resamples, fixed seeds. Nothing is tuned: every rule parameter is the
PLAN value.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
import time
import zlib
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

import numpy as np
import pandas as pd

from backend.app.core import backtest as bt
from backend.app.core import candles as cd
from backend.app.core import sessions
from backend.app.core.pricecheck import probably_closed
from backend.app.core.signal import BUY, RULES_VERSION, SELL
from backend.app.datasource.binance_source import BinanceSource
from backend.scripts import backtest_data as bd
from backend.scripts import compare_rules as cr

VARIANTS = ("current", "F1", "F2")
COSTS = (
    (0.00, "no cost (reference only, not a gate row)"),
    (0.13, "one measured spread reading, spread only (MOT Capital, 2026-11-11 07:44 UTC)"),
    (0.30, "estimated cost (тооцоолсон зардал)"),
    (0.60, "estimated cost (тооцоолсон зардал)"),
)
COST_LEVELS = tuple(c for c, _ in COSTS)
SENS_COSTS = (0.13, 0.30, 0.60)
PERIODS = ("whole", "first_70", "last_30")
LAST_SHARE = 0.30
GATE_TRADES = 100
BOOTSTRAP_RESAMPLES = 10_000
BOOTSTRAP_SEED = 20261124
EXTRA_DELAYS = (1, 2, 5)  # minutes; a person's reaction time is not measured
REPORT = Path("docs/reports/2026-11-24-phase4-backtest.md")
EXPECTED_SIGNALS = 7374  # the earlier report's sent signals on the same candles
EARLIER_CUT = "2026-08-11 09:00"


def utc(seconds: float | None) -> str:
    if seconds is None:
        return ""
    return datetime.fromtimestamp(seconds, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


def pct(v: float | None) -> str:
    return "-" if v is None else f"{100 * v:.1f}%"


def num(v: float | None, digits: int = 3) -> str:
    return "-" if v is None else f"{v:+.{digits}f}"


def ci_text(v: Sequence[float] | None, percent: bool = False) -> str:
    if v is None:
        return "-"
    if percent:
        return f"[{100 * v[0]:.1f}%, {100 * v[1]:.1f}%]"
    return f"[{v[0]:+.3f}, {v[1]:+.3f}]"


def cost_key(cost: float) -> str:
    return f"{cost:.2f}"


def side_of_zero(ci: Sequence[float] | None) -> str:
    if ci is None:
        return "no interval"
    if ci[0] > 0:
        return "above 0"
    if ci[1] < 0:
        return "below 0"
    return "includes 0"


# --- inputs -------------------------------------------------------------------------


def bt_signal(s: cr.SentSignal) -> bt.BtSignal:
    return bt.BtSignal(s.signal_id, s.side, s.signal_time, s.entry, s.zone_low, s.zone_high, s.sl_distance, s.tp_distance)


def tradable_mask(times: Sequence[int]) -> np.ndarray:
    return np.array([sessions.candle_open(int(t)) for t in times], dtype=bool)


def load_fine(data: Path, start: int, end: int, log: Callable[[str], None]) -> tuple[bt.Candles | None, dict[str, Any]]:
    path = data / bd.M1_HISTORY_FILE
    if not path.exists():
        log("M1 history missing: downloading (weight ceiling %d/min) ..." % bd.WEIGHT_PER_MINUTE)
        try:
            bd.download_m1(data, bd.WeightLimiter(), start, end, log=log)
        except bd.Refused as exc:
            log(f"  refused, stopped: {exc}")
    if not path.exists():
        return None, {"rows": 0, "holes": None, "note": "no M1 history"}
    frame = bd.load_m1(path)
    frame = frame[(frame["time"] >= start) & (frame["time"] < end)].reset_index(drop=True)
    holes = bd.m1_holes(frame, start, end)
    missing = sum((b - a) // 60 + 1 for a, b in holes)
    sidecar = path.with_suffix(".json")
    info = json.loads(sidecar.read_text(encoding="utf-8")) if sidecar.exists() else {}
    return bt.Candles.from_frame(frame, seconds=60), {
        "rows": len(frame),
        "expected": (end - start) // 60,
        "holes": len(holes),
        "missing_minutes": missing,
        "hole_list": [(utc(a), utc(b)) for a, b in holes[:20]],
        "download_runs": info.get("runs", []),
    }


# --- statistics ---------------------------------------------------------------------


class Intervals:
    """Seeded bootstrap streams, so every interval is reproducible.

    Without ``keyed`` one stream runs through the calls in order (the main tables, whose order is
    fixed). With ``keyed`` every call names its row and gets streams seeded from that name alone,
    so a row's interval does not depend on which rows ran before it (the sensitivity tables,
    where rule sets get added).
    """

    def __init__(self, seed: int, keyed: bool = False) -> None:
        self.seed = seed
        self.keyed = keyed
        self.trade_rng = np.random.default_rng(seed)
        self.day_rng = np.random.default_rng(seed + 1)

    def _streams(self, key: str | None) -> tuple[np.random.Generator, np.random.Generator]:
        if not self.keyed:
            return self.trade_rng, self.day_rng
        if key is None:
            raise ValueError("a keyed Intervals needs the row's key")
        base = self.seed + zlib.crc32(key.encode("utf-8"))
        return np.random.default_rng(base), np.random.default_rng(base + 1)

    def of(self, trades: Sequence[bt.Trade], key: str | None = None) -> dict[str, Any]:
        trade_rng, day_rng = self._streams(key)
        ordered = bt.closed_in_exit_order(trades)
        net = [float(t.net_r) for t in ordered if t.net_r is not None]
        won = [t.outcome == bt.TP for t in ordered]
        days = [t.signal_time // 86400 for t in ordered]
        block = cr.day_block_bootstrap(net, won, [True] * len(net), days, day_rng, BOOTSTRAP_RESAMPLES)
        return {
            "win_rate_ci": cr.wilson(sum(won), len(won)),
            "avg_net_r_ci": cr.bootstrap_mean(net, trade_rng, BOOTSTRAP_RESAMPLES),
            "avg_net_r_ci_days": block["avg_net_r"],
            "days": len(set(days)),
        }


def describe(result: bt.BacktestResult, intervals: Intervals, key: str | None = None) -> dict[str, Any]:
    s = bt.stats(result.trades).to_dict()
    s.update(intervals.of(result.trades, key))
    s["skipped"] = {k: v for k, v in result.skip_counts().items() if v}
    s["signals"] = len(result.trades) + len(result.skips)
    return s


def rounded(value: Any) -> Any:
    if isinstance(value, float):
        return None if not math.isfinite(value) else round(value, 4)
    if isinstance(value, (list, tuple)):
        return [rounded(v) for v in value]
    if isinstance(value, dict):
        return {k: rounded(v) for k, v in value.items()}
    return value


# --- the runs -----------------------------------------------------------------------


def period_bounds(period: str, cut: int) -> tuple[int | None, int | None]:
    return {"whole": (None, None), "first_70": (None, cut), "last_30": (cut, None)}[period]


def run_all(
    pools: dict[str, list[bt.BtSignal]],
    m15: bt.Candles,
    cut: int,
    rule: bt.EntryRule,
    costs: Sequence[float],
    fine: bt.Candles | None = None,
    periods: Sequence[str] = PERIODS,
) -> dict[tuple[str, float, str], bt.BacktestResult]:
    out = {}
    for variant, pool in pools.items():
        for period in periods:
            start, end = period_bounds(period, cut)
            for cost in costs:
                out[(variant, cost, period)] = bt.run(pool, m15, cost, rule, fine, start, end)
    return out


def check_costs_neutral(results: dict[tuple[str, float, str], bt.BacktestResult], costs: Sequence[float]) -> None:
    """Costs must never change which trades are taken or how they exit."""
    for (variant, cost, period), res in results.items():
        base = results[(variant, costs[0], period)]
        assert [(t.signal_id, t.outcome, t.exit_time) for t in res.trades] == [
            (t.signal_id, t.outcome, t.exit_time) for t in base.trades
        ], (variant, cost, period)
        assert res.skips == base.skips


# --- report pieces ------------------------------------------------------------------


MAIN_HEAD = (
    "| variant | cost | signals | taken | closed | wins (gap) | losses (gap) | open at end | win rate [95% Wilson] "
    "| avg net R [95% trades] [95% days] | profit factor | total R | max DD R | loss streak | hold h median / p90 / max |\n"
    "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|\n"
)


def pf_text(v: float | None) -> str:
    return "-" if v is None else f"{v:.2f}"


def main_row(variant: str, cost: float, d: dict[str, Any]) -> str:
    hold = "-" if d["hold_hours_median"] is None else (
        f"{d['hold_hours_median']:.1f} / {d['hold_hours_p90']:.1f} / {d['hold_hours_max']:.1f}"
    )
    return (
        f"| {variant} | {cost:.2f} | {d['signals']} | {d['trades']} | {d['n_closed']} | {d['wins']} ({d['gap_wins']}) "
        f"| {d['losses']} ({d['gap_losses']}) | {d['open_at_end']} | {pct(d['win_rate'])} {ci_text(d['win_rate_ci'], True)} "
        f"| {num(d['avg_net_r'])} {ci_text(d['avg_net_r_ci'])} {ci_text(d['avg_net_r_ci_days'])} "
        f"| {pf_text(d['profit_factor'])} | {d['total_net_r']:+.1f} | {d['max_drawdown_r']:.1f} "
        f"| {d['longest_losing_streak']} | {hold} |\n"
    )


def skip_table(described: dict[tuple[str, float, str], dict[str, Any]], period: str) -> str:
    lines = [
        "| variant | signals | taken | skipped: position open | skipped: market closed at entry | skipped: no entry candle |\n",
        "|---|---|---|---|---|---|\n",
    ]
    for variant in VARIANTS:
        d = described[(variant, COST_LEVELS[0], period)]
        sk = d["skipped"]
        lines.append(
            f"| {variant} | {d['signals']} | {d['trades']} | {sk.get(bt.SKIP_POSITION_OPEN, 0)} "
            f"| {sk.get(bt.SKIP_MARKET_CLOSED, 0)} | {sk.get(bt.SKIP_NO_CANDLE, 0)} |\n"
        )
    return "".join(lines)


def gate_entry(d: dict[str, Any], cost: float) -> dict[str, Any]:
    n, avg = d["n_closed"], d["avg_net_r"]
    trade_side, day_side = side_of_zero(d["avg_net_r_ci"]), side_of_zero(d["avg_net_r_ci_days"])
    if trade_side == day_side:
        interval = trade_side
    elif "no interval" in (trade_side, day_side):
        interval = "no interval"
    else:
        interval = "includes 0"
    return {
        "closed_last_30": n,
        "avg_net_r": avg,
        "enough_trades": n >= GATE_TRADES,
        "positive": avg is not None and avg > 0,
        "met": cost > 0 and n >= GATE_TRADES and avg is not None and avg > 0,
        "interval": interval,
        "reference_only": cost == 0,
    }


def gate_line(variant: str, cost: float, label: str, g: dict[str, Any], d: dict[str, Any]) -> str:
    ci = f"trades {ci_text(d['avg_net_r_ci'])}, days {ci_text(d['avg_net_r_ci_days'])}"
    if g["reference_only"]:
        verdict = "reference only (no cost): not a gate row"
    elif g["met"]:
        verdict = "gate as written MET (>= 100 closed trades and avg net R > 0)"
    else:
        why = []
        if not g["enough_trades"]:
            why.append(f"fewer than {GATE_TRADES} closed trades")
        if not g["positive"]:
            why.append("avg net R not > 0")
        verdict = "gate NOT met (" + ", ".join(why) + ")"
    return (
        f"- {variant}, cost {cost:.2f} ({label}): last 30% {g['closed_last_30']} closed trades, avg net R "
        f"{num(g['avg_net_r'])}: {verdict}; the 95% interval {g['interval']} ({ci})"
    )


SENS_HEAD = (
    "| entry | variant | cost | taken | closed | win rate [95% Wilson] | avg net R [95% trades] [95% days] "
    "| max DD R | skipped: outside zone | skipped: closed at entry | not settled (of which M1 does not add up) |\n"
    "|---|---|---|---|---|---|---|---|---|---|---|\n"
)


def sens_row(label: str, variant: str, cost: float, d: dict[str, Any]) -> str:
    sk = d["skipped"]
    return (
        f"| {label} | {variant} | {cost:.2f} | {d['trades']} | {d['n_closed']} | {pct(d['win_rate'])} "
        f"{ci_text(d['win_rate_ci'], True)} | {num(d['avg_net_r'])} {ci_text(d['avg_net_r_ci'])} "
        f"{ci_text(d['avg_net_r_ci_days'])} | {d['max_drawdown_r']:.1f} | {sk.get(bt.SKIP_OUTSIDE_ZONE, 0)} "
        f"| {sk.get(bt.SKIP_MARKET_CLOSED, 0)} "
        f"| {sk.get(bt.SKIP_FILL_NOT_SETTLED, 0) + sk.get(bt.SKIP_FILL_MISMATCH, 0) + d['not_settled']} "
        f"({sk.get(bt.SKIP_FILL_MISMATCH, 0)}) |\n"
    )


SENS_KEYS = (
    "trades", "n_closed", "not_settled", "win_rate", "win_rate_ci", "avg_net_r", "avg_net_r_ci", "avg_net_r_ci_days",
    "max_drawdown_r", "skipped",
)  # fmt: skip


def compact(d: dict[str, Any], keys: Sequence[str] | None = None) -> dict[str, Any]:
    keys = keys or (
        "trades", "n_closed", "wins", "losses", "gap_losses", "gap_wins", "open_at_end", "not_settled", "win_rate",
        "win_rate_ci",
        "avg_net_r", "avg_net_r_ci", "avg_net_r_ci_days", "profit_factor", "total_net_r", "max_drawdown_r",
        "longest_losing_streak", "hold_hours_median", "hold_hours_p90", "hold_hours_max", "skipped",
    )  # fmt: skip
    return rounded({k: d[k] for k in keys if k in d})


# --- trades file --------------------------------------------------------------------


def write_trades(path: Path, results: dict[tuple[str, float, str], bt.BacktestResult]) -> int:
    columns = [
        "variant", "period", "signal_id", "side", "signal_time_utc", "status", "skip_reason", "fill_time_utc",
        "fill_price", "stop_loss", "take_profit", "sl_distance", "exit_time_utc", "exit_price", "outcome", "gap", "gap_side",
        "both_touched", "closed_candles_held", "hold_hours", "gross_r",
        *[f"net_r_{cost_key(c)}" for c in COST_LEVELS],
    ]  # fmt: skip
    rows = 0
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        for variant in VARIANTS:
            for period in PERIODS:
                by_cost = {c: results[(variant, c, period)] for c in COST_LEVELS}
                base = by_cost[COST_LEVELS[0]]
                net = {c: {t.signal_id: t.net_r for t in r.trades} for c, r in by_cost.items()}
                entries: list[tuple[int, dict[str, Any]]] = []
                for t in base.trades:
                    entries.append((t.signal_time, {
                        "signal_id": t.signal_id, "side": t.side, "signal_time_utc": utc(t.signal_time), "status": "taken",
                        "fill_time_utc": utc(t.fill_time), "fill_price": t.fill_price, "stop_loss": round(t.stop_loss, 4),
                        "take_profit": round(t.take_profit, 4), "sl_distance": round(t.sl_distance, 4),
                        "exit_time_utc": utc(t.exit_time), "exit_price": t.exit_price, "outcome": t.outcome, "gap": t.gap,
                        "gap_side": ("stop" if t.outcome == bt.SL else "target") if t.gap else "",
                        "both_touched": t.both_touched, "closed_candles_held": t.closed_candles_held,
                        "hold_hours": None if t.hold_seconds is None else round(t.hold_seconds / 3600, 2),
                        "gross_r": None if t.gross_r is None else round(t.gross_r, 4),
                        **{f"net_r_{cost_key(c)}": None if net[c][t.signal_id] is None else round(net[c][t.signal_id], 4)
                           for c in COST_LEVELS},
                    }))  # fmt: skip
                for s in base.skips:
                    entries.append((s.signal_time, {
                        "signal_id": s.signal_id, "side": s.side, "signal_time_utc": utc(s.signal_time),
                        "status": "skipped", "skip_reason": s.reason,
                    }))  # fmt: skip
                for _, row in sorted(entries, key=lambda e: e[0]):
                    writer.writerow({"variant": variant, "period": period, **row})
                    rows += 1
    return rows


# --- main ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", type=Path, default=cr.DATA_DIR)
    parser.add_argument("--report", type=Path, default=REPORT)
    args = parser.parse_args(argv)
    started = time.monotonic()

    def log(text: str) -> None:
        print(f"[{time.monotonic() - started:6.0f} s] {text}", flush=True)

    limiter = bd.WeightLimiter()
    source = BinanceSource(cr.SYMBOL, get_json=limiter)
    try:
        closed, download = cr.load_m15(args.data / cr.M15_FILE, source)
    except Exception as exc:  # noqa: BLE001 - reported and stopped
        print(f"The M15 history could not be read: {exc}", file=sys.stderr)
        return 1
    gaps = cd.find_gaps(closed, cr.TIMEFRAME)
    first, data_end = int(closed["time"].iloc[0]), int(closed["time"].iloc[-1]) + cr.STEP
    log(f"M15: {len(closed)} closed candles {utc(first)} to {utc(data_end)} UTC ({download['this_run']}); holes {len(gaps)}")

    sent, outcomes, fresh = cr.cached_replay(closed, args.data / "compare_rules" / "decisions.json", cr.LIVE_WINDOW)
    log(f"sent signals: {len(sent)} ({'computed' if fresh else 'cached replay'}); expected {EXPECTED_SIGNALS}")
    views = cr.swing_views(closed, sent)
    log(f"swing views: F1 keeps {sum(v.keep_f1 for v in views)}, F2 keeps {sum(v.keep_f2 for v in views)}")
    signals = [bt_signal(s) for s in sent]
    pools = {
        "current": signals,
        "F1": [s for s, v in zip(signals, views) if v.keep_f1],
        "F2": [s for s, v in zip(signals, views) if v.keep_f2],
    }

    times = closed["time"].to_numpy(dtype=np.int64)
    tradable = tradable_mask(times)
    m15 = bt.Candles.from_frame(closed, tradable)
    cut_index, cut = bt.cut_time(m15, LAST_SHARE)
    log(f"cut: candle {cut_index} of {len(m15)} at {utc(cut)} UTC; tradable candles {int(tradable.sum())} of {len(m15)}")

    # Hours: the live rule of 2026-11-24 (probably_closed at the decision time; the live filter uses
    # core.sessions.calendar_closed since 2026-12-17) vs the assumed sessions model.
    sent_closed_by_sessions = sum(1 for s in signals if not sessions.is_open(s.signal_time))
    sent_entry_not_open = sum(1 for s in signals if (k := m15.index_at(s.signal_time)) is not None and not tradable[k])
    closes = times + cr.STEP
    live_closed = np.array([probably_closed(int(t)) for t in closes])
    model_closed = np.array([not sessions.is_open(int(t)) for t in closes])
    hours_compare = {
        "sent_signals_live_rule_open_model_closed_at_decision": sent_closed_by_sessions,
        "sent_signals_entry_candle_not_open_in_model": sent_entry_not_open,
        "candle_closes_live_closed_model_open": int((live_closed & ~model_closed).sum()),
        "candle_closes_live_open_model_closed": int((~live_closed & model_closed).sum()),
        "candle_closes": len(closes),
    }
    log(f"hours compare: {hours_compare}")

    next_open_in_zone = sum(
        1 for s in signals if (k := m15.index_at(s.signal_time)) is not None and s.zone_low <= m15.open_[k] <= s.zone_high
    )

    # Main runs.
    main_results = run_all(pools, m15, cut, bt.EntryRule(), COST_LEVELS)
    check_costs_neutral(main_results, COST_LEVELS)
    log(f"main runs: {len(main_results)}")
    intervals = Intervals(BOOTSTRAP_SEED)
    described = {key: describe(res, intervals) for key, res in main_results.items()}
    gates = {
        v: {cost_key(c): gate_entry(described[(v, c, "last_30")], c) for c in COST_LEVELS} for v in VARIANTS
    }

    # Sensitivity: M1 data, ties, delays.
    fine, fine_info = load_fine(args.data, first, data_end, log)
    log(f"M1: {fine_info.get('rows')} rows of {fine_info.get('expected')}, holes {fine_info.get('holes')}")
    delay_path = args.data / bd.DELAY_FILE
    delay = json.loads(delay_path.read_text(encoding="utf-8")) if delay_path.exists() else None
    measured_minutes = None
    if delay and delay.get("max_s") is not None:
        measured_minutes = max(1, math.ceil(float(delay["max_s"]) / 60))

    sens_intervals = Intervals(BOOTSTRAP_SEED + 10, keyed=True)  # per-row seeds: adding a rule moves no other row
    tie_results = run_all(pools, m15, cut, bt.EntryRule(settle_with_m1=True), SENS_COSTS, fine, ("whole", "last_30"))
    tie_summary: dict[str, Any] = {}
    tie_rows = []
    for (variant, cost, period), res in tie_results.items():
        main_res = main_results[(variant, cost, period)]
        assert [t.signal_id for t in res.trades] == [t.signal_id for t in main_res.trades]  # same chain
        main_by = {t.signal_id: t for t in main_res.trades}
        both = sum(1 for t in main_res.trades if t.both_touched)
        changed = sum(1 for t in res.trades if t.closed and main_by[t.signal_id].outcome != t.outcome)
        reasons = Counter(t.not_settled_reason for t in res.trades if t.outcome == bt.NOT_SETTLED)
        d = describe(res, sens_intervals, f"m1 ties|{variant}|{cost_key(cost)}|{period}")
        settled_ids = {t.signal_id for t in res.trades if t.closed}
        main_same = bt.stats([main_by[i] for i in settled_ids]).avg_net_r
        unsettled_main = [main_by[t.signal_id].net_r for t in res.trades if t.outcome == bt.NOT_SETTLED]
        tie_summary[f"{variant}|{cost_key(cost)}|{period}"] = {
            **compact(d, SENS_KEYS), "both_touched": both, "changed_sl_to_tp": changed, "not_settled_reasons": dict(reasons),
            "main_avg_net_r_same_trades": rounded(main_same), "not_settled_main_net_r": rounded(unsettled_main),
        }
        tie_rows.append((variant, cost, period, d, both, changed, dict(reasons), main_same, unsettled_main))
    log("M1 tie runs done")

    delay_rules: list[tuple[str, bt.EntryRule]] = []
    for zone in (False, True):
        delay_rules.append(("+1 candle" + (", zone only" if zone else ", anyway"), bt.EntryRule(delay_candles=1, zone_only=zone)))
    for zone in (False, True):
        delay_rules.append((
            "+1 candle" + (", zone only" if zone else ", anyway") + ", slot checked at decision",
            bt.EntryRule(delay_candles=1, zone_only=zone, slot_at_decision=True),
        ))  # fmt: skip
    minute_list = sorted({*(EXTRA_DELAYS), *([measured_minutes] if measured_minutes else [])})
    for minutes in minute_list:
        tag = f"+{minutes} min" + (" (measured, rounded up)" if minutes == measured_minutes else "")
        for zone in (False, True):
            delay_rules.append((tag + (", zone only" if zone else ", anyway"), bt.EntryRule(delay_minutes=minutes, zone_only=zone)))
    delay_summary: dict[str, Any] = {}
    delay_described: dict[tuple[str, str, float, str], dict[str, Any]] = {}
    for label, rule in delay_rules:
        res_all = run_all(pools, m15, cut, rule, SENS_COSTS, fine, ("whole", "last_30"))
        for (variant, cost, period), res in res_all.items():
            d = describe(res, sens_intervals, f"{label}|{variant}|{cost_key(cost)}|{period}")
            delay_described[(label, variant, cost, period)] = d
            delay_summary[f"{label}|{variant}|{cost_key(cost)}|{period}"] = compact(d, SENS_KEYS)
        log(f"delay rule done: {label}")

    # Earlier zone-fill simulation, side by side.
    earlier_path = args.data / "compare_rules" / "summary.json"
    earlier = json.loads(earlier_path.read_text(encoding="utf-8")) if earlier_path.exists() else None

    # --- outputs ---
    trade_rows = write_trades(args.data / "backtest_trades.csv", main_results)
    log(f"trades file: {trade_rows} rows")

    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    results_json = {
        v: {cost_key(c): {p: compact(described[(v, c, p)]) for p in PERIODS} for c in COST_LEVELS} for v in VARIANTS
    }
    sens_delay_rows = {
        key: val for key, val in delay_summary.items() if key.split("|")[3] == "last_30"
    }
    summary = {
        "generated_at": generated,
        "label": "Симуляц: simulated trades on the Binance XAUUSDT M15 feed, not broker fills, not advice",
        "rules_version": RULES_VERSION,
        "engine": "PLAN 6: entry at the next M15 open, SL/TP from the fill, one position at a time, SL first, no time exit",
        "data": {
            "source": "Binance XAUUSDT perpetual M15 (public market data)",
            "first": utc(first), "end": utc(data_end), "candles": len(closed), "holes": len(gaps),
            "sent_signals": len(signals), "f1_kept": len(pools["F1"]), "f2_kept": len(pools["F2"]),
            "cut_time": utc(cut), "cut_index": cut_index,
        },  # fmt: skip
        "hours_model": sessions.HOURS_LABEL,
        "hours_compare": hours_compare,
        "costs": [{"usd_per_oz": c, "label": label} for c, label in COSTS],
        "periods": {"whole": f"{utc(first)} to {utc(data_end)}", "first_70": f"signals before {utc(cut)}", "last_30": f"signals from {utc(cut)} (flat start)"},
        "results": results_json,
        "gate": rounded(gates),
        "gate_rule": f"PLAN 6: at least {GATE_TRADES} closed trades in the last 30% and avg net R > 0 after costs",
        "status": {v: "experimental" for v in VARIANTS},
        "sensitivity": {
            "m1_ties": {k: v for k, v in tie_summary.items() if k.endswith("last_30") or k.startswith("current")},
            "delay_last_30": sens_delay_rows,
            "measured_delay": None if delay is None else {
                k: delay.get(k) for k in ("measured_at", "boundaries", "min_s", "median_s", "max_s", "median_round_trip_s")
            } | {"minutes_used": measured_minutes},
        },
    }
    out_json = args.data / "backtest_summary.json"
    out_json.write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"wrote {out_json} ({out_json.stat().st_size} bytes)")

    report = build_report(
        closed=closed, gaps=gaps, first=first, data_end=data_end, download=download, outcomes=outcomes, fresh=fresh,
        signals=signals, pools=pools, cut=cut, cut_index=cut_index, tradable=tradable, hours_compare=hours_compare,
        described=described, gates=gates, fine_info=fine_info, delay=delay, measured_minutes=measured_minutes,
        tie_rows=tie_rows, delay_rules=delay_rules, delay_described=delay_described, earlier=earlier,
        next_open_in_zone=next_open_in_zone, generated=generated, trade_rows=trade_rows,
        main_results=main_results,
    )  # fmt: skip
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(report, encoding="utf-8")
    log(f"wrote {args.report}")
    for v in VARIANTS:
        for c in COST_LEVELS:
            d = described[(v, c, "last_30")]
            print(
                f"  {v:7s} {c:.2f} last30: closed {d['n_closed']}, win {pct(d['win_rate'])} {ci_text(d['win_rate_ci'], True)}, "
                f"avg {num(d['avg_net_r'])} {ci_text(d['avg_net_r_ci'])} days {ci_text(d['avg_net_r_ci_days'])}, "
                f"maxDD {d['max_drawdown_r']:.1f}, gate {'met' if gates[v][cost_key(c)]['met'] else 'not met'}"
            )
    return 0


def build_report(**k: Any) -> str:
    closed: pd.DataFrame = k["closed"]
    described = k["described"]
    gates = k["gates"]
    signals = k["signals"]
    pools = k["pools"]
    cut = k["cut"]
    delay = k["delay"]
    fine_info = k["fine_info"]
    hc = k["hours_compare"]
    main_results = k["main_results"]
    out: list[str] = []
    w = out.append

    cur30 = described[("current", 0.30, "last_30")]
    w("# Phase 4 backtest: current rule, F1 and F2 (Симуляц)\n\n")
    w(
        f"Generated {k['generated']} by `backend/scripts/backtest.py` (engine `backend/app/core/backtest.py`). "
        "Simulated trades on the Binance XAUUSDT perpetual M15 feed: not the owner's trades, not broker fills, not "
        "financial advice. Past results do not prove future profit. Costs other than the one spread reading are "
        "ESTIMATES (тооцоолсон зардал), and the broker hours are an ASSUMPTION.\n\n"
    )

    # Plain words (generated from the numbers of this run).
    w("## Reading in plain words\n\n")
    for v in VARIANTS:
        parts = []
        for c in (0.13, 0.30, 0.60):
            d = described[(v, c, "last_30")]
            g = gates[v][cost_key(c)]
            parts.append(
                f"{c:.2f}: {num(d['avg_net_r'])} R ({'gate met' if g['met'] else 'gate not met'}, interval {g['interval']})"
            )
        d30 = described[(v, 0.30, "last_30")]
        dwh = described[(v, 0.30, "whole")]
        w(
            f"- {v}: last 30% {d30['n_closed']} closed trades one position at a time, win rate {pct(d30['win_rate'])} "
            f"(break-even at these sizes {pct(d30['breakeven_win_rate'])}). Avg net R by cost: " + "; ".join(parts)
            + f". Whole period at 0.30: {dwh['n_closed']} closed, {num(dwh['avg_net_r'])} R {ci_text(dwh['avg_net_r_ci'])}.\n"
        )
    dd = k["delay_described"]
    sens_parts = []
    for label, _ in k["delay_rules"]:
        d = dd[(label, "current", 0.30, "last_30")]
        sens_parts.append(f"{label} {num(d['avg_net_r'])} (n {d['n_closed']})")
    tie = {(r[0], r[1], r[2]): r for r in k["tie_rows"]}
    tie_wh, tie_30 = tie[("current", 0.30, "whole")], tie[("current", 0.30, "last_30")]
    tie_changed, tie_both = tie_wh[5], tie_wh[4]

    def tie_words(r: tuple, name: str) -> str:
        return (
            f"{name}: SL first {num(r[7])} vs M1 {num(r[3]['avg_net_r'])} on the same {r[3]['n_closed']} closed trades"
        )
    w(
        f"- Sensitivity (separate from the main result), current at 0.30, last 30%: main {num(cur30['avg_net_r'])} "
        f"(n {cur30['n_closed']}); " + "; ".join(sens_parts) + ". Every one of these intervals is listed in the "
        "sensitivity tables; read single rows with care, many rows were computed. '+1 candle' checks the "
        "one-position slot at the delayed fill (as the main rule, where the decision time is the fill time); the "
        "'slot checked at decision' rows skip a signal decided while a position was open even when that position "
        "has closed by the delayed fill, and they move the result a lot, so neither +1 candle row is the only answer. "
        f"Same-candle order: over the whole period {tie_both} current-rule trades exited on a candle touching both "
        f"levels; M1 candles turned {tie_changed} of them from SL into TP and left {tie_wh[3]['not_settled']} not "
        f"settled (SL first: {', '.join(num(x) for x in tie_wh[8]) or 'none'} R, left out of the M1 average). Avg net R "
        f"at 0.30, {tie_words(tie_wh, 'whole')}; {tie_words(tie_30, 'last 30%')}.\n"
    )
    w(
        "- The PLAN 6 gate as written (>= 100 closed trades in the last 30% and avg net R > 0 after costs) is a "
        "point-estimate test. Read it together with the interval column: a gate 'met' with an interval that "
        "includes 0 does not show an edge.\n"
        "- F1 and F2 stay experimental. No label in the live app is changed by this report: whether signals become "
        "'backtest passed' is the owner's decision after Phase 4 (PLAN 8).\n\n"
    )

    w("## Setup\n\n")
    w(
        f"- Data: {len(closed)} closed M15 candles, {utc(k['first'])} to {utc(k['data_end'])} UTC, holes {len(k['gaps'])} "
        f"({k['download']['this_run']}; sidecar: {k['download'].get('note', '?')}).\n"
        f"- Signals: {len(signals)} sent by the current rule v{RULES_VERSION} (BUY {sum(s.side == BUY for s in signals)}, "
        f"SELL {sum(s.side == SELL for s in signals)}): `filters.replay` per closed candle on the last {cr.LIVE_WINDOW} "
        f"closed candles with the market-hours rule `pricecheck.probably_closed` (the live rule until 2026-12-17) "
        f"({'computed now' if k['fresh'] else 'read from the cached replay data/compare_rules/decisions.json, keyed by the candles'}). "
        f"This is the signal list of the earlier zone-fill report ({EXPECTED_SIGNALS} sent signals): "
        f"{'same count' if len(signals) == EXPECTED_SIGNALS else 'COUNT DIFFERS'}.\n"
        f"- F1 keeps {len(pools['F1'])} and F2 keeps {len(pools['F2'])} of them (`swing.agrees_f1` / `agrees_f2`, judged on "
        "the candles closed by each signal time, as in compare_rules). Each variant then goes through the same engine.\n"
        f"- Split (PLAN 6 rule 5): the first 70% of the candles in-sample, the last 30% from candle {k['cut_index']} of "
        f"{len(closed)} = {utc(cut)} UTC (the earlier report's cut was {EARLIER_CUT} UTC: "
        f"{'same' if utc(cut) == EARLIER_CUT else 'DIFFERENT'}). The last-30% run starts flat at the cut; a position open "
        "across the cut belongs to the first part. Nothing is tuned: every parameter is the PLAN value (score "
        "thresholds +-3, H1 filter, SL 1.5 x ATR, TP 2.0 x ATR, zone 0.25 x ATR, validity 30 minutes).\n"
        f"- Decision outcomes of the replay: {', '.join(f'{a}: {b}' for a, b in sorted(k['outcomes'].items()))}.\n\n"
    )

    w("## Rules exactly as run\n\n")
    w(
        "1. A signal is decided at the close of its signal candle. Nothing before that moment is read for its entry "
        "or exit.\n"
        "2. Entry at the open of the next M15 candle (the one opening at the decision time). SL = fill -+ 1.5 x ATR, "
        "TP = fill +- 2.0 x ATR: the signal's distances applied to the fill.\n"
        "3. One position at a time. A signal decided while a position is open is skipped ('position open'): no "
        "reversal, no adding. The slot is free from the close of the exit candle; a signal decided at that close can "
        "enter, because its entry candle opens after the exit.\n"
        "4. If one candle touches both SL and TP, SL counts first, the entry candle included (its whole range comes "
        "after the fill at its open).\n"
        "5. Broker hours (assumed, below): no entry into a candle that is not open for all 15 minutes; such a signal "
        "is skipped ('market closed at entry') and not carried to the reopen. While a position is open, candles in "
        "closed hours trigger nothing. A candle that opens beyond the stop exits at its open (a gap loss, can be worse "
        "than -1R); one that opens beyond the target exits at the target price (conservative).\n"
        "6. No time exit (PLAN 6 has none). A position open at the data end is 'open at end' and stays out of every "
        "closed metric.\n"
        "7. Costs: net R = ((exit - fill) x direction - cost) / (SL distance). Costs never change which trades are "
        "taken (checked by the script for every run).\n"
        "8. Metrics on closed trades in exit order: win rate = TP exits / closed (Wilson 95%); avg net R with 95% "
        "percentile bootstrap intervals over trades and over whole UTC days (signal day), "
        f"{BOOTSTRAP_RESAMPLES} resamples, seed {BOOTSTRAP_SEED}; profit factor = sum of positive net R / |sum of "
        "negative net R|; max drawdown on the cumulative net R; longest run of negative net R.\n\n"
    )

    w("## Broker hours: an assumption\n\n")
    w(
        f"Model (`backend/app/core/sessions.py`): {sessions.HOURS_LABEL}. MOT Capital's real XAUUSD session hours are "
        "still an open question (PLAN 10); nothing in the repository gives them. "
        f"{int(k['tradable'].sum())} of {len(closed)} M15 candles are open for all 15 minutes in this model.\n\n"
        "The live filter of 2026-11-24 used `pricecheck.probably_closed` (fixed 22:00-23:00 UTC break and "
        "Friday 22:00 to Sunday 23:00 UTC, US winter hours all year; since 2026-12-17 it uses "
        "`core.sessions.calendar_closed`). How the two rules differ on this data:\n\n"
        f"- Sent signals whose decision time the live rule calls open but the model calls closed: "
        f"{hc['sent_signals_live_rule_open_model_closed_at_decision']} of {len(signals)}.\n"
        f"- Sent signals whose entry candle is not fully open in the model: {hc['sent_signals_entry_candle_not_open_in_model']} "
        "(they are skipped as 'market closed at entry' when the slot is free).\n"
        f"- Over all {hc['candle_closes']} candle closes: live closed / model open {hc['candle_closes_live_closed_model_open']}, "
        f"live open / model closed {hc['candle_closes_live_open_model_closed']} (the summer-time hour in both directions).\n\n"
        "The live filter was switched to the model plus holidays on 2026-12-17 (`core.sessions.calendar_closed`, the "
        "owner's decision); this replay keeps the old rule.\n\n"
    )

    w("## Costs\n\n")
    w(
        "Searched the repository (code, docs, data) for MOT Capital's spread, commission, swap and trading hours. "
        "Found only the single spread reading in PLAN 10 (bid 4062.08 / ask 4062.21 = 0.13 USD at 2026-11-11 07:44 "
        "UTC, Asian session, no news). No commission, swap, slippage or session-hours figure exists. So:\n\n"
    )
    w("| cost USD/oz round trip | label |\n|---|---|\n")
    for c, label in COSTS:
        w(f"| {c:.2f} | {label} |\n")
    w(
        "\nIn R the cost is cost / SL distance; with the ATR of this period it is small next to 1R but it is paid on "
        "every trade. Spreads widen at the daily rollover and around news, so 0.13 is likely a lower bound.\n\n"
    )

    titles = {
        "whole": f"Whole period ({utc(k['first'])} to {utc(k['data_end'])} UTC)",
        "first_70": f"First 70% (signals before {utc(cut)} UTC; in-sample, nothing was tuned)",
        "last_30": f"Last 30% (signals from {utc(cut)} UTC, flat start; the gate period)",
    }
    w("## Main results (PLAN 6 rules)\n\n")
    w(
        "Columns: signals = the variant's sent signals in the period; taken = entered one position at a time; "
        "losses (gap) = SL exits, of which at a gap open; win rate over closed trades; avg net R with the 95% "
        "interval over trades, then over whole days; hold = hours from the fill to the close of the exit candle.\n\n"
    )
    for period in PERIODS:
        w(f"### {titles[period]}\n\n")
        w(MAIN_HEAD)
        for v in VARIANTS:
            for c in COST_LEVELS:
                w(main_row(v, c, described[(v, c, period)]))
        w("\nWhy signals were not taken (the same at every cost):\n\n")
        w(skip_table(described, period))
        w("\n")

    held = ", ".join(f"{v} {described[(v, 0.30, 'whole')]['held_through_closed_hours']}" for v in VARIANTS)
    open_end = ", ".join(f"{v} {described[(v, 0.30, 'whole')]['open_at_end']}" for v in VARIANTS)
    w(
        "Positions held through closed hours (whole period, closed trades that sat through at least one closed "
        f"candle): {held}. Open at the data end (whole period): {open_end}.\n\n"
    )
    w("### Hold time distribution, whole period, closed trades\n\n")
    w("| variant | closed | <= 1 h | 1-4 h | 4-24 h | > 24 h | median h | p90 h | max h |\n|---|---|---|---|---|---|---|---|---|\n")
    for v in VARIANTS:
        trades = [t for t in main_results[(v, 0.30, "whole")].trades if t.closed]
        hours = np.array([t.hold_seconds / 3600 for t in trades])
        d = described[(v, 0.30, "whole")]
        w(
            f"| {v} | {len(trades)} | {int((hours <= 1).sum())} | {int(((hours > 1) & (hours <= 4)).sum())} "
            f"| {int(((hours > 4) & (hours <= 24)).sum())} | {int((hours > 24).sum())} | {d['hold_hours_median']:.2f} "
            f"| {d['hold_hours_p90']:.2f} | {d['hold_hours_max']:.1f} |\n"
        )
    w("\n")

    w("## Gate (PLAN 6), last 30%\n\n")
    w(
        f"Gate as written: at least {GATE_TRADES} closed trades in the last 30% and avg net R > 0 after costs. "
        "'Interval' says whether the 95% intervals over trades and over days agree on a side of 0.\n\n"
    )
    for v in VARIANTS:
        for c, label in COSTS:
            w(gate_line(v, c, label, gates[v][cost_key(c)], described[(v, c, "last_30")]) + "\n")
    w(
        "\nStatus: all three variants stay 'experimental' in the app. PLAN 8: stop after Phase 4 and review the gate "
        "with the owner.\n\n"
    )

    # Sensitivity
    w("## Sensitivity checks (separate from the main result)\n\n")
    w("### M1 history\n\n")
    runs = fine_info.get("download_runs", [])
    w(
        f"`data/{bd.M1_HISTORY_FILE}`: {fine_info.get('rows')} M1 candles of {fine_info.get('expected')} minutes in the "
        f"span; holes {fine_info.get('holes')} ({fine_info.get('missing_minutes')} missing minutes)"
        + (f": {fine_info.get('hole_list')}" if fine_info.get("holes") else "")
        + ". Downloads: "
        + ("; ".join(
            f"{r['started']} to {r['finished']} UTC, {r['requests']} requests, weight {r['weight']}, peak "
            f"{r['peak_minute_weight']} per minute (ceiling {r['weight_ceiling_per_minute']}), error {r['error']}"
            for r in runs) or "none recorded")
        + ". A trade that needs a missing M1 candle is 'not settled', never guessed.\n\n"
    )
    w("### Same-candle order: SL first (main) vs settled on M1\n\n")
    w(
        "Where one M15 candle touched both levels, its 15 M1 candles are replayed (they must all be there and add up "
        "to the M15 candle). An M1 candle that again touches both is 'not settled'. The exit candle is the same either "
        "way, so the same trades are taken; only outcomes can change.\n\n"
        "Compare the M1 average with the SL-first average on the same closed trades: a not-settled trade is left "
        "out of the M1 run's closed set, and its SL-first result is shown separately.\n\n"
        "| variant | cost | period | closed | both-level candles | SL -> TP on M1 | not settled (reasons) | not settled: SL-first net R | win rate | avg net R on M1 [95% trades] [95% days] | SL first, same closed trades | SL first, all main trades |\n"
        "|---|---|---|---|---|---|---|---|---|---|---|---|\n"
    )
    for variant, cost, period, d, both, changed, reasons, main_same, unsettled_main in k["tie_rows"]:
        w(
            f"| {variant} | {cost:.2f} | {period} | {d['n_closed']} | {both} | {changed} | {d['not_settled']} {reasons or ''} "
            f"| {', '.join(num(x) for x in unsettled_main) or '-'} "
            f"| {pct(d['win_rate'])} | {num(d['avg_net_r'])} {ci_text(d['avg_net_r_ci'])} {ci_text(d['avg_net_r_ci_days'])} "
            f"| {num(main_same)} | {num(described[(variant, cost, period)]['avg_net_r'])} |\n"
        )
    w("\n### Measured system delay\n\n")
    if delay:
        per_boundary = ", ".join(f"{r['boundary_utc'][11:16]} {r['seen_after_s']:.2f} s" for r in delay["rows"])
        w(
            f"Measured {delay['measured_at']} UTC: {bd.delay_method()} {delay['boundaries']} boundaries, {delay['polls']} polls. "
            f"Seconds from the M1 boundary to the first answer that listed the new candle: min {delay['min_s']:.2f}, "
            f"median {delay['median_s']:.2f}, max {delay['max_s']:.2f} (median round trip {delay['median_round_trip_s']:.2f} s; "
            f"PC clock minus exchange clock {delay['clock_offset_before_s']:+.3f} s before, {delay['clock_offset_after_s']:+.3f} s after; "
            f"{delay['requests']} requests, weight {delay['weight']}, peak {delay['peak_minute_weight']} per minute). "
            f"Per boundary: {per_boundary} (only 16:15 is also an M15 boundary). "
            f"Rounded up to whole minutes: {k['measured_minutes']} minute(s). Computing the decision itself is milliseconds "
            "(the earlier replay ran about 11 ms per candle). Not measured: "
            f"{delay['not_measured']}, which is why the 1, 2 and 5 minute rows exist.\n\n"
        )
    else:
        w("Not measured in this run (no data/measured_delay.json).\n\n")
    w("### Entry delay\n\n")
    w(
        "The main rule enters at the open of the candle that opens at the decision time. Here the entry is later: "
        "'+1 candle' enters at the open of the second candle after the signal candle; '+N min' enters at the open of "
        "the M1 candle N minutes into the entry candle and follows the rest of that candle on M1 (SL first inside one "
        "M1 candle). 'anyway' always enters; 'zone only' enters only when the delayed fill is still inside the entry "
        "zone (signal close +- 0.25 ATR, PLAN 5.3: do not chase) and otherwise skips the signal. SL and TP distances "
        "apply to the delayed fill. Still one position at a time, same hours and costs.\n\n"
        "The one-position slot is checked at the open of the entry candle, the fill time, as in the main rule "
        "(where the decision time is the fill time). So with '+1 candle' a signal decided while a position is open "
        "still enters when that position's exit candle has closed by the delayed fill (the signal is valid for two "
        "candles, PLAN 5.3). The '+1 candle ... slot checked at decision' rows are a comparison that skips such a "
        "signal ('position open'). For minute delays both give the same answer, because the slot frees only at M15 "
        "closes.\n\n"
        "A minute-delay fill needs all 15 M1 candles of the entry candle, and they must add up to it (same open, "
        "high, low and close, as for the tie settlement). Otherwise the signal is skipped as not settled; the last "
        "column counts these, and in brackets those whose M1 candles are complete but do not add up (the M1 and "
        "M15 histories disagree on some candles in 2025-12 and 2026-01).\n\n"
        f"For reference: the next M15 open lies inside the entry zone for {k['next_open_in_zone']} of {len(signals)} sent "
        "signals (the open of the next candle is the signal close plus the tick between two candles).\n\n"
    )
    for period in ("last_30", "whole"):
        w(f"#### {'Last 30%' if period == 'last_30' else 'Whole period'}\n\n")
        w(SENS_HEAD)
        for v in VARIANTS:
            for c in SENS_COSTS:
                w(sens_row("main: next open", v, c, described[(v, c, period)]))
            for label, _ in k["delay_rules"]:
                for c in SENS_COSTS:
                    w(sens_row(label, v, c, k["delay_described"][(label, v, c, period)]))
        w("\n")

    # Earlier simulation.
    w("## How this differs from the earlier zone-fill simulation\n\n")
    w(
        "The earlier report (compare_rules, 2026-11-23, 'Симуляц') filled a limit order anywhere in the entry zone "
        "within the signal's 30 minutes, made a trade 'uncertain' instead of counting SL first, exited every trade "
        "after 96 candles, ignored the broker's closed hours inside a trade, and only as an extra view took one "
        "position at a time. This backtest enters at the next open, counts SL first, has no time exit, takes one "
        "position at a time throughout, and simulates the assumed broker hours.\n\n"
    )
    earlier = k["earlier"]
    if earlier:
        w("| current, cost 0.30, one position at a time | closed | win rate | avg net R [95% trades] [95% days] | max DD R |\n|---|---|---|---|---|\n")
        for name, key_m, key_i in (
            ("earlier zone-fill view, whole", "one_position_whole", "intervals_one_position_whole"),
            ("earlier zone-fill view, last 30%", "one_position_last_30", "intervals_one_position_last_30"),
        ):
            m, i = earlier[key_m]["current@0.30"], earlier[key_i]["current@0.30"]
            w(
                f"| {name} | {m['n_closed']} | {pct(m['win_rate'])} | {num(m['avg_net_r'])} {ci_text(i['avg_net_r_ci'])} "
                f"{ci_text(i['block_avg_net_r_ci'])} | {m['max_drawdown_r']:.1f} |\n"
            )
        for period, name in (("whole", "Phase 4 backtest, whole"), ("last_30", "Phase 4 backtest, last 30%")):
            d = described[("current", 0.30, period)]
            w(
                f"| {name} | {d['n_closed']} | {pct(d['win_rate'])} | {num(d['avg_net_r'])} {ci_text(d['avg_net_r_ci'])} "
                f"{ci_text(d['avg_net_r_ci_days'])} | {d['max_drawdown_r']:.1f} |\n"
            )
        w("\n(The earlier rows are read from data/compare_rules/summary.json, the earlier run's own output.)\n\n")
    else:
        w("(The earlier summary.json was not found, so no side-by-side numbers.)\n\n")

    w("## Files\n\n")
    w(
        f"- `data/backtest_trades.csv`: {k['trade_rows']} rows, one per variant x period x signal (taken: fill, levels, "
        "exit, outcome, net R at every cost; skipped: the reason). `gap` is True when the exit candle opened beyond "
        "a level (rule 5), and `gap_side` says which: `stop` (exit at that open) or `target` (exit at the target "
        "price). The main tables count them as 'wins (gap)' and 'losses (gap)'.\n"
        "- `data/backtest_summary.json`: the numbers above for the dashboard (no per-trade rows).\n"
        "- Phase 4 'done when' (PLAN 8): engine tests pass (`backend/tests/test_backtest.py`: SL first when a candle "
        "touches both, no future candles used), and this M15 report exists.\n\n"
        "Past results do not prove future profit. Not financial advice.\n"
    )
    return "".join(out)


if __name__ == "__main__":
    raise SystemExit(main())
