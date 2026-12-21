"""The E1 decision rule's pre-registration (docs/prereg/2026-12-21-e1-decision.*): its check and its state.

- ``check(prereg_dir)``: the hash file ``<name>.sha256`` (UTF-8 with or without a BOM, or UTF-16 with a BOM, as
  Windows PowerShell 5.1 writes it) must name the .md, the .json and every ``<name>.addendum*`` with a SHA-256
  each has in one of its line-ending forms (as is, CRLF turned into LF, every line ending as CRLF: the S1
  pre-registration's addendum 1, A2). Lines starting with '#' are comments; ``frozen <time>`` is the freeze.
- ``code_problems(json)``: the code must be the pre-registered code: core/e1rule.py's constants equal the
  .json's numbers, its file has the .json's ``code.e1rule_py_sha256`` (any line-ending form), core/shadow.py's
  E1 is TP 3.0 x ATR, SL 1.5 x ATR (by value), and the on-time bound equals quality.LATE_FILL_TOLERANCE.
- ``guard_state`` / ``status``: what the page shows: draft (no .sha256 yet, the owner has not frozen the text),
  frozen, or changed (a .sha256 exists but the check or the code fails); and whether the one evaluation ran
  (the guard ``<name>.evaluated`` that backend/scripts/evaluate_e1.py creates exclusively).

The check lives here, not in backend/scripts (no app module imports a script), as ledger.check_prereg and
volcone_log do. Nothing here writes a file. The server reads the folder of the checkout it runs from.
"""

from __future__ import annotations

import codecs
import hashlib
import json
import math
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.app.core import e1rule as er
from backend.app.core import quality as qa
from backend.app.core import shadow as shd

PREREG_NAME = er.PREREG_NAME
PREREG_DIR = Path(__file__).resolve().parents[2] / "docs" / "prereg"
E1RULE_PATH = Path(er.__file__).resolve()
GUARD_SUFFIX = ".evaluated"
RULE_FEED = ("binance", "XAUUSDT", "M15")  # pre-registration section 3: the server's one feed; another never enters

DRAFT, FROZEN, CHANGED = "draft", "frozen", "changed"
STATES = (DRAFT, FROZEN, CHANGED)

_HASH_LINE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(\S.*)$")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_FROZEN_FORMATS = ("%Y-%m-%d %H:%M:%S UTC", "%Y-%m-%d %H:%M UTC", "%Y-%m-%d")


def content_hashes(path: Path) -> dict[str, str]:
    """The SHA-256 of a file in its three line-ending forms: as it is, CRLF turned into LF, and every line
    ending turned into CRLF."""
    data = Path(path).read_bytes()
    lf = data.replace(b"\r\n", b"\n")
    return {
        "raw": hashlib.sha256(data).hexdigest(),
        "lf": hashlib.sha256(lf).hexdigest(),
        "crlf": hashlib.sha256(lf.replace(b"\n", b"\r\n")).hexdigest(),
    }


def lf_sha256(path: Path) -> str:
    return content_hashes(path)["lf"]


def read_hash_file(path: Path) -> str:
    """The text of a hash file: UTF-8 with or without a BOM, or UTF-16 with a BOM. Raises OSError or
    ValueError (UnicodeError) when it cannot be read."""
    raw = Path(path).read_bytes()
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return raw.decode("utf-16")
    return raw.decode("utf-8-sig")


def frozen_time(text: str | None) -> float | None:
    """UTC seconds of a ``frozen`` line's value (``%Y-%m-%d %H:%M:%S UTC``, ``%Y-%m-%d %H:%M UTC`` or
    ``%Y-%m-%d``); None for anything else."""
    if not text:
        return None
    for fmt in _FROZEN_FORMATS:
        try:
            return datetime.strptime(text.strip(), fmt).replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue
    return None


def check(prereg_dir: Path | None = None, name: str = PREREG_NAME) -> dict[str, Any]:
    """{"ok", "reason", "message", "sha256", "json_sha256", "frozen", "frozen_at", "files", "addenda", "json"}.

    Never raises. Reasons, the first that applies: prereg_hash_missing (no .sha256), prereg_hash_unreadable
    (not UTF-8 / UTF-16 text, or a line that is neither a comment, '<sha256>  <file>' nor 'frozen ...'),
    prereg_hash_incomplete (the .md, the .json or an addendum is not named), prereg_file_missing,
    prereg_changed (a file differs from its hash in every line-ending form), prereg_unreadable (the .json
    is not a JSON object named ``name``)."""
    folder = Path(prereg_dir or PREREG_DIR)
    sums = folder / f"{name}.sha256"
    out: dict[str, Any] = {
        "ok": False, "reason": None, "message": None, "sha256": None, "json_sha256": None, "frozen": None,
        "frozen_at": None, "files": {}, "addenda": [], "json": None,
    }  # fmt: skip

    def refuse(reason: str, message: str) -> dict[str, Any]:
        out.update(reason=reason, message=message)
        return out

    if not sums.is_file():
        return refuse("prereg_hash_missing", f"{sums.name} is missing: the pre-registration is not frozen")
    try:
        text = read_hash_file(sums)
    except (OSError, ValueError) as error:
        return refuse("prereg_hash_unreadable", f"{sums.name} cannot be read as UTF-8 or UTF-16 text ({error})")
    files: dict[str, str] = {}
    frozen: str | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = _HASH_LINE.match(line)
        if match:
            files[Path(match.group(2).strip().replace("\\", "/")).name] = match.group(1).lower()
        elif line.lower().startswith("frozen"):
            frozen = line[len("frozen") :].strip() or None
        else:
            return refuse("prereg_hash_unreadable", f"{sums.name}: a line is neither '<sha256>  <file>' nor 'frozen ...'")
    out.update(files=dict(sorted(files.items())), frozen=frozen, frozen_at=frozen_time(frozen))
    md, js = f"{name}.md", f"{name}.json"
    addenda = sorted(p.name for p in folder.glob(f"{name}.addendum*") if p.is_file())
    out["addenda"] = addenda
    for needed in (md, js, *addenda):
        if needed not in files:
            return refuse("prereg_hash_incomplete", f"{sums.name} names no hash for {needed}")
    for file_name, expected in files.items():
        path = folder / file_name
        if not path.is_file():
            return refuse("prereg_file_missing", f"{file_name} is named in {sums.name} but missing")
        try:
            found = content_hashes(path)
        except OSError as error:
            return refuse("prereg_file_missing", f"{file_name} cannot be read ({error})")
        if expected not in found.values():
            return refuse("prereg_changed", f"{file_name} has SHA-256 {found['raw']}; {sums.name} says {expected}")
    try:
        data = json.loads((folder / js).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as error:
        return refuse("prereg_unreadable", f"{js} cannot be read as JSON ({error})")
    if not isinstance(data, dict) or data.get("name") != name:
        return refuse("prereg_unreadable", f"{js} is not the pre-registration {name}")
    out.update(ok=True, sha256=files[md], json_sha256=files[js], json=data)
    return out


def _dig(data: Any, path: str) -> Any:
    for key in path.split("."):
        if not isinstance(data, dict) or key not in data:
            return None
        data = data[key]
    return data


def _same_number(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool) or not isinstance(a, (int, float)) or not isinstance(b, (int, float)):
        return False
    return math.isfinite(a) and math.isfinite(b) and math.isclose(float(a), float(b), rel_tol=1e-12, abs_tol=0.0)


# The .json's numbers and the code's constants they must equal.
PINNED = (
    ("gate.min_closed_e1", "GATE"),
    ("sample.on_time_seconds", "ON_TIME_SECONDS"),
    ("sample.rules_version", "RULES_VERSION"),
    ("sample.tolerance_relative", "TOLERANCE"),
    ("statistics.resamples", "RESAMPLES"),
    ("statistics.seed", "SEED"),
    ("statistics.confidence", "CONFIDENCE"),
    ("outcomes.costs_usd_round_trip.primary", "COST"),
    ("outcomes.costs_usd_round_trip.stress", "STRESS_COST"),
    ("variant.tp_atr", "TP_ATR"),
    ("variant.sl_atr", "SL_ATR"),
)


def code_problems(data: Any, e1rule_path: Path | None = None) -> list[str]:
    """What differs between the pre-registration's .json and the code (empty: the code is the frozen code)."""
    if not isinstance(data, dict):
        return ["the pre-registration's .json is not an object"]
    problems = []
    for path, constant in PINNED:
        value, code = _dig(data, path), getattr(er, constant, None)
        if not _same_number(value, code):
            problems.append(f"{path} = {value!r}, core/e1rule.py {constant} = {code!r}")
    excluded = _dig(data, "sample.excluded_in_order")
    if excluded != list(er.EXCLUDED):
        problems.append(f"sample.excluded_in_order = {excluded!r}, core/e1rule.py EXCLUDED = {list(er.EXCLUDED)!r}")
    if er.VARIANT != _dig(data, "variant.name"):
        problems.append(f"variant.name = {_dig(data, 'variant.name')!r}, core/e1rule.py VARIANT = {er.VARIANT!r}")
    if shd.E1 != shd.ShadowVariant("E1", 3.0, 1.5):
        problems.append(f"core/shadow.py E1 is {shd.E1!r}, not TP 3.0 x ATR, SL 1.5 x ATR")
    if er.ON_TIME_SECONDS != qa.LATE_FILL_TOLERANCE:
        problems.append(f"core/quality.py LATE_FILL_TOLERANCE = {qa.LATE_FILL_TOLERANCE!r}, not {er.ON_TIME_SECONDS}")
    expected = _dig(data, "code.e1rule_py_sha256")
    path = Path(e1rule_path or E1RULE_PATH)
    if not isinstance(expected, str) or not _SHA.match(expected.lower()):
        problems.append("code.e1rule_py_sha256 is not a SHA-256")
    elif not path.is_file():
        problems.append("core/e1rule.py is missing")
    elif expected.lower() not in content_hashes(path).values():
        problems.append(f"core/e1rule.py has SHA-256 {lf_sha256(path)} (LF form); pre-registered {expected.lower()}")
    return problems


def guard_path(prereg_dir: Path | None = None) -> Path:
    return Path(prereg_dir or PREREG_DIR) / f"{PREREG_NAME}{GUARD_SUFFIX}"


def guard_state(prereg_dir: Path | None = None) -> dict[str, Any] | None:
    """None without a guard; {"state": "evaluated", "passed": bool, "cut": float} for a guard the finished
    run wrote; else {"state": "running", "passed": None, "cut": None} (a run started and wrote no result,
    or the guard cannot be read). Never raises."""
    guard = guard_path(prereg_dir)
    try:
        if not guard.exists():
            return None
    except OSError:
        pass
    running = {"state": "running", "passed": None, "cut": None}
    try:
        data = json.loads(guard.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return running
    if not isinstance(data, dict) or data.get("state") != "evaluated":
        return running
    passed, cut = data.get("passed"), data.get("cut")
    if not isinstance(passed, bool) or isinstance(cut, bool) or not isinstance(cut, (int, float)) or not math.isfinite(cut):
        return running
    return {"state": "evaluated", "passed": passed, "cut": float(cut)}


_CACHE: dict[str, tuple[Any, dict[str, Any]]] = {}
_CACHE_LOCK = threading.Lock()


def _stamp(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def _key(folder: Path, e1rule_path: Path) -> Any:
    names = [f"{PREREG_NAME}{suffix}" for suffix in (".sha256", ".md", ".json", GUARD_SUFFIX)]
    try:
        names += sorted(p.name for p in folder.glob(f"{PREREG_NAME}.addendum*"))
    except OSError:
        pass
    return tuple((n, _stamp(folder / n)) for n in names) + ((str(e1rule_path), _stamp(e1rule_path)),)


def _status(folder: Path, e1rule_path: Path) -> dict[str, Any]:
    found = check(folder)
    if found["reason"] == "prereg_hash_missing":
        state = DRAFT
    elif not found["ok"] or code_problems(found["json"], e1rule_path):
        state = CHANGED
    else:
        state = FROZEN
    return {"state": state, "evaluated": guard_state(folder)}


def status(prereg_dir: Path | None = None, *, e1rule_path: Path | None = None) -> dict[str, Any]:
    """{"state": "draft" | "frozen" | "changed", "evaluated": guard_state}. Never raises; cached on the
    folder and the stat (mtime, size) of the .sha256, .md, .json, guard, each addendum and core/e1rule.py."""
    folder = Path(prereg_dir or PREREG_DIR)
    path = Path(e1rule_path or E1RULE_PATH)
    try:
        key = _key(folder, path)
        cache_name = f"{folder.resolve()}|{path.resolve()}"
        with _CACHE_LOCK:
            hit = _CACHE.get(cache_name)
        if hit is None or hit[0] != key:
            hit = (key, _status(folder, path))
            with _CACHE_LOCK:
                _CACHE[cache_name] = hit
        evaluated = hit[1]["evaluated"]
        return {"state": hit[1]["state"], "evaluated": None if evaluated is None else dict(evaluated)}
    except Exception:  # noqa: BLE001 - the page line must never break the route
        return {"state": CHANGED, "evaluated": None}
