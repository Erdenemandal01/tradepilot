import json

import numpy as np
import pandas as pd
import pytest

from backend.app import selective
from backend.app.core import multiframe, rangecone
from backend.scripts import evaluate_signal_direction as audit
from backend.tests.test_evaluate_signal_direction import event


def model_artifact(passing=True):
    count = len(selective.FEATURE_COLUMNS)
    records = {}
    for tf in multiframe.TIMEFRAMES:
        totals = [5 if passing and tf == "M1" and d < 20 else 0 for d in range(selective.TEST_DAYS)]
        records[tf] = {"issued": 200, "selected_issued": sum(totals),
                       "scored_by_day": totals, "correct_by_day": totals.copy()}
    return {"version": selective.VERSION, "feed": {"source": "binance", "symbol": "XAUUSDT"},
            "cutoff": .70, "splits_utc": list(selective.SPLITS), "features": list(selective.FEATURE_COLUMNS),
            "horizon_steps": {tf: rangecone.HORIZON_STEPS[tf] for tf in multiframe.TIMEFRAMES},
            "coefficient_order": list(selective.COEFFICIENT_NAMES),
            "fits": {s: {"issued": 200, "scored": 200, "correct": 99} for s in ("train", "calibration")},
            "parameters": {"median": [0.]*count, "mean": [0.]*count, "scale": [1.]*count,
                           "weights": [3.] + [0.]*(len(selective.COEFFICIENT_NAMES)-1), "calibration": [0., 1.]},
            "holdout": records}


def input_values():
    return {"source": "binance", "symbol": "XAUUSDT", "timeframe": "M1", "side": "BUY",
            "signal_time": selective.SPLITS[-1] + 60, "features": event(0)}


def test_threshold_can_never_bypass_held_out_time_feed_and_evidence(tmp_path):
    path = tmp_path / "model.json"
    inputs = input_values()
    path.write_text(json.dumps(model_artifact(False)), encoding="utf8")
    unverified = selective.load_model(path, "binance", "XAUUSDT")
    assert unverified and selective.validation_counts(unverified, "binance", "XAUUSDT", "M1") == (200, 0, 0, 0)
    assert selective.assess(unverified, **inputs) == {"status": "unverified", "probability": None}
    path.write_text(json.dumps(model_artifact()), encoding="utf8")
    model = selective.load_model(path, "binance", "XAUUSDT")
    assert model and selective.assess(model, **inputs)["status"] == "selected"
    for replacement in ({"source": "another"}, {"symbol": "XAUUSD"}, {"timeframe": "M30"},
                        {"signal_time": model.test_end}, {"side": "HOLD"}, {"features": {}}):
        assert selective.assess(model, **{**inputs, **replacement})["status"] == "unverified"
    assert selective.load_model(path, "another", "XAUUSDT") is None
    assert selective.load_model(path, "binance", "XAUUSD") is None
    inputs["features"]["body_atr"] = np.nan
    assert selective.assess(model, **inputs)["status"] == "unverified"


@pytest.mark.parametrize("side", ["BUY", "SELL"])
def test_direction_must_be_confirmed_by_the_recent_closes_and_not_overextended(side):
    model = selective.check_model(model_artifact(), "binance", "XAUUSDT")
    values = {**input_values(), "side": side}
    assert selective.assess(model, **values)["status"] == "selected"
    for field, change in (("body_atr", 0.), ("body_atr", -.1), ("return_1_atr", -.5),
                          ("return_4_atr", 0.), ("ema20_distance_atr", -.2), ("ema20_distance_atr", 1.01)):
        held = selective.assess(model, **{**values, "features": {**values["features"], field: change}})
        assert held["status"] == "hold" and held["probability"] > .70


@pytest.mark.parametrize("corruption", ["finite", "dimension", "chronology", "counts", "order", "cutoff", "version",
                                       "before_timing_filter"])
def test_rejects_unusable_artifact(tmp_path, corruption):
    value = model_artifact()
    if corruption == "finite":
        value["parameters"]["mean"][1] = float("nan")
    elif corruption == "dimension":
        value["parameters"]["weights"].pop()
    elif corruption == "chronology":
        value["splits_utc"][2] = value["splits_utc"][1]
    elif corruption == "counts":
        value["holdout"]["M1"]["correct_by_day"][0] = 6
    elif corruption == "order":
        value["features"].reverse()
    elif corruption == "cutoff":
        value["cutoff"] = .65
    elif corruption == "before_timing_filter":
        value["version"] = 1
    else:
        value["version"] = True
    path = tmp_path / "model.json"
    path.write_text(json.dumps(value), encoding="utf8")
    assert selective.load_model(path, "binance", "XAUUSDT") is None


def test_atomic_export_matches_offline_scores(tmp_path):
    events = []
    splits = tuple(audit._utc_date(day) for day in ("2026-05-01", "2026-08-01", "2026-09-10", "2026-10-15"))
    for start in splits[:2]:
        events.extend(event(start + i*3600, "correct" if i%2 else "wrong", body_atr=i%2) for i in range(100))
    events.extend(event(splits[2] + d*86400 + n*3600, body_atr=1.)
                  for d in range(21) for n in range(5))
    path = tmp_path / "model.json"
    result = audit.evaluate(pd.DataFrame(events), model_out=path, source="binance", symbol="XAUUSDT",
                            splits=splits, closed_minutes=np.arange(splits[0], splits[-1], 60))
    model = selective.load_model(path, "binance", "XAUUSDT")
    assert result["splits_utc"] == list(splits) and model.test_end == splits[-1]
    features = event(0, body_atr=1.)
    inputs = {**input_values(), "features": features, "signal_time": splits[-1] + 60}
    assert selective.assess(model, **{**inputs, "signal_time": splits[-1]})["status"] == "unverified"
    outcome = selective.assess(model, **inputs)
    assert outcome["status"] == "selected"
    assert outcome["probability"] == pytest.approx(result["maximum_test_confidence"])
    assert selective.validation_counts(model, "binance", "XAUUSDT", "M1") == (105, 105, 105, 105)
    weak = selective.assess(model, **{**inputs, "features": dict.fromkeys(selective.FEATURE_COLUMNS, 0.)})
    assert weak["status"] == "hold" and weak["probability"] < selective.CUTOFF


def test_unresolved_eligible_call_blocks_both_timeframe_and_pooled_evidence():
    artifact = model_artifact()
    group = artifact["holdout"]["M1"]
    group["selected_issued"] += 1
    model = selective.check_model(artifact, "binance", "XAUUSDT")
    for tf in ("all", "M1"):
        assert model.evidence[tf]["unresolved_eligible"] == 1
        assert not model.evidence[tf]["meets_evidence_gate"]
    group["end_censored"] = 1
    resolved = selective.check_model(artifact, "binance", "XAUUSDT")
    assert resolved.evidence["M1"]["meets_evidence_gate"]
    group["end_censored"] = 2
    with pytest.raises(ValueError, match="inconsistent held-out"):
        selective.check_model(artifact, "binance", "XAUUSDT")
