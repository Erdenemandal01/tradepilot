"""The public results page (no login, the owner's exception of 2026-12-16): access, allow-listed shape, the
interval math, the empty and the thin answers, the 60 s cache, the rest still behind login, and the page's words."""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

import pytest

from backend.app import public_results as pr
from backend.tests.test_live import no_exported_settings  # noqa: F401 - a fixture
from backend.tests.test_web import site  # noqa: F401 - a fixture

ROOT = Path(__file__).resolve().parents[2]


def journal_row(i: int, state: str, net_r: float | None, *, origin: str = "live", reason: str | None = None,
                side: str = "BUY") -> dict[str, Any]:
    return {"origin": origin, "side": side, "signal_time": 1_800_000_000 + i * 900, "timeframe": "M15",
            "state": state, "exit_reason": reason or {"win": "tp", "loss": "sl"}.get(state),
            "exit_time": 1_800_000_000 + i * 900 + 600, "net_r": net_r, "sl_distance": 9.0, "tp_distance": 12.0,
            "costs": 0.3, "cost_usd": 0.3, "email_status": "sent", "grade": "B", "digest_id": "dg-secret",
            "news_event_ids": "x"}


def paper_row(i: int, timeframe: str, state: str, net_r: float | None) -> dict[str, Any]:
    return {"id": f"mt1-{timeframe}-BUY-{i}", "timeframe": timeframe, "side": "SELL", "origin": "replay",
            "signal_time": 1_800_000_000 + i * 60, "sl_distance": 2.0, "tp_distance": 2.5,
            "outcome": {"state": state, "exit_reason": {"win": "tp", "loss": "sl"}.get(state),
                        "exit_time": 1_800_000_000 + i * 60 + 120, "net_r": net_r, "costs": 0.3}}


def walk_keys(answer: dict[str, Any]) -> None:
    assert set(answer) == pr.TOP_KEYS
    for block in answer["timeframes"]:
        assert set(block) == pr.TIMEFRAME_KEYS
    for row in answer["recent"]:
        assert set(row) == pr.RECENT_KEYS


# --- the math --------------------------------------------------------------------------------------


def test_the_wilson_interval_matches_the_textbook_values():
    assert pr.wilson(0, 0) is None
    low, high = pr.wilson(45, 100)
    assert low == pytest.approx(0.3561, abs=1e-4) and high == pytest.approx(0.5475, abs=1e-4)
    low, high = pr.wilson(0, 10)
    assert low == 0.0 and high == pytest.approx(0.2775, abs=1e-4)
    low, high = pr.wilson(10, 10)
    assert high == pytest.approx(1.0) and low == pytest.approx(0.7225, abs=1e-4)


def test_the_mean_interval_is_the_normal_one_and_needs_two_values():
    assert pr.mean_interval([1.0]) is None
    mean, low, high = pr.mean_interval([1.0, -1.0, 1.0, -1.0])
    half = pr.Z95 * math.sqrt(4 / 3) / 2
    assert mean == 0.0 and low == pytest.approx(-half) and high == pytest.approx(half)


def test_the_break_even_win_rate_uses_the_tp_sl_ratio_and_the_cost_in_r():
    rows = [{"tp_distance": 12.0, "sl_distance": 9.0, "cost": 0.3}] * 3
    c, ratio = 0.3 / 9.0, 12.0 / 9.0
    assert pr.break_even(rows) == pytest.approx((1 + c) / (1 + ratio))
    assert pr.break_even([{"tp_distance": 2.0, "sl_distance": 1.5, "cost": 0}]) == pytest.approx(1.5 / 3.5)


# --- the answer ------------------------------------------------------------------------------------


def test_an_empty_journal_gives_every_timeframe_with_zero_and_no_percentage():
    answer = pr.build([], [], symbol="XAUUSD", cost_usd=0.3, now=1_800_000_000)
    walk_keys(answer)
    assert [b["timeframe"] for b in answer["timeframes"]] == ["M15", "M1", "M5", "M30"]
    assert [b["kind"] for b in answer["timeframes"]] == ["announced", "simulation", "simulation", "simulation"]
    for block in answer["timeframes"]:
        assert block["closed"] == 0 and block["enough"] is False and block["win_rate"] is None
        assert block["equity"] == [] and block["first_signal"] is None and "30" in block["few_note"]
    assert answer["recent"] == [] and "0.30 USD" in answer["note"]
    assert "санхүүгийн зөвлөгөө биш" in answer["note"] and "симуляц" in answer["note"]


def test_fewer_than_thirty_closed_signals_say_so_instead_of_a_percentage():
    rows = [journal_row(i, "win" if i % 2 else "loss", 1.3 if i % 2 else -1.03) for i in range(29)]
    block = pr.build(rows, [], symbol="XAUUSD", cost_usd=0.3, now=0)["timeframes"][0]
    assert block["closed"] == 29 and block["enough"] is False
    for key in ("win_rate", "win_rate_ci", "avg_net_r", "avg_net_r_ci", "break_even_win_rate"):
        assert block[key] is None, key
    assert block["few_note"] == "Хаагдсан дохио 29 байна: 30-аас цөөн тул хувь гаргахгүй."
    assert block["total_net_r"] == pytest.approx(14 * 1.3 - 15 * 1.03)


def test_origins_and_timeframes_are_never_blended():
    live = [journal_row(i, "win" if i % 3 else "loss", 1.3 if i % 3 else -1.03) for i in range(40)]
    other = [journal_row(100 + i, "win", 1.3, origin=origin) for i, origin in enumerate(["late", "replay"] * 20)]
    paper = [paper_row(i, "M5", "loss", -1.1) for i in range(35)] + [paper_row(i, "M15", "win", 1.0) for i in range(5)]
    answer = pr.build(live + other, paper, symbol="XAUUSD", cost_usd=0.3, now=0)
    walk_keys(answer)
    m15, m1, m5, m30 = answer["timeframes"]
    wins = sum(1 for i in range(40) if i % 3)
    assert (m15["closed"], m15["wins"], m15["losses"]) == (40, wins, 40 - wins)  # late and replay rows left out
    assert m15["win_rate"] == pytest.approx(wins / 40, abs=1e-4)
    assert m15["win_rate_ci"] == [pytest.approx(v, abs=1e-4) for v in pr.wilson(wins, 40)]
    assert m5["closed"] == 35 and m5["wins"] == 0 and m5["kind"] == "simulation" and m5["win_rate"] == 0.0
    assert m1["closed"] == 0 and m30["closed"] == 0  # the paper account's M15 rows are not the announced M15
    assert m15["equity"][-1][1] == pytest.approx(m15["total_net_r"])
    assert len(answer["recent"]) == 75 and {r["kind"] for r in answer["recent"]} == {"announced", "simulation"}


def test_the_last_hundred_finished_signals_keep_every_loss_and_expiry():
    rows = [journal_row(i, "loss", -1.03) for i in range(90)]
    rows += [journal_row(200 + i, "no_entry", None) for i in range(20)]
    rows += [journal_row(300, "open", None), journal_row(301, "win", 1.0, reason="time")]
    answer = pr.build(rows, [], symbol="XAUUSD", cost_usd=0.3, now=0)
    recent = answer["recent"]
    assert len(recent) == 100 and [r["time"] for r in recent] == sorted((r["time"] for r in recent), reverse=True)
    assert recent[0]["outcome"] == "time" and {r["outcome"] for r in recent} == {"time", "expired", "sl"}
    assert sum(r["outcome"] == "sl" for r in recent) == 79  # 100 newest: 1 time, 20 expired, 79 losses
    assert all(r["net_r"] is None for r in recent if r["outcome"] == "expired")
    block = answer["timeframes"][0]
    assert (block["open"], block["expired"]) == (1, 20)


def test_nothing_outside_the_allow_list_leaves_even_when_rows_carry_more():
    answer = pr.build([journal_row(i, "win", 1.3) for i in range(31)], [], symbol="XAUUSD", cost_usd=0.3, now=0)
    walk_keys(answer)
    text = repr(answer)
    for word in ("email", "dg-secret", "digest", "grade", "news_event", "sl_distance"):
        assert word not in text, word


def test_the_answer_is_worked_out_at_most_once_a_minute():
    clock = [0.0]
    reads = []

    def rows():
        reads.append(clock[0])
        return [journal_row(1, "win", 1.3)]

    cached = pr.PublicResults(rows, list, symbol="XAUUSD", cost_usd=0.3, clock=lambda: clock[0], wall=lambda: 0.0)
    first = cached.answer()
    clock[0] = 59.9
    assert cached.answer() is first and reads == [0.0]
    clock[0] = 60.0
    assert cached.answer() is not first and reads == [0.0, 60.0] and cached.computed == 2


# --- the routes ------------------------------------------------------------------------------------


def test_the_public_routes_answer_without_a_session_and_the_rest_stays_closed(site):  # noqa: F811
    s = site()
    visitor = s.visitor()
    answer = visitor.get("/api/public/results")
    assert answer.status_code == 200
    walk_keys(answer.json())
    assert answer.headers["cache-control"] == "no-store" and "content-security-policy" in answer.headers
    assert visitor.get("/results").status_code == 200
    assert visitor.get("/static/results.js").status_code == 200
    for path in ("/api/state", "/api/outcomes", "/api/stats", "/api/signals", "/api/news", "/api/positions",
                 "/api/quality", "/api/candles?timeframe=M15&limit=5"):
        assert visitor.get(path).status_code == 401, path
    for path in ("/static/app.js",):
        assert visitor.get(path).status_code == 401, path
    assert visitor.get("/", follow_redirects=False).status_code == 303
    assert visitor.post("/api/public/results").status_code == 405  # read only


def test_the_public_route_reads_the_journal_once_per_minute(site):  # noqa: F811
    s = site()
    visitor = s.visitor()
    for _ in range(5):
        assert visitor.get("/api/public/results").status_code == 200
    assert s.app.state.public_results.computed == 1


# --- the page --------------------------------------------------------------------------------------


def test_the_page_uses_dohio_loads_nothing_from_elsewhere_and_writes_no_html():
    page = (ROOT / "frontend" / "results.html").read_text(encoding="utf-8")
    script = (ROOT / "frontend" / "static" / "results.js").read_text(encoding="utf-8")
    text = (page + script).lower()
    assert "дохио" in text and "сигнал" not in text
    assert "<script>" not in page and not re.search(r"<script(?![^>]*\bsrc=\"/static/)", page)
    assert not re.search(r"""(?:src|href)=["']https?://""", page) and "http://" not in script.replace(
        "http://www.w3.org/2000/svg", "")
    for banned in ("innerHTML", "insertAdjacentHTML", "outerHTML", "document.write", "eval("):
        assert banned not in script, banned
    assert "fetch('/api/public/results'" in script and "credentials: 'omit'" in script
    index = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    link = re.search(r'<a id="public-results-link" href="/results"[^>]*>', index)
    assert link and index.index('id="screen-history"') < link.start() < index.index('id="paper-history"')
