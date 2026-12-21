"""GET /api/analysis (backend/app/analysis.py): the service over a fake candle store and a fake feed.

No network and no real data: the candles are synthetic waves, the store answers in the shape of
ChartCandles.candles, the feed's tick and clock are set by hand. The route is tested on the app of
test_web (``site``), with every file in a temporary folder.
"""

from __future__ import annotations

import json
import math
import sqlite3
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from backend.app import analysis as an
from backend.app.chart import ChartUnavailable
from backend.app.core import candles as cd
from backend.app.core import indicators as ind
from backend.app.core import levelprob as lp
from backend.app.core import sessions
from backend.app.core import structure as st
from backend.tests.test_web import site  # noqa: F401 - the fixture

NOON = 1_796_000_000 - 1_796_000_000 % 86400 + 12 * 3600  # a UTC noon
NOW = NOON + 30  # half a minute into the noon M1 candle
LEVEL = 2000.0
ANSWER_KEYS = {
    "status", "window", "updated_at", "last_fresh_at", "source", "price", "feed", "level_timeframe", "k", "timeframes", "higher",
    "conflict_mn", "targets", "model", "live_record", "kill_zones",
}  # fmt: skip
TF_KEYS = {"tf", "supported", "reason", "reason_mn", "candles", "as_of", "gaps", "stale", "structure", "support",
           "resistance", "zones", "smc"}  # fmt: skip  (the SMC layers: backend/tests/test_analysis_smc.py)
ZONE_KEYS = {"side", "tf", "low", "high", "swing_time", "known_at", "reason_mn", "invalidation", "state", "state_at"}
SIDE_KEYS = {"price", "kind", "label_mn", "known_at", "distance_usd", "distance_pct", "x", "prob", "n_examples",
             "shown", "reason", "why", "reason_mn", "reached_at"}  # fmt: skip
TARGET_KEYS = {"window", "computed_at", "candle_time", "levels_as_of", "price_at_computation", "price_live", "atr",
               "window_start", "window_end", "model_trained_at", "logged", "market_open", "expired", "up", "down"}  # fmt: skip


# --- fakes ---------------------------------------------------------------------------------------------


def wave(tf: str, closed: int, now: float = NOW, seed: int = 1, amp: float = 15.0) -> pd.DataFrame:
    """``closed`` closed candles of ``tf`` ending before ``now``'s candle, plus that candle still forming.

    Prices swing around LEVEL (a sine with noise and wicks), so there are swing highs above and swing
    lows below the last price, and zones of both sides.
    """
    step = cd.timeframe_seconds(tf)
    forming = int(now) // step * step
    count = closed + 1
    times = forming - step * np.arange(count - 1, -1, -1, dtype=np.int64)
    rng = np.random.default_rng(seed)
    i = np.arange(count)
    closes = LEVEL + amp * np.sin(i / 5.0) + rng.normal(0.0, amp / 8.0, count)
    opens = np.concatenate([[closes[0]], closes[:-1]])
    highs = np.maximum(opens, closes) + rng.exponential(amp / 15.0, count)
    lows = np.minimum(opens, closes) - rng.exponential(amp / 15.0, count)
    flags = np.ones(count, dtype=bool)
    flags[-1] = False
    return pd.DataFrame({"time": times, "open": opens, "high": highs, "low": lows, "close": closes, "closed": flags})


def flat_minutes(start: int, count: int, price: float, closed_until: int | None = None) -> pd.DataFrame:
    """Quiet M1 candles from ``start``: open = close = price, a 0.05 wick each way."""
    times = start + 60 * np.arange(count, dtype=np.int64)
    flags = np.ones(count, dtype=bool) if closed_until is None else times + 60 <= closed_until
    return pd.DataFrame(
        {"time": times, "open": price, "high": price + 0.05, "low": price - 0.05, "close": price, "closed": flags}
    )


class FakeChart:
    """ChartCandles' two calls the service makes: ``candles(tf, limit)`` and ``timeframes()``."""

    def __init__(self, frames: dict[str, pd.DataFrame]) -> None:
        self.frames = dict(frames)
        self.rev = {tf: 0 for tf in frames}
        self.calls: list[str] = []
        self.unavailable: set[str] = set()
        self.refused: set[str] = set()  # in the menu, yet answered with ValueError
        self.broken: Exception | None = None

    def timeframes(self) -> list[str]:
        return [tf for tf in cd.CHART_TIMEFRAMES if tf in self.frames]

    def candles(self, timeframe: str, limit: int) -> dict[str, Any]:
        self.calls.append(timeframe)
        if self.broken is not None:
            raise self.broken
        if timeframe not in self.frames or timeframe in self.refused:
            raise ValueError(f"timeframe {timeframe!r} is not available from this source")
        if timeframe in self.unavailable:
            raise ChartUnavailable(5.0)
        frame = self.frames[timeframe].iloc[-limit:]
        bars = [
            {"time": int(r.time), "open": float(r.open), "high": float(r.high), "low": float(r.low),
             "close": float(r.close), "volume": None, "closed": bool(r.closed)}
            for r in frame.itertuples()
        ]  # fmt: skip
        return {"timeframe": timeframe, "rev": self.rev.get(timeframe, 0), "bars": bars}


class FakeFeed:
    def __init__(self, price: float | None, now: float = NOW, status: str = "ok") -> None:
        self.price, self.clock, self.status, self.running = price, float(now), status, False
        self.age: float | None = None  # the tick's "age" (seconds since fresh data); none unless a test sets it

    def tick(self) -> dict[str, Any]:
        tick = {"price": self.price, "feed": self.status, "now": self.clock}
        if self.age is not None:
            tick["age"] = self.age
        return tick

    def now(self) -> float:
        return self.clock


class Timer:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def frames(**counts: int) -> dict[str, pd.DataFrame]:
    """Synthetic candles for every table timeframe (300 closed each unless given)."""
    sizes = {"M1": 400, "M5": 300, "M15": 300, "M30": 300, "H1": 300, "H4": 200, "D1": 150, **counts}
    return {tf: wave(tf, n, seed=index + 1) for index, (tf, n) in enumerate(sizes.items()) if n}


class World:
    def __init__(self, tmp_path: Path, chart: FakeChart | None = None, price: float | None = None, **options: Any):
        self.chart = chart or FakeChart(frames())
        m15 = self.chart.frames.get("M15")
        last = float(m15["close"].iloc[-2]) if m15 is not None else LEVEL
        self.feed = FakeFeed(last if price is None else price)
        self.timer = Timer()
        self.model_path = tmp_path / "levelprob_model.json"
        self.log_path = tmp_path / "level_predictions.db"
        self.service = self.make(**options)

    def make(self, **options: Any) -> an.AnalysisService:
        return an.AnalysisService(
            self.chart.candles,
            self.chart.timeframes,
            self.feed.tick,
            self.feed.now,
            source=("fake", "XAUTEST"),
            model_path=self.model_path,
            log_path=self.log_path,
            live=lambda: self.feed.running,
            timer=self.timer,
            **options,
        )

    def later(self, seconds: float) -> None:
        """Time passes for the feed's clock and the service's stopwatch alike."""
        self.feed.clock += seconds
        self.timer.now += seconds

    def check(self, seconds: float = 0.0) -> dict[str, Any]:
        self.later(seconds)
        self.service.refresh()
        return self.service.block("30m")

    def rows(self) -> list[dict[str, Any]]:
        with sqlite3.connect(self.log_path) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute("SELECT * FROM predictions ORDER BY id")]


def strict(body: dict[str, Any]) -> dict[str, Any]:
    """The answer goes out as strict JSON: no NaN, no Infinity, no numpy number."""
    return json.loads(json.dumps(body, allow_nan=False))


def by_tf(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["tf"]: row for row in body["timeframes"]}


def model_file(path: Path, skill: dict[str, float | None], few_last_bin: bool = True, **extra: Any) -> dict[str, Any]:
    """A model in levelprob.fit's shape: hit rates falling with the distance, 400 examples per bin and side.

    The last bin (3+ ATR) has only 30 examples per side when ``few_last_bin``: never shown.
    """
    examples = []
    t = 1_780_000_000
    for window in lp.WINDOWS:
        for b in range(lp.BIN_COUNT):
            lo, hi = lp.BIN_EDGES[b], lp.BIN_EDGES[b + 1]
            x = lo + 0.1 if math.isinf(hi) else (lo + hi) / 2
            rate = max(0.05, 0.9 - 0.25 * x)
            count = 30 if (few_last_bin and math.isinf(hi)) else 400
            for side in lp.SIDES:
                hits = int(round(rate * count))
                for j in range(count):
                    examples.append((t, window, side, x, j < hits))
                    t += 60
    metrics = {w: {"skill": s, "n_test": 5000, "brier": 0.2, "brier_climatology": 0.21, "reliability": []}
               for w, s in skill.items()}  # fmt: skip
    model = lp.fit(examples, metrics)
    model.update({"trained_at": 1_795_000_000, "data_range": {"from": 1_780_000_000, "to": t},
                  "tf_for_levels": "M15", "k": 2, "level_rule": lp.LEVEL_RULE, "hours": sessions.HOURS_LABEL,
                  "lookback": an.LIMIT,
                  **extra})  # fmt: skip
    path.write_text(json.dumps(model), encoding="utf-8")
    return model


# --- the answer --------------------------------------------------------------------------------------------


def test_windows_are_levelprobs():
    assert an.WINDOW_SECONDS == lp.WINDOWS == {"30m": 1800, "1h": 3600, "4h": 14400}


def test_the_answer_has_every_timeframe_from_closed_candles_only(tmp_path):
    w = World(tmp_path)
    body = strict(w.service.block("1h"))
    assert set(body) == ANSWER_KEYS
    assert body["status"] == "ready" and body["window"] == "1h" and body["feed"] == "ok"
    assert body["source"] == {"source": "fake", "symbol": "XAUTEST"}
    assert body["level_timeframe"] == "M15" and body["k"] == 2
    assert [row["tf"] for row in body["timeframes"]] == list(an.TIMEFRAMES)
    for row in body["timeframes"]:
        assert set(row) == TF_KEYS
        frame = w.chart.frames[row["tf"]]
        step = cd.timeframe_seconds(row["tf"])
        closed = frame[frame["closed"]]
        assert row["supported"] and row["reason"] is None and row["reason_mn"] is None and not row["stale"]
        assert row["candles"] == len(closed) == len(frame) - 1  # the forming candle is left out
        assert row["as_of"] == int(closed["time"].iloc[-1]) + step
        assert row["structure"]["state"] in {st.UP, st.DOWN, st.SIDEWAYS, st.INSUFFICIENT}
        assert row["structure"]["reason_mn"]
        for zone in row["zones"]:
            assert set(zone) == ZONE_KEYS and zone["tf"] == row["tf"]
            assert zone["known_at"] <= row["as_of"]  # only what was knowable by the last close
            assert zone["state_at"] is None or zone["known_at"] < zone["state_at"] <= row["as_of"]
        # At most MAX_ZONES active zones, and at most MAX_ZONES broken ones kept for display.
        assert sum(z["state"] != st.BROKEN for z in row["zones"]) <= an.MAX_ZONES
        assert sum(z["state"] == st.BROKEN for z in row["zones"]) <= an.MAX_ZONES
        for swing in row["structure"]["last_highs"] + row["structure"]["last_lows"]:
            assert swing["confirmed_at"] <= row["as_of"]
    assert body["higher"] == {tf: by_tf(body)[tf]["structure"]["state"] for tf in an.HIGHER}
    assert body["model"]["available"] is False and body["model"]["reason"] == "no_model"
    assert set(body["live_record"]) == set(an.WINDOW_SECONDS)
    assert body["live_record"]["1h"] == {"settled": 0, "hits": 0, "brier": None, "scored": 0, "pending": 0,
                                         "excluded": 0, "since": None, "model_trained_at": None,
                                         "other_models": 0, "brier_reference": None, "skill": None,
                                         "skill_lo": None, "skill_hi": None, "weeks": 0, "verdict": None,
                                         "min_weeks": lp.LIVE_MIN_WEEKS, "min_scored": lp.LIVE_MIN_SCORED,
                                         "scored_hits": 0, "closes": 0, "mean_prob": None, "reached_share": None,
                                         "calibration_gap": None, "gap_lo": None, "gap_hi": None}  # fmt: skip
    assert body["last_fresh_at"] == body["updated_at"] == int(NOW)  # the feed is ok and M15 in time


def test_each_timeframe_is_exactly_core_structure_on_its_closed_candles(tmp_path):
    w = World(tmp_path)
    body = w.service.block("30m")
    for tf in an.TIMEFRAMES:
        frame = w.chart.frames[tf]
        closed = frame[frame["closed"]].reset_index(drop=True)[["time", "open", "high", "low", "close"]]
        step = cd.timeframe_seconds(tf)
        as_of = int(closed["time"].iloc[-1]) + step
        swings = st.find_swings(closed, k=2, tf_seconds=step)
        atr = ind.atr(closed["high"], closed["low"], closed["close"], 14)
        zones = st.find_zones(closed, swings, atr, as_of, tf, step, max_zones=12)
        row = by_tf(body)[tf]
        assert row["structure"]["state"] == st.structure_at(swings, as_of).state
        assert row["zones"] == an.plain([z.to_dict() for z in zones])
        support, resistance = st.nearest(zones, w.feed.price)
        assert row["support"] == an.plain(support)
        assert row["resistance"] == an.plain(resistance)


def test_a_forming_or_unconfirmed_candle_never_counts(tmp_path):
    chart = FakeChart(frames())
    m15 = chart.frames["M15"]
    m15.loc[m15.index[-1], "high"] = LEVEL + 5000.0  # the forming candle: a wild high that must not show
    m15.loc[m15.index[-2], "closed"] = False  # closed by the next candle, final values not confirmed yet
    w = World(tmp_path, chart, price=float(m15["close"].iloc[-3]))
    body = strict(w.service.block("30m"))
    row = by_tf(body)["M15"]
    assert row["candles"] == len(m15) - 2
    assert row["as_of"] == int(m15["time"].iloc[-3]) + 900
    for zone in row["zones"]:
        assert zone["high"] < LEVEL + 1000 and zone["known_at"] <= row["as_of"]
    # The newest confirmed candle closed 15.5 minutes ago: too long ago for a set of its own.
    assert body["targets"] is None
    # Ten seconds after that candle's close its set is made, from the confirmed candles only.
    w = World(tmp_path / "early", chart, price=float(m15["close"].iloc[-3]))
    w.feed.clock = row["as_of"] + 10.0
    targets = strict(w.service.block("30m"))["targets"]
    assert targets["candle_time"] == int(m15["time"].iloc[-3]) and targets["computed_at"] == row["as_of"] + 10
    assert targets["up"]["price"] < LEVEL + 1000


def test_too_few_candles_and_lengths_the_source_cannot_give_are_listed_with_the_reason(tmp_path):
    chart = FakeChart(frames(M1=0, D1=60))
    w = World(tmp_path, chart)
    body = strict(w.service.block("30m"))
    rows = by_tf(body)
    assert rows["M1"]["supported"] is False and rows["M1"]["reason"] == an.NOT_AVAILABLE
    assert rows["M1"]["candles"] == 0 and rows["M1"]["zones"] == [] and rows["M1"]["support"] is None
    assert rows["M1"]["reason_mn"] == an.REASON_MN[an.NOT_AVAILABLE]
    assert rows["D1"]["supported"] is False and rows["D1"]["reason"] == an.TOO_FEW and rows["D1"]["candles"] == 60
    assert rows["D1"]["structure"]["state"] == st.INSUFFICIENT and rows["D1"]["structure"]["reason_mn"]
    assert body["higher"]["D1"] is None
    assert body["status"] == "ready"  # the M15 levels are there
    assert "M1" not in chart.calls  # a length off the source's menu is never asked for


def test_a_timeframe_is_analysed_on_its_candles_after_the_newest_hole_only(tmp_path):
    chart = FakeChart(frames())
    h1 = chart.frames["H1"]
    chart.frames["H1"] = h1.drop(index=h1.index[-61]).reset_index(drop=True)  # 59 closed candles after the hole
    m15 = chart.frames["M15"]
    chart.frames["M15"] = m15.drop(index=m15.index[-151]).reset_index(drop=True)  # 149 after it
    w = World(tmp_path, chart)
    body = strict(w.service.block("1h"))
    h1_row, m15_row = by_tf(body)["H1"], by_tf(body)["M15"]
    assert h1_row["supported"] is False and h1_row["reason"] == an.HOLE and h1_row["candles"] == 59
    assert h1_row["gaps"] == 1 and h1_row["reason_mn"] == an.REASON_MN[an.HOLE]
    assert m15_row["supported"] and m15_row["candles"] == 149 and m15_row["gaps"] == 1
    run = chart.frames["M15"].iloc[-150:-1].reset_index(drop=True)[["time", "open", "high", "low", "close"]]
    swings = st.find_swings(run, k=2, tf_seconds=900)
    atr = ind.atr(run["high"], run["low"], run["close"], 14)
    zones = st.find_zones(run, swings, atr, m15_row["as_of"], "M15", 900, max_zones=12)
    assert m15_row["zones"] == an.plain([z.to_dict() for z in zones])
    assert body["targets"]["atr"] == pytest.approx(float(atr.iloc[-1]))
    for zone in m15_row["zones"]:
        assert zone["swing_time"] >= int(run["time"].iloc[0])  # nothing from before the hole


def test_too_few_m15_candles_after_a_hole_means_no_targets(tmp_path):
    chart = FakeChart(frames())
    m15 = chart.frames["M15"]
    chart.frames["M15"] = m15.drop(index=m15.index[-41]).reset_index(drop=True)
    w = World(tmp_path, chart)
    body = strict(w.service.block("1h"))
    assert body["status"] == "insufficient" and body["targets"] is None
    assert by_tf(body)["M15"]["reason"] == an.HOLE


def test_a_length_the_store_refuses_is_not_available_and_not_asked_on_every_check(tmp_path):
    chart = FakeChart(frames())
    chart.refused = {"H4"}
    w = World(tmp_path, chart)
    row = by_tf(w.service.block("30m"))["H4"]
    assert row["supported"] is False and row["reason"] == an.NOT_AVAILABLE
    chart.calls.clear()
    for _ in range(3):
        assert by_tf(w.check(6.0))["H4"]["reason"] == an.NOT_AVAILABLE
    assert "H4" not in chart.calls


def test_conflict_between_the_higher_and_the_short_structure():
    text = an.conflict_text({"H1": "up", "M5": "down"})
    assert text == "H1 өсөх бүтэцтэй, M5 дээр богино хугацааны бууралт үргэлжилж байна"
    assert an.conflict_text({"H1": "down", "M5": None, "M15": "up"}) == (
        "H1 буурах бүтэцтэй, M15 дээр богино хугацааны өсөлт үргэлжилж байна"
    )
    assert an.conflict_text({"H1": "sideways", "H4": "up", "M5": "down"}).startswith("H4 өсөх")
    assert an.conflict_text({"H1": "up", "M5": "sideways", "M15": "down"}) is None  # M5 decides
    assert an.conflict_text({"H1": "up", "M5": "up"}) is None
    assert an.conflict_text({"H1": None, "H4": None, "M5": "down"}) is None


# --- targets -------------------------------------------------------------------------------------------------


def test_targets_are_the_nearest_m15_levels_with_distances(tmp_path):
    w = World(tmp_path)
    body = strict(w.service.block("4h"))
    targets = body["targets"]
    assert set(targets) == TARGET_KEYS and targets["window"] == "4h"
    m15 = w.chart.frames["M15"]
    closed = m15[m15["closed"]].reset_index(drop=True)[["time", "open", "high", "low", "close"]]
    as_of = int(closed["time"].iloc[-1]) + 900
    swings = st.find_swings(closed, k=2, tf_seconds=900)
    atr = ind.atr(closed["high"], closed["low"], closed["close"], 14)
    zones = st.find_zones(closed, swings, atr, as_of, "M15", 900, max_zones=12)
    upper, lower = st.levels_at(swings, zones, as_of, w.feed.price, candles=closed, tf_seconds=900)  # untaken swings only
    assert upper is not None and lower is not None, "the synthetic wave has levels on both sides"
    price = float(closed["close"].iloc[-1])  # the M15 close: the trainer's price (the World's feed shows it too)
    assert targets["computed_at"] == NOW and targets["price_at_computation"] == pytest.approx(price)
    assert targets["price_live"] == pytest.approx(w.feed.price)
    assert targets["candle_time"] == int(closed["time"].iloc[-1]) and targets["levels_as_of"] == as_of
    assert targets["window_start"] == as_of == NOON and targets["window_end"] == NOON + 14400  # the trainer's window
    assert targets["expired"] is False
    assert targets["atr"] == pytest.approx(float(atr.iloc[-1]))
    assert targets["logged"] is False  # the feed is not running
    for side, level in (("up", upper), ("down", lower)):
        item = targets[side]
        assert set(item) == SIDE_KEYS
        assert item["price"] == pytest.approx(level.price) and item["kind"] == level.kind
        assert item["label_mn"] == level.label_mn and item["known_at"] == level.known_at <= as_of
        assert item["distance_usd"] == pytest.approx(abs(level.price - price), abs=0.006)
        assert item["distance_pct"] == pytest.approx(abs(level.price - price) / price * 100, abs=0.0006)
        assert item["x"] == pytest.approx(abs(level.price - price) / float(atr.iloc[-1]), abs=0.0006)
        # No model file: no percentage, said in the page's words.
        assert item["prob"] is None and item["shown"] is False and item["reason"] == "insufficient"
        assert item["why"] == "no_model" and item["reason_mn"] == "Магадлал тооцоход өгөгдөл хүрэлцээгүй"
    assert targets["up"]["price"] > price > targets["down"]["price"]


def test_targets_are_fixed_until_the_next_m15_close(tmp_path):
    w = World(tmp_path)
    first = w.check()["targets"]
    # The price moves and a minute passes (a new M1 candle that reaches neither level): the set stays exactly as
    # computed. (A minute that reaches a level decides that side: test_a_reached_target_shows_when_not_a_percentage.)
    w.feed.price += 3.0
    m1 = w.chart.frames["M1"]
    quiet = flat_minutes(NOON, 2, first["price_at_computation"], closed_until=NOON + 60)  # noon closed, the next forming
    w.chart.frames["M1"] = pd.concat([m1[m1["time"] < NOON], quiet], ignore_index=True)
    body = w.check(60.0)
    assert body["targets"] == first
    assert body["price"] == pytest.approx(w.feed.price)  # the zones are judged against the newest price
    assert by_tf(body)["M1"]["as_of"] == NOON + 60
    # The next M15 candle closes: a new set, from the new candle and the price at that moment.
    w.chart.frames["M15"] = wave("M15", 301, now=NOON + 900 + 5, seed=3)
    w.later(900.0 - 60.0 - 30.0 + 5.0)
    body = w.check()
    assert body["targets"]["candle_time"] == NOON and body["targets"]["computed_at"] == NOON + 905
    m15 = w.chart.frames["M15"]
    assert body["targets"]["price_at_computation"] == pytest.approx(float(m15.loc[m15["closed"], "close"].iloc[-1]))
    assert body["targets"]["price_live"] == pytest.approx(w.feed.price)  # shown beside it, never used


def test_a_close_the_store_lists_a_moment_late_gets_its_set_at_once_not_minutes_later(tmp_path):
    w = World(tmp_path)
    assert w.check()["targets"]["candle_time"] == NOON - 900
    # The next M15 candle has closed, but the store does not list it as closed yet (the feed polls every 2 s,
    # a stream-closed bar waits for REST): asked, nothing newer.
    w.later(NOON + 905 - w.feed.clock)
    w.chart.calls.clear()
    body = w.check()
    assert "M15" in w.chart.calls and body["targets"]["candle_time"] == NOON - 900
    # Listed on the next check: asked again at once (not after a 225 s backoff), and its set is made then.
    w.chart.frames["M15"] = wave("M15", 301, now=NOON + 905, seed=3)
    w.chart.calls.clear()
    body = w.check(5.0)
    assert "M15" in w.chart.calls
    assert body["targets"]["candle_time"] == NOON and body["targets"]["computed_at"] == NOON + 910
    assert body["targets"]["levels_as_of"] == NOON + 900 and body["status"] == "ready"


def test_an_overdue_m15_candle_makes_the_answer_stale(tmp_path):
    w = World(tmp_path)
    assert w.check()["status"] == "ready"
    w.later(NOON + 900 + an.GRACE_SECONDS - 5 - w.feed.clock)  # the next close is due, within its grace
    body = w.check()
    assert body["status"] == "ready" and not by_tf(body)["M15"]["stale"]
    body = w.check(10.0)  # still not listed GRACE_SECONDS after it closed
    assert body["status"] == "stale" and by_tf(body)["M15"]["stale"] is True
    assert body["targets"]["candle_time"] == NOON - 900  # the shown set stays, with its own time


def test_a_set_is_made_only_soon_after_its_close(tmp_path):
    w = World(tmp_path)
    first = w.check()["targets"]
    # The next candle closes while the feed is late; it comes back two minutes later: too late for a set
    # (the model knows sets made at the close), so the shown one stays with its own time.
    w.feed.status = "late"
    w.chart.frames["M15"] = wave("M15", 301, now=NOON + 905, seed=3)
    w.later(NOON + 905 - w.feed.clock)
    assert w.check()["targets"] == first
    w.feed.status = "ok"
    body = w.check(120.0)
    assert body["status"] == "ready" and by_tf(body)["M15"]["as_of"] == NOON + 900
    assert body["targets"] == first
    # The next close makes the next set.
    w.chart.frames["M15"] = wave("M15", 302, now=NOON + 1805, seed=3)
    w.later(NOON + 1805 - w.feed.clock)
    body = w.check()
    assert body["targets"]["candle_time"] == NOON + 900 and body["targets"]["computed_at"] == NOON + 1805


def test_targets_wait_for_a_fresh_feed(tmp_path):
    w = World(tmp_path)
    w.feed.status = "late"
    body = w.check()
    assert body["status"] == "stale" and body["targets"] is None
    assert body["price"] is not None  # a late price still places the zones; it never makes targets
    w.feed.status = "down"
    body = w.check(5.0)
    assert body["price"] is None and all(row["support"] is None for row in body["timeframes"])
    w.feed.status = "ok"
    body = w.check(5.0)
    assert body["status"] == "ready" and body["targets"]["computed_at"] == NOW + 10


def test_without_enough_m15_candles_there_are_no_targets(tmp_path):
    w = World(tmp_path, FakeChart(frames(M15=80)))
    body = strict(w.service.block("1h"))
    assert body["status"] == "insufficient" and body["targets"] is None
    assert by_tf(body)["M15"]["reason"] == an.TOO_FEW


# --- the model --------------------------------------------------------------------------------------------------


def test_a_percentage_only_where_the_display_rule_allows_it(tmp_path):
    w = World(tmp_path)
    model_file(w.model_path, {"30m": 0.04, "1h": -0.02, "4h": None})
    body = strict(w.service.block("30m"))
    assert body["model"]["available"] is True and body["model"]["trained_at"] == 1_795_000_000
    assert body["model"]["metrics"]["30m"]["skill"] == pytest.approx(0.04)
    assert body["model"]["metrics"]["30m"]["bins_shown"] == lp.BIN_COUNT - 1  # the 3+ ATR bin has 30 examples
    assert body["model"]["metrics"]["1h"]["bins_shown"] == 0
    assert body["model"]["display_rule"] == {"min_bin_n": 200, "min_skill": 0.0}
    model = json.loads(w.model_path.read_text(encoding="utf-8"))
    for side in ("up", "down"):
        item = body["targets"][side]
        expected = lp.predict_detail(model, "30m", item["x"], side)
        if expected["prob"] is None:  # beyond 3 ATR: too few examples, said so
            assert item["prob"] is None and item["why"] == "few_examples" and item["reason"] == "insufficient"
        else:
            assert item["shown"] is True and item["prob"] == pytest.approx(expected["prob"])
            assert item["reason"] is None and item["reason_mn"] is None and item["n_examples"] >= 200
    # Up and down are two separate numbers: nothing forces them to add up to 100%.
    up, down = body["targets"]["up"], body["targets"]["down"]
    if up["prob"] is not None and down["prob"] is not None:
        assert up["prob"] == pytest.approx(lp.predict(model, "30m", up["x"], "up")[0])
    for window, why in (("1h", "no_skill"), ("4h", "no_skill")):
        other = strict(w.service.block(window))["targets"]
        for side in ("up", "down"):
            assert other[side]["prob"] is None and other[side]["why"] == why
            assert other[side]["reason_mn"] == an.PROB_MN


def test_a_model_that_does_not_fit_is_not_used_and_a_new_file_is_read(tmp_path):
    w = World(tmp_path)
    w.model_path.write_text("{not json", encoding="utf-8")
    body = w.check()
    assert body["model"]["available"] is False and body["model"]["reason"] == "invalid_model"
    model_file(w.model_path, {"30m": 0.1, "1h": 0.1, "4h": 0.1}, tf_for_levels="H1")
    assert w.check(6.0)["model"]["reason"] == "invalid_model"  # levels of another timeframe
    model_file(w.model_path, {"30m": 0.1, "1h": 0.1, "4h": 0.1}, source={"source": "other", "symbol": "XAUTEST"})
    assert w.check(6.0)["model"]["reason"] == "invalid_model"  # fitted on another feed
    model_file(w.model_path, {"30m": 0.1, "1h": 0.1, "4h": 0.1}, level_rule="all-swings/0")
    assert w.check(6.0)["model"]["reason"] == "invalid_model"  # another level rule (e.g. swings already reached)
    model_file(w.model_path, {"30m": 0.1, "1h": 0.1, "4h": 0.1}, lookback=3000)
    assert w.check(6.0)["model"]["reason"] == "invalid_model"  # levels from another window of candles
    model_file(w.model_path, {"30m": 0.1, "1h": 0.1, "4h": 0.1}, version=1)
    assert w.check(6.0)["model"]["reason"] == "invalid_model"  # an older model version
    model_file(w.model_path, {"30m": 0.1, "1h": 0.1, "4h": 0.1}, source={"source": "fake", "symbol": "XAUTEST"})
    body = w.check(6.0)
    assert body["model"]["available"] is True
    # The targets of this M15 candle were made before: they keep the probabilities they had.
    assert body["targets"]["up"]["prob"] is None and body["targets"]["up"]["why"] == "no_model"


# --- the prediction log ------------------------------------------------------------------------------------------


def test_nothing_is_written_unless_the_live_feed_runs(tmp_path):
    w = World(tmp_path)
    for _ in range(3):
        assert w.check(6.0)["targets"]["logged"] is False
    assert not w.log_path.exists()


def test_each_set_is_written_once_per_m15_candle_and_window(tmp_path):
    w = World(tmp_path)
    w.feed.running = True
    body = w.check()
    assert body["targets"]["logged"] is True
    rows = w.rows()
    assert len(rows) == 6 and {(r["window_name"], r["side"]) for r in rows} == {
        (window, side) for window in an.WINDOW_SECONDS for side in ("up", "down")
    }
    first = rows[0]
    assert first["source"] == "fake" and first["symbol"] == "XAUTEST" and first["status"] == "pending"
    assert first["computed_at"] == NOW and first["window_start"] == NOON and first["prob"] is None
    assert first["price"] == pytest.approx(body["targets"]["price_at_computation"])  # the M15 close
    assert first["candle_time"] == body["targets"]["candle_time"]
    assert body["live_record"]["30m"]["pending"] == 2
    for _ in range(4):  # checks within the same M15 candle write nothing more
        w.feed.price += 1.0
        w.check(6.0)
    assert len(w.rows()) == 6
    w.chart.frames["M15"] = wave("M15", 301, now=NOON + 905, seed=3)
    w.later(NOON + 905 - w.feed.clock)
    body = w.check()
    assert len(w.rows()) == 12 and body["targets"]["candle_time"] == NOON


def test_after_a_restart_the_stored_set_of_the_candle_is_shown(tmp_path):
    w = World(tmp_path)
    w.feed.running = True
    before = w.check()["targets"]
    w.service.close()
    w.feed.price += 4.0  # the price has moved since: a new computation would differ
    w.later(120.0)
    w.service = w.make()
    after = w.service.block("30m")["targets"]
    assert after == before
    assert len(w.rows()) == 6


def test_settled_from_m1_candles_of_the_window(tmp_path):
    w = World(tmp_path)
    model_file(w.model_path, {"30m": 0.05, "1h": 0.05, "4h": 0.05}, few_last_bin=False)
    w.feed.running = True
    body = w.check()
    sets = {window: w.service.block(window)["targets"] for window in an.WINDOW_SECONDS}
    up, down = sets["30m"]["up"]["price"], sets["30m"]["down"]["price"]
    price = sets["30m"]["price_at_computation"]
    start = sets["30m"]["window_start"]
    assert sets["30m"]["up"]["shown"] and sets["30m"]["down"]["shown"]
    old = w.chart.frames["M1"]
    old = old[old["time"] < NOON]
    # Quiet minutes from noon on; one candle 10 minutes into the window reaches the level above.
    minutes = flat_minutes(NOON, 1 + 30 + 2, price)
    minutes.loc[11, "high"] = up + 0.01
    w.chart.frames["M1"] = pd.concat([old, minutes], ignore_index=True)
    w.chart.frames["M1"].loc[w.chart.frames["M1"].index[-1], "closed"] = False
    w.later(start + 1800 + 70 - w.feed.clock)
    body = w.check()
    rows = {(r["window_name"], r["side"]): r for r in w.rows()}
    assert rows[("30m", "up")]["status"] == "hit" and rows[("30m", "down")]["status"] == "miss"
    assert rows[("1h", "up")]["status"] == "pending" and rows[("4h", "down")]["status"] == "pending"
    record = body["live_record"]["30m"]
    assert record["settled"] == 2 and record["hits"] == 1 and record["scored"] == 2 and record["pending"] == 0
    p_up, p_down = sets["30m"]["up"]["prob"], sets["30m"]["down"]["prob"]
    assert record["brier"] == pytest.approx(((p_up - 1.0) ** 2 + p_down**2) / 2, abs=1e-6)
    # Against the model's own base rate (its walk-forward reference): the live skill, one week, no verdict yet.
    c = json.loads(w.model_path.read_text(encoding="utf-8"))["windows"]["30m"]["climatology"]
    assert record["brier_reference"] == pytest.approx(((c - 1.0) ** 2 + c**2) / 2, abs=1e-6)
    assert record["skill"] == pytest.approx(1 - record["brier"] / record["brier_reference"], abs=1e-5)
    assert record["weeks"] == 1 and record["skill_lo"] is None and record["verdict"] is None
    assert body["live_record"]["1h"]["pending"] == 2
    # The 1 h window has a missing minute: excluded, nothing guessed. Settled rows never change again.
    later = flat_minutes(NOON + 33 * 60, 40, price)
    later = later[later["time"] != NOON + 45 * 60]
    w.chart.frames["M1"] = pd.concat([old, minutes.assign(closed=True), later], ignore_index=True)
    w.chart.frames["M1"].loc[w.chart.frames["M1"].index[-1], "closed"] = False
    w.later(start + 3600 + 70 - w.feed.clock)
    body = w.check()
    rows = {(r["window_name"], r["side"]): r for r in w.rows()}
    assert rows[("1h", "up")]["status"] == "excluded" and rows[("1h", "up")]["settle_reason"] == "gap"
    assert rows[("30m", "up")]["status"] == "hit"
    assert body["live_record"]["1h"] == {**body["live_record"]["1h"], "settled": 0, "excluded": 2}
    assert down < price < up


def test_after_a_restart_every_window_of_the_candle_is_shown_as_it_was_market_closed_ones_too(tmp_path):
    evening = NOON + 8 * 3600 + 30 * 60 + 30  # Monday 20:30:30 UTC: the 4 h window runs into the daily break
    chart = FakeChart({tf: wave(tf, n, now=evening, seed=i + 1) for i, (tf, n) in enumerate(
        {"M1": 400, "M5": 300, "M15": 300, "M30": 300, "H1": 300, "H4": 200, "D1": 150}.items())})
    w = World(tmp_path, chart)
    w.feed.clock = float(evening)
    w.feed.running = True
    before = {window: w.service.block(window)["targets"] for window in an.WINDOW_SECONDS}
    assert before["4h"]["market_open"] is False and before["4h"]["logged"] is False
    assert before["4h"]["up"]["reason"] == an.MARKET_CLOSED
    assert before["30m"]["logged"] is True and before["1h"]["logged"] is True
    assert {(r["window_name"], r["side"]) for r in w.rows()} == {
        (window, side) for window in ("30m", "1h") for side in ("up", "down")}  # the record: open windows only
    w.service.close()
    w.feed.price += 4.0  # the price has moved since: a new computation would differ
    w.later(120.0)
    w.service = w.make()
    after = {window: w.service.block(window)["targets"] for window in an.WINDOW_SECONDS}
    assert after == before  # every window, the market-closed one too: never a second set for one candle
    assert len(w.rows()) == 4


def test_the_live_record_is_the_current_models_own(tmp_path):
    w = World(tmp_path)
    model_file(w.model_path, {"30m": 0.05, "1h": 0.05, "4h": 0.05}, few_last_bin=False)
    w.feed.running = True
    sets = w.check()["targets"]
    price, start = sets["price_at_computation"], sets["window_start"]
    old = w.chart.frames["M1"]
    w.chart.frames["M1"] = pd.concat([old[old["time"] < NOON], flat_minutes(NOON, 1 + 30 + 2, price)], ignore_index=True)
    w.later(start + 1800 + 70 - w.feed.clock)
    record = w.check()["live_record"]["30m"]
    assert record["settled"] == 2 and record["model_trained_at"] == 1_795_000_000 and record["other_models"] == 0
    # A retrained model starts a record of its own: the old rows are counted apart, never blended in.
    model_file(w.model_path, {"30m": 0.05, "1h": 0.05, "4h": 0.05}, few_last_bin=False, trained_at=1_795_000_777)
    record = w.check(6.0)["live_record"]["30m"]
    assert record["model_trained_at"] == 1_795_000_777
    assert (record["settled"], record["pending"], record["brier"], record["since"]) == (0, 0, None, None)
    assert record["other_models"] == 2


def test_a_window_whose_m1_candles_are_gone_is_excluded(tmp_path):
    w = World(tmp_path)
    w.feed.running = True
    w.check()
    # A day and more later, the kept M1 candles begin after the windows did.
    w.chart.frames["M1"] = wave("M1", 400, now=NOW + 2 * 86400, seed=9)
    w.chart.frames["M15"] = wave("M15", 300, now=NOW + 2 * 86400, seed=3)
    w.later(2 * 86400)
    body = w.check()
    statuses = {(r["status"], r["settle_reason"]) for r in w.rows() if r["candle_time"] < NOON}
    assert statuses == {("excluded", "no_m1")}
    assert body["live_record"]["4h"]["excluded"] == 2 and body["live_record"]["4h"]["settled"] == 0


# --- speed: checks cost nothing when nothing is due ------------------------------------------------------------


def test_a_timeframe_is_asked_only_when_its_next_candle_is_due_and_worked_out_only_when_it_changed(
    tmp_path, monkeypatch
):
    w = World(tmp_path)
    worked: list[int] = []
    find = st.find_swings
    monkeypatch.setattr(st, "find_swings", lambda candles, **kw: worked.append(len(candles)) or find(candles, **kw))
    w.service.refresh()
    assert sorted(w.chart.calls) == sorted(an.TIMEFRAMES) and len(worked) == len(an.TIMEFRAMES)
    w.chart.calls.clear()
    worked.clear()
    w.check(5.0)
    assert w.chart.calls == [] and worked == []  # nothing is due: no request, no work
    w.chart.frames["M1"] = wave("M1", 400, now=NOW + 60, seed=1)
    w.check(55.0)
    assert w.chart.calls == ["M1"] and len(worked) == 1  # only the minute candle closed
    w.chart.calls.clear()
    w.check(60.0)  # due again, but the store lists nothing newer: asked, not worked out
    assert w.chart.calls == ["M1"] and len(worked) == 1
    # It may list the closed candle a moment late: asked on every check for GRACE_SECONDS after it was due ...
    for _ in range(int(an.GRACE_SECONDS // 5) - 6):
        w.chart.calls.clear()
        w.check(5.0)
        assert w.chart.calls == ["M1"] and len(worked) == 1
    w.chart.calls.clear()
    body = w.check(30.0)  # ... then less often, and the row says that its newest candle is overdue
    assert w.chart.calls == ["M1"] and by_tf(body)["M1"]["stale"] is True and not by_tf(body)["M15"]["stale"]
    w.chart.calls.clear()
    w.check(5.0)
    assert w.chart.calls == []  # it waits a little before asking again


def test_the_answer_bytes_are_made_once_per_check_window_and_status(tmp_path):
    w = World(tmp_path)
    first = w.service.payload("1h")
    assert w.service.payload("1h") is first
    assert json.loads(first) == strict(w.service.block("1h"))
    assert w.service.payload("4h") is not first and json.loads(w.service.payload("4h"))["window"] == "4h"
    with pytest.raises(ValueError):
        w.service.payload("2h")


def test_with_the_thread_a_request_only_reads(tmp_path):
    w = World(tmp_path)
    w.service.refresh()
    w.service.running = True  # as while ``run`` works
    w.chart.calls.clear()
    w.later(3600.0)
    w.service.block("1h")
    assert w.chart.calls == []
    assert w.service.block("1h")["status"] == "stale"  # but a last check this old is said


# --- failures ----------------------------------------------------------------------------------------------------


def test_a_failure_keeps_the_last_answer_and_without_one_nothing_is_made_up(tmp_path):
    chart = FakeChart(frames())
    chart.broken = RuntimeError("bug")
    w = World(tmp_path, chart)
    with pytest.raises(an.AnalysisUnavailable):
        w.service.block("1h")
    chart.broken = None
    good = w.check(6.0)
    assert good["status"] == "ready"
    chart.broken = RuntimeError("bug")
    w.chart.frames["M1"] = wave("M1", 400, now=NOW + 120, seed=1)
    body = w.check(120.0)
    assert body["status"] == "stale" and body["targets"] == good["targets"]
    assert body["timeframes"] == good["timeframes"]


def test_a_source_without_m15_candles_is_an_error_and_a_later_outage_is_stale(tmp_path):
    chart = FakeChart(frames())
    chart.unavailable = {"M15"}
    w = World(tmp_path, chart)
    body = strict(w.service.block("1h"))
    assert body["status"] == "error" and body["targets"] is None
    assert by_tf(body)["M15"]["reason"] == an.UNAVAILABLE and by_tf(body)["M15"]["supported"] is False
    chart.unavailable = set()
    assert w.check(6.0)["status"] == "ready"
    chart.unavailable = {"M15", "H1"}
    w.later(1800.0)
    body = w.check()
    assert body["status"] == "stale" and by_tf(body)["M15"]["stale"] is True and by_tf(body)["M15"]["supported"]
    assert by_tf(body)["H1"]["stale"] is True


def test_one_timeframe_failing_to_compute_leaves_the_others(tmp_path, monkeypatch):
    w = World(tmp_path)
    find = st.find_swings

    def failing(candles: pd.DataFrame, **options: Any) -> list[st.Swing]:
        if options.get("tf_seconds") == 3600:
            raise ArithmeticError("broken H1")
        return find(candles, **options)

    monkeypatch.setattr(st, "find_swings", failing)
    body = strict(w.service.block("1h"))
    assert by_tf(body)["H1"]["reason"] == an.FAILED and by_tf(body)["H1"]["supported"] is False
    assert body["higher"]["H1"] is None and by_tf(body)["M15"]["supported"] and body["status"] == "ready"


# --- the route ---------------------------------------------------------------------------------------------------


def test_the_route_needs_a_session_checks_the_window_and_answers_strict_json(site, tmp_path):
    s = site(levelprob_model_path=str(tmp_path / "model.json"), level_predictions_path=str(tmp_path / "pred.db"))
    s.load()
    assert s.visitor().get("/api/analysis").status_code == 401
    member = s.member()
    response = member.get("/api/analysis", params={"window": "4h"})
    assert response.status_code == 200 and response.headers["content-type"].startswith("application/json")
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert set(body) == ANSWER_KEYS and body["window"] == "4h"
    assert body["source"] == {"source": "fake", "symbol": "XAUTEST"}
    assert body["status"] in ("ready", "stale")
    rows = by_tf(body)
    assert rows["M1"]["reason"] == an.NOT_AVAILABLE and rows["M5"]["reason"] == an.NOT_AVAILABLE  # built from M15 only
    assert rows["M15"]["supported"] and rows["M15"]["candles"] >= 100
    assert member.get("/api/analysis").json()["window"] == "1h"
    assert member.get("/api/analysis", params={"window": "2h"}).status_code == 422
    assert not (tmp_path / "pred.db").exists()  # the feed's loop is not running in this app


def test_a_failed_analysis_is_503_and_costs_no_other_route(site, tmp_path, monkeypatch):
    s = site(levelprob_model_path=str(tmp_path / "model.json"), level_predictions_path=str(tmp_path / "pred.db"))
    s.load()

    def broken(window: str) -> bytes:
        raise an.AnalysisUnavailable("nothing yet")

    monkeypatch.setattr(s.app.state.analysis, "payload", broken)
    member = s.member()
    response = member.get("/api/analysis")
    assert response.status_code == 503 and response.json() == {"detail": {"code": "analysis_unavailable"}}
    assert response.headers["retry-after"] == "10"
    assert member.get("/api/state").status_code == 200
    assert member.get("/api/candles", params={"timeframe": "M15", "limit": 10}).status_code == 200


# --- review 2026-12-07, round 2 ------------------------------------------------------------------------------


def test_a_set_made_after_the_close_settles_on_the_trainers_minutes_and_price(tmp_path):
    # The live label must be the training label: levels, price and window of the trainer's example at t = the close,
    # although the set is made a few seconds later and the price has moved since.
    from backend.scripts import train_levelprob as tl

    w = World(tmp_path)
    model_file(w.model_path, {"30m": 0.05, "1h": 0.05, "4h": 0.05}, few_last_bin=False)
    w.feed.running = True
    w.chart.frames["M15"] = wave("M15", 301, now=NOON + 905, seed=3)
    m15 = w.chart.frames["M15"]
    closed = m15[m15["closed"]].reset_index(drop=True)[["time", "open", "high", "low", "close"]]
    close = float(closed["close"].iloc[-1])
    w.feed.price = close + 1.7
    w.later(NOON + 905 - w.feed.clock)  # the set is made 5 s after the close
    w.service.refresh()
    sets = {window: strict(w.service.block(window))["targets"] for window in an.WINDOW_SECONDS}
    t = NOON + 900
    [row] = tl.decide(closed, [(0, len(closed) - 1)])  # the trainer's own levels for this close
    decision = dict(zip(tl.DECISION_COLUMNS, row))
    assert decision["t"] == t
    for window, block in sets.items():
        seconds = an.WINDOW_SECONDS[window]
        assert block["computed_at"] == NOON + 905 and block["levels_as_of"] == t
        assert (block["window_start"], block["window_end"]) == (t, t + seconds)
        assert block["market_open"] is bool(lp.open_windows(np.array([t]), seconds)[0]) is True
        assert block["price_at_computation"] == pytest.approx(decision["price"]) == pytest.approx(close)
        assert block["price_live"] == pytest.approx(close + 1.7)  # display only
        assert block["atr"] == pytest.approx(decision["atr"])
        assert block["up"]["price"] == pytest.approx(decision["upper"]) and block["down"]["price"] == pytest.approx(decision["lower"])
        assert block["up"]["x"] == pytest.approx((decision["upper"] - close) / decision["atr"], abs=0.0006)
    up, down = sets["30m"]["up"]["price"], sets["30m"]["down"]["price"]
    # The level above is reached in the minute that opens at the close (partly before the set was made), the one
    # below only in the minute that opens 30 minutes after the close: inside the 1 h window, outside the 30 min one.
    old = w.chart.frames["M1"]
    minutes = flat_minutes(t, 62, close)
    minutes.loc[0, "high"] = up + 0.01
    minutes.loc[30, "low"] = down - 0.01
    w.chart.frames["M1"] = pd.concat([old[old["time"] < t], minutes], ignore_index=True)
    w.chart.frames["M1"].loc[w.chart.frames["M1"].index[-1], "closed"] = False
    w.later(t + 3600 + 70 - w.feed.clock)
    w.check()
    live = {(r["window_name"], r["side"]): r["status"] for r in w.rows()}
    assert all(r["window_start"] == t and r["price"] == pytest.approx(close) for r in w.rows())
    # The trainer's labels for the same close on the same minutes.
    decisions = pd.DataFrame([row], columns=list(tl.DECISION_COLUMNS)).astype(tl.DECISION_DTYPES)
    m1 = w.chart.frames["M1"]
    examples, counts = tl.build_examples(decisions, m1[m1["closed"]].reset_index(drop=True))
    trained = {(e.window, e.side): ("hit" if e.hit else "miss") for e in examples.itertuples()}
    assert trained == {("30m", "up"): "hit", ("30m", "down"): "miss", ("1h", "up"): "hit", ("1h", "down"): "hit"}
    assert {key: live[key] for key in trained} == trained
    assert live[("4h", "up")] == live[("4h", "down")] == "pending"  # its minutes are not there yet (nor in training)


def test_a_set_whose_window_has_ended_is_never_shown_with_a_percentage(tmp_path):
    w = World(tmp_path)
    model_file(w.model_path, {"30m": 0.05, "1h": 0.05, "4h": 0.05}, few_last_bin=False)
    first = w.check()["targets"]
    assert first["up"]["shown"] and first["expired"] is False and first["window_end"] == NOON + 1800
    # The feed is late at the next two closes (no set), then ok again two minutes after the second: "ready", and
    # the 30 min set of the first close stays on show, but its window is over.
    w.feed.status = "late"
    for close in (NOON + 900, NOON + 1800):
        w.chart.frames["M15"] = wave("M15", 300 + (close - NOON) // 900, now=close + 5, seed=3)
        w.later(close + 5 - w.feed.clock)
        w.check()
    w.feed.status = "ok"
    body = strict(w.check(115.0))
    assert body["status"] == "ready" and body["updated_at"] == NOON + 1920
    ended = body["targets"]
    assert ended["candle_time"] == first["candle_time"] and ended["expired"] is True
    for side in ("up", "down"):
        assert ended[side]["price"] == first[side]["price"]  # the levels stay readable
        assert ended[side]["prob"] is None and ended[side]["shown"] is False
        assert ended[side]["reason"] == ended[side]["why"] == an.WINDOW_ENDED
        assert ended[side]["reason_mn"] == an.WINDOW_ENDED_MN
    hour = strict(w.service.block("1h"))["targets"]  # its window runs until NOON + 3600
    assert hour["expired"] is False and hour["up"]["shown"] is True


def test_the_model_must_be_fitted_on_the_window_the_levels_come_from(tmp_path):
    assert an.level_window(500) == 500 and an.level_window(1500) == an.level_window(3000) == an.LIMIT
    skill = {"30m": 0.1, "1h": 0.1, "4h": 0.1}
    # The feed keeps 500 candles: a model on 1500-candle levels is refused, one on 500-candle levels taken.
    w = World(tmp_path, level_window=an.level_window(500))
    model_file(w.model_path, skill, lookback=1500)
    body = w.check()
    assert body["model"]["available"] is False and body["model"]["reason"] == "invalid_model"
    model_file(w.model_path, skill, lookback=500)
    body = w.check(6.0)
    assert body["model"]["available"] is True and body["model"]["lookback"] == 500
    # The feed keeps 3000: the levels still come from the last 1500, and so must the model's.
    w.service = w.make(level_window=an.level_window(3000))
    assert w.check(6.0)["model"]["reason"] == "invalid_model"
    model_file(w.model_path, skill, lookback=1500)
    assert w.check(6.0)["model"]["available"] is True


def test_the_trainer_defaults_to_the_servers_window_without_reading_settings(monkeypatch):
    from backend.app import config
    from backend.scripts import train_levelprob as tl

    def no_settings() -> None:
        raise AssertionError("the trainer read the settings (.env)")

    monkeypatch.setattr(config, "get_settings", no_settings)
    seen: dict[str, Any] = {}
    monkeypatch.setattr(tl, "train", lambda *args, **options: seen.update(options) or 0)
    assert tl.main(["--no-report", "--workers", "1"]) == 0
    assert seen["lookback"] == tl.LOOKBACK == an.LIMIT


def test_a_stale_answer_says_when_it_was_last_fresh(tmp_path):
    w = World(tmp_path)
    good = w.check()
    assert good["status"] == "ready" and good["last_fresh_at"] == int(NOW)
    w.feed.status, w.feed.price = "down", None
    for minutes in (5, 20, 45):
        body = w.check(NOW + minutes * 60 - w.feed.clock)
        assert body["status"] == "stale" and body["updated_at"] == int(NOW) + minutes * 60
        assert body["last_fresh_at"] == int(NOW)  # never the time of the check itself
        assert body["targets"]["computed_at"] == good["targets"]["computed_at"]
    # Back: the feed is ok and the store lists the newest M15 close again.
    w.feed.status, w.feed.price = "ok", LEVEL
    w.chart.frames["M15"] = wave("M15", 303, now=NOW + 45 * 60 + 240, seed=3)
    body = w.check(240.0)  # the next ask of M15 (its backoff while nothing came)
    assert body["status"] == "ready" and body["last_fresh_at"] == body["updated_at"]


def test_no_target_set_is_shown_once_m15_is_no_longer_supported(tmp_path):
    w = World(tmp_path)
    assert w.check()["targets"] is not None
    # The next close comes with a hole 20 candles before the end: fewer than 100 closed candles after it.
    m15 = wave("M15", 301, now=NOON + 905, seed=3)
    w.chart.frames["M15"] = m15.drop(index=m15.index[-26:-21]).reset_index(drop=True)
    w.later(NOON + 905 - w.feed.clock)
    body = strict(w.check())
    assert body["status"] == "insufficient" and by_tf(body)["M15"]["reason"] == an.HOLE
    assert all(strict(w.service.block(window))["targets"] is None for window in an.WINDOW_SECONDS)
    # The next close comes without the hole: a set for it again.
    w.chart.frames["M15"] = wave("M15", 302, now=NOON + 1805, seed=3)
    w.later(NOON + 1805 - w.feed.clock)
    body = w.check()
    assert body["status"] == "ready" and body["targets"]["candle_time"] == NOON + 900


def test_the_live_skill_is_against_the_models_base_rate_with_a_week_block_interval():
    # One week: 4 rows, 1 hit, the model's squared errors sum to 0.5, base rate 0.25.
    one = an.live_skill(np.array([4.0]), np.array([1.0]), np.array([0.5]), 0.25)
    assert one["brier_reference"] == pytest.approx((3 * 0.25**2 + 0.75**2) / 4, abs=1e-6)
    assert one["skill"] == pytest.approx(1 - 0.5 / (3 * 0.25**2 + 0.75**2), abs=1e-6)
    assert one["weeks"] == 1 and one["skill_lo"] is None and one["verdict"] is None
    # Eight weeks of 250 rows: the reading rule is met; the interval resamples whole weeks and is repeatable.
    n, hits = np.full(8, 250.0), np.full(8, 100.0)  # each week's reference: 250 * 0.16 - 0.8 * 100 + 100 = 60
    squared = np.array([20.0, 30.0, 25.0, 28.0, 22.0, 26.0, 24.0, 27.0])
    good = an.live_skill(n, hits, squared, 0.4)
    assert good["skill"] == pytest.approx(1 - squared.sum() / 480.0, abs=1e-6)
    assert good["skill_lo"] < good["skill"] < good["skill_hi"] and good["skill_lo"] > 0
    assert good["verdict"] == an.VERDICT_CONFIRMED and good == an.live_skill(n, hits, squared, 0.4)
    worse = an.live_skill(n, hits, squared * 2.4, 0.4)  # no better than the base rate
    assert worse["skill_lo"] < 0 and worse["verdict"] == an.VERDICT_NOT_CONFIRMED
    # Fewer weeks or rows than the rule asks: no conclusion either way, and no interval before LIVE_MIN_WEEKS weeks
    # (with 2 to 7 week blocks a percentile bootstrap is no 95% interval; review round 2).
    assert an.live_skill(n[:7], hits[:7], squared[:7], 0.4)["verdict"] is None
    for weeks in (2, 7):
        few = an.live_skill(n[:weeks], hits[:weeks], squared[:weeks], 0.4)
        assert few["skill"] is not None and few["skill_lo"] is None and few["skill_hi"] is None and few["weeks"] == weeks
    assert an.live_skill(n - 1, hits, squared, 0.4)["verdict"] is None  # 1,992 rows
    assert (lp.LIVE_MIN_WEEKS, lp.LIVE_MIN_SCORED) == (8, 2000)


def test_the_env_example_names_the_level_paths_and_parses_to_the_defaults():
    from backend.app.config import Settings

    example = Path(__file__).resolve().parents[2] / ".env.example"
    text = example.read_text(encoding="utf-8")
    for line in ("TRADEPILOT_LEVELPROB_MODEL_PATH=data/levelprob_model.json\n",
                 "TRADEPILOT_LEVEL_PREDICTIONS_PATH=data/level_predictions.db\n",
                 "python -m backend.scripts.train_levelprob --lookback 1500"):  # fmt: skip
        assert line in text, line
    settings = Settings(_env_file=str(example))
    assert (settings.levelprob_model_path, settings.level_predictions_path) == (
        "data/levelprob_model.json", "data/level_predictions.db")
    assert an.level_window(settings.history_candles) == an.LIMIT


# --- review 2026-12-07, round 3 (the second outside review) ----------------------------------------------------


def test_a_reached_target_shows_when_instead_of_a_percentage_and_the_logged_row_stays(tmp_path):
    # Once a closed M1 candle inside the window has traded at or beyond a level, that side's outcome is decided (a
    # hit): no percentage any more, whatever is left of the window. The set itself (levels, distances) stays.
    w = World(tmp_path)
    model_file(w.model_path, {"30m": 0.05, "1h": 0.05, "4h": 0.05}, few_last_bin=False)
    w.feed.running = True
    w.service.refresh()
    first = {window: strict(w.service.block(window))["targets"] for window in an.WINDOW_SECONDS}
    for block in first.values():
        assert block["up"]["shown"] and block["down"]["shown"] and block["expired"] is False
        assert block["up"]["reached_at"] is None and block["down"]["reached_at"] is None
    up, down = first["30m"]["up"]["price"], first["30m"]["down"]["price"]
    price = first["30m"]["price_at_computation"]
    old = w.chart.frames["M1"]
    old = old[old["time"] < NOON]
    # Quiet minutes from the close (noon) on; the one that opens 4 minutes later trades through the level below.
    minutes = flat_minutes(NOON, 6, price, closed_until=NOON + 300)  # minutes 0-4 closed, minute 5 forming
    minutes.loc[4, "low"] = down - 0.01
    w.chart.frames["M1"] = pd.concat([old, minutes], ignore_index=True)
    w.later(NOON + 305 - w.feed.clock)
    w.service.refresh()
    for window in an.WINDOW_SECONDS:
        block = strict(w.service.block(window))["targets"]
        item = block["down"]
        assert item["reason"] == item["why"] == an.REACHED and item["reached_at"] == NOON + 240
        assert item["prob"] is None and item["shown"] is False and item["reason_mn"] == an.REACHED_MN
        assert item["price"] == down and item["distance_usd"] == first[window]["down"]["distance_usd"]  # the set stays
        assert block["up"] == first[window]["up"]  # not reached: its percentage stays
        assert block["expired"] is False and block["computed_at"] == first[window]["computed_at"]
    # The logged rows stay exactly as made at the close (they are scored from the close).
    rows = {(r["window_name"], r["side"]): r for r in w.rows()}
    assert rows[("30m", "down")]["prob"] == pytest.approx(first["30m"]["down"]["prob"])
    assert rows[("30m", "down")]["status"] == "pending" and len(rows) == 6
    # The 30 min window ends: the side not reached is "window_ended", the reached one keeps its time; the settlement
    # says the same (hit below, miss above).
    rest = flat_minutes(NOON + 360, 30, price)
    w.chart.frames["M1"] = pd.concat([old, minutes.assign(closed=True), rest], ignore_index=True)
    w.chart.frames["M1"].loc[w.chart.frames["M1"].index[-1], "closed"] = False
    w.later(NOON + 1800 + 70 - w.feed.clock)
    w.service.refresh()
    ended = strict(w.service.block("30m"))["targets"]
    assert ended["expired"] is True and ended["up"]["reason"] == an.WINDOW_ENDED and ended["up"]["reached_at"] is None
    assert ended["down"]["reason"] == an.REACHED and ended["down"]["reached_at"] == NOON + 240
    rows = {(r["window_name"], r["side"]): r["status"] for r in w.rows()}
    assert rows[("30m", "down")] == "hit" and rows[("30m", "up")] == "miss"
    assert up > price > down


def test_the_feeds_price_at_a_target_marks_it_reached_at_once_and_it_stays(tmp_path):
    # A minute is closed only at its end; the feed's fresh price at or beyond a level decides that side at once
    # (also at the check that makes the set: its first seconds may have traded already), timed by the price's
    # own age, and kept when the price comes back.
    from backend.scripts import train_levelprob as tl

    w = World(tmp_path)
    model_file(w.model_path, {"30m": 0.05, "1h": 0.05, "4h": 0.05}, few_last_bin=False)
    w.feed.running = True
    w.service.refresh()
    w.chart.frames["M15"] = wave("M15", 301, now=NOON + 905, seed=3)
    m15 = w.chart.frames["M15"]
    closed = m15[m15["closed"]].reset_index(drop=True)[["time", "open", "high", "low", "close"]]
    [row] = tl.decide(closed, [(0, len(closed) - 1)])
    decision = dict(zip(tl.DECISION_COLUMNS, row))
    t = NOON + 900
    # The set is made 5 s after the close with the price already through the level below, by a price 8 s old
    # (from before the close: not inside the window, so not counted yet).
    w.feed.price, w.feed.age = decision["lower"] - 0.3, 8.0
    w.later(t + 5 - w.feed.clock)
    w.service.refresh()
    made = strict(w.service.block("1h"))["targets"]
    assert made["computed_at"] == t + 5 and made["down"]["price"] == pytest.approx(decision["lower"])
    assert made["down"]["shown"] is True and made["down"]["reached_at"] is None
    # A fresh price (1 s old) 5 s later: reached, at the price's own time, in every window.
    w.feed.age = 1.0
    w.later(5.0)
    w.service.refresh()
    for window in an.WINDOW_SECONDS:
        item = strict(w.service.block(window))["targets"]["down"]
        assert item["reason"] == an.REACHED and item["reached_at"] == t + 9 and item["prob"] is None
    # The price comes back: still reached (the touch is kept). A late feed's price beyond the level above is not
    # counted (only a fresh one).
    w.feed.price, w.feed.age = decision["price"], 0.5
    w.later(5.0)
    w.service.refresh()
    w.feed.price, w.feed.status = decision["upper"] + 0.5, "late"
    w.later(5.0)
    w.service.refresh()
    block = strict(w.service.block("1h"))["targets"]
    assert block["down"]["reason"] == an.REACHED and block["down"]["reached_at"] == t + 9
    assert block["up"]["shown"] is True and block["up"]["reached_at"] is None
    # The logged rows are the set as made at the close: the probability shown then, both sides pending.
    logged = [r for r in w.rows() if r["candle_time"] == t - 900 and r["window_name"] == "1h"]
    assert {r["side"]: r["prob"] for r in logged} == {"up": pytest.approx(made["up"]["prob"]), "down": pytest.approx(made["down"]["prob"])}
    assert {r["status"] for r in logged} == {"pending"}


def test_a_model_fitted_under_other_market_hours_is_refused(tmp_path):
    # The examples are the windows open under the assumed hours (core.sessions): a model fitted on another set of
    # windows (say the broker's real hours) would be shown, hidden and logged by this server's windows.
    w = World(tmp_path)
    model_file(w.model_path, {"30m": 0.1, "1h": 0.1, "4h": 0.1},
               hours="MOT Capital real hours: closed Friday 16:00 to Sunday 17:00 New York")
    body = w.check()
    assert body["model"]["available"] is False and body["model"]["reason"] == "invalid_model"
    model_file(w.model_path, {"30m": 0.1, "1h": 0.1, "4h": 0.1}, hours=None)
    assert w.check(6.0)["model"]["reason"] == "invalid_model"  # no hours at all: refused too
    model_file(w.model_path, {"30m": 0.1, "1h": 0.1, "4h": 0.1})
    body = w.check(6.0)
    assert body["model"]["available"] is True and body["model"]["hours"] == sessions.HOURS_LABEL
    with pytest.raises(ValueError, match="market hours"):
        an.parse_model({**json.loads(w.model_path.read_text(encoding="utf-8")), "hours": "other"}, ("fake", "XAUTEST"))
