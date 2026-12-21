"""The level-hit live record's calibration line (backend/app/analysis.py ``live_calibration``; stats-record spec 2026-12-21).

"Shown on average X%, reached Y%": the mean probability shown over the current model's scored rows, the share of
those targets reached, their gap, and the gap's week-block interval only from levelprob.LIVE_MIN_WEEKS weeks, with
the very draws of ``live_skill``. Descriptive only: no verdict, the reading rule unchanged. Every file in tmp_path.
"""

from __future__ import annotations

import json
import sqlite3

import numpy as np
import pytest

from backend.app import analysis as an
from backend.app.core import levelprob as lp

FEED = ("fake", "XAUTEST")
MODEL = 1_795_000_000
WEEK0 = an.MONDAY + 2_968 * an.WEEK  # a Monday 00:00 UTC (2026-11-23)
CALIBRATION = {"mean_prob", "reached_share", "calibration_gap", "gap_lo", "gap_hi"}


def eight_weeks() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    n = np.array([40.0, 55.0, 61.0, 38.0, 70.0, 52.0, 47.0, 66.0])
    hits = np.array([15.0, 19.0, 25.0, 11.0, 30.0, 18.0, 17.0, 26.0])
    prob_sum = np.array([16.4, 22.0, 24.5, 15.9, 28.1, 21.3, 19.0, 27.2])
    return n, hits, prob_sum


def test_live_calibration_is_shown_against_reached_with_their_gap():
    got = an.live_calibration(np.array([4.0, 6.0]), np.array([1.0, 2.0]), np.array([1.6, 2.4]))
    assert set(got) == CALIBRATION
    assert got["mean_prob"] == 0.4 and got["reached_share"] == 0.3
    assert got["calibration_gap"] == pytest.approx(-0.1, abs=1e-6)
    assert got["gap_lo"] is None and got["gap_hi"] is None  # 2 weeks: no interval
    for value in ("mean_prob", "reached_share", "calibration_gap"):
        assert got[value] == round(got[value], 6)
    third = an.live_calibration(np.array([3.0]), np.array([1.0]), np.array([1.0]))
    assert (third["mean_prob"], third["reached_share"], third["calibration_gap"]) == (0.333333, 0.333333, 0.0)
    nothing = {key: None for key in CALIBRATION}
    assert an.live_calibration(np.array([]), np.array([]), np.array([])) == nothing
    assert an.live_calibration(np.array([0.0]), np.array([0.0]), np.array([0.0])) == nothing
    assert an._no_calibration() == nothing


def test_the_gap_interval_needs_eight_weeks_and_uses_the_draws_of_the_live_skill():
    n, hits, prob_sum = eight_weeks()
    got = an.live_calibration(n, hits, prob_sum)
    picks = np.random.default_rng(lp.LIVE_SEED).integers(0, n.size, (lp.LIVE_DRAWS, n.size))
    gaps = hits[picks].sum(1) / n[picks].sum(1) - prob_sum[picks].sum(1) / n[picks].sum(1)
    lo, hi = np.percentile(gaps, [2.5, 97.5])
    assert (got["gap_lo"], got["gap_hi"]) == (round(float(lo), 6), round(float(hi), 6))
    assert got["gap_lo"] < got["calibration_gap"] < got["gap_hi"]
    assert got["calibration_gap"] == round(hits.sum() / n.sum() - prob_sum.sum() / n.sum(), 6)
    # The same picks are the live skill's: its interval recomputed from them matches what live_skill gives.
    squared = np.array([8.0, 11.0, 12.5, 7.9, 14.0, 10.2, 9.8, 13.1])
    c = 0.4
    reference = n * c * c - 2.0 * c * hits + hits
    skill = 1.0 - squared[picks].sum(1) / reference[picks].sum(1)
    s_lo, s_hi = np.percentile(skill, [2.5, 97.5])
    live = an.live_skill(n, hits, squared, c)
    assert (live["skill_lo"], live["skill_hi"]) == (round(float(s_lo), 6), round(float(s_hi), 6))
    for weeks in (1, 7):
        few = an.live_calibration(n[:weeks], hits[:weeks], prob_sum[:weeks])
        assert few["calibration_gap"] is not None and few["gap_lo"] is None and few["gap_hi"] is None
    assert lp.LIVE_MIN_WEEKS == 8 and an.live_calibration(n, hits, prob_sum) == got  # repeatable


# --- PredictionLog.summary --------------------------------------------------------------------------------


def write_rows(path, rows: list[dict]) -> None:
    db = sqlite3.connect(str(path))
    try:
        db.executescript(an.SCHEMA)
        for row in rows:
            db.execute(
                "INSERT INTO predictions (source, symbol, candle_time, computed_at, window_name, window_start, window_end, "
                "side, target, kind, label_mn, known_at, price, atr, x, prob, n, why, model_trained_at, status) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 2010.0, 'swing_high', 'swing', ?, 2000.0, 5.0, 2.0, ?, 400, NULL, ?, ?)",
                (row.get("source", FEED[0]), row.get("symbol", FEED[1]), row["candle_time"], row["candle_time"] + 905,
                 row.get("window", "1h"), row["candle_time"] + 900, row["candle_time"] + 900 + 3600, row["side"],
                 row["candle_time"] - 3600, row["prob"], row.get("model", MODEL), row["status"]),
            )  # fmt: skip
        db.commit()
    finally:
        db.close()


def row(at: int, side: str, prob: float | None, status: str, **extra) -> dict:
    return {"candle_time": at, "side": side, "prob": prob, "status": status, **extra}


def test_summary_counts_only_the_current_models_scored_rows_and_their_distinct_closes(tmp_path):
    t = WEEK0 + 2 * 86400 + 10 * 3600
    rows = [
        row(t, "up", 0.40, "hit"), row(t, "down", 0.30, "miss"),  # one close, two scored rows
        row(t + 900, "up", 0.50, "hit"), row(t + 900, "down", None, "hit"),  # no probability shown: not scored
        row(t + 1800, "up", 0.20, "miss"), row(t + 1800, "down", 0.25, "pending"),
        row(t + 2700, "up", 0.60, "excluded"), row(t + 2700, "down", 0.35, "miss"),
        row(t + 3600, "up", 0.90, "hit", model=MODEL + 7), row(t + 3600, "down", 0.10, "miss", model=None),  # other models
        row(t + 4500, "up", 0.70, "hit", symbol="OTHER"),  # another feed
        row(t, "up", 0.80, "hit", window="30m"),  # another window
    ]  # fmt: skip
    path = tmp_path / "level_predictions.db"
    write_rows(path, rows)
    log = an.PredictionLog(path, FEED)
    try:
        record = log.summary(MODEL, None)["1h"]
        with_skill = log.summary(MODEL, {"1h": 0.4, "30m": 0.4, "4h": 0.4})["1h"]
        empty = log.summary(MODEL + 99, None)["4h"]
    finally:
        log.close()
    scored = [0.40, 0.30, 0.50, 0.20, 0.35]  # hit, miss, hit, miss, miss
    assert (record["settled"], record["hits"], record["scored"], record["scored_hits"]) == (6, 3, 5, 2)
    assert record["closes"] == 4  # t, t + 900, t + 1800, t + 2700
    assert record["pending"] == 1 and record["excluded"] == 1 and record["other_models"] == 2
    assert record["mean_prob"] == round(sum(scored) / 5, 6) == 0.35
    assert record["reached_share"] == round(record["scored_hits"] / record["scored"], 6) == 0.4
    assert record["calibration_gap"] == pytest.approx(0.05, abs=1e-6)
    assert record["gap_lo"] is None and record["gap_hi"] is None
    # Without the model's base rate the calibration is still given; the skill is not.
    assert record["skill"] is None and record["brier_reference"] is None and record["weeks"] == 0
    assert {k: with_skill[k] for k in CALIBRATION} == {k: record[k] for k in CALIBRATION}
    assert with_skill["skill"] is not None and with_skill["weeks"] == 1
    assert empty["scored_hits"] == 0 and empty["closes"] == 0 and {k: empty[k] for k in CALIBRATION} == {k: None for k in CALIBRATION}
    json.dumps(record, allow_nan=False)


def test_summary_gives_the_gap_interval_from_eight_weeks_of_rows(tmp_path):
    rng = np.random.default_rng(3)
    rows, n, hits, prob_sum = [], [], [], []
    for week in range(8):
        count = int(rng.integers(5, 12))
        week_hits, week_prob = 0, 0.0
        for j in range(count):
            prob = round(float(rng.uniform(0.1, 0.8)), 3)
            hit = bool(rng.random() < prob)
            rows.append(row(WEEK0 + week * an.WEEK + 3600 + j * 900, "up", prob, "hit" if hit else "miss"))
            week_hits += hit
            week_prob += prob
        n.append(count)
        hits.append(week_hits)
        prob_sum.append(week_prob)
    path = tmp_path / "level_predictions.db"
    write_rows(path, rows)
    log = an.PredictionLog(path, FEED)
    try:
        record = log.summary(MODEL, None)["1h"]
    finally:
        log.close()
    want = an.live_calibration(np.array(n, float), np.array(hits, float), np.array(prob_sum, float))
    assert want["gap_lo"] is not None
    assert {k: record[k] for k in CALIBRATION} == pytest.approx(want, abs=1e-6)
    assert record["closes"] == record["scored"] == sum(n) and record["verdict"] is None
