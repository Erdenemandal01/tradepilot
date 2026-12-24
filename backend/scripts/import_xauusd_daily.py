"""Put a new hand-made export of the daily spot XAU/USD prices where the server reads it.

    python -m backend.scripts.import_xauusd_daily "<export.csv>" [--to PATH] [--check] [--accept-changes]

For the owner, about once a month: the site's daily history (from 1970 on, in English) is exported by hand, and this
script checks it, compares it with the file in place and installs it. It prints dates, counts and codes, never a price
or the size of a return. The server re-reads the file by itself, no restart.

- The export is checked by the server's own loader (backend/app/volcone_daily_file.py). A refused file is never
  installed, whatever the options.
- With a file in place: refused when a used row is lost or inserted, when more than 5 used closes changed, or when the
  loader refuses the one in place, so that nothing can be compared. Without one only the registered file of the
  pre-registration is taken. ``--accept-changes`` lets each of these through, after the owner has looked at the dates.
- The bytes are installed unchanged and whole or not at all: a temporary file beside the target, then a replace, tried
  again for some seconds while Windows holds the target. The file before it stays beside as ``<name>.previous.csv``.
- The prices are a vendor's data and the repository is public: a place that git tracks, or would offer to commit, is
  refused.
- ``--check`` does all of this except the writing.

``--to`` is by default data/xauusd_daily_spot.csv of the checkout this script lies in; name the server's data folder
when that is another one. Exit code 0: installed, already in place, or (``--check``) would be installed. 2: refused,
nothing changed.
"""

from __future__ import annotations

import argparse
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Iterable

import numpy as np

from backend.app import volcone_daily_file as vf
from backend.app.core import volcone_daily as vd

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_TARGET = ROOT / "data" / vf.FILE_NAME
MAX_CHANGED = 5  # used closes the source may have corrected since the file in place
DATES_SHOWN = 20  # of each list
DRAFT_END = ".tmp.csv"  # of the temporary files, so that .gitignore's names cover them too
TRIES, WAIT_SECONDS = 21, 0.25  # about 5 s: the server and a backup read the file only for a moment

# What each refusal of the loader means for the person who made the export.
WHY = {
    "too_large": f"it is larger than {vf.MAX_BYTES:,} bytes: not a daily export",
    "not_text": "it is not UTF-8 text (an Excel file, or saved again in another encoding): use the site's own file",
    "header": "the first line is not the site's English one (Date, Price, Open, High, Low, Change %)",
    "date_format": "a date is not MM/DD/YYYY, or the line is cut",
    "number_format": "a price is not written the English way (thousands comma, decimal point)",
    "too_few_rows": "it holds almost no rows",
    "order": "the rows are not newest first with one row a day",
    "future_date": "its newest row lies after tomorrow (UTC): check this PC's clock",
    "ohlc": "an open or a close lies outside the high and low of its day",
    "weekend_row": "it holds a Saturday row, or a Sunday row that is not of the newest week",
    "price": "a price is zero",
    "start_missing": f"it has no row for {vf.iso(vd.FIRST_DATE)}: export from 1970 on",
    "gap": f"more than {vd.MAX_GAP_DAYS} days lie between two rows: a part is missing",
    "implausible_return": "a close is too far from the one before it: probably a wrong digit",
}


class Refused(Exception):
    """Nothing was changed; ``code`` says why, ``message`` in words."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


# --- where the file may go -------------------------------------------------------------------------------------------


def previous_of(target: Path) -> Path:
    return target.with_name(target.stem + ".previous.csv")


def _ignored(path: Path) -> bool:
    """Whether git leaves ``path`` alone: ignored and not tracked. False too when git cannot tell."""
    env = {name: value for name, value in os.environ.items() if not name.upper().startswith("GIT_")}
    try:
        done = subprocess.run(["git", "-C", str(path.parent), "check-ignore", "-q", "--", path.name], env=env, timeout=30,
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0  # 1: tracked or not ignored, 128: an error


def check_place(target: Path) -> None:
    """Refuse a target that is no CSV file of an existing folder, or that git would publish."""
    if target.suffix.lower() != ".csv":
        raise Refused("not_a_csv_name", f"{target} does not end in .csv")
    if target.is_dir():
        raise Refused("is_a_folder", f"{target} is a folder: name the file")
    if not target.parent.is_dir():
        raise Refused("no_folder", f"there is no folder {target.parent}")
    if not any((folder / ".git").exists() for folder in target.parents):
        return  # not inside a checkout
    for path in (target, previous_of(target), target.with_name(target.stem + ".x" + DRAFT_END)):
        if not _ignored(path):
            raise Refused("tracked_place", f"{path} lies in a git checkout and git does not ignore it (or cannot be asked): "
                                           "the prices must not be published")  # fmt: skip


# --- what the export holds, and what it changes ------------------------------------------------------------------------


def large_returns(daily: vd.Daily) -> list[int]:
    """The days whose close is more than LIST_ABS_RETURN (log) from the close of the row before. The days only."""
    return daily.day[1:][np.abs(np.diff(daily.logc)) > vf.LIST_ABS_RETURN].tolist()


def _dates(days: Iterable[int]) -> str:
    days = sorted(days)
    more = f" and {len(days) - DATES_SHOWN} more" if len(days) > DATES_SHOWN else ""
    return (", ".join(vf.iso(day) for day in days[:DATES_SHOWN]) + more) or "none"


def objections(new: vf.DailyFile, old: vf.DailyFile | None) -> list[tuple[str, str]]:
    """(code, words) of everything that needs ``--accept-changes``; prints what changed. Empty: take it."""
    if old is None:
        if new.sha256 == vd.REGISTERED_SHA256:
            return []
        return [("not_registered", "there is no accepted file to compare with, and this is not the registered file")]
    diff = vf.compare(old, new)
    print(f"  new rows: {diff['new_rows']}")
    for key, words in (("changed", "changed closes"), ("lost", "lost rows"), ("added", "inserted rows")):
        print(f"  {words}: {len(diff[key])}" + (f" ({_dates(diff[key])})" if diff[key] else ""))
    found = []
    if diff["lost"]:
        found.append(("rows_lost", "rows the file in place used are missing"))
    if diff["added"]:
        found.append(("rows_inserted", "rows appeared between the ones the file in place used"))
    if len(diff["changed"]) > MAX_CHANGED:
        found.append(("closes_changed", f"more than {MAX_CHANGED} used closes changed"))
    return found


def _show(name: str, file: vf.DailyFile) -> None:
    facts = file.facts()
    registered = " (the registered file)" if file.sha256 == vd.REGISTERED_SHA256 else ""
    print(f"{name}\n  sha256: {facts['sha256']}{registered}")
    print(f"  rows: {facts['rows']}, used: {facts['used_rows']}, Sunday rows left out: {facts['sunday_rows']}")
    print(f"  used dates: {facts['first_date']} to {facts['last_date']}")


# --- installing it -------------------------------------------------------------------------------------------------------


def _retried(action: Callable[[], None]) -> bool:
    """Do it, again while Windows refuses because another program has the file open. False: it still refuses."""
    for left in reversed(range(TRIES)):
        try:
            action()
            return True
        except PermissionError:
            if left:
                time.sleep(WAIT_SECONDS)
    return False


def _remove(path: Path) -> None:
    try:
        _retried(lambda: path.unlink(missing_ok=True))
    except OSError:
        pass


def _draft(data: bytes, target: Path) -> Path:
    """``data`` in a new temporary file beside ``target``, on the disk and read back. OSError: no file is left."""
    draft = target.with_name(f"{target.stem}.{secrets.token_hex(4)}{DRAFT_END}")
    stream = open(draft, "xb")
    try:
        with stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if draft.read_bytes() != data:
            raise OSError("the written file does not read back the same")
    except BaseException:
        _remove(draft)
        raise
    return draft


def install(raw: bytes, target: Path, old: bytes | None) -> Path | None:
    """Put ``raw`` at ``target`` and the bytes ``old`` that were there beside it; the path that holds them now.

    Both are written out before anything is replaced, and the target is replaced in one step, so a failure (Refused or
    OSError) leaves the target and the previous file as they were. When only the previous file cannot be replaced, the
    old bytes stay under their temporary name.
    """
    drafts: list[Path] = []
    try:
        drafts.append(_draft(raw, target))
        if old is not None:
            drafts.append(_draft(old, target))
        if not _retried(lambda: os.replace(drafts[0], target)):
            raise Refused("locked", f"{target} cannot be replaced: another program has it open, or it is write-protected")
    except BaseException:
        if drafts and drafts[0].exists():  # else the new file is in place, and the draft of the old one is its only copy
            for draft in drafts:
                _remove(draft)
        raise
    if old is None:
        return None
    try:
        moved = _retried(lambda: os.replace(drafts[1], previous_of(target)))
    except OSError:
        moved = False
    return previous_of(target) if moved else drafts[1]


# --- the script -----------------------------------------------------------------------------------------------------------


def _load(path: Path, today: int, *, missing: str, words: str) -> tuple[bytes, vf.DailyFile | vd.DailyError]:
    try:
        raw = vf.read_bytes(path)
    except OSError as error:
        raise Refused(missing, f"{words} cannot be read ({type(error).__name__}): {path}") from error
    try:
        return raw, vf.parse(raw, today=today)
    except vd.DailyError as error:
        return raw, error


def run(export: Path, target: Path, *, check: bool, accept: bool, now: float) -> None:
    """The whole import; Refused when nothing was changed."""
    target = target.resolve()
    check_place(target)
    today = int(now) // vd.DAY
    raw, new = _load(export, today, missing="no_export", words="the export")
    if isinstance(new, vd.DailyError):
        where = f" ({new.detail})" if new.detail else ""
        raise Refused(new.code, "the export is not usable: " + WHY.get(new.code, "the loader refuses it") + where)
    _show(f"export: {export.name}", new)
    age = today - int(new.daily.day[-1])
    print(f"  days since the last used date: {age}" + (" (old: export it again)" if age > vd.FILE_OLD_DAYS else ""))
    print(f"  one-row returns above {vf.LIST_ABS_RETURN:.2f} in size (kept): {_dates(large_returns(new.daily))}")

    old_raw, old = None, None
    if target.exists():
        old_raw, old = _load(target, today, missing="in_place_unreadable", words="the file in place")
        if old_raw == raw:
            print(f"This file is already in place, nothing was written: {target}")
            return
        if len(old_raw) > vf.MAX_BYTES:  # read in part only, and surely another file: never replaced
            raise Refused("in_place_too_large", f"the file in place is too large to be the daily file: {target}")
    if isinstance(old, vf.DailyFile):
        _show(f"in place: {target}", old)
        print("compared with the file in place, used rows only")
        found = objections(new, old)
    elif isinstance(old, vd.DailyError):
        found = [("in_place_refused", f"the loader refuses the file in place ({old.code}), so nothing can be compared")]
    else:
        print(f"in place: no file at {target}")
        found = objections(new, None)
    if found and not accept:
        raise Refused(" ".join(code for code, _ in found), "; ".join(words for _, words in found)
                      + ". Look at the dates; --accept-changes installs it all the same")  # fmt: skip
    for code, _ in found:
        print(f"accepted by --accept-changes: {code}")
    if check:
        print("--check: this file would be installed. Nothing was written.")
        return
    try:
        kept = install(raw, target, old_raw)
    except OSError as error:
        raise Refused("write_failed", f"the file could not be written beside {target} ({error.strerror or error})") from error
    print(f"installed: {target}")
    if kept is not None:
        print(f"the file before it: {kept}")
        if kept != previous_of(target):
            print(f"  ({previous_of(target).name} could not be replaced: another program has it open)")


def main(argv: list[str] | None = None, *, now: Callable[[], float] = time.time) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("export", type=Path, help="the CSV file the site gave")
    parser.add_argument("--to", type=Path, default=DEFAULT_TARGET, help="the file the server reads (default: %(default)s)")
    parser.add_argument("--check", action="store_true", help="check and compare only, write nothing")
    parser.add_argument("--accept-changes", action="store_true",
                        help="install a file that loses, inserts or changes used rows, or an unregistered first one")  # fmt: skip
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")  # an odd character of a path must not stop the run
    try:
        run(args.export, args.to, check=args.check, accept=args.accept_changes, now=now())
    except Refused as refused:
        print(f"REFUSED ({refused.code}): {refused.message}\nNothing was changed.")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
