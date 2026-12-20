"""backend/app/volcone_log.py: the forward log of the volatility cone and the pre-registration check (spec section 8).

Every file is in tmp_path.
"""

from __future__ import annotations

import hashlib
import sqlite3

import pytest

from backend.app import volcone_log as vl
from backend.app.core import volcone as vc
from backend.tests.test_volcone import utc

FEED = ("binance", "XAUUSDT")
HASH = "a" * 64
MONDAY = utc(2026, 12, 14)  # 00:00 UTC


def log_at(tmp_path, feed=FEED) -> vl.ForecastLog:
    return vl.ForecastLog(tmp_path / "cone_forecasts.db", feed)


def row(as_of: int, *, horizon="4h", lookback="3m", state="open", made_at=None, prereg=HASH, version=1, **extra):
    span = vc.HORIZONS[horizon][0] * vc.HORIZONS[horizon][1]
    out = {
        "model_version": version, "prereg_sha256": prereg, "horizon": horizon, "lookback": lookback,
        "origin_state": state, "as_of": as_of, "end_time": as_of + span,
        "made_at": as_of + 5 if made_at is None else made_at, "anchor": 3000.0, "samples": 6000,
        "independent": 380, "window_start": as_of - 91 * 86400,
        "p025": 2900.0, "p16": 2950.0, "p50": 3000.0, "p84": 3050.0, "p975": 3100.0, "touches_closed": False,
    }  # fmt: skip
    out.update(extra)
    return out


def scored(close: float, *, high: float | None = None, low: float | None = None, complete: bool = True) -> dict:
    high = close if high is None else high
    low = close if low is None else low
    return {
        "status": "scored", "close_price": close, "close_time": 0, "inside68": 2950 <= close <= 3050,
        "inside95": 2900 <= close <= 3100, "path_complete": complete, "path_high": high, "path_low": low,
        "stayed68": (2950 <= low and high <= 3050) if complete else None,
        "stayed95": (2900 <= low and high <= 3100) if complete else None,
        "reason": None if complete else "path_hole",
    }  # fmt: skip


def raw(tmp_path) -> sqlite3.Connection:
    return sqlite3.connect(tmp_path / "cone_forecasts.db")


def test_the_constructor_and_reading_never_create_the_file(tmp_path):
    log = log_at(tmp_path)
    assert log.due(MONDAY) == []
    summary = log.summary(1, HASH)
    assert summary["4h"]["3m"]["open"]["n"] == 0 and summary["7d"]["long"]["closed"]["rows"] == 0
    assert summary["4h"]["3m"]["open"]["gate_met"] is False and summary["4h"]["3m"]["open"]["evaluation"] is None
    assert log.freeze(1, HASH, MONDAY) == 0
    log.close()
    assert list(tmp_path.iterdir()) == []


def test_a_row_is_written_once(tmp_path):
    log = log_at(tmp_path)
    assert log.record([row(MONDAY)]) == 1
    assert log.record([row(MONDAY, p50=9999.0, anchor=1.0, made_at=MONDAY + 50)]) == 0
    assert log.record([row(MONDAY, lookback="1y")]) == 1  # another lookback is another row
    log.close()
    db = raw(tmp_path)
    assert db.execute("SELECT COUNT(*), MIN(p50), MIN(anchor), MIN(made_at) FROM forecasts").fetchone() == (
        2, 3000.0, 3000.0, MONDAY + 5)
    db.close()


def test_a_malformed_row_raises_and_writes_nothing(tmp_path):
    log = log_at(tmp_path)
    with pytest.raises(sqlite3.IntegrityError):
        log.record([row(MONDAY), row(MONDAY + 14400, anchor=None)])
    with pytest.raises(sqlite3.IntegrityError):
        log.record([row(MONDAY), row(MONDAY + 14400, horizon="4h", lookback="5y")])
    with pytest.raises(KeyError):
        log.record([row(MONDAY), {k: v for k, v in row(MONDAY + 14400).items() if k != "p975"}])
    log.close()
    db = raw(tmp_path)
    assert db.execute("SELECT COUNT(*) FROM forecasts").fetchone()[0] == 0
    db.close()


def test_a_row_made_more_than_60_s_after_its_origin_is_refused_by_the_table(tmp_path):
    log = log_at(tmp_path)
    assert log.record([row(MONDAY, made_at=MONDAY + 60)]) == 1
    for late in (MONDAY + 14400 + 61, MONDAY + 14400 - 1):
        with pytest.raises(sqlite3.IntegrityError):
            log.record([row(MONDAY + 14400, made_at=late)])
    with pytest.raises(sqlite3.IntegrityError):
        log.record([row(MONDAY + 28800, end_time=MONDAY + 28800)])


def test_a_row_is_settled_once(tmp_path):
    log = log_at(tmp_path)
    log.record([row(MONDAY)])
    (due,) = log.due(MONDAY + 14400)
    assert log.settle(due["id"], scored(3010.0), MONDAY + 14500) is True
    assert log.settle(due["id"], scored(3500.0), MONDAY + 14600) is False
    assert log.give_up(due["id"], "no_candles", MONDAY + 14700) is False
    log.note_try(due["id"], MONDAY + 14800)
    log.close()
    db = raw(tmp_path)
    assert db.execute("SELECT status, close_price, settled_at, inside68, fill_tries FROM forecasts").fetchone() == (
        "scored", 3010.0, MONDAY + 14500, 1, 0)
    db.close()


def test_raw_sql_cannot_change_or_delete_a_settled_row_or_a_forecast(tmp_path):
    log = log_at(tmp_path)
    log.record([row(MONDAY), row(MONDAY + 14400)])
    first = log.due(MONDAY + 14400)[0]
    log.settle(first["id"], scored(3010.0), MONDAY + 14500)
    log.close()
    db = raw(tmp_path)
    for statement in (
        "UPDATE forecasts SET close_price = 1 WHERE status = 'scored'",
        "UPDATE forecasts SET status = 'pending' WHERE status = 'scored'",
        "DELETE FROM forecasts WHERE status = 'scored'",
        "DELETE FROM forecasts WHERE status = 'pending'",
        "UPDATE forecasts SET p50 = 1 WHERE status = 'pending'",
        "UPDATE forecasts SET as_of = as_of + 900 WHERE status = 'pending'",
        "UPDATE forecasts SET made_at = made_at + 1 WHERE status = 'pending'",
    ):
        with pytest.raises(sqlite3.DatabaseError):
            db.execute(statement)
    assert db.execute("SELECT COUNT(*) FROM forecasts").fetchone()[0] == 2
    db.close()


def test_an_unscorable_row_is_counted_not_dropped(tmp_path):
    log = log_at(tmp_path)
    log.record([row(MONDAY), row(MONDAY + 14400)])
    first = log.due(MONDAY + 14400)[0]
    with pytest.raises(ValueError):
        log.give_up(first["id"], "path_hole", MONDAY + 15000)
    assert log.give_up(first["id"], "source_silent", MONDAY + 15000) is True
    series = log.summary(1, HASH)["4h"]["3m"]["open"]
    assert (series["rows"], series["n"], series["unscorable"], series["pending"]) == (2, 0, 1, 1)


def test_rows_are_due_only_after_their_end(tmp_path):
    log = log_at(tmp_path)
    log.record([row(MONDAY + 14400), row(MONDAY), row(MONDAY + 28800, horizon="24h", lookback="1y")])
    assert log.due(MONDAY + 14400 - 1) == []
    assert [r["as_of"] for r in log.due(MONDAY + 14400)] == [MONDAY]
    assert [r["as_of"] for r in log.due(MONDAY + 28800)] == [MONDAY, MONDAY + 14400]
    assert [r["horizon"] for r in log.due(MONDAY + 28800 + 86400)] == ["4h", "4h", "24h"]
    other = log_at(tmp_path, ("csv", "XAUUSD"))
    assert other.due(MONDAY + 10 * 86400) == []  # another feed's rows wait for their own feed


def test_other_feeds_versions_and_preregistrations_are_never_counted(tmp_path):
    log = log_at(tmp_path)
    log.record([row(MONDAY), row(MONDAY, version=2), row(MONDAY, prereg="b" * 64), row(MONDAY + 14400)])
    other = log_at(tmp_path, ("csv", "XAUUSD"))
    other.record([row(MONDAY + 28800)])
    series = log.summary(1, HASH)["4h"]["3m"]["open"]
    assert (series["rows"], series["other_versions"], series["other_prereg"]) == (2, 1, 1)
    assert other.summary(1, HASH)["4h"]["3m"]["open"]["rows"] == 1
    unfrozen = log.summary(1, None)["4h"]["3m"]["open"]
    assert unfrozen["rows"] == 0 and unfrozen["other_prereg"] == 3


def test_market_states_are_never_added_together(tmp_path):
    log = log_at(tmp_path)
    log.record([row(MONDAY), row(MONDAY + 14400, state="closed"), row(MONDAY + 28800, state="closed")])
    summary = log.summary(1, HASH)["4h"]["3m"]
    assert summary["open"]["rows"] == 1 and summary["closed"]["rows"] == 2
    assert set(summary) == {"open", "closed"}


def test_summary_keeps_closed_inside_and_stayed_inside_apart(tmp_path):
    log = log_at(tmp_path)
    log.record([row(MONDAY + k * 14400) for k in range(3)])
    ids = [r["id"] for r in log.due(MONDAY + 4 * 14400)]
    log.settle(ids[0], scored(3000.0, high=3060.0), MONDAY + 30000)  # closed inside 68, left it on the way
    log.settle(ids[1], scored(3000.0), MONDAY + 30000)
    log.settle(ids[2], scored(3040.0, complete=False), MONDAY + 50000)
    series = log.summary(1, HASH)["4h"]["3m"]["open"]
    assert (series["n"], series["inside68"], series["inside95"]) == (3, 3, 3)
    assert (series["n_path"], series["stayed68"], series["stayed95"]) == (2, 1, 2)
    assert series["by_origin_hour"] == {"00": {"n": 1, "inside68": 1, "inside95": 1},
                                        "04": {"n": 1, "inside68": 1, "inside95": 1},
                                        "08": {"n": 1, "inside68": 1, "inside95": 1}}


def fill_gate(log: vl.ForecastLog, weeks: int = 12, per_week: int = 25, miss_every: int = 4) -> None:
    rows = [row(MONDAY + w * 7 * 86400 + k * 14400) for w in range(weeks) for k in range(per_week)]
    log.record(rows)
    for k, due in enumerate(log.due(MONDAY + 200 * 86400)):
        log.settle(due["id"], scored(3200.0 if k % miss_every == 0 else 3000.0), MONDAY + 200 * 86400)


def test_the_evaluation_is_frozen_once_at_the_gate_with_its_hours(tmp_path, monkeypatch):
    monkeypatch.setattr(vl, "DUE_ROWS", 1000)
    log = log_at(tmp_path)
    fill_gate(log, weeks=11, per_week=30)  # 330 rows but only 11 weeks
    assert log.freeze(1, HASH, MONDAY + 200 * 86400) == 0
    log.record([row(MONDAY + 11 * 7 * 86400)])
    log.settle(log.due(MONDAY + 200 * 86400)[0]["id"], scored(3000.0), MONDAY + 200 * 86400)
    assert log.freeze(1, HASH, MONDAY + 201 * 86400) == 1
    assert log.freeze(1, HASH, MONDAY + 202 * 86400) == 0
    series = log.summary(1, HASH)["4h"]["3m"]["open"]
    evaluation = series["evaluation"]
    assert series["gate_met"] is True and evaluation["n"] == 331 and evaluation["weeks"] == 12
    assert evaluation["evaluated_at"] == MONDAY + 201 * 86400
    assert evaluation["interval68"] == series["interval68"] and evaluation["verdict68"] == vc.band_verdict(
        0.68, tuple(series["interval68"]))
    assert evaluation["hours"] == {h: item["n"] for h, item in series["by_origin_hour"].items()}
    assert sum(evaluation["hours"].values()) == 331
    # later rows change the running counts, never the frozen evaluation
    log.record([row(MONDAY + 12 * 7 * 86400)])
    log.settle(log.due(MONDAY + 200 * 86400)[0]["id"], scored(3200.0), MONDAY + 202 * 86400)
    later = log.summary(1, HASH)["4h"]["3m"]["open"]
    assert later["n"] == 332 and later["evaluation"] == evaluation
    assert log.summary(1, "c" * 64)["4h"]["3m"]["open"]["evaluation"] is None  # another pre-registration's


def test_an_evaluation_cannot_be_changed_or_deleted(tmp_path, monkeypatch):
    monkeypatch.setattr(vl, "DUE_ROWS", 1000)
    log = log_at(tmp_path)
    fill_gate(log, weeks=12, per_week=25)
    assert log.freeze(1, HASH, MONDAY + 200 * 86400) == 1
    log.close()
    db = raw(tmp_path)
    for statement in ("UPDATE evaluations SET verdict68 = 'ok'", "DELETE FROM evaluations"):
        with pytest.raises(sqlite3.DatabaseError):
            db.execute(statement)
    assert db.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0] == 1
    db.close()


def write_prereg(folder, *, crlf: bool, sha_crlf: bool = False, bom: bool = False):
    md = "# Pre-registration\nline two\n"
    js = '{\n  "model_version": 1\n}\n'
    if crlf:
        md, js = md.replace("\n", "\r\n"), js.replace("\n", "\r\n")
    (folder / f"{vl.PREREG_NAME}.md").write_bytes(md.encode("utf-8"))
    (folder / f"{vl.PREREG_NAME}.json").write_bytes(js.encode("utf-8"))
    md_hash = hashlib.sha256(md.replace("\r\n", "\n").encode("utf-8")).hexdigest()
    js_hash = hashlib.sha256(js.replace("\r\n", "\n").encode("utf-8")).hexdigest()
    text = f"# comment\n{md_hash}  {vl.PREREG_NAME}.md\n{js_hash}  docs/prereg/{vl.PREREG_NAME}.json\nfrozen x\n"
    if sha_crlf:
        text = text.replace("\n", "\r\n")
    data = text.encode("utf-16") if bom else text.encode("utf-8")
    (folder / f"{vl.PREREG_NAME}.sha256").write_bytes(data)
    return md_hash


def test_the_prereg_hash_needs_both_files_to_match_in_lf_or_crlf_form(tmp_path):
    for k, (crlf, sha_crlf, bom) in enumerate(((False, False, False), (True, False, False), (True, True, True))):
        folder = tmp_path / str(k)
        folder.mkdir()
        assert vl.prereg_sha256(folder) == (None, "no_prereg")
        expected = write_prereg(folder, crlf=crlf, sha_crlf=sha_crlf, bom=bom)
        assert vl.prereg_sha256(folder) == (expected, None)
    folder = tmp_path / "half"
    folder.mkdir()
    write_prereg(folder, crlf=False)
    sha = folder / f"{vl.PREREG_NAME}.sha256"
    sha.write_text("\n".join(line for line in sha.read_text().splitlines() if ".json" not in line) + "\n")
    assert vl.prereg_sha256(folder) == (None, "prereg_changed")  # the .json must be named too
    assert vl.PREREG_NAME == "2026-12-20-volcone-v1" and vl.PREREG_FILE == "2026-12-20-volcone-v1.md"


def test_a_changed_md_or_json_gives_prereg_changed(tmp_path):
    for name in (f"{vl.PREREG_NAME}.md", f"{vl.PREREG_NAME}.json"):
        folder = tmp_path / name
        folder.mkdir()
        expected = write_prereg(folder, crlf=False)
        assert vl.prereg_sha256(folder) == (expected, None)
        path = folder / name
        path.write_bytes(path.read_bytes() + b"one more line\n")
        assert vl.prereg_sha256(folder) == (None, "prereg_changed")
        path.unlink()
        assert vl.prereg_sha256(folder) == (None, "prereg_changed")
