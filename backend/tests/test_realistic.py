"""The extra outcome measures (core/realistic.py): order from +120 s, broker-hours settlement, and both.

They are measured beside the stored outcome and never replace it. Times are real UTC seconds, so the broker
calendar (core.sessions.calendar_closed) decides which M15 candles are closed.
"""

from __future__ import annotations

import random
from collections import Counter
from dataclasses import replace
from typing import Any

import pandas as pd
import pytest

from backend.app.core import realistic as rz
from backend.app.core import sessions
from backend.app.core import simulate as sim
from backend.app.core.signal import BUY, SELL

M15 = sim.BAR_SECONDS
M1 = sim.FINE_SECONDS
COSTS = sim.Costs(spread=0.30)
OPEN_ST = 1_797_343_200  # Tue 2026-12-15 14:00 UTC (09:00 New York): the market is open
COLUMNS = ["time", "open", "high", "low", "close", "closed"]


def never_closed(t: float) -> bool:
    return False


def bar(t: int, o: float, h: float, low: float, c: float) -> dict[str, Any]:
    return {"time": int(t), "open": o, "high": h, "low": low, "close": c, "closed": True}


def frame(rows: list[dict[str, Any]]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=COLUMNS)


def quiet(t: int, price: float = 100.0) -> dict[str, Any]:
    """Around 100: touches neither 94 (SL) nor 108 (TP) of a BUY filled at 100."""
    return bar(t, price, price + 0.5, price - 0.5, price)


def away(t: int) -> dict[str, Any]:
    """Clear of the zone 99..101."""
    return bar(t, 103.0, 103.5, 102.5, 103.0)


def signal(side: str = BUY, st: int = OPEN_ST, valid: int = 2, **changes: Any) -> sim.SimSignal:
    base = sim.SimSignal(
        side=side, signal_time=st, entry=100.0, zone_low=99.0, zone_high=101.0,
        sl_distance=6.0, tp_distance=8.0, expires_at=st + valid * M15, signal_id=f"r1-{side}-{st}",
    )
    return replace(base, **changes)


def m1_rows(start: int, rows: list[tuple[float, float, float, float]], count: int = 15) -> list[dict[str, Any]]:
    """M1 candles from ``start``: the rows given, then flat candles at the last close."""
    last = rows[-1][3]
    padded = list(rows) + [(last, last, last, last)] * (count - len(rows))
    return [bar(start + i * M1, *ohlc) for i, ohlc in enumerate(padded[:count])]


def m15_of(minutes: list[dict[str, Any]]) -> dict[str, Any]:
    """The M15 candle the 15 M1 candles add up to."""
    return bar(minutes[0]["time"], minutes[0]["open"], max(m["high"] for m in minutes),
               min(m["low"] for m in minutes), minutes[-1]["close"])


class Lookup:
    """An M1 lookup by window start that records its calls."""

    def __init__(self, windows: dict[int, list[dict[str, Any]]]):
        self.windows = windows
        self.calls: list[int] = []

    def __call__(self, start: int, end: int) -> pd.DataFrame | None:
        self.calls.append(start)
        rows = self.windows.get(start)
        return None if rows is None else frame(rows)


# --- 1. no closed hours: the hours simulation is simulate itself ----------------------------------


def _random_case(rng: random.Random) -> dict[str, Any]:
    st = OPEN_ST
    side = rng.choice((BUY, SELL))
    count = rng.choice((3, 6, 12, 40, 104))
    step = rng.choice((0.03, 0.08, 0.2, 0.5))
    price = 100.0
    minutes: list[dict[str, Any]] = []
    for i in range(count * 15):
        o = price
        c = round(o + rng.gauss(0, step), 2)
        h = round(max(o, c) + abs(rng.gauss(0, step / 2)), 2)
        low = round(min(o, c) - abs(rng.gauss(0, step / 2)), 2)
        minutes.append(bar(st + i * M1, o, h, low, c))
        price = c
    fine_mode = rng.choice(("all", "all", "none", "empty", "mismatch", "incomplete", "tie"))
    if fine_mode == "tie":  # one M1 candle that spans every level: a tie on M1, ambiguous on M15
        wide = minutes[rng.randrange(len(minutes))]
        wide["high"], wide["low"] = wide["high"] + 15.0, wide["low"] - 15.0
    windows = {st + k * M15: [dict(m) for m in minutes[k * 15:(k + 1) * 15]] for k in range(count)}
    candles = [m15_of(rows) for rows in windows.values()]
    for start, rows in windows.items():
        if fine_mode == "mismatch" and rng.random() < 0.5:
            rows[-1]["close"] += 0.37
        elif fine_mode == "incomplete" and rng.random() < 0.5:
            del rows[7]
    if rng.random() < 0.15:
        del candles[rng.randrange(len(candles))]  # one hole
    center = 100.0 + rng.uniform(-3.0, 3.0) * step
    half = rng.choice((0.0, 0.1, 0.4))
    valid = rng.choice((1, 2, 2, 3))
    draw = rng.random()
    entry_until: float | None = None
    if draw < 0.2:
        entry_until = st + rng.randint(1, valid * M15 + 600)
    elif draw < 0.4:
        entry_until = st + rng.uniform(0.0, valid * M15 + 600.0)  # a float deadline
    sig = sim.SimSignal(
        side=side, signal_time=st, entry=round(center, 2), zone_low=round(center - half, 2),
        zone_high=round(center + half, 2), sl_distance=round(rng.uniform(0.4, 3.0), 2),
        tp_distance=round(rng.uniform(0.2, 4.0), 2), expires_at=st + valid * M15, signal_id="case",
        entry_until=entry_until,
    )
    entry_from = rng.choice((
        None, None, st - 30, st + rng.uniform(0.0, 900.0), st + rng.randint(0, 899),
        st + rng.uniform(900.0, 1800.0), sig.expires_at + rng.randint(0, 300),
    ))
    if fine_mode == "none":
        fine = None
    elif fine_mode == "empty":
        fine = Lookup({})
    else:
        fine = Lookup(windows)
    now = None if rng.random() < 0.5 else st + rng.randint(0, (count + 1) * M15)
    costs = rng.choice((COSTS, sim.Costs(), sim.Costs(spread=0.13, slippage=0.05, commission=0.02)))
    return {"signal": sig, "candles": frame(candles), "fine": fine, "now": now, "entry_from": entry_from, "costs": costs}


def test_without_closed_hours_the_broker_hours_simulation_equals_simulate() -> None:
    rng = random.Random(20261221)
    seen: Counter[tuple[Any, ...]] = Counter()
    for index in range(400):
        case = _random_case(rng)
        plain = sim.simulate(case["signal"], case["candles"], case["costs"], fine=case["fine"], now=case["now"],
                             entry_from=case["entry_from"])
        hours = rz.simulate_broker_hours(case["signal"], case["candles"], case["costs"], closed=never_closed,
                                         fine=case["fine"], now=case["now"], entry_from=case["entry_from"])
        assert hours.result == plain, (index, case)
        assert hours.closed_candles_held == 0
        seen[(plain.state, plain.exit_reason, plain.uncertain_reason, plain.resolved_by)] += 1
    states = {key[0] for key in seen}
    reasons = {key[1] for key in seen} | {key[2] for key in seen}
    assert states == set(sim.STATES), seen
    assert {sim.EXIT_TP, sim.EXIT_SL, sim.EXIT_TIME} <= reasons, seen
    assert {sim.NO_FINE_DATA, sim.FINE_INCOMPLETE, sim.FINE_MISMATCH, sim.FINE_TIE, sim.MISSING_CANDLES} <= reasons, seen
    assert any(key[3] == sim.BY_M1 for key in seen), seen


# --- 2-3. the reaction start ---------------------------------------------------------------------


def test_reaction_entry_from_anchors_and_rounds_up() -> None:
    st = OPEN_ST
    assert rz.reaction_entry_from("live", st, st + 4.9) == st + 125
    assert rz.reaction_entry_from("replay", st, st + 4.9) == st + 120  # a replay row is assumed announced at the close
    assert rz.reaction_entry_from("late", st, st + 3000.0) == st + 3120
    for decided in (st - 50.0, 0.0, None, float("nan"), float("inf"), -5.0):
        assert rz.reaction_entry_from("live", st, decided) == st + 120, decided
    assert rz.reaction_anchor("live", st, st + 4.9) == pytest.approx(st + 4.9)
    assert rz.reaction_anchor("replay", st, st + 4.9) == st
    assert rz.reaction_anchor("live", st, st - 50.0) == st
    assert rz.reaction_entry_from("live", st, st + 4.9, seconds=0) == st + 5
    assert rz.reaction_entry_from("live", st, st + 4.9, seconds=60) == st + 65
    for seconds in (-1, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            rz.reaction_entry_from("live", st, st + 4.9, seconds=seconds)
    assert isinstance(rz.reaction_entry_from("live", st, st + 4.9), int)
    assert rz.REACTION_SECONDS == 120 and rz.MEASURE_VERSION == 1
    assert rz.MEASURES == ("react120", "hours", "react120_hours")


def _touch_minutes(st: int, touching: tuple[int, ...]) -> list[dict[str, Any]]:
    """15 M1 candles above the zone 99..101; the minutes in ``touching`` dip to 100.5 (into the zone)."""
    rows = []
    for i in range(15):
        low = 100.5 if i in touching else 102.5
        rows.append((103.0, 103.5, low, 103.0))
    return m1_rows(st, rows)


def _react(origin: str, decided: float | None, candles: pd.DataFrame, fine: Any, st: int = OPEN_ST,
           now: int | None = None) -> rz.MeasureOutcome:
    return rz.measure_outcome(rz.REACT, signal(st=st), candles, COSTS, origin=origin, decided_at=decided,
                              late_entry_from=None, closed=never_closed, fine=fine, now=now)


def test_reaction_skips_the_minutes_before_the_order_and_never_guesses_without_m1() -> None:
    st = OPEN_ST
    early = _touch_minutes(st, (0, 1, 2))
    candles = frame([m15_of(early), away(st + M15), away(st + 2 * M15)])
    plain = sim.simulate(signal(), candles, COSTS)
    assert plain.fill_time == st and plain.fill_price == 101.0  # the stored rule fills from the close

    live = _react("live", st + 4.9, candles, Lookup({st: early}))
    assert live.measure == rz.REACT and live.entry_from == st + 125 and live.closed_candles_held is None
    assert live.result.state == sim.NO_ENTRY and live.result.resolved_by == sim.BY_M1  # minutes 0-2 skipped

    replay = _react("replay", None, candles, Lookup({st: early}))
    assert replay.entry_from == st + 120
    assert replay.result.state == sim.OPEN and replay.result.fill_time == st + 120  # minute 2 counts
    assert replay.result.fill_price == 101.0

    third = _touch_minutes(st, (0, 1, 2, 3))
    candles3 = frame([m15_of(third), away(st + M15), away(st + 2 * M15)])
    live3 = _react("live", st + 4.9, candles3, Lookup({st: third}))
    assert live3.result.state == sim.OPEN and live3.result.fill_time == st + 180  # minute 3 fills

    for fine in (None, Lookup({})):
        blind = _react("live", st + 4.9, candles, fine)
        assert blind.result.state == sim.UNCERTAIN and blind.result.uncertain_reason == sim.NO_FINE_DATA
        assert blind.result.fill_price is None
        order_start = blind.entry_from - (blind.entry_from - st) % M15
        assert blind.result.uncertain_time == order_start == st

    late = _react("late", st + 1000.0, frame([away(st), m15_of(_touch_minutes(st + M15, (5,)))]), None)
    assert late.entry_from == st + 1120
    assert late.result.state == sim.UNCERTAIN and late.result.uncertain_reason == sim.NO_FINE_DATA
    assert late.result.uncertain_time == late.entry_from - (late.entry_from - st) % M15 == st + M15

    gone = _react("late", st + 1700.0, candles, None)  # the order starts after the window
    assert gone.entry_from == st + 1820 and gone.result.state == sim.NO_ENTRY


def test_measure_outcome_dispatches_each_measure_and_refuses_another_name() -> None:
    st = 1_797_023_700
    candles, _ = _weekend_candles(st)
    sig = signal(st=st)
    kwargs: dict[str, Any] = dict(origin="replay", decided_at=None, late_entry_from=None,
                                  closed=sessions.calendar_closed, fine=None, now=None)
    react = rz.measure_outcome(rz.REACT, sig, candles, COSTS, **kwargs)
    assert react.result == sim.simulate(sig, candles, COSTS, entry_from=st + 120)
    assert react.closed_candles_held is None and react.entry_from == st + 120
    hours = rz.measure_outcome(rz.HOURS, sig, candles, COSTS, **kwargs)
    expected = rz.simulate_broker_hours(sig, candles, COSTS, closed=sessions.calendar_closed)
    assert hours.result == expected.result and hours.closed_candles_held == expected.closed_candles_held == 196
    assert hours.entry_from is None
    late = rz.measure_outcome(rz.HOURS, sig, candles, COSTS, **{**kwargs, "late_entry_from": st + 75})
    assert late.entry_from == st + 75
    assert late.result == rz.simulate_broker_hours(sig, candles, COSTS, closed=sessions.calendar_closed,
                                                   entry_from=st + 75).result
    both = rz.measure_outcome(rz.BOTH, sig, candles, COSTS, **kwargs)
    assert both.entry_from == st + 120
    assert both.result == rz.simulate_broker_hours(sig, candles, COSTS, closed=sessions.calendar_closed,
                                                   entry_from=st + 120).result
    for name in ("react60", "", "HOURS"):
        with pytest.raises(ValueError):
            rz.measure_outcome(name, sig, candles, COSTS, **kwargs)


# --- 4-9. broker hours ---------------------------------------------------------------------------

BREAK = 1_797_372_000  # Tue 2026-12-15 22:00 UTC: the daily break, to 23:00 UTC (1797375600)


def _hours(sig: sim.SimSignal, candles: pd.DataFrame, **kwargs: Any) -> rz.HoursResult:
    return rz.simulate_broker_hours(sig, candles, COSTS, closed=sessions.calendar_closed, **kwargs)


def test_no_fill_in_closed_candles_and_the_validity_is_not_extended() -> None:
    assert not sessions.calendar_closed(BREAK - M15) and sessions.calendar_closed(BREAK)
    assert sessions.calendar_closed(BREAK + 3 * M15) and not sessions.calendar_closed(BREAK + 4 * M15)
    st = BREAK - M15  # window: 21:45 (open) and 22:00 (closed)
    touch = bar(BREAK, 100.0, 100.5, 99.5, 100.0)
    candles = frame([away(st), touch, *(quiet(BREAK + k * M15) for k in range(1, 6))])
    assert sim.simulate(signal(st=st), candles, COSTS).fill_time == BREAK  # the stored rule fills in the break
    found = _hours(signal(st=st), candles)
    assert found.result.state == sim.NO_ENTRY and found.result.fill_price is None  # 23:00 is after the window
    assert found.closed_candles_held == 0

    # The rest of the window is closed: no entry is final before the closed candle has even closed.
    early = frame([away(st)])
    assert sim.simulate(signal(st=st), early, COSTS, now=BREAK + 300).state == sim.PENDING_ENTRY
    assert _hours(signal(st=st), early, now=BREAK + 300).result.state == sim.NO_ENTRY
    assert _hours(signal(st=BREAK), frame([]), now=BREAK + 60).result.state == sim.NO_ENTRY

    # A float deadline inside the break.
    cut = signal(st=st, entry_until=BREAK + 450.5)
    assert _hours(cut, candles).result.state == sim.NO_ENTRY
    assert _hours(cut, early, now=BREAK + 100).result.state == sim.NO_ENTRY
    assert _hours(cut, frame([]), now=st + 10).result.state == sim.PENDING_ENTRY  # 21:45 is still to come
    assert _hours(cut, frame([]), now=BREAK + 451).result.uncertain_reason == sim.MISSING_CANDLES

    # A window that starts in the break: the closed candle cannot fill, the open one after it can.
    late_st = BREAK + 3 * M15  # 22:45 (closed), 23:00 (open)
    reopen = BREAK + 4 * M15
    both = frame([bar(late_st, 100.0, 100.5, 99.5, 100.0), bar(reopen, 102.0, 102.5, 100.5, 102.0)])
    filled = _hours(signal(st=late_st), both)
    assert filled.result.state == sim.OPEN and filled.result.fill_time == reopen and filled.result.fill_price == 101.0
    # A missing closed candle changes nothing; a missing open one is uncertain once the window is over.
    assert _hours(signal(st=late_st), both.iloc[1:]).result == filled.result
    gap = _hours(signal(st=late_st), both.iloc[:1], now=reopen + M15)
    assert gap.result.state == sim.UNCERTAIN and gap.result.uncertain_reason == sim.MISSING_CANDLES
    assert gap.result.uncertain_time == reopen
    assert _hours(signal(st=late_st), both.iloc[:1], now=reopen + 60).result.state == sim.PENDING_ENTRY


WEEKEND_FROM = 1_797_026_400  # Fri 2026-12-11 22:00 UTC (17:00 New York): closed
REOPEN = 1_797_202_800  # Sun 2026-12-13 23:00 UTC (18:00 New York): 196 closed candles later
SATURDAY_TP = 1_797_076_800  # Sat 2026-12-12 12:00 UTC
SATURDAY_SL = 1_797_098_400  # Sat 2026-12-12 18:00 UTC


def _weekend_candles(st: int, reopen: dict[str, Any] | None = None, after: int = 4) -> tuple[pd.DataFrame, list[dict[str, Any]]]:
    """A BUY filled at 100 in its first candle (SL 94, TP 108), held into the weekend; Saturday candles touch
    TP and then SL; the reopen candle as given (quiet by default), then quiet candles."""
    rows = [quiet(t) for t in range(st, WEEKEND_FROM, M15)]
    for t in range(WEEKEND_FROM, REOPEN, M15):
        if t == SATURDAY_TP:
            rows.append(bar(t, 100.0, 109.0, 99.5, 100.0))
        elif t == SATURDAY_SL:
            rows.append(bar(t, 100.0, 100.5, 93.0, 100.0))
        else:
            rows.append(quiet(t))
    rows.append(reopen or quiet(REOPEN))
    rows += [quiet(REOPEN + k * M15) for k in range(1, after + 1)]
    return frame(rows), rows


def test_no_exit_in_closed_candles_and_a_gap_at_the_reopen_exits_at_the_open() -> None:
    st = 1_797_023_700  # Fri 2026-12-11 21:15 UTC
    assert not sessions.calendar_closed(WEEKEND_FROM - M15) and not sessions.calendar_closed(REOPEN)
    assert all(sessions.calendar_closed(t) for t in range(WEEKEND_FROM, REOPEN, M15))
    candles, _ = _weekend_candles(st, bar(REOPEN, 110.0, 111.0, 109.5, 110.5))
    stored = sim.simulate(signal(st=st), candles, COSTS)
    assert stored.exit_reason == sim.EXIT_TP and stored.exit_time == SATURDAY_TP and stored.exit_price == 108.0
    found = _hours(signal(st=st), candles)
    r = found.result
    assert (r.state, r.exit_reason, r.exit_price, r.exit_time) == (sim.WIN, sim.EXIT_TP, 110.0, REOPEN)
    assert r.fill_price == 100.0 and r.fill_time == st and r.resolved_by == sim.BY_M15
    assert r.net_r == pytest.approx((10.0 - 0.30) / 6.0) and r.net_r > (8.0 - 0.30) / 6.0  # better than the TP
    assert found.closed_candles_held == 196

    candles, _ = _weekend_candles(st, bar(REOPEN, 92.0, 92.5, 91.0, 92.0))
    r = _hours(signal(st=st), candles).result
    assert (r.state, r.exit_reason, r.exit_price, r.exit_time) == (sim.LOSS, sim.EXIT_SL, 92.0, REOPEN)
    assert r.net_r == pytest.approx((-8.0 - 0.30) / 6.0) and r.net_r < -1.0

    # SELL mirror: the reopen opens above the stop.
    sell = signal(SELL, st=st)
    candles, _ = _weekend_candles(st, bar(REOPEN, 107.0, 107.5, 106.5, 107.0))
    r = _hours(sell, candles).result
    assert (r.state, r.exit_reason, r.exit_price) == (sim.LOSS, sim.EXIT_SL, 107.0) and r.net_r < -1.0


def test_closed_candles_do_not_count_toward_the_time_exit() -> None:
    entry = 1_796_990_400  # Fri 2026-12-11 12:00 UTC
    candles = frame([quiet(t) for t in range(entry, 1_797_253_200 + 3 * M15, M15)])
    stored = sim.simulate(signal(st=entry), candles, COSTS)
    assert (stored.exit_reason, stored.exit_time) == (sim.EXIT_TIME, 1_797_076_800)
    found = _hours(signal(st=entry), candles)
    assert found.result.exit_reason == sim.EXIT_TIME and found.result.exit_time == 1_797_253_200
    assert found.result.exit_price == 100.0 and found.result.net_r == pytest.approx(-0.30 / 6.0)  # 0 R gross
    assert found.closed_candles_held == 196
    # One open candle fewer: still open, never a time exit early.
    short = candles[candles["time"] < 1_797_253_200 - M15]
    still = _hours(signal(st=entry), short)
    assert still.result.state == sim.OPEN and still.closed_candles_held == 196


@pytest.mark.parametrize(
    ("name", "start", "end"),
    [
        ("christmas 2026", 1_798_137_900, 1_798_412_400),
        ("new year 2027", 1_798_754_400, 1_799_017_200),
        ("good friday 2027", 1_806_008_400, 1_806_271_200),
        ("mlk day 2027, 19:30-23:00 UTC", 1_800_300_600, 1_800_313_200),
        ("a summer friday close at 21:00 UTC", 1_812_142_800, 1_812_319_200),
    ],
)
def test_holidays_of_the_calendar_hold_the_trade(name: str, start: int, end: int) -> None:
    assert not sessions.calendar_closed(start - M15), name
    assert all(sessions.calendar_closed(t) for t in range(start, end, M15)), name
    assert not sessions.calendar_closed(end), name
    st = start - M15
    rows = [quiet(st)]
    for k, t in enumerate(range(start, end, M15)):
        rows.append(bar(t, 100.0, 109.0, 99.5, 100.0) if k % 2 else bar(t, 100.0, 100.5, 93.0, 100.0))
    rows += [bar(end, 100.0, 108.5, 99.5, 108.2), quiet(end + M15, 108.2)]
    candles = frame(rows)
    stored = sim.simulate(signal(st=st), candles, COSTS)
    assert stored.exit_time == start and stored.exit_reason == sim.EXIT_SL  # the stored rule exits in the closure
    found = _hours(signal(st=st), candles)
    r = found.result
    assert (r.state, r.exit_reason, r.exit_price, r.exit_time) == (sim.WIN, sim.EXIT_TP, 108.0, end), name
    assert found.closed_candles_held == (end - start) // M15


def test_missing_candles_in_closed_hours_change_nothing_and_in_open_hours_make_it_uncertain() -> None:
    st = 1_797_023_700
    candles, _ = _weekend_candles(st, bar(REOPEN, 110.0, 111.0, 109.5, 110.5))
    full = _hours(signal(st=st), candles)
    weekend = (candles["time"] >= WEEKEND_FROM) & (candles["time"] < REOPEN)
    for dropped in (candles[~weekend], candles[candles["time"] != SATURDAY_TP], candles.drop(candles.index[5:150])):
        assert _hours(signal(st=st), dropped).result == full.result
        assert _hours(signal(st=st), dropped).closed_candles_held == 196  # a missing closed candle still waited

    open_gap = candles[candles["time"] != st + 2 * M15]  # Fri 21:45 UTC, open
    r = _hours(signal(st=st), open_gap).result
    assert (r.state, r.uncertain_reason, r.uncertain_time) == (sim.UNCERTAIN, sim.MISSING_CANDLES, st + 2 * M15)
    assert r.fill_price == 100.0 and r.fill_time == st  # the fill is kept

    quiet_reopen, _ = _weekend_candles(st, after=6)
    after_gap = quiet_reopen[quiet_reopen["time"] != REOPEN + 2 * M15]  # Sun 23:30 UTC, open
    r = _hours(signal(st=st), after_gap).result
    assert (r.state, r.uncertain_reason, r.uncertain_time) == (sim.UNCERTAIN, sim.MISSING_CANDLES, REOPEN + 2 * M15)

    # The data stops inside the closure: still open, nothing guessed.
    cut = candles[candles["time"] < SATURDAY_TP]
    r = _hours(signal(st=st), cut).result
    assert r.state == sim.OPEN and r.exit_price is None


def test_the_reopen_candle_with_both_levels_is_settled_on_m1_or_uncertain_never_sl_first() -> None:
    st = 1_797_023_700

    def run(minutes: list[dict[str, Any]] | None) -> sim.SimResult:
        reopen = m15_of(minutes) if minutes else bar(REOPEN, 100.0, 109.0, 93.0, 100.0)
        candles, _ = _weekend_candles(st, reopen)
        fine = None if minutes is None else Lookup({REOPEN: minutes})
        return _hours(signal(st=st), candles, fine=fine).result

    blind = run(None)
    assert (blind.state, blind.uncertain_reason, blind.uncertain_time) == (sim.UNCERTAIN, sim.NO_FINE_DATA, REOPEN)
    assert blind.fill_price == 100.0 and blind.exit_reason is None

    tp_first = m1_rows(REOPEN, [(100.0, 100.5, 99.5, 100.0), (100.0, 109.0, 99.5, 105.0), (105.0, 105.5, 93.0, 100.0)])
    r = run(tp_first)
    assert (r.state, r.exit_reason, r.exit_price, r.exit_time, r.resolved_by) == (
        sim.WIN, sim.EXIT_TP, 108.0, REOPEN + M1, sim.BY_M1)

    sl_first = m1_rows(REOPEN, [(100.0, 100.5, 93.0, 97.0), (97.0, 109.0, 96.5, 100.0)])
    r = run(sl_first)
    assert (r.state, r.exit_reason, r.exit_price, r.exit_time, r.resolved_by) == (
        sim.LOSS, sim.EXIT_SL, 94.0, REOPEN, sim.BY_M1)

    tie = m1_rows(REOPEN, [(100.0, 100.5, 99.5, 100.0), (100.0, 109.0, 93.0, 100.0)])
    r = run(tie)
    assert (r.state, r.uncertain_reason, r.uncertain_time) == (sim.UNCERTAIN, sim.FINE_TIE, REOPEN + M1)


# --- 10. the calendar's grid ---------------------------------------------------------------------


def test_the_calendar_changes_only_on_quarter_hours() -> None:
    start = 1_767_225_600  # 2026-01-01 00:00 UTC
    end = 1_830_297_600  # 2028-01-01 00:00 UTC
    closed = sessions.calendar_closed
    for t in range(start, end, M15):
        state = closed(t)
        assert closed(t + 450) == state and closed(t + 899) == state, t
    for year in range(2020, 2036):
        for closure in sessions.holidays(year):
            assert closure.start % M15 == 0 and closure.end % M15 == 0, closure


# --- 11. the paired comparison -------------------------------------------------------------------


def _result(index: int, state: str, net_r: float | None = None) -> sim.SimResult:
    closed = state in sim.CLOSED_STATES
    return sim.SimResult(
        signal_id=f"r{index}", side=BUY, signal_time=OPEN_ST + index * M15, expires_at=OPEN_ST + (index + 2) * M15,
        state=state, fill_price=100.0 if closed else None, net_r=net_r, gross_r=net_r,
        exit_reason=sim.EXIT_TP if closed else None,
    )


def test_paired_counts_only_rows_settled_in_both_and_names_the_rest() -> None:
    pairs = [
        (sim.WIN, 1.2, sim.WIN, 1.0),
        (sim.LOSS, -1.05, sim.NO_ENTRY, None),
        (sim.NO_ENTRY, None, sim.LOSS, -1.05),
        (sim.BREAKEVEN, 0.01, sim.BREAKEVEN, -0.02),
        (sim.UNCERTAIN, None, sim.WIN, 1.0),  # main_uncertain
        (sim.UNCERTAIN, None, sim.UNCERTAIN, None),  # main_uncertain comes first
        (sim.PENDING_ENTRY, None, sim.UNCERTAIN, None),  # main_unsettled
        (sim.OPEN, None, sim.WIN, 1.0),  # main_unsettled
        (sim.WIN, 1.2, sim.UNCERTAIN, None),  # measure_uncertain
        (sim.WIN, 1.2, sim.PENDING_ENTRY, None),  # measure_unsettled (missing or another version: pending)
        (sim.LOSS, -1.05, sim.OPEN, None),  # measure_unsettled
    ]
    main = [_result(i, a, ra) for i, (a, ra, _, _) in enumerate(pairs)]
    measured = [_result(i, b, rb) for i, (_, _, b, rb) in enumerate(pairs)]
    out = rz.paired(main, measured)
    assert out["rows"] == 4
    assert out["unpaired"] == {"main_uncertain": 2, "main_unsettled": 2, "measure_uncertain": 1, "measure_unsettled": 2}
    assert list(out["unpaired"]) == list(rz.UNPAIRED_KEYS)
    assert out["rows"] + sum(out["unpaired"].values()) == len(pairs)
    assert out["main"]["total"] == out["measure"]["total"] == out["rows"]
    assert out["main"] == sim.summarize(main[:4]).to_dict()
    assert out["measure"] == sim.summarize(measured[:4]).to_dict()
    assert out["main"]["n_closed"] == 3 and out["measure"]["n_closed"] == 3
    assert out["main"]["no_entry"] == 1 and out["measure"]["no_entry"] == 1
    assert out["measure"]["avg_net_r"] == pytest.approx((1.0 - 1.05 - 0.02) / 3)
    assert set(rz.SETTLED_STATES) == {sim.WIN, sim.LOSS, sim.BREAKEVEN, sim.NO_ENTRY}

    empty = rz.paired([], [])
    assert empty["rows"] == 0 and empty["main"]["total"] == 0 and sum(empty["unpaired"].values()) == 0

    with pytest.raises(ValueError):
        rz.paired(main, measured[:-1])
    with pytest.raises(ValueError):
        rz.paired(main, [*measured[1:], measured[0]])  # another order
    with pytest.raises(ValueError):
        rz.paired(main[:2], [measured[0], replace(measured[1], signal_id="other")])
    with pytest.raises(ValueError):
        rz.paired([main[0], main[0]], [measured[0], measured[0]])  # an id twice
