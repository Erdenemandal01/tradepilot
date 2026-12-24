"""core/volcone_now.py: the cone's model version 3, its width from the present movement (docs/prereg/2026-12-24-volcone-v3-now.md).

Every price here is invented; the owner's daily file and the server's candles are never read, looked for or needed. Where
a formula matters it is compared with a slow version written from the pre-registration's words with plain loops.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from backend.app.core import volcone as v1
from backend.app.core import volcone_daily as vd
from backend.app.core import volcone_now as vn
from backend.tests import test_guards as guards
from backend.tests.test_volcone_daily import DAY, invented, number, series, slow_percentile, slow_trading, utc, weekdays

ROOT = Path(__file__).resolve().parents[2]
FEED = ("binance", "XAUUSDT")
KEY = "a" * 64


@pytest.fixture(scope="module")
def daily() -> vd.Daily:
    """About ten years of invented rows (2,600 used), calm and stormy by turns."""
    rng = np.random.default_rng(5)
    day = weekdays(2601)
    level = np.repeat(rng.uniform(0.4, 2.0, 27), 100)[: len(day)]
    return series(day, 200 * np.exp(np.cumsum(0.01 * level * rng.standard_normal(len(day)))))


# --- slow versions, from the words of the pre-registration ----------------------------------------------------------


def slow_size(close: list[float], i: int) -> float:
    total = sum(0.94**u for u in range(74))
    return sum(0.94**m / total * abs(math.log(close[i - m] / close[i - m - 1])) for m in range(74))


def slow_band(close: list[float], n: int, late: int = 0) -> dict[str, float] | None:
    z = [math.log(close[j + 1] / close[j]) / slow_size(close, j - late) for j in range(74 + late, n)]
    if len(z) < 1000:
        return None
    s = slow_size(close, n - late)
    return {key: close[n] * math.exp(slow_percentile(z, p) * s) for key, p in vd.QUANTILES.items()}


# --- the core rules and the size ---------------------------------------------------------------------------------------


def test_the_module_keeps_the_core_rules():
    source = Path(vn.__file__).read_text(encoding="utf-8")
    assert guards.core_violations(source) == [] and guards.third_party_violations(source) == []
    assert guards.token_violations(source, guards.FORBIDDEN_TRADING_TOKENS) == []
    assert {module for module, _ in guards.imports(source) if module.startswith("backend")} == {"backend.app.core"}
    assert "сигнал" not in source.casefold()
    assert (v1.MODEL_VERSION, vd.MODEL_VERSION, vn.MODEL_VERSION) == (1, 2, 3)
    assert vn.JUDGED_UNTIL == number(dt.date(2025, 12, 31))


def test_the_size_is_the_weighted_mean_absolute_move_of_74_days(daily):
    close = daily.close.tolist()
    s = vn.sizes(daily.logc)
    assert np.isnan(s[:74]).all() and np.isfinite(s[74:]).all() and len(s) == len(daily)
    for i in (74, 75, 500, len(close) - 1):
        assert s[i] == pytest.approx(slow_size(close, i), rel=1e-12)
        assert vn.size(daily.logc[i - 74 : i + 1]) == s[i]  # one function for the file and for the feed
    # a steady 1% a day, up or down, is a size of 1%; the newest move weighs 6.1%, the last 11 half, the last 20 72%
    assert vn.size(np.cumsum([0.0] + [0.01, -0.01] * 37)) == pytest.approx(0.01)
    weights = [vn.size(np.r_[np.zeros(75 - m), np.ones(m)]) for m in range(1, 75)]  # one move of 1, m days ago
    assert weights[0] == pytest.approx(0.0606, abs=1e-4) and sum(weights) == pytest.approx(1.0)
    assert sum(weights[:11]) == pytest.approx(0.5, abs=0.01) and sum(weights[:20]) == pytest.approx(0.72, abs=0.005)
    for wrong in (np.zeros(74), np.zeros(76)):
        with pytest.raises(ValueError):
            vn.size(wrong)


def test_a_day_of_ten_average_moves_widens_the_band_one_and_a_half_times():
    quiet = np.cumsum([0.0] + [0.01, -0.01] * 37)
    after = np.r_[quiet[1:], quiet[-1] + 0.10]
    assert vn.size(after) / vn.size(quiet) == pytest.approx(1.55, abs=0.01)


# --- the walk ------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("late", [0, 60])
def test_the_walk_is_the_rule_in_words(daily, late):
    close, rows = daily.close.tolist(), vn.walk(daily, late=late)
    assert [r["row"] for r in rows] == list(range(1074 + late, len(daily) - 1))  # every row, from 1,000 samples on
    for r in (rows[0], rows[700], rows[-1]):
        n = r["row"]
        slow = slow_band(close, n, late)
        assert r["as_of"] == int(daily.day[n]) * DAY and r["size"] == pytest.approx(slow_size(close, n - late))
        assert r["edges"] == {key: pytest.approx(slow[key], rel=1e-10) for key in vd.PRICE_KEYS}
        assert r["close_price"] == close[n + 1] and r["path_high"] == daily.high[n + 1]
        assert r["inside68"] == (slow["p16"] <= close[n + 1] <= slow["p84"])
        assert r["stayed95"] == (slow["p025"] <= daily.low[n + 1] and daily.high[n + 1] <= slow["p975"])
    assert slow_band(close, 1073 + late, late) is None


def test_a_changed_future_changes_nothing(daily):
    cut = 1500
    close = daily.close.copy()
    close[cut + 1 :] *= np.exp(np.cumsum(np.full(len(close) - cut - 1, 0.03)))
    other = vd.Daily(day=daily.day, high=close * 1.01, low=close * 0.99, close=close, logc=np.log(close))
    for late in (0, 60):
        one, two = vn.walk(daily, late=late), vn.walk(other, late=late)
        until = [r["edges"] for r in one if r["row"] <= cut]
        assert until == [r["edges"] for r in two if r["row"] <= cut] and one[-1]["edges"] != two[-1]["edges"]
    assert vn.thirds(daily, [r for r in vn.walk(daily) if r["row"] <= cut]) == \
        vn.thirds(other, [r for r in vn.walk(other) if r["row"] <= cut])  # fmt: skip


def test_a_stretch_without_any_move_leaves_its_rows_out_and_keeps_its_origin():
    _, close = invented(1400, seed=3)
    close[1200:1290] = close[1200]  # 89 equal closes in a row: the size is 0 from row 1,274 (the 74th equal move) to 1,289
    flat = series(weekdays(1400), close)
    s = vn.sizes(flat.logc)
    zero = np.flatnonzero(s == 0).tolist()
    assert zero == list(range(1274, 1290))
    rows = {r["row"]: r for r in vn.walk(flat)}
    assert sorted(rows) == list(range(1074, len(flat) - 1))
    still = rows[1280]
    assert set(still["edges"].values()) == {still["close_price"]} and still["inside68"] and still["inside95"]
    moves = vn.scaled(flat.logc, s)
    assert set(zero).isdisjoint(moves.row.tolist()) and np.isfinite(moves.value).all()
    assert moves.samples(1350) == 1350 - 74 - 16


def test_the_thirds_rank_a_size_among_all_sizes_so_far(daily):
    rows, close = vn.walk(daily), daily.close.tolist()
    names = vn.thirds(daily, rows)
    for at in (0, 333, len(rows) - 1):
        n = rows[at]["row"]
        so_far = [slow_size(close, i) for i in range(74, n + 1)]
        lo, hi = slow_percentile(so_far, 1 / 3), slow_percentile(so_far, 2 / 3)
        assert names[at] == ("small" if so_far[-1] <= lo else "large" if so_far[-1] > hi else "middle")
    assert set(names) == set(vn.THIRDS)


def test_the_score_is_the_quantile_score_of_the_four_edges():
    rows = [{"edges": {"p025": 90.0, "p16": 95.0, "p50": 100.0, "p84": 105.0, "p975": 110.0}}]
    x = math.log(112 / 100)
    slow = sum(p * (x - math.log(e / 100)) for p, e in ((0.025, 90), (0.16, 95), (0.84, 105), (0.975, 110)))
    assert vn.scores(rows, np.array([x]), np.array([100.0]))[0] == pytest.approx(slow)
    x = math.log(94 / 100)
    slow = 0.025 * (x - math.log(0.90)) + 0.84 * (math.log(0.95) - x) + 0.16 * (math.log(1.05) - x) + 0.025 * (math.log(1.10) - x)
    assert vn.scores(rows, np.array([x]), np.array([100.0]))[0] == pytest.approx(slow)


def test_the_interval_draws_whole_years_anew_each_time():
    years = np.repeat(np.arange(1980, 2020), 10)  # 40 uneven years: another seed or fewer draws give other figures
    top, bottom = np.random.default_rng(3).random(400), np.ones(400)
    sums = top.reshape(40, 10).sum(axis=1)
    pick = np.random.default_rng(20261224).integers(0, 40, (2000, 40))
    want = np.percentile(sums[pick].sum(axis=1) / 400, [2.5, 97.5])
    assert vn.year_interval(years, top, bottom) == (pytest.approx(want[0]), pytest.approx(want[1]))
    order = np.random.default_rng(1).permutation(400)
    assert vn.year_interval(years[order], top[order], bottom) == pytest.approx(vn.year_interval(years, top, bottom))


def test_evaluate_judges_to_2025_and_prints_2026_apart(monkeypatch):
    # invented rows of 2014 to 2026 (version 2's ten-year window needs ten years): the module's own dates decide
    monkeypatch.setattr(vd, "MIN_SAMPLES", 200)
    monkeypatch.setattr(vd, "MIN_SEPARATE", 50)
    monkeypatch.setattr(vn, "MIN_SAMPLES", 200)
    day = weekdays(3360, dt.date(2014, 1, 2))
    rng = np.random.default_rng(8)
    close = 100 * np.exp(np.cumsum(0.01 * np.exp(np.sin(np.arange(3360) / 80)) * rng.standard_normal(3360)))
    rows = vd.Daily(day=day, high=close * 1.004, low=close * 0.996, close=close, logc=np.log(close))
    out, detail = vn.evaluate(rows)
    walk, recent = out["walk"], out["recent"]
    assert recent["n"] == sum(d > vn.JUDGED_UNTIL for d in day[:-1]) > 100 and recent["since"] // DAY > vn.JUDGED_UNTIL
    assert walk["n"] + recent["n"] == len(detail["walk"]) and walk["last"] // DAY == number(dt.date(2025, 12, 31))
    assert sum(c["n"] for c in walk["sizes"].values()) == walk["n"] == sum(c["n"] for c in walk["by_year"].values())
    assert walk["blocks"] == len(walk["by_year"]) and list(walk["by_year"]) == sorted(walk["by_year"])
    assert walk["rivals"]["late"]["n"] == walk["n"] - 60 and walk["rivals"]["all"]["n"] == walk["n"]
    assert 0 < walk["rivals"]["10y"]["n"] < walk["n"]
    assert out["verdict"]["failed"] == vn.failed_conditions(walk)
    s = vn.sizes(rows.logc)
    assert out["usual"] == float(np.median(s[74:]))
    # the ratio against version 2 worked out by hand on the joint origins
    mine = {r["as_of"]: r for r in detail["walk"] if r["as_of"] // DAY <= vn.JUDGED_UNTIL}
    top = bottom = 0.0
    at = {int(d) * DAY: i for i, d in enumerate(day)}
    for theirs in detail["older"]["all"]:
        if theirs["as_of"] in mine:
            i = at[theirs["as_of"]]
            move = np.array([rows.logc[i + 1] - rows.logc[i]])
            top += vn.scores([mine[theirs["as_of"]]], move, rows.close[[i]])[0]
            bottom += vn.scores([theirs], move, rows.close[[i]])[0]
    assert walk["rivals"]["all"]["ratio"] == pytest.approx(top / bottom, rel=1e-9)
    # the intervals of conditions 1 and 4: the judged rows only, whole calendar years drawn
    for band in ("68", "95"):
        inside = [float(r["inside" + band]) for r in mine.values()]
        want = vn.year_interval([vd.year_of(t) for t in mine], inside, np.ones(len(mine)))
        assert walk["interval" + band] == pytest.approx(list(want))
    for name, theirs in (("all", detail["older"]["all"]), ("10y", detail["older"]["10y"]), ("late", detail["late"])):
        both = [r for r in theirs if r["as_of"] in mine]
        rows_at = np.array([at[r["as_of"]] for r in both])
        moves, anchors = rows.logc[rows_at + 1] - rows.logc[rows_at], rows.close[rows_at]
        a, b = vn.scores([mine[r["as_of"]] for r in both], moves, anchors), vn.scores(both, moves, anchors)
        want = vn.year_interval([vd.year_of(r["as_of"]) for r in both], a, b)
        assert walk["rivals"][name]["interval"] == pytest.approx(list(want)) and walk["rivals"][name]["n"] == len(both)
    json.dumps(out, allow_nan=False)


def test_the_expected_origins_follow_from_the_registered_row_count():
    # 13,387 usable rows (the pre-registration, section 2): the first origin has 1,000 scaled moves before it
    rows = 13387
    assert vn.EXPECTED["first_row"] == 74 + 1000 and vn.EXPECTED["origins"] == rows - 1 - 1074
    assert vn.EXPECTED["origins"] - vn.EXPECTED["judged"] == 253 and vn.EXPECTED["late"] == vn.EXPECTED["judged"] - 60
    assert vn.EXPECTED["10y"] == vd.EXPECTED_ORIGINS["1d"]["10y"] - 253
    for lookback, counts in vn.OLDER_COUNTS.items():
        assert counts["n"] == vd.EXPECTED_ORIGINS["1d"][lookback]


def test_the_older_counts_are_the_published_ones():
    report = (ROOT / "docs/reports/2026-12-24-volcone-daily-backtest.md").read_text(encoding="utf-8")
    for words, counts in (("Бүх түүх", vn.OLDER_COUNTS["all"]), ("Сүүлийн 10 жил", vn.OLDER_COUNTS["10y"])):
        for band in ("68", "95"):
            line = next(x for x in report.splitlines() if x.startswith(f"| 1 арилжааны өдөр | {words} | {band}% |"))
            assert f"| {counts['n']:,} (" in line and f"| {counts['inside' + band]:,} (" in line


# --- the four conditions ----------------------------------------------------------------------------------------------------


def good() -> dict:
    third = {"n": 1000, "inside68": 680, "inside95": 950}
    return {"interval68": [0.66, 0.70], "interval95": [0.94, 0.96], "sizes": {name: dict(third) for name in vn.THIRDS},
            "by_year": {str(y): {"n": 100, "inside68": 68, "inside95": 95} for y in range(2000, 2020)},
            "rivals": {name: {"n": 1, "ratio": 0.95, "interval": [0.93, 0.99]} for name in vn.RIVALS}}  # fmt: skip


def test_all_four_conditions_hold_with_their_limits_included():
    assert vn.failed_conditions(good()) == []
    edge = good()
    edge["interval68"], edge["interval95"] = [0.64, 0.72], [0.93, 0.97]
    edge["sizes"]["small"] = {"n": 1000, "inside68": 580, "inside95": 900}
    edge["sizes"]["large"] = {"n": 1000, "inside68": 780, "inside95": 1000}
    for y in range(2000, 2005):
        edge["by_year"][str(y)]["inside68"] = 57  # 15 of 20 years are 75%
    edge["by_year"]["2005"]["inside68"], edge["by_year"]["2006"]["inside68"] = 58, 78
    assert vn.failed_conditions(edge) == [] and vn.years_held(edge["by_year"]) == (15, 20)


@pytest.mark.parametrize(("change", "failed"), [
    (lambda f: f.update(interval68=[0.6399, 0.70]), "average"),
    (lambda f: f.update(interval95=[0.94, 0.9701]), "average"),
    (lambda f: f["sizes"]["small"].update(inside68=579), "sizes"),
    (lambda f: f["sizes"]["large"].update(inside68=781), "sizes"),
    (lambda f: f["sizes"]["middle"].update(inside95=899), "sizes"),
    (lambda f: [f["by_year"][str(y)].update(inside68=57) for y in range(2000, 2006)], "years"),
    (lambda f: f["rivals"]["all"].update(interval=[0.9, 1.0]), "rivals"),
    (lambda f: f["rivals"]["10y"].update(interval=[0.9, 1.0]), "rivals"),
    (lambda f: f["rivals"]["late"].update(interval=[0.98, 1.01]), "rivals"),
])  # fmt: skip
def test_each_condition_fails_by_itself(change, failed):
    figures = good()
    change(figures)
    assert vn.failed_conditions(figures) == [failed]


def test_a_small_third_and_a_short_year_are_not_judged():
    figures = good()
    figures["sizes"]["small"] = {"n": 299, "inside68": 100, "inside95": 100}
    figures["by_year"]["1999"] = {"n": 19, "inside68": 0, "inside95": 0}
    assert vn.failed_conditions(figures) == [] and vn.years_held(figures["by_year"]) == (20, 20)
    figures["sizes"]["small"]["n"] = 300
    assert vn.failed_conditions(figures) == ["sizes"]


def test_bad_figures_have_a_side():
    assert vn.off_side({"n": 100, "inside68": 58, "inside95": 90}) is None
    assert vn.off_side({"n": 100, "inside68": 78, "inside95": 100}) is None
    assert vn.off_side({"n": 100, "inside68": 57, "inside95": 95}) == "narrow"
    assert vn.off_side({"n": 100, "inside68": 68, "inside95": 89}) == "narrow"
    assert vn.off_side({"n": 100, "inside68": 79, "inside95": 99}) == "wide"
    assert vn.off_side({"n": 0, "inside68": 0, "inside95": 0}) is None


# --- the feed's size ---------------------------------------------------------------------------------------------------------


def trading_days(last: dt.date, count: int) -> list[dt.date]:
    out, day = [], last
    while len(out) < count:
        if slow_trading(day):
            out.append(day)
        day -= dt.timedelta(days=1)
    return out[::-1]


def at4(day: dt.date) -> int:
    return number(day) * DAY + 4 * 3600


def stored(prices: dict[int, float]) -> pd.DataFrame:
    """Closed M15 candles by close time."""
    rows = [(t - 900, p, p, p, p, 1.0, True) for t, p in sorted(prices.items())]
    return pd.DataFrame(rows, columns=["time", "open", "high", "low", "close", "volume", "closed"])


@pytest.fixture()
def feed() -> tuple[list[dt.date], dict[int, float]]:
    """The 04:00 UTC closes of 80 trading days up to Wednesday 2026-10-07, over the clock change of no summer day."""
    days = trading_days(dt.date(2026, 10, 7), 80)
    rng = np.random.default_rng(2)
    return days, dict(zip(map(at4, days), (4000 * np.exp(np.cumsum(0.012 * rng.standard_normal(80)))).tolist()))


def sized(prices: dict[int, float], t0: int, start: int | None = None, stop: int | None = None) -> dict:
    return vn.feed_size(stored(prices), min(prices) - 900 if start is None else start, t0 if stop is None else stop, t0)


def test_the_feeds_size_is_the_files_formula_on_75_day_prices(feed):
    days, prices = feed
    t0, close = at4(days[-1]), list(prices.values())
    out = sized(prices, t0)
    assert out == {"available": True, "reason": None, "t0": t0, "value": pytest.approx(slow_size(close, 79)),
                   "price": close[-1], "have": 75}
    assert out["value"] == vn.size(np.log(close[-75:]))
    noise = {t + 900 * k: p * 1.2 for t, p in prices.items() for k in (1, 2, 40, 92)}  # 04:15, 04:30, 14:00, 03:00
    assert sized({**noise, **prices}, t0) == out  # no other hour of the day counts
    later = {**prices, t0 + 900: 1.0, t0 + DAY: 1.0}
    assert sized(later, t0, stop=t0 + 2 * DAY) == out  # nor does anything after T0


def test_nothing_is_worked_out_before_the_last_quarter_hour_is_verified(feed):
    days, prices = feed
    t0 = at4(days[-1])
    early = {**{t: p for t, p in prices.items() if t < t0}, t0 - 900: 4000.0}
    for start, stop in ((None, t0 - 900), (t0, t0 + 900)):
        assert sized(early, t0, start, stop) == vn.no_size(t0, "not_verified")
    assert sized(early, t0) == vn.no_size(t0, "no_candle")  # verified, and the source has none: 03:45's never stands in


def test_an_earlier_day_takes_its_last_close_of_the_hour(feed):
    days, prices = feed
    t0, day = at4(days[-1]), at4(days[-30])
    full = sized(prices, t0)
    p = prices.pop(day)
    assert sized({**prices, day - 2700: p, day - 3600: 1.0, day + 900: 1.0}, t0) == full  # 03:15 counts, 03:00 and 04:15 do not
    assert sized({**prices, day - 2700: 1.0, day - 900: p}, t0) == full  # the last one of the hour
    without = sized(prices, t0)  # the day is left out, the next move spans it, one older price comes in
    left = [x for t, x in sorted(prices.items())]
    assert without["available"] and without["value"] == vn.size(np.log(left[-75:])) != full["value"]


def test_too_few_days_and_too_many_holes_give_no_size(feed):
    days, prices = feed
    t0 = at4(days[-1])
    short = dict(sorted(prices.items())[-74:])
    assert sized(short, t0) == vn.no_size(t0, "too_few_days", 74)
    assert sized(prices, t0, start=at4(days[6])) == vn.no_size(t0, "too_few_days", 73)  # its 03:45 candle lies outside the range
    assert sized(prices, t0, start=at4(days[5]) - 900)["have"] == 75
    three = {t: p for t, p in prices.items() if t not in {at4(days[k]) for k in (10, 20, 30)}}
    assert sized(three, t0)["available"]
    four = {t: p for t, p in three.items() if t != at4(days[40])}
    assert sized(four, t0) == vn.no_size(t0, "days_missing", 75)
    # days without a price older than the oldest used one do not count
    assert sized({t: p for t, p in prices.items() if t >= at4(days[5])}, t0, start=at4(days[5]) - 30 * DAY)["available"]


def test_an_impossible_move_and_no_move_give_no_size(feed):
    days, prices = feed
    t0 = at4(days[-1])
    for bad in (prices[at4(days[50])] * 1.4, 0.0, math.nan):
        assert sized({**prices, at4(days[50]): bad}, t0)["reason"] == "implausible_move"
    assert sized(dict.fromkeys(prices, 4000.0), t0)["reason"] == "no_movement"


def test_weekends_holidays_and_the_clock_change_are_no_missing_days():
    # 2025-12-15 to 2026-04-10: Christmas, New Year, Good Friday (closed) and both of the spring clock changes
    days = [number(dt.date(2025, 12, 15)) + k for k in range(117)]
    open_days = [d for d in days if slow_trading(dt.date(1970, 1, 1) + dt.timedelta(days=d))]
    prices = {d * DAY + 14400: 4000.0 + d % 7 for d in open_days}
    t0 = max(prices)
    values, missing, reason = vn.day_prices(stored(prices), min(prices) - 900, t0, t0)
    assert (len(values), missing, reason) == (75, 0, None) and values == [prices[d * DAY + 14400] for d in open_days[-75:]]


def test_t0_is_the_last_0400_of_a_trading_day():
    friday = utc(2026, 10, 9, 4)
    for moment, want in (
        (friday - 900, friday - DAY), (friday, friday), (friday + 900, friday), (utc(2026, 10, 9, 20, 45), friday),
        (utc(2026, 10, 11, 22, 15), friday), (utc(2026, 10, 12, 3, 45), friday), (utc(2026, 10, 12, 4), utc(2026, 10, 12, 4)),
        (utc(2026, 12, 28, 3), utc(2026, 12, 24, 4)),  # Christmas Day is no trading day
    ):  # fmt: skip
        assert vn.size_time(moment) == want


# --- the live band -----------------------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def recent() -> vd.Daily:
    """Invented rows up to Friday 2026-10-02 (the file's newest used row)."""
    day = weekdays(1600, dt.date(2020, 8, 18))
    day = day[day <= number(dt.date(2026, 10, 2))]
    close = 100 * np.exp(np.cumsum(0.01 * np.random.default_rng(4).standard_normal(len(day))))
    return vd.Daily(day=day, high=close * 1.004, low=close * 0.996, close=close, logc=np.log(close))


def test_the_live_shape_is_the_walks_and_belongs_to_t0(recent):
    t0 = utc(2026, 9, 30, 4)
    out = vn.shape(recent, t0)
    last = vd.last_usable(recent, t0)
    assert int(recent.day[last]) == number(dt.date(2026, 9, 28))  # a row is used from its date + 2 days on
    row = next(r for r in vn.walk(recent) if r["row"] == last)
    assert out == {"t0": t0, "available": True, "samples": last - 74, "first_date": int(recent.day[0]),
                   "last_date": int(recent.day[last]), "quantiles": out["quantiles"]}
    price, s = float(recent.close[last]), row["size"]
    assert [price * math.exp(q * s) for q in out["quantiles"]] == list(row["edges"].values())
    shorter = vd.Daily(**{name: getattr(recent, name)[: last + 1] for name in ("day", "high", "low", "close", "logc")})
    assert vn.shape(shorter, t0) == out  # a later export changes nothing for the same T0
    few = vd.Daily(**{name: getattr(recent, name)[:1074] for name in ("day", "high", "low", "close", "logc")})
    assert vn.shape(few, t0)["samples"] == 999 and not vn.shape(few, t0)["available"]
    assert vn.shape(recent, utc(2020, 8, 18)) == {**out, "t0": utc(2020, 8, 18), "available": False, "samples": 0,
                                                  "first_date": None, "last_date": None, "quantiles": None}  # fmt: skip


def test_the_band_is_the_price_times_the_percentiles_times_the_size(recent, feed):
    days, prices = feed
    t0 = at4(days[-1])
    shaped, size = vn.shape(recent, t0), sized(prices, t0)
    for as_of, anchor in ((t0, 4000.0), (t0 + 9 * 3600, 4100.0), (t0 + 23 * 3600, 3900.0)):
        out = vn.cone(recent, as_of=as_of, anchor=anchor, shaped=shaped, sized=size)
        assert out["available"] and out["t0"] == t0 and out["end_time"] == as_of + DAY and out["samples"] == shaped["samples"]
        assert out["end"] == {key: anchor * math.exp(q * size["value"]) for key, q in zip(vd.PRICE_KEYS, shaped["quantiles"])}
        assert out["points"][0] == {"step": 0, "time": as_of, **dict.fromkeys(vd.PRICE_KEYS, anchor)}
        assert out["points"][1] == {"step": 1, "time": as_of + DAY, **out["end"]}
    with pytest.raises(ValueError):  # the next day's 04:00 has come: neither may be used again
        vn.cone(recent, as_of=t0 + DAY, anchor=4000.0, shaped=shaped, sized=size)
    with pytest.raises(ValueError):
        vn.cone(recent, as_of=t0, anchor=4000.0, shaped=vn.shape(recent, t0 - DAY), sized=size)


def test_there_is_no_band_without_market_file_or_size(recent, feed):
    days, prices = feed
    t0 = at4(days[-1])
    shaped, size = vn.shape(recent, t0), sized(prices, t0)

    def why(as_of, shaped, size, rows=recent):
        out = vn.cone(rows, as_of=as_of, anchor=4000.0, shaped=shaped, sized=size)
        assert out["available"] is False and out["points"] == [] and out["end"] is None and out["end_time"] is None
        return out["reason"]

    assert why(t0, shaped, vn.no_size(t0, "too_few_days", 12)) == "too_few_days"
    friday = utc(2026, 10, 9, 4)
    assert why(utc(2026, 10, 10, 12), vn.shape(recent, friday), {**size, "t0": friday}) == "market_closed"
    late = utc(2027, 1, 13, 4)
    assert why(late, vn.shape(recent, late), {**size, "t0": late}) == "file_expired"  # 103 days after the last row
    few = vd.Daily(**{name: getattr(recent, name)[-900:] for name in ("day", "high", "low", "close", "logc")})
    assert why(t0, vn.shape(few, t0), size, few) == "history_too_short"


def test_a_close_outside_the_band_of_0400_is_a_break(recent, feed):
    days, prices = feed
    t0 = at4(days[-1])
    shaped, size = vn.shape(recent, t0), sized(prices, t0)
    lo, hi = (size["price"] * math.exp(shaped["quantiles"][k] * size["value"]) for k in (0, 4))
    assert not vn.broke([], shaped, size) and not vn.broke([lo, size["price"], hi], shaped, size)
    assert vn.broke([size["price"], hi * 1.0001], shaped, size) and vn.broke([lo * 0.9999, size["price"]], shaped, size)
    assert not vn.broke([1.0], shaped, vn.no_size(t0, "no_candle"))


def test_the_ratio_has_one_word():
    assert vn.ratio(0.012, 0.008, 1.0) == (pytest.approx(1.5), "usual")
    assert vn.ratio(0.0121, 0.008, 1.0)[1] == "large" and vn.ratio(0.0053, 0.008, 1.0)[1] == "small"
    assert vn.ratio(0.009, 0.01, 0.5) == (pytest.approx(1.8), "large")  # a feed that moves half as much as the file


# --- the conversion and the stop rule ------------------------------------------------------------------------------------------------


def test_the_conversion_pairs_a_day_with_the_file_row_of_the_trading_day_before(recent):
    s = vn.sizes(recent.logc)
    days = [d for d in range(number(dt.date(2026, 3, 2)), number(dt.date(2026, 9, 1))) if vd.is_trading_day(d)][:101]
    row_of = {int(d): i for i, d in enumerate(recent.day)}

    def before(day: int) -> int:
        return next(d for d in range(day - 1, day - 9, -1) if vd.is_trading_day(d))

    feed_sizes = {d * DAY + 14400: 0.9 * s[row_of[before(d)]] for d in days}
    assert vn.conversion(recent, feed_sizes) == {"value": pytest.approx(0.9), "pairs": 101}
    keep = np.ones(len(recent), dtype=bool)
    keep[row_of[before(days[50])]] = False
    holed = vd.Daily(**{name: getattr(recent, name)[keep] for name in ("day", "high", "low", "close", "logc")})
    assert vn.conversion(holed, feed_sizes)["pairs"] == 100 and vn.conversion(holed, feed_sizes)["value"] is not None
    del feed_sizes[days[10] * DAY + 14400]
    assert vn.conversion(holed, feed_sizes) == {"value": None, "pairs": 99}


def log_rows(inside68: list[int], inside95: list[int] | None = None, start: int = 0) -> list[dict]:
    inside95 = [1] * len(inside68) if inside95 is None else inside95
    return [{"as_of": start + k, "status": "scored", "inside68": a, "inside95": b, "settled_at": 1000 + start + k}
            for k, (a, b) in enumerate(zip(inside68, inside95))]  # fmt: skip


def test_the_stop_rule_reads_whole_blocks_of_60_with_the_limits_included():
    assert vn.stop_rule([]) is None and vn.stop_rule(log_rows([0] * 59)) is None
    assert vn.stop_rule(log_rows([1] * 31 + [0] * 29)) is None
    assert vn.stop_rule(log_rows([1] * 30 + [0] * 30)) == {"n": 60, "inside68": 30, "inside95": 60, "at": 1059, "last_as_of": 59}
    assert vn.stop_rule(log_rows([1] * 52 + [0] * 8, [1] * 52 + [0] * 8)) is None
    assert vn.stop_rule(log_rows([1] * 51 + [0] * 9, [1] * 51 + [0] * 9))["inside95"] == 51
    # blocks never overlap: 30 misses at the end of one and 30 at the start of the next take nothing off
    assert vn.stop_rule(log_rows([1] * 31 + [0] * 58 + [1] * 31)) is None
    second = vn.stop_rule(log_rows([1] * 60 + [0] * 60)[::-1])  # any order, the first bad block counts
    assert second["last_as_of"] == 119 and second["inside68"] == 0


def test_a_pending_row_holds_a_block_back_and_an_unscorable_one_is_skipped():
    rows = log_rows([0] * 61)
    rows[5] = {"as_of": 5, "status": "pending", "inside68": None, "inside95": None, "settled_at": None}
    assert vn.stop_rule(rows) is None
    rows[5] = {**rows[5], "status": "unscorable", "settled_at": 9999}
    assert vn.stop_rule(rows) == {"n": 60, "inside68": 0, "inside95": 60, "at": 9999, "last_as_of": 60}
    later = [*log_rows([0] * 60), {"as_of": 60, "status": "pending", "inside68": None, "inside95": None, "settled_at": None}]
    assert vn.stop_rule(later)["last_as_of"] == 59  # a pending row after the block changes nothing


# --- the record -----------------------------------------------------------------------------------------------------------------------


def split(total: int, parts: int) -> list[int]:
    return [total // parts + (k < total % parts) for k in range(parts)]


def record(*, passed: bool = True) -> dict:
    """A record that can be, with invented figures."""
    judged = vn.EXPECTED["judged"]
    n68, n95 = round(judged * 0.68), round(judged * 0.95)
    figures = {
        "n": judged, "inside68": n68, "inside95": n95, "n_path": judged - 10, "stayed68": 5000, "stayed95": 11000,
        "since": 24500 * 0 + 300_000_000, "last": 1_767_139_200, "blocks": 47,
        "interval68": [0.66, 0.70], "interval95": [0.94, 0.96],
        "by_year": {str(1979 + k): {"n": a, "inside68": b, "inside95": c}
                    for k, (a, b, c) in enumerate(zip(split(judged, 47), split(n68, 47), split(n95, 47)))},
        "sizes": {name: {"n": a, "inside68": b, "inside95": c}
                  for name, a, b, c in zip(vn.THIRDS, split(judged, 3), split(n68, 3), split(n95, 3))},
        "rivals": {name: {"n": vn.EXPECTED[name], "ratio": 0.96, "interval": [0.94, 0.98 if passed else 1.02]} for name in vn.RIVALS},
    }  # fmt: skip
    recent = {"n": 253, "inside68": 165, "inside95": 235, "n_path": 253, "stayed68": 100, "stayed95": 220,
              "since": 1_767_312_000, "last": 1_797_811_200}
    transfer = vd.tally([{"as_of": 1_774_843_200 + k * DAY, "status": "scored", "inside68": k % 3 > 0, "inside95": k % 20 > 0,
                          "path_complete": True, "stayed68": k % 3 > 1, "stayed95": k % 20 > 0} for k in range(192)], block="week")
    return {
        "kind": vn.RECORD_KIND, "version": vn.RECORD_VERSION, "model": vn.MODEL_NAME, "model_version": 3,
        "prereg_sha256": KEY, "frozen_at": 1_798_000_000, "generated_at": 1_798_000_500, "code": {},
        "data": {**vd.DATA_LABEL, "sha256": vd.REGISTERED_SHA256, "first_date": "1974-12-31", "last_date": "2026-12-22"},
        "walk": figures, "recent": recent, "verdict": {"passed": passed, "failed": [] if passed else ["rivals"]},
        "older": copy.deepcopy(vn.OLDER_COUNTS), "usual": 0.006,
        "candles": {"source": FEED[0], "symbol": FEED[1], "timeframe": "M15"}, "transfer": transfer, "without_size": 0,
        "conversion": {"value": 0.92, "pairs": 190},
    }  # fmt: skip


def test_a_whole_record_is_taken_whatever_its_verdict():
    for passed in (True, False):
        body = json.loads(json.dumps(record(passed=passed), allow_nan=False))
        assert vn.check_record(body, prereg=KEY) is None
        assert vn.transfer_of(body, feed=FEED)["n"] == 192 and vn.conversion_of(body, feed=FEED) == 0.92
        assert vn.transfer_of(body, feed=("other", "XAUUSDT")) == {"available": False, "reason": "other_feed"}
        assert vn.conversion_of(body, feed=("other", "XAUUSDT")) is None
        for change in ({"symbol": "XAUUSD"}, {"timeframe": "M5"}):  # the same source, another feed
            elsewhere = {**body, "candles": {**body["candles"], **change}}
            assert vn.transfer_of(elsewhere, feed=FEED) == {"available": False, "reason": "other_feed"}
            assert vn.conversion_of(elsewhere, feed=FEED) is None
    bare = {**record(), "candles": None, "transfer": None, "conversion": None}
    assert vn.check_record(bare, prereg=KEY) is None and vn.conversion_of(bare, feed=FEED) is None
    assert vn.transfer_of(bare, feed=FEED) == {"available": False, "reason": "not_measured"}
    few = {**record(), "conversion": {"value": None, "pairs": 99}}
    assert vn.check_record(few, prereg=KEY) is None and vn.conversion_of(few, feed=FEED) is None


@pytest.mark.parametrize(("change", "reason"), [
    (lambda b: b.update(kind="volcone_daily_backtest"), "invalid_record"),
    (lambda b: b.update(version=2), "invalid_record"),
    (lambda b: b.update(model="x"), "other_model"),
    (lambda b: b["walk"].update(stayed68=b["walk"]["inside68"] + 1), "invalid_record"),
    (lambda b: b["walk"].update(stayed95=b["walk"]["inside95"] + 1), "invalid_record"),
    (lambda b: b["walk"]["rivals"]["10y"].update(n=b["walk"]["rivals"]["10y"]["n"] - 1), "invalid_record"),
    (lambda b: b["walk"]["by_year"].update({"19x0": b["walk"]["by_year"].pop("1990")}), "invalid_record"),
    (lambda b: b.update(model_version=2), "other_model"),
    (lambda b: b["data"].update(sha256="0" * 64), "other_file"),
    (lambda b: b.update(prereg_sha256="b" * 64), "other_prereg"),
    (lambda b: b.update(verdict={"passed": False, "failed": ["rivals"]}), "invalid_record"),  # not what its figures say
    (lambda b: b["walk"]["rivals"]["late"].update(interval=[0.98, 1.01]), "invalid_record"),
    (lambda b: b["walk"]["sizes"]["small"].update(n=1), "invalid_record"),
    (lambda b: b["walk"]["by_year"].pop("1990"), "invalid_record"),
    (lambda b: b["walk"].update(n=12058), "invalid_record"),
    (lambda b: b["walk"].update(blocks=46), "invalid_record"),
    (lambda b: b["walk"].update(interval68=None), "invalid_record"),
    (lambda b: b["walk"].update(interval68=[0.7, 0.66]), "invalid_record"),
    (lambda b: b["walk"]["rivals"].pop("late"), "invalid_record"),
    (lambda b: b["recent"].update(n=252), "invalid_record"),
    (lambda b: b.update(recent=None), "invalid_record"),
    (lambda b: b["older"]["all"].update(inside68=1), "invalid_record"),
    (lambda b: b.update(usual=0.0), "invalid_record"),
    (lambda b: b.update(conversion={"value": 0.9, "pairs": 99}), "invalid_record"),
    (lambda b: b.update(conversion={"value": None, "pairs": 100}), "invalid_record"),
])  # fmt: skip
def test_a_record_that_cannot_be_is_refused(change, reason):
    body = record()
    change(body)
    assert vn.check_record(body, prereg=KEY) == reason


def test_what_is_no_record_at_all_is_refused_without_an_error():
    for body in (None, [], {}, "x", {"kind": vn.RECORD_KIND, "version": 1}, {**record(), "walk": None}, {**record(), "walk": {"n": 1}}):
        assert vn.check_record(body, prereg=KEY) in ("invalid_record", "other_model")
