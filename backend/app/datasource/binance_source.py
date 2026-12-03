"""Binance USD-M futures, XAUUSDT perpetual: public market data, no API key.

Only two public read-only endpoints are used: ``/fapi/v1/klines`` (candles,
also for older history in pages) and ``/fapi/v1/ticker/bookTicker`` (best bid
and ask), plus the public kline market stream for the chart
(``open_candle_stream``; never used for signals). No account endpoints,
no keys, no signed requests.

The contract is quoted in USDT and trades 24/7, so its price differs from a
broker's spot XAUUSD, and it keeps trading while XAUUSD is closed at the
weekend. The market-hours filter (Phase 5) handles the second point; the
price comparison script measures the first.

A candle is reported closed only when the same response lists a newer one.
The PC clock is not used for this: for a few seconds after a close Binance
can still serve the candle in a pre-close state, and a clock that runs ahead
would pass off a forming candle as closed. The price of this rule is a short
delay: a candle is picked up on the first poll after the next one appears.
"""

from __future__ import annotations

import json
import time
from typing import Any, Callable

import pandas as pd

from backend.app.core import candles as cd
from backend.app.datasource import http, ws
from backend.app.datasource.base import (
    Clock,
    DataSource,
    DataSourceError,
    JsonGetter,
    Quote,
    StreamCandle,
    check_limit,
    to_float,
    to_int,
)

BASE_URL = "https://fapi.binance.com"
# Market streams live under the routed path; the legacy wss://fstream.binance.com/ws/<stream> accepts a
# connection but pushes nothing (tried on 2026-11-23).
STREAM_URL = "wss://fstream.binance.com/market/ws"
INTERVALS = {
    "M1": "1m",
    "M3": "3m",
    "M5": "5m",
    "M15": "15m",
    "M30": "30m",
    "H1": "1h",
    "H2": "2h",
    "H4": "4h",
    "D1": "1d",
    "W1": "1w",  # opens on Monday 00:00 UTC
    "MN1": "1M",  # opens on the first of the month, 00:00 UTC
}
MAX_LIMIT = 1500
# Reading history: one page is the largest request the exchange allows (it
# costs 10 of the 2400 request weights a minute). A pause between pages keeps
# the download far below that limit, next to a live feed on the same address.
HISTORY_PAUSE = 0.5
HISTORY_MAX_PAGES = 400  # 600,000 candles: a wall against a loop that never ends
EVENT_SLACK = 86400  # seconds: a stream event's time must lie within a day of its candle's open and close


class BinanceCandleStream:
    """The exchange's live kline stream of one interval: public market data, no key, nothing sent but pongs.

    The exchange pushes the forming candle about every 250 ms while trades
    happen, and once more with ``x: true`` when it has closed.
    """

    def __init__(self, socket: ws.WebSocket, symbol: str, timeframe: str) -> None:
        self._socket = socket
        self._symbol = symbol
        self._timeframe = timeframe
        self._interval = INTERVALS[timeframe]

    def read(self, timeout: float) -> StreamCandle | None:
        deadline = time.monotonic() + max(float(timeout), 0.0)
        while True:
            text = self._socket.recv(max(deadline - time.monotonic(), 0.0))
            if text is None:
                return None
            candle = self._parse(text)
            if candle is not None:
                return candle
            if time.monotonic() >= deadline:
                return None

    def _parse(self, text: str) -> StreamCandle | None:
        try:
            message = json.loads(text)
        except ValueError:
            self.close()
            raise DataSourceError("Binance stream: a message that is not JSON") from None
        if not isinstance(message, dict) or message.get("e") != "kline":
            return None  # not a candle (an answer to a request, for instance): nothing to read in it
        k = message.get("k")
        if not isinstance(k, dict) or message.get("s") != self._symbol or k.get("i") != self._interval:
            self.close()
            raise DataSourceError(f"Binance stream: a kline of another instrument or interval {str(message)[:200]}")
        try:
            opened = to_int(k.get("t"), "open time")
            closed = k.get("x")
            if opened % 1000 or not isinstance(closed, bool):
                raise DataSourceError(f"Binance stream: bad kline {str(k)[:200]}")
            candle = StreamCandle(
                time=opened // 1000,
                open=to_float(k.get("o"), "open"),
                high=to_float(k.get("h"), "high"),
                low=to_float(k.get("l"), "low"),
                close=to_float(k.get("c"), "close"),
                volume=to_float(k.get("v"), "volume"),
                closed=closed,
                event_time=to_int(message.get("E"), "event time") / 1000,
            )
            # The candle must be one the REST answer could hold: aligned, positive, high and low around it.
            cd.validate(pd.DataFrame([candle.bar()]), self._timeframe)
            # The event time says how fresh the chart is: it must lie near the candle it reports
            # (from a day before its open to a day after its close). A negative or absurd time is refused.
            closes = int(cd.following(pd.Series([candle.time]), self._timeframe).iloc[0])
            if not candle.time - EVENT_SLACK <= candle.event_time <= closes + EVENT_SLACK:
                raise DataSourceError(f"Binance stream: event time {candle.event_time!r} far from its candle {candle.time}")
        except DataSourceError:
            self.close()
            raise
        except ValueError as error:
            self.close()
            raise DataSourceError(f"Binance stream: kline failed validation: {error}") from None
        return candle

    def close(self) -> None:
        self._socket.close()


class BinanceSource(DataSource):
    name = "binance"
    chart_timeframes = tuple(INTERVALS)
    stream_timeframes = tuple(INTERVALS)

    def __init__(
        self,
        symbol: str = "XAUUSDT",
        get_json: JsonGetter = http.get_json,
        clock: Clock = time.time,
        base_url: str = BASE_URL,
        sleep: Callable[[float], None] = time.sleep,
        history_pause: float = HISTORY_PAUSE,
        connect_stream: Callable[[str], ws.WebSocket] | None = None,
        stream_url: str = STREAM_URL,
    ) -> None:
        self.symbol = symbol
        self._get_json = get_json
        self._clock = clock
        self._base_url = base_url
        self._sleep = sleep
        self._history_pause = history_pause
        self._connect_stream = connect_stream or (lambda url: ws.connect(url, timeout=10.0))
        self._stream_url = stream_url

    def open_candle_stream(self, timeframe: str) -> BinanceCandleStream:
        """The routed market stream ``<symbol>@kline_<interval>`` (the legacy /ws path pushes nothing)."""
        if timeframe not in INTERVALS:
            raise ValueError(f"Binance source has no stream for timeframe {timeframe!r}")
        url = f"{self._stream_url}/{self.symbol.lower()}@kline_{INTERVALS[timeframe]}"
        return BinanceCandleStream(self._connect_stream(url), self.symbol, timeframe)

    def fetch_candles(self, timeframe: str, limit: int = 500) -> pd.DataFrame:
        check_limit(limit, MAX_LIMIT)
        if timeframe not in INTERVALS:
            raise ValueError(f"Binance source does not support timeframe {timeframe!r}")
        records = self._klines({"symbol": self.symbol, "interval": INTERVALS[timeframe], "limit": str(limit)})
        if not records:
            # The newest candles always exist on a listed contract: an empty list is a failed answer.
            raise DataSourceError(f"Binance klines: no candles in the answer to a request for {limit}")
        return self._frame(records, timeframe, newest_closed=False)

    def _klines(self, params: dict[str, str]) -> list[dict[str, Any]]:
        """One klines request, parsed. The rows carry no ``closed`` mark yet."""
        rows = self._get_json(f"{self._base_url}/fapi/v1/klines", params)
        if not isinstance(rows, list):
            raise DataSourceError(f"Binance klines: unexpected response {str(rows)[:200]}")
        records = []
        for row in rows:
            if not isinstance(row, list) or len(row) < 6:
                raise DataSourceError(f"Binance klines: bad row {str(row)[:200]}")
            records.append(
                {
                    "time": to_int(row[0], "open time") // 1000,
                    "open": to_float(row[1], "open"),
                    "high": to_float(row[2], "high"),
                    "low": to_float(row[3], "low"),
                    "close": to_float(row[4], "close"),
                    "volume": to_float(row[5], "volume"),
                }
            )
        return records

    def _frame(self, records: list[dict[str, Any]], timeframe: str, *, newest_closed: bool) -> pd.DataFrame:
        frame = pd.DataFrame(records, columns=list(cd.CANDLE_COLUMNS))
        # Closed only when the exchange listed a newer candle.
        frame["closed"] = True
        if len(frame) and not newest_closed:
            frame.loc[frame.index[-1], "closed"] = False
        try:
            return cd.validate(frame, timeframe)
        except ValueError as exc:
            raise DataSourceError(f"Binance klines failed validation: {exc}") from None

    def fetch_history(self, timeframe: str, start: int | None = None, end: int | None = None) -> pd.DataFrame:
        """All candles from ``start`` (default: the oldest the exchange has) to ``end`` (default: now).

        Read oldest first in pages of 1500 with a pause between them. Each
        page starts just after the last candle of the page before, so pages
        cannot overlap; a page that does not move forward is an error, not
        something to patch over. A refusal (HTTP 418 or 429) or any other
        failed request ends the download at once with DataSourceError: no
        retry here, and no partial history is returned.
        """
        if timeframe not in INTERVALS:
            raise ValueError(f"Binance source does not support timeframe {timeframe!r}")
        if start is not None and end is not None and end < start:
            raise ValueError("end is before start")
        records: list[dict[str, Any]] = []
        cursor = 0 if start is None else int(start) * 1000
        newer_listed = False  # the exchange listed a candle after the last one kept
        for page in range(HISTORY_MAX_PAGES):
            if page:
                self._sleep(self._history_pause)
            rows = self._klines(
                {
                    "symbol": self.symbol,
                    "interval": INTERVALS[timeframe],
                    "startTime": str(cursor),
                    "limit": str(MAX_LIMIT),
                }
            )
            if rows and rows[0]["time"] * 1000 < cursor:
                raise DataSourceError("Binance klines: a history page starts before the time asked for")
            if end is not None:
                kept = [row for row in rows if row["time"] <= end]
                newer_listed = len(kept) < len(rows)
                records += kept
            else:
                records += rows
            if len(rows) < MAX_LIMIT or newer_listed:
                break  # a short page: the exchange has nothing newer
            cursor = rows[-1]["time"] * 1000 + 1
        else:
            raise DataSourceError(f"Binance klines: history did not end within {HISTORY_MAX_PAGES} pages")
        return self._frame(records, timeframe, newest_closed=newer_listed)

    def fetch_range(self, timeframe: str, start: int, end: int) -> pd.DataFrame:
        """Candles opening in ``[start, end)``: one request for them and the candle after (to mark the last closed).

        Fifteen M1 candles cost a request weight of 1 (limit under 100).
        """
        if timeframe not in INTERVALS:
            raise ValueError(f"Binance source does not support timeframe {timeframe!r}")
        step = cd.timeframe_seconds(timeframe)
        count = -(-(int(end) - int(start)) // step)
        if not 1 <= count < MAX_LIMIT:
            raise ValueError("a range of 1 to 1499 candles")
        records = self._klines(
            {
                "symbol": self.symbol,
                "interval": INTERVALS[timeframe],
                "startTime": str(int(start) * 1000),
                "limit": str(count + 1),
            }
        )
        frame = self._frame(records, timeframe, newest_closed=False)
        return frame[(frame["time"] >= start) & (frame["time"] < end)].reset_index(drop=True)

    def fetch_quote(self) -> Quote:
        data = self._get_json(f"{self._base_url}/fapi/v1/ticker/bookTicker", {"symbol": self.symbol})
        if not isinstance(data, dict) or "bidPrice" not in data or "askPrice" not in data:
            raise DataSourceError(f"Binance bookTicker: unexpected response {str(data)[:200]}")
        bid = to_float(data["bidPrice"], "bid")
        ask = to_float(data["askPrice"], "ask")
        if not 0 < bid <= ask:
            raise DataSourceError(f"Binance bookTicker: bad bid/ask {bid}/{ask}")
        stamp = data.get("time")
        quote_time = to_int(stamp, "time") / 1000 if stamp is not None else self._clock()
        return Quote(
            source=self.name,
            symbol=self.symbol,
            time=quote_time,
            price=(bid + ask) / 2,
            bid=bid,
            ask=ask,
            timed_by_source=stamp is not None,
        )
