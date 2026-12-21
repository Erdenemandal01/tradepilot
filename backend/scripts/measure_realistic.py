"""The extra outcome measures («Илүү бодит нөхцөлөөр тооцвол», core/realistic.py) worked out again, offline.

    .venv/Scripts/python -m backend.scripts.measure_realistic --db data/signals.db [--cost 0.30] [--feed SRC:SYM:TF]
        [--out FILE.md]

Steps, in this order. A refusal (no file, an unreadable file, several feeds without --feed, no row of the feed)
exits with code 2. The report names ``--db`` as typed when it is relative, an absolute one relative to the repo or
by its file name only (``evaluate_s1.shown_db``: the repo is public).

1. The journal is copied with SQLite's backup from a READ-ONLY connection into a temporary folder
   (``evaluate_s1.copy_journal``); only that copy is opened. The journal file itself is never written, and nothing
   is written into data/.
2. From the copy's archived M15 candles (``position_candles``) and its stored M1 candles only (``fine_candles``,
   then ``realistic_fine_candles``; no network), every live, late and replay row from the first archived candle on
   is worked out again: the stored rule at the close (``simulate`` with the row's own ``entry_from``) and the three
   measures (react120, hours, react120_hours) through ``journal.realistic_measure``, as the server's tracker does,
   at the close of the last archived candle.
3. It prints, per origin: how many kept rows' recomputed at-close outcome equals the stored outcome; how many
   settled stored measures differ from the recompute; and the paired table: ``journal.realistic_body`` over the
   recompute, the very block GET /api/outcomes shows (all time, both sides) when the stored measures are the ones
   worked out here.
4. ``--out`` writes the same report as Markdown, whole or not at all.

Simulation on the feed's candles (a limit order in the entry zone), not broker fills; each origin apart, never
pooled; descriptive, not a test, no interval. Nothing here is announced or changes the journal.
"""

from __future__ import annotations

import argparse
import math
import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from backend.app import journal as jr
from backend.app.core import realistic as rz
from backend.app.core import sessions
from backend.app.core import simulate as sim
from backend.scripts.evaluate_s1 import Refused, copy_journal, shown_db

DEFAULT_COST = 0.30
# What a recomputed outcome is compared on (the cost-free columns: the cost is the answer's own).
COMPARED = ("state", "fill_price", "fill_time", "exit_price", "exit_time", "exit_reason", "gross_r", "uncertain_reason")
TOLERANCE = 1e-9  # prices and R: equal within this
KEPT, NO_CANDLES, PRE_FIX = "kept", "no_candles", "pre_fix_late_fill"


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool) and not isinstance(b, bool):
        return math.isclose(float(a), float(b), rel_tol=0.0, abs_tol=TOLERANCE)
    return a == b


def differs(stored: dict[str, Any], result: sim.SimResult, extra: dict[str, Any] | None = None) -> bool:
    """Whether a stored outcome (its columns) differs from a recomputed one, on ``COMPARED`` (and ``extra``)."""
    data = result.to_dict()
    if any(not _same(stored.get(name), data.get(name)) for name in COMPARED):
        return True
    return any(not _same(stored.get(name), value) for name, value in (extra or {}).items())


def feeds_of(path: Path) -> list[tuple[str, str, str]]:
    """The feeds that have rows in the journal copy (source, source symbol, timeframe)."""
    db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        return [tuple(row) for row in db.execute(
            "SELECT DISTINCT source, source_symbol, timeframe FROM signals ORDER BY source, source_symbol, timeframe"
        )]  # fmt: skip
    finally:
        db.close()


def stored_lookup(journal: jr.Journal) -> sim.FineLookup:
    """Stored M1 candles only: main's, then the measures' own; never a request."""
    def fine(start: int, end: int) -> pd.DataFrame | None:
        whole = (end - start) // sim.FINE_SECONDS
        kept = journal.fine_candles(start, end)
        if len(kept) == whole:
            return kept
        own = journal.realistic_fine(start, end)
        return own if len(own) == whole else None

    return fine


def classify(row: dict[str, Any], candles_from: int | None, late_ids: set[str]) -> str:
    """As ``journal.realistic_body``: before the archive, decided late but worked out before the fix, or kept."""
    if candles_from is None or int(row["signal_time"]) < int(candles_from):
        return NO_CANDLES
    if jr.late_fill_from(row.get("origin"), row.get("decided_at"), row["signal_time"]) is not None and row["id"] not in late_ids:
        return PRE_FIX
    return KEPT


def recompute(journal: jr.Journal, cost: float) -> dict[str, Any]:
    """Every count of the report, from an open journal (the copy)."""
    archive = journal.archive_candles()
    candles_from = journal.archive_start()
    now = None if archive.empty else int(archive["time"].iloc[-1]) + sim.BAR_SECONDS
    costs = sim.Costs(spread=float(cost))
    every = journal.rows()
    late_ids = journal.late_fill_ids()
    stored = journal.realistic_outcomes()
    lookup = stored_lookup(journal)
    measures: dict[str, dict[str, dict[str, Any]]] = {}
    at_close = {origin: {"kept": 0, "same": 0, "differ": 0, "not_settled": 0, "not_worked_out": 0} for origin in jr.ALL_ORIGINS}
    measure_diffs = {
        origin: {m: {"settled": 0, "differ": 0} for m in rz.MEASURES} for origin in jr.ALL_ORIGINS
    }  # fmt: skip
    failed: list[str] = []
    candidates = journal.realistic_candidates(candles_from) if candles_from is not None and now is not None else []
    for row in candidates:
        origin = row["origin"]
        span = jr.realistic_span(archive, int(row["signal_time"]))
        if classify(row, candles_from, late_ids) == KEPT:
            counts = at_close[origin]
            counts["kept"] += 1
            if row.get("state") not in rz.SETTLED_STATES:
                counts["not_settled"] += 1
            else:
                try:
                    main = sim.simulate(jr._sim_signal(row), span, costs, fine=lookup, now=now, entry_from=row.get("entry_from"))
                except ValueError as error:
                    failed.append(f"{row['id']} at close: {error}")
                    counts["not_worked_out"] += 1
                else:
                    counts["differ" if differs(row, main) else "same"] += 1
        for measure in rz.MEASURES:
            try:
                found = jr.realistic_measure(measure, row, span, costs, closed=sessions.calendar_closed, fine=lookup, now=now)
            except ValueError as error:
                failed.append(f"{row['id']} {measure}: {error}")
                continue
            data = found.result.to_dict()
            measures.setdefault(row["id"], {})[measure] = {
                "version": rz.MEASURE_VERSION, "entry_from": found.entry_from, **{n: data.get(n) for n in jr.OUTCOME_COLUMNS},
                "closed_candles_held": found.closed_candles_held, "cost_usd": float(cost), "outcome_at": None,
            }  # fmt: skip
            kept = stored.get(row["id"], {}).get(measure)
            if kept is not None and kept.get("version") == rz.MEASURE_VERSION and kept.get("state") in rz.SETTLED_STATES:
                part = measure_diffs[origin][measure]
                part["settled"] += 1
                extra = {"entry_from": found.entry_from, "closed_candles_held": found.closed_candles_held}
                part["differ"] += int(differs(kept, found.result, extra))
    main_results = [jr.priced(row, cost) for row in every]
    body = jr.realistic_body(every, None, None, None, float(cost), main_results, measures, late_ids, candles_from)
    return {
        "feed": jr._feed_body(journal.feed),
        "cost": float(cost),
        "now": now,
        "archive": {"first": candles_from, "candles": int(len(archive))},
        "rows": len(every),
        "at_close": at_close,
        "stored_measures": measure_diffs,
        "failed": failed,
        "realistic": body,
    }


def measure(db: Path, cost: float = DEFAULT_COST, feed: tuple[str, str, str] | None = None) -> dict[str, Any]:
    """Copy the journal (read-only), open the copy and recompute. Refused (exit 2) as the module text says."""
    if not (math.isfinite(cost) and cost >= 0):
        raise Refused("bad_cost", "the cost must be a finite, non-negative amount in USD")
    with tempfile.TemporaryDirectory(prefix="measure-realistic-") as folder:
        try:
            copy = copy_journal(Path(db), Path(folder))
            found = feeds_of(copy)
        except (sqlite3.Error, OSError, ValueError) as error:  # not a journal: refused, never a traceback
            raise Refused("journal_unreadable", f"{db} cannot be read as a journal ({error})") from None
        if feed is None:
            if len(found) > 1:
                names = ", ".join(":".join(f) for f in found)
                raise Refused("several_feeds", f"rows of several feeds ({names}); name one with --feed")
            if not found:
                raise Refused("no_rows", "the journal has no rows")
            feed = found[0]
        elif tuple(feed) not in found:
            raise Refused("no_rows", f"the journal has no row of the feed {':'.join(feed)}")
        journal = jr.Journal(copy, jr.Feed(*feed))
        try:
            return recompute(journal, cost)
        finally:
            journal.close()


def _utc(seconds: int | None) -> str:
    if seconds is None:
        return "—"
    return datetime.fromtimestamp(int(seconds), timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _r(value: Any) -> str:
    return "—" if value is None else f"{value:+.3f} R"


def _rate(stats: dict[str, Any]) -> str:
    rate = stats.get("win_rate")
    text = "—" if rate is None else f"{100.0 * rate:.1f}%"
    return f"{stats['win']}/{stats['n_closed']} = {text}"


def report(result: dict[str, Any], db: Path) -> str:
    """The report as Markdown (also what is printed)."""
    feed = result["feed"] or {}
    body = result["realistic"]
    lines = [
        f"# Extra outcome measures, worked out again ({feed.get('source')} {feed.get('symbol')} {feed.get('timeframe')})",
        "",
        f"- Journal: `{shown_db(db)}`, read through a copy made from a read-only connection; M1 candles: stored ones only.",
        f"- Cost {result['cost']:.2f} USD; archived candles from {_utc(result['archive']['first'])} "
        f"({result['archive']['candles']} candles), worked out at {_utc(result['now'])}; {result['rows']} rows.",
        f"- Measures {', '.join(body['measures'])} (version {body['measure_version']}, reaction "
        f"{body['reaction_seconds']} s); calendar: {body['calendar']}.",
        "- Simulation on the feed's candles, not broker fills; each origin apart, never pooled; descriptive, not a test.",
        "",
        "## The stored outcome worked out again at the close (kept rows)",
        "",
        "| Origin | Kept rows | Same | Differ | Not settled | Not worked out |",
        "|---|---|---|---|---|---|",
    ]
    for origin, counts in result["at_close"].items():
        lines.append(f"| {origin} | {counts['kept']} | {counts['same']} | {counts['differ']} | {counts['not_settled']} | "
                     f"{counts['not_worked_out']} |")  # fmt: skip
    lines += ["", "## Stored measures that differ from the recompute (settled ones only)", "",
              "| Origin | Measure | Settled stored | Differ |", "|---|---|---|---|"]  # fmt: skip
    for origin, parts in result["stored_measures"].items():
        for name, part in parts.items():
            lines.append(f"| {origin} | {name} | {part['settled']} | {part['differ']} |")
    lines += [
        "", "## Each measure beside the stored outcome on the same rows (both settled)", "",
        "| Origin | Measure | Paired | At close: mean net R | At close: win/closed | No entry | Measure: mean net R | "
        "Measure: win/closed | No entry | Unpaired (main uncertain / main unsettled / measure uncertain / measure unsettled) |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]  # fmt: skip
    for origin, block in body["by_origin"].items():
        for name in body["measures"]:
            pair = block[name]["paired"]
            left = pair["unpaired"]
            lines.append(
                f"| {origin} | {name} | {pair['rows']} | {_r(pair['main']['avg_net_r'])} | {_rate(pair['main'])} | "
                f"{pair['main']['no_entry']} | {_r(pair['measure']['avg_net_r'])} | {_rate(pair['measure'])} | "
                f"{pair['measure']['no_entry']} | {' / '.join(str(left[k]) for k in rz.UNPAIRED_KEYS)} |"
            )
    lines += ["", "## Rows left out of the comparison", "", "| Origin | Rows kept | Before the archive | Before the late-fill fix |",
              "|---|---|---|---|"]  # fmt: skip
    for origin, block in body["by_origin"].items():
        lines.append(f"| {origin} | {block['rows']} | {block['excluded']['no_candles']} | {block['excluded']['pre_fix_late_fill']} |")
    if result["failed"]:
        lines += ["", "## Not worked out", ""] + [f"- {line}" for line in result["failed"]]
    return "\n".join(lines) + "\n"


def write_whole(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` whole or not at all (a temporary file beside it, then a rename)."""
    temporary = path.with_name(path.name + ".tmp")
    try:
        temporary.write_text(text, encoding="utf-8", newline="\n")
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _feed(text: str) -> tuple[str, str, str]:
    parts = text.split(":")
    if len(parts) != 3 or not all(parts):
        raise argparse.ArgumentTypeError("feed must be source:symbol:timeframe")
    return parts[0], parts[1], parts[2]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", type=Path, required=True, help="the journal file (read through a read-only copy)")
    parser.add_argument("--cost", type=float, default=DEFAULT_COST, help="the estimated round-trip cost in USD")
    parser.add_argument("--feed", type=_feed, default=None, help="source:symbol:timeframe when several feeds exist")
    parser.add_argument("--out", type=Path, default=None, help="also write the report here (Markdown)")
    args = parser.parse_args(argv)
    try:
        result = measure(args.db, args.cost, args.feed)
    except Refused as refused:
        print(f"REFUSED ({refused.code}): {refused.message}")
        return 2
    text = report(result, args.db)
    print(text, end="")
    if args.out is not None:
        try:
            write_whole(args.out, text)
        except OSError as error:
            print(f"could not write {args.out}: {type(error).__name__}")
            return 1
        print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
