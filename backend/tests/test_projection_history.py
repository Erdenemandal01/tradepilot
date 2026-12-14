"""The chart's historical minutes are isolated, time-bounded and loaded off-thread."""

import threading
import time
from unittest.mock import Mock

import pandas as pd
import pytest

from backend.app.projection_history import BUFFER, RECENT, WINDOW, ProjectionHistory
from backend.tests.test_multiframe import T, prices

FEED = ("example", "TEST")


def wait_for_reader(history):
    deadline = time.monotonic() + 5
    while history.loading and time.monotonic() < deadline:
        time.sleep(.01)
    assert not history.loading


def test_offline_store_clips_to_clock_and_feed_and_keeps_corrections(tmp_path):
    path = tmp_path / "projection.sqlite3"
    cache = ProjectionHistory(None, FEED, path)
    assert cache.minutes(T).empty and not path.exists()
    frame = prices("M1", 6, end=T + 120)
    frame.loc[5, "closed"] = False
    cache.store(frame)
    assert cache.minutes(T + 59).time.tolist() == frame.time.tolist()[:4]
    assert cache.minutes(T + 120).time.tolist() == frame.time.tolist()[:5]
    original = cache.minutes(T)
    original.loc[0, "close"] = 0
    assert cache.minutes(T).close.iat[0] > 0
    frame.loc[0, "close"] += .1
    cache.store(frame)
    assert cache.minutes(T).close.iat[0] == frame.close.iat[0]
    assert ProjectionHistory(None, FEED, path).minutes(T).equals(cache.minutes(T))
    for feed in [("example", "OTHER"), ("another", "TEST")]:
        assert ProjectionHistory(None, feed, path).minutes(T).empty
    with pytest.raises(ValueError):
        cache.store(frame.assign(time=frame.time + 1))
    assert cache.minutes(T).closed.all()


def test_lazy_single_flight_returns_partial_history_then_clipped_download(tmp_path):
    release, began = threading.Event(), threading.Event()
    calls = []

    def fetch(tf, start, end):
        calls.append((tf, start, end))
        began.set()
        assert release.wait(5)
        return prices("M1", (WINDOW + BUFFER) // 60 + 20, end=T + 60)

    path = tmp_path / "projection.sqlite3"
    cache = ProjectionHistory(fetch, FEED, path)
    cache.store(prices("M1", 4))
    assert not calls
    try:
        assert len(cache.minutes(T + 21)) == 4
        assert began.wait(2) and cache.loading
        assert len(cache.minutes(T)) == 4
        assert len(cache.minutes(T - 60)) == 3
        assert calls == [("M1", T - WINDOW - BUFFER, T - 60)]
    finally:
        release.set()
    wait_for_reader(cache)
    ready = cache.minutes(T)
    assert len(ready) == (WINDOW + BUFFER) // 60
    assert ready.time.iat[-1] == T - 60
    assert cache.minutes(T + 60).time.iat[-1] == T - 60
    assert len(calls) == 1


def test_fresh_tail_needs_no_load_and_stale_tail_fetches_only_missing_minutes(tmp_path):
    fetch = Mock(return_value=prices("M1", 12 * 60 + 1, end=T + 60))
    path = tmp_path / "projection.sqlite3"
    ProjectionHistory(None, FEED, path).store(prices("M1", 12 * 1440, end=T - RECENT))
    cache = ProjectionHistory(fetch, FEED, path)
    assert len(cache.minutes(T)) == (WINDOW + BUFFER - RECENT) // 60
    assert not cache.loading
    fetch.assert_not_called()
    cache.minutes(T + 60)
    wait_for_reader(cache)
    fetch.assert_called_once_with("M1", T - RECENT, T)
    assert cache.minutes(T + 60).time.iat[-1] == T


@pytest.mark.parametrize("failure", [ValueError("failed"), pd.DataFrame({"time": [T - 60]})])
def test_invalid_or_failed_answer_preserves_partial_rows_and_throttles_retries(tmp_path, failure):
    fetch = Mock(side_effect=[failure])
    cache = ProjectionHistory(fetch, FEED, tmp_path / "projection.sqlite3")
    cache.store(prices("M1", 8).drop(index=3))
    partial = cache.minutes(T)
    wait_for_reader(cache)
    assert cache.minutes(T + 60).equals(partial)
    assert len(partial) == 7 and partial.time.diff().max() == 120
    assert fetch.call_count == 1


def test_shutdown_discards_a_pending_result_and_blocks_new_requests(tmp_path):
    path = tmp_path / "projection.sqlite3"
    began, release = threading.Event(), threading.Event()

    def fetch(*args):
        began.set()
        assert release.wait(5)
        return prices("M1", 5)

    source = Mock(side_effect=fetch)
    cache = ProjectionHistory(source, FEED, path)
    cache.minutes(T)
    try:
        assert began.wait(2)
        cache.close()
    finally:
        release.set()
    wait_for_reader(cache)
    assert cache.minutes(T).empty and not path.exists()
    assert source.call_count == 1
