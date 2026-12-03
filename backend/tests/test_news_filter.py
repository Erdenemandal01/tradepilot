"""The news window filter (plan 5.2, Phase 5): pure core, windows passed in.

A window is [T - 30 min, T + 15 min) around a high-impact USD event whose time
is exact and that is neither cancelled nor postponed. A decision is checked
against the windows KNOWN at that moment (a revision counts from its
``observed_at``), so a replay after a restart never uses what was learnt later.
"""

from __future__ import annotations

import pytest

from backend.app.core import filters as fl
from backend.app.core import newswindow as nw
from backend.app.core.signal import BUY, SELL, Levels, SignalResult

from backend.tests.test_filters import M15, START, proposal, trend

T = START + 40 * 3600  # an event time (an exact hour)
MIN = 60


def rev(
    event_id: str = "ev1",
    scheduled_at: int = T,
    *,
    revision: int = 1,
    impact: str = nw.HIGH,
    currency: str | None = "USD",
    status: str = nw.SCHEDULED,
    precision: str = nw.EXACT,
    observed_at: float = START - 86400,
) -> nw.EventRevision:
    return nw.EventRevision(
        event_id=event_id,
        revision=revision,
        scheduled_at=scheduled_at,
        impact=impact,
        currency=currency,
        status=status,
        time_precision=precision,
        observed_at=observed_at,
        name="Nonfarm Payrolls",
    )


def gate(*revisions: nw.EventRevision, mode: str = nw.ENFORCE, unavailable: bool = False, policy: str = nw.ALLOW):
    return fl.NewsGate(mode=mode, windows=nw.news_windows(revisions), unavailable=unavailable, policy=policy)


def sent_at(at: int, side: str = BUY, **news) -> fl.Decision:
    return fl.decide(proposal(side, at), h1_score=2 if side == BUY else -2, previous=None, **news)


# --- the window itself ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "offset, inside",
    [(-31 * MIN, False), (-30 * MIN, True), (-1, True), (0, True), (14 * MIN, True), (15 * MIN - 1, True), (15 * MIN, False)],
)
def test_window_bounds_t_minus_30_to_t_plus_15(offset, inside):
    windows = nw.news_windows([rev()])
    assert [(w.start, w.end) for w in windows] == [(T - 30 * MIN, T + 15 * MIN)]
    assert bool(nw.windows_at(windows, T + offset)) is inside
    decision = sent_at(T + offset, news=gate(rev()))
    assert decision.blocked == (fl.NEWS_WINDOW if inside else None)


def test_t_minus_31_t_minus_30_t_plus_14_t_plus_15_in_shadow_and_enforce():
    for offset, inside in ((-31, False), (-30, True), (14, True), (15, False)):
        enforce = sent_at(T + offset * MIN, news=gate(rev()))
        shadow = sent_at(T + offset * MIN, news=gate(rev(), mode=nw.SHADOW))
        assert enforce.sent is (not inside)
        assert shadow.sent is True
        assert (shadow.news is not None) is inside
        if inside:
            assert shadow.news.action == fl.WOULD_BLOCK and shadow.news.event_id == "ev1"
            assert enforce.news.action == fl.BLOCKED and enforce.news.revision == 1


def test_overlapping_windows_merge_and_either_event_blocks():
    first, second = rev("a", T), rev("b", T + 20 * MIN)
    windows = nw.news_windows([first, second])
    merged = nw.merge(windows)
    assert len(merged) == 1
    assert (merged[0].start, merged[0].end) == (T - 30 * MIN, T + 35 * MIN)
    assert [w.event_id for w in merged[0].windows] == ["a", "b"]
    # T+16 is past the first event's window but inside the second's.
    decision = sent_at(T + 16 * MIN, news=gate(first, second))
    assert decision.blocked == fl.NEWS_WINDOW and decision.news.event_id == "b"
    # Inside both: the earliest window is named, both are listed, the span is the union.
    both = sent_at(T + 5 * MIN, news=gate(first, second))
    assert both.news.event_id == "a" and both.news.event_ids == ("a", "b")
    assert (both.news.window_start, both.news.window_end) == (T - 30 * MIN, T + 35 * MIN)
    active = nw.active_window(windows, T + 30 * MIN)
    assert active is not None and active.end == T + 35 * MIN


def test_windows_that_only_touch_are_shown_as_one_but_each_bound_holds():
    first, second = rev("a", T), rev("b", T + 45 * MIN)  # [T-30, T+15) and [T+15, T+60)
    assert len(nw.merge(nw.news_windows([first, second]))) == 1
    assert sent_at(T + 15 * MIN, news=gate(first, second)).news.event_id == "b"


@pytest.mark.parametrize(
    "changes",
    [
        {"impact": nw.LOW},
        {"impact": nw.MEDIUM},
        {"currency": "EUR"},
        {"currency": None},
        {"status": nw.POSTPONED},
        {"status": nw.CANCELLED},
        {"status": nw.TENTATIVE},
        {"status": nw.REMOVED},
        {"precision": nw.ESTIMATED},
        {"precision": nw.DATE_ONLY},
    ],
)
def test_events_that_open_no_window(changes):
    event = rev(**changes)
    assert not nw.opens_window(event)
    assert nw.news_windows([event]) == ()
    decision = sent_at(T, news=gate(event))
    assert decision.sent and decision.news is None


def test_released_and_confirmed_events_still_open_a_window():
    for status in (nw.SCHEDULED, nw.CONFIRMED, nw.RELEASED):
        assert nw.opens_window(rev(status=status))


# --- revisions and what was known when ----------------------------------------------------------


def test_a_time_change_keeps_the_id_and_is_a_new_revision():
    moved = T + 2 * 3600
    first = rev(observed_at=T - 5 * 3600)
    second = rev(scheduled_at=moved, revision=2, observed_at=T - 3600)
    windows = nw.news_windows([second, first])  # order given does not matter
    assert [(w.event_id, w.revision, w.start) for w in windows] == [("ev1", 1, T - 30 * MIN), ("ev1", 2, moved - 30 * MIN)]
    assert windows[0].known_until == T - 3600 and windows[1].known_until is None
    # Before the change was seen, the old time was the one known.
    early = sent_at(T - 2 * 3600 - 10 * MIN, news=gate(rev(scheduled_at=T - 2 * 3600, observed_at=T - 5 * 3600), second))
    assert early.blocked == fl.NEWS_WINDOW and early.news.revision == 1
    # After it was seen the old window no longer counts, the new one does.
    assert sent_at(T, news=gate(first, second)).sent
    late = sent_at(moved - 10 * MIN, news=gate(first, second))
    assert late.blocked == fl.NEWS_WINDOW and late.news.revision == 2


def test_a_cancellation_seen_later_does_not_rewrite_the_earlier_block():
    scheduled = rev(observed_at=T - 5 * 3600)
    cancelled = rev(revision=2, status=nw.CANCELLED, observed_at=T + 10 * MIN)
    g = gate(scheduled, cancelled)
    assert sent_at(T + 5 * MIN, news=g).blocked == fl.NEWS_WINDOW  # cancellation not known yet
    assert sent_at(T + 12 * MIN, news=g).sent  # known from T+10


def test_a_revision_observed_after_the_decision_is_not_used():
    learnt_late = rev(observed_at=T + 3600)
    assert sent_at(T, news=gate(learnt_late)).sent
    assert nw.windows_at(nw.news_windows([learnt_late]), T) == []
    assert nw.windows_at(nw.news_windows([learnt_late]), T, known_at=T + 3600) != []


def test_history_before_the_calendar_was_first_observed_has_no_windows():
    first_seen = T + 600
    g = gate(rev(observed_at=first_seen))
    assert sent_at(T - 10 * MIN, news=g).sent
    assert sent_at(T + 11 * MIN, news=g).blocked == fl.NEWS_WINDOW


# --- dispatch time ---------------------------------------------------------------------------------


def test_a_late_dispatch_is_checked_at_the_dispatch_time_too():
    close = T - 40 * MIN  # outside the window
    dispatch = T - 25 * MIN  # the feed decides it 15 minutes late: inside
    decision = sent_at(close, news=gate(rev()), dispatch_at=dispatch)
    assert decision.blocked == fl.NEWS_WINDOW
    assert decision.news.checked == fl.AT_DISPATCH and decision.news.dispatch_at == dispatch
    assert decision.news.decided_at == close
    on_time = sent_at(close, news=gate(rev()), dispatch_at=close + 2)
    assert on_time.sent and on_time.news is None


def test_the_dispatch_check_uses_what_was_known_at_dispatch():
    close, dispatch = T - 40 * MIN, T - 25 * MIN
    seen_between = rev(observed_at=close + 60)
    assert sent_at(close, news=gate(seen_between), dispatch_at=dispatch).blocked == fl.NEWS_WINDOW
    seen_after = rev(observed_at=dispatch + 60)
    assert sent_at(close, news=gate(seen_after), dispatch_at=dispatch).sent


def test_a_candle_closing_inside_the_window_is_checked_at_its_close():
    decision = sent_at(T - 5 * MIN, news=gate(rev()), dispatch_at=T - 5 * MIN + 3)
    assert decision.news.checked == fl.AT_DECISION


# --- modes and the unavailable policy ----------------------------------------------------------------


def test_off_ignores_windows():
    decision = sent_at(T, news=gate(rev(), mode=nw.OFF))
    assert decision.sent and decision.news is None
    assert sent_at(T).news is None  # no gate at all: as before Phase 5


def test_enforce_block_is_not_sent_and_names_event_and_revision():
    decision = sent_at(T, SELL, news=gate(rev(revision=3)))
    assert not decision.sent and decision.blocked == fl.NEWS_WINDOW and decision.run == 0
    hit = decision.news
    assert (hit.mode, hit.action, hit.event_id, hit.revision, hit.code) == (nw.ENFORCE, fl.BLOCKED, "ev1", 3, fl.NEWS_WINDOW)


def test_shadow_records_but_sends_with_the_same_levels_and_run():
    plain = sent_at(T)
    shadow = sent_at(T, news=gate(rev(), mode=nw.SHADOW))
    assert shadow.sent and shadow.blocked is None and shadow.run == plain.run
    assert shadow.result == plain.result
    assert shadow.news.action == fl.WOULD_BLOCK and shadow.news.code == fl.NEWS_WINDOW


@pytest.mark.parametrize(
    "mode, policy, sent, action",
    [
        (nw.ENFORCE, nw.HOLD, False, fl.HELD),
        (nw.ENFORCE, nw.ALLOW, True, fl.UNAVAILABLE_ALLOWED),
        (nw.SHADOW, nw.HOLD, True, None),
        (nw.SHADOW, nw.ALLOW, True, None),
    ],
)
def test_unavailable_calendar_policy(mode, policy, sent, action):
    decision = sent_at(T - 5 * 3600, news=gate(mode=mode, unavailable=True, policy=policy))
    assert decision.sent is sent
    if action is None:
        assert decision.news is None
    else:
        assert decision.news.action == action and decision.news.code == fl.NEWS_UNAVAILABLE
        assert decision.news.event_id is None
    if action == fl.HELD:
        assert decision.blocked == fl.NEWS_UNAVAILABLE


def test_a_window_hit_wins_over_the_unavailable_policy():
    decision = sent_at(T, news=gate(rev(), unavailable=True, policy=nw.ALLOW))
    assert decision.blocked == fl.NEWS_WINDOW


def test_news_never_touches_a_proposal_another_filter_stopped():
    blocked = fl.decide(proposal(BUY, T), h1_score=-1, previous=None, news=gate(rev()))
    assert blocked.blocked == fl.HTF_CONFLICT and blocked.news is None
    hold = fl.decide(proposal("HOLD", T), h1_score=2, previous=None, news=gate(rev()))
    assert hold.blocked is None and hold.news is None


def test_an_enforced_block_is_not_the_previous_signal():
    blocked = sent_at(T, news=gate(rev()))
    after = fl.decide(proposal(BUY, T + 15 * MIN), h1_score=2, previous=blocked, news=gate(rev()))
    assert after.sent and after.run == 1  # not DUPLICATE of a signal that was never sent


# --- the replay ---------------------------------------------------------------------------------------


def _first_sent_time(frame) -> int:
    decisions = fl.replay(frame, "M15", 80)
    return next(int(d.result.signal_time) for d in decisions if d.sent)


def test_replay_applies_windows_known_at_each_candle_only():
    frame = trend(1400)
    at = _first_sent_time(frame)
    known_before = rev(scheduled_at=at + 10 * MIN, observed_at=at - 3600)
    learnt_after = rev(scheduled_at=at + 10 * MIN, observed_at=at + 3600)
    with_known = fl.replay(frame, "M15", 80, news=gate(known_before))
    with_later = fl.replay(frame, "M15", 80, news=gate(learnt_after))
    plain = fl.replay(frame, "M15", 80)
    by_time = lambda ds: {int(d.result.signal_time): d for d in ds}  # noqa: E731
    assert by_time(with_known)[at].blocked == fl.NEWS_WINDOW
    assert by_time(with_later)[at].sent
    assert [d.blocked for d in with_later] == [d.blocked for d in plain]


def test_replay_keeps_what_was_recorded_live():
    frame = trend(1400)
    at = _first_sent_time(frame)
    held = fl.NewsHit(mode=nw.ENFORCE, action=fl.HELD, checked=None, decided_at=at, dispatch_at=at + 2.0)
    shadow = fl.NewsHit(
        mode=nw.SHADOW, action=fl.WOULD_BLOCK, checked=fl.AT_DECISION, decided_at=at, dispatch_at=at + 2.0,
        event_id="ev1", revision=1, event_ids=("ev1",), window_start=at - 10, window_end=at + 100,
    )  # fmt: skip
    # A hold made live stays a hold after a restart, whatever the gate says now.
    replayed = {int(d.result.signal_time): d for d in fl.replay(frame, "M15", 80, recorded={at: held})}
    assert replayed[at].blocked == fl.NEWS_UNAVAILABLE and replayed[at].news is held
    # A signal sent in shadow mode stays sent although the mode is enforce now.
    window = rev(scheduled_at=at + 10 * MIN, observed_at=at - 3600)
    replayed = {
        int(d.result.signal_time): d
        for d in fl.replay(frame, "M15", 80, news=gate(window), recorded={at: shadow})
    }
    assert replayed[at].sent and replayed[at].news is shadow


def test_replay_dispatch_time_applies_to_every_decided_candle():
    frame = trend(1400)
    at = _first_sent_time(frame)
    window = rev(scheduled_at=at + 3 * 3600, observed_at=at - 3600)
    dispatch = at + 3 * 3600 - 10 * MIN
    decisions = fl.replay(frame, "M15", 80, news=gate(window), dispatch_at=dispatch)
    assert {int(d.result.signal_time): d for d in decisions}[at].blocked == fl.NEWS_WINDOW


@pytest.mark.parametrize("mode", [nw.ENFORCE, nw.SHADOW])
def test_replay_dispatch_time_skips_candles_closed_before_dispatch_from(mode):
    # A catch-up after an outage: a candle that closed hours before the dispatch is not announced now,
    # so a window open only at the dispatch moment does not touch it (enforce or shadow).
    frame = trend(1400)
    at = _first_sent_time(frame)
    window = rev(scheduled_at=at + 3 * 3600, observed_at=at - 3600)
    dispatch = at + 3 * 3600 - 10 * MIN
    by_time = lambda ds: {int(d.result.signal_time): d for d in ds}  # noqa: E731
    skipped = by_time(fl.replay(frame, "M15", 80, news=gate(window, mode=mode), dispatch_at=dispatch, dispatch_from=at + M15))
    assert skipped[at].sent and skipped[at].news is None
    counted = by_time(fl.replay(frame, "M15", 80, news=gate(window, mode=mode), dispatch_at=dispatch, dispatch_from=at))
    assert counted[at].news is not None and counted[at].news.checked == fl.AT_DISPATCH
    assert counted[at].blocked == (fl.NEWS_WINDOW if mode == nw.ENFORCE else None)


def test_replay_holds_only_candles_dispatched_now():
    frame = trend(1400)
    at = _first_sent_time(frame)
    held = gate(unavailable=True, policy=nw.HOLD)
    by_time = lambda ds: {int(d.result.signal_time): d for d in ds}  # noqa: E731
    older = by_time(fl.replay(frame, "M15", 80, news=held, dispatch_at=at + 3 * 3600, dispatch_from=at + M15))
    assert older[at].sent and older[at].news is None
    now = by_time(fl.replay(frame, "M15", 80, news=held, dispatch_at=at + 3 * 3600, dispatch_from=at))
    assert now[at].blocked == fl.NEWS_UNAVAILABLE


def test_levels_are_never_changed_by_the_news_filter():
    result = SignalResult(
        signal=BUY, score=4, strength=None, conditions=(), indicators={},
        levels=Levels(4000.0, 3999.0, 4001.0, 3994.0, 4008.0, 6.0, 8.0),
        candle_time=T - M15, signal_time=T, expires_at=T + 2 * M15, reason=None,
    )  # fmt: skip
    for mode in nw.MODES:
        decision = fl.decide(result, h1_score=2, previous=None, news=gate(rev(), mode=mode))
        assert decision.result is result
