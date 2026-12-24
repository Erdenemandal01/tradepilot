"""«Хэлбэлзлийн хүрээ · Одоогийн хэлбэлзэл» on «Шууд самбар» (GET /api/vol-cone-now; model version 3).

What the rule (docs/prereg/2026-12-24-volcone-v3-now.md) asks of the page: nothing before the freeze and the walk; a band
only with a record that passed, beside its measured shares and their counts; the bad figures of 2026 and of the feed's test
in one sentence above it; after a failed walk, or once its log has taken it off, no band but one line under version 2's
card; version 2's card as it was. These tests read the page's files as text and run the real app.js functions in node over
a stand-in DOM (the helpers of test_page_text and test_page_volcone_daily). Every price and count here is invented.
"""

from __future__ import annotations

import inspect
import json
import re
from datetime import datetime, timezone
from fractions import Fraction

import pytest

from backend.app import volcone_now_prereg as pr
from backend.app.core import volcone_daily as vd
from backend.app.core import volcone_now as vn
from backend.app.volcone_daily_file import iso
from backend.tests import test_page_volcone_daily as daily
from backend.tests.test_page_text import APP, CSS, PAGE, TREE, js_part, js_parts, run_node
from backend.tests.test_page_volcone_daily import (
    ANCHOR,
    AS_OF,
    DAY,
    NO_FILE,
    PRICES,
    SHA,
    empty_log,
    evaluated,
    evaluation,
    forward,
    put,
    transfer,
    years,
)
from backend.tests.test_volcone_now_service import FEED, ORIGIN, World, fill_log, template, truth  # noqa: F401 - fixtures
from backend.tests.test_volcone_now_service import record as service_record

NOWCONE_PARTS = (
    "NOWCONE_EVERY_MS", "NOWCONE_STATUSES", "NOWCONE_NEED", "NOWCONE_RATIO", "NOWCONE_LIMITS", "NOWCONE_STOP", "NOWCONE_RIVALS",
    "NOWCONE_SIZES", "NOWCONE_WORDS", "nowCone", "nowConeLive", "nowConeIsT0", "nowConeSizeOk", "nowConeVerdictOk", "nowConeOffOk",
    "nowConeHeadOk", "nowConeBandOk", "nowConePartOk", "nowConeWalkOk", "nowConeRecordOk", "nowConeSide", "nowConeWarningsOk",
    "readNowCone", "nowConePlace", "nowConeNext", "nowConeWhy", "nowConeSizeWords", "nowConeOffWords", "nowConeLine", "nowConeYear", "nowConeNotes",
    "nowConeOlder", "renderNowConePlot", "nowConeCell", "nowConeRecordRows", "nowConeRecordLines", "nowConeFill",
    "renderNowConeBand", "renderNowCone", "pollNowCone",
)  # fmt: skip
T0 = AS_OF  # the band of these answers starts at the 04:00 UTC its width was worked out at
END = AS_OF + DAY  # Tuesday 2026-12-22 04:00 UTC
EDGES = {"p025": 3900.0, "p16": 3960.0, "p50": 4001.0, "p84": 4050.0, "p975": 4120.0}
LEAD = "Хэлбэлзлийн хүрээ · Одоогийн хэлбэлзэл. "
SIZE = "Сүүлийн 74 арилжааны өдөрт (15 орчим долоо хоног) алт өдөрт дунджаар 1.23% хөдөлсөн, дээш, доошийг ялгалгүй. Ойрын өдрүүд илүү нөлөөтэй."
OLDER = "Тасархай шугам: бүх түүхийн 95%-ийн хүрээ (одоогийн хэлбэлзлийг тооцдоггүй)."
NOT_PASSED = "Одоогийн хэлбэлзлийг дагадаг шинэ хүрээг түүхэн үнэ дээр нэг удаа шалгасан. Шаардлага хангаагүй: {}. Тиймээс харуулахгүй, тоог нь өөрчилж дахин шалгахгүй."
CONDITIONS = {
    "average": "бүх өдрийн дундаж хувь тогтоосон хязгаарт байгаа нь батлагдаагүй",
    "sizes": "хөдөлгөөн бага, дунд, их үеийн аль нэгд хувь нь хязгаараас гарсан",
    "years": "хангалттай олон жилд хувь нь хязгаарт байгаагүй",
    "rivals": "өмнөх хүрээнүүдээс, эсвэл хуучирсан хэмжээтэй өөрөөсөө илүү нь батлагдаагүй",
}
FAILED_REQUEST = "Одоогийн хэлбэлзлийн хүрээг авч чадсангүй. "
RETRY = " Автоматаар дахин оролдоно.Дахин оролдох"


def utc(year: int, month: int, day: int) -> int:
    return int(datetime(year, month, day, tzinfo=timezone.utc).timestamp())


# ---------------------------------------------------------------- one answer of the server


def hits(n: int, inside68: int, inside95: int) -> dict:
    return {"n": n, "inside68": inside68, "inside95": inside95}


def walk(**extra) -> dict:
    """467 origins: 319 closes inside 68% (68.3%), 444 inside 95% (95.1%); two of its three years have 20 origins."""
    return {
        "available": True, "reason": None, **hits(467, 319, 444), "n_path": 460, "stayed68": 210, "stayed95": 400,
        "since": utc(1979, 1, 2), "last": utc(2025, 12, 31), "interval68": [0.651, 0.712], "interval95": [0.931, 0.9649], "blocks": 3,
        "years": {"held": 1, "judged": 2}, "by_year": years(y1979=(200, 136, 190), y1980=(252, 173, 240), y2025=(15, 10, 14)),
        "sizes": {"small": hits(150, 95, 141), "middle": hits(160, 110, 152), "large": hits(157, 114, 151)},
        "rivals": {"all": {"n": 467, "ratio": 0.95, "interval": [0.93, 0.98]}, "10y": {"n": 300, "ratio": 0.96, "interval": [0.94, 0.99]},
                   "late": {"n": 407, "ratio": 0.97, "interval": [0.95, 1.02]}}, **extra,
    }  # fmt: skip


def recent(n: int = 253, inside68: int = 160, inside95: int = 236, **extra) -> dict:
    return {"available": True, "reason": None, **hits(n, inside68, inside95), "n_path": n, "stayed68": inside68 // 2,
            "stayed95": inside95 // 2, "since": utc(2026, 1, 2), "last": utc(2026, 12, 21), **extra}  # fmt: skip


def feed_test(n: int, inside68: int, inside95: int) -> dict:
    """The feed's test with these counts, all of one year."""
    return daily.tally(years(y2026=(n, inside68, inside95)), block="week", blocks=min(n, 40), stayed95=inside95 // 2, stayed68=inside68 // 3)


def size(value: float = 0.0123, ratio: float | None = None, word: str | None = None, t0: int = T0, next_t0: int = END) -> dict:
    return {"available": True, "reason": None, "t0": t0, "next_t0": next_t0, "value": value, "have": 75, "need": 75, "ratio": ratio, "word": word}


def no_size(reason: str, have: int = 0) -> dict:
    return {**size(), "available": False, "reason": reason, "value": None, "have": have}


def missing(reason: str | None) -> dict:
    return {name: {"available": False, "reason": reason} for name in ("walk", "recent", "transfer", "forward")}


NO_KEY = ("no_prereg", "prereg_changed", "code_changed", "frozen_later")
NO_RECORD = ("no_record", "invalid_record", "other_model", "other_file", "other_prereg")


def answer(status: str = "ready", reason: str | None = None, **changes) -> dict:
    """One answer of the server; ``a__b`` paths change it. Without an accepted record it has no size, verdict or record."""
    live = status in ("ready", "stale")
    keyed = reason not in NO_KEY
    accepted = keyed and reason not in NO_RECORD
    failed = ["years"] if status == "not_passed" else []
    points = [{"step": 0, "time": AS_OF, **dict.fromkeys(PRICES, ANCHOR)}, {"step": 1, "time": END, **EDGES}]
    body = {
        "feed": {"source": "binance", "symbol": "XAUUSDT", "timeframe": "M15"},
        "model_version": 3, "model": "volcone-now", "calendar": "New York hours", "status": status, "reason": reason,
        "data": {"source": "investing.com", "symbol": "XAU/USD", "timeframe": "D1", "reason": None, "detail": None, "sha256": SHA,
                 "rows": 14600, "used_rows": 13026, "sunday_rows": 0, "first_date": "1974-12-31", "last_date": "2026-12-17",
                 "first_year": 1975, "age_days": 4, "old": False},
        "as_of": AS_OF if live else None, "anchor": ANCHOR if live else None, "end_time": END if live else None,
        "points": points if live else [], "end": dict(EDGES) if live else None, "samples": 12951 if live else 0,
        "first_date": "1974-12-31" if live else None, "last_date": "2026-12-17" if live else None, "broke": False if live else None,
        "opens_at": AS_OF - 5 * 3600 if status == "market_closed" else None, "next_origin": END,
        "gate": {"min_scored": vd.GATE["1d"][0], "min_weeks": vd.GATE["1d"][1]}, "size": size() if accepted else None,
        "verdict": {"passed": not failed, "failed": failed} if accepted else None, "off": None,
        "warnings": {"recent": None, "transfer": None},
        "record_file": {"available": accepted, "reason": None if accepted else reason, "generated_at": AS_OF - 7200 if accepted else None,
                        "data_sha256": SHA if accepted else None, "data_last_date": "2026-12-22" if accepted else None},
        "prereg": {"file": pr.FILE, "sha256": "d" * 64 if keyed else None, "reason": None if keyed else reason},
        "record": {"walk": walk(), "recent": recent(), "transfer": transfer(), "forward": forward()} if accepted else missing(reason),
    }  # fmt: skip
    return put(body, **changes)


def early() -> dict:
    """What the server says before its first check has ended."""
    return put(answer("warming_up", None, **NO_FILE), next_origin=None, size=None, verdict=None, prereg__sha256=None, record=missing(None),
               record_file={"available": False, "reason": None, "generated_at": None, "data_sha256": None, "data_last_date": None})


def off(by: str = "stop", n: int = 60, inside68: int = 30, inside95: int = 55, **extra) -> dict:
    return {"by": by, "at": utc(2027, 6, 1), **hits(n, inside68, inside95), "source": "binance", "symbol": "XAUUSDT", **extra}


def started(at: int, **changes) -> dict:
    """A band that starts at another time than the T0 of its width."""
    body = answer(as_of=at, end_time=at + DAY, **changes)
    for point, moment in zip(body["points"], (at, at + DAY)):
        point["time"] = moment
    return body


def without_size(reason: str, have: int = 0) -> dict:
    """No band because the feed gives no width."""
    return answer("unavailable", reason, size=no_size(reason, have))


# ---------------------------------------------------------------- the page's functions in node

STUB = r"""
const SOURCE_NAMES = __SOURCES__;
for (const id of ['volcone-now', 'volcone-now-note', 'volcone-now-band', 'volcone-now-older', 'volcone-now-line']) { $(id).hidden = true; }
function retryPanel(job) { retried.push(job === nowCone.job ? 'now' : job === dayCone.job ? 'daily' : 'another'); }
const DRAWN = ['note', 'size', 'plot', 'older', 'edges', 'lines', 'when', 'rows', 'record-lines', 'part-rows'];
async function loadNow(body) { answers = [body]; nowCone.job.at = 0; nowCone.job.retryAt = 0; pollNowCone(); await pause(); await pause(); return now(); }
function said(node) {
  return node.textContent + node.all(function (n) { return n.getAttribute('aria-label') !== null; }).map(function (n) { return n.getAttribute('aria-label'); }).join(' ');
}
function dump(node) { return node instanceof FakeNode ? [node.tagName, node.className, node.hidden, node.attrs, node.ownText, node.children.map(dump)] : node.textContent; }
function version2() { return JSON.stringify(Object.keys(nodes).filter(function (id) { return id.startsWith('volcone-daily'); }).sort().map(function (id) { return [id, dump(nodes[id])]; })); }
function now() {
  const note = $('volcone-now-note'), line = $('volcone-now-line'), older = $('volcone-now-older');
  const button = function (n) { return n.tagName === 'BUTTON'; };
  return {
    card: !$('volcone-now').hidden, note: note.hidden ? null : lines(note), classes: note.children.map(function (c) { return c.className; }),
    buttons: note.all(button).concat(line.all(button)).length, line: line.hidden ? null : lines(line), stale: $('volcone-now-body').classList.contains('is-stale'),
    band: !$('volcone-now-band').hidden, size: $('volcone-now-size').textContent, plots: $('volcone-now-plot').children.length,
    older: older.hidden ? null : older.textContent, edges: rows('volcone-now-edges'), lines: lines($('volcone-now-lines')), when: $('volcone-now-when').textContent,
    rows: rows('volcone-now-rows'), records: lines($('volcone-now-record-lines')), parts: rows('volcone-now-part-rows'),
    all: DRAWN.map(function (id) { return said($('volcone-now-' + id)); }).join('\n') + '\n' + said(line),
  };
}
"""
EMPTY = {"band": False, "size": "", "plots": 0, "older": None, "edges": [], "lines": [], "when": "", "rows": [], "records": [], "parts": [], "stale": False}


def script(body: str) -> str:
    extra = js_parts(*NOWCONE_PARTS) + STUB.replace("__SOURCES__", js_part("SOURCE_NAMES").split("=", 1)[1].strip().rstrip(";"))
    whole = daily.script(body)
    start = whole.index("(async function () {\n  const out = {};")
    return whole[:start] + extra + whole[start:]


def run(tmp_path, name: str, body: str):
    return run_node(tmp_path, name, script(body))


def views(tmp_path, name: str, bodies: dict[str, dict]) -> dict[str, dict]:
    """Each answer loaded in turn; what the page then shows."""
    return run(tmp_path, name, (
        f"  const bodies = {json.dumps(bodies)};\n"
        "  for (const name of Object.keys(bodies)) { out[name] = await loadNow(bodies[name]); }\n"
    ))


def empty(seen: dict) -> bool:
    """No part of a band is on show, and none of it stays in the page."""
    return {name: seen[name] for name in EMPTY} == EMPTY


def block() -> str:
    start = APP.index("  // ----- «Хэлбэлзлийн хүрээ · Одоогийн хэлбэлзэл» (GET /api/vol-cone-now")
    return APP[start:APP.index("  // ----- «Хэлбэлзлийн хүрээ · Урт хугацаа» (GET /api/vol-cone-daily", start)]


def code() -> str:
    return re.sub(r"(?m)(?<=[\s;,{])// .*$", "", re.sub(r"/\*.*?\*/", "", block(), flags=re.S))


def markup() -> str:
    start = PAGE.index('<section id="volcone-now"')
    return PAGE[start:PAGE.index("</section>", start)]


# ---------------------------------------------------------------- the card and the line in the page


def test_the_card_stands_before_version_2s_and_its_line_ends_that_card_both_hidden_at_first():
    section, older, line = (TREE.by_id(ident) for ident in ("volcone-now", "volcone-daily", "volcone-now-line"))
    lower = section["parents"][-1]
    order = [n["attrs"].get("id") for n in TREE.nodes if n["parents"] and n["parents"][-1] is lower]
    assert section["tag"] == "section" and TREE.screen_of("volcone-now") == "live"
    assert order.index("volcone-now") == order.index("volcone-daily") - 1
    assert "hidden" in section["attrs"] and section["attrs"]["aria-labelledby"] == "volcone-now-title"
    assert {"card", "panel", "volcone-card"} <= set(section["attrs"]["class"].split())
    assert TREE.by_id("volcone-now-title")["text"].strip() == "Хэлбэлзлийн хүрээ · Одоогийн хэлбэлзэл"
    assert [n for n in TREE.nodes if n["parents"] and n["parents"][-1] is older][-1] is line
    assert "hidden" in line["attrs"] and line["text"] == "" and "hidden" not in older["attrs"]


def test_everything_but_the_title_and_the_notes_is_inside_the_part_that_only_a_band_shows():
    section, note, band = (TREE.by_id("volcone-now" + end) for end in ("", "-note", "-band"))
    assert "hidden" in note["attrs"] and "hidden" in band["attrs"] and note["text"] == ""
    title = next(n for n in TREE.nodes if n["parents"] and n["parents"][-1] is section and "panel-head" in n["attrs"].get("class", ""))
    # So the states without a band say their own words and nothing else: no figure of the fixed texts stands beside them.
    assert section["text"].replace(title["text"], "", 1).strip() == band["text"].strip() and not re.search(r"\d", title["text"])
    for ident in ("size", "plot", "older", "edges", "lines", "when", "rows", "record-lines", "part-rows"):
        node = TREE.by_id("volcone-now-" + ident)
        assert band in node["parents"] and node["text"].strip() == "", ident
    wraps = [n for n in TREE.nodes if section in n["parents"] and "table-wrap" in n["attrs"].get("class", "").split()]
    assert len(wraps) == 3 and len({w["attrs"]["aria-label"] for w in wraps}) == 3
    assert all(w["attrs"]["role"] == "region" and w["attrs"]["tabindex"] == "0" for w in wraps)
    heads = [n for n in TREE.nodes if section in n["parents"] and n["tag"] == "th"]
    assert len(heads) == 9 and all(n["attrs"]["scope"] == "col" and n["attrs"]["title"] for n in heads)
    for ident in ("parts", "help"):
        fold = TREE.by_id("volcone-now-" + ident)
        assert fold["tag"] == "details" and "open" not in fold["attrs"] and "help-details" in fold["attrs"]["class"].split()


def test_the_fixed_words_say_what_the_band_is_and_is_not():
    text, folded = TREE.by_id("volcone-now-band")["text"], TREE.by_id("volcone-now-help")["text"]
    in_sight = text.replace(folded, "")
    for words in (
        "Зорилт биш, дохио биш, зөвлөгөө биш. SL, TP тавих түвшин ч биш. Аль тал руу явахыг хэлэхгүй. Зөвхөн хугацааны төгсгөлийн хаалтыг "
        "тооцсон: ханш дундуур нь хүрээнээс гараад буцаж орж болно.",
        "Хүрээ зөв бол 100 хаалтын 32 орчим нь 68%-ийн хүрээнээс, 5 орчим нь 95%-ийн хүрээнээс гадуур гарна.",
        "1975 оноос хойш алт дараагийн өдөр нь тухайн үеийнхээ дундаж хөдөлгөөнөөс хэд дахин хол хаагдаж байсныг тоолсон. Тэр харьцааг "
        "одоогийн дундаж хөдөлгөөнөөр үржүүлж хүрээг гаргана.",
        "Энэ хүрээг MT5-ын үнэ дээр шалгаагүй.",
    ):
        assert words in in_sight, words
    # The simulated lag is the rule's own table (section 10), not a figure of gold.
    limits = re.sub(r"\s+", " ", (pr.FOLDER / pr.FILE).read_text(encoding="utf-8").split("## 10.")[1])
    assert "the 68% band holds 40% on the first day" in limits and "61% after twenty" in limits and "still 71% after forty" in limits
    for words in ("эхний өдөр хаалтын 40%, хорин өдрийн дараа 61%", "дөчин өдрийн дараа ч 71%", "Зохиомол өгөгдөл дээр"):
        assert words in folded, words


def test_the_models_constants_in_the_words_are_the_cores(tmp_path):
    got = run(tmp_path, "nowcone_constants.js", (
        "  Object.assign(out, { need: NOWCONE_NEED, ratio: NOWCONE_RATIO, limits: NOWCONE_LIMITS, stop: NOWCONE_STOP, rivals: NOWCONE_RIVALS,\n"
        "    sizes: Object.keys(NOWCONE_SIZES), failed: Object.keys(NOWCONE_WORDS.failed), days: NOWCONE_WORDS.size.days_missing(),\n"
        "    move: NOWCONE_WORDS.size.implausible_move(), still: NOWCONE_WORDS.size.no_movement(), few: NOWCONE_WORDS.size.too_few_days({ have: 12 }) });\n"
    ))
    assert got["need"] == vn.WINDOW + 1 == 75 and got["ratio"] == list(vn.RATIO_LIMITS)
    assert got["limits"] == {band: list(pair) for band, pair in vn.PART_LIMITS.items()}
    assert got["stop"] == {"n": vn.STOP_BLOCK, **vn.STOP_MAX}
    assert (got["rivals"], got["sizes"], got["failed"]) == (list(vn.RIVALS), list(vn.THIRDS), list(vn.CONDITIONS))
    assert "Сүүлийн 75 өдрийн" in got["days"] and f"{vn.MAX_MISSING_DAYS}-аас олон" in got["days"] and "75 өдрөөс 12 нь" in got["few"]
    assert f"{100 * vn.MAX_ABS_MOVE:.0f}%-иас их" in got["move"] and f"Сүүлийн {vn.WINDOW} өдөрт" in got["still"]
    assert iso(vd.FIRST_DATE) == "1974-12-31" and vn.HORIZON == "1d" and vn.LOOKBACK == "all"  # so the first move is one of 1975
    assert "68%-ийн хүрээнд хаалтын 58–78% нь багтсан" in code() and vn.PART_LIMITS["68"] == (0.58, 0.78)
    assert "60 хаалт тутмын 30 ба түүнээс цөөн нь 68%-ийн хүрээнд, эсвэл 51 ба түүнээс цөөн нь 95%-ийн" in markup()


def test_no_forbidden_word_colour_arrow_or_markup_is_written():
    text = block()
    for banned in ("innerHTML", "insertAdjacentHTML", "outerHTML", ".style", "setAttribute('style'", "document.title", "createSeriesMarkers",
                   "state.snap", "state.tick", "COLOR.up", "COLOR.down", "tone-up", "tone-down", "http"):
        assert banned not in text, banned
    assert not re.search(r"#[0-9a-fA-F]{6}\b", text) and not re.search(r"\bchart\.[A-Za-z]", text)
    for part in (markup(), code()):
        assert not re.search("сигнал|баталгаатай|зөв хүрээ", part, re.IGNORECASE) and not re.search("[↑↓▲▼→]", part)
        assert not re.search(r"\b(?:BUY|SELL)\b", part)
    assert "style=" not in markup() and "<script" not in markup() and "onclick" not in markup() and "tone-" not in markup()
    # Counts are the server's: none is typed, in the script or in the page.
    assert not re.search(r"\d\s*/\s*\d", re.sub(r"\[2 / 3, 3 / 2\]", "", code())) and not re.search(r"\d\s*/\s*\d", markup())
    assert not re.search(r"\b(?:300|52|12059|12,059|253|2026|2025|1979)\b", code() + re.sub(r"<!--.*?-->", "", markup(), flags=re.S))
    css = CSS.replace("\r\n", "\n")
    rules = css[css.index("/* «Хэлбэлзлийн хүрээ · Одоогийн хэлбэлзэл»"):css.index("/* ---------- «Таамаг»")]
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", rules) and "rgba(" not in rules and "--up" not in rules and "--down" not in rules


def test_the_card_is_polled_like_version_2s_and_leaves_that_ones_code_alone():
    assert "    pollDayCone();\n    pollNowCone();\n" in js_part("panelTick").replace("\r\n", "\n")
    poll, theirs = js_part("pollNowCone"), js_part("pollDayCone")
    assert poll == (theirs.replace("DayCone", "NowCone").replace("dayCone", "nowCone").replace("DAYCONE", "NOWCONE")
                    .replace("vol-cone-daily", "vol-cone-now"))  # fmt: skip
    assert js_part("NOWCONE_EVERY_MS").split("=")[1] == js_part("DAYCONE_EVERY_MS").split("=")[1]
    # Version 3 reads the answer version 2 holds and writes nothing of it; version 2 does not know of version 3.
    assert "owCone" not in daily.block() and "volcone-now" not in daily.block()
    assert set(re.findall(r"\bdayCone\b[^;,)]*", code())) == {"dayCone.job.data"}
    assert "volcone-daily" not in code()


# ---------------------------------------------------------------- the answer's shape


def broken_answers() -> dict[str, dict]:
    """One thing wrong in each."""
    past = {"record__forward": evaluated(evaluation())}
    out = {
        "source": answer(feed__source="twelvedata"), "symbol": answer(feed__symbol="XAUUSD"), "timeframe": answer(feed__timeframe="H1"),
        "status": answer(status="later"), "version": answer(model_version=2), "model": answer(model="volcone-daily"), "calendar": answer(calendar=""),
        "ready with a reason": put(answer(), reason="feed_late"), "stale without a reason": answer("stale"),
        "unavailable without a reason": answer("unavailable"), "not passed with a reason": put(answer("not_passed"), reason="years"),
        "closed with a reason": put(answer("market_closed"), reason="feed_down"), "opens_at while open": answer(opens_at=AS_OF),
        "next origin": answer(next_origin="soon"), "no gate": answer(gate=None), "gate zero": answer(gate__min_scored=0),
        # The key, the record, its verdict and the band belong together.
        "band without a key": answer(prereg__sha256=None), "key not a hash": answer(prereg__sha256="yes"),
        "key and a reason": answer(prereg__reason="no_prereg"), "band without a record": answer(record_file__available=False),
        "band without a verdict": answer(verdict=None), "band of a walk that failed": answer(verdict={"passed": False, "failed": ["years"]}),
        "a failed walk told as closed": answer("market_closed", verdict={"passed": False, "failed": ["years"]}),
        "not passed, but nothing failed": answer("not_passed", verdict={"passed": True, "failed": []}),
        "passed, but something failed": answer(verdict={"passed": True, "failed": ["years"]}),
        "a condition nobody knows": answer("not_passed", verdict={"passed": False, "failed": ["luck"]}),
        "a condition twice": answer("not_passed", verdict={"passed": False, "failed": ["years", "years"]}),
        "a verdict without a record": put(answer("unavailable", "no_record"), verdict={"passed": True, "failed": []}),
        "band after it was taken off": answer(off=off()), "taken off by nothing": answer("taken_off"),
        "taken off by chance": answer("taken_off", off=off(by="chance")), "a block of 59": answer("taken_off", off=off(n=59)),
        "a block that held": answer("taken_off", off=off(inside68=31, inside95=52)), "off counts": answer("taken_off", off=off(inside95=29)),
        "off without a day": answer("taken_off", off=off(at=None)), "off without a feed": answer("taken_off", off=off(symbol="")),
        # The size.
        "band without a size": answer(size=None), "band with a refused size": answer(size=no_size("too_few_days", 74)),
        "size without a record": put(answer("unavailable", "no_record"), size=size()), "size zero": answer(size=size(0)),
        "size of text": answer(size__value="0.0123"), "size of 74 days": answer(size__have=74), "another need": answer(size__need=61),
        "size at another hour": answer(size__t0=T0 - 3600), "the next one before it": answer(size__next_t0=T0 - DAY),
        "size of the day before": answer(size=size(t0=T0 - 3 * DAY, next_t0=T0)), "size of the day after": answer(size=size(t0=END, next_t0=END + DAY)),
        "a ratio without a word": answer(size__ratio=1.0), "a word without a ratio": answer(size__word="usual"),
        "usual below two thirds": answer(size=size(ratio=0.66, word="usual")), "small above them": answer(size=size(ratio=0.67, word="small")),
        "large at one and a half": answer(size=size(ratio=1.5, word="large")), "usual above it": answer(size=size(ratio=1.51, word="usual")),
        "a reason of no size": answer("unavailable", "not_verified"), "a reason of another": answer("unavailable", "no_candle", size=no_size("not_verified")),
        "a value of a refused size": answer("unavailable", "no_candle", size={**no_size("no_candle"), "value": 0.01}),
        # The band.
        "as_of off the quarter": answer(as_of=AS_OF + 60), "no anchor": answer(anchor=None), "anchor while closed": put(answer("market_closed"), anchor=ANCHOR),
        "points while closed": put(answer("market_closed"), points=answer()["points"]), "samples while closed": put(answer("market_closed"), samples=5),
        "points beside the line": put(answer("not_passed"), points=answer()["points"], end=dict(EDGES)),
        "broke while closed": put(answer("market_closed"), broke=False), "broke not said": answer(broke=None), "no samples": answer(samples=0),
        "end another time": answer(end_time=END + DAY), "end other prices": answer(end={**EDGES, "p84": 4051.0}), "dates turned": answer(first_date="2026-12-18"),
        "band without a file": answer(data__sha256=None), "file old": answer(data__old="no"),
        # The records.
        "no records": answer(record=None), "a record missing": answer(record={"walk": walk(), "recent": recent(), "transfer": transfer()}),
        "band without its walk": answer(record__walk={"available": False, "reason": "no_record"}),
        "band without 2026": answer(record__recent={"available": False, "reason": "no_record"}),
        "walk without a record": put(answer("unavailable", "no_record"), record__walk=walk()),
        "log without a key": put(answer("unavailable", "prereg_changed"), record__forward=forward()),
        "more 68 than 95": answer(record__walk__inside68=445), "stayed more than closed": answer(record__recent__stayed68=161),
        "walk of nothing": answer(record__recent=recent(0, 0, 0)), "times turned": answer(record__walk__since=utc(2026, 1, 1)),
        "walk without an interval": answer(record__walk__interval95=None), "interval turned": answer(record__walk__interval68=[0.712, 0.651]),
        "years do not add up": answer(record__walk__by_year=years(y1979=(200, 136, 190), y1980=(252, 172, 240), y2025=(15, 10, 14))),
        "blocks": answer(record__walk__blocks=4), "more years held than judged": answer(record__walk__years={"held": 3, "judged": 2}),
        "sizes do not add up": answer(record__walk__sizes__small=hits(150, 94, 141)), "a size missing": answer(record__walk__sizes={"small": hits(467, 319, 444)}),
        "a rival missing": answer(record__walk__rivals={"all": walk()["rivals"]["all"]}), "a rival's ratio": answer(record__walk__rivals__late__ratio=0),
        "a rival's interval": answer(record__walk__rivals__late__interval=[1.0]), "transfer by year": answer(record__transfer__block="year"),
        "transfer with a verdict": answer(record__transfer__verdict68="ok"), "log with an interval": answer(record__forward__interval68=[0.5, 0.7]),
        "evaluation below the gate": answer(**past, record__forward__evaluation__n=299), "gate not said": answer(record__forward__gate_met=None),
        # The warnings are what their counts give, and none may be missing beside a band before the evaluation.
        "no warnings": answer(warnings=None), "a warning for good figures": answer(warnings__recent="narrow"),
        "the other side": answer(record__recent=recent(100, 79, 95), warnings__recent="narrow"),
        "2026 kept quiet": answer(record__recent=recent(100, 57, 95)), "the feed's test kept quiet": answer(record__transfer=feed_test(100, 60, 89)),
        "a warning of nothing": answer(record__transfer={"available": False, "reason": "not_measured"}, warnings__transfer="wide"),
    }  # fmt: skip
    for name, change in (
        ("a point missing", lambda p: p.pop()), ("a step", lambda p: p[1].update(step=2)), ("a time between days", lambda p: p[1].update(time=END + 900)),
        ("the first price", lambda p: p[0].update(p975=ANCHOR + 1)), ("a price order", lambda p: p[1].update(p16=4060.0)),
        ("a price below 0", lambda p: p[1].update(p025=-1)), ("a price of text", lambda p: p[1].update(p84="4050")),
    ):
        body = answer()
        change(body["points"])
        body["end"] = {key: body["points"][-1][key] for key in PRICES}
        out[name] = body
    return out


STATUSES = {
    "ready": answer(), "stale": answer("stale", "feed_late"), "closed": answer("market_closed"), "warming": answer("warming_up"),
    "before the first check": early(), "no candle yet": answer("warming_up", size=None),
    **{reason: answer("unavailable", reason) for reason in (*NO_KEY, *NO_RECORD, "log_unavailable", "feed_down", "file_expired", "history_too_short", "a new one")},
    **{reason: without_size(reason, have) for reason, have in (("not_verified", 0), ("no_candle", 0), ("too_few_days", 74), ("days_missing", 75),
                                                               ("implausible_move", 75), ("no_movement", 75))},
    "no file": put(answer("unavailable", "no_file"), **NO_FILE, data__reason="no_file"),
    "not passed": answer("not_passed"), "not passed, no size": answer("not_passed", size=None), "stop": answer("taken_off", off=off()),
    "gate": answer("taken_off", off=off("gate", 301, 190, 280)), "stop by the 95% band": answer("taken_off", off=off(inside68=40, inside95=51)),
}  # fmt: skip


def test_an_answer_of_another_shape_is_refused_in_node(tmp_path):
    broken = broken_answers()
    good = {
        **STATUSES, "an empty log": answer(record__forward=empty_log()), "evaluated": answer(record__forward=evaluated(evaluation())),
        "evaluated, bad figures": answer(record__forward=evaluated(evaluation()), record__recent=recent(100, 40, 80)),
        "nothing tested on this feed": answer(record__transfer={"available": False, "reason": "other_feed"}),
        "the log not read": answer(record__forward={"available": False, "reason": "log_unavailable"}),
        "a word of the size": answer(size=size(ratio=0.5, word="small")), "a band started later in the day": started(AS_OF + 8100),
    }  # fmt: skip
    got = run(tmp_path, "nowcone_read.js", (
        f"  const good = {json.dumps(good)};\n  const broken = {json.dumps(broken)};\n"
        "  const why = function (body) { try { return readNowCone(body) === body ? 'taken' : 'changed'; } catch (e) { return e.message; } };\n"
        "  out.good = {}; for (const name of Object.keys(good)) { out.good[name] = why(good[name]); }\n"
        "  out.broken = {}; for (const name of Object.keys(broken)) { out.broken[name] = why(broken[name]); }\n"
        "  out.odd = [null, [], 'x', 3, {}, { feed: null }].map(why);\n"
        "  for (const key of Object.keys(good.ready)) { const less = Object.assign({}, good.ready); delete less[key]; out.odd.push(why(less)); }\n"
        "  out.shown = await loadNow(broken['a price order']);\n"
    ))
    assert got["good"] == dict.fromkeys(good, "taken")
    assert {name: why for name, why in got["broken"].items() if not why.startswith("now cone: ")} == {}
    assert len(got["odd"]) == 6 + len(answer()) and all(why.startswith("now cone: ") for why in got["odd"])  # every key is asked for
    # A refused answer is a failure with a way to try again, never an empty or a half-drawn card.
    shown = got["shown"]
    assert shown["card"] and shown["note"] == [FAILED_REQUEST + "Серверийн хариуг уншиж чадсангүй." + RETRY]
    assert empty(shown) and shown["buttons"] == 1 and shown["line"] is None


def test_the_real_services_answers_are_taken_in_node(tmp_path, truth, template):  # noqa: F811
    """The service with a fake clock, feed and interlock, over files of invented prices: each of its states is accepted."""
    def said(name: str, change=lambda world: None, **made) -> dict:
        world = World(tmp_path / name.replace(" ", "_"), truth, template, **made)
        change(world)
        svc = world.service()
        try:
            return json.loads(json.dumps(svc.block(), allow_nan=False))
        finally:
            svc.close()
            world.candles.close()

    def warned() -> dict:
        body = service_record()
        body["recent"].update(inside68=101, inside95=212, stayed95=150)
        return body

    bodies = {
        "ready": said("ready"), "warned": said("warned", body=warned()), "late": said("late", lambda w: setattr(w, "status", "late")),
        "no key": said("no key", lambda w: setattr(w, "prereg", (None, "no_prereg"))), "no record": said("no record", lambda w: w.record.unlink()),
        "other record": said("other record", body={**service_record(), "model_version": 2}), "not passed": said("not passed", body=service_record(passed=False)),
        "no store": said("no store", store=False), "no file": said("no file", lambda w: w.file.unlink()),
        "closed": said("closed", now=ORIGIN + 3 * DAY), "taken off": said("taken off", lambda w: fill_log(w, [(1, 1)] * 30 + [(0, 1)] * 30, ORIGIN - 2 * DAY)),
    }  # fmt: skip
    assert {name: (body["status"], body["reason"]) for name, body in bodies.items()} == {
        "ready": ("ready", None), "warned": ("ready", None), "late": ("stale", "feed_late"), "no key": ("unavailable", "no_prereg"),
        "no record": ("unavailable", "no_record"), "other record": ("unavailable", "other_model"), "not passed": ("not_passed", None),
        "no store": ("unavailable", "not_verified"), "no file": ("unavailable", "no_file"), "closed": ("market_closed", None),
        "taken off": ("taken_off", None)}  # fmt: skip
    assert (bodies["ready"]["feed"]["source"], bodies["ready"]["feed"]["symbol"]) == FEED
    got = views(tmp_path, "nowcone_service.js", bodies)
    for name, seen in got.items():
        assert seen["buttons"] == 0, (name, seen["note"])  # no error line: the answer was taken
        assert seen["band"] is (name in ("ready", "warned", "late")), name
        assert (seen["line"] is not None) is (name in ("not passed", "taken off")), name
        assert seen["card"] is (name not in ("no key", "no record", "not passed", "taken off")), name
    n = vn.EXPECTED["judged"]
    assert got["ready"]["rows"][0][1].startswith(f"{round(n * 0.68):,} / {n:,} (68.0%) | завсар 66.0–70.0% | ")
    assert got["ready"]["note"] is None and got["warned"]["note"][0].startswith("Анхаар: 2026 онд 68%-ийн хүрээнд хаалтын 39.9%, ")


# ---------------------------------------------------------------- hidden, words only, or the line


def test_nothing_is_on_the_page_before_the_freeze_and_the_walk_in_node(tmp_path):
    hidden = {"early": early(), "no_prereg": answer("unavailable", "no_prereg"), "no_record": answer("unavailable", "no_record")}
    got = run(tmp_path, "nowcone_hidden.js", (
        f"  const bodies = {json.dumps(hidden)};\n  const ready = {json.dumps(answer())};\n"
        "  renderNowCone(); out.first = now(); answers = [ready]; pollNowCone(); out.asked = now();\n  await pause(); await pause(); out.ready = now();\n"
        "  for (const name of Object.keys(bodies)) { await loadNow(ready); out[name] = await loadNow(bodies[name]); }\n"
        "  out.failed = await loadNow(fail(503));\n"
    ))
    assert got["ready"]["card"] and got["ready"]["band"]
    for name in ("first", "asked", *hidden, "failed"):  # a failure after such an answer has nothing on show to call old
        seen = got[name]
        assert not seen["card"] and seen["line"] is None and seen["note"] is None and empty(seen), name
        assert seen["all"].strip() == "", name


WORDS = {
    "prereg_changed": "Урьдчилсан бүртгэл эсвэл тооцооны код өөрчлөгдсөн тул хүрээг харуулахгүй. Бүртгэлийн тоо ч мөн адил харагдахгүй.",
    "code_changed": "Урьдчилсан бүртгэл эсвэл тооцооны код өөрчлөгдсөн тул хүрээг харуулахгүй. Бүртгэлийн тоо ч мөн адил харагдахгүй.",
    "frozen_later": "Урьдчилсан бүртгэл батлагдсан ч хүчинтэй болох цаг нь хараахан болоогүй: тэр цаг хүртэл хүрээ тооцохгүй, бүртгэл эхлэхгүй.",
    "invalid_record": "Түүхэн шалгалтын бүртгэлийг уншиж чадсангүй. Тиймээс хүрээг харуулахгүй.",
    "other_model": "Түүхэн шалгалтын бүртгэл өөр загварынх: ашиглаагүй. Тиймээс хүрээг харуулахгүй.",
    "other_file": "Түүхэн шалгалтыг өөр файл дээр хийсэн: ашиглаагүй. Тиймээс хүрээг харуулахгүй.",
    "other_prereg": "Түүхэн шалгалтын бүртгэл өөр урьдчилсан бүртгэлийнх: ашиглаагүй. Тиймээс хүрээг харуулахгүй.",
    "log_unavailable": "Шууд бүртгэлийг уншиж чадсангүй. Хүрээг хассан эсэхийг мэдэхгүй тул харуулахгүй.",
    "feed_down": "Ханшийн урсгал тасарсан тул хүрээ тавих суурь үнэ алга.",
    "feed_late": "Ханшийн урсгал хоцорч байгаа тул хүрээ тавих суурь үнэ хараахан алга.",
    "feed_not_running": "Шууд урсгал ажиллахгүй байгаа тул хүрээ тавих суурь үнэ алга.",
    "no_candles": "Эх үүсвэрийн M15 лаа одоогоор алга: хүрээ тавих суурь үнэ байхгүй.",
    "failed": "Сервер хүрээг тооцоолж чадсангүй.",
    "file_expired": "Өдрийн түүхийн файл 104 өдөр хуучирсан тул хүрээ тооцохгүй: дахин татаж оруулна уу.",
    "history_too_short": "Өдрийн түүхийн файл дахь түүх хэт богино тул хүрээ тооцоогүй.",
    "moon_phase": "Хүрээ одоогоор алга: сервер энэ хуудасны мэдэхгүй шалтгаан хэлсэн.",
    "constructor": "Хүрээ одоогоор алга: сервер энэ хуудасны мэдэхгүй шалтгаан хэлсэн.",
}
SIZE_WORDS = {
    "not_verified": (0, "Өргөнийг тооцох 2026.12.21 12:00-ийн үнэ серверийн бүртгэлд хараахан бүрэн ороогүй тул хүрээ гаргаагүй. Бүртгэл "
                        "нөхөгдмөгц гарна."),
    "no_candle": (0, "2026.12.21 12:00-д эх үүсвэрт хаалтын үнэ байгаагүй тул өргөнийг тооцоогүй. Дараагийн тооцоо: 2026.12.22 12:00 (Мягмар)."),
    "too_few_days": (74, "Өргөнийг тооцоход 75 арилжааны өдрийн үнэ хэрэгтэй: 75 өдрөөс 74 нь цугларсан."),
    "days_missing": (75, "Сүүлийн 75 өдрийн үнийн дунд 3-аас олон арилжааны өдөр дутуу тул өргөнийг тооцоогүй."),
    "implausible_move": (75, "Өдрийн үнүүдийн дунд нэг өдөрт 25%-иас их зөрсөн үнэ байгаа тул өргөнийг тооцоогүй: үнэ буруу байж магадгүй."),
    "no_movement": (75, "Сүүлийн 74 өдөрт үнэ огт хөдлөөгүй гэж бүртгэгдсэн тул өргөнийг тооцоогүй."),
}  # fmt: skip


def test_every_other_state_without_a_band_is_one_sentence_and_no_figure_of_the_model_in_node(tmp_path):
    old = {"data__age_days": 104, "data__old": True}
    words = {**WORDS, **{reason: sentence for reason, (_, sentence) in SIZE_WORDS.items()}}
    bodies = {reason: answer("unavailable", reason, **(old if reason == "file_expired" else {})) for reason in WORDS}
    bodies |= {reason: without_size(reason, have) for reason, (have, _) in SIZE_WORDS.items()}
    for name, body, sentence in (
        ("closed", answer("market_closed"), "Зах зээл хаалттай: өдрийн файлд амралтын өдрийн үнэ байхгүй тул хүрээ тооцохгүй. Нээгдэх: 2026.12.21 "
                                            "07:00 (Даваа)."),
        ("warming_up", answer("warming_up"), "Хүрээг бэлдэж байна: серверийн эхний тооцоо эсвэл зах зээл нээгдсэний дараах эхний M15 хаалтыг "
                                             "хүлээж байна."),
        ("no_file", put(answer("unavailable", "no_file"), **NO_FILE, data__reason="no_file"), "Өдрийн түүхийн файл алга."),
        ("invalid_file", put(answer("unavailable", "invalid_file"), **NO_FILE, data__reason="ohlc", data__detail="line 17"),
         "Өдрийн түүхийн файлыг уншиж чадсангүй: файлыг дахин татаж оруулна уу."),
    ):  # fmt: skip
        bodies[name], words[name] = body, sentence
    got = run(tmp_path, "nowcone_words.js", (
        f"  const bodies = {json.dumps(bodies)};\n  const ready = {json.dumps(answer(size=size(ratio=1.62, word='large'), broke=True))};\n"
        "  for (const name of Object.keys(bodies)) { await loadNow(ready); out[name] = await loadNow(bodies[name]); }\n"
    ))
    # Every reason the core can give for no size has its sentence here.
    core = inspect.getsource(vn.day_prices) + inspect.getsource(vn.feed_size)
    assert set(re.findall(r'(?:no_size\(t0|return \[\], 0|reason =),? "(\w+)"', core)) == set(SIZE_WORDS)
    for name, sentence in words.items():
        seen = got[name]
        assert seen["card"] and seen["note"] == [sentence] and seen["classes"] == ["empty"], (name, seen["note"])
        # The size, the records and the warnings are in most of these answers; none of them is drawn, or left from before.
        assert empty(seen) and seen["line"] is None and seen["all"].strip() == sentence, name
    assert "moon_phase" not in got["moon_phase"]["all"]


def test_a_walk_that_did_not_pass_leaves_one_line_under_version_2s_card_in_node(tmp_path):
    bodies = {
        "one": answer("not_passed"), "all": answer("not_passed", verdict={"passed": False, "failed": list(vn.CONDITIONS)}),
        "two": answer("not_passed", verdict={"passed": False, "failed": ["average", "rivals"]}, size=size(0.0345, 1.62, "large")),
        "no size": answer("not_passed", size=None), "refused size": answer("not_passed", size=no_size("not_verified")),
        "bad figures": answer("not_passed", record__recent=recent(253, 90, 200), warnings__recent="narrow"),
    }
    bodies |= {name: answer("not_passed", verdict={"passed": False, "failed": [name]}) for name in vn.CONDITIONS}
    got = views(tmp_path, "nowcone_failed.js", {"ready": answer(), **bodies})
    made = " Тооцсон: 2026.12.21 12:00 (Даваа)."
    for name, body in bodies.items():
        seen = got[name]
        said = LEAD + NOT_PASSED.format("; ".join(CONDITIONS[c] for c in body["verdict"]["failed"]))
        assert seen["line"][0] == said, name
        assert not seen["card"] and seen["note"] is None and empty(seen), name  # never a band, a share or a warning
        assert "319" not in seen["all"] and "68" not in seen["all"] and "Анхаар" not in seen["all"], name
    assert got["one"]["line"][1:] == [SIZE + made]
    assert got["two"]["line"][1] == SIZE.replace("1.23", "3.45") + " Энэ нь 1975 оноос хойшхи ердийн хэмжээнээс 1.6 дахин их." + made
    # Without a size nothing is said about it: the sentence of a missing size promises a band that never comes.
    assert len(got["no size"]["line"]) == len(got["refused size"]["line"]) == 1
    assert "; " in got["two"]["line"][0] and got["two"]["line"][0].count("; ") == 1 and got["all"]["line"][0].count("; ") == 3


def test_a_band_that_was_taken_off_leaves_the_day_the_counts_and_the_present_size_in_node(tmp_path):
    other = {"source": "twelvedata", "symbol": "XAU/USD"}
    got = views(tmp_path, "nowcone_off.js", {
        "ready": answer(), "stop": answer("taken_off", off=off(inside68=28, inside95=50)), "gate": answer("taken_off", off=off("gate", 1301, 780, 1200)),
        "elsewhere": answer("taken_off", off=off(**other)), "same name": answer("taken_off", off=off(symbol="XAUUSD")),
        "sized": answer("taken_off", off=off(), size=size(ratio=0.5, word="small")), "no size": answer("taken_off", off=off(), size=None),
        "again": answer()})  # fmt: skip
    stop = ("Энэ хүрээг 2027.06.01-нд бүрмөсөн хассан: 60 хаалтаас 68%-ийн хүрээнд {}, 95%-ийн хүрээнд {} нь багтсан. Үлдээхийн тулд 30-аас болон "
            "51-ээс олон байх ёстой байсан.")  # fmt: skip
    gate = ("Энэ хүрээг 2027.06.01-нд бүрмөсөн хассан: бодит цагийн бүртгэлийн 1,301 хаалтаас 68%-ийн хүрээнд 780, 95%-ийн хүрээнд 1,200 нь багтсан. "
            "Дүгнэлт: хүрээ хэт нарийн.")  # fmt: skip
    assert got["stop"]["line"] == [LEAD + stop.format(28, 50), SIZE + " Тооцсон: 2026.12.21 12:00 (Даваа)."]
    assert got["gate"]["line"][0] == LEAD + gate
    # It is off on every feed; counts of another one say whose they are.
    assert got["elsewhere"]["line"][0] == LEAD + stop.format(30, 55) + " Энэ тоо өөр эх үүсвэрийнх: Twelve Data XAU/USD."
    assert got["same name"]["line"][0].endswith("Binance XAUUSD.") and "өөр эх үүсвэр" not in got["stop"]["all"] + got["gate"]["all"]
    assert got["sized"]["line"][1].startswith(SIZE + " Энэ нь 1975 оноос хойшхи ердийн хэмжээнээс бага: ердийнхийн 50% орчим.")
    assert len(got["no size"]["line"]) == 1
    for name in ("stop", "gate", "elsewhere", "same name", "sized", "no size"):
        assert not got[name]["card"] and got[name]["note"] is None and empty(got[name]), name
    assert got["again"]["card"] and got["again"]["band"] and got["again"]["line"] is None and got["again"]["all"] == got["ready"]["all"]


# ---------------------------------------------------------------- the band


def test_the_band_with_its_prices_its_size_and_where_it_comes_from_in_node(tmp_path):
    seen = views(tmp_path, "nowcone_band.js", {"ready": answer(size=size(ratio=1.0, word="usual"))})["ready"]
    assert seen["card"] and seen["band"] and seen["note"] is None and seen["line"] is None and seen["plots"] == 1 and not seen["stale"]
    # By hand: from 4000, 3960 is 1% below and 4120 is 3% above.
    assert seen["edges"] == [["68%", "3960.00 (−1.00%)", "4050.00 (+1.25%)"], ["95%", "3900.00 (−2.50%)", "4120.00 (+3.00%)"]]
    assert seen["size"] == SIZE + " Энэ нь 1975 оноос хойшхи ердийн хэмжээтэй ойролцоо."
    assert seen["lines"] == [
        "Суурь үнэ: Binance XAUUSDT M15 хаалт 2026.12.21 12:00 (Даваа) · 4000.00. Төгсөх (1 арилжааны өдрийн дараа): 2026.12.22 12:00 (Мягмар) UTC+8.",
        "Өргөн: Binance XAUUSDT, 2026.12.21 12:00-д тооцсон; дараагийн тооцоо: 2026.12.22 12:00 (Мягмар). Хэлбэр: Investing.com, XAU/USD "
        "spot, өдрийн хаалт, 1974.12.31 – 2026.12.17, 12,951 өөрчлөлт."]  # fmt: skip
    assert seen["when"] == ("Өргөнийг арилжааны өдөр бүр Улаанбаатарын цагаар 12:00-д нэг удаа тооцно. Том хөдөлгөөнийг урьдчилж мэдэхгүй: хүрээ "
                            "дараа нь л өргөсөж, шуурга намжсаны дараа хэдэн долоо хоног хэтэрхий өргөн байж болно.")  # fmt: skip
    # The middle of the band is no claim of this model: it stands nowhere.
    assert "4001.00" not in seen["all"] and "медиан" not in seen["all"]


def test_the_width_keeps_its_own_time_when_the_band_starts_later_in_the_day_in_node(tmp_path):
    seen = views(tmp_path, "nowcone_later.js", {"later": started(AS_OF + 8100, broke=True)})["later"]
    assert "M15 хаалт 2026.12.21 14:15 (Даваа) · 4000.00. Төгсөх (1 арилжааны өдрийн дараа): 2026.12.22 14:15 (Мягмар) UTC+8." in seen["lines"][0]
    assert "2026.12.21 12:00-д тооцсон; дараагийн тооцоо: 2026.12.22 12:00 (Мягмар)." in seen["lines"][1]
    assert "цагаар 12:00-д нэг удаа" in seen["when"] and seen["note"][0].startswith("12:00 цагаас хойш ханш 12:00-ийн үнээс")
    assert seen["records"][2].endswith("Дараагийн бичлэг: 2026.12.22 12:00 (Мягмар).")


def test_the_hours_follow_the_pages_own_zone_in_node(tmp_path):
    got = run(tmp_path, "nowcone_zone.js", (
        f"  await loadNow({json.dumps(answer(broke=True))}); state.offset = -5; renderNowCone(); out.west = now();\n"
    ))["west"]
    assert "UTC−5 цагаар 23:00-д нэг удаа" in got["when"] and "Улаанбаатар" not in got["all"] and "12:00" not in got["all"]
    assert got["note"][0].startswith("23:00 цагаас хойш ханш 23:00-ийн үнээс")


def test_the_word_of_the_ratio_turns_at_two_thirds_and_at_one_and_a_half_in_node(tmp_path):
    cases = {0.05: ("small", "5%"), 0.66: ("small", "66%"), 0.67: ("usual", None), 1.0: ("usual", None), 1.5: ("usual", None), 1.51: ("large", "1.5"),
             1.56: ("large", "1.6"), 3.0: ("large", "3.0"), float(Fraction(2, 3)): ("usual", None)}  # fmt: skip
    got = views(tmp_path, "nowcone_ratio.js", {str(r): answer(size=size(0.02, r, word)) for r, (word, _) in cases.items()} | {"none": answer()})
    for r, (word, figure) in cases.items():
        assert vn.ratio(r, 1.0, 1.0) == (r, word)  # the core's word
        sentence = {
            "small": f" Энэ нь 1975 оноос хойшхи ердийн хэмжээнээс бага: ердийнхийн {figure} орчим.",
            "usual": " Энэ нь 1975 оноос хойшхи ердийн хэмжээтэй ойролцоо.",
            "large": f" Энэ нь 1975 оноос хойшхи ердийн хэмжээнээс {figure} дахин их.",
        }[word]
        assert got[str(r)]["size"] == SIZE.replace("1.23", "2.00") + sentence, r
    assert got["none"]["size"] == SIZE  # no conversion for this feed: the size alone


def test_bad_figures_of_2026_and_of_the_feeds_test_stand_above_the_band_until_the_evaluation_in_node(tmp_path):
    cases = {"57": (57, 95), "58": (58, 95), "78": (78, 95), "79": (79, 95), "89": (68, 89), "90": (68, 90), "79 of 89": (79, 89)}
    sides = {"57": "narrow", "58": None, "78": None, "79": "wide", "89": "narrow", "90": None, "79 of 89": "narrow"}
    assert {name: vn.off_side(hits(100, *pair)) for name, pair in cases.items()} == sides
    bodies = {}
    for name, pair in cases.items():
        bodies["recent " + name] = answer(record__recent=recent(100, *pair), warnings__recent=sides[name])
        bodies["transfer " + name] = answer(record__transfer=feed_test(100, *pair), warnings__transfer=sides[name])
    bodies["both"] = answer(record__recent=recent(253, 102, 212), record__transfer=feed_test(192, 90, 170), warnings={"recent": "narrow", "transfer": "narrow"})
    bodies["few"] = answer(record__transfer=feed_test(19, 8, 15), warnings__transfer="narrow")
    bodies["twenty"] = answer(record__transfer=feed_test(20, 8, 15), warnings__transfer="narrow")
    bodies["evaluated"] = answer(record__recent=recent(253, 102, 212), record__forward=evaluated(evaluation()))
    got = views(tmp_path, "nowcone_bad.js", bodies)
    heads = {"recent": "Анхаар: 2026 онд ", "transfer": "Анхаар: манай эх үүсвэрийн үнээр шалгахад "}
    words = {"narrow": "хэт нарийн", "wide": "хэт өргөн"}
    for part, head in heads.items():
        for name, (i68, i95) in cases.items():
            said = f"{head}68%-ийн хүрээнд хаалтын {i68}.0%, 95%-ийн хүрээнд {i95}.0% нь багтсан (100 өдөр): хүрээ {words.get(sides[name])} байсан."
            assert got[f"{part} {name}"]["note"] == (None if sides[name] is None else [said]), (part, name)
            assert got[f"{part} {name}"]["band"]
    assert got["both"]["note"] == [
        "Анхаар: 2026 онд 68%-ийн хүрээнд хаалтын 40.3%, 95%-ийн хүрээнд 83.8% нь багтсан (253 өдөр): хүрээ хэт нарийн байсан.",
        "Анхаар: манай эх үүсвэрийн үнээр шалгахад 68%-ийн хүрээнд хаалтын 46.9%, 95%-ийн хүрээнд 88.5% нь багтсан (192 өдөр): хүрээ хэт нарийн байсан."]  # fmt: skip
    assert got["both"]["classes"] == ["tone-warn"] * 2
    assert "хаалтын 8 / 19, 95%-ийн хүрээнд 15 / 19 нь багтсан (19 өдөр)" in got["few"]["note"][0] and "42.1" not in got["few"]["all"]
    assert "хаалтын 40.0%, 95%-ийн хүрээнд 75.0% нь багтсан (20 өдөр)" in got["twenty"]["note"][0]
    assert got["evaluated"]["note"] is None and got["evaluated"]["band"]


def test_a_close_outside_the_band_since_t0_is_said_with_the_hours_of_the_answer_in_node(tmp_path):
    friday, monday = AS_OF - 3 * DAY, AS_OF - 5 * 3600  # Monday 07:00 in Ulaanbaatar: the width is still Friday's
    over = started(monday, broke=True, size=size(t0=friday, next_t0=AS_OF), next_origin=AS_OF)
    same = answer(broke=True)
    got = views(tmp_path, "nowcone_broke.js", {"no": answer(), "same": same, "weekend": over})
    after = " Энэ хөдөлгөөн өргөнд хараахан ороогүй тул одоо харагдаж байгаа хүрээ хэтэрхий нарийн байж магадгүй. Дараагийн тооцоо: "
    assert got["no"]["note"] is None
    assert got["same"]["note"] == ["12:00 цагаас хойш ханш 12:00-ийн үнээс тооцсон 95%-ийн хүрээнээс гарсан." + after + "2026.12.22 12:00 (Мягмар)."]
    assert got["weekend"]["note"] == ["12.18 12:00 цагаас хойш ханш 12.18 12:00-ийн үнээс тооцсон 95%-ийн хүрээнээс гарсан." + after
                                      + "2026.12.21 12:00 (Даваа)."]  # fmt: skip
    assert got["same"]["classes"] == ["tone-warn"] and got["same"]["band"] and got["weekend"]["band"]


def test_a_next_calculation_that_has_passed_is_not_announced_in_node(tmp_path):
    """The feed has been away since before the next 04:00 UTC: when the next width comes is not known any more."""
    later = {"next_origin": END + DAY}
    old = answer("stale", "feed_down", broke=True, **later)
    gone = put(without_size("no_candle", 0), **later)
    got = views(tmp_path, "nowcone_passed.js", {"old": old, "gone": gone})
    assert got["old"]["band"] and "2026.12.21 12:00-д тооцсон. Хэлбэр: " in got["old"]["lines"][1]
    assert got["old"]["note"][-1].endswith("хэтэрхий нарийн байж магадгүй.")
    assert got["gone"]["note"] == ["2026.12.21 12:00-д эх үүсвэрт хаалтын үнэ байгаагүй тул өргөнийг тооцоогүй."]
    for name in ("old", "gone"):
        assert "араагийн тооцоо" not in got[name]["all"] and "2026.12.22 12:00 (Мягмар). Хэлбэр" not in got[name]["all"]
    assert got["old"]["records"][2].endswith("Дараагийн бичлэг: 2026.12.23 12:00 (Лхагва).")


def test_an_old_band_and_an_old_file_are_said_above_the_band_in_node(tmp_path):
    got = views(tmp_path, "nowcone_old.js", {
        "stale": answer("stale", "feed_down", record__recent=recent(253, 102, 212), warnings__recent="narrow", broke=True),
        "file": answer(data__age_days=51, data__old=True)})  # fmt: skip
    seen = got["stale"]
    assert seen["note"][0] == "Ханшийн мэдээлэл хоцорсон: доорх хүрээ 2026.12.21 12:00-ийн хаалтынх. Ханшийн урсгал тасарсан."
    assert [line.split(" ")[0] for line in seen["note"][1:]] == ["Анхаар:", "12:00"] and seen["stale"] and seen["band"]
    assert got["file"]["note"] == ["Өдрийн түүхийн файл 51 өдөр хуучин: дахин татаж оруулах цаг болсон."] and not got["file"]["stale"]


PLOT = r"""
  const draw = function (body, older) {
    const host = new FakeNode('div'); renderNowConePlot(host, body, older); const svg = host.children[0];
    const of = function (tag) { return svg.all(function (n) { return n.tagName === tag; }); };
    const at = function (n, keys) { const o = {}; for (const k of keys) { o[k] = Number(n.getAttribute(k)); } return o; };
    return { count: host.children.length, box: svg.getAttribute('viewBox'), role: svg.getAttribute('role'), label: svg.getAttribute('aria-label'),
      tags: svg.all(function () { return true; }).map(function (n) { return n.tagName; }), dots: of('CIRCLE').map(function (n) { return at(n, ['cx', 'cy']); }),
      colours: svg.all(function () { return true; }).map(function (n) { return [n.getAttribute('fill'), n.getAttribute('stroke')]; }),
      bars: of('RECT').map(function (n) { return Object.assign({ band: n.getAttribute('data-band'), dash: n.getAttribute('stroke-dasharray'), line: Number(n.getAttribute('stroke-width')), fill: n.getAttribute('fill') }, at(n, ['x', 'y', 'width', 'height'])); }),
      texts: of('TEXT').map(function (n) { return { text: n.textContent, x: Number(n.getAttribute('x')), y: Number(n.getAttribute('y')), label: n.getAttribute('data-label') }; }) };
  };
"""


def test_the_plot_is_one_bar_with_version_2s_band_a_thin_dashed_line_in_node(tmp_path):
    older = {"p025": 3920.0, "p16": 3970.0, "p50": 4002.0, "p84": 4040.0, "p975": 4300.0}
    close = answer(points=[answer()["points"][0], {"step": 1, "time": END, "p025": 3998.0, "p16": 3999.0, "p50": 4000.0, "p84": 4001.0, "p975": 4002.0}])
    close["end"] = {key: close["points"][1][key] for key in PRICES}
    got = run(tmp_path, "nowcone_plot.js", PLOT + (
        f"  const body = {json.dumps(answer())};\n  out.alone = draw(body, null); out.both = draw(body, {json.dumps(older)}); out.close = draw({json.dumps(close)}, null);\n"
        f"  out.low = draw({json.dumps(close)}, {json.dumps(older)}); out.high = draw({json.dumps(close)}, {json.dumps({**older, 'p025': 3700.0, 'p975': 4001.0})});\n"
        "  out.colour = COLOR;\n"
    ))
    alone, both = got["alone"], got["both"]
    assert alone["count"] == 1 and alone["role"] == "img" and len(alone["dots"]) == 1
    assert [bar["band"] for bar in alone["bars"]] == ["95", "68"] and [bar["band"] for bar in both["bars"]] == ["95", "68", "older"]
    assert not {"PATH", "POLYLINE", "POLYGON", "LINE"} & set(alone["tags"] + both["tags"])  # nothing joins the start and the end
    used = {colour for plot in (alone, both) for pair in plot["colours"] for colour in pair if colour}
    assert used <= {got["colour"][name] for name in ("accent", "muted", "dim", "zone")} | {"none"}  # never the colours of a side
    for plot, low, high in ((alone, 3900.0, 4120.0), (both, 3900.0, 4300.0)):
        scale = 154 / ((high - low) * 1.08)
        prices = {"95": (3900.0, 4120.0), "68": (3960.0, 4050.0), "older": (3920.0, 4300.0)}
        for bar in plot["bars"]:
            lo, hi = prices[bar["band"]]
            assert bar["height"] == pytest.approx((hi - lo) * scale, abs=0.11), bar
            assert bar["y"] - plot["dots"][0]["cy"] == pytest.approx((ANCHOR - hi) * scale, abs=0.11), bar
            assert bar["y"] >= 14 and bar["y"] + bar["height"] <= 168.1
    solid, strong, dashed = both["bars"]
    assert dashed["dash"] and dashed["fill"] == "none" and dashed["line"] == 1 and dashed["x"] < solid["x"] and solid["dash"] is None
    assert dashed["x"] + dashed["width"] > solid["x"] + solid["width"] and (solid["x"], solid["width"]) == (strong["x"], strong["width"])
    assert both["dots"][0]["cx"] < dashed["x"]
    for plot in (alone, both, got["close"], got["low"], got["high"]):  # a narrow band anywhere in the picture
        labels = [t for t in plot["texts"] if t["label"]]
        assert [t["label"] for t in labels] == ["p975", "p84", "p16", "p025"]
        assert all(b["y"] - a["y"] >= 12.9 for a, b in zip(labels, labels[1:])) and all(8 <= t["y"] <= 173 for t in labels)
        width, height = (float(v) for v in plot["box"].split()[2:])
        assert all(0 < t["x"] < width - (110 if t["label"] else 15) and t["y"] <= height for t in plot["texts"])
    assert [t["text"] for t in alone["texts"]] == ["4000.00", "Суурь", "12.21", "Мягмар", "12.22", "95% дээд 4120.00", "68% дээд 4050.00",
                                                   "68% доод 3960.00", "95% доод 3900.00"]  # fmt: skip
    label = ("Нэг арилжааны өдрийн дараах хаалтын хүрээ, суурь үнэ 4000.00. Мягмар 12.22: 68% 3960.00–4050.00, 95% 3900.00–4120.00.")
    assert alone["label"] == label and both["label"] == label + " Бүх түүхийн 95%-ийн хүрээ: 3920.00–4300.00."


def test_the_dashed_line_is_drawn_only_for_version_2s_band_of_the_same_start_in_node(tmp_path):
    """Version 2's 1-day band of the whole history, whatever its own card shows just now."""
    later = daily.answer()
    later["as_of"] += 900
    for part in later["horizons"].values():
        part["end_time"] += 900
        for model in part["models"].values():
            for point in model["points"]:
                point["time"] += 900
    no_band = daily.answer(horizons__D1__models__all=daily.no_band("too_few_separate"))
    moved = daily.answer(feed__symbol="XAUUSD")
    got = run(tmp_path, "nowcone_older.js", PLOT + (
        f"  const mine = {json.dumps(answer())}; const same = {json.dumps(daily.answer())};\n"
        "  const bars = function () { return $('volcone-now-plot').children[0].all(function (n) { return n.tagName === 'RECT'; }).map(function (n) { return n.getAttribute('data-band'); }); };\n"
        "  const look = function () { const seen = now(); return { older: seen.older, bars: bars(), all: seen.all }; };\n"
        "  await loadNow(mine); out.none = look();\n"
        "  await load(same); renderNowCone(); out.same = look(); chooseDayConeHorizon('5d'); chooseDayConeLookback('10y'); renderNowCone(); out.switched = look();\n"
        f"  await load({json.dumps(later)}); renderNowCone(); out.later = look();\n"
        f"  await load(same); renderNowCone(); await load({json.dumps(no_band)}); renderNowCone(); out.no_band = look();\n"
        f"  await load({json.dumps(daily.answer('market_closed'))}); renderNowCone(); out.closed = look();\n"
        f"  dayCone.job.data = {json.dumps(moved)}; renderNowCone(); out.moved = look();\n"
    ))
    assert got["same"]["older"] == got["switched"]["older"] == OLDER and got["same"]["bars"] == got["switched"]["bars"] == ["95", "68", "older"]
    assert "Бүх түүхийн 95%-ийн хүрээ: 3920.00–4100.00." in got["same"]["all"]  # its 1d / all, not the 5d / 10y on its card
    assert got["switched"]["all"] == got["same"]["all"]
    for name in ("none", "later", "no_band", "closed", "moved"):
        assert got[name]["older"] is None and got[name]["bars"] == ["95", "68"] and "Бүх түүхийн" not in got[name]["all"], name


# ---------------------------------------------------------------- the records


def test_the_four_records_stand_apart_with_closes_and_whole_paths_in_node(tmp_path):
    seen = views(tmp_path, "nowcone_records.js", {"ready": answer()})["ready"]
    inside = "бүх хугацаанд дотор: "
    assert seen["rows"] == [
        ["Түүхэн шалгалт (1979–2025 он)", f"319 / 467 (68.3%) | завсар 65.1–71.2% | {inside}210 / 460 (45.7%)",
         f"444 / 467 (95.1%) | завсар 93.1–96.5% | {inside}400 / 460 (87.0%)"],
        ["2026 он (дүгнэлтэд ороогүй)", f"160 / 253 (63.2%) | {inside}80 / 253 (31.6%)", f"236 / 253 (93.3%) | {inside}118 / 253 (46.6%)"],
        ["Binance XAUUSDT дээр шалгасан (туршилтын, дүгнэлтгүй)", f"165 / 250 (66.0%) | завсар 55.0–74.0% | {inside}82 / 250 (32.8%)",
         f"240 / 250 (96.0%) | завсар 88.0–100.0% | {inside}239 / 250 (95.6%)"],
        # 24 scored rows would allow a rate elsewhere; the forward log is counts only before its evaluation, as version 2's.
        ["Шууд бүртгэл", f"15 / 24 | {inside}9 / 23", f"22 / 24 | {inside}20 / 23"],
    ]  # fmt: skip
    assert seen["records"] == [
        "Түүхэн шалгалт: 1979.01.02–2025.12.31, 3 жил; 2026.12.21 10:00-нд нэг удаа тооцсон. 2 жилээс 1 жилд нь 68%-ийн хүрээнд хаалтын 58–78% нь багтсан.",
        "Binance XAUUSDT дээр шалгасан хугацаа: 2025.12.16–2026.12.19; үнэлэх боломжгүй 2.",
        "Шууд бүртгэл: 2026.11.11 12:00-ээс; хүлээгдэж буй 1, үнэлэх боломжгүй 1. Дараагийн бичлэг: 2026.12.22 12:00 (Мягмар).",
        "Шууд бүртгэлээс дүгнэлт хийхэд эрт: 24 / 300 үнэлэгдсэн, 5 / 52 долоо хоног. Босгод хүрэх хүртэл зөвхөн тоог харуулна."]  # fmt: skip
    assert seen["parts"] == [
        ["Хөдөлгөөн бага үед", "95 / 150 (63.3%)", "141 / 150 (94.0%)"], ["Хөдөлгөөн дунд үед", "110 / 160 (68.8%)", "152 / 160 (95.0%)"],
        ["Хөдөлгөөн их үед", "114 / 157 (72.6%)", "151 / 157 (96.2%)"],
        ["2025", "10 / 15 · цөөн тул хувь тооцоогүй", "14 / 15 · цөөн тул хувь тооцоогүй"],
        ["1980", "173 / 252 (68.7%)", "240 / 252 (95.2%)"], ["1979", "136 / 200 (68.0%)", "190 / 200 (95.0%)"]]  # fmt: skip
    # Never added: any two of the four counts of origins, or of closes inside the 68% band.
    counts = [{467, 253, 250, 24}, {319, 160, 165, 15}]
    sums = {a + b for group in counts for a in group for b in group if a != b} | {sum(group) for group in counts}
    assert not {str(n) for n in sums} & set(re.findall(r"\d+", seen["all"]))


def test_a_percentage_needs_20_cases_and_a_row_without_a_path_is_not_called_outside_in_node(tmp_path):
    got = views(tmp_path, "nowcone_small.js", {
        "19": answer(record__transfer=feed_test(19, 13, 18)), "20": answer(record__transfer=feed_test(20, 13, 19)),
        "paths": answer(record__transfer={**feed_test(40, 27, 38), "n_path": 19}), "no path": answer(record__transfer={**feed_test(40, 27, 38), "n_path": 0, "stayed68": 0, "stayed95": 0}),
        "nothing": answer(record__transfer=daily.tally({}, block="week", blocks=0, stayed95=0, since=None, last=None)),
        "empty log": answer(record__forward=empty_log())})  # fmt: skip
    few = " · цөөн тул хувь тооцоогүй"
    assert got["19"]["rows"][2][1:] == [f"13 / 19{few} | бүх хугацаанд дотор: 4 / 19{few}", f"18 / 19{few} | бүх хугацаанд дотор: 9 / 19{few}"]
    assert got["20"]["rows"][2][1] == "13 / 20 (65.0%) | бүх хугацаанд дотор: 4 / 20 (20.0%)"
    assert got["paths"]["rows"][2][1] == f"27 / 40 (67.5%) | бүх хугацаанд дотор: 9 / 19{few}"
    assert got["no path"]["rows"][2][1] == "27 / 40 (67.5%) | бүх хугацаанд дотор: бүх лаа нь бүтэн мөр алга"
    assert got["nothing"]["rows"][2][1:] == ["0 үнэлэгдсэн"] * 2 and not any(line.startswith("Binance") for line in got["nothing"]["records"])
    assert got["empty log"]["rows"][3][1:] == ["0 үнэлэгдсэн"] * 2
    assert got["empty log"]["records"][2] == "Шууд бүртгэл: мөр хараахан алга. Дараагийн бичлэг: 2026.12.22 12:00 (Мягмар)."


def test_a_missing_record_is_words_and_the_evaluation_comes_with_its_scope_in_node(tmp_path):
    words = {"not_measured": "Энэ эх үүсвэр дээр хараахан шалгаагүй.", "other_feed": "Өөр эх үүсвэр дээр шалгасан тоо: энд харуулахгүй.",
             "invalid_record": "Түүхэн шалгалтын бүртгэлийг уншиж чадсангүй.", "moon_phase": "Бүртгэл одоогоор алга."}  # fmt: skip
    bodies = {reason: answer(record__transfer={"available": False, "reason": reason}) for reason in words}
    bodies["log"] = answer(record__forward={"available": False, "reason": "log_unavailable"})
    bodies["met"] = answer(record__forward=evaluated(None))
    bodies["done"] = answer(record__forward=evaluated(evaluation(), other_versions=2, other_prereg=5))
    got = views(tmp_path, "nowcone_missing.js", bodies)
    for reason, sentence in words.items():
        assert got[reason]["rows"][2][1:] == [sentence] and got[reason]["band"], reason
        assert not any(line.startswith("Binance") for line in got[reason]["records"]), reason
    assert got["log"]["rows"][3] == ["Шууд бүртгэл", "Шууд бүртгэлийг уншиж чадсангүй."] and len(got["log"]["records"]) == 2
    assert got["met"]["records"][-1].startswith("Урьдчилан тогтоосон босгод хүрсэн (320 үнэлэгдсэн, 62 долоо хоног): ")
    assert got["met"]["rows"][3][1].startswith("237 / 320 | ")  # counts only until it is frozen
    done = got["done"]
    # «wide» stays on the card; «narrow» would have taken the band off.
    assert done["rows"][3] == ["Шууд бүртгэлийн дүгнэлт (2028.01.25, 60 долоо хоног)",
                               "231 / 312 (74.0%) | завсар 69.5–78.4% | бүртгэлийн хугацаанд өргөн байсан",
                               "294 / 312 (94.2%) | завсар 91.2–96.5% | бүртгэлийн хугацаанд нэрлэсэн хувиас ялгаа илрээгүй"]  # fmt: skip
    assert done["rows"][4][1] == "237 / 320 | бүх хугацаанд дотор: 120 / 318"
    assert done["records"][-2:] == [
        "Дүгнэлтийг 2028.01.23 хүртэл эхэлсэн 312 үнэлэгдсэн мөрөөр нэг удаа гаргасан (тэр үед хүлээгдэж буй 1, үнэлэх боломжгүй 3). Энэ дүгнэлт зөвхөн "
        "бүртгэлийн хугацаанд хамаарна.", "Өөр хувилбар эсвэл өөр урьдчилсан бүртгэлийн 7 мөр энд тоологдоогүй."]  # fmt: skip


# ---------------------------------------------------------------- failures, refreshes, version 2


def test_a_failed_request_is_an_error_line_without_an_answer_and_a_stale_line_with_one_in_node(tmp_path):
    got = run(tmp_path, "nowcone_failures.js", (
        "  out.failed = await loadNow(fail(503));\n"
        "  $('volcone-now-note').all(function (n) { return n.tagName === 'BUTTON'; })[0].listeners.click[0](); out.retried = retried.slice();\n"
        f"  out.ok = await loadNow({json.dumps(answer())}); out.stale = await loadNow(new TypeError('fetch failed'));\n"
        f"  await loadNow({json.dumps(answer('market_closed'))}); out.closed = await loadNow(fail(500));\n"
        f"  await loadNow({json.dumps(answer('not_passed'))}); out.line = await loadNow(fail(500));\n"
    ))
    failed = got["failed"]
    assert failed["card"] and failed["note"] == [FAILED_REQUEST + "Сервер энэ хэсгийг одоогоор өгч чадахгүй байна (503)." + RETRY]
    assert empty(failed) and failed["buttons"] == 1 and got["retried"] == ["now"]
    stale = got["stale"]
    old = "Хуучирсан · сүүлд амжилттай 12:00. Одоогийн хэлбэлзлийн мэдээлэл шинэчлэгдсэнгүй. "
    assert stale["note"] == [old + "Сервертэй холбогдож чадсангүй." + RETRY] and stale["stale"] and stale["band"]
    assert (stale["edges"], stale["rows"], stale["size"]) == (got["ok"]["edges"], got["ok"]["rows"], got["ok"]["size"]) and not got["ok"]["stale"]
    assert got["closed"]["note"][0] == old + "Серверийн алдаа (код 500)." + RETRY and len(got["closed"]["note"]) == 2 and empty(got["closed"])
    # The line has a size in it, so an old one says so too; the card stays away.
    assert got["line"]["line"][0] == old + "Серверийн алдаа (код 500)." + RETRY and len(got["line"]["line"]) == 3
    assert not got["line"]["card"] and got["line"]["buttons"] == 1


def test_an_answer_of_another_feed_is_never_drawn_and_the_new_feed_is_asked_at_once_in_node(tmp_path):
    other = answer(feed__source="twelvedata")
    got = run(tmp_path, "nowcone_feeds.js", (
        f"  await loadNow({json.dumps(answer())}); out.count = asked.length; state.source.name = 'twelvedata'; nowCone.job.at = Date.now();\n"
        f"  answers = [{json.dumps(other)}]; renderNowCone(); out.moved = now(); pollNowCone(); out.asked = asked.slice(); await pause(); await pause(); out.other = now();\n"
        f"  await loadNow({json.dumps(answer())}); out.wrong = now(); state.source.symbol = 'GOLD'; await loadNow(fail(500)); out.neither = now();\n"
        "  screen = 'history'; const before = asked.length; nowCone.job.at = 0; pollNowCone(); out.hidden = asked.length - before;\n"
    ))
    assert got["count"] == 1 and got["asked"] == ["/api/vol-cone-now"] * 2 and got["hidden"] == 0
    assert not got["moved"]["card"] and got["moved"]["line"] is None and got["moved"]["all"].strip() == ""
    assert got["other"]["band"] and "Twelvedata XAUUSDT" not in got["other"]["all"]
    # An answer that says another feed is a failure; what this feed's last answer said stays, marked as old.
    assert got["wrong"]["note"][0].startswith("Хуучирсан") and got["wrong"]["band"]
    assert got["neither"]["note"] == [FAILED_REQUEST + "Серверийн алдаа (код 500)." + RETRY] and empty(got["neither"])


def test_a_refresh_with_the_same_content_touches_nothing_and_the_folds_stay_in_node(tmp_path):
    got = run(tmp_path, "nowcone_same.js", (
        f"  const text = {json.dumps(json.dumps(answer(broke=True)))};\n  await loadNow(JSON.parse(text));\n"
        "  const ids = ['note', 'plot', 'edges', 'lines', 'rows', 'record-lines', 'part-rows'];\n"
        "  const firsts = ids.map(function (id) { return $('volcone-now-' + id).children[0]; });\n"
        "  const folds = ['parts', 'help'].map(function (id) { const n = $('volcone-now-' + id); n.open = true; return n; });\n"
        "  nowCone.job.okServer = 1; await loadNow(JSON.parse(text)); renderNowCone();\n"
        "  out.same = ids.map(function (id, i) { return $('volcone-now-' + id).children[0] === firsts[i]; });\n"
        "  const moved = JSON.parse(text); moved.next_origin += 86400; await loadNow(moved);\n"
        "  out.redrawn = $('volcone-now-record-lines').children[0] !== firsts[5]; out.folds = folds.every(function (n) { return n.open === true && !n.hidden; });\n"
        "  const draw = renderNowConeBand; renderNowConeBand = function () { throw new Error('a stand-in'); };\n"
        "  state.offset = 0; try { renderNowCone(); out.threw = false; } catch (e) { out.threw = true; }\n"
        "  renderNowConeBand = draw; renderNowCone(); out.whole = now();\n"
    ))
    assert got["same"] == [True] * 7 and got["redrawn"] and got["folds"] and got["threw"]
    assert "2026.12.21 04:00 (Даваа)" in got["whole"]["lines"][0]  # a drawing that broke off is tried again


def test_no_answer_of_version_3_changes_anything_on_version_2s_card_in_node(tmp_path):
    bodies = {**STATUSES, "bad": answer(record__recent=recent(253, 102, 212), warnings__recent="narrow", broke=True), "refused": broken_answers()["a price order"]}
    got = run(tmp_path, "nowcone_beside.js", (
        f"  const bodies = {json.dumps(bodies)};\n  const old = {json.dumps(daily.answer())};\n"
        "  await load(old); const before = version2(); const key = dayCone.key; const first = $('volcone-daily-rows').children[0];\n"
        "  out.long = before.length; out.changed = [];\n"
        "  for (const name of Object.keys(bodies)) { await loadNow(bodies[name]); pollDayCone(); if (version2() !== before) { out.changed.push(name); } }\n"
        "  await loadNow(fail(500)); renderDayCone(); out.same = version2() === before && dayCone.key === key && $('volcone-daily-rows').children[0] === first;\n"
        "  out.ids = Object.keys(nodes).filter(function (id) { return id.startsWith('volcone-daily'); }).length;\n"
    ))
    assert got["changed"] == [] and got["same"] is True and got["long"] > 5000 and got["ids"] >= 12


def test_both_cards_answers_are_kept_apart(tmp_path):
    """The two jobs never take each other's answer."""
    got = run(tmp_path, "nowcone_apart.js", (
        f"  const mine = {json.dumps(answer())}; const theirs = {json.dumps(daily.answer())};\n"
        "  const why = function (read, body) { try { read(body); return 'taken'; } catch (e) { return e.message; } };\n"
        "  out.why = [why(readNowCone, theirs), why(readDayCone, mine), why(readNowCone, mine), why(readDayCone, theirs)];\n"
    ))
    assert got["why"][2:] == ["taken", "taken"] and all(why != "taken" for why in got["why"][:2])
