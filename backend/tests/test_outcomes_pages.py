"""GET /api/outcomes: pages of rows (limit, keyset cursor ``before``), rows_total, stats_by_origin.

The counts never depend on the page: ``stats`` covers every row of the filter, ``stats_by_origin``
the period + side rows of each origin apart. Every test writes to its own temporary SQLite file.
"""

from __future__ import annotations

from typing import Any

import pytest

from backend.app import journal as jr
from backend.app.core import simulate as sim
from backend.app.core.signal import BUY, SELL
from backend.tests.test_journal import STEP, T0, FineSource, candles, decision
from backend.tests.test_outcomes_web import settled_rows
from backend.tests.test_web import site  # noqa: F401 - the fixture

NOW = T0 + 200 * STEP
ORIGINS = [jr.ORIGIN_LIVE, jr.ORIGIN_REPLAY, jr.ORIGIN_LATE, jr.ORIGIN_REPLAY, jr.ORIGIN_LIVE]
STATES = [sim.WIN, sim.LOSS, sim.NO_ENTRY, sim.UNCERTAIN, sim.BREAKEVEN, sim.OPEN, sim.PENDING_ENTRY]
COUNT_KEYS = ("total", "pending_entry", "no_entry", "open", "win", "loss", "breakeven", "uncertain", "n_closed")


def record(journal: jr.Journal, k: int, at: int, side: str, origin: str) -> None:
    """One row of the given origin; its outcome cycles through the states."""
    tracker = jr.Tracker(journal, FineSource(), cost_usd=0.3)
    row = tracker.row_for(decision(side, at), candles([(100, 101, 99, 100)] * 3), origin, at + 60)
    assert journal.record([row]) == 1
    state = STATES[k % len(STATES)]
    net = {sim.WIN: 1.2, sim.LOSS: -1.1, sim.BREAKEVEN: 0.01}.get(state)
    result = sim.SimResult(row["id"], side, at, at + 2 * STEP, state, net_r=net, gross_r=net, exit_reason="tp" if net else None)
    journal.save_outcome(row["id"], result, 0.3, NOW)


def mixed_journal(path, count: int = 23) -> jr.Journal:
    """``count`` rows of every origin and state; a BUY and a SELL share each signal time (the id breaks the tie)."""
    journal = jr.Journal(path)
    for k in range(count):
        record(journal, k, T0 + (k // 2) * 3 * STEP, BUY if k % 2 == 0 else SELL, ORIGINS[k % len(ORIGINS)])
    return journal


def body(journal: jr.Journal, period: str = "all", side: str = "all", origin: str = "all", **page: Any) -> dict[str, Any]:
    return jr.outcomes(journal, period, side, NOW, 8, 0.3, origin, **page)


# A cursor walk stops after this many pages at most: a cursor that does not move on fails the test instead of
# hanging the suite (the project has no pytest timeout).
MAX_PAGES = 1000


def moved_on(sent: str | None, got: str | None) -> None:
    """Each next_before is strictly older than the cursor the page was asked with, so a walk always ends."""
    if sent is not None and got is not None:
        assert jr.parse_cursor(got) < jr.parse_cursor(sent), f"the cursor did not move on: {sent!r} -> {got!r}"


def walk(journal: jr.Journal, limit: int, **query: Any) -> list[dict[str, Any]]:
    """Every page from the newest on, following next_before."""
    pages, before = [], None
    for _ in range(MAX_PAGES):
        answer = body(journal, limit=limit, before=None if before is None else jr.parse_cursor(before), **query)
        pages.append(answer)
        moved_on(before, answer["next_before"])
        before = answer["next_before"]
        if before is None:
            return pages
        assert len(answer["rows"]) == limit  # only the last page may be short
    pytest.fail(f"the cursor walk did not end within {MAX_PAGES} pages")


def key(row: dict[str, Any]) -> tuple[int, str]:
    return int(row["signal_time"]), row["id"]


# --- the journal ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("limit", [1, 4, 7, 23, 200])
def test_a_cursor_walk_covers_every_row_once_newest_first_with_the_same_counts_on_every_page(tmp_path, limit):
    journal = mixed_journal(tmp_path / "signals.db")
    whole = body(journal)
    assert whole["rows_total"] == whole["stats"]["total"] == len(whole["rows"]) == 23 and whole["next_before"] is None
    pages = walk(journal, limit)
    assert len(pages) == -(-23 // limit)
    rows = [row for page in pages for row in page["rows"]]
    assert [r["id"] for r in rows] == [r["id"] for r in whole["rows"]]  # no overlap, no gap, the same order
    assert [key(r) for r in rows] == sorted((key(r) for r in rows), reverse=True)  # signal_time DESC, id DESC
    assert any(a["signal_time"] == b["signal_time"] for a, b in zip(rows, rows[1:]))  # ties exist, broken by id
    for page in pages:
        assert page["stats"] == whole["stats"] and page["stats_by_origin"] == whole["stats_by_origin"]
        assert page["stats_by_origin_side"] == whole["stats_by_origin_side"]  # 2026-12-16: every row, whatever the page
        assert page["rows_total"] == 23 and page["shadow"] == whole["shadow"]
    for page in pages[:-1]:
        assert page["next_before"] == f"{page['rows'][-1]['signal_time']}:{page['rows'][-1]['id']}"


def test_counts_never_depend_on_the_page_for_any_filter(tmp_path):
    journal = mixed_journal(tmp_path / "signals.db")
    for period in jr.PERIODS:
        for side in ("all", BUY, SELL):
            for origin in jr.ORIGIN_FILTERS:
                whole = body(journal, period, side, origin)
                first = body(journal, period, side, origin, limit=3)
                assert first["stats"] == whole["stats"] and first["stats_by_origin"] == whole["stats_by_origin"]
                assert first["stats_by_origin_side"] == whole["stats_by_origin_side"]
                assert first["rows_total"] == whole["rows_total"] == whole["stats"]["total"] == len(whole["rows"])
                assert first["rows"] == whole["rows"][:3]
                assert (first["next_before"] is None) == (whole["rows_total"] <= 3)


def test_stats_by_origin_counts_each_origin_apart_and_adds_up_to_all(tmp_path):
    journal = mixed_journal(tmp_path / "signals.db")
    for period in jr.PERIODS:
        for side in ("all", BUY, SELL):
            everything = body(journal, period, side, "all")
            announced = body(journal, period, side, "announced")
            by_origin = everything["stats_by_origin"]
            assert list(by_origin) == ["live", "late", "replay"]
            assert announced["stats_by_origin"] == by_origin  # whatever the origin filter says
            for name in COUNT_KEYS:
                assert sum(by_origin[o][name] for o in by_origin) == everything["stats"][name], (period, side, name)
            assert by_origin["live"] == announced["stats"]  # «Зарласан» = the announced filter's own counts
            for origin, stats in by_origin.items():
                assert stats["total"] == sum(1 for r in everything["rows"] if r["origin"] == origin)
                assert set(stats) == set(everything["stats"])  # the same shape as stats
    # Never one blended rate: the replay rows' win rate is their own.
    whole = body(journal)
    replay_rows = [r for r in whole["rows"] if r["origin"] == "replay"]
    wins = sum(r["outcome"]["state"] == sim.WIN for r in replay_rows)
    closed = sum(r["outcome"]["state"] in sim.CLOSED_STATES for r in replay_rows)
    assert whole["stats_by_origin"]["replay"]["win_rate"] == pytest.approx(wins / closed)


@pytest.mark.parametrize("cost", [0.3, 0.9])
def test_each_origin_is_also_split_by_side(tmp_path, cost):
    # 2026-12-16, the owner's request: how many of each side won and lost, still each origin apart. At the stored
    # cost and at another one (each row re-priced from its gross R, as the counts are).
    journal = mixed_journal(tmp_path / "signals.db")
    for period in jr.PERIODS:
        for side in ("all", BUY, SELL):
            answer = jr.outcomes(journal, period, side, NOW, 8, cost, "all")
            split = answer["stats_by_origin_side"]
            assert list(split) == ["live", "late", "replay"]
            assert jr.outcomes(journal, period, side, NOW, 8, cost, "announced")["stats_by_origin_side"] == split
            for origin, sides in split.items():
                assert list(sides) == [BUY, SELL]
                for name in COUNT_KEYS:  # the two sides add up to the origin's own counts
                    assert sides[BUY][name] + sides[SELL][name] == answer["stats_by_origin"][origin][name], (
                        period, side, origin, name)
                for one in (BUY, SELL):
                    rows = [r for r in answer["rows"] if r["origin"] == origin and r["side"] == one]
                    assert sides[one]["total"] == len(rows)
                    assert sides[one]["win"] == sum(r["outcome"]["state"] == sim.WIN for r in rows)
                    assert sides[one]["loss"] == sum(r["outcome"]["state"] == sim.LOSS for r in rows)
                    if side != "all" and one != side:
                        assert sides[one]["total"] == 0  # a side filter leaves the other side empty
                    assert set(sides[one]) == set(answer["stats"])


def test_a_row_written_between_two_pages_causes_no_duplicate_and_no_gap(tmp_path):
    journal = mixed_journal(tmp_path / "signals.db")
    first = body(journal, limit=5)
    rest_before = [r["id"] for r in body(journal)["rows"][5:]]
    record(journal, 99, T0 + 40 * 3 * STEP, BUY, jr.ORIGIN_LIVE)  # newer than every row: belongs before page 1
    record(journal, 98, T0 - 3 * STEP, SELL, jr.ORIGIN_REPLAY)  # older than every row: belongs on the last page
    later = []
    before = first["next_before"]
    for _ in range(MAX_PAGES):
        if before is None:
            break
        page = body(journal, limit=5, before=jr.parse_cursor(before))
        later += [r["id"] for r in page["rows"]]
        moved_on(before, page["next_before"])
        before = page["next_before"]
        assert page["rows_total"] == 25  # the counts are always today's
    else:
        pytest.fail(f"the cursor walk did not end within {MAX_PAGES} pages")
    assert later == rest_before + [jr.signal_id(1, SELL, T0 - 3 * STEP)]
    assert not set(later) & {r["id"] for r in first["rows"]}


def test_without_limit_every_row_comes_as_before_and_before_alone_gives_every_older_row(tmp_path):
    journal = mixed_journal(tmp_path / "signals.db")
    whole = body(journal)
    assert whole["next_before"] is None and len(whole["rows"]) == 23
    middle = whole["rows"][10]
    older = body(journal, before=(middle["signal_time"], middle["id"]))
    assert [r["id"] for r in older["rows"]] == [r["id"] for r in whole["rows"][11:]] and older["next_before"] is None
    assert older["stats"] == whole["stats"]
    assert body(journal, before=(0, "r0"))["rows"] == []  # older than everything: an empty page, same counts
    empty = jr.outcomes(jr.Journal(tmp_path / "other.db", jr.Feed("x", "y", "M15")), "all", "all", NOW, 8, 0.3, limit=5)
    assert empty["rows"] == [] and empty["rows_total"] == 0 and empty["next_before"] is None
    assert all(empty["stats_by_origin"][o]["total"] == 0 for o in jr.ALL_ORIGINS)


def test_every_row_names_its_instrument_the_answers_feed_symbol(tmp_path):
    # 2026-12-04 (additive): rows carry source_symbol, so the page can refuse to draw a row on another symbol's chart
    # (two feeds of one source differ by symbol only, e.g. binance XAUUSDT and PAXGUSDT).
    journal = mixed_journal(tmp_path / "signals.db")
    for answer in (body(journal), body(journal, limit=4)):
        assert answer["rows"] and answer["feed"]["symbol"] == FineSource.symbol
        assert {r["source_symbol"] for r in answer["rows"]} == {answer["feed"]["symbol"]}
        assert {r["source"] for r in answer["rows"]} == {answer["feed"]["source"]}


@pytest.mark.parametrize(
    "text",
    ["", "1795300200", ":r1-BUY-1", "1795300200:", "abc:r1-BUY-1", "-5:r1", "1795300200:r1 BUY", "1:" + "x" * 65, "1:a:b",
     "1795300200;r1", "١٢٣:r1", "1795300200:r1\n"],  # fmt: skip
)
def test_a_cursor_that_is_not_signal_time_colon_id_is_refused(text):
    with pytest.raises(ValueError):
        jr.parse_cursor(text)


def test_a_cursor_names_a_row_and_reads_back():
    assert jr.parse_cursor("1795300200:r1-BUY-1795300200") == (1795300200, "r1-BUY-1795300200")
    assert jr.cursor_of({"signal_time": 1795300200, "id": "r1-SELL-1795300200"}) == "1795300200:r1-SELL-1795300200"


@pytest.mark.parametrize("limit", [0, -1, 201])
def test_a_limit_outside_1_to_200_is_refused(tmp_path, limit):
    with pytest.raises(ValueError):
        body(mixed_journal(tmp_path / "signals.db", count=2), limit=limit)


# --- the route --------------------------------------------------------------------------------------------------


def test_the_route_pages_the_rows_and_keeps_the_counts_whole(site):
    s = site()
    s.load()
    journal: jr.Journal = s.app.state.journal
    rows = settled_rows(journal)
    assert len(rows) >= 2
    member = s.member()
    query = {"period": "all", "side": "all", "origin": "all"}
    whole = member.get("/api/outcomes", params=query).json()
    assert whole["rows_total"] == len(rows) == len(whole["rows"]) and whole["next_before"] is None
    seen, before = [], None
    for _ in range(MAX_PAGES):
        page = member.get("/api/outcomes", params={**query, "limit": 1, **({} if before is None else {"before": before})})
        assert page.status_code == 200
        answer = page.json()
        assert answer["stats"] == whole["stats"] and answer["stats_by_origin"] == whole["stats_by_origin"]
        assert answer["rows_total"] == whole["rows_total"]
        seen += [r["id"] for r in answer["rows"]]
        moved_on(before, answer["next_before"])
        before = answer["next_before"]
        if before is None:
            break
    else:
        pytest.fail(f"the cursor walk did not end within {MAX_PAGES} pages")
    assert seen == [r["id"] for r in whole["rows"]]
    for name in COUNT_KEYS:
        assert sum(whole["stats_by_origin"][o][name] for o in jr.ALL_ORIGINS) == whole["stats"][name]


def test_the_route_refuses_a_bad_cursor_with_400_and_a_bad_limit_with_422_never_repeating_them(site):
    s = site()
    member = s.member()
    for bad in ("1795300200", "x:y", "1795300200:<script>", "9" * 13 + ":r1"):
        answer = member.get("/api/outcomes", params={"before": bad})
        assert answer.status_code == 400 and answer.json() == {"detail": {"code": "bad_cursor"}}, bad
        assert "script" not in answer.text and "9" * 13 not in answer.text
    for bad in ("0", "201", "-3", "abc", "1.5"):
        answer = member.get("/api/outcomes", params={"limit": bad})
        assert answer.status_code == 422, bad
        assert "abc" not in answer.text
    assert member.get("/api/outcomes", params={"limit": 200, "before": "1795300200:r1-BUY-1795300200"}).status_code == 200
    assert s.visitor().get("/api/outcomes", params={"limit": 1}).status_code == 401
