"""The page's MT5 price check («MT5 ханш тулгах»): the owner types MT5's bid and ask by hand.

On «Тулгах» the server asks the price source for its bid and ask at that
moment (Binance bookTicker) and returns the signed difference of each price
of the same kind: ``bid_diff = MT5 bid - source bid`` and ``ask_diff = MT5 ask
- source ask`` (and the mids). The typed prices are labelled «Гараар оруулсан
MT5 ханш» on the page.

The typed numbers go to the response and to ``data/price_compare.csv`` only,
never to the candles, the quotes, the signals or the forecast: the chart and
the signals keep using the source's data alone. Accepted readings are added
in ``backend.scripts.compare_prices``' format (``difference`` keeps its meaning,
source minus MT5 mid), so ``compare_prices --report`` counts them.

No broker connection: nothing here talks to MT5 or to any broker.
"""

from __future__ import annotations

import math
import threading
from pathlib import Path
from typing import Any

import pandas as pd

from backend.app.core import indicators, pricecheck, sessions
from backend.app.core.signal import SignalParams
from backend.app.datasource.base import Quote
from backend.scripts import compare_prices as cp
from backend.scripts.collect_candles import utc

ORIGIN_WEB = "web"
RECENT = 20
MAX_TYPED = 1_000_000.0  # a typed price above this is not a gold price
FROZEN_AFTER = 60.0  # seconds: the same MT5 numbers as the last reading after this long may be a frozen screen

# Reasons a reading needs ``confirm: true`` before it is saved.
IMPLAUSIBLE = "implausible"
MARKET_CLOSED = "market_closed"
FROZEN = "frozen"


class ReadingsUnavailable(Exception):
    """The readings file cannot be read or written now (on Windows: open in Excel, for example)."""


class NeedsConfirm(Exception):
    def __init__(self, reasons: list[dict[str, str]], reading: dict[str, Any]) -> None:
        super().__init__("confirm needed")
        self.reasons = reasons
        self.reading = reading


def parse_price(value: Any) -> float:
    """One typed price: a number, or text with a decimal point or comma (``4062,08``)."""
    if isinstance(value, bool):
        raise ValueError("prices must be positive numbers")
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text or len(text) > 32:
            raise ValueError("type two numbers, bid then ask, for example 4062.08 4062.21")
        try:
            number = float(text.replace(",", "."))
        except ValueError:
            raise ValueError("type two numbers, bid then ask, for example 4062.08 4062.21") from None
    else:
        raise ValueError("type two numbers, bid then ask, for example 4062.08 4062.21")
    if not math.isfinite(number) or number <= 0 or number > MAX_TYPED:
        raise ValueError("prices must be positive numbers")
    return number


def parse_typed(bid: Any, ask: Any) -> tuple[float, float]:
    """MT5 bid and ask, checked as ``compare_prices.parse_broker`` checks them."""
    low, high = parse_price(bid), parse_price(ask)
    # The same rules once more through the script's own parser: one definition of a valid pair.
    return cp.parse_broker(f"{low!r} {high!r}")


def zone_half_width(frame: pd.DataFrame | None) -> float | None:
    """0.25 x ATR14 on the feed's closed M15 candles in memory (no extra request)."""
    if frame is None or frame.empty:
        return None
    params = SignalParams()
    closed = frame[frame["closed"].astype(bool)]
    if len(closed) <= params.atr_period:
        return None
    atr = indicators.atr(closed["high"], closed["low"], closed["close"], params.atr_period).dropna()
    return None if atr.empty else params.zone_atr_mult * float(atr.iloc[-1])


class PriceChecks:
    """The readings file and its lock. Rows are written in compare_prices' format plus the web columns."""

    def __init__(self, path: str | Path, source_name: str, source_symbol: str) -> None:
        self.path = Path(path)
        self.source_name = source_name
        self.source_symbol = source_symbol
        self._lock = threading.Lock()

    def rows(self) -> list[dict[str, str]]:
        """This feed's readings: the same source AND the same source symbol (a reading of another
        symbol, or one that names no symbol, is of an unknown instrument and never counted here).
        Raises ReadingsUnavailable when the file cannot be read."""
        with self._lock:
            try:
                return [row for row in cp.read_rows(self.path) if cp.same_feed(row, self.source_name, self.source_symbol)]
            except OSError as error:
                raise ReadingsUnavailable(type(error).__name__) from None

    def evaluate(
        self,
        bid: float,
        ask: float,
        quote: Quote,
        now: float,
        seconds: float,
        zone: float | None,
        confirm: bool,
    ) -> dict[str, Any]:
        """Compare, decide whether a confirmation is needed, and save. Raises NeedsConfirm first when it is."""
        if quote.bid is None or quote.ask is None:
            raise ValueError("the price source gave no bid and ask")
        source_mid = pricecheck.mid(quote.bid, quote.ask)
        mt5_mid = pricecheck.mid(bid, ask)
        moment = quote.time if quote.timed_by_source else now
        r = _round
        reading = {
            "mt5": {"bid": bid, "ask": ask, "mid": r(mt5_mid), "spread": r(ask - bid), "typed_by_hand": True},
            "source": {
                "name": quote.source,
                "symbol": quote.symbol,
                "bid": quote.bid,
                "ask": quote.ask,
                "mid": r(source_mid),
                "spread": r(quote.ask - quote.bid),
                "time": quote.time if quote.timed_by_source else None,
                "age": round(now - quote.time, 3) if quote.timed_by_source else None,
            },
            "bid_diff": r(bid - quote.bid),
            "ask_diff": r(ask - quote.ask),
            "mid_diff": r(mt5_mid - source_mid),
            "checked_at": now,
            "zone_half_width": None if zone is None else r(zone),
        }
        reasons: list[dict[str, str]] = []
        doubt = pricecheck.implausible(bid, ask, source_mid)
        if doubt:
            reasons.append({"code": IMPLAUSIBLE, "text": doubt})
        mine = self.rows()
        if mine:
            last = mine[-1]
            try:
                same = float(last["broker_bid"]) == bid and float(last["broker_ask"]) == ask
                frozen = same and now - float(last["time"]) > FROZEN_AFTER
            except (KeyError, ValueError):
                frozen = False
            if frozen:
                reasons.append({"code": FROZEN, "text": "MT5 shows the same numbers as the last reading"})
        # Either rule: the old one (as the earlier readings were judged) or the live filter's calendar (holidays,
        # US summer time), so a reading on a holiday the card names is flagged too (2026-12-17).
        if pricecheck.probably_closed(now) or sessions.calendar_closed(now):
            reasons.append({"code": MARKET_CLOSED, "text": "the gold market is usually closed at this hour"})
        if reasons and not confirm:
            raise NeedsConfirm(reasons, reading)
        codes = {reason["code"] for reason in reasons}
        # As the script: a reading MT5 may show frozen counts as market_closed (left out of the verdict);
        # an implausible one that was kept on purpose as confirmed_unusual.
        flag = cp.MARKET_CLOSED if codes & {MARKET_CLOSED, FROZEN} else (cp.CONFIRMED if codes else "")
        row = {
            "time": f"{moment:.3f}",
            "utc": utc(moment),
            "broker_bid": bid,
            "broker_ask": ask,
            "broker_mid": round(mt5_mid, 5),
            "broker_spread": round(ask - bid, 5),
            "source": self.source_name,
            "source_symbol": self.source_symbol,
            "source_price": round(source_mid, 5),
            "difference": round(source_mid - mt5_mid, 5),  # compare_prices' meaning: source minus MT5 mid
            "seconds": round(seconds, 3),
            "zone_half_width": "" if zone is None else round(zone, 5),
            "flag": flag,
            "source_bid": quote.bid,
            "source_ask": quote.ask,
            "bid_diff": round(bid - quote.bid, 5),
            "ask_diff": round(ask - quote.ask, 5),
            "origin": ORIGIN_WEB,
            "checked_at": f"{now:.3f}",
        }
        with self._lock:
            try:
                cp.append_row(self.path, row)
            except OSError as error:
                raise ReadingsUnavailable(type(error).__name__) from None
        return {**reading, "flags": sorted(codes), "flag": flag, "confirmed": bool(reasons), "saved": True}

    def progress(self) -> dict[str, Any]:
        rows = self.rows()
        used = [row for row in rows if row.get("flag") != cp.MARKET_CLOSED]
        times = []
        for row in used:
            try:
                times.append(float(row["time"]))
            except (KeyError, ValueError):
                pass
        hours = pricecheck.distinct_hours(times)
        return {
            "readings": len(used),
            "left_out": len(rows) - len(used),
            "target": cp.TARGET_READINGS,
            "hours": hours,
            "min_hours": cp.MIN_HOURS,
            "done": len(used) >= cp.TARGET_READINGS and hours >= cp.MIN_HOURS,
        }

    def recent(self, count: int = RECENT) -> list[dict[str, Any]]:
        out = []
        for row in reversed(self.rows()[-count:]):
            out.append(
                {
                    "time": _number(row.get("time")),
                    "mt5_bid": _number(row.get("broker_bid")),
                    "mt5_ask": _number(row.get("broker_ask")),
                    "source_bid": _number(row.get("source_bid")),
                    "source_ask": _number(row.get("source_ask")),
                    "source_mid": _number(row.get("source_price")),
                    "bid_diff": _number(row.get("bid_diff")),
                    "ask_diff": _number(row.get("ask_diff")),
                    # MT5 minus source, as on the check itself (the file's ``difference`` is the opposite sign)
                    "mid_diff": None if _number(row.get("difference")) is None else -_number(row.get("difference")),  # type: ignore[operator]
                    "zone_half_width": _number(row.get("zone_half_width")),
                    "flag": row.get("flag") or "",
                    "origin": row.get("origin") or "cli",
                }
            )
        return out


def _round(value: float) -> float:
    """Prices to 5 decimals: no float noise such as -6.370000000000346 on the page."""
    return round(value, 5)


def _number(text: Any) -> float | None:
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None
