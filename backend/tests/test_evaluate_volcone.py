"""backend/scripts/evaluate_volcone.py: the cone's walk-forward back-test and its record file (spec section 11).

Synthetic candles only; every file is in tmp_path. The record is checked through core.volcone.check_record, so this
file needs no service code.
"""

from __future__ import annotations

import hashlib
import io
import json

import pytest

from backend.app import volcone_store
from backend.app.core import sessions
from backend.app.core import volcone as vc
from backend.scripts import evaluate_volcone as ev
from backend.tests.test_volcone import START, always_open, end_of, scrambled_after, walk_frame

DAY = 86400
FEED = ("binance", "XAUUSDT")


@pytest.fixture(scope="module")
def history():
    frame = walk_frame(100, seed=31)
    return frame, end_of(frame)


@pytest.fixture(scope="module")
def record(history):
    frame, stop = history
    return ev.build_record(frame, stop, feed=FEED, origin="csv", generated_at=START + 101 * DAY)


def test_each_forecast_uses_only_candles_closed_by_its_origin(history):
    frame, stop = history
    cut = START + 96 * DAY
    other = scrambled_after(frame, cut, 4)  # every later candle changed, every seventh removed
    one, two = vc.prepare(frame, until=stop), vc.prepare(other, until=stop)
    for horizon in vc.HORIZONS:
        a = ev.walk(one, horizon=horizon, lookback="3m", verified_until=stop)
        b = ev.walk(two, horizon=horizon, lookback="3m", verified_until=stop)
        before_a = {r["as_of"]: (r["state"], r["edges"]) for r in a if r["as_of"] <= cut}
        before_b = {r["as_of"]: (r["state"], r["edges"]) for r in b if r["as_of"] <= cut}
        assert before_a == before_b
        assert horizon == "7d" or len(before_a) >= 4


def test_origins_do_not_overlap(history):
    frame, stop = history
    series = vc.prepare(frame, until=stop)
    for horizon, (step, steps) in vc.HORIZONS.items():
        rows = ev.walk(series, horizon=horizon, lookback="3m", verified_until=stop, closed=always_open)
        times = [r["as_of"] for r in rows]
        assert all(vc.is_origin(horizon, t) for t in times)
        assert all(b - a >= step * steps for a, b in zip(times, times[1:]))
        assert all(r["as_of"] + step * steps <= stop for r in rows)  # every window lies in the verified data


def test_counts_on_a_synthetic_history_per_market_state(history, record):
    frame, stop = history
    blind = ev.build_record(frame, stop, feed=FEED, origin="csv", generated_at=0, closed=always_open)
    four = blind["series"]["4h"]["3m"]
    # first origin: START + 91 days + 4 h (the first candle must close by the window's start); last: stop - 4 h
    assert four["open"]["n"] == four["open"]["rows"] == (9 * DAY - 8 * 3600) // 14400 + 1 == 53
    assert four["closed"] == {"available": False, "reason": "not_measured"}  # a calendar that never closes
    assert blind["series"]["7d"]["3m"]["open"] == {"available": False, "reason": "not_measured"}  # 13 < 40
    assert blind["series"]["4h"]["1y"]["open"]["reason"] == "not_measured"
    series = vc.prepare(frame, until=stop)
    rows = ev.walk(series, horizon="4h", lookback="3m", verified_until=stop)
    by_state = {state: [r for r in rows if r["state"] == state] for state in vc.STATES}
    assert by_state["open"] and by_state["closed"]
    for state in vc.STATES:
        item = record["series"]["4h"]["3m"][state]
        counts = vc.tally(by_state[state], horizon="4h")
        assert {k: item[k] for k in counts} == counts
        assert all(vc.state_at(r["as_of"]) == state for r in by_state[state])
        hand = sum(1 for r in by_state[state] if r["edges"]["p16"] <= r["close_price"] <= r["edges"]["p84"])
        assert item["inside68"] == hand and item["from"] == counts["since"] and item["to"] == counts["last"]
    assert record["series"]["4h"]["3m"]["open"]["n"] + record["series"]["4h"]["3m"]["closed"]["n"] == len(rows)


def test_the_explored_period_is_counted_apart(history, monkeypatch):
    frame, stop = history
    monkeypatch.setattr(ev, "EXPLORED_FROM", START + 93 * DAY)
    monkeypatch.setattr(ev, "EXPLORED_TO", START + 95 * DAY)
    out = ev.build_record(frame, stop, feed=FEED, origin="csv", generated_at=0, closed=always_open)
    item = out["series"]["4h"]["3m"]["open"]
    assert item["explored"]["n"] == 12  # two days of 4-hour origins, the end excluded
    assert item["explored"]["inside68"] <= item["explored"]["inside95"] <= 12 < item["n"]
    assert out["explored"] == {"from": START + 93 * DAY, "to": START + 95 * DAY, "note": ev.EXPLORED_NOTE}
    assert (ev.EXPLORED_FROM, ev.EXPLORED_TO) != (1780272000, 1797120000)


def test_the_explored_period_constants():
    assert ev.EXPLORED_FROM == sessions.days_from_civil(2026, 6, 1) * DAY
    assert ev.EXPLORED_TO == sessions.days_from_civil(2026, 12, 13) * DAY


def file_state(path):
    return hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns


def test_the_store_is_opened_read_only_and_unchanged(tmp_path, history):
    frame, stop = history
    path = tmp_path / "volcone_candles.db"
    store = volcone_store.CandleStore(path, FEED)
    store.add_live(frame, stop)
    store.close()
    before = file_state(path)
    out, report = tmp_path / "record.json", tmp_path / "report.md"
    assert ev.main(["--store", str(path), "--out", str(out), "--report", str(report)]) == 0
    assert file_state(path) == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["record.json", "report.md", "volcone_candles.db"]
    body = json.loads(out.read_text(encoding="utf-8"))
    assert body["data"]["from"] == "store" and body["data"]["candles"] == len(frame)
    assert body["data"]["last_time"] == stop - 900 and body["data"]["verified_until"] == stop
    text = report.read_text(encoding="utf-8")
    assert "сигнал" not in text.casefold() and "түүхэн шалгалт" in text and "--store" in text
    assert "батлах нотолгоо биш" in text
    with pytest.raises(ValueError):
        ev.read_store(path, ("csv", "XAUUSD"))


def test_the_csv_input_counts_its_whole_span_as_verified(tmp_path, history):
    frame, stop = history
    one, two = tmp_path / "a.csv", tmp_path / "b.csv"
    frame.iloc[:5000].to_csv(one, index=False)
    frame.iloc[4000:].to_csv(two, index=False)  # an overlap is read once
    read, until = ev.read_csv([one, two])
    assert len(read) == len(frame) and until == stop
    out = tmp_path / "out" / "record.json"
    assert ev.main(["--csv", str(one), str(two), "--out", str(out), "--report", str(tmp_path / "r.md")]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["data"]["from"] == "csv"


def test_the_record_is_written_whole_or_not_at_all(tmp_path, record, monkeypatch):
    out = tmp_path / "volcone_record.json"
    ev.write_record(record, out)
    first = out.read_bytes()
    assert json.loads(first) == record

    def broken_dump(body, stream, **kwargs):
        stream.write('{"kind": "volcone_backtest", "ser')
        raise OSError("disk full")

    monkeypatch.setattr(ev.json, "dump", broken_dump)
    with pytest.raises(OSError):
        ev.write_record({**record, "generated_at": 1}, out)
    assert out.read_bytes() == first
    assert [p.name for p in tmp_path.iterdir()] == ["volcone_record.json"]  # no temporary file left


def test_the_record_passes_check_record_and_another_feed_does_not(record):
    label = sessions.CALENDAR_LABEL
    assert vc.check_record(record, feed=FEED, calendar=label) is None
    assert vc.check_record(json.loads(json.dumps(record)), feed=FEED, calendar=label) is None
    assert vc.check_record(record, feed=("csv", "XAUUSD"), calendar=label) == "other_feed"
    assert vc.check_record(record, feed=FEED, calendar="another") == "other_model"
    broken = json.loads(json.dumps(record))
    broken["series"]["4h"]["3m"]["open"]["inside95"] = broken["series"]["4h"]["3m"]["open"]["n"] + 1
    assert vc.check_record(broken, feed=FEED, calendar=label) == "invalid_record"
    assert record["kind"] == "volcone_backtest" and record["version"] == 1 and record["label"] == "back-test"
    assert record["feed"] == {"source": "binance", "symbol": "XAUUSDT", "timeframe": "M15"}


def test_hashes_prints_the_lf_form_lines(tmp_path):
    from backend.app import volcone_log

    (tmp_path / f"{volcone_log.PREREG_NAME}.md").write_bytes(b"a\r\nb\r\n")
    (tmp_path / f"{volcone_log.PREREG_NAME}.json").write_bytes(b"{}\n")
    stream = io.StringIO()
    ev.print_hashes(tmp_path, stream)
    lines = stream.getvalue().splitlines()
    assert lines[0].startswith("# Code at freeze (informational, LF form): backend/app/core/volcone.py ")
    assert lines[1] == f"{hashlib.sha256(b'a' + bytes([10]) + b'b' + bytes([10])).hexdigest()}  {volcone_log.PREREG_NAME}.md"
    assert lines[2] == f"{hashlib.sha256(b'{}' + bytes([10])).hexdigest()}  {volcone_log.PREREG_NAME}.json"
