"""The evaluation compares the chart line with complete future closes, unseen by the model."""

import numpy as np
import pandas as pd
import pytest

from backend.scripts import evaluate_forward_path as audit


START = 1_793_491_200
WINDOW = 240 * 60


def bars():
    times = np.arange(START - 60, START + 2 * WINDOW, 60)
    prices = np.full(len(times), 100.0)
    prices[[30, 60, 120, 240, 480]] = [104, 97, 101, 108, 108]
    return pd.DataFrame({"time": times, "open": prices, "high": prices, "low": prices,
                         "close": prices, "closed": True})


def cone(anchor, now):
    pivots = [{"time": now + i * 60, "step": i, "price": anchor + delta}
              for i, delta in [(0, 0), (60, 6), (180, -6), (240, 9)]]
    return {"available": True, "anchor": anchor, "as_of": now, "projection": {"points": pivots},
            "points": [{"p50": anchor + 4} for _ in range(241)]}


def test_nonoverlap_interpolation_earlier_bars_only_and_flat_outcome(monkeypatch):
    origins = []

    def predict(history, *, now, tf, four_hour):
        assert tf == "M1" and four_hour
        assert history.time.max() == now - 60
        origins.append(now)
        return cone(history.close.iat[-1], now)

    monkeypatch.setattr(audit.rangecone, "forecast", predict)
    report = audit.evaluate(bars(), START, START + 2 * WINDOW)
    assert origins == [START, START + WINDOW]
    assert report["origins"] == report["scored"] == 2
    assert report["interior_pivots"] == {2: 2}
    rows = report["minutes"]
    assert rows["30"]["projection"]["mae"] == (1 + 11) / 2
    assert rows["60"]["projection"]["mae"] == (9 + 14) / 2
    assert rows["120"]["projection"]["calls"] == 0
    assert rows["240"]["actual_flat"] == 1
    assert rows["240"]["projection"]["hits"] == rows["240"]["projection"]["calls"] == 1
    assert rows["240"]["projection"]["mae"] == 5
    assert rows["240"]["previous"]["mae"] == rows["240"]["unchanged"]["mae"] == 4
    assert report["whole_path_mae"]["unchanged"] == pytest.approx((4 + 3 + 1 + 8 + 239 * 8) / 480)


@pytest.mark.parametrize("issue", ["gap", "forming", "stop", "missing", "unavailable"])
def test_missing_data_never_scores_partial_paths(monkeypatch, issue):
    frame = bars().iloc[:241].copy()
    answer = cone(100., START)
    if issue == "gap":
        frame = frame.drop(index=210)
    elif issue == "forming":
        frame.loc[240, "closed"] = False
    elif issue == "missing":
        answer.pop("projection")
    elif issue == "unavailable":
        answer["available"] = False
    monkeypatch.setattr(audit.rangecone, "forecast", lambda *args, **kwargs: answer)
    report = audit.evaluate(frame, START, START + WINDOW - (60 if issue == "stop" else 0))
    assert report["origins"] == report["unavailable"] + report["incomplete"]
    assert report["scored"] == 0 and not report["minutes"] and not report["whole_path_mae"]


def test_no_wrong_clock_duplicate_or_extrapolation():
    for corrupt in (lambda p: p.pop(), lambda p: p[1].update(time=START), lambda p: p.append(p[-1])):
        answer = cone(100., START)
        corrupt(answer["projection"]["points"])
        with pytest.raises(ValueError, match="projection"):
            audit._lines(answer, START)
