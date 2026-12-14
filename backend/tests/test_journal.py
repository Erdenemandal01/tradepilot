"""The signal journal (backend/app/journal.py): rows that survive a restart, simulated outcomes, filters.

Every test writes to its own temporary SQLite file. No network: the M1
candles come from a fake source, and a source without them is a fake too.
"""

from __future__ import annotations

import sqlite3
from typing import Any

import pandas as pd
import pytest

from backend.app import journal as jr
from backend.app import live
from backend.app.core import filters as fl
from backend.app.core import simulate as sim
from backend.app.core import swing as sw
from backend.app.core.signal import BUY, SELL, Levels, SignalResult
from backend.app.datasource.base import DataSource, DataSourceError, Quote
from backend.app.live import LiveFeed
from backend.tests.test_live import UP, FakeClock, FakeSource, make_settings, opens_at

T0 = 1_795_300_200  # on the M15 grid
STEP = 900
FEED = jr.Feed("fake", "XAUTEST", "M15")  # FineSource's feed


def candles(rows: list[tuple[float, float, float, float]], start: int = T0) -> pd.DataFrame:
    """Closed M15 candles from (open, high, low, close) rows, the first opening at ``start``."""
    return pd.DataFrame(
        [
            {"time": start + i * STEP, "open": o, "high": h, "low": low, "close": c, "volume": 1.0, "closed": True}
            for i, (o, h, low, c) in enumerate(rows)
        ]
    )


def decision(
    side: str, signal_time: int, entry: float = 100.0, atr: float = 2.0, run: int = 1, *, score: int | None = None
) -> fl.Decision:
    d = 1.0 if side == BUY else -1.0
    levels = Levels(
        entry=entry,
        zone_low=entry - 0.25 * atr,
        zone_high=entry + 0.25 * atr,
        stop_loss=entry - d * 1.5 * atr,
        take_profit=entry + d * 2.0 * atr,
        sl_distance=1.5 * atr,
        tp_distance=2.0 * atr,
    )
    result = SignalResult(
        signal=side, score=score if score is not None else int(d * 4), strength=0.8, conditions=(), indicators={"atr": atr},
        levels=levels, candle_time=signal_time - STEP, signal_time=signal_time, expires_at=signal_time + 2 * STEP,
        reason=None,
    )  # fmt: skip
    return fl.Decision(result, 2 if side == BUY else -2, None, run)


class FineSource(DataSource):
    """A source that has the M1 candles given to it, and counts what it was asked."""

    name = "fake"
    symbol = "XAUTEST"

    def __init__(self, fine: pd.DataFrame | None = None, error: Exception | None = None) -> None:
        self.fine = fine
        self.error = error
        self.asked: list[tuple[str, int, int]] = []

    def fetch_candles(self, timeframe: str, limit: int = 500) -> pd.DataFrame:  # pragma: no cover - not used
        raise AssertionError("not asked here")

    def fetch_quote(self) -> Quote:  # pragma: no cover - not used
        raise AssertionError("not asked here")

    def fetch_range(self, timeframe: str, start: int, end: int) -> pd.DataFrame:
        self.asked.append((timeframe, start, end))
        if self.error is not None:
            raise self.error
        if self.fine is None:
            raise NotImplementedError
        return self.fine[(self.fine["time"] >= start) & (self.fine["time"] < end)].reset_index(drop=True)


def tracker(tmp_path, source: DataSource | None = None, **options: Any) -> jr.Tracker:
    return jr.Tracker(
        jr.Journal(tmp_path / "signals.db"), source or FineSource(), cost_usd=0.30, sleep=lambda s: None, **options
    )


# --- rows survive a restart, once each ----------------------------------------------------------------


def test_the_journal_survives_a_restart_with_no_duplicate_ids(tmp_path):
    frame = candles([(100.0, 100.4, 99.8, 100.1)] * 6)
    first = tracker(tmp_path)
    sent = [decision(BUY, T0 + STEP), decision(SELL, T0 + 3 * STEP)]
    first.update(frame, [(d, jr.ORIGIN_LIVE) for d in sent], now=T0 + 6 * STEP)
    first.journal.close()

    # A restart: a new process opens the same file; the replay finds the same signals again.
    again = tracker(tmp_path)
    again.update(frame, [(d, jr.ORIGIN_REPLAY) for d in sent], now=T0 + 6 * STEP)
    again.update(frame, [(d, jr.ORIGIN_REPLAY) for d in sent], now=T0 + 6 * STEP)
    rows = again.journal.rows()
    assert [r["id"] for r in rows] == [f"r1-BUY-{T0 + STEP}", f"r1-SELL-{T0 + 3 * STEP}"]
    assert all(r["origin"] == jr.ORIGIN_LIVE for r in rows)  # the first write stays as it was
    with sqlite3.connect(tmp_path / "signals.db") as db:  # and the file itself holds each id once
        assert db.execute("SELECT COUNT(*), COUNT(DISTINCT id) FROM signals").fetchone() == (2, 2)


def test_the_id_is_the_one_compare_rules_uses():
    from backend.scripts import compare_rules

    assert jr.signal_id(1, BUY, 1795300200) == compare_rules.signal_id(BUY, 1795300200)


@pytest.mark.parametrize("touch_before", [True, False])
def test_legacy_entry_cutover_survives_restart_and_keeps_preexisting_fills(tmp_path, touch_before):
    away = (102.0, 102.0, 102.0, 102.0)
    first = tracker(tmp_path, shadow_variants=())
    first_bar = candles([away])
    row_id = jr.signal_id(1, BUY, T0)
    first.update(first_bar, [(decision(BUY, T0, score=5), jr.ORIGIN_REPLAY)], T0 + STEP)
    assert first.journal.get(row_id)["state"] == sim.PENDING_ENTRY
    first.journal.close()

    second = T0 + STEP
    cut = second + 120
    strict = tracker(tmp_path, clock=lambda: cut, selective_only=True, shadow_variants=())
    strict.prepare_entry_cutoff()  # startup, with no market data or settlement before this restart
    assert strict.journal.unsettled(T0)[0]["entry_until"] == cut
    strict.journal.close()

    # Only the first two minutes are eligible. The stop/target can settle an earlier fill later.
    minutes = [away] * 15
    minutes[1 if touch_before else 2] = (102.0, 102.0, 100.0, 101.0)
    minutes[3] = (102.0, 106.0, 102.0, 105.0)
    again = tracker(tmp_path, FineSource(m1(second, minutes)), shadow_variants=())
    again.update(candles([away, (102.0, 106.0, 100.0, 102.0)]), [], second + STEP)
    row = again.journal.get(row_id)
    (chart_row,) = again.journal.positions(second + STEP, 0.30)["rows"]
    for outcome in (row, chart_row["outcome"]):
        if touch_before:
            assert (outcome["state"], outcome["fill_time"], outcome["exit_time"]) == (sim.WIN, second + 60, second + 180)
            assert outcome["net_r"] > 0
        else:
            assert (outcome["state"], outcome["fill_time"], outcome["net_r"]) == (sim.NO_ENTRY, None, None)


def test_chart_positions_survive_a_rolling_window_restart_and_the_research_time_exit(tmp_path):
    t = tracker(tmp_path)
    quiet = (100, 101, 99, 100)
    frame = candles([quiet] * sim.MAX_HOLD_CANDLES)
    first_id = jr.signal_id(1, BUY, T0)
    end = T0 + len(frame) * STEP
    t.update(frame, [(decision(BUY, T0, score=5), jr.ORIGIN_REPLAY),
                     (decision(SELL, T0 + STEP, score=-5), jr.ORIGIN_REPLAY)], end)
    assert t.journal.get(first_id)["exit_reason"] == sim.EXIT_TIME
    (first,) = t.journal.positions(end, 0.30)["rows"]
    assert first["id"] == first_id and first["outcome"]["state"] == sim.OPEN

    # The former frame has rolled out. The next bar crosses the target, but the feed still marks it forming.
    touch = candles([(100, 105, 99.9, 104.5)], start=end)
    touch["closed"] = False
    t.update(touch, [], end + STEP)
    assert t.journal.positions(end + STEP, 0.30)["observed_at"] == end
    touch["closed"] = True
    t.update(touch, [(decision(SELL, end + STEP, entry=104.5, score=-5), jr.ORIGIN_REPLAY)], end + STEP)
    t.journal.close()

    after = tracker(tmp_path)
    next_bar = candles([(104.5, 105, 104, 104.5)], start=end + STEP)
    after.update(next_bar, [], end + 2 * STEP)
    result = after.journal.positions(end + 2 * STEP, 0.30)
    assert result["observed_at"] == end + 2 * STEP
    new, old = result["rows"]
    assert new["signal_time"] == end + STEP and new["outcome"]["state"] == sim.OPEN
    assert old["id"] == first_id and old["outcome"]["exit_reason"] == sim.EXIT_TP
    assert old["outcome"]["exit_time"] == end
    assert after.journal.get(first_id)["exit_reason"] == sim.EXIT_TIME

    # Same file, different instrument: its bars, decisions and current position all have a separate key.
    other = jr.Journal(after.journal.path, jr.Feed(FEED.source, "OTHER", FEED.timeframe))
    assert other.positions(end + 2 * STEP, 0.30) == {
        "feed": {"source": FEED.source, "symbol": "OTHER", "timeframe": FEED.timeframe}, "observed_at": None, "rows": []
    }
    other.close()
    after.journal.close()


def test_an_open_position_before_the_latest_200_signals_keeps_the_slot(tmp_path):
    t = tracker(tmp_path)
    count = jr.PAGE_LIMIT_MAX + 3
    frame = candles([(100, 101, 99, 100)] * count)
    end = T0 + count * STEP
    template = t.row_for(decision(BUY, T0, score=5), frame, jr.ORIGIN_LIVE, T0, diagnose=False)
    rows = []
    for index in range(count):
        at = T0 + index * STEP
        rows.append(dict(template, id=jr.signal_id(1, BUY, at), signal_time=at, candle_time=at - STEP,
                         decided_at=at, expires_at=at + 2 * STEP))
    assert t.journal.record(rows) == count
    t.journal.save_position_candles(frame, end)
    (first,) = t.journal.positions(end, 0.30)["rows"]
    assert first["id"] == template["id"] and first["outcome"]["state"] == sim.OPEN

    # Another journal connection repairs a previously quiet candle. Refresh sees the repair.
    repair = jr.Journal(t.journal.path, FEED)
    repair.save_position_candles(candles([(100, 105, 99, 104)], start=end - 2 * STEP), end)
    repair.close()
    next_position, closed = t.journal.positions(end, 0.30)["rows"]
    assert closed["id"] == first["id"] and closed["outcome"]["exit_reason"] == sim.EXIT_TP
    assert next_position["signal_time"] == end - STEP
    t.journal.close()


def test_candle_archive_failure_still_settles_journal_signals(tmp_path, monkeypatch):
    t = tracker(tmp_path)
    def fail_archive(*args):
        raise sqlite3.OperationalError("write failed")

    monkeypatch.setattr(t.journal, "save_position_candles", fail_archive)
    frame = candles([(100, 101, 99, 100), (100, 105, 99, 104)])
    t.update(frame, [(decision(BUY, T0), jr.ORIGIN_REPLAY)], T0 + 2 * STEP)
    (row,) = t.journal.rows()
    assert row["state"] == sim.WIN and row["exit_reason"] == sim.EXIT_TP
    t.journal.close()


def test_a_row_keeps_the_levels_it_was_written_with(tmp_path):
    t = tracker(tmp_path)
    frame = candles([(100.0, 100.4, 99.8, 100.1)] * 4)
    t.update(frame, [(decision(BUY, T0 + STEP, entry=100.0), jr.ORIGIN_LIVE)], now=T0 + 4 * STEP)
    t.update(frame, [(decision(BUY, T0 + STEP, entry=150.0), jr.ORIGIN_REPLAY)], now=T0 + 4 * STEP)
    (row,) = t.journal.rows()
    assert row["entry"] == 100.0


# --- the simulated outcome ------------------------------------------------------------------------------


def test_a_zone_never_touched_in_time_is_no_entry_even_when_the_price_later_reaches_tp(tmp_path):
    t = tracker(tmp_path)
    # BUY at 100 (zone 99.5 - 100.5, reference TP 104). The two candles of the window stay above the zone;
    # afterwards the price runs to 105, past the reference TP.
    frame = candles(
        [
            (100.0, 100.3, 99.9, 100.0),  # the signal candle
            (101.0, 101.8, 100.8, 101.5),  # window, above the zone
            (101.5, 102.0, 101.2, 101.9),  # window, above the zone
            (101.9, 103.5, 101.8, 103.4),
            (103.4, 105.0, 103.3, 104.8),  # reaches 104 and beyond
        ]
    )
    t.update(frame, [(decision(BUY, T0 + STEP), jr.ORIGIN_LIVE)], now=T0 + 5 * STEP)
    (row,) = t.journal.rows()
    assert row["state"] == sim.NO_ENTRY and row["net_r"] is None
    assert (row["ref_kind"], row["ref_time"]) == ("tp", T0 + 4 * STEP)  # the old reference touch, kept apart
    body = jr.outcomes(t.journal, "all", "all", T0 + 5 * STEP, 8, 0.30)
    assert body["stats"]["no_entry"] == 1 and body["stats"]["win"] == 0 and body["stats"]["n_closed"] == 0
    assert body["rows"][0]["reference"] == {"label": "reference", "kind": "tp", "time": T0 + 4 * STEP, "counted_in_pnl": False}


def both_levels_candles() -> pd.DataFrame:
    # BUY at 100: zone 99.5 - 100.5, the entry candle opens in the zone (fill 100.0, SL 97, TP 104),
    # the next candle touches both 97 and 104.
    return candles(
        [
            (100.0, 100.3, 99.9, 100.0),
            (100.0, 100.4, 99.8, 100.2),  # fill at the open, 100.0
            (100.2, 104.5, 96.5, 100.0),  # both levels in one M15 candle
            (100.0, 100.5, 99.5, 100.1),
        ]
    )


def m1(start: int, path: list[tuple[float, float, float, float]]) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {"time": start + 60 * i, "open": o, "high": h, "low": low, "close": c, "volume": 1.0, "closed": True}
            for i, (o, h, low, c) in enumerate(path)
        ]
    )


def tp_first_minutes(start: int) -> pd.DataFrame:
    # 15 one-minute candles adding up to (100.2, 104.5, 96.5, 100.0): TP (104) in minute 3, SL later.
    path = [(100.2, 100.5, 100.1, 100.4), (100.4, 102.0, 100.3, 101.9), (101.9, 104.5, 101.8, 103.0)]
    path += [(103.0, 103.1, 101.0, 101.2)]
    path += [(101.2, 101.4, 99.0, 99.1), (99.1, 99.3, 96.5, 97.5)]
    path += [(97.5, 99.0, 97.4, 98.9)] + [(98.9, 99.5, 98.8, 99.4)] * 7 + [(99.4, 100.0, 99.3, 100.0)]
    assert len(path) == 15
    return m1(start, path)


def test_tp_and_sl_in_one_candle_are_settled_by_m1_candles(tmp_path):
    tie = T0 + 2 * STEP
    source = FineSource(tp_first_minutes(tie))
    t = tracker(tmp_path, source)
    t.update(both_levels_candles(), [(decision(BUY, T0 + STEP), jr.ORIGIN_LIVE)], now=T0 + STEP + 3)  # announced at its close (late fill)
    t.update(both_levels_candles(), [], now=T0 + 4 * STEP)
    (row,) = t.journal.rows()
    assert (row["state"], row["exit_reason"], row["resolved_by"]) == (sim.WIN, "tp", sim.BY_M1)
    assert row["net_r"] == pytest.approx((4.0 - 0.30) / 3.0)  # (TP move - estimated cost) / SL distance
    assert source.asked == [("M1", tie, tie + STEP)]  # only that 15-minute window was asked for
    assert len(t.journal.fine_candles(tie, tie + STEP)) == 15  # and kept


def test_the_same_live_row_decided_after_its_validity_ended_never_fills(tmp_path):
    # The late fill (schema 5): the trade above, but decided 45 min after its close, when its 30 min validity
    # had ended. Its main outcome fills only from its decision, so never: no_entry, and no M1 request.
    source = FineSource(tp_first_minutes(T0 + 2 * STEP))
    t = tracker(tmp_path, source)
    t.update(both_levels_candles(), [(decision(BUY, T0 + STEP), jr.ORIGIN_LIVE)], now=T0 + 4 * STEP)
    (row,) = t.journal.rows()
    assert (row["state"], row["fill_price"], row["exit_reason"]) == (sim.NO_ENTRY, None, None)
    assert t.journal.diagnostics(row["id"])["entry_from"] == T0 + 4 * STEP and source.asked == []


def test_a_changed_cost_setting_reprices_every_settled_row_also_those_older_than_the_candles(tmp_path):
    tie = T0 + 2 * STEP
    first = tracker(tmp_path, FineSource(tp_first_minutes(tie)))  # cost 0.30
    first.update(both_levels_candles(), [(decision(BUY, T0 + STEP), jr.ORIGIN_LIVE)], now=T0 + STEP + 3)  # announced at its close (late fill)
    first.update(both_levels_candles(), [], now=T0 + 4 * STEP)
    no_entry = decision(SELL, T0 + STEP, entry=90.0)  # zone 89.5 - 90.5: never touched
    first.update(both_levels_candles(), [(no_entry, jr.ORIGIN_LIVE)], now=T0 + 4 * STEP)
    assert {r["state"] for r in first.journal.rows()} == {sim.WIN, sim.NO_ENTRY}
    first.journal.close()

    # The owner sets 0.60 and restarts. Before the tracker has run, the API already counts at 0.60.
    journal = jr.Journal(tmp_path / "signals.db", FEED)
    body = jr.outcomes(journal, "all", "all", T0 + 4 * STEP, 8, 0.60)
    win = next(r for r in body["rows"] if r["side"] == BUY)
    assert win["outcome"]["net_r"] == pytest.approx((4.0 - 0.60) / 3.0) and win["outcome"]["costs"] == pytest.approx(0.60)
    assert body["stats"]["avg_net_r"] == pytest.approx((4.0 - 0.60) / 3.0)
    assert all(r["outcome"]["costs"] == pytest.approx(0.60) for r in body["rows"])

    # The tracker's next update writes the new cost into every settled row, also rows whose candles are
    # no longer in memory (here: a frame that starts after both signals).
    later = candles([(100.0, 100.4, 99.8, 100.1)] * 3, start=T0 + 400 * STEP)
    again = jr.Tracker(journal, FineSource(), cost_usd=0.60, sleep=lambda s: None)
    again.update(later, [], now=T0 + 403 * STEP)
    rows = {r["side"]: r for r in journal.rows()}
    assert all(r["cost_usd"] == 0.60 for r in rows.values())
    assert rows[BUY]["net_r"] == pytest.approx((4.0 - 0.60) / 3.0) and rows[BUY]["costs"] == pytest.approx(0.60)
    assert rows[BUY]["gross_r"] == pytest.approx(4.0 / 3.0) and rows[BUY]["state"] == sim.WIN
    assert rows[SELL]["state"] == sim.NO_ENTRY and rows[SELL]["costs"] == pytest.approx(0.60)
    assert journal.priced_otherwise(0.60) == []

    # A cost high enough to eat the gain turns the win into a loss, in the API and in the file alike.
    assert jr.outcomes(journal, "all", BUY, T0, 8, 5.0)["stats"]["loss"] == 1
    jr.Tracker(journal, FineSource(), cost_usd=5.0, sleep=lambda s: None).update(later, [], now=T0 + 403 * STEP)
    assert journal.get(rows[BUY]["id"])["state"] == sim.LOSS


def test_without_m1_candles_the_same_trade_is_uncertain_and_is_settled_later(tmp_path):
    tie = T0 + 2 * STEP
    source = FineSource(None)  # this source cannot read older candles
    t = tracker(tmp_path, source)
    t.update(both_levels_candles(), [(decision(BUY, T0 + STEP), jr.ORIGIN_LIVE)], now=T0 + STEP + 3)  # announced at its close (late fill)
    t.update(both_levels_candles(), [], now=T0 + 4 * STEP)
    (row,) = t.journal.rows()
    assert (row["state"], row["uncertain_reason"]) == (sim.UNCERTAIN, sim.NO_FINE_DATA)  # never "SL first"
    body = jr.outcomes(t.journal, "all", "all", T0 + 4 * STEP, 8, 0.30)
    assert body["stats"]["uncertain"] == 1 and body["stats"]["n_closed"] == 0 and body["stats"]["win_rate"] is None

    # Later (another run with a source that has them): the row is tried again and settled.
    later = tracker(tmp_path, FineSource(tp_first_minutes(tie)))
    later.update(both_levels_candles(), [], now=T0 + 5 * STEP)
    (row,) = later.journal.rows()
    assert (row["state"], row["resolved_by"]) == (sim.WIN, sim.BY_M1)


def test_a_failed_m1_request_waits_before_the_window_is_asked_again(tmp_path):
    clock = FakeClock(T0 + 4 * STEP)
    source = FineSource(error=DataSourceError("timed out"))
    t = tracker(tmp_path, source, clock=clock)
    frame = both_levels_candles()
    t.update(frame, [(decision(BUY, T0 + STEP), jr.ORIGIN_LIVE)], now=T0 + STEP + 3)  # announced at its close (late fill)
    t.update(frame, [], now=clock.now)
    t.update(frame, [], now=clock.now)
    assert len(source.asked) == 1  # the second update did not ask again so soon
    clock.now += jr.FINE_RETRY_FIRST
    t.update(frame, [], now=clock.now)
    assert len(source.asked) == 2


def test_after_a_refusal_no_m1_request_is_sent_for_the_named_wait(tmp_path):
    timer = FakeClock(100.0)
    source = FineSource(error=DataSourceError("slow down", status=429, retry_after=120))
    t = tracker(tmp_path, source, timer=timer, clock=FakeClock(T0 + 10 * STEP))
    frame = both_levels_candles()
    t.update(frame, [(decision(BUY, T0 + STEP), jr.ORIGIN_LIVE)], now=T0 + STEP + 3)  # announced at its close (late fill)
    t.update(frame, [], now=T0 + 4 * STEP)
    source.error = None
    source.fine = tp_first_minutes(T0 + 2 * STEP)
    t._clock = FakeClock(T0 + 10 * STEP + jr.FINE_RETRY_MAX)  # the window's own wait is over
    t.update(frame, [], now=T0 + 4 * STEP)
    assert len(source.asked) == 1  # still within the 120 s the exchange asked for
    timer.now += 121
    t.update(frame, [], now=T0 + 4 * STEP)
    assert len(source.asked) == 2 and t.journal.rows()[0]["state"] == sim.WIN


def test_at_most_a_few_m1_requests_per_update(tmp_path):
    source = FineSource(error=DataSourceError("down"))
    t = tracker(tmp_path, source)
    rows = []
    for k in range(6):  # six signals, each with a tie candle of its own
        start = T0 + k * 10 * STEP
        rows.append(both_levels_candles().assign(time=lambda f, s=start: f["time"] - T0 + s))
    frame = pd.concat(rows, ignore_index=True)
    # The gaps between the blocks make later rows uncertain (missing candles) once they are open; each
    # block's own tie still needs M1 first.
    sent = [(decision(BUY, T0 + k * 10 * STEP + STEP), jr.ORIGIN_LIVE) for k in range(6)]
    for entry in sent:  # each announced at its close (a live row decided later fills only from then on)
        t.journal.record([t.row_for(entry[0], frame, entry[1], entry[0].result.signal_time + 3)])
    t.update(frame, [], now=T0 + 70 * STEP)
    assert len(source.asked) == jr.FINE_PER_UPDATE


# --- leg ids ------------------------------------------------------------------------------------------


def v_shape(count: int = 40, bottom: int = 20) -> pd.DataFrame:
    rows = []
    for i in range(count):
        mid = 100.0 + abs(i - bottom)  # falls to the low at ``bottom``, then rises
        rows.append((mid, mid + 0.5, mid - 0.5, mid))
    return candles(rows)


def test_repeated_same_side_signals_on_one_swing_get_one_leg_id(tmp_path):
    frame = v_shape()
    t = tracker(tmp_path)
    times = [T0 + 26 * STEP, T0 + 29 * STEP, T0 + 33 * STEP]  # after the low at candle 20 was confirmed
    t.update(frame, [(decision(BUY, at, entry=120.0), jr.ORIGIN_LIVE) for at in times], now=T0 + 40 * STEP)
    ids = {row["leg_id"] for row in t.journal.rows()}
    assert ids == {f"{T0 + 20 * STEP}-"}
    assert sw.leg_ids_as_sent(frame, times) == [f"{T0 + 20 * STEP}-"] * 3
    body = jr.outcomes(t.journal, "all", BUY, T0 + 40 * STEP, 8, 0.30)
    assert {row["leg_id"] for row in body["rows"]} == ids


# --- statistics by filter ---------------------------------------------------------------------------------


STATES = [sim.PENDING_ENTRY, sim.NO_ENTRY, sim.OPEN, sim.WIN, sim.LOSS, sim.BREAKEVEN, sim.UNCERTAIN]


def fill_journal(journal: jr.Journal, now: int) -> None:
    """Rows of every state and both sides, spread from 40 days ago to now."""
    ages = [0, 3600, 5 * 3600, 20 * 3600, 2 * 86400, 6 * 86400, 8 * 86400, 15 * 86400, 29 * 86400, 31 * 86400, 40 * 86400]
    rows, results = [], []
    for k, age in enumerate(ages * 2):
        at = (now - age) // STEP * STEP - STEP * (k // len(ages))
        side = BUY if k % 2 else SELL
        state = STATES[k % len(STATES)]
        d = decision(side, at)
        row = jr.Tracker(journal, FineSource(), cost_usd=0.3).row_for(d, candles([(100, 101, 99, 100)] * 3), "live", now)
        rows.append(row)
        closed = state in sim.CLOSED_STATES
        net = {sim.WIN: 1.2, sim.LOSS: -1.1, sim.BREAKEVEN: 0.01}.get(state)
        results.append(
            (row["id"], sim.SimResult(row["id"], side, at, at + 2 * STEP, state, net_r=net, gross_r=net, exit_reason="tp" if closed else None))
        )
    journal.record(rows)
    for row_id, result in results:
        journal.save_outcome(row_id, result, 0.3, now)


@pytest.mark.parametrize("offset", [0, 8, -5])
def test_outcome_counts_per_filter_add_up(tmp_path, offset):
    now = T0 + 41 * 86400 + 1234
    journal = jr.Journal(tmp_path / "signals.db")
    fill_journal(journal, now)
    keys = ["total", "pending_entry", "no_entry", "open", "win", "loss", "breakeven", "uncertain", "n_closed"]
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    for period in jr.PERIODS:
        for side in ("all", BUY, SELL):
            body = jr.outcomes(journal, period, side, now, offset, 0.3)
            seen[period, side] = body
            stats = body["stats"]
            assert stats["total"] == sum(stats[s] for s in ("pending_entry", "no_entry", "open", "win", "loss", "breakeven", "uncertain"))
            assert stats["n_closed"] == stats["win"] + stats["loss"] + stats["breakeven"]
            assert len(body["rows"]) == stats["total"]
            assert [r["signal_time"] for r in body["rows"]] == sorted((r["signal_time"] for r in body["rows"]), reverse=True)
    for period in jr.PERIODS:
        for key in keys:  # BUY + SELL = all
            assert seen[period, BUY]["stats"][key] + seen[period, SELL]["stats"][key] == seen[period, "all"]["stats"][key]
    for side in ("all", BUY, SELL):  # today within 7 days within 30 days within all
        ids = {p: {r["id"] for r in seen[p, side]["rows"]} for p in jr.PERIODS}
        assert ids["today"] <= ids["7d"] <= ids["30d"] <= ids["all"]
        for key in keys:
            counts = [seen[p, side]["stats"][key] for p in jr.PERIODS]
            assert counts == sorted(counts)
    assert seen["all", "all"]["stats"]["total"] == 22 and seen["30d", "all"]["stats"]["total"] < 22
    start, end = jr.period_window("today", now, offset)
    assert end - start == 86400 and (start + offset * 3600) % 86400 == 0 and start <= now < end


def test_the_body_says_simulation_and_the_estimated_cost(tmp_path):
    journal = jr.Journal(tmp_path / "signals.db", FEED)
    body = jr.outcomes(journal, "7d", "all", T0, 8, 0.30)
    assert body["label"] == "simulation" and body["cost"] == {"usd": 0.30, "label": "тооцоолсон зардал"}
    assert body["stats"]["total"] == 0 and body["stats"]["win_rate"] is None and body["rows"] == []
    with pytest.raises(ValueError):
        jr.outcomes(journal, "week", "all", T0, 8, 0.30)


# --- the live feed writes it --------------------------------------------------------------------------------


def feed_with_journal(path, cursor: int = 1400) -> tuple[LiveFeed, FakeSource, FakeClock, jr.Tracker]:
    clock = FakeClock(opens_at(cursor - 1) + 3)
    source = FakeSource(UP, cursor, clock)
    t = jr.Tracker(jr.Journal(path), source, cost_usd=0.30, sleep=lambda s: None)
    feed = LiveFeed(
        source, make_settings(history_candles=1300), live.notify.MemoryNotifier(), clock=FakeClock(clock.now),
        timer=FakeClock(5000.0), closed_hours=lambda t: False, journal=t,
    )  # fmt: skip
    return feed, source, clock, t


def test_the_live_feed_records_each_sent_signal_once_across_a_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(live, "REPLAY", 60)
    path = tmp_path / "signals.db"
    feed, source, clock, t = feed_with_journal(path)
    feed.poll()
    replayed = {row["id"] for row in t.journal.rows()}
    sent = {jr.signal_id(1, d.result.signal, d.result.signal_time) for d in feed._decisions if d.sent}
    assert replayed == sent and replayed  # every sent signal of the replay, once
    assert {row["origin"] for row in t.journal.rows()} == {jr.ORIGIN_REPLAY}
    for _ in range(12):  # twelve more candles, one cycle each
        source.cursor += 1
        clock.now = opens_at(source.cursor - 1) + 3
        feed._clock = FakeClock(clock.now)
        feed._timer.now += 900
        feed.poll()
    later = t.journal.rows()
    assert len(later) == len({row["id"] for row in later}) >= len(replayed)
    assert all(row["state"] is not None for row in later)  # each was worked out on the candles
    feed.close()
    t.journal.close()

    # A restart on the same file: the replay covers the same candles again; nothing is doubled.
    again, source2, clock2, t2 = feed_with_journal(path, cursor=source.cursor)
    again.poll()
    rows = t2.journal.rows()
    assert len(rows) == len({row["id"] for row in rows})
    assert {row["id"] for row in later} <= {row["id"] for row in rows}
    again.close()


@pytest.mark.parametrize("live_candles", [1, 3, 9, 20, 26])
def test_a_restart_never_records_a_signal_the_running_feed_blocked_as_duplicate(tmp_path, monkeypatch, live_candles):
    # These restart points make the replay window start inside a run of BUY proposals where the running
    # feed had blocked the first candle as DUPLICATE: replayed from scratch, the chain flips.
    monkeypatch.setattr(live, "REPLAY", 60)
    path = tmp_path / "signals.db"
    feed, source, clock, t = feed_with_journal(path)
    feed.poll()
    for _ in range(live_candles):
        source.cursor += 1
        clock.now = opens_at(source.cursor - 1) + 3
        feed._clock = FakeClock(clock.now)
        feed._timer.now += 900
        feed.poll()
    before = {row["id"] for row in t.journal.rows()}
    blocked = {
        jr.signal_id(1, d.result.signal, d.result.signal_time) for d in feed._decisions if d.blocked == fl.DUPLICATE
    }
    feed.close()
    t.journal.close()

    again, source2, clock2, t2 = feed_with_journal(path, cursor=source.cursor)
    again.poll()
    replay_sent = {jr.signal_id(1, d.result.signal, d.result.signal_time) for d in again._decisions if d.sent}
    assert replay_sent & blocked  # the replay alone does call some of the blocked candles "sent"
    after = {row["id"] for row in t2.journal.rows()}
    assert after == before  # no new candle closed: the restart adds no row
    again.close()
    t2.journal.close()


def test_a_replayed_signal_is_kept_when_no_recorded_signal_of_its_side_was_still_valid(tmp_path):
    t = tracker(tmp_path)
    frame = candles([(100.0, 100.4, 99.8, 100.1)] * 8)
    t.update(frame, [(decision(BUY, T0 + STEP), jr.ORIGIN_LIVE)], now=T0 + 8 * STEP)
    replayed = [
        decision(BUY, T0 + 2 * STEP),  # BUY at T0 + STEP still valid: a DUPLICATE, no row
        decision(SELL, T0 + 2 * STEP),  # the other side: a row
        decision(BUY, T0 + 3 * STEP),  # BUY at T0 + STEP expired at T0 + 3 * STEP: a row
        decision(BUY, T0 + 4 * STEP),  # BUY at T0 + 3 * STEP (just written) still valid: no row
    ]
    assert t.journal.record(t.row_for(d, frame, jr.ORIGIN_REPLAY, T0) for d in replayed) == 2
    late = decision(BUY, T0 + 4 * STEP + 60)
    assert t.journal.record([t.row_for(late, frame, jr.ORIGIN_LATE, T0)]) == 1  # the feed's own decision is kept
    assert [r["id"] for r in t.journal.rows()] == [
        f"r1-BUY-{T0 + STEP}", f"r1-SELL-{T0 + 2 * STEP}", f"r1-BUY-{T0 + 3 * STEP}", f"r1-BUY-{T0 + 4 * STEP + 60}"
    ]  # fmt: skip


def test_a_journal_error_never_costs_the_feed_a_cycle(tmp_path, monkeypatch):
    monkeypatch.setattr(live, "REPLAY", 12)
    feed, source, clock, t = feed_with_journal(tmp_path / "signals.db")

    def broken(*args: Any) -> None:
        raise RuntimeError("disk full")

    monkeypatch.setattr(t, "update", broken)
    feed.poll()
    assert feed.snapshot()["feed"] == "ok"
    feed.close()
