"""The honest live record's pure maths (backend/app/core/outcome_record.py; the stats-record spec of 2026-12-21).

Break-even win rate from net R, the UTC-day block bootstrap of mean net R (the C0 path of S1's evaluation,
bit for bit), runs known at decision time, and one position at a time on the journal's own outcomes.
``quality`` is imported here only, to pin the equality with S1's bootstrap; the module never calls it.
"""

from __future__ import annotations

import json
import math
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from backend.app.core import outcome_record as orc
from backend.app.core import quality as q
from backend.app.core import serial_positions as sp
from backend.app.core import simulate as sim
from backend.app.core.signal import BUY, SELL

M15 = 900
DAY = 86_400
T0 = 1_797_000_000 - 1_797_000_000 % DAY  # a UTC midnight
SIG = T0 + 10 * 3600  # 10:00 UTC, on the M15 grid


# --- helpers ----------------------------------------------------------------------------------------


def result(state: str, net_r: float | None = None, *, t: int = SIG, sid: str | None = None, side: str = BUY,
           exit_reason: str | None = None, exit_time: int | None = None, **changes: object) -> sim.SimResult:  # fmt: skip
    base = sim.SimResult(
        signal_id=sid if sid is not None else f"{side}-{t}",
        side=side,
        signal_time=t,
        expires_at=t + 2 * M15,
        state=state,
        net_r=net_r,
        exit_reason=exit_reason if exit_reason is not None else ("tp" if state == sim.WIN else "sl" if state == sim.LOSS
                                                                 else "time" if state == sim.BREAKEVEN else None),
        exit_time=exit_time,
    )  # fmt: skip
    return replace(base, **changes)


def graded(net_r: float, **kw: object) -> sim.SimResult:
    """A closed result graded as the simulator grades it."""
    return result(sim.grade(net_r), net_r, **kw)


def signal(t: int = SIG, side: str = BUY, sid: str | None = None, expires_at: int | None = None) -> sim.SimSignal:
    return sim.SimSignal(
        side=side, signal_time=t, entry=100.0, zone_low=99.0, zone_high=101.0, sl_distance=6.0, tp_distance=8.0,
        expires_at=expires_at if expires_at is not None else t + 2 * M15, signal_id=sid if sid is not None else f"{side}-{t}",
    )  # fmt: skip


def item(state: str, t: int, *, net_r: float | None = None, exit_reason: str | None = None,
         exit_time: int | None = None, side: str = BUY, **changes: object) -> tuple[sim.SimSignal, sim.SimResult]:  # fmt: skip
    sig = signal(t, side)
    res = result(state, net_r, t=t, sid=sig.signal_id, side=side, exit_reason=exit_reason, exit_time=exit_time,
                 expires_at=sig.expires_at, **changes)  # fmt: skip
    return sig, res


def no_bars() -> pd.DataFrame:
    return pd.DataFrame({name: pd.Series(dtype="int64" if name == "time" else "float64")
                         for name in ("time", "open", "high", "low", "close")})  # fmt: skip


def run_row(rid: str, side: str, t: int, decided: float | None, *, valid: int = 2, rules: int = 1) -> orc.RunRow:
    return orc.RunRow(id=rid, rules_version=rules, side=side, signal_time=t, expires_at=t + valid * M15, decided_at=decided)


def finite_everywhere(value: object) -> None:
    json.dumps(value, allow_nan=False)  # raises on NaN or an infinity


# --- 1-4: break-even win rate -----------------------------------------------------------------------


def test_break_even_without_breakevens_is_the_average_loss_over_win_plus_loss():
    rows = [graded(2.0), graded(1.0), graded(-1.0), graded(-1.2), graded(-0.8)]
    got = orc.break_even(rows)
    w, l = 1.5, 1.0  # mean win R, mean loss R (positive)
    assert got["n_closed"] == 5 and (got["win"], got["loss"], got["breakeven"]) == (2, 3, 0)
    assert got["avg_win_r"] == pytest.approx(w) and got["avg_loss_r"] == pytest.approx(l)
    assert got["avg_breakeven_r"] is None
    assert got["break_even_win_rate"] == pytest.approx(l / (w + l))
    assert got["win_rate"] == pytest.approx(0.4)
    assert got["position"] == orc.EQUAL and got["reason"] is None  # 0.4 = 1 / 2.5: mean net R is 0
    assert math.fsum(r.net_r for r in rows) == pytest.approx(0.0, abs=1e-12)
    above = orc.break_even(rows + [graded(1.5)])
    assert above["position"] == orc.ABOVE and above["win_rate"] > above["break_even_win_rate"]
    below = orc.break_even(rows + [graded(-1.0)])
    assert below["position"] == orc.BELOW


def test_break_even_with_breakevens_uses_the_full_formula():
    rows = [graded(2.0), graded(-1.0), graded(-1.0), graded(0.04), graded(-0.02)]
    got = orc.break_even(rows)
    n, e = 5, 2
    w_, l_, b_ = 2.0, 1.0, 0.01
    share = e / n
    assert got["breakeven"] == 2 and got["avg_breakeven_r"] == pytest.approx(b_)
    assert got["break_even_win_rate"] == pytest.approx(((1 - share) * l_ - share * b_) / (w_ + l_))
    mean = math.fsum(r.net_r for r in rows) / n
    assert mean == pytest.approx((w_ + l_) * (got["win_rate"] - got["break_even_win_rate"]))


def test_the_win_rate_is_above_break_even_exactly_when_mean_net_r_is_positive():
    rng = np.random.default_rng(20261221)
    checked = 0
    for _ in range(300):
        n = int(rng.integers(2, 40))
        values = list(rng.normal(0.0, 1.2, n)) + [0.03 * float(rng.normal())] * int(rng.integers(0, 3))
        rows = [graded(float(v), t=SIG + i * M15) for i, v in enumerate(values)]
        got = orc.break_even(rows)
        if got["reason"] is not None:
            continue
        mean = math.fsum(r.net_r for r in rows) / len(rows)
        if abs(mean) < 1e-9:
            continue
        checked += 1
        expected = orc.ABOVE if mean > 0 else orc.BELOW
        assert got["position"] == expected, (values, got)
        assert np.sign(got["win_rate"] - got["break_even_win_rate"]) == np.sign(mean)
    assert checked > 250


def test_no_closed_no_win_and_no_loss_give_none_with_the_reason_and_other_rows_are_ignored():
    others = [
        result(sim.OPEN), result(sim.PENDING_ENTRY), result(sim.NO_ENTRY), result(sim.UNCERTAIN),
        result(sim.WIN, math.nan), result(sim.LOSS, None), result(sim.WIN, math.inf),
    ]  # fmt: skip
    empty = orc.break_even(others)
    assert empty["n_closed"] == 0 and empty["reason"] == orc.NO_CLOSED
    assert empty["break_even_win_rate"] is None and empty["position"] is None and empty["win_rate"] is None
    no_win = orc.break_even(others + [graded(-1.0), graded(0.01)])
    assert (no_win["n_closed"], no_win["reason"], no_win["win_rate"]) == (2, orc.NO_WIN, 0.0)
    assert no_win["break_even_win_rate"] is None and no_win["position"] is None and no_win["avg_win_r"] is None
    no_loss = orc.break_even(others + [graded(1.0)])
    assert (no_loss["reason"], no_loss["win_rate"], no_loss["avg_loss_r"]) == (orc.NO_LOSS, 1.0, None)
    assert no_loss["break_even_win_rate"] is None and no_loss["position"] is None
    assert set(no_loss) == {"n_closed", "win", "loss", "breakeven", "avg_win_r", "avg_loss_r", "avg_breakeven_r",
                            "win_rate", "break_even_win_rate", "position", "reason"}  # fmt: skip
    finite_everywhere([empty, no_win, no_loss])


# --- 5-6: the UTC-day block bootstrap ------------------------------------------------------------------


def s1_sample(days: int = 15) -> list[dict]:
    """Closed and other rows over ``days`` UTC days, priced through gross R, fill and stop as the journal does."""
    rng = np.random.default_rng(5)
    rows = []
    for d in range(days):
        for j in range(int(rng.integers(1, 6))):
            t = T0 + d * DAY + 3600 + j * 2 * M15
            fill = round(2650.0 + float(rng.normal(0, 30)), 2)
            sl_distance = round(float(rng.uniform(3.0, 9.0)), 2)
            side = BUY if rng.random() < 0.5 else SELL
            stop = fill - sl_distance if side == BUY else fill + sl_distance
            gross = float(rng.choice([8.0 / 6.0, -1.0, float(rng.normal(0.1, 0.4))]))
            reason = "tp" if gross > 1 else "sl" if gross == -1.0 else "time"
            rows.append({"id": f"r{d}-{j}", "side": side, "signal_time": t, "state": sim.grade(gross - 0.3 / sl_distance),
                         "exit_reason": reason, "gross_r": gross, "fill_price": fill, "stop_loss": stop,
                         "sl_distance": sl_distance, "s1": 0})  # fmt: skip
        rows.append({"id": f"o{d}", "side": BUY, "signal_time": T0 + d * DAY + 7200, "state": sim.OPEN,
                     "exit_reason": None, "gross_r": None, "fill_price": None, "stop_loss": None, "sl_distance": 6.0,
                     "s1": 0})  # fmt: skip
    return rows


def test_the_interval_equals_s1s_bootstrap_bit_for_bit_on_its_own_points_and_within_1e12_on_journal_r():
    rows = s1_sample()
    closed = [r for r in rows if r["state"] in sim.CLOSED_STATES]
    points = [(r["signal_time"], q.net_r_at(r, 0.30)) for r in closed]
    got = orc.day_block_interval(points)
    want = q.day_cluster_bootstrap(rows, 0.30)
    assert got["days"] == want["days"] == 15 and got["n"] == want["n_closed"]["c0"] == len(closed)
    assert (got["mean"], got["lo"], got["hi"]) == (want["c0"]["mean"], want["c0"]["lo"], want["c0"]["hi"])
    assert got["reason"] is None and got["lo"] < got["mean"] < got["hi"]
    # The journal's net R (simulate.reprice on the signal's sl_distance) differs in the last bits only.
    repriced = []
    for r in closed:
        res = sim.SimResult(r["id"], r["side"], r["signal_time"], r["signal_time"] + 2 * M15, r["state"],
                            fill_price=r["fill_price"], stop_loss=r["stop_loss"], gross_r=r["gross_r"],
                            exit_reason=r["exit_reason"])  # fmt: skip
        repriced.append((r["signal_time"], sim.reprice(res, sim.Costs(spread=0.30), r["sl_distance"]).net_r))
    journal = orc.day_block_interval(repriced)
    for name in ("mean", "lo", "hi"):
        assert journal[name] == pytest.approx(want["c0"][name], abs=1e-12, rel=0)


def test_the_interval_needs_min_days_and_never_gives_nan():
    nine = [(T0 + d * DAY + 60, (-1.0) ** d * 0.5 + 0.1) for d in range(9)] + [(T0 + 120, 1.0)]
    few = orc.day_block_interval(nine)
    assert few["reason"] == orc.TOO_FEW_DAYS and few["lo"] is None and few["hi"] is None
    assert (few["n"], few["days"]) == (10, 9) and few["mean"] == pytest.approx(math.fsum(r for _, r in nine) / 10)
    ten = nine + [(T0 + 9 * DAY, -0.3)]
    got = orc.day_block_interval(ten)
    assert got["reason"] is None and got["days"] == 10 and got["n"] == 11
    assert isinstance(got["lo"], float) and isinstance(got["hi"], float) and got["lo"] <= got["mean"] <= got["hi"]
    assert type(got["n"]) is int and type(got["days"]) is int and type(got["mean"]) is float
    assert orc.day_block_interval(list(reversed(ten))) == got  # input order does not matter
    assert orc.day_block_interval([]) == {"mean": None, "lo": None, "hi": None, "n": 0, "days": 0, "reason": orc.NO_CLOSED}
    assert orc.day_block_interval(ten, min_days=11)["reason"] == orc.TOO_FEW_DAYS
    assert orc.day_block_interval(ten, resamples=50, seed=3) != got
    finite_everywhere([few, got])
    for bad in (math.nan, math.inf, -math.inf):
        with pytest.raises(ValueError):
            orc.day_block_interval(ten + [(T0, bad)])
    for resamples in (0, -1, 2.5, True):
        with pytest.raises(ValueError):
            orc.day_block_interval(ten, resamples=resamples)


# --- 7-10: runs known at decision time -----------------------------------------------------------------


def test_runs_follow_the_filters_test():
    rows = [
        run_row("a", BUY, SIG, SIG + 5),
        run_row("b", BUY, SIG + 3 * M15, SIG + 3 * M15 + 5),  # after a's expiry (SIG + 1800), within one more validity
        run_row("c", BUY, SIG + 4 * M15, SIG + 4 * M15 + 5),  # before b's expiry: continues too
        run_row("d", BUY, SIG + 12 * M15, SIG + 12 * M15 + 5),  # beyond c's expiry + validity: a new run
        run_row("e", SELL, SIG + 13 * M15, SIG + 13 * M15 + 5),  # the other side: a new run
        run_row("f", BUY, SIG + 14 * M15, SIG + 14 * M15 + 5),  # d is near, but e lies between: a new run
        run_row("g", BUY, SIG + 15 * M15, SIG + 15 * M15 + 5, rules=2),  # another rules version: its own runs
        run_row("h", BUY, SIG + 16 * M15, SIG + 16 * M15 + 5, rules=2),
    ]
    keys = orc.run_keys(rows)
    assert keys == {"a": "a", "b": "a", "c": "a", "d": "d", "e": "e", "f": "f", "g": "g", "h": "g"}
    edge = [run_row("a", BUY, SIG, SIG), run_row("x", BUY, SIG + 4 * M15, SIG + 4 * M15)]  # expires + validity exactly
    assert orc.run_keys(edge)["x"] == "a"
    late = [run_row("a", BUY, SIG, SIG), run_row("x", BUY, SIG + 4 * M15 + 1, SIG + 4 * M15 + 1)]
    assert orc.run_keys(late)["x"] == "x"


def test_runs_use_only_rows_known_when_each_row_was_decided():
    rows = [
        run_row("L1", BUY, SIG, SIG + 4),
        run_row("L2", BUY, SIG + 8 * M15, SIG + 8 * M15 + 4),  # 2 h later: a new run when it was decided
        # A replay row decided later, between them: in hindsight it would join L2 to L1's run.
        run_row("R", BUY, SIG + 4 * M15, SIG + 20 * M15),
    ]
    keys = orc.run_keys(rows)
    assert keys == {"L1": "L1", "L2": "L2", "R": "L1"}
    assert orc.run_keys(rows[:2]) == {"L1": "L1", "L2": "L2"}  # R never changes the keys already given
    # A replay batch shares one decided_at: ties resolve in (signal_time, id) order, whatever the input order.
    batch_at = SIG + 30 * M15
    batch = [run_row(rid, SELL, SIG + k * M15, batch_at) for rid, k in (("s3", 3), ("s1", 1), ("s2", 2), ("s2b", 2))]
    keys = orc.run_keys(batch)
    assert keys == {"s1": "s1", "s2": "s1", "s2b": "s1", "s3": "s1"}
    assert orc.run_keys(list(reversed(batch))) == keys
    # Without a decided_at a row counts as known at its signal time.
    old = [run_row("n1", BUY, SIG, None), run_row("n2", BUY, SIG + 2 * M15, None)]
    assert orc.run_keys(old) == {"n1": "n1", "n2": "n1"}
    with pytest.raises(ValueError):
        orc.run_keys(old + [run_row("n1", SELL, SIG + 5 * M15, None)])


def random_journal(rng: np.random.Generator, size: int) -> list[orc.RunRow]:
    rows, k = [], 0
    while len(rows) < size:
        k += int(rng.integers(1, 4))
        t = SIG + k * M15
        if rng.random() < 0.25:  # a replay batch decided later, sharing one decided_at
            at = t + float(rng.integers(1, 40)) * M15
            for j in range(int(rng.integers(2, 6))):
                side = BUY if rng.random() < 0.6 else SELL
                rows.append(run_row(f"b{len(rows)}", side, t - j * M15, at, valid=int(rng.integers(1, 4)),
                                    rules=int(rng.integers(1, 3))))  # fmt: skip
        else:
            side = BUY if rng.random() < 0.6 else SELL
            decided = None if rng.random() < 0.1 else t + float(rng.integers(1, 120))
            rows.append(run_row(f"l{len(rows)}", side, t, decided, valid=int(rng.integers(1, 4)), rules=int(rng.integers(1, 3))))
    return rows


def test_keys_on_any_prefix_closed_under_equal_decision_times_equal_the_full_keys():
    rng = np.random.default_rng(9)
    for _ in range(12):
        rows = random_journal(rng, 70)
        full = orc.run_keys(rows)
        assert set(full) == {r.id for r in rows}
        known = sorted({r.decided_at if r.decided_at is not None else float(r.signal_time) for r in rows})
        for cut in known:
            prefix = [r for r in rows if (r.decided_at if r.decided_at is not None else r.signal_time) <= cut]
            part = orc.run_keys(prefix)
            assert part == {r.id: full[r.id] for r in prefix}
        shuffled = [rows[i] for i in rng.permutation(len(rows))]
        assert orc.run_keys(shuffled) == full


def test_run_counts():
    keys = {"a": "a", "b": "a", "c": "c", "d": "a", "e": "e"}
    assert orc.run_counts(["a", "b", "c", "d"], keys) == {"runs": 2, "closed": 4, "largest": 3}
    assert orc.run_counts(["c"], keys) == {"runs": 1, "closed": 1, "largest": 1}
    assert orc.run_counts([], keys) == {"runs": 0, "closed": 0, "largest": None}
    with pytest.raises(ValueError):
        orc.run_counts(["zz"], keys)


# --- 11-13: one position at a time --------------------------------------------------------------------


def test_release_at_follows_the_exit():
    bars = no_bars()
    exit_minute = SIG + M15 + 3 * 60  # an M1 minute inside the second candle
    sig, res = item(sim.WIN, SIG, net_r=1.3, exit_reason="tp", exit_time=exit_minute)
    assert orc.release_at(sig, res, bars) == SIG + 2 * M15  # the close of the exit's M15 candle
    sig, res = item(sim.LOSS, SIG, net_r=-1.0, exit_reason="sl", exit_time=SIG + M15)
    assert orc.release_at(sig, res, bars) == SIG + 2 * M15
    sig, res = item(sim.BREAKEVEN, SIG, net_r=0.01, exit_reason="time", exit_time=SIG + 96 * M15)
    assert orc.release_at(sig, res, bars) == SIG + 96 * M15  # already a close
    sig, res = item(sim.NO_ENTRY, SIG)
    assert orc.release_at(sig, res, bars) == sig.expires_at
    sig, res = item(sim.WIN, SIG, net_r=1.3, exit_reason="tp", exit_time=None)
    assert orc.release_at(sig, res, bars) is None  # a closed row without its exit time: still held
    for state in (sim.OPEN, sim.PENDING_ENTRY):
        sig, res = item(state, SIG)
        assert orc.release_at(sig, res, bars) is None


def test_a_signal_exactly_at_the_release_is_taken_and_one_inside_the_trade_is_skipped():
    items = [
        item(sim.WIN, SIG, net_r=1.3, exit_reason="tp", exit_time=SIG + M15 + 180),  # free from SIG + 1800
        item(sim.LOSS, SIG + M15, net_r=-1.0, exit_reason="sl", exit_time=SIG + 2 * M15, side=SELL),  # skipped
        item(sim.NO_ENTRY, SIG + 2 * M15),  # exactly at the release: taken; free at its expiry SIG + 4 * M15
        item(sim.LOSS, SIG + 3 * M15, net_r=-1.0, exit_reason="sl", exit_time=SIG + 4 * M15),  # skipped
        item(sim.LOSS, SIG + 4 * M15, net_r=-1.0, exit_reason="sl", exit_time=SIG + 5 * M15),  # taken
    ]
    got = orc.one_at_a_time(list(reversed(items)), no_bars())  # the order given does not matter
    assert (got["taken"], got["skipped"], got["not_judged"], got["held_by"]) == (3, 2, 0, None)
    assert got["stats"] == sim.summarize([items[0][1], items[2][1], items[4][1]]).to_dict()
    assert got["mean_net_r"]["n"] == 2 and got["mean_net_r"]["mean"] == pytest.approx(0.15)
    assert got["mean_net_r"]["reason"] == orc.TOO_FEW_DAYS
    finite_everywhere(got)


@pytest.mark.parametrize("state", [sim.OPEN, sim.PENDING_ENTRY])
def test_an_open_or_pending_row_holds_the_slot_and_later_rows_are_not_judged(state):
    held = item(state, SIG + 2 * M15)
    items = [
        item(sim.WIN, SIG, net_r=1.3, exit_reason="tp", exit_time=SIG + M15),
        item(sim.LOSS, SIG + M15, net_r=-1.0, exit_reason="sl", exit_time=SIG + 2 * M15),  # before the release: skipped
        held,
        item(sim.LOSS, SIG + 3 * M15, net_r=-1.0, exit_reason="sl", exit_time=SIG + 4 * M15),
        item(sim.PENDING_ENTRY, SIG + 9 * M15),
    ]
    got = orc.one_at_a_time(items, no_bars())
    assert (got["taken"], got["skipped"], got["not_judged"]) == (2, 1, 2)
    assert got["taken"] + got["skipped"] + got["not_judged"] == len(items)
    assert got["held_by"] == {"id": held[0].signal_id, "state": state, "signal_time": SIG + 2 * M15}
    assert got["stats"]["total"] == 2 and got["stats"]["n_closed"] == 1
    corrupt = item(sim.WIN, SIG + 2 * M15, net_r=1.3, exit_reason="tp", exit_time=None)
    got = orc.one_at_a_time([items[0], corrupt, items[3]], no_bars())
    assert got["held_by"] == {"id": corrupt[0].signal_id, "state": sim.WIN, "signal_time": SIG + 2 * M15}
    assert (got["taken"], got["skipped"], got["not_judged"]) == (2, 0, 1)
    empty = orc.one_at_a_time([], no_bars())
    assert (empty["taken"], empty["skipped"], empty["not_judged"], empty["held_by"]) == (0, 0, 0, None)
    assert empty["mean_net_r"]["reason"] == orc.NO_CLOSED


def test_an_uncertain_row_is_released_by_uncertain_release_on_the_bars_and_held_without_them():
    sig = signal(SIG)
    # Filled at 100 in the first candle; the next candle is missing, so the outcome cannot be settled.
    res = result(sim.UNCERTAIN, t=SIG, sid=sig.signal_id, fill_price=100.0, fill_time=SIG, stop_loss=94.0,
                 take_profit=108.0, uncertain_reason=sim.MISSING_CANDLES, uncertain_time=SIG + M15,
                 expires_at=sig.expires_at)  # fmt: skip
    bars = pd.DataFrame([
        {"time": SIG, "open": 100.0, "high": 100.5, "low": 99.5, "close": 100.0},
        {"time": SIG + 2 * M15, "open": 100.0, "high": 100.5, "low": 99.5, "close": 100.0},
        {"time": SIG + 3 * M15, "open": 100.0, "high": 108.5, "low": 99.5, "close": 108.0},  # beyond TP: an exit is proven
    ])  # fmt: skip
    expected = sp.uncertain_release(sig, res, bars)
    assert expected == SIG + 4 * M15
    assert orc.release_at(sig, res, bars) == expected
    assert orc.release_at(sig, res, no_bars()) is None
    later = item(sim.LOSS, SIG + 4 * M15, net_r=-1.0, exit_reason="sl", exit_time=SIG + 5 * M15)
    inside = item(sim.LOSS, SIG + 3 * M15, net_r=-1.0, exit_reason="sl", exit_time=SIG + 4 * M15)
    got = orc.one_at_a_time([(sig, res), inside, later], bars)
    assert (got["taken"], got["skipped"], got["not_judged"], got["held_by"]) == (2, 1, 0, None)
    held = orc.one_at_a_time([(sig, res), inside, later], no_bars())
    assert (held["taken"], held["skipped"], held["not_judged"]) == (1, 0, 2)
    assert held["held_by"] == {"id": sig.signal_id, "state": sim.UNCERTAIN, "signal_time": SIG}


# --- blocks and the method ------------------------------------------------------------------------------


def test_the_blocks_carry_the_cards_own_counts_and_say_their_closed_rows():
    items = [
        item(sim.WIN, SIG + d * DAY, net_r=1.3, exit_reason="tp", exit_time=SIG + d * DAY + M15) for d in range(3)
    ] + [
        item(sim.LOSS, SIG + d * DAY + 2 * M15, net_r=-1.0, exit_reason="sl", exit_time=SIG + d * DAY + 3 * M15,
             side=SELL) for d in range(3)
    ] + [item(sim.OPEN, SIG + 5 * DAY)]  # fmt: skip
    keys = orc.run_keys(run_row(s.signal_id, s.side, s.signal_time, s.signal_time + 3.0) for s, _ in items)
    results = [r for _, r in items]
    side = orc.side_block(results, keys)
    assert set(side) == {"stats", "break_even", "mean_net_r", "runs"}
    assert side["stats"] == sim.summarize(results).to_dict()
    assert side["break_even"]["n_closed"] == side["mean_net_r"]["n"] == side["runs"]["closed"] == side["stats"]["n_closed"] == 6
    assert side["runs"]["runs"] == 6 and side["runs"]["largest"] == 1
    whole = orc.origin_block(items, keys, no_bars())
    assert set(whole) == {"stats", "break_even", "mean_net_r", "runs", "one_at_a_time"}
    assert {k: whole[k] for k in side} == side
    one = whole["one_at_a_time"]
    assert one["taken"] + one["skipped"] + one["not_judged"] == whole["stats"]["total"] == 7
    assert orc.side_block([], keys) == {
        "stats": sim.summarize([]).to_dict(), "break_even": orc.break_even([]),
        "mean_net_r": orc.day_block_interval([]), "runs": {"runs": 0, "closed": 0, "largest": None},
    }  # fmt: skip
    finite_everywhere([whole, orc.side_block([], keys)])
    # A closed-state row without a finite net R is left out here, so its block no longer matches the cards' count.
    broken = results + [result(sim.WIN, None, t=SIG + 6 * DAY, sid="broken")]
    keys = {**keys, "broken": "broken"}
    block = orc.side_block(broken, keys)
    assert block["stats"]["n_closed"] == 7 and block["break_even"]["n_closed"] == block["runs"]["closed"] == 6


def test_the_method_and_its_constants_are_s1s():
    assert orc.method() == {
        "interval": "utc_day_block_bootstrap", "confidence": 0.95, "resamples": 10_000, "seed": 20261210,
        "min_days": 10, "run_rule": "known_at_decision_v1", "one_at_a_time_rule": "journal_outcomes_v1",
        "break_even_rule": "net_r_v1",
    }  # fmt: skip
    assert orc.SEED == q.SEED and orc.RESAMPLES == q.RESAMPLES and orc.CONFIDENCE == q.CONFIDENCE
    assert orc.DAY_SECONDS == DAY and orc.MIN_DAYS == 10 and orc.EVEN_TOL == 1e-12
