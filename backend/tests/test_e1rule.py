"""core/e1rule.py: the E1 decision rule (docs/prereg/2026-12-21-e1-decision.md), pure.

Rows are plain dicts shaped like ``Journal._shadow_select``: C0's outcome in the plain columns, E1's as
``sh_<column>`` plus ``sh_tp_distance``, and ``entry_cut`` (the selective mode's entry deadline or None).
"""

from __future__ import annotations

import itertools
import math
from typing import Any

import numpy as np
import pytest

from backend.app import journal as jn
from backend.app.core import e1rule as er
from backend.app.core import quality as q
from backend.app.core import shadow as shd
from backend.app.core import simulate as sim
from backend.scripts import evaluate_s1 as s1

BAR = 900
DAY = 86_400
T0 = 1_800_000_000  # 2027-01-15 08:00 UTC, on a candle close
ATR = 8.0
FILL = 2000.0
SL_DISTANCE = er.SL_ATR * ATR  # 12.0
TP_DISTANCE = er.TP_ATR * ATR  # 24.0
E1_GROSS = {"tp": er.TP_ATR / er.SL_ATR, "sl": -1.0, "expired": 0.3}
C0_GROSS = {"tp": 4 / 3, "sl": -1.0, "expired": 0.2}
STATE = {"tp": sim.WIN, "sl": sim.LOSS, "expired": sim.WIN}
REASON = {"tp": sim.EXIT_TP, "sl": sim.EXIT_SL, "expired": sim.EXIT_TIME}


def _outcome(cls: str, t: int, side: str, gross: float | None, exit_after: int, table: dict[str, float]) -> dict[str, Any]:
    """One outcome's columns (``cls``: tp, sl, expired, no_entry, open, pending, null, ambiguous, retry)."""
    blank = dict.fromkeys(("state", "fill_price", "fill_time", "stop_loss", "exit_time", "exit_reason", "gross_r",
                           "net_r", "uncertain_reason"))  # fmt: skip
    if cls in ("tp", "sl", "expired"):
        g = gross if gross is not None else table[cls]
        stop = SL_DISTANCE
        exit_time = t + exit_after * BAR + (BAR if cls == "expired" else 0)
        return {**blank, "state": STATE[cls], "fill_price": FILL, "fill_time": t, "stop_loss": FILL - _sign(side) * stop,
                "exit_time": exit_time, "exit_reason": REASON[cls], "gross_r": g, "net_r": g - 0.3 / stop}  # fmt: skip
    if cls == "no_entry":
        return {**blank, "state": sim.NO_ENTRY}
    if cls == "open":
        return {**blank, "state": sim.OPEN, "fill_price": FILL, "fill_time": t, "stop_loss": FILL - _sign(side) * SL_DISTANCE}
    if cls == "pending":
        return {**blank, "state": sim.PENDING_ENTRY}
    if cls == "null":
        return blank
    if cls in ("ambiguous", "retry"):
        reason = sim.FINE_TIE if cls == "ambiguous" else sim.NO_FINE_DATA
        return {**blank, "state": sim.UNCERTAIN, "fill_price": FILL, "fill_time": t, "uncertain_reason": reason}
    raise ValueError(cls)


def _sign(side: str) -> int:
    return 1 if side == "BUY" else -1


def row(
    t: int,
    e1: str = "tp",
    c0: str = "tp",
    *,
    side: str = "BUY",
    lag: float = 5.0,
    e1_gross: float | None = None,
    c0_gross: float | None = None,
    e1_exit_after: int = 4,
    c0_exit_after: int = 3,
    rules_version: int = 1,
    sl_distance: float = SL_DISTANCE,
    tp_distance: float | None = TP_DISTANCE,
    entry_cut: float | None = None,
    decided_at: float | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "source": "binance", "source_symbol": "XAUUSDT", "timeframe": "M15", "id": jn.signal_id(rules_version, side, t),
        "rules_version": rules_version, "side": side, "signal_time": t, "origin": "live",
        "decided_at": t + lag if decided_at is None else decided_at, "atr": ATR, "sl_distance": sl_distance,
        "tp_distance": 2.0 * ATR, "entry_cut": entry_cut, "sh_tp_distance": tp_distance,
    }  # fmt: skip
    out.update(_outcome(c0, t, side, c0_gross, c0_exit_after, C0_GROSS))
    out.update({f"sh_{k}": v for k, v in _outcome(e1, t, side, e1_gross, e1_exit_after, E1_GROSS).items()})
    return out


def closed_rows(n: int, *, first: int = T0, per_day: int = 8) -> list[dict[str, Any]]:
    """``n`` rows, both trades closed, ``per_day`` rows per UTC day, alternating tp / sl."""
    out = []
    for i in range(n):
        t = first + (i // per_day) * DAY + (i % per_day) * 4 * BAR
        out.append(row(t, "tp" if i % 3 == 0 else "sl", "sl" if i % 4 == 0 else "tp", side="BUY" if i % 2 else "SELL"))
    return out


# --- agreement with core.quality and core.shadow ---------------------------------------------------------


def test_the_constants_are_the_preregistered_ones() -> None:
    assert (er.PREREG_NAME, er.VARIANT) == ("2026-12-21-e1-decision", "E1")
    assert (er.TP_ATR, er.SL_ATR, er.RULES_VERSION, er.ON_TIME_SECONDS) == (3.0, 1.5, 1, 60)
    assert (er.GATE, er.COST, er.STRESS_COST, er.RESAMPLES, er.SEED, er.CONFIDENCE) == (101, 0.30, 0.60, 10_000, 20261221, 0.95)
    assert er.EXCLUDED == ("other_rules", "sl_mismatch", "tp_mismatch", "entry_cut", "late_decided")
    assert er.CLOSED == q.CLOSED_CLASSES
    assert (er.BAR, er.DAY) == (900, 86_400)


def test_tolerance_retry_reasons_and_late_bound_agree_with_the_server() -> None:
    assert er.TOLERANCE == shd._SL_TOLERANCE
    assert er.RETRY_REASONS == jn.RETRY_REASONS
    assert er.ON_TIME_SECONDS == q.LATE_FILL_TOLERANCE
    assert shd.E1 == shd.ShadowVariant("E1", er.TP_ATR, er.SL_ATR)


def test_outcome_classes_agree_with_core_quality_for_every_state_and_reason() -> None:
    states = (None, *sim.STATES, "weird")
    reasons = (None, sim.EXIT_TP, sim.EXIT_SL, sim.EXIT_TIME, "other")
    for state, reason in itertools.product(states, reasons):
        try:
            expected: Any = q.outcome_class(state, reason)
        except ValueError:
            expected = ValueError
        if expected is ValueError:
            with pytest.raises(ValueError):
                er.outcome_class(state, reason)
        else:
            assert er.outcome_class(state, reason) == expected, (state, reason)


@pytest.mark.parametrize("cost", [0.30, 0.60])
def test_net_r_agrees_with_core_quality(cost: float) -> None:
    for gross, fill, stop in ((2.0, 2000.0, 1988.0), (-1.0, 2000.0, 2012.0), (0.3, 1999.5, 1987.25), (1.0, 2000.0, 2000.0)):
        server_row = {"state": sim.WIN, "exit_reason": sim.EXIT_TP, "gross_r": gross, "fill_price": fill, "stop_loss": stop}
        assert er.net_r(gross, fill, stop, cost) == q.net_r_at(server_row, cost)
    assert er.net_r(None, 2000.0, 1988.0, cost) is None and er.net_r(1.0, None, 1988.0, cost) is None


def test_net_of_a_trade_is_none_unless_closed_and_a_closed_trade_without_r_is_a_bad_row() -> None:
    r = row(T0, "tp", "no_entry")
    assert er.e1_net(r, 0.30) == pytest.approx(2.0 - 0.30 / SL_DISTANCE)
    assert er.c0_net(r, 0.30) is None
    for missing in ("sh_gross_r", "sh_fill_price", "sh_stop_loss"):
        broken = {**r, missing: None}
        with pytest.raises(er.BadRow) as caught:
            er.e1_net(broken, 0.30)
        assert caught.value.id == r["id"]
    with pytest.raises(er.BadRow):
        er.c0_net({**row(T0, "tp", "sl"), "gross_r": None}, 0.30)


def test_close_moment_equals_evaluate_s1s() -> None:
    for cls in ("tp", "sl", "expired", "no_entry", "open", "ambiguous"):
        for exit_after in (1, 4, 17):
            r = row(T0 + 3 * BAR, "tp", cls, c0_exit_after=exit_after)
            assert er.close_moment(er.c0_class(r), r.get("exit_time")) == s1.close_moment(r), (cls, exit_after)
    assert er.close_moment("tp", T0 + 905) == T0 + 2 * BAR
    assert er.close_moment("expired", T0 + 905) == T0 + 905


# --- the sample ----------------------------------------------------------------------------------------


def test_the_exclusions_apply_in_order_with_the_strict_60_second_bound() -> None:
    t = T0
    cases = [
        (row(t, lag=60.0), None),
        (row(t, lag=60.001), "late_decided"),
        (row(t, rules_version=2, lag=600.0, sl_distance=1.0), "other_rules"),
        (row(t, sl_distance=SL_DISTANCE * (1 + 3e-6), entry_cut=t + 100.0), "sl_mismatch"),
        (row(t, tp_distance=TP_DISTANCE * (1 + 3e-6), entry_cut=t + 100.0), "tp_mismatch"),
        (row(t, entry_cut=t + 100.0, lag=600.0), "entry_cut"),
        (row(t, tp_distance=None), None),  # E1 not worked out yet: no TP to test
        ({**row(t), "atr": 0.0}, "sl_mismatch"),
    ]
    for r, expected in cases:
        assert er.excluded_reason(r) == expected, r
    sample, counts = er.split([r for r, _ in cases])
    assert list(counts) == list(er.EXCLUDED)
    assert counts == {"other_rules": 1, "sl_mismatch": 2, "tp_mismatch": 1, "entry_cut": 1, "late_decided": 1}
    assert len(sample) == 2


def test_the_stop_and_tp_tolerances_are_relative() -> None:
    big = 1000.0  # an ATR this large makes 1e-6 relative much more than 1e-6 absolute
    r = {**row(T0), "atr": big, "sl_distance": er.SL_ATR * big + 0.5 * 1e-6 * er.SL_ATR * big,
         "sh_tp_distance": er.TP_ATR * big + 0.9 * 1e-6 * er.TP_ATR * big}  # fmt: skip
    assert er.excluded_reason(r) is None
    r["sh_tp_distance"] = er.TP_ATR * big * (1 + 1.1e-6)
    assert er.excluded_reason(r) == "tp_mismatch"
    small = 0.1  # below 1, the bound is 1e-6 absolute (max(1, expected)), as core.shadow
    r = {**row(T0), "atr": small, "sl_distance": er.SL_ATR * small + 0.9e-6, "sh_tp_distance": er.TP_ATR * small - 0.9e-6}
    assert er.excluded_reason(r) is None
    r["sl_distance"] = er.SL_ATR * small + 1.1e-6
    assert er.excluded_reason(r) == "sl_mismatch"


def test_order_key_and_closed_count() -> None:
    a = row(T0 + BAR, decided_at=T0 + 2 * BAR + 1)
    b = row(T0 + 2 * BAR, decided_at=T0 + 2 * BAR + 1)  # same decision moment: signal time decides
    c = row(T0, "no_entry", decided_at=T0 + 5)
    assert sorted([b, a, c], key=er.order_key) == [c, a, b]
    assert er.order_key(a) == (float(T0 + 2 * BAR + 1), T0 + BAR, a["id"])
    assert er.closed_count([a, b, c, row(T0 + 9 * BAR, "ambiguous"), row(T0 + 10 * BAR, "expired")]) == 3


# --- the evaluated rows ----------------------------------------------------------------------------------


def test_the_prefix_ends_at_the_101st_closed_e1_trade() -> None:
    base = closed_rows(100)
    last = max(r["decided_at"] for r in base)
    t = int(last // BAR) * BAR + BAR
    no_entry = row(t, "no_entry", "no_entry")
    ambiguous = row(t + BAR, "ambiguous", "tp")
    slow = row(t + 2 * BAR, "tp", "tp", e1_exit_after=80)  # the 101st closed E1 trade, closing a day later
    quick = row(t + 3 * BAR, "sl", "sl", e1_exit_after=1)  # decided later, closes before it: never enters
    rows = er.evaluated_rows([quick, slow, ambiguous, no_entry, *reversed(base)])
    assert len(rows) == 103
    assert rows[-1] is slow and quick not in rows
    assert no_entry in rows and ambiguous in rows
    assert er.closed_count(rows) == er.GATE


def test_before_the_gate_nothing_is_computed(monkeypatch: pytest.MonkeyPatch) -> None:
    def never(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("a statistic was computed before the gate")

    monkeypatch.setattr(er, "bootstrap", never)
    monkeypatch.setattr(er, "observations", never)
    rows = closed_rows(100) + [row(T0 + 40 * DAY, "open", "tp")]
    with pytest.raises(er.BeforeGate) as caught:
        er.evaluate(rows)
    assert caught.value.n == 100
    with pytest.raises(er.BeforeGate):
        er.evaluated_rows([])


def test_not_settled_names_open_pending_and_null_rows_of_either_trade(monkeypatch: pytest.MonkeyPatch) -> None:
    base = closed_rows(95)
    t = T0 + 30 * DAY
    unsettled = [
        row(t, "open", "tp"), row(t + BAR, "pending", "sl"), row(t + 2 * BAR, "null", "sl"),
        row(t + 3 * BAR, "tp", "open"), row(t + 4 * BAR, "sl", "pending"), row(t + 5 * BAR, "tp", "null"),
    ]  # fmt: skip
    tail = [row(t + (6 + i) * BAR, "tp", "tp") for i in range(5)]  # the 99th to 101st closed E1 trades, then two more
    monkeypatch.setattr(er, "bootstrap", lambda *_a, **_k: pytest.fail("computed while not settled"))
    with pytest.raises(er.NotSettled) as caught:
        er.evaluate(base + unsettled + tail)
    assert caught.value.ids == tuple(r["id"] for r in unsettled)
    er.check_rows([row(r["signal_time"]) for r in unsettled])  # no error once every trade is final


def test_a_closed_trade_without_r_or_exit_time_is_a_bad_row() -> None:
    for column in ("sh_gross_r", "sh_fill_price", "sh_stop_loss", "sh_exit_time", "gross_r", "exit_time"):
        rows = closed_rows(101)
        rows[7] = {**rows[7], column: None}
        with pytest.raises(er.BadRow) as caught:
            er.evaluate(rows)
        assert caught.value.id == rows[7]["id"], column
    rows = closed_rows(101)
    rows[3] = {**rows[3], "sh_exit_reason": None}  # a closed state without its exit reason
    with pytest.raises(er.BadRow):
        er.check_rows(rows)


def test_retry_pending_names_uncertain_rows_a_retry_can_settle() -> None:
    rows = [row(T0, "retry", "tp"), row(T0 + BAR, "ambiguous", "tp"), row(T0 + 2 * BAR, "tp", "retry"), row(T0 + 3 * BAR)]
    assert er.retry_pending(rows) == [(rows[0]["id"], T0), (rows[2]["id"], T0 + 2 * BAR)]


# --- the statistics ---------------------------------------------------------------------------------------


def _by_hand(obs: list[er.Obs], resamples: int, seed: int) -> dict[str, Any]:
    days = sorted({o.day for o in obs})
    pick = np.random.default_rng(seed).integers(0, len(days), size=(resamples, len(days)))
    e1s, diffs, c0s = [], [], []
    for draw in pick:
        chosen = [o for d in draw for o in obs if o.day == days[d]]
        e1s.append(sum(o.e1 for o in chosen) / len(chosen))
        pairs = [o for o in chosen if o.c0 is not None]
        if pairs:
            diffs.append(sum(o.e1 - o.c0 for o in pairs) / len(pairs))
            c0s.append(sum(o.c0 for o in pairs) / len(pairs))
    return {"e1": e1s, "diff": diffs, "c0_same": c0s}


def test_bootstrap_by_hand_on_three_days() -> None:
    obs = [
        er.Obs(10, 2.0, -1.0), er.Obs(10, -1.0, 4 / 3), er.Obs(10, -1.0, None),
        er.Obs(11, 2.0, 4 / 3), er.Obs(12, -1.0, -1.0), er.Obs(12, 0.4, None),
    ]  # fmt: skip
    found = er.bootstrap(obs, resamples=200, seed=er.SEED)
    hand = _by_hand(obs, 200, er.SEED)
    assert found["days"] == 3 and found["n"] == {"e1": 6, "pairs": 4}
    assert found["e1"]["mean"] == pytest.approx((2 - 1 - 1 + 2 - 1 + 0.4) / 6)
    assert found["diff"]["mean"] == pytest.approx((3 - 7 / 3 + 2 / 3 + 0) / 4)
    assert found["c0_same"]["mean"] == pytest.approx((-1 + 4 / 3 + 4 / 3 - 1) / 4)
    for name in ("e1", "diff", "c0_same"):
        lo, hi = np.percentile(hand[name], [2.5, 97.5])
        assert found[name]["lo"] == pytest.approx(lo) and found[name]["hi"] == pytest.approx(hi), name


def test_a_resample_without_pairs_leaves_out_only_the_difference_and_c0() -> None:
    obs = [er.Obs(1, 2.0, 1.0), er.Obs(2, -1.0, None), er.Obs(2, 0.5, None)]
    found = er.bootstrap(obs, resamples=300, seed=er.SEED)
    hand = _by_hand(obs, 300, er.SEED)
    assert len(hand["e1"]) == 300 and 0 < len(hand["diff"]) < 300  # some resamples drew day 2 only
    assert found["e1"]["lo"] == pytest.approx(np.percentile(hand["e1"], 2.5))
    assert found["diff"]["lo"] == pytest.approx(np.percentile(hand["diff"], 2.5))
    assert found["c0_same"]["hi"] == pytest.approx(np.percentile(hand["c0_same"], 97.5))
    none = er.bootstrap([er.Obs(1, 2.0, None)], resamples=50, seed=1)
    assert none["n"] == {"e1": 1, "pairs": 0} and none["diff"] == {"mean": None, "lo": None, "hi": None}
    empty = er.bootstrap([], resamples=50, seed=1)
    assert empty["days"] == 0 and empty["e1"] == {"mean": None, "lo": None, "hi": None}


def test_observations_are_e1_rows_with_their_c0_pair_and_utc_day() -> None:
    rows = [row(T0, "tp", "tp"), row(T0 + BAR, "sl", "no_entry"), row(T0 + DAY, "no_entry", "tp"), row(T0 + DAY + BAR, "ambiguous", "sl")]
    obs = er.observations(rows, 0.30)
    assert [(o.day, o.c0 is None) for o in obs] == [(T0 // DAY, False), (T0 // DAY, True)]
    assert obs[0].e1 == pytest.approx(2.0 - 0.30 / SL_DISTANCE) and obs[0].c0 == pytest.approx(4 / 3 - 0.30 / SL_DISTANCE)


def test_the_cost_cancels_in_a_pair() -> None:
    result = er.evaluate(closed_rows(101) + [row(T0 + 40 * DAY, "tp", "tp")])
    assert result["diff"]["mean"] == pytest.approx(result["stress_0.60"]["diff"]["mean"])
    assert result["diff"]["lo"] == pytest.approx(result["stress_0.60"]["diff"]["lo"])
    assert result["diff"]["hi"] == pytest.approx(result["stress_0.60"]["diff"]["hi"])
    assert result["e1"]["mean"] - result["stress_0.60"]["e1"]["mean"] == pytest.approx(0.30 / SL_DISTANCE)


@pytest.mark.parametrize(
    ("e1_lo", "diff_lo", "passed"),
    [(0.01, 0.01, True), (0.0, 0.5, False), (0.5, 0.0, False), (-0.1, 0.2, False), (0.2, -0.1, False),
     (None, 0.2, False), (0.2, None, False), (None, None, False), (math.nan, 0.2, False)],
)  # fmt: skip
def test_the_pass_truth_table(e1_lo: float | None, diff_lo: float | None, passed: bool) -> None:
    assert er.passes(e1_lo, diff_lo) is passed


def _flat(e1_gross: float, c0_gross: float, n: int = 101) -> list[dict[str, Any]]:
    """``n`` rows whose E1 and C0 trades both end at the time limit with the same gross R each (no spread)."""
    return [
        row(T0 + (i // 8) * DAY + (i % 8) * 4 * BAR, "expired", "expired", e1_gross=e1_gross, c0_gross=c0_gross)
        for i in range(n)
    ]


def test_evaluate_passes_on_the_030_bounds_and_never_on_the_stress() -> None:
    """Cost per trade: $0.30 / $12 = 0.025 R, $0.60 = 0.05 R. E1 nets +0.015 R at $0.30 and -0.010 R at $0.60;
    E1 - C0 is +0.54 R at both. The rule reads the $0.30 bounds only, so this passes; on the $0.60 bounds it
    would not."""
    result = er.evaluate(_flat(0.04, -0.5))
    assert result["e1"]["lo"] == pytest.approx(0.015) and result["diff"]["lo"] == pytest.approx(0.54)
    stress = result["stress_0.60"]
    assert stress["e1"]["lo"] == pytest.approx(-0.010) and not er.passes(stress["e1"]["lo"], stress["diff"]["lo"])
    assert result["passed"] is True


def test_evaluate_needs_the_difference_too() -> None:
    """E1's lower bound above 0 (+0.475 R) is not enough when E1 - C0's is not (-0.1 R)."""
    result = er.evaluate(_flat(0.5, 0.6))
    assert result["e1"]["lo"] == pytest.approx(0.475) and result["diff"]["lo"] == pytest.approx(-0.1)
    assert result["passed"] is False
    result = er.evaluate(_flat(-0.2, -0.9))  # and the difference alone is not enough either
    assert result["e1"]["lo"] < 0 < result["diff"]["lo"] and result["passed"] is False


def test_evaluate_returns_the_documented_shape() -> None:
    rows = closed_rows(101) + [row(T0 + 40 * DAY, "tp", "tp")]
    result = er.evaluate(rows, computed_at=1.9e9, prereg_sha256="ab" * 32)
    assert set(result) == {
        "name", "variant", "cost", "last_decided", "days", "n_closed", "e1", "c0_same", "diff", "stress_0.60", "passed",
        "rule", "resamples", "seed", "computed_at", "prereg_sha256", "retry_pending",
    }  # fmt: skip
    assert result["n_closed"] == {"e1": 101, "pairs": 101}
    assert result["last_decided"] == rows[100]["decided_at"]
    assert result["days"] == len({r["signal_time"] // DAY for r in rows[:101]})
    assert (result["cost"], result["resamples"], result["seed"]) == (0.30, 10_000, 20261221)
    assert result["rule"] == er.rule_text() and "seed 20261221" in result["rule"] and "101st" in result["rule"]
    assert result["passed"] is er.passes(result["e1"]["lo"], result["diff"]["lo"])
    assert set(result["stress_0.60"]) == {"e1", "c0_same", "diff"}
    assert result["computed_at"] == 1.9e9 and result["prereg_sha256"] == "ab" * 32 and result["retry_pending"] == []
    again = er.evaluate(list(reversed(rows)), computed_at=1.9e9, prereg_sha256="ab" * 32)
    assert again == result  # order of the input does not matter; the draw is seeded


def test_retry_pending_rows_count_as_ambiguous_and_are_named() -> None:
    rows = closed_rows(101)
    pending = row(rows[50]["signal_time"] + BAR, "retry", "tp", decided_at=rows[50]["decided_at"] + 1)
    result = er.evaluate([*rows, pending])
    assert result["retry_pending"] == [[pending["id"], pending["signal_time"]]]
    assert result["n_closed"]["e1"] == 101
