"""The E1 shadow outcome (core/shadow.py, backend/app/journal.py): TP 3.0 x ATR on the same announced
signals, observed from a stored start on, never announced.

Every test writes to its own temporary SQLite file. No network: the M1 candles come from a fake source.
"""

from __future__ import annotations

import json
import sqlite3

import pandas as pd
import pytest

from backend.app import journal as jr
from backend.app import live
from backend.app.core import shadow as shd
from backend.app.core import simulate as sim
from backend.app.core.signal import BUY, SELL
from backend.app.live import LiveFeed
from backend.tests.test_journal import STEP, T0, FineSource, candles, decision, m1
from backend.tests.test_journal_feeds import BINANCE, dump, v1_file
from backend.tests.test_live import UP, FakeClock, FakeSource, make_settings, opens_at
from backend.tests.test_outcomes_web import wait_for
from backend.tests.test_web import site  # noqa: F401 - the fixture

START = T0  # the observation start the tests' tracker writes
E1_MARKS = ('"E1"', '"e1"', "tp_atr", "main_stats_same_signals", "shadow_outcomes")


def shadow_tracker(tmp_path, source=None, start: float = START) -> jr.Tracker:
    return jr.Tracker(
        jr.Journal(tmp_path / "signals.db"), source or FineSource(), cost_usd=0.30, sleep=lambda s: None,
        clock=lambda: start,
    )  # fmt: skip


def sig(side: str = BUY, at: int = T0 + STEP, atr: float = 2.0) -> sim.SimSignal:
    return sim.SimSignal(side, at, 100.0, 100.0 - 0.25 * atr, 100.0 + 0.25 * atr, 1.5 * atr, 2.0 * atr, at + 2 * STEP, "r1-X")


# --- core: the variant ----------------------------------------------------------------------------------


def test_e1_is_tp_3_atr_with_the_live_stop_of_1_5_atr():
    assert (shd.E1.name, shd.E1.tp_atr, shd.E1.sl_atr) == ("E1", 3.0, 1.5)
    original = sig(atr=2.0)
    shadow = shd.shadow_signal(original, 2.0, shd.E1)
    assert shadow.tp_distance == pytest.approx(6.0)  # 3.0 x ATR
    # Everything else is the sent signal's own: side, times, zone, validity, stop.
    for name in ("side", "signal_time", "entry", "zone_low", "zone_high", "sl_distance", "expires_at"):
        assert getattr(shadow, name) == getattr(original, name)
    assert shadow.signal_id == "r1-X:E1"


@pytest.mark.parametrize("atr", [0.0, -1.0, float("nan"), float("inf")])
def test_no_shadow_signal_without_a_usable_atr(atr):
    with pytest.raises(ValueError, match="ATR"):
        shd.shadow_signal(sig(), atr, shd.E1)


def test_no_shadow_signal_on_a_stop_that_is_not_1_5_atr():
    with pytest.raises(ValueError, match="stop distance"):
        shd.shadow_signal(sig(atr=2.0), 3.0, shd.E1)  # the row's stop is 3.0 = 1.5 x 2, not 1.5 x 3


def test_bad_variants_are_refused():
    with pytest.raises(ValueError):
        shd.ShadowVariant("X", 0.0, 1.5)
    with pytest.raises(ValueError):
        shd.ShadowVariant("", 3.0, 1.5)


def main_tp_then_sl_candles() -> pd.DataFrame:
    # BUY at 100, ATR 2: zone 99.5 - 100.5, SL 97 (3.0), main TP 104 (4.0), E1 TP 106 (6.0).
    return candles(
        [
            (100.0, 100.3, 99.9, 100.0),  # the signal candle
            (100.0, 100.4, 99.8, 100.2),  # fill at the open, 100.0
            (100.2, 104.5, 100.1, 104.2),  # main TP 104; E1 still open
            (104.2, 104.3, 96.5, 97.0),  # E1 stop 97
        ]
    )


def test_the_same_signal_wins_at_tp_2_atr_and_loses_with_tp_3_atr():
    frame = main_tp_then_sl_candles()
    costs = sim.Costs(spread=0.30)
    main = sim.simulate(sig(), frame, costs)
    e1 = sim.simulate(shd.shadow_signal(sig(), 2.0, shd.E1), frame, costs)
    assert (main.state, main.exit_reason, main.take_profit) == (sim.WIN, "tp", 104.0)
    assert (e1.state, e1.exit_reason, e1.take_profit, e1.stop_loss) == (sim.LOSS, "sl", 106.0, 97.0)
    assert e1.fill_price == main.fill_price == 100.0  # the same entry
    assert e1.net_r == pytest.approx((-3.0 - 0.30) / 3.0)  # the same costs, R of the same stop


# --- the journal: which signals, from when, once -----------------------------------------------------------


def shadow_of(t: jr.Tracker, row_id: str) -> dict | None:
    with sqlite3.connect(t.journal.path) as db:
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT * FROM shadow_outcomes WHERE id = ? AND variant = 'E1'", (row_id,)).fetchone()
    return None if row is None else dict(row)


def test_an_announced_signal_after_the_start_gets_an_e1_outcome_with_tp_3_atr(tmp_path):
    t = shadow_tracker(tmp_path)
    t.update(main_tp_then_sl_candles(), [(decision(BUY, T0 + STEP), jr.ORIGIN_LIVE)], now=T0 + STEP + 3)  # announced at its close (late fill)
    t.update(main_tp_then_sl_candles(), [], now=T0 + 4 * STEP)
    (row,) = t.journal.rows()
    assert (row["state"], row["exit_reason"]) == (sim.WIN, "tp")  # the main outcome is unchanged
    shadow = shadow_of(t, row["id"])
    assert shadow["tp_distance"] == pytest.approx(6.0) and shadow["take_profit"] == pytest.approx(106.0)
    assert (shadow["state"], shadow["exit_reason"], shadow["stop_loss"]) == (sim.LOSS, "sl", 97.0)
    assert shadow["cost_usd"] == 0.30 and shadow["net_r"] == pytest.approx(-1.1)
    assert t.journal.shadow_started_at("E1") == START


def test_replay_late_and_earlier_signals_never_get_a_shadow_outcome(tmp_path):
    t = shadow_tracker(tmp_path)
    frame = candles([(100.0, 100.4, 99.8, 100.1)] * 12)
    t.update(frame, [], now=START)  # the start is written
    early, replay, late, live_row = (
        decision(BUY, T0 + STEP), decision(SELL, T0 + 2 * STEP), decision(BUY, T0 + 4 * STEP), decision(SELL, T0 + 6 * STEP)
    )  # fmt: skip
    t.journal.record([t.row_for(early, frame, jr.ORIGIN_LIVE, START - 1)])  # decided before the start
    t.update(frame, [(replay, jr.ORIGIN_REPLAY), (late, jr.ORIGIN_LATE), (live_row, jr.ORIGIN_LIVE)], now=START + 100)
    assert len(t.journal.rows()) == 4
    counted = [r["id"] for r in t.journal.shadow_rows("E1")]
    assert counted == [jr.signal_id(1, SELL, T0 + 6 * STEP)]
    with sqlite3.connect(t.journal.path) as db:
        assert db.execute("SELECT id FROM shadow_outcomes").fetchall() == [(counted[0],)]


def test_the_m1_tie_is_settled_the_same_way_for_e1(tmp_path):
    tie = T0 + 2 * STEP
    frame = candles([(100.0, 100.3, 99.9, 100.0), (100.0, 100.4, 99.8, 100.2), (100.2, 106.5, 96.5, 100.0), (100.0, 100.5, 99.5, 100.1)])
    path = [(100.2, 100.5, 100.1, 100.4), (100.4, 103.0, 100.3, 102.9), (102.9, 106.5, 102.8, 105.0), (105.0, 105.1, 101.0, 101.2)]
    path += [(101.2, 101.4, 99.0, 99.1), (99.1, 99.3, 96.5, 97.5), (97.5, 99.0, 97.4, 98.9)]
    path += [(98.9, 99.5, 98.8, 99.4)] * 7 + [(99.4, 100.0, 99.3, 100.0)]
    source = FineSource(m1(tie, path))
    t = shadow_tracker(tmp_path, source)
    t.update(frame, [(decision(BUY, T0 + STEP), jr.ORIGIN_LIVE)], now=T0 + STEP + 3)  # announced at its close (late fill)
    t.update(frame, [], now=T0 + 4 * STEP)
    (row,) = t.journal.rows()
    shadow = shadow_of(t, row["id"])
    assert (row["state"], row["resolved_by"]) == (sim.WIN, sim.BY_M1)
    assert (shadow["state"], shadow["exit_reason"], shadow["resolved_by"]) == (sim.WIN, "tp", sim.BY_M1)
    assert shadow["gross_r"] == pytest.approx(2.0) and shadow["net_r"] == pytest.approx((6.0 - 0.30) / 3.0)
    assert source.asked == [("M1", tie, tie + STEP)]  # asked once, kept, used by both


def test_without_m1_candles_e1_is_uncertain_never_sl_first(tmp_path):
    frame = candles([(100.0, 100.3, 99.9, 100.0), (100.0, 100.4, 99.8, 100.2), (100.2, 106.5, 96.5, 100.0), (100.0, 100.5, 99.5, 100.1)])
    t = shadow_tracker(tmp_path)
    t.update(frame, [(decision(BUY, T0 + STEP), jr.ORIGIN_LIVE)], now=T0 + 4 * STEP)
    shadow = shadow_of(t, t.journal.rows()[0]["id"])
    assert (shadow["state"], shadow["uncertain_reason"]) == (sim.UNCERTAIN, sim.NO_FINE_DATA)


def test_a_restart_keeps_the_start_and_writes_no_duplicates(tmp_path):
    frame = main_tp_then_sl_candles()
    first = shadow_tracker(tmp_path, start=START)
    first.update(frame, [(decision(BUY, T0 + STEP), jr.ORIGIN_LIVE)], now=T0 + 4 * STEP)
    before = shadow_of(first, jr.signal_id(1, BUY, T0 + STEP))
    first.journal.close()

    again = shadow_tracker(tmp_path, start=START + 10 * 86400)  # a later restart: the start stays the first one
    again.update(frame, [(decision(BUY, T0 + STEP), jr.ORIGIN_REPLAY)], now=T0 + 4 * STEP)
    again.update(frame, [], now=T0 + 4 * STEP)
    assert again.journal.shadow_started_at("E1") == START
    with sqlite3.connect(again.journal.path) as db:
        assert db.execute("SELECT COUNT(*) FROM shadow_outcomes").fetchone()[0] == 1
        # One observation start (and the grades' start, Phase 8, and the two signal-quality starts with S1's
        # feed, schema 5, and the market-hours rule's start, 2026-12-17): nothing written twice.
        assert db.execute("SELECT COUNT(*) FROM meta WHERE key LIKE 'shadow.%'").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM meta WHERE key = 'market_hours.calendar_since'").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM meta").fetchone()[0] == 6
    assert shadow_of(again, jr.signal_id(1, BUY, T0 + STEP)) == before


def test_a_changed_cost_reprices_the_shadow_outcome_too(tmp_path):
    frame = main_tp_then_sl_candles()
    t = shadow_tracker(tmp_path)
    t.update(frame, [(decision(BUY, T0 + STEP), jr.ORIGIN_LIVE)], now=T0 + 4 * STEP)
    t.journal.close()
    dearer = jr.Tracker(jr.Journal(tmp_path / "signals.db"), FineSource(), cost_usd=0.60, sleep=lambda s: None, clock=lambda: START)
    dearer.update(candles([(100.0, 100.4, 99.8, 100.1)], start=T0 + 30 * STEP), [], now=T0 + 31 * STEP)
    shadow = shadow_of(dearer, jr.signal_id(1, BUY, T0 + STEP))
    assert shadow["cost_usd"] == 0.60 and shadow["net_r"] == pytest.approx((-3.0 - 0.60) / 3.0)


# --- the API body ------------------------------------------------------------------------------------------


def test_the_shadow_block_compares_e1_with_the_live_rule_on_the_same_signals(tmp_path):
    t = shadow_tracker(tmp_path)
    t.update(main_tp_then_sl_candles(), [(decision(BUY, T0 + STEP), jr.ORIGIN_LIVE)], now=T0 + STEP + 3)  # announced at its close (late fill)
    t.update(main_tp_then_sl_candles(), [], now=T0 + 4 * STEP)
    t.journal.record([t.row_for(decision(SELL, T0 + 2 * STEP), main_tp_then_sl_candles(), jr.ORIGIN_REPLAY, T0 + 9)])
    body = jr.outcomes(t.journal, "all", "all", T0 + 4 * STEP, 8, 0.30, origin="all")
    e1 = body["shadow"]["e1"]
    assert set(e1) >= {"label", "started_at", "tp_atr", "sl_atr", "stats", "main_stats_same_signals"}
    assert (e1["label"], e1["started_at"], e1["tp_atr"], e1["sl_atr"], e1["announced"]) == ("E1", START, 3.0, 1.5, False)
    assert set(e1["stats"]) == set(body["stats"]) == set(e1["main_stats_same_signals"])  # the same fields
    assert body["stats"]["total"] == 2  # origin=all: the replay row is in the main numbers
    assert e1["stats"]["total"] == e1["main_stats_same_signals"]["total"] == 1  # but never in the shadow
    assert (e1["stats"]["loss"], e1["main_stats_same_signals"]["win"]) == (1, 1)
    assert e1["stats"]["avg_net_r"] == pytest.approx(-1.1)
    assert e1["main_stats_same_signals"]["avg_net_r"] == pytest.approx((4.0 - 0.30) / 3.0)
    sell_only = jr.outcomes(t.journal, "all", "SELL", T0 + 4 * STEP, 8, 0.30)["shadow"]["e1"]
    assert sell_only["stats"]["total"] == 0  # the same side filter
    assert "shadow" not in jr.live_stats(t.journal, T0 + 4 * STEP, 8, 0.30)


def test_before_the_tracker_ran_the_block_is_empty_with_no_start(tmp_path):
    journal = jr.Journal(tmp_path / "signals.db", BINANCE)
    e1 = jr.outcomes(journal, "all", "all", T0, 8, 0.30)["shadow"]["e1"]
    assert e1["started_at"] is None and e1["stats"]["total"] == 0 and e1["stats"]["win_rate"] is None
    assert e1["prereg"]["closed"] == 0 and set(e1["prereg"]["excluded"].values()) == {0}


# --- the E1 decision rule's counter (shadow.e1.prereg, 2026-12-21) -------------------------------------------


def e1_rule_frame(sides: list[str]) -> pd.DataFrame:
    """Per side a block of 3 candles: the signal candle, the fill candle (open 100.0 in the zone), then a candle that
    hits the 1.5 x ATR stop of that side's trade (a BUY: down to 96.5; a SELL: up to 103.5)."""
    rows = []
    for side in sides:
        rows += [(100.0, 100.3, 99.9, 100.0), (100.0, 100.4, 99.8, 100.2)]
        rows.append((100.2, 100.3, 96.5, 97.0) if side == BUY else (100.2, 103.5, 100.1, 103.2))
    return candles(rows + [(100.0, 100.4, 99.8, 100.1)] * 4)


class RuleFeedSource(FineSource):
    """FineSource on the E1 rule's feed (e1_prereg.RULE_FEED: binance XAUUSDT, M15 by the tracker's default)."""

    name = "binance"
    symbol = "XAUUSDT"


def closed_e1_rows(tmp_path, source=None) -> tuple[jr.Tracker, list[int], int]:
    """A tracker with four closed E1 trades after the start: on time (BUY, SELL exactly 60 s), decided 5 min late,
    and one the selective mode's entry deadline cuts. Returns the tracker, the signal times and the time now."""
    frame = e1_rule_frame([BUY, SELL, BUY, BUY])
    t = shadow_tracker(tmp_path, source or RuleFeedSource())
    t.update(candles([(100.0, 100.4, 99.8, 100.1)]), [], now=START)  # the observation start is written
    at = [T0 + (3 * j + 1) * STEP for j in range(4)]  # each block's signal time (its signal candle's close)
    t.journal.record([
        t.row_for(decision(BUY, at[0]), frame, jr.ORIGIN_LIVE, at[0] + 3),
        t.row_for(decision(SELL, at[1]), frame, jr.ORIGIN_LIVE, at[1] + 60),
        t.row_for(decision(BUY, at[2]), frame, jr.ORIGIN_LIVE, at[2] + 300),
        t.row_for(decision(BUY, at[3]), frame, jr.ORIGIN_LIVE, at[3] + 3),
    ])  # fmt: skip
    with sqlite3.connect(t.journal.path) as db:
        db.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?)",
            (t.journal._entry_cutoff_prefix() + jr.signal_id(1, BUY, at[3]), repr(at[3] + 30.0)),
        )
    now = T0 + 20 * STEP
    t.update(frame, [], now=now)
    return t, at, now


def test_the_e1_block_carries_the_gate_count_all_time_and_both_sides(tmp_path):
    from backend.app import e1_prereg
    from backend.app.core import e1rule

    frame = e1_rule_frame([BUY, SELL, BUY, BUY])
    t = shadow_tracker(tmp_path, RuleFeedSource())  # the rule's feed (pre-registration section 3)
    assert t.journal.feed.key() == e1_prereg.RULE_FEED
    t.update(candles([(100.0, 100.4, 99.8, 100.1)]), [], now=START)  # the observation start is written
    at = [T0 + (3 * j + 1) * STEP for j in range(4)]  # each block's signal time (its signal candle's close)
    on_time_buy, on_time_sell = decision(BUY, at[0]), decision(SELL, at[1])
    late, cut = decision(BUY, at[2]), decision(BUY, at[3])
    t.journal.record([
        t.row_for(on_time_buy, frame, jr.ORIGIN_LIVE, at[0] + 3),
        t.row_for(on_time_sell, frame, jr.ORIGIN_LIVE, at[1] + 60),  # exactly 60 s: still on time (strict test)
        t.row_for(late, frame, jr.ORIGIN_LIVE, at[2] + 300),  # announced 5 min after its close
        t.row_for(cut, frame, jr.ORIGIN_LIVE, at[3] + 3),
    ])  # fmt: skip
    cut_id = jr.signal_id(1, BUY, at[3])
    with sqlite3.connect(t.journal.path) as db:  # the selective mode's entry deadline for C0 (journal.cancel_pending_entries)
        db.execute("INSERT INTO meta (key, value) VALUES (?, ?)", (t.journal._entry_cutoff_prefix() + cut_id, repr(at[3] + 30.0)))
        # Another feed's deadline on a row this feed does NOT cut (the on-time BUY): a feed-blind reading would cut it.
        other = 'selective.entry_until.["other","X","M15"].' + jr.signal_id(1, BUY, at[0])
        db.execute("INSERT INTO meta (key, value) VALUES (?, ?)", (other, "1.0"))
    now = T0 + 20 * STEP
    t.update(frame, [], now=now)
    assert t.journal.entry_cut_ids() == {cut_id}  # this feed's keys only
    rows = t.journal.shadow_rows("E1")
    assert len(rows) == 4 and all(e1rule.e1_class(r) in e1rule.CLOSED for r in rows)  # every E1 trade closed
    body = jr.outcomes(t.journal, "all", "all", now, 8, 0.30)
    e1 = body["shadow"]["e1"]
    block = e1["prereg"]
    assert set(block) == {"name", "gate", "closed", "excluded", "state", "evaluated"}
    assert (block["name"], block["gate"], block["closed"]) == ("2026-12-21-e1-decision", 101, 2)  # the two on-time rows
    assert block["excluded"] == {"other_rules": 0, "sl_mismatch": 0, "tp_mismatch": 0, "entry_cut": 1, "late_decided": 1}
    real = e1_prereg.status()
    assert block["state"] in ("draft", "frozen", "changed") and (block["state"], block["evaluated"]) == (real["state"], real["evaluated"])
    assert e1["stats"]["n_closed"] == 4  # the old counter still counts every counted row
    # The period and the side asked for change the rest of the block, never the rule's counter.
    sells = jr.outcomes(t.journal, "all", SELL, now, 8, 0.30)["shadow"]["e1"]
    later = jr.outcomes(t.journal, "today", "all", now + 40 * 86_400, 8, 0.30)["shadow"]["e1"]
    assert (sells["stats"]["n_closed"], later["stats"]["n_closed"]) == (1, 0)
    assert sells["prereg"] == later["prereg"] == block


def test_another_feed_gets_no_e1_rule_count(tmp_path):
    """Pre-registration section 3: only binance XAUUSDT M15 enters the rule. A journal bound to another feed (twelvedata
    XAU/USD M15, a fake source) with E1 rows after the start shows no count: closed and excluded are None."""
    from backend.app import e1_prereg

    class TwelveSource(FineSource):
        name, symbol = "twelvedata", "XAU/USD"

    for source in (TwelveSource(), FineSource()):
        folder = tmp_path / source.name
        folder.mkdir()
        t, _, now = closed_e1_rows(folder, source)
        assert t.journal.feed.key() != e1_prereg.RULE_FEED
        e1 = jr.outcomes(t.journal, "all", "all", now, 8, 0.30)["shadow"]["e1"]
        assert e1["stats"]["n_closed"] == 4  # the observation itself still runs on any feed
        block = e1["prereg"]
        assert set(block) == {"name", "gate", "closed", "excluded", "state", "evaluated"}
        assert (block["name"], block["gate"], block["closed"], block["excluded"]) == ("2026-12-21-e1-decision", 101, None, None)
        assert (block["state"], block["evaluated"]) == tuple(e1_prereg.status().values())
    folder = tmp_path / "rule"
    folder.mkdir()
    rule, _, now = closed_e1_rows(folder)
    assert jr.outcomes(rule.journal, "all", "all", now, 8, 0.30)["shadow"]["e1"]["prereg"]["closed"] == 2  # the same rows


def test_a_counted_e1_row_the_rule_cannot_read_leaves_the_line_out_never_the_route(tmp_path, caplog):
    """A closed E1 outcome whose exit reason is not tp, sl or time (a hand edit, a future writer bug) makes
    core.e1rule raise BadRow; the block drops its ``prereg`` line, the rest of /api/outcomes still answers."""
    t, at, now = closed_e1_rows(tmp_path)
    assert "prereg" in jr.outcomes(t.journal, "all", "all", now, 8, 0.30)["shadow"]["e1"]
    with sqlite3.connect(t.journal.path) as db:  # test-only connection to the tmp_path journal
        changed = db.execute(
            "UPDATE shadow_outcomes SET exit_reason = 'manual' WHERE variant = 'E1' AND id = ?", (jr.signal_id(1, BUY, at[0]),)
        ).rowcount
    assert changed == 1
    with caplog.at_level("WARNING", logger="tradepilot.journal"):
        body = jr.outcomes(t.journal, "all", "all", now, 8, 0.30)
    e1 = body["shadow"]["e1"]
    assert "prereg" not in e1 and e1["stats"]["n_closed"] == 4 and body["stats"]["total"] == 4
    assert any("E1 rule's counter" in r.getMessage() for r in caplog.records)


# --- never announced -----------------------------------------------------------------------------------------


def test_e1_never_reaches_notifications_the_card_or_the_markers(tmp_path, monkeypatch):
    monkeypatch.setattr(live, "REPLAY", 60)
    cursor = 1400
    clock = FakeClock(opens_at(cursor - 1) + 3)
    source = FakeSource(UP, cursor, clock)
    t = jr.Tracker(jr.Journal(tmp_path / "signals.db"), source, cost_usd=0.30, sleep=lambda s: None, clock=lambda: 0.0)
    notifier = live.notify.MemoryNotifier()
    feed = LiveFeed(
        source, make_settings(history_candles=1300), notifier, clock=FakeClock(clock.now),
        timer=FakeClock(5000.0), closed_hours=lambda t: False, journal=t,
    )  # fmt: skip
    feed.poll()
    snapshots = []
    for _ in range(120):
        source.cursor += 1
        clock.now = opens_at(source.cursor - 1) + 3
        feed._clock = FakeClock(clock.now)
        feed._timer.now += 900
        feed.poll()
        snapshots.append(json.dumps(feed.snapshot(), ensure_ascii=False))
    feed.close()
    counted = t.journal.shadow_rows("E1")
    assert counted and all(r["origin"] == jr.ORIGIN_LIVE for r in counted)  # E1 was worked out on live signals
    assert all(r["sh_state"] is not None for r in counted)
    assert notifier.sent  # the live signals were announced, as always
    for subject, body in notifier.sent:
        assert "E1" not in subject + body and "3.0 ATR" not in subject + body
    for text in snapshots:  # the card, the log and the markers come from the snapshot
        assert not any(mark in text for mark in E1_MARKS)
    # The announced levels are the live rule's: TP 2.0 x ATR, never 3.0.
    for row in t.journal.rows():
        assert row["tp_distance"] == pytest.approx(2.0 * row["atr"])
    t.journal.close()


# --- migration -------------------------------------------------------------------------------------------------

# Schema 2 and 3 had no grade columns (schema 4, Phase 8).
V3_SIGNALS = jr._SIGNALS_TABLE.replace("    grade TEXT, grade_reason TEXT, digest_id TEXT, graded_at REAL,\n", "")
assert V3_SIGNALS != jr._SIGNALS_TABLE
V2_ONLY = [
    V3_SIGNALS.format(name="signals"),
    jr._FINE_TABLE.format(name="fine_candles"),
    jr._WINDOWS_TABLE.format(name="fine_windows"),
    jr._INDEX,
]


def v2_file(path) -> None:
    with sqlite3.connect(path) as db:
        for sql in V2_ONLY:
            db.execute(sql)
        db.execute(
            "INSERT INTO signals (source, source_symbol, timeframe, id, rules_version, side, signal_time, decided_at, origin, "
            "entry, zone_low, zone_high, expires_at, sl, tp, sl_distance, tp_distance, atr, state, net_r) "
            "VALUES ('binance', 'XAUUSDT', 'M15', ?, 1, 'BUY', ?, 0, 'live', 100, 99.5, 100.5, ?, 97, 104, 3, 4, 2, 'win', 1.2)",
            (f"r1-BUY-{T0}", T0, T0 + 1800),
        )
        db.execute("PRAGMA user_version = 2")


def test_a_schema_2_file_is_backed_up_then_gets_the_shadow_tables_once(tmp_path):
    path = tmp_path / "signals.db"
    v2_file(path)
    original = dump(path)
    journal = jr.Journal(path, BINANCE)
    assert [r["id"] for r in journal.rows()] == [f"r1-BUY-{T0}"]
    assert journal.backup is not None and journal.backup.name.startswith("signals.db.v2-backup-")
    assert dump(journal.backup) == original  # the untouched schema-2 file
    journal.close()
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == jr.SCHEMA_VERSION
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert {"shadow_outcomes", "meta"} <= tables
        assert db.execute("SELECT COUNT(*) FROM shadow_outcomes").fetchone()[0] == 0  # nothing back-filled
    after = dump(path)
    again = jr.Journal(path, BINANCE)
    again.rows()
    assert again.backup is None
    again.close()
    assert dump(path) == after
    assert len([p for p in tmp_path.iterdir() if ".v2-backup-" in p.name]) == 1
    with sqlite3.connect(path) as db:
        assert jr.migrate(db, path, BINANCE) is None


def test_a_failed_schema_3_step_leaves_the_schema_2_file_as_it_was(tmp_path, monkeypatch):
    path = tmp_path / "signals.db"
    v2_file(path)
    original = dump(path)
    real = jr._transaction

    def broken(db, steps):
        real(db, steps[:-1] + [("SELECT no_such_column FROM signals", ())] + steps[-1:])

    monkeypatch.setattr(jr, "_transaction", broken)
    with pytest.raises(sqlite3.OperationalError):
        jr.Journal(path, BINANCE).rows()
    assert dump(path) == original
    with sqlite3.connect(path) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert "shadow_outcomes" not in tables and "meta" not in tables


def test_a_schema_1_file_migrates_in_one_step_with_one_backup(tmp_path):
    path = tmp_path / "signals.db"
    v1_file(path)
    journal = jr.Journal(path, BINANCE)
    journal.rows()
    assert journal.shadow_started_at("E1") is None  # the tracker writes the start, not the migration
    journal.close()
    assert len([p for p in tmp_path.iterdir() if "-backup-" in p.name]) == 1
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == jr.SCHEMA_VERSION


@pytest.mark.parametrize("rule_feed", [True, False], ids=["rule_feed", "other_feed"])
def test_api_outcomes_carries_the_shadow_block_and_api_state_never_does(site, monkeypatch, rule_feed):
    if rule_feed:  # the source the app binds its journal to: binance XAUUSDT M15 (e1_prereg.RULE_FEED)
        monkeypatch.setattr(FakeSource, "name", "binance")
        monkeypatch.setattr(FakeSource, "symbol", "XAUUSDT")
    s = site()
    assert (s.app.state.journal.feed.key() == ("binance", "XAUUSDT", "M15")) is rule_feed
    s.load()
    journal: jr.Journal = s.app.state.journal
    wait_for(lambda: journal.shadow_started_at("E1") is not None)  # the tracker ran on its own thread
    member = s.member()
    for origin in ("announced", "all"):
        body = member.get("/api/outcomes", params={"period": "all", "side": "all", "origin": origin}).json()
        e1 = body["shadow"]["e1"]
        assert (e1["label"], e1["tp_atr"], e1["sl_atr"], e1["announced"]) == ("E1", 3.0, 1.5, False)
        assert isinstance(e1["started_at"], float)
        assert set(e1["stats"]) == set(body["stats"]) == set(e1["main_stats_same_signals"])
        assert e1["stats"]["total"] == e1["main_stats_same_signals"]["total"]
        block = e1["prereg"]  # the E1 decision rule's counter (2026-12-21)
        assert set(block) == {"name", "gate", "closed", "excluded", "state", "evaluated"}
        assert (block["name"], block["gate"]) == ("2026-12-21-e1-decision", 101)
        if rule_feed:
            assert isinstance(block["closed"], int) and not isinstance(block["closed"], bool) and block["closed"] >= 0
            assert set(block["excluded"]) == {"other_rules", "sl_mismatch", "tp_mismatch", "entry_cut", "late_decided"}
            assert all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in block["excluded"].values())
        else:  # another feed never enters the rule (pre-registration section 3): no count, the page shows no line
            assert block["closed"] is None and block["excluded"] is None
        assert block["state"] in ("draft", "frozen", "changed")  # the real docs/prereg folder
        evaluated = block["evaluated"]
        assert evaluated is None or (
            evaluated["state"] in ("evaluated", "running") and set(evaluated) == {"state", "passed", "cut"}
        )
    # ("shadow" alone is also the news filter's mode name, so the E1 block's own keys are looked for.)
    for text in (member.get("/api/state").text, member.get("/api/stats").text):
        assert not any(mark in text for mark in E1_MARKS)
