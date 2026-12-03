"""core/grade.py: the A / B / C grade of a sent signal from the digest valid at its decision time (PLAN 5.4)."""

from __future__ import annotations

import pytest

from backend.app.core import grade as gr

T = 1_800_000_000  # a decision time (UTC seconds)


def view(status=gr.READY, bias=gr.NEUTRAL, *, generated=T - 600, expires=T + 3000, reason=None, ident="d-1"):
    return gr.DigestView(
        id=ident, status=status, gold_bias=bias if status == gr.READY else None,
        generated_at=generated, expires_at=expires, error_reason=reason,
    )  # fmt: skip


@pytest.mark.parametrize(
    ("side", "bias", "expected"),
    [
        ("BUY", gr.BULLISH, (gr.A, gr.AGREES)),
        ("BUY", gr.NEUTRAL, (gr.B, gr.NEUTRAL_REASON)),
        ("BUY", gr.BEARISH, (gr.C, gr.AGAINST)),
        ("SELL", gr.BEARISH, (gr.A, gr.AGREES)),
        ("SELL", gr.NEUTRAL, (gr.B, gr.NEUTRAL_REASON)),
        ("SELL", gr.BULLISH, (gr.C, gr.AGAINST)),
    ],
)
def test_buy_and_sell_against_the_three_biases(side, bias, expected):
    assert gr.grade(side, view(bias=bias), T) == expected


def test_no_digest_is_b_no_digest():
    assert gr.grade("BUY", None, T) == (gr.B, gr.NO_DIGEST)


def test_disabled_is_b_disabled():
    assert gr.grade("SELL", gr.disabled_view(), T) == (gr.B, gr.DISABLED)


def test_expired_digest_is_b_expired():
    assert gr.grade("BUY", view(bias=gr.BULLISH, expires=T), T) == (gr.B, gr.EXPIRED)  # expires_at itself is outside
    assert gr.grade("BUY", view(bias=gr.BULLISH, expires=T + 1), T) == (gr.A, gr.AGREES)


def test_a_digest_made_after_the_decision_does_not_count():
    assert gr.grade("BUY", view(bias=gr.BULLISH, generated=T + 1), T) == (gr.B, gr.NO_DIGEST)
    assert gr.grade("BUY", view(bias=gr.BULLISH, generated=T), T) == (gr.A, gr.AGREES)  # generated_at <= decision


@pytest.mark.parametrize(
    ("status", "reason", "expected"),
    [
        (gr.NO_EVIDENCE, "no_evidence", gr.NO_EVIDENCE),
        (gr.ERROR, "timeout", gr.ERROR),
        (gr.ERROR, "http_429", gr.ERROR),
        (gr.ERROR, "malformed", gr.ERROR),
        (gr.ERROR, gr.BAD_SOURCES, gr.BAD_SOURCES),
    ],
)
def test_failed_slots_are_b_with_their_own_reason(status, reason, expected):
    assert gr.grade("BUY", view(status=status, reason=reason), T) == (gr.B, expected)


def test_reasons_are_distinct():
    reasons = {gr.NO_DIGEST, gr.DISABLED, gr.EXPIRED, gr.NEUTRAL_REASON, gr.NO_EVIDENCE, gr.ERROR, gr.BAD_SOURCES}
    assert len(reasons) == 7
    assert gr.LEGACY_REASON not in reasons


def test_bad_inputs_are_refused():
    with pytest.raises(ValueError):
        gr.grade("HOLD", view(), T)
    with pytest.raises(ValueError):
        gr.grade("BUY", view(bias="sideways"), T)
    with pytest.raises(ValueError):
        gr.grade("BUY", view(status="unknown"), T)


def test_pick_prefers_a_valid_ready_digest_over_a_newer_failure():
    old_ready = view(bias=gr.BULLISH, generated=T - 4000, expires=T + 100, ident="d-old")
    failed = view(status=gr.ERROR, reason="http_429", generated=T - 300, expires=T + 3600, ident="d-new")
    assert gr.pick([failed, old_ready], T).id == "d-old"
    # Once the ready one has expired, the failure explains the B.
    assert gr.pick([failed, old_ready], T + 200).id == "d-new"


def test_pick_takes_the_newest_valid_ready_digest():
    a = view(bias=gr.BULLISH, generated=T - 4000, expires=T + 100, ident="a")
    b = view(bias=gr.BEARISH, generated=T - 300, expires=T + 3600, ident="b")
    assert gr.pick([a, b], T).id == "b"
    assert gr.grade("BUY", gr.pick([a, b], T), T) == (gr.C, gr.AGAINST)


def test_pick_ignores_what_was_made_after_the_decision():
    later = view(bias=gr.BULLISH, generated=T + 10, ident="later")
    assert gr.pick([later], T) is None
    assert gr.grade("BUY", gr.pick([later], T), T) == (gr.B, gr.NO_DIGEST)


def test_pick_reports_an_expired_digest_as_expired():
    old = view(bias=gr.BULLISH, generated=T - 9000, expires=T - 10, ident="old")
    assert gr.pick([old], T).id == "old"
    assert gr.grade("BUY", gr.pick([old], T), T) == (gr.B, gr.EXPIRED)


def test_pick_skips_pending_claims():
    pending = view(status=gr.PENDING, generated=T - 10, ident="p")
    ready = view(bias=gr.BEARISH, generated=T - 4000, expires=T + 100, ident="r")
    assert gr.pick([pending, ready], T).id == "r"
    assert gr.pick([pending], T) is None


def test_the_grade_never_depends_on_anything_but_its_inputs():
    digest = view(bias=gr.BULLISH)
    assert {gr.grade("BUY", digest, T) for _ in range(5)} == {(gr.A, gr.AGREES)}
