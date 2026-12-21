"""backend/scripts/measure_realistic.py: the extra outcome measures worked out again offline (2026-12-21).

The script reads a copy of the journal made from a read-only connection, works the stored outcome and the three
measures out again from the archived candles and the stored M1 candles only, and prints the paired table, which
is GET /api/outcomes' own ``realistic`` block when the stored measures are the recomputed ones. Every test writes to
its own temporary folder; the real data/ folder is never read.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

import pytest

from backend.app import journal as jr
from backend.app.core import realistic as rz
from backend.app.core.signal import BUY, SELL
from backend.scripts import measure_realistic as mr
from backend.tests.test_journal import FEED, decision
from backend.tests.test_realistic_journal import K0, Run, at, tp_only, world

TP_DOWN = [(0, 100.0), (6, 95.5), (15, 95.7)]  # a SELL at 100 meets its TP (96) and never its SL


def settled_journal(tmp_path: Any) -> tuple[Run, int]:
    """A replay BUY, a live SELL and a late BUY, every stored outcome and every measure settled."""
    candles, fine = world({491: tp_only(), 496: TP_DOWN}, 520)
    run = Run(tmp_path / "signals.db", fine, candles, realistic=True)
    run.update(at(492) + 5, [(decision(BUY, at(490)), jr.ORIGIN_REPLAY)])
    run.update(at(495) + 5, [(decision(SELL, at(495)), jr.ORIGIN_LIVE)])
    now = at(503) + 5
    run.update(now, [(decision(BUY, at(498)), jr.ORIGIN_LATE)])
    stored = run.journal.realistic_outcomes()
    assert len(stored) == 3 and all(one["state"] in rz.SETTLED_STATES for row in stored.values() for one in row.values())
    assert all(row["state"] in rz.SETTLED_STATES for row in run.journal.rows())
    return run, now


def digest(path: Any) -> tuple[str, int]:
    return hashlib.sha256(path.read_bytes()).hexdigest(), os.stat(path).st_mtime_ns


def test_the_scripts_table_is_the_answers_own_and_the_journal_is_never_written(tmp_path, capsys):
    run, now = settled_journal(tmp_path)
    run.journal.close()
    before = digest(run.path)
    result = mr.measure(run.path, 0.30)
    journal = jr.Journal(run.path, FEED)
    assert result["realistic"] == jr.outcomes(journal, "all", "all", now, 8, 0.30)["realistic"]
    journal.close()
    assert result["realistic"]["candles_from"] == at(K0) and result["feed"] == {"source": "fake", "symbol": "XAUTEST", "timeframe": "M15"}
    # The stored rule worked out again from the archive equals every stored outcome; no settled measure differs.
    assert result["at_close"]["live"] == {"kept": 1, "same": 1, "differ": 0, "not_settled": 0, "not_worked_out": 0}
    assert result["at_close"]["replay"]["same"] == result["at_close"]["late"]["same"] == 1
    assert all(part == {"settled": 1, "differ": 0} for parts in result["stored_measures"].values() for part in parts.values())
    assert result["failed"] == []
    out = tmp_path / "report.md"
    assert mr.main(["--db", str(run.path), "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    text = out.read_text(encoding="utf-8")
    assert printed.startswith(text) and printed.endswith(f"wrote {out}\n")  # written whole: the printed report
    assert "| live | react120 | 1 |" in text and "| replay | 1 | 0 | 0 |" in text
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
    assert digest(run.path) == before  # the journal itself: the same bytes, never touched


def test_a_stored_measure_that_differs_is_counted(tmp_path):
    run, _ = settled_journal(tmp_path)
    row_id = jr.signal_id(1, BUY, at(490))
    found = run.journal.realistic_outcomes()[row_id][rz.HOURS]
    changed = dict(found, exit_price=found["exit_price"] + 1.0)
    with run.journal._lock:
        run.journal._conn().execute(
            "UPDATE realistic_outcomes SET exit_price = ? WHERE id = ? AND measure = ?", (changed["exit_price"], row_id, rz.HOURS)
        )
    run.journal.close()
    result = mr.measure(run.path, 0.30)
    assert result["stored_measures"]["replay"][rz.HOURS] == {"settled": 1, "differ": 1}
    assert result["stored_measures"]["replay"][rz.REACT] == {"settled": 1, "differ": 0}


def test_a_missing_file_or_several_feeds_without_feed_is_refused_with_exit_2(tmp_path, capsys):
    assert mr.main(["--db", str(tmp_path / "missing.db")]) == 2
    assert "REFUSED (no_journal)" in capsys.readouterr().out
    run, _ = settled_journal(tmp_path)
    run.journal.close()
    other = jr.Feed("other", "XAUOTHER", "M15")
    second = jr.Journal(run.path, other)
    row = run.tracker.row_for(decision(BUY, at(500)), run.candles, jr.ORIGIN_LIVE, at(500) + 5, diagnose=False)
    assert second.record([row]) == 1
    second.close()
    before = digest(run.path)
    assert mr.main(["--db", str(run.path)]) == 2
    assert "REFUSED (several_feeds)" in capsys.readouterr().out
    assert mr.main(["--db", str(run.path), "--feed", "fake:XAUTEST:M15"]) == 0
    assert "| live | react120 | 1 |" in capsys.readouterr().out
    assert mr.main(["--db", str(run.path), "--feed", "nobody:XAU:M15"]) == 2
    assert digest(run.path) == before
    with pytest.raises(SystemExit):
        mr.main(["--db", str(run.path), "--feed", "no-colons"])


def test_a_file_that_is_not_a_journal_is_refused_with_exit_2_never_a_traceback(tmp_path, capsys):
    bad = tmp_path / "bad.db"
    bad.write_text("this is not a SQLite file\n", encoding="utf-8")
    assert mr.main(["--db", str(bad)]) == 2
    assert "REFUSED (journal_unreadable)" in capsys.readouterr().out
    assert bad.read_text(encoding="utf-8") == "this is not a SQLite file\n"


def test_the_report_never_carries_an_absolute_local_path(tmp_path, capsys):
    """The repo is public: an absolute --db is shown relative to the repo or by its file name only."""
    run, _ = settled_journal(tmp_path)
    run.journal.close()
    out = tmp_path / "report.md"
    assert run.path.is_absolute()
    assert mr.main(["--db", str(run.path), "--out", str(out)]) == 0
    capsys.readouterr()
    text = out.read_text(encoding="utf-8")
    assert "- Journal: `signals.db`, read through a copy" in text
    for folder in (str(tmp_path), tmp_path.as_posix(), str(tmp_path.parent), tmp_path.parent.as_posix()):
        assert folder not in text
    assert mr.report(mr.measure(run.path, 0.30), Path("data/signals.db")).count("`data/signals.db`") == 1  # relative: as typed
