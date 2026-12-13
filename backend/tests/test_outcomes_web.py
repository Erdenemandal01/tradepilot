"""The routes added beside the signals: outcomes, swing, backtest, the MT5 check; the login brake behind a proxy.

The app runs on the fake source and clock of test_web (``site``). No network,
no broker: the MT5 prices are typed by the test as the owner types them.
"""

from __future__ import annotations

import json
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app import auth, main
from backend.app import journal as jr
from backend.app.core import pricecheck
from backend.scripts import compare_prices as cp
from backend.tests.test_journal import STEP, T0, candles, decision
from backend.tests.test_web import PASSWORD, SATURDAY, site  # noqa: F401 - the fixture

ORIGIN = {"Origin": "http://testserver"}


def wait_for(condition: Any, timeout: float = 10.0) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = condition()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError("not reached in time")


def open_market(s: Any) -> None:
    """The site's clock at the fake source's moment (a Friday afternoon: the market is open)."""
    s.clock.now = s.source.clock.now + 1
    assert not pricecheck.probably_closed(s.clock.now)


def settled_rows(journal: jr.Journal) -> list[dict[str, Any]]:
    """Wait for the first worker batch to assign each row its initial simulated state."""
    def ready():
        rows = journal.rows()
        return rows if rows and all(row["state"] is not None for row in rows) else None

    return wait_for(ready)


# --- outcomes ---------------------------------------------------------------------------------------------


def test_positions_expose_only_the_current_feeds_closed_candle_sequence(site, monkeypatch):
    s = site()
    frame = candles([(100, 101, 99, 100)] * 3)
    current = T0 + 3 * STEP
    monkeypatch.setattr(s.feed, "now", lambda: current)
    member = s.member()
    assert member.get("/api/positions").json()["rows"] == []
    tracker = s.app.state.tracker
    sent = [decision("BUY", T0, score=3), decision("SELL", T0 + STEP, score=-4), decision("BUY", current, score=5)]
    tracker.update(frame, [(signal, jr.ORIGIN_REPLAY) for signal in sent], current)
    body = member.get("/api/positions").json()
    assert body["observed_at"] == current
    assert body["feed"] == {"source": s.source.name, "symbol": s.source.symbol, "timeframe": "M15"}
    (row,) = body["rows"]
    assert (row["source_symbol"], row["signal_time"], row["score"]) == (s.source.symbol, current, 5)
    assert len(member.get("/api/outcomes?period=all").json()["rows"]) == 3


def test_outcomes_come_from_the_journal_with_the_simulation_label(site):
    s = site()
    s.load()
    journal: jr.Journal = s.app.state.journal
    rows = wait_for(lambda: journal.rows())  # written on the journal's own thread
    member = s.member()
    body = member.get("/api/outcomes", params={"period": "all", "side": "all"}).json()
    assert body["label"] == "simulation" and body["cost"] == {"usd": 0.30, "label": "тооцоолсон зардал"}
    assert body["stats"]["total"] == len(rows) == len(body["rows"])
    assert set(body["rows"][0]) >= {"id", "side", "signal_time", "outcome", "reference", "leg_id", "swing"}
    assert body["rows"][0]["reference"]["counted_in_pnl"] is False
    buy = member.get("/api/outcomes", params={"period": "all", "side": "BUY"}).json()["stats"]["total"]
    sell = member.get("/api/outcomes", params={"period": "all", "side": "SELL"}).json()["stats"]["total"]
    assert buy + sell == body["stats"]["total"]
    for bad in ({"period": "week"}, {"side": "buy"}):
        assert member.get("/api/outcomes", params=bad).status_code == 422


# --- swing ------------------------------------------------------------------------------------------------


def test_the_swing_view_is_for_the_last_closed_candle_and_changes_no_signal(site):
    s = site()
    s.load()
    member = s.member()
    before = member.get("/api/state").json()
    body = member.get("/api/swing").json()
    frame = s.feed.frame()
    last_open = int(frame[frame["closed"]]["time"].iloc[-1])
    assert body["available"] and body["analysed_at"] == last_open + 900 and body["candle_time"] == last_open
    assert body["state"] in ("up", "down", "wait") and body["decides_signals"] is False
    assert body["experimental_filters"] is True
    assert {"h1", "confirm_levels", "invalidate_level", "reasons", "support", "resistance"} <= set(body)
    after = member.get("/api/state").json()
    assert after["card"] == before["card"] and after["log"] == before["log"]
    card = after["card"]
    if card["kind"] == "signal":
        assert body["agreement"]["side"] == card["side"] and body["agreement"]["experimental"] is True
    else:
        assert body["agreement"] is None


# --- backtest -----------------------------------------------------------------------------------------------


SUMMARY = {
    "generated_at": "2026-11-24 11:07 UTC",
    "label": "Симуляц",
    "rules_version": 1,
    "engine": "PLAN 6",
    "data": {"source": "x", "first": "a", "end": "b", "candles": 10, "holes": 0, "sent_signals": 3, "cut_time": "c", "cut_index": 7},
    "hours_model": "assumed",
    "costs": [{"usd_per_oz": 0.3, "label": "estimated cost (тооцоолсон зардал)"}],
    "periods": {"whole": "w", "first_70": "f", "last_30": "l"},
    "results": {"current": {"0.30": {"last_30": {"n_closed": 615, "avg_net_r": 0.039}}}},
    "gate_rule": "PLAN 6",
    "gate": {"current": {"0.30": {"met": True, "interval": "includes 0"}}},
    "status": {"current": "experimental", "F1": "experimental", "F2": "experimental"},
    "sensitivity": {
        "delay_last_30": {"+1 candle, anyway|current|0.30|last_30": {"n_closed": 643, "avg_net_r": -0.013}, "+1 candle, anyway|F1|0.30|last_30": {}},
        "m1_ties": {"current|0.30|whole": {"n_closed": 1905, "both_touched": 6, "changed_sl_to_tp": 3}},
        "measured_delay": {"median_s": 4.5},
    },
}


def test_the_backtest_block_is_the_summary_files_dashboard_part_or_unavailable(site, tmp_path):
    s = site()
    member = s.member()
    assert member.get("/api/backtest").json() == {"available": False}
    (tmp_path / "backtest_summary.json").write_text(json.dumps(SUMMARY, ensure_ascii=False), encoding="utf-8")
    body = member.get("/api/backtest").json()
    assert body["available"] and body["status"]["F1"] == "experimental" and body["experimental"] == ["F1", "F2"]
    assert body["cut"] == {"time": "c", "index": 7} and body["gate"]["current"]["0.30"]["interval"] == "includes 0"
    assert body["costs"][0]["label"].endswith("(тооцоолсон зардал)")
    assert list(body["sensitivity"]["delay_last_30"]) == ["+1 candle, anyway"]  # current at 0.30 only
    assert body["sensitivity"]["m1_ties"]["current|0.30|whole"]["changed_sl_to_tp"] == 3
    (tmp_path / "backtest_summary.json").write_text("{not json", encoding="utf-8")
    assert member.get("/api/backtest").json() == {"available": False}


# --- the MT5 check ------------------------------------------------------------------------------------------


def check(client: TestClient, bid: Any, ask: Any, confirm: bool = False, headers: dict | None = None) -> Any:
    return client.post("/api/mt5-check", json={"bid": bid, "ask": ask, "confirm": confirm}, headers=ORIGIN if headers is None else headers)


def test_the_mt5_check_returns_the_signed_differences_and_saves_a_compare_prices_row(site, tmp_path, monkeypatch):
    monkeypatch.setattr(main, "MT5_CHECK_SPACING", 0.0)
    s = site()
    s.load()
    open_market(s)
    member = s.member()
    price = float(s.source.candles["open"].iloc[s.source.cursor - 1])
    source_bid, source_ask = price - 0.05, price + 0.05  # what the fake source quotes
    typed_bid, typed_ask = round(source_bid - 6.6, 2), round(source_ask - 6.4, 2)
    reply = check(member, f"{typed_bid:.2f}".replace(".", ","), typed_ask)  # a decimal comma too
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert body["mt5"]["typed_by_hand"] is True and body["saved"] is True and body["flags"] == []
    assert (body["mt5"]["bid"], body["mt5"]["ask"]) == (typed_bid, typed_ask)
    assert body["bid_diff"] == round(body["bid_diff"], 5)
    assert body["source"]["bid"] == pytest.approx(source_bid) and body["source"]["ask"] == pytest.approx(source_ask)
    assert body["bid_diff"] == pytest.approx(typed_bid - source_bid, abs=1e-5)  # MT5 bid minus source bid
    assert body["ask_diff"] == pytest.approx(typed_ask - source_ask, abs=1e-5)  # MT5 ask minus source ask
    mid_diff = (typed_bid + typed_ask) / 2 - price
    assert body["mid_diff"] == pytest.approx(mid_diff, abs=1e-5) and abs(mid_diff + 6.5) < 0.02
    assert body["mt5"]["spread"] == pytest.approx(typed_ask - typed_bid, abs=1e-5) and body["source"]["spread"] == pytest.approx(0.1, abs=1e-5)
    assert body["checked_at"] == s.clock.now and body["source"]["age"] == pytest.approx(1.0)

    rows = cp.read_rows(tmp_path / "price_compare.csv")
    assert len(rows) == 1 and set(cp.FIELDS) == set(rows[0])
    row = rows[0]
    assert row["origin"] == "web" and row["source"] == "fake" and row["flag"] == ""
    assert float(row["difference"]) == pytest.approx(-mid_diff, abs=1e-5)  # compare_prices' meaning: source minus MT5 mid
    assert float(row["bid_diff"]) == pytest.approx(typed_bid - source_bid, abs=1e-5)
    assert float(row["ask_diff"]) == pytest.approx(typed_ask - source_ask, abs=1e-5)
    assert float(row["zone_half_width"]) > 0
    said: list[str] = []
    assert cp.report("fake", tmp_path / "price_compare.csv", said.append) == 0  # the script counts it
    assert any(line.startswith("readings:") and " 1 (target 20)" in line for line in said)

    listing = member.get("/api/mt5-checks").json()
    assert listing["progress"] == {"readings": 1, "left_out": 0, "target": 20, "hours": 1, "min_hours": 6, "done": False}
    assert listing["readings"][0]["mid_diff"] == pytest.approx(mid_diff, abs=1e-5) and listing["readings"][0]["origin"] == "web"


@pytest.mark.parametrize(
    "bid, ask",
    [("abc", "4000"), ("4000.2", "4000.1"), (0, 1), (-1, 2), ("nan", "4000"), ("inf", "inf"), (True, 4000), ("", "4000"), ("1" * 40, "4000")],
)
def test_the_mt5_check_validates_the_typed_prices_like_compare_prices(site, bid, ask):
    s = site()
    s.load()
    reply = check(s.member(), bid, ask)
    assert reply.status_code == 422
    assert s.source.quotes == 1  # the source was not asked (only by the one feed cycle)


def test_the_mt5_check_needs_the_sites_own_origin(site, tmp_path):
    s = site()
    s.load()
    member = s.member()
    for headers in ({}, {"Origin": "http://evil.example"}, {"Origin": "null"}, {"Origin": "http://testserver.evil"}):
        assert check(member, 4000.0, 4000.3, headers=headers).status_code == 403
    assert not (tmp_path / "price_compare.csv").exists()


def test_an_unusual_reading_needs_confirm_true_and_is_flagged(site, tmp_path, monkeypatch):
    monkeypatch.setattr(main, "MT5_CHECK_SPACING", 0.0)
    s = site()
    s.load()
    open_market(s)
    member = s.member()
    price = float(s.source.candles["open"].iloc[s.source.cursor - 1])
    far = round(price * 0.98, 2)  # 2% away: a slip of the keyboard, probably
    first = check(member, far, far + 0.2)
    assert first.status_code == 409
    detail = first.json()["detail"]
    assert detail["code"] == "confirm_needed" and [r["code"] for r in detail["reasons"]] == ["implausible"]
    assert not (tmp_path / "price_compare.csv").exists()  # nothing saved before the confirmation
    second = check(member, far, far + 0.2, confirm=True)
    assert second.status_code == 200 and second.json()["flag"] == cp.CONFIRMED and second.json()["confirmed"] is True
    assert cp.read_rows(tmp_path / "price_compare.csv")[0]["flag"] == cp.CONFIRMED


def test_a_reading_while_the_market_is_probably_closed_needs_confirm_and_is_left_out_of_the_verdict(site, tmp_path, monkeypatch):
    monkeypatch.setattr(main, "MT5_CHECK_SPACING", 0.0)
    s = site(cursor=SATURDAY)
    s.load()
    s.clock.now = s.source.clock.now + 1
    assert pricecheck.probably_closed(s.clock.now)
    price = float(s.source.candles["open"].iloc[s.source.cursor - 1])
    member = s.member()
    reply = check(member, round(price - 0.1, 2), round(price + 0.1, 2))
    assert reply.status_code == 409 and [r["code"] for r in reply.json()["detail"]["reasons"]] == ["market_closed"]
    assert check(member, round(price - 0.1, 2), round(price + 0.1, 2), confirm=True).json()["flag"] == cp.MARKET_CLOSED
    assert member.get("/api/mt5-checks").json()["progress"]["left_out"] == 1


def test_checks_are_spaced_so_the_source_is_not_hammered(site, tmp_path):
    s = site()
    s.load()
    open_market(s)
    member = s.member()
    price = float(s.source.candles["open"].iloc[s.source.cursor - 1])
    assert check(member, round(price - 0.1, 2), round(price + 0.1, 2)).status_code == 200
    again = check(member, round(price - 0.1, 2), round(price + 0.1, 2))
    assert again.status_code == 429 and int(again.headers["retry-after"]) >= 1


def test_a_source_without_bid_and_ask_is_an_error_not_a_guess(site, monkeypatch):
    monkeypatch.setattr(main, "MT5_CHECK_SPACING", 0.0)
    s = site()
    s.load()
    open_market(s)
    real = s.source.fetch_quote

    def no_book() -> Any:
        quote = real()
        return type(quote)(quote.source, quote.symbol, quote.time, quote.price, None, None, quote.timed_by_source)

    monkeypatch.setattr(s.source, "fetch_quote", no_book)
    answer = check(s.member(), 4000.0, 4000.3)
    # The page shows this reason in Mongolian (a source such as Twelve Data gives one price only).
    assert answer.status_code == 503 and answer.json()["detail"] == {"code": "no_bid_ask", "source": s.source.name}


@pytest.mark.parametrize(("status", "retry_after", "pause"), [(418, 120.0, 120), (429, None, main.MT5_REFUSED_WAIT)])
def test_after_a_refusal_by_the_source_no_check_asks_it_again_until_its_wait_is_over(site, monkeypatch, status, retry_after, pause):
    clock = [1000.0]
    monkeypatch.setattr(main, "_monotonic", lambda: clock[0])
    s = site()
    s.load()
    open_market(s)
    asked: list[float] = []

    def refused() -> Any:
        asked.append(clock[0])
        raise main.DataSourceError("HTTP refused", status=status, retry_after=retry_after)

    monkeypatch.setattr(s.source, "fetch_quote", refused)
    member = s.member()
    answers = []
    for _ in range(5):  # «Тулгах» pressed every 2 seconds
        answers.append(check(member, 4000.0, 4000.3))
        clock[0] += 2.0
    assert [a.status_code for a in answers] == [503] * 5
    assert len(asked) == 1  # only the first press reached the source
    assert all(a.json()["detail"]["code"] == "source_refused" for a in answers)
    assert int(answers[0].headers["retry-after"]) == pause and int(answers[1].headers["retry-after"]) == pause - 2
    clock[0] = asked[0] + pause  # the wait is over: the next press asks again
    assert check(member, 4000.0, 4000.3).status_code == 503 and len(asked) == 2


def test_a_readings_file_held_by_another_program_is_a_503_with_its_reason_and_the_source_is_not_asked(site, monkeypatch):
    monkeypatch.setattr(main, "MT5_CHECK_SPACING", 0.0)
    s = site()
    s.load()
    open_market(s)
    member = s.member()
    price = float(s.source.candles["open"].iloc[s.source.cursor - 1])
    asked: list[int] = []
    real_quote = s.source.fetch_quote
    monkeypatch.setattr(s.source, "fetch_quote", lambda: asked.append(1) or real_quote())
    real_read = cp.read_rows

    def locked(*args: Any) -> Any:
        raise PermissionError(13, "Permission denied")  # what Excel's lock gives on Windows

    monkeypatch.setattr(cp, "read_rows", locked)
    answer = check(member, round(price - 0.1, 2), round(price + 0.1, 2))
    assert answer.status_code == 503 and answer.json()["detail"] == {"code": "readings_unavailable"}
    assert asked == []  # nothing was asked of the source for a reading that could not be kept
    listed = member.get("/api/mt5-checks")
    assert listed.status_code == 503 and listed.json()["detail"]["code"] == "readings_unavailable"

    # Locked only for the write (after the source was asked): still a 503 with the reason, not a 500.
    monkeypatch.setattr(cp, "read_rows", real_read)
    monkeypatch.setattr(cp, "write_rows", locked)
    answer = check(member, round(price - 0.1, 2), round(price + 0.1, 2))
    assert answer.status_code == 503 and answer.json()["detail"] == {"code": "readings_unavailable"} and asked == [1]
    monkeypatch.undo()


def readings_file(path: Any, feeds: list[tuple[str, str | None]]) -> None:
    """One reading per (source, source_symbol) in compare_prices' format; None: a row without the column's value."""
    rows = []
    for k, (source, symbol) in enumerate(feeds):
        moment = 1_794_398_400 + k * 3600  # a Wednesday noon on, one an hour
        rows.append(
            {
                "time": f"{moment:.3f}", "utc": f"u{k}", "broker_bid": "4062.08", "broker_ask": "4062.21",
                "broker_mid": "4062.145", "broker_spread": "0.13", "source": source, "source_symbol": symbol or "",
                "source_price": f"{4068.0 + k}", "difference": f"{5.855 + k}", "seconds": "5", "zone_half_width": "1.0",
                "flag": "", "origin": "web", "checked_at": f"{moment:.3f}",
            }
        )  # fmt: skip
    cp.write_rows(path, rows)


def test_mt5_readings_of_another_symbol_or_of_no_symbol_are_never_counted(tmp_path):
    from backend.app import mt5check

    path = tmp_path / "price_compare.csv"
    feeds = [("binance", "XAUUSDT"), ("binance", "PAXGUSDT"), ("binance", None), ("twelvedata", "XAUUSDT"), ("binance", "XAUUSDT")]
    readings_file(path, feeds)
    checks = mt5check.PriceChecks(path, "binance", "XAUUSDT")
    assert [(r["source"], r["source_symbol"], r["utc"]) for r in checks.rows()] == [
        ("binance", "XAUUSDT", "u0"),
        ("binance", "XAUUSDT", "u4"),
    ]
    assert checks.progress()["readings"] == 2 and checks.progress()["left_out"] == 0
    assert [r["source_mid"] for r in checks.recent()] == [4072.0, 4068.0]  # newest first, its own symbol only
    assert [r["utc"] for r in mt5check.PriceChecks(path, "binance", "PAXGUSDT").rows()] == ["u1"]
    assert mt5check.PriceChecks(path, "binance", "").rows() == []  # an unknown symbol is never a feed's
    # The script reads the same file the same way when it is given the symbol (its --report gives the configured one).
    said: list[str] = []
    assert cp.report("binance", path, said.append, source_symbol="XAUUSDT") == 0
    assert any(line.startswith("readings:") and " 2 (target 20), source binance XAUUSDT" in line for line in said)
    assert cp.report("binance", path, [].append, source_symbol="GOLD") == 1
    removed = cp.undo_last(path, "binance", "PAXGUSDT")
    assert removed is not None and removed["utc"] == "u1"
    assert [r["utc"] for r in cp.read_rows(path)] == ["u0", "u2", "u3", "u4"]


def test_the_page_lists_only_this_feeds_mt5_readings(site, tmp_path):
    readings_file(tmp_path / "price_compare.csv", [("fake", "XAUTEST"), ("fake", "OTHER"), ("fake", None), ("binance", "XAUTEST")])
    listing = site().member().get("/api/mt5-checks").json()
    assert listing["progress"]["readings"] == 1 and [r["source_mid"] for r in listing["readings"]] == [4068.0]


def test_a_journal_held_by_another_program_is_a_503_not_a_500(site, monkeypatch):
    import sqlite3

    s = site()
    s.load()
    journal: jr.Journal = s.app.state.journal
    wait_for(lambda: journal.rows())
    other = sqlite3.connect(str(journal.path), isolation_level=None)
    member = s.member()
    try:
        journal.close()  # a fresh connection, with a short wait, so the test is quick
        connect = sqlite3.connect
        monkeypatch.setattr(jr.sqlite3, "connect", lambda *a, **k: connect(*a, **{**k, "timeout": 0.2}))
        other.execute("BEGIN EXCLUSIVE")
        answer = member.get("/api/outcomes", params={"period": "all", "side": "all"})
        assert answer.status_code == 503 and answer.json()["detail"] == {"code": "journal_unavailable"}
        assert answer.headers["retry-after"] == str(main.JOURNAL_RETRY_SECONDS)
        assert member.get("/api/health").status_code == 200
    finally:
        other.execute("ROLLBACK")
        other.close()
    assert member.get("/api/outcomes", params={"period": "all", "side": "all"}).status_code == 200


def test_mt5_numbers_never_reach_the_candles_quotes_signals_or_forecast(site, tmp_path, monkeypatch):
    monkeypatch.setattr(main, "MT5_CHECK_SPACING", 0.0)
    s = site()
    s.load()
    open_market(s)
    member = s.member()
    price = float(s.source.candles["open"].iloc[s.source.cursor - 1])
    typed_bid, typed_ask = round(price - 3.37, 2), round(price - 3.03, 2)
    frame_before = s.feed.frame()
    quote_before = s.feed._quote
    def seen() -> dict[str, Any]:
        quote = member.get("/api/quote").json()
        return {
            "quote": {key: quote[key] for key in ("price", "bid", "ask", "source")},
            "signal": member.get("/api/signal/latest").json(),
            "log": member.get("/api/signals").json(),
        }

    seen_before = seen()
    candles_before = member.get("/api/candles", params={"timeframe": "M15", "limit": 50}).json()["bars"]
    prediction_before = s.feed.prediction()
    assert check(member, typed_bid, typed_ask).status_code == 200
    assert check(member, typed_bid, typed_ask, confirm=True).status_code == 200
    assert s.feed.frame() is frame_before and s.feed._quote is quote_before  # the feed holds what it held
    assert seen() == seen_before
    assert member.get("/api/candles", params={"timeframe": "M15", "limit": 50}).json()["bars"] == candles_before
    assert s.feed.prediction() == prediction_before
    state = json.dumps(member.get("/api/state").json())
    for typed in (typed_bid, typed_ask):
        assert repr(typed) not in state
    s.source.clock.now += 2
    s.feed.poll()  # the next cycle: candles and quote from the source alone
    assert repr(typed_bid) not in json.dumps(member.get("/api/state").json())
    rows = wait_for(lambda: s.app.state.journal.rows())
    assert not any("mt5" in key or "broker" in key for key in rows[0])  # the journal has no MT5 column at all
    assert all(typed not in row.values() for row in rows for typed in (typed_bid, typed_ask))


# --- the login brake behind the proxy -------------------------------------------------------------------------


def proxied(s: Any, address: str, password: str) -> int:
    client = TestClient(s.app, client=("127.0.0.1", 50000))
    return client.post("/api/login", json={"password": password}, headers={"X-Forwarded-For": address}).status_code


def test_behind_the_proxy_each_client_address_has_its_own_pause(site):
    s = site(trust_proxy_headers=True)
    for _ in range(auth.Throttle.FREE_TRIES):
        assert proxied(s, "203.0.113.7", "wrong") == 401
    assert proxied(s, "203.0.113.7", "wrong") == 429  # the stranger waits
    assert proxied(s, "198.51.100.20", PASSWORD) == 200  # the owner, from another address, gets in
    # A client cannot pick its own address: only the last entry (the proxy's) counts.
    assert proxied(s, "198.51.100.20, 203.0.113.7", "wrong") == 429


def test_without_proxy_trust_the_forwarded_header_is_ignored(site):
    s = site()  # trust_proxy_headers off (the default)
    for k in range(auth.Throttle.FREE_TRIES):
        assert proxied(s, f"203.0.113.{k}", "wrong") == 401
    assert proxied(s, "198.51.100.20", PASSWORD) == 429  # all came from 127.0.0.1: one address


def test_the_forwarded_header_counts_only_when_the_peer_is_the_local_proxy(site):
    s = site(trust_proxy_headers=True)
    stranger = TestClient(s.app, client=("192.0.2.50", 40000))  # not loopback: X-Forwarded-For is its own claim
    for k in range(auth.Throttle.FREE_TRIES):
        assert stranger.post("/api/login", json={"password": "x"}, headers={"X-Forwarded-For": f"10.0.0.{k}"}).status_code == 401
    assert stranger.post("/api/login", json={"password": "x"}, headers={"X-Forwarded-For": "10.0.0.99"}).status_code == 429


def test_client_address_reads_the_last_forwarded_entry_only_from_a_loopback_peer():
    class Request:
        def __init__(self, peer: str, forwarded: str | None) -> None:
            self.client = type("Peer", (), {"host": peer})()
            self.headers = {} if forwarded is None else {"x-forwarded-for": forwarded}

    assert main.client_address(Request("127.0.0.1", "1.2.3.4"), True) == "1.2.3.4"
    assert main.client_address(Request("::1", "9.9.9.9, 1.2.3.4"), True) == "1.2.3.4"
    assert main.client_address(Request("127.0.0.1", "1.2.3.4"), False) == "127.0.0.1"
    assert main.client_address(Request("10.1.1.1", "1.2.3.4"), True) == "10.1.1.1"
    assert main.client_address(Request("127.0.0.1", "not an address"), True) == "forwarded:invalid"
    assert main.client_address(Request("127.0.0.1", None), True) == "127.0.0.1"
