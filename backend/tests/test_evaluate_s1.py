"""backend/scripts/evaluate_s1.py: the one offline evaluation of the S1 pre-registration.

Temporary journals only (built with the journal's own migration, rows written with SQL); never data/*.db.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from backend.app import journal as jn
from backend.app.core import quality as q
from backend.scripts import evaluate_s1 as ev

ROOT = Path(__file__).resolve().parents[2]
PREREG = ROOT / "docs" / "prereg"
FEED = jn.Feed("binance", "XAUUSDT", "M15")
START = 1_800_000_000.0  # 2027-01-15 08:00 UTC
BAR = 900
DAY = 86_400


# --- fixtures -----------------------------------------------------------------------------------------------


@pytest.fixture()
def prereg_dir(tmp_path: Path) -> Path:
    """A copy of the real pre-registration with a hash file made here (the real one is written at freeze time)."""
    folder = tmp_path / "prereg"
    folder.mkdir()
    lines = []
    sources = [PREREG / f"{ev.PREREG_NAME}{suffix}" for suffix in (".md", ".json")]
    sources += sorted(PREREG.glob(f"{ev.PREREG_NAME}.addendum*"))
    for source in sources:
        shutil.copyfile(source, folder / source.name)
        lines.append(f"{hashlib.sha256(source.read_bytes()).hexdigest()}  {source.name}")
    (folder / f"{ev.PREREG_NAME}.sha256").write_text("\n".join([*lines, "frozen 2026-12-10 12:00:00 UTC", ""]), encoding="utf-8")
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


GROSS = {"tp": 4 / 3, "sl": -1.0}


def trade(
    t: int,
    *,
    cls: str = "tp",
    s1: int | None = 1,
    side: str = "BUY",
    origin: str = "live",
    lag: float = 5.0,
    diag: bool = True,
    rules_version: int = 1,
    gross: float | None = None,
    exit_after: int = 4,
    reason: str | None = None,
    entry_from: float | None = None,
    since_back: int = BAR,
    run_first_close: float | None = None,
    feed: jn.Feed = FEED,
) -> dict[str, Any]:
    """One journal row and its diagnostics, as plain dicts (``cls``: tp, sl, expired, no_entry, open, ambiguous)."""
    sign = 1 if side == "BUY" else -1
    fill, sl_distance = 2000.0, 10.0
    row: dict[str, Any] = {
        "source": feed.source, "source_symbol": feed.symbol, "timeframe": feed.timeframe,
        "id": jn.signal_id(rules_version, side, t), "rules_version": rules_version, "side": side, "signal_time": t,
        "candle_time": t - BAR, "decided_at": t + lag, "origin": origin, "entry": fill, "zone_low": fill - 1,
        "zone_high": fill + 1, "expires_at": t + 2 * BAR, "sl": fill - sign * sl_distance, "tp": fill + sign * 13.0,
        "sl_distance": sl_distance, "tp_distance": 13.0, "atr": 8.0,
    }  # fmt: skip
    if cls in ("tp", "sl", "expired"):
        g = gross if gross is not None else GROSS.get(cls, 0.2)
        exit_time = t + exit_after * BAR + (BAR if cls == "expired" else 0)
        row.update(
            state="win" if g > 0.05 else "loss" if g < -0.05 else "breakeven", fill_price=fill, fill_time=t,
            stop_loss=fill - sign * sl_distance, take_profit=fill + sign * 13.0, exit_price=fill + sign * g * sl_distance,
            exit_time=exit_time, exit_reason={"tp": "tp", "sl": "sl", "expired": "time"}[cls], gross_r=g,
            net_r=g - 0.3 / sl_distance, cost_usd=0.3,
        )  # fmt: skip
    elif cls == "no_entry":
        row.update(state="no_entry")
    elif cls == "open":
        row.update(state="open", fill_price=fill, fill_time=t, stop_loss=fill - sign * sl_distance)
    elif cls == "ambiguous":
        row.update(state="uncertain", fill_price=fill, fill_time=t, stop_loss=fill - sign * sl_distance, uncertain_reason="fine_tie")
    else:
        raise ValueError(cls)
    d: dict[str, Any] | None = None
    if diag:
        eligible = reason is None
        d = {
            "source": feed.source, "source_symbol": feed.symbol, "timeframe": feed.timeframe, "id": row["id"],
            "diag_version": 1, "computed_at": t + lag, "backfilled": 0, "context_complete": 1, "swing_def": "A",
            "swing_since": t - since_back, "swing_rep_index": None if s1 is None else (1 if s1 else 2),
            "swing_index_complete": 1 if eligible else 0, "s1": s1 if eligible else None, "s1_reason": reason,
            "run_first_close": run_first_close, "entry_from": entry_from,
        }  # fmt: skip
    return {"row": row, "diag": d}


def backfilled(item: dict[str, Any]) -> dict[str, Any]:
    item["diag"]["backfilled"] = 1
    return item


def make_journal(path: Path, trades: list[dict[str, Any]], *, started_at: float | None = START, frozen: dict | None = None) -> Path:
    db = sqlite3.connect(str(path), isolation_level=None)
    try:
        jn.migrate(db, path, FEED)
        if started_at is not None:
            db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (ev.START_KEY, repr(float(started_at))))
        if frozen is not None:
            db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (ev.EVALUATION_KEY, json.dumps(frozen)))
        for item in trades:
            _insert(db, "signals", item["row"])
            if item["diag"] is not None:
                _insert(db, "signal_diagnostics", item["diag"])
    finally:
        db.close()
    return path


def forward_set(n_s1: int, n_skipped: int = 60, *, seed: int = 7, first: float = START) -> list[dict[str, Any]]:
    """``n_s1`` closed S1 trades and ``n_skipped`` closed skipped ones over many UTC days, distinct exit candles."""
    rng = np.random.default_rng(seed)
    out = []
    t = int(first // BAR) * BAR + 2 * BAR
    kinds = []
    kinds += [1] * n_s1
    kinds += [0] * n_skipped
    order = rng.permutation(len(kinds))
    for k in order:
        cls = ["tp", "sl", "expired"][int(rng.integers(0, 3))]
        gross = {"tp": 4 / 3, "sl": -1.0, "expired": float(rng.normal(0.1, 0.4))}[cls]
        if kinds[k] == 1:
            gross += 0.05  # a small edge for S1
        out.append(trade(t, cls=cls, s1=int(kinds[k]), side="BUY" if rng.random() < 0.5 else "SELL", gross=gross))
        t += int(rng.integers(3, 30)) * BAR  # spread over many days
    return out


def run(tmp_path: Path, prereg_dir: Path, db: Path, **kwargs: Any) -> tuple[ev.Result, tuple[Path, Path]]:
    return ev.run(
        db, prereg_dir=prereg_dir, reports_dir=tmp_path / "reports", guard=tmp_path / "guard" / "s1.evaluated",
        clock=lambda: 1_830_000_000.0, **kwargs,
    )  # fmt: skip


def sample_rows(db: Path) -> list[dict[str, Any]]:
    data = ev.read_journal(db)
    return ev.build_sample(data.rows, data.started_at).forward


# --- the pre-registration -----------------------------------------------------------------------------------


def test_script_numbers_equal_the_preregistration_json() -> None:
    data = json.loads((PREREG / f"{ev.PREREG_NAME}.json").read_text(encoding="utf-8"))
    assert data["name"] == ev.PREREG_NAME
    assert data["gate"]["min_closed_s1"] == ev.MIN_CLOSED_S1 == 100
    assert data["statistics"]["resamples"] == ev.RESAMPLES == 10_000
    assert data["statistics"]["seed"] == ev.SEED == 20261210
    assert (data["outcomes"]["costs_usd_round_trip"]["primary"], data["outcomes"]["costs_usd_round_trip"]["stress"]) == ev.COSTS
    assert data["frozen_rule"]["span_seconds"] == ev.SPAN_SECONDS == 86_400
    assert data["outcomes"]["late_fill_fix"]["late_fill_tolerance_seconds"] == ev.LATE_FILL_TOLERANCE == 60
    assert data["storage"]["schema_version"] == ev.MIN_SCHEMA == 5
    assert data["storage"]["diag_version"] == ev.DIAG_VERSION == 1
    assert data["frozen_rule"]["definition"] == ev.SWING_DEF and data["storage"]["k"] == ev.SWING_K
    assert data["samples"]["forward"]["rules_version"] == ev.RULES_VERSION
    assert data["pass_rule"]["cost"] == ev.PRIMARY_COST


def test_core_quality_agrees_with_the_preregistration() -> None:
    ev.check_code()  # raises when core/quality.py's frozen numbers or span bound differ


def test_prereg_md_names_the_frozen_rule_and_the_honesty_lines() -> None:
    text = (PREREG / f"{ev.PREREG_NAME}.md").read_text(encoding="utf-8")
    for needed in (
        "S1 RULE, VERSION 1", "confirmed_at <= t", "86,400", "s1 = NULL otherwise", "selection.S1.started_at",
        "10,000", "20261210", "lower bound of the S1 mean is above 0 AND the lower bound of S1 minus C0 is above 0",
        "proves nothing", "first signal after the swing is confirmed", "run_first_close", "never announced",
    ):  # fmt: skip
        assert needed in text, needed
    assert "сигнал" not in text


def test_refuses_without_the_hash_file(tmp_path: Path, prereg_dir: Path) -> None:
    (prereg_dir / f"{ev.PREREG_NAME}.sha256").unlink()
    with pytest.raises(ev.Refused) as caught:
        ev.check_prereg(prereg_dir)
    assert caught.value.code == "prereg_hash_missing"


def test_refuses_a_changed_preregistration(prereg_dir: Path) -> None:
    md = prereg_dir / f"{ev.PREREG_NAME}.md"
    md.write_text(md.read_text(encoding="utf-8") + "\nedited after the freeze\n", encoding="utf-8")
    with pytest.raises(ev.Refused) as caught:
        ev.check_prereg(prereg_dir)
    assert caught.value.code == "prereg_changed"


def test_refuses_a_hash_file_without_the_json(prereg_dir: Path) -> None:
    sums = prereg_dir / f"{ev.PREREG_NAME}.sha256"
    sums.write_text("\n".join(line for line in sums.read_text().splitlines() if ".json" not in line), encoding="utf-8")
    with pytest.raises(ev.Refused) as caught:
        ev.check_prereg(prereg_dir)
    assert caught.value.code == "prereg_hash_incomplete"


def test_reads_the_hash_file(prereg_dir: Path) -> None:
    found = ev.check_prereg(prereg_dir)
    assert found["sha256"] == hashlib.sha256((PREREG / f"{ev.PREREG_NAME}.md").read_bytes()).hexdigest()
    assert found["frozen"] == "2026-12-10 12:00:00 UTC"
    # Changed on purpose (2026-12-17): addendum 2, the market-hours filter of C0.
    assert found["addenda"] == [f"{ev.PREREG_NAME}.addendum-1.md", f"{ev.PREREG_NAME}.addendum-2.md"]
    assert found["structure_sha256"] == json.loads((PREREG / f"{ev.PREREG_NAME}.json").read_text(encoding="utf-8"))[
        "frozen_rule"]["structure_py_sha256"]  # fmt: skip


def test_comment_lines_in_the_hash_file_are_allowed(prereg_dir: Path) -> None:
    sums = prereg_dir / f"{ev.PREREG_NAME}.sha256"
    sums.write_text("# SHA-256 of each file; line endings are not part of it (addendum 1, A2)\n" + sums.read_text(encoding="utf-8"), encoding="utf-8")
    assert ev.check_prereg(prereg_dir)["frozen"] == "2026-12-10 12:00:00 UTC"


def test_an_addendum_must_be_named_in_the_hash_file(prereg_dir: Path) -> None:
    extra = prereg_dir / f"{ev.PREREG_NAME}.addendum-9.md"
    extra.write_text("an addendum nobody froze\n", encoding="utf-8")
    with pytest.raises(ev.Refused) as caught:
        ev.check_prereg(prereg_dir)
    assert caught.value.code == "prereg_hash_incomplete" and extra.name in caught.value.message
    sums = prereg_dir / f"{ev.PREREG_NAME}.sha256"
    sums.write_text(sums.read_text(encoding="utf-8") + f"{hashlib.sha256(extra.read_bytes()).hexdigest()}  {extra.name}\n", encoding="utf-8")
    assert extra.name in ev.check_prereg(prereg_dir)["addenda"]


def test_the_addendum_documents_the_error_reason_and_the_hash_convention() -> None:
    text = " ".join((PREREG / f"{ev.PREREG_NAME}.addendum-1.md").read_text(encoding="utf-8").split())
    for needed in (
        "s1_reason = 'error'", "s1 is NULL, never 0", "index_incomplete", "never as Skipped", "core.autocrlf",
        "6ea6a450", "outcome_at", "created exclusively before the journal", "rules_version",
        "before the forward sample started",
    ):  # fmt: skip
        assert needed in text, needed
    assert "сигнал" not in text


@pytest.mark.parametrize("form", ["lf", "crlf"])
def test_line_endings_are_not_part_of_a_frozen_hash(prereg_dir: Path, form: str) -> None:
    """A checkout with other line endings passes; any other byte change is still refused (addendum 1, A2)."""
    for path in prereg_dir.glob(f"{ev.PREREG_NAME}.*"):
        if path.suffix == ".sha256":
            continue
        data = path.read_bytes().replace(b"\r\n", b"\n")
        path.write_bytes(data if form == "lf" else data.replace(b"\n", b"\r\n"))
    assert ev.check_prereg(prereg_dir)["sha256"] == hashlib.sha256((PREREG / f"{ev.PREREG_NAME}.md").read_bytes()).hexdigest()
    md = prereg_dir / f"{ev.PREREG_NAME}.md"
    md.write_bytes(md.read_bytes().replace(b"S1 RULE, VERSION 1", b"S1 RULE, VERSION 2"))
    with pytest.raises(ev.Refused) as caught:
        ev.check_prereg(prereg_dir)
    assert caught.value.code == "prereg_changed"


def test_the_md_and_the_json_freeze_the_same_structure_hash() -> None:
    frozen = json.loads((PREREG / f"{ev.PREREG_NAME}.json").read_text(encoding="utf-8"))["frozen_rule"]["structure_py_sha256"]
    assert f"`{frozen}`" in (PREREG / f"{ev.PREREG_NAME}.md").read_text(encoding="utf-8")


def test_core_structure_is_checked_against_its_frozen_hash(tmp_path: Path) -> None:
    frozen = json.loads((PREREG / f"{ev.PREREG_NAME}.json").read_text(encoding="utf-8"))["frozen_rule"]["structure_py_sha256"]
    assert ev.STRUCTURE_PATH.name == "structure.py" and ev.STRUCTURE_PATH.parent.name == "core"
    lf = ev.STRUCTURE_PATH.read_bytes().replace(b"\r\n", b"\n")
    for name, data in (("lf.py", lf), ("crlf.py", lf.replace(b"\n", b"\r\n"))):
        copy = tmp_path / name
        copy.write_bytes(data)
        ev.check_code(frozen, copy)  # either checkout passes
    changed = tmp_path / "changed.py"
    changed.write_bytes(lf.replace(b"k", b"K", 1))
    with pytest.raises(ev.Refused) as caught:
        ev.check_code(frozen, changed)
    assert caught.value.code == "code_differs_from_prereg" and "core/structure.py" in caught.value.message
    with pytest.raises(ev.Refused):
        ev.check_code(frozen, tmp_path / "missing.py")


# --- refusals -----------------------------------------------------------------------------------------------


def test_refuses_before_the_gate_and_writes_nothing(tmp_path: Path, prereg_dir: Path) -> None:
    db = make_journal(tmp_path / "signals.db", forward_set(99))
    with pytest.raises(ev.Refused) as caught:
        run(tmp_path, prereg_dir, db)
    assert caught.value.code == "before_gate" and "99 / 100" in caught.value.message
    assert not (tmp_path / "guard" / "s1.evaluated").exists()  # released: nothing was computed
    assert not (tmp_path / "reports").exists()


def test_the_guard_is_taken_before_the_journal_is_read_and_stays_once_computed(
    tmp_path: Path, prereg_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = make_journal(tmp_path / "signals.db", forward_set(100))
    guard = tmp_path / "guard" / "s1.evaluated"
    seen: list[dict[str, Any]] = []
    real_copy = ev.copy_journal

    def spy(source: Path, folder: Path) -> Path:
        seen.append(json.loads(guard.read_text(encoding="utf-8")))
        return real_copy(source, folder)

    def broken(_result: ev.Result) -> str:
        raise RuntimeError("the report could not be written")

    monkeypatch.setattr(ev, "copy_journal", spy)
    monkeypatch.setattr(ev, "report_en", broken)
    with pytest.raises(RuntimeError):
        run(tmp_path, prereg_dir, db)
    assert [s["state"] for s in seen] == ["running"]  # the guard existed before the journal was read
    assert json.loads(guard.read_text(encoding="utf-8"))["state"] == "evaluated"  # kept: the result was computed
    with pytest.raises(ev.Refused) as caught:
        run(tmp_path, prereg_dir, db)
    assert caught.value.code == "already_run" and len(seen) == 1  # refused before reading the journal again


def test_a_crash_while_computing_keeps_the_guard(tmp_path: Path, prereg_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = make_journal(tmp_path / "signals.db", forward_set(100))

    def crash(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise ValueError("unexpected")

    monkeypatch.setattr(ev.q, "evaluate", crash)
    with pytest.raises(ValueError):
        run(tmp_path, prereg_dir, db)
    guard = tmp_path / "guard" / "s1.evaluated"
    assert json.loads(guard.read_text(encoding="utf-8"))["state"] == "running"  # only the owner removes it


def test_refuses_a_second_run(tmp_path: Path, prereg_dir: Path) -> None:
    db = make_journal(tmp_path / "signals.db", forward_set(100))
    run(tmp_path, prereg_dir, db)
    with pytest.raises(ev.Refused) as caught:
        run(tmp_path, prereg_dir, db)
    assert caught.value.code == "already_run"


def test_a_changed_structure_module_is_refused_before_the_guard(
    tmp_path: Path, prereg_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    changed = tmp_path / "structure.py"
    changed.write_bytes(ev.STRUCTURE_PATH.read_bytes() + b"\n# edited after the freeze\n")
    monkeypatch.setattr(ev, "STRUCTURE_PATH", changed)
    db = make_journal(tmp_path / "signals.db", forward_set(100))
    with pytest.raises(ev.Refused) as caught:
        run(tmp_path, prereg_dir, db)
    assert caught.value.code == "code_differs_from_prereg"
    assert not (tmp_path / "guard" / "s1.evaluated").exists() and not (tmp_path / "reports").exists()


def test_refuses_an_older_schema(tmp_path: Path, prereg_dir: Path) -> None:
    path = tmp_path / "old.db"
    db = sqlite3.connect(str(path))
    db.execute("CREATE TABLE signals (id TEXT)")
    db.execute("PRAGMA user_version = 4")
    db.commit()
    db.close()
    with pytest.raises(ev.Refused) as caught:
        run(tmp_path, prereg_dir, path)
    assert caught.value.code == "schema"


def test_refuses_without_the_start_key(tmp_path: Path, prereg_dir: Path) -> None:
    db = make_journal(tmp_path / "signals.db", forward_set(100), started_at=None)
    with pytest.raises(ev.Refused) as caught:
        run(tmp_path, prereg_dir, db)
    assert caught.value.code == "no_start"


def test_a_missing_journal_is_refused_and_never_created(tmp_path: Path, prereg_dir: Path) -> None:
    missing = tmp_path / "nothing.db"
    with pytest.raises(ev.Refused) as caught:
        run(tmp_path, prereg_dir, missing)
    assert caught.value.code == "no_journal"
    assert not missing.exists()


def test_several_feeds_need_a_feed(tmp_path: Path, prereg_dir: Path) -> None:
    other = jn.Feed("mt5", "XAUUSD", "M15")
    trades = forward_set(100) + [trade(int(START) + 3 * BAR, feed=other)]
    db = make_journal(tmp_path / "signals.db", trades)
    with pytest.raises(ev.Refused) as caught:
        run(tmp_path, prereg_dir, db)
    assert caught.value.code == "several_feeds"
    result, _ = run(tmp_path, prereg_dir, db, feed=FEED.key())
    assert result.feed == FEED.key()


# --- the journal is only read -------------------------------------------------------------------------------


def test_the_journal_file_is_never_written(tmp_path: Path, prereg_dir: Path) -> None:
    (tmp_path / "data").mkdir()
    db = make_journal(tmp_path / "data" / "signals.db", forward_set(100))
    before = (hashlib.sha256(db.read_bytes()).hexdigest(), db.stat().st_mtime_ns, sorted(p.name for p in db.parent.iterdir()))
    run(tmp_path, prereg_dir, db)
    after = (hashlib.sha256(db.read_bytes()).hexdigest(), db.stat().st_mtime_ns, sorted(p.name for p in db.parent.iterdir()))
    assert before == after


# --- the sample ---------------------------------------------------------------------------------------------


def test_late_replay_and_ineligible_rows_never_enter(tmp_path: Path, prereg_dir: Path) -> None:
    base = forward_set(100)
    last = max(item["row"]["signal_time"] for item in base)
    extra = [
        trade(last + 10 * BAR, origin="late", cls="tp"),
        trade(last + 12 * BAR, origin="replay", cls="tp"),
        trade(last + 14 * BAR, origin="replay", cls="sl", s1=1),
        trade(last + 16 * BAR, diag=False, cls="tp"),
        trade(last + 18 * BAR, reason="span", cls="tp"),
        trade(last + 20 * BAR, reason="hole", cls="sl"),
        trade(last + 22 * BAR, rules_version=2, cls="tp"),
        trade(last + 24 * BAR, lag=600.0, entry_from=None, cls="tp"),  # a late fill without the fix
        backfilled(trade(last + 26 * BAR, cls="tp")),
        trade(int(START) - 40 * BAR, cls="tp", s1=1),  # live, decided before the start: pre-start block
        trade(int(START) - 80 * BAR, cls="sl", s1=0),
    ]
    db = make_journal(tmp_path / "signals.db", base + extra)
    result, _ = run(tmp_path, prereg_dir, db)
    assert result.excluded == {
        "late": 1, "replay": 2, "no_diag": 1, "index_incomplete": 2, "pre_fix_late_fill": 1, "other_rules": 1,
        "backfilled": 1,
    }  # fmt: skip
    assert result.ineligible == {"hole": 1, "span": 1}
    assert result.forward_rows == len(base)
    assert result.pre_start is not None and result.pre_start["rows"] == 2
    ids = {item["row"]["id"] for item in base}
    assert {r["id"] for r in sample_rows(db)} == ids


def test_the_forward_sample_is_the_servers(tmp_path: Path) -> None:
    base = forward_set(30, n_skipped=20)
    last = max(item["row"]["signal_time"] for item in base)
    extra = [
        trade(last + 10 * BAR, origin="late"), trade(last + 12 * BAR, origin="replay"), trade(last + 14 * BAR, diag=False),
        trade(last + 16 * BAR, reason="span"), trade(last + 18 * BAR, lag=600.0, entry_from=None),
        trade(last + 20 * BAR, lag=600.0, entry_from=last + 20 * BAR + 600.0), backfilled(trade(int(START) - 8 * BAR)),
        trade(int(START) - 40 * BAR), trade(int(START) - 44 * BAR, cls="open", s1=0),
        trade(int(START) - 48 * BAR, reason="span"), trade(int(START) - 52 * BAR, lag=600.0, entry_from=None),
        trade(int(START) - 56 * BAR, reason="error"), trade(int(START) - 60 * BAR, diag=False),
    ]  # fmt: skip
    db = make_journal(tmp_path / "signals.db", base + extra)
    journal = jn.Journal(db, FEED)
    try:
        server = jn.split_samples(journal.quality_rows(), START)
    finally:
        journal.close()
    data = ev.read_journal(db)
    mine = ev.build_sample(data.rows, data.started_at)
    assert [r["id"] for r in mine.forward] == [r["id"] for r in server["forward"]]
    assert sorted(r["id"] for r in mine.pre_start) == sorted(r["id"] for r in server["pre_start"])
    assert len(mine.pre_start) == 3


def test_the_error_reason_is_excluded_and_never_skipped(tmp_path: Path, prereg_dir: Path) -> None:
    """The journal's safety reason 'error' (addendum 1, A1): s1 NULL, counted under index_incomplete."""
    base = forward_set(100, n_skipped=5)
    last = max(item["row"]["signal_time"] for item in base)
    errors = [trade(last + (i + 2) * 4 * BAR, reason="error", cls="tp", s1=1) for i in range(3)]
    db = make_journal(tmp_path / "signals.db", base + errors)
    result, _ = run(tmp_path, prereg_dir, db)
    assert result.ineligible == {"error": 3}
    assert result.excluded["index_incomplete"] == 3
    forward = sample_rows(db)
    assert sum(1 for r in forward if r["s1"] == 0) == 5
    assert not {item["row"]["id"] for item in errors} & {r["id"] for r in forward}


def test_a_late_fill_with_the_fix_stays_in(tmp_path: Path) -> None:
    item = trade(int(START) + 4 * BAR, lag=600.0, entry_from=START + 4 * BAR + 600.0)
    db = make_journal(tmp_path / "signals.db", [item])
    assert [r["id"] for r in sample_rows(db)] == [item["row"]["id"]]


def test_null_s1_is_never_counted_as_skipped(tmp_path: Path, prereg_dir: Path) -> None:
    base = forward_set(100, n_skipped=10)
    last = max(item["row"]["signal_time"] for item in base)
    nulls = [trade(last + (i + 2) * 4 * BAR, reason="no_anchor", cls="sl") for i in range(7)]
    db = make_journal(tmp_path / "signals.db", base + nulls)
    result, _ = run(tmp_path, prereg_dir, db)
    skipped_ids = {r["id"] for r in sample_rows(db) if r["s1"] == 0}
    assert len(skipped_ids) == 10
    assert result.stats["skipped"]["selected"] <= 10
    assert result.excluded["index_incomplete"] == 7


# --- the evaluation -----------------------------------------------------------------------------------------


def test_offline_evaluation_is_core_quality_on_the_cut_sample(tmp_path: Path, prereg_dir: Path) -> None:
    trades = forward_set(130, n_skipped=80)
    db = make_journal(tmp_path / "signals.db", trades)
    result, paths = run(tmp_path, prereg_dir, db)
    forward = sample_rows(db)
    cut = ev.offline_cut(forward)
    sha = ev.check_prereg(prereg_dir)["sha256"]
    expected = q.evaluate(ev.at_cut(forward, cut), ev.PRIMARY_COST, computed_at=1_830_000_000.0, prereg_sha256=sha)
    assert result.cut_source == "offline" and result.cut == cut
    assert result.evaluation == expected == result.derived
    assert result.evaluation["n_closed"]["s1"] == 100  # the 100th close; later closes count as still open
    assert result.after_cut + result.rows_at_cut == result.forward_rows
    assert all(p.is_file() for p in paths)
    assert (tmp_path / "guard" / "s1.evaluated").is_file()


def test_the_cut_counts_later_closes_as_open() -> None:
    t = int(START) + 8 * BAR
    late_close = trade(t, cls="tp", exit_after=40)["row"] | {"s1": 1}
    early_close = trade(t + BAR, cls="sl", exit_after=1)["row"] | {"s1": 1}
    cut = float(early_close["exit_time"] // BAR * BAR + BAR)
    rows = ev.at_cut([late_close, early_close], cut)
    assert [ev.outcome_class(r) for r in rows] == ["open", "sl"]
    assert ev.close_moment(early_close) == cut


def test_the_frozen_evaluation_is_the_result(tmp_path: Path, prereg_dir: Path) -> None:
    trades = forward_set(120)
    probe = make_journal(tmp_path / "probe.db", trades)
    forward = sample_rows(probe)
    cut = ev.offline_cut(forward) + 3 * BAR
    sha = ev.check_prereg(prereg_dir)["sha256"]
    frozen = json.loads(json.dumps(jn.frozen_evaluation(ev.at_cut(forward, cut), cut, sha)))  # as the server writes it
    db = make_journal(tmp_path / "signals.db", trades, frozen=frozen)
    result, paths = run(tmp_path, prereg_dir, db)
    assert result.cut_source == "frozen" and result.cut == cut
    assert result.evaluation == frozen
    assert result.differences == []
    assert "equals the frozen evaluation" in paths[0].read_text(encoding="utf-8")


def test_a_differing_frozen_evaluation_stands_and_the_difference_is_named(tmp_path: Path, prereg_dir: Path) -> None:
    trades = forward_set(120)
    probe = make_journal(tmp_path / "probe.db", trades)
    forward = sample_rows(probe)
    cut = ev.offline_cut(forward)
    frozen = json.loads(json.dumps(q.evaluate(ev.at_cut(forward, cut), ev.PRIMARY_COST, computed_at=cut, prereg_sha256="0" * 64)))
    frozen["s1"]["mean"] = frozen["s1"]["mean"] + 0.5
    db = make_journal(tmp_path / "signals.db", trades, frozen=frozen)
    result, paths = run(tmp_path, prereg_dir, db)
    assert result.evaluation == frozen
    assert any(d.startswith("s1.mean:") for d in result.differences)
    assert any(d.startswith("prereg_sha256:") for d in result.differences)
    assert "The frozen one stands" in paths[0].read_text(encoding="utf-8")


def _as_the_server_saw_them(forward: list[dict[str, Any]], freeze: float, retry_id: str) -> list[dict[str, Any]]:
    """The forward rows as the tracker held them at ``freeze`` (its own clock): recorded by then, and each
    outcome saved after it not there yet (the retry row was still uncertain, waiting for its M1 minutes)."""
    out = []
    for row in forward:
        if row["computed_at"] > freeze:
            continue
        if row.get("outcome_at") is not None and row["outcome_at"] > freeze:
            blank = {"exit_reason": None, "exit_price": None, "exit_time": None, "gross_r": None, "net_r": None}
            if row["id"] == retry_id:
                row = {**row, **blank, "state": "uncertain", "uncertain_reason": "fine_missing"}
            else:
                row = {**row, **blank, "state": "open"}
        out.append(row)
    return out


def test_the_frozen_check_uses_the_journals_own_clock(tmp_path: Path, prereg_dir: Path) -> None:
    """A wall clock behind the feed and a trade settled after the freeze (an M1 retry) give no false
    difference (addendum 1, A3); the feed-clock rebuild would have reported one."""
    skew, save_delay = 4.0, 2.0  # the tracker's clock runs 4 s behind the feed; an outcome is saved 2 s after its close
    trades = forward_set(120)
    for item in trades:
        row = item["row"]
        item["diag"]["computed_at"] = row["decided_at"] - skew
        moment = ev.close_moment(row)
        if moment is not None:
            row["outcome_at"] = moment - skew + save_delay
    closes = sorted(ev.close_moment(i["row"]) for i in trades if i["diag"]["s1"] == 1 and ev.close_moment(i["row"]) is not None)
    freeze = closes[ev.MIN_CLOSED_S1 - 1] - skew + save_delay + 0.5  # right after the 100th S1 outcome was saved
    retry = next(
        i for i in trades
        if i["diag"]["s1"] == 0 and ev.close_moment(i["row"]) is not None and ev.close_moment(i["row"]) < freeze - 20 * BAR
    )  # fmt: skip
    retry["row"]["outcome_at"] = freeze + 600.0  # settled ten minutes after the freeze
    db = make_journal(tmp_path / "signals.db", trades)
    forward = sample_rows(db)
    sha = ev.check_prereg(prereg_dir)["sha256"]
    frozen = json.loads(json.dumps(jn.frozen_evaluation(_as_the_server_saw_them(forward, freeze, retry["row"]["id"]), freeze, sha)))
    assert frozen["n_closed"]["s1"] == ev.MIN_CLOSED_S1
    old_rule = q.evaluate(ev.at_cut(forward, freeze), ev.PRIMARY_COST, computed_at=freeze, prereg_sha256=sha)
    assert ev.differences(frozen, old_rule)  # the feed-clock rebuild disagrees with what the server froze
    db2 = make_journal(tmp_path / "frozen.db", trades, frozen=frozen)
    result, (en, _mn) = run(tmp_path, prereg_dir, db2)
    assert result.cut_source == "frozen" and result.evaluation == frozen
    assert result.differences == []
    assert len(result.notes) == 1 and retry["row"]["id"] in result.notes[0]
    assert "journal's own clock" in en.read_text(encoding="utf-8")


def test_at_freeze_rows_without_outcome_at_fall_back_to_the_exit_candle() -> None:
    t = int(START) + 8 * BAR
    early = trade(t, cls="sl", exit_after=1)["row"] | {"s1": 1, "computed_at": t + 5.0}
    late = trade(t + BAR, cls="tp", exit_after=40)["row"] | {"s1": 1, "computed_at": t + BAR + 5.0}
    after = trade(t + 80 * BAR, cls="tp")["row"] | {"s1": 1, "computed_at": t + 80 * BAR + 5.0}
    cut = float(ev.close_moment(early))
    rows, saved_late = ev.at_freeze([early, late, after], cut)
    assert [ev.outcome_class(r) for r in rows] == ["sl", "open"] and saved_late == []


def test_a_broken_frozen_evaluation_is_refused(tmp_path: Path, prereg_dir: Path) -> None:
    db = make_journal(tmp_path / "signals.db", forward_set(100), frozen={"passed": True})
    with pytest.raises(ev.Refused) as caught:
        run(tmp_path, prereg_dir, db)
    assert caught.value.code == "frozen_unreadable"
    assert not (tmp_path / "guard" / "s1.evaluated").exists()


def test_the_evaluation_is_deterministic(tmp_path: Path, prereg_dir: Path) -> None:
    trades = forward_set(110)
    one = make_journal(tmp_path / "one.db", trades)
    first, _ = ev.run(one, prereg_dir=prereg_dir, reports_dir=tmp_path / "r1", guard=tmp_path / "g1", clock=lambda: 1.83e9)
    second, _ = ev.run(one, prereg_dir=prereg_dir, reports_dir=tmp_path / "r2", guard=tmp_path / "g2", clock=lambda: 1.83e9)
    assert first.evaluation == second.evaluation

    def texts(folder: Path) -> list[str]:  # the test paths differ between the runs; everything else must not
        return sorted(
            "\n".join(line for line in p.read_text(encoding="utf-8").splitlines() if "NON-STANDARD" not in line and "Стандарт бус" not in line)
            for p in folder.iterdir()
        )  # fmt: skip

    assert len(texts(tmp_path / "r1")) == 2 and texts(tmp_path / "r1") == texts(tmp_path / "r2")


def test_single_run_sensitivity_uses_run_first_close(tmp_path: Path, prereg_dir: Path) -> None:
    trades = forward_set(100)
    for i, item in enumerate(trades):
        item["diag"]["run_first_close"] = item["diag"]["swing_since"] - (BAR if i % 2 else -BAR)
    db = make_journal(tmp_path / "signals.db", trades)
    result, _ = run(tmp_path, prereg_dir, db)
    assert result.single_run is not None
    forward = ev.at_cut(sample_rows(db), result.cut)
    assert result.single_run["rows"] == sum(1 for r in forward if r["swing_since"] > r["run_first_close"])


# --- the reports --------------------------------------------------------------------------------------------


def test_reports_name_the_result_and_never_say_signal_in_mongolian(tmp_path: Path, prereg_dir: Path) -> None:
    db = make_journal(tmp_path / "signals.db", forward_set(100))
    result, (en, mn) = run(tmp_path, prereg_dir, db)
    assert en.name.endswith("-s1-forward.md") and mn.name.endswith("-s1-forward-mn.md")
    english, mongolian = en.read_text(encoding="utf-8"), mn.read_text(encoding="utf-8")
    verdict = "PASSED" if result.evaluation["passed"] else "NOT PASSED"
    assert f"## Result: {verdict}" in english
    assert ("ТЭНЦСЭН" if result.evaluation["passed"] else "ТЭНЦЭЭГҮЙ") in mongolian
    assert "дохио" in mongolian and "сигнал" not in mongolian.lower()
    assert "not financial advice" in english and "баталгаа биш" in mongolian
    assert "S1 is never announced" in english
    assert result.prereg["sha256"] in english


def test_main_exit_codes(
    tmp_path: Path, prereg_dir: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The command line has no path options: the standard paths are moved here for the test only.
    monkeypatch.setattr(ev, "PREREG_DIR", prereg_dir)
    monkeypatch.setattr(ev, "REPORTS_DIR", tmp_path / "rep")
    monkeypatch.setattr(ev, "DEFAULT_GUARD", prereg_dir / f"{ev.PREREG_NAME}.evaluated")
    early = make_journal(tmp_path / "early.db", forward_set(5))
    assert ev.main(["--db", str(early)]) == 2
    assert "REFUSED (before_gate)" in capsys.readouterr().out
    assert not (prereg_dir / f"{ev.PREREG_NAME}.evaluated").exists()
    ready = make_journal(tmp_path / "ready.db", forward_set(100))
    assert ev.main(["--db", str(ready)]) == 0
    out = capsys.readouterr().out
    assert "wrote" in out and ("PASSED" in out)
    english = next((tmp_path / "rep").glob("*-s1-forward.md")).read_text(encoding="utf-8")
    assert "NON-STANDARD" not in english
    assert ev.main(["--db", str(ready)]) == 2
    assert "REFUSED (already_run)" in capsys.readouterr().out


@pytest.mark.parametrize("option", ["--guard", "--prereg-dir", "--reports"])
def test_the_command_line_cannot_move_the_guard_or_the_preregistration(tmp_path: Path, option: str) -> None:
    with pytest.raises(SystemExit) as caught:
        ev.main(["--db", str(tmp_path / "signals.db"), option, str(tmp_path)])
    assert caught.value.code == 2


def test_test_paths_are_named_in_the_reports(tmp_path: Path, prereg_dir: Path) -> None:
    db = make_journal(tmp_path / "signals.db", forward_set(100))
    result, (en, mn) = run(tmp_path, prereg_dir, db)
    assert any(item.startswith("guard ") for item in result.nonstandard)
    assert "NON-STANDARD PATHS" in en.read_text(encoding="utf-8") and "Стандарт бус зам" in mn.read_text(encoding="utf-8")
