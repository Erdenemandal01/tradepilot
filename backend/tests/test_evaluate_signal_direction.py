import numpy as np
import pandas as pd
import pytest

from backend.scripts import evaluate_signal_direction as audit


def event(at, outcome="correct", *, horizon=1800, **features):
    return {"signal_time": at, "target_time": at + horizon, "outcome": outcome,
            "timeframe": "M1", "side": "BUY", **dict.fromkeys(audit.FEATURE_COLUMNS, 0.),
            "return_1_atr": .3, "return_4_atr": .6, "body_atr": .2, "ema20_distance_atr": .8, **features}


def test_strict_splits_and_selected_call_denominators(monkeypatch):
    events = pd.DataFrame([
        event(audit.CAL_START - 1800), event(audit.CAL_START - 60),
        event(audit.TEST_START - 1800, "wrong"), event(audit.TEST_START - 60, "wrong"),
        event(audit.TEST_START, "wrong"), event(audit.TEST_START + 1800),
        event(audit.TEST_START + 3600, "flat"), event(audit.TEST_END - 60),
    ])

    def fit(train, calibration):
        assert train.signal_time.tolist() == [audit.CAL_START - 1800]
        assert calibration.signal_time.tolist() == [audit.TEST_START - 1800]
        return {}

    monkeypatch.setattr(audit, "_fit", fit)
    monkeypatch.setattr(audit.selective, "predict", lambda *args: np.array([0.699, 0.70, 0.85, 0.8]))
    result = audit.evaluate(events)
    metrics = result["holdout"]["all"]
    assert metrics["all"]["scored"] == 3 and metrics["all"]["correct"] == 1
    assert metrics["selection_fraction"] == .75
    assert metrics["selected"]["issued"] == 3 and metrics["selected"]["scored"] == 2
    assert metrics["selected"]["correct"] == metrics["selected"]["flat"] == 1
    assert metrics["selected"]["accuracy"] == .5 and metrics["selected"]["unresolved_or_outside"] == 1
    assert metrics["selected"]["end_censored"] == 1 and metrics["selected"]["unresolved_eligible"] == 0
    assert metrics["selected"]["lower_95_conservative"] is None and not metrics["selected"]["meets_evidence_gate"]
    assert result["holdout"]["H1"]["all"]["accuracy"] is None


def test_model_uses_past_only_and_declines_inadequate_fits():
    train = pd.DataFrame([event(audit.TRAIN_START + n * 3600, "correct" if n % 2 else "wrong",
                                body_atr=n % 2, atr_fraction=np.nan) for n in range(80)])
    calibration = train.assign(signal_time=train.signal_time + audit.CAL_START - audit.TRAIN_START)
    test = pd.DataFrame([event(audit.TEST_START, body_atr=1)])
    params = audit._fit(train, calibration)
    prior_chance = audit.selective.predict(params, *audit._inputs(test))
    additional = pd.concat([test.assign(outcome="wrong"), test.assign(body_atr=1e15, atr_fraction=999.)])
    other_chances = audit.selective.predict(params, *audit._inputs(additional))
    assert .70 < prior_chance[0] <= 1
    assert np.isclose(prior_chance[0], other_chances[0])
    assert audit._fit(train, calibration.iloc[:1]) is None
    assert audit._fit(train.assign(outcome="flat"), calibration) is None


def test_timing_filter_runs_before_counting_high_confidence_calls(monkeypatch):
    start = audit.TEST_START
    events = pd.DataFrame([
        event(start, side="SELL", body_atr=-.2),  # bullish candle during a SELL
        event(start + 60, "wrong", side="SELL", return_1_atr=-.1),
        event(start + 120, return_4_atr=-.1),
        event(start + 180, ema20_distance_atr=1.01),
        event(start + 240, "wrong", ema20_distance_atr=1.),
        event(start + 300, side="SELL"),
    ])
    monkeypatch.setattr(audit, "_fit", lambda *_: {})
    monkeypatch.setattr(audit.selective, "predict", lambda *_: np.array([.99] * 5 + [.69]))
    result = audit.evaluate(events)["holdout"]
    for tf in ("M1", "all"):
        assert result[tf]["all"]["issued"] == 6
        assert result[tf]["timing_only"]["issued"] == 2
        assert result[tf]["timing_only"]["correct"] == 1
        assert result[tf]["selected"]["issued"] == 1
        assert result[tf]["selected"]["correct"] == 0


def test_evidence_gate_applies_independent_lower_bound_and_days():
    first = audit.TEST_START
    days = audit.selective.TEST_DAYS
    rows = pd.DataFrame([event(first + day * audit.DAY + n * 1800)
                         for day in range(20) for n in range(5)]).assign(scored=True)
    perfect = audit._accuracy(rows, first, days)
    assert .7 < perfect["lower_95_conservative"] < 1 and perfect["meets_evidence_gate"]
    assert not audit._accuracy(rows.assign(signal_time=first), first, days)["meets_evidence_gate"]
    missing = pd.DataFrame([event(first, "unavailable")]).assign(scored=False)
    incomplete = audit._accuracy(pd.concat([rows, missing]), first, days)
    assert incomplete["unresolved_eligible"] == 1 and not incomplete["meets_evidence_gate"]
    rows.loc[:29, "outcome"] = "wrong"
    borderline = audit._accuracy(rows, first, days)
    assert borderline["accuracy"] == .7 and not borderline["meets_evidence_gate"]


def test_incomplete_archive_or_future_cutoff_cannot_replace_model(tmp_path, monkeypatch):
    path = tmp_path / "filter.json"
    path.write_text("keep")
    closed = np.arange(audit.TRAIN_START, audit.TEST_END, 60)
    options = dict(model_out=path, source="binance", symbol="XAUUSDT")
    with pytest.raises(ValueError, match="required closed M1"):
        audit.evaluate(pd.DataFrame(), **options, closed_minutes=closed[:-1])
    with pytest.raises(ValueError, match="1 required closed M1"):
        audit.evaluate(pd.DataFrame(), **options, closed_minutes=np.delete(closed, 100))
    monkeypatch.setattr(audit.time, "time", lambda: audit.TEST_END - 1)
    with pytest.raises(ValueError, match="not ended"):
        audit.evaluate(pd.DataFrame(), **options, closed_minutes=closed)
    assert path.read_text() == "keep"
