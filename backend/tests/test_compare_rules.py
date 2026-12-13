from __future__ import annotations

import math
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from backend.app.core import simulate as sim
from backend.app.datasource.base import DataSourceError
from backend.scripts import compare_rules as cr

TUESDAY = 1794873600  # 2026-11-17 00:00 UTC, a Tuesday
SATURDAY = TUESDAY + 4 * 86400


def record(state: str, net_r: float | None = None, *, signal_time: int = TUESDAY + 36000, exit_time: int | None = None,
           exit_reason: str | None = None, fill: float | None = 100.0, signal_id: str | None = None) -> sim.SimResult:
    return sim.SimResult(
        signal_id=signal_id,
        side="BUY",
        signal_time=signal_time,
        expires_at=signal_time + 1800,
        state=state,
        fill_price=fill,
        exit_time=exit_time,
        exit_reason=exit_reason,
        net_r=net_r,
        gross_r=net_r,
    )


def test_klines_weight_follows_the_exchange_table():
    assert [cr.klines_weight(n) for n in (15, 99, 100, 499, 500, 1000, 1001, 1500)] == [1, 1, 2, 2, 5, 5, 10, 10]


def test_replay_cache_recomputes_if_a_candle_high_is_corrected(tmp_path):
    frame = pd.DataFrame([{
        "time": TUESDAY, "open": 100.0, "high": 101.0, "low": 99.0,
        "close": 100.0, "volume": 1.0, "closed": True,
    }])
    cache = tmp_path / "decisions.json"

    assert cr.cached_replay(frame, cache, cr.LIVE_WINDOW)[2]
    assert not cr.cached_replay(frame, cache, cr.LIVE_WINDOW)[2]
    frame.loc[0, "high"] = 102.0
    assert cr.cached_replay(frame, cache, cr.LIVE_WINDOW)[2]


def test_max_drawdown_is_the_largest_fall_from_a_peak():
    assert cr.max_drawdown([1, -1, -1, 2, -3]) == pytest.approx(3.0)
    assert cr.max_drawdown([-1, -1]) == pytest.approx(2.0)  # the start counts as a peak of 0
    assert cr.max_drawdown([]) == 0.0


def test_longest_losing_streak_is_ended_by_a_win_or_a_breakeven():
    states = [sim.LOSS, sim.LOSS, sim.BREAKEVEN, sim.LOSS, sim.LOSS, sim.LOSS, sim.WIN, sim.LOSS]
    assert cr.longest_streak(states) == 3


def test_wilson_interval_of_five_in_ten():
    low, high = cr.wilson(5, 10)
    assert low == pytest.approx(0.2366, abs=1e-4)
    assert high == pytest.approx(0.7634, abs=1e-4)
    assert cr.wilson(0, 0) is None


def test_bootstrap_is_repeatable_and_holds_the_mean():
    values = [1.0, -1.0, 0.5, -0.5, 2.0, -1.0]
    a = cr.bootstrap_mean(values, np.random.default_rng(1), resamples=2000)
    b = cr.bootstrap_mean(values, np.random.default_rng(1), resamples=2000)
    assert a == b
    assert a is not None and a[0] < sum(values) / len(values) < a[1]
    assert cr.bootstrap_mean([1.0], np.random.default_rng(1)) is None


def test_paired_difference_of_keeping_everything_is_zero():
    net = [1.0, -1.0, 2.0, -1.0, 0.0]
    won = [True, False, True, False, False]
    found = cr.paired_difference(net, won, [True] * 5, np.random.default_rng(3), resamples=500)
    assert found["avg_net_r"] == pytest.approx((0.0, 0.0))
    assert found["win_rate"] == pytest.approx((0.0, 0.0))


def test_paired_difference_sees_a_filter_that_keeps_only_winners():
    net = [2.0] * 30 + [-1.0] * 30
    won = [True] * 30 + [False] * 30
    kept = [True] * 30 + [False] * 30
    found = cr.paired_difference(net, won, kept, np.random.default_rng(3), resamples=500)
    assert found["avg_net_r"] is not None and found["avg_net_r"][0] > 0


def test_day_block_bootstrap_keeps_days_together():
    # Two days, each internally identical: resampling days gives only the two day means and their mix.
    net = [1.0, 1.0, 1.0, -1.0, -1.0, -1.0]
    won = [True, True, True, False, False, False]
    days = [10, 10, 10, 11, 11, 11]
    found = cr.day_block_bootstrap(net, won, [True] * 6, days, np.random.default_rng(5), resamples=2000)
    assert found["avg_net_r"] == pytest.approx((-1.0, 1.0))
    assert found["diff_avg_net_r"] == pytest.approx((0.0, 0.0))
    assert cr.day_block_bootstrap(net, won, [True] * 6, [10] * 6, np.random.default_rng(5))["avg_net_r"] is None


def test_judged_needs_both_intervals_on_one_side():
    assert cr.judged((0.1, 0.2), (0.05, 0.3)) == "above"
    assert cr.judged((0.1, 0.2), (-0.05, 0.3)) == "includes 0"
    assert cr.judged((-0.2, -0.1), (-0.3, -0.01)) == "below"
    assert cr.judged(None, (0.1, 0.2)) == "no interval"


def test_metrics_counts_add_up_and_break_even_win_rate():
    records = [
        record(sim.WIN, 1.2, exit_time=TUESDAY + 40000, signal_id="a"),
        record(sim.LOSS, -1.0, exit_time=TUESDAY + 41000, signal_id="b"),
        record(sim.LOSS, -1.1, exit_time=TUESDAY + 42000, signal_id="c"),
        record(sim.BREAKEVEN, 0.01, exit_time=TUESDAY + 43000, signal_id="d"),
        record(sim.NO_ENTRY, fill=None, signal_id="e"),
        record(sim.UNCERTAIN, signal_id="f"),
        record(sim.UNCERTAIN, fill=None, signal_id="g"),
        record(sim.OPEN, signal_id="h"),
        record(sim.PENDING_ENTRY, fill=None, signal_id="i"),
    ]
    m = cr.metrics(records)
    assert m.signals == 9
    assert m.win + m.loss + m.breakeven + m.uncertain + m.no_entry + m.open_trades + m.pending_entry == m.signals
    assert m.entered == 6  # four closed, one uncertain with a fill, one open
    assert m.n_closed == 4 and m.win_rate == pytest.approx(0.25)
    assert m.no_entry_share == pytest.approx(1 / 8)
    assert m.total_net_r == pytest.approx(1.2 - 1.0 - 1.1 + 0.01)
    assert m.longest_losing_streak == 2
    assert m.max_drawdown_r == pytest.approx(2.1)
    assert m.breakeven_win_rate == pytest.approx(1.05 / (1.2 + 1.05))


def test_open_hours_path_drops_a_trade_held_into_the_weekend():
    friday_evening = SATURDAY - 3 * 3600  # Friday 21:00 UTC
    held = record(sim.WIN, 1.3, signal_time=friday_evening, exit_time=friday_evening + 5 * 3600, exit_reason=sim.EXIT_TP)
    quick = record(sim.WIN, 1.3, signal_time=friday_evening, exit_time=friday_evening + 1800, exit_reason=sim.EXIT_TP)
    assert not cr.in_open_hours(held, data_end=SATURDAY + 86400 * 3)
    assert cr.in_open_hours(quick, data_end=SATURDAY + 86400 * 3)


def test_open_hours_path_of_a_no_entry_ends_with_its_window():
    late = TUESDAY + 21 * 3600 + 1800  # 21:30: the window 21:30 to 22:00 is open, 22:00 is the daily break
    assert cr.in_open_hours(record(sim.NO_ENTRY, fill=None, signal_time=late), data_end=TUESDAY + 86400)
    later = TUESDAY + 21 * 3600 + 2700  # 21:45: the window reaches 22:00
    assert not cr.in_open_hours(record(sim.NO_ENTRY, fill=None, signal_time=later), data_end=TUESDAY + 86400)


def test_path_end_of_an_exit_inside_a_candle_is_that_candle():
    r = record(sim.LOSS, -1.0, exit_time=TUESDAY + 36000 + 900 + 7 * 60, exit_reason=sim.EXIT_SL)
    assert cr.path_end_open(r, data_end=TUESDAY + 86400) == TUESDAY + 36000 + 900
    t = record(sim.LOSS, -0.3, exit_time=TUESDAY + 36000 + 96 * 900, exit_reason=sim.EXIT_TIME)
    assert cr.path_end_open(t, data_end=TUESDAY + 2 * 86400) == TUESDAY + 36000 + 95 * 900


class FakeSource:
    def __init__(self, fail_status: int | None = None) -> None:
        self.calls: list[tuple[str, int | None, int | None]] = []
        self.fail_status = fail_status

    def fetch_history(self, timeframe: str, start: int | None = None, end: int | None = None) -> pd.DataFrame:
        self.calls.append((timeframe, start, end))
        if self.fail_status is not None:
            raise DataSourceError("refused", status=self.fail_status)
        assert start is not None and end is not None
        times = list(range(start, end + 61, 60))  # one candle past the end, as a page does
        return pd.DataFrame(
            {"time": times, "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5, "volume": 1.0, "closed": True}
        )


def test_m1_lookup_asks_once_per_candle_and_keeps_the_answer(tmp_path):
    source = FakeSource()
    lookup = cr.M1Lookup(source, tmp_path, pause=0.0)  # type: ignore[arg-type]
    first = lookup(TUESDAY, TUESDAY + 900)
    again = lookup(TUESDAY, TUESDAY + 900)
    assert source.calls == [("M1", TUESDAY, TUESDAY + 840)]
    assert first is not None and list(first["time"]) == list(range(TUESDAY, TUESDAY + 900, 60))
    assert again is first and lookup.requests == 1 and lookup.asked == {TUESDAY}

    later = cr.M1Lookup(FakeSource(fail_status=500), tmp_path, pause=0.0)  # type: ignore[arg-type]
    from_file = later(TUESDAY, TUESDAY + 900)
    assert later.requests == 0 and from_file is not None
    assert list(from_file["time"]) == list(first["time"])
    assert from_file["closed"].dtype == bool


def test_m1_lookup_stops_after_a_refusal_and_stores_nothing(tmp_path):
    source = FakeSource(fail_status=429)
    lookup = cr.M1Lookup(source, tmp_path, pause=0.0)  # type: ignore[arg-type]
    assert lookup(TUESDAY, TUESDAY + 900) is None
    assert lookup(TUESDAY + 900, TUESDAY + 1800) is None
    assert len(source.calls) == 1 and lookup.refused
    assert not (tmp_path / cr.M1_ASKED_FILE).exists()


# --- one position at a time (PLAN 6 rule 3) ------------------------------------------

S0 = TUESDAY + 36000  # a signal time on the M15 grid


def test_one_position_skips_signals_while_a_trade_holds_the_slot():
    records = [
        # taken; SL touched inside the candle opening at S0 + 2 x 900: the slot is free at that candle's close
        record(sim.LOSS, -1.0, signal_time=S0, exit_time=S0 + 2 * 900 + 7 * 60, exit_reason=sim.EXIT_SL),
        record(sim.WIN, 1.3, signal_time=S0 + 1800, exit_time=S0 + 9000, exit_reason=sim.EXIT_TP),  # skipped
        record(sim.WIN, 1.3, signal_time=S0 + 3 * 900, exit_time=S0 + 5 * 900, exit_reason=sim.EXIT_TP),  # taken
    ]
    assert cr.one_position(records, data_end=S0 + 86400) == [0, 2]


def test_one_position_time_exit_holds_until_its_close():
    records = [
        record(sim.LOSS, -0.4, signal_time=S0, exit_time=S0 + 96 * 900, exit_reason=sim.EXIT_TIME),
        record(sim.WIN, 1.3, signal_time=S0 + 95 * 900, exit_time=S0 + 97 * 900, exit_reason=sim.EXIT_TP),
        record(sim.WIN, 1.3, signal_time=S0 + 96 * 900, exit_time=S0 + 98 * 900, exit_reason=sim.EXIT_TP),
    ]
    assert cr.one_position(records, data_end=S0 + 3 * 86400) == [0, 2]


def test_one_position_no_entry_holds_its_window_and_open_holds_to_the_end():
    no_entry = record(sim.NO_ENTRY, fill=None, signal_time=S0)  # window S0 .. S0 + 1800
    inside = record(sim.WIN, 1.3, signal_time=S0 + 900, exit_time=S0 + 3600, exit_reason=sim.EXIT_TP)
    after = record(sim.OPEN, signal_time=S0 + 1800)
    never = record(sim.WIN, 1.3, signal_time=S0 + 7200, exit_time=S0 + 9000, exit_reason=sim.EXIT_TP)
    assert cr.one_position([no_entry, inside, after, never], data_end=S0 + 86400) == [0, 2]


def test_one_position_uncertain_holds_until_the_candle_that_could_not_be_settled():
    unsure = replace(record(sim.UNCERTAIN, signal_time=S0), uncertain_reason=sim.FINE_TIE, uncertain_time=S0 + 900)
    blocked = record(sim.WIN, 1.3, signal_time=S0 + 900, exit_time=S0 + 3600, exit_reason=sim.EXIT_TP)
    free = record(sim.WIN, 1.3, signal_time=S0 + 1800, exit_time=S0 + 3600, exit_reason=sim.EXIT_TP)
    assert cr.one_position([unsure, blocked, free], data_end=S0 + 86400) == [0, 2]


def interval_data(n: int, avg: float, ci: tuple[float, float], block: tuple[float, float]) -> dict:
    return {
        "n_closed": n, "avg_net_r": avg, "avg_net_r_ci": ci, "block_avg_net_r_ci": block,
        "diff_avg_net_r_ci": (-0.1, 0.1), "block_diff_avg_net_r_ci": (-0.1, 0.1),
    }


def all_keys(entry: dict) -> dict:
    return {f"{v}@{c:.2f}": entry for v in cr.VARIANTS for c in cr.COST_LEVELS}


def test_overlapping_verdict_lines_give_no_gate_verdict():
    whole = all_keys(interval_data(7000, 0.03, (0.001, 0.05), (-0.03, 0.08)))
    last = all_keys(interval_data(2000, 0.04, (-0.01, 0.09), (-0.06, 0.14)))
    lines = cr.verdict_lines(whole, last)
    assert len(lines) == len(cr.VARIANTS) * len(cr.COST_LEVELS)
    for line in lines:
        assert "gate" not in line.lower() or "not the PLAN 6" in line
        assert "is met" not in line and "not met" not in line
        assert "overlapping" in line


def test_one_position_verdicts_judge_the_plan_6_gate_as_an_approximation():
    good = cr.one_position_verdicts(all_keys(interval_data(630, 0.038, (-0.05, 0.13), (-0.06, 0.14))))
    assert all("gate as written is met" in line and "approximation" in line for line in good)
    assert all("not distinguishable from 0" in line for line in good)
    small = cr.one_position_verdicts(all_keys(interval_data(99, 0.5, (0.1, 0.9), (0.1, 0.9))))
    assert all("under 100" in line and "is met" not in line for line in small)
    negative = cr.one_position_verdicts(all_keys(interval_data(300, -0.01, (-0.1, 0.08), (-0.1, 0.08))))
    assert all("gate not met" in line for line in negative)


# --- US summer time: hours probably_closed counts as open -------------------------------


def test_us_summer_time_follows_the_us_rule():
    assert cr.us_summer_time(1773817200)  # 2026-03-18 07:00 UTC
    assert not cr.us_summer_time(1772953199)  # 2026-03-08 06:59:59 UTC, one second before it starts
    assert cr.us_summer_time(1772953200)  # 2026-03-08 07:00 UTC (02:00 New York, second Sunday of March)
    assert cr.us_summer_time(1793512799)  # 2026-11-01 05:59:59 UTC
    assert not cr.us_summer_time(1793512800)  # 2026-11-01 06:00 UTC (02:00 New York, first Sunday of November)
    assert not cr.us_summer_time(1767268800)  # 2026-01-01 12:00 UTC


def test_summer_hours_missed_are_21_utc_on_weekdays_in_summer_only():
    wednesday_summer = 1784073600  # 2026-07-15 00:00 UTC, a Wednesday
    assert cr.summer_hour_missed(wednesday_summer + 21 * 3600 + 1800)  # daily break 21:00-22:00 UTC in summer
    assert not cr.summer_hour_missed(wednesday_summer + 22 * 3600)  # probably_closed already says closed
    assert not cr.summer_hour_missed(wednesday_summer + 20 * 3600)
    friday_summer = wednesday_summer + 2 * 86400
    assert cr.summer_hour_missed(friday_summer + 21 * 3600)  # the Friday close is 21:00 UTC in summer
    assert not cr.summer_hour_missed(TUESDAY + 21 * 3600)  # 2026-11-17: winter time
    sunday_summer = wednesday_summer + 4 * 86400
    assert not cr.summer_hour_missed(sunday_summer + 21 * 3600)  # Sunday: probably_closed already says closed


# --- the M15 history's sidecar -------------------------------------------------------


class HistorySource:
    def fetch_history(self, timeframe: str, start: int | None = None, end: int | None = None) -> pd.DataFrame:
        times = np.arange(TUESDAY, TUESDAY + 5 * 900, 900)
        return pd.DataFrame(
            {"time": times, "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5, "volume": 1.0, "closed": True}
        )


def test_load_m15_says_who_wrote_the_sidecar(tmp_path):
    path = tmp_path / cr.M15_FILE
    _, downloaded = cr.load_m15(path, HistorySource())  # type: ignore[arg-type]
    assert downloaded["this_run"] == "downloaded" and "this script" in downloaded["note"]
    _, read = cr.load_m15(path, HistorySource())  # type: ignore[arg-type]
    assert read["this_run"] == "read from file" and read["note"] == downloaded["note"]
    path.with_suffix(".json").write_text('{"requests": 23, "note": "written by hand"}', encoding="utf-8")
    _, by_hand = cr.load_m15(path, HistorySource())  # type: ignore[arg-type]
    assert by_hand["note"] == "written by hand"
    path.with_suffix(".json").write_text('{"requests": 23}', encoding="utf-8")
    _, unknown = cr.load_m15(path, HistorySource())  # type: ignore[arg-type]
    assert "not known" in unknown["note"]


def test_signal_near_the_end_of_the_data_stays_open_or_pending():
    times = np.arange(TUESDAY, TUESDAY + 10 * 900, 900)
    closed = pd.DataFrame({"time": times, "open": 100.0, "high": 100.5, "low": 99.5, "close": 100.0})
    signal = cr.SentSignal(
        signal_id="r1-BUY-x", rules_version=1, side="BUY", candle_time=int(times[3]), signal_time=int(times[4]),
        expires_at=int(times[6]), score=4, h1_score=2, run=1, entry=100.0, zone_low=99.75, zone_high=100.25,
        sl_distance=3.0, tp_distance=4.0,
    )
    end = int(times[-1]) + 900  # the close of the last candle: no candle of this signal's window exists yet
    late = cr.SentSignal(**{**signal.__dict__, "signal_time": end, "expires_at": end + 1800})
    found = cr.simulate_signals([signal, late], closed, 0.3, None)
    assert [r.state for r in found] == [sim.OPEN, sim.PENDING_ENTRY]
    assert math.isclose(found[0].costs, 0.3)
