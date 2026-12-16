"""The public results page (GET /results, GET /api/public/results): no login, an explicit exception.

The owner chose (2026-12-16) to show the measured results of the signals to anyone, without a login.
Only what is measured is shown, and only through a strict allow-list of fields:

- M15: the journal's announced live rows (origin ``live``), never ``late`` or ``replay`` rows.
- M1, M5, M30: the chart's paper account (backend/app/timeframe_positions.py), labelled «Симуляц».

Origins and timeframes are never blended into one number. Every figure is a simulation on the feed's
own candles, never a broker fill. Below ``MIN_CLOSED`` closed signals no headline percentage is given.
The answer is computed at most once per ``CACHE_SECONDS``, so the public route cannot be used to read
the journal over and over. Nothing here touches an alert, a setting, the news digest, an e-mail field,
a build id, a file path, an address or a secret.
"""

from __future__ import annotations

import math
import threading
import time
from typing import Any, Callable, Iterable

Z95 = 1.959963984540054  # two-sided 95 %
MIN_CLOSED = 30  # below this many closed signals: no headline percentage, a plain note instead
RECENT_ROWS = 100
EQUITY_POINTS_MAX = 1000
CACHE_SECONDS = 60.0

CLOSED_STATES = ("win", "loss", "breakeven")
EXPIRED_STATE = "no_entry"
OPEN_STATES = ("open", "uncertain")

KIND_ANNOUNCED = "announced"  # M15, the journal's announced live rows
KIND_SIMULATION = "simulation"  # M1 / M5 / M30, the chart's paper account («Симуляц»)

NOTE = (
    "Эдгээр үр дүн нь ханшийн эх үүсвэрийн лаан дээр тооцсон симуляц юм: брокерийн бодит гүйлгээ биш, "
    "санхүүгийн зөвлөгөө биш. Өнгөрсөн үр дүн ирээдүйн ашгийг баталгаажуулахгүй. "
    "Зардал: нэг арилжаанд {cost} USD (нээх ба хаах нийт), оролтын үнээс хасч тооцсон."
)
FEW_NOTE = "Хаагдсан дохио {count} байна: {minimum}-аас цөөн тул хувь гаргахгүй."

# The only keys the public answer may carry, at each level (tested).
TOP_KEYS = frozenset({"generated_at", "symbol", "cost_usd", "note", "min_closed", "timeframes", "recent"})
TIMEFRAME_KEYS = frozenset({
    "timeframe", "kind", "closed", "wins", "losses", "breakeven", "open", "expired", "enough", "few_note",
    "win_rate", "win_rate_ci", "break_even_win_rate", "avg_net_r", "avg_net_r_ci", "total_net_r",
    "first_signal", "last_signal", "equity",
})
RECENT_KEYS = frozenset({"time", "timeframe", "kind", "side", "outcome", "net_r"})


def wilson(wins: int, total: int, z: float = Z95) -> tuple[float, float] | None:
    """The Wilson score interval of ``wins / total``; None without a trial."""
    if total <= 0:
        return None
    p = wins / total
    denominator = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denominator
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denominator
    return max(0.0, centre - half), min(1.0, centre + half)


def mean_interval(values: list[float], z: float = Z95) -> tuple[float, float, float] | None:
    """The mean and its normal 95 % interval (sample standard deviation); None for fewer than two values."""
    n = len(values)
    if n < 2:
        return None
    mean = sum(values) / n
    sd = math.sqrt(sum((v - mean) ** 2 for v in values) / (n - 1))
    half = z * sd / math.sqrt(n)
    return mean, mean - half, mean + half


def break_even(rows: list[dict[str, Any]]) -> float | None:
    """The win rate at which the average net R is zero, at the median TP/SL ratio and cost of the closed rows.

    A win pays ``tp/sl - c`` R and a loss costs ``1 + c`` R, with ``c`` the round-trip cost in R."""
    ratios = sorted(r["tp_distance"] / r["sl_distance"] for r in rows if _positive(r.get("tp_distance"))
                    and _positive(r.get("sl_distance")))
    costs = sorted(r["cost"] / r["sl_distance"] for r in rows if _number(r.get("cost"))
                   and _positive(r.get("sl_distance")))
    if not ratios:
        return None
    ratio = _median(ratios)
    cost = _median(costs) if costs else 0.0
    return (1 + cost) / (1 + ratio)


def _median(values: list[float]) -> float:
    middle = len(values) // 2
    return values[middle] if len(values) % 2 else (values[middle - 1] + values[middle]) / 2


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _positive(value: Any) -> bool:
    return _number(value) and value > 0


def _round(value: float | None, digits: int = 4) -> float | None:
    return None if value is None else round(float(value), digits)


def _equity(closed: list[dict[str, Any]]) -> list[list[float]]:
    """[[time, cumulative net R], ...] in exit order, thinned to at most EQUITY_POINTS_MAX (the last kept)."""
    total, points = 0.0, []
    for row in sorted(closed, key=lambda r: (r["exit_time"] or r["time"], r["time"])):
        total += row["net_r"]
        points.append([int(row["exit_time"] or row["time"]), round(total, 4)])
    if len(points) > EQUITY_POINTS_MAX:
        step = math.ceil(len(points) / EQUITY_POINTS_MAX)
        points = points[::step] + ([points[-1]] if (len(points) - 1) % step else [])
    return points


def summarize(timeframe: str, kind: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """One timeframe's block. ``rows`` are normalised rows (``normal_journal`` / ``normal_paper``) of one kind."""
    closed = [r for r in rows if r["state"] in CLOSED_STATES and _number(r.get("net_r"))]
    wins = sum(r["state"] == "win" for r in closed)
    losses = sum(r["state"] == "loss" for r in closed)
    n = len(closed)
    enough = n >= MIN_CLOSED
    interval = wilson(wins, n)
    mean = mean_interval([r["net_r"] for r in closed])
    times = [r["time"] for r in rows]
    return {
        "timeframe": timeframe,
        "kind": kind,
        "closed": n,
        "wins": wins,
        "losses": losses,
        "breakeven": n - wins - losses,
        "open": sum(r["state"] in OPEN_STATES for r in rows),
        "expired": sum(r["state"] == EXPIRED_STATE for r in rows),
        "enough": enough,
        "few_note": None if enough else FEW_NOTE.format(count=n, minimum=MIN_CLOSED),
        "win_rate": _round(wins / n) if enough else None,
        "win_rate_ci": [_round(interval[0]), _round(interval[1])] if enough and interval else None,
        "break_even_win_rate": _round(break_even(closed)) if enough else None,
        "avg_net_r": _round(mean[0]) if enough and mean else None,
        "avg_net_r_ci": [_round(mean[1]), _round(mean[2])] if enough and mean else None,
        "total_net_r": round(sum(r["net_r"] for r in closed), 4),
        "first_signal": min(times) if times else None,
        "last_signal": max(times) if times else None,
        "equity": _equity(closed),
    }


def _outcome(row: dict[str, Any]) -> str | None:
    if row["state"] == EXPIRED_STATE:
        return "expired"
    if row["state"] in CLOSED_STATES and row.get("exit_reason") in ("tp", "sl", "time"):
        return row["exit_reason"]
    return None


def recent(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The newest RECENT_ROWS finished signals of every timeframe, every outcome (losses too), newest first."""
    done = [r for r in rows if _outcome(r) is not None]
    done.sort(key=lambda r: (r["time"], r["timeframe"]), reverse=True)
    return [{"time": int(r["time"]), "timeframe": r["timeframe"], "kind": r["kind"], "side": r["side"],
             "outcome": _outcome(r), "net_r": _round(r.get("net_r")) if _number(r.get("net_r")) else None}
            for r in done[:RECENT_ROWS]]


def normal_journal(row: dict[str, Any]) -> dict[str, Any] | None:
    """A journal row (data/signals.db ``signals``) as a normalised row; None for anything but an announced live row."""
    if row.get("origin") != "live" or row.get("side") not in ("BUY", "SELL") or not _number(row.get("signal_time")):
        return None
    return {"time": int(row["signal_time"]), "timeframe": str(row.get("timeframe") or "M15"), "kind": KIND_ANNOUNCED,
            "side": row["side"], "state": row.get("state"), "exit_reason": row.get("exit_reason"),
            "exit_time": row.get("exit_time"), "net_r": row.get("net_r"),
            "sl_distance": row.get("sl_distance"), "tp_distance": row.get("tp_distance"),
            "cost": row.get("costs") if _number(row.get("costs")) else row.get("cost_usd")}


def normal_paper(row: dict[str, Any]) -> dict[str, Any] | None:
    """A paper-account position (signals.timeframes.sqlite3 ``positions`` body) as a normalised row."""
    outcome = row.get("outcome") if isinstance(row.get("outcome"), dict) else {}
    if row.get("side") not in ("BUY", "SELL") or not _number(row.get("signal_time")):
        return None
    return {"time": int(row["signal_time"]), "timeframe": str(row.get("timeframe")), "kind": KIND_SIMULATION,
            "side": row["side"], "state": outcome.get("state"), "exit_reason": outcome.get("exit_reason"),
            "exit_time": outcome.get("exit_time"), "net_r": outcome.get("net_r"),
            "sl_distance": row.get("sl_distance"), "tp_distance": row.get("tp_distance"),
            "cost": outcome.get("costs")}


def build(journal_rows: Iterable[dict[str, Any]], paper_rows: Iterable[dict[str, Any]], *, symbol: str,
          cost_usd: float, now: float, announced: str = "M15",
          simulated: tuple[str, ...] = ("M1", "M5", "M30")) -> dict[str, Any]:
    """The whole public answer from raw rows, allow-listed (pure)."""
    rows = [r for r in map(normal_journal, journal_rows) if r is not None and r["timeframe"] == announced]
    rows += [r for r in map(normal_paper, paper_rows) if r is not None and r["timeframe"] in simulated]
    order = [announced, *simulated]
    blocks = [summarize(tf, KIND_ANNOUNCED if tf == announced else KIND_SIMULATION,
                        [r for r in rows if r["timeframe"] == tf]) for tf in order]
    return {
        "generated_at": int(now),
        "symbol": symbol,
        "cost_usd": cost_usd,
        "note": NOTE.format(cost=f"{cost_usd:.2f}"),
        "min_closed": MIN_CLOSED,
        "timeframes": blocks,
        "recent": recent(rows),
    }


class PublicResults:
    """The cached public answer: worked out at most once per CACHE_SECONDS, whoever asks."""

    def __init__(self, journal_rows: Callable[[], list[dict[str, Any]]],
                 paper_rows: Callable[[], list[dict[str, Any]]], *, symbol: str, cost_usd: float,
                 announced: str = "M15", clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time) -> None:
        self._journal_rows, self._paper_rows = journal_rows, paper_rows
        self._symbol, self._cost, self._announced = symbol, cost_usd, announced
        self._clock, self._wall = clock, wall
        self._lock = threading.Lock()
        self._answer: dict[str, Any] | None = None
        self._at = -math.inf
        self.computed = 0  # how many times the journal was read (tests)

    def answer(self) -> dict[str, Any]:
        with self._lock:
            if self._answer is None or self._clock() - self._at >= CACHE_SECONDS:
                self._answer = build(self._journal_rows(), self._paper_rows(), symbol=self._symbol,
                                     cost_usd=self._cost, now=self._wall(), announced=self._announced)
                self._at = self._clock()
                self.computed += 1
            return self._answer
