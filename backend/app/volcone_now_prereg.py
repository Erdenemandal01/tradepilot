"""The interlock of the cone's model version 3 (docs/prereg/2026-12-24-volcone-v3-now.*): frozen text, pinned code.

Version 2's interlock (volcone_daily_prereg.py, whose words and reasons hold here) with this model's text, constants and
pinned files: ``state()`` gives (key, None) only while the owner's .sha256 holds the text and the .json as they are, the
.json's constants are those of core/volcone_now.py, the three model files are the pinned ones (on disk, and as this
process loaded them) and the calendar has the pinned fingerprint; else (None, ``no_prereg`` | ``prereg_changed`` |
``code_changed`` | ``frozen_later``).

Without a key the script computes nothing, and the server works out no size, no band and no forward row of this model.
"""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path
from typing import Any

from backend.app import e1_prereg
from backend.app.core import volcone as v1
from backend.app.core import volcone_daily as vd
from backend.app.core import volcone_now as vn
from backend.app.volcone_daily_prereg import CALENDAR_YEARS, _loaded, _stamp, calendar_sha256

__all__ = ["CALENDAR_YEARS", "CODE", "CONSTANTS", "FILE", "FOLDER", "NAME", "calendar_sha256", "code_problems", "constants",
           "frozen_at", "state"]  # fmt: skip

NAME = "2026-12-24-volcone-v3-now"
FILE = NAME + ".md"
FOLDER = Path(__file__).resolve().parents[2] / "docs" / "prereg"
CODE = {
    "backend/app/core/volcone_now.py": Path(vn.__file__).resolve(),
    "backend/app/core/volcone_daily.py": Path(vd.__file__).resolve(),
    "backend/app/core/volcone.py": Path(v1.__file__).resolve(),
}
CONSTANTS = (
    "MODEL_VERSION", "MODEL_NAME", "HORIZON", "LOOKBACK", "DECAY", "WINDOW", "MIN_SAMPLES", "DAY_PRICE_SECONDS",
    "MAX_MISSING_DAYS", "MAX_ABS_MOVE", "JUDGED_UNTIL", "LATE_ROWS", "AVERAGE_LIMITS", "PART_LIMITS", "MIN_THIRD", "MIN_YEAR",
    "YEARS_SHARE", "BOOT_DRAWS", "BOOT_SEED", "STOP_BLOCK", "STOP_MAX", "MIN_PAIRS", "RATIO_LIMITS", "EXPECTED",
    "OLDER_COUNTS", "RECORD_KIND", "RECORD_VERSION", "RIVALS", "THIRDS", "CONDITIONS",
)  # fmt: skip
LOADED = {name: _loaded(path) for name, path in CODE.items()}  # the code this process runs, whatever the disk holds later

_lock = threading.Lock()
_seen: dict[str, tuple[Any, str, float]] = {}  # folder -> (the files' sizes and times, key, freeze in UTC seconds)


def constants() -> dict[str, Any]:
    """The module's constants as JSON holds them (tuples as lists)."""
    return {name: json.loads(json.dumps(getattr(vn, name))) for name in CONSTANTS}


def code_problems(body: Any, code: dict[str, Path] = CODE) -> list[str]:
    """What differs between the .json and the code (empty: the code is the frozen code)."""
    if not isinstance(body, dict):
        return ["the .json is not an object"]
    problems = []
    if body.get("constants") != constants():
        problems.append("a constant of core/volcone_now.py differs from the .json's")
    pinned = body.get("code")
    pinned = pinned if isinstance(pinned, dict) else {}
    for name, path in code.items():
        try:
            found = e1_prereg.content_hashes(path).values()
        except OSError:
            found = ()
        if str(pinned.get(name)).lower() not in found:
            problems.append(f"{name} is not the pinned file")
        elif path == CODE.get(name) and LOADED[name] not in found:
            problems.append(f"{name} is the pinned file on disk, but this process may run an earlier one: restart it")
    if pinned.get("calendar_sha256") != calendar_sha256():
        problems.append("core/sessions.py: the calendar is not the pinned one")
    return problems


def frozen_at(folder: str | Path | None = None) -> float | None:
    """UTC seconds of the .sha256 file's ``frozen`` line; None without one. Tests A2 and T stop there."""
    return e1_prereg.check(Path(folder) if folder is not None else FOLDER, NAME)["frozen_at"]


def state(
    folder: str | Path | None = None, code: dict[str, Path] = CODE, *, now: float | None = None
) -> tuple[str | None, str | None]:
    """(key, None) while frozen and unchanged, else (None, reason). Never raises. ``now``: the caller's clock (without it
    the time of the freeze is not looked at). A key is kept until the size or time of a file it rests on changes; a closed
    answer is worked out again at every call."""
    where = Path(folder) if folder is not None else FOLDER
    try:
        names = [NAME + ext for ext in (".sha256", ".md", ".json")] + sorted(p.name for p in where.glob(NAME + ".addendum*"))
        stamps = tuple((name, _stamp(where / name)) for name in names) + tuple((n, _stamp(p)) for n, p in code.items())
        with _lock:
            hit = _seen.get(str(where))
        if hit is not None and hit[0] == stamps:
            key, at = hit[1:]
        else:
            found = e1_prereg.check(where, NAME)
            at = found["frozen_at"]
            if found["reason"] == "prereg_hash_missing":
                return None, "no_prereg"
            if not found["ok"] or at is None:
                return None, "prereg_changed"
            if code_problems(found["json"], code):
                return None, "code_changed"
            both = f"{e1_prereg.lf_sha256(where / FILE)}\n{e1_prereg.lf_sha256(where / (NAME + '.json'))}\n"
            key = hashlib.sha256(both.encode()).hexdigest()
            with _lock:
                _seen[str(where)] = (stamps, key, at)
        return (None, "frozen_later") if now is not None and at > now else (key, None)
    except Exception:  # noqa: BLE001 - an interlock that cannot be read is closed
        return None, "prereg_changed"
