"""«Хэлбэлзлийн хүрээ · Урт хугацаа» on «Шууд самбар» (GET /api/vol-cone-daily; the spec of 2026-12-23, section 9).

The card draws one band per horizon and history from one answer, beside three records that are never added together: the
registered walk, the exploratory test on the feed's own candles, and the forward log (counts only until its one frozen
evaluation). These tests read index.html, styles.css and app.js as text and run the real app.js functions in node over a
stand-in DOM (the helpers of test_page_text). Every price and count here is invented; the owner's daily file is never
read or looked for. One test takes its answers from the real service, so the page and the server share one contract.
"""

from __future__ import annotations

import copy
import json
import re
from datetime import datetime, timedelta, timezone

import pytest

from backend.app import volcone_daily_prereg as pr
from backend.app.core import volcone_daily as vd
from backend.scripts import evaluate_volcone_daily as ev
from backend.tests.test_page_text import APP, CSS, FAKE_DOM, PAGE, TREE, js_part, js_parts, run_node
from backend.tests.test_volcone_daily import record as walk_record  # noqa: F401 - a fixture: the record of an invented walk
from backend.tests.test_volcone_daily_service import World, truth  # noqa: F401 - truth is a fixture

DAYCONE_PARTS = (
    "DAYCONE_HORIZONS", "DAYCONE_LOOKBACKS", "DAYCONE_STATUSES", "DAYCONE_STORE", "DAYCONE_EVERY_MS", "DAYCONE_WORDS", "dayCone",
    "dayConeObject", "dayConeText", "dayConeOr", "dayConeIsDate", "dayConeHas", "dayConeYearsOk", "dayConeVerdictsOk",
    "dayConeEvaluationOk", "dayConeRecordOk", "dayConePointsOk", "dayConeModelOk", "dayConeFileOk", "dayConeHeadOk", "readDayCone",
    "dayConeWhen", "dayConeDate", "dayConeRowDate", "dayConePrice", "dayConeState", "dayConeModelWords", "dayConeInterval",
    "dayConeCell", "dayConeHeadCell", "dayConeRecordRows", "dayConeOpenRows", "dayConeRecordLines", "renderDayConePlot",
    "dayConeClear", "renderDayConeBand", "renderDayConeRecord", "renderDayCone", "pollDayCone", "chooseDayConeHorizon",
    "chooseDayConeLookback",
)  # fmt: skip
VOLCONE_PARTS = ("VOLCONE_MIN_PCT_N", "VOLCONE_PRICES", "VOLCONE_BANDS", "VOLCONE_WORDS", "volconeInt", "volconeIntervalOk",
                 "volconeHitsOk", "volconeTallyOk", "volconeCount", "volconeSvg")  # fmt: skip
DAY = 86400
LOCAL = timezone(timedelta(hours=8))  # Ulaanbaatar, which has no summer time
AS_OF = 1797825600  # Monday 2026-12-21 04:00 UTC (12:00 in Ulaanbaatar), an M15 boundary
NOW_S = AS_OF + 40
ANCHOR = 4000.0
# Trading days after that Monday: Tuesday to Thursday, then Monday and Tuesday (Friday 2026-12-25 is a full closure).
LATER = (1, 2, 3, 7, 8)
SHA = "0123456789abcdef" * 4
PRICES = ("p025", "p16", "p50", "p84", "p975")
NO_KEY = ("no_prereg", "prereg_changed", "code_changed", "frozen_later")


def years(**by: tuple[int, int, int]) -> dict:
    return {name[1:]: {"n": n, "inside68": i68, "inside95": i95} for name, (n, i68, i95) in by.items()}


def tally(by_year: dict, *, block: str, blocks: int, **extra) -> dict:
    total = {key: sum(row[key] for row in by_year.values()) for key in ("n", "inside68", "inside95")}
    body = {"available": True, "reason": None, "block": block, "blocks": blocks, "rows": total["n"], **total, "pending": 0,
            "unscorable": 0, "n_path": total["n"], "stayed68": total["inside68"] // 2, "stayed95": total["inside95"] - 1,
            "since": AS_OF - 700 * DAY, "last": AS_OF - 2 * DAY, "by_year": by_year, "interval68": None, "interval95": None,
            "verdict68": None, "verdict95": None}  # fmt: skip
    body.update(extra)
    return body


def walk(**extra) -> dict:
    """514 rows: 352 inside 68% (68.5%), 484 inside 95% (94.2%); its rows are dated at 00:00 UTC."""
    base = {"since": 283996800, "last": 1797292800, "interval68": [0.651, 0.712], "interval95": [0.921, 0.9449],
            "verdict68": "ok", "verdict95": "narrow"}  # fmt: skip
    base.update(extra)
    return tally(years(y2024=(250, 170, 235), y2025=(252, 173, 237), y2026=(12, 9, 12)), block="year", blocks=3, **base)


def transfer(**extra) -> dict:
    base = {"interval68": [0.55, 0.74], "interval95": [0.88, 1.0], "since": AS_OF - 370 * DAY, "unscorable": 2, "rows": 252}
    base.update(extra)
    return tally(years(y2025=(10, 7, 10), y2026=(240, 158, 230)), block="week", blocks=52, **base)


def forward(by_year: dict | None = None, **extra) -> dict:
    """The log on its way: 24 scored rows (enough for a rate elsewhere) from 5 weeks, one waiting, one lost."""
    base = {"since": AS_OF - 40 * DAY, "gate_met": False, "evaluation": None, "other_versions": 0, "other_prereg": 0, "pending": 1,
            "unscorable": 1, "rows": 26, "n_path": 23, "stayed68": 9, "stayed95": 20, "blocks": 5}  # fmt: skip
    base.update(extra)
    return tally(years(y2026=(24, 15, 22)) if by_year is None else by_year, block="week", **base)


def empty_log() -> dict:
    return forward({}, blocks=0, rows=0, pending=0, unscorable=0, n_path=0, stayed68=0, stayed95=0, since=None, last=None)


def evaluation(**extra) -> dict:
    by_year = years(y2026=(8, 5, 8), y2027=(304, 226, 286))
    body = {"evaluated_at": AS_OF + 400 * DAY, "last_as_of": AS_OF + 398 * DAY, "n": 312, "weeks": 60, "inside68": 231,
            "inside95": 294, "pending": 1, "unscorable": 3, "interval68": [0.695, 0.784], "interval95": [0.912, 0.965],
            "verdict68": "wide", "verdict95": "ok", "by_year": by_year}  # fmt: skip
    body.update(extra)
    return body


def evaluated(e: dict | None, **extra) -> dict:
    """The log past its gate: 320 scored rows from 62 weeks, some of them after the evaluation."""
    base = {"rows": 326, "pending": 2, "unscorable": 4, "n_path": 318, "stayed68": 120, "stayed95": 280, "gate_met": True,
            "evaluation": e, "since": AS_OF, "last": AS_OF + 410 * DAY}  # fmt: skip
    base.update(extra)
    return forward(years(y2026=(8, 5, 8), y2027=(304, 226, 286), y2028=(8, 6, 8)), blocks=62, **base)


def points(horizon: str, width: float) -> list[dict]:
    out = [{"step": 0, "time": AS_OF, **dict.fromkeys(PRICES, ANCHOR)}]
    for k, days in enumerate(LATER[: vd.HORIZONS[horizon]], start=1):
        s = width * k
        out.append({"step": k, "time": AS_OF + days * DAY, "p025": ANCHOR - 4 * s, "p16": ANCHOR - 1.5 * s, "p50": ANCHOR + 0.1 * s,
                    "p84": ANCHOR + 2 * s, "p975": ANCHOR + 5 * s})  # fmt: skip
    return out


def model(horizon: str, lookback: str, **extra) -> dict:
    line = points(horizon, 20.0 if lookback == "all" else 25.0)
    k = vd.HORIZONS[horizon]
    body = {"available": True, "reason": None, "first_date": "1974-12-31" if lookback == "all" else "2016-12-19",
            "last_date": "2026-12-17", "samples": (13026 if lookback == "all" else 2611) - k, "separate": (13025 if lookback == "all" else 2610) // k,
            "points": line, "end": {key: line[-1][key] for key in PRICES},
            "record": {"walk": walk(), "transfer": transfer(), "forward": forward()}}  # fmt: skip
    body.update(extra)
    return body


def no_band(reason: str, **extra) -> dict:
    return {"available": False, "reason": reason, "first_date": None, "last_date": None, "samples": 0, "separate": 0, "points": [],
            "end": None, "record": {"walk": walk(), "transfer": transfer(), "forward": forward()}, **extra}  # fmt: skip


def without(part: dict, *names: str) -> dict:
    return {name: value for name, value in part.items() if name not in names}


def missing(reason: str | None) -> dict:
    return {kind: {"available": False, "reason": reason} for kind in ("walk", "transfer", "forward")}


def answer(status: str = "ready", reason: str | None = None, **changes) -> dict:
    """One answer of the server. Without a band every model says why; without a key no record is there either."""
    live = status in ("ready", "stale")
    keyless = reason in NO_KEY
    horizons = {}
    for name, k in vd.HORIZONS.items():
        models = {lookback: model(name, lookback) if live else no_band(reason or status) for lookback in vd.LOOKBACK_DAYS}
        if keyless:
            for item in models.values():
                item["record"] = missing(reason)
        horizons[name] = {"sessions": k, "end_time": AS_OF + LATER[k - 1] * DAY if live else None,
                          "next_origin": AS_OF + LATER[k - 1] * DAY,
                          "gate": {"min_scored": vd.GATE[name][0], "min_weeks": vd.GATE[name][1]}, "models": models}  # fmt: skip
    body = {
        "feed": {"source": "binance", "symbol": "XAUUSDT", "timeframe": "M15"},
        "model_version": 2, "model": "volcone-daily", "calendar": "New York hours", "status": status, "reason": reason,
        "data": {"source": "investing.com", "symbol": "XAU/USD", "timeframe": "D1", "reason": None, "detail": None, "sha256": SHA,
                 "rows": 14600, "used_rows": 13026, "sunday_rows": 0, "first_date": "1974-12-31", "last_date": "2026-12-17",
                 "first_year": 1975, "age_days": 4, "old": False},
        "as_of": AS_OF if live else None, "anchor": ANCHOR if live else None,
        "opens_at": AS_OF - 5 * 3600 if status == "market_closed" else None,
        "record_file": {"available": not keyless, "reason": reason if keyless else None, "generated_at": None if keyless else AS_OF - 7200,
                        "data_sha256": None if keyless else SHA, "data_last_date": None if keyless else "2026-12-15"},
        "prereg": {"file": pr.FILE, "sha256": None if keyless else "c" * 64, "reason": reason if keyless else None},
        "horizons": horizons,
    }  # fmt: skip
    return put(body, **changes)


def put(body: dict, **changes) -> dict:
    """``body`` with values set at ``a__b__c`` paths; ``D1`` and ``D5`` stand for the horizons, ``Y10`` for 10y."""
    names = {"D1": "1d", "D5": "5d", "Y10": "10y"}
    for path, value in changes.items():
        node = body
        keys = [names.get(key, key) for key in path.split("__")]
        for key in keys[:-1]:
            node = node[key]
        node[keys[-1]] = value
    return body


NO_FILE = {"data__" + key: None for key in ("sha256", "rows", "used_rows", "sunday_rows", "first_date", "last_date", "first_year",
                                            "age_days", "old")}  # fmt: skip

STUB = r"""
FakeNode.prototype.querySelectorAll = function (selector) {
  const m = /^\[([a-z-]+)\]$/.exec(selector);
  return this.all(function (c) { return Boolean(m) && c.getAttribute(m[1]) !== null; });
};
function group(id, attr, values) {
  for (const v of values) { const b = new FakeNode('button'); b.setAttribute(attr, v); b.setAttribute('aria-pressed', 'false'); $(id).appendChild(b); }
}
group('volcone-daily-horizon', 'data-horizon', ['1d', '5d']);
group('volcone-daily-lookback', 'data-lookback', ['all', '10y']);
class AuthError extends Error {}
const state = { offset: 8, leaving: false, source: { name: 'binance', symbol: 'XAUUSDT' } };
const NOW_S = __NOW__;
function estimatedNow() { return NOW_S; }
function nowSeconds() { return NOW_S; }
const stored = __STORED__;
function readStore(key) { return Object.prototype.hasOwnProperty.call(stored, key) ? stored[key] : null; }
function writeStore(key, value) { stored[key] = String(value); }
function sourceFull() { return 'Binance ' + state.source.symbol; }
let screen = 'live';
function screenShown(name) { return screen === name; }
const panels = { candleWall: 0 };
const retried = [];
function retryPanel(job) { retried.push(job === dayCone.job); }
const asked = [];
let answers = [];
function getJSON(url) { asked.push(url); const next = answers.shift(); return next instanceof Error ? Promise.reject(next) : Promise.resolve(next); }
function fail(status) { const e = new Error('HTTP ' + status); e.status = status; e.retryAfter = 5; return e; }
const pause = function () { return new Promise(function (r) { setTimeout(r, 0); }); };
async function load(body) { answers = [body]; dayCone.job.at = 0; dayCone.job.retryAt = 0; pollDayCone(); await pause(); await pause(); return view(); }
function lines(node) { return node.children.map(function (c) { return c.textContent; }); }
function rows(id) {
  return $(id).children.map(function (tr) {
    return tr.children.map(function (c) { return c.children.length ? lines(c).join(' | ') : c.textContent; });
  });
}
function view() {
  const note = $('volcone-daily-note');
  return {
    sub: $('volcone-daily-sub').textContent, switches: !$('volcone-daily-controls').hidden, stale: $('volcone-daily-body').classList.contains('is-stale'),
    note: note.hidden ? null : lines(note), classes: note.children.map(function (c) { return c.className; }),
    buttons: note.all(function (n) { return n.tagName === 'BUTTON'; }).map(function (b) { return b.textContent; }),
    band: !$('volcone-daily-band').hidden, plots: $('volcone-daily-plot').children.length, edges: rows('volcone-daily-edges'),
    median: $('volcone-daily-median').textContent, source: lines($('volcone-daily-lines')),
    record: !$('volcone-daily-record').hidden, rows: rows('volcone-daily-rows'), lines: lines($('volcone-daily-record-lines')),
    fold: !$('volcone-daily-years').hidden, years: rows('volcone-daily-year-rows'),
    pressed: ['volcone-daily-horizon', 'volcone-daily-lookback'].map(function (id) {
      return $(id).children.map(function (b) { return b.getAttribute('aria-pressed'); });
    }),
    all: ['sub', 'note', 'plot', 'edges', 'median', 'lines', 'rows', 'record-lines', 'year-rows'].map(function (id) {
      const node = $('volcone-daily-' + id);
      return node.textContent + node.all(function (n) { return n.getAttribute('aria-label') !== null; }).map(function (n) { return n.getAttribute('aria-label'); }).join(' ');
    }).join('\n'),
  };
}
"""


def script(body: str, stored: dict | None = None) -> str:
    return (
        FAKE_DOM
        + STUB.replace("__NOW__", str(NOW_S)).replace("__STORED__", json.dumps(stored or {}))
        + js_parts("MINUS", "DASH", "REQUEST_TIMEOUT_MS", "SVG_NS", "CIRCLE", "ICONS", "PANEL_FAIL_PAUSE_MS", "PANEL_RETRY_MIN_MS",
                   "PANEL_RETRY_MAX_MS", "PANEL_AFTER_CLOSE_MS", "COLOR", "WEEKDAYS")
        + js_parts("pad2", "shifted", "fmtClock", "fmtDay", "dayIndex", "fmtStamp", "fmtDateTime", "fmtDate", "fmtSigned", "fmtCount",
                   "fmtPrice", "tzText", "el", "icon", "cell", "show", "setText", "storedChoice", "panelFailure", "panelErrorText",
                   "panelErrorNode", "staleWords", "staleNode", "runPanelJob", "panelDue")
        + js_parts(*VOLCONE_PARTS)
        + js_parts(*DAYCONE_PARTS)
        + "(async function () {\n  const out = {};\n" + body + "  process.stdout.write(JSON.stringify(out));\n})();\n"
    )  # fmt: skip


def run(tmp_path, name: str, body: str, stored: dict | None = None):
    return run_node(tmp_path, name, script(body, stored))


def views(tmp_path, name: str, bodies: dict[str, dict]) -> dict[str, dict]:
    """Each answer loaded in turn; what the card then shows."""
    return run(tmp_path, name, (
        f"  const bodies = {json.dumps(bodies)};\n"
        "  for (const name of Object.keys(bodies)) { out[name] = await load(bodies[name]); }\n"
    ))


def block() -> str:
    start = APP.index("  // ----- «Хэлбэлзлийн хүрээ · Урт хугацаа» (GET /api/vol-cone-daily")
    return APP[start:APP.index("  // ----- «Хэлбэлзлийн хүрээ» (GET /api/vol-cone,", start)]


def code() -> str:
    """The script's block without its comments."""
    return re.sub(r"(?m)(?<=[\s;,{])// .*$", "", re.sub(r"/\*.*?\*/", "", block(), flags=re.S))


def markup() -> str:
    start = PAGE.index('<section id="volcone-daily"')
    return PAGE[start:PAGE.index("</section>", start)]


# ---------------------------------------------------------------- the card in the page


def test_the_card_sits_right_after_version_1s_with_its_two_switches():
    section = TREE.by_id("volcone-daily")
    assert section["tag"] == "section" and TREE.screen_of("volcone-daily") == "live"
    assert {"card", "panel", "volcone-card"} <= set(section["attrs"]["class"].split())
    assert section["attrs"]["aria-labelledby"] == "volcone-daily-title"
    assert TREE.by_id("volcone-daily-title")["text"].strip() == "Хэлбэлзлийн хүрээ · Урт хугацаа"
    lower = section["parents"][-1]
    children = [n for n in TREE.nodes if n["parents"] and n["parents"][-1] is lower]
    assert lower["attrs"].get("class") == "live-lower" and [n["attrs"].get("id") for n in children[-3:]] == ["volcone", "volcone-now", "volcone-daily"]
    for ident, attr, label, options in (
        ("volcone-daily-horizon", "data-horizon", "Хугацаа", [("1d", "1 арилжааны өдөр", "true"), ("5d", "5 арилжааны өдөр", "false")]),
        ("volcone-daily-lookback", "data-lookback", "Түүх", [("all", "Бүх түүх", "true"), ("10y", "Сүүлийн 10 жил", "false")]),
    ):
        group = TREE.by_id(ident)
        assert group["attrs"]["role"] == "group" and group["attrs"]["aria-labelledby"] == ident + "-label"
        assert TREE.by_id(ident + "-label")["text"].strip() == label and section in group["parents"]
        buttons = [n for n in TREE.nodes if group in n["parents"] and n["tag"] == "button"]
        assert [(b["attrs"][attr], b["text"].strip(), b["attrs"]["aria-pressed"]) for b in buttons] == options
        assert all(b["attrs"]["type"] == "button" for b in buttons)


def test_a_switchs_name_and_its_buttons_go_to_the_next_line_together():
    for card, controls in (("volcone", None), ("volcone-daily", "volcone-daily-controls")):
        for name in ("horizon", "lookback"):
            label, group = (TREE.by_id(f"{card}-{name}{end}") for end in ("-label", ""))
            box = group["parents"][-1]
            assert label["parents"][-1] is box and box["attrs"]["class"] == "volcone-control", (card, name)
            assert "volcone-controls" in box["parents"][-1]["attrs"]["class"].split()
            assert box["parents"][-1]["attrs"].get("id") == controls
    rule = CSS.replace("\r\n", "\n").split("\n.volcone-control {\n")[1].split("}")[0]
    assert "display: inline-flex;" in rule and "flex-wrap: wrap;" in rule


def test_the_regions_and_the_folds_are_fixed_in_the_page_and_start_empty():
    section = TREE.by_id("volcone-daily")
    for ident in ("sub", "controls", "body", "note", "band", "plot", "edges", "median", "lines", "record", "rows", "record-lines", "years",
                  "year-rows", "rule", "help"):
        assert section in TREE.by_id("volcone-daily-" + ident)["parents"], ident
    assert "Ачаалж байна" in TREE.by_id("volcone-daily-note")["text"]
    for ident in ("controls", "band", "record", "years"):
        assert "hidden" in TREE.by_id("volcone-daily-" + ident)["attrs"], ident
    for ident in ("edges", "rows", "year-rows", "median", "plot", "lines", "record-lines"):
        assert TREE.by_id("volcone-daily-" + ident)["text"].strip() == "", ident
    # Every table is a named region of its own that the keyboard can scroll, and stays the same node across refreshes.
    wraps = [n for n in TREE.nodes if section in n["parents"] and "table-wrap" in n["attrs"].get("class", "").split()]
    assert len(wraps) == 3
    for wrap in wraps:
        assert wrap["attrs"]["role"] == "region" and wrap["attrs"]["tabindex"] == "0" and wrap["attrs"]["aria-label"]
    assert "table-wrap" not in block() and "tabIndex" not in block() and "el('details'" not in block()
    for ident in ("years", "help"):
        fold = TREE.by_id("volcone-daily-" + ident)
        assert fold["tag"] == "details" and "open" not in fold["attrs"] and "help-details" in fold["attrs"]["class"].split()
    heads = [n for n in TREE.nodes if section in n["parents"] and n["tag"] == "th"]
    assert len(heads) == 9 and all(n["attrs"]["scope"] == "col" and n["attrs"]["title"] for n in heads)


def test_the_fixed_words_say_what_the_band_is_and_is_not():
    text = markup()
    rule = TREE.by_id("volcone-daily-rule")["text"]
    assert rule.strip().startswith("Хүрээ нь зорилт биш, дохио биш, зөвлөгөө биш.") and "Ирээдүйд мөн тийм байна гэсэн амлалт биш" in rule
    # What lay inside are the changes in percent, not the closes themselves: the prices of 50 years ago lie far below any band.
    assert "100 үеийн 68-д нь ханшийн хувийн өөрчлөлт энэ хүрээний доод, дээд хувийн хооронд байсан" in rule and "100 хаалтын" not in rule
    # In sight in every state, so it points to no record as if one were there (none is before the back-test has run).
    # Changed on purpose (2026-12-24): the owner has frozen the pre-registration, so the words "after it is approved" are gone.
    assert "бодитоор хэд нь багтсаныг энэ картын бүртгэлийн хүснэгт харуулна." in rule
    assert "дээрх бүртгэл" not in rule
    assert "Ханш хүрээний захад хүрнэ гэсэн үг биш; хүрээнээс гарч ч болно." in rule
    outside = text[:text.index('<details id="volcone-daily-help"')]
    fixed = ("Энэ хүрээ одоогийн хэлбэлзлийг мэддэггүй, өргөн нь түүнийг дагаж өөрчлөгддөггүй: хөдөлгөөн ихтэй үед хэтэрхий нарийн, "
             "тайван үед хэтэрхий өргөн байна.")  # fmt: skip
    for words in (fixed, "Дээрх «Хэлбэлзлийн хүрээ»-ээс тусдаа загвар, тусдаа бүртгэл: тоог нь нийлүүлж уншихгүй.",
                  "Үнийн ард бичсэн хувь нь суурь үнээс зөрөх зай.", "доллароор нь биш, хувиар нь харьцуулна",
                  "Энэ хүрээг MT5-ын үнэ дээр шалгаагүй.", "өндрийн хуваарь ижил тул зурвасуудыг хооронд нь шууд харьцуулж болно.",
                  "бүдэг нь 95%, тод нь 68%, хөндлөн зураас нь төв. Цэг нь суурь үнэ."):
        assert words in outside, words  # in sight, not in the fold
    assert "- " + fixed in ev._limits()  # the back-test's report says the same
    assert "MT5-ын үнэдээ" not in text  # the percents are not an order to carry the band over to another price
    # «хаалт» is a candle's close on this card, never a bracket.
    assert not re.search("хаалтан ?(?:дотор|доторх) (?:суурь|хувь)", text, re.IGNORECASE) and text.count("ард нь суурь үнээс зөрөх хувь") == 2
    years_fold = TREE.by_id("volcone-daily-years")
    single = "Нэг жилийн тоо бол дүгнэлт биш: зөв хүрээнд ч ганц жилийн хувь 68% эсвэл 95%-иас хол байх нь энгийн үзэгдэл."
    assert single in years_fold["text"] and years_fold["text"].index(single) < years_fold["text"].index("68% хүрээ")
    folded = TREE.by_id("volcone-daily-help")["text"]
    assert folded.strip().startswith("Энэ юу гэсэн үг вэ?")
    for words in ("энэ эх үүсвэрийн одоогийн үнэд тавьсан. Файлын үнийн түвшинг ашиглаагүй.", "зөрүү нь шууд бүртгэлд тусна.",
                  "4 цагийн хүрээг өдрийн хаалтаас тооцох боломжгүй.",
                  "Давхцахгүй гэдэг нь бие даасан гэсэн үг биш: их хөдөлгөөнүүд бөөгнөрдөг тул жинхэнэ мэдээлэл үүнээс бага.",
                  "Бүх хүрээ зөв байсан ч найман дүгнэлтийн ядаж нэг нь нарийн эсвэл өргөн гарах нь зохиомол өгөгдөл дээр 21–39% байв.",
                  "«Ялгаа илрээгүй» гэдэг нь хүрээ зөв гэж батлагдсан гэсэн үг биш.", "аль нь ч илүү гэсэн зөвлөмж биш",
                  # The two terms a reader meets first, the level of the intervals, and both reasons for a test without a verdict.
                  "Урьдчилсан бүртгэл: юуг, ямар дүрмээр шалгахаа дүнг харахаас өмнө бичиж баталсан баримт.",
                  "Spot: алтыг шууд худалдах, худалдан авах ханш (XAU/USD).",
                  "(95%-ийн итгэлцлийн завсар; «95% хүрээ»-тэй андуурч болохгүй)",
                  "Тооцоог урьдчилсан бүртгэл батлагдсаны дараа хийдэг, харин зөвхөн батлагдахаас өмнө дууссан үеийг оруулдаг.",
                  "өмнөх загвар эдгээр лаан дээр ямар гарсныг урьд нь харсан, мөн зах зээлийн нэг л үеийг хамардаг тул дүгнэлт өгөхгүй."):
        assert words in folded, words
    assert "өмнөх хугацаанд тооцсон" not in folded  # it is worked out after the freeze, on windows that ended before it


def test_the_help_names_the_right_day_for_a_band_that_starts_early_on_a_friday():
    """Every weekday and hour the fold names, worked out again with the core's calendar, in winter and in US summer time."""
    text = TREE.by_id("volcone-daily-help")["text"]
    for words in ("Улаанбаатарын цагаар Баасан гарагийн 12:00 цагт эхэлсэн 1 арилжааны өдрийн хүрээ Даваа гарагийн 12:00 цагт дуусна",
                  "Арилжааны өдөр Нью-Йоркийн 18:00 цагт (Улаанбаатарт өглөөний 07:00, АНУ-ын зуны цагаар 06:00) солигддог.",
                  "Баасан гарагийн өглөө эрт эхэлсэн 1 арилжааны өдрийн хүрээ Бямба гарагт, Бямба гарагийн өглөө эрт эхэлсэн нь Мягмар гарагт "
                  "дуусна"):
        assert words in text, words
    names = ("Даваа", "Мягмар", "Лхагва", "Пүрэв", "Баасан", "Бямба", "Ням")

    def end(year: int, month: int, day: int, hour: int) -> tuple[str, int]:
        moment = datetime.fromtimestamp(vd.end_time(int(datetime(year, month, day, hour, tzinfo=LOCAL).timestamp()), 1), LOCAL)
        return names[moment.weekday()], moment.hour

    for friday, turns in ((datetime(2027, 1, 8), 7), (datetime(2027, 7, 16), 6)):
        day = (friday.year, friday.month, friday.day)
        assert friday.weekday() == 4 and end(*day, 12) == ("Даваа", 12)
        assert [end(*day, hour) for hour in (0, turns - 1, turns)] == [("Бямба", 0), ("Бямба", turns - 1), ("Даваа", turns)]
        assert end(day[0], day[1], day[2] + 1, 0) == ("Мягмар", 0)


def test_no_forbidden_word_and_no_figure_of_a_record_is_typed():
    assert "сигнал" not in block().casefold()
    for text in (markup(), code()):
        assert "сигнал" not in text.casefold()
        # A horizon is a number of trading days, never a number of hours or calendar days.
        assert not re.search(r"\b(?:24|72|120)\s*цаг|\b7\s*хоног|\b1\s*хоног", text)
        assert set(re.findall(r"(\d+(?:\.\d+)?)%", text)) <= {"68", "95", "39"}
        assert not re.search(r"\d\s*/\s*\d", text) and "100–100" not in text
    assert "39%" in markup() and "39%" not in code()  # the simulated share of the pre-registration, in the fold
    assert not re.search(r"\b(?:300|150|52|45)\b", code())  # the gates and the file's age are the server's numbers


def test_the_script_writes_text_only_and_the_styles_use_the_pages_variables():
    text = block()
    for banned in ("innerHTML", "insertAdjacentHTML", "outerHTML", ".style", "setAttribute('style'", "notify", "document.title",
                   "createSeriesMarkers", "state.snap", "state.tick", "panels.", "rangeCone", "volcone.job", "renderVolCone("):
        assert banned not in text, banned
    assert not re.search(r"\bchart\.[A-Za-z]", text) and not re.search(r"#[0-9a-fA-F]{6}\b", text)
    assert "style=" not in markup() and "<script" not in markup() and "onclick" not in markup()
    css = CSS.replace("\r\n", "\n")
    rules = css[css.index("/* «Хэлбэлзлийн хүрээ · Урт хугацаа»"):css.index("/* ---------- «Таамаг»")]
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", rules) and "rgba(" not in rules
    assert ".daycone-pair {" in rules and "minmax(min(300px, 100%), 1fr)" in rules and "white-space: normal;" in rules
    # The rule paragraph is in the text colour, and an old band dims its shapes only: words and prices stay easy to read.
    shared = css[css.index(".volcone-rule {"):css.index("/* «Хэлбэлзлийн хүрээ · Урт хугацаа»")]
    assert "color: var(--text);" in shared.split("}")[0]
    assert ".volcone-body.is-stale .volcone-plot svg > :not(text) {\n  opacity: 0.7;\n}" in shared
    assert shared.count("opacity") == 1 and "opacity" not in rules
    assert "#volcone-daily-years .panel-note {\n  color: var(--muted);\n}" in rules


def test_the_card_is_wired_and_polled():
    wire = js_part("wirePanels")
    assert "on('volcone-daily-horizon', 'click', function (event) {" in wire
    assert "on('volcone-daily-lookback', 'click', function (event) {" in wire
    assert "chooseDayConeHorizon(button.getAttribute('data-horizon'));" in wire
    assert "chooseDayConeLookback(button.getAttribute('data-lookback'));" in wire and "safe(renderDayCone);" in wire
    assert "    pollVolCone();\n    pollDayCone();\n" in js_part("panelTick").replace("\r\n", "\n")
    poll = js_part("pollDayCone")
    assert "runPanelJob(job, '/api/vol-cone-daily', function (body) {" in poll and "job.data = readDayCone(body);" in poll
    assert "screenShown('live')" in poll and "panelDue(job, DAYCONE_EVERY_MS)" in poll and "const DAYCONE_EVERY_MS = 60000;" in APP
    # The nominal shares, the horizons and the histories are the core's.
    assert "const DAYCONE_HORIZONS = { '1d': 1, '5d': 5 };" in APP and vd.HORIZONS == {"1d": 1, "5d": 5}
    assert "const DAYCONE_LOOKBACKS = ['all', '10y'];" in APP and list(vd.LOOKBACK_DAYS) == ["all", "10y"]
    assert "'68': ['p16', 'p84', 0.68], '95': ['p025', 'p975', 0.95]" in APP
    assert vd.BANDS == {"68": ("p16", "p84"), "95": ("p025", "p975")} and vd.NOMINAL == {"68": 0.68, "95": 0.95}


# ---------------------------------------------------------------- the answer's shape


def broken_answers() -> dict[str, dict]:
    """One thing wrong in each."""
    m, f = "horizons__D5__models__all__", "horizons__D1__models__Y10__record__forward__"
    w, t = "horizons__D1__models__all__record__walk__", "horizons__D1__models__all__record__transfer__"
    past = {"horizons__D1__models__all__record__forward": evaluated(evaluation())}
    e = "horizons__D1__models__all__record__forward__evaluation__"
    out = {
        "source": answer(feed__source="twelvedata"), "symbol": answer(feed__symbol="XAUUSD"), "timeframe": answer(feed__timeframe="H1"),
        "status": answer(status="later"), "version": answer(model_version=1), "model": answer(model="volcone"),
        "calendar": answer(calendar=None), "ready with a reason": put(answer(), reason="feed_late"),
        "stale without a reason": answer("stale"), "unavailable without a reason": answer("unavailable"),
        "closed with a reason": put(answer("market_closed"), reason="feed_down"), "reason not text": answer("unavailable", 7),
        "as_of off the quarter": answer(as_of=AS_OF + 60), "no anchor": answer(anchor=None), "anchor zero": answer(anchor=0),
        "anchor without a band": put(answer("market_closed"), anchor=ANCHOR), "as_of without a band": put(answer("market_closed"), as_of=AS_OF),
        "opens_at while open": answer(opens_at=AS_OF), "opens_at text": put(answer("market_closed"), opens_at="Monday"),
        "band without a key": answer(prereg__sha256=None),
        "band without a key, its records gone": answer(prereg__sha256=None, **{
            f"horizons__{h}__models__{x}__record": missing("no_prereg") for h in ("D1", "D5") for x in ("all", "Y10")}),
        "key and a reason": answer(prereg__reason="no_prereg"),
        "key not a hash": answer(prereg__sha256="yes"), "record file": answer(record_file__available=None),
        "record file time": answer(record_file__generated_at="today"),
        "file text": answer(data__rows="14600"), "file date": answer(data__last_date="12/17/2026"), "file age": answer(data__age_days=-1),
        "file old": answer(data__old="no"), "file timeframe": answer(data__timeframe="H1"), "band without a file": answer(data__sha256=None),
        "band without a first year": answer(data__first_year=None),
        "one horizon": put(answer(), horizons={"1d": answer()["horizons"]["1d"]}),
        "a third horizon": put(answer(), horizons={**answer()["horizons"], "4h": answer()["horizons"]["1d"]}),
        "sessions": answer(horizons__D5__sessions=7), "no gate": answer(horizons__D1__gate=None),
        "gate zero": answer(horizons__D1__gate__min_scored=0), "gate weeks": answer(horizons__D1__gate__min_weeks=None),
        "next origin": answer(horizons__D1__next_origin="soon"), "end missing": answer(horizons__D5__end_time=None),
        "end too early": answer(horizons__D5__end_time=AS_OF + 4 * DAY),
        "end without a band": put(answer("market_closed"), horizons__D1__end_time=AS_OF + DAY),
        "one history": put(answer(), horizons__D1__models={"all": model("1d", "all")}),
        "band while closed": put(answer("market_closed"), horizons__D1__models__all=model("1d", "all")),
        "no availability": answer(**{m + "available": None}), "a band with a reason": answer(**{m + "reason": "stale"}),
        "samples": answer(**{m + "samples": -1}), "no samples": answer(**{m + "samples": 0}), "separate": answer(**{m + "separate": 2.5}),
        "dates turned": answer(**{m + "first_date": "2026-12-18"}), "a date missing": answer(**{m + "last_date": None}),
        "no band without a reason": answer(**{m[:-2]: no_band("")}),
        "points without a band": answer(**{m[:-2]: no_band("too_few_separate", points=points("5d", 1.0))}),
        "end without points": answer(**{m[:-2]: no_band("too_few_separate", end=points("5d", 1.0)[1])}),
        "no band at all": put(answer(), **{f"horizons__{h}__models__{x}": no_band("history_too_short") for h in ("D1", "D5") for x in ("all", "Y10")}),
        "a record missing": answer(**{m + "record": {"walk": walk(), "transfer": transfer()}}),
        "a record of nothing": answer(**{m + "record": None}), "record availability": answer(**{f + "available": "yes"}),
        "record reason": answer(**{m + "record__walk": {"available": False, "reason": 3}}),
        "record with a reason": answer(**{w + "reason": "no_record"}), "walk by week": answer(**{w + "block": "week"}),
        "log by year": answer(**{f + "block": "year"}), "rows do not add up": answer(**{f + "rows": 27}),
        "more 68 than 95": answer(**{w + "inside68": 485}), "more inside than rows": answer(**{w + "inside95": 515}),
        "stayed more than closed": answer(**{f + "stayed68": 16}), "stayed order": answer(**{f + "stayed95": 8}),
        "paths": answer(**{f + "n_path": 25}), "a count missing": answer(**{w + "pending": None}), "a count of text": answer(**{t + "n": "250"}),
        "blocks": answer(**{t + "blocks": 251}), "no blocks": answer(**{t + "blocks": 0}),
        "years do not add up": answer(**{w + "by_year": years(y2024=(250, 170, 235), y2025=(252, 173, 237), y2026=(12, 8, 12))}),
        "a year of text": answer(**{w + "by_year": years(y2024=(250, 170, 235), y2025=(252, 173, 237), y26=(12, 9, 12))}),
        "since after last": answer(**{w + "since": 1797292801}), "no since": answer(**{f + "since": None}),
        "interval turned": answer(**{w + "interval68": [0.712, 0.651]}), "interval above 1": answer(**{t + "interval95": [0.9, 1.01]}),
        "interval below 0": answer(**{t + "interval68": [-0.1, 0.7]}), "interval of three": answer(**{t + "interval68": [0.5, 0.6, 0.7]}),
        "transfer interval left out": answer(**{t[:-2]: without(transfer(), "interval68")}),
        "both transfer intervals left out": answer(**{t[:-2]: without(transfer(), "interval68", "interval95")}),
        "walk without an interval": answer(**{w + "interval95": None, w + "verdict95": None}),
        "verdict against its interval": answer(**{w + "verdict95": "ok"}), "verdict wide": answer(**{w + "verdict68": "wide"}),
        "a new verdict": answer(**{w + "verdict68": "confirmed"}), "transfer with a verdict": answer(**{t + "verdict68": "ok"}),
        "log with an interval": answer(**{f + "interval68": [0.5, 0.7]}), "log with a verdict": answer(**{f + "verdict95": "ok"}),
        "gate not reached": answer(**{f + "gate_met": True}), "gate not said": answer(**{f + "gate_met": None}),
        "other rows": answer(**{f + "other_prereg": None}),
        "evaluation before the gate": answer(**{f + "evaluation": evaluation()}),
        "gate passed in silence": answer(**{**past, "horizons__D1__models__all__record__forward__gate_met": False}),
        "evaluation below the gate": answer(**past, **{e + "n": 299}), "evaluation of few weeks": answer(**past, **{e + "weeks": 51}),
        "evaluation of more rows than the log": answer(**{"horizons__D1__models__all__record__forward": evaluated(
            evaluation(n=321, inside68=240, by_year=years(y2027=(321, 240, 294))))}),
        "evaluation interval": answer(**past, **{e + "interval68": None}), "evaluation verdict": answer(**past, **{e + "verdict68": "ok"}),
        "evaluation years": answer(**past, **{e + "by_year": {}}), "evaluation time": answer(**past, **{e + "evaluated_at": AS_OF}),
        "keyless with a record": put(answer("unavailable", "no_prereg"), horizons__D1__models__all__record__walk=walk()),
    }  # fmt: skip
    for name, change in (
        ("a point missing", lambda p: p.pop()), ("a step", lambda p: p[3].update(step=4)),
        ("a time between days", lambda p: p[2].update(time=p[2]["time"] + 900)), ("times turned", lambda p: p[2].update(time=AS_OF + DAY)),
        ("the first price", lambda p: p[0].update(p975=ANCHOR + 1)), ("a price order", lambda p: p[3].update(p16=p[3]["p50"] + 1)),
        ("a price below 0", lambda p: p[3].update(p025=-1)), ("a price of text", lambda p: p[3].update(p84="4000")),
        ("the end", lambda p: p[5].update(p84=p[5]["p84"] + 1)), ("the end's time", lambda p: p[5].update(time=p[5]["time"] + DAY)),
    ):
        body = answer()
        change(body["horizons"]["5d"]["models"]["10y"]["points"])
        out[name] = body
    return out


def test_an_answer_of_another_shape_is_refused_in_node(tmp_path):
    broken = broken_answers()
    good = {
        "ready": answer(), "stale": answer("stale", "feed_late"), "closed": answer("market_closed"),
        "closed, no opening known": put(answer("market_closed"), opens_at=None),
        "warming up": answer("warming_up"), "no key": answer("unavailable", "no_prereg"), "a new reason": answer("unavailable", "moon_phase"),
        "no file": put(answer("unavailable", "no_file"), **NO_FILE, data__reason="no_file"),
        "before the first check": put(answer("warming_up"), **NO_FILE, prereg__sha256=None, record_file__available=False,
                                      **{f"horizons__{h}__models__{x}__record": missing(None) for h in ("D1", "D5") for x in ("all", "Y10")}),
        "one history without a band": answer(horizons__D5__models__Y10=no_band("too_few_separate", separate=120, first_date="2024-01-02",
                                                                              last_date="2026-12-17")),
        "evaluated": answer(horizons__D1__models__all__record__forward=evaluated(evaluation())),
        "an empty log": answer(horizons__D1__models__all__record__forward=empty_log()),
        "a file too old": answer("unavailable", "file_expired", data__age_days=None, data__old=True),
        "a transfer without intervals": answer(horizons__D1__models__all__record__transfer=transfer(interval68=None, interval95=None)),
    }  # fmt: skip
    got = run(tmp_path, "daycone_read.js", (
        f"  const good = {json.dumps(good)};\n  const broken = {json.dumps(broken)};\n"
        "  const why = function (body) { try { return readDayCone(body) === body ? 'taken' : 'changed'; } catch (e) { return e.message; } };\n"
        "  out.good = {}; for (const name of Object.keys(good)) { out.good[name] = why(good[name]); }\n"
        "  out.broken = {}; for (const name of Object.keys(broken)) { out.broken[name] = why(broken[name]); }\n"
        "  out.odd = [null, [], 'x', 3, {}, { feed: null }].map(why);\n"
        "  state.source.symbol = 'XAUUSD'; out.moved = why(good.ready);\n"
        "  state.source.symbol = 'XAUUSDT'; out.shown = await load(broken['a price order']);\n"
    ))
    assert got["good"] == dict.fromkeys(good, "taken")
    assert {name: why for name, why in got["broken"].items() if not why.startswith("day cone: ")} == {}
    assert all(why.startswith("day cone: ") for why in got["odd"]) and got["moved"] == "day cone: another feed"
    # A refused answer is a failure with a way to try again, never an empty or a half-drawn card.
    shown = got["shown"]
    assert shown["note"] == ["Урт хугацааны хүрээг авч чадсангүй. Серверийн хариуг уншиж чадсангүй. Автоматаар дахин оролдоно.Дахин оролдох"]
    assert not shown["band"] and not shown["record"] and shown["buttons"] == ["Дахин оролдох"]


def test_the_real_services_answers_are_taken_in_node(tmp_path, truth, walk_record):  # noqa: F811
    """The service with a fake clock, feed and interlock, over an invented file: each of its states is accepted."""
    def said(name: str, change=lambda world: None) -> dict:
        world = World(tmp_path / name.replace(" ", "_"), truth)
        change(world)
        svc = world.service()
        try:
            return json.loads(json.dumps(svc.block(), allow_nan=False))
        finally:
            svc.close()

    def with_record(world: World) -> None:
        rows = vd.tally([{"as_of": world.now // DAY * DAY - 7 * DAY * i, "status": "scored", "inside68": i % 3 > 0, "inside95": True,
                          "path_complete": True, "stayed68": False, "stayed95": True} for i in range(1, 31)], block="week")  # fmt: skip
        body = copy.deepcopy(walk_record)
        body["transfer"] = {"source": "binance", "symbol": "XAUUSDT", "timeframe": "M15"}
        body["generated_at"] = int(world.now) - 900
        for models in body["series"].values():
            for item in models.values():
                item["transfer"] = json.loads(json.dumps(rows))
        world.record.write_text(json.dumps(body), encoding="utf-8")

    def with_a_hole(world: World) -> None:
        """A record file edited by hand: the core's check takes it, but one of its counts is gone."""
        with_record(world)
        body = json.loads(world.record.read_text(encoding="utf-8"))
        del body["series"]["5d"]["10y"]["walk"]["pending"]
        assert vd.check_record(body, prereg=world.prereg[0]) is None
        world.record.write_text(json.dumps(body), encoding="utf-8")

    def saturday(world: World) -> None:
        world.move(truth, world.now + 3 * DAY)
        with_record(world)

    bodies = {
        "ready": said("ready"), "record": said("record", with_record), "no key": said("no key", lambda w: setattr(w, "prereg", (None, "no_prereg"))),
        "later": said("later", lambda w: setattr(w, "prereg", (None, "frozen_later"))), "late": said("late", lambda w: setattr(w, "status", "late")),
        "no file": said("no file", lambda w: w.file.unlink()), "bad file": said("bad file", lambda w: w.file.write_bytes(b"Date;Price\n")),
        "closed": said("closed", saturday), "starting": said("starting", lambda w: (setattr(w, "frame", None), setattr(w, "status", "starting"))),
        "down": said("down", lambda w: (setattr(w, "frame", None), setattr(w, "status", "down"))), "hole": said("hole", with_a_hole),
    }  # fmt: skip
    broken = World(tmp_path / "broken", truth).service()
    broken._block = None  # an error in the answer itself
    bodies["failed"] = json.loads(json.dumps(broken.block(), allow_nan=False))
    assert {name: (body["status"], body["reason"]) for name, body in bodies.items()} == {
        "ready": ("ready", None), "record": ("ready", None), "no key": ("unavailable", "no_prereg"), "later": ("unavailable", "frozen_later"),
        "late": ("stale", "feed_late"), "no file": ("unavailable", "no_file"), "bad file": ("unavailable", "invalid_file"),
        "closed": ("market_closed", None), "starting": ("warming_up", None), "down": ("unavailable", "feed_down"),
        "failed": ("unavailable", "failed"), "hole": ("ready", None)}  # fmt: skip
    got = views(tmp_path, "daycone_service.js", bodies)
    for name, seen in got.items():
        assert seen["buttons"] == [], (name, seen["note"])  # no error line: the answer was taken
        assert seen["band"] is (name in ("ready", "record", "late", "hole")) and seen["record"] is (name not in ("no key", "later", "failed")), name
    counts = walk_record["series"]["1d"]["all"]["walk"]
    first = got["record"]["rows"][0]
    assert first[0] == "Түүхэн шалгалт (spot өдрийн)"
    assert first[1].startswith(f"{counts['inside68']:,} / {counts['n']:,} ({100 * counts['inside68'] / counts['n']:.1f}%) | завсар ")
    assert got["record"]["rows"][1][2] == "30 / 30 (100.0%) | бүх мөр дотор хаагдсан тул завсар гараагүй: баталгаа биш"
    # A record that cannot be served costs its two rows, never the band.
    assert [row[1] for row in got["hole"]["rows"][:2]] == ["Түүхэн шалгалтын бүртгэлийг уншиж чадсангүй."] * 2
    assert got["closed"]["rows"][:2] == got["record"]["rows"][:2] and len(got["closed"]["years"]) == len(counts["by_year"])


# ---------------------------------------------------------------- the band


def test_the_band_its_percents_and_where_it_comes_from_in_node(tmp_path):
    got = run(tmp_path, "daycone_band.js", (
        f"  out.day = await load({json.dumps(answer())});\n"
        "  chooseDayConeHorizon('5d'); out.week = view(); chooseDayConeLookback('10y'); out.ten = view(); out.asked = asked.length;\n"
    ))
    day, week, ten = got["day"], got["week"], got["ten"]
    # By hand: anchor 4000, 1 day of `all` is 4000 - 30 / + 40 (68%) and - 80 / + 100 (95%).
    assert day["edges"] == [["68%", "3970.00 (−0.75%)", "4040.00 (+1.00%)"], ["95%", "3920.00 (−2.00%)", "4100.00 (+2.50%)"]]
    assert day["median"] == "Төв (медиан) 4002.00 (+0.05%): түүхэн өөрчлөлтүүдийн дунд утга, таамаг биш."
    assert week["edges"] == [["68%", "3850.00 (−3.75%)", "4200.00 (+5.00%)"], ["95%", "3600.00 (−10.00%)", "4500.00 (+12.50%)"]]
    assert ten["edges"][0] == ["68%", "3812.50 (−4.69%)", "4250.00 (+6.25%)"]
    assert day["source"] == [
        "Түүх: Investing.com, XAU/USD spot, өдрийн хаалт, 1974.12.31 – 2026.12.17. Суурь үнэ: Binance XAUUSDT M15 хаалт "
        "2026.12.21 12:00 (Даваа) · 4000.00. Төгсөх: 2026.12.22 12:00 (Мягмар) UTC+8.",
        "13,025 түүхэн өөрчлөлт · давхцахгүй 13,025 үе (бие даасан гэсэн үг биш)."]  # fmt: skip
    assert "2016.12.19 – 2026.12.17" in ten["source"][0] and "Төгсөх: 2026.12.29 12:00 (Мягмар) UTC+8." in ten["source"][0]
    assert ten["source"][1] == "2,606 түүхэн өөрчлөлт · давхцахгүй 522 үе (бие даасан гэсэн үг биш)."
    assert [v["sub"] for v in (day, week, ten)] == ["Урт хугацаа (spot өдрийн, 1975 оноос)", "Урт хугацаа (spot өдрийн, 1975 оноос)",
                                                    "Урт хугацаа (spot өдрийн, сүүлийн 10 жил)"]  # fmt: skip
    for seen in (day, week, ten):
        assert seen["note"] is None and seen["band"] and seen["record"] and seen["plots"] == 1 and not seen["stale"]
    assert got["asked"] == 1


def test_the_plot_has_one_bar_for_each_trading_day_and_nothing_joins_them_in_node(tmp_path):
    got = run(tmp_path, "daycone_plot.js", (
        f"  const body = {json.dumps(answer())};\n"
        "  const draw = function (h, l) {\n"
        "    const host = new FakeNode('div'); renderDayConePlot(host, body, body.horizons[h].models[l]); const svg = host.children[0];\n"
        "    const at = function (n, keys) { const o = {}; for (const k of keys) { o[k] = Number(n.getAttribute(k)); } return o; };\n"
        "    const of = function (tag) { return svg.all(function (n) { return n.tagName === tag; }); };\n"
        "    return { count: host.children.length, box: svg.getAttribute('viewBox'), role: svg.getAttribute('role'), label: svg.getAttribute('aria-label'),\n"
        "      tags: svg.all(function () { return true; }).map(function (n) { return n.tagName; }),\n"
        "      dots: of('CIRCLE').map(function (n) { return at(n, ['cx', 'cy']); }),\n"
        "      hidden: of('G').map(function (n) { return n.getAttribute('aria-hidden'); }),\n"
        "      bars: of('RECT').map(function (n) { return Object.assign({ band: n.getAttribute('data-band'), line: n.getAttribute('stroke'), fill: n.getAttribute('fill'), strong: Number(n.getAttribute('fill-opacity')) }, at(n, ['x', 'y', 'width', 'height'])); }),\n"
        "      ticks: of('LINE').map(function (n) { return at(n, ['x1', 'y1', 'x2', 'y2']); }),\n"
        "      titles: of('TITLE').map(function (n) { return n.textContent; }),\n"
        "      texts: of('TEXT').map(function (n) { return { text: n.textContent, x: Number(n.getAttribute('x')), y: Number(n.getAttribute('y')), label: n.getAttribute('data-label') }; }) }; };\n"
        "  out.day = draw('1d', 'all'); out.week = draw('5d', 'all'); out.four = [out.day, draw('1d', '10y'), out.week, draw('5d', '10y')];\n"
        "  body.horizons['5d'].models['10y'] = " + json.dumps(no_band("too_few_separate")) + "; out.three = draw('5d', 'all'); state.offset = -5; out.west = draw('5d', 'all');\n"
    ))
    week, day = got["week"], got["day"]
    assert week["count"] == 1 and week["role"] == "img" and len(week["bars"]) == 10 and len(week["ticks"]) == 5 and len(week["dots"]) == 1
    assert len(day["bars"]) == 2 and len(day["ticks"]) == 1 and len(day["dots"]) == 1
    assert not {"POLYLINE", "POLYGON", "PATH"} & set(week["tags"])  # no path from one day to the next
    line = points("5d", 20.0)
    lo, hi = 3600.0, 4500.0
    scale = (week["bars"][8]["height"]) / (hi - lo)
    assert week["dots"][0]["cx"] < week["bars"][0]["x"]
    for k in range(1, 6):
        wide, strong = week["bars"][2 * k - 2], week["bars"][2 * k - 1]
        assert (wide["band"], strong["band"]) == ("95", "68") and strong["strong"] > wide["strong"] and wide["fill"] == strong["fill"]
        assert (wide["x"], wide["width"]) == (strong["x"], strong["width"])
        # Heights and places by the prices, one scale for all; the tick is the median and stays on its own bar.
        p = line[k]
        assert wide["height"] == pytest.approx((p["p975"] - p["p025"]) * scale, abs=0.15)
        assert strong["height"] == pytest.approx((p["p84"] - p["p16"]) * scale, abs=0.15)
        assert strong["y"] - wide["y"] == pytest.approx((p["p975"] - p["p84"]) * scale, abs=0.15)
        tick = week["ticks"][k - 1]
        assert tick["y1"] == tick["y2"] == pytest.approx(wide["y"] + (p["p975"] - p["p50"]) * scale, abs=0.15)
        assert wide["x"] - 4 < tick["x1"] < wide["x"] and wide["x"] + wide["width"] < tick["x2"] < wide["x"] + wide["width"] + 4
        assert week["dots"][0]["cy"] == pytest.approx(wide["y"] + (p["p975"] - ANCHOR) * scale, abs=0.15)
        # The faint fill alone is lost on the page's glass, so the 95% bar has a line round it in the same colour.
        assert wide["line"] == wide["fill"] and strong["line"] is None
    assert all(b["x"] - a["x"] > a["width"] + 8 for a, b in zip(week["bars"][::2], week["bars"][2::2]))
    # One height scale for all four choices: a switch shows how much wider one band is than another. By hand: the last
    # 95% bar is 9 widths per day high, of 20 (all) and 25 (10y) USD, on a scale from 3500 to 4625 and 4% beyond each.
    unit = 154 / (1125 * 1.08)
    heights = [plot["bars"][-2]["height"] for plot in got["four"]]
    assert heights == pytest.approx([180 * unit, 225 * unit, 900 * unit, 1125 * unit], abs=0.1)
    assert got["three"]["bars"][-2]["height"] == pytest.approx(900 * 154 / (900 * 1.08), abs=0.1)  # a history without a band sets no scale
    assert week["hidden"] == ["true"] * 5 and day["hidden"] == ["true"]  # the label says it once; the tooltip stays
    # The days are the points' own times in the page's zone: the closed Friday is skipped, the next one is Monday.
    names = [t["text"] for t in week["texts"] if t["y"] > 180]
    assert names == ["Суурь", "12.21", "Мягмар", "12.22", "Лхагва", "12.23", "Пүрэв", "12.24", "Даваа", "12.28", "Мягмар", "12.29"]
    assert [t["text"] for t in got["west"]["texts"] if t["y"] > 180][:4] == ["Суурь", "12.20", "Даваа", "12.21"]  # 23:00 the day before
    labels = [t for t in week["texts"] if t["label"]]
    assert [t["text"] for t in labels] == ["95% ↑ 4500.00", "68% ↑ 4200.00", "Төв 4010.00", "68% ↓ 3850.00", "95% ↓ 3600.00"]
    for plot in (week, day):
        ys = [t["y"] for t in plot["texts"] if t["label"]]
        assert all(b - a >= 12.9 for a, b in zip(ys, ys[1:])) and 8 <= ys[0] and ys[-1] <= 173
        width, height = (float(v) for v in plot["box"].split()[2:])
        assert (width, height) == (360, 206)
        assert all(0 <= t["x"] <= width - (80 if t["label"] else 15) and t["y"] <= height for t in plot["texts"])
        assert all(b["x"] >= 0 and b["y"] >= 0 and b["y"] + b["height"] <= 172 for b in plot["bars"])
    assert day["label"] == ("Арилжааны өдөр бүрийн төгсгөлийн хүрээ, суурь үнэ 4000.00. Мягмар 12.22: 68% 3970.00–4040.00, "
                            "95% 3920.00–4100.00, төв 4002.00.")  # fmt: skip
    assert week["label"].count("68% ") == 5 and "Мягмар 12.29: 68% 3850.00–4200.00, 95% 3600.00–4500.00, төв 4010.00." in week["label"]
    assert week["titles"][3] == "Даваа 12.28: 68% 3880.00–4160.00, 95% 3680.00–4400.00, төв 4008.00"


# ---------------------------------------------------------------- each state in words


def test_before_the_freeze_no_band_and_no_record_is_drawn_and_the_card_says_why_in_node(tmp_path):
    bodies = {"ready": answer(), **{reason: answer("unavailable", reason) for reason in NO_KEY}}
    got = views(tmp_path, "daycone_keyless.js", {**bodies, "again": answer()})
    changed = "Урьдчилсан бүртгэл эсвэл тооцооны код өөрчлөгдсөн тул хүрээг харуулахгүй. Бүртгэлийн тоо ч мөн адил харагдахгүй."
    words = {
        "no_prereg": "Энэ загварын урьдчилсан бүртгэл батлагдаагүй тул хүрээг хараахан тооцоогүй. Батлагдах хүртэл хүрээ, бүртгэлийн аль ч тоо энд гарахгүй.",
        "prereg_changed": changed, "code_changed": changed,
        "frozen_later": "Урьдчилсан бүртгэл батлагдсан ч хүчинтэй болох цаг нь хараахан болоогүй: тэр цаг хүртэл хүрээ тооцохгүй, бүртгэл эхлэхгүй.",
    }
    assert got["ready"]["band"] and got["ready"]["record"]
    for reason, sentence in words.items():
        seen = got[reason]
        assert seen["note"] == [sentence] and seen["classes"] == ["empty"], reason
        assert not seen["band"] and not seen["record"] and not seen["stale"], reason
        assert not seen["switches"], reason  # they would change nothing
        # Emptied, not only hidden: no price, count or share of the answer before it stays anywhere in the card.
        assert seen["plots"] == 0 and seen["edges"] == seen["rows"] == seen["years"] == seen["lines"] == seen["source"] == [], reason
        assert seen["median"] == "" and re.findall(r"\d+", seen["all"]) == ["1975"], (reason, seen["all"])
    assert got["again"]["band"] and got["again"]["edges"] == got["ready"]["edges"] and got["ready"]["switches"] and got["again"]["switches"]
    # A choice kept in the browser is not claimed either while it chooses nothing.
    kept = run(tmp_path, "daycone_keyless_kept.js", (
        f"  out.no = await load({json.dumps(answer('unavailable', 'no_prereg'))}); out.yes = await load({json.dumps(answer())});\n"
    ), stored={"tradepilot.volconeDaily.lookback": "10y"})
    assert [kept[name]["sub"] for name in ("no", "yes")] == ["Урт хугацаа (spot өдрийн, 1975 оноос)", "Урт хугацаа (spot өдрийн, сүүлийн 10 жил)"]


STATES = {
    "market_closed": (answer("market_closed"), "Зах зээл хаалттай: өдрийн файлд амралтын өдрийн үнэ байхгүй тул хүрээ тооцохгүй. "
                                               "Нээгдэх: 2026.12.21 07:00 (Даваа)."),
    "closed, opening not known": (put(answer("market_closed"), opens_at=None),
                                  "Зах зээл хаалттай: өдрийн файлд амралтын өдрийн үнэ байхгүй тул хүрээ тооцохгүй."),
    "warming_up": (answer("warming_up"), "Хүрээг бэлдэж байна: серверийн эхний тооцоо эсвэл зах зээл нээгдсэний дараах эхний M15 хаалтыг "
                                         "хүлээж байна."),
    "no_file": (put(answer("unavailable", "no_file"), **NO_FILE, data__reason="no_file"), "Өдрийн түүхийн файл алга."),
    "invalid_file": (put(answer("unavailable", "invalid_file"), **NO_FILE, data__reason="ohlc", data__detail="line 17"),
                     "Өдрийн түүхийн файлыг уншиж чадсангүй: файлыг дахин татаж оруулна уу."),
    "unreadable": (put(answer("unavailable", "invalid_file"), **NO_FILE, data__reason="unreadable"),
                   "Өдрийн түүхийн файл байгаа ч сервер нээж чадсангүй: өөр программ (жишээ нь Excel) түгжсэн байж магадгүй. "
                   "Файлыг солих шаардлагагүй, сервер дахин оролдоно."),
    "too short": (answer("unavailable", "invalid_file"), "Өдрийн түүхийн файл дахь түүх хэт богино тул хүрээ тооцоогүй."),
    "file_expired": (answer("unavailable", "file_expired", data__age_days=104, data__old=True),
                     "Өдрийн түүхийн файл 104 өдөр хуучирсан тул хүрээ тооцохгүй: дахин татаж оруулна уу."),
    "expired, no age": (answer("unavailable", "file_expired", data__age_days=None, data__old=True),
                        "Өдрийн түүхийн файл хэт хуучирсан тул хүрээ тооцохгүй: дахин татаж оруулна уу."),
    "feed_down": (answer("unavailable", "feed_down"), "Ханшийн урсгал тасарсан тул хүрээ тавих суурь үнэ алга."),
    "feed_late": (answer("unavailable", "feed_late"), "Ханшийн урсгал хоцорч байгаа тул хүрээ тавих суурь үнэ хараахан алга."),
    "feed_not_running": (answer("unavailable", "feed_not_running"), "Шууд урсгал ажиллахгүй байгаа тул хүрээ тавих суурь үнэ алга."),
    "no_candles": (answer("unavailable", "no_candles"), "Эх үүсвэрийн M15 лаа одоогоор алга: хүрээ тавих суурь үнэ байхгүй."),
    "failed": (answer("unavailable", "failed"), "Сервер хүрээг тооцоолж чадсангүй."),
    "a new reason": (answer("unavailable", "moon_phase"), "Хүрээ одоогоор алга: сервер энэ хуудасны мэдэхгүй шалтгаан хэлсэн."),
    "a name every object has": (answer("unavailable", "constructor"), "Хүрээ одоогоор алга: сервер энэ хуудасны мэдэхгүй шалтгаан хэлсэн."),
}  # fmt: skip


def test_every_state_without_a_band_has_its_words_and_keeps_the_records_in_node(tmp_path):
    got = views(tmp_path, "daycone_states.js", {"ready": answer(), **{name: body for name, (body, _) in STATES.items()}})
    for name, (_, sentence) in STATES.items():
        seen = got[name]
        assert seen["note"] == [sentence] and seen["classes"] == ["empty"], name
        assert not seen["band"] and seen["plots"] == 0 and seen["edges"] == [] and seen["median"] == "" and not seen["stale"], name
        # The records are served without a band (a weekend, an old file), so they stay in sight.
        assert seen["switches"] and seen["record"] and seen["rows"] == got["ready"]["rows"] and seen["fold"] and seen["years"] == got["ready"]["years"], name
        assert not any("Дараагийн бичлэг" in line for line in seen["lines"]), name  # no row is written without a band
    assert "татаж" not in STATES["unreadable"][1]
    assert got["no_file"]["sub"] == "Урт хугацаа (spot өдрийн)"  # no file, so no year is claimed
    assert "moon_phase" not in got["a new reason"]["all"] and "line 17" not in got["invalid_file"]["all"]


def test_a_stale_band_is_dimmed_with_its_time_and_reason_in_node(tmp_path):
    whys = {"feed_late": "Ханшийн урсгал хоцорч байна.", "feed_down": "Ханшийн урсгал тасарсан.", "feed_not_running": "Шууд урсгал ажиллахгүй байна.",
            "old_candle": "Сүүлийн M15 лаа хуучирсан.", "moon_phase": ""}  # fmt: skip
    got = views(tmp_path, "daycone_stale.js", {reason: answer("stale", reason) for reason in whys})
    for reason, why in whys.items():
        seen = got[reason]
        assert seen["note"] == [("Ханшийн мэдээлэл хоцорсон: доорх хүрээ 2026.12.21 12:00-ийн хаалтынх. " + why).strip()], reason
        assert seen["classes"] == ["tone-warn"] and seen["stale"] and seen["band"] and seen["record"], reason


def test_an_old_file_asks_for_a_new_export_whatever_the_status_in_node(tmp_path):
    old = {"data__age_days": 51, "data__old": True}
    hint = "Өдрийн түүхийн файл 51 өдөр хуучин: дахин татаж оруулах цаг болсон."
    got = views(tmp_path, "daycone_old.js", {
        "fresh": answer(data__age_days=45), "ready": answer(**old), "stale": answer("stale", "feed_late", **old),
        "closed": answer("market_closed", **old), "keyless": answer("unavailable", "no_prereg", **old), "warming": answer("warming_up", **old),
        "expired": answer("unavailable", "file_expired", data__age_days=101, data__old=True),
        "no age": answer("warming_up", data__age_days=None, data__old=True)})  # fmt: skip
    assert got["fresh"]["note"] is None and got["ready"]["note"] == [hint] and got["ready"]["band"]
    for name in ("stale", "closed", "keyless", "warming"):
        assert got[name]["note"][-1] == hint and len(got[name]["note"]) == 2, name
    assert got["ready"]["classes"] == ["tone-warn"]
    assert len(got["expired"]["note"]) == 1 and "101 өдөр хуучирсан" in got["expired"]["note"][0]  # it asks once, not twice
    assert got["no age"]["note"][-1] == "Өдрийн түүхийн файл хуучин: дахин татаж оруулах цаг болсон."


def test_one_history_without_a_band_says_why_beside_the_other_in_node(tmp_path):
    reasons = {
        "history_too_short": ("Файлын түүх сонгосон хугацаанд хүрэхгүй тул энэ түүхээр хүрээ тооцоогүй.", {}),
        "too_few_separate": ("Давхцахгүй үе цөөн тул энэ түүхээр хүрээ тооцоогүй. Файлд байгаа нь: 188.", {"separate": 188, "samples": 940}),
        "too_few_samples": ("Түүхэн өөрчлөлт цөөн тул энэ түүхээр хүрээ тооцоогүй. Файлд байгаа нь: 940.", {"separate": 188, "samples": 940}),
        "moon_phase": ("Энэ түүхээр хүрээ одоогоор алга.", {"samples": 5}),
    }
    bodies = {reason: answer(horizons__D1__models__Y10=no_band(reason, **extra)) for reason, (_, extra) in reasons.items()}
    got = run(tmp_path, "daycone_history.js", (
        f"  const bodies = {json.dumps(bodies)};\n  chooseDayConeLookback('10y');\n"
        "  for (const name of Object.keys(bodies)) { out[name] = await load(bodies[name]); }\n"
        "  chooseDayConeLookback('all'); out.other = view();\n"
    ))
    for reason, (sentence, _) in reasons.items():
        seen = got[reason]
        assert seen["note"] == [sentence] and seen["classes"] == ["tone-warn"] and not seen["band"] and seen["record"], reason
        assert not any("Дараагийн бичлэг" in line for line in seen["lines"]), reason
    assert got["other"]["band"] and got["other"]["note"] is None


def test_every_reason_for_a_missing_record_is_words_never_a_number_in_node(tmp_path):
    walk_words = {
        "no_record": "Түүхэн шалгалтын бүртгэл алга.", "invalid_record": "Түүхэн шалгалтын бүртгэлийг уншиж чадсангүй.",
        "other_model": "Түүхэн шалгалтын бүртгэл өөр загварынх: ашиглаагүй.", "other_file": "Түүхэн шалгалтыг өөр файл дээр хийсэн: ашиглаагүй.",
        "other_prereg": "Түүхэн шалгалтын бүртгэл өөр урьдчилсан бүртгэлийнх: ашиглаагүй.",
        "no_prereg": "Урьдчилсан бүртгэл батлагдаагүй: бүртгэл эхлээгүй.", "prereg_changed": "Урьдчилсан бүртгэл эсвэл код өөрчлөгдсөн: бүртгэлийг харуулахгүй.",
        "code_changed": "Урьдчилсан бүртгэл эсвэл код өөрчлөгдсөн: бүртгэлийг харуулахгүй.",
        "frozen_later": "Урьдчилсан бүртгэлийн цаг болоогүй: бүртгэл эхлээгүй.", "moon_phase": "Бүртгэл одоогоор алга.",
    }  # fmt: skip
    transfer_words = {"not_measured": "Энэ эх үүсвэр дээр хараахан шалгаагүй.", "other_feed": "Өөр эх үүсвэр дээр шалгасан тоо: энд харуулахгүй."}
    base = "horizons__D1__models__all__record__"
    bodies = {"walk " + r: answer(**{base + "walk": {"available": False, "reason": r}, base + "transfer": {"available": False, "reason": r}})
              for r in walk_words}  # fmt: skip
    bodies |= {"transfer " + r: answer(**{base + "transfer": {"available": False, "reason": r}}) for r in transfer_words}
    bodies["log"] = answer(**{base + "forward": {"available": False, "reason": "log_unavailable"}})
    bodies["silent"] = answer(**{base + "forward": {"available": False, "reason": None}})
    got = views(tmp_path, "daycone_missing.js", bodies)
    for reason, words in walk_words.items():
        seen = got["walk " + reason]
        assert seen["rows"][0] == ["Түүхэн шалгалт (spot өдрийн)", words] and seen["rows"][1][1] == words, reason
        assert not re.search(r"\d", words) and not seen["fold"] and seen["years"] == [], reason
        assert not any(line.startswith(("Түүхэн шалгалт", "Binance")) for line in seen["lines"]), reason
        assert seen["rows"][2][1] == "15 / 24", reason  # the forward log does not depend on the record file
    for reason, words in transfer_words.items():
        seen = got["transfer " + reason]
        assert seen["rows"][1] == ["Binance XAUUSDT дээр шалгасан (туршилтын, дүгнэлтгүй)", words] and seen["fold"], reason
        assert seen["rows"][0][1].startswith("352 / 514"), reason  # it costs the walk nothing
    assert got["log"]["rows"][2:] == [["Шууд бүртгэл", "Шууд бүртгэлийг уншиж чадсангүй."]] and got["silent"]["rows"][2:] == [["Шууд бүртгэл", "Бүртгэл одоогоор алга."]]
    assert not any("Шууд бүртгэл" in line for line in got["log"]["lines"]) and got["log"]["band"]


# ---------------------------------------------------------------- the records


def test_the_three_records_stand_apart_with_counts_rates_and_verdicts_in_node(tmp_path):
    seen = views(tmp_path, "daycone_records.js", {"ready": answer()})["ready"]
    assert seen["rows"] == [
        ["Түүхэн шалгалт (spot өдрийн)", "352 / 514 (68.5%) | завсар 65.1–71.2% | нэрлэсэн хувиас ялгаа илрээгүй",
         "484 / 514 (94.2%) | завсар 92.1–94.5% | хүрээ нарийн гарсан"],
        ["Binance XAUUSDT дээр шалгасан (туршилтын, дүгнэлтгүй)", "165 / 250 (66.0%) | завсар 55.0–74.0%", "240 / 250 (96.0%) | завсар 88.0–100.0%"],
        # 24 scored rows would allow a rate elsewhere; the forward log shows counts only before its evaluation.
        ["Шууд бүртгэл: хаалт дотор", "15 / 24", "22 / 24"], ["Шууд бүртгэл: бүх хугацаанд дотор", "9 / 23", "20 / 23"],
    ]  # fmt: skip
    assert seen["lines"] == [
        "Түүхэн шалгалт: 1979.01.01–2026.12.15, 3 жил; 2026.12.21 10:00-нд тооцсон. Дөрвөн цуваа нэг л үнийн түүхээс гарсан тул бие биеэ батлахгүй.",
        "Binance XAUUSDT дээр шалгасан хугацаа: 2025.12.16–2026.12.19; үнэлэх боломжгүй 2.",
        "Шууд бүртгэл: 2026.11.11 12:00-ээс; хүлээгдэж буй 1, үнэлэх боломжгүй 1. Дараагийн бичлэг: 2026.12.22 12:00 (Мягмар).",
        "Лаа дутуу 1 мөрийг «бүх хугацаанд дотор» гэсэн тоонд оруулаагүй.",
        "Шууд бүртгэлээс дүгнэлт хийхэд эрт: 24 / 300 үнэлэгдсэн, 5 / 52 долоо хоног. Босгод хүрэх хүртэл зөвхөн тоог харуулна.",
    ]
    # Newest year first; a year of fewer than 20 rows has no rate.
    assert seen["years"] == [["2026", "9 / 12 · цөөн тул хувь тооцоогүй", "12 / 12 · цөөн тул хувь тооцоогүй"],
                             ["2025", "173 / 252 (68.7%)", "237 / 252 (94.0%)"], ["2024", "170 / 250 (68.0%)", "235 / 250 (94.0%)"]]  # fmt: skip
    # Never added: 352 + 165 + 15 over 514 + 250 + 24, or any two of them.
    assert not {"532", "517", "367", "180", "788", "764", "538", "274"} & set(re.findall(r"\d+", seen["all"]))


def test_rows_without_a_whole_path_are_named_and_never_read_as_nothing_scored_in_node(tmp_path):
    base = "horizons__D1__models__all__record__forward"
    log = years(y2026=(6, 0, 5))
    got = views(tmp_path, "daycone_paths.js", {
        "some": answer(**{base: forward(years(y2026=(20, 13, 19)), rows=22, n_path=13, stayed68=9, stayed95=13)}),
        "none": answer(**{base: forward(log, rows=8, n_path=0, stayed68=0, stayed95=0)}),
        "whole": answer(**{base: forward(log, rows=8, n_path=6, stayed68=0, stayed95=5)})})  # fmt: skip
    assert got["some"]["rows"][2:] == [["Шууд бүртгэл: хаалт дотор", "13 / 20", "19 / 20"], ["Шууд бүртгэл: бүх хугацаанд дотор", "9 / 13", "13 / 13"]]
    assert "Лаа дутуу 7 мөрийг «бүх хугацаанд дотор» гэсэн тоонд оруулаагүй." in got["some"]["lines"]
    assert got["none"]["rows"][2:] == [["Шууд бүртгэл: хаалт дотор", "0 / 6", "5 / 6"],
                                       ["Шууд бүртгэл: бүх хугацаанд дотор", "бүх лаа нь бүтэн мөр алга", "бүх лаа нь бүтэн мөр алга"]]  # fmt: skip
    assert "Лаа дутуу 6 мөрийг «бүх хугацаанд дотор» гэсэн тоонд оруулаагүй." in got["none"]["lines"]
    assert not any("Лаа дутуу" in line for line in got["whole"]["lines"]) and got["whole"]["rows"][3][1:] == ["0 / 6", "5 / 6"]


def test_a_rate_and_an_interval_need_20_rows_in_node(tmp_path):
    base = "horizons__D1__models__all__record__transfer"
    def small(n: int, i68: int, i95: int) -> dict:
        return tally(years(y2026=(n, i68, i95)), block="week", blocks=13, interval68=[0.4, 0.8], interval95=[0.7, 0.99])

    got = views(tmp_path, "daycone_small.js", {
        "19": answer(**{base: small(19, 12, 18)}), "20": answer(**{base: small(20, 13, 19)}),
        "0": answer(**{base: tally({}, block="week", blocks=0, stayed95=0, since=None, last=None)}),
        "no interval": answer(**{base: transfer(interval68=None, interval95=None)}),
        "walk 19": answer(horizons__D1__models__all__record__walk=tally(
            years(y2026=(19, 5, 18)), block="year", blocks=1, interval68=[0.1, 0.4], interval95=[0.8, 0.94], verdict68="narrow", verdict95="narrow"))})  # fmt: skip
    assert got["19"]["rows"][1][1:] == ["12 / 19 · цөөн тул хувь тооцоогүй", "18 / 19 · цөөн тул хувь тооцоогүй"]
    assert got["20"]["rows"][1][1:] == ["13 / 20 (65.0%) | завсар 40.0–80.0%", "19 / 20 (95.0%) | завсар 70.0–99.0%"]
    assert got["0"]["rows"][1][1:] == ["0 үнэлэгдсэн", "0 үнэлэгдсэн"]
    assert not any(line.startswith("Binance") for line in got["0"]["lines"])
    assert got["no interval"]["rows"][1][1:] == ["165 / 250 (66.0%)", "240 / 250 (96.0%)"]
    assert got["walk 19"]["rows"][0][1] == "5 / 19 · цөөн тул хувь тооцоогүй"  # and no verdict either


def test_an_interval_without_spread_is_words_and_never_reads_as_certainty_in_node(tmp_path):
    got = run(tmp_path, "daycone_interval.js", (
        "  out.words = [[[1, 1], 40, 40], [[0, 0], 0, 40], [[1, 1], 39, 40], [[0, 0], 1, 40], [[0.9995, 1], 2999, 3000], [[0, 0.0004], 1, 3000],\n"
        "    [[0.95, 1], 39, 40], [[0.651, 0.712], 27, 40]].map(function (c) { return dayConeInterval(c[0], c[1], c[2], 0.95).textContent; });\n"
        f"  out.seen = await load({json.dumps(answer(horizons__D1__models__all__record__transfer=tally(years(y2026=(40, 25, 40)), block='week', blocks=40, interval68=[0.475, 0.775], interval95=[1.0, 1.0])))});\n"
    ))
    assert got["words"] == [
        "бүх мөр дотор хаагдсан тул завсар гараагүй: баталгаа биш", "нэг ч мөр дотор хаагдаагүй тул завсар гараагүй: баталгаа биш",
        "завсар гараагүй: баталгаа биш", "завсар гараагүй: баталгаа биш", "завсар 99.950–100.000%", "завсар 0.000–0.040%", "завсар 95.0–100.0%",
        "завсар 65.1–71.2%"]  # fmt: skip
    assert got["seen"]["rows"][1][1:] == ["25 / 40 (62.5%) | завсар 47.5–77.5%",
                                          "40 / 40 (100.0%) | бүх мөр дотор хаагдсан тул завсар гараагүй: баталгаа биш"]  # fmt: skip
    assert not re.search(r"100(?:\.0+)?–100", got["seen"]["all"]) and "мөр цөөн" not in code()  # a frozen evaluation has 300 rows


def test_an_interval_is_never_rounded_onto_the_nominal_share_it_misses_in_node(tmp_path):
    cases = [([0.941, 0.9498], 0.95, "94.10–94.98%"), ([0.6803, 0.7001], 0.68, "68.03–70.01%"), ([0.9, 0.94996], 0.95, "90.000–94.996%"),
             ([0.95, 0.97], 0.95, "95.0–97.0%"), ([0.66, 0.68], 0.68, "66.0–68.0%"), ([0.6749, 0.6796], 0.68, "67.49–67.96%"),
             ([0.61, 0.71], 0.68, "61.0–71.0%"), ([0.88, 1.0], 0.95, "88.0–100.0%")]  # fmt: skip
    close = evaluation(inside68=214, by_year=years(y2026=(8, 5, 8), y2027=(304, 209, 286)), interval68=[0.6803, 0.7001],
                       interval95=[0.921, 0.9498], verdict95="narrow")  # fmt: skip
    got = run(tmp_path, "daycone_nominal.js", (
        f"  out.words = {json.dumps([case[:2] for case in cases])}.map(function (c) {{ return dayConeInterval(c[0], 200, 300, c[1]).textContent; }});\n"
        f"  out.seen = await load({json.dumps(answer(horizons__D1__models__all__record__forward=evaluated(close)))});\n"
    ))
    assert got["words"] == ["завсар " + shown for _, _, shown in cases]
    assert got["seen"]["rows"][2][1:] == ["214 / 312 (68.6%) | завсар 68.03–70.01% | бүртгэлийн хугацаанд өргөн байсан",
                                          "294 / 312 (94.2%) | завсар 92.10–94.98% | бүртгэлийн хугацаанд нарийн байсан"]  # fmt: skip
    # The report of the back-test gives the same intervals.
    assert [ev._interval(pair, 300, {0.68: "68", 0.95: "95"}[nominal]) for pair, nominal, _ in cases] == [shown for *_, shown in cases]


def test_the_forward_verdict_comes_only_from_the_evaluation_with_its_scope_in_node(tmp_path):
    base = "horizons__D1__models__all__record__forward"
    narrow = evaluation(inside68=194, inside95=294, interval68=[0.58, 0.665], interval95=[0.912, 0.965], verdict68="narrow",
                        by_year=years(y2026=(8, 5, 8), y2027=(304, 189, 286)))  # fmt: skip
    got = views(tmp_path, "daycone_forward.js", {
        "early": answer(), "empty": answer(**{base: empty_log()}), "met": answer(**{base: evaluated(None)}),
        "frozen": answer(**{base: evaluated(evaluation(), other_versions=2, other_prereg=5)}), "narrow": answer(**{base: evaluated(narrow)})})  # fmt: skip
    verdicts = ("бүртгэлийн хугацаанд нэрлэсэн хувиас ялгаа илрээгүй", "бүртгэлийн хугацаанд нарийн байсан", "бүртгэлийн хугацаанд өргөн байсан")
    scope = ("Энэ дүгнэлт зөвхөн бүртгэлийн хугацаанд хамаарна. Хэлбэлзэл их, бага үе удаан үргэлжилдэг тул урт хугацаанд зөв хүрээ ч нэгээс "
             "гурван жилийн бүртгэлд нарийн эсвэл өргөн гарах нь элбэг. Шууд бүртгэлийн дөрвөн цуваа ч нэг л үнийн түүхээс гарсан тул бие "
             "биеэ батлахгүй.")
    for name in ("early", "empty", "met"):
        assert not any(words in got[name]["all"] for words in (*verdicts, scope)), name
        forward_rows = [row for row in got[name]["rows"] if row[0].startswith("Шууд бүртгэл")]
        assert len(forward_rows) == 2 and "%" not in "".join(forward_rows[0][1:] + forward_rows[1][1:]), name
    assert got["empty"]["rows"][2:] == [["Шууд бүртгэл: хаалт дотор", "0 үнэлэгдсэн", "0 үнэлэгдсэн"],
                                        ["Шууд бүртгэл: бүх хугацаанд дотор", "0 үнэлэгдсэн", "0 үнэлэгдсэн"]]  # fmt: skip
    assert got["empty"]["lines"][2:] == ["Шууд бүртгэл: мөр хараахан алга. Дараагийн бичлэг: 2026.12.22 12:00 (Мягмар).",
                                         "Шууд бүртгэлээс дүгнэлт хийхэд эрт: 0 / 300 үнэлэгдсэн, 0 / 52 долоо хоног. Босгод хүрэх хүртэл зөвхөн тоог харуулна."]  # fmt: skip
    assert got["met"]["rows"][2][1:] == ["237 / 320", "302 / 320"]
    assert got["met"]["lines"][-1] == ("Урьдчилан тогтоосон босгод хүрсэн (320 үнэлэгдсэн, 62 долоо хоног): дүгнэлтийг сервер дараагийн "
                                       "шинэчлэлээр нэг удаа гаргана.")  # fmt: skip
    frozen = got["frozen"]
    assert frozen["rows"][2] == ["Шууд бүртгэлийн дүгнэлт (2028.01.25, 60 долоо хоног)",
                                 "231 / 312 (74.0%) | завсар 69.5–78.4% | бүртгэлийн хугацаанд өргөн байсан",
                                 "294 / 312 (94.2%) | завсар 91.2–96.5% | бүртгэлийн хугацаанд нэрлэсэн хувиас ялгаа илрээгүй"]  # fmt: skip
    assert frozen["rows"][3][1:] == ["237 / 320", "302 / 320"]  # the running log goes on as counts
    assert "Лаа дутуу 2 мөрийг «бүх хугацаанд дотор» гэсэн тоонд оруулаагүй." in frozen["lines"]
    assert frozen["lines"][-2] == "Дүгнэлтийг 2028.01.23 хүртэл эхэлсэн 312 үнэлэгдсэн мөрөөр нэг удаа гаргасан (тэр үед хүлээгдэж буй 1, үнэлэх боломжгүй 3). " + scope
    assert frozen["lines"][-1] == "Өөр хувилбар эсвэл өөр урьдчилсан бүртгэлийн 7 мөр энд тоологдоогүй."
    assert got["narrow"]["rows"][2][1] == "194 / 312 (62.2%) | завсар 58.0–66.5% | бүртгэлийн хугацаанд нарийн байсан"


# ---------------------------------------------------------------- switches, refreshes, failures


def test_the_switches_turn_inside_the_answer_held_and_are_remembered_in_node(tmp_path):
    got = run(tmp_path, "daycone_switches.js", (
        f"  answers = [{json.dumps(answer())}];\n"
        "  pollDayCone(); out.first = asked.slice(); out.loading = view(); pollDayCone(); out.twice = asked.length;\n"
        "  chooseDayConeLookback('10y'); out.early = asked.length; await pause(); await pause(); out.ten = view();\n"
        "  chooseDayConeHorizon('5d'); out.week = view(); chooseDayConeLookback('all'); out.back = view();\n"
        "  chooseDayConeHorizon('4h'); chooseDayConeHorizon('constructor'); chooseDayConeLookback('1y'); out.bad = [dayCone.horizon, dayCone.lookback];\n"
        "  pollDayCone(); await pause(); out.asked = asked.slice(); out.stored = stored;\n"
        "  screen = 'history'; dayCone.job.at = 0; pollDayCone(); out.hidden = asked.length;\n"
        "  screen = 'live'; state.source.name = ''; pollDayCone(); out.nofeed = asked.length;\n"
    ))
    assert got["first"] == ["/api/vol-cone-daily"] and got["twice"] == got["early"] == 1
    assert got["loading"]["note"] == ["Ачаалж байна"] and got["loading"]["pressed"] == [["true", "false"], ["true", "false"]]
    assert not got["loading"]["band"] and not got["loading"]["record"]
    assert got["ten"]["pressed"] == [["true", "false"], ["false", "true"]] and got["ten"]["edges"][0][1] == "3962.50 (−0.94%)"
    assert got["week"]["pressed"] == [["false", "true"], ["false", "true"]] and got["back"]["pressed"] == [["false", "true"], ["true", "false"]]
    assert got["bad"] == ["5d", "all"]
    assert got["asked"] == ["/api/vol-cone-daily"] and got["hidden"] == got["nofeed"] == 1
    assert got["stored"] == {"tradepilot.volconeDaily.horizon": "5d", "tradepilot.volconeDaily.lookback": "all"}
    kept = run(tmp_path, "daycone_kept.js", "  out.view = [dayCone.horizon, dayCone.lookback];\n",
               stored={"tradepilot.volconeDaily.horizon": "5d", "tradepilot.volconeDaily.lookback": "10y"})
    wrong = run(tmp_path, "daycone_wrong.js", "  out.view = [dayCone.horizon, dayCone.lookback];\n",
                stored={"tradepilot.volconeDaily.horizon": "24h", "tradepilot.volconeDaily.lookback": "long"})
    assert kept["view"] == ["5d", "10y"] and wrong["view"] == ["1d", "all"]


def test_a_refresh_with_the_same_content_touches_nothing_and_the_fold_is_the_same_node_in_node(tmp_path):
    moved = answer(anchor=ANCHOR)
    for horizon in moved["horizons"].values():
        horizon["next_origin"] += DAY
    got = run(tmp_path, "daycone_same.js", (
        f"  const text = {json.dumps(json.dumps(answer()))};\n"
        "  await load(JSON.parse(text));\n"
        "  const watched = ['note', 'plot', 'edges', 'lines', 'rows', 'record-lines', 'year-rows', 'years', 'band', 'record'];\n"
        "  const firsts = watched.map(function (id) { return $('volcone-daily-' + id).children[0]; });\n"
        "  const fold = $('volcone-daily-years'); fold.open = true;\n"
        "  dayCone.job.okServer = 1; await load(JSON.parse(text));\n"
        "  out.same = watched.map(function (id, i) { return $('volcone-daily-' + id).children[0] === firsts[i]; });\n"
        f"  await load({json.dumps(moved)});\n"
        "  out.redrawn = $('volcone-daily-record-lines').children[0] !== firsts[5]; out.fold = $('volcone-daily-years') === fold && fold.open === true && !fold.hidden;\n"
    ))
    assert got["same"] == [True] * 10 and got["redrawn"] is True and got["fold"] is True


def test_the_time_of_the_last_good_answer_gets_its_date_when_the_day_turns_in_node(tmp_path):
    got = run(tmp_path, "daycone_midnight.js", (
        f"  await load({json.dumps(answer())}); out.today = (await load(new TypeError('fetch failed'))).note[0];\n"
        "  const node = $('volcone-daily-note').children[0]; renderDayCone(); out.same = $('volcone-daily-note').children[0] === node;\n"
        "  estimatedNow = function () { return NOW_S + 12 * 3600; };\n"  # 12 hours on: past midnight in Ulaanbaatar, and it still fails
        "  renderDayCone(); out.tomorrow = view().note[0]; out.words = staleWords(dayCone.job);\n"
    ))
    assert got["today"].startswith("Хуучирсан · сүүлд амжилттай 12:00. ") and got["same"]
    assert got["words"] == "Хуучирсан · сүүлд амжилттай 12.21 12:00" and got["tomorrow"].startswith(got["words"] + ". ")


def test_a_drawing_that_broke_off_is_tried_again_in_node(tmp_path):
    got = run(tmp_path, "daycone_broken_off.js", (
        f"  await load({json.dumps(answer())}); const draw = renderDayConeRecord;\n"
        "  renderDayConeRecord = function () { throw new Error('a stand-in'); };\n"
        "  try { chooseDayConeHorizon('5d'); out.threw = false; } catch (e) { out.threw = true; }\n"
        "  out.half = view(); renderDayConeRecord = draw; renderDayCone(); out.whole = view();\n"
    ))
    assert got["threw"] and "/ 300 " in got["half"]["lines"][-1] and got["half"]["edges"][0][1] == "3850.00 (−3.75%)"
    assert "/ 150 " in got["whole"]["lines"][-1] and got["whole"]["edges"] == got["half"]["edges"]


def test_a_failure_is_never_empty_and_keeps_the_old_answer_under_stale_words_in_node(tmp_path):
    got = run(tmp_path, "daycone_failures.js", (
        "  out.failed = await load(fail(503));\n"
        "  $('volcone-daily-note').all(function (n) { return n.tagName === 'BUTTON'; })[0].listeners.click[0](); out.retried = retried.slice();\n"
        f"  out.ok = await load({json.dumps(answer())});\n"
        "  out.stale = await load(new TypeError('fetch failed'));\n"
        f"  out.again = await load({json.dumps(answer('unavailable', 'no_prereg'))});\n"
        "  out.keyless = await load(fail(500));\n"
        f"  await load({json.dumps(answer())}); const count = asked.length; state.source.name = 'twelvedata';\n"
        f"  answers = [{json.dumps(answer(feed__source='twelvedata'))}]; dayCone.job.at = Date.now(); renderDayCone(); out.moved = view();\n"
        "  pollDayCone(); out.askedAtOnce = asked.length - count; await pause(); await pause(); out.other = view();\n"
    ))
    failed = got["failed"]
    assert failed["note"] == ["Урт хугацааны хүрээг авч чадсангүй. Сервер энэ хэсгийг одоогоор өгч чадахгүй байна (503). Автоматаар дахин оролдоно."
                              "Дахин оролдох"]  # fmt: skip
    assert failed["buttons"] == ["Дахин оролдох"] and got["retried"] == [True] and not failed["band"] and not failed["record"]
    assert got["ok"]["note"] is None and got["ok"]["band"]
    stale = got["stale"]
    assert stale["note"] == ["Хуучирсан · сүүлд амжилттай 12:00. Урт хугацааны хүрээ шинэчлэгдсэнгүй. Сервертэй холбогдож чадсангүй. "
                             "Автоматаар дахин оролдоно.Дахин оролдох"]  # fmt: skip
    assert stale["stale"] and stale["band"] and stale["edges"] == got["ok"]["edges"] and stale["rows"] == got["ok"]["rows"]
    # A failure after a keyless answer still draws no band.
    assert got["again"]["note"] and not got["again"]["stale"] and got["keyless"]["stale"] and not got["keyless"]["band"]
    assert got["keyless"]["note"][1].startswith("Энэ загварын урьдчилсан бүртгэл батлагдаагүй")
    # A held answer of another feed is never drawn, and the new feed is asked for at once.
    moved = got["moved"]
    assert moved["note"] == ["Эх үүсвэр солигдсон: шинэ эх үүсвэрийн хүрээг хүлээж байна."] and not moved["band"] and not moved["record"]
    assert got["askedAtOnce"] == 1 and got["other"]["band"]
