"""The page's chart over market hours (backend/app/marketchart.py): what it shows, when it stands still, what it asks for.

``Exchange`` is a source that trades around the clock: every candle length is built from the same M1 candles, and its
clock moves only when a test moves it. The expected candles come from ``by_minutes`` (test_markethours.py): the
minutes that open in market hours, put together slowly. The web tests at the end run on the site of test_web.py.
"""

from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest

from backend.app import main
from backend.app import marketchart as mc
from backend.app.candle_store import CandleStore
from backend.app.chart import ChartCandles, ChartUnavailable
from backend.app.core import candles as cd
from backend.app.core import markethours as mh
from backend.app.core import sessions as ss
from backend.app.datasource.base import DataSource, DataSourceError, Quote, StreamCandle
from backend.tests.test_candlestream import FAST, Script, chart_stream_endpoint, event, member_request
from backend.tests.test_live import FakeClock, FakeSource, opens_at
from backend.tests.test_markethours import OWN, by_minutes, minutes, ts
from backend.tests.test_web import SATURDAY, TICK_KEYS, site, stream_endpoint  # noqa: F401  (site: the fixture)
from backend.tests.test_web import event as tick_event
from backend.tests.waits import PATIENCE, wait_for

MENU = tuple(cd.CHART_TIMEFRAMES)
SHORT = ("M1", "M2", "M3", "M5", "M10")  # read from candles shorter than M15


class Exchange(DataSource):
    """A source with every candle length, all of them made of one M1 frame, up to the clock's present."""

    name = "fake"
    symbol = "XAUTEST"
    chart_timeframes = OWN

    def __init__(self, m1: pd.DataFrame, clock: FakeClock) -> None:
        self.clock = clock
        self._m1 = {name: m1[name].to_numpy() for name in m1.columns}
        self._made: dict[str, dict[str, np.ndarray]] = {}
        self.calls: list[tuple[Any, ...]] = []  # every request: ("candles", tf, limit) or ("range", tf, start, end)
        self.down: Exception | None = None  # raised by every request
        self.no_range: Exception | None = None  # raised by fetch_range only

    def _whole(self, timeframe: str) -> dict[str, np.ndarray]:
        """Every candle of the length there will ever be, by its first minute."""
        made = self._made.get(timeframe)
        if made is None:
            bucket = cd.opens(pd.Series(self._m1["time"]), timeframe).to_numpy()
            first = np.flatnonzero(np.concatenate([[True], bucket[1:] != bucket[:-1]]))
            made = self._made[timeframe] = {
                "time": bucket[first], "first": first, "open": self._m1["open"][first],
                "high": np.maximum.reduceat(self._m1["high"], first), "low": np.minimum.reduceat(self._m1["low"], first),
                "close": self._m1["close"][np.append(first[1:], len(bucket)) - 1],
                "volume": np.add.reduceat(self._m1["volume"], first),
            }  # fmt: skip
        return made

    def listed(self, timeframe: str, limit: int | None = None) -> pd.DataFrame:
        """What the source lists now; asking here is not counted as a request."""
        whole, now = self._whole(timeframe), self.clock()
        count = int(np.searchsorted(whole["time"], now, side="right"))
        frame = pd.DataFrame({name: whole[name][:count] for name in ("time", *cd.PRICE_COLUMNS, "volume")})
        if limit is not None:
            frame = frame.iloc[-limit:].reset_index(drop=True)
        frame["closed"] = True
        part = slice(int(whole["first"][count - 1]), int(np.searchsorted(self._m1["time"], now, side="right")))
        last = frame.index[-1]
        frame.loc[last, ["high", "low", "close", "volume"]] = [
            self._m1["high"][part].max(), self._m1["low"][part].min(), self._m1["close"][part][-1],
            self._m1["volume"][part].sum(),
        ]  # fmt: skip
        frame.loc[last, "closed"] = False  # closed only when a newer one is listed
        return cd.validate(frame, timeframe)

    def fetch_candles(self, timeframe: str, limit: int = 500) -> pd.DataFrame:
        self.calls.append(("candles", timeframe, limit))
        if self.down is not None:
            raise self.down
        return self.listed(timeframe, limit)

    def fetch_range(self, timeframe: str, start: int, end: int) -> pd.DataFrame:
        self.calls.append(("range", timeframe, start, end))
        if self.down is not None or self.no_range is not None:
            raise self.down or self.no_range
        assert 1 <= (end - start) / cd.timeframe_seconds(timeframe) < 1500
        frame = self.listed(timeframe)
        return frame[(frame["time"] >= start) & (frame["time"] < end)].reset_index(drop=True)

    def fetch_quote(self) -> Quote:
        raise AssertionError("the chart never asks for a quote")


class Page:
    """A MarketChart over an Exchange and a feed that is polled whenever time passes."""

    def __init__(self, start: str, now: str, *, end: str | None = None, parts: Any = "whole", history: int = 1500) -> None:
        self.m1 = minutes(start, end or "2027-01-05 00:00")
        self.clock, self.timer = FakeClock(ts(now)), FakeClock(1000.0)
        self.source = Exchange(self.m1, self.clock)
        self.reads: list[tuple[int, int]] = []  # what was read from the local store
        self.feed = SimpleNamespace(timeframe="M15", frame=lambda: self.quarters)
        self.poll()
        self.raw = ChartCandles(self.source, self.feed, timer=self.timer, clock=self.clock, history=history)
        self.chart = mc.MarketChart(
            self.raw, self.source, self.clock, parts=self.stored if parts == "whole" else parts
        )

    def stored(self, start: int, stop: int) -> pd.DataFrame | None:
        """The local store: every closed M15 candle there has been."""
        self.reads.append((start, stop))
        frame = self.source.listed("M15")
        return frame[(frame["time"] >= start) & (frame["time"] < stop) & frame["closed"]].drop(columns="closed")

    def poll(self) -> None:
        self.quarters = self.source.listed("M15", 1500)

    def to(self, moment: str | float, *, poll: bool = True) -> None:
        """Time passes, and the feed polls at its end (``poll`` False: the page looks before the feed does)."""
        ahead = (ts(moment) if isinstance(moment, str) else moment) - self.clock.now
        assert ahead >= 0
        self.clock.now += ahead
        self.timer.now += ahead
        if poll:
            self.poll()

    def asked(self) -> list[tuple[Any, ...]]:
        """The requests since the last look."""
        calls, self.source.calls = self.source.calls, []
        return calls

    def expected(self, timeframe: str, since: int | None = None) -> list[dict[str, Any]]:
        """The bars by the minutes, from the candle that opens at ``since`` on."""
        before = 0 if since is None else since - 6 * 86400  # one candle before it is enough for ``joined``
        if timeframe in ("W1", *cd.MONTH_TIMEFRAMES):
            before = 0
        frame = by_minutes(self.m1[self.m1["time"] >= before // 86400 * 86400], timeframe, self.clock.now)
        times, follows = frame["time"].tolist(), cd.following(frame["time"], timeframe).tolist()
        bars = [{**row, "closed": bool(row["closed"])} for row in frame.to_dict("records")]
        for at in range(1, len(bars)):
            if follows[at - 1] != times[at]:
                bars[at]["joined"] = True  # the exchange never misses a candle: what lies between is a closure
        return bars if since is None else [bar for bar in bars if bar["time"] >= since]


    def newest(self, timeframe: str) -> list[dict[str, Any]]:
        """The newest three of them: a live event's bars."""
        long = timeframe in ("W1", *cd.MONTH_TIMEFRAMES)
        return self.expected(timeframe, None if long else int(self.clock.now) - 9 * 86400)[-3:]


def lacking(page: Page, timeframe: str, lost: set[int]) -> None:
    """From now on the source has no candle of ``timeframe`` that opens at one of ``lost``, new or old."""
    whole = page.source.listed

    def listed(asked: str, limit: int | None = None) -> pd.DataFrame:
        frame = whole(asked)
        if asked == timeframe:
            frame = frame[~frame["time"].isin(lost)].reset_index(drop=True)
        return frame if limit is None else frame.iloc[-limit:].reset_index(drop=True)

    page.source.listed = listed  # type: ignore[method-assign]


def closed_time_in(bars: list[dict[str, Any]], timeframe: str) -> list[int]:
    """Bars without a second of market time in them."""
    ends = cd.following(pd.Series([bar["time"] for bar in bars]), timeframe)
    return [bar["time"] for bar, end in zip(bars, ends) if int(mh.open_seconds(bar["time"], int(end))) == 0]


# --- what is shown -----------------------------------------------------------------------------------------------------


STARTS = [
    ("2026-10-12 00:00", "2026-11-20 21:50:30"),  # a Friday before the close
    ("2026-10-12 00:00", "2026-11-20 22:10:30"),
    ("2026-10-12 00:00", "2026-11-21 12:00:30"),  # the server starts on a Saturday
    ("2026-10-12 00:00", "2026-11-22 22:59:30"),
    ("2026-10-12 00:00", "2026-11-22 23:20:30"),
    ("2026-10-12 00:00", "2026-11-24 22:30:30"),  # the daily break
    ("2026-10-12 00:00", "2026-11-26 19:40:30"),  # Thanksgiving's early close
    ("2026-11-16 00:00", "2026-12-24 18:50:30"),  # Christmas Eve's
    ("2026-11-16 00:00", "2026-12-27 23:10:30"),  # after the 76 hours of Christmas
    ("2026-06-15 00:00", "2026-07-15 21:30:30"),  # US summer time
]


@pytest.mark.parametrize("start, now", STARTS)
def test_every_interval_shows_the_candles_of_market_hours_and_nothing_else(start: str, now: str) -> None:
    page = Page(start, now)
    for timeframe in MENU:
        answer = page.chart.candles(timeframe, 1500)
        bars = answer["bars"]
        assert closed_time_in(bars, timeframe) == [], timeframe
        # The history the source gave begins somewhere: from its first candle on every bar must be there. Of the first
        # one the raw candles may hold the end only; its values are compared for the lengths that go back to the start.
        whole = timeframe not in SHORT
        expected = page.expected(timeframe, bars[0]["time"])
        assert bars[1:] == expected[1:], timeframe
        if whole and answer["history"] == "short":
            assert bars == page.expected(timeframe), timeframe
        assert (answer["gaps"], answer["mixed"], answer["rev"]) == (0, 0, 1), timeframe
        if timeframe in SHORT:
            wanted = 1000 if timeframe in ("M1", "M3", "M5") else 499  # built two to one from those
            assert wanted <= len(bars) <= 1500, (timeframe, len(bars))
        event_ = page.chart.live(timeframe)
        assert event_["bars"] == bars[-3:] and event_["rev"] == 1 and event_["gaps"] == 0 and event_["error"] is None
    assert not [call for call in page.asked() if call[0] == "range" and call[1] not in ("M1", "M3", "M5")]


def test_the_answer_has_todays_shape_plus_two_keys() -> None:
    page = Page("2026-11-09 00:00", "2026-11-23 10:00:30")
    answer = page.chart.candles("H1", 40)
    assert {key: value for key, value in answer.items() if key != "bars"} == {
        "timeframe": "H1", "source": "fake", "symbol": "XAUTEST", "built_from": None, "history": "full",
        "partial_first": False, "gaps": 0, "rev": 1, "mixed": 0,
    }  # fmt: skip
    keys = {"time", "open", "high", "low", "close", "volume", "closed"}
    joined = [bar for bar in answer["bars"] if "joined" in bar]
    assert [bar["time"] for bar in joined] == [ts("2026-11-19 23:00"), ts("2026-11-22 23:00")]
    assert all(bar["joined"] is True and set(bar) == keys | {"joined"} for bar in joined)
    assert all(set(bar) == keys for bar in answer["bars"] if bar not in joined)
    json.dumps(answer, allow_nan=False)
    built = page.chart.candles("H3", 1500)
    assert (built["built_from"], built["history"]) == ("H1", "short")  # listed on 9 November
    with pytest.raises(ValueError):
        page.chart.candles("MN2", 10)
    with pytest.raises(ValueError):
        mc.MarketChart(SimpleNamespace(origin=lambda tf: None, timer=page.timer), page.source, page.clock).candles("M5", 1)


def test_missing_market_time_is_a_gap_and_a_closure_is_not() -> None:
    page = Page("2026-11-09 00:00", "2026-11-23 10:00:30")
    whole = page.source.listed

    def holed(timeframe: str, limit: int | None = None) -> pd.DataFrame:
        frame = whole(timeframe, limit)
        lost = [ts("2026-11-20 09:00"), ts("2026-11-21 09:00")] if timeframe == "H1" else []  # one of them on Saturday
        return frame[~frame["time"].isin(lost)].reset_index(drop=True)

    page.source.listed = holed  # type: ignore[method-assign]
    answer = page.chart.candles("H1", 1500)
    assert answer["gaps"] == 1 == page.chart.live("H1")["gaps"]
    assert "joined" not in next(bar for bar in answer["bars"] if bar["time"] == ts("2026-11-20 10:00"))
    three = page.chart.candles("H3", 1500)
    assert three["gaps"] == 1 and ts("2026-11-20 09:00") not in [bar["time"] for bar in three["bars"]]
    assert page.chart.candles("H1", 5)["gaps"] == 0  # among the bars sent
    # A longer interval that starts inside the history says so, also when it starts in market hours only.
    assert page.chart.candles("MN3", 10)["partial_first"] is True


# --- standing still --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "close, reopen, start",
    [
        ("2026-11-20 22:00", "2026-11-22 23:00", "2026-11-02 00:00"),  # a weekend
        ("2026-11-24 22:00", "2026-11-24 23:00", "2026-11-02 00:00"),  # the daily break
        ("2026-11-26 19:30", "2026-11-26 23:00", "2026-11-02 00:00"),  # Thanksgiving
        ("2026-12-24 18:45", "2026-12-27 23:00", "2026-12-01 00:00"),  # Christmas
        ("2026-07-15 21:00", "2026-07-15 22:00", "2026-07-01 00:00"),  # US summer time
    ],
)
def test_the_chart_stands_still_from_the_close_to_the_opening_and_goes_on_by_itself(close, reopen, start) -> None:
    page = Page(start, "2026-07-01 00:01" if start < "2026-08" else "2026-11-02 00:01" if start < "2026-12" else "2026-12-01 00:01")
    shut, opens = ts(close), ts(reopen)
    page.to(shut - 600)
    for timeframe in MENU:
        page.chart.candles(timeframe, 1500)
    for seconds in range(-590, 0, 118):
        page.to(shut + seconds)
        for timeframe in MENU:
            assert page.chart.live(timeframe)["mode"] == "poll"
    page.to(shut + 3)  # the last candles get their final values
    last = {timeframe: page.chart.live(timeframe) for timeframe in MENU}
    rows = {timeframe: page.chart.candles(timeframe, 1500) for timeframe in MENU}
    page.asked()
    for timeframe, event_ in last.items():
        assert (event_["mode"], event_["at"], event_["age"], event_["error"]) == ("closed", shut, 0.0, None), timeframe
        assert event_["bars"] == page.newest(timeframe), timeframe

    page.source.down = DataSourceError("connection reset")  # and nobody notices
    for moment in np.linspace(shut + 10, opens - 0.5, 12):
        page.to(float(moment))
        for timeframe in MENU:
            assert page.chart.live(timeframe) == last[timeframe], timeframe
    for timeframe in MENU:
        assert page.chart.candles(timeframe, 1500) == rows[timeframe], timeframe
    assert page.asked() == []

    page.source.down = None
    page.to(opens + 1)
    revs = {timeframe: rows[timeframe]["rev"] for timeframe in MENU}
    for timeframe in MENU:
        event_ = page.chart.live(timeframe)
        assert event_["mode"] == "poll" and event_["rev"] == revs[timeframe], timeframe  # no reload of the page
        assert event_["bars"] == page.newest(timeframe), timeframe
        newest = event_["bars"][-1]
        if newest["time"] > last[timeframe]["bars"][-1]["time"]:
            assert newest.get("joined") or newest["time"] == cd.following(
                pd.Series([last[timeframe]["bars"][-1]["time"]]), timeframe
            ).iloc[0]
        assert event_["gaps"] == 0
    requests = page.asked()
    assert not [call for call in requests if call[0] == "range"]  # the older candles were kept
    # At most a short tail that does not connect and then a whole load, per length the source has.
    assert all(len([call for call in requests if call[1] == timeframe]) <= 2 for timeframe in OWN)
    for step in (60, 300, 900, 1200):
        page.to(opens + step)
        for timeframe in MENU:
            assert page.chart.live(timeframe)["bars"] == page.newest(timeframe), (timeframe, step)
    for timeframe in MENU:
        answer = page.chart.candles(timeframe, 1500)
        assert answer["bars"][1:] == page.expected(timeframe, answer["bars"][0]["time"])[1:], timeframe
        assert answer["gaps"] == answer["mixed"] == 0, timeframe
        # Looked at every quarter of an hour at most, a shorter interval moved on by more than an event's three bars.
        assert timeframe in SHORT or answer["rev"] == revs[timeframe], timeframe
    # 1,440 at first (1,500 less the break), and the half hour of trading since: none was lost to the closure.
    assert len(page.chart.candles("M1", 1500)["bars"]) == 1470


def test_until_the_last_candle_is_final_the_source_is_asked_as_always() -> None:
    page = Page("2026-11-02 00:00", "2026-11-20 21:59:30")
    page.chart.live("M1")
    page.source.down = DataSourceError("connection reset")
    page.to("2026-11-20 22:00:10")
    page.asked()
    failed = page.chart.live("M1")  # the 21:59 candle never got its close: nothing is passed off as final
    assert failed["error"] == "unavailable" and failed["bars"] == [] and page.asked()
    page.source.down = None
    page.to("2026-11-20 22:00:20")
    assert page.chart.live("M1")["mode"] == "closed"
    page.to("2026-11-21 10:00")
    page.asked()
    assert page.chart.live("M1")["bars"][-1]["time"] == ts("2026-11-20 21:59") and page.asked() == []


def test_the_last_candle_as_the_source_lists_it_too_early_is_not_kept_for_the_closure() -> None:
    page = Page("2026-11-02 00:00", "2026-11-20 21:59:30")
    lengths = ("M1", "M5", "M15", "H1", "H4", "D1", "W1")
    for timeframe in lengths:
        page.chart.candles(timeframe, 1500)
    real, behind = page.source.listed, [True]

    def lagging(timeframe: str, limit: int | None = None) -> pd.DataFrame:
        now = page.clock.now
        page.clock.now = min(now, ts("2026-11-20 21:59:40")) if behind[0] else now  # the copy asked is 21 s behind
        try:
            return real(timeframe, limit)
        finally:
            page.clock.now = now

    page.source.listed = lagging  # type: ignore[method-assign]
    page.to("2026-11-20 22:00:01")
    for timeframe in lengths:
        assert page.chart.live(timeframe)["mode"] == "poll", timeframe
    behind[0] = False
    page.to("2026-11-20 22:00:05")
    for timeframe in lengths:
        event_ = page.chart.live(timeframe)
        assert event_["mode"] == "closed" and event_["bars"] == page.newest(timeframe), timeframe


def test_a_last_candle_closed_without_the_exchanges_word_is_confirmed_before_the_chart_stands_still() -> None:
    page = Page("2026-11-02 00:00", "2026-11-20 21:59:30")
    page.chart.candles("M1", 1500)
    last = ts("2026-11-20 21:59")
    page.to(last + 60.2)
    for start, close in ((last, 4001.0), (last + 60, 4007.0)):  # the stream goes on with the next one: no final values
        page.raw._on_candle("M1", StreamCandle(start, 4000.0, 4030.0, 3800.0, close, 9999.0, False, start + 0.1))
    early = page.chart.live("M1")
    assert early["mode"] == "poll" and early["bars"][-1]["time"] == last and early["bars"][-1]["closed"] is False
    page.to("2026-11-20 22:00:10")
    event_ = page.chart.live("M1")
    assert event_["mode"] == "closed" and event_["bars"] == page.newest("M1")


def test_a_price_read_during_the_break_never_becomes_the_close_after_it() -> None:
    page = Page("2026-11-02 00:00", "2026-11-24 22:59:59")
    page.raw.view("H4")  # read a second before the opening, and still the newest there is half a second after it
    page.to(ts("2026-11-24 23:00") + 0.5)
    newest = page.chart.live("H4")["bars"][-1]
    traded = page.m1[(page.m1["time"] >= ts("2026-11-24 20:00")) & (page.m1["time"] < ts("2026-11-24 22:00"))]
    assert (newest["high"], newest["low"], newest["close"]) == (
        traded["high"].max(), traded["low"].min(), traded["close"].iloc[-1]
    )  # fmt: skip


def test_a_server_started_on_a_saturday_asks_once_and_then_stands_still() -> None:
    page = Page("2026-11-02 00:00", "2026-11-21 12:00:30")
    first = page.chart.candles("M1", 1500)
    # 1,500 raw M1 candles reach back to Friday 11:01; the request goes on from there.
    assert page.asked() == [("candles", "M1", 1500), ("range", "M1", ts("2026-11-19 10:02"), ts("2026-11-20 11:01"))]
    assert len(first["bars"]) == 1500 and first["bars"][-1]["time"] == ts("2026-11-20 21:59")
    for moment in ("2026-11-21 12:00:40", "2026-11-21 23:00", "2026-11-22 22:59:59"):
        page.to(moment)
        assert page.chart.candles("M1", 1500) == first
        assert page.chart.live("M1")["mode"] == "closed" and page.chart.live("M2")["mode"] == "closed"
    assert page.asked() == []


NAPS = [  # the last look before the PC slept, and the first one after: the feed has not polled yet
    ("2026-12-18 20:40", "2026-12-19 01:00"),  # over a weekend's beginning; the feed's M15 candles end hours before it
    ("2026-12-18 21:50", "2026-12-19 01:00"),  # in the last quarter hour: its candle is there, but not finished
    ("2026-12-21 21:20", "2026-12-21 22:20"),  # the daily break
    ("2026-12-24 18:20", "2026-12-24 21:00"),  # Christmas Eve's close at 18:45: the last M30 is one quarter hour long
    ("2026-12-24 18:40", "2026-12-25 01:00"),
]


@pytest.mark.parametrize("timeframe", ["M15", "M30", "H1", "H4", "D1", "W1"])
@pytest.mark.parametrize("slept, woke", NAPS)
def test_a_pc_that_slept_over_the_close_shows_the_true_last_candle(slept: str, woke: str, timeframe: str) -> None:
    page = Page("2026-11-16 00:00", slept)
    page.chart.live(timeframe)
    page.to(woke, poll=False)
    page.chart.live(timeframe)  # the page's own look is the first to come: worked out from old M15 candles
    for _ in range(3):
        page.to(page.clock.now + 1)  # the feed has polled
        event_ = page.chart.live(timeframe)
    assert event_["mode"] == "closed" and event_["bars"] == page.newest(timeframe)
    assert page.chart.candles(timeframe, 1500)["mixed"] == 0
    page.asked()
    page.to(page.clock.now + 600)
    assert page.chart.live(timeframe)["bars"] == event_["bars"] and page.asked() == []  # and it stands still


@pytest.mark.parametrize("timeframe", ["M30", "H1", "H4", "D1"])
def test_a_server_started_in_a_closure_shows_the_true_last_candle_when_the_page_asks_first(timeframe: str) -> None:
    page = Page("2026-11-16 00:00", "2026-12-25 01:00")
    off = ts("2026-12-24 12:00")  # the server was off from here on: the store ends there
    whole = page.stored
    page.quarters = None  # the feed's first answer is not here yet
    page.chart = mc.MarketChart(page.raw, page.source, page.clock, parts=lambda start, stop: whole(start, min(stop, off)))
    page.chart.live(timeframe)
    for _ in range(3):
        page.to(page.clock.now + 1)
        event_ = page.chart.live(timeframe)
    assert event_["mode"] == "closed" and event_["bars"] == page.newest(timeframe)
    assert page.chart.candles(timeframe, 1500)["mixed"] == 0


@pytest.mark.parametrize("timeframe", ["M30", "H4", "D1"])
def test_a_server_started_in_a_closure_without_a_store_has_the_feeds_candles(timeframe: str) -> None:
    page = Page("2026-11-16 00:00", "2026-12-25 01:00", parts=lambda start, stop: None)
    page.quarters = None
    page.chart.live(timeframe)
    page.to(page.clock.now + 1)
    event_ = page.chart.live(timeframe)
    assert event_["mode"] == "closed" and event_["bars"] == page.newest(timeframe)
    # Candles older than the feed's stay mixed: that is looked at again all closure long, from memory.
    page.asked()
    for _ in range(20):
        page.to(page.clock.now + 60)
        assert page.chart.live(timeframe) == {**event_, "at": page.chart.live(timeframe)["at"]}
    assert page.asked() == []


@pytest.mark.parametrize("lost", ["2026-12-18 21:45", "2026-12-18 21:30", "2026-12-18 20:30"])
def test_an_m15_candle_listed_late_mends_the_last_candle_during_the_closure(lost: str) -> None:
    page = Page("2026-11-16 00:00", "2026-12-18 21:59:50")
    whole = page.source.listed
    lacking(page, "M15", {ts(lost)})
    for moment in ("2026-12-18 21:59:55", "2026-12-18 22:00:05", "2026-12-18 22:15:05"):
        page.to(moment)
        page.chart.live("H4")
    page.source.listed = whole  # type: ignore[method-assign]  # the source has it now
    page.asked()
    page.to("2026-12-18 22:20:05")
    event_ = page.chart.live("H4")
    assert event_["mode"] == "closed" and event_["bars"] == page.newest("H4") and page.asked() == []


@pytest.mark.parametrize("before, close, reopens", [
    ("2026-10-30 20:58", "2026-10-30 21:00", "2026-11-01 22:59"),
    ("2026-12-31 21:58", "2026-12-31 22:00", "2027-01-03 22:59"),
])  # fmt: skip
def test_a_month_that_ends_with_a_close_has_its_last_trades(before: str, close: str, reopens: str) -> None:
    # The source's newest month was read 1.4 s before the close, and traded after that; the feed polled after the close.
    page = Page("2026-06-15 00:00", before)
    page.chart.live("MN1")
    page.to(ts(close) - 1.4)
    read = page.chart.live("MN1")["bars"][-1]["close"]
    newest = page.m1["time"] == ts(close) - 60
    page.m1.loc[newest, "close"] = page.m1.loc[newest, "high"]
    assert page.m1.loc[newest, "close"].iloc[0] != read
    page.source = Exchange(page.m1, page.clock)
    page.raw._source = page.chart._source = page.source  # type: ignore[attr-defined]
    for moment in (ts(close) + 0.1, ts(close) + 3, ts(close) + 6, ts(reopens)):
        page.to(moment)
        event_ = page.chart.live("MN1")
    assert event_["mode"] == "closed" and event_["bars"] == page.newest("MN1")


def test_no_live_candle_stream_is_kept_while_the_chart_stands_still() -> None:
    page = Page("2026-11-02 00:00", "2026-11-20 21:59:30")
    watched: list[str] = []
    page.raw.watch = watched.append  # type: ignore[method-assign]
    for moment, expected in (("2026-11-20 21:59:30", 1), ("2026-11-20 22:00:03", 1), ("2026-11-21 08:00", 0),
                             ("2026-11-22 23:00:01", 1)):  # fmt: skip
        page.to(moment)
        watched.clear()
        page.chart.watch("M5")
        assert len(watched) == expected, moment
        page.chart.live("M5")


def test_a_live_candle_stream_runs_into_the_closure_stops_and_starts_again() -> None:
    page = Page("2026-11-02 00:00", "2026-11-20 21:59:30")
    page.source.stream_timeframes = ("M1",)  # type: ignore[misc]
    scripts: list[Script] = []
    page.source.open_candle_stream = lambda timeframe: scripts.pop(0)  # type: ignore[method-assign]
    page.raw = ChartCandles(page.source, page.feed, timer=page.timer, clock=page.clock, stream=True,
                            stream_options={**FAST, "idle_seconds": 60.0})  # fmt: skip
    page.chart = mc.MarketChart(page.raw, page.source, page.clock, parts=page.stored)
    last, end = ts("2026-11-20 21:59"), ts("2026-11-20 22:00")
    final = float(page.m1.loc[page.m1["time"] == last, "close"].iloc[0])

    def said(start: int, close: float, closed: bool) -> StreamCandle:
        return StreamCandle(start, 4000.0, 4030.0, 3800.0, close, 9999.0, closed, float(start))

    try:
        page.chart.candles("M1", 1500)
        rest = threading.Event()
        # The exchange closes the last minute of the week and goes on trading with the next one.
        scripts.append(Script(said(last, 4001.0, False), rest.wait, said(last, final, True), said(end, 4007.0, False)))
        page.chart.watch("M1")
        wait_for(lambda: page.chart.live("M1")["mode"] == "stream" and page.chart.live("M1")["bars"][-1]["close"] == 4001.0)
        page.to("2026-11-20 22:00:02")
        rest.set()
        event_ = wait_for(lambda: (e := page.chart.live("M1"))["mode"] == "closed" and e)
        assert event_["bars"][-1]["time"] == last and event_["bars"][-1]["closed"] is True and event_["at"] == end
        assert event_["bars"][-1]["close"] == final
        page.asked()
        for seconds in (30, 60, 90):
            page.to(end + seconds)
            page.chart.watch("M1")  # the page is still open
            assert page.chart.live("M1") == event_
        wait_for(lambda: page.raw.stream_threads() == [])  # nobody has asked for it for a minute
        assert page.asked() == []
        page.to("2026-11-22 23:00:02")
        more = threading.Event()
        scripts.append(Script(more.wait, said(ts("2026-11-22 23:00"), 4020.0, False)))
        page.chart.watch("M1")  # and now it is watched again
        wait_for(lambda: page.chart.live("M1")["bars"][-1]["time"] == ts("2026-11-22 23:00"))
        more.set()
        back = wait_for(lambda: (e := page.chart.live("M1"))["mode"] == "stream" and e["bars"][-1]["close"] == 4020.0 and e)
        assert back["bars"][-1]["joined"] is True and back["bars"][-2]["time"] == last and back["gaps"] == 0
    finally:
        page.raw.close()
    assert page.raw.stream_threads() == []


# --- the counter -------------------------------------------------------------------------------------------------------------


def test_the_counter_moves_for_market_candles_only() -> None:
    page = Page("2026-11-02 00:00", "2026-11-24 23:30:30")
    whole = page.source.listed
    changed: set[int] = set()

    def corrected(timeframe: str, limit: int | None = None) -> pd.DataFrame:
        frame = whole(timeframe, limit)
        frame.loc[frame["time"].isin(changed), "close"] += 0.01
        frame.loc[frame["time"].isin(changed), "high"] += 0.01
        return frame

    page.source.listed = corrected  # type: ignore[method-assign]
    assert page.chart.candles("M15", 1500)["rev"] == 1
    changed.add(ts("2026-11-24 22:30"))  # the source corrects a candle of the break
    page.to("2026-11-24 23:31:30")
    assert page.raw.candles("M15", 10)["rev"] == 2 and page.chart.candles("M15", 1500)["rev"] == 1
    changed.add(ts("2026-11-24 20:30"))  # and one of market hours
    page.to("2026-11-24 23:32:30")
    assert page.chart.candles("M15", 1500)["rev"] == 2 == page.chart.live("M15")["rev"] == page.chart.live("M45")["rev"]


# --- older candles of the short intervals ----------------------------------------------------------------------------------------


def test_a_refused_request_for_older_candles_is_waited_out_and_costs_nothing() -> None:
    page = Page("2026-11-02 00:00", "2026-11-23 04:00:30")  # five hours after the opening
    page.source.no_range = DataSourceError("HTTP 429", status=429, retry_after=300.0)
    answer = page.chart.candles("M1", 1500)
    assert len(answer["bars"]) == 301 and answer["rev"] == 1  # what the raw candles hold
    assert [call[0] for call in page.asked()] == ["candles", "range"]
    page.to("2026-11-23 04:05:20")
    assert page.chart.live("M1")["bars"] and not [call for call in page.asked() if call[0] == "range"]
    rev = page.chart.live("M1")["rev"]
    page.source.no_range = None
    page.to("2026-11-23 04:05:31")
    more = page.chart.candles("M1", 1500)
    # One request; the closed weekend before the first candle is skipped, the break inside the stretch is dropped.
    assert [call for call in page.asked() if call[0] == "range"] == [
        ("range", "M1", ts("2026-11-20 22:00") - 1499 * 60, ts("2026-11-20 22:00"))
    ]
    assert len(more["bars"]) == 306 + 1439 - 245 and more["rev"] == rev + 1 and more["gaps"] == 0  # 1500: the depth
    assert more["bars"][1:] == page.expected("M1", more["bars"][0]["time"])[1:]


def test_a_failure_waits_a_minute_and_an_unsupported_source_is_never_asked_again() -> None:
    page = Page("2026-11-02 00:00", "2026-11-23 04:00:30")
    page.source.no_range = DataSourceError("timed out", retry_after=5000.0)  # no refusal: its wait is not taken
    assert len(page.chart.candles("M5", 1500)["bars"]) > 0
    page.asked()
    page.to("2026-11-23 04:01:29")
    page.chart.candles("M5", 1500)
    assert not [call for call in page.asked() if call[0] == "range"]
    page.source.no_range = NotImplementedError("no older candles in pages")
    page.to("2026-11-23 04:01:31")
    page.chart.candles("M5", 1500)
    assert len([call for call in page.asked() if call[0] == "range"]) == 1
    page.to("2026-11-23 09:00")
    page.chart.candles("M5", 1500)
    assert not [call for call in page.asked() if call[0] == "range"]


def test_a_long_wait_named_by_the_source_is_an_hour_at_most() -> None:
    page = Page("2026-11-02 00:00", "2026-11-23 04:00:30")
    page.source.no_range = DataSourceError("HTTP 418", status=418, retry_after=86400.0)
    page.chart.candles("M1", 1500)
    page.source.no_range = None
    page.to("2026-11-23 05:00:29")
    page.chart.candles("M1", 1500)
    assert len([call for call in page.asked() if call[0] == "range"]) == 1
    page.to("2026-11-23 05:00:31")
    assert len(page.chart.candles("M1", 1500)["bars"]) == 1500


def test_without_a_single_market_candle_the_chart_is_unavailable_not_empty() -> None:
    page = Page("2026-11-02 00:00", "2026-11-22 12:00:30")  # Sunday noon: the raw M1 candles are all of the weekend
    page.source.no_range = DataSourceError("timed out")
    with pytest.raises(ChartUnavailable) as failure:
        page.chart.candles("M1", 1500)
    assert failure.value.retry_after == 60.0
    empty = page.chart.live("M1")
    assert set(empty) == {"timeframe", "bars", "mode", "at", "age", "rev", "gaps", "error", "retry_after"}
    assert (empty["bars"], empty["error"], empty["retry_after"], empty["mode"], empty["rev"]) == ([], "unavailable", 60.0, "poll", 0)
    page.asked()
    page.to("2026-11-22 12:00:50")
    with pytest.raises(ChartUnavailable):
        page.chart.candles("M2", 1500)
    assert page.asked() == []  # nothing new can come before the opening: only the wait counts
    page.source.no_range = None
    page.to("2026-11-22 12:01:31")
    answer = page.chart.candles("M1", 1500)
    assert len(answer["bars"]) == 1439 and [call[0] for call in page.asked()] == ["range"]
    assert page.chart.live("M1")["mode"] == "closed"


def test_a_source_that_cannot_read_older_candles_shows_the_first_one_after_the_opening() -> None:
    page = Page("2026-11-02 00:00", "2026-11-22 22:59:30")
    page.source.no_range = NotImplementedError("no")
    with pytest.raises(ChartUnavailable) as failure:
        page.chart.candles("M1", 1500)
    assert failure.value.retry_after == 30.0  # when the market opens
    page.to("2026-11-22 23:00:02")
    answer = page.chart.candles("M1", 1500)
    assert [bar["time"] for bar in answer["bars"]] == [ts("2026-11-22 23:00")] and answer["rev"] == 1


def test_kept_candles_that_no_longer_connect_are_thrown_away_and_asked_for_again() -> None:
    page = Page("2026-11-02 00:00", "2026-11-17 12:00:30")
    page.chart.candles("M1", 1500)
    page.asked()
    page.to("2026-11-23 03:00:30")  # nobody looked for days, over a weekend
    answer = page.chart.candles("M1", 1500)
    assert [call[0] for call in page.asked()] == ["candles", "candles", "range"]
    assert answer["gaps"] == 0 and answer["rev"] == 2
    assert answer["bars"][1:] == page.expected("M1", answer["bars"][0]["time"])[1:]


def test_a_page_last_looked_at_as_the_market_closed_has_no_hole_on_tuesday() -> None:
    page = Page("2026-11-02 00:00", "2026-11-20 21:59:30")
    page.chart.candles("M1", 1500)
    page.to("2026-11-20 22:00:05")
    assert page.chart.live("M1")["mode"] == "closed"
    page.asked()
    page.to("2026-11-24 15:00:30")  # Monday's trading was never looked at
    answer = page.chart.candles("M1", 1500)
    assert answer["gaps"] == 0 and answer["bars"][1:] == page.expected("M1", answer["bars"][0]["time"])[1:]
    assert [call[0] for call in page.asked()] == ["candles", "candles"]  # enough without older ones


def test_the_kept_candles_stay_at_the_depth_however_long_the_server_runs() -> None:
    page = Page("2026-11-02 00:00", "2026-11-17 12:00:30")
    for _ in range(30):
        page.to(page.clock.now + 3600)
        page.chart.live("M1")
        assert len(page.chart._kept["M1"].frame) <= 1500


@pytest.mark.parametrize(
    "lost, start, step, steps, asked",
    [
        # The last minute before the weekend: the raw candles after the opening begin inside the closure.
        (range(ts("2026-11-20 21:59"), ts("2026-11-20 22:00"), 60), "2026-11-22 23:30:30", 2, 60, 1),
        # Twenty minutes of a Tuesday: the front of the raw candles passes them at 13:19 the day after.
        (range(ts("2026-11-17 12:00"), ts("2026-11-17 12:20"), 60), "2026-11-18 13:10:30", 10, 90, 0),
    ],
)
def test_a_hole_of_the_sources_own_is_a_gap_and_is_not_asked_for_over_and_over(lost, start, step, steps, asked) -> None:
    page = Page("2026-11-02 00:00", start)
    lacking(page, "M1", set(lost))
    first = page.chart.candles("M1", 1500)
    for _ in range(steps):
        page.to(page.clock.now + step)
        assert page.chart.live("M1")["rev"] == first["rev"]  # the page is not told to load its history again
    assert len([call for call in page.asked() if call[0] == "range"]) == asked
    answer = page.chart.candles("M1", 1500)
    times = [bar["time"] for bar in answer["bars"]]
    assert answer["gaps"] == 1 and times == [
        bar["time"] for bar in page.expected("M1", times[0]) if bar["time"] not in lost
    ]


def test_a_missing_last_minute_never_empties_the_chart_at_the_opening() -> None:
    page = Page("2026-11-02 00:00", "2026-11-20 21:58:30")
    lacking(page, "M1", {ts("2026-11-20 21:59")})
    before = page.chart.candles("M1", 1500)
    for moment in ("2026-11-20 22:00:05", "2026-11-20 22:01:30", "2026-11-22 22:59:00"):
        page.to(moment)
        page.chart.live("M1")
    page.source.no_range = DataSourceError("down")  # nobody could give them back
    page.asked()
    page.to("2026-11-22 23:00:02")
    answer = page.chart.candles("M1", 1500)
    assert answer["rev"] == before["rev"] and len(answer["bars"]) >= len(before["bars"])
    assert not [call for call in page.asked() if call[0] == "range"]


def test_an_unfinished_minute_does_not_stay_on_the_chart_after_a_sleep() -> None:
    page = Page("2026-11-02 00:00", "2026-11-20 21:59:30")  # the PC sleeps in the week's last minute
    page.chart.candles("M1", 1500)
    page.to("2026-11-22 23:30:30")
    bars = page.chart.candles("M1", 1500)["bars"]
    assert ts("2026-11-20 21:59") in [bar["time"] for bar in bars]
    assert bars == page.expected("M1", bars[0]["time"])


def test_one_empty_answer_is_not_the_beginning_of_the_history() -> None:
    page = Page("2026-11-02 00:00", "2026-11-22 12:00:30")  # Sunday noon: the raw M1 candles are all of the weekend
    real = page.source.fetch_range
    page.source.fetch_range = lambda *asked: real(*asked).iloc[:0]  # type: ignore[method-assign]
    with pytest.raises(ChartUnavailable) as failure:
        page.chart.candles("M1", 1500)
    assert failure.value.retry_after == 60.0
    page.source.fetch_range = real  # type: ignore[method-assign]
    page.to("2026-11-22 12:01:31")
    assert len(page.chart.candles("M1", 1500)["bars"]) == 1439


def test_a_young_instrument_is_not_asked_for_candles_before_its_first() -> None:
    page = Page("2026-11-20 12:00", "2026-11-22 23:30:30")
    answer = page.chart.candles("M5", 1500)  # the raw answer was shorter than asked for: nothing older exists
    assert [call[0] for call in page.asked()] == ["candles"] and answer["history"] == "short"
    assert answer["bars"] == page.expected("M5")
    page = Page("2026-11-20 20:00", "2026-11-22 23:30:30")
    answer = page.chart.candles("M1", 1500)  # here the raw candles do not reach the first one
    assert [call[0] for call in page.asked()] == ["candles", "range"] and answer["bars"] == page.expected("M1")
    page.to("2026-11-22 23:31:30")
    page.chart.candles("M1", 1500)  # still fewer than wished: asked once more, and the answer is empty
    page.to("2026-11-22 23:33:30")
    page.chart.candles("M1", 1500)  # and so is the next one: believed
    assert len([call for call in page.asked() if call[0] == "range"]) == 2
    page.to("2026-11-22 23:45:30")
    page.chart.candles("M1", 1500)
    assert not [call for call in page.asked() if call[0] == "range"]


# --- the parts of long candles ----------------------------------------------------------------------------------------------------


def test_a_store_with_a_missing_stretch_leaves_those_candles_mixed_until_it_is_there() -> None:
    page = Page("2026-09-01 00:00", "2026-11-24 12:00:30")
    lost = [(ts("2026-10-06 03:00"), ts("2026-10-07 15:00"))]
    whole = page.stored

    def stored(start: int, stop: int) -> pd.DataFrame:
        frame = whole(start, stop)
        for a, b in lost:
            frame = frame[(frame["time"] < a) | (frame["time"] >= b)]
        return frame

    page.chart = mc.MarketChart(page.raw, page.source, page.clock, parts=stored)
    answer = page.chart.candles("D1", 1500)
    raw = {row["time"]: row for row in page.source.listed("D1").to_dict("records")}
    held = [ts("2026-10-06 00:00"), ts("2026-10-07 00:00")]
    expected = [raw[bar["time"]] if bar["time"] in held else bar for bar in page.expected("D1")]
    assert answer["mixed"] == 2 and answer["bars"] == expected and answer["rev"] == 1
    assert page.chart.candles("D1", 20)["mixed"] == 0  # of the bars sent
    assert page.chart.candles("W1", 100)["mixed"] == 1
    reads = len(page.reads)
    page.to("2026-11-24 12:00:55")
    page.chart.candles("D1", 1500)
    assert len(page.reads) == reads  # not again within the minute
    lost.clear()
    page.to("2026-11-24 12:01:31")
    healed = page.chart.candles("D1", 1500)
    assert healed["mixed"] == 0 and healed["bars"] == page.expected("D1") and healed["rev"] == 2
    assert page.reads[-1] == (ts("2026-10-06 00:00"), ts("2026-10-08 00:00"))  # only what was missing
    reads = len(page.reads)
    page.to("2026-11-24 14:00:31")
    page.chart.candles("D1", 1500)
    assert len(page.reads) == reads and not [call for call in page.asked() if call[0] == "range"]


def test_the_parts_of_other_lengths_are_read_at_once_and_kept_as_the_feed_moves_on() -> None:
    page = Page("2026-09-01 00:00", "2026-11-24 12:00:30")
    assert page.chart.candles("H4", 1500)["mixed"] == 0
    assert page.chart.candles("MN1", 1500)["mixed"] == 0 and page.chart.candles("D1", 1500)["mixed"] == 0
    # H4 went back to its first candle with closed hours in it, the month to the first of all; the days find it all there.
    assert [start for start, _ in page.reads] == [ts("2026-09-01 20:00"), ts("2026-09-01 00:00")]
    page.to("2026-12-15 12:00:30")  # three weeks on: more than the feed's own 1,500 M15 candles
    assert page.chart.candles("D1", 1500)["bars"] == page.expected("D1")
    assert len(page.reads) == 3


def test_a_chart_that_stands_still_takes_in_the_m15_candles_another_interval_brought() -> None:
    page = Page("2026-09-01 00:00", "2026-11-21 12:00:30")
    whole, since = page.stored, [ts("2026-10-15 00:00")]

    def stored(start: int, stop: int) -> pd.DataFrame:
        frame = whole(start, stop)
        return frame[frame["time"] >= since[0]]

    page.chart = mc.MarketChart(page.raw, page.source, page.clock, parts=stored)
    first = page.chart.candles("H4", 1500)
    assert first["mixed"] > 0 and page.chart.live("H4")["mode"] == "closed"
    since[0] = 0  # the store is filled
    page.asked()
    page.to("2026-11-21 12:00:35")
    assert page.chart.candles("D1", 1500)["mixed"] == 0  # reads the store from its own first candle on
    page.asked()
    healed = page.chart.candles("H4", 1500)
    assert healed["mixed"] == 0 and healed["bars"] == page.expected("H4") and healed["rev"] == first["rev"] + 1
    assert page.chart.live("H4")["mode"] == "closed" and page.asked() == []


def test_two_long_intervals_asked_for_at_the_same_moment_both_get_the_stores_candles() -> None:
    page = Page("2026-09-01 00:00", "2026-11-21 12:00:30")
    parts, fill = page.chart._parts, page.chart._parts.fill

    def beaten(wanted: tuple[int, int] | None) -> bool:
        parts.fill = fill  # type: ignore[method-assign]
        assert page.chart.candles("D1", 1500)["mixed"] == 0  # another thread's look reads the store first
        return fill(wanted)

    parts.fill = beaten  # type: ignore[method-assign]
    answer = page.chart.candles("H4", 1500)
    assert answer["mixed"] == 0 and answer["bars"] == page.expected("H4")


@pytest.mark.parametrize("parts", [None, lambda start, stop: None, lambda start, stop: 1 / 0])
def test_a_store_that_gives_nothing_costs_nothing_but_the_mixed_mark(parts: Any) -> None:
    page = Page("2026-09-01 00:00", "2026-11-24 12:00:30", parts=parts)
    answer = page.chart.candles("D1", 1500)
    first = int(page.quarters["time"].iloc[0])  # the feed's M15 candles reach back to here
    whole = [bar["time"] for bar in answer["bars"] if not int(mh.open_seconds(bar["time"], first))]
    assert answer["mixed"] == len(answer["bars"]) - len(whole) and len(whole) > 12
    assert answer["bars"][-len(whole) :] == page.expected("D1")[-len(whole) :]
    quarters = page.chart.candles("MN3", 10)  # built from the months, all three of them mixed
    assert quarters["mixed"] == len(quarters["bars"]) == 2
    # A mixed candle that forms while the market closes stands still all the same.
    page.to("2026-11-27 19:45:05")
    month = page.chart.live("MN1")
    assert month["mode"] == "closed" and page.chart.candles("MN1", 5)["mixed"] >= 1
    page.to("2026-11-28 19:45:05")
    assert page.chart.live("MN1") == month


def test_the_candle_store_is_read_through_its_public_methods_and_never_made(tmp_path) -> None:
    store = CandleStore(tmp_path / "candles.db", ("fake", "XAUTEST"))
    read = mc.store_reader(store)
    assert read(0, 10**10) is None and not (tmp_path / "candles.db").exists()
    page = Page("2026-10-01 00:00", "2026-11-24 12:00:30", parts=read)
    assert page.chart.candles("D1", 1500)["mixed"] > 0
    m15 = page.source.listed("M15")
    now = int(page.clock.now)
    early = m15[m15["time"] < ts("2026-10-10 00:00")]
    late = m15[m15["time"] >= ts("2026-10-20 00:00")]
    store.add_history(early, (ts("2026-10-01 00:00"), ts("2026-10-10 00:00")), now)
    store.add_live(late, now)
    a, b = ts("2026-10-09 23:00"), ts("2026-10-20 00:30")
    assert read(a, b)["time"].tolist() == [a + 900 * i for i in range(4)] + [b - 1800, b - 900]
    assert read(ts("2026-10-12 00:00"), ts("2026-10-13 00:00")) is None
    page.to("2026-11-24 12:02")
    assert page.chart.candles("D1", 1500)["mixed"] == 8  # 10 to 19 October without the Saturdays
    store.add_history(m15, (ts("2026-10-10 00:00"), ts("2026-10-20 00:00")), now)
    page.to("2026-11-24 12:04")
    answer = page.chart.candles("D1", 1500)
    assert answer["mixed"] == 0 and answer["bars"] == page.expected("D1")
    store.close()


# --- the 24/7 candles stay ---------------------------------------------------------------------------------------------------------


def test_the_charts_own_candles_are_what_they_were() -> None:
    page = Page("2026-11-02 00:00", "2026-11-21 12:00:30")
    page.chart.candles("H1", 1500), page.chart.candles("D1", 1500), page.chart.live("M15")
    for timeframe in ("M15", "H1", "D1", "H3"):
        raw = page.raw.candles(timeframe, 1500)
        source = page.source.listed(timeframe, 1500)
        assert [bar["time"] for bar in raw["bars"]] == source["time"].tolist() and "mixed" not in raw
        assert page.raw.live(timeframe)["bars"] == raw["bars"][-3:]
    assert page.raw.live("M15")["mode"] == "poll"


# --- the tick ------------------------------------------------------------------------------------------------------------------------


def a_tick(now: float, **bars: list[int]) -> dict[str, Any]:
    return {"v": 3, "now": now, "price": 4001.5, "market_closed": ss.calendar_closed(now),
            "bars": {tf: [{"time": t, "close": 1.0} for t in times] for tf, times in bars.items()}}  # fmt: skip


def test_the_tick_names_the_next_closure_while_the_market_is_open() -> None:
    now = ts("2026-11-24 23:00:10") + 0.25
    tick = a_tick(now, M15=[ts("2026-11-24 22:45"), ts("2026-11-24 23:00")], H1=[ts("2026-11-24 22:00"), ts("2026-11-24 23:00")])
    before = json.dumps(tick)
    sent = mc.market_tick(tick, lambda: pytest.fail("the candles are read only for a price from before the opening"), "M15")
    assert sent["market"] == {
        "open": True, "closes_at": ts("2026-11-25 22:00"), "reopens_at": ts("2026-11-25 23:00"), "kind": "break",
        "previous": {"closes_at": ts("2026-11-24 22:00"), "reopens_at": ts("2026-11-24 23:00")},  # over for ten seconds
        "last_price": None, "last_time": None,
    }  # fmt: skip
    assert {tf: [row["time"] for row in rows] for tf, rows in sent["bars"].items()} == {
        "M15": [ts("2026-11-24 23:00")], "H1": [ts("2026-11-24 23:00")],
    }  # fmt: skip
    assert {key: value for key, value in sent.items() if key not in ("market", "bars")} == {
        key: value for key, value in tick.items() if key != "bars"
    }
    assert json.dumps(tick) == before  # every page gets the same tick object: it is never changed


@pytest.mark.parametrize(
    "now, closes, reopens, kind, before",
    [
        ("2026-11-20 22:00", "2026-11-20 22:00", "2026-11-22 23:00", "weekend", "2026-11-19 22:00"),
        ("2026-11-22 22:59:59", "2026-11-20 22:00", "2026-11-22 23:00", "weekend", "2026-11-19 22:00"),
        ("2026-11-24 22:30", "2026-11-24 22:00", "2026-11-24 23:00", "break", "2026-11-23 22:00"),
        ("2026-12-25 15:00", "2026-12-24 18:45", "2026-12-27 23:00", "holiday", "2026-12-23 22:00"),
    ],
)
def test_the_tick_of_a_closed_market_has_its_last_price_and_no_bars(now, closes, reopens, kind, before) -> None:
    page = Page("2026-11-16 00:00", now)
    tick = a_tick(ts(now), M15=[ts(now) // 900 * 900], H1=[ts(now) // 3600 * 3600])
    sent = mc.market_tick(tick, page.feed.frame, "M15")
    end = ts(closes)
    last = page.m1[page.m1["time"] == end - 60]["close"].iloc[0]
    assert sent["bars"] == {} and sent["price"] == 4001.5
    assert sent["market"] == {
        "open": False, "closes_at": end, "reopens_at": ts(reopens), "kind": kind, "last_price": last, "last_time": end,
        "previous": {"closes_at": ts(before), "reopens_at": ts(before) + 3600},
    }  # fmt: skip
    json.dumps(sent, allow_nan=False)
    for nothing in (None, page.quarters.iloc[:0], page.quarters[page.quarters["time"] >= end]):
        market = mc.market_tick(tick, lambda: nothing, "M15")["market"]
        assert (market["last_price"], market["last_time"]) == (None, None)


@pytest.mark.parametrize("woke", ["2026-11-22 23:00:00", "2026-11-22 23:00:02", "2026-11-23 01:00:00"])
def test_a_source_that_is_away_over_the_opening_leaves_the_last_market_price(woke: str) -> None:
    # Found in the last review (2026-12-23): at the opening the page went from the last market price to the source's
    # price of a minute before, one of closed hours, with Bid and Ask.
    page = Page("2026-11-16 00:00", "2026-11-22 22:59:00")
    quoted, now = page.clock.now, ts(woke)
    end = ts("2026-11-20 22:00")
    last = page.m1[page.m1["time"] == end - 60]["close"].iloc[0]
    held = mc.market_tick({**a_tick(now), "age": now - quoted}, page.feed.frame, "M15")["market"]
    assert held["open"] is True and (held["last_price"], held["last_time"]) == (last, end)
    # A price from after the opening is the tick's own, however old it is by now.
    own = mc.market_tick({**a_tick(now + 60), "age": 60.0}, page.feed.frame, "M15")["market"]
    assert own["open"] is True and (own["last_price"], own["last_time"]) == (None, None)


# --- through the web routes -----------------------------------------------------------------------------------------------------------


def test_on_a_saturday_the_routes_show_friday_and_stand_still_while_the_source_trades_on(site, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(main, "CHART_CHECK", 0.01)
    monkeypatch.setattr(main, "CHART_EVENT_SPACING", 0.0)
    monkeypatch.setattr(main, "CHART_HEARTBEAT", 3600.0)  # an event comes for a change only
    s = site(cursor=SATURDAY)
    s.load()
    member = s.member()
    now = s.source.clock.now
    span = mh.span_at(now)
    assert span is not None and span.kind == "weekend"
    state = member.get("/api/state").json()
    seen = s.source.seen()
    friday = seen[seen["time"] < span.start].iloc[-1]
    assert state["market"] == {
        "open": False, "closes_at": span.start, "reopens_at": span.end, "kind": "weekend",
        "last_price": float(friday["close"]), "last_time": span.start,
        "previous": {"closes_at": span.start - 86400, "reopens_at": span.start - 82800},
    }  # fmt: skip
    assert state["bars"] == {} and state["market_closed"] is True
    # The price stays the source's own, and /api/quote stays as it was.
    assert state["price"] == member.get("/api/quote").json()["price"] != state["market"]["last_price"]

    answers = {tf: member.get(f"/api/candles?timeframe={tf}&limit=1500").json() for tf in ("M15", "M45", "H1", "H4", "D1")}
    for tf, answer in answers.items():
        assert closed_time_in(answer["bars"], tf) == [] and answer["gaps"] == answer["mixed"] == 0, tf
        assert answer["bars"][-1]["closed"] is True
    assert answers["M15"]["bars"][-1]["time"] == span.start - 900

    async def scenario() -> list[Any]:
        response = await chart_stream_endpoint(s.app)(member_request(s), timeframe="M15")
        events = response.body_iterator
        got = [await asyncio.wait_for(anext(events), timeout=PATIENCE)]
        for _ in range(3):  # the source goes on trading; the feed goes on polling it
            s.source.cursor += 1
            s.source.clock.now += 900
            await asyncio.to_thread(s.feed.poll)
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(anext(events), timeout=0.3)  # nothing changed, so nothing comes
        return got

    data = event(asyncio.run(scenario())[0])[1]
    assert (data["mode"], data["at"], data["age"], data["error"]) == ("closed", span.start, 0.0, None)
    assert data["bars"] == answers["M15"]["bars"][-3:] and data["rev"] == answers["M15"]["rev"]
    for tf, answer in answers.items():
        assert member.get(f"/api/candles?timeframe={tf}&limit=1500").json() == answer
    # What everything else reads keeps the source's own candles.
    assert s.app.state.chart.candles("M15", 5)["bars"][-1]["time"] == opens_at(SATURDAY + 2)


def test_the_app_gives_the_chart_the_candle_store_and_the_sources_clock_and_its_stream_rests(site, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(main, "CHART_CHECK", 0.01)
    monkeypatch.setattr(main, "CHART_EVENT_SPACING", 0.0)
    monkeypatch.setattr(main, "CHART_HEARTBEAT", 3600.0)  # an event comes for a change only
    quarters = FakeSource.fetch_candles

    def fetch(self: FakeSource, timeframe: str, limit: int = 500) -> pd.DataFrame:
        if timeframe == "D1":
            return cd.resample(self.seen(), "M15", "D1", history_starts=True)[0].iloc[-limit:].reset_index(drop=True)
        return quarters(self, timeframe, limit)

    monkeypatch.setattr(FakeSource, "fetch_candles", fetch)
    monkeypatch.setattr(FakeSource, "chart_timeframes", ("D1",), raising=False)
    s = site(cursor=SATURDAY)
    s.clock.now = s.source.clock.now + 2 * 86400  # the PC's clock is wrong: on it the market is open
    assert mh.span_at(s.source.clock.now) is not None and mh.span_at(s.clock.now) is None
    s.load()
    member, seen = s.member(), s.source.seen()
    assert int(s.feed.frame()["time"].iloc[0]) > int(seen["time"].iloc[0])  # the feed no longer has the first day's M15 candles
    first = member.get("/api/candles?timeframe=D1&limit=1500").json()
    assert first["mixed"] > 0 and first["bars"][-1]["closed"] is True  # Friday's, final: by the source's clock it is Saturday
    span = (int(seen["time"].iloc[0]), int(seen["time"].iloc[-1]))
    s.app.state.candle_keeper.store.add_history(seen, span, int(s.source.clock.now))
    s.stopwatch.now += 61
    answer = member.get("/api/candles?timeframe=D1&limit=1500").json()
    assert answer["mixed"] == 0 and answer["rev"] == first["rev"] + 1
    watched: list[str] = []
    monkeypatch.setattr(s.app.state.chart, "watch", watched.append)

    async def scenario() -> Any:
        response = await chart_stream_endpoint(s.app)(member_request(s), timeframe="D1")
        events = response.body_iterator
        got = await asyncio.wait_for(anext(events), timeout=PATIENCE)
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(anext(events), timeout=0.2)  # some more turns of the loop, nothing to send
        return got

    data = event(asyncio.run(scenario()))[1]
    assert data["mode"] == "closed" and data["bars"] == answer["bars"][-3:]
    assert watched == []  # an open page keeps no live candle stream while the chart stands still


def test_every_tick_that_leaves_for_a_page_has_the_market_block(site) -> None:  # noqa: F811
    s = site(cursor=SATURDAY)
    s.load()

    async def scenario() -> list[str]:
        response = await stream_endpoint(s.app)(member_request(s))
        events = response.body_iterator
        got = [await asyncio.wait_for(anext(events), timeout=PATIENCE)]
        s.source.clock.now += 2
        await asyncio.to_thread(s.feed.poll)
        got.append(await asyncio.wait_for(anext(events), timeout=PATIENCE))
        await events.aclose()
        return got

    for chunk in asyncio.run(scenario()):
        name, tick = tick_event(chunk)
        assert name == "tick" and set(tick) == TICK_KEYS | {"market"}
        assert tick["market"]["open"] is False and tick["bars"] == {}
    assert "market" not in s.feed.tick() and s.feed.tick()["bars"]  # the feed's own tick is untouched
