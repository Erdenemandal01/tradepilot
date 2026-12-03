"""The A / B / C grade of a sent signal (PLAN 5.4, Phase 8). Pure: no clock, no files, no network.

The grade is worked out after the technical rule and the filters have decided
a signal, from the hourly AI digest that was valid at that decision's moment.
It never creates, flips, blocks or changes a signal: side, entry zone, SL / TP,
validity, swing and forecast are untouched; the grade is only a label.

- A: BUY with a ``bullish`` digest, or SELL with a ``bearish`` one;
- C: BUY with ``bearish``, or SELL with ``bullish``;
- B otherwise, always with the reason: ``neutral`` (the digest is neutral),
  ``no_digest`` (none was made before the decision), ``disabled`` (the digest
  is switched off or has no key), ``expired`` (the newest one had run out),
  ``no_evidence`` (the slot had nothing to read), ``bad_sources`` (the model
  named a source that was not in its input; the digest was rejected), ``error``
  (any other failure: malformed answer, HTTP 429 / 5xx, timeout, ...).

A digest counts only while ``generated_at <= decision < expires_at``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

A, B, C = "A", "B", "C"
GRADES = (A, B, C)

BULLISH, BEARISH, NEUTRAL = "bullish", "bearish", "neutral"
BIASES = (BULLISH, BEARISH, NEUTRAL)

# Digest slot states (the digest store's ``status`` column).
READY = "ready"
NO_EVIDENCE = "no_evidence"
ERROR = "error"
PENDING = "pending"  # a runner claimed the slot and is asking the model; never used for a grade
DISABLED = "disabled"
STATUSES = (READY, NO_EVIDENCE, ERROR, PENDING, DISABLED)

# Grade reasons.
AGREES = "agrees"
AGAINST = "against"
NEUTRAL_REASON = "neutral"
NO_DIGEST = "no_digest"
EXPIRED = "expired"
BAD_SOURCES = "bad_sources"
# NO_EVIDENCE, ERROR and DISABLED are reasons as well (the same words as the states).
REASONS = (AGREES, AGAINST, NEUTRAL_REASON, NO_DIGEST, DISABLED, EXPIRED, NO_EVIDENCE, ERROR, BAD_SOURCES)
# Rows journaled before Phase 8 existed: grade B with this reason, never counted in "by grade".
LEGACY_REASON = "before_phase8"

SIDES = ("BUY", "SELL")


@dataclass(frozen=True)
class DigestView:
    """What the grade reads of one digest slot."""

    id: str | None
    status: str  # one of STATUSES
    gold_bias: str | None  # one of BIASES when status is READY
    generated_at: float  # when the server made (or failed to make) it
    expires_at: float
    error_reason: str | None = None


def disabled_view() -> DigestView:
    """The digest is switched off (or has no key): every grade is B ``disabled``."""
    return DigestView(id=None, status=DISABLED, gold_bias=None, generated_at=float("-inf"), expires_at=float("inf"))


def pick(digests: Iterable[DigestView], decision_time: float) -> DigestView | None:
    """The digest a decision at ``decision_time`` is graded with.

    The newest READY digest valid at that moment; when there is none, the newest
    slot made before it (an expired digest or a failed slot: it says why the
    grade is B). Claims still pending and anything made after the decision are
    never used. None when nothing was made before the decision.
    """
    made = [d for d in digests if d.status != PENDING and d.generated_at <= decision_time]
    valid = [d for d in made if d.status == READY and decision_time < d.expires_at]
    if valid:
        return max(valid, key=lambda d: (d.generated_at, d.id or ""))
    if made:
        return max(made, key=lambda d: (d.generated_at, d.id or ""))
    return None


def grade(side: str, digest: DigestView | None, decision_time: float) -> tuple[str, str]:
    """(grade, reason) of a sent ``side`` decided at ``decision_time`` with ``digest`` (or none)."""
    if side not in SIDES:
        raise ValueError(f"side must be BUY or SELL, not {side!r}")
    if digest is None:
        return B, NO_DIGEST
    if digest.status not in STATUSES:
        raise ValueError(f"unknown digest status {digest.status!r}")
    if digest.status == DISABLED:
        return B, DISABLED
    if digest.status == PENDING or decision_time < digest.generated_at:
        return B, NO_DIGEST
    if decision_time >= digest.expires_at:
        return B, EXPIRED
    if digest.status == NO_EVIDENCE:
        return B, NO_EVIDENCE
    if digest.status == ERROR:
        return B, BAD_SOURCES if digest.error_reason == BAD_SOURCES else ERROR
    bias = digest.gold_bias
    if bias not in BIASES:
        raise ValueError(f"unknown gold bias {bias!r}")
    if bias == NEUTRAL:
        return B, NEUTRAL_REASON
    agrees = (side == "BUY") == (bias == BULLISH)
    return (A, AGREES) if agrees else (C, AGAINST)
