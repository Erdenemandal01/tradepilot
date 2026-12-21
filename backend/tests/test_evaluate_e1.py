"""backend/scripts/evaluate_e1.py: the one offline evaluation of the E1 decision rule.

Temporary journals only (built with the journal's own migration, rows written with SQL); never data/*.db. The
pre-registration is a copy of the real .md and .json with a hash file made here (the real one is the owner's).
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from backend.app import e1_prereg as ep
from backend.app import journal as jn
from backend.app.core import e1rule as er
from backend.app.core import simulate as sim
from backend.scripts import evaluate_e1 as ev

ROOT = Path(__file__).resolve().parents[2]
PREREG = ROOT / "docs" / "prereg"
NAME = er.PREREG_NAME
FEED = jn.Feed("binance", "XAUUSDT", "M15")
START = 1_800_000_000.0  # 2027-01-15 08:00 UTC
BAR = 900
DAY = 86_400
ATR = 8.0
FILL = 2000.0
NOW = 1_830_000_000.0
FROZEN_LINE = "frozen 2026-12-21 12:00:00 UTC"


# --- fixtures -----------------------------------------------------------------------------------------------


def lf(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def write_hashes(folder: Path, frozen: str | None = FROZEN_LINE) -> None:
    names = [f"{NAME}.md", f"{NAME}.json", *sorted(p.name for p in folder.glob(f"{NAME}.addendum*"))]
    lines = ["# SHA-256 per file, LF form (evaluate_e1 --hashes); frozen on the owner's approval."]
    lines += [f"{lf(folder / n)}  {n}" for n in names]
    (folder / f"{NAME}.sha256").write_text("\n".join([*lines, *([frozen] if frozen else []), ""]), encoding="utf-8")


@pytest.fixture()
def prereg_dir(tmp_path: Path) -> Path:
    folder = tmp_path / "prereg"
    folder.mkdir()
    for suffix in (".md", ".json"):
        shutil.copyfile(PREREG / f"{NAME}{suffix}", folder / f"{NAME}{suffix}")
    write_hashes(folder)
    return folder


def _columns(db: sqlite3.Connection, table: str) -> list[tuple[str, bool]]:
    return [(row[1], bool(row[3])) for row in db.execute(f"PRAGMA table_info({table})")]


def _insert(db: sqlite3.Connection, table: str, values: dict[str, Any]) -> None:
    filled = dict(values)
    for name, not_null in _columns(db, table):
        if not_null and filled.get(name) is None:
            filled[name] = "" if name.endswith(("_def", "reason")) else 0
    names = list(filled)
    db.execute(f"INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})", [filled[n] for n in names])


E1_GROSS = {"tp": 2.0, "sl": -1.0, "expired": 0.4}
C0_GROSS = {"tp": 4 / 3, "sl": -1.0, "expired": 0.2}


def _outcome(cls: str, t: int, side: str, exit_after: int, table: dict[str, float], gross: float | None) -> dict[str, Any]:
    sign = 1 if side == "BUY" else -1
    stop = FILL - sign * 1.5 * ATR
    if cls in ("tp", "sl", "expired"):
        g = table[cls] if gross is None else gross
        return {
            "state": sim.WIN if g > 0.05 else sim.LOSS if g < -0.05 else sim.BREAKEVEN, "fill_price": FILL, "fill_time": t,
            "stop_loss": stop, "exit_time": t + exit_after * BAR + (BAR if cls == "expired" else 0),
            "exit_reason": {"tp": "tp", "sl": "sl", "expired": "time"}[cls], "exit_price": FILL + sign * g * 1.5 * ATR,
            "gross_r": g, "net_r": g - 0.3 / (1.5 * ATR),
        }  # fmt: skip
    if cls == "no_entry":
        return {"state": sim.NO_ENTRY}
    if cls == "open":
        return {"state": sim.OPEN, "fill_price": FILL, "fill_time": t, "stop_loss": stop}
    if cls in ("ambiguous", "retry"):
        reason = sim.FINE_TIE if cls == "ambiguous" else sim.NO_FINE_DATA
        return {"state": sim.UNCERTAIN, "fill_price": FILL, "fill_time": t, "stop_loss": stop, "uncertain_reason": reason}
    raise ValueError(cls)


def trade(
    t: int,
    e1: str | None = "tp",
    c0: str = "tp",
    *,
    side: str = "BUY",
    lag: float = 5.0,
    origin: str = "live",
    rules_version: int = 1,
    sl_distance: float = 1.5 * ATR,
    e1_tp_distance: float = 3.0 * ATR,
    e1_exit_after: int = 4,
    c0_exit_after: int = 3,
    c0_gross: float | None = None,
    e1_gross: float | None = None,
    feed: jn.Feed = FEED,
) -> dict[str, Any]:
    """One journal row and its E1 outcome (``e1`` None: not worked out, no shadow row)."""
    sign = 1 if side == "BUY" else -1
    key = {"source": feed.source, "source_symbol": feed.symbol, "timeframe": feed.timeframe,
           "id": jn.signal_id(rules_version, side, t)}  # fmt: skip
    row = {
        **key, "rules_version": rules_version, "side": side, "signal_time": t, "candle_time": t - BAR,
        "decided_at": t + lag, "origin": origin, "entry": FILL, "zone_low": FILL - 1, "zone_high": FILL + 1,
        "expires_at": t + 2 * BAR, "sl": FILL - sign * sl_distance, "tp": FILL + sign * 2 * ATR,
        "sl_distance": sl_distance, "tp_distance": 2 * ATR, "atr": ATR, "cost_usd": 0.3,
        **_outcome(c0, t, side, c0_exit_after, C0_GROSS, c0_gross),
    }  # fmt: skip
    shadow = None
    if e1 is not None:
        shadow = {**key, "variant": "E1", "tp_distance": e1_tp_distance, "cost_usd": 0.3, "outcome_at": t + 10 * BAR,
                  **_outcome(e1, t, side, e1_exit_after, E1_GROSS, e1_gross)}  # fmt: skip
    return {"row": row, "shadow": shadow}


def e1_set(n: int, *, first: float = START, e1_win: int = 3, c0_win: int = 5, per_day: int = 8) -> list[dict[str, Any]]:
    """``n`` rows with both trades closed, ``per_day`` per UTC day: E1 wins ``e1_win`` of 10, C0 ``c0_win`` of 10."""
    out = []
    base = int(first // DAY) * DAY + 2 * 3600
    for i in range(n):
        t = base + (i // per_day) * DAY + (i % per_day) * 4 * BAR
        out.append(trade(t, "tp" if i % 10 < e1_win else "sl", "tp" if (i * 7) % 10 < c0_win else "sl",
                         side="BUY" if i % 2 else "SELL"))  # fmt: skip
    return out


def make_journal(
    path: Path,
    trades: list[dict[str, Any]],
    *,
    started_at: float | None = START - DAY,
    entry_cuts: list[str] = (),  # type: ignore[assignment]
) -> Path:
    db = sqlite3.connect(str(path), isolation_level=None)
    try:
        jn.migrate(db, path, FEED)
        db.execute("BEGIN")  # one transaction: much faster than a commit per row
        if started_at is not None:
            db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (ev.START_KEY, repr(float(started_at))))
        for item in trades:
            _insert(db, "signals", item["row"])
            if item["shadow"] is not None:
                _insert(db, "shadow_outcomes", item["shadow"])
        for row_id in entry_cuts:
            db.execute("INSERT INTO meta (key, value) VALUES (?, ?)", (ev.entry_cut_prefix(FEED.key()) + row_id, repr(START)))
        db.execute("COMMIT")
    finally:
        db.close()
    return path


def run(tmp_path: Path, prereg_dir: Path, db: Path | str, **kwargs: Any) -> tuple[ev.E1Result, tuple[Path, Path]]:
    return ev.run(
        db, prereg_dir=prereg_dir, reports_dir=tmp_path / "reports", guard=tmp_path / "guard" / "e1.evaluated",
        clock=lambda: NOW, **kwargs,
    )  # fmt: skip


def guard_of(tmp_path: Path) -> Path:
    return tmp_path / "guard" / "e1.evaluated"


def sample_of(db: Path) -> list[dict[str, Any]]:
    return er.split(ev.read_journal(db).rows)[0]


def _last_time(trades: list[dict[str, Any]]) -> int:
    return max(item["row"]["signal_time"] for item in trades)


# --- the pre-registration and the code --------------------------------------------------------------------


def test_script_constants_follow_the_rule_and_the_journal() -> None:
    assert ev.PREREG_NAME == NAME and ev.DEFAULT_GUARD == PREREG / f"{NAME}.evaluated"
    assert ev.START_KEY == jn.SHADOW_KEY.format(name="E1") == "shadow.E1.started_at"
    assert ev.MIN_SCHEMA == 3 and (ev.ANNOUNCED,) == jn.ANNOUNCED
    assert ev.PREREG_DIR == ep.PREREG_DIR == PREREG and ev.REPORTS_DIR == ROOT / "docs" / "reports"
    # One constant for the rule's feed (pre-registration section 3), shared with the server's counter (journal.e1_block).
    assert ev.RULE_FEED is ep.RULE_FEED and ep.RULE_FEED == ("binance", "XAUUSDT", "M15") == FEED.key()


def test_the_entry_cut_prefix_equals_the_journals(tmp_path: Path) -> None:
    journal = jn.Journal(tmp_path / "never-opened.db", FEED)
    assert ev.entry_cut_prefix(FEED.key()) == journal._entry_cutoff_prefix()
    assert not (tmp_path / "never-opened.db").exists()


def test_the_rows_are_the_journals_e1_set(tmp_path: Path) -> None:
    trades = e1_set(20)
    last = _last_time(trades)
    trades += [
        trade(last + 4 * BAR, origin="late"), trade(last + 8 * BAR, origin="replay"), trade(last + 12 * BAR, e1=None),
        trade(int(START) - 3 * DAY),  # decided before the observation start
    ]  # fmt: skip
    db = make_journal(tmp_path / "signals.db", trades, entry_cuts=[trades[3]["row"]["id"]])
    data = ev.read_journal(db)
    journal = jn.Journal(db, FEED)
    try:
        server = journal.shadow_rows("E1")
    finally:
        journal.close()
    assert [r["id"] for r in data.rows] == [r["id"] for r in server] and len(server) == 21
    for mine, theirs in zip(data.rows, server):
        assert {k: v for k, v in mine.items() if k != "entry_cut"} == theirs
    assert [r["id"] for r in data.rows if r["entry_cut"] is not None] == [trades[3]["row"]["id"]]
    assert data.rows[3]["entry_cut"] == START


def test_refuses_without_the_hash_file_and_takes_no_guard(tmp_path: Path, prereg_dir: Path) -> None:
    (prereg_dir / f"{NAME}.sha256").unlink()
    db = make_journal(tmp_path / "signals.db", e1_set(101))
    with pytest.raises(ev.Refused) as caught:
        run(tmp_path, prereg_dir, db)
    assert caught.value.code == "prereg_hash_missing"
    assert not guard_of(tmp_path).exists() and not (tmp_path / "reports").exists()


def test_refuses_a_changed_preregistration(tmp_path: Path, prereg_dir: Path) -> None:
    md = prereg_dir / f"{NAME}.md"
    md.write_text(md.read_text(encoding="utf-8") + "\nedited after the freeze\n", encoding="utf-8")
    db = make_journal(tmp_path / "signals.db", e1_set(101))
    with pytest.raises(ev.Refused) as caught:
        run(tmp_path, prereg_dir, db)
    assert caught.value.code == "prereg_changed"


def test_a_changed_e1rule_is_refused_before_the_guard(tmp_path: Path, prereg_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    changed = tmp_path / "e1rule.py"
    changed.write_bytes(ep.E1RULE_PATH.read_bytes() + b"\n# edited after the freeze\n")
    monkeypatch.setattr(ep, "E1RULE_PATH", changed)
    db = make_journal(tmp_path / "signals.db", e1_set(101))
    with pytest.raises(ev.Refused) as caught:
        run(tmp_path, prereg_dir, db)
    assert caught.value.code == "code_differs_from_prereg" and "core/e1rule.py" in caught.value.message
    assert not guard_of(tmp_path).exists()


def test_the_real_e1_preregistration_is_draft_frozen_or_refused_by_name(tmp_path: Path) -> None:
    state = ep.status()["state"]
    assert state in ep.STATES
    found = ep.check()
    if state == "draft":
        assert found["reason"] == "prereg_hash_missing"
        with pytest.raises(ev.Refused) as caught:
            ev.run(tmp_path / "signals.db", reports_dir=tmp_path / "reports", guard=tmp_path / "e1.evaluated")
        assert caught.value.code == "prereg_hash_missing"
        assert not (tmp_path / "e1.evaluated").exists()
    elif state == "frozen":
        assert ev.check_prereg()["ok"]
        ev.check_code(found["json"])
    else:
        with pytest.raises(ev.Refused) as caught:
            ev.check_code(ev.check_prereg()["json"])
        assert caught.value.code in {
            "prereg_hash_unreadable", "prereg_hash_incomplete", "prereg_file_missing", "prereg_changed",
            "prereg_unreadable", "code_differs_from_prereg",
        }  # fmt: skip


# --- refusals ---------------------------------------------------------------------------------------------


def test_refuses_before_the_gate_and_writes_nothing(tmp_path: Path, prereg_dir: Path) -> None:
    trades = e1_set(100)
    trades.append(trade(_last_time(trades) + 4 * BAR, "no_entry", "tp"))
    trades.append(trade(_last_time(trades) + 4 * BAR, "tp", "tp", lag=61.0))  # late: never counted
    db = make_journal(tmp_path / "signals.db", trades)
    with pytest.raises(ev.Refused) as caught:
        run(tmp_path, prereg_dir, db)
    assert caught.value.code == "before_gate" and "100 / 101" in caught.value.message
    assert not guard_of(tmp_path).exists() and not (tmp_path / "reports").exists()


def test_not_settled_refuses_and_releases_the_guard(tmp_path: Path, prereg_dir: Path) -> None:
    trades = e1_set(105)
    trades[40] = trade(trades[40]["row"]["signal_time"], "open", "tp", side=trades[40]["row"]["side"])
    open_e1 = trades[40]["row"]["id"]
    never = trade(trades[41]["row"]["signal_time"] + BAR, None, "sl")  # E1 never worked out
    pending_c0 = trade(trades[42]["row"]["signal_time"] + BAR, "sl", "open")
    db = make_journal(tmp_path / "signals.db", [*trades, never, pending_c0])
    with pytest.raises(ev.Refused) as caught:
        run(tmp_path, prereg_dir, db)
    assert caught.value.code == "not_settled"
    for row_id in (open_e1, never["row"]["id"], pending_c0["row"]["id"]):
        assert row_id in caught.value.message
    assert not guard_of(tmp_path).exists() and not (tmp_path / "reports").exists()


def test_an_open_row_after_the_last_evaluated_row_does_not_block(tmp_path: Path, prereg_dir: Path) -> None:
    trades = e1_set(101)
    trades.append(trade(_last_time(trades) + 4 * BAR, "open", "open"))
    db = make_journal(tmp_path / "signals.db", trades)
    result, _ = run(tmp_path, prereg_dir, db)
    assert result.after_last == 1 and result.evaluation["n_closed"]["e1"] == 101


def test_bad_row_refuses(tmp_path: Path, prereg_dir: Path) -> None:
    trades = e1_set(101)
    trades[17]["row"]["gross_r"] = None
    db = make_journal(tmp_path / "signals.db", trades)
    with pytest.raises(ev.Refused) as caught:
        run(tmp_path, prereg_dir, db)
    assert caught.value.code == "bad_row" and trades[17]["row"]["id"] in caught.value.message
    assert not guard_of(tmp_path).exists()
    trades = e1_set(101)
    trades[5]["shadow"]["exit_time"] = None
    db = make_journal(tmp_path / "other.db", trades)
    with pytest.raises(ev.Refused) as caught:
        run(tmp_path, prereg_dir, db)
    assert caught.value.code == "bad_row" and "exit time" in caught.value.message


def test_refuses_an_older_schema(tmp_path: Path, prereg_dir: Path) -> None:
    path = tmp_path / "old.db"
    db = sqlite3.connect(str(path))
    db.execute("CREATE TABLE signals (id TEXT)")
    db.execute("PRAGMA user_version = 2")
    db.commit()
    db.close()
    with pytest.raises(ev.Refused) as caught:
        run(tmp_path, prereg_dir, path)
    assert caught.value.code == "schema"
    assert not guard_of(tmp_path).exists()


def test_refuses_without_the_start_key(tmp_path: Path, prereg_dir: Path) -> None:
    db = make_journal(tmp_path / "signals.db", e1_set(101), started_at=None)
    with pytest.raises(ev.Refused) as caught:
        run(tmp_path, prereg_dir, db)
    assert caught.value.code == "no_start"


def test_a_missing_journal_is_refused_and_never_created(tmp_path: Path, prereg_dir: Path) -> None:
    missing = tmp_path / "nothing.db"
    with pytest.raises(ev.Refused) as caught:
        run(tmp_path, prereg_dir, missing)
    assert caught.value.code == "no_journal"
    assert not missing.exists() and not guard_of(tmp_path).exists()


def test_a_file_that_is_not_a_journal_is_refused_and_releases_the_guard(tmp_path: Path, prereg_dir: Path) -> None:
    """Review 2026-12-21: a --db that is no SQLite file crashed with sqlite3.DatabaseError and left the guard at
    "running", blocking the one run although nothing had been seen."""
    path = tmp_path / "not-a-journal.db"
    path.write_bytes(b"this is not a database file\n" * 100)
    with pytest.raises(ev.Refused) as caught:
        run(tmp_path, prereg_dir, path)
    assert caught.value.code == "journal_unreadable"
    assert not guard_of(tmp_path).exists() and not (tmp_path / "reports").exists()


def test_only_the_rules_feed_is_evaluated(tmp_path: Path, prereg_dir: Path) -> None:
    """Pre-registration section 3: binance XAUUSDT M15, the server's one feed; rows of another feed never enter."""
    assert ev.RULE_FEED == FEED.key() == ("binance", "XAUUSDT", "M15")
    other = jn.Feed("binance", "XAUUSDT", "M5")
    db = make_journal(tmp_path / "other.db", [trade(int(START) + i * 4 * BAR, feed=other) for i in range(101)])
    with pytest.raises(ev.Refused) as caught:
        run(tmp_path, prereg_dir, db)
    assert caught.value.code == "other_feed" and "binance:XAUUSDT:M5" in caught.value.message
    assert not guard_of(tmp_path).exists() and not (tmp_path / "reports").exists()
    both = make_journal(tmp_path / "both.db", e1_set(101) + [trade(int(START) + 3 * BAR, feed=other)])
    with pytest.raises(ev.Refused) as caught:
        run(tmp_path, prereg_dir, both, feed=other.key())
    assert caught.value.code == "other_feed" and not guard_of(tmp_path).exists()


def test_several_feeds_need_a_feed(tmp_path: Path, prereg_dir: Path) -> None:
    other = jn.Feed("mt5", "XAUUSD", "M15")
    trades = e1_set(101) + [trade(int(START) + 3 * BAR, feed=other)]
    db = make_journal(tmp_path / "signals.db", trades)
    with pytest.raises(ev.Refused) as caught:
        run(tmp_path, prereg_dir, db)
    assert caught.value.code == "several_feeds"
    result, _ = run(tmp_path, prereg_dir, db, feed=FEED.key())
    assert result.feed == FEED.key() and result.counted == 101


def test_the_guard_is_taken_before_the_journal_is_read_and_stays_once_computed(
    tmp_path: Path, prereg_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = make_journal(tmp_path / "signals.db", e1_set(101))
    guard = guard_of(tmp_path)
    seen: list[dict[str, Any]] = []
    real_copy = ev.copy_journal

    def spy(source: Path, folder: Path) -> Path:
        seen.append(json.loads(guard.read_text(encoding="utf-8")))
        return real_copy(source, folder)

    def broken(_result: ev.E1Result) -> str:
        raise RuntimeError("the report could not be written")

    monkeypatch.setattr(ev, "copy_journal", spy)
    monkeypatch.setattr(ev, "report_en", broken)
    with pytest.raises(RuntimeError):
        run(tmp_path, prereg_dir, db)
    assert [s["state"] for s in seen] == ["running"]
    stored = json.loads(guard.read_text(encoding="utf-8"))
    assert stored["state"] == "evaluated" and isinstance(stored["passed"], bool)
    with pytest.raises(ev.Refused) as caught:
        run(tmp_path, prereg_dir, db)
    assert caught.value.code == "already_run" and len(seen) == 1


def test_a_crash_while_computing_keeps_the_guard(tmp_path: Path, prereg_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = make_journal(tmp_path / "signals.db", e1_set(101))

    def crash(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise ValueError("unexpected")

    monkeypatch.setattr(ev.er, "bootstrap", crash)
    with pytest.raises(ValueError):
        run(tmp_path, prereg_dir, db)
    assert json.loads(guard_of(tmp_path).read_text(encoding="utf-8"))["state"] == "running"


def test_refuses_a_second_run(tmp_path: Path, prereg_dir: Path) -> None:
    db = make_journal(tmp_path / "signals.db", e1_set(101))
    run(tmp_path, prereg_dir, db)
    with pytest.raises(ev.Refused) as caught:
        run(tmp_path, prereg_dir, db)
    assert caught.value.code == "already_run"


def test_the_journal_file_is_never_written(tmp_path: Path, prereg_dir: Path) -> None:
    (tmp_path / "data").mkdir()
    db = make_journal(tmp_path / "data" / "signals.db", e1_set(101))
    before = (hashlib.sha256(db.read_bytes()).hexdigest(), db.stat().st_mtime_ns, sorted(p.name for p in db.parent.iterdir()))
    run(tmp_path, prereg_dir, db)
    ev.status(db)
    after = (hashlib.sha256(db.read_bytes()).hexdigest(), db.stat().st_mtime_ns, sorted(p.name for p in db.parent.iterdir()))
    assert before == after


# --- the sample and the evaluated rows ----------------------------------------------------------------------


def test_the_evaluation_is_e1rule_on_the_journal_rows(tmp_path: Path, prereg_dir: Path) -> None:
    db = make_journal(tmp_path / "signals.db", e1_set(130))
    result, paths = run(tmp_path, prereg_dir, db)
    sha = ev.check_prereg(prereg_dir)["sha256"]
    assert result.evaluation == er.evaluate(sample_of(db), computed_at=NOW, prereg_sha256=sha)
    assert result.evaluation["n_closed"] == {"e1": 101, "pairs": 101}
    assert result.evaluated_rows == 101 and result.after_last == 29 and result.sample_rows == 130
    assert all(p.is_file() for p in paths) and paths[0].name.endswith("-e1-decision.md")
    assert paths[1].name.endswith("-e1-decision-mn.md")
    guard = json.loads(guard_of(tmp_path).read_text(encoding="utf-8"))
    assert guard["state"] == "evaluated" and guard["cut"] == result.evaluation["last_decided"]
    assert guard["passed"] is result.evaluation["passed"]


def test_rows_decided_after_the_101st_closed_e1_trade_are_left_out(tmp_path: Path, prereg_dir: Path) -> None:
    trades = e1_set(100)
    last = _last_time(trades)
    slow = trade(last + 4 * BAR, "tp", "tp", e1_exit_after=90)  # the 101st closed E1 trade, closing a day later
    quick = trade(last + 5 * BAR, "sl", "sl", e1_exit_after=1)  # decided later, closes first: never evaluated
    no_entry = trade(last + 3 * BAR, "no_entry", "tp")  # before the 101st: stays in, never counted
    db = make_journal(tmp_path / "signals.db", [*trades, slow, quick, no_entry])
    result, (en, _mn) = run(tmp_path, prereg_dir, db)
    assert result.evaluation["last_decided"] == slow["row"]["decided_at"]
    assert result.evaluated_rows == 102 and result.after_last == 1
    expected = er.evaluate([r for r in sample_of(db) if r["id"] != quick["row"]["id"]], computed_at=NOW,
                           prereg_sha256=result.prereg["sha256"])  # fmt: skip
    assert result.evaluation == expected
    assert "Sample rows decided after the last evaluated row (not evaluated): 1." in en.read_text(encoding="utf-8")


def test_kept_out_rows_are_counted_and_never_pooled(tmp_path: Path, prereg_dir: Path) -> None:
    base = e1_set(101)
    last = _last_time(base)
    extra = [
        trade(int(START) + 5 * BAR, "tp", "tp", lag=61.0),  # late_decided
        trade(int(START) + 6 * BAR, "sl", "sl", lag=1500.0),  # late_decided
        trade(int(START) + 7 * BAR, "tp", "tp", rules_version=2),  # other_rules
        trade(int(START) + 9 * BAR, None, "sl", sl_distance=11.0),  # sl_mismatch: E1 never worked out
        trade(int(START) + 10 * BAR, "tp", "tp", e1_tp_distance=20.0),  # tp_mismatch
        trade(int(START) + 11 * BAR, "tp", "no_entry"),  # entry_cut
        trade(last + 4 * BAR, "tp", "tp", origin="late"),  # not counted at all
    ]  # fmt: skip
    db = make_journal(tmp_path / "signals.db", base + extra, entry_cuts=[extra[5]["row"]["id"]])
    result, (en, mn) = run(tmp_path, prereg_dir, db)
    assert result.excluded == {"other_rules": 1, "sl_mismatch": 1, "tp_mismatch": 1, "entry_cut": 1, "late_decided": 2}
    assert result.counted == 107 and result.sample_rows == 101
    clean = make_journal(tmp_path / "clean.db", base)
    alone, _ = ev.run(clean, prereg_dir=prereg_dir, reports_dir=tmp_path / "r2", guard=tmp_path / "g2", clock=lambda: NOW)
    assert result.evaluation == alone.evaluation
    kept = result.descriptive["kept_out"]
    assert kept["late_decided"]["rows"] == 2 and kept["late_decided"]["e1"]["n"] == 2
    assert kept["sl_mismatch"]["e1"]["n"] == 0 and kept["sl_mismatch"]["c0"]["n"] == 1
    english = en.read_text(encoding="utf-8")
    assert "- late_decided: 2 rows; E1 closed n=2" in english and "- entry_cut: 1 rows" in english
    assert "Цагтаа шийдээгүй (60 секундээс хойш) дохио: 2 — тусад нь, холихгүй." in mn.read_text(encoding="utf-8")


def test_retry_pending_rows_are_named_with_their_age(tmp_path: Path, prereg_dir: Path) -> None:
    trades = e1_set(101)
    t = trades[30]["row"]["signal_time"] + BAR
    pending = trade(t, "retry", "tp")
    db = make_journal(tmp_path / "signals.db", [*trades, pending])
    result, (en, _mn) = run(tmp_path, prereg_dir, db)
    found = result.descriptive["retry_pending"]
    assert [x["id"] for x in found] == [pending["row"]["id"]]
    assert found[0]["age_days"] == pytest.approx((NOW - t) / DAY)
    assert result.evaluation["retry_pending"] == [[pending["row"]["id"], t]]
    assert f"{pending['row']['id']} ({(NOW - t) / DAY:.1f} days old)" in en.read_text(encoding="utf-8")


# --- the reports --------------------------------------------------------------------------------------------


def test_the_report_counts_trades_closed_after_the_freeze(tmp_path: Path, prereg_dir: Path) -> None:
    trades = e1_set(101)
    db = make_journal(tmp_path / "signals.db", trades)
    rows = er.evaluated_rows(sample_of(db))
    moments = sorted(er.close_moment(er.e1_class(r), r["sh_exit_time"]) for r in rows)
    freeze = moments[59] + 60.0  # 60 trades closed before the freeze, 41 after
    write_hashes(prereg_dir, "frozen " + datetime.fromtimestamp(freeze, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"))
    result, (en, mn) = run(tmp_path, prereg_dir, db)
    assert result.descriptive["closed_after_freeze"] == 41
    assert "- E1 trades that closed after the freeze: 41 of 101." in en.read_text(encoding="utf-8")
    assert "- Дүрмийг баталгаажуулсны дараа хаагдсан E1 арилжаа: 41 / 101." in mn.read_text(encoding="utf-8")
    assert "FROZEN AFTER THE SAMPLE CLOSED" not in en.read_text(encoding="utf-8")


def test_a_freeze_after_every_close_and_an_unknown_freeze_are_named(tmp_path: Path, prereg_dir: Path) -> None:
    db = make_journal(tmp_path / "signals.db", e1_set(101))
    write_hashes(prereg_dir, "frozen 2030-01-01 00:00:00 UTC")
    result, (en, mn) = run(tmp_path, prereg_dir, db)
    assert result.descriptive["closed_after_freeze"] == 0
    assert "- FROZEN AFTER THE SAMPLE CLOSED: every evaluated trade had closed before the rule was frozen." in en.read_text(encoding="utf-8")
    assert "- Дүрмийг үнэлсэн бүх арилжаа хаагдсаны дараа баталгаажуулсан." in mn.read_text(encoding="utf-8")
    write_hashes(prereg_dir, "frozen YYYY-MM-DD HH:MM:SS UTC")
    result, (en, mn) = ev.run(db, prereg_dir=prereg_dir, reports_dir=tmp_path / "r2", guard=tmp_path / "g2", clock=lambda: NOW)
    assert result.descriptive["closed_after_freeze"] is None
    assert "- Freeze time unknown (the hash file's frozen line could not be read)." in en.read_text(encoding="utf-8")
    assert "- Баталгаажуулсан цаг тодорхойгүй." in mn.read_text(encoding="utf-8")


def test_reports_show_n_beside_every_figure(tmp_path: Path, prereg_dir: Path) -> None:
    trades = e1_set(101)
    trades.append(trade(trades[10]["row"]["signal_time"] + BAR, "tp", "no_entry"))  # an E1 row without a pair
    db = make_journal(tmp_path / "signals.db", trades)
    result, (en, mn) = run(tmp_path, prereg_dir, db)
    n = result.evaluation["n_closed"]
    assert n == {"e1": 101, "pairs": 100}
    for path, labels in ((en, ("E1 mean net R", "C0 on the same signals", "E1 minus C0")),
                         (mn, ("E1 дундаж цэвэр R", "C0 (ижил дохио)", "Зөрүү E1 − C0"))):  # fmt: skip
        text = path.read_text(encoding="utf-8")
        header = next(line for line in text.splitlines() if line.startswith("|  | n |"))
        assert header.count("|") == 5
        for label, count in zip(labels, (n["e1"], n["pairs"], n["pairs"])):
            line = next(line for line in text.splitlines() if line.startswith(f"| {label} |"))
            assert line.split("|")[2].strip() == str(count), line
    english = en.read_text(encoding="utf-8")
    descriptive = english.split("## Descriptive only")[1].split("## What this means")[0]
    for line in descriptive.splitlines():
        if "mean" in line or "$0.30 " in line or "E1 +" in line or "E1 -" in line:
            assert "n=" in line, line
    assert "- BUY: E1 " in descriptive and "(n=" in descriptive
    assert "- E1 rows without a pair, by C0 class: no_entry 1." in descriptive
    assert "Win rates (TP / closed): E1 " in descriptive and "/101" in descriptive
    kept = english.split("## Kept out (never pooled)")[1].split("## Descriptive only")[0]
    assert all("n=" in line for line in kept.splitlines() if line.startswith("- "))


def test_reports_name_the_result_and_never_say_signal_in_mongolian(tmp_path: Path, prereg_dir: Path) -> None:
    for name, e1_win, c0_win, passed in (("good", 8, 3, True), ("poor", 3, 5, False)):
        db = make_journal(tmp_path / f"{name}.db", e1_set(101, e1_win=e1_win, c0_win=c0_win))
        result, (en, mn) = ev.run(
            db, prereg_dir=prereg_dir, reports_dir=tmp_path / f"rep-{name}", guard=tmp_path / f"{name}.evaluated", clock=lambda: NOW
        )  # fmt: skip
        assert result.evaluation["passed"] is passed
        english, mongolian = en.read_text(encoding="utf-8"), mn.read_text(encoding="utf-8")
        assert english.startswith("# E1 (TP 3.0 × ATR) in shadow: the pre-registered decision")
        assert mongolian.startswith("# E1 (TP 3.0 × ATR) ажиглалт: урьдчилан бүртгэсэн шийдвэр")
        assert ("## Result: PASSED" if passed else "## Result: NOT PASSED") in english
        assert ("## Дүн: ТЭНЦСЭН" if passed else "## Дүн: ТЭНЦЭЭГҮЙ") in mongolian
        if passed:
            assert "- Evidence for E1 in this sample only; nothing announced changes; the owner decides." in english
            assert "- Тэнцсэн ч энэ нь зөвхөн энэ түүврийн нотолгоо." in mongolian
        else:
            assert "this is not evidence that E1 is worse" in english and "no subset reopens it" in english
            assert "энэ нь E1 муу гэсэн нотолгоо биш" in mongolian
        assert english.rstrip().endswith("- Not a guarantee of future results.")
        assert mongolian.rstrip().endswith("- Ирээдүйн үр дүнгийн баталгаа биш.")
        assert "not financial advice" in english and "E1 is never announced" in english
        assert "Nothing here changes the live rule (C0)." in english
        assert "- The rule was fixed after part of the data was seen (pre-registration section 11)." in english
        assert "- Дүрмийг өгөгдлийн нэг хэсгийг харсны дараа тогтоосон (урьдчилсан бүртгэлийн 11-р хэсэг)." in mongolian
        assert "UTC өдөр:" in mongolian and "seed 20261221" in mongolian
        assert "дохио" in mongolian and "сигнал" not in mongolian.lower()
        assert result.prereg["sha256"] in english and "core/simulate.py LF SHA-256" in english


def _flat(n: int, e1_gross: float, c0_gross: float) -> list[dict[str, Any]]:
    """``n`` rows whose E1 and C0 trades both end at the time limit with the same gross R each (no spread)."""
    base = int(START // DAY) * DAY + 2 * 3600
    return [
        trade(base + (i // 8) * DAY + (i % 8) * 4 * BAR, "expired", "expired", e1_gross=e1_gross, c0_gross=c0_gross)
        for i in range(n)
    ]


@pytest.mark.parametrize(
    ("e1_gross", "c0_gross", "passed"),
    [
        # Cost per trade: $0.30 / $12 stop = 0.025 R, $0.60 = 0.05 R. E1 nets +0.015 R at $0.30 and -0.010 R at
        # $0.60; E1 - C0 = +0.54 R at both. Passes on the $0.30 bounds only: the stress is not part of the rule.
        (0.04, -0.5, True),
        # E1's lower bound is above 0 (+0.475 R), E1 - C0's is not (-0.1 R): not passed.
        (0.5, 0.6, False),
    ],
)  # fmt: skip
def test_the_pass_rule_uses_both_lower_bounds_at_030_only(
    tmp_path: Path, prereg_dir: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
    e1_gross: float, c0_gross: float, passed: bool,
) -> None:  # fmt: skip
    monkeypatch.setattr(ev, "PREREG_DIR", prereg_dir)
    monkeypatch.setattr(ev, "REPORTS_DIR", tmp_path / "rep")
    monkeypatch.setattr(ev, "DEFAULT_GUARD", tmp_path / f"{NAME}.evaluated")
    db = make_journal(tmp_path / "signals.db", _flat(101, e1_gross, c0_gross))
    assert ev.main(["--db", str(db)]) == 0
    out = capsys.readouterr().out.splitlines()
    guard = json.loads((tmp_path / f"{NAME}.evaluated").read_text(encoding="utf-8"))
    assert guard["passed"] is passed
    assert out[0] == f"{'PASSED' if passed else 'NOT PASSED'} (evaluated rows decided up to {ev.utc(guard['cut'])})"
    english = next((tmp_path / "rep").glob("*-e1-decision.md")).read_text(encoding="utf-8")
    assert f"\n## Result: {'PASSED' if passed else 'NOT PASSED'}\n" in english
    sample = sample_of(db)
    result = er.evaluate(sample)
    assert result["passed"] is passed
    assert result["e1"]["lo"] > 0 and result["e1"]["lo"] == pytest.approx(e1_gross - 0.025)
    assert result["diff"]["lo"] == pytest.approx(e1_gross - c0_gross)
    stress = result["stress_0.60"]
    if passed:  # the same rule on the $0.60 bounds would not pass
        assert stress["e1"]["lo"] < 0 and not er.passes(stress["e1"]["lo"], stress["diff"]["lo"])


def test_the_reports_name_the_python_and_numpy_versions(tmp_path: Path, prereg_dir: Path) -> None:
    """NumPy is not pinned and does not promise the same default_rng stream across versions: description only."""
    import platform

    import numpy as np

    db = make_journal(tmp_path / "signals.db", e1_set(101))
    result, (en, mn) = run(tmp_path, prereg_dir, db)
    assert result.descriptive["software"] == {"python": platform.python_version(), "numpy": np.__version__}
    line = f"Python {platform.python_version()}, NumPy {np.__version__}"
    assert f"- Software of the run: {line} (description only)." in en.read_text(encoding="utf-8")
    assert f"Ажилласан програм: {line} (тайлбар)." in mn.read_text(encoding="utf-8")


def test_an_absolute_db_path_is_never_recorded(tmp_path: Path, prereg_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2026-12-21: an absolute --db went into the guard and both reports as typed (a local folder)."""
    (tmp_path / "data").mkdir()
    db = make_journal(tmp_path / "data" / "signals.db", e1_set(101))
    result, (en, mn) = run(tmp_path, prereg_dir, db.resolve())
    guard = guard_of(tmp_path).read_text(encoding="utf-8")
    assert json.loads(guard)["db"] == "signals.db" and result.db == "signals.db"  # outside the repo: its name only
    for text in (guard, en.read_text(encoding="utf-8"), mn.read_text(encoding="utf-8")):
        assert str(tmp_path) not in text and tmp_path.as_posix() not in text and str(ROOT) not in text
    monkeypatch.setattr(ev, "ROOT", tmp_path.resolve())  # inside the "repo": relative to it
    result, _ = ev.run(db.resolve(), prereg_dir=prereg_dir, reports_dir=tmp_path / "r2", guard=tmp_path / "g2", clock=lambda: NOW)
    assert json.loads((tmp_path / "g2").read_text(encoding="utf-8"))["db"] == "data/signals.db" == result.db
    assert ev.shown_db(str(Path("data") / "signals.db")) == "data/signals.db" and ev.shown_db("signals.db") == "signals.db"


def test_the_guard_and_the_reports_carry_no_local_path(tmp_path: Path, prereg_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    make_journal(tmp_path / "signals.db", e1_set(101))
    monkeypatch.chdir(tmp_path)
    result, (en, mn) = run(tmp_path, prereg_dir, "signals.db")
    guard = guard_of(tmp_path).read_text(encoding="utf-8")
    assert json.loads(guard)["db"] == "signals.db"
    assert json.loads(guard)["reports"] == [en.name, mn.name]
    assert json.loads(guard)["nonstandard"] == ["prereg_dir", "reports_dir", "guard"]
    for text in (guard, en.read_text(encoding="utf-8"), mn.read_text(encoding="utf-8")):
        assert str(tmp_path) not in text and tmp_path.as_posix() not in text and str(ROOT) not in text
    assert "Journal: signals.db (a read-only copy)" in en.read_text(encoding="utf-8")
    assert result.db == "signals.db"


def test_the_evaluation_is_deterministic(tmp_path: Path, prereg_dir: Path) -> None:
    db = make_journal(tmp_path / "one.db", e1_set(110))
    first, (a, b) = ev.run(db, prereg_dir=prereg_dir, reports_dir=tmp_path / "r1", guard=tmp_path / "g1", clock=lambda: NOW)
    second, (c, d) = ev.run(db, prereg_dir=prereg_dir, reports_dir=tmp_path / "r2", guard=tmp_path / "g2", clock=lambda: NOW)
    assert first.evaluation == second.evaluation
    assert a.read_text(encoding="utf-8") == c.read_text(encoding="utf-8")
    assert b.read_text(encoding="utf-8") == d.read_text(encoding="utf-8")


# --- the command line ---------------------------------------------------------------------------------------


def test_main_exit_codes(
    tmp_path: Path, prereg_dir: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The command line has no path options: the standard paths are moved here for the test only.
    monkeypatch.setattr(ev, "PREREG_DIR", prereg_dir)
    monkeypatch.setattr(ev, "REPORTS_DIR", tmp_path / "rep")
    monkeypatch.setattr(ev, "DEFAULT_GUARD", prereg_dir / f"{NAME}.evaluated")
    early = make_journal(tmp_path / "early.db", e1_set(5))
    assert ev.main(["--db", str(early)]) == 2
    assert "REFUSED (before_gate)" in capsys.readouterr().out
    assert not (prereg_dir / f"{NAME}.evaluated").exists()
    ready = make_journal(tmp_path / "ready.db", e1_set(101))
    assert ev.main(["--db", str(ready)]) == 0
    out = capsys.readouterr().out
    guard = json.loads((prereg_dir / f"{NAME}.evaluated").read_text(encoding="utf-8"))
    assert guard["passed"] is False  # E1 wins 3 of 10 at TP 2 R: mean -0.1 R before cost
    assert out.splitlines()[0] == f"NOT PASSED (evaluated rows decided up to {ev.utc(guard['cut'])})"
    assert out.splitlines()[1] == "closed: E1 101, pairs 101; days 13" and "wrote" in out
    english = next((tmp_path / "rep").glob("*-e1-decision.md")).read_text(encoding="utf-8")
    assert "NON-STANDARD" not in english
    assert ep.guard_state(prereg_dir)["state"] == "evaluated"
    assert ev.main(["--db", str(ready)]) == 2
    assert "REFUSED (already_run)" in capsys.readouterr().out


@pytest.mark.parametrize("option", ["--guard", "--prereg-dir", "--reports"])
def test_the_command_line_cannot_move_the_guard_or_the_preregistration(tmp_path: Path, option: str) -> None:
    with pytest.raises(SystemExit) as caught:
        ev.main(["--db", str(tmp_path / "signals.db"), option, str(tmp_path)])
    assert caught.value.code == 2


def test_the_command_line_needs_a_journal_or_hashes(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        ev.main([])
    assert caught.value.code == 2 and "--db" in capsys.readouterr().err
    with pytest.raises(SystemExit) as caught:
        ev.main(["--status"])
    assert caught.value.code == 2


def test_hashes_print_the_lines_the_owner_freezes(tmp_path: Path, prereg_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert ev.main(["--hashes"]) == 0
    out = capsys.readouterr().out
    assert f"# Code at freeze (LF form): backend/app/core/e1rule.py {lf(ep.E1RULE_PATH)}\n" in out
    assert "backend/app/core/simulate.py" in out and "backend/app/core/shadow.py" in out
    for suffix in (".md", ".json"):
        assert f"{lf(PREREG / (NAME + suffix))}  {NAME}{suffix}\n" in out
    (prereg_dir / f"{NAME}.sha256").write_text(out + FROZEN_LINE + "\n", encoding="utf-8")
    found = ep.check(prereg_dir)
    assert found["ok"] and ep.code_problems(found["json"]) == []
    assert ev.freeze_code_hashes(prereg_dir) == ev.code_hashes_now()


def test_status_prints_counts_and_the_state_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    trades = e1_set(30) + [trade(int(START) + 5 * BAR, "tp", "tp", lag=90.0)]
    db = make_journal(tmp_path / "signals.db", trades)

    def never(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("--status computed a statistic")

    monkeypatch.setattr(ev.er, "bootstrap", never)
    monkeypatch.setattr(ev, "write_guard", never)
    assert ev.main(["--db", str(db), "--status"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["counted"] == 31 and shown["sample"] == 30 and shown["closed_e1"] == 30 and shown["gate"] == 101
    assert shown["excluded"]["late_decided"] == 1 and shown["prereg"]["state"] in ep.STATES
    assert shown["feed"] == "binance:XAUUSDT:M15"
    assert shown["retry_pending"] == []  # no uncertain row a later M1 retry could settle


def test_status_lists_the_rows_a_later_m1_retry_could_still_settle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pre-registration section 9: the owner runs the one evaluation only after the youngest such row is older than
    the server's candle window; --status names them (E1 or C0 uncertain for no_fine_data and the like) with their age."""
    e1_retry, c0_retry = int(START) + 5 * BAR, int(START) + 6 * BAR
    trades = e1_set(30) + [trade(e1_retry, "retry", "tp"), trade(c0_retry, "tp", "retry"),
                           trade(int(START) + 7 * BAR, "ambiguous", "tp")]  # fmt: skip
    db = make_journal(tmp_path / "signals.db", trades)
    monkeypatch.setattr(ev.er, "bootstrap", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("a statistic")))
    shown = ev.status(db, clock=lambda: NOW)
    assert shown["closed_e1"] == 31 and shown["sample"] == 33  # before the gate: the whole sample is looked at
    assert shown["retry_pending"] == [
        {"id": jn.signal_id(1, "BUY", t), "signal_time": t, "age_days": round((NOW - t) / DAY, 1)} for t in (e1_retry, c0_retry)
    ]  # a fine tie (ambiguous) is final, never listed


def test_status_refuses_a_file_that_is_not_a_journal_with_exit_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bad = tmp_path / "bad.db"
    bad.write_text("this is not a SQLite file\n", encoding="utf-8")
    assert ev.main(["--db", str(bad), "--status"]) == 2
    assert "REFUSED (journal_unreadable)" in capsys.readouterr().out
    assert bad.read_text(encoding="utf-8") == "this is not a SQLite file\n"
