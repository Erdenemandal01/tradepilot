"""Helpers of backend/scripts/backtest_data.py: the weight limiter and the M1 hole check (no network)."""

from __future__ import annotations

import pandas as pd
import pytest

from backend.app.datasource.base import DataSourceError
from backend.scripts import backtest_data as bd


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def test_request_weight_follows_the_klines_limit() -> None:
    url = "https://fapi.binance.com/fapi/v1/klines"
    assert bd.request_weight(url, {"limit": "3"}) == 1
    assert bd.request_weight(url, {"limit": "499"}) == 2
    assert bd.request_weight(url, {"limit": "1000"}) == 5
    assert bd.request_weight(url, {"limit": "1500"}) == 10
    assert bd.request_weight("https://fapi.binance.com/fapi/v1/time", {}) == 1


def test_limiter_waits_so_no_minute_holds_more_than_the_limit() -> None:
    clock = FakeClock()
    limiter = bd.WeightLimiter(25, get_json=lambda url, params: [], clock=clock, sleep=clock.sleep)
    url = "https://fapi.binance.com/fapi/v1/klines"
    for _ in range(6):
        limiter(url, {"limit": "1500"})
        clock.now += 1
    assert limiter.weight == 60
    assert limiter.peak_minute_weight() <= 25
    assert clock.slept  # it had to wait


def test_limiter_stops_for_good_after_a_refusal() -> None:
    calls = []

    def refuse(url, params):
        calls.append(url)
        raise DataSourceError("HTTP 429", status=429)

    limiter = bd.WeightLimiter(100, get_json=refuse)
    with pytest.raises(bd.Refused):
        limiter("https://fapi.binance.com/fapi/v1/time", {})
    with pytest.raises(bd.Refused):
        limiter("https://fapi.binance.com/fapi/v1/time", {})
    assert len(calls) == 1


def test_m1_holes_reports_missing_runs() -> None:
    frame = pd.DataFrame({"time": [60, 120, 300, 360]})
    assert bd.m1_holes(frame, 0, 480) == [(0, 0), (180, 240), (420, 420)]
    assert bd.m1_holes(frame.iloc[0:2], 60, 180) == []
