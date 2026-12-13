"""Chart positions reserve one slot across Long and Short and release only on known evidence."""

from dataclasses import replace

from backend.app.core import simulate as sim
from backend.app.core.serial_positions import PositionCandidate, select_positions
from backend.app.core.signal import BUY, SELL
from backend.tests.test_simulate import M1, M15, SIG, Lookup, away, bar, frame, m1_candles, quiet, signal


def candidate(i, side=BUY, outcome=None, **options):
    at = SIG + i * M15
    sig = signal(side, signal_time=at, expires_at=at + M15, signal_id=f"{side}-{i}")
    return PositionCandidate(sig, 5 if side == BUY else -5, outcome, **options)


def hit(i, price):
    return bar(SIG + i * M15, 100, max(101, price), min(99, price), price)


def test_open_trade_reserves_both_sides_and_skipped_signals_are_never_queued():
    candles = frame(quiet(SIG), quiet(SIG + M15), hit(2, 108), quiet(SIG + 3 * M15), hit(4, 106))
    candidates = [candidate(3, SELL), candidate(0), candidate(1), candidate(2, SELL)]
    assert [r.signal_id for r in select_positions(candidates, candles, now=SIG + 2 * M15)] == ["BUY-0"]
    trades = select_positions(candidates, candles, now=SIG + 5 * M15, costs=sim.Costs(spread=0.3))
    assert [(r.signal_id, r.exit_reason, r.exit_time) for r in trades] == [
        ("BUY-0", "tp", SIG + 2 * M15), ("SELL-3", "sl", SIG + 4 * M15),
    ]
    assert trades[0].costs == trades[1].costs == 0.3
    assert trades[1].net_r < -1


def test_pending_order_reserves_its_whole_window_and_no_entry_releases_at_expiry():
    first = PositionCandidate(signal(expires_at=SIG + 2 * M15, signal_id="plan"), score=5)
    candidates = [first, candidate(1, SELL), candidate(2, SELL)]
    candles = frame(away(SIG), away(SIG + M15), quiet(SIG + 2 * M15))
    assert [r.state for r in select_positions(candidates, candles, now=SIG + M15)] == [sim.PENDING_ENTRY]
    assert [(r.signal_id, r.state) for r in select_positions(candidates, candles, now=SIG + 3 * M15)] == [
        ("plan", sim.NO_ENTRY), ("SELL-2", sim.OPEN),
    ]


def test_journal_time_exit_continues_until_level_even_when_fill_left_the_candle_window():
    old = candidate(0)
    bars = frame(*[quiet(SIG + i * M15) for i in range(96)])
    journal = sim.simulate(old.signal, bars)
    assert journal.exit_reason == sim.EXIT_TIME
    start = 96
    new = frame(quiet(SIG + start * M15), hit(97, 94), quiet(SIG + 98 * M15))
    candidates = [replace(old, outcome=journal), candidate(96, SELL), candidate(97), candidate(98, SELL)]
    before_hit = select_positions(candidates, new, now=SIG + 97 * M15)
    assert len(before_hit) == 1 and before_hit[0].state == sim.OPEN and before_hit[0].exit_time is None
    trades = select_positions(candidates, new, now=SIG + 99 * M15)
    assert [r.signal_id for r in trades] == ["BUY-0", "SELL-98"]
    assert (trades[0].exit_reason, trades[0].exit_time) == ("sl", SIG + 97 * M15)


def test_uncertain_exit_direction_is_not_guessed_and_slot_releases_after_a_proven_touch():
    # An already-open Long touched both levels on bar 1. The exact first exit is unknowable.
    candles = frame(quiet(SIG), bar(SIG + M15, 100, 110, 90, 100), quiet(SIG + 2 * M15))
    candidates = [candidate(0), candidate(1, SELL), candidate(2, SELL)]
    trades = select_positions(candidates, candles, now=SIG + 3 * M15)
    assert [r.signal_id for r in trades] == ["BUY-0", "SELL-2"]
    assert trades[0].state == sim.UNCERTAIN and trades[0].exit_reason is None and trades[0].net_r is None


def test_gap_while_filled_holds_the_slot_until_a_later_touch_proves_an_exit():
    candles = frame(quiet(SIG), quiet(SIG + 2 * M15), hit(3, 108), quiet(SIG + 4 * M15))
    candidates = [candidate(0), candidate(2), candidate(3, SELL), candidate(4, SELL)]
    trades = select_positions(candidates, candles, now=SIG + 5 * M15)
    assert [r.signal_id for r in trades] == ["BUY-0", "SELL-4"]
    assert (trades[0].state, trades[0].uncertain_time, trades[0].exit_price) == (sim.UNCERTAIN, SIG + M15, None)


def test_possible_fill_in_a_missing_bar_cannot_release_at_expiry_without_proof():
    # Possible Long fills lie in [99,101]. A high of 108 only settles some possible targets.
    candles = frame(hit(1, 108), hit(2, 109), quiet(SIG + 3 * M15))
    candidates = [candidate(0), candidate(1, SELL), candidate(2), candidate(3, SELL)]
    trades = select_positions(candidates, candles, now=SIG + 4 * M15)
    assert [r.signal_id for r in trades] == ["BUY-0", "SELL-3"]
    assert trades[0].state == sim.UNCERTAIN and trades[0].fill_price is None


def test_forming_candle_and_already_expired_dispatch_cannot_create_a_new_position():
    candles = frame(quiet(SIG), bar(SIG + M15, 100, 150, 50, 150, closed=False))
    candles["closed"] = candles["closed"].astype(int)
    candidates = [candidate(0, entry_from=SIG + M15), candidate(0, SELL), candidate(2)]
    trades = select_positions(candidates, candles, now=SIG + 2 * M15)
    assert [(r.signal_id, r.state, r.exit_reason) for r in trades] == [("SELL-0", sim.OPEN, None)]


def test_replay_before_dispatch_hides_the_candidate_even_if_it_was_later_journaled():
    later = candidate(0, entry_from=SIG + 120)
    assert select_positions([later], frame(quiet(SIG)), now=SIG + 60) == []


def test_legacy_fill_before_dispatch_cannot_supply_a_chart_exit():
    candles = frame(hit(0, 108), quiet(SIG + M15))
    old = candidate(0)
    recorded = sim.simulate(old.signal, candles)
    assert recorded.exit_reason == sim.EXIT_TP
    old = replace(old, outcome=recorded, entry_from=SIG + M1)
    trades = select_positions([old, candidate(1, SELL)], candles, now=SIG + 2 * M15)
    assert [(r.signal_id, r.state, r.fill_time) for r in trades] == [("BUY-0", sim.UNCERTAIN, None)]


def test_both_levels_in_a_minute_after_confirmed_fill_release_at_m15_close():
    minutes = m1_candles(SIG, [(110, 110, 110, 110), (100, 101, 99, 100), (100, 110, 90, 100)])
    candles = frame(bar(SIG, 110, 110, 90, 100), quiet(SIG + M15))
    rows = [candidate(0, entry_from=SIG + M1), candidate(1, SELL)]
    trades = select_positions(rows, candles, now=SIG + 2 * M15, fine=Lookup({SIG: minutes}))
    assert [(r.state, r.fill_time, r.exit_reason) for r in trades] == [
        (sim.UNCERTAIN, SIG + M1, None), (sim.OPEN, SIG + M15, None),
    ]


def test_only_unanimous_scores_of_the_same_direction_can_reserve_a_slot():
    candidates = [
        replace(candidate(i, side), score=score)
        for i, (side, score) in enumerate([
            (BUY, 4), (SELL, -4), (BUY, None), (BUY, -5), (SELL, 5), (BUY, "5"), (SELL, -6),
            (SELL, -5), (BUY, 5), (BUY, 5),
        ])
    ]
    candles = frame(*[quiet(SIG + i * M15) for i in range(8)], hit(8, 92), quiet(SIG + 9 * M15))
    trades = select_positions(candidates, candles, now=SIG + 10 * M15)
    assert [(r.signal_id, r.state) for r in trades] == [("SELL-7", sim.WIN), ("BUY-9", sim.OPEN)]
