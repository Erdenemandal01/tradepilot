"""Dashboard panels beside the signals: the next-swing view and the Phase 4 backtest summary.

Neither one creates, flips, blocks or grades a signal. The swing view
(``core.swing``) is worked out on the feed's closed M15 candles once per
closed candle; the experimental filters F1 / F2 only say whether they would
have kept the current card's signal. The backtest block is read from the
file the backtest script wrote.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from backend.app.core import swing as sw
from backend.app.core.signal import BUY, SELL

log = logging.getLogger("tradepilot.panels")

STEP = 900  # M15


class SwingView:
    """``swing.SwingState`` for the last closed M15 candle, cached until the next candle closes."""

    def __init__(self, frame: Callable[[], pd.DataFrame | None]) -> None:
        self._frame = frame
        self._lock = threading.Lock()
        self._key: tuple | None = None
        self._block: dict[str, Any] | None = None

    def block(self, card: dict[str, Any]) -> dict[str, Any]:
        frame = self._frame()
        if frame is None or frame.empty:
            return {"available": False, "reason": "no_candles", "experimental_filters": True, "decides_signals": False}
        closed = frame[frame["closed"].astype(bool)]
        if closed.empty:
            return {"available": False, "reason": "no_candles", "experimental_filters": True, "decides_signals": False}
        last_open = int(closed["time"].iloc[-1])
        signal = None
        if card.get("kind") == "signal" and card.get("side") in (BUY, SELL) and card.get("time") is not None:
            signal = (str(card["side"]), int(card["time"]))
        key = (last_open, len(closed), signal)
        with self._lock:
            if key == self._key and self._block is not None:
                return self._block
            try:
                state = sw.swing_state(closed)
                agreement = None
                if signal is not None:
                    at_signal = sw.swing_state(closed, signal[1])
                    agreement = {
                        "side": signal[0],
                        "signal_time": signal[1],
                        "f1": sw.agrees_f1(signal[0], at_signal),
                        "f2": sw.agrees_f2(signal[0], at_signal),
                        "experimental": True,
                    }
            except (ValueError, KeyError, IndexError) as error:
                log.info("swing view not available: %s", error)
                return {"available": False, "reason": "not_enough_candles", "experimental_filters": True, "decides_signals": False}
            data = state.to_dict()
            self._block = {
                "available": True,
                **data,
                # The analysed candle: the last closed M15 candle (open time) and its close (= analysed_at).
                "candle_time": None if state.analysed_at is None else state.analysed_at - STEP,
                "timeframe": sw.BASE_TIMEFRAME,
                "higher_timeframe": sw.HIGHER_TIMEFRAME,
                "agreement": agreement,
                "experimental_filters": True,  # F1 / F2 are measured, never live
                "decides_signals": False,
            }
            self._key = key
            return self._block


def _row(data: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(data, dict):
        return None
    keep = ("trades", "n_closed", "win_rate", "win_rate_ci", "avg_net_r", "avg_net_r_ci", "avg_net_r_ci_days", "max_drawdown_r")
    return {name: data.get(name) for name in keep}


class BacktestView:
    """The dashboard part of ``data/backtest_summary.json``, re-read when the file changes."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._stamp: tuple[float, int] | None = None
        self._block: dict[str, Any] = {"available": False}

    def block(self) -> dict[str, Any]:
        try:
            info = self.path.stat()
            stamp = (info.st_mtime, info.st_size)
        except OSError:
            return {"available": False}
        with self._lock:
            if stamp != self._stamp:
                try:
                    summary = json.loads(self.path.read_text(encoding="utf-8"))
                    self._block = extract(summary)
                except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
                    log.warning("backtest summary not readable: %s", error)
                    self._block = {"available": False}
                self._stamp = stamp
            return self._block


MAIN_COST = "0.30"
LIVE_VARIANT = "current"  # the rule the live feed runs (F1 / F2 are experimental only)


def _share(flags: list[bool]) -> str | None:
    if not flags:
        return None
    return "all" if all(flags) else "some" if any(flags) else "none"


def backtest_status(block: dict[str, Any] | None) -> dict[str, Any]:
    """What the Phase 4 backtest found for the live rule, from the dashboard block (``extract``).

    ``gate_met`` / ``intervals_include_zero``: "all" | "some" | "none" over the gate rows that are not
    reference only (the tested costs), None without such rows. ``state`` "missing" when the summary
    cannot be read: that says nothing about whether the backtest was done.
    """
    if not isinstance(block, dict) or block.get("available") is not True:
        return {"state": "missing"}
    gate = block.get("gate") if isinstance(block.get("gate"), dict) else {}
    rows = gate.get(LIVE_VARIANT) if isinstance(gate.get(LIVE_VARIANT), dict) else {}
    tested = {
        cost: row for cost, row in rows.items() if isinstance(row, dict) and row.get("reference_only") is not True
    }
    costs = []
    for cost in sorted(tested):
        try:
            costs.append(float(cost))
        except ValueError:
            continue
    status = block.get("status") if isinstance(block.get("status"), dict) else {}
    return {
        "state": "done",
        "variant": LIVE_VARIANT,
        "rule_status": status.get(LIVE_VARIANT),
        "costs": costs,
        "gate_met": _share([row.get("met") is True for row in tested.values()]),
        "intervals_include_zero": _share([row.get("interval") == "includes 0" for row in tested.values()]),
        "generated_at": block.get("generated_at"),
    }


def stats_backtest(block: dict[str, Any] | None) -> dict[str, Any]:
    """The backtest part of GET /api/stats: the live rule's rows of the dashboard block."""
    if not isinstance(block, dict) or block.get("available") is not True:
        return {"available": False}
    pick = lambda name: (block.get(name) or {}).get(LIVE_VARIANT) if isinstance(block.get(name), dict) else None  # noqa: E731
    return {
        "available": True,
        "label": block.get("label"),
        "generated_at": block.get("generated_at"),
        "rules_version": block.get("rules_version"),
        "variant": LIVE_VARIANT,
        "status": pick("status"),
        "costs": block.get("costs"),
        "periods": block.get("periods"),
        "gate_rule": block.get("gate_rule"),
        "gate": pick("gate"),
        "results": pick("results"),
        "summary": backtest_status(block),
    }


def extract(summary: dict[str, Any]) -> dict[str, Any]:
    """The parts of the backtest summary the page shows (docs/WEB.md, GET /api/backtest)."""
    data = summary["data"]
    sensitivity = summary.get("sensitivity", {})
    delay = {
        key.split("|")[0]: _row(value)
        for key, value in sensitivity.get("delay_last_30", {}).items()
        if key.endswith(f"|current|{MAIN_COST}|last_30")
    }
    ties = {
        key: _row(value) | {"both_touched": value.get("both_touched"), "changed_sl_to_tp": value.get("changed_sl_to_tp")}
        for key, value in sensitivity.get("m1_ties", {}).items()
        if key in (f"current|{MAIN_COST}|whole", f"current|{MAIN_COST}|last_30")
    }
    return {
        "available": True,
        "label": summary.get("label"),
        "generated_at": summary.get("generated_at"),
        "rules_version": summary.get("rules_version"),
        "engine": summary.get("engine"),
        "status": summary.get("status"),
        "experimental": ["F1", "F2"],
        "data": {
            "source": data.get("source"),
            "first": data.get("first"),
            "end": data.get("end"),
            "candles": data.get("candles"),
            "holes": data.get("holes"),
            "sent_signals": data.get("sent_signals"),
        },
        "cut": {"time": data.get("cut_time"), "index": data.get("cut_index")},
        "hours_model": summary.get("hours_model"),
        "costs": summary.get("costs"),
        "periods": summary.get("periods"),
        "results": summary.get("results"),
        "gate_rule": summary.get("gate_rule"),
        "gate": summary.get("gate"),
        "sensitivity": {
            "cost": float(MAIN_COST),
            "variant": "current",
            "delay_last_30": delay,
            "m1_ties": ties,
            "measured_delay": sensitivity.get("measured_delay"),
        },
    }
