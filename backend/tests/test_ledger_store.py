"""backend/app/ledger.py, the store: write-once tables, feeds kept apart, pending cases paged, schema version."""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from backend.app import ledger as app_ledger
from backend.app.core import ledger as lg
from backend.app.ledger import Feed, Ledger, NewerSchema, PreregChanged

FEED = Feed("binance", "XAUUSDT", "M15")
OTHER = Feed("twelvedata", "XAU/USD", "M15")
T = 1_773_842_400  # 2026-03-18 14:00 UTC
SHA = "ab" * 32


def row(model: str = "climatology", horizon: str = "1h", origin: int = T, **changes: Any) -> lg.Row:
    h = lg.HORIZONS[horizon]
    base = lg.Row(
        model=model, model_version="1" if model == "climatology" else "1.1795369609", horizon=horizon, horizon_s=h,
        origin_time=origin, target_time=origin + h, ref_price=3000.0, dead_zone=0.001,
        p_up=0.3, p_neutral=0.35, p_down=0.35,
        q025=2950.0, q16=2980.0, q50=3000.0, q84=3020.0, q975=3050.0,
        band_low=None, band_high=None, band_level=None,
        n_samples=5000, sample_from=origin - 7_000_000, sample_slots=1400, detail={"lookback_s": 7_776_000},
    )  # fmt: skip
    return replace(base, **changes)


def outcome(horizon_s: int = 3600, origin: int = T, **changes: Any) -> dict[str, Any]:
    item = {"horizon_s": horizon_s, "origin_time": origin, "target_time": origin + horizon_s, "status": "scored",
            "reason": None, "outcome_price": 3004.0, "realized_return": 0.00133, "realized_class": "up",
            "ref_price": 3000.0, "dead_zone": 0.001, "settled_at": float(origin + horizon_s + 30), "via": "feed"}  # fmt: skip
    item.update(changes)
    return item


def raw(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(str(path), isolation_level=None)
    db.execute("PRAGMA recursive_triggers = ON")
    return db


def test_a_row_is_written_once_and_a_second_write_changes_nothing(tmp_path):
    store = Ledger(tmp_path / "ledger.db", FEED)
    first = [row(), row(horizon="15m")]
    assert store.write(first, T + 4.2, 1_773_842_404.9, SHA) == 2
    changed = [row(p_up=0.4, p_neutral=0.3, p_down=0.3), row(horizon="15m", ref_price=1.0)]
    assert store.write(changed, T + 9.0, 1_773_842_409.0, SHA) == 0
    stored = store.rows_at(T)
    assert [r for r, _ in stored] == first and [at for _, at in stored] == [T + 4.2, T + 4.2]
    assert store.baseline_at(T) == {"1h": first[0], "15m": first[1]}
    assert store.write([], T + 5.0, 0.0, SHA) == 0
    with closing(raw(store.path)) as db:
        assert db.execute("SELECT written_wall, rule, detail FROM predictions ORDER BY id").fetchall()[0] == (
            1_773_842_404.9, "ledger-1", '{"lookback_s": 7776000}')
        meta = dict(db.execute("SELECT key, value FROM meta").fetchall())
    assert meta["prereg.ledger-1"] == SHA and "started.binance/XAUUSDT/M15" in meta
    assert store.prereg_of("ledger-1") == SHA
    with pytest.raises(PreregChanged):
        store.write([row(origin=T + 900)], T + 905.0, 0.0, "cd" * 32)
    assert store.rows_at(T + 900) == []  # nothing of that transaction stayed


def test_the_database_refuses_an_update_or_a_delete(tmp_path):
    store = Ledger(tmp_path / "ledger.db", FEED)
    store.write([row()], T + 4.0, 0.0, SHA)
    store.settle([outcome()])
    store.freeze("ridge_m15", "1.1", 3600, {"computed_at": 1.0e9, "verdict": "not_passed"})
    statements = [
        "UPDATE predictions SET ref_price = 1",
        "DELETE FROM predictions",
        "UPDATE outcomes SET outcome_price = 1",
        "DELETE FROM outcomes",
        "UPDATE evaluations SET body = '{}'",
        "DELETE FROM evaluations",
        "UPDATE meta SET value = 'x'",
        "DELETE FROM meta",
    ]
    with closing(raw(store.path)) as db:
        for statement in statements:
            with pytest.raises(sqlite3.IntegrityError, match="write-once|never deleted|written once"):
                db.execute(statement)
    assert len(store.rows_at(T)) == 1 and store.evaluation("ridge_m15", "1.1", 3600)["verdict"] == "not_passed"


def test_a_replace_cannot_overwrite_a_row_and_the_module_has_no_such_statement(tmp_path):
    store = Ledger(tmp_path / "ledger.db", FEED)
    store.write([row()], T + 4.0, 0.0, SHA)
    store.settle([outcome()])
    columns = "source, source_symbol, timeframe, rule, model, model_version, horizon_s, origin_time, target_time, " \
              "written_at, written_wall, ref_price, dead_zone"
    with store._lock:
        db = store._conn(create=False)  # the store's own connection, with its pragma
        assert db.execute("PRAGMA recursive_triggers").fetchone()[0] == 1
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(f"INSERT OR REPLACE INTO predictions ({columns}) VALUES "
                       f"('binance', 'XAUUSDT', 'M15', 'ledger-1', 'climatology', '1', 3600, {T}, {T + 3600}, "
                       f"{T + 5}, 0, 1.0, 0.5)")  # fmt: skip
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(f"REPLACE INTO outcomes (source, source_symbol, timeframe, horizon_s, origin_time, target_time, "
                       f"status, reason, ref_price, dead_zone, settled_at) VALUES ('binance', 'XAUUSDT', 'M15', 3600, "
                       f"{T}, {T + 3600}, 'unscorable', 'no_candle', 1.0, 0.5, 0)")  # fmt: skip
    assert store.rows_at(T)[0][0].ref_price == 3000.0
    source = Path(app_ledger.__file__).read_text(encoding="utf-8")
    for pattern in (r"\bor\s+replace\b", r"\breplace\s+into\b", r"\bupdate\s+(predictions|outcomes|evaluations|meta)\s+set\b",
                    r"\bdelete\s+from\b", r"\binsert\s+or\s+ignore\b"):  # fmt: skip
        assert not re.search(pattern, source, re.IGNORECASE), pattern


def test_probabilities_are_all_or_none_and_sum_to_one(tmp_path):
    store = Ledger(tmp_path / "ledger.db", FEED)
    bad = [
        row(p_up=0.3, p_neutral=None, p_down=0.35),
        row(p_up=0.3, p_neutral=0.3, p_down=0.3),
        row(p_up=-0.1, p_neutral=0.6, p_down=0.5),
        row(band_low=3010.0, band_high=3000.0, band_level=0.8),
        row(band_low=2990.0, band_high=3010.0, band_level=None),
        row(band_low=2990.0, band_high=3010.0, band_level=1.0),
        row(ref_price=0.0),
        row(dead_zone=0.0),
        row(target_time=T + 3601),
    ]
    for item in bad:
        with pytest.raises(sqlite3.IntegrityError):
            store.write([row(horizon="15m"), item], T + 4.0, 0.0, SHA)  # the whole write is refused
        assert store.rows_at(T) == []
    none = row(model="ridge_m15", horizon="15m", p_up=None, p_neutral=None, p_down=None, band_low=2990.0,
               band_high=3010.0, band_level=0.8)  # fmt: skip
    assert store.write([row(), none], T + 4.0, 0.0, SHA) == 2


def test_a_row_cannot_be_stamped_later_than_sixty_seconds_after_its_origin(tmp_path):
    store = Ledger(tmp_path / "ledger.db", FEED)
    for stamp in (T + 60.001, T - 0.001, T + 3600.0):
        with pytest.raises(sqlite3.IntegrityError):
            store.write([row()], stamp, 0.0, SHA)
    assert store.write([row()], T + 60.0, 0.0, SHA) == 1
    assert store.write([row(horizon="15m")], T + 0.0, 0.0, SHA) == 1


def test_an_outcome_is_written_once(tmp_path):
    store = Ledger(tmp_path / "ledger.db", FEED)
    store.write([row(), row(model="ridge_m15")], T + 4.0, 0.0, SHA)
    assert store.pending(T + 3600)[0]["rows"] == 2
    assert store.settle([outcome()]) == 1
    assert store.settle([outcome(outcome_price=1.0, realized_class="down")]) == 0
    with closing(raw(store.path)) as db:
        assert db.execute("SELECT outcome_price, realized_class, via FROM outcomes").fetchall() == [(3004.0, "up", "feed")]
    assert store.pending(T + 7200) == []
    for bad in (outcome(origin=T + 900, via=None), outcome(origin=T + 900, status="unscorable", reason=None,
                outcome_price=None, realized_class=None), outcome(origin=T + 900, realized_class=None)):  # fmt: skip
        with pytest.raises(sqlite3.IntegrityError):
            store.settle([bad])
    unscorable = outcome(origin=T + 900, status="unscorable", reason="no_candle", outcome_price=None,
                         realized_return=None, realized_class=None, via=None)  # fmt: skip
    assert store.settle([unscorable]) == 1


def test_reading_never_creates_the_file(tmp_path):
    path = tmp_path / "sub" / "ledger.db"
    store = Ledger(path, FEED)
    assert store.rows_at(T) == [] and store.baseline_at(T) == {} and store.pending(2e9) == []
    assert store.joined("climatology", "1", 3600).empty and store.current_models() == []
    assert store.newest_case() is None and store.evaluation("x", "1", 900) is None and store.prereg_of("ledger-1") is None
    counts = store.counts(2e9)
    assert counts["written"] == 0 and counts["by_record"] == {} and counts["since"] is None
    assert not path.exists() and not path.parent.exists()
    store.write([row()], T + 4.0, 0.0, SHA)
    assert path.exists()


def test_feeds_are_kept_apart(tmp_path):
    path = tmp_path / "ledger.db"
    mine, other = Ledger(path, FEED), Ledger(path, OTHER)
    mine.write([row(), row(model="ridge_m15")], T + 4.0, 0.0, SHA)
    other.write([row(ref_price=2990.0)], T + 6.0, 0.0, SHA)
    assert mine.baseline_at(T)["1h"].ref_price == 3000.0 and other.baseline_at(T)["1h"].ref_price == 2990.0
    assert [c["rows"] for c in mine.pending(T + 3600)] == [2] and [c["rows"] for c in other.pending(T + 3600)] == [1]
    mine.settle([outcome()])
    assert mine.pending(T + 3600) == [] and len(other.pending(T + 3600)) == 1
    assert len(mine.joined("climatology", "1", 3600)) == 1 and other.joined("climatology", "1", 3600).empty
    counts, theirs = mine.counts(T + 3600), other.counts(T + 3600)
    assert (counts["written"], counts["scored"], counts["other_feeds"]) == (2, 1, 1)
    assert (theirs["written"], theirs["scored"], theirs["pending"], theirs["other_feeds"]) == (1, 0, 1, 2)
    assert counts["via"] == {"feed": 1, "history": 0}
    assert counts["by_record"] == {("climatology", "1", 3600): {"scored": 1, "pending": 0, "unscorable": 0},
                                   ("ridge_m15", "1.1795369609", 3600): {"scored": 1, "pending": 0, "unscorable": 0}}


def test_pending_pages_past_stuck_cases(tmp_path):
    store = Ledger(tmp_path / "ledger.db", FEED)
    for k in range(7):
        origin = T + k * 900
        store.write([row(origin=origin), row(horizon="15m", origin=origin)], origin + 5.0, 0.0, SHA)
    now = T + 20 * 900
    first = store.pending(now, limit=3)
    assert [(c["target_time"], c["horizon_s"]) for c in first] == [(T + 900, 900), (T + 1800, 900), (T + 2700, 900)]
    after = (first[-1]["target_time"], first[-1]["origin_time"], first[-1]["horizon_s"])
    second = store.pending(now, after, limit=3)
    # the same end time: the older origin first
    assert [(c["target_time"], c["origin_time"]) for c in second] == [(T + 3600, T), (T + 3600, T + 2700),
                                                                      (T + 4500, T + 900)]  # fmt: skip
    # the first page stays pending (stuck) and still never hides the later cases
    keys, key = [], None
    while True:
        page = store.pending(now, key, limit=3)
        keys += [(c["target_time"], c["origin_time"], c["horizon_s"]) for c in page]
        if len(page) < 3:
            break
        key = keys[-1]
    assert len(keys) == 14 and keys == sorted(keys)
    assert all(c["target_time"] <= T + 2 * 900 for c in store.pending(T + 2 * 900))
    assert store.counts(T + 2 * 900)["pending"] == 14


def test_other_rules_and_model_versions_are_counted_apart(tmp_path):
    store = Ledger(tmp_path / "ledger.db", FEED)
    store.write([row(), row(model="ridge_m15", model_version="1.100")], T + 4.0, 0.0, SHA)
    store.write([row(origin=T + 900), row(model="ridge_m15", model_version="1.200", origin=T + 900)], T + 904.0, 0.0, SHA)
    with closing(raw(store.path)) as db:
        db.execute("INSERT INTO predictions (source, source_symbol, timeframe, rule, model, model_version, horizon_s, "
                   "origin_time, target_time, written_at, written_wall, ref_price, dead_zone) VALUES "
                   f"('binance', 'XAUUSDT', 'M15', 'ledger-0', 'climatology', '1', 900, {T}, {T + 900}, {T + 4}, 0, "
                   "3000, 0.001)")  # fmt: skip
    assert store.current_models() == [("climatology", "1"), ("ridge_m15", "1.200")]
    counts = store.counts(T)
    assert (counts["written"], counts["other_rules"], counts["other_versions"], counts["other_feeds"]) == (4, 1, 1, 0)
    assert store.newest_case()["origin_time"] == T + 900
    assert len(store.newest_case()["rows"]) == 2 and store.newest_case()["written_at"] == T + 904.0


def test_an_evaluation_is_frozen_once(tmp_path):
    store = Ledger(tmp_path / "ledger.db", FEED)
    first = {"rule": "ledger-1", "computed_at": 1.8e9, "prereg_sha256": SHA, "verdict": "not_passed", "n": 2104}
    assert store.freeze("ridge_m15", "1.1795369609", 3600, first) is True
    assert store.freeze("ridge_m15", "1.1795369609", 3600, dict(first, verdict="passed")) is False
    assert store.evaluation("ridge_m15", "1.1795369609", 3600) == first
    assert store.evaluation("ridge_m15", "1.1795369609", 900) is None
    assert store.freeze("ridge_m15", "1.2", 3600, first) is True  # a retrained version gets its own
    assert Ledger(store.path, OTHER).evaluation("ridge_m15", "1.1795369609", 3600) is None


def test_the_file_carries_its_schema_version_and_a_newer_one_is_refused(tmp_path):
    store = Ledger(tmp_path / "ledger.db", FEED)
    store.write([row()], T + 4.0, 0.0, SHA)
    store.close()
    with closing(raw(tmp_path / "ledger.db")) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == app_ledger.SCHEMA_VERSION == 1
        db.execute("PRAGMA user_version = 2")
    newer = Ledger(tmp_path / "ledger.db", FEED)
    with pytest.raises(NewerSchema):
        newer.rows_at(T)
    with pytest.raises(NewerSchema):
        newer.write([row(horizon="15m")], T + 4.0, 0.0, SHA)
    closed = Ledger(tmp_path / "ledger.db", FEED)
    closed.close()
    assert closed.rows_at(T) == []
