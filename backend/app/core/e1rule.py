"""The E1 decision rule (docs/prereg/2026-12-21-e1-decision.md): which rows are evaluated, and the one test.

E1 is the shadow variant TP 3.0 x ATR, SL 1.5 x ATR (core/shadow.py ``E1``), observed on the announced C0
signals since 2026-11-25 and never announced. This module fixes, before the count passes 100:

- the sample: the journal's counted E1 rows (``Journal._shadow_select``: the feed's live rows decided at or
  after meta ``shadow.E1.started_at`` with ATR > 0), minus the kept-out rows, the first reason that applies
  (``EXCLUDED``): ``other_rules`` (rules_version not 1), ``sl_mismatch`` (stop distance not 1.5 x ATR,
  relative tolerance 1e-6 as core/shadow.py), ``tp_mismatch`` (stored E1 TP distance not 3.0 x ATR),
  ``entry_cut`` (the selective mode cut C0's entry window: meta ``selective.entry_until.<feed>.<id>``) and
  ``late_decided`` (decided_at - signal_time > 60 s, strict);
- the evaluated rows: the sample in decision order (decided_at, signal_time, id) up to and including the row
  whose E1 trade is the 101st closed one (``GATE``), each with its FINAL outcome. Fewer closed E1 trades is
  ``BeforeGate``; an evaluated row whose E1 or C0 outcome is open, pending or not worked out is
  ``NotSettled``; a closed trade without gross R, fill, stop or exit time is ``BadRow``. All three are raised
  before any statistic;
- the statistics: E1 rows = evaluated rows with a closed E1 trade; pairs = E1 rows whose C0 trade is closed
  too. UTC-day cluster bootstrap over the days of signal_time holding an E1 row, one draw
  ``numpy.random.default_rng(SEED).integers(0, D, size=(RESAMPLES, D))``, percentile 95% intervals of the
  finite resample values; E1 = mean E1 net R, diff = mean over pairs of (E1 - C0), c0_same = mean C0 net R
  over pairs (descriptive). Net R at cost c = gross_r - c / |fill_price - stop_loss| (simulate.reprice); the
  stored net_r is never used;
- the pass rule: at $0.30 the lower bounds of E1 and of E1 - C0 are both above 0 (``passes``).

Row shape: the columns of ``Journal._shadow_select`` (C0's outcome in the plain columns, E1's as
``sh_<column>`` plus ``sh_tp_distance``) plus ``entry_cut`` (a float or None).

Pure: no clock, no I/O. Frozen with the pre-registration by its LF SHA-256 (the .json's
``code.e1rule_py_sha256``): any edit makes backend/scripts/evaluate_e1.py refuse until an addendum is written.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

import numpy as np

from backend.app.core import simulate as sim

PREREG_NAME = "2026-12-21-e1-decision"
VARIANT = "E1"

TP_ATR = 3.0
SL_ATR = 1.5
RULES_VERSION = 1
ON_TIME_SECONDS = 60  # strict: decided_at - signal_time > 60 s is late (quality.LATE_FILL_TOLERANCE)
TOLERANCE = 1e-6  # relative, as core/shadow.py's stop test

GATE = 101  # closed E1 trades in the sample: "more than 100"
COST = 0.30
STRESS_COST = 0.60
RESAMPLES = 10_000
SEED = 20261221
CONFIDENCE = 0.95

BAR = 900
DAY = 86_400

EXCLUDED = ("other_rules", "sl_mismatch", "tp_mismatch", "entry_cut", "late_decided")
CLOSED = ("tp", "sl", "expired")
RETRY_REASONS = (sim.NO_FINE_DATA, sim.FINE_INCOMPLETE, sim.MISSING_CANDLES)
E1_PREFIX = "sh_"  # E1's outcome columns in a row: sh_<field>

_EXIT_CLASS = {sim.EXIT_TP: "tp", sim.EXIT_SL: "sl", sim.EXIT_TIME: "expired"}


class BeforeGate(ValueError):
    """Fewer than ``GATE`` closed E1 trades in the sample: no evaluation."""

    def __init__(self, n: int) -> None:
        super().__init__(f"{n} / {GATE} closed E1 trades in the on-time sample")
        self.n = int(n)


class NotSettled(ValueError):
    """Evaluated rows whose E1 or C0 outcome is not final yet (open, pending_entry or not worked out)."""

    def __init__(self, ids: Sequence[str]) -> None:
        shown = ", ".join(ids[:20]) + (" ..." if len(ids) > 20 else "")
        super().__init__(f"{len(ids)} evaluated row(s) not final: {shown}")
        self.ids = tuple(ids)


class BadRow(ValueError):
    """A row the rule cannot count: a closed trade without its R or exit, or an unknown outcome."""

    def __init__(self, row_id: Any, message: str) -> None:
        super().__init__(f"row {row_id!r}: {message}")
        self.id = row_id


# --- outcomes -------------------------------------------------------------------------------------------


def outcome_class(state: str | None, exit_reason: str | None) -> str:
    """tp / sl / expired (a closed state by its exit reason), no_entry, open (open, pending_entry or not
    worked out) or ambiguous (uncertain): the mapping of core.quality.outcome_class. A closed state without
    exit reason tp, sl or time, and an unknown state, are errors."""
    if state is None or state in (sim.PENDING_ENTRY, sim.OPEN):
        return "open"
    if state == sim.NO_ENTRY:
        return "no_entry"
    if state == sim.UNCERTAIN:
        return "ambiguous"
    if state in sim.CLOSED_STATES:
        if exit_reason in _EXIT_CLASS:
            return _EXIT_CLASS[exit_reason]
        raise ValueError(f"a closed outcome ({state}) needs exit reason tp, sl or time, got {exit_reason!r}")
    raise ValueError(f"unknown outcome state {state!r}")


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def net_r(gross: Any, fill: Any, stop: Any, cost: float) -> float | None:
    """gross_r - cost / |fill_price - stop_loss| (simulate.reprice); None when a value is missing or the
    stop distance is not positive."""
    g, f, s = _number(gross), _number(fill), _number(stop)
    if g is None or f is None or s is None:
        return None
    distance = abs(f - s)
    if not distance > 0:
        return None
    return g - float(cost) / distance


def _field(row: Mapping[str, Any], prefix: str, name: str) -> Any:
    return row.get(prefix + name)


def _class(row: Mapping[str, Any], prefix: str) -> str:
    try:
        return outcome_class(_field(row, prefix, "state"), _field(row, prefix, "exit_reason"))
    except ValueError as error:
        raise BadRow(row.get("id"), f"{'E1' if prefix else 'C0'} outcome: {error}") from None


def e1_class(row: Mapping[str, Any]) -> str:
    return _class(row, E1_PREFIX)


def c0_class(row: Mapping[str, Any]) -> str:
    return _class(row, "")


def _net(row: Mapping[str, Any], prefix: str, cost: float) -> float | None:
    if _class(row, prefix) not in CLOSED:
        return None
    value = net_r(_field(row, prefix, "gross_r"), _field(row, prefix, "fill_price"), _field(row, prefix, "stop_loss"), cost)
    if value is None:
        raise BadRow(row.get("id"), f"closed {'E1' if prefix else 'C0'} trade without gross R, fill or stop")
    return value


def e1_net(row: Mapping[str, Any], cost: float) -> float | None:
    """E1's net R at ``cost`` when its trade is closed, else None; a closed trade without R is ``BadRow``."""
    return _net(row, E1_PREFIX, cost)


def c0_net(row: Mapping[str, Any], cost: float) -> float | None:
    """C0's net R at ``cost`` when its trade is closed, else None; a closed trade without R is ``BadRow``."""
    return _net(row, "", cost)


def close_moment(cls: str, exit_time: Any) -> float | None:
    """When a closed trade's exit was known (descriptive): a time exit's exit_time is the close of its last
    candle; a tp / sl exit is known at the close of its exit candle. None when not closed."""
    t = _number(exit_time)
    if cls not in CLOSED or t is None:
        return None
    if cls == "expired":
        return t
    return float((int(t) // BAR) * BAR + BAR)


# --- the sample -----------------------------------------------------------------------------------------


def _off(value: Any, expected: float) -> bool:
    number = _number(value)
    return number is None or abs(number - expected) > TOLERANCE * max(1.0, expected)


def excluded_reason(row: Mapping[str, Any]) -> str | None:
    """The first reason of ``EXCLUDED`` that applies to a counted row, or None for an on-time sample row."""
    version = _number(row.get("rules_version"))
    if version is None or version != RULES_VERSION:
        return "other_rules"
    atr = _number(row.get("atr"))
    if atr is None or not atr > 0 or _off(row.get("sl_distance"), SL_ATR * atr):
        return "sl_mismatch"
    tp_distance = row.get(E1_PREFIX + "tp_distance")
    if tp_distance is not None and _off(tp_distance, TP_ATR * atr):
        return "tp_mismatch"
    if row.get("entry_cut") is not None:
        return "entry_cut"
    decided, signal_time = _number(row.get("decided_at")), _number(row.get("signal_time"))
    if decided is None or signal_time is None or decided - signal_time > ON_TIME_SECONDS:
        return "late_decided"
    return None


def split(rows: Iterable[Mapping[str, Any]]) -> tuple[list[Mapping[str, Any]], dict[str, int]]:
    """(the on-time sample, kept-out counts by reason with all five keys)."""
    sample: list[Mapping[str, Any]] = []
    counts = dict.fromkeys(EXCLUDED, 0)
    for row in rows:
        reason = excluded_reason(row)
        if reason is None:
            sample.append(row)
        else:
            counts[reason] += 1
    return sample, counts


def order_key(row: Mapping[str, Any]) -> tuple[float, int, str]:
    """Decision order: decided_at, then signal_time, then id."""
    return float(row["decided_at"]), int(row["signal_time"]), str(row["id"])


def closed_count(sample: Iterable[Mapping[str, Any]]) -> int:
    """Closed E1 trades (tp + sl + expired)."""
    return sum(1 for row in sample if e1_class(row) in CLOSED)


# --- the evaluated rows -----------------------------------------------------------------------------------


def evaluated_rows(sample: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The sample in decision order up to and including the row of the ``GATE``-th closed E1 trade."""
    out: list[Mapping[str, Any]] = []
    closed = 0
    for row in sorted(sample, key=order_key):
        out.append(row)
        if e1_class(row) in CLOSED:
            closed += 1
            if closed == GATE:
                return out
    raise BeforeGate(closed)


def check_rows(rows: Iterable[Mapping[str, Any]]) -> None:
    """Every evaluated row must be final: ``BadRow`` for a closed trade without gross R, fill, stop or exit
    time (or an unknown outcome), then ``NotSettled`` naming every row whose E1 or C0 outcome is open,
    pending_entry or not worked out."""
    unsettled: list[str] = []
    for row in rows:
        for prefix, name in ((E1_PREFIX, "E1"), ("", "C0")):
            cls = _class(row, prefix)
            if cls == "open":
                if not unsettled or unsettled[-1] != str(row.get("id")):
                    unsettled.append(str(row.get("id")))
            elif cls in CLOSED:
                _net(row, prefix, COST)
                if _number(_field(row, prefix, "exit_time")) is None:
                    raise BadRow(row.get("id"), f"closed {name} trade without exit time")
    if unsettled:
        raise NotSettled(unsettled)


def retry_pending(rows: Iterable[Mapping[str, Any]]) -> list[tuple[str, int]]:
    """(id, signal_time) of rows whose E1 or C0 outcome is uncertain for a reason a later M1 retry can settle."""
    out = []
    for row in rows:
        for prefix in (E1_PREFIX, ""):
            if _field(row, prefix, "state") == sim.UNCERTAIN and _field(row, prefix, "uncertain_reason") in RETRY_REASONS:
                out.append((str(row["id"]), int(row["signal_time"])))
                break
    return out


# --- the statistics ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Obs:
    """One E1 row: its UTC day of signal_time, E1 net R, and C0 net R when C0's trade is closed (a pair)."""

    day: int
    e1: float
    c0: float | None


def observations(rows: Iterable[Mapping[str, Any]], cost: float) -> list[Obs]:
    """The E1 rows (closed E1 trade) of ``rows`` at ``cost``."""
    out = []
    for row in rows:
        e1 = e1_net(row, cost)
        if e1 is None:
            continue
        out.append(Obs(int(float(row["signal_time"]) // DAY), e1, c0_net(row, cost)))
    return out


def _interval(point: float | None, values: np.ndarray) -> dict[str, float | None]:
    """As core.quality._interval: percentile bounds of the finite resample values; None without them."""
    finite = values[np.isfinite(values)]
    if point is None or finite.size == 0:
        return {"mean": point, "lo": None, "hi": None}
    tail = (1.0 - CONFIDENCE) / 2 * 100.0
    lo, hi = np.percentile(finite, [tail, 100.0 - tail])
    return {"mean": point, "lo": float(lo), "hi": float(hi)}


def bootstrap(obs: Sequence[Obs], resamples: int = RESAMPLES, seed: int = SEED) -> dict[str, Any]:
    """UTC-day cluster bootstrap: {"days", "n": {"e1", "pairs"}, "e1", "c0_same", "diff"}.

    A drawn day brings all its E1 rows and pairs. A resample without a pair is left out of the diff and
    c0_same intervals only."""
    if isinstance(resamples, bool) or not isinstance(resamples, (int, np.integer)) or resamples < 1:
        raise ValueError(f"resamples must be a positive integer, got {resamples!r}")
    days = sorted({o.day for o in obs})
    index = {day: i for i, day in enumerate(days)}
    e1_by: list[list[float]] = [[] for _ in days]
    diff_by: list[list[float]] = [[] for _ in days]
    c0_by: list[list[float]] = [[] for _ in days]
    for o in obs:
        i = index[o.day]
        e1_by[i].append(o.e1)
        if o.c0 is not None:
            diff_by[i].append(o.e1 - o.c0)
            c0_by[i].append(o.c0)
    n_e1 = sum(len(v) for v in e1_by)
    n_pairs = sum(len(v) for v in diff_by)
    e1_point = math.fsum(x for v in e1_by for x in v) / n_e1 if n_e1 else None
    diff_point = math.fsum(x for v in diff_by for x in v) / n_pairs if n_pairs else None
    c0_point = math.fsum(x for v in c0_by for x in v) / n_pairs if n_pairs else None
    out: dict[str, Any] = {"days": len(days), "n": {"e1": n_e1, "pairs": n_pairs}}
    if not days:
        empty = np.array([], dtype=float)
        out.update(e1=_interval(None, empty), c0_same=_interval(None, empty), diff=_interval(None, empty))
        return out
    e1_sum = np.array([math.fsum(v) for v in e1_by], dtype=float)
    e1_n = np.array([len(v) for v in e1_by], dtype=float)
    diff_sum = np.array([math.fsum(v) for v in diff_by], dtype=float)
    c0_sum = np.array([math.fsum(v) for v in c0_by], dtype=float)
    pair_n = np.array([len(v) for v in diff_by], dtype=float)
    pick = np.random.default_rng(int(seed)).integers(0, len(days), size=(int(resamples), len(days)))
    b_pairs = pair_n[pick].sum(axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        b_e1 = e1_sum[pick].sum(axis=1) / e1_n[pick].sum(axis=1)
        b_diff = np.where(b_pairs > 0, diff_sum[pick].sum(axis=1) / b_pairs, np.nan)
        b_c0 = np.where(b_pairs > 0, c0_sum[pick].sum(axis=1) / b_pairs, np.nan)
    out["e1"] = _interval(e1_point, b_e1)
    out["c0_same"] = _interval(c0_point, b_c0)
    out["diff"] = _interval(diff_point, b_diff)
    return out


def passes(e1_lower: float | None, diff_lower: float | None) -> bool:
    """The pass rule: both lower bounds (at $0.30) above 0."""
    return e1_lower is not None and diff_lower is not None and e1_lower > 0 and diff_lower > 0


def rule_text() -> str:
    return (
        "passed = lower 95% bound of E1 mean net R > 0 and lower 95% bound of mean (E1 - C0) over the same signals > 0 "
        "at cost 0.30; UTC-day cluster bootstrap, 10000 resamples, seed 20261221, percentile intervals; evaluated once "
        "on the on-time sample in decision order up to the 101st closed E1 trade"
    )


def evaluate(
    sample: Iterable[Mapping[str, Any]], *, computed_at: float | None = None, prereg_sha256: str | None = None
) -> dict[str, Any]:
    """The one evaluation of the on-time ``sample`` (``split``'s first part). ``BeforeGate``, ``NotSettled``
    and ``BadRow`` are raised before any statistic. ``computed_at`` and ``prereg_sha256`` are passed in:
    this module reads no clock and no file."""
    rows = evaluated_rows(sample)
    check_rows(rows)
    main = bootstrap(observations(rows, COST), RESAMPLES, SEED)
    stress = bootstrap(observations(rows, STRESS_COST), RESAMPLES, SEED)
    return {
        "name": PREREG_NAME,
        "variant": VARIANT,
        "cost": COST,
        "last_decided": float(rows[-1]["decided_at"]),
        "days": main["days"],
        "n_closed": dict(main["n"]),
        "e1": main["e1"],
        "c0_same": main["c0_same"],
        "diff": main["diff"],
        "stress_0.60": {"e1": stress["e1"], "c0_same": stress["c0_same"], "diff": stress["diff"]},
        "passed": passes(main["e1"]["lo"], main["diff"]["lo"]),
        "rule": rule_text(),
        "resamples": RESAMPLES,
        "seed": SEED,
        "computed_at": None if computed_at is None else float(computed_at),
        "prereg_sha256": prereg_sha256,
        "retry_pending": [[row_id, t] for row_id, t in retry_pending(rows)],
    }
