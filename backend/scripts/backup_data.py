"""Make one backup of the data files now, or list the backups (backend/app/backup.py, docs/DEPLOY.md).

    python -m backend.scripts.backup_data                 one backup into TRADEPILOT_BACKUP_DIR, then the clean-up
    python -m backend.scripts.backup_data --dest D:\\copy  one backup into another folder (a USB stick, say)
    python -m backend.scripts.backup_data --list          the backups in the folder, newest first

The live server may keep running: every database is read through a read-only connection. Exit code 1 when no
backup could be made or one file failed (the manifest names it), 2 when no folder is given.
"""

from __future__ import annotations

import argparse
import sys
import time

from backend.app.backup import REASONS, BackupError, make_backup, plan_from_settings, prune, stored
from backend.app.config import Settings


def main(argv: list[str] | None = None, settings: Settings | None = None) -> int:
    parser = argparse.ArgumentParser(description="Back up the TradePilot data files that cannot be rebuilt.")
    parser.add_argument("--dest", help="the backup folder (default: TRADEPILOT_BACKUP_DIR)")
    parser.add_argument("--list", action="store_true", help="list the backups in the folder and stop")
    parser.add_argument("--no-prune", action="store_true", help="keep every older backup this time")
    args = parser.parse_args(argv)
    settings = settings or Settings()
    dest = (args.dest or settings.backup_dir).strip()
    if not dest:
        print("No backup folder: give --dest or set TRADEPILOT_BACKUP_DIR.", file=sys.stderr)
        return 2
    if args.list:
        backups = stored(dest)
        for item in backups:
            when = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(item.at))
            print(f"{item.path.name}  {when}  {'whole' if item.ok else 'NOT WHOLE'}")
        print(f"{len(backups)} backups in {dest}")
        return 0
    try:
        manifest = make_backup(plan_from_settings(settings), dest, time.time())
    except BackupError as error:
        print(f"No backup made: {REASONS.get(error.code, error.code)} ({error})", file=sys.stderr)
        return 1
    for entry in manifest["files"]:
        state = entry.get("error") or entry.get("skipped") or entry.get("check", "copied")
        print(f"{entry['name']:<40} {entry.get('bytes', 0):>12,} bytes  {state}")
    print(f"{'Whole' if manifest['ok'] else 'NOT WHOLE'}: {manifest['folder']}")
    if not args.no_prune:
        deleted = prune(dest, time.time(), settings.backup_keep_daily, settings.backup_keep_weekly)
        if deleted:
            print(f"Removed {len(deleted)} older backups (kept: {settings.backup_keep_daily} days, "
                  f"{settings.backup_keep_weekly} weeks).")
    return 0 if manifest["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
