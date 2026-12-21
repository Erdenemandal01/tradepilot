"""The one evaluation of the S1 pre-registration (docs/prereg/2026-12-10-s1-swing-first.md), offline.

    .venv/Scripts/python -m backend.scripts.evaluate_s1 --db data/signals.db
    .venv/Scripts/python -m backend.scripts.evaluate_s1 --hashes   (LF-form hash lines for the .sha256; nothing else)

Steps, in this order. A refusal exits with code 2.

1. The pre-registration's hash file (docs/prereg/2026-12-10-s1-swing-first.sha256, read as UTF-8 with or
   without a BOM, or as UTF-16 with a BOM): every file it names, the .md, the .json and every addendum
   (``<name>.addendum*``) among them, must have that SHA-256. An addendum enters docs/prereg only together
   with its hash line, in the owner's freeze commit (``--hashes`` prints its LF-form line). Line
   endings are not part of a frozen hash (addendum 1, A2): the bytes as they are, with CRLF turned into LF,
   or with every line ending turned into CRLF. A missing or different hash is refused, and so is code that
   differs from the pre-registration: core/quality.py's frozen constants and span bound, and the SHA-256 of
   core/structure.py (the rule is frozen together with it).
2. A second run is refused: the guard file (docs/prereg/2026-12-10-s1-swing-first.evaluated) is created
   exclusively before the journal is read. A refusal before any statistic is computed (steps 3 to 5)
   removes it again; once the evaluation is computed it stays, also when writing the reports fails. Only
   the owner removes it. The command line has no option to move it or the pre-registration folder.
3. The journal is copied with SQLite's backup from a READ-ONLY connection into a temporary folder, and
   only that copy is read (read-only too). The journal file itself is never written.
4. The forward sample: origin live, decided at or after meta ``selection.S1.started_at``, rules_version 1,
   with a diagnostics row that was not back-filled, ``s1`` not NULL, ``swing_index_complete`` = 1 and no
   late fill without ``entry_from``. Late and replay rows, rows without diagnostics and ineligible rows
   (decided at or after the start) are counted apart, never blended.
5. Before the gate (fewer than 100 closed S1 trades: tp + sl + expired) the run is refused.
6. The evaluation is ``core.quality.evaluate(rows, 0.30)``. When the server froze one (meta
   ``selection.S1.evaluation``), that one is the result: the script re-derives it from the rows as they
   stood at its ``computed_at``, on the journal's own clock (addendum 1, A3: a row counts when its
   diagnostics were computed by then, a trade counts as closed when its outcome was saved by then), and
   reports any difference; nothing is written back. Without a frozen one, the sample is cut at the close
   of the exit candle of the 100th closed S1 trade (exit order) and the result is labelled as computed
   offline.
7. It writes docs/reports/<date>-s1-forward.md and docs/reports/<date>-s1-forward-mn.md. Beside the test, and
   never tested apart, the reports give the evaluated C0 and S1 rows decided before and after each change of
   C0's filters during the sample: the market-hours rule (addendum 2, meta market_hours.calendar_since) and the
   H1 / dispatch filters of commit 3fe75da (addendum 3, ``FILTERS_SINCE``, the server's start at 2026-12-13
   13:39:01 UTC). The rows of both sides are pooled in the test.

Simulation on the feed's candles ("Симуляц"): not the owner's trades, not broker fills, not financial
advice. S1 is never announced, and nothing here changes the live rule.
"""

from __future__ import annotations

import argparse
import codecs
import hashlib
import json
import math
import re
import sqlite3
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from backend.app.core import quality as q
from backend.app.core import structure as st

ROOT = Path(__file__).resolve().parents[2]
PREREG_NAME = "2026-12-10-s1-swing-first"
PREREG_DIR = ROOT / "docs" / "prereg"
REPORTS_DIR = ROOT / "docs" / "reports"
DEFAULT_GUARD = PREREG_DIR / f"{PREREG_NAME}.evaluated"

START_KEY = "selection.S1.started_at"
HOURS_KEY = "market_hours.calendar_since"  # addendum 2: the live filter's calendar rule from this moment
EVALUATION_KEY = "selection.S1.evaluation"
# Addendum 3: C0's filters changed (commit 3fe75da: the H1 candle closed at the top of the hour, the market-hours
# check at dispatch)
# when the server started at 2026-12-13 13:39:01 UTC. No meta key marks it; the split is by decided_at only.
FILTERS_SINCE = 1797169141.0
FILTERS_COMMIT = "3fe75da"
MIN_SCHEMA = 5
FEED_COLUMNS = ("source", "source_symbol", "timeframe")
KEY_COLUMNS = (*FEED_COLUMNS, "id")

# The pre-registration's frozen numbers. The code must agree with them, or the run is refused.
RULES_VERSION = 1
MIN_CLOSED_S1 = 100
PRIMARY_COST = 0.30
STRESS_COST = 0.60
COSTS = (PRIMARY_COST, STRESS_COST)
RESAMPLES = 10_000
SEED = 20261210
SWING_DEF = "A"
SWING_K = 2
DIAG_VERSION = 1
SPAN_SECONDS = 86_400
LATE_FILL_TOLERANCE = 60

BAR = 900
CLOSED_CLASSES = ("tp", "sl", "expired")
TOLERANCE = 1e-9


class Refused(Exception):
    """The run stops here and changes nothing (exit code 2)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


# --- the pre-registration ---------------------------------------------------------------------------------

_HASH_LINE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(\S.*)$")
_SHA = re.compile(r"^[0-9a-f]{64}$")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def content_hashes(path: Path) -> dict[str, str]:
    """The SHA-256 of a file's text in its three line-ending forms (addendum 1, A2): the bytes as they are,
    every CRLF turned into LF, and every line ending turned into CRLF. Git (core.autocrlf) may check a file
    out either way; any other byte change gives other hashes."""
    data = path.read_bytes()
    lf = data.replace(b"\r\n", b"\n")
    return {
        "raw": hashlib.sha256(data).hexdigest(),
        "lf": hashlib.sha256(lf).hexdigest(),
        "crlf": hashlib.sha256(lf.replace(b"\n", b"\r\n")).hexdigest(),
    }


def file_matches(path: Path, expected: str) -> bool:
    return expected.lower() in content_hashes(path).values()


def _structure_hash(json_path: Path) -> str:
    """The core/structure.py SHA-256 the pre-registration froze (.json ``frozen_rule.structure_py_sha256``)."""
    try:
        data = json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise Refused("prereg_unreadable", f"{json_path.name} cannot be read ({error})") from None
    value = _dig(data, ("frozen_rule", "structure_py_sha256"))
    if not isinstance(value, str) or not _SHA.match(value.lower()):
        raise Refused("prereg_unreadable", f"{json_path.name} has no frozen_rule.structure_py_sha256")
    return value.lower()


def read_hash_file(path: Path) -> str:
    """The hash file's text: UTF-8 with or without a BOM, or UTF-16 with a BOM (Windows PowerShell 5.1's ``>``),
    as journal._read_prereg_sha, ledger.check_prereg and volcone_log read theirs."""
    raw = path.read_bytes()
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return raw.decode("utf-16")
    return raw.decode("utf-8-sig")


def check_prereg(prereg_dir: Path, name: str = PREREG_NAME) -> dict[str, Any]:
    """Every file the hash file names has that SHA-256 (in any line-ending form); the .md, the .json and
    every addendum present (``<name>.addendum*``) must be named. Lines starting with '#' are comments."""
    sums = prereg_dir / f"{name}.sha256"
    if not sums.is_file():
        raise Refused("prereg_hash_missing", f"{sums.name} is missing: the pre-registration is not frozen")
    try:
        text = read_hash_file(sums)
    except (OSError, ValueError) as error:
        raise Refused("prereg_hash_unreadable", f"{sums.name} cannot be read as UTF-8 or UTF-16 text ({error})") from None
    files: dict[str, str] = {}
    frozen: str | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = _HASH_LINE.match(line)
        if match:
            files[Path(match.group(2).strip()).name] = match.group(1).lower()
        elif line.lower().startswith("frozen"):
            frozen = line[len("frozen") :].strip() or None
        else:
            raise Refused("prereg_hash_unreadable", f"{sums.name}: a line is neither '<sha256>  <file>' nor 'frozen ...'")
    md, js = f"{name}.md", f"{name}.json"
    addenda = sorted(p.name for p in prereg_dir.glob(f"{name}.addendum*") if p.is_file())
    for needed in (md, js, *addenda):
        if needed not in files:
            raise Refused("prereg_hash_incomplete", f"{sums.name} names no hash for {needed}")
    for file_name, expected in files.items():
        path = prereg_dir / file_name
        if not path.is_file():
            raise Refused("prereg_file_missing", f"{file_name} is named in {sums.name} but missing")
        if not file_matches(path, expected):
            got = content_hashes(path)["raw"]
            raise Refused("prereg_changed", f"{file_name} has SHA-256 {got}; {sums.name} says {expected}")
    return {
        "sha256": files[md],
        "json_sha256": files[js],
        "frozen": frozen,
        "files": dict(sorted(files.items())),
        "addenda": addenda,
        "structure_sha256": _structure_hash(prereg_dir / js),
    }


STRUCTURE_PATH = Path(st.__file__).resolve()  # the module core.quality actually uses


def check_code(structure_sha256: str | None = None, structure_path: Path | None = None) -> None:
    """The code must be the pre-registered code: core/quality.py's frozen constants and span bound, and
    core/structure.py's SHA-256 (any line-ending form; ``structure_sha256`` defaults to the real .json's)."""
    expected_structure = structure_sha256 or _structure_hash(PREREG_DIR / f"{PREREG_NAME}.json")
    path = structure_path or STRUCTURE_PATH
    expected = {
        "PREREG_NAME": PREREG_NAME,
        "MIN_CLOSED_S1": MIN_CLOSED_S1,
        "RESAMPLES": RESAMPLES,
        "SEED": SEED,
        "SWING_DEF": SWING_DEF,
        "SWING_K": SWING_K,
        "DIAG_VERSION": DIAG_VERSION,
        "LATE_FILL_TOLERANCE": LATE_FILL_TOLERANCE,
    }
    wrong = [f"{k} = {getattr(q, k, None)!r} (pre-registered {v!r})" for k, v in expected.items() if getattr(q, k, None) != v]
    costs = tuple(float(c) for c in getattr(q, "COSTS", ()))
    if costs != COSTS:
        wrong.append(f"COSTS = {costs!r} (pre-registered {COSTS!r})")
    since = 1_800_000_000
    if not q.index_complete(since + SPAN_SECONDS - 0.001, since) or q.index_complete(float(since + SPAN_SECONDS), since):
        wrong.append(f"index_complete is not the strict {SPAN_SECONDS} s bound on decided_at - since")
    if not path.is_file() or not file_matches(path, expected_structure):
        got = content_hashes(path)["raw"] if path.is_file() else "missing"
        wrong.append(f"core/structure.py has SHA-256 {got} (pre-registered {expected_structure}, any line endings)")
    if wrong:
        raise Refused("code_differs_from_prereg", "; ".join(wrong))


# --- the journal copy -------------------------------------------------------------------------------------


def _read_only_uri(path: Path) -> str:
    return f"{path.resolve().as_uri()}?mode=ro"


def copy_journal(source: Path, folder: Path) -> Path:
    """A consistent copy (SQLite backup) made from a read-only connection: the journal is never written."""
    if not source.is_file():
        raise Refused("no_journal", f"{source} does not exist")
    target = folder / "signals-copy.db"
    reader = sqlite3.connect(_read_only_uri(source), uri=True)
    try:
        writer = sqlite3.connect(str(target))
        try:
            reader.backup(writer)
        finally:
            writer.close()
    finally:
        reader.close()
    return target


@dataclass
class JournalData:
    feed: tuple[str, str, str]
    started_at: float
    rows: list[dict[str, Any]]
    frozen: dict[str, Any] | None
    diag_columns: tuple[str, ...]
    hours_since: float | None = None  # addendum 2: meta market_hours.calendar_since, when written


def read_journal(path: Path, feed: tuple[str, str, str] | None = None) -> JournalData:
    """The rows of one feed (signals LEFT JOIN signal_diagnostics) and the meta keys, from the copy."""
    db = sqlite3.connect(_read_only_uri(path), uri=True)
    db.row_factory = sqlite3.Row
    try:
        version = int(db.execute("PRAGMA user_version").fetchone()[0])
        if version < MIN_SCHEMA:
            raise Refused("schema", f"the journal has schema {version}; S1 needs schema {MIN_SCHEMA} or later")
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        for needed in ("signals", "signal_diagnostics", "meta"):
            if needed not in tables:
                raise Refused("schema", f"the journal has no table {needed}")
        meta = {str(k): str(v) for k, v in db.execute("SELECT key, value FROM meta")}
        if START_KEY not in meta:
            raise Refused("no_start", f"meta {START_KEY} is missing: the forward sample has not started")
        started_at = float(meta[START_KEY])
        frozen = None
        if EVALUATION_KEY in meta:
            try:
                frozen = json.loads(meta[EVALUATION_KEY])
            except ValueError as error:
                raise Refused("frozen_unreadable", f"meta {EVALUATION_KEY} is not JSON ({error})") from None
            if not isinstance(frozen, dict):
                raise Refused("frozen_unreadable", f"meta {EVALUATION_KEY} is not a JSON object")
        feeds = [
            tuple(row)
            for row in db.execute(
                "SELECT DISTINCT source, source_symbol, timeframe FROM signals WHERE origin = 'live' AND decided_at >= ? "
                "ORDER BY source, source_symbol, timeframe",
                (started_at,),
            )
        ]
        if feed is None:
            if len(feeds) > 1:
                names = ", ".join(":".join(f) for f in feeds)
                raise Refused("several_feeds", f"live rows of several feeds after the start ({names}); name one with --feed")
            if not feeds:
                raise Refused("before_gate", "no live row was decided after the start")
            feed = feeds[0]  # type: ignore[assignment]
        signal_columns = {row[1] for row in db.execute("PRAGMA table_info(signals)")}
        diag_columns = tuple(row[1] for row in db.execute("PRAGMA table_info(signal_diagnostics)") if row[1] not in KEY_COLUMNS)
        picked = ", ".join(f"d.{c} AS {'diag_' + c if c in signal_columns else c}" for c in diag_columns)
        join = " AND ".join(f"d.{c} = s.{c}" for c in KEY_COLUMNS)
        query = (
            f"SELECT s.*, {picked}, d.id IS NOT NULL AS has_diag FROM signals s "
            f"LEFT JOIN signal_diagnostics d ON {join} "
            "WHERE s.source = ? AND s.source_symbol = ? AND s.timeframe = ? ORDER BY s.signal_time, s.id"
        )
        rows = [dict(row) for row in db.execute(query, tuple(feed))]  # type: ignore[arg-type]
    finally:
        db.close()
    hours_since = float(meta[HOURS_KEY]) if HOURS_KEY in meta else None
    return JournalData(tuple(feed), started_at, rows, frozen, diag_columns, hours_since)  # type: ignore[arg-type]


# --- the samples ------------------------------------------------------------------------------------------


def outcome_class(row: dict[str, Any]) -> str:
    return q.outcome_class(row.get("state"), row.get("exit_reason"))


def is_closed(row: dict[str, Any]) -> bool:
    return outcome_class(row) in CLOSED_CLASSES


def is_s1(row: dict[str, Any]) -> bool:
    return row.get("s1") is not None and int(row["s1"]) == 1


def late_fill_without_fix(row: dict[str, Any]) -> bool:
    """A late decided live or late row whose outcome did not start at decided_at (written before the fix)."""
    decided = row.get("decided_at")
    if row.get("origin") not in ("live", "late") or decided is None:
        return False
    return float(decided) - float(row["signal_time"]) > LATE_FILL_TOLERANCE and row.get("entry_from") is None


@dataclass
class Sample:
    forward: list[dict[str, Any]]
    pre_start: list[dict[str, Any]]
    excluded: dict[str, int] = field(default_factory=dict)
    ineligible: dict[str, int] = field(default_factory=dict)


def _reason(row: dict[str, Any]) -> str:
    for name in ("s1_reason", "swing_reason", "ineligible_reason", "swing_incomplete_reason"):
        if row.get(name):
            return str(row[name])
    return "unknown" if row.get("s1") is None else "index_incomplete"


def build_sample(rows: Iterable[dict[str, Any]], started_at: float) -> Sample:
    """The forward sample and what is kept out of it, by reason (late and replay rows never enter). The
    pre-start block is the server's (journal.split_samples): live rows with diagnostics and s1 known,
    decided before the start, not filled before the late-fill fix (descriptive only)."""
    sample = Sample(
        [], [],
        {"late": 0, "replay": 0, "no_diag": 0, "index_incomplete": 0, "pre_fix_late_fill": 0, "other_rules": 0, "backfilled": 0},
    )
    for row in rows:
        decided = row.get("decided_at")
        after = decided is not None and float(decided) >= started_at
        origin = row.get("origin")
        if not after:
            if origin == "live" and row.get("has_diag") and row.get("s1") is not None and not late_fill_without_fix(row):
                sample.pre_start.append(row)
            continue
        if origin == "late":
            sample.excluded["late"] += 1
        elif origin == "replay":
            sample.excluded["replay"] += 1
        elif origin != "live":
            sample.excluded["other_origin"] = sample.excluded.get("other_origin", 0) + 1
        elif int(row["rules_version"]) != RULES_VERSION:
            sample.excluded["other_rules"] += 1
        elif not row.get("has_diag"):
            sample.excluded["no_diag"] += 1
        elif row.get("backfilled"):
            sample.excluded["backfilled"] += 1  # back-filled diagnostics never enter the forward sample
        elif row.get("s1") is None or ("swing_index_complete" in row and row.get("swing_index_complete") != 1):
            sample.excluded["index_incomplete"] += 1
            reason = _reason(row)
            sample.ineligible[reason] = sample.ineligible.get(reason, 0) + 1
        elif late_fill_without_fix(row):
            sample.excluded["pre_fix_late_fill"] += 1
        else:
            sample.forward.append(row)
    return sample


def close_moment(row: dict[str, Any]) -> float | None:
    """When a closed trade's exit was known: the close of its exit candle (a time exit's exit_time is that close)."""
    cls = outcome_class(row)
    exit_time = row.get("exit_time")
    if cls not in CLOSED_CLASSES or exit_time is None:
        return None
    if cls == "expired":
        return float(exit_time)
    return float((int(exit_time) // BAR) * BAR + BAR)


def closed_s1(rows: Iterable[dict[str, Any]]) -> int:
    return sum(1 for row in rows if is_s1(row) and is_closed(row))


def offline_cut(forward: Sequence[dict[str, Any]]) -> float:
    """The close of the exit candle of the 100th closed S1 trade, in exit order."""
    moments = sorted(m for m in (close_moment(r) for r in forward if is_s1(r)) if m is not None)
    if len(moments) < MIN_CLOSED_S1:
        raise Refused("before_gate", f"{len(moments)} / {MIN_CLOSED_S1} closed S1 trades with an exit time")
    return moments[MIN_CLOSED_S1 - 1]


def at_cut(rows: Iterable[dict[str, Any]], cut: float) -> list[dict[str, Any]]:
    """The rows as they stood at ``cut``: decided by then; a trade closed later counts as still open."""
    out = []
    for row in rows:
        if float(row["decided_at"]) > cut:
            continue
        moment = close_moment(row)
        if moment is not None and moment > cut:
            row = _not_closed(row)
        out.append(row)
    return out


def _not_closed(row: dict[str, Any]) -> dict[str, Any]:
    return {**row, "state": "open", "exit_reason": None, "exit_price": None, "exit_time": None, "gross_r": None, "net_r": None}


def _finite(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def at_freeze(rows: Iterable[dict[str, Any]], computed_at: float) -> tuple[list[dict[str, Any]], list[str]]:
    """The rows as the server saw them when it froze its evaluation, on the journal's own clock (the clock of
    ``computed_at``; addendum 1, A3): a row counts when its diagnostics row was computed by then (else its
    decided_at), a trade counts as closed when its outcome was saved by then (``outcome_at``; else the close
    of its exit candle). Also the ids of closed rows saved after ``computed_at`` although their exit candle
    had closed before it (settled later after an M1 retry, or repriced after a change of the cost setting)."""
    out, saved_late = [], []
    for row in rows:
        recorded = _finite(row.get("computed_at"))
        if recorded is None:
            recorded = _finite(row.get("decided_at"))
        if recorded is None or recorded > computed_at:
            continue
        moment = close_moment(row)
        if moment is not None:
            saved = _finite(row.get("outcome_at"))
            if saved is not None and saved > computed_at:
                if moment <= computed_at:
                    saved_late.append(str(row["id"]))
                row = _not_closed(row)
            elif saved is None and moment > computed_at:
                row = _not_closed(row)
        out.append(row)
    return out, saved_late


# --- the evaluation ---------------------------------------------------------------------------------------


def _dig(data: Any, path: Sequence[str]) -> Any:
    for key in path:
        if not isinstance(data, dict) or key not in data:
            return None
        data = data[key]
    return data


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b or a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        if not (math.isfinite(a) and math.isfinite(b)):
            return a == b
        return math.isclose(float(a), float(b), rel_tol=TOLERANCE, abs_tol=TOLERANCE)
    return a == b


COMPARED = (
    ("cost",), ("days",), ("n_closed", "c0"), ("n_closed", "s1"), ("passed",),
    *((part, f) for part in ("c0", "s1", "s1_per_opportunity", "diff") for f in ("mean", "lo", "hi")),
    *(("stress_0.60", part, f) for part in ("c0", "s1", "diff") for f in ("mean", "lo", "hi")),
)  # fmt: skip


def differences(frozen: dict[str, Any], derived: dict[str, Any]) -> list[str]:
    """Where the re-derived evaluation differs from the frozen one (each named, never hidden)."""
    found = []
    for path in COMPARED:
        a, b = _dig(frozen, path), _dig(derived, path)
        if not _same(a, b):
            found.append(f"{'.'.join(path)}: frozen {a!r}, re-derived {b!r}")
    return found


def _stats(rows: list[dict[str, Any]], opportunities: int) -> dict[str, Any]:
    stats = q.variant_stats(rows, opportunities, COSTS)
    return stats.to_dict() if hasattr(stats, "to_dict") else dict(stats)


@dataclass
class Result:
    feed: tuple[str, str, str]
    started_at: float
    prereg: dict[str, Any]
    cut: float
    cut_source: str  # "frozen" (the server's computed_at) or "offline" (the 100th S1 close)
    evaluation: dict[str, Any]  # the result: the frozen one when it exists
    derived: dict[str, Any]
    frozen: dict[str, Any] | None
    differences: list[str]
    stats: dict[str, dict[str, Any]]
    excluded: dict[str, int]
    ineligible: dict[str, int]
    forward_rows: int
    rows_at_cut: int
    after_cut: int
    pre_start: dict[str, Any] | None
    single_run: dict[str, Any] | None
    computed_at: float
    notes: list[str] = field(default_factory=list)  # causes of a re-derivation difference the script can name
    nonstandard: list[str] = field(default_factory=list)  # paths other than the standard ones (tests only)
    hours: dict[str, Any] | None = None  # addendum 2: the evaluated rows decided before / after the hours change
    filters: dict[str, Any] | None = None  # addendum 3: the same around the C0 filter change of commit 3fe75da


def _variant_rows(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    return {
        "c0": rows,
        "s1": [r for r in rows if is_s1(r)],
        "skipped": [r for r in rows if r.get("s1") is not None and int(r["s1"]) == 0],
    }


def _stats_block(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    parts = _variant_rows(rows)
    return {name: _stats(part, len(rows)) for name, part in parts.items()}


def _single_run(rows: list[dict[str, Any]], diag_columns: Sequence[str]) -> dict[str, Any] | None:
    """The pre-registered sensitivity: rows whose swing started after this process's first close (descriptive)."""
    if "run_first_close" not in diag_columns:
        return None
    chosen = [
        r for r in rows
        if r.get("run_first_close") is not None and r.get("swing_since") is not None
        and float(r["swing_since"]) > float(r["run_first_close"])
    ]  # fmt: skip
    block: dict[str, Any] = {"rows": len(chosen), "stats": _stats_block(chosen), "bootstrap": None}
    if closed_s1(chosen) >= 2 and sum(1 for r in chosen if is_closed(r)) >= 2:
        block["bootstrap"] = q.day_cluster_bootstrap(chosen, PRIMARY_COST, resamples=RESAMPLES, seed=SEED)
    return block


def evaluate_journal(data: JournalData, prereg: dict[str, Any], now: float) -> Result:
    """Everything the report shows, from the journal copy. Every Refused is raised before any statistic
    is computed (the guard is released then)."""
    sample = build_sample(data.rows, data.started_at)
    n = closed_s1(sample.forward)
    if n < MIN_CLOSED_S1:
        raise Refused("before_gate", f"{n} / {MIN_CLOSED_S1} closed S1 trades in the forward sample; no evaluation before the gate")
    notes: list[str] = []
    if data.frozen is not None:
        computed = data.frozen.get("computed_at")
        if not isinstance(computed, (int, float)) or isinstance(computed, bool) or not math.isfinite(computed):
            raise Refused("frozen_unreadable", f"meta {EVALUATION_KEY} has no computed_at")
        cut, cut_source = float(computed), "frozen"
        rows, saved_late = at_freeze(sample.forward, cut)
        if saved_late:
            notes.append(
                f"{len(saved_late)} closed row(s) had their outcome saved after computed_at although their exit candle "
                f"had closed before it (settled later after an M1 retry, or repriced after a change of the cost setting); "
                f"they count as not closed at the freeze: {', '.join(saved_late[:20])}{' ...' if len(saved_late) > 20 else ''}"
            )
        if sample.excluded.get("other_rules"):
            notes.append(
                f"{sample.excluded['other_rules']} live row(s) of another rules_version were decided after the start; the "
                "pre-registration (section 5) leaves them out, the server's own sample does not filter on rules_version"
            )
    else:
        cut, cut_source = offline_cut(sample.forward), "offline"
        rows = at_cut(sample.forward, cut)
    derived = q.evaluate(rows, PRIMARY_COST, computed_at=now, prereg_sha256=prereg["sha256"])
    found = differences(data.frozen, derived) if data.frozen is not None else []
    if data.frozen is not None and data.frozen.get("prereg_sha256") != prereg["sha256"]:
        found.append(f"prereg_sha256: frozen {data.frozen.get('prereg_sha256')!r}, hash file {prereg['sha256']!r}")
    pre_start = None
    if sample.pre_start:
        pre_start = {"rows": len(sample.pre_start), "stats": _stats_block(sample.pre_start)}
    return Result(
        feed=data.feed,
        started_at=data.started_at,
        prereg=prereg,
        cut=cut,
        cut_source=cut_source,
        evaluation=data.frozen if data.frozen is not None else derived,
        derived=derived,
        frozen=data.frozen,
        differences=found,
        stats=_stats_block(rows),
        excluded=dict(sample.excluded),
        ineligible=dict(sorted(sample.ineligible.items())),
        forward_rows=len(sample.forward),
        rows_at_cut=len(rows),
        after_cut=len(sample.forward) - len(rows),
        pre_start=pre_start,
        single_run=_single_run(rows, data.diag_columns),
        computed_at=now,
        notes=notes,
        hours=hours_split(rows, data.hours_since),
        filters=filters_split(rows, FILTERS_SINCE),
    )


def hours_split(rows: list[dict[str, Any]], since: float | None) -> dict[str, Any] | None:
    """Addendum 2 (descriptive, never a test): the evaluated rows decided before and after the live filter's
    change of market-hours rule (meta market_hours.calendar_since), C0 and S1 counts each."""
    if since is None:
        return None
    before = [row for row in rows if float(row.get("decided_at") or 0) < since]
    after = [row for row in rows if float(row.get("decided_at") or 0) >= since]
    return {
        "since": since,
        "before": {"c0": len(before), "s1": sum(1 for row in before if is_s1(row))},
        "after": {"c0": len(after), "s1": sum(1 for row in after if is_s1(row))},
    }


def _hours_line(r: Result) -> list[str]:
    if r.hours is None:
        return ["- Market-hours rule (addendum 2): no change recorded in this journal (meta market_hours.calendar_since)."]
    h = r.hours
    return [
        f"- Market-hours rule (addendum 2): `pricecheck.probably_closed` before {utc(h['since'])}, "
        f"`core.sessions.calendar_closed` from it. Evaluated rows before / after: C0 {h['before']['c0']} / "
        f"{h['after']['c0']}, S1 {h['before']['s1']} / {h['after']['s1']} (descriptive, pooled in the test)."
    ]


def _hours_line_mn(r: Result) -> list[str]:
    if r.hours is None:
        return ["- Зах зээлийн цагийн дүрэм (addendum 2): энэ журналд өөрчлөлт бүртгэгдээгүй."]
    h = r.hours
    return [
        f"- Зах зээлийн цагийн дүрэм (addendum 2): {utc(h['since'])} хүртэл `pricecheck.probably_closed`, түүнээс хойш "
        f"`core.sessions.calendar_closed`. Үнэлсэн мөр өмнө / дараа: C0 {h['before']['c0']} / {h['after']['c0']}, "
        f"S1 {h['before']['s1']} / {h['after']['s1']} (тайлбар; тестэд нийлүүлж тооцно)."
    ]


def filters_split(rows: list[dict[str, Any]], since: float | None) -> dict[str, Any] | None:
    """Addendum 3 (descriptive, never a test): the evaluated rows decided before and after the C0 filter change
    of commit 3fe75da reached the server (``FILTERS_SINCE``), C0 and S1 counts each."""
    split = hours_split(rows, since)
    return None if split is None else {**split, "commit": FILTERS_COMMIT}


def _seconds(seconds: float) -> str:
    return datetime.fromtimestamp(float(seconds), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _filters_line(r: Result) -> list[str]:
    if r.filters is None:
        return []
    f = r.filters
    return [
        f"- C0 filter change (addendum 3, commit {f['commit']}: the H1 candle closed at the top of the hour, the "
        f"market-hours check at dispatch), on the server from {_seconds(f['since'])}. Evaluated rows before / after: C0 {f['before']['c0']} / "
        f"{f['after']['c0']}, S1 {f['before']['s1']} / {f['after']['s1']} (descriptive, pooled in the test, never "
        "tested apart)."
    ]


def _filters_line_mn(r: Result) -> list[str]:
    if r.filters is None:
        return []
    f = r.filters
    return [
        f"- C0-ийн шүүлтүүрийн өөрчлөлт (addendum 3, commit {f['commit']}: цагийн эхэнд хаагдсан H1 лаа, илгээх мөчийн зах "
        f"зээлийн цагийн шалгалт) {_seconds(f['since'])}-д серверт орсон. Үнэлсэн мөр өмнө / дараа: C0 "
        f"{f['before']['c0']} / {f['after']['c0']}, S1 {f['before']['s1']} / {f['after']['s1']} (тайлбар; тестэд "
        "нийлүүлж тооцно, тусад нь шалгахгүй)."
    ]


# --- the reports ------------------------------------------------------------------------------------------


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


def win(stats: dict[str, Any]) -> str:
    w = stats.get("win") or {}
    den = w.get("den") or 0
    rate = w.get("rate")
    shown = "-" if rate is None else f"{100 * rate:.1f}%"
    return f"{w.get('num', 0)}/{den} ({shown})"


def _cost_key(cost: float) -> str:
    return f"{cost:.2f}"


def _by_cost(stats: dict[str, Any], name: str, cost: float) -> Any:
    block = stats.get(name) or {}
    return block.get(_cost_key(cost))


def _stats_lines(stats: dict[str, dict[str, Any]], labels: dict[str, str], header: Sequence[str]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    for name, label in labels.items():
        s = stats.get(name)
        if s is None:
            continue
        lines.append(
            "| " + " | ".join([
                label, str(s.get("opportunities")), str(s.get("selected")), str(s.get("entered")), str(s.get("tp")),
                str(s.get("sl")), str(s.get("expired")), str(s.get("no_entry")), str(s.get("open")), str(s.get("ambiguous")),
                win(s), num(_by_cost(s, "avg_net_r", PRIMARY_COST)), num(_by_cost(s, "avg_net_r", STRESS_COST)),
                num(_by_cost(s, "max_drawdown_r", PRIMARY_COST), 2),
            ]) + " |"
        )  # fmt: skip
    return lines


EN_LABELS = {"c0": "Current rule (C0)", "s1": "First signal after the swing (S1)", "skipped": "Skipped (C0 minus S1)"}
MN_LABELS = {"c0": "Одоогийн дүрэм (C0)", "s1": "Swing-ийн эхний дохио (S1)", "skipped": "Алгассан дохио"}
EN_HEADER = (
    "", "Opportunities", "Selected", "Entered", "TP", "SL", "Expired", "No entry", "Open", "Ambiguous", "Win rate",
    "Avg net R ($0.30)", "Avg net R ($0.60)", "Max drawdown R ($0.30)",
)  # fmt: skip
MN_HEADER = (
    "", "Нийт боломж", "Сонгосон дохио", "Оролт үүссэн", "TP", "SL", "Хугацаа дууссан", "Оролтгүй", "Нээлттэй",
    "Дараалал тодорхойгүй", "Win rate", "Дундаж цэвэр R ($0.30)", "Дундаж цэвэр R ($0.60)", "Хамгийн их уналт R ($0.30)",
)  # fmt: skip


def _evaluation_lines(ev: dict[str, Any], labels: Sequence[tuple[str, str]], header: Sequence[str]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    stress = ev.get("stress_0.60") or {}
    for key, label in labels:
        lines.append(f"| {label} | {ci(ev.get(key))} | {ci(stress.get(key)) if key in stress else '-'} |")
    return lines


def report_en(r: Result) -> str:
    ev = r.evaluation
    passed = bool(ev.get("passed"))
    source = (
        "the server's frozen evaluation (meta selection.S1.evaluation)"
        if r.cut_source == "frozen"
        else "computed offline by this script (the server had frozen none); the sample is cut at the close of the "
        "exit candle of the 100th closed S1 trade"
    )
    lines = [
        "# S1 «Swing-ийн эхний дохио»: the pre-registered forward evaluation",
        "",
        f"Written {utc(r.computed_at)} by backend/scripts/evaluate_s1.py from a read-only copy of the journal. "
        "Simulation on the price feed's candles: not the owner's trades, not broker fills, not financial advice. "
        "S1 is never announced. S1 did not change the live rule (C0); C0's filter changes during the sample are in "
        "addenda 2 and 3.",
        "",
        f"- Pre-registration: docs/prereg/{PREREG_NAME}.md, SHA-256 `{r.prereg['sha256']}` "
        f"(json `{r.prereg['json_sha256']}`; frozen {r.prereg.get('frozen') or '-'}).",
        f"- Feed: {':'.join(r.feed)}. Forward sample start (selection.S1.started_at): {utc(r.started_at)}.",
        f"- Pre-registration addenda: {', '.join(r.prereg.get('addenda') or []) or 'none'}. core/structure.py matches its "
        f"frozen SHA-256 `{r.prereg.get('structure_sha256') or '-'}`.",
        *_hours_line(r),
        *_filters_line(r),
        *([f"- NON-STANDARD PATHS (not the command line's): {'; '.join(r.nonstandard)}."] if r.nonstandard else []),
        f"- Result source: {source}. Cut: {utc(r.cut)}.",
        f"- Forward rows: {r.forward_rows}; at the cut: {r.rows_at_cut}; after the cut (not part of the evaluation): "
        f"{r.after_cut}.",
        f"- Closed trades at the cut: C0 {_dig(ev, ('n_closed', 'c0'))}, S1 {_dig(ev, ('n_closed', 's1'))}; "
        f"UTC days: {ev.get('days')}.",
        "",
        f"## Result: {'PASSED' if passed else 'NOT PASSED'}",
        "",
        "Rule (pre-registered): at $0.30, the lower bound of the S1 mean net R > 0 AND the lower bound of S1 minus C0 > 0. "
        "Mean net R per closed trade, UTC-day cluster bootstrap, 10,000 resamples, seed 20261210, percentile 95%.",
        "",
        *_evaluation_lines(
            ev,
            (("c0", "C0 mean net R"), ("s1", "S1 mean net R"), ("s1_per_opportunity", "S1 net R per C0 opportunity"),
             ("diff", "S1 minus C0")),
            ("", "$0.30 mean [95% interval]", "$0.60 stress"),
        ),
        "",
        f"Rule text as stored: {ev.get('rule') or '-'}",
        "",
    ]  # fmt: skip
    if r.frozen is not None:
        lines += [
            "## Re-derivation check",
            "",
            "Rebuilt as the journal stood at the frozen computed_at, on the journal's own clock (addendum 1, A3): a row "
            "counts when its diagnostics were computed by then, a trade counts as closed when its outcome was saved by then.",
            "",
        ]
        if r.differences:
            lines += ["The re-derivation from the journal copy differs from the frozen evaluation. The frozen one stands:", ""]
            lines += [f"- {d}" for d in r.differences]
        else:
            lines.append("The re-derivation from the journal copy equals the frozen evaluation.")
        if r.notes:
            lines += ["", "Known causes the script can name:", "", *[f"- {n}" for n in r.notes]]
        lines.append("")
    lines += ["## The three groups at the cut", "", *_stats_lines(r.stats, EN_LABELS, EN_HEADER), ""]
    lines += [
        "Win rate = TP / (TP + SL + expired). Ambiguous («Дараалал тодорхойгүй»), open and no-entry trades never enter R.",
        "",
        "## Kept out of the forward sample (rows decided at or after the start; never blended)",
        "",
        *[f"- {k}: {v}" for k, v in r.excluded.items()],
    ]
    if r.ineligible:
        lines += ["", "Ineligible live rows by reason: " + ", ".join(f"{k} {v}" for k, v in r.ineligible.items())]
    lines.append("")
    if r.single_run is not None:
        lines += [
            "## Single-run sensitivity (pre-registered, descriptive only)",
            "",
            f"Rows whose swing started after their process's first close: {r.single_run['rows']}.",
            "",
            *_stats_lines(r.single_run["stats"], EN_LABELS, EN_HEADER),
            "",
        ]
        boot = r.single_run.get("bootstrap")
        if isinstance(boot, dict):
            lines += [f"Bootstrap at $0.30: C0 {ci(boot.get('c0'))}, S1 {ci(boot.get('s1'))}, diff {ci(boot.get('diff'))}.", ""]
    server_single = (r.frozen or {}).get("single_run")
    if isinstance(server_single, dict):
        lines += [
            f"The server's frozen single-run sensitivity (descriptive): C0 {ci(server_single.get('c0'))}, "
            f"S1 {ci(server_single.get('s1'))}, diff {ci(server_single.get('diff'))}.",
            "",
        ]
    if r.pre_start is not None:
        lines += [
            "## Live rows before the start (description, not evidence)",
            "",
            *_stats_lines(r.pre_start["stats"], EN_LABELS, EN_HEADER),
            "",
        ]
    lines += [
        "## What this means",
        "",
        "- One evaluation, frozen once; later rows never change it.",
        "- A PASS is evidence for the hypothesis in this forward sample only. It does not change the live rule or "
        "announce S1; that is the owner's decision.",
        "- Not a guarantee of future results.",
        "",
    ]
    return "\n".join(lines)


def report_mn(r: Result) -> str:
    ev = r.evaluation
    passed = bool(ev.get("passed"))
    source = (
        "серверийн нэг удаа хадгалсан үнэлгээ (meta selection.S1.evaluation)"
        if r.cut_source == "frozen"
        else "энэ скрипт офлайнаар тооцоолсон (сервер хадгалаагүй байсан); түүврийг 100 дахь хаагдсан S1-ийн гарсан "
        "лааны хаалтаар таслав"
    )
    lines = [
        "# S1 «Swing-ийн эхний дохио»: урьдчилан бүртгэсэн урагшаа үнэлгээ",
        "",
        f"{utc(r.computed_at)}-д backend/scripts/evaluate_s1.py журналын зөвхөн уншдаг хуулбараас бичив. "
        "Симуляц: үнийн эх үүсвэрийн лаан дээрх тооцоо, эзэмшигчийн арилжаа биш, брокерын биелэлт биш, санхүүгийн "
        "зөвлөгөө биш. S1 хэзээ ч зарлагдахгүй. S1 шууд дүрмийг (C0) өөрчлөөгүй; түүвэр цуглуулах хугацаанд C0-ийн "
        "шүүлтүүрт орсон өөрчлөлтийг addendum 2, 3-т бичсэн.",
        "",
        f"- Урьдчилсан бүртгэл: docs/prereg/{PREREG_NAME}.md, SHA-256 `{r.prereg['sha256'][:12]}…`.",
        *_hours_line_mn(r),
        *_filters_line_mn(r),
        f"- Эхэлсэн: {utc(r.started_at)}. Дүнгийн эх: {source}. Таслалт: {utc(r.cut)}.",
        f"- Хаагдсан арилжаа (таслалтаар): C0 {_dig(ev, ('n_closed', 'c0'))}, S1 {_dig(ev, ('n_closed', 's1'))}; "
        f"UTC өдөр: {ev.get('days')}.",
        "",
        f"## Дүн: {'ТЭНЦСЭН' if passed else 'ТЭНЦЭЭГҮЙ'}",
        "",
        "Дүрэм: $0.30 зардалтай үед S1-ийн дундаж цэвэр R-ийн 95% интервалын доод хязгаар 0-ээс их БА S1 − C0 "
        "зөрүүгийн доод хязгаар 0-ээс их. UTC өдрөөр бүлэглэсэн bootstrap, 10,000 давталт, seed 20261210.",
        "",
        *_evaluation_lines(
            ev,
            (("c0", "C0 дундаж цэвэр R"), ("s1", "S1 дундаж цэвэр R"), ("s1_per_opportunity", "S1, нэг C0 боломжид"),
             ("diff", "Зөрүү S1 − C0")),
            ("", "$0.30 дундаж [95% интервал]", "$0.60 (стресс)"),
        ),
        "",
    ]  # fmt: skip
    if r.nonstandard:
        lines += [f"Стандарт бус зам (тушаалын мөрийнх биш): {'; '.join(r.nonstandard)}.", ""]
    if r.frozen is not None:
        if r.differences:
            lines += ["Журналаас дахин тооцоолоход хадгалсан үнэлгээнээс зөрөв; хадгалсан нь хүчинтэй:", ""]
            lines += [f"- {d}" for d in r.differences]
        else:
            lines.append("Журналаас дахин тооцоолоход хадгалсан үнэлгээтэй таарав.")
        if r.notes:
            lines += ["", "Скриптийн нэрлэж чадах шалтгаан (англиар):", "", *[f"- {n}" for n in r.notes]]
        lines.append("")
    lines += ["## Гурван бүлэг (таслалтаар)", "", *_stats_lines(r.stats, MN_LABELS, MN_HEADER), ""]
    lines += [
        "Win rate = TP / (TP + SL + хугацаа дууссан). Дараалал тодорхойгүй, нээлттэй, оролтгүй арилжаа R-д орохгүй.",
        "",
        "Урагшаа түүвэрт ороогүй (холихгүй): " + ", ".join(f"{k} {v}" for k, v in r.excluded.items()) + ".",
        "",
        "## Энэ юу гэсэн үг вэ?",
        "",
        "- Үнэлгээ нэг л удаа, хадгалсны дараа өөрчлөгдөхгүй.",
        "- Тэнцсэн ч энэ нь зөвхөн энэ түүврийн нотолгоо. Шууд дүрэм автоматаар өөрчлөгдөхгүй, S1 зарлагдахгүй; "
        "шийдвэрийг эзэмшигч гаргана.",
        "- Ирээдүйн үр дүнгийн баталгаа биш.",
        "",
    ]
    return "\n".join(lines)


# --- the run ----------------------------------------------------------------------------------------------


def report_paths(reports_dir: Path, when: float) -> tuple[Path, Path]:
    day = datetime.fromtimestamp(when, tz=timezone.utc).strftime("%Y-%m-%d")
    return reports_dir / f"{day}-s1-forward.md", reports_dir / f"{day}-s1-forward-mn.md"


def shown_path(path: Path) -> str:
    """A path as the guard records it: relative to the repo, else only its name (no local folder is committed)."""
    try:
        return Path(path).resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return Path(path).name


def shown_db(db_path: str | Path) -> str:
    """``--db`` as the guard records it: a relative path as typed (forward slashes), an absolute one as
    ``shown_path``."""
    path = Path(db_path)
    return shown_path(path) if path.is_absolute() else path.as_posix()


def write_guard(guard: Path, content: dict[str, Any]) -> None:
    """Created exclusively: when it exists, this pre-registration was evaluated already (or is being so)."""
    guard.parent.mkdir(parents=True, exist_ok=True)
    try:
        with guard.open("x", encoding="utf-8") as handle:
            json.dump(content, handle, indent=1)
    except FileExistsError:
        raise Refused("already_run", f"{guard} exists: the one evaluation was run already") from None


def run(
    db_path: Path,
    *,
    prereg_dir: Path | None = None,
    reports_dir: Path | None = None,
    guard: Path | None = None,
    feed: tuple[str, str, str] | None = None,
    clock: Callable[[], float] = time.time,
) -> tuple[Result, tuple[Path, Path]]:
    """The one run. The path arguments exist for tests (the command line has none for the pre-registration
    folder and the guard); a path other than the standard one is named in both reports."""
    standard = {"prereg_dir": PREREG_DIR, "reports_dir": REPORTS_DIR, "guard": DEFAULT_GUARD}
    chosen = {"prereg_dir": prereg_dir, "reports_dir": reports_dir, "guard": guard}
    nonstandard = [f"{k} {v}" for k, v in chosen.items() if v is not None and Path(v).resolve() != standard[k].resolve()]
    prereg_dir = prereg_dir or PREREG_DIR
    reports_dir = reports_dir or REPORTS_DIR
    guard = guard or DEFAULT_GUARD
    prereg = check_prereg(prereg_dir)
    check_code(prereg["structure_sha256"])
    if guard.exists():
        raise Refused("already_run", f"{guard} exists: the one evaluation was run already")
    now = float(clock())
    paths = report_paths(reports_dir, now)
    for path in paths:
        if path.exists():
            raise Refused("report_exists", f"{path} exists already")
    db_shown = shown_db(db_path)
    # The one-run guard, before the journal is read (addendum 1, A4).
    write_guard(guard, {"state": "running", "started": utc(now), "prereg_sha256": prereg["sha256"], "db": db_shown})
    try:
        try:
            with tempfile.TemporaryDirectory(prefix="evaluate_s1_") as folder:
                copy = copy_journal(Path(db_path), Path(folder))
                data = read_journal(copy, feed)
        except (sqlite3.Error, OSError, ValueError) as error:
            # Not a journal (or unreadable): nothing was seen, so the guard is released like any refusal.
            raise Refused("journal_unreadable", f"{db_path} cannot be read as a journal ({error})") from None
        result = evaluate_journal(data, prereg, now)
    except Refused:
        guard.unlink(missing_ok=True)  # refused before any statistic was computed: nothing was seen
        raise
    result.nonstandard = nonstandard
    guard.write_text(
        json.dumps(
            {
                "state": "evaluated", "started": utc(now), "prereg_sha256": prereg["sha256"], "db": db_shown,
                "feed": list(result.feed), "cut_source": result.cut_source, "cut": result.cut,
                "passed": bool(result.evaluation.get("passed")), "reports": [shown_path(p) for p in paths],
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


def _feed(text: str) -> tuple[str, str, str]:
    parts = text.split(":")
    if len(parts) != 3 or not all(parts):
        raise argparse.ArgumentTypeError("feed must be source:symbol:timeframe")
    return parts[0], parts[1], parts[2]


def print_hashes(folder: Path | None = None, stream: Any = None) -> None:
    """The LF-form SHA-256 lines of the .md, the .json and every addendum in ``folder`` (the real folder by
    default), for the owner's freeze of an addendum: add only the line the hash file lacks (the existing .md and
    .json lines are in CRLF form and stay valid). Reads the files only; writes nothing."""
    folder = folder or PREREG_DIR
    stream = stream or sys.stdout
    stream.write("# LF form (evaluate_s1 --hashes); add only the line(s) the hash file lacks, the others stay valid.\n")
    stream.write(
        f"# Code (informational, LF form): backend/app/core/quality.py {content_hashes(Path(q.__file__))['lf']}; "
        f"backend/app/core/structure.py {content_hashes(STRUCTURE_PATH)['lf']}\n"
    )
    names = [f"{PREREG_NAME}.md", f"{PREREG_NAME}.json"]
    names += sorted(p.name for p in folder.glob(f"{PREREG_NAME}.addendum*") if p.is_file())
    for name in names:
        path = folder / name
        if path.is_file():
            stream.write(f"{content_hashes(path)['lf']}  {name}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", type=Path, default=None, help="the journal file (read through a read-only copy)")
    parser.add_argument("--feed", type=_feed, default=None, help="source:symbol:timeframe when several feeds exist")
    parser.add_argument("--hashes", action="store_true", help="print the LF-form SHA-256 lines of the pre-registration's files")
    # No option moves the pre-registration folder or the one-run guard (addendum 1, A4).
    args = parser.parse_args(argv)
    if args.hashes:
        print_hashes()
        return 0
    if args.db is None:
        parser.error("--db is required (or --hashes)")
    try:
        result, paths = run(args.db, feed=args.feed)
    except Refused as refused:
        print(f"REFUSED ({refused.code}): {refused.message}")
        return 2
    ev = result.evaluation
    print(f"{'PASSED' if ev.get('passed') else 'NOT PASSED'} ({result.cut_source}; cut {utc(result.cut)})")
    print(f"closed: C0 {_dig(ev, ('n_closed', 'c0'))}, S1 {_dig(ev, ('n_closed', 's1'))}; days {ev.get('days')}")
    for key in ("c0", "s1", "s1_per_opportunity", "diff"):
        print(f"{key}: {ci(ev.get(key))}")
    for d in result.differences:
        print(f"difference: {d}")
    for path in paths:
        print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
