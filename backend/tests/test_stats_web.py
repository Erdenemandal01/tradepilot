"""GET /api/stats (backtest + live announced outcomes, no invented grades), the outcomes origin filter,
and the MT5 check's reasons as codes the page shows in Mongolian.

The app runs on the fake source and clock of test_web (``site``). No network.
"""

from __future__ import annotations

import json
from typing import Any

from backend.app import main
from backend.app import journal as jr
from backend.app.core.signal import BUY
from backend.tests.test_journal import decision
from backend.tests.test_outcomes_web import ORIGIN, SUMMARY, check, open_market, settled_rows, wait_for
from backend.tests.test_web import site  # noqa: F401 - the fixture


def test_stats_hold_the_live_rules_backtest_rows_the_announced_outcomes_and_the_grades(site, tmp_path):
    s = site()
    s.load()
    journal: jr.Journal = s.app.state.journal
    wait_for(lambda: journal.rows())  # the startup replay's rows (origin "replay"), on the journal thread
    member = s.member()
    body = member.get("/api/stats").json()
    assert body["available"] is True and body["backtest"] == {"available": False}
    assert body["live"]["origins"] == ["live"] and body["live"]["label"] == "simulation"
    assert body["live"]["stats"]["total"] == 0  # replayed rows were never announced: not counted
    # By grade (Phase 8): announced signals only, graded since grading started; replayed rows never count.
    assert body["by_grade"]["available"] is True and body["by_grade"]["graded_signals"] == 0
    assert body["by_grade"]["grades_started_at"] is not None and "Phase 8" in body["by_grade"]["note"]

    # One announced signal in the journal: counted, by side as well.
    tracker = s.app.state.tracker
    frame = s.feed.frame()
    at = int(frame["time"].iloc[-1]) + 10 * 900  # a time no replayed row has
    assert tracker.journal.record([tracker.row_for(decision(BUY, at), frame, jr.ORIGIN_LIVE, at)]) == 1
    body = member.get("/api/stats").json()
    assert body["live"]["stats"]["total"] == 1
    assert body["live"]["by_side"]["BUY"]["total"] == 1 and body["live"]["by_side"]["SELL"]["total"] == 0
    # The digest is off on this site: the row's grade is B "disabled", counted under B with that reason.
    grades = body["by_grade"]["grades"]
    assert body["by_grade"]["graded_signals"] == 1 and grades["B"]["stats"]["total"] == 1
    assert grades["B"]["reasons"] == {"disabled": 1} and grades["A"]["stats"]["total"] == grades["C"]["stats"]["total"] == 0
    assert body["live"]["feed"] == {"source": s.source.name, "symbol": s.source.symbol, "timeframe": "M15"}

    (tmp_path / "backtest_summary.json").write_text(json.dumps(SUMMARY, ensure_ascii=False), encoding="utf-8")
    backtest = member.get("/api/stats").json()["backtest"]
    assert backtest["available"] is True and backtest["variant"] == "current"
    assert backtest["status"] == "experimental"
    assert backtest["gate"]["0.30"]["interval"] == "includes 0"  # the live rule's rows only: no F1 / F2
    assert backtest["summary"]["state"] == "done"
    assert "F1" not in json.dumps(backtest["gate"])
    # And the state's rules block says the same (the email and the page read it there).
    assert member.get("/api/state").json()["rules"]["backtest"]["state"] == "done"


def test_outcomes_can_be_limited_to_the_announced_signals(site):
    s = site()
    s.load()
    journal: jr.Journal = s.app.state.journal
    rows = settled_rows(journal)
    member = s.member()
    every = member.get("/api/outcomes", params={"period": "all", "side": "all", "origin": "all"}).json()
    announced = member.get("/api/outcomes", params={"period": "all", "side": "all", "origin": "announced"}).json()
    default = member.get("/api/outcomes", params={"period": "all", "side": "all"}).json()
    assert every["stats"]["total"] == len(rows) and every["origins"] == ["live", "late", "replay"]
    assert announced["origins"] == ["live"] and announced["origin"] == "announced"
    assert announced["stats"]["total"] == sum(row["origin"] == "live" for row in rows)
    assert default["origin"] == "all" and default["stats"] == every["stats"]  # the API's default is all
    assert member.get("/api/outcomes", params={"origin": "mine"}).status_code == 422


def test_the_mt5_check_names_why_the_source_could_not_be_compared(site, monkeypatch):
    from backend.app.datasource.base import DataSourceError

    monkeypatch.setattr(main, "MT5_CHECK_SPACING", 0.0)
    s = site()
    s.load()
    open_market(s)
    real = s.source.fetch_quote

    def failing() -> Any:
        raise DataSourceError("HTTP 500")

    monkeypatch.setattr(s.source, "fetch_quote", failing)
    answer = check(s.member(), 4000.0, 4000.3)
    assert answer.status_code == 503 and answer.json()["detail"] == {"code": "no_quote", "source": s.source.name}

    def old() -> Any:
        quote = real()
        return type(quote)(quote.source, quote.symbol, quote.time - 3600, quote.price, quote.bid, quote.ask, True)

    monkeypatch.setattr(s.source, "fetch_quote", old)
    answer = check(s.member(), 4000.0, 4000.3, headers=ORIGIN)
    detail = answer.json()["detail"]
    assert answer.status_code == 503 and detail["code"] == "quote_too_old" and detail["age"] > 60
