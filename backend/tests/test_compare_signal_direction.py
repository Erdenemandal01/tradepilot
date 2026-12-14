import math

import numpy as np
import pandas as pd
import pytest

from backend.scripts import compare_signal_direction as comparison
from backend.scripts import evaluate_signal_direction as audit
from backend.tests.test_evaluate_signal_direction import event


def test_comparison_uses_mature_labels_and_identical_timing_gate(monkeypatch):
    rows = pd.DataFrame([
        event(audit.CAL_START - 1800), event(audit.CAL_START - 60),
        event(audit.TEST_START - 1800), event(audit.TEST_START - 60),
        event(audit.TEST_START), event(audit.TEST_START + 60, "wrong", side="SELL", body_atr=-.1),
        event(audit.TEST_START + 120, "flat"), event(audit.TEST_END - 60),
    ])
    widths = []

    def fit(train, calibration, columns):
        assert train.signal_time.tolist() == [audit.CAL_START - 1800]
        assert calibration.signal_time.tolist() == [audit.TEST_START - 1800]
        widths.append(len(columns))
        return {}

    monkeypatch.setattr(audit, "_fit", fit)
    monkeypatch.setattr(audit.selective, "predict", lambda *_: np.array([.70, .99, .40, .8]))
    result = comparison.compare(rows)
    assert widths == [len(audit.FEATURE_COLUMNS), len(audit.FEATURE_COLUMNS) + 3]
    for name in ("current", "nonlinear"):
        model = result[name]
        assert model["raw"]["scored"] == 3
        assert model["raw"]["brier"] == pytest.approx((.3**2 + .99**2 + .4**2) / 3)
        assert model["raw"]["log_loss"] == pytest.approx(-math.log(.70 * .01 * .60) / 3)
        assert model["timely"]["scored"] == 2
        assert model["selected"]["issued"] == 2
        assert model["selected"]["correct"] == model["selected"]["scored"] == 1
        assert model["selected"]["end_censored"] == 1


def test_nonlinear_inputs_use_only_the_episode_and_retain_incomplete_context():
    row = event(audit.TEST_START, ema20_distance_atr=1.5, h1_score=3, h4_score=-2, atr_fraction=.002)
    events = pd.DataFrame([row, {**row, "h4_score": np.nan, "outcome": "wrong"}])
    inputs = comparison.interactions(events)
    assert inputs["extension_atr"].iloc[0] == .5
    assert inputs["body_fraction"].iloc[0] == pytest.approx(.0004)
    assert inputs["context_momentum"].iloc[0] == pytest.approx(-1.2)
    assert np.isnan(inputs["context_momentum"].iloc[1])
    assert "extension_atr" not in events
