"""The SMC layers of GET /api/analysis (backend/app/analysis.py over core/smc.py; docs/WEB.md "Market analysis").

View only: per timeframe row ``smc`` (breaks, order blocks, fair value gaps, liquidity pools, sweeps) and the
answer's ``kill_zones``. The service's side (inputs, newest few, nothing after as_of, caching, failure isolation)
is tested over a recording stub of core.smc put in place of the module; the view's own rules (broker hours, the
newest day's PDH / PDL, one pool per level, holding pools first, fields left out) on crafted core objects; the
answer over the real core/smc.py at the end. No network, synthetic candles only (the fakes of test_analysis).
"""

from __future__ import annotations

import copy
import importlib.util
from dataclasses import asdict, dataclass
from typing import Any

import pandas as pd
import pytest

from backend.app import analysis as an
from backend.app.core import candles as cd
from backend.app.core import indicators as ind
from backend.app.core import sessions
from backend.app.core import structure as st
from backend.app.core.smc import FVG, Break, OrderBlock, Pool, Sweep
from backend.tests.test_analysis import LEVEL, NOW, FakeChart, World, by_tf, frames, strict
from backend.tests.test_web import site  # noqa: F401 - the fixture

DAY = 86400
SMC_ROW_KEYS = {"as_of", "breaks", "order_blocks", "fvgs", "liquidity", "sweeps"}
COLUMNS = ["time", "open", "high", "low", "close"]
HAVE_CORE_SMC = importlib.util.find_spec("backend.app.core.smc") is not None
LEFT_OUT = {"reason_mn", "label", "label_mn", "tf"}


# --- a recording stub of core.smc ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Zone:
    name: str
    start: int
    end: int
    label: str = "London"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class StubSmc:
    """core.smc's six calls, recorded per timeframe. Each list call gives ``count`` core objects knowable by as_of
    (the n-th known n candles before as_of; newest first, to prove the service sorts them, but order blocks and gaps
    in time order as core gives them) and one known a candle after as_of (to prove it is dropped). Order blocks: every odd one broken; gaps: every third filled; pools: buy
    side for even n, sell side for odd n, every fourth swept; sweeps: one given twice (same side, level and time)."""

    COUNTS = {"breaks": 14, "order_blocks": 25, "fvgs": 23, "liquidity": 16, "sweeps": 3}
    # What the answer shows of them: the newest 10 breaks; core's max_items rule (10 holding plus the done ones met
    # before the 10th): order blocks n 0..18, gaps n 0..13; all 16 pools (12 holding, 4 swept); 3 sweeps.
    SHOWN = {"breaks": 10, "order_blocks": 19, "fvgs": 14, "liquidity": 16, "sweeps": 3}

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []  # (call, tf, arguments)
        self.made: dict[tuple[str, str], list[Any]] = {}
        self.fail: dict[str, set[str]] = {}  # call -> timeframes ("*": all) on which it raises
        self.zone_calls: list[tuple[int, int]] = []
        self.zones_fail = False

    @staticmethod
    def _make(call: str, tf: str, n: int, as_of: int, step: int) -> Any:
        known = as_of - n * step
        if call == "breaks":
            return Break("bos", "bullish", LEVEL + n, known - 6 * step, known - step, known, tf, "BOS", "текст")
        if call == "order_blocks":
            state = "broken" if n % 2 else "untouched"
            return OrderBlock("bullish", LEVEL - 2, LEVEL - 1, known - 3 * step, known, state, None, "текст", tf)
        if call == "fvgs":
            state = "filled" if n % 3 == 2 else "open"
            return FVG("bearish", LEVEL + 1, LEVEL + 2, known - 2 * step, known, state, None, tf, "текст")
        if call == "liquidity":
            buy = n % 2 == 0
            swept = known + step if n % 4 == 3 else None
            return Pool("buy" if buy else "sell", LEVEL + 10 + n if buy else LEVEL - 10 - n,
                        "equal_highs" if buy else "equal_lows", known, swept, tf, "BSL", known - 4 * step, 2, "текст")
        return Sweep("buy", "equal_highs", LEVEL + 10 + n, LEVEL + 11 + n, known - step, known, tf, "bearish", "текст")

    def _items(self, call: str, tf: str, as_of: int, step: int, args: dict[str, Any]) -> list[Any]:
        self.calls.append((call, tf, args))
        if tf in self.fail.get(call, set()) or "*" in self.fail.get(call, set()):
            raise RuntimeError(f"stub: {call} failed on {tf}")
        items = [self._make(call, tf, -1, as_of, step)]  # known only after as_of: never shown
        items += [self._make(call, tf, n, as_of, step) for n in range(self.COUNTS[call])]  # newest first
        if call in ("order_blocks", "fvgs"):
            items.reverse()  # core gives these in time order (the max_items rule depends on it)
        if call == "sweeps":
            items.append(items[-1])  # the same sweep twice: shown once
        self.made[(call, tf)] = items
        return items

    def breaks(self, candles, swings, as_of, tf, tf_seconds):
        args = {"candles": candles, "swings": swings, "as_of": as_of, "tf_seconds": tf_seconds}
        return self._items("breaks", tf, as_of, tf_seconds, args)

    def order_blocks(self, candles, breaks, atr, as_of, tf, tf_seconds, max_items=10):
        args = {"candles": candles, "breaks": breaks, "atr": atr, "as_of": as_of, "tf_seconds": tf_seconds,
                "max_items": max_items}  # fmt: skip
        return self._items("order_blocks", tf, as_of, tf_seconds, args)

    def fair_value_gaps(self, candles, atr, as_of, tf, tf_seconds, min_atr=0.1, max_items=10):
        args = {"candles": candles, "atr": atr, "as_of": as_of, "tf_seconds": tf_seconds, "min_atr": min_atr,
                "max_items": max_items}  # fmt: skip
        return self._items("fvgs", tf, as_of, tf_seconds, args)

    def liquidity(self, candles, swings, as_of, tf, tf_seconds, tol_atr=0.1, *, atr=None, broker_hours=False,
                  day_candles=None, day_step=None):  # fmt: skip
        args = {"candles": candles, "swings": swings, "as_of": as_of, "tf_seconds": tf_seconds, "tol_atr": tol_atr,
                "atr": atr, "broker_hours": broker_hours, "day_candles": day_candles, "day_step": day_step}  # fmt: skip
        return self._items("liquidity", tf, as_of, tf_seconds, args)

    def sweeps(self, candles, pools, as_of, tf, tf_seconds, max_back=2):
        args = {"candles": candles, "pools": pools, "as_of": as_of, "tf_seconds": tf_seconds, "max_back": max_back}
        return self._items("sweeps", tf, as_of, tf_seconds, args)

    def kill_zones(self, start, end):
        self.zone_calls.append((start, end))
        if self.zones_fail:
            raise RuntimeError("stub: kill_zones failed")
        zones, day = [], start
        while day < end:  # London 07:00-10:00 UTC each day, given newest first
            zones.append(Zone("london", day + 7 * 3600, day + 10 * 3600))
            day += DAY
        return zones[::-1]

    def args(self, call: str, tf: str) -> dict[str, Any]:
        found = [args for name, frame_tf, args in self.calls if name == call and frame_tf == tf]
        assert found, f"{call} was not called for {tf}"
        return found[-1]

    def count(self, tf: str | None = None) -> int:
        return sum(1 for _, frame_tf, _ in self.calls if tf is None or frame_tf == tf)


@pytest.fixture
def stub(monkeypatch: pytest.MonkeyPatch) -> StubSmc:
    fake = StubSmc()
    monkeypatch.setattr(an, "smc", fake)
    monkeypatch.setattr(an, "_traded", lambda open_time: True)  # the stub's times: no broker-hours filter here
    return fake


def run_of(frame: pd.DataFrame, tf: str) -> pd.DataFrame:
    """The closed candles of ``tf`` after the newest hole: what the service analyses."""
    closed = frame[frame["closed"]].reset_index(drop=True)[COLUMNS].astype({"time": "int64"})
    return an.newest_run(closed, cd.timeframe_seconds(tf))


def without_smc(body: dict[str, Any]) -> dict[str, Any]:
    """The answer with its SMC layers taken out: what must not change whatever happens to them."""
    out = copy.deepcopy(body)
    out.pop("kill_zones", None)
    for row in out["timeframes"]:
        row.pop("smc", None)
    return out


def n_of(item: dict[str, Any], row: dict[str, Any]) -> int:
    """The stub's n of a shown object: how many candles before the row's as_of it became known."""
    return (row["as_of"] - item["known_at"]) // cd.timeframe_seconds(row["tf"])


# --- the service over the stub ----------------------------------------------------------------------------------


def test_each_supported_row_has_its_smc_layers_from_its_own_closed_run(tmp_path, stub):
    chart = FakeChart(frames())
    m30 = chart.frames["M30"]
    chart.frames["M30"] = m30.drop(index=m30.index[-121]).reset_index(drop=True)  # a hole: 119 closed after it
    w = World(tmp_path, chart)
    body = strict(w.service.block("1h"))
    assert body["status"] == "ready"
    for row in body["timeframes"]:
        tf, step = row["tf"], cd.timeframe_seconds(row["tf"])
        assert row["supported"] and set(row["smc"]) == SMC_ROW_KEYS and row["smc"]["as_of"] == row["as_of"]
        run = run_of(chart.frames[tf], tf)
        assert row["candles"] == len(run)
        swings = st.find_swings(run, k=2, tf_seconds=step)
        atr = ind.atr(run["high"], run["low"], run["close"], 14)
        for call in ("breaks", "order_blocks", "fvgs", "liquidity", "sweeps"):
            args = stub.args(call, tf)
            pd.testing.assert_frame_equal(args["candles"].reset_index(drop=True), run)  # never across the hole
            assert args["as_of"] == row["as_of"] and args["tf_seconds"] == step
        assert stub.args("breaks", tf)["swings"] == swings == stub.args("liquidity", tf)["swings"]
        pd.testing.assert_series_equal(stub.args("order_blocks", tf)["atr"].reset_index(drop=True), atr)
        pd.testing.assert_series_equal(stub.args("fvgs", tf)["atr"].reset_index(drop=True), atr)
        pd.testing.assert_series_equal(stub.args("liquidity", tf)["atr"].reset_index(drop=True), atr)
        assert stub.args("order_blocks", tf)["breaks"] == stub.made[("breaks", tf)]  # the breaks just found
        assert stub.args("sweeps", tf)["pools"] == stub.made[("liquidity", tf)]  # the pools just found (none merged)
        assert stub.args("order_blocks", tf)["max_items"] is None and stub.args("fvgs", tf)["max_items"] is None
        assert stub.args("liquidity", tf)["broker_hours"] is True
        source = an.SMC_DAY_LEVELS_FROM.get(tf)  # M1: M5's candles, H4: H1's; the others their own
        day = stub.args("liquidity", tf)["day_candles"]
        if source is None:
            assert day is None and stub.args("liquidity", tf)["day_step"] is None
        else:
            pd.testing.assert_frame_equal(day.reset_index(drop=True), run_of(chart.frames[source], source))
            assert stub.args("liquidity", tf)["day_step"] == cd.timeframe_seconds(source)
        for key in an.SMC_KEYS:
            items = row["smc"][key]
            assert len(items) == StubSmc.SHOWN[key] <= an.SMC_SHOWN[key]
            assert [item["known_at"] for item in items] == sorted(item["known_at"] for item in items)  # oldest first
            assert all(item["known_at"] <= row["as_of"] for item in items)  # the one known after as_of left out
            assert n_of(items[-1], row) == 0  # the newest is kept
            assert sorted(n_of(item, row) for item in items) == list(range(len(items)))
            assert not any(LEFT_OUT & set(item) for item in items)  # no sentence or label the page never reads
        assert all(item["also_kinds"] == [] for item in row["smc"]["liquidity"])
    assert by_tf(body)["M30"]["candles"] == 119


def test_the_answer_lists_the_kill_zones_of_the_charts_days_made_once_per_utc_day(tmp_path, stub):
    w = World(tmp_path)
    body = strict(w.service.block("1h"))
    today = int(NOW) // DAY * DAY
    back = an.KILL_ZONE_DAYS_BACK
    assert back * DAY >= 1500 * 3600  # the H1 chart's 1500 candles
    assert stub.zone_calls == [(today - back * DAY, today + 2 * DAY)]
    assert an.kill_zone_span(NOW) == (today - back * DAY, today + 2 * DAY)
    start, end = an.kill_zone_span(NOW)
    assert end >= NOW + DAY  # and the next 24 h
    zones = body["kill_zones"]
    assert [zone["start"] for zone in zones] == [day + 7 * 3600 for day in range(start, end, DAY)]  # oldest first
    assert zones[0] == {"name": "london", "start": start + 7 * 3600, "end": start + 10 * 3600}  # no label sent
    for window in ("30m", "4h"):
        assert w.service.block(window)["kill_zones"] == zones  # one list for every window
    w.check(60)
    w.check(3600)
    assert len(stub.zone_calls) == 1  # the same UTC day: not made again
    w.check(DAY)
    assert stub.zone_calls[-1] == (today + DAY - back * DAY, today + DAY + 2 * DAY)
    assert w.service.block("1h")["kill_zones"][0]["start"] == today + DAY - back * DAY + 7 * 3600


def test_the_smc_layers_are_worked_out_only_when_the_closed_candles_change(tmp_path, stub):
    w = World(tmp_path)
    w.service.block("1h")
    calls = stub.count()
    assert calls == 5 * len(an.TIMEFRAMES)
    for _ in range(4):
        w.check(an.CHECK_SECONDS)
    w.service.payload("1h")
    assert stub.count() == calls  # no new candle: nothing worked out again
    w.chart.rev["M15"] += 1  # the store revised its M15 candles
    w.check(an.REVISIT_SECONDS + 1)  # every timeframe is asked again; only M15's candles changed
    assert stub.count() == calls + 5 and stub.count("M15") == 10
    assert by_tf(w.service.block("1h"))["M15"]["smc"]["as_of"] == by_tf(w.service.block("1h"))["M15"]["as_of"]


def test_rows_that_are_not_supported_have_no_smc_and_are_not_worked_out(tmp_path, stub):
    w = World(tmp_path, FakeChart(frames(M1=0, D1=60, M5=50)))
    rows = by_tf(strict(w.service.block("30m")))
    assert rows["M1"]["reason"] == an.NOT_AVAILABLE and rows["M1"]["smc"] is None
    assert rows["D1"]["reason"] == an.TOO_FEW and rows["D1"]["smc"] is None
    assert stub.count("M1") == stub.count("D1") == 0
    assert rows["M15"]["smc"] is not None and rows["H4"]["smc"] is not None
    # M5 is too short to be supported: a row taking its day levels from it would take its own (M1 here is off).
    assert rows["M5"]["smc"] is None and w.service._frames["M5"].run is None


def test_a_row_whose_day_level_source_is_not_supported_uses_its_own_candles(tmp_path, stub):
    w = World(tmp_path, FakeChart(frames(H1=50)))
    rows = by_tf(strict(w.service.block("30m")))
    assert rows["H1"]["smc"] is None and rows["H4"]["smc"] is not None
    assert stub.args("liquidity", "H4")["day_candles"] is None and stub.args("liquidity", "H4")["day_step"] is None


def test_an_smc_failure_on_one_timeframe_costs_only_its_smc_layers(tmp_path, stub, monkeypatch, caplog):
    baseline = without_smc(strict(World(tmp_path / "plain").service.block("1h")))
    stub.fail["fvgs"] = {"H1"}
    w = World(tmp_path / "broken")
    body = strict(w.service.block("1h"))
    rows = by_tf(body)
    assert rows["H1"]["smc"] is None  # all or nothing: no half set of layers
    assert rows["H1"]["supported"] and rows["H1"]["reason"] is None and rows["H1"]["zones"]
    assert all(rows[tf]["smc"] is not None for tf in an.TIMEFRAMES if tf != "H1")
    assert body["status"] == "ready" and body["kill_zones"]
    assert without_smc(body) == baseline  # structure, zones, targets, model and record exactly as without it
    assert "SMC layers of H1" in caplog.text


def test_when_every_smc_call_fails_the_panel_is_exactly_as_without_the_layers(tmp_path, stub, monkeypatch):
    baseline = without_smc(strict(World(tmp_path / "plain").service.block("1h")))
    stub.fail["breaks"] = {"*"}
    stub.zones_fail = True
    w = World(tmp_path / "broken")
    body = strict(w.service.block("1h"))
    assert body["kill_zones"] is None and all(row["smc"] is None for row in body["timeframes"])
    assert without_smc(body) == baseline and body["status"] == "ready"
    # A failed kill-zone list is not kept: the next check tries again.
    tried = len(stub.zone_calls)
    stub.zones_fail = False
    assert strict(w.check(an.CHECK_SECONDS))["kill_zones"]
    assert len(stub.zone_calls) == tried + 1


def test_without_core_smc_the_layers_are_null_and_the_rest_unchanged(tmp_path, monkeypatch):
    fake = StubSmc()
    monkeypatch.setattr(an, "smc", fake)
    with_layers = strict(World(tmp_path / "with").service.block("1h"))
    monkeypatch.setattr(an, "smc", None)
    body = strict(World(tmp_path / "without").service.block("1h"))
    assert body["kill_zones"] is None and all(row["smc"] is None for row in body["timeframes"])
    assert an.smc_block(pd.DataFrame(columns=COLUMNS), [], pd.Series(dtype=float), 0, "M15", 900) is None
    assert an.kill_zones_block(NOW) is None
    assert without_smc(body) == without_smc(with_layers)


def test_the_newest_helper_never_shows_what_was_not_knowable_by_as_of():
    @dataclass(frozen=True)
    class Item:
        kind: str
        known_at: int
        n: int
        reason_mn: str = "текст"

        def to_dict(self) -> dict[str, Any]:
            return asdict(self)

    items = [Item("x", 500, 1), Item("x", 100, 2), Item("x", 501, 3), Item("x", 300, 4), Item("x", 300, 5)]
    assert an._newest(items, 500, 10) == [
        {"kind": "x", "known_at": 100, "n": 2},
        {"kind": "x", "known_at": 300, "n": 4},
        {"kind": "x", "known_at": 300, "n": 5},  # a tie keeps core's order
        {"kind": "x", "known_at": 500, "n": 1},
    ]  # reason_mn is not sent
    assert [item["n"] for item in an._newest(items, 500, 2)] == [5, 1]
    assert an._newest(items, 99, 10) == [] and an._newest(items, 500, 0) == []


def test_the_route_carries_the_smc_layers(site, tmp_path, monkeypatch):  # noqa: F811 - the fixture
    fake = StubSmc()
    monkeypatch.setattr(an, "smc", fake)
    s = site(levelprob_model_path=str(tmp_path / "model.json"), level_predictions_path=str(tmp_path / "pred.db"))
    s.load()
    member = s.member()
    response = member.get("/api/analysis", params={"window": "30m"})
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["kill_zones"] and body["kill_zones"][0]["name"] == "london"
    rows = by_tf(body)
    assert rows["M1"]["smc"] is None  # not given by this source
    assert set(rows["M15"]["smc"]) == SMC_ROW_KEYS and rows["M15"]["smc"]["as_of"] == rows["M15"]["as_of"]
    # A failing SMC layer never costs the route.
    fake.fail["breaks"] = {"*"}
    fake.zones_fail = True
    s.app.state.analysis._kill_zones = None
    for frame in s.app.state.analysis._frames.values():
        frame.key = None  # worked out again on the next ask
        frame.next_ask = -float("inf")
        frame.asked_at = -float("inf")
    s.app.state.analysis.refresh()
    again = member.get("/api/analysis", params={"window": "30m"})
    assert again.status_code == 200
    assert again.json()["kill_zones"] is None and by_tf(again.json())["M15"]["smc"] is None
    assert by_tf(again.json())["M15"]["supported"] and member.get("/api/state").status_code == 200


# --- the view's own rules on crafted core objects ------------------------------------------------------------

MONDAY = sessions.days_from_civil(2026, 11, 30) * DAY  # 00:00 UTC; New York in winter time (UTC-5)
NY_HOUR = 3600


def ny_time(day: int, hour: float) -> int:
    """UTC seconds of ``hour`` New York (winter) time on the ``day``-th day after Monday 2026-11-30."""
    return MONDAY + day * DAY + int((hour + 5) * NY_HOUR)


def pool(side: str, price: float, kind: str, known_at: int, swept_at: int | None = None, start: int | None = None) -> Pool:
    return Pool(side, price, kind, known_at, swept_at, "M15", "x", start if start is not None else known_at - 3600, 1, "текст")


def test_the_view_keeps_only_the_newest_days_pdh_pdl_and_one_pool_per_level():
    tue, wed = ny_time(1, 17), ny_time(2, 17)  # the ends of Tuesday's and Wednesday's trading days
    pools = [
        pool("buy", 2010.0, "pdh", tue), pool("sell", 1990.0, "pdl", tue),  # an older day: not "the previous day"
        pool("buy", 2012.0, "asian_high", ny_time(2, 0)), pool("sell", 1995.0, "asian_low", ny_time(2, 0)),
        pool("buy", 2012.0, "pdh", wed), pool("sell", 1993.0, "pdl", wed),  # PDH made in the Asian session
        pool("buy", 2012.0, "equal_highs", ny_time(2, 9)),  # the same level again (2 swing highs)
        pool("sell", 1995.0, "equal_lows", ny_time(2, 10), swept_at=ny_time(2, 11)),  # same price, swept: not merged
    ]
    shown = [(p.kind, p.price, also) for p, also in an._view_pools(pools, 900)]
    assert shown == [
        ("asian_low", 1995.0, []),
        ("pdh", 2012.0, ["asian_high", "equal_highs"]),  # one line: PDH first, then the Asian level, then equal highs
        ("pdl", 1993.0, []),
        ("equal_lows", 1995.0, []),
    ]


def test_the_view_leaves_out_equal_highs_made_by_candles_the_broker_did_not_trade():
    saturday = ny_time(5, 10)
    pools = [
        pool("buy", 2010.0, "equal_highs", saturday),  # confirmed by a Saturday candle of the 24/7 feed
        pool("buy", 2011.0, "equal_highs", ny_time(6, 19), start=saturday),  # Sunday evening, its first pivot Saturday
        pool("buy", 2012.0, "equal_highs", ny_time(7, 10)),  # Monday: kept
        pool("sell", 1990.0, "equal_lows", ny_time(3, 17) + 900),  # Thursday's daily break (17:00-18:00 New York)
    ]
    assert [p.price for p, _ in an._view_pools(pools, 900)] == [2012.0]


def test_the_liquidity_list_shows_holding_pools_first_and_the_nearest_on_each_side():
    t0 = ny_time(0, 3)
    pools = [pool("buy", 2050.0 - n, "equal_highs", t0 + n * 900) for n in range(10)]  # newer ones nearer
    pools += [pool("sell", 1950.0 + n, "equal_lows", t0 + (10 + n) * 900) for n in range(6)]
    nearest_buy = pool("buy", 2001.0, "equal_highs", t0 - 900)  # the oldest of all, yet the nearest above
    nearest_sell = pool("sell", 1999.0, "equal_lows", t0 - 1800)
    swept = [pool("buy", 2100.0 + n, "equal_highs", t0 + n * 900, swept_at=t0 + (n + 30) * 900) for n in range(12)]
    pair = [pool("buy", 2030.0, "pdh", t0 + 16 * 900), pool("sell", 1970.0, "pdl", t0 + 16 * 900)]  # newest holding
    items = [(p, []) for p in sorted([nearest_sell, nearest_buy, *pools, *swept, *pair], key=lambda p: p.known_at)]
    as_of = t0 + 60 * 900
    shown = an._pools_out(items, as_of)
    holding = [item for item in shown if item["swept_at"] is None]
    assert len(holding) == an.SMC_POOLS_HOLDING == 12
    prices = {item["price"] for item in holding}
    assert {2001.0, 1999.0, 2030.0, 1970.0} <= prices  # the nearest each side and the newest pair
    assert prices - {2001.0, 1999.0, 2030.0, 1970.0} == {1950.0 + n for n in range(6)} | {2041.0, 2042.0}
    assert [item["price"] for item in shown if item["swept_at"] is not None] == [2100.0 + n for n in range(4, 12)]
    assert [item["known_at"] for item in shown] == sorted(item["known_at"] for item in shown)
    assert all(item["also_kinds"] == [] and not LEFT_OUT & set(item) for item in shown)
    # A pair that would only half fit is left out whole: one place left for a moment with two pools.
    asian = [(pool("buy", 2060.0, "asian_high", t0 - 2 * 900), []), (pool("sell", 1940.0, "asian_low", t0 - 2 * 900), [])]
    few = an._pools_out(asian + [(p, []) for p in sorted([nearest_buy, *pools[:8], *pair], key=lambda p: p.known_at)],
                        as_of)  # fmt: skip
    assert len(few) == 11 and {item["price"] for item in few} == {2001.0, 2030.0, 1970.0} | {2050.0 - n for n in range(8)}
    # The previous day's PDH / PDL are always listed, swept or not (here older than every other pool).
    day = [pool("buy", 2200.0, "pdh", t0 - 3 * 900, swept_at=t0), pool("sell", 1800.0, "pdl", t0 - 3 * 900)]
    with_day = an._pools_out([(p, []) for p in sorted([*day, nearest_sell, nearest_buy, *pools, *swept, *pair],
                                                       key=lambda p: p.known_at)], as_of)  # fmt: skip
    assert {2200.0, 1800.0, 2001.0, 1999.0} <= {item["price"] for item in with_day}
    assert sum(item["swept_at"] is None for item in with_day) == 12 and len(with_day) == 20
    # Nothing known after as_of; a sweep after as_of is not one yet.
    late = an._pools_out([(pool("buy", 2001.0, "equal_highs", as_of + 900), [])], as_of)
    assert late == []


# --- the answer over the real core/smc.py -------------------------------------------------------------------------

real = pytest.mark.skipif(not HAVE_CORE_SMC, reason="core/smc.py is not there yet")


def _core():
    from backend.app.core import smc as core

    return core


def day_source(chart: FakeChart, tf: str) -> dict[str, Any]:
    """smc_block's day-level arguments for a row, as the service gives them (SMC_DAY_LEVELS_FROM)."""
    source = an.SMC_DAY_LEVELS_FROM.get(tf)
    if source is None:
        return {"day_candles": None, "day_step": None}
    return {"day_candles": run_of(chart.frames[source], source), "day_step": cd.timeframe_seconds(source)}


def inputs(run: pd.DataFrame, step: int) -> tuple[list[st.Swing], pd.Series]:
    return st.find_swings(run, k=2, tf_seconds=step), ind.atr(run["high"], run["low"], run["close"], 14)


@real
def test_real_smc_rows_are_the_view_of_core_smc_on_the_closed_run(tmp_path):
    core = _core()
    assert an.smc is core
    w = World(tmp_path)
    body = strict(w.service.block("1h"))
    seen = {key: 0 for key in an.SMC_KEYS}
    dropped = 0
    for row in body["timeframes"]:
        tf, step = row["tf"], cd.timeframe_seconds(row["tf"])
        run = run_of(w.chart.frames[tf], tf)
        as_of = row["as_of"]
        swings, atr = inputs(run, step)
        judged = an.smc_block(run, swings, atr, as_of, tf, step, **day_source(w.chart, tf))
        assert row["smc"] == strict({"x": judged})["x"]
        # The breaks are core's own, less those made by a candle the broker did not trade: the newest 10.
        found = core.breaks(run, swings, as_of, tf, step)
        traded = [b for b in found if sessions.is_open(b.known_at - step)]
        dropped += len(found) - len(traded)
        assert row["smc"]["breaks"] == [
            {key: value for key, value in an.plain(b.to_dict()).items() if key not in LEFT_OUT} for b in traded
        ][-an.SMC_SHOWN["breaks"]:]
        for key in an.SMC_KEYS:
            seen[key] += len(row["smc"][key])
    assert seen["breaks"] > 0 and seen["order_blocks"] > 0 and seen["fvgs"] > 0  # the waves make some of each
    assert dropped > 0  # the synthetic candles trade through the weekend, as the feed does


@real
def test_real_smc_shows_nothing_knowable_only_after_the_rows_close_nor_made_in_closed_hours(tmp_path):
    w = World(tmp_path)
    body = strict(w.service.block("1h"))
    is_open = sessions.is_open
    for row in body["timeframes"]:
        as_of, step = row["as_of"], cd.timeframe_seconds(row["tf"])
        layers = row["smc"]
        assert set(layers) == SMC_ROW_KEYS
        for key in an.SMC_KEYS:
            for item in layers[key]:
                assert item["known_at"] <= as_of and not LEFT_OUT & set(item)
                for later in ("state_at", "swept_at"):
                    if item.get(later) is not None:
                        assert item["known_at"] <= item[later] <= as_of
        for item in layers["breaks"]:
            assert item["kind"] in ("bos", "choch") and item["direction"] in ("bullish", "bearish")
            assert item["time"] < item["known_at"] and is_open(item["known_at"] - step)
        for item in layers["order_blocks"]:
            assert item["low"] <= item["high"] and item["state"] in ("untouched", "tested", "broken")
            assert is_open(item["known_at"] - step) and is_open(item["candle_time"])
        for item in layers["fvgs"]:
            assert item["low"] < item["high"] and item["state"] in ("open", "partly_filled", "filled")
            assert is_open(item["time"] - step) and is_open(item["time"]) and is_open(item["known_at"] - step)
        days = set()
        for item in layers["liquidity"]:
            assert item["side"] in ("buy", "sell") and isinstance(item["also_kinds"], list)
            assert item["kind"] in ("equal_highs", "equal_lows", "pdh", "pdl", "asian_high", "asian_low")
            if item["kind"].startswith("equal"):
                assert is_open(item["known_at"] - step) and is_open(item["start_time"])
            if item["kind"] in ("pdh", "pdl"):
                days.add(item["known_at"])
            if item["swept_at"] is not None:
                assert is_open(item["swept_at"] - step)  # only a candle the broker traded sweeps a level
        assert len(days) <= 1  # only the newest ended day's PDH / PDL
        levels = [(item["side"], item["price"], item["swept_at"]) for item in layers["liquidity"]]
        assert len(levels) == len(set(levels))  # one pool per level
        for item in layers["sweeps"]:
            assert item["side"] in ("buy", "sell") and item["time"] < item["known_at"] <= as_of
            assert is_open(item["time"]) and is_open(item["known_at"] - step)


@real
def test_real_smc_ignores_the_forming_candle(tmp_path):
    plain_body = strict(World(tmp_path / "plain").service.block("1h"))
    chart = FakeChart(frames())
    for tf in an.TIMEFRAMES:
        frame = chart.frames[tf]
        frame.loc[frame.index[-1], "high"] = LEVEL + 5000.0  # the forming candle: wild, must not show
        frame.loc[frame.index[-1], "low"] = LEVEL - 5000.0
    wild = strict(World(tmp_path / "wild", chart).service.block("1h"))
    for tf in an.TIMEFRAMES:
        assert by_tf(wild)[tf]["smc"] == by_tf(plain_body)[tf]["smc"]


@real
def test_real_smc_of_a_truncated_store_equals_the_later_store_judged_at_that_close(tmp_path):
    # Truncate and compare: what the answer shows at an earlier close must be what core.smc makes from the later,
    # longer candles judged at that close (nothing of the later candles leaks in, and no state moves backwards).
    full = FakeChart(frames(M5=1500))  # M5 long enough for whole New York days: M1's day levels come from it
    for drop in (1, 7, 40):
        short = FakeChart({tf: frame.iloc[: len(frame) - drop].reset_index(drop=True) for tf, frame in full.frames.items()})
        for frame in short.frames.values():
            frame.loc[frame.index[-1], "closed"] = False  # the store's newest candle is the forming one
        body = strict(World(tmp_path / f"short{drop}", short).service.block("1h"))
        for row in body["timeframes"]:
            tf, step = row["tf"], cd.timeframe_seconds(row["tf"])
            long_run = run_of(full.frames[tf], tf)
            judged = an.smc_block(long_run, *inputs(long_run, step), row["as_of"], tf, step, **day_source(full, tf))
            assert row["smc"] == strict({"x": judged})["x"], (tf, drop)


@real
def test_real_m1_and_h4_rows_take_the_previous_day_from_m5_and_h1(tmp_path):
    core = _core()
    chart = FakeChart(frames(M5=1500))  # 400 M1 candles hold no whole New York day; 1500 M5 candles do
    rows = by_tf(strict(World(tmp_path, chart).service.block("1h")))

    def days(row: dict[str, Any]) -> list[tuple[str, float, int]]:
        return [(p["kind"], p["price"], p["known_at"]) for p in row["smc"]["liquidity"] if p["kind"] in ("pdh", "pdl")]

    friday_end = sessions.days_from_civil(2026, 11, 27) * DAY + 22 * 3600  # Fri 17:00 New York (winter)
    assert {known for _, _, known in days(rows["M5"])} == {friday_end}  # the newest ended day at Monday noon UTC
    assert days(rows["M1"]) == days(rows["M5"]) and len(days(rows["M1"])) == 2
    assert days(rows["H4"]) == days(rows["H1"]) and {known for _, _, known in days(rows["H4"])} == {friday_end}
    for tf in ("M1", "H4"):  # on their own candles neither has a whole day (25 h; UTC H4 straddles 17:00 New York)
        step = cd.timeframe_seconds(tf)
        run = run_of(chart.frames[tf], tf)
        own = core.liquidity(run, inputs(run, step)[0], rows[tf]["as_of"], tf, step, broker_hours=True)
        assert not [p for p in own if p.kind in ("pdh", "pdl")]


@real
def test_real_kill_zones_are_the_ict_windows_in_new_york_time(tmp_path):
    w = World(tmp_path)
    zones = strict(w.service.block("1h"))["kill_zones"]
    assert all(set(zone) == {"name", "start", "end"} for zone in zones)  # no label: the page names them itself
    start, end = an.kill_zone_span(NOW)
    assert zones and all(zone["start"] < zone["end"] and zone["end"] > start and zone["start"] < end for zone in zones)
    assert {zone["name"] for zone in zones} <= {"asian", "london", "new_york"}
    hours = {"asian": (20, 24), "london": (2, 5), "new_york": (7, 10)}  # New York time
    for zone in zones:
        offset = sessions.new_york_offset(zone["start"])
        local_start = (zone["start"] + offset) % DAY
        first, last = hours[zone["name"]]
        assert local_start == first * 3600 and zone["end"] - zone["start"] == (last - first) * 3600
    assert [zone["start"] for zone in zones] == sorted(zone["start"] for zone in zones)
    # The Monday of NOW (2026-11-30, US winter time): London 07:00-10:00 UTC.
    today = int(NOW) // DAY * DAY
    assert {"start": today + 7 * 3600, "end": today + 10 * 3600} in [
        {"start": z["start"], "end": z["end"]} for z in zones if z["name"] == "london"
    ]
