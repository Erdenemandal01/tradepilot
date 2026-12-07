"""Level-hit probabilities: labels with gap exclusion, bins, Laplace fit, display rule, walk-forward.

Every series here is made up. Two kinds of examples matter: one where the
chance of a hit really falls with the distance (a model can learn it) and one
where it does not depend on the distance at all (no skill may be claimed).
"""

from __future__ import annotations

import json
import math
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from backend.app.core import levelprob as lp
from backend.app.core import sessions
from backend.scripts import train_levelprob as tl

T_JAN = 1_798_761_600  # 2027-01-01 00:00 UTC
DAY = 86400


# --- helpers -----------------------------------------------------------------


def minutes(count: int, start: int = T_JAN, seed: int = 1) -> pd.DataFrame:
    """Closed M1 candles of a random walk around 4000."""
    rng = np.random.default_rng(seed)
    close = 4000 + np.cumsum(rng.normal(0, 0.5, count))
    opened = np.concatenate([[4000.0], close[:-1]])
    spread = rng.uniform(0.05, 0.6, (2, count))
    return pd.DataFrame(
        {
            "time": start + 60 * np.arange(count),
            "open": opened,
            "high": np.maximum(opened, close) + spread[0],
            "low": np.minimum(opened, close) - spread[1],
            "close": close,
            "volume": 1.0,
            "closed": True,
        }
    )


def flat(count: int, start: int = T_JAN, price: float = 100.0) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "time": start + 60 * np.arange(count),
            "open": price,
            "high": price + 0.1,
            "low": price - 0.1,
            "close": price,
            "volume": 1.0,
            "closed": True,
        }
    )


def planted(days: int = 150, seed: int = 3, informative: bool = True, start: int = T_JAN) -> pd.DataFrame:
    """One example per M15 close, window and side; the hit chance is exp(-x) or a flat 0.4."""
    rng = np.random.default_rng(seed)
    times = start + 900 * np.arange(days * 96)
    parts = []
    for window in lp.WINDOWS:
        for side in lp.SIDES:
            x = rng.uniform(0, 4, times.size)
            chance = np.exp(-x) if informative else np.full(times.size, 0.4)
            parts.append(
                pd.DataFrame({"t": times, "window": window, "side": side, "x": x, "hit": rng.random(times.size) < chance})
            )
    return pd.concat(parts, ignore_index=True)


def rows(window: str, side: str, x: float, hits: list[bool], t0: int = T_JAN, step: int = 900) -> list[tuple]:
    return [(t0 + i * step, window, side, x, h) for i, h in enumerate(hits)]


def good_metrics(skill: float | None = 0.1) -> dict[str, dict]:
    return {w: {"skill": skill, "reliability": []} for w in lp.WINDOWS}


# --- hit ---------------------------------------------------------------------


def test_only_candles_that_open_inside_the_window_count():
    m1 = flat(200)
    t, window = T_JAN + 60 * 50, 1800
    m1.loc[49, "high"] = 999.0  # opens one minute before t
    m1.loc[50 + 30, "high"] = 999.0  # opens at t + window: outside
    m1.loc[49, "low"] = 1.0
    m1.loc[50 + 30, "low"] = 1.0
    assert lp.hit(m1, t, window, 101.0, 99.0) == (False, False)
    m1.loc[50, "high"] = 101.0  # the first minute, exactly at the level
    m1.loc[50 + 29, "low"] = 99.0  # the last minute, exactly at the level
    assert lp.hit(m1, t, window, 101.0, 99.0) == (True, True)


def test_the_two_sides_are_judged_apart():
    m1 = flat(100)
    m1.loc[10, "high"] = 105.0
    assert lp.hit(m1, T_JAN, 1800, 104.0, 95.0) == (True, False)
    m1.loc[20, "low"] = 94.0
    assert lp.hit(m1, T_JAN, 1800, 104.0, 95.0) == (True, True)  # both reached: no forced sum to 100%


def test_a_missing_level_gives_none_for_that_side_only():
    m1 = flat(100)
    m1.loc[5, "high"] = 105.0
    assert lp.hit(m1, T_JAN, 1800, None, 95.0) == (None, False)
    assert lp.hit(m1, T_JAN, 1800, 104.0, None) == (True, None)


def test_a_missing_minute_excludes_the_example():
    m1 = flat(100).drop(index=17).reset_index(drop=True)
    m1.loc[3, "high"] = 105.0  # a hit before the hole does not rescue the example
    assert lp.hit(m1, T_JAN, 1800, 104.0, 95.0) == (None, None)
    assert lp.hit(m1, T_JAN + 60 * 18, 1800, 104.0, 95.0) == (False, False)  # after the hole: complete


def test_a_window_past_the_data_or_with_a_forming_candle_is_excluded():
    m1 = flat(100)
    assert lp.hit(m1, T_JAN + 60 * 80, 1800, 104.0, 95.0) == (None, None)
    m1.loc[99, "closed"] = False
    assert lp.hit(m1, T_JAN + 60 * 70, 1800, 104.0, 95.0) == (None, None)
    assert lp.hit(m1, T_JAN + 60 * 69, 1800, 104.0, 95.0) == (False, False)


def test_an_unaligned_time_uses_the_minutes_that_open_inside():
    m1 = flat(100)
    m1.loc[1, "high"] = 105.0  # opens at T_JAN + 60, inside [T_JAN + 30, T_JAN + 1830)
    m1.loc[31, "high"] = 999.0  # opens at T_JAN + 1860: outside
    assert lp.expected_minutes(T_JAN + 30, 1800) == 30
    assert lp.hit(m1, T_JAN + 30, 1800, 104.0, None) == (True, None)
    assert lp.hit(m1, T_JAN + 30, 1800, 106.0, None) == (False, None)


def test_hit_refuses_nonsense():
    m1 = flat(10)
    with pytest.raises(ValueError):
        lp.hit(m1, T_JAN, 0, 1.0, 1.0)
    with pytest.raises(ValueError):
        lp.hit(m1, T_JAN, 600, math.nan, None)
    with pytest.raises(ValueError):
        lp.hit(m1, T_JAN, 600, None, math.inf)


def test_hit_many_gives_exactly_the_answers_of_hit():
    m1 = minutes(6000, seed=7)
    m1 = m1.drop(index=[100, 2500, 2501, 4000]).reset_index(drop=True)  # holes
    m1.loc[len(m1) - 1, "closed"] = False
    rng = np.random.default_rng(11)
    times = np.concatenate([T_JAN + 60 * rng.integers(-50, 6100, 300), T_JAN + rng.integers(-3000, 366000, 100)])
    closes = np.interp(times, m1["time"], m1["close"])
    uppers = [None if rng.random() < 0.1 else float(c + rng.uniform(0.01, 8)) for c in closes]
    lowers = [None if rng.random() < 0.1 else float(c - rng.uniform(0.01, 8)) for c in closes]
    for window in lp.WINDOWS.values():
        many_up, many_down = lp.hit_many(m1, times, window, uppers, lowers)
        for i, t in enumerate(times):
            expected = lp.hit(m1, int(t), window, uppers[i], lowers[i])
            got = tuple(None if pd.isna(v) else bool(v) for v in (many_up[i], many_down[i]))
            assert got == expected, (i, int(t), window)
    assert lp.hit_many(m1, [], 1800, [], [])[0].size == 0


def test_minute_bars_refuse_unsorted_or_unaligned_times():
    m1 = flat(10)
    with pytest.raises(ValueError):
        lp.minute_bars(m1.iloc[::-1])
    shifted = m1.copy()
    shifted.loc[3, "time"] += 1
    with pytest.raises(ValueError):
        lp.minute_bars(shifted)


# --- bins --------------------------------------------------------------------


@pytest.mark.parametrize(
    "x, index",
    [(0.0, 0), (0.2499, 0), (0.25, 1), (0.5, 2), (0.99, 3), (1.0, 4), (1.5, 5), (2.0, 6), (2.999, 6), (3.0, 7), (50.0, 7)],
)
def test_bins_hold_lo_up_to_but_not_including_hi(x, index):
    assert lp.bin_index(x) == index


@pytest.mark.parametrize("x", [None, -0.01, math.inf, math.nan])
def test_a_distance_outside_the_bins_has_no_bin(x):
    assert lp.bin_index(x) is None


def test_bin_edges_are_the_specified_ones():
    assert list(lp.BIN_EDGES) == [0, 0.25, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, math.inf]
    assert lp.WINDOWS == {"30m": 1800, "1h": 3600, "4h": 14400}
    assert lp.bin_edges()[-1] == {"lo": 3.0, "hi": None}
    assert lp.distance_x(4010.0, 4000.0, 4.0) == 2.5
    assert lp.distance_x(3990.0, 4000.0, 4.0) == 2.5
    assert lp.distance_x(4010.0, 4000.0, 0.0) is None


# --- fit -----------------------------------------------------------------------


def test_fit_is_a_laplace_smoothed_frequency_with_its_count():
    examples = rows("30m", "up", 0.1, [True] * 3 + [False] * 7) + rows("30m", "down", 0.3, [True, False])
    model = lp.fit(examples)
    bins = model["windows"]["30m"]["bins"]
    assert (bins[0]["n"], bins[0]["hits"], bins[0]["prob"]) == (10, 3, pytest.approx(4 / 12))
    assert (bins[1]["n"], bins[1]["prob"]) == (2, pytest.approx(0.5))
    assert (bins[5]["n"], bins[5]["prob"]) == (0, 0.5)
    assert model["windows"]["30m"]["climatology"] == pytest.approx(4 / 12)
    assert model["windows"]["1h"]["n"] == 0 and model["windows"]["1h"]["climatology"] is None
    assert not any(b["shown"] for w in model["windows"].values() for b in w["bins"])  # no record, nothing shown


def test_examples_without_a_label_are_dropped_and_bad_ones_refused():
    examples = rows("1h", "up", 0.6, [True, None, False])
    assert lp.fit(examples)["windows"]["1h"]["bins"][2]["n"] == 2
    for bad in [(T_JAN, "2h", "up", 1.0, True), (T_JAN, "1h", "left", 1.0, True), (T_JAN, "1h", "up", -1.0, True)]:
        with pytest.raises(ValueError):
            lp.fit([bad])


def test_sides_are_pooled_when_they_agree():
    rng = np.random.default_rng(5)
    examples = rows("1h", "up", 1.2, list(rng.random(400) < 0.3)) + rows("1h", "down", 1.2, list(rng.random(400) < 0.3))
    entry = lp.fit(examples, good_metrics())["windows"]["1h"]
    assert entry["sides"] == "pooled" and entry["by_side"] is None
    assert entry["bins"][4]["n"] == 800 and entry["bins"][4]["shown"]
    test = entry["side_test"][4]
    assert test["tested"] and abs(test["z"]) < lp.SPLIT_Z


def test_sides_are_split_when_they_clearly_differ_and_the_model_says_so():
    examples = rows("4h", "up", 0.6, [True] * 250 + [False] * 50) + rows("4h", "down", 0.6, [True] * 50 + [False] * 250)
    model = lp.fit(examples, good_metrics())
    entry = model["windows"]["4h"]
    assert entry["sides"] == "split" and entry["side_test"][2]["differs"]
    assert not any(b["shown"] for b in entry["bins"])  # a pooled number would be wrong for both sides
    assert entry["by_side"]["up"][2]["prob"] == pytest.approx(251 / 302)
    assert entry["by_side"]["down"][2]["prob"] == pytest.approx(51 / 302)
    assert lp.predict(model, "4h", 0.6, "up") == (pytest.approx(251 / 302), 300)
    assert lp.predict(model, "4h", 0.6, "down") == (pytest.approx(51 / 302), 300)
    detail = lp.predict_detail(model, "4h", 0.6)
    assert (detail["prob"], detail["reason"], detail["why"], detail["n"]) == (None, "insufficient", "side_required", 600)


def test_a_difference_carried_by_a_few_days_is_not_a_split():
    # Within a day every example of a side has the same outcome (overlapping windows behave alike): the
    # plain two-proportion z counts 1,920 examples per side as independent and calls 50% vs 40% clear,
    # but there are only 20 days of evidence. The day-clustered z decides: pooled.
    up_days = [d % 2 == 0 for d in range(20)]  # 10 of 20 days hit
    down_days = [d in (0, 3, 5, 6, 9, 12, 14, 17) for d in range(20)]  # 8 of 20
    examples = []
    for side, days in (("up", up_days), ("down", down_days)):
        for day, hit in enumerate(days):
            examples += rows("1h", side, 1.2, [hit] * 96, t0=T_JAN + day * DAY)
    entry = lp.fit(examples, good_metrics())["windows"]["1h"]
    test = entry["side_test"][4]
    assert test["tested"] and test["clusters"] == 20
    assert abs(test["z_naive"]) > lp.SPLIT_Z > abs(test["z"])
    assert entry["sides"] == "pooled"


def test_the_clustered_z_by_hand():
    # Two days. Up: day 0 [1, 1], day 1 [0, 1]; down: day 0 [0], day 1 [0, 0, 1]. Rates 3/4 and 1/4.
    t = np.array([0, 10, DAY, DAY + 10, 20, DAY + 20, DAY + 30, DAY + 40]) + T_JAN
    sides = np.array([0, 0, 0, 0, 1, 1, 1, 1])
    hits = np.array([1, 1, 0, 1, 0, 0, 0, 1], dtype=bool)
    z, clusters = lp._clustered_z(t, sides, hits, 0.75, 0.25, 4, 4)
    day0 = (0.25 + 0.25) / 4 - (-0.25) / 4
    day1 = (-0.75 + 0.25) / 4 - (-0.25 - 0.25 + 0.75) / 4
    assert clusters == 2 and day0 + day1 == pytest.approx(0.0)
    assert z == pytest.approx(0.5 / math.sqrt((day0**2 + day1**2) * 2 / 1))
    one_day = lp._clustered_z(t[:1], sides[:1], hits[:1], 1.0, 0.0, 1, 1)
    assert one_day == (None, 1)


def test_a_side_with_few_examples_is_never_split_on():
    examples = rows("4h", "up", 0.6, [True] * 150) + rows("4h", "down", 0.6, [False] * 300)
    assert lp.fit(examples)["windows"]["4h"]["sides"] == "pooled"


# --- predict and the display rule ------------------------------------------------------


def shown_model(n: int, skill: float | None) -> dict:
    examples = rows("30m", "up", 1.7, [True] * (n // 4) + [False] * (n - n // 4))
    return lp.fit(examples, good_metrics(skill))


def test_a_probability_is_shown_with_200_examples_and_skill_of_at_least_zero():
    prob, n = lp.predict(shown_model(200, 0.0), "30m", 1.7)
    assert (prob, n) == (pytest.approx(51 / 202), 200)
    assert lp.predict_detail(shown_model(200, 0.02), "30m", 1.7)["shown"] is True


@pytest.mark.parametrize(
    "n, skill, why",
    [(199, 0.5, "few_examples"), (5000, -0.001, "no_skill"), (5000, None, "no_skill"), (0, 0.5, "few_examples")],
)
def test_otherwise_the_probability_is_insufficient(n, skill, why):
    detail = lp.predict_detail(shown_model(n, skill), "30m", 1.7)
    assert detail["prob"] is None and detail["reason"] == "insufficient" and detail["why"] == why
    assert detail["n"] == n
    assert lp.predict(shown_model(n, skill), "30m", 1.7) == (None, n)


def test_predict_without_a_model_or_with_a_bad_distance_says_why():
    model = shown_model(400, 0.1)
    assert lp.predict_detail(None, "30m", 1.0)["why"] == "no_model"
    assert lp.predict_detail(model, "2h", 1.0)["why"] == "unknown_window"
    assert lp.predict_detail(model, "30m", -1.0)["why"] == "bad_distance"
    assert lp.predict_detail(model, "30m", None)["why"] == "bad_distance"
    with pytest.raises(ValueError):
        lp.predict(model, "30m", 1.0, "sideways")


def test_the_model_survives_json_and_check_model():
    model = lp.fit(planted(days=80), lp.walk_forward(planted(days=80)))
    lp.check_model(model)
    loaded = json.loads(json.dumps(model, allow_nan=False))
    lp.check_model(loaded)
    for window in lp.WINDOWS:
        for x in (0.1, 0.6, 1.2, 2.5, 7.0):
            for side in lp.SIDES:
                assert lp.predict(loaded, window, x, side) == lp.predict(model, window, x, side)


def test_check_model_refuses_a_bin_shown_against_the_rule():
    model = shown_model(400, 0.1)
    lp.check_model(model)
    broken = json.loads(json.dumps(model))
    broken["windows"]["30m"]["metrics"]["skill"] = -0.2
    with pytest.raises(ValueError):
        lp.check_model(broken)
    broken = json.loads(json.dumps(model))
    broken["windows"]["30m"]["bins"][0]["shown"] = True  # n = 0
    with pytest.raises(ValueError):
        lp.check_model(broken)
    broken = json.loads(json.dumps(model))
    del broken["windows"]["4h"]
    with pytest.raises(ValueError):
        lp.check_model(broken)
    with pytest.raises(ValueError):
        lp.check_model({"version": 99})


# --- scores ------------------------------------------------------------------------


def test_brier_skill_and_reliability_by_hand():
    assert lp.brier([1.0, 0.0], [True, False]) == 0.0
    assert lp.brier([0.5, 0.5], [True, False]) == 0.25
    assert lp.brier([], []) is None
    assert lp.skill_score(0.2, 0.25) == pytest.approx(0.2)
    assert lp.skill_score(0.2, 0.0) is None
    table = lp.reliability_table([0.05, 0.07, 0.95, 1.0, 0.5], [False, True, True, True, False])
    assert len(table) == 10 and sum(r["count"] for r in table) == 5
    assert table[0] == {"lo": 0.0, "hi": 0.1, "mean_predicted": pytest.approx(0.06), "observed": 0.5, "count": 2}
    assert table[9]["count"] == 2 and table[9]["observed"] == 1.0
    assert table[3] == {"lo": 0.3, "hi": 0.4, "mean_predicted": None, "observed": None, "count": 0}


# --- walk-forward ------------------------------------------------------------------


def test_walk_forward_numbers_by_hand():
    march = T_JAN + 59 * DAY  # 2027-03-01
    examples = rows("1h", "up", 0.1, [True, False, False, False]) + rows("1h", "down", 0.2, [True, False], t0=march)
    metrics = lp.walk_forward(examples)
    one = metrics["1h"]
    assert one["n_folds"] == 1 and one["n_test"] == 2
    fold = one["folds"][0]
    assert (fold["start"], fold["n_train"], fold["base_rate_train"]) == (march, 4, 0.25)
    assert one["brier"] == pytest.approx(5 / 18)  # (1/3 - 1)^2 and (1/3)^2, halved
    assert one["brier_climatology"] == pytest.approx(0.3125)  # (0.25 - 1)^2 and 0.25^2, halved
    assert one["skill"] == pytest.approx(1 - (5 / 18) / 0.3125)
    assert metrics["30m"]["n_test"] == 0 and metrics["30m"]["skill"] is None


def test_walk_forward_learns_a_real_pattern_with_monthly_folds_and_a_purge():
    examples = planted(days=150)
    metrics = lp.walk_forward(examples)
    first = int(examples["t"].min())
    for window, length in lp.WINDOWS.items():
        result = metrics[window]
        assert result["skill"] > 0.05
        assert result["purge_s"] == length
        starts = [f["start"] for f in result["folds"]]
        assert starts == sorted(starts) and starts[0] >= first + lp.MIN_TRAIN_DAYS * DAY
        assert all(pd.Timestamp(s, unit="s").day == 1 for s in starts)
        for fold in result["folds"]:
            assert fold["train_last_t"] + length <= fold["start"]  # every training window ended before the test month
            assert fold["end"] > fold["start"]
        assert result["n_test"] == sum(f["n_test"] for f in result["folds"])
        assert sum(r["count"] for r in result["reliability"]) == result["n_test"]
        assert result["eligible"]["n"] <= result["n_test"]
    model = lp.fit(examples, metrics)
    assert lp.predict(model, "1h", 0.1, "up")[0] == pytest.approx(math.exp(-0.125), abs=0.05)
    assert lp.predict(model, "4h", 3.5, "down")[0] < 0.1


def test_walk_forward_claims_no_skill_where_there_is_none():
    metrics = lp.walk_forward(planted(days=150, informative=False, seed=9))
    model = lp.fit(planted(days=150, informative=False, seed=9), metrics)
    for window in lp.WINDOWS:
        assert metrics[window]["skill"] < 0.005
        if metrics[window]["skill"] < 0:
            assert lp.predict(model, window, 1.0, "up") == (None, model["windows"][window]["bins"][4]["n"])


def test_a_longer_purge_is_kept():
    metrics = lp.walk_forward(planted(days=100), purge_s=2 * DAY)
    for window in lp.WINDOWS:
        assert metrics[window]["purge_s"] == 2 * DAY
        for fold in metrics[window]["folds"]:
            assert fold["train_last_t"] < fold["start"] - 2 * DAY


def _split_examples(days: int = 120, seed: int = 8) -> pd.DataFrame:
    """1h examples whose up side hits far more often than the down side (the sides clearly differ)."""
    rng = np.random.default_rng(seed)
    times = T_JAN + 900 * np.arange(days * 96)
    parts = []
    for side, chance in (("up", 0.8), ("down", 0.2)):
        x = rng.uniform(0, 1.2, times.size)
        parts.append(pd.DataFrame({"t": times, "window": "1h", "side": side, "x": x, "hit": rng.random(times.size) < chance}))
    return pd.concat(parts, ignore_index=True)


@pytest.mark.parametrize("make, purge", [(lambda: planted(days=150), 0), (lambda: planted(days=120), 3 * DAY), (_split_examples, 0)])
def test_walk_forward_predictions_are_exactly_the_scored_rows(make, purge):
    examples = make()
    metrics = lp.walk_forward(examples, purge)
    predictions = lp.walk_forward_predictions(examples, purge)
    for window, m in metrics.items():
        rows = predictions[predictions["window"] == window]
        assert len(rows) == m["n_test"]
        if not len(rows):
            continue
        p, y = rows["p"].to_numpy(), rows["hit"].to_numpy()
        assert lp.brier(p, y) == pytest.approx(m["brier"], abs=1e-15)
        assert lp.brier(rows["climatology"].to_numpy(), y) == pytest.approx(m["brier_climatology"], abs=1e-15)
        assert lp.reliability_table(p, y) == m["reliability"]
        assert sorted(rows["fold_start"].unique().tolist()) == [f["start"] for f in m["folds"]]
        for fold in m["folds"]:
            inside = rows[rows["fold_start"] == fold["start"]]
            assert len(inside) == fold["n_test"]
            assert (inside["t"] >= fold["start"]).all() and (inside["t"] < fold["end"]).all()
            assert (inside["climatology"] == fold["base_rate_train"]).all()
        assert int((rows["n_bin_train"] >= lp.MIN_BIN_N).sum()) == m["eligible"]["n"]
    if make is _split_examples:
        one = predictions[predictions["window"] == "1h"]
        assert metrics["1h"]["split_folds"] == metrics["1h"]["n_folds"] > 0
        assert one.loc[one["side"] == "up", "p"].mean() > 0.7 > 0.3 > one.loc[one["side"] == "down", "p"].mean()


def test_walk_forward_predictions_without_a_test_month_are_empty():
    predictions = lp.walk_forward_predictions(rows("30m", "up", 0.1, [True, False] * 10))
    assert predictions.empty
    assert {"t", "window", "side", "x", "bin", "hit", "p", "climatology", "n_bin_train", "fold_start"} <= set(predictions)


def test_later_examples_never_change_an_earlier_fold():
    examples = planted(days=150)
    before = lp.walk_forward(examples)
    changed = examples.copy()
    late = changed["t"] >= T_JAN + 120 * DAY  # from 2027-05-01 on
    changed.loc[late, "hit"] = ~changed.loc[late, "hit"]
    changed.loc[late, "x"] = 0.01
    after = lp.walk_forward(changed)
    for window in lp.WINDOWS:
        early = [f for f in before[window]["folds"] if f["end"] <= T_JAN + 120 * DAY]
        assert early and early == after[window]["folds"][: len(early)]


# --- the training script (backend/scripts/train_levelprob.py) ---------------------------


def history(days: float, seed: int = 4, start: int = T_JAN) -> tuple[pd.DataFrame, pd.DataFrame]:
    """M1 candles and the M15 candles built from them, all closed."""
    m1 = minutes(int(days * 1440), start=start, seed=seed)
    group = (m1["time"] - start) // 900
    m15 = (
        m1.groupby(group)
        .agg(time=("time", "first"), open=("open", "first"), high=("high", "max"), low=("low", "min"),
             close=("close", "last"), volume=("volume", "sum"))
        .reset_index(drop=True)
    )  # fmt: skip
    m15["closed"] = True
    return m1, m15


def write_history(tmp_path, m1: pd.DataFrame, m15: pd.DataFrame):
    m1_path, m15_path = tmp_path / "m1.csv", tmp_path / "m15.csv"
    m1.to_csv(m1_path, index=False)
    m15.to_csv(m15_path, index=False)
    return m15_path, m1_path


def fake_levels(candles, atr, as_of, price):
    """A level 0.8 ATR above and 1.6 ATR below, known one candle before ``as_of``."""
    a = float(atr.iloc[-1])
    return (
        SimpleNamespace(price=price + 0.8 * a, kind="swing_high", known_at=as_of - 900),
        SimpleNamespace(price=price - 1.6 * a, kind="swing_low", known_at=as_of - 900),
    )


class Log(list):
    def __call__(self, line: str) -> None:
        self.append(line)


def test_training_writes_a_checked_model_and_a_report(tmp_path):
    m1, m15 = history(12)
    m15_path, m1_path = write_history(tmp_path, m1, m15)
    out, report, log = tmp_path / "model.json", tmp_path / "report.md", Log()
    code = tl.train(
        m15_path, m1_path, out, report, lookback=150, levels_fn=fake_levels, clock=lambda: 1_800_000_000, out=log
    )
    assert code == 0, log
    stored = json.loads(out.read_text(encoding="utf-8"))
    lp.check_model(stored)
    assert (stored["version"], stored["tf_for_levels"], stored["k"], stored["lookback"]) == (2, "M15", 2, 150)
    assert stored["level_rule"] == lp.LEVEL_RULE and stored["hours"] == sessions.HOURS_LABEL
    assert stored["trained_at"] == 1_800_000_000
    assert stored["data_range"]["m15"]["count"] == len(m15) and stored["data_range"]["m1"]["holes"] == 0
    assert stored["data_range"]["from"] == int(m15["time"].iloc[99]) + 900  # the 100th candle's close
    for window, sides in stored["examples"].items():
        for side, c in sides.items():
            assert c["examples"] + c["no_level"] + c["no_atr"] + c["incomplete_m1"] + c["market_closed"] == c["decisions"]
            assert c["examples"] > 0
        # the last decisions' windows run past the M1 data and are excluded, more for longer windows
        assert sides["up"]["incomplete_m1"] == lp.WINDOWS[window] // 900
    # 12 days: no test month, so no skill and nothing shown
    assert all(w["metrics"]["skill"] is None and not any(b["shown"] for b in w["bins"]) for w in stored["windows"].values())
    text = report.read_text(encoding="utf-8")
    assert "Магадлал тооцоход өгөгдөл хүрэлцээгүй" in text and "## Window 4h" in text
    # The record describes this model: its rule, the assumed hours, and counts that add up.
    assert lp.LEVEL_RULE in text and sessions.HOURS_LABEL in text and "structure.untaken" in text
    assert "| market closed | examples |" in text
    c = stored["examples"]["1h"]["up"]
    assert f"| 1h | up | {c['decisions']} | {c['no_level']} | {c['no_atr']} | {c['incomplete_m1']} | {c['market_closed']} | {c['examples']} |" in text
    assert "not a pre-registered" in text and "Weekend" not in text


def test_the_labels_are_those_of_hit(tmp_path):
    m1, m15 = history(4)
    m1 = m1.drop(index=range(3000, 3010)).reset_index(drop=True)  # a ten-minute hole in the M1 data
    decisions = tl.decision_levels(m15, lookback=150, levels_fn=fake_levels)
    examples, counts = tl.build_examples(decisions, m1)
    assert counts["1h"]["up"]["incomplete_m1"] > 4
    sample = examples.sample(300, random_state=1)
    by_t = decisions.set_index("t")
    for row in sample.itertuples():
        upper, lower = by_t.loc[row.t, "upper"], by_t.loc[row.t, "lower"]
        up, down = lp.hit(m1, row.t, lp.WINDOWS[row.window], upper, lower)
        assert row.hit == (up if row.side == "up" else down)
        level = upper if row.side == "up" else lower
        assert row.x == pytest.approx(abs(level - by_t.loc[row.t, "price"]) / by_t.loc[row.t, "atr"])


def test_holes_are_never_built_over_and_nothing_after_t_is_passed(tmp_path):
    _, m15 = history(4)
    m15 = m15.drop(index=range(200, 203)).reset_index(drop=True)  # a hole after 200 candles
    seen = []

    def recording(candles, atr, as_of, price):
        times = candles["time"].to_numpy()
        assert (np.diff(times) == 900).all() and len(candles) <= 150
        assert times[-1] + 900 == as_of and price == candles["close"].iloc[-1]
        seen.append(as_of)
        return fake_levels(candles, atr, as_of, price)

    decisions = tl.decision_levels(m15, lookback=150, levels_fn=recording)
    times = m15["time"].to_numpy()
    expected = [int(t) + 900 for t in times[99:200]] + [int(t) + 900 for t in times[299:]]
    assert seen == expected and decisions["t"].tolist() == expected


def test_a_level_from_the_future_stops_the_run_and_writes_nothing(tmp_path):
    m1, m15 = history(3)
    m15_path, m1_path = write_history(tmp_path, m1, m15)

    def peeking(candles, atr, as_of, price):
        upper, lower = fake_levels(candles, atr, as_of, price)
        return SimpleNamespace(price=upper.price, kind="zone", known_at=as_of + 900), lower

    out = tmp_path / "model.json"
    with pytest.raises(RuntimeError, match="look-ahead"):
        tl.train(m15_path, m1_path, out, None, lookback=150, levels_fn=peeking, out=Log())
    assert not out.exists()


def test_missing_history_writes_nothing(tmp_path):
    log, out = Log(), tmp_path / "model.json"
    assert tl.train(tmp_path / "none.csv", tmp_path / "none1.csv", out, None, out=log) == 1
    assert not out.exists() and "STOPPED" in log[-1]


def test_the_week_slices_follow_the_assumed_new_york_hours_in_summer_and_winter():
    # Review 2026-12-07 (round 2): a fixed Friday 21:00 to Sunday 23:00 UTC span held the summer Sunday open and the
    # winter Friday close only; the winter Sunday open (23:00 UTC) fell outside it. The slices are now New York time.
    h = 3600
    winter_sunday = T_JAN + 2 * DAY  # 2027-01-03, the weekly open is 18:00 New York = 23:00 UTC
    summer_sunday = T_JAN - 180 * DAY  # 2026-07-05, the weekly open is 18:00 New York = 22:00 UTC
    winter_friday, summer_friday = T_JAN, T_JAN - 182 * DAY  # 2027-01-01 / 2026-07-03, the close 22:00 / 21:00 UTC
    for day, name in ((winter_sunday, "Sunday"), (summer_sunday, "Sunday"), (winter_friday, "Friday"), (summer_friday, "Friday")):
        assert pd.Timestamp(day, unit="s").day_name() == name
    opening = [
        (winter_sunday + 23 * h, 4 * h, True),  # the winter weekly open itself
        (winter_sunday + 23 * h + 59 * 60, 1800, True),
        (winter_sunday + 24 * h, 1800, False),  # Monday 00:00 UTC: an hour after the open
        (winter_sunday + 22 * h, 1800, False),  # before the open (closed; never an example)
        (summer_sunday + 22 * h, h, True),  # the summer weekly open
        (summer_sunday + 23 * h, h, False),
        (winter_sunday + 3 * DAY + 23 * h, h, False),  # a Wednesday after the daily break: not the weekly open
    ]
    for t, window, expected in opening:
        assert bool(tl.week_open(np.array([t]), window)[0]) is expected, (pd.Timestamp(t, unit="s"), window)
    closing = [
        (winter_friday + 21 * h + 1800, 1800, True),  # ends at 22:00 UTC = 17:00 New York, the winter close
        (winter_friday + 18 * h, 4 * h, True),
        (winter_friday + 20 * h, h, False),  # ends 16:00 New York: a full hour before
        (summer_friday + 20 * h, h, True),  # ends at 21:00 UTC = 17:00 New York, the summer close
        (summer_friday + 19 * h, h, False),
        (winter_friday - DAY + 21 * h, h, False),  # Thursday before the daily break: not the weekly close
    ]
    for t, window, expected in closing:
        assert bool(tl.week_close(np.array([t]), window)[0]) is expected, (pd.Timestamp(t, unit="s"), window)
    assert tl.week_open(np.array([winter_sunday, summer_sunday]), 1800).dtype == bool


def test_session_record_scores_the_week_open_close_and_the_rest_apart():
    monday, sunday_open = T_JAN + 3 * DAY + 10 * 3600, T_JAN + 2 * DAY + 23 * 3600  # 2027-01-04 10:00, 01-03 23:00 UTC
    friday_close = T_JAN + 21 * 3600 + 1800  # 2027-01-01 21:30 UTC: the 30 min window ends at the weekly close
    predictions = pd.DataFrame(
        {
            "t": [monday, monday + 900, sunday_open, sunday_open + 900, friday_close],
            "window": "30m",
            "side": ["up", "down", "up", "down", "up"],
            "x": [0.1, 1.2, 0.1, 3.5, 0.3],
            "bin": [0, 4, 0, 7, 1],
            "hit": [True, False, False, True, False],
            "p": [0.9, 0.2, 0.9, 0.05, 0.6],
            "climatology": 0.6,
        }
    )
    record = tl.session_record(predictions)
    market, weekend = record["30m"][tl.INSIDE], record["30m"][tl.WEEK_OPEN]
    assert record["30m"][tl.WEEK_CLOSE]["n"] == 1 and record["30m"][tl.WEEK_CLOSE]["hit_rate"] == 0.0
    assert (market["n"], market["hit_rate"]) == (2, 0.5)
    assert market["brier"] == pytest.approx((0.1**2 + 0.2**2) / 2)
    assert market["brier_climatology"] == pytest.approx((0.4**2 + 0.6**2) / 2)
    assert market["skill"] == pytest.approx(1 - 0.025 / 0.26)
    assert weekend["brier"] == pytest.approx((0.9**2 + 0.95**2) / 2)
    assert weekend["skill"] < 0
    assert market["bins"][0] == {"lo": 0.0, "hi": 0.25, "n": 1, "mean_predicted": 0.9, "observed": 1.0}
    assert weekend["bins"][7] == {"lo": 3.0, "hi": None, "n": 1, "mean_predicted": 0.05, "observed": 1.0}
    assert market["bins"][7]["n"] == 0 and market["bins"][7]["observed"] is None
    assert record["1h"][tl.INSIDE]["n"] == 0 and record["1h"][tl.INSIDE]["skill"] is None


def test_the_skill_interval_resamples_whole_weeks_and_is_repeatable():
    examples = planted(days=150)
    predictions = lp.walk_forward_predictions(examples)
    metrics = lp.walk_forward(examples)
    first, again = tl.skill_interval(predictions), tl.skill_interval(predictions)
    assert first == again
    for window, entry in first.items():
        assert entry["lo"] < metrics[window]["skill"] < entry["hi"]
        assert entry["blocks"] == len(np.unique((predictions.loc[predictions["window"] == window, "t"] - tl.MONDAY) // tl.WEEK))
    one_week = predictions[predictions["t"] < predictions["t"].min() + 3 * DAY]
    assert tl.skill_interval(one_week)["30m"]["lo"] is None


def test_training_with_test_months_records_the_interval_and_the_week_slices(tmp_path):
    m1, m15 = history(75, seed=6)
    m15_path, m1_path = write_history(tmp_path, m1, m15)
    out, report, log = tmp_path / "model.json", tmp_path / "report.md", Log()
    assert tl.train(m15_path, m1_path, out, report, lookback=150, levels_fn=fake_levels, out=log) == 0, log
    stored = json.loads(out.read_text(encoding="utf-8"))
    lp.check_model(stored)
    for window, entry in stored["windows"].items():
        n_test = entry["metrics"]["n_test"]
        assert n_test > 0
        slices = stored["session_record"][window]
        assert slices[tl.INSIDE]["n"] + slices[tl.WEEK_OPEN]["n"] + slices[tl.WEEK_CLOSE]["n"] == n_test
        for name in (tl.WEEK_OPEN, tl.WEEK_CLOSE):
            assert slices[name]["n"] > 0 and slices[tl.INSIDE]["n"] > slices[name]["n"]
        interval = stored["skill_interval"][window]
        assert interval["lo"] is not None and interval["lo"] <= interval["hi"]
    text = report.read_text(encoding="utf-8")
    assert "Rest of the week vs the hour after the weekly open" in text and "Skill 95% interval" in text
    assert "First hour after the weekly open" in text and "Last hour before the weekly close" in text
    assert "re-reads the model file" in log[-1]


def test_the_scripts_atr_is_exactly_the_indicator():
    from backend.app.core import indicators

    _, m15 = history(3, seed=21)
    for first, last in [(0, 287), (40, 200), (100, 114), (5, 12)]:
        candles = m15.iloc[first : last + 1].reset_index(drop=True)
        expected = indicators.atr(candles["high"], candles["low"], candles["close"], 14)
        pd.testing.assert_series_equal(tl.slice_atr(candles), expected, check_exact=True)


def test_real_structure_levels_are_causal_and_the_same_for_any_number_of_workers():
    _, m15 = history(6, seed=12)
    full = tl.decision_levels(m15, lookback=300)
    assert len(full) == len(m15) - 99
    assert full["upper"].notna().any() and full["lower"].notna().any()
    assert (full["upper_known_at"].dropna() <= full.loc[full["upper_known_at"].notna(), "t"]).all()
    cut = 400
    truncated = tl.decision_levels(m15.iloc[:cut], lookback=300)  # nothing after the cut exists here
    pd.testing.assert_frame_equal(truncated, full.iloc[: len(truncated)].reset_index(drop=True))
    old_chunk = tl.CHUNK
    try:
        tl.CHUNK = 150
        spread = tl.decision_levels(m15, lookback=300, workers=2)
    finally:
        tl.CHUNK = old_chunk
    pd.testing.assert_frame_equal(spread, full)


# --- market hours (2026-12-07 review fix) ------------------------------------------------------


def test_windows_count_only_when_spot_gold_is_open_throughout():
    from backend.app.core import sessions

    # 2026-12-01 (a Tuesday) 15:00 UTC = 10:00 New York: open for the next 4 h.
    tuesday = 1796137200
    assert sessions.is_open(tuesday)
    assert lp.window_open(tuesday, 1800) and lp.window_open(tuesday, 14400)
    # 20:30 UTC = 15:30 New York: a 4 h window reaches the 17:00-18:00 New York daily break.
    late = tuesday + 5 * 3600 + 1800
    assert lp.window_open(late, 1800) and not lp.window_open(late, 14400)
    # Saturday: closed.
    saturday = tuesday + 4 * 86400
    assert not lp.window_open(saturday, 1800)
    times = np.array([tuesday, late, saturday, tuesday + 900, late + 3600], dtype="int64")
    for length in lp.WINDOWS.values():
        assert lp.open_windows(times, length).tolist() == [lp.window_open(int(x), length) for x in times]
    assert lp.open_windows(np.array([], dtype="int64"), 1800).size == 0


# --- review 2026-12-07, round 3 (the second outside review) ----------------------------------------------------


def test_first_reach_is_hits_rule_on_the_minutes_so_far():
    # The server marks a side decided once a closed minute inside the window reached it: hit's rule, on a window
    # that may still run or have a hole; a side not reached yet is None (undecided, never a miss).
    m1 = flat(100)
    m1.loc[49, "high"] = 999.0  # opens before t: outside
    m1.loc[53, "low"] = 99.0  # the 4th minute of the window, exactly at the level
    m1.loc[57, "low"] = 50.0  # a later one too: the first counts
    t = T_JAN + 60 * 50
    assert lp.first_reach(m1, t, 1800, 101.0, 99.0) == (None, t + 180)
    assert lp.first_reach(m1, t, 1800, None, None) == (None, None)
    # A window still running (only its first 6 minutes there) and one with a hole are decided where reached.
    assert lp.first_reach(m1.iloc[:56], t, 1800, 101.0, 99.0) == (None, t + 180)
    assert lp.hit(m1.iloc[:56], t, 1800, 101.0, 99.0) == (None, None)  # hit waits for the whole window
    holed = m1.drop(index=60).reset_index(drop=True)
    assert lp.first_reach(holed, t, 1800, 101.0, 99.0) == (None, t + 180)
    # A minute still forming is left out (its values are not final), as in hit.
    m1.loc[53, "closed"] = False
    assert lp.first_reach(m1, t, 1800, 101.0, 99.0) == (None, t + 420)
    with pytest.raises(ValueError):
        lp.first_reach(m1, t, 0, 101.0, 99.0)
    with pytest.raises(ValueError):
        lp.first_reach(m1, t, 1800, math.nan, None)


def test_first_reach_agrees_with_hit_on_every_complete_window():
    m1 = minutes(3000, seed=9)
    rng = np.random.default_rng(5)
    for _ in range(200):
        t = int(T_JAN + 60 * rng.integers(0, 2700))
        window = int(rng.choice(list(lp.WINDOWS.values())))
        close = float(m1.loc[m1["time"] <= t, "close"].iloc[-1]) if (m1["time"] <= t).any() else 4000.0
        upper, lower = close + float(rng.uniform(0.05, 6)), close - float(rng.uniform(0.05, 6))
        hit_up, hit_down = lp.hit(m1, t, window, upper, lower)
        up, down = lp.first_reach(m1, t, window, upper, lower)
        if hit_up is not None:
            assert hit_up == (up is not None) and hit_down == (down is not None), (t, window)
        for at, level, high in ((up, upper, True), (down, lower, False)):
            if at is not None:
                assert t <= at < t + window
                before = m1[(m1["time"] >= t) & (m1["time"] < at)]
                assert not ((before["high"] >= level).any() if high else (before["low"] <= level).any())


def wf_rows(times: list[int], hits: list[bool], p: list[float], x: list[float] | None = None,
            folds: list[int] | None = None, window: str = "30m") -> pd.DataFrame:
    """Walk-forward test rows in the shape of lp.walk_forward_predictions."""
    count = len(times)
    x = x or [0.1] * count
    return pd.DataFrame({
        "t": times, "window": window, "side": "up", "x": x, "bin": [lp.bin_index(v) for v in x], "hit": hits, "p": p,
        "climatology": 0.5, "n_bin_train": 500, "fold_start": folds or [T_JAN] * count,
    })


def test_the_week_slices_give_the_mean_probability_beside_the_hit_rate():
    # Review round 2: a skill above 0 was read as calibration. Each slice now says what was predicted on average.
    record = tl.session_record(wf_rows([T_JAN + 3 * DAY + 10 * 3600] * 2, [True, False], [0.9, 0.2]))
    rest = record["30m"][tl.INSIDE]
    assert rest["mean_predicted"] == pytest.approx(0.55) and rest["hit_rate"] == 0.5
    assert record["30m"][tl.WEEK_OPEN]["mean_predicted"] is None  # no rows


def test_the_time_of_day_record_groups_rows_by_the_new_york_hour_the_window_starts_in():
    # 2027-01-04 is a Monday in US winter time: New York = UTC - 5. 13:00 UTC = 08:00 New York; 18:00 UTC = 13:00;
    # 23:30 UTC = 18:30; 07:00 UTC = 02:00. In summer (2026-07-06, a Monday) New York = UTC - 4: 12:15 UTC = 08:15.
    monday, summer = T_JAN + 3 * DAY, T_JAN - 179 * DAY
    assert pd.Timestamp(summer, unit="s").day_name() == "Monday"
    times = [monday + 13 * 3600, monday + 13 * 3600 + 900, monday + 18 * 3600, monday + 23 * 3600 + 1800,
             monday + 7 * 3600, summer + 12 * 3600 + 900]
    hits = [True, True, False, True, False, True]
    p = [0.3, 0.5, 0.6, 0.2, 0.4, 0.3]
    folds = [T_JAN, T_JAN + 31 * DAY, T_JAN, T_JAN, T_JAN, T_JAN - 184 * DAY]
    record = tl.time_of_day_record(wf_rows(times, hits, p, folds=folds))["30m"]
    hours = {row["hour"]: row for row in record["hours"]}
    assert sorted(hours) == [2, 8, 13, 18]
    assert hours[8]["n"] == 3 and hours[8]["observed"] == 1.0 and hours[8]["mean_predicted"] == pytest.approx(1.1 / 3)
    assert (hours[8]["folds"], hours[8]["folds_above"]) == (3, 3)
    assert (hours[13]["n"], hours[13]["observed"], hours[13]["folds_above"]) == (1, 0.0, 0)
    groups = record["groups"]
    assert groups[tl.NY_MORNING]["n"] == 3 and groups[tl.NY_MORNING]["hit_rate"] == 1.0
    assert groups[tl.NY_AFTERNOON]["n"] == 1 and groups[tl.NY_EVENING]["n"] == 1 and groups[tl.OTHER_HOURS]["n"] == 1
    assert sum(g["n"] for g in groups.values()) == sum(h["n"] for h in hours.values()) == len(times)
    assert groups[tl.NY_MORNING]["mean_predicted"] == pytest.approx(1.1 / 3)
    assert groups[tl.NY_MORNING]["bins"][0]["n"] == 3
    assert tl.time_of_day_record(wf_rows(times, hits, p))["1h"]["hours"] == []


def test_the_inside_bins_record_splits_the_nearest_and_the_farthest_bin():
    x = [0.01, 0.04, 0.22, 3.5, 6.0, 12.0, 1.2]
    record = tl.inside_bins_record(wf_rows([T_JAN + 900 * i for i in range(7)], [True, True, False, True, False, False, True],
                                           [0.8, 0.8, 0.8, 0.1, 0.1, 0.1, 0.3], x=x))["30m"]
    spans = [(part["lo"], part["hi"]) for part in record]
    assert spans == [(0.0, 0.05), (0.05, 0.1), (0.1, 0.15), (0.15, 0.2), (0.2, 0.25),
                     (3.0, 4.0), (4.0, 5.0), (5.0, 7.0), (7.0, 10.0), (10.0, None)]
    assert record[0] == {"lo": 0.0, "hi": 0.05, "n": 2, "mean_predicted": pytest.approx(0.8), "observed": 1.0}
    assert record[4]["n"] == 1 and record[4]["observed"] == 0.0
    assert record[7]["n"] == 1 and record[9]["n"] == 1 and record[6]["n"] == 0 and record[6]["observed"] is None
    assert sum(part["n"] for part in record) == 6  # the 1.2 ATR row is in neither bin


def test_training_records_the_time_of_day_and_inside_bins_and_the_report_prints_calibration(tmp_path):
    m1, m15 = history(75, seed=6)
    m15_path, m1_path = write_history(tmp_path, m1, m15)
    out, report, log = tmp_path / "model.json", tmp_path / "report.md", Log()
    assert tl.train(m15_path, m1_path, out, report, lookback=150, levels_fn=fake_levels, out=log) == 0, log
    stored = json.loads(out.read_text(encoding="utf-8"))
    for window, entry in stored["windows"].items():
        n_test = entry["metrics"]["n_test"]
        day = stored["time_of_day_record"][window]
        assert sum(row["n"] for row in day["hours"]) == n_test == sum(g["n"] for g in day["groups"].values())
        assert all(0 <= row["hour"] < 24 and row["folds_above"] <= row["folds"] for row in day["hours"])
        for name in (tl.INSIDE, tl.WEEK_OPEN, tl.WEEK_CLOSE):
            assert "mean_predicted" in stored["session_record"][window][name]
        assert len(stored["inside_bins_record"][window]) == 10
    text = report.read_text(encoding="utf-8")
    assert "By the New York hour the window starts in" in text and "Inside the nearest and the farthest bin" in text
    assert "Last hour before the weekly close (window ends after Friday 16:00 New York): " in text
    line = next(line for line in text.splitlines() if line.startswith("- Last hour before the weekly close"))
    assert "mean predicted" in line and "observed" in line and "points" in line  # calibration before the skill
    assert "not that the probabilities are right (calibrated)" in text
