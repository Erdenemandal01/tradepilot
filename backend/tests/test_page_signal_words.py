"""The words around a signal on the page (2026-12-23): repeats, dead-period signals, their age, the honest figure first.

From the outside review of 2026-12-23. The signal card and the browser notice say when an earlier announced signal of the
same side is still open in the simulation, how old the signal is, and that this run of the server did not announce it;
a signal it did not announce makes no notice, sound or tab title. The panel «Дохионы үр дүн» opens with the
one-position-at-a-time result of the announced signals over all time. Display only: these tests run the real app.js functions in node over the
page's stand-ins (test_page_text) and check the page files.
"""

from __future__ import annotations

import copy
import json
import re
from typing import Any

from backend.tests.test_page_ema import contrast
from backend.tests.test_page_outcome_record import BODY, EMPTY, buy_only, interval, record_script
from backend.tests.test_page_text import (
    APP, CSS, FAKE_DOM, PAGE, TREE, as_hex, coin_opacities, hex_of, history_script, js_part, js_parts, laid, outcome_stats, rgba_of, root_values,
    run_node,
)  # fmt: skip

T = 1795189500  # the card's candle closed: 2026-11-20 15:45 UTC, 23:45 in the display zone (UTC+8)
FEED = {"source": "binance", "symbol": "XAUUSDT", "timeframe": "M15"}
SENT = {"status": "sent", "reason": None, "at": T + 2.0}
CARD: dict[str, Any] = {
    "kind": "signal", "state": "valid", "side": "SELL", "time": T, "expires_at": T + 1800, "valid_seconds": 1800, "zone_low": 4200.1,
    "zone_high": 4201.0, "sl": 4208.0, "tp": 4190.0, "sl_distance": 7.5, "tp_distance": 10.0, "grade": "B",
    "grade_reason": "disabled", "score": -4, "h1_score": -2, "run": 1, "email": SENT,
}  # fmt: skip

FORMAT_PARTS = (
    "MINUS", "DASH", "EN_DASH", "NBSP", "SVG_NS", "CIRCLE", "ICONS", "SOURCE_NAMES", "GRADE_LETTERS", "GRADE_REASONS", "GRADE_LEGACY",
    "LATE_AFTER_S", "pad2", "shifted", "fmtClock", "fmtDay", "dayIndex", "fmtStamp", "fmtPrice", "fmtSigned", "fmtScore",
    "sourceName", "sourceFull", "gradeLetter", "isLegacyGrade", "gradeTitle", "feedMismatch", "rowFeedProblem", "journalAbout",
    "signalJournal",
)  # fmt: skip
CARD_PARTS = (
    "closureOf", "marketState", "el", "icon", "setText", "show", "countdownText", "experimental", "candleLine", "ageWords",
    "shownPrice", "emailReasonText", "emailChip", "chipNode", "sideRow", "boxNode", "footNode", "gradeChip", "runChip", "levelBox",
    "signalWhy", "repeatSentence", "repeatToTell", "announcedLines", "buildSignal", "cardKey", "buildCard", "renderCard",
)  # fmt: skip


def row(side: str, time: int, state: str = "open", origin: str = "live", **more: Any) -> dict[str, Any]:
    """A journal row as GET /api/outcomes sends it (the fields the card reads)."""
    return {"id": f"r1-{side}-{time}", "side": side, "signal_time": time, "decided_at": time + 3.0, "origin": origin, "source": "binance",
            "source_symbol": "XAUUSDT", "outcome": {"state": state}, **more}


OWN = row("SELL", T, "pending_entry")


def legs(rows: list[dict[str, Any]] | None, ok: int | None = T + 6, error: bool = False, feed: dict[str, str] | None = None):
    """panels.legs: the rows on hand, the server's time of the answer they came in, and whether the newest request failed."""
    return {"recent": None if rows is None else {"feed": feed or FEED, "rows": rows}, "okServer": ok if rows is not None else None,
            "error": {"kind": "http", "status": 503, "code": None} if error else None}


HOLD = {"kind": "hold"}
FOUND, WAITING, FAILED = (legs([OWN, row("SELL", T - 900)]), legs([row("SELL", T - 900, "pending_entry")], ok=T - 40), legs(None, error=True))

CARD_DOM = FAKE_DOM.replace("      contains(name) {", "      add(...names) { for (const name of names) { this.toggle(name, true); } },\n      contains(name) {")


def card_script() -> str:
    return (
        CARD_DOM + js_parts(*FORMAT_PARTS)
        + "const state = { offset: 8, symbol: 'XAUUSD', timeframe: 'M15', source: { name: 'binance', symbol: 'XAUUSDT' }, tick: null,\n"
          "  lost: false, snap: { rules: { status: 'experimental' }, reasons: null } };\n"
          "const view = { cardKey: null, cardChip: null, cardChipShown: null, cardUpdate: null, cardSaid: null, repeatSaid: null };\n"
          "const panels = { legs: { recent: null, okServer: null, error: null } };\n"
          "const said = []; function announce(text) { said.push(text); }\n"
          "function estimatedNow() { return state.tick ? state.tick.now : null; }\n"
          "function reasonsFor() { return null; } function renderTabDot() {} function renderCardNotes() {}\n"
        + js_parts(*CARD_PARTS)
        # What the reader sees: a hidden part, or a part of a hidden one, is not there.
        + "function seen(node, out) { for (const c of node.children) { if (c instanceof FakeNode && !c.hidden) { out.push(c); seen(c, out); } } return out; }\n"
          "function texts(name) { return seen($('signal-body'), []).filter(function (n) { return n.classList.contains(name); }).map(function (n) { return n.textContent; }); }\n"
          "function draw(card, legs, at, lost) {\n"
          "  if (legs) { panels.legs = legs; }\n"
          "  state.lost = Boolean(lost);\n"
          "  state.tick = { now: at === undefined ? card.time + 8 : at, feed: 'ok', age: 1, price: 4200.5, card: card };\n"
          "  renderCard();\n"
          "  const boxes = seen($('signal-body'), []).filter(function (n) { return n.classList.contains('repeat-box'); });\n"
          "  const holder = $('signal-body').all(function (n) { return n.children.some(function (c) { return c.className === 'validity'; }); })[0] || $('signal-body');\n"
          "  const bar = holder.children.findIndex(function (c) { return c.className === 'validity'; });\n"
          "  return { under: bar >= 0 ? holder.children[bar + 1].className : null, repeat: boxes.map(function (b) { return b.children.filter(function (c) { return !c.hidden; }).map(function (c) { return c.textContent; }); }),\n"
          "    told: texts('card-told'), sub: texts('side-sub')[0], chips: texts('chip') }; }\n"
    )


def run_card(tmp_path, name: str, body: str, **data: Any) -> Any:
    consts = "".join(f"const {key} = {json.dumps(value)};\n" for key, value in data.items())
    return run_node(tmp_path, name, card_script() + consts + body)


def draw_cases(tmp_path, name: str, cases: dict[str, tuple]) -> dict[str, Any]:
    """Each case (card, legs, now, lost) drawn on a page of its own."""
    return run_card(
        tmp_path, name,
        "const out = {};\n"
        "for (const name of Object.keys(cases)) { view.cardKey = null; view.cardSaid = null; const c = cases[name];\n"
        "  out[name] = draw(c[0], c[1], c[2] === null ? undefined : c[2], c[3]); }\n"
        "process.stdout.write(JSON.stringify(out));\n",
        cases={key: [case[0], case[1], *(list(case[2:]) + [None, False])[:2]] for key, case in cases.items()},
    )  # fmt: skip


def repeat_text(k: int, side: str = "SELL", kept: str = "") -> list[str]:
    return [f"Ижил чиглэлийн давталт: өмнөх {k} {side} симуляцаар нээлттэй хэвээр{kept}.",
            "Ижил хэмжээгээр бүгдийг авбал нийт эрсдэл нэг арилжааныхаас ойролцоогоор"
            f" {k + 1} дахин их болно."]


KEPT = " (сүүлийн тооцоогоор)"

# ------------------------------------------------------------------ A. a signal that repeats an open position


def test_the_card_counts_the_open_earlier_signals_of_its_side_in_both_zone_states_in_node(tmp_path):
    eight = [row("SELL", T - 900 * i) for i in range(1, 9)]
    outside = {**CARD, "state": "outside_zone"}
    got = draw_cases(tmp_path, "repeat.js", {
        "none": (CARD, legs([OWN])),
        "one": (CARD, legs([OWN, row("SELL", T - 1)])),
        "eight": (CARD, legs([OWN, *eight])),
        "outside_none": (outside, legs([OWN])),
        "outside_one": (outside, legs([OWN, eight[0]])),
        "outside_eight": (outside, legs([OWN, *eight])),
        "buy": ({**CARD, "side": "BUY"}, legs([row("BUY", T, "pending_entry"), row("BUY", T - 900), row("BUY", T - 1800)])),
    })  # fmt: skip
    for zone in ("", "outside_"):
        assert got[zone + "none"]["repeat"] == []
        assert got[zone + "one"]["repeat"] == [repeat_text(1)] and got[zone + "eight"]["repeat"] == [repeat_text(8)]
    assert got["buy"]["repeat"] == [repeat_text(2, "BUY")]
    # Directly under the validity bar, in the card itself: no hover, no fold.
    assert {case["under"] for case in got.values()} == {"box repeat-box"}


def test_only_an_announced_earlier_open_row_of_the_cards_feed_and_side_counts_in_node(tmp_path):
    other = {"source": "binance", "symbol": "PAXGUSDT", "timeframe": "M15"}
    before = T - 900
    cases = {
        "pending": (CARD, legs([OWN, row("SELL", before, "pending_entry")])),
        "uncertain": (CARD, legs([OWN, row("SELL", before, "uncertain")])),
        "closed": (CARD, legs([OWN, row("SELL", before, "win"), row("SELL", before - 900, "loss"), row("SELL", before - 1800, "no_entry")])),
        "late": (CARD, legs([OWN, row("SELL", before, origin="late")])),
        "replay": (CARD, legs([OWN, row("SELL", before, origin="replay")])),
        "same_candle": (CARD, legs([row("SELL", T)])),  # itself, already open: never counted as an earlier one
        "newer": (CARD, legs([OWN, row("SELL", T + 900)])),
        "row_of_another_feed": (CARD, legs([OWN, row("SELL", before, source_symbol="PAXGUSDT")])),
        "answer_of_another_feed": (CARD, legs([row("SELL", before, source_symbol="PAXGUSDT")], feed=other)),
        "answer_of_another_interval": (CARD, legs([row("SELL", before)], feed={**FEED, "timeframe": "M5"})),
        "broken_rows": (CARD, legs([OWN, None, {}, {**row("SELL", before), "outcome": None}])),
    }  # fmt: skip
    got = draw_cases(tmp_path, "counted.js", cases)
    assert {name: case["repeat"] for name, case in got.items()} == {name: [] for name in cases}


def test_an_open_position_of_the_other_side_gets_its_own_sentence_in_node(tmp_path):
    got = draw_cases(tmp_path, "opposite.js", {
        "opposite": (CARD, legs([OWN, row("BUY", T - 900)])),
        "both": (CARD, legs([OWN, row("BUY", T - 900), row("SELL", T - 1800)])),
        "kept": (CARD, legs([row("BUY", T - 900)], ok=T - 30)),
        "of_a_buy": ({**CARD, "side": "BUY"}, legs([row("BUY", T, "pending_entry"), row("SELL", T - 900), row("SELL", T - 1800)])),
    })  # fmt: skip
    line = "Эсрэг чиглэлийн өмнөх 1 BUY симуляцаар нээлттэй хэвээр."
    assert got["opposite"]["repeat"] == [[line]]  # no words about a repeat: it is none
    assert got["both"]["repeat"] == [[*repeat_text(1), line]]
    assert got["kept"]["repeat"] == [[line[:-1] + KEPT + "."]]
    assert got["of_a_buy"]["repeat"] == [["Эсрэг чиглэлийн өмнөх 2 SELL симуляцаар нээлттэй хэвээр."]]


def test_a_failed_or_missing_answer_never_says_none_open_in_node(tmp_path):
    run2 = {**CARD, "run": 2}
    before = row("SELL", T - 900)
    got = draw_cases(tmp_path, "unknown.js", {
        "loading": (run2, legs(None)),
        "loading_first": (CARD, legs(None)),
        "failed": (run2, legs(None, error=True)),
        "failed_first": (CARD, legs(None, error=True)),
        "failed_old": (run2, legs([before], ok=T - 1, error=True)),
        "failed_old_first": (CARD, legs([before], ok=T - 1, error=True)),
        "other_feed": (run2, legs([before], feed={**FEED, "symbol": "PAXGUSDT"})),
        "kept": (run2, legs([before], ok=T - 1)),
        "kept_none": (run2, legs([row("SELL", T - 900, "loss")], ok=T - 1)),
        "at_the_close": (run2, legs([OWN, before], ok=T)),
        "without_its_own_row": (run2, legs([before], ok=T + 2)),
        "failed_after": (run2, legs([OWN, before], ok=T + 6, error=True)),
        "lost": (run2, legs([OWN, before]), T + 20, True),
        "outside_failed": ({**run2, "state": "outside_zone"}, legs(None, error=True)),
    })  # fmt: skip
    # «симуляцаар» here too: the app never looks at the reader's own positions.
    failed, asking = [["Өмнөх SELL симуляцаар нээлттэй эсэхийг шалгаж чадсангүй."]], [["Өмнөх SELL симуляцаар нээлттэй эсэхийг шалгаж байна."]]
    for name in ("failed", "failed_old", "outside_failed"):
        assert got[name]["repeat"] == failed, name
    for name in ("loading", "other_feed"):  # nothing failed: the answer is on its way
        assert got[name]["repeat"] == asking, name
    for name in ("loading_first", "failed_first", "failed_old_first", "kept_none"):
        assert got[name]["repeat"] == [], name
    # The rows on hand are from before the card's candle, or cannot be followed any more: counted, and said so.
    for name in ("kept", "without_its_own_row", "failed_after", "lost"):
        assert got[name]["repeat"] == [repeat_text(1, kept=KEPT)], name
    assert got["at_the_close"]["repeat"] == [repeat_text(1)]


def test_the_box_follows_an_exit_and_a_fresh_answer_without_a_new_card_in_node(tmp_path):
    first, second = row("SELL", T - 900), row("SELL", T - 1800)
    got = run_card(
        tmp_path, "exit.js",
        "const out = {};\n"
        "out.kept = draw(CARD, before);\n"
        "const card = $('signal-body').children[0];\n"
        "out.fresh = draw(CARD, after); out.oneLeft = draw(CARD, oneLeft); out.gone = draw(CARD, gone);\n"
        "out.sameCard = $('signal-body').children[0] === card;\n"
        "process.stdout.write(JSON.stringify(out));\n",
        CARD=CARD, before=legs([first, second], ok=T - 40), after=legs([OWN, first, second]),
        oneLeft=legs([OWN, {**first, "outcome": {"state": "loss"}}, second], ok=T + 126),
        gone=legs([OWN, {**first, "outcome": {"state": "loss"}}, {**second, "outcome": {"state": "win"}}], ok=T + 246),
    )  # fmt: skip
    assert got["kept"]["repeat"] == [repeat_text(2, kept=KEPT)] and got["fresh"]["repeat"] == [repeat_text(2)]
    assert got["oneLeft"]["repeat"] == [repeat_text(1)] and got["gone"]["repeat"] == []
    assert got["sameCard"]  # only the words change
    # The answer (or its failure) reaches the card at once, not with the next tick (none comes from a lost server).
    assert "takeLegs).then(function () {\n        safe(renderCard);" in js_part("panelTick")


def test_the_run_chip_shows_in_both_zone_states_in_node(tmp_path):
    outside = {**CARD, "state": "outside_zone"}
    got = draw_cases(tmp_path, "run_chip.js", {
        "in": ({**CARD, "run": 3}, legs([OWN])), "outside": ({**outside, "run": 3}, legs([OWN])),
        "in_first": (CARD, legs([OWN])), "outside_first": (outside, legs([OWN])), "buy": ({**CARD, "side": "BUY", "run": 2}, legs([])),
    })  # fmt: skip
    chip = "Дараалсан 3 дахь SELL"
    assert "Дараалсан 2 дахь BUY" in got["buy"]["chips"]
    assert chip in got["in"]["chips"] and chip in got["outside"]["chips"]
    assert not any("Дараалсан" in text for name in ("in_first", "outside_first") for text in got[name]["chips"])


def test_the_live_region_names_the_repeat_once_per_card_in_node(tmp_path):
    outside = {**CARD, "state": "outside_zone"}
    following = {**CARD, "time": T + 1800, "expires_at": T + 3600}
    got = run_card(
        tmp_path, "said.js",
        "const hold = { kind: 'hold' };\n"
        "function buildHold() { return { nodes: [], chip: null, said: 'Дохио алга.', update: null }; }\n"
        "const steps = [];\n"
        "function step(card, legs, at) { said.length = 0; draw(card, legs, at === undefined ? T0 + 8 : at); steps.push(said.slice()); }\n"
        "step(hold, open); step(CARD); step(CARD, null, T0 + 10); step(CARD, fresh, T0 + 12); step(outside); step(CARD);\n"
        "step(following, null, T0 + 1808); step(following, null, T0 + 1810);\n"
        "process.stdout.write(JSON.stringify(steps));\n",
        T0=T, CARD=CARD, outside=outside, following=following, open=legs([row("SELL", T - 900)], ok=T - 30),
        fresh=legs([OWN, row("SELL", T - 900)]),
    )  # fmt: skip
    card = "Одоогийн дохио: SELL дохио. 00:15 хүртэл хүчинтэй."
    assert got[0] == []  # the first card after the page loaded is on screen, not announced
    assert got[1] == [card + " Ижил чиглэлийн давталт: өмнөх 1 SELL симуляцаар нээлттэй хэвээр (сүүлийн тооцоогоор)."]
    assert got[2] == got[3] == []  # not on every tick, not with a fresh answer
    assert got[4] == ["Одоогийн дохио: SELL дохио. Ханш орох бүсээс гарсан."] and got[5] == [card]  # the same card: once
    # The next signal of the same side straight after it is another card, and says its own repeat.
    assert got[6] == ["Одоогийн дохио: SELL дохио. 00:45 хүртэл хүчинтэй. Ижил чиглэлийн давталт: өмнөх 1 SELL симуляцаар нээлттэй"
                      " хэвээр (сүүлийн тооцоогоор)."]
    assert got[7] == []


def test_the_live_region_tells_a_repeat_that_the_rows_show_only_after_the_card_in_node(tmp_path):
    run2 = {**CARD, "run": 2}
    got = run_card(
        tmp_path, "said_later.js",
        "function buildHold() { return { nodes: [], chip: null, said: 'Дохио алга.', update: null }; }\n"
        "const out = {};\n"
        "for (const name of Object.keys(cases)) { view.cardKey = null; view.cardSaid = null; view.repeatSaid = null; out[name] = [];\n"
        "  cases[name].forEach(function (c, i) { said.length = 0; draw(c[0], c[1], T0 + 8 + 2 * i); out[name].push(said.slice()); }); }\n"
        "process.stdout.write(JSON.stringify(out));\n",
        T0=T,
        cases={
            "asked": [[HOLD, legs(None)], [run2, legs(None)], [run2, FOUND], [run2, FOUND], [{**run2, "state": "outside_zone"}, FOUND]],
            "pending_before": [[HOLD, WAITING], [run2, WAITING], [run2, FOUND], [run2, FOUND]],
            "failed": [[HOLD, legs(None)], [run2, legs(None)], [run2, FAILED], [run2, FAILED], [{**run2, "state": "outside_zone"}, FAILED], [run2, FOUND]],
            "failed_at_once": [[HOLD, FAILED], [run2, FAILED], [run2, FAILED], [run2, FOUND], [run2, FOUND]],
            "none_open": [[HOLD, legs(None)], [run2, legs(None)], [run2, legs([OWN])]],
            # The card on screen as the page loaded is read there, with whatever its rows say later.
            "on_screen": [[run2, legs(None)], [run2, FAILED], [run2, FOUND]],
            # An e-mail state that changes draws the card again: nothing new is told, and nothing is lost by it.
            "mail": [[HOLD, legs(None)], [{**run2, "email": {**SENT, "status": "pending"}}, legs(None)], [run2, legs(None)], [run2, FOUND]],
        },
    )  # fmt: skip
    card, zone = "Одоогийн дохио: SELL дохио. 00:15 хүртэл хүчинтэй.", "Одоогийн дохио: SELL дохио. Ханш орох бүсээс гарсан."
    repeat, unknown = repeat_text(1)[0], "Өмнөх SELL симуляцаар нээлттэй эсэхийг шалгаж чадсангүй."
    # Never «шалгаж байна»: the answer follows, and is told once.
    assert got["asked"] == [[], [card], [repeat], [], [zone]]
    assert got["pending_before"] == [[], [card], [repeat], []]
    # That it could not be had is told once too, and does not keep the count from being told when it comes.
    assert got["failed"] == [[], [card], [unknown], [], [zone], [card + " " + repeat]]
    assert got["failed_at_once"] == [[], [card + " " + unknown], [], [repeat], []]
    assert got["none_open"] == [[], [card], []]
    assert got["on_screen"] == [[], [], []]
    assert got["mail"] == [[], [card], [], [repeat]]


# ------------------------------------------------------------------ B. dead-period signals and a signal's age


def test_the_card_says_how_old_its_signal_is_in_node(tmp_path):
    cases = {str(age): (CARD, legs([OWN]), T + age) for age in (0, 59, 60, 61, 119, 120, 869)}
    cases["lost"] = (CARD, legs([OWN]), T + 300, True)
    cases["outside"] = ({**CARD, "state": "outside_zone"}, legs([OWN]), T + 869)
    got = {name: case["sub"] for name, case in draw_cases(tmp_path, "age.js", cases).items()}
    head = "XAUUSD · M15 · 23:45-д хаагдсан лаа"
    assert got["0"] == got["59"] == head + " · саяхан"
    assert got["60"] == got["61"] == got["119"] == head + " · 1 минутын өмнө" and got["120"] == head + " · 2 минутын өмнө"
    assert got["869"] == got["outside"] == head + " · 14 минутын өмнө"
    assert got["lost"] == head  # no tick moves the age any more: the hour alone stays true


def test_the_card_says_when_this_run_did_not_announce_its_signal_in_node(tmp_path):
    silent = {**CARD, "email": None}
    outside = {**silent, "state": "outside_zone"}
    old_server = {key: value for key, value in CARD.items() if key != "email"}
    lost_time = row("SELL", T, "pending_entry", decided_at=None)
    got = {name: case["told"] for name, case in draw_cases(tmp_path, "told.js", {
        "announced": (CARD, legs([OWN])),
        "old_server": (old_server, legs([OWN])),
        "live": (silent, legs([row("SELL", T, "pending_entry", decided_at=T + 45.5)])),
        "live_outside": (outside, legs([OWN])),
        "live_no_time": (silent, legs([lost_time])),
        "replay": (silent, legs([row("SELL", T, "pending_entry", origin="replay", decided_at=T + 420)])),
        "late": (silent, legs([row("SELL", T, "no_entry", origin="late", decided_at=T + 1900)])),
        "no_row": (silent, legs([row("SELL", T - 900, "loss"), row("BUY", T, "pending_entry")])),
        "never_loaded": (silent, legs(None)),
        "failed": (outside, legs(None, error=True)),
        "other_feed": (silent, legs([row("SELL", T, source_symbol="PAXGUSDT")])),
    }).items()}  # fmt: skip
    assert got["announced"] == got["old_server"] == []
    assert got["live"] == got["live_outside"] == ["Энэ дохиог 23:45-д зарласан. Сервер дараа нь дахин ассан."]
    assert got["live_no_time"] == ["Энэ дохиог зарласан. Сервер дараа нь дахин ассан."]
    # A replayed row does not prove that nobody was told (test_signal_words_web): only that no announcement is on record.
    assert got["replay"] == ["Энэ дохиог зарласан тухай бүртгэл алга: түүхээс дахин тооцсон."]
    assert got["late"] == ["Энэ дохиог зарлаагүй: шийдэх үед хугацаа нь дууссан байсан."]
    unknown = ["Сервер дахин ассаны дараа түүхээс тооцсон дохио. Өмнө зарласан эсэх нь тодорхойгүй."]
    for name in ("no_row", "never_loaded", "failed", "other_feed"):
        assert got[name] == unknown, name


def test_the_card_says_when_its_signal_was_announced_late_in_node(tmp_path):
    def own(delay: float, **more: Any) -> dict[str, Any]:
        return row("SELL", T, "pending_entry", decided_at=T + delay, **more)

    got = {name: case["told"] for name, case in draw_cases(tmp_path, "late.js", {
        "59": (CARD, legs([own(59)])), "60": (CARD, legs([own(60.0)])), "61": (CARD, legs([own(61)])),
        "minutes": (CARD, legs([own(299.9)])),
        "outside": ({**CARD, "state": "outside_zone"}, legs([own(300)])),
        "restarted": ({**CARD, "email": None}, legs([own(300)])),
        "replayed": ({**CARD, "email": None}, legs([own(300, origin="replay")])),
    }).items()}  # fmt: skip
    late = "Хоцорч зарласан: лаа хаагдсанаас {} минутын дараа."
    assert got["59"] == got["60"] == [] and got["61"] == [late.format(1)]
    assert got["minutes"] == [late.format(4)] and got["outside"] == [late.format(5)]
    assert got["restarted"] == ["Энэ дохиог 23:50-д зарласан. Сервер дараа нь дахин ассан.", late.format(5)]
    assert len(got["replayed"]) == 1 and "Хоцорч" not in got["replayed"][0]  # never announced, so never announced late


NOTICE = [
    "Орох бүс: 4200.10 – 4201.00", "SL +7.50 · TP −10.00 (орсон үнээс)", "00:15 хүртэл хүчинтэй",
    "Зэрэглэл B: AI нэгтгэл унтраалттай байсан", "ТӨЛӨВ",
]  # fmt: skip


def tab_script() -> str:
    """One browser tab of the page: its own baseline, over a store the tabs share. What it did is listed in its `did`."""
    return FAKE_DOM + "const STORE = { signal: 'signal' };\n" + js_parts(*FORMAT_PARTS) + (
        "const state = { offset: 8, symbol: 'XAUUSD', timeframe: 'M15', source: { name: 'binance', symbol: 'XAUUSDT' }, tick: null, lost: false };\n"
        "const panels = { legs: { recent: null, okServer: null, error: null } };\n"
        "function estimatedNow() { return state.tick ? state.tick.now : null; }\n"
        "function statusLine() { return 'ТӨЛӨВ'; }\n"
        "function tab(saved) {\n"
        "const notif = { baseline: false, lastSignal: 0, lastAlert: 0 }, snapshotJob = { fails: 0 }, did = [];\n"
        "function readStore(k) { return saved[k]; } function writeStore(k, v) { saved[k] = String(v); }\n"
        "function pushNotice(title, body, tag) { did.push(['popup', title, body.split('\\n'), tag]); return true; }\n"
        "function beep(kind) { did.push(['sound', kind]); }\n"
        "function flagSignal(text) { did.push(['title', text]); }\n"
        "function flagAlert() {}\n"
    ) + js_parts("leftWords", "noteSignal", "checkTickSignal", "checkNotifications", "noticeRepeat", "signalNotice") + (
        "return { did: did, saved: saved, notif: notif,\n"
        "  log: function (rows, now, card) { const snap = { now: now, log: rows, alerts: [] };\n"
        "    state.tick = { now: now, card: card || { kind: 'hold' } }; checkNotifications(snap); },\n"
        "  tick: function (card, now) { snapshotJob.fails = 1; state.tick = { now: now, card: card }; checkTickSignal(); } };\n"
        "}\n"
    )


def run_tabs(tmp_path, name: str, body: str, **data: Any) -> Any:
    consts = "".join(f"const {key} = {json.dumps(value)};\n" for key, value in data.items())
    return run_node(tmp_path, name, tab_script() + consts + body)


def notices(tmp_path, name: str, cases: dict[str, dict[str, Any]]) -> dict[str, list[str]]:
    """The lines of the notice of each case: {row, now, legs, card}."""
    got = run_tabs(
        tmp_path, name,
        "const out = {};\n"
        "for (const name of Object.keys(cases)) { const c = cases[name]; panels.legs = c.legs || empty; const t = tab({});\n"
        "  t.log([], c.now - 5); t.log([c.row], c.now, c.card);\n"
        "  const popups = t.did.filter(function (d) { return d[0] === 'popup'; });\n"
        "  out[name] = popups.length === 1 ? { title: popups[0][1], lines: popups[0][2] } : popups.length; }\n"
        "process.stdout.write(JSON.stringify(out));\n",
        cases=cases, empty=legs([]),
    )  # fmt: skip
    for name, case in got.items():
        assert case["title"] == f"XAUUSD {cases[name]['row']['side']} · B зэрэглэл"  # never changes
    return {key: case["lines"] for key, case in got.items()}


def test_the_notice_names_a_repeat_in_one_line_in_node(tmp_path):
    earlier = [row("SELL", T - 900 * i) for i in range(1, 9)]
    got = notices(tmp_path, "notice_repeat.js", {
        "none": {"row": CARD, "now": T + 5, "legs": legs([OWN, row("SELL", T - 900, "win")])},
        "one": {"row": CARD, "now": T + 5, "legs": legs([OWN, earlier[0]], ok=T + 4)},
        "eight": {"row": CARD, "now": T + 5, "legs": legs([OWN, *earlier], ok=T + 4)},
        "opposite": {"row": CARD, "now": T + 5, "legs": legs([OWN, row("BUY", T - 900)], ok=T + 4)},
        "kept": {"row": CARD, "now": T + 5, "legs": legs(earlier[:3], ok=T - 60)},
        "hidden_for_hours": {"row": CARD, "now": T + 5, "legs": legs([row("SELL", T - 7 * 3600)], ok=T - 6 * 3600)},
        "failed_old": {"row": CARD, "now": T + 5, "legs": legs(earlier[:3], ok=T - 60, error=True)},
        "never_loaded": {"row": CARD, "now": T + 5, "legs": legs(None)},
        "run_none_open": {"row": {**CARD, "run": 4}, "now": T + 5, "legs": legs([OWN, row("SELL", T - 900, "win")], ok=T + 4)},
        "buy": {"row": {**CARD, "side": "BUY"}, "now": T + 5, "legs": legs([row("BUY", T, "pending_entry"), row("BUY", T - 900)], ok=T + 4)},
    })  # fmt: skip
    for name in ("none", "opposite", "failed_old", "never_loaded", "run_none_open"):
        assert got[name] == NOTICE, name  # the notice as it was
    assert got["buy"][0] == "Давталт: өмнөх 1 BUY нээлттэй (симуляц)"
    assert got["one"] == ["Давталт: өмнөх 1 SELL нээлттэй (симуляц)", *NOTICE]
    assert got["eight"] == ["Давталт: өмнөх 8 SELL нээлттэй (симуляц)", *NOTICE]
    # Rows from before the signal's candle (always so while nobody looks at the page): from when they are.
    assert got["kept"] == ["Давталт: өмнөх 3 SELL нээлттэй (симуляц, 23:44-д тооцсон)", *NOTICE]
    assert got["hidden_for_hours"][0] == "Давталт: өмнөх 1 SELL нээлттэй (симуляц, 17:45-д тооцсон)"


def test_a_notice_of_a_run_never_leaves_the_repeat_out_because_the_rows_are_old_in_node(tmp_path):
    # A page in the background asks for no rows, and there a notice matters most. The server's own count of the run is
    # in the signal itself. 2026-12-23: seven SELLs in a row, the tab hidden before the first; none said a word of it.
    hours = legs([row("SELL", T - 6 * 3600, "win")], ok=T - 3 * 3600)
    fourth = {**CARD, "run": 4}
    got = notices(tmp_path, "notice_run.js", {
        "hours_old": {"row": fourth, "now": T + 5, "legs": hours},
        "first_of_a_run": {"row": CARD, "now": T + 5, "legs": hours},
        "no_run_key": {"row": {key: value for key, value in CARD.items() if key != "run"}, "now": T + 5, "legs": hours},
        "waiting_a_minute_ago": {"row": {**CARD, "run": 2}, "now": T + 5, "legs": WAITING},
        "own_row_missing": {"row": fourth, "now": T + 5, "legs": legs([], ok=T + 2)},
        "failed_old": {"row": fourth, "now": T + 5, "legs": legs([row("SELL", T - 900)], ok=T - 60, error=True)},
        "never_loaded": {"row": fourth, "now": T + 5, "legs": legs(None)},
        "buy": {"row": {**fourth, "side": "BUY"}, "now": T + 5, "legs": legs(None)},
        "late_and_out": {"row": fourth, "now": T + 600, "legs": hours, "card": {**fourth, "state": "outside_zone"}},
    })  # fmt: skip
    line = "Дараалсан {} дахь {}. Өмнөх {} симуляцаар нээлттэй эсэх нь тодорхойгүй."
    for name in ("hours_old", "own_row_missing", "failed_old", "never_loaded"):
        assert got[name] == [line.format(4, "SELL", "SELL"), *NOTICE], name
    assert got["waiting_a_minute_ago"] == [line.format(2, "SELL", "SELL"), *NOTICE]
    assert got["buy"][0] == line.format(4, "BUY", "BUY")
    assert got["first_of_a_run"] == got["no_run_key"] == NOTICE
    assert got["late_and_out"][2:4] == [line.format(4, "SELL", "SELL"), NOTICE[0]]


def test_a_late_notice_says_so_first_with_the_minutes_left_in_node(tmp_path):
    outside = {**CARD, "state": "outside_zone"}
    got = notices(tmp_path, "notice_late.js", {
        **{str(age): {"row": CARD, "now": T + age} for age in (59, 60, 61, 119.9, 120, 600.5, 1680, 1681, 1740, 1740.5, 1799)},
        "outside": {"row": CARD, "now": T + 5, "card": outside},
        "outside_late": {"row": CARD, "now": T + 600, "card": outside, "legs": legs([OWN, row("SELL", T - 900)])},
        "card_inside": {"row": CARD, "now": T + 5, "card": CARD},
        "card_of_another": {"row": CARD, "now": T + 5, "card": {**outside, "time": T - 1800}},
        "card_of_the_other_side": {"row": CARD, "now": T + 5, "card": {**outside, "side": "BUY"}},
    })  # fmt: skip
    late = "Хоцорсон дохио: лаа {} минутын өмнө хаагдсан, {}."
    zone = "Ханш орох бүсээс гарсан. Хөөж орохгүй."
    assert got["59"] == got["60"] == got["card_inside"] == NOTICE  # on time: nothing new
    assert got["card_of_another"] == got["card_of_the_other_side"] == NOTICE  # not the card of this signal
    for age, passed, left in (("61", 1, "28 минут үлдсэн"), ("119.9", 1, "28 минут үлдсэн"), ("120", 2, "28 минут үлдсэн"),
                              ("600.5", 10, "19 минут үлдсэн"), ("1680", 28, "2 минут үлдсэн"), ("1681", 28, "1 минут үлдсэн"),
                              ("1740", 29, "1 минут үлдсэн"), ("1740.5", 29, "1 минут хүрэхгүй хугацаа үлдсэн"),
                              ("1799", 29, "1 минут хүрэхгүй хугацаа үлдсэн")):
        assert got[age] == [late.format(passed, left), *NOTICE], age
    assert got["outside"] == [zone, *NOTICE]
    assert got["outside_late"] == [late.format(10, "20 минут үлдсэн"), zone, "Давталт: өмнөх 1 SELL нээлттэй (симуляц)", *NOTICE]


def test_a_signal_this_run_did_not_announce_makes_no_notice_sound_or_title_in_node(tmp_path):
    states = [{"status": s, "reason": None, "at": None} for s in ("pending", "sent", "failed", "not_configured")]
    old_server = {key: value for key, value in CARD.items() if key != "email"}
    cases = {"null": {**CARD, "email": None}, "old_server": old_server, **{s["status"]: {**CARD, "email": s} for s in states}}
    got = run_tabs(
        tmp_path, "silent.js",
        "const out = {};\n"
        "function kinds(t) { return t.did.map(function (d) { return d[0]; }); }\n"
        "for (const name of Object.keys(cases)) { const row = cases[name]; const before = row.time - 900;\n"
        "  const byLog = tab({}); byLog.log([], before); byLog.log([row], row.time + 5);\n"
        "  const byCard = tab({}); byCard.log([], before); byCard.tick(row, row.time + 5);\n"
        "  out[name] = [kinds(byLog), byLog.notif.lastSignal, byLog.saved.signal, kinds(byCard), byCard.notif.lastSignal, byCard.saved.signal]; }\n"
        "process.stdout.write(JSON.stringify(out));\n",
        cases=cases,
    )  # fmt: skip
    loud = ["popup", "sound", "title"]
    assert got.pop("null") == [[], T, str(T), [], T, str(T)]  # seen (the baseline moves, here and for the other tabs), and silent
    assert got == {name: [loud, T, str(T), loud, T, str(T)] for name in ("old_server", "pending", "sent", "failed", "not_configured")}


def test_each_announced_signal_makes_one_popup_over_all_tabs_and_paths_in_node(tmp_path):
    replayed, following = {**CARD, "email": None}, {**CARD, "time": T + 1800, "expires_at": T + 3600}
    got = run_tabs(
        tmp_path, "tabs.js",
        "const saved = {}; const a = tab(saved), b = tab(saved);\n"
        "function popups() { return a.did.concat(b.did).filter(function (d) { return d[0] === 'popup'; }).map(function (d) { return d[3]; }); }\n"
        "const T0 = CARD.time;\n"
        "for (const t of [a, b]) { t.log([], T0 - 900); }\n"
        "for (const t of [a, b]) { t.log([CARD], T0 + 5); t.tick(CARD, T0 + 7); t.log([CARD], T0 + 9); }\n"
        "const first = popups();\n"
        # The server starts again: the same signal comes back without its e-mail state, then a new one is announced.
        "for (const t of [a, b]) { t.log([replayed], T0 + 300); t.tick(replayed, T0 + 302); }\n"
        "const restarted = popups();\n"
        "for (const t of [b, a]) { t.tick(following, T0 + 1805); t.log([following, replayed], T0 + 1807); }\n"
        "process.stdout.write(JSON.stringify([first, restarted, popups()]));\n",
        CARD=CARD, replayed=replayed, following=following,
    )  # fmt: skip
    one, two = f"tradepilot-signal-{T}", f"tradepilot-signal-{T + 1800}"
    assert got == [[one], [one], [one, two]]


# ------------------------------------------------------------------ C. the honest figure first


def one_script() -> str:
    return record_script() + (
        "function one(data, o) { draw(data, o); const host = $('out-one-body');\n"
        "  return { lines: host.children.map(function (n) { return n.textContent; }), stale: $('out-one').classList.contains('is-stale'),\n"
        "    big: host.all(function (n) { return n.className === 'out-one-value'; }).map(function (n) { return n.textContent; }),\n"
        "    buttons: host.all(function (n) { return n.tagName === 'BUTTON'; }).map(function (n) { return n.textContent; }) }; }\n"
    )


ONLY_LIVE = "Зөвхөн зарласан дохио. Өмнө авсан дохио хаагдах (эсвэл оролтгүй дуусах) хүртэл шинэ дохио авахгүй гэж тооцсон."
OTHERS_BELOW = " Бусад гарлынхыг доорх «Нэмэлт хэмжүүр»-ээс тус тусад нь харна."


def test_the_headline_shows_the_announced_signals_taken_one_at_a_time_in_node(tmp_path):
    def with_one(**change: Any) -> dict[str, Any]:
        body = copy.deepcopy(BODY)
        body["by_origin"]["live"]["one_at_a_time"].update(change)
        return body

    above = with_one(mean_net_r=interval(0.3, 36, 14, 0.05, 0.6))
    below = with_one(mean_net_r=interval(-0.3, 36, 14, -0.6, -0.05))
    free = with_one(taken=38, not_judged=0, held_by=None, stats=outcome_stats(38, 36, 16, 16 / 36, 0.0148, no_entry=2))
    waiting = with_one(taken=2, skipped=100, not_judged=0, held_by={"id": "r1-SELL-1", "state": "pending_entry", "signal_time": 1},
                       stats=outcome_stats(2, 0, 0, None, None, pending_entry=1, no_entry=1), mean_net_r=interval(None, 0, 0, reason="no_closed"))
    empty = copy.deepcopy(BODY)
    empty["by_origin"]["live"] = {**EMPTY, "by_side": {"BUY": EMPTY, "SELL": EMPTY},
                                  "one_at_a_time": {"taken": 0, "skipped": 0, "not_judged": 0, "held_by": None, "stats": EMPTY["stats"],
                                                    "mean_net_r": EMPTY["mean_net_r"]}}
    bodies = {"all": BODY, "buy": buy_only(BODY), "above": above, "below": below, "free": free, "waiting": waiting, "empty": empty}
    script = one_script() + (
        f"const bodies = {json.dumps(bodies)};\nconst out = {{}};\n"
        "for (const name of Object.keys(bodies)) { const side = name === 'buy' ? 'BUY' : 'all'; recordAnswer(bodies[name], 'all', side);\n"
        "  out[name] = one(bodies[name], { side: side, origin: 'announced' }); }\n"
        "out.everyOrigin = one(bodies.all, { origin: 'all' });\n"
        # «Дохионы гарал» alone changes (the same answer, the page's own redraw key kept): drawn again for it.
        "panels.origin = 'announced'; renderOutRecord(); out.announcedAgain = $('out-one-body').children.map(function (n) { return n.textContent; });\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "one.js", script)
    lead, rate = "Дундаж цэвэр R +0.01 (n = 36 хаагдсан)", "Win rate 44.4% (n = 36 хаагдсан)"
    unsure = "95% интервал −0.36 … +0.44 R (14 өдөр): 0-ийг агуулж байна, ашигтай эсэх нь тодорхойгүй"
    taken = ("Авсан 37 · алгассан 64 · шүүгээгүй 1 · сүүлд авсан дохио нээлттэй: түүнээс хойших дохиог хараахан шүүгээгүй")
    a = got["all"]
    assert a["lines"] == [lead, unsure, rate, taken, ONLY_LIVE]
    assert a["big"] == ["+0.01"] and a["buttons"] == [] and not a["stale"]
    # «Бүх гарал»: still the announced signals only, and it says so and where the others are.
    assert got["everyOrigin"]["lines"] == [lead, unsure, rate, taken, ONLY_LIVE + OTHERS_BELOW]
    assert got["announcedAgain"] == a["lines"]
    b = got["buy"]["lines"]  # the side chosen; too few days for an interval: the reason in its place
    assert b[:4] == ["Дундаж цэвэр R −0.04 (n = 38 хаагдсан)", "95% интервал тооцоогүй: 8 өдөр, 10 хэрэгтэй", "Win rate 42.1% (n = 38 хаагдсан)",
                     "Авсан 38 · алгассан 0"]
    assert got["above"]["lines"][1] == ("95% интервал +0.05 … +0.60 R (14 өдөр): бүхэлдээ 0-ээс дээш, гэхдээ урьдчилан бүртгэсэн шалгалт биш тул"
                                        " ашигтай нь нотлогдоогүй")
    assert got["below"]["lines"][1] == "95% интервал −0.60 … −0.05 R (14 өдөр): бүхэлдээ 0-ээс доош"
    assert got["free"]["lines"][3] == "Авсан 38 · алгассан 64"  # nothing holds the slot
    w = got["waiting"]
    assert w["lines"] == ["Хаагдсан арилжаа алга", "Авсан 2 · алгассан 100 · сүүлд авсан дохио орохыг хүлээж буй", ONLY_LIVE] and w["big"] == []
    assert got["empty"]["lines"] == ["Хаагдсан арилжаа алга", "Авсан 0 · алгассан 0", ONLY_LIVE]


def test_the_headline_never_shows_a_failure_or_another_filters_answer_as_a_number_in_node(tmp_path):
    failure = {"kind": "http", "status": 503, "code": "journal_unavailable"}
    script = one_script() + (
        f"const body = {json.dumps(BODY)};\nconst failure = {json.dumps(failure)};\n"
        "process.stdout.write(JSON.stringify({ loading: one(null), failed: one(null, { error: failure }), stale: one(body, { error: failure }),\n"
        "  otherPeriod: one(body, { period: '7d' }), otherSide: one(body, { side: 'SELL', error: failure }), fresh: one(body), retried: retried }));\n"
    )
    got = run_node(tmp_path, "one_states.js", script)
    assert got["loading"]["lines"] == got["otherPeriod"]["lines"] == ["Ачаалж байна"]
    for name in ("failed", "otherSide"):
        only, = got[name]["lines"]
        assert only.startswith("«Нэг удаад нэг позиц»-ын дүнг авч чадсангүй. Дохионы журналын файлыг") and got[name]["buttons"] == ["Дахин оролдох"]
        assert got[name]["big"] == [] and not got[name]["stale"]
    s = got["stale"]
    assert s["lines"][0].startswith("Хуучирсан · сүүлд амжилттай 23:40. Энэ дүнг шинэчилж чадсангүй; доорх нь өмнөх хариу.")
    assert s["stale"] and s["buttons"] == ["Дахин оролдох"] and s["big"] == ["+0.01"]
    assert not got["fresh"]["stale"] and got["fresh"]["buttons"] == []


def test_the_one_at_a_time_line_moved_up_for_the_announced_signals_only_in_node(tmp_path):
    script = record_script() + (
        f"const body = {json.dumps(BODY)};\n"
        "process.stdout.write(JSON.stringify([draw(body), draw(body, { origin: 'announced' })].map(function (v) { return v.lines; })));\n"
    )
    every, announced = run_node(tmp_path, "moved.js", script)
    told = [[line for line in card if line.startswith("Нэг удаад нэг позиц:")] for card in every]
    assert [len(lines) for lines in told] == [0, 1, 1]  # announced, replayed, late
    assert len(announced) == 1 and not any("Нэг удаад нэг позиц" in line for line in announced[0])


def test_the_headline_stands_first_with_its_title_and_the_old_cards_get_theirs_in_node(tmp_path):
    box = TREE.by_id("out-one")
    assert box["tag"] == "section" and box["attrs"]["aria-labelledby"] == "out-one-title" and "hidden" not in box["attrs"]
    title = TREE.by_id("out-one-title")
    assert title["tag"] == "h3" and title["text"].strip() == "Нэг удаад нэг позиц авбал" and box in title["parents"]
    assert '<span class="tag tag-warn">Симуляц</span>' in PAGE[PAGE.index('id="out-one"'):PAGE.index('id="out-one-body"')]
    assert '<div id="out-one-body" class="out-one-body"><div class="empty">Ачаалж байна</div></div>' in PAGE
    # Above the status line of the other request, whose «доорх тоо» are the cards'.
    order = [PAGE.index(f'id="{name}"') for name in ("out-origin", "out-one", "out-status", "out-stats", "out-record", "out-help")]
    assert order == sorted(order)
    live = outcome_stats(17, 15, 8, 0.5333, 0.224)
    zero = outcome_stats(0, 0, 0, None, None, no_entry_share=None)
    page = {"origin": "announced", "origins": ["live"], "side": "all", "period": {"name": "all", "start": None, "end": None},
            "stats": live, "stats_by_origin": {"live": live, "late": zero, "replay": zero}}
    script = history_script() + (
        f"const data = {json.dumps(page)};\n"
        "function shape(origin) { return outStatsNodes(Object.assign({}, data, { origin: origin }), NOW_S).map(function (n) {\n"
        "  return n.tagName === 'H3' ? n.className + ': ' + n.textContent : n.className; }); }\n"
        "process.stdout.write(JSON.stringify([shape('announced'), shape('all')]));\n"
    )
    for shape in run_node(tmp_path, "old_heading.js", script):
        assert shape[:3] == ["out-total", "label: Бүх дохиог авбал (давхацсан позиц орсон)", "origin-cards"]
        assert sum(name.startswith("label:") for name in shape) == 1


def filters(tmp_path, name: str, body: str) -> Any:
    """The filters of «Дохионы түүх» over a store of their own; `open()` reads them as a page that has just been loaded."""
    keys = re.findall(r"^    (out(?:Period|PeriodOld|Side|Origin)): ('[\w.]+'),", APP, re.M)
    assert [key for key, _ in keys] == ["outPeriod", "outPeriodOld", "outSide", "outOrigin"]
    script = (
        "const STORE = { " + ", ".join(f"{key}: {value}" for key, value in keys) + " };\n"
        "let saved = {}; function readStore(k) { return k in saved ? saved[k] : null; } function writeStore(k, v) { saved[k] = String(v); }\n"
        "function safe() {} function renderOutFilters() {} function renderOutcomes() {} function renderOutRecord() {} function panelTick() {}\n"
        "let panels = null;\n"
    ) + js_parts("PERIODS", "SIDES", "ORIGINS", "storedChoice", "storedPeriod", "chooseOutFilter") + (
        "function open() { panels = { period: storedPeriod(), side: storedChoice(STORE.outSide, SIDES, 'all'),\n"
        "  origin: storedChoice(STORE.outOrigin, ORIGINS, 'announced'), out: {}, outMore: { seq: 0 }, outRecord: {} };\n"
        "  return [panels.period, panels.side, panels.origin]; }\n"
    )
    return run_node(tmp_path, name, script + body)


def test_a_period_nobody_pressed_is_not_kept_as_the_readers_choice(tmp_path):
    """The page before 2026-12-23 stored all three filters at any press, its own default «7 хоног» with them."""
    got = filters(tmp_path, "period_kept.js", (
        "function old(period, side, origin) { saved = {}; saved[STORE.outPeriodOld] = period; saved[STORE.outSide] = side; saved[STORE.outOrigin] = origin; }\n"
        "const out = {};\n"
        "old('7d', 'all', 'announced'); out.oldDefault = open();\n"
        "old('7d', 'SELL', 'all'); out.oldSide = open();\n"
        "chooseOutFilter(panels.period, 'BUY', panels.origin); out.stillAll = open();\n"
        "chooseOutFilter('7d', panels.side, panels.origin); out.pressed = open();\n"
        "for (const p of ['today', '30d', 'all']) { old(p, 'all', 'announced'); out['old_' + p] = open();\n"
        "  chooseOutFilter(panels.period, 'SELL', panels.origin); out['old_side_' + p] = open(); }\n"
        "old('30d', 'all', 'announced'); open(); chooseOutFilter('all', 'all', 'all'); out.lifted = open();\n"
        "saved = {}; open(); chooseOutFilter(panels.period, panels.side, 'all'); out.stored = Object.keys(saved).map(function (k) { return [k, saved[k]]; });\n"
        "process.stdout.write(JSON.stringify(out));\n"
    ))
    assert got["oldDefault"] == ["all", "all", "announced"] and got["oldSide"] == ["all", "SELL", "all"]
    assert got["stillAll"] == ["all", "BUY", "all"]  # a press of a side stores the side alone
    assert got["pressed"] == ["7d", "BUY", "all"]  # pressed on this page: it stays
    for period in ("today", "30d", "all"):  # no default of the page before: the reader had pressed it
        assert got["old_" + period] == [period, "all", "announced"] and got["old_side_" + period] == [period, "SELL", "announced"]
    assert got["lifted"] == ["all", "all", "all"]  # «Шүүлтүүр цэвэрлэх» beats the older choice
    assert got["stored"] == [["tradepilot.outcomes.origin", "all"]]


def test_the_history_opens_on_all_time_unless_the_reader_chose_a_period(tmp_path):
    assert re.search(r"^    period: storedPeriod\(\),\r?$", APP, re.M)
    got = filters(tmp_path, "period.js", (
        "const out = [];\n"
        "for (const kept of [null, 'today', '7d', '30d', 'all', 'year']) { saved = {}; if (kept) { saved[STORE.outPeriod] = kept; } out.push(storedPeriod()); }\n"
        "process.stdout.write(JSON.stringify(out));\n"
    ))
    assert got == ["all", "today", "7d", "30d", "all", "all"]
    # The page's first drawing, before any script ran, has the same button pressed.
    pressed = {n["attrs"]["data-period"]: n["attrs"]["aria-pressed"] for n in TREE.nodes if "data-period" in n["attrs"]}
    assert pressed == {"today": "false", "7d": "false", "30d": "false", "all": "true"}


def test_the_help_names_the_new_places():
    items = [n["text"] for n in TREE.nodes if n["tag"] == "li" and TREE.by_id("out-help") in n["parents"]]
    heads = [text.split(":")[0].strip() for text in items]
    # The headline's term right after the units it needs, then the cards under it; each term once.
    first = ["Симуляц", "R", "Цэвэр R", "Нэг удаад нэг позиц", "Бүх дохиог авбал", "Win rate", "Хаагдсан"]
    assert heads[:len(first)] == first and len(set(heads)) == len(heads)
    one, every = items[3], items[4]
    assert "Эхний тоо зарласан дохионых" in one and "«Нэмэлт хэмжүүр»" in one
    assert "давхцаж нээлттэй байсан позиц бүгд орно" in every
    assert "дохиог тус тусад нь тоолдог" in every
    # «Хоцорсон дохио» in the notice and the mail is announced; the history's «Хоцорсон» is not: the help says which is which.
    origin = items[heads.index("Дохионы гарал")]
    assert "«Зарласан» = сервер хүчинтэй хугацаанд нь танд зарласан (хуудас, мэдэгдэл, и-мэйл), хоцорч зарласныг оруулаад;" in origin
    assert "«Хоцорсон» = шийдэх үед хугацаа нь аль хэдийн дууссан тул зарлаагүй;" in origin
    assert "тэр даруй" not in PAGE + APP  # an announced signal can come 14 minutes after its close
    interval_text = items[heads.index("95% интервал")]
    assert "«Нэг удаад нэг позиц авбал»" in interval_text and "«Нэмэлт хэмжүүр»" in interval_text


# ------------------------------------------------------------------ the look and the rules of the page


def test_the_new_words_are_text_say_dohio_and_the_box_is_amber_not_the_red_of_a_loss():
    code = js_parts("journalAbout", "signalJournal", "ageWords", "leftWords", "runChip", "repeatSentence", "repeatToTell", "announcedLines", "buildSignal",
                    "noticeRepeat", "signalNotice", "noteSignal", "recordHeldText", "outOneNodes", "renderOutOne")
    assert "innerHTML" not in code and "сигнал" not in (code + PAGE).casefold()
    block = CSS[CSS.index("\n.repeat-box {"):CSS.index("}", CSS.index("\n.repeat-box {"))]
    assert "border-color: var(--warn-line);" in block and "background: var(--warn-fill);" in block and "down" not in block
    assert ".repeat-box .box-text {\n  color: var(--text);" in CSS.replace("\r\n", "\n")
    css = root_values()

    def over(ground: Any, *layers: str) -> Any:
        for layer in layers:
            ground = laid(*rgba_of(css[layer]), ground)
        return ground

    # The box on a card with the brightest coin right behind it (as in test_the_gold_glass_keeps_its_words_readable), and
    # the headline's box and words on the plain window.
    coin = laid(hex_of("#f2c46b"), max(coin_opacities().values()), hex_of(css["--bg"]))
    card = ("--glass", "--glass-sheen", "--tile", "--tile-tint")
    for ground in (hex_of(css["--bg"]), coin):
        assert contrast(css["--white"], as_hex(over(ground, *card, "--warn-fill"))) >= 4.5
    for words in ("--white", "--muted"):
        assert contrast(css[words], as_hex(over(hex_of(css["--bg"]), *card, "--inset"))) >= 4.5, words
    # The headline's «Хуучирсан» line lies on the box's own fill: its amber words would not do over the coin, the text colour does.
    stale = as_hex(over(coin, *card, "--inset", "--warn-fill"))
    assert contrast(css["--warn"], stale) < 4.5 <= contrast(css["--white"], stale)
    plain_css = CSS.replace("\r\n", "\n")
    assert plain_css.index("\n.panel-error .stale-word {") < plain_css.index("\n.out-one .stale-word {\n  color: var(--text);\n}")
    assert "tone-up" not in js_part("outOneNodes") and "tone-down" not in js_part("outOneNodes")  # one figure, no verdict by colour
    assert ".out-one.is-stale .out-one-lead," in CSS
