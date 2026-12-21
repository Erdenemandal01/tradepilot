"""The one evaluation of the E1 decision rule (docs/prereg/2026-12-21-e1-decision.md), offline.

    .venv/Scripts/python -m backend.scripts.evaluate_e1 --db data/signals.db
    .venv/Scripts/python -m backend.scripts.evaluate_e1 --db data/signals.db --status   (counts and state only)
    .venv/Scripts/python -m backend.scripts.evaluate_e1 --hashes   (LF-form lines for the owner's .sha256)

Steps, in this order. A refusal exits with code 2.

1. The pre-registration's hash file (docs/prereg/2026-12-21-e1-decision.sha256; UTF-8 with or without a BOM,
   or UTF-16 with a BOM): the .md, the .json and every ``2026-12-21-e1-decision.addendum*`` must be named with a
   SHA-256 they have in one of their line-ending forms (backend/app/e1_prereg.check). Then the code: core/e1rule.py
   must have the .json's SHA-256 and constants, core/shadow.py's E1 must be TP 3.0 x ATR, SL 1.5 x ATR
   (``code_differs_from_prereg`` otherwise).
2. A second run is refused: the guard docs/prereg/2026-12-21-e1-decision.evaluated is created exclusively before
   the journal is read. A refusal before any statistic (steps 3 and 4) removes it again; once the evaluation is
   computed it stays, also when writing the reports fails. Only the owner removes it. No option moves it.
3. The journal is copied with SQLite's backup from a READ-ONLY connection into a temporary folder; only the copy
   is read. The rows are the journal's E1 set (``Journal._shadow_select``: the feed's live rows decided at or
   after meta shadow.E1.started_at with ATR > 0, each with its E1 outcome) plus the selective mode's entry
   deadline of each row (meta ``selective.entry_until.<feed>.<id>``).
4. core/e1rule.py: the kept-out rows (other_rules, sl_mismatch, tp_mismatch, entry_cut, late_decided; counted,
   never pooled), the on-time sample, the evaluated rows (decision order up to the 101st closed E1 trade). The run
   is refused before the gate (``before_gate``), while an evaluated row is not final (``not_settled``, naming the
   rows) and when a closed trade lacks its R or exit time (``bad_row``).
5. The statistics and the pass rule (e1rule.evaluate), then the descriptive extras (pre-registration section 10).
6. It writes docs/reports/<date>-e1-decision.md and docs/reports/<date>-e1-decision-mn.md.

The guard and the reports carry ``--db`` as it was given when it is relative (an absolute one relative to the
repo, or only its name) and no other local path (the repo is public). A ``--db`` that cannot be read as a journal
(an unreadable file, also with --status) is refused (``journal_unreadable``) and releases the guard. Only the feed
the rule names (binance XAUUSDT M15, e1_prereg.RULE_FEED) is evaluated (``other_feed`` otherwise). Before the one
run, wait until --status lists no ``retry_pending`` row younger than the server's candle window (1,500 M15 candles,
about 15.6 days; pre-registration section 9): the run counts such rows as ambiguous and names them only in its
report. Run it from the development folder, then commit the guard and the reports.

Simulation on the feed's candles ("Симуляц"): not the owner's trades, not broker fills, not financial advice.
E1 is never announced, and nothing here changes the live rule (C0).
"""

from __future__ import annotations

import argparse
import json
import math
import platform
import re
import sqlite3
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from backend.app import e1_prereg as ep
from backend.app.e1_prereg import RULE_FEED  # pre-registration section 3: the server's one feed; another never enters
from backend.app.core import e1rule as er
from backend.app.core import shadow as shd
from backend.app.core import simulate as sim
from backend.scripts.evaluate_s1 import copy_journal

ROOT = Path(__file__).resolve().parents[2]
PREREG_NAME = er.PREREG_NAME
PREREG_DIR = ep.PREREG_DIR
REPORTS_DIR = ROOT / "docs" / "reports"
DEFAULT_GUARD = PREREG_DIR / f"{PREREG_NAME}.evaluated"

START_KEY = "shadow.E1.started_at"
ENTRY_CUT_KEY = "selective.entry_until."
MIN_SCHEMA = 3
FEED_COLUMNS = ("source", "source_symbol", "timeframe")
SHADOW_KEYS = (*FEED_COLUMNS, "id", "variant")
ANNOUNCED = "live"  # journal.ANNOUNCED: only announced (live) rows count for E1


class Refused(Exception):
    """The run stops here and changes nothing (exit code 2)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


# --- the pre-registration and the code ------------------------------------------------------------------


def check_prereg(prereg_dir: Path | None = None) -> dict[str, Any]:
    found = ep.check(prereg_dir or PREREG_DIR)
    if not found["ok"]:
        raise Refused(found["reason"], found["message"])
    return found


def check_code(data: Any) -> None:
    problems = ep.code_problems(data)
    if problems:
        raise Refused("code_differs_from_prereg", "; ".join(problems))


_INFO = re.compile(r"backend/app/core/(simulate|shadow)\.py\s+([0-9a-fA-F]{64})")


def freeze_code_hashes(prereg_dir: Path) -> dict[str, str]:
    """The informational LF hashes of core/simulate.py and core/shadow.py the hash file's comment names."""
    try:
        text = ep.read_hash_file(Path(prereg_dir) / f"{PREREG_NAME}.sha256")
    except (OSError, ValueError):
        return {}
    return {f"core/{m.group(1)}.py": m.group(2).lower() for m in _INFO.finditer(text)}


def code_hashes_now() -> dict[str, str]:
    return {"core/simulate.py": ep.lf_sha256(Path(sim.__file__)), "core/shadow.py": ep.lf_sha256(Path(shd.__file__))}


# --- the journal copy -----------------------------------------------------------------------------------


def _read_only_uri(path: Path) -> str:
    return f"{Path(path).resolve().as_uri()}?mode=ro"


def entry_cut_prefix(feed: Sequence[str]) -> str:
    """The meta key prefix of the selective mode's entry deadlines (journal.Journal._entry_cutoff_prefix)."""
    src, sym, tf = feed
    return ENTRY_CUT_KEY + json.dumps([src, sym, tf], separators=(",", ":")) + "."


@dataclass
class E1Data:
    feed: tuple[str, str, str]
    started_at: float
    rows: list[dict[str, Any]]


def read_journal(path: Path, feed: tuple[str, str, str] | None = None) -> E1Data:
    """The journal's E1 rows of one feed, with each row's entry deadline (``entry_cut``), from the copy."""
    db = sqlite3.connect(_read_only_uri(path), uri=True)
    db.row_factory = sqlite3.Row
    try:
        version = int(db.execute("PRAGMA user_version").fetchone()[0])
        if version < MIN_SCHEMA:
            raise Refused("schema", f"the journal has schema {version}; E1 needs schema {MIN_SCHEMA} or later")
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        for needed in ("signals", "shadow_outcomes", "meta"):
            if needed not in tables:
                raise Refused("schema", f"the journal has no table {needed}")
        found = db.execute("SELECT value FROM meta WHERE key = ?", (START_KEY,)).fetchone()
        if found is None:
            raise Refused("no_start", f"meta {START_KEY} is missing: the E1 observation has not started")
        started_at = float(found[0])
        feeds = [
            tuple(row)
            for row in db.execute(
                "SELECT DISTINCT source, source_symbol, timeframe FROM signals WHERE origin = ? AND decided_at >= ? "
                "ORDER BY source, source_symbol, timeframe",
                (ANNOUNCED, started_at),
            )
        ]
        if feed is None:
            if len(feeds) > 1:
                names = ", ".join(":".join(f) for f in feeds)
                raise Refused("several_feeds", f"live rows of several feeds after the start ({names}); name one with --feed")
            if not feeds:
                raise Refused("before_gate", "no live row was decided after the start")
            feed = feeds[0]  # type: ignore[assignment]
        if tuple(feed) != RULE_FEED:  # type: ignore[arg-type]
            raise Refused("other_feed", f"feed {':'.join(feed)} is not the rule's {':'.join(RULE_FEED)} (section 3)")  # type: ignore[arg-type]
        columns =[row[1] for row in db.execute("PRAGMA table_info(shadow_outcomes)") if row[1] not in SHADOW_KEYS]
        shadow = ", ".join(f"sh.{c} AS {er.E1_PREFIX}{c}" for c in columns)
        query = (
            f"SELECT s.*, {shadow}, CAST(m.value AS REAL) AS entry_cut FROM signals s "
            "LEFT JOIN shadow_outcomes sh ON sh.source = s.source AND sh.source_symbol = s.source_symbol "
            "AND sh.timeframe = s.timeframe AND sh.id = s.id AND sh.variant = ? "
            "LEFT JOIN meta m ON m.key = ? || s.id "
            "WHERE s.source = ? AND s.source_symbol = ? AND s.timeframe = ? AND s.origin = ? "
            "AND s.decided_at IS NOT NULL AND s.decided_at >= ? AND s.atr IS NOT NULL AND s.atr > 0 "
            "ORDER BY s.signal_time, s.id"
        )
        args = (er.VARIANT, entry_cut_prefix(feed), *feed, ANNOUNCED, started_at)  # type: ignore[misc]
        rows = [dict(row) for row in db.execute(query, args)]
    finally:
        db.close()
    return E1Data(tuple(feed), started_at, rows)  # type: ignore[arg-type]


# --- the evaluation -------------------------------------------------------------------------------------


@dataclass
class E1Result:
    feed: tuple[str, str, str]
    started_at: float
    prereg: dict[str, Any]
    evaluation: dict[str, Any]
    excluded: dict[str, int]
    counted: int
    sample_rows: int
    evaluated_rows: int
    after_last: int
    descriptive: dict[str, Any]
    computed_at: float
    db: str = ""
    nonstandard: list[str] = field(default_factory=list)


def _safe(fn: Callable[[Mapping[str, Any], float], float | None], row: Mapping[str, Any], cost: float) -> float | None:
    try:
        return fn(row, cost)
    except ValueError:
        return None


def _mean(values: Sequence[float]) -> dict[str, Any]:
    return {"n": len(values), "mean": math.fsum(values) / len(values) if values else None}


def _part(rows: Sequence[Mapping[str, Any]], cost: float = er.COST) -> dict[str, Any]:
    """E1 and C0 closed counts and means at ``cost`` (descriptive; a trade without R is counted apart)."""
    out: dict[str, Any] = {"rows": len(rows)}
    for name, net, cls in (("e1", er.e1_net, er.e1_class), ("c0", er.c0_net, er.c0_class)):
        values, unpriced = [], 0
        for row in rows:
            try:
                closed = cls(row) in er.CLOSED
            except ValueError:
                unpriced += 1
                continue
            if closed:
                value = _safe(net, row, cost)
                if value is None:
                    unpriced += 1
                else:
                    values.append(value)
        out[name] = {**_mean(values), "unpriced": unpriced}
    return out


def describe(
    evaluated: Sequence[Mapping[str, Any]],
    sample: Sequence[Mapping[str, Any]],
    counted: Sequence[Mapping[str, Any]],
    prereg: dict[str, Any],
    prereg_dir: Path,
    now: float,
) -> dict[str, Any]:
    """Pre-registration section 10: descriptive only, never part of the rule."""
    kept: dict[str, list[Mapping[str, Any]]] = {reason: [] for reason in er.EXCLUDED}
    for row in counted:
        reason = er.excluded_reason(row)
        if reason is not None:
            kept[reason].append(row)
    e1_rows = [r for r in evaluated if er.e1_class(r) in er.CLOSED]
    c0_closed = [r for r in evaluated if er.c0_class(r) in er.CLOSED]
    by_side = {}
    for side in ("BUY", "SELL"):
        mine = [r for r in evaluated if r.get("side") == side]
        by_side[side] = {
            "e1": _mean([er.e1_net(r, er.COST) for r in mine if er.e1_class(r) in er.CLOSED]),  # type: ignore[misc]
            "c0": _mean([er.c0_net(r, er.COST) for r in mine if er.c0_class(r) in er.CLOSED]),  # type: ignore[misc]
        }
    unpaired: dict[str, int] = {}
    for row in e1_rows:
        cls = er.c0_class(row)
        if cls not in er.CLOSED:
            unpaired[cls] = unpaired.get(cls, 0) + 1
    frozen_at = prereg.get("frozen_at")
    closed_after = None
    if frozen_at is not None:
        moments = [er.close_moment(er.e1_class(r), r.get(f"{er.E1_PREFIX}exit_time")) for r in e1_rows]
        closed_after = sum(1 for m in moments if m is not None and m > float(frozen_at))
    at_freeze = freeze_code_hashes(prereg_dir)
    return {
        "kept_out": {reason: _part(rows) for reason, rows in kept.items()},
        "by_side": by_side,
        "c0_all": {
            "0.30": _mean([er.c0_net(r, er.COST) for r in c0_closed]),  # type: ignore[misc]
            "0.60": _mean([er.c0_net(r, er.STRESS_COST) for r in c0_closed]),  # type: ignore[misc]
        },
        "win": {
            "e1": {"num": sum(1 for r in e1_rows if er.e1_class(r) == "tp"), "den": len(e1_rows)},
            "c0": {"num": sum(1 for r in c0_closed if er.c0_class(r) == "tp"), "den": len(c0_closed)},
        },
        "unpaired": dict(sorted(unpaired.items())),
        "retry_pending": [
            {"id": row_id, "signal_time": t, "age_days": (now - t) / er.DAY} for row_id, t in er.retry_pending(evaluated)
        ],
        "closed_after_freeze": closed_after,
        "after_last": len(sample) - len(evaluated),
        "code": {name: {"now": value, "freeze": at_freeze.get(name)} for name, value in code_hashes_now().items()},
        "software": software(),
    }


def software() -> dict[str, str]:
    """The Python and NumPy versions of the run (description only: NumPy does not promise the same
    default_rng stream across versions, and requirements.txt does not pin it)."""
    return {"python": platform.python_version(), "numpy": str(np.__version__)}


def evaluate_journal(data: E1Data, prereg: dict[str, Any], now: float, prereg_dir: Path | None = None) -> E1Result:
    """Everything the reports show, from the journal copy. Every Refused is raised before any statistic."""
    sample, counts = er.split(data.rows)
    try:
        evaluated = er.evaluated_rows(sample)
        er.check_rows(evaluated)
    except er.BeforeGate as error:
        raise Refused("before_gate", f"{error}; no evaluation before the gate") from None
    except er.NotSettled as error:
        raise Refused("not_settled", f"{error}; run again once their outcomes are final") from None
    except er.BadRow as error:
        raise Refused("bad_row", f"{error}; the trade is never dropped, the run is refused") from None
    evaluation = er.evaluate(sample, computed_at=now, prereg_sha256=prereg["sha256"])
    return E1Result(
        feed=data.feed,
        started_at=data.started_at,
        prereg={k: v for k, v in prereg.items() if k != "json"},
        evaluation=evaluation,
        excluded=counts,
        counted=len(data.rows),
        sample_rows=len(sample),
        evaluated_rows=len(evaluated),
        after_last=len(sample) - len(evaluated),
        descriptive=describe(evaluated, sample, data.rows, prereg, Path(prereg_dir or PREREG_DIR), now),
        computed_at=now,
    )


# --- the reports ----------------------------------------------------------------------------------------


def utc(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    return datetime.fromtimestamp(float(seconds), tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def num(value: Any, digits: int = 3) -> str:
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return "-"
    return f"{value:+.{digits}f}"


def ci(part: Any) -> str:
    if not isinstance(part, dict):
        return "-"
    return f"{num(part.get('mean'))} [{num(part.get('lo'))}, {num(part.get('hi'))}]"


def _mn(block: Mapping[str, Any]) -> str:
    return f"{num(block.get('mean'))} (n={block.get('n', 0)})"


def _rate(w: Mapping[str, Any]) -> str:
    den = int(w.get("den") or 0)
    return f"{w.get('num', 0)}/{den}" + (f" ({100 * int(w.get('num', 0)) / den:.1f}%)" if den else "")


def _table(r: E1Result, labels: Sequence[str], header: Sequence[str]) -> list[str]:
    ev = r.evaluation
    stress = ev.get("stress_0.60") or {}
    n = ev.get("n_closed") or {}
    rows = (("e1", n.get("e1")), ("c0_same", n.get("pairs")), ("diff", n.get("pairs")))
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    for (key, count), label in zip(rows, labels):
        lines.append(f"| {label} | {count} | {ci(ev.get(key))} | {ci(stress.get(key))} |")
    return lines


def _freeze_lines_en(r: E1Result) -> list[str]:
    k = r.descriptive.get("closed_after_freeze")
    n = (r.evaluation.get("n_closed") or {}).get("e1")
    lines = [f"- E1 trades that closed after the freeze: {'-' if k is None else k} of {n}."]
    if k is None:
        lines.append("- Freeze time unknown (the hash file's frozen line could not be read).")
    elif k == 0:
        lines.append("- FROZEN AFTER THE SAMPLE CLOSED: every evaluated trade had closed before the rule was frozen.")
    return lines


def _freeze_lines_mn(r: E1Result) -> list[str]:
    k = r.descriptive.get("closed_after_freeze")
    n = (r.evaluation.get("n_closed") or {}).get("e1")
    lines = [f"- Дүрмийг баталгаажуулсны дараа хаагдсан E1 арилжаа: {'-' if k is None else k} / {n}."]
    if k is None:
        lines.append("- Баталгаажуулсан цаг тодорхойгүй.")
    elif k == 0:
        lines.append("- Дүрмийг үнэлсэн бүх арилжаа хаагдсаны дараа баталгаажуулсан.")
    return lines


def report_en(r: E1Result) -> str:
    ev, d, p = r.evaluation, r.descriptive, r.prereg
    n = ev.get("n_closed") or {}
    passed = bool(ev.get("passed"))
    lines = [
        "# E1 (TP 3.0 × ATR) in shadow: the pre-registered decision",
        "",
        f"Written {utc(r.computed_at)} by backend/scripts/evaluate_e1.py from a read-only copy of the journal. "
        "Simulation on the price feed's candles: not the owner's trades, not broker fills, not financial advice. "
        "E1 is never announced. Nothing here changes the live rule (C0).",
        "",
        f"- Pre-registration: docs/prereg/{PREREG_NAME}.md, SHA-256 `{p.get('sha256')}` "
        f"(json `{p.get('json_sha256')}`; frozen {p.get('frozen') or '-'}).",
        f"- Pre-registration addenda: {', '.join(p.get('addenda') or []) or 'none'}.",
        "- The rule was fixed after part of the data was seen (pre-registration section 11).",
        f"- Journal: {r.db or '-'} (a read-only copy). Feed: {':'.join(r.feed)}. Observation start "
        f"(meta {START_KEY}): {utc(r.started_at)}.",
        f"- Counted rows: {r.counted}; kept out: {sum(r.excluded.values())}; on-time sample: {r.sample_rows}.",
        f"- Evaluated rows: the on-time sample in decision order up to the row of the 101st closed E1 trade, decided "
        f"{utc(ev.get('last_decided'))}. Rows: {r.evaluated_rows}. E1 closed: {n.get('e1')}; pairs: {n.get('pairs')}; "
        f"UTC days: {ev.get('days')}.",
        *_freeze_lines_en(r),
        *([f"- NON-STANDARD PATHS (not the command line's): {', '.join(r.nonstandard)}."] if r.nonstandard else []),
        "",
        f"## Result: {'PASSED' if passed else 'NOT PASSED'}",
        "",
        "Rule (pre-registered): at $0.30, the lower bound of E1's mean net R > 0 AND the lower bound of E1 minus C0 on "
        "the same signals > 0. Mean net R per closed trade, UTC-day cluster bootstrap, 10,000 resamples, seed 20261221, "
        "percentile 95%.",
        "",
        *_table(r, ("E1 mean net R", "C0 on the same signals", "E1 minus C0"), ("", "n", "$0.30 mean [95% interval]", "$0.60 stress")),
        "",
        f"Rule text as computed: {ev.get('rule') or '-'}",
        "",
        "n: E1 rows (closed E1 trades) for E1; pairs (both trades closed) for C0 and the difference. Net R = gross R - "
        "cost / |fill - stop|; ambiguous («Дараалал тодорхойгүй»), open and no-entry trades never enter R. In a pair the "
        "fill and the stop are the same, so the cost cancels in E1 minus C0.",
        "",
        "## Kept out (never pooled)",
        "",
    ]
    for reason, block in d["kept_out"].items():
        lines.append(
            f"- {reason}: {block['rows']} rows; E1 closed n={block['e1']['n']}, mean {num(block['e1']['mean'])}; "
            f"C0 closed n={block['c0']['n']}, mean {num(block['c0']['mean'])} (at $0.30"
            + (f"; without R: E1 {block['e1']['unpriced']}, C0 {block['c0']['unpriced']}" if block['e1']['unpriced'] or block['c0']['unpriced'] else "")
            + ")."
        )  # fmt: skip
    lines += ["", "## Descriptive only", ""]
    for side, block in d["by_side"].items():
        lines.append(f"- {side}: E1 {_mn(block['e1'])}; C0 {_mn(block['c0'])} (at $0.30).")
    c0 = d["c0_all"]
    lines += [
        f"- C0 over all its closed evaluated trades: $0.30 {_mn(c0['0.30'])}; $0.60 {_mn(c0['0.60'])}.",
        f"- Win rates (TP / closed): E1 {_rate(d['win']['e1'])}; C0 {_rate(d['win']['c0'])}.",
        "- E1 rows without a pair, by C0 class: "
        + (", ".join(f"{k} {v}" for k, v in d["unpaired"].items()) or "none") + ".",
        f"- Sample rows decided after the last evaluated row (not evaluated): {d['after_last']}.",
    ]  # fmt: skip
    if d["retry_pending"]:
        lines.append(
            "- Uncertain rows a later M1 retry could still settle (counted as ambiguous): "
            + ", ".join(f"{x['id']} ({x['age_days']:.1f} days old)" for x in d["retry_pending"]) + "."
        )  # fmt: skip
    else:
        lines.append("- Uncertain rows a later M1 retry could still settle: none.")
    for name, h in d["code"].items():
        lines.append(f"- {name} LF SHA-256 at the run `{h['now']}`; at the freeze `{h['freeze'] or '-'}`"
                     + (" (differs: see the addenda)." if h["freeze"] and h["freeze"] != h["now"] else "."))  # fmt: skip
    sw = d.get("software") or {}
    lines.append(f"- Software of the run: Python {sw.get('python', '-')}, NumPy {sw.get('numpy', '-')} (description only).")
    lines += ["", "## What this means", ""]
    if passed:
        lines.append("- Evidence for E1 in this sample only; nothing announced changes; the owner decides.")
    else:
        lines.append(
            "- No edge of E1 over 0 and over C0 was shown in this sample; this is not evidence that E1 is worse. The E1 "
            "question for TP 3.0 × ATR is closed (pre-registration section 8); no subset reopens it."
        )
    lines += ["- Not a guarantee of future results.", ""]
    return "\n".join(lines)


def report_mn(r: E1Result) -> str:
    ev, p = r.evaluation, r.prereg
    n = ev.get("n_closed") or {}
    passed = bool(ev.get("passed"))
    others = {k: v for k, v in r.excluded.items() if k != "late_decided"}
    sw = r.descriptive.get("software") or {}
    lines = [
        "# E1 (TP 3.0 × ATR) ажиглалт: урьдчилан бүртгэсэн шийдвэр",
        "",
        f"{utc(r.computed_at)}-д backend/scripts/evaluate_e1.py журналын зөвхөн уншдаг хуулбараас бичив. Симуляц: үнийн "
        "эх үүсвэрийн лаан дээрх тооцоо, эзэмшигчийн арилжаа биш, брокерын биелэлт биш, санхүүгийн зөвлөгөө биш. E1 хэзээ "
        "ч зарлагдахгүй. Энэ тайлан шууд дүрмийг (C0) өөрчлөхгүй.",
        "",
        f"- Урьдчилсан бүртгэл: docs/prereg/{PREREG_NAME}.md, SHA-256 `{str(p.get('sha256'))[:12]}…`.",
        "- Дүрмийг өгөгдлийн нэг хэсгийг харсны дараа тогтоосон (урьдчилсан бүртгэлийн 11-р хэсэг).",
        f"- Үнэлсэн мөр: цагтаа шийдсэн дохио, шийдсэн дарааллаар, 101 дэх хаагдсан E1 арилжаа хүртэл (сүүлийнх нь "
        f"{utc(ev.get('last_decided'))}-д шийдсэн). Хаагдсан E1: {n.get('e1')}; хос: {n.get('pairs')}; UTC өдөр: "
        f"{ev.get('days')}.",
        *_freeze_lines_mn(r),
        *([f"- Стандарт бус зам (тушаалын мөрийнх биш): {', '.join(r.nonstandard)}."] if r.nonstandard else []),
        "",
        f"## Дүн: {'ТЭНЦСЭН' if passed else 'ТЭНЦЭЭГҮЙ'}",
        "",
        "Дүрэм: $0.30 зардалтай үед E1-ийн нэг хаагдсан арилжааны дундаж цэвэр R-ийн 95% интервалын доод хязгаар 0-ээс "
        "их БА ижил дохион дээрх E1 − C0 зөрүүгийн доод хязгаар 0-ээс их. UTC өдрөөр бүлэглэсэн bootstrap, 10,000 "
        "давталт, seed 20261221.",
        "",
        *_table(r, ("E1 дундаж цэвэр R", "C0 (ижил дохио)", "Зөрүү E1 − C0"), ("", "n", "$0.30 дундаж [95% интервал]", "$0.60 (стресс)")),
        "",
        f"Цагтаа шийдээгүй (60 секундээс хойш) дохио: {r.excluded.get('late_decided', 0)} — тусад нь, холихгүй.",
        "Бусад хассан мөр (холихгүй): " + ", ".join(f"{k} {v}" for k, v in others.items()) + ".",
        f"Ажилласан програм: Python {sw.get('python', '-')}, NumPy {sw.get('numpy', '-')} (тайлбар).",
        "",
        "## Энэ юу гэсэн үг вэ?",
        "",
    ]
    if passed:
        lines.append("- Тэнцсэн ч энэ нь зөвхөн энэ түүврийн нотолгоо. Шууд дүрэм автоматаар өөрчлөгдөхгүй; шийдвэрийг эзэмшигч гаргана.")
    else:
        lines.append(
            "- ТЭНЦЭЭГҮЙ: энэ түүвэрт E1-ийн давуу тал харагдсангүй; энэ нь E1 муу гэсэн нотолгоо биш. TP 3.0 × ATR-ийн "
            "асуулт хаагдлаа: хэсэгчилсэн түүвэр (тал, цаг, зардал, дараагийн өгөгдөл) үүнийг дахин нээхгүй; шинэ санаа "
            "шинэ урьдчилсан бүртгэл, шинэ өгөгдөл шаардана."
        )
    lines += ["- Ирээдүйн үр дүнгийн баталгаа биш.", ""]
    return "\n".join(lines)


# --- the run --------------------------------------------------------------------------------------------


def report_paths(reports_dir: Path, when: float) -> tuple[Path, Path]:
    day = datetime.fromtimestamp(when, tz=timezone.utc).strftime("%Y-%m-%d")
    return reports_dir / f"{day}-e1-decision.md", reports_dir / f"{day}-e1-decision-mn.md"


def _shown(path: Path) -> str:
    """A path as the guard records it: relative to the repo, else only its name (no local path is committed)."""
    try:
        return Path(path).resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return Path(path).name


def shown_db(db_given: str) -> str:
    """``--db`` as the guard and the reports record it: a relative path as typed (forward slashes), an absolute
    one relative to the repo, else only its name, so no local folder is ever committed."""
    path = Path(db_given)
    return _shown(path) if path.is_absolute() else path.as_posix()


def write_guard(guard: Path, content: dict[str, Any]) -> None:
    """Created exclusively: when it exists, this pre-registration was evaluated already (or is being so)."""
    guard.parent.mkdir(parents=True, exist_ok=True)
    try:
        with guard.open("x", encoding="utf-8") as handle:
            json.dump(content, handle, indent=1)
    except FileExistsError:
        raise Refused("already_run", f"{_shown(guard)} exists: the one evaluation was run already") from None


def run(
    db_path: str | Path,
    *,
    prereg_dir: Path | None = None,
    reports_dir: Path | None = None,
    guard: Path | None = None,
    feed: tuple[str, str, str] | None = None,
    clock: Callable[[], float] = time.time,
) -> tuple[E1Result, tuple[Path, Path]]:
    """The one run. The path arguments exist for tests (the command line has none); a path other than the
    standard one is named (by its role) in both reports and the guard."""
    standard = {"prereg_dir": PREREG_DIR, "reports_dir": REPORTS_DIR, "guard": DEFAULT_GUARD}
    chosen = {"prereg_dir": prereg_dir, "reports_dir": reports_dir, "guard": guard}
    nonstandard = [k for k, v in chosen.items() if v is not None and Path(v).resolve() != standard[k].resolve()]
    prereg_dir = prereg_dir or PREREG_DIR
    reports_dir = reports_dir or REPORTS_DIR
    guard = guard or DEFAULT_GUARD
    db_given = str(db_path)
    db_shown = shown_db(db_given)
    prereg = check_prereg(prereg_dir)
    check_code(prereg["json"])
    if guard.exists():
        raise Refused("already_run", f"{_shown(guard)} exists: the one evaluation was run already")
    now = float(clock())
    paths = report_paths(reports_dir, now)
    for path in paths:
        if path.exists():
            raise Refused("report_exists", f"{_shown(path)} exists already")
    # The one-run guard, before the journal is read.
    write_guard(guard, {"state": "running", "started": utc(now), "prereg_sha256": prereg["sha256"], "db": db_shown})
    try:
        source = Path(db_given)
        if not source.is_file():
            raise Refused("no_journal", f"{db_given} does not exist")
        try:
            with tempfile.TemporaryDirectory(prefix="evaluate_e1_") as folder:
                copy = copy_journal(source, Path(folder))
                data = read_journal(copy, feed)
        except (sqlite3.Error, OSError, ValueError) as error:
            # Not a journal (or unreadable): nothing was seen, so the guard is released like any refusal.
            raise Refused("journal_unreadable", f"{db_given} cannot be read as a journal ({error})") from None
        result = evaluate_journal(data, prereg, now, prereg_dir)
    except Refused:
        guard.unlink(missing_ok=True)  # refused before any statistic was computed: nothing was seen
        raise
    result.nonstandard = nonstandard
    result.db = db_shown
    ev = result.evaluation
    guard.write_text(
        json.dumps(
            {
                "state": "evaluated", "started": utc(now), "prereg_sha256": prereg["sha256"], "db": db_shown,
                "feed": list(result.feed), "cut": ev["last_decided"], "passed": bool(ev["passed"]),
                "n_closed": ev["n_closed"], "days": ev["days"], "reports": [_shown(p) for p in paths],
                "nonstandard": nonstandard,
            },
            indent=1,
        ),
        encoding="utf-8",
    )  # fmt: skip
    reports_dir.mkdir(parents=True, exist_ok=True)
    paths[0].write_text(report_en(result), encoding="utf-8")
    paths[1].write_text(report_mn(result), encoding="utf-8")
    return result, paths


def status(
    db_path: str | Path, feed: tuple[str, str, str] | None = None, clock: Callable[[], float] = time.time
) -> dict[str, Any]:
    """Counts and the pre-registration's state only (no statistic, no guard, nothing written).

    ``retry_pending`` lists the rows (the evaluated ones once the gate is reached, else the whole sample) whose E1 or
    C0 outcome is uncertain for a reason a later M1 retry can settle, with their age: the owner runs the one evaluation
    only after the youngest is older than the server's candle window (pre-registration section 9)."""
    source = Path(db_path)
    if not source.is_file():
        raise Refused("no_journal", f"{db_path} does not exist")
    try:
        with tempfile.TemporaryDirectory(prefix="evaluate_e1_status_") as folder:
            data = read_journal(copy_journal(source, Path(folder)), feed)
    except (sqlite3.Error, OSError, ValueError) as error:
        raise Refused("journal_unreadable", f"{db_path} cannot be read as a journal ({error})") from None
    sample, counts = er.split(data.rows)
    now = float(clock())
    try:
        closed = er.closed_count(sample)
        try:
            pending_rows = er.evaluated_rows(sample)
        except er.BeforeGate:
            pending_rows = sample
        retry = [
            {"id": row_id, "signal_time": t, "age_days": round((now - t) / er.DAY, 1)}
            for row_id, t in er.retry_pending(pending_rows)
        ]
    except er.BadRow as error:
        raise Refused("bad_row", str(error)) from None
    return {
        "feed": ":".join(data.feed), "started_at": utc(data.started_at), "counted": len(data.rows),
        "excluded": counts, "sample": len(sample), "closed_e1": closed, "gate": er.GATE, "prereg": ep.status(),
        "retry_pending": retry,
    }  # fmt: skip


def print_hashes(folder: Path | None = None, stream: Any = None) -> None:
    """The lines of the hash file the owner writes at the freeze (then a 'frozen YYYY-MM-DD HH:MM:SS UTC' line)."""
    folder = Path(folder or PREREG_DIR)
    stream = stream or sys.stdout
    now = code_hashes_now()
    stream.write("# SHA-256 per file, LF form (evaluate_e1 --hashes); frozen on the owner's approval.\n")
    stream.write(f"# Code at freeze (LF form): backend/app/core/e1rule.py {ep.lf_sha256(ep.E1RULE_PATH)}\n")
    stream.write(
        f"# Informational (LF form): backend/app/core/simulate.py {now['core/simulate.py']}; "
        f"backend/app/core/shadow.py {now['core/shadow.py']}\n"
    )
    names = [f"{PREREG_NAME}.md", f"{PREREG_NAME}.json"]
    names += sorted(p.name for p in folder.glob(f"{PREREG_NAME}.addendum*") if p.is_file())
    for name in names:
        if (folder / name).is_file():
            stream.write(f"{ep.lf_sha256(folder / name)}  {name}\n")


def _feed(text: str) -> tuple[str, str, str]:
    parts = text.split(":")
    if len(parts) != 3 or not all(parts):
        raise argparse.ArgumentTypeError("feed must be source:symbol:timeframe")
    return parts[0], parts[1], parts[2]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", default=None, help="the journal file (read through a read-only copy)")
    parser.add_argument("--feed", type=_feed, default=None, help="source:symbol:timeframe when several feeds exist")
    parser.add_argument("--status", action="store_true", help="print the counts and the pre-registration's state only")
    parser.add_argument("--hashes", action="store_true", help="print the LF-form lines for the owner's .sha256")
    # No option moves the pre-registration folder, the reports or the one-run guard.
    args = parser.parse_args(argv)
    if args.hashes:
        print_hashes()
        return 0
    if args.db is None:
        parser.error("--db is required (or --hashes)")
    try:
        if args.status:
            print(json.dumps(status(args.db, args.feed), indent=1, ensure_ascii=False))
            return 0
        result, paths = run(args.db, feed=args.feed)
    except Refused as refused:
        print(f"REFUSED ({refused.code}): {refused.message}")
        return 2
    ev = result.evaluation
    n = ev["n_closed"]
    print(f"{'PASSED' if ev['passed'] else 'NOT PASSED'} (evaluated rows decided up to {utc(ev['last_decided'])})")
    print(f"closed: E1 {n['e1']}, pairs {n['pairs']}; days {ev['days']}")
    for key in ("e1", "c0_same", "diff"):
        print(f"{key}: {ci(ev.get(key))}")
    for path in paths:
        print(f"wrote {_shown(path)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
