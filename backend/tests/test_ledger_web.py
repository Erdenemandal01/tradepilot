"""GET /api/ledger/latest («Таамаг») and GET /api/ledger («Таамгийн бүртгэл») in the web app (ledger spec 6.4, 6.5, 7).

On the site fixture of test_web.py, whose settings put the ledger file in tmp_path. The site's feed thread never
runs here, so the app never writes a row: the routes answer from the file as it is (none, or one a test wrote
through the service's own code beforehand), 200 in every state, and a request changes neither the file nor the
feed. The settings, the backup list and .env.example name the file.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Iterator

from backend.app import backup, ledger
from backend.app.config import Settings
from backend.app.core import ledger as lg
from backend.tests.test_ledger_core import T
from backend.tests.test_ledger_service import World
from backend.tests.test_web import site  # noqa: F401 - the fixture

FEED = {"source": "fake", "symbol": "XAUTEST", "timeframe": "M15"}  # test_live.FakeSource on M15
ROUTES = {"latest": "/api/ledger/latest", "record": "/api/ledger"}
REAL_FILE = Path(__file__).resolve().parents[2] / "data" / "prediction_ledger.db"
HEAD = {"updated_at", "feed", "rule", "prereg", "writer"}
LATEST = HEAD | {"status", "reason", "origin_time", "last_close", "written_at", "horizons"}
RECORD = HEAD | {"status", "reading_rule", "counts", "since", "until", "horizons"}
LATEST_HORIZON = {"horizon", "horizon_s", "target_time", "eligible", "skip_reason", "ref_price", "dead_zone",
                  "neutral_low", "neutral_high", "disagreement", "models"}  # fmt: skip
LATEST_MODEL = {"model", "model_version", "baseline", "p", "largest", "native", "range", "band", "n_samples",
                "sample_from", "sample_slots", "thin_tail", "measured", "record"}  # fmt: skip
RECORD_ENTRY = {"model", "model_version", "baseline", "mapping", "rows", "since", "until", "weeks", "slots",
                "probability", "range", "disagreement", "gate_met", "verdict", "evaluation"}  # fmt: skip
COUNTS = {"written", "cases", "scored", "pending", "overdue", "unscorable", "unscorable_by_reason", "via",
          "other_feeds", "other_rules", "other_versions"}  # fmt: skip
WRITER_REASONS = {None, "not_running", "no_prereg", "prereg_mismatch", "prereg_changed", "history_loading",
                  "history_failed", "history_unsupported", "feed_not_ok", "no_candles", "newer_schema"}  # fmt: skip


def strict(response: Any) -> dict[str, Any]:
    """The body as a browser's JSON.parse reads it: NaN and Infinity refused."""
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/json")

    def refuse(constant: str) -> None:
        raise AssertionError(f"{constant} in a ledger answer")

    return json.loads(response.content.decode("utf-8"), parse_constant=refuse)


def populate(path: Path) -> None:
    """Rows of the site's feed at T (2026-03-18 14:00 UTC), written and partly settled by the service's own code
    over test_ledger_service's fake world (with its fake frozen pre-registration), then closed."""
    world = World()
    service = world.service(path, ledger.Feed(FEED["source"], FEED["symbol"], FEED["timeframe"]))
    for now in (T + 5.0, T + 905.0, T + 3605.0):
        world.now = now
        assert service.refresh() is True
    service.close()


def digest(path: Path) -> tuple[str, int]:
    return hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns


def keys(value: Any) -> Iterator[str]:
    if isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from keys(item)
    elif isinstance(value, list):
        for item in value:
            yield from keys(item)


def texts(value: Any) -> Iterator[str]:
    if isinstance(value, dict):
        for item in value.values():
            yield from texts(item)
    elif isinstance(value, list):
        for item in value:
            yield from texts(item)
    elif isinstance(value, str):
        yield value


def test_both_routes_need_a_session(site):
    s = site()
    visitor, member = s.visitor(), s.member()
    for path in ROUTES.values():
        response = visitor.get(path)
        assert response.status_code == 401 and response.json() == {"detail": "login required"}, path
        assert strict(member.get(path))["feed"] == FEED
    assert s.notifier.sent == []


def test_without_a_file_the_routes_answer_200_unavailable_and_create_none(site, tmp_path):
    existed = REAL_FILE.exists()
    s = site()
    path = s.app.state.ledger.ledger.path
    assert path == tmp_path / "prediction_ledger.db"
    member = s.member()
    for loaded in (False, True):
        if loaded:
            s.load()  # one feed cycle: the frame has candles, the thread still does not run
        latest, record = strict(member.get(ROUTES["latest"])), strict(member.get(ROUTES["record"]))
        assert (latest["status"], latest["reason"]) == ("unavailable", "not_running")
        assert latest["writer"]["state"] == "off" and latest["writer"]["reason"] == "not_running"
        assert [h["horizon"] for h in latest["horizons"]] == list(lg.HORIZONS)
        assert all(h["models"] == [] and h["ref_price"] is None for h in latest["horizons"])  # nothing invented
        assert record["status"] == "empty" and record["since"] is None and record["until"] is None
        assert all(record["counts"][name] == 0 for name in ("written", "cases", "scored", "pending", "unscorable"))
        assert all(h["records"] == [] for h in record["horizons"])
    with s.member() as client:  # the app's start-up and shutdown (the feed stays off: no ledger thread)
        for route in ROUTES.values():
            assert client.get(route).status_code == 200
        assert s.app.state.ledger.running is False
    assert not path.exists() and not any(tmp_path.glob("prediction_ledger*"))
    assert REAL_FILE.exists() == existed  # the real data folder was neither read into nor given a file


def test_the_bodies_have_the_documented_shape_as_strict_json(site, tmp_path):
    path = tmp_path / "prediction_ledger.db"
    populate(path)
    with closing(sqlite3.connect(f"file:{path.as_posix()}?mode=ro&immutable=1", uri=True)) as db:
        stored = db.execute("SELECT value FROM meta WHERE key = ?", (f"prereg.{lg.RULE}",)).fetchone()
    assert stored is not None  # the populated rows carry the fake world's frozen text hash
    before, files = digest(path), sorted(p.name for p in tmp_path.glob("prediction_ledger*"))
    s = site()
    s.load()
    member = s.member()
    latest, record = strict(member.get(ROUTES["latest"])), strict(member.get(ROUTES["record"]))
    prereg = ledger.check_prereg()
    # Before the freeze the real check is not ok. After it, this file's rows were written under the fake world's text,
    # whose hash differs from the real one: the service must then say prereg_changed (ok false), never ok.
    expected_ok = bool(prereg["ok"]) and stored[0] == prereg["sha256"]
    for body in (latest, record):
        assert body["feed"] == FEED and body["rule"] == lg.RULE
        assert body["prereg"] == {"file": f"{ledger.PREREG_NAME}.md", "sha256": prereg["sha256"], "ok": expected_ok}
        assert set(body["writer"]) == {"state", "reason", "history", "skipped"}
        assert body["writer"]["state"] in ("writing", "waiting", "off") and body["writer"]["reason"] in WRITER_REASONS
        assert body["writer"]["state"] == "off"  # the site's feed thread does not run: nothing is written
    assert set(latest) == LATEST and latest["status"] in ("ready", "stale", "unavailable")
    assert [(h["horizon"], h["horizon_s"]) for h in latest["horizons"]] == list(lg.HORIZONS.items())
    for horizon in latest["horizons"]:
        assert set(horizon) == LATEST_HORIZON
        for model in horizon["models"]:  # the file's records are listed; its rows at T are not current here
            assert set(model) == LATEST_MODEL and model["record"] is not None
            assert all(model[name] is None for name in LATEST_MODEL - {"model", "model_version", "baseline", "record"})
    assert {m["model"] for h in latest["horizons"] for m in h["models"]} == {lg.BASELINE, lg.RIDGE}

    assert set(record) == RECORD and record["status"] == "ready"
    assert record["reading_rule"] == {"min_weeks": lg.MIN_WEEKS, "min_scored": lg.MIN_SCORED,
                                      "min_slots": lg.MIN_SLOTS, "draws": lg.DRAWS, "seed": lg.SEED,
                                      "bins": lg.RELIABILITY_BINS, "min_bin_n": lg.MIN_BIN_N}  # fmt: skip
    assert set(record["counts"]) == COUNTS
    assert record["counts"]["written"] > 0 and record["counts"]["scored"] > 0 and record["counts"]["other_feeds"] == 0
    assert record["since"] == T
    assert [h["horizon"] for h in record["horizons"]] == list(lg.HORIZONS)
    entries = [entry for h in record["horizons"] for entry in h["records"]]
    assert entries and all(set(entry) == RECORD_ENTRY for entry in entries)
    one_hour = {entry["model"]: entry for entry in record["horizons"][1]["records"]}
    assert set(one_hour) == {lg.BASELINE, lg.RIDGE}
    assert one_hour[lg.RIDGE]["mapping"] == lg.RIDGE_MAPPING and one_hour[lg.BASELINE]["baseline"] is True
    assert one_hour[lg.BASELINE]["probability"]["brier_baseline"] is None  # the baseline is not scored against itself
    assert all(entry["verdict"] is None and entry["evaluation"] is None for entry in entries)  # far below the gate

    assert digest(path) == before  # a request never writes, settles or freezes
    assert sorted(p.name for p in tmp_path.glob("prediction_ledger*")) == files


def test_state_stats_backtest_and_analysis_never_carry_the_ledger(site, tmp_path):
    populate(tmp_path / "prediction_ledger.db")
    s = site()
    s.load()
    member = s.member()
    assert strict(member.get(ROUTES["record"]))["status"] == "ready"  # there is a record to leak
    for route in ("/api/state", "/api/stats", "/api/backtest", "/api/analysis"):
        body = strict(member.get(route))
        assert not [key for key in keys(body) if "ledger" in key.lower()], route
        found = set(texts(body)) & {lg.RULE, lg.BASELINE, lg.RIDGE, lg.RIDGE_MAPPING, "prediction_ledger"}
        assert not found, (route, found)


def test_a_ledger_request_does_not_change_the_feeds_version_or_alerts(site, monkeypatch):
    s = site()
    s.load()
    member = s.member()

    def no_tick() -> None:
        raise AssertionError("the ledger never calls the feed's tick")

    version, alerts, status, sent = s.feed._version, list(s.feed._alerts), s.feed._status, list(s.notifier.sent)
    monkeypatch.setattr(s.feed, "tick", no_tick)
    for _ in range(3):
        for route in ROUTES.values():
            strict(member.get(route))
    assert (s.feed._version, list(s.feed._alerts), s.feed._status) == (version, alerts, status)
    assert s.notifier.sent == sent  # no alert and no e-mail (the load's own start-up notice is all there is)


def test_the_setting_and_the_env_example_name_the_ledger_file(site, monkeypatch, tmp_path):
    for name in [name for name in os.environ if name.upper().startswith("TRADEPILOT_")]:
        monkeypatch.delenv(name)
    assert Settings(_env_file=None).prediction_ledger_path == "data/prediction_ledger.db"
    assert "prediction_ledger_path" in backup.PATH_SETTINGS  # copied by the backups like the other data files
    example = Path(__file__).resolve().parents[2] / ".env.example"
    assert "TRADEPILOT_PREDICTION_LEDGER_PATH=data/prediction_ledger.db\n" in example.read_text(encoding="utf-8")
    assert Settings(_env_file=str(example)).prediction_ledger_path == "data/prediction_ledger.db"
    s = site()  # the web tests' settings put it in tmp_path, so a test never plans or reads the real one
    assert s.app.state.ledger.ledger.path == tmp_path / "prediction_ledger.db"
