"""Direction labels cover a fixed, complete future path; features stop at the decision close."""

import numpy as np
import pandas as pd
import pytest

from backend.app.core import multiframe as mt
from backend.scripts import signal_direction_data as study


AT = 1_797_897_600  # UTC H4 boundary


def sample_frames():
    times = np.arange(AT - 5 * 60, AT + 31 * 60, 60)
    close = 100 + (times - AT) / 60
    table = pd.DataFrame({"close": close, "open": close - .5, "atr": 2., "ema20": close - 3.,
                          "run_start": 0}, index=times)
    frames = {"M1": mt.ScoredFrame("M1", 60, table)}
    for tf, step in (("H1", 3600), ("H4", 14400)):
        context = pd.DataFrame({"score": [-2, 5]}, index=[AT, AT + step])
        frames[tf] = mt.ScoredFrame(tf, step, context)
    return frames


@pytest.mark.parametrize(("side", "expected", "sign"), [("BUY", "correct", 1), ("SELL", "wrong", -1)])
def test_target_and_features_are_aligned_to_the_side_and_decision(side, expected, sign):
    frames = sample_frames()
    event = {"timeframe": "M1", "signal_time": AT, "side": side}
    row = study._measure([event], frames).iloc[0]
    assert (row.outcome, row.anchor, row.target_time) == (expected, 100., AT + 1800)
    assert row.signed_return == pytest.approx(sign * .3)
    assert row.return_1_atr == sign * .5 and row.return_4_atr == sign * 2.
    assert row.ema20_distance_atr == sign * 1.5 and row.body_atr == sign * .25
    assert row.atr_fraction == .02 and row.h1_score == row.h4_score == sign * -2

    # Change the later market: direction becomes flat but every input remains identical.
    frames["M1"].table.loc[AT + 60:, ["open", "close"]] = 100.
    frames["H1"].table.loc[AT + 3600:, "score"] = -5
    later = study._measure([event], frames).iloc[0]
    assert later.outcome == "flat" and later.signed_return == 0.
    pd.testing.assert_series_equal(row[list(study.FEATURE_COLUMNS)], later[list(study.FEATURE_COLUMNS)])


@pytest.mark.parametrize("missing_at", [AT + 60, AT + 1800])
def test_hole_inside_label_window_keeps_event_and_marks_unavailable(missing_at):
    frames = sample_frames()
    frames["M1"].table.drop(index=missing_at, inplace=True)
    event = {"timeframe": "M1", "signal_time": AT, "side": "SELL"}
    row = study._measure([event], frames).iloc[0]
    assert row.signal_time == AT and row.outcome == "unavailable" and np.isnan(row.signed_return)
