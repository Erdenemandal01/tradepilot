"""The interlock of the cone's model version 2 (docs/prereg/2026-12-23-volcone-v2-daily.*): frozen text, pinned code.

``state()`` gives (key, None) only when all of this holds, else (None, reason):

- ``no_prereg``: there is no .sha256 (the owner has not frozen the text);
- ``prereg_changed``: the .md, the .json or an addendum is not what the .sha256 says (``e1_prereg.check``, which takes
  any pre-registration's name and reads every line-ending form), or the .sha256 has no ``frozen <UTC time>`` line that
  can be read (the transfer test stops at that time);
- ``code_changed``: a constant of core/volcone_daily.py differs from the .json's, core/volcone_daily.py or
  core/volcone.py does not have the SHA-256 the .json pins (the file on disk, and the file as it was when this process
  loaded it: a checkout under a running server changes only the first), or the page's calendar does not have the pinned
  fingerprint;
- ``frozen_later``: the time of the freeze has not come yet by the caller's clock (local time written as UTC, for
  instance). It opens by itself at that time.

A file that cannot be read just now closes the interlock too, but only a key is remembered: a closed answer is worked out
again at the next call, so a file another program held for a moment costs that moment and not the rest of the run.

Every hash is over the LF form, so a checkout whose lines end in CRLF gives the same answer and the same key.

``key`` is one SHA-256 over both files' hashes, so it changes when either changes: forward rows and the record carry it.
Without a key the back-test script computes nothing, and the server writes no forward row and works out no band of this
model (a band is a percentile of the file: before the freeze nobody may see one).
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path
from typing import Any

from backend.app import e1_prereg
from backend.app.core import sessions
from backend.app.core import volcone as v1
from backend.app.core import volcone_daily as vd

NAME = "2026-12-23-volcone-v2-daily"
FILE = NAME + ".md"
FOLDER = Path(__file__).resolve().parents[2] / "docs" / "prereg"
CODE = {"backend/app/core/volcone_daily.py": Path(vd.__file__).resolve(), "backend/app/core/volcone.py": Path(v1.__file__).resolve()}
CONSTANTS = (
    "MODEL_VERSION", "MODEL_NAME", "DATA_LABEL", "DAY", "FIRST_DATE", "QUANTILES", "BANDS", "NOMINAL", "HORIZONS",
    "LOOKBACK_DAYS", "MIN_SAMPLES", "MIN_SEPARATE", "USE_LAG_DAYS", "SUNDAY_ROW_DAYS", "MAX_ABS_RETURN", "MAX_GAP_DAYS",
    "FILE_OLD_DAYS", "FILE_MAX_AGE_DAYS", "ORIGIN_SECOND", "GRID_DAY", "MAX_LATE", "GIVE_UP_DAYS",
    "GIVE_UP_LOOKS", "GATE", "BOOT_DRAWS", "BOOT_SEED",
    "REGISTERED_SHA256", "EXPECTED_ORIGINS", "RECORD_KIND", "RECORD_VERSION",
)  # fmt: skip
CALENDAR_YEARS = (2025, 2030)  # the forward log's years
LOAD_WAITS = (0.0, 0.1, 0.4, 1.0)  # seconds before each try to read a module's file at the start


def _loaded(path: Path) -> str | None:
    """The file's hash at the start; tried again while another program holds the file, since it cannot be asked later."""
    for wait in LOAD_WAITS:
        time.sleep(wait)
        try:
            return e1_prereg.lf_sha256(path)
        except OSError:
            continue
    return None


LOADED = {name: _loaded(path) for name, path in CODE.items()}  # the code this process runs, whatever the disk holds later

_lock = threading.Lock()
_calendar: str | None = None
_seen: dict[str, tuple[Any, str, float]] = {}  # folder -> (the files' sizes and times, key, freeze in UTC seconds)


def constants() -> dict[str, Any]:
    """The module's constants as JSON holds them (tuples as lists)."""
    return {name: json.loads(json.dumps(getattr(vd, name))) for name in CONSTANTS}


def calendar_sha256() -> str:
    """A fingerprint of what the model takes from core.sessions: every full or early closure, the New York offset and
    whether the market is closed, each quarter hour from December of the first of CALENDAR_YEARS to the end of the last.
    About a second, once per process."""
    global _calendar
    with _lock:
        if _calendar is None:
            first, last = CALENDAR_YEARS
            start = sessions.days_from_civil(first, 12, 1) * vd.DAY
            stop = sessions.days_from_civil(last + 1, 1, 1) * vd.DAY
            digest = hashlib.sha256()
            digest.update("".join("1" if sessions.calendar_closed(t) else "0" for t in range(start, stop, 900)).encode())
            digest.update(";".join(str(sessions.new_york_offset(t)) for t in range(start, stop, 21600)).encode())
            days = [f"{c.date} {c.kind}" for year in range(first, last + 1) for c in sessions.holidays(year)]
            digest.update(";".join(days).encode())
            _calendar = digest.hexdigest()
        return _calendar


def code_problems(body: Any, code: dict[str, Path] = CODE) -> list[str]:
    """What differs between the .json and the code (empty: the code is the frozen code)."""
    if not isinstance(body, dict):
        return ["the .json is not an object"]
    problems = []
    given = body.get("constants")
    if given != constants():
        problems.append("a constant of core/volcone_daily.py differs from the .json's")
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
    """UTC seconds of the .sha256 file's ``frozen`` line; None without one. The transfer test stops there."""
    return e1_prereg.check(Path(folder) if folder is not None else FOLDER, NAME)["frozen_at"]


def _stamp(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_size, st.st_mtime_ns


def state(
    folder: str | Path | None = None, code: dict[str, Path] = CODE, *, now: float | None = None
) -> tuple[str | None, str | None]:
    """(key, None) while frozen and unchanged, else (None, reason). Never raises. ``now``: the caller's clock; a freeze
    later than it is ``frozen_later`` (without it the time is not looked at). A key is kept until the size or time of a
    file it rests on changes; a closed answer is worked out again at every call."""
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
