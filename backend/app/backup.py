"""Copies of the data files that cannot be rebuilt (2026-12-16, the owner's request after the system audit).

What is copied: every database (*.db, *.sqlite3) and JSON file at the top of the data folder, plus the files the
settings name (the hand-typed MT5 readings among them). That covers the signal journal, the chart paper account,
the level predictions, the news audit, the digest and headline stores, the calendar cache and the model files.
Not copied: .env (secrets; never read here), the price histories (downloaded again from Binance), the logs, the
journal's migration copies (signals.db.vN-backup-*) and anything in a subfolder.

One backup is a folder <dest>/<YYYYMMDDTHHMMSSZ> (UTC) with a copy of each file and manifest.json. A database is
copied with SQLite's own backup function from a read-only connection: the live file is never written, and the copy
is consistent even while the server writes. Each copy must then pass PRAGMA quick_check. The folder is built under
a ".partial-" name and renamed when complete, so a folder with the final name is always whole; its manifest says
whether every file was copied and checked ("ok").

Kept: the newest backup of each of the last `keep_daily` days that have one and of each of the last `keep_weekly`
ISO weeks (UTC; a whole backup is preferred over a failed one), plus the newest backup and the newest whole one.
Only folders with the exact names above are ever deleted; nothing else in <dest> is touched.

The server makes a backup by itself (BackupService, its own thread) when TRADEPILOT_BACKUP_DIR names a folder:
one minute after start-up when the newest whole backup is older than `every_hours`, then whenever it gets that old.
A failed backup is tried again an hour later; the page lists a system alert and, with SMTP set up, sends an e-mail.
By hand: python -m backend.scripts.backup_data. Restoring: docs/DEPLOY.md, "Backups of the data".
"""

from __future__ import annotations

import calendar
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from backend.app import __version__

log = logging.getLogger("tradepilot.backup")

FOLDER = re.compile(r"^\d{8}T\d{6}Z$")
PARTIAL = ".partial-"
MANIFEST = "manifest.json"
DATABASE_SUFFIXES = (".db", ".sqlite3")
MIGRATION_COPY = re.compile(r"\.v\d+-backup-")
MAX_PLAIN_BYTES = 20 * 1024 * 1024  # a larger plain file is listed as skipped, never read
SPACE_MARGIN = 100 * 1024 * 1024  # free space kept on the target disk beyond the copy itself
PARTIAL_KEPT_SECONDS = 86_400  # an unfinished folder older than this was left by a stopped process
START_DELAY = 60.0  # the price feed starts first
CHECK_SECONDS = 300.0
RETRY_SECONDS = 3_600.0
BUSY_TIMEOUT = 30.0  # waits for a writer of the live file to finish its transaction

# The settings that name a data file. Files outside the data folder are copied too.
PATH_SETTINGS = (
    "journal_path",
    "level_predictions_path",
    "prediction_ledger_path",
    "news_audit_path",
    "digest_path",
    "headlines_path",
    "calendar_cache_path",
    "forecast_model_path",
    "selective_model_path",
    "levelprob_model_path",
    "backtest_summary_path",
    "price_compare_path",
)

# The causes a backup can fail for (manifest "error", /api/state "backup.error"), with the words of the alert.
REASONS = {
    "disk_full": "дискэнд зай хүрэлцэхгүй байна",
    "folder": "хадгалах хавтас руу бичиж чадсангүй",
    "copy_failed": "файлыг хуулж чадсангүй",
    "check_failed": "хуулбарын шалгалт (quick_check) тэнцсэнгүй",
    "invalid_json": "JSON файл бүтэн биш байсан",
    "unexpected": "гэнэтийн алдаа гарлаа",
}


class BackupError(Exception):
    """A backup that could not start; `code` is one of REASONS."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code


@dataclass(frozen=True)
class Plan:
    """The files of one backup: (name in the backup folder, source path)."""

    databases: tuple[tuple[str, Path], ...] = ()
    files: tuple[tuple[str, Path], ...] = ()

    @property
    def size(self) -> int:
        total = 0
        for _, path in self.databases + self.files:
            try:
                total += path.stat().st_size
            except OSError:
                pass
        return total


def plan_for(data_dir: str | Path, extra: Iterable[str | Path] = ()) -> Plan:
    """The databases and JSON files at the top of `data_dir` and the `extra` files that exist (any folder)."""
    folder = Path(data_dir)
    named = [Path(path) for path in extra]
    named_sources = {path.resolve() for path in named}
    found: list[Path] = []
    if folder.is_dir():
        found.extend(sorted(path for path in folder.iterdir() if path.is_file()))
    found.extend(named)
    databases: list[tuple[str, Path]] = []
    files: list[tuple[str, Path]] = []
    sources: set[Path] = set()
    names: set[str] = set()
    for path in found:
        if not path.is_file() or MIGRATION_COPY.search(path.name):
            continue
        source = path.resolve()
        lower = path.name.lower()
        database = lower.endswith(DATABASE_SUFFIXES)
        # From the folder: databases and JSON files only. A file a setting names: whatever it is.
        if source in sources or not (database or lower.endswith(".json") or source in named_sources):
            continue
        name = path.name
        if name.lower() in names:  # the same name in two folders: the later one gets a number in front
            name = f"{len(sources)}-{name}"
        sources.add(source)
        names.add(name.lower())
        (databases if database else files).append((name, source))
    return Plan(tuple(databases), tuple(files))


def plan_from_settings(settings: Any) -> Plan:
    """The data folder is the journal's folder; every file a setting names is added (relative to the working folder)."""
    extra = [getattr(settings, name) for name in PATH_SETTINGS if getattr(settings, name, "")]
    return plan_for(Path(settings.journal_path).parent, extra)


def stamp(at: float) -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(at))


def stamp_time(name: str) -> float | None:
    """The UTC time of a backup folder's name, or None for another name."""
    if not FOLDER.match(name):
        return None
    try:
        return float(calendar.timegm(time.strptime(name, "%Y%m%dT%H%M%SZ")))
    except (ValueError, OverflowError):
        return None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def copy_database(source: Path, target: Path) -> dict[str, Any]:
    """A consistent copy made from a read-only connection, then checked. Raises sqlite3.Error or OSError."""
    reader = sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True, timeout=BUSY_TIMEOUT)
    try:
        writer = sqlite3.connect(str(target))
        try:
            reader.backup(writer)
            check = str(writer.execute("PRAGMA quick_check").fetchone()[0])
            version = int(writer.execute("PRAGMA user_version").fetchone()[0])
        finally:
            writer.close()
    finally:
        reader.close()
    return {"check": check, "user_version": version, "bytes": target.stat().st_size, "sha256": _sha256(target)}


def copy_plain(source: Path, target: Path, pause: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """A byte copy. A JSON file must parse: one caught mid-write is read again once, half a second later."""
    size = source.stat().st_size
    if size > MAX_PLAIN_BYTES:
        return {"skipped": "too_large", "bytes": size}
    data = source.read_bytes()
    entry: dict[str, Any] = {}
    if source.suffix.lower() == ".json":
        if not _parses(data):
            pause(0.5)
            data = source.read_bytes()
        if not _parses(data):
            entry["error"] = "invalid_json"
    target.write_bytes(data)
    entry.update(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
    return entry


def _parses(data: bytes) -> bool:
    try:
        json.loads(data.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError):
        return False
    return True


def make_backup(
    plan: Plan,
    dest: str | Path,
    now: float,
    *,
    free_space: Callable[[Path], int] = lambda path: shutil.disk_usage(path).free,
    pause: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Write one backup folder and return its manifest (with "folder"). Raises BackupError when none could be made.

    A file that fails is named in the manifest with its error and the backup is not "ok", but the other files are
    still copied and the folder is kept: a partly whole backup is better than none."""
    root = Path(dest)
    try:
        root.mkdir(parents=True, exist_ok=True)
        free = free_space(root)
    except OSError as error:
        raise BackupError("folder", f"{type(error).__name__}: {error}") from error
    needed = plan.size + SPACE_MARGIN
    if free < needed:
        raise BackupError("disk_full", f"{free} bytes free, {needed} needed")
    name = stamp(now)
    final = root / name
    if final.exists():
        raise BackupError("folder", f"{final.name} already exists")
    building = root / (PARTIAL + name)
    try:
        if building.exists():
            shutil.rmtree(building)
        building.mkdir()
    except OSError as error:
        raise BackupError("folder", f"{type(error).__name__}: {error}") from error
    entries: list[dict[str, Any]] = []
    for target_name, source in plan.databases:
        entry: dict[str, Any] = {"name": target_name, "source": str(source), "kind": "sqlite"}
        try:
            entry.update(copy_database(source, building / target_name))
            if entry["check"] != "ok":
                entry["error"] = "check_failed"
        except (sqlite3.Error, OSError) as error:
            entry["error"] = "copy_failed"
            entry["detail"] = f"{type(error).__name__}: {str(error)[:200]}"
        entries.append(entry)
    for target_name, source in plan.files:
        entry = {"name": target_name, "source": str(source), "kind": "file"}
        try:
            entry.update(copy_plain(source, building / target_name, pause))
        except OSError as error:
            entry["error"] = "copy_failed"
            entry["detail"] = f"{type(error).__name__}: {str(error)[:200]}"
        entries.append(entry)
    errors = [entry["error"] for entry in entries if "error" in entry]
    manifest = {
        "format": 1,
        "created_at": now,
        "created": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(now)),
        "app_version": __version__,
        "ok": not errors,
        "error": errors[0] if errors else None,
        "files": entries,
    }
    try:
        (building / MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
        os.rename(building, final)
    except OSError as error:
        raise BackupError("folder", f"{type(error).__name__}: {error}") from error
    return {**manifest, "folder": str(final)}


@dataclass(frozen=True)
class Stored:
    """A finished backup folder."""

    path: Path
    at: float
    ok: bool


def stored(dest: str | Path) -> list[Stored]:
    """The finished backups in `dest`, newest first. A folder without a readable manifest is not counted (and
    therefore never deleted)."""
    root = Path(dest)
    found: list[Stored] = []
    try:
        children = list(root.iterdir())
    except OSError:
        return []
    for child in children:
        at = stamp_time(child.name)
        if at is None or not child.is_dir():
            continue
        try:
            manifest = json.loads((child / MANIFEST).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        found.append(Stored(child, at, manifest.get("ok") is True))
    return sorted(found, key=lambda item: item.at, reverse=True)


def kept(backups: list[Stored], keep_daily: int, keep_weekly: int) -> set[Path]:
    """Which backups the retention keeps (see the module text)."""
    keep: set[Path] = set()
    if not backups:
        return keep
    newest = sorted(backups, key=lambda item: item.at, reverse=True)
    keep.add(newest[0].path)
    whole = [item for item in newest if item.ok]
    if whole:
        keep.add(whole[0].path)

    def best(group: list[Stored]) -> Path:
        good = [item for item in group if item.ok]
        return (good or group)[0].path  # the groups keep the newest-first order

    for count, key in ((keep_daily, _utc_day), (keep_weekly, _iso_week)):
        groups: dict[str, list[Stored]] = {}
        order: list[str] = []
        for item in newest:
            label = key(item.at)
            if label not in groups:
                groups[label] = []
                order.append(label)
            groups[label].append(item)
        for label in order[: max(0, count)]:
            keep.add(best(groups[label]))
    return keep


def _utc_day(at: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(at))


def _iso_week(at: float) -> str:
    year, week, _ = datetime.fromtimestamp(at, timezone.utc).isocalendar()
    return f"{year}-W{week:02d}"


def prune(dest: str | Path, now: float, keep_daily: int, keep_weekly: int) -> list[str]:
    """Delete the backups the retention does not keep, and unfinished folders left over for more than a day.
    Returns the deleted names."""
    root = Path(dest)
    backups = stored(root)
    keep = kept(backups, keep_daily, keep_weekly)
    deleted: list[str] = []
    for item in backups:
        if item.path not in keep:
            shutil.rmtree(item.path, ignore_errors=True)
            deleted.append(item.path.name)
    try:
        children = list(root.iterdir())
    except OSError:
        children = []
    for child in children:
        if child.name.startswith(PARTIAL) and child.is_dir():
            at = stamp_time(child.name[len(PARTIAL):])
            if at is not None and now - at > PARTIAL_KEPT_SECONDS:
                shutil.rmtree(child, ignore_errors=True)
                deleted.append(child.name)
    return deleted


@dataclass
class _State:
    last_ok: float | None = None
    last_attempt: float | None = None
    error: str | None = None
    kept: int = 0
    failing: bool = False
    emailed: bool = False


class BackupService:
    """Makes the server's own backups on a thread (see the module text). Off when `dest` is empty."""

    def __init__(
        self,
        make_plan: Callable[[], Plan],
        dest: str | Path | None,
        *,
        every_hours: float = 24.0,
        keep_daily: int = 14,
        keep_weekly: int = 8,
        clock: Callable[[], float] = time.time,
        report: Callable[..., None] | None = None,
        changed: Callable[[], None] | None = None,
        start_delay: float = START_DELAY,
        check_seconds: float = CHECK_SECONDS,
        retry_seconds: float = RETRY_SECONDS,
    ) -> None:
        self.dest = Path(dest) if dest else None
        self._make_plan = make_plan
        self._every = max(1.0, float(every_hours)) * 3600.0
        self._keep_daily = max(1, int(keep_daily))
        self._keep_weekly = max(0, int(keep_weekly))
        self._clock = clock
        self._report = report
        self._changed = changed
        self._start_delay = start_delay
        self._check = check_seconds
        self._retry = retry_seconds
        self._lock = threading.Lock()
        self._state = _State()
        self._loaded = False

    @property
    def enabled(self) -> bool:
        return self.dest is not None

    def status(self) -> dict[str, Any]:
        """For GET /api/state "backup"; never raises."""
        with self._lock:
            state = self._state
            return {
                "enabled": self.enabled,
                "folder": str(self.dest.resolve()) if self.dest is not None else None,
                "every_hours": self._every / 3600.0,
                "last_ok": state.last_ok,
                "last_attempt": state.last_attempt,
                "error": state.error,
                "kept": state.kept,
            }

    def load(self) -> None:
        """Read what is already in the folder: the newest whole backup counts as the last one."""
        if self.dest is None:
            return
        backups = stored(self.dest)
        whole = [item for item in backups if item.ok]
        with self._lock:
            self._state.kept = len(backups)
            if whole and (self._state.last_ok is None or whole[0].at > self._state.last_ok):
                self._state.last_ok = whole[0].at
            self._loaded = True

    def due(self) -> bool:
        if self.dest is None:
            return False
        now = self._clock()
        with self._lock:
            state = self._state
            if state.failing and state.last_attempt is not None and now - state.last_attempt < self._retry:
                return False
            return state.last_ok is None or now - state.last_ok >= self._every

    def run_once(self) -> dict[str, Any] | None:
        """One backup now, then the retention. Returns the manifest, or None when none could be made."""
        if self.dest is None:
            return None
        if not self._loaded:
            self.load()
        now = self._clock()
        manifest: dict[str, Any] | None = None
        error: str | None = None
        try:
            manifest = make_backup(self._make_plan(), self.dest, now)
            error = manifest["error"]
        except BackupError as failure:
            error = failure.code
            log.warning("backup: none made (%s): %s", failure.code, failure)
        except Exception:  # noqa: BLE001 - the server goes on; the page and the alert say so
            error = "unexpected"
            log.exception("backup: unexpected error")
        if manifest is not None:
            if manifest["ok"]:
                log.info("backup: %d files in %s", len(manifest["files"]), manifest["folder"])
            else:
                log.warning("backup: %s is not whole (%s)", manifest["folder"], manifest["error"])
        try:
            prune(self.dest, now, self._keep_daily, self._keep_weekly)
        except Exception:  # noqa: BLE001 - a failed clean-up never undoes the backup just made
            log.exception("backup: clean-up of old backups failed")
        count = len(stored(self.dest))
        report: tuple[Any, ...] | None = None
        with self._lock:
            state = self._state
            state.last_attempt = now
            state.kept = count
            state.error = error
            if error is None:
                state.last_ok = now
                if state.failing:
                    report = ("ok", "backup_back", state.emailed, {})
                state.failing = False
                state.emailed = False
            elif not state.failing:
                state.failing = True
                state.emailed = True
                report = ("warn", "backup_failed", True, {"reason": REASONS.get(error, REASONS["unexpected"])})
        if report is not None and self._report is not None:
            level, code, email, values = report
            try:
                self._report(level, code, email=email, **values)
            except Exception:  # noqa: BLE001 - an alert never stops the backups
                log.exception("backup: the alert could not be given")
        if self._changed is not None:
            try:
                self._changed()  # open pages fetch the new status
            except Exception:  # noqa: BLE001
                log.exception("backup: the page could not be told")
        return manifest

    def run(self, stop: threading.Event) -> None:
        """The thread: a check every few minutes, a backup when one is due."""
        if self.dest is None:
            return
        try:
            self.load()
        except Exception:  # noqa: BLE001
            log.exception("backup: the folder could not be read")
        if stop.wait(self._start_delay):
            return
        while True:
            try:
                if self.due():
                    self.run_once()
            except Exception:  # noqa: BLE001 - the thread keeps going
                log.exception("backup: unexpected error in the backup thread")
            if stop.wait(self._check):
                return
