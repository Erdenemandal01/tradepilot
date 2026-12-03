"""Add a TEST event to a calendar CSV, N minutes from now, to watch the news window work.

    python -m backend.scripts.calendar_test_event                    (20 minutes ahead, data/calendar_fixture.csv)
    python -m backend.scripts.calendar_test_event --minutes 45 --path data/calendar_fixture.csv

With TRADEPILOT_CALENDAR_PROVIDER=csv and TRADEPILOT_CALENDAR_CSV_PATH pointing at the same
file, the running web app reads the file again within a minute of the change: the event shows
on GET /api/news, its window [T - 30 min, T + 15 min) is active at once (20 minutes ahead is
inside it), and in shadow mode a signal in it is recorded as "would_block".

The row is marked as a test (id TEST-..., name "TEST event (not real)"). Delete the row when
done: the next read records the event as removed. Never put test rows in a file with real events
you rely on. The file is created with its header when it does not exist; an existing file must
have the calendar header (backend/app/news/csv_provider.py).
"""

from __future__ import annotations

import argparse
import csv
import io
import sys
import time
from pathlib import Path

from backend.app.news.csv_provider import REQUIRED

HEADER = (*REQUIRED, "time_precision", "actual", "forecast", "previous")


def test_row(now: float, minutes: float, impact: str = "high", currency: str = "USD") -> dict[str, str]:
    at = int(now + minutes * 60)
    return {
        "id": f"TEST-{time.strftime('%Y%m%d-%H%M%S', time.gmtime(at))}",
        "name": "TEST event (not real)",
        "currency": currency,
        "impact": impact,
        "scheduled_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at)),
        "status": "scheduled",
        "source_url": "",
        "time_precision": "exact",
        "actual": "",
        "forecast": "",
        "previous": "",
    }


def add(path: Path, row: dict[str, str]) -> None:
    text = path.read_text(encoding="utf-8-sig") if path.exists() else ""
    if text.strip():
        header = [name.strip().lower() for name in next(csv.reader(io.StringIO(text)))]
        missing = [name for name in REQUIRED if name not in header]
        if missing:
            raise SystemExit(f"{path} is not a calendar CSV (its header lacks {', '.join(missing)}); nothing written")
        out = io.StringIO()
        csv.DictWriter(out, fieldnames=header, extrasaction="ignore", lineterminator="\n").writerow(row)
        prefix = "" if text.endswith("\n") else "\n"
        with path.open("a", encoding="utf-8", newline="") as handle:
            handle.write(prefix + out.getvalue())
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=HEADER, lineterminator="\n")
    writer.writeheader()
    writer.writerow(row)
    path.write_text(out.getvalue(), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--minutes", type=float, default=20.0, help="minutes from now (default 20)")
    parser.add_argument("--path", default="data/calendar_fixture.csv", help="the calendar CSV (default data/calendar_fixture.csv)")
    parser.add_argument("--impact", choices=("high", "medium", "low"), default="high")
    parser.add_argument("--currency", default="USD")
    args = parser.parse_args(argv)
    row = test_row(time.time(), args.minutes, args.impact, args.currency.upper())
    add(Path(args.path), row)
    print(f"added {row['id']} at {row['scheduled_at']} ({args.minutes:g} min from now) to {args.path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
