"""GET /api/outcomes/record («Нэмэлт хэмжүүр»): the journal's ``record_body`` and the route (2026-12-21).

Per origin, apart, for the filter of GET /api/outcomes: the cards' own counts with the break-even win rate, mean
net R with a UTC-day block bootstrap 95% interval, the runs and the one-position-at-a-time result
(``core.outcome_record``). Every test writes to its own temporary SQLite file; the real data/ folder is never read.
"""

from __future__ import annotations

import json
import math
import sqlite3
from typing import Any, Iterator

import pytest

from backend.app import journal as jr
from backend.app import main
from backend.app.core import outcome_record as orc
from backend.app.core import simulate as sim
from backend.app.core.signal import BUY, SELL
from backend.tests.test_journal import FEED, STEP, T0, FineSource, candles, decision
from backend.tests.test_outcomes_pages import NOW, mixed_journal
from backend.tests.test_outcomes_pages import record as record_row
from backend.tests.test_web import site  # noqa: F401 - the fixture

RECORD_KEYS = ("break_even", "mean_net_r", "runs", "one_at_a_time", "method")
BLOCK_KEYS = {"stats", "break_even", "mean_net_r", "runs", "one_at_a_time", "by_side"}
SIDE_KEYS = {"stats", "break_even", "mean_net_r", "runs"}


def strict(body: Any) -> Any:
    """The answer as it goes on the wire: plain JSON, never NaN or infinity."""
    return json.loads(json.dumps(body, allow_nan=False))


def keys_in(value: Any) -> Iterator[str]:
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from keys_in(item)
    elif isinstance(value, list):
        for item in value:
            yield from keys_in(item)


def check_interval(part: dict[str, Any], n_closed: int) -> None:
    assert set(part) == {"mean", "lo", "hi", "n", "days", "reason"}
    assert part["n"] == n_closed
    assert part["reason"] in (None, orc.NO_CLOSED, orc.TOO_FEW_DAYS)
    assert (part["mean"] is None) == (n_closed == 0)
    assert (part["lo"] is None) == (part["hi"] is None) == (part["reason"] is not None)
    if part["lo"] is not None:
        assert part["lo"] <= part["hi"]


def check_side(block: dict[str, Any], keys: set[str] = SIDE_KEYS) -> None:
    assert set(block) == keys
    n_closed = block["stats"]["n_closed"]
    assert block["break_even"]["n_closed"] == n_closed  # every closed row of the journal here has a finite net R
    check_interval(block["mean_net_r"], n_closed)
    assert block["runs"]["closed"] == n_closed and 0 <= block["runs"]["runs"] <= n_closed
    assert (block["runs"]["largest"] is None) == (block["runs"]["runs"] == 0)


def check_origin(block: dict[str, Any]) -> None:
    check_side(block, BLOCK_KEYS)
    serial = block["one_at_a_time"]
    assert serial["taken"] + serial["skipped"] + serial["not_judged"] == block["stats"]["total"]
    assert serial["stats"]["total"] == serial["taken"]
    check_interval(serial["mean_net_r"], serial["stats"]["n_closed"])
    if serial["not_judged"] > 0:
        assert serial["held_by"] is not None
    if serial["held_by"] is not None:
        assert set(serial["held_by"]) == {"id", "state", "signal_time"}
    for one in (BUY, SELL):
        check_side(block["by_side"][one])
    assert block["by_side"][BUY]["stats"]["total"] + block["by_side"][SELL]["stats"]["total"] == block["stats"]["total"]


# --- the journal --------------------------------------------------------------------------------------------


def test_the_record_counts_are_the_cards_own_for_every_period_and_side_and_one_at_a_time_adds_up(tmp_path):
    # mixed_journal has closed rows without an exit time and uncertain rows without an uncertain time: they hold the
    # one-position slot (core.outcome_record.release_at), nothing crashes.
    journal = mixed_journal(tmp_path / "signals.db")
    for period in jr.PERIODS:
        for side in ("all", BUY, SELL):
            record = strict(jr.record_body(journal, period, side, NOW, 8, 0.3))
            cards = strict(jr.outcomes(journal, period, side, NOW, 8, 0.3, "all"))
            assert record["label"] == "simulation" and record["side"] == side and record["computed_at"] == int(NOW)
            assert record["period"] == cards["period"] and record["cost"] == cards["cost"] and record["feed"] == cards["feed"]
            assert record["method"] == orc.method()
            assert list(record["by_origin"]) == list(jr.ALL_ORIGINS)
            for origin, block in record["by_origin"].items():
                assert block["stats"] == cards["stats_by_origin"][origin], (period, side, origin)
                for one in (BUY, SELL):
                    assert block["by_side"][one]["stats"] == cards["stats_by_origin_side"][origin][one], (period, side, one)
                check_origin(block)
    whole = jr.record_body(journal, "all", "all", NOW, 8, 0.3)
    held = [b["one_at_a_time"]["held_by"] for b in whole["by_origin"].values()]
    assert any(h is not None for h in held)  # a row without proof of its exit holds the slot


def test_a_row_stored_at_one_cost_is_repriced_in_the_break_even_and_the_interval(tmp_path):
    journal = mixed_journal(tmp_path / "signals.db")
    rows = journal.rows()
    for cost in (0.3, 0.6):
        record = jr.record_body(journal, "all", "all", NOW, 8, cost)
        for origin in jr.ALL_ORIGINS:
            results = [jr.priced(row, cost) for row in rows if row["origin"] == origin]
            closed = [r for r in results if r.state in sim.CLOSED_STATES]
            block = record["by_origin"][origin]
            assert block["break_even"] == orc.break_even(results)
            assert block["mean_net_r"] == orc.day_block_interval([(r.signal_time, r.net_r) for r in closed])
            if closed:
                assert block["mean_net_r"]["mean"] == pytest.approx(math.fsum(r.net_r for r in closed) / len(closed))
    # The journal holds wins at +1.2 R gross (cost 0.30 as stored); at 0.60 each loses 0.30 / 3.0 R more.
    cheap = jr.record_body(journal, "all", "all", NOW, 8, 0.3)["by_origin"]["live"]["break_even"]
    dear = jr.record_body(journal, "all", "all", NOW, 8, 0.6)["by_origin"]["live"]["break_even"]
    assert cheap["avg_win_r"] == pytest.approx(1.2) and dear["avg_win_r"] == pytest.approx(1.2 - 0.6 / 3.0)
    # A breakeven (+0.01 R gross) turns into a loss of 0.19 R; a loss of 1.1 R becomes 1.3 R.
    assert dear["breakeven"] == 0 and dear["loss"] == cheap["loss"] + cheap["breakeven"] and cheap["breakeven"] > 0
    assert dear["avg_loss_r"] == pytest.approx((1.3 * cheap["loss"] + 0.19 * cheap["breakeven"]) / dear["loss"])


def test_the_interval_is_given_from_ten_utc_days_on_the_journals_own_net_r(tmp_path):
    journal = jr.Journal(tmp_path / "signals.db")
    tracker = jr.Tracker(journal, FineSource(), cost_usd=0.3)
    nets = [1.3, -1.1, 0.8, -1.05, 1.4, -1.1, 2.0, -1.0, 0.5, -1.2, 1.1, -1.1]
    for day, net in enumerate(nets):  # one closed live row on each of twelve UTC days
        at = T0 + day * 96 * STEP
        row = tracker.row_for(decision(BUY if day % 2 else SELL, at), candles([(100, 101, 99, 100)] * 3), jr.ORIGIN_LIVE, at + 5)
        assert journal.record([row]) == 1
        state = sim.grade(net)
        result = sim.SimResult(row["id"], row["side"], at, at + 2 * STEP, state, net_r=net, gross_r=net + 0.1,
                               exit_reason="tp" if net > 0 else "sl", exit_time=at + STEP + 60)  # fmt: skip
        journal.save_outcome(row["id"], result, 0.3, at + 2 * STEP)
    now = T0 + 12 * 96 * STEP
    live = strict(jr.record_body(journal, "all", "all", now, 8, 0.3))["by_origin"]["live"]
    assert live["mean_net_r"]["days"] == 12 and live["mean_net_r"]["reason"] is None
    assert live["mean_net_r"] == orc.day_block_interval([(T0 + d * 96 * STEP, net) for d, net in enumerate(nets)])
    assert live["runs"] == {"runs": 12, "closed": 12, "largest": 1}  # a day apart: every row is a run of its own
    # Seven days hold seven rows: the interval is not given, the mean is.
    week = jr.record_body(journal, "7d", "all", now, 8, 0.3)["by_origin"]["live"]["mean_net_r"]
    assert week["reason"] == orc.TOO_FEW_DAYS and week["lo"] is None and week["n"] == week["days"] == 7
    assert week["mean"] == pytest.approx(math.fsum(nets[5:]) / 7)
    # Every row was released at the close of its exit's M15 candle: one at a time takes them all.
    assert live["one_at_a_time"]["taken"] == 12 and live["one_at_a_time"]["held_by"] is None


def test_runs_are_keyed_over_the_whole_journal_whatever_the_filter(tmp_path):
    journal = jr.Journal(tmp_path / "signals.db")
    tracker = jr.Tracker(journal, FineSource(), cost_usd=0.3)
    # Three SELLs a candle apart (one run across two origins), then a BUY that starts a run of its own.
    for at, side, origin in ((T0, SELL, jr.ORIGIN_REPLAY), (T0 + STEP, SELL, jr.ORIGIN_LIVE),
                             (T0 + 2 * STEP, SELL, jr.ORIGIN_LIVE), (T0 + 3 * STEP, BUY, jr.ORIGIN_LIVE)):  # fmt: skip
        row = tracker.row_for(decision(side, at), candles([(100, 101, 99, 100)] * 3), origin, at + 5)
        assert journal.record([row]) == 1
        result = sim.SimResult(row["id"], side, at, at + 2 * STEP, sim.LOSS, net_r=-1.1, gross_r=-1.0, exit_reason="sl",
                               exit_time=at + STEP)  # fmt: skip
        journal.save_outcome(row["id"], result, 0.3, at + 2 * STEP)
    now = T0 + 10 * STEP
    record = jr.record_body(journal, "all", "all", now, 8, 0.3)["by_origin"]
    assert record["live"]["runs"] == {"runs": 2, "closed": 3, "largest": 2}  # the SELLs share the replay row's run
    assert record["replay"]["runs"] == {"runs": 1, "closed": 1, "largest": 1}
    assert record["live"]["by_side"][SELL]["runs"] == {"runs": 1, "closed": 2, "largest": 2}
    # The SELL filter: the BUY is in no block, the SELLs keep their run.
    sells = jr.record_body(journal, "all", SELL, now, 8, 0.3)["by_origin"]["live"]
    assert sells["runs"] == {"runs": 1, "closed": 2, "largest": 2} and sells["by_side"][BUY]["stats"]["total"] == 0


def test_the_archived_candles_are_read_only_for_an_uncertain_row_and_prove_its_slot_free(tmp_path, monkeypatch):
    journal = jr.Journal(tmp_path / "signals.db")
    tracker = jr.Tracker(journal, FineSource(), cost_usd=0.3)
    first, second = T0, T0 + 8 * STEP
    for at in (first, second):
        row = tracker.row_for(decision(BUY, at), candles([(100, 101, 99, 100)] * 3), jr.ORIGIN_LIVE, at + 5)
        assert journal.record([row]) == 1
    asked: list[int] = []
    real = journal.position_bars
    monkeypatch.setattr(journal, "position_bars", lambda before: asked.append(before) or real(before))
    jr.record_body(journal, "all", "all", NOW, 8, 0.3)  # both pending: no candle is read
    assert asked == []
    # The first row is uncertain at its entry candle (no M1): filled at 100.0, SL 97.0, TP 104.0.
    uncertain = sim.SimResult(jr.signal_id(1, BUY, first), BUY, first, first + 2 * STEP, sim.UNCERTAIN, fill_price=100.0,
                              fill_time=first, stop_loss=97.0, take_profit=104.0, uncertain_reason=sim.NO_FINE_DATA,
                              uncertain_time=first)  # fmt: skip
    journal.save_outcome(uncertain.signal_id, uncertain, 0.3, first + STEP)
    held = jr.record_body(journal, "all", "all", NOW, 8, 0.3)["by_origin"]["live"]["one_at_a_time"]
    assert asked == [int(NOW)]
    assert held["held_by"] == {"id": uncertain.signal_id, "state": sim.UNCERTAIN, "signal_time": first}
    assert (held["taken"], held["skipped"], held["not_judged"]) == (1, 0, 1)
    # The archive shows a later candle beyond the target: no position can still be open after its close.
    bars = candles([(100, 101, 99, 100)] * 3 + [(100, 104.5, 99.5, 104.2)] + [(104, 104.4, 103.8, 104)] * 6)
    journal.save_position_candles(bars, first + 10 * STEP)
    found = journal.position_bars(first + 10 * STEP + 7)
    assert list(found.columns) == ["time", "open", "high", "low", "close"]
    assert list(found["time"]) == [first + k * STEP for k in range(10)]  # open before the candle holding ``before``
    assert list(journal.position_bars(first + 4 * STEP)["time"]) == [first + k * STEP for k in range(4)]
    free = jr.record_body(journal, "all", "all", NOW, 8, 0.3)["by_origin"]["live"]["one_at_a_time"]
    assert free["held_by"] is not None and free["held_by"]["id"] == jr.signal_id(1, BUY, second)  # pending: holds
    assert (free["taken"], free["skipped"], free["not_judged"]) == (2, 0, 0)


def test_an_empty_journal_gives_plain_json_with_every_block(tmp_path):
    journal = jr.Journal(tmp_path / "signals.db", FEED)
    for period in jr.PERIODS:
        for side in ("all", BUY, SELL):
            body = strict(jr.record_body(journal, period, side, NOW, 8, 0.3))
            for origin in jr.ALL_ORIGINS:
                block = body["by_origin"][origin]
                check_origin(block)
                assert block["stats"]["total"] == 0 and block["break_even"]["reason"] == orc.NO_CLOSED
                assert block["mean_net_r"] == {"mean": None, "lo": None, "hi": None, "n": 0, "days": 0, "reason": "no_closed"}
                assert block["runs"] == {"runs": 0, "closed": 0, "largest": None}
    with pytest.raises(ValueError):
        jr.record_body(journal, "week", "all", NOW, 8, 0.3)
    with pytest.raises(ValueError):
        jr.record_body(journal, "all", "buy", NOW, 8, 0.3)


# --- the route --------------------------------------------------------------------------------------------------


def test_the_route_answers_the_shape_with_a_session_and_refuses_a_bad_filter(site, monkeypatch):
    s = site()
    journal: jr.Journal = s.app.state.journal
    for k in range(12):  # rows of every origin and state, as GET /api/outcomes tests them
        record_row(journal, k, T0 + (k // 2) * 3 * STEP, BUY if k % 2 == 0 else SELL,
               (jr.ORIGIN_LIVE, jr.ORIGIN_REPLAY, jr.ORIGIN_LATE)[k % 3])  # fmt: skip
    monkeypatch.setattr(s.feed, "now", lambda: NOW)
    member = s.member()
    answer = member.get("/api/outcomes/record", params={"period": "all", "side": "all"})
    assert answer.status_code == 200
    body = answer.json()
    # The app's settings: the display offset 8 h and the tracker's cost (TRADEPILOT_OUTCOME_COST_USD).
    assert body == strict(jr.record_body(journal, "all", "all", NOW, 8, s.app.state.tracker.cost_usd))
    cards = member.get("/api/outcomes", params={"period": "all", "side": "all"}).json()
    for origin in jr.ALL_ORIGINS:
        assert body["by_origin"][origin]["stats"] == cards["stats_by_origin"][origin]
        check_origin(body["by_origin"][origin])
    default = member.get("/api/outcomes/record").json()  # 7d and all, as GET /api/outcomes
    assert default["period"]["name"] == "7d" and default["side"] == "all"
    for params in ({"period": "week"}, {"side": "buy"}, {"period": "<script>"}, {"side": ""}):
        refused = member.get("/api/outcomes/record", params=params)
        assert refused.status_code == 422 and "script" not in refused.text, params
    assert s.visitor().get("/api/outcomes/record").status_code == 401


def test_a_journal_that_cannot_be_read_gives_503_with_retry_after(site, monkeypatch):
    s = site()
    journal: jr.Journal = s.app.state.journal

    def locked(*args: Any, **kwargs: Any) -> Any:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(journal, "rows", locked)
    answer = s.member().get("/api/outcomes/record", params={"period": "all", "side": "all"})
    assert answer.status_code == 503 and answer.json() == {"detail": {"code": "journal_unavailable"}}
    assert answer.headers["retry-after"] == str(main.JOURNAL_RETRY_SECONDS)
    assert "locked" not in answer.text


def test_the_outcomes_and_stats_answers_carry_none_of_the_records_keys(site, monkeypatch):
    s = site()
    journal: jr.Journal = s.app.state.journal
    for k in range(6):
        record_row(journal, k, T0 + k * 3 * STEP, BUY if k % 2 == 0 else SELL, jr.ORIGIN_LIVE)
    monkeypatch.setattr(s.feed, "now", lambda: NOW)
    member = s.member()
    for path in ("/api/outcomes", "/api/stats"):
        answer = member.get(path, params={"period": "all"} if path == "/api/outcomes" else None)
        assert answer.status_code == 200
        found = set(keys_in(answer.json()))
        assert not found & set(RECORD_KEYS), (path, found & set(RECORD_KEYS))
