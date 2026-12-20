"""GET /api/vol-cone («Хэлбэлзлийн хүрээ») in the web app, on the site fixture of test_web.py with its own settings only.

The route is behind login, refuses another horizon with 422 and answers 200 otherwise, in the shape of the cone
spec's section 10; its three files sit beside the journal (tmp_path here) and no request makes any of them; the
old /api/range-cone answers as before beside it. The site's feed never runs here, so nothing is ever written.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from backend.app import volcone_log
from backend.app.core import sessions
from backend.app.core import volcone as vc
from backend.tests.test_live import strict_json
from backend.tests.test_web import site  # noqa: F401 - the fixture

FEED = {"source": "fake", "symbol": "XAUTEST", "timeframe": "M15"}  # test_live.FakeSource on M15
REAL_DATA = Path(__file__).resolve().parents[2] / "data"
CONE_FILES = ("volcone_candles.db", "cone_forecasts.db", "volcone_record.json")
TOP_KEYS = {
    "feed", "model_version", "status", "reason", "horizon", "horizon_seconds", "step_seconds", "steps", "as_of",
    "anchor", "end_time", "state", "touches_closed", "calendar", "history", "record_file", "prereg", "gate",
    "next_origin", "models",
}  # fmt: skip
MODEL_KEYS = {
    "lookback", "lookback_days", "state", "available", "reason", "window_start", "origins", "samples",
    "independent", "tail_weak", "missing_open_share", "points", "end", "record",
}  # fmt: skip
STATUSES = {"ready": {None}, "stale": {"feed_late", "feed_down", "feed_not_running", "old_candle"},
            "warming_up": {None}, "unavailable": {"no_candles", "feed_down", "failed"}}  # fmt: skip


def real_cone_files() -> dict[str, bool]:
    return {name: (REAL_DATA / name).exists() for name in CONE_FILES}


def cone(client: TestClient, horizon: str | None = None) -> dict[str, Any]:
    response = client.get("/api/vol-cone" if horizon is None else f"/api/vol-cone?horizon={horizon}")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/json")
    return strict_json(response.json())


def test_the_route_needs_a_session(site):
    s = site()
    visitor = s.visitor()
    for path in ("/api/vol-cone", "/api/vol-cone?horizon=24h", "/api/vol-cone?horizon=nonsense"):
        response = visitor.get(path)
        assert response.status_code == 401 and response.json() == {"detail": "login required"}, path
    assert cone(s.member())["horizon"] == "4h"  # the default horizon
    assert s.notifier.sent == []


def test_another_horizon_is_422(site):
    s = site()
    member = s.member()
    for horizon in ("4h", "24h", "7d"):
        assert cone(member, horizon)["horizon"] == horizon
    for horizon in ("1h", "4H", "7D", "30d", "", "15m", "4h "):
        response = member.get("/api/vol-cone", params={"horizon": horizon})
        assert response.status_code == 422, horizon
        assert response.json() == {"detail": "horizon 4h, 24h or 7d"}


def test_the_answer_names_the_feed_every_lookback_and_both_states(site):
    s = site()
    s.load()  # one feed cycle: 1300 closed M15 candles (13.5 days), far too few for any lookback
    member = s.member()
    frame = s.feed.frame()
    newest = frame[frame["closed"].astype(bool)].iloc[-1]
    as_of = int(newest["time"]) + vc.BASE_SECONDS
    prereg, prereg_reason = volcone_log.prereg_sha256()  # no .sha256 until the owner freezes the text
    for horizon, (step, steps) in vc.HORIZONS.items():
        body = cone(member, horizon)
        assert set(body) == TOP_KEYS
        assert body["feed"] == FEED and body["model_version"] == vc.MODEL_VERSION
        assert (body["horizon"], body["step_seconds"], body["steps"]) == (horizon, step, steps)
        assert body["horizon_seconds"] == step * steps and body["calendar"] == sessions.CALENDAR_LABEL
        assert body["reason"] in STATUSES[body["status"]]
        # The feed thread never runs on the test app: the cone of the frame's closed candles is served as stale.
        assert (body["status"], body["reason"]) == ("stale", "feed_not_running")
        assert body["as_of"] == as_of and body["anchor"] == float(newest["close"])
        assert body["end_time"] == as_of + step * steps and body["state"] in vc.STATES
        assert body["gate"] == {"min_scored": vc.GATE_MIN_SCORED, "min_weeks": vc.GATE_MIN_WEEKS}
        assert body["prereg"] == {"file": volcone_log.PREREG_FILE, "sha256": prereg, "reason": prereg_reason}
        assert body["record_file"]["available"] is False and body["record_file"]["reason"] == "no_record"
        assert body["history"]["fill"]["state"] == "idle"  # not live: the store is never filled or opened
        assert set(body["models"]) == set(vc.LOOKBACK_DAYS) == {"3m", "1y", "long"}
        for lookback, model in body["models"].items():
            assert set(model) >= MODEL_KEYS and model["lookback"] == lookback
            # Too little history is unavailable with its reason, never a shorter window and never a number.
            assert model["available"] is False and model["reason"] == "history_too_short"
            assert model["points"] == [] and model["end"] is None and model["samples"] == 0
            assert model["have_days"] < model["need_days"]
            assert set(model["record"]) == set(vc.STATES) == {"open", "closed"}  # the two states, never pooled
            for side in vc.STATES:
                record = model["record"][side]
                assert set(record) == {"backtest", "forward"}
                assert record["backtest"] == {"available": False, "reason": "no_record"}
                if prereg is None:
                    assert record["forward"] == {"available": False, "reason": prereg_reason}
                else:  # after the owner's freeze: the log has no file here, so every count is 0
                    assert record["forward"]["available"] is True and record["forward"]["rows"] == 0


def test_the_cone_paths_sit_beside_the_journal_in_tmp_path_and_no_file_is_made(site, tmp_path):
    before = real_cone_files()
    s = site()
    service = s.app.state.volcone
    assert Path(s.app.state.journal.path).parent == tmp_path
    assert service.store.path == tmp_path / "volcone_candles.db"
    assert service.log.path == tmp_path / "cone_forecasts.db"
    assert service.record_file.path == tmp_path / "volcone_record.json"
    member = s.member()
    for horizon in ("4h", "24h", "7d"):
        cone(member, horizon)  # before the first feed cycle: no candles
    s.load()
    with s.member() as client:  # start-up and shutdown of the app (the feed stays off: no thread)
        for horizon in ("4h", "24h", "7d"):
            assert client.get(f"/api/vol-cone?horizon={horizon}").status_code == 200
        assert service.running is False
    for path in (service.store.path, service.log.path, service.record_file.path):
        assert not path.exists(), path
    assert not any(tmp_path.glob("volcone*")) and not any(tmp_path.glob("cone_*"))
    assert real_cone_files() == before  # the real data folder was neither written nor given a file


def test_the_old_range_cone_route_answers_as_before(site):
    s = site()
    s.load()
    member = s.member()
    old = {path: member.get(path) for path in ("/api/range-cone", "/api/range-cone?tf=M15&horizon=4h")}
    for horizon in ("4h", "24h", "7d"):
        cone(member, horizon)
    for path, first in old.items():
        again = member.get(path)
        assert first.status_code == again.status_code == 200
        assert again.json() == first.json()  # the new panel never changes the old cone
        assert not {"models", "record_file", "prereg", "gate"} & set(again.json())
    assert member.get("/api/range-cone?tf=M15&horizon=24h").status_code == 422  # its own rules, unchanged
    assert s.visitor().get("/api/range-cone").status_code == 401
