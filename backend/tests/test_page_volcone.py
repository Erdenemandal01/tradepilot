"""«Хэлбэлзлийн хүрээ» on «Шууд самбар» (GET /api/vol-cone; the volatility cone spec of 2026-12-20, sections 10 and 13).

The panel draws one cone per horizon from the server's answer: three lookbacks in one answer, the served market state's
records beside the bands (the back-test and the forward log, never pooled), the other state apart, and no coverage
figure typed into the page. These tests read index.html and app.js as text and run the real app.js functions in node
over a stand-in DOM (the helpers of test_page_text; their own stub answers [data-horizon] and [data-lookback]).
"""

from __future__ import annotations

import copy
import json
import re

from backend.tests.test_page_text import APP, CSS, FAKE_DOM, PAGE, TREE, js_part, js_parts, run_node

VOLCONE_PARTS = (
    "VOLCONE_HORIZONS", "VOLCONE_LOOKBACKS", "VOLCONE_STATES", "VOLCONE_STATUSES", "VOLCONE_STORE", "VOLCONE_EVERY_MS",
    "VOLCONE_MIN_PCT_N", "VOLCONE_SPAN", "VOLCONE_PRICES", "VOLCONE_BANDS", "VOLCONE_WORDS", "volcone", "volconeInt",
    "volconeIntervalOk", "volconeHitsOk", "volconeTallyOk", "volconeEvaluationOk", "volconeRecordOk", "volconePointsOk",
    "readVolCone", "volconeCount", "volconeDate", "volconeRecordWords", "volconeRecordCell", "volconeFillLine",
    "volconeReason", "volconeSvg", "renderVolConePlot", "renderVolConeHours", "volconeTable", "volconeRecordLines",
    "renderVolCone", "pollVolCone", "chooseVolConeHorizon", "chooseVolConeLookback",
)  # fmt: skip
AS_OF = 1797825600  # 2026-12-21 04:00 UTC (12:00 in Ulaanbaatar, a Monday), an M15 boundary
ANCHOR = 3650.0
NOW_S = AS_OF + 40
SPANS = {"4h": (900, 16), "24h": (3600, 24), "7d": (21600, 28)}
SHA = "0123456789abcdef" * 4


def cone_points(horizon: str, width: float = 1.0) -> list[dict]:
    step, steps = SPANS[horizon]
    out = []
    for k in range(steps + 1):
        s = width * k**0.5
        out.append({"step": k, "time": AS_OF + k * step, "p025": round(ANCHOR - 4 * s, 2), "p16": round(ANCHOR - 2 * s, 2),
                    "p50": round(ANCHOR + 0.05 * k, 2), "p84": round(ANCHOR + 2 * s, 2), "p975": round(ANCHOR + 4.2 * s, 2)})
    return out


def tally(n=60, i68=40, i95=57, n_path=60, s68=24, s95=53, **extra) -> dict:
    body = {"available": True, "reason": None, "rows": n, "n": n, "pending": 0, "unscorable": 0, "inside68": i68,
            "inside95": i95, "n_path": n_path, "stayed68": s68, "stayed95": s95, "weeks": 2, "interval68": None,
            "interval95": None, "by_origin_hour": {}}
    body.update(extra)
    return body


def backtest(**extra) -> dict:
    hours = {"00": {"n": 10, "inside68": 6, "inside95": 9}, "04": {"n": 30, "inside68": 21, "inside95": 29}}
    base = {"from": AS_OF - 91 * 86400, "to": AS_OF - 86400, "explored": {"n": 25, "inside68": 15, "inside95": 23},
            "by_origin_hour": hours}
    base.update(extra)
    return tally(**base)


def forward(**extra) -> dict:
    base = {"since": AS_OF - 3 * 86400, "rows": 4, "n": 3, "pending": 1, "unscorable": 0, "i68": 2, "i95": 3, "n_path": 3,
            "s68": 1, "s95": 2, "weeks": 1, "gate_met": False, "evaluation": None, "other_versions": 0, "other_prereg": 0,
            "by_origin_hour": {"04": {"n": 2, "inside68": 1, "inside95": 2}, "08": {"n": 1, "inside68": 1, "inside95": 1}}}
    base.update(extra)
    return tally(**base)


def record(open_back=None, open_fwd=None, closed_back=None, closed_fwd=None) -> dict:
    return {
        "open": {"backtest": open_back or backtest(), "forward": open_fwd or forward()},
        "closed": {"backtest": closed_back or backtest(n=17, i68=11, i95=16, n_path=17, s68=7, s95=14, by_origin_hour={},
                                                      explored={"n": 0, "inside68": 0, "inside95": 0}),
                   "forward": closed_fwd or tally(n=0, i68=0, i95=0, n_path=0, s68=0, s95=0, rows=0, since=None,
                                                  gate_met=False, evaluation=None, other_versions=0, other_prereg=0)},
    }


def model(name: str, horizon: str, state: str = "open", **extra) -> dict:
    points = cone_points(horizon, 1.0 if name == "3m" else 1.2)
    body = {"lookback": name, "lookback_days": {"3m": 91.0, "1y": 364.0}[name], "state": state, "available": True,
            "reason": None, "window_start": AS_OF - {"3m": 91, "1y": 364}[name] * 86400, "origins": 6200, "samples": 6200,
            "independent": 389 if name == "3m" else 52, "tail_weak": name != "3m", "missing_open_share": 0.0,
            "points": points, "end": {k: points[-1][k] for k in ("p025", "p16", "p50", "p84", "p975")}, "record": record()}
    body.update(extra)
    return body


def unavailable(name: str, reason: str = "history_too_short", **extra) -> dict:
    body = {"lookback": name, "lookback_days": None, "state": "open", "available": False, "reason": reason,
            "have_days": 374.8, "need_days": 728, "origins": 0, "samples": 0, "independent": None, "tail_weak": None,
            "points": [], "end": None,
            "record": record(open_back={"available": False, "reason": "not_measured"},
                             closed_back={"available": False, "reason": "not_measured"})}
    body.update(extra)
    return body


def answer(horizon: str = "4h", state: str = "open", status: str = "ready", **changes) -> dict:
    step, steps = SPANS[horizon]
    body = {
        "feed": {"source": "binance", "symbol": "XAUUSDT", "timeframe": "M15"},
        "model_version": 1, "status": status, "reason": None,
        "horizon": horizon, "horizon_seconds": step * steps, "step_seconds": step, "steps": steps,
        "as_of": AS_OF, "anchor": ANCHOR, "end_time": AS_OF + step * steps, "state": state,
        "touches_closed": horizon != "4h", "calendar": "New York hours with US summer time and CME's gold holiday schedule",
        "history": {"first_time": 1765440000, "last_time": AS_OF - 900, "candles": 35984, "span_days": 374.8,
                    "missing_open": 0,
                    "fill": {"state": "idle", "supported": True, "calls_today": 28, "cap_per_day": 120, "exhausted": True,
                             "wait_until": None}},
        "record_file": {"available": True, "reason": None, "generated_at": AS_OF - 65600, "data_last_time": AS_OF - 87300,
                        "explored": {"from": 1780272000, "to": 1797120000}},
        "prereg": {"file": "2026-12-20-volcone-v1.md", "sha256": SHA, "reason": None},
        "gate": {"min_scored": 300, "min_weeks": 12},
        "next_origin": AS_OF + 14400,
        "models": {"3m": model("3m", horizon, state), "1y": model("1y", horizon, state), "long": unavailable("long")},
    }
    for path, value in changes.items():
        node = body
        keys = path.split("__")
        for key in keys[:-1]:
            node = node[key]
        node[keys[-1]] = value
    return body


def evaluation(**extra) -> dict:
    body = {"evaluated_at": AS_OF - 86400, "n": 312, "weeks": 13, "inside68": 205, "inside95": 290,
            "interval68": [0.61, 0.70], "interval95": [0.89, 0.94], "verdict68": "ok", "verdict95": "narrow",
            "hours": {"04": 210, "08": 102}}
    body.update(extra)
    return body


# Their own stub: [data-horizon], [data-lookback] (and [data-i]) answer the nodes that carry that attribute.
STUB = r"""
FakeNode.prototype.querySelectorAll = function (selector) {
  const m = /^\[([a-z-]+)\]$/.exec(selector);
  return this.all(function (c) { return Boolean(m) && c.getAttribute(m[1]) !== null; });
};
FakeNode.prototype.closest = function () { return this; };
function group(id, attr, values) {
  const node = $(id);
  for (const v of values) { const b = new FakeNode('button'); b.setAttribute(attr, v); b.setAttribute('aria-pressed', 'false'); node.appendChild(b); }
  return node;
}
group('volcone-horizon', 'data-horizon', ['4h', '24h', '7d']);
group('volcone-lookback', 'data-lookback', ['3m', '1y', 'long']);
class AuthError extends Error {}
const state = { offset: 8, leaving: false, source: { name: 'binance', symbol: 'XAUUSDT' } };
const NOW_S = __NOW__;
function estimatedNow() { return NOW_S; }
function nowSeconds() { return NOW_S; }
const stored = {};
function readStore(key) { return Object.prototype.hasOwnProperty.call(stored, key) ? stored[key] : null; }
function writeStore(key, value) { stored[key] = String(value); }
function sourceFull() { return 'Binance ' + state.source.symbol; }
let screen = 'live';
function screenShown(name) { return screen === name; }
const panels = { candleWall: 0 };
const retried = [];
function retryPanel(job) { retried.push('volcone'); }
const asked = [];
let answers = [];
function getJSON(url) { asked.push(url); const next = answers.shift(); return next instanceof Error ? Promise.reject(next) : Promise.resolve(next); }
function fail(status, code) { const e = new Error('HTTP ' + status); e.status = status; e.code = code; e.retryAfter = 5; return e; }
function panelTick() { pollVolCone(); }
const pause = function () { return new Promise(function (r) { setTimeout(r, 0); }); };
async function load(horizon) {
  const job = volcone.job;
  const ok = await runPanelJob(job, '/api/vol-cone?horizon=' + horizon, function (body) { job.data = readVolCone(body, horizon); });
  renderVolCone();
  return ok;
}
function texts(node, tag) { return node.all(function (n) { return n.tagName === tag; }).map(function (n) { return n.textContent; }); }
function view() {
  const box = $('volcone-body');
  const svg = box.all(function (n) { return n.tagName === 'SVG' && n.getAttribute('role') === 'img'; });
  return {
    text: box.textContent, meta: $('volcone-meta').textContent, stale: box.classList.contains('is-stale'),
    buttons: texts(box, 'BUTTON'), errors: box.all(function (n) { return n.className.split(' ').indexOf('panel-error') !== -1; }).length,
    empties: box.all(function (n) { return n.className === 'empty'; }).map(function (n) { return n.textContent; }),
    plots: svg.length, tables: box.all(function (n) { return n.tagName === 'TABLE'; }).length,
    heads: box.all(function (n) { return n.tagName === 'TABLE'; }).map(function (t) { return texts(t, 'TH').filter(function (x, i) { return true; }); }),
    rows: box.all(function (n) { return n.tagName === 'TABLE'; }).map(function (t) {
      return t.all(function (n) { return n.tagName === 'TR'; }).map(function (r) { return r.children.map(function (c) { return c.textContent; }); });
    }),
    notes: texts(box, 'P'),
    pressed: ['volcone-horizon', 'volcone-lookback'].map(function (id) {
      return $(id).children.map(function (b) { return b.getAttribute('aria-pressed'); });
    }),
  };
}
"""


def script(body: str) -> str:
    return (
        FAKE_DOM
        + STUB.replace("__NOW__", str(NOW_S))
        + js_parts("MINUS", "DASH", "REQUEST_TIMEOUT_MS", "SVG_NS", "CIRCLE", "ICONS", "PANEL_FAIL_PAUSE_MS",
                   "PANEL_RETRY_MIN_MS", "PANEL_RETRY_MAX_MS", "PANEL_AFTER_CLOSE_MS", "COLOR")
        + js_parts("pad2", "shifted", "fmtClock", "fmtDay", "dayIndex", "fmtStamp", "fmtDateTime", "fmtDate", "fmtSigned",
                   "fmtPct", "fmtCount", "countOf", "fmtPrice", "zoneName", "tzText", "el", "icon", "cell", "show", "setText",
                   "storedChoice", "panelFailure", "panelErrorText", "panelErrorNode", "staleWords", "staleNode", "runPanelJob",
                   "panelDue", "gradeHeadCell")
        + js_parts(*VOLCONE_PARTS)
        + "(async function () {\n  const out = {};\n" + body + "  process.stdout.write(JSON.stringify(out));\n})();\n"
    )


def run(tmp_path, name: str, body: str):
    return run_node(tmp_path, name, script(body))


def volcone_block() -> str:
    start = APP.index("  const VOLCONE_HORIZONS = ")
    return APP[start:APP.index("  // --------------------------------------------------------------------- boot", start)]


def panel_markup() -> str:
    start = PAGE.index('<section id="volcone"')
    return PAGE[start:PAGE.index("</section>", start)]


def test_the_panel_sits_on_live_with_its_two_switches():
    section = TREE.by_id("volcone")
    assert section["tag"] == "section" and TREE.screen_of("volcone") == "live"
    assert {"card", "panel", "volcone-card"} <= set(section["attrs"]["class"].split())
    assert section["attrs"]["aria-labelledby"] == "volcone-title" and TREE.by_id("volcone-title")["text"].strip() == "Хэлбэлзлийн хүрээ"
    # Under the chart's lower cards: the last child of .live-lower, after «Сүүлийн дохио».
    lower = section["parents"][-1]
    assert lower["attrs"].get("class") == "live-lower"
    children = [n for n in TREE.nodes if n["parents"] and n["parents"][-1] is lower]
    assert children[-3] is section and [n["attrs"].get("id") for n in children[-4:]] == ["recent", "volcone", "volcone-now", "volcone-daily"]
    for ident, attr, label_id, label, options in (
        ("volcone-horizon", "data-horizon", "volcone-horizon-label", "Хугацаа",
         [("4h", "4 цаг", "true"), ("24h", "24 цаг", "false"), ("7d", "7 хоног", "false")]),
        ("volcone-lookback", "data-lookback", "volcone-lookback-label", "Түүхийн загвар",
         [("3m", "3 сар", "true"), ("1y", "1 жил", "false"), ("long", "Урт хугацаа", "false")]),
    ):
        group = TREE.by_id(ident)
        assert group["attrs"]["role"] == "group" and group["attrs"]["aria-labelledby"] == label_id
        assert TREE.by_id(label_id)["text"].strip() == label and section in group["parents"]
        buttons = [n for n in TREE.nodes if group in n["parents"] and n["tag"] == "button"]
        assert [(b["attrs"][attr], b["text"].strip(), b["attrs"]["aria-pressed"]) for b in buttons] == options
        assert all(b["attrs"]["type"] == "button" for b in buttons)
    for ident in ("volcone-meta", "volcone-body", "volcone-rule"):
        assert section in TREE.by_id(ident)["parents"], ident
    assert "Ачаалж байна" in TREE.by_id("volcone-body")["text"]
    # The look is the page's own: variables only, full width in the lower grid, dimmed when stale.
    assert ".volcone-card {\n  grid-column: 1 / -1;" in CSS.replace("\r\n", "\n")
    rules = CSS[CSS.index("/* «Хэлбэлзлийн хүрээ»"):CSS.index("/* ---------- «Таамаг»")]
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", rules) and "rgba(" not in rules
    assert "var(--warn-line)" in rules and ".volcone-body.is-stale .volcone-plot" in rules


def test_the_words_separate_intervals_from_targets():
    markup = panel_markup()
    for words in ("<strong>Хүрээ нь зорилт биш.</strong>", "Ирээдүйд мөн тийм байна гэсэн амлалт биш",
                  "Дээд (↑) ба доод (↓) хагас нь нэг тархалтын хоёр тал. Аль тал руу явахыг таамагладаггүй: дохио биш.",
                  "Түүхэн шалгалт: өнгөрсөн өгөгдөл дээр давтан тооцсон дүн.", "батлах нотолгоо биш",
                  "Шууд бүртгэл: хүрээг хугацаа эхлэхэд нэг удаа бичиж", "Бичлэг зөвхөн сервер ажиллаж байсан цагт үүснэ.",
                  "«Бүх хугацаанд дотор» гэдэг нь", "Хэвийн тархалт гэж үздэггүй."):
        assert words in markup, words
    assert "дохио биш, зорилт биш" in markup  # the tag's title
    assert not re.search(r"[сС]игнал", markup + volcone_block())
    # The old chart cone points to the panel instead of a typed figure.
    check = TREE.by_id("range-cone-check")
    assert "hidden" not in check["attrs"] and "«Хэлбэлзлийн хүрээ» самбараас" in check["text"]
    assert "Бусад интервалд хэмжээгүй." in check["text"]
    sync = js_part("syncRangeCone")
    assert "«Хэлбэлзлийн хүрээ» самбараас харна уу." in sync and "range-cone-check" not in sync


def test_no_coverage_figure_is_typed_into_the_page():
    assert "CONE_COVERED" not in APP
    assert "103 хаалтын" not in APP and "103 хаалтын" not in PAGE
    for text in (volcone_block(), panel_markup()):
        # The band names 68 and 95 are the only figures with a percent sign; the percentile list carries none.
        assert set(re.findall(r"(\d+(?:\.\d+)?)%", text)) <= {"68", "95"}
        assert not re.search(r"\d\s*/\s*\d", text)
    assert set(re.findall(r"(\d+)%", volcone_block())) == {"68", "95"}
    assert "2.5, 16, 50, 84, 97.5 дахь хувийн цэг" in panel_markup()
    # A rate is worked out from the server's counts only, and only from VOLCONE_MIN_PCT_N rows on.
    assert "const VOLCONE_MIN_PCT_N = 20;" in APP and "(100 * hit / n).toFixed(1)" in js_part("volconeCount")


def test_an_answer_of_another_feed_or_shape_is_refused_in_node(tmp_path):
    good = answer()
    broken = {
        "symbol": answer(feed__symbol="XAUUSD"), "source": answer(feed__source="twelvedata"), "tf": answer(feed__timeframe="H1"),
        "horizon": answer(horizon="24h"), "status": answer(status="later"), "models": answer(models={"3m": model("3m", "4h")}),
        "gate": answer(gate={"min_scored": 0, "min_weeks": 12}), "as_of": answer(as_of=AS_OF + 60),
        "end": answer(end_time=AS_OF + 3600), "steps": answer(steps=15), "span": answer(horizon_seconds=7200),
        "anchor": answer(anchor=0), "state": answer(state="weekend"),
    }
    m = good["models"]["3m"]
    for name, change in (
        ("step", lambda b: b["models"]["3m"]["points"][3].__setitem__("step", 4)),
        ("time", lambda b: b["models"]["3m"]["points"][3].__setitem__("time", AS_OF + 1)),
        ("order", lambda b: b["models"]["3m"]["points"][3].__setitem__("p16", m["points"][3]["p50"] + 1)),
        ("zero", lambda b: b["models"]["3m"]["points"][0].__setitem__("p975", ANCHOR + 1)),
        ("end", lambda b: b["models"]["3m"]["end"].__setitem__("p84", 1.0)),
        ("count", lambda b: b["models"]["3m"]["points"].pop()),
        ("mstate", lambda b: b["models"]["1y"].__setitem__("state", "closed")),
        ("independent", lambda b: b["models"]["3m"].__setitem__("independent", 0)),
        ("tail", lambda b: b["models"]["3m"].__setitem__("tail_weak", None)),
        ("noreason", lambda b: b["models"]["long"].__setitem__("reason", "")),
        ("inside", lambda b: b["models"]["3m"]["record"]["open"]["backtest"].__setitem__("inside68", 58)),
        ("over", lambda b: b["models"]["3m"]["record"]["closed"]["forward"].__setitem__("inside95", 1)),
        ("stayed", lambda b: b["models"]["3m"]["record"]["open"]["forward"].__setitem__("stayed68", 3)),
        ("path", lambda b: b["models"]["3m"]["record"]["open"]["forward"].__setitem__("n_path", 4)),
        ("interval", lambda b: b["models"]["3m"]["record"]["open"]["backtest"].__setitem__("interval68", [0.7, 0.6])),
        ("share", lambda b: b["models"]["3m"]["record"]["open"]["backtest"].__setitem__("interval95", [0.9, 1.2])),
        ("hour", lambda b: b["models"]["3m"]["record"]["open"]["backtest"]["by_origin_hour"].__setitem__("25", {"n": 1, "inside68": 0, "inside95": 0})),
        ("closedstate", lambda b: b["models"]["3m"]["record"].pop("closed")),
        ("noavail", lambda b: b["models"]["3m"]["record"]["open"]["forward"].pop("available")),
        ("warm", lambda b: (b.__setitem__("status", "warming_up"))),
    ):
        body = copy.deepcopy(good)
        change(body)
        broken[name] = body
    got = run(tmp_path, "volcone_read.js", (
        f"  const good = {json.dumps(good)};\n"
        f"  const broken = {json.dumps(broken)};\n"
        "  out.good = readVolCone(good, '4h') === good;\n"
        "  out.refused = {}; for (const name of Object.keys(broken)) {\n"
        "    try { readVolCone(broken[name], name === 'horizon' ? '4h' : '4h'); out.refused[name] = false; }\n"
        "    catch (e) { out.refused[name] = /^vol cone: /.test(e.message); } }\n"
        f"  const warming = {json.dumps(answer(status='warming_up', as_of=None, anchor=None, end_time=None, state=None, models={'3m': unavailable('3m', 'no_candles'), '1y': unavailable('1y', 'no_candles'), 'long': unavailable('long', 'no_candles')}))};\n"
        "  out.warming = readVolCone(warming, '4h') === warming;\n"
        f"  const bare = {json.dumps(answer(models={'3m': {**model('3m', '4h'), 'record': None}, '1y': model('1y', '4h'), 'long': unavailable('long')}))};\n"
        "  out.bare = readVolCone(bare, '4h') === bare;\n"
        "  state.source.symbol = 'XAUUSD'; try { readVolCone(good, '4h'); out.moved = false; } catch (e) { out.moved = true; }\n"
    ))
    assert got["good"] is True and got["warming"] is True and got["bare"] is True and got["moved"] is True
    assert got["refused"] == {name: True for name in broken}, [k for k, v in got["refused"].items() if not v]


def test_counts_always_carry_n_and_small_n_shows_no_rate_in_node(tmp_path):
    got = run(tmp_path, "volcone_count.js", (
        "  out.cases = [[0, 0], [0, 7], [3, 7], [19, 19], [13, 20], [40, 60], [1234, 2000]].map(function (c) { return volconeCount(c[0], c[1]); });\n"
    ))
    assert got["cases"] == ["0 үнэлэгдсэн", "0 / 7 · цөөн тул хувь тооцоогүй", "3 / 7 · цөөн тул хувь тооцоогүй",
                            "19 / 19 · цөөн тул хувь тооцоогүй", "13 / 20 (65.0%)", "40 / 60 (66.7%)", "1,234 / 2,000 (61.7%)"]


def test_a_missing_record_is_words_never_zero_in_node(tmp_path):
    zero = tally(n=0, i68=0, i95=0, n_path=0, s68=0, s95=0, rows=0, since=None, gate_met=False, evaluation=None)
    got = run(tmp_path, "volcone_missing.js", (
        f"  const zero = {json.dumps(zero)};\n"
        "  out.noRecord = volconeRecordCell({ available: false, reason: 'no_record' }, '68', 'inside');\n"
        "  out.otherFeed = volconeRecordCell({ available: false, reason: 'other_feed' }, '95', 'inside');\n"
        "  out.notMeasured = volconeRecordCell({ available: false, reason: 'not_measured' }, '68', 'inside');\n"
        "  out.noPrereg = volconeRecordCell({ available: false, reason: 'no_prereg' }, '68', 'stayed');\n"
        "  out.changed = volconeRecordCell({ available: false, reason: 'prereg_changed' }, '95', 'inside');\n"
        "  out.unknown = volconeRecordCell({ available: false, reason: 'something_new' }, '95', 'inside');\n"
        "  out.absent = volconeRecordCell(undefined, '68', 'inside');\n"
        "  out.zero = volconeRecordCell(zero, '68', 'inside'); out.zeroStayed = volconeRecordCell(zero, '95', 'stayed');\n"
        "  out.pending = volconeRecordCell(Object.assign({}, zero, { pending: 2, unscorable: 1 }), '68', 'inside');\n"
    ))
    assert got["noRecord"] == "Түүхэн шалгалтын бүртгэл алга."
    assert got["otherFeed"] == "Түүхэн шалгалтын бүртгэл өөр эх үүсвэр эсвэл өөр загварынх: ашиглаагүй."
    assert got["notMeasured"] == "Энэ загварыг түүхэн шалгалтад хэмжээгүй."
    assert got["noPrereg"] == "Шууд бүртгэл эхлээгүй."
    assert got["changed"] == "Урьдчилсан бүртгэлийн файл өөрчлөгдсөн: шууд бүртгэл зогссон."
    assert got["absent"] == "Бүртгэлийн мэдээлэл ирээгүй." and got["unknown"] == "Бүртгэл одоогоор алга."
    for name in ("noRecord", "otherFeed", "notMeasured", "noPrereg", "changed", "absent", "unknown"):
        assert not re.search(r"\d", got[name]), name  # words, never a number
    assert got["zero"] == "0 үнэлэгдсэн · завсар тооцоогүй · n = 0" and got["zeroStayed"] == "0 үнэлэгдсэн"
    assert got["pending"] == "0 үнэлэгдсэн · завсар тооцоогүй · n = 0 · хүлээгдэж буй 2 · үнэлэх боломжгүй 1"


def test_the_record_shown_is_the_served_market_states_and_the_other_is_apart_in_node(tmp_path):
    closed = answer(state="closed")
    for name in ("3m", "1y"):
        closed["models"][name]["state"] = "closed"
    got = run(tmp_path, "volcone_states.js", (
        f"  answers = [{json.dumps(answer())}, {json.dumps(closed)}];\n"
        "  await load('4h'); out.open = view();\n"
        "  volcone.job.at = 0; await load('4h'); out.closed = view();\n"
    ))
    opened, shut = got["open"], got["closed"]
    assert "Зах зээлийн төлөв: нээлттэй." in opened["text"] and "Зах зээлийн төлөв: хаалттай (амралтын өдөр, баяр)." in shut["text"]
    # The table's record columns are the served state's: open 40 / 60 in the back-test, closed 11 / 17.
    head, row68, row95 = opened["rows"][0]
    assert head == ["Хүрээ", "Доод хязгаар", "Дээд хязгаар", "Түүхэн шалгалт: хаалт дотор", "Шууд бүртгэл: хаалт дотор",
                    "Шууд бүртгэл: бүх хугацаанд дотор"]
    assert row68[0] == "68%" and row68[3].startswith("40 / 60 (66.7%) · завсар тооцоогүй · n = 60")
    assert row68[4] == "2 / 3 · цөөн тул хувь тооцоогүй · завсар тооцоогүй · n = 3 · хүлээгдэж буй 1"
    assert row68[5] == "1 / 3 · цөөн тул хувь тооцоогүй · хүлээгдэж буй 1" and row95[0] == "95%"
    assert "Бүртгэл: зах зээл нээлттэй үед эхэлсэн хүрээнүүд." in opened["text"]
    # The other state is apart, in its own sentence, never added in.
    other = [n for n in opened["notes"] if n.startswith("Нөгөө төлөв (хаалттай) тусдаа бүртгэлтэй:")]
    assert other and "түүхэн шалгалт 68% 11 / 17 · цөөн тул хувь тооцоогүй" in other[0] and "шууд бүртгэл 68% 0 үнэлэгдсэн" in other[0]
    assert "51 / 77" not in opened["text"] and "51" not in row68[3]  # never 40 + 11 over 60 + 17
    assert shut["rows"][0][1][3].startswith("11 / 17 · цөөн тул хувь тооцоогүй")
    assert "Бүртгэл: зах зээл хаалттай үед эхэлсэн хүрээнүүд." in shut["text"]
    assert any(n.startswith("Нөгөө төлөв (нээлттэй) тусдаа бүртгэлтэй: түүхэн шалгалт 68% 40 / 60 (66.7%)") for n in shut["notes"])
    # Source and time beside the numbers.
    assert opened["meta"] == "Эх үүсвэр: Binance XAUUSDT · M15 хаалт 12:00 → 16:00 UTC+8 · суурь үнэ 3650.00"
    assert "Түүхэн шалгалт: 2026.09.21–2026.12.20, 2026.12.20 17:46-нд тооцсон." in opened["notes"]
    assert any(n.startswith("Үүнээс 2026.06.01–2026.12.13 хугацааг загвар сонгохдоо урьдчилан харсан: 68% 15 / 25 (60.0%)") for n in opened["notes"])
    assert "Шууд бүртгэл: 2026.12.18 12:00-ээс. Дараагийн бичлэг 16:00." in opened["notes"]
    assert "Дүгнэлт хийхэд эрт: 3 / 300 үнэлэгдсэн, 1 / 12 долоо хоног." in opened["notes"]


def test_the_weak_tail_and_the_hours_table_show_in_node(tmp_path):
    day = answer("24h")
    got = run(tmp_path, "volcone_hours.js", (
        f"  answers = [{json.dumps(answer())}];\n"
        "  await load('4h'); out.three = view();\n"
        "  chooseVolConeLookback('1y'); out.year = view();\n"
        f"  volcone.horizon = '24h'; answers = [{json.dumps(day)}]; await load('24h'); out.day = view();\n"
    ))
    three, year, day_view = got["three"], got["year"], got["day"]
    assert not any("95%-ийн зах сул" in n for n in three["notes"])
    assert "95%-ийн зах сул: давхцахгүй 52 үе л бий." in year["notes"]
    assert "6,200 түүхэн жишээ · давхцахгүй 389 үе · 2026.09.21-ээс" in three["notes"]
    # 4 h: the hours table of the served state, by origin hour in the display zone (UTC beside it).
    hours = three["rows"][1]
    assert hours[0] == ["Эхэлсэн цаг (Улаанбаатар)", "Түүхэн шалгалт 68%", "Түүхэн шалгалт 95%", "Шууд бүртгэл 68%", "Шууд бүртгэл 95%"]
    assert hours[1:] == [["08:00 (00:00 UTC)", "6 / 10 · цөөн тул хувь тооцоогүй", "9 / 10 · цөөн тул хувь тооцоогүй", "—", "—"],
                         ["12:00 (04:00 UTC)", "21 / 30 (70.0%)", "29 / 30 (96.7%)", "1 / 2 · цөөн тул хувь тооцоогүй",
                          "2 / 2 · цөөн тул хувь тооцоогүй"],
                         ["16:00 (08:00 UTC)", "—", "—", "1 / 1 · цөөн тул хувь тооцоогүй", "1 / 1 · цөөн тул хувь тооцоогүй"]]
    assert "Эхэлсэн цагаар (4 цагийн хүрээ)" in three["notes"]
    assert day_view["tables"] == 1 and "Эхэлсэн цагаар" not in day_view["text"]
    assert "Энэ хугацаанд алтны зах зээлийн хаалттай цаг (амралтын өдөр, завсарлага) орно." in day_view["notes"]
    assert "Энэ хугацаанд алтны зах зээлийн хаалттай цаг" not in three["text"]
    assert three["pressed"] == [["true", "false", "false"], ["true", "false", "false"]]
    assert year["pressed"] == [["true", "false", "false"], ["false", "true", "false"]]


def test_the_evaluation_sentence_carries_n_weeks_hours_and_intervals_in_node(tmp_path):
    body = answer()
    body["models"]["3m"]["record"]["open"]["forward"] = forward(n=312, rows=315, i68=205, i95=290, n_path=300, s68=120,
                                                                s95=250, weeks=13, gate_met=True, evaluation=evaluation())
    no_hours = copy.deepcopy(body)
    no_hours["models"]["3m"]["record"]["open"]["forward"]["evaluation"]["hours"] = {}
    wrong = copy.deepcopy(body)
    wrong["models"]["3m"]["record"]["open"]["forward"]["evaluation"]["verdict95"] = "ok"  # its interval lies below 95%
    no_weeks = copy.deepcopy(body)
    del no_weeks["models"]["3m"]["record"]["open"]["forward"]["evaluation"]["weeks"]
    gate = answer()
    gate["models"]["3m"]["record"]["open"]["forward"] = forward(n=301, rows=301, i68=200, i95=280, n_path=300, s68=120,
                                                                s95=250, weeks=12, gate_met=True, evaluation=None)
    got = run(tmp_path, "volcone_eval.js", (
        f"  answers = [{json.dumps(body)}]; await load('4h'); out.view = view();\n"
        f"  const bad = [{json.dumps(no_hours)}, {json.dumps(wrong)}, {json.dumps(no_weeks)}];\n"
        "  out.refused = bad.map(function (b) { try { readVolCone(b, '4h'); return false; } catch (e) { return true; } });\n"
        f"  volcone.job.at = 0; answers = [{json.dumps(gate)}]; await load('4h'); out.gate = view();\n"
    ))
    sentence = [n for n in got["view"]["notes"] if n.startswith("Урьдчилан тогтоосон шалгалт")]
    assert sentence == ["Урьдчилан тогтоосон шалгалт (2026.12.20; n = 312, 13 долоо хоног; эхэлсэн цаг: 04:00 UTC (210), "
                        "08:00 UTC (102)): 68% нэрлэсэн хувиас ялгаа илрээгүй (61.0–70.0%), 95% хүрээ нарийн гарсан (89.0–94.0%)."]
    assert "Дүгнэлт хийхэд эрт" not in got["view"]["text"]
    assert got["refused"] == [True, True, True]
    # The gate is met but nothing is frozen yet: no verdict word, the counts only.
    gate_text = got["gate"]["text"]
    for word in ("нэрлэсэн хувиас ялгаа илрээгүй", "хүрээ нарийн гарсан", "хүрээ өргөн гарсан"):
        assert word not in gate_text
    assert "Урьдчилан тогтоосон босгод хүрсэн (301 үнэлэгдсэн, 12 долоо хоног)" in gate_text


def test_an_unavailable_lookback_says_history_too_short_with_the_reason_in_node(tmp_path):
    cases = {
        "history_too_short": {"have_days": 374.8, "need_days": 728},
        "too_few_independent": {"independent": 13, "need": 40},
        "history_holes": {"missing_open_share": 0.034},
        "too_few_samples": {"samples": 412, "need": 1000},
        "invalid_history": {}, "no_candles": {}, "stale": {}, "unknown_new_code": {},
    }
    filling = answer(history__fill={"state": "filling", "supported": True, "calls_today": 3, "cap_per_day": 120,
                                    "exhausted": False, "wait_until": None})
    got = run(tmp_path, "volcone_reason.js", (
        f"  const data = {json.dumps(answer('7d'))}; const cases = {json.dumps(cases)};\n"
        "  out.reasons = {}; for (const name of Object.keys(cases)) {\n"
        "    out.reasons[name] = volconeReason(Object.assign({ available: false, reason: name }, cases[name]), data); }\n"
        f"  const filling = {json.dumps(filling)};\n"
        "  out.filling = volconeReason({ available: false, reason: 'history_too_short', have_days: 12.5, need_days: 91 }, filling);\n"
        "  for (const s of ['capped', 'paused', 'unsupported']) { filling.history.fill.state = s; out[s] = volconeFillLine(filling.history); }\n"
        f"  answers = [{json.dumps(answer())}]; await load('4h'); chooseVolConeLookback('long'); out.long = view();\n"
    ))
    r = got["reasons"]
    tail = " Хадгалсан түүх: 2025.12.11–2026.12.21 (374.8 өдөр). Эх үүсвэрт үүнээс өмнөх лаа алга."
    assert r["history_too_short"] == ("Түүх хүрэлцэхгүй: энэ загварт 728 өдрийн түүх хэрэгтэй, энэ эх үүсвэрт 374.8 өдрийнх бий "
                                      "(2025.12.11-ээс эхэлсэн)." + tail)
    assert r["too_few_independent"] == ("Түүх хүрэлцэхгүй: энэ түүхэнд 7 хоногийн давхцахгүй 13 үе л багтана (40 хэрэгтэй). "
                                        "Урт загвар сонгоно уу." + tail)
    assert r["history_holes"] == "Түүх хүрэлцэхгүй: энэ хугацааны лааны 3.4% нь дутуу." + tail
    assert r["too_few_samples"] == "Түүх хүрэлцэхгүй: зах зээлийн энэ төлөвт 412 жишээ (1,000 хэрэгтэй)." + tail
    assert r["invalid_history"] == "Лааны өгөгдөл бүрэн бус байна." + tail
    assert r["no_candles"] == "Эх үүсвэрийн M15 лаа одоогоор алга." + tail
    assert r["stale"].startswith("Сүүлийн M15 лаа хоцорсон") and r["unknown_new_code"].startswith("Энэ загвар одоогоор бэлэн биш.")
    assert got["filling"].endswith("Хуучин лааг татаж байна: одоогоор 374.8 өдөр.")
    assert got["capped"] == "Өнөөдрийн татах хязгаарт хүрсэн: маргааш үргэлжилнэ."
    # "paused" follows a refused call and a failed one alike: the words name neither a refusal nor a failure's cause
    assert got["paused"] == "Хуучин лааг татах сүүлийн оролдлого амжилтгүй болсон: дараа дахин оролдоно."
    assert "татгалзсан" not in got["paused"]
    assert got["unsupported"] == "Энэ эх үүсвэр хуучин лааг өгдөггүй: түүх зөвхөн сервер ажиллах үед хуримтлагдана."
    # «Урт хугацаа» on today's feed: no plot, no prices, the reason, and the record table's counts still there.
    long_view = got["long"]
    assert long_view["plots"] == 0 and "Түүх хүрэлцэхгүй: энэ загварт 728 өдрийн түүх хэрэгтэй" in long_view["text"]
    head, row68, _ = long_view["rows"][0]
    assert head == ["Хүрээ", "Түүхэн шалгалт: хаалт дотор", "Шууд бүртгэл: хаалт дотор", "Шууд бүртгэл: бүх хугацаанд дотор"]
    assert row68 == ["68%", "Энэ загварыг түүхэн шалгалтад хэмжээгүй.",
                     "2 / 3 · цөөн тул хувь тооцоогүй · завсар тооцоогүй · n = 3 · хүлээгдэж буй 1",
                     "1 / 3 · цөөн тул хувь тооцоогүй · хүлээгдэж буй 1"]
    assert "Төв (медиан)" not in long_view["text"] and long_view["pressed"][1] == ["false", "false", "true"]
    # No cone, so the server writes no forward row for it: its record's start is shown, no next record announced.
    assert "Шууд бүртгэл: 2026.12.18 12:00-ээс." in long_view["notes"]
    assert not any("Дараагийн бичлэг" in n for n in long_view["notes"])
    # The other state apart: a record that is not there is said once, in its own words.
    assert ("Нөгөө төлөв (хаалттай) тусдаа бүртгэлтэй: Энэ загварыг түүхэн шалгалтад хэмжээгүй; шууд бүртгэл 68% 0 үнэлэгдсэн"
            in " ".join(long_view["notes"]))


def test_the_plot_draws_one_distribution_in_two_halves_with_words_in_node(tmp_path):
    got = run(tmp_path, "volcone_plot.js", (
        f"  const data = {json.dumps(answer())};\n"
        "  const host = new FakeNode('div'); renderVolConePlot(host, data, data.models['3m']);\n"
        "  const svg = host.children[0];\n"
        "  out.svg = { tag: svg.tagName, viewBox: svg.getAttribute('viewBox'), role: svg.getAttribute('role'), label: svg.getAttribute('aria-label') };\n"
        "  out.polygons = svg.all(function (n) { return n.tagName === 'POLYGON'; }).map(function (p) {\n"
        "    return { band: p.getAttribute('data-band'), fill: p.getAttribute('fill'), opacity: p.getAttribute('fill-opacity'),\n"
        "      points: p.getAttribute('points').split(' ').map(function (xy) { return xy.split(',').map(Number); }) }; });\n"
        "  const median = svg.all(function (n) { return n.tagName === 'POLYLINE'; })[0];\n"
        "  out.median = { dash: median.getAttribute('stroke-dasharray'), stroke: median.getAttribute('stroke'),\n"
        "    points: median.getAttribute('points').split(' ').map(function (xy) { return xy.split(',').map(Number); }) };\n"
        "  out.dots = svg.all(function (n) { return n.tagName === 'CIRCLE'; }).length;\n"
        "  out.texts = svg.all(function (n) { return n.tagName === 'TEXT'; }).map(function (n) { return n.textContent; });\n"
        "  out.colors = { up: COLOR.up, down: COLOR.down, muted: COLOR.muted };\n"
    ))
    assert got["svg"] == {"tag": "SVG", "viewBox": "0 0 540 190", "role": "img",
                          "label": "4 цагийн хүрээ: 68% 3642.00–3658.00, 95% 3634.00–3666.80, төв 3650.80"}
    polygons = got["polygons"]
    colors = got["colors"]
    assert [(p["band"], p["fill"], p["opacity"]) for p in polygons] == [
        ("p84-p975", colors["up"], "0.14"), ("p50-p84", colors["up"], "0.30"),
        ("p16-p50", colors["down"], "0.30"), ("p025-p16", colors["down"], "0.14")]
    assert got["median"]["stroke"] == colors["muted"] and got["median"]["dash"] and got["dots"] == 1
    median = {x: y for x, y in got["median"]["points"]}
    for p in polygons:
        half = len(p["points"]) // 2
        edge_ys = [y for x, y in p["points"]]
        mid_ys = [median[x] for x, y in p["points"][:half]]
        if p["fill"] == colors["up"]:  # the up fills lie on or above the median (smaller y), the down fills below
            assert all(y <= m + 1e-9 for y, m in zip(edge_ys[:half], mid_ys)), p["band"]
        else:
            assert all(y >= m - 1e-9 for y, m in zip(edge_ys[:half], mid_ys)), p["band"]
    texts = got["texts"]
    assert texts[:2] == ["↑ өсөх тал", "↓ буурах тал"]
    assert texts[2:7] == ["95% ↑ 3666.80", "68% ↑ 3658.00", "Төв 3650.80", "68% ↓ 3642.00", "95% ↓ 3634.00"]
    assert texts[7:] == ["12:00", "14:00", "16:00"]


def test_a_failed_refresh_keeps_the_old_cone_under_stale_words_in_node(tmp_path):
    got = run(tmp_path, "volcone_stale.js", (
        "  renderVolCone(); out.loading = view();\n"
        "  answers = [fail(503)]; await load('4h'); out.failed = view();\n"
        "  $('volcone-body').all(function (n) { return n.tagName === 'BUTTON'; })[0].listeners.click[0](); out.retried = retried.slice();\n"
        f"  answers = [{json.dumps(answer())}]; volcone.job.at = 0; await load('4h'); out.ok = view();\n"
        "  answers = [new TypeError('fetch failed')]; volcone.job.at = 0; await load('4h'); out.stale = view();\n"
        f"  answers = [{json.dumps(answer(status='stale', reason='feed_late'))}]; volcone.job.at = 0; await load('4h'); out.server = view();\n"
        f"  answers = [{json.dumps(answer(status='unavailable', reason='feed_down', as_of=None, anchor=None, end_time=None, state=None, models={'3m': unavailable('3m', 'no_candles'), '1y': unavailable('1y', 'no_candles'), 'long': unavailable('long', 'no_candles')}))}];\n"
        "  volcone.job.at = 0; await load('4h'); out.down = view();\n"
        f"  answers = [{json.dumps(answer(status='warming_up', as_of=None, anchor=None, end_time=None, state=None, history__fill={'state': 'filling', 'supported': True, 'calls_today': 1, 'cap_per_day': 120, 'exhausted': False, 'wait_until': None}, models={'3m': unavailable('3m', 'no_candles'), '1y': unavailable('1y', 'no_candles'), 'long': unavailable('long', 'no_candles')}))}];\n"
        "  volcone.job.at = 0; await load('4h'); out.warm = view();\n"
        "  state.source.name = 'twelvedata'; renderVolCone(); out.feed = view();\n"
    ))
    assert got["loading"]["empties"] == ["Ачаалж байна"] and got["loading"]["buttons"] == []
    failed = got["failed"]
    assert failed["text"].startswith("Хэлбэлзлийн хүрээг авч чадсангүй. Сервер энэ хэсгийг одоогоор өгч чадахгүй байна (503).")
    assert failed["buttons"] == ["Дахин оролдох"] and failed["errors"] == 1 and failed["plots"] == 0 and not failed["stale"]
    assert "Хоосон" not in failed["text"] and got["retried"] == ["volcone"]
    assert got["ok"]["plots"] == 1 and got["ok"]["errors"] == 0 and not got["ok"]["stale"]
    stale = got["stale"]
    assert stale["stale"] is True and stale["plots"] == 1 and stale["buttons"] == ["Дахин оролдох"]
    assert stale["text"].startswith("Хуучирсан · сүүлд амжилттай 12:00. Хэлбэлзлийн хүрээ шинэчлэгдсэнгүй. Сервертэй холбогдож чадсангүй.")
    server = got["server"]
    assert server["stale"] is True and server["plots"] == 1 and server["errors"] == 0
    assert "Ханшийн мэдээлэл хоцорсон: сүүлийн хаалт 12:00-ийн хүрээ. Ханшийн урсгал хоцорч байна." in server["notes"]
    assert got["down"]["empties"] == ["Эх үүсвэрийн M15 лаа одоогоор алга. Ханшийн урсгал тасарсан."] and got["down"]["plots"] == 0
    assert got["warm"]["empties"] == ["Лааны түүхийг ачаалж байна. Хуучин лааг татаж байна: одоогоор 374.8 өдөр."]
    # A held answer of another feed is never drawn.
    assert got["feed"]["empties"] == ["Эх үүсвэр солигдсон: шинэ эх үүсвэрийн хүрээг хүлээж байна."] and got["feed"]["plots"] == 0


def test_the_time_of_the_last_good_answer_gets_its_date_when_the_day_turns_in_node(tmp_path):
    got = run(tmp_path, "volcone_midnight.js", (
        f"  answers = [{json.dumps(answer())}]; await load('4h');\n"
        "  answers = [new TypeError('fetch failed')]; volcone.job.at = 0; await load('4h'); out.today = view().text;\n"
        "  estimatedNow = function () { return NOW_S + 86400; }; renderVolCone(); out.tomorrow = view().text; out.words = staleWords(volcone.job);\n"
    ))
    assert got["today"].startswith("Хуучирсан · сүүлд амжилттай 12:00. ")
    assert re.fullmatch(r"Хуучирсан · сүүлд амжилттай \d\d\.\d\d 12:00", got["words"]) and got["tomorrow"].startswith(got["words"] + ". ")


def test_the_lookback_switch_asks_nothing_and_the_horizon_switch_asks_at_once_in_node(tmp_path):
    got = run(tmp_path, "volcone_requests.js", (
        f"  answers = [{json.dumps(answer())}, {json.dumps(answer('24h'))}];\n"
        "  pollVolCone(); out.first = asked.slice(); out.busy = volcone.job.busy;\n"
        "  pollVolCone(); out.notTwice = asked.length;\n"
        "  chooseVolConeLookback('1y'); out.lookback = asked.length; out.storedLookback = stored['tradepilot.volcone.lookback'];\n"
        "  chooseVolConeHorizon('24h'); out.horizon = asked.slice(); out.storedHorizon = stored['tradepilot.volcone.horizon'];\n"
        "  await pause(); await pause();\n"
        "  out.held = volcone.job.data && volcone.job.data.horizon; out.view = view();\n"
        "  pollVolCone(); out.settled = asked.length;\n"
        "  screen = 'history'; volcone.job.at = 0; pollVolCone(); out.hidden = asked.length;\n"
        "  screen = 'live'; chooseVolConeHorizon('banana'); out.bad = [volcone.horizon, asked.length];\n"
    ))
    assert got["first"] == ["/api/vol-cone?horizon=4h"] and got["busy"] is True and got["notTwice"] == 1
    assert got["lookback"] == 1 and got["storedLookback"] == "1y"
    assert got["horizon"] == ["/api/vol-cone?horizon=4h", "/api/vol-cone?horizon=24h"] and got["storedHorizon"] == "24h"
    # The late 4 h answer is dropped (sequence numbers); the 24 h one is drawn with the lookback chosen meanwhile.
    assert got["held"] == "24h" and got["view"]["pressed"] == [["false", "true", "false"], ["false", "true", "false"]]
    assert "95%-ийн зах сул" in got["view"]["text"]
    assert got["settled"] == 2 and got["hidden"] == 2 and got["bad"] == ["24h", 2]


def test_the_panel_is_wired_and_polled():
    wire = js_part("wirePanels")
    assert "on('volcone-horizon', 'click', function (event) {" in wire and "on('volcone-lookback', 'click', function (event) {" in wire
    assert "chooseVolConeHorizon(button.getAttribute('data-horizon'));" in wire and "safe(renderVolCone);" in wire
    tick = js_part("panelTick")
    assert "    pollWeek();\n    pollVolCone();\n" in tick.replace("\r\n", "\n")
    poll = js_part("pollVolCone")
    assert "runPanelJob(job, '/api/vol-cone?horizon=' + encodeURIComponent(horizon), function (body) {" in poll
    assert "screenShown('live')" in poll and "panelDue(job, VOLCONE_EVERY_MS)" in poll
    assert "const VOLCONE_STORE = { horizon: 'tradepilot.volcone.horizon', lookback: 'tradepilot.volcone.lookback' };" in APP
    # The panel writes no HTML or style, reaches no signal, card, notification, chart or other panel's data.
    block = volcone_block()
    for banned in ("innerHTML", "insertAdjacentHTML", ".style", "setAttribute('style'", "notify", "document.title",
                   "createSeriesMarkers", "state.snap", "state.tick", "panels.", "rangeCone"):
        assert banned not in block, banned
    assert not re.search(r"\bchart\.[A-Za-z]", block)
    assert "panels.candleWall" not in block and block.count("panelErrorNode(") == 1 and block.count("staleNode(") == 1
