"""«Таамаг» on «Шууд самбар» and «Таамгийн бүртгэл» on «Судалгаа» (the prediction ledger spec of 2026-12-20, sections 6.5,
7, 8 and 10).

The page formats what GET /api/ledger/latest and GET /api/ledger send and computes no statistic of its own; it refuses
an answer of another feed or one that contradicts itself (a probability triple off 1, hits over n, a share that is not
inside / n, percentiles out of order, a pass without its numbers). A pass is never called a confirmation. The level-hit
record beside it is GET /api/analysis "live_record" as served, never added to these numbers. These tests read the page
files as text and run the real app.js functions in node over a stand-in DOM (the helpers of test_page_text).
"""

from __future__ import annotations

import copy
import json
import re

from backend.tests.test_page_text import APP, CSS, FAKE_DOM, PAGE, TREE, js_part, js_parts, run_node

LEDGER_PARTS = (
    "LEDGER_LATEST_URL", "LEDGER_URL", "LEVELREC_URL", "LEDGER_HORIZONS", "LEDGER_SECONDS", "LEDGER_WORDS", "LEDGER_OF",
    "LEDGER_CLASSES", "LEDGER_MODELS", "LEDGER_DIRECTIONS", "LEDGER_REFERENCES", "LEDGER_MIN_BIN_N", "LEDGER_REASONS",
    "LEDGER_SKIP", "LEDGER_UNSCORABLE", "LEDGER_LEVEL_WINDOWS", "ledgerView", "ledgerCount", "ledgerShare", "ledgerMaybe",
    "ledgerSameFeed", "ledgerTripleOk", "ledgerRangeOk", "ledgerCoverageOk", "ledgerLowerBounds", "ledgerEvaluationOk",
    "ledgerLiveRecordOk", "ledgerHeadOk", "ledgerRowOk", "ledgerCurrent", "ledgerHorizonShown", "ledgerLatestAnswer",
    "ledgerRecordOk", "ledgerRecordAnswer",
    "takeLedgerLatest", "takeLedger", "takeLevelRecord", "ledgerReasonWords", "ledgerModelName", "predictProb",
    "predictRange", "predictRecord", "predictVerdict", "predictModel", "predictCell", "renderPredict", "ledgerWithInterval",
    "ledgerHits", "ledgerCoverage", "ledgerVerdictCell", "ledgerTable", "ledgerPoint", "ledgerPlot", "ledgerCountsLine",
    "ledgerPreregLine", "renderLedger", "renderLedgerLevel", "renderLedgerHorizon", "chooseLedgerHorizon",
)  # fmt: skip
RENDERERS = ("renderPredict", "renderLedger", "renderLedgerLevel", "predictCell", "predictModel", "predictRecord",
             "ledgerTable", "ledgerPlot", "ledgerCountsLine")
ORIGIN = 1795175100  # 2026-11-20 11:45 UTC (19:45 in Ulaanbaatar), a Friday: no 24 h row
NOW_S = ORIGIN + 30
SHA = "0123456789abcdef" * 4
FEED = {"source": "binance", "symbol": "XAUUSDT", "timeframe": "M15"}


def head(**changes) -> dict:
    body = {"updated_at": ORIGIN + 5, "feed": dict(FEED), "rule": "ledger-1",
            "prereg": {"file": "2026-12-20-prediction-ledger.md", "sha256": SHA, "ok": True},
            "writer": {"state": "writing", "reason": None, "history": {"loaded": True, "candles": 8840, "from": 1787226300},
                       "skipped": {"late": 0, "feed_not_ok": 2}}}
    body.update(changes)
    return body


def live_record(baseline: bool, **changes) -> dict:
    if baseline:
        body = {"scored": 1180, "pending": 60, "unscorable": 10, "weeks": 3, "slots": 290, "brier": 0.6671,
                "brier_reference": 0.666667, "reference": "thirds", "skill": -0.0007, "skill_lo": None, "skill_hi": None,
                "coverage": [{"level": 0.68, "n": 1180, "inside": 815, "share": 0.690678},
                             {"level": 0.95, "n": 1180, "inside": 1128, "share": 0.955932}],
                "gate_met": False, "verdict": None, "verdict_at": None}
    else:
        body = {"scored": 1180, "pending": 60, "unscorable": 10, "weeks": 3, "slots": 290, "brier": 0.6669,
                "brier_reference": 0.6671, "reference": "climatology", "skill": 0.0003, "skill_lo": None, "skill_hi": None,
                "coverage": [{"level": 0.8, "n": 1180, "inside": 946, "share": 0.801695}],
                "gate_met": False, "verdict": None, "verdict_at": None}
    body.update(changes)
    return body


def climatology(horizon_s: int, thin: bool = False) -> dict:
    return {"model": "climatology", "model_version": "1", "baseline": True,
            "p": {"up": 0.304816, "neutral": 0.333392, "down": 0.361792}, "largest": "down", "native": None,
            "range": {"q025": 3568.08, "q16": 3579.69, "q50": 3587.40, "q84": 3595.52, "q975": 3606.22},
            "band": None, "n_samples": 5669, "sample_from": 1787523300, "sample_slots": 65 if thin else 1481,
            "thin_tail": thin, "measured": {"class": "down", "lo": 0.35, "hi": 0.40, "observed": 0.341, "count": 812,
                                            "enough": True},
            "record": live_record(True)}


def ridge(with_p: bool = True) -> dict:
    return {"model": "ridge_m15", "model_version": "1.1795369609", "baseline": False,
            "p": {"up": 0.341303, "neutral": 0.333392, "down": 0.325305} if with_p else None,
            "largest": "up" if with_p else None,
            "native": {"up_probability": 0.512, "direction": "flat", "mapping": "binary_up_with_baseline_neutral"} if with_p else None,
            "range": {"q025": None, "q16": None, "q50": 3588.61, "q84": None, "q975": None},
            "band": {"low": 3577.90, "high": 3598.20, "level": 0.8}, "n_samples": None, "sample_from": None,
            "sample_slots": None, "thin_tail": None,
            "measured": {"class": "up", "lo": 0.30, "hi": 0.35, "observed": None, "count": 37, "enough": False} if with_p else None,
            "record": live_record(False, **({} if with_p else {"brier": None, "brier_reference": None, "reference": None,
                                                                 "skill": None}))}


def horizon(name: str, seconds: int, models: list[dict], eligible: bool = True, skip: str | None = None) -> dict:
    if not eligible:
        return {"horizon": name, "horizon_s": seconds, "target_time": ORIGIN + seconds, "eligible": False, "skip_reason": skip,
                "ref_price": None, "dead_zone": None, "neutral_low": None, "neutral_high": None, "disagreement": None,
                "models": []}
    return {"horizon": name, "horizon_s": seconds, "target_time": ORIGIN + seconds, "eligible": True, "skip_reason": None,
            "ref_price": 3588.04, "dead_zone": 0.000921554, "neutral_low": 3584.73, "neutral_high": 3591.35,
            "disagreement": 0.0365 if sum(1 for m in models if m.get("p")) > 1 else None, "models": models}


def latest(**changes) -> dict:
    body = head(status="ready", reason=None, origin_time=ORIGIN, last_close=ORIGIN, written_at=ORIGIN + 4.2, horizons=[
        horizon("15m", 900, [climatology(900), ridge(with_p=False)]),
        horizon("1h", 3600, [climatology(3600), ridge()]),
        horizon("4h", 14400, [climatology(14400, thin=True)]),
        horizon("24h", 86400, [], eligible=False, skip="end_closed"),
    ])
    body.update(changes)
    return body


def bare(m: dict) -> dict:
    """A model of an unavailable answer: only its name, version, role and record."""
    return {"model": m["model"], "model_version": m["model_version"], "baseline": m["baseline"], "record": m["record"]}


def unavailable_latest(reason: str = "no_prereg") -> dict:
    hs = []
    for h in latest()["horizons"]:
        hs.append({"horizon": h["horizon"], "horizon_s": h["horizon_s"], "target_time": None, "eligible": None,
                   "skip_reason": None, "ref_price": None, "dead_zone": None, "neutral_low": None, "neutral_high": None,
                   "disagreement": None, "models": [bare(m) for m in h["models"]]})
    return latest(status="unavailable", reason=reason, origin_time=None, last_close=ORIGIN, written_at=None, horizons=hs)


def probability(baseline: bool, **changes) -> dict:
    body = {"n": 1180, "brier": 0.6671 if baseline else 0.6669, "brier_baseline": None if baseline else 0.6671,
            "brier_thirds": 0.666667, "skill": None if baseline else 0.0003, "skill_lo": None, "skill_hi": None,
            "skill_thirds": -0.0007 if baseline else -0.0003, "skill_thirds_lo": None, "skill_thirds_hi": None,
            "calls": {"up": {"n": 420, "hits": 140}, "neutral": {"n": 60, "hits": 22}, "down": {"n": 700, "hits": 245}, "none": 0},
            "hit_rate": 0.344915, "base_rates": {"up": 0.311, "neutral": 0.345, "down": 0.344},
            "reliability": {"up": [{"lo": 0.30, "hi": 0.35, "mean_predicted": 0.331, "observed": 0.312, "count": 900}],
                            "neutral": [{"lo": 0.30, "hi": 0.35, "mean_predicted": 0.333, "observed": 0.345, "count": 1180}],
                            "down": [{"lo": 0.35, "hi": 0.40, "mean_predicted": 0.362, "observed": 0.344, "count": 280}]}}
    body.update(changes)
    return body


def record_row(model: str, baseline: bool, with_p: bool = True, **changes) -> dict:
    coverage = ([{"level": 0.68, "n": 1180, "inside": 815, "share": 0.690678, "lo": None, "hi": None},
                 {"level": 0.95, "n": 1180, "inside": 1128, "share": 0.955932, "lo": None, "hi": None}] if baseline else
                [{"level": 0.8, "n": 1180, "inside": 946, "share": 0.801695, "lo": None, "hi": None}])
    body = {"model": model, "model_version": "1" if baseline else "1.1795369609", "baseline": baseline,
            "mapping": None if baseline else "binary_up_with_baseline_neutral",
            "rows": {"scored": 1180, "pending": 60, "unscorable": 10}, "since": 1797800000, "until": 1798900000,
            "weeks": 3, "slots": 290,
            "probability": probability(baseline) if with_p else None,
            "range": {"n": 1180, "mae": 9.46, "mae_stay": 9.46, "mae_gain": 0.001, "mae_gain_lo": None, "mae_gain_hi": None,
                      "coverage": coverage},
            "disagreement": None if baseline or not with_p else {"n": 1180, "mean": 0.012, "max": 0.05, "against": "climatology"},
            "gate_met": False, "verdict": None, "evaluation": None}
    body.update(changes)
    return body


def evaluation(**changes) -> dict:
    body = {"rule": "ledger-1", "computed_at": 1801000000.0, "prereg_sha256": SHA, "test": "brier_skill", "numpy": "2.4.6",
            "n": 2104, "weeks": 9, "slots": 520, "from": 1797800000, "to": 1800990000,
            "skill": 0.0004, "skill_lo": -0.0021, "skill_hi": 0.0030, "skill_thirds": -0.0002, "skill_thirds_lo": -0.0028,
            "skill_thirds_hi": 0.0022, "mae_gain": 0.001, "mae_gain_lo": -0.04, "mae_gain_hi": 0.05, "verdict": "not_passed"}
    body.update(changes)
    return body


PASSED = evaluation(skill=0.004, skill_lo=0.001, skill_hi=0.007, skill_thirds=0.003, skill_thirds_lo=0.0005,
                    skill_thirds_hi=0.006, verdict="passed")


def ledger(**changes) -> dict:
    body = head(status="ready",
                reading_rule={"min_weeks": 8, "min_scored": 2000, "min_slots": 100, "draws": 10000, "seed": 20261220,
                              "bins": 20, "min_bin_n": 100},
                counts={"written": 2500, "cases": 1250, "scored": 1180, "pending": 60, "overdue": 0, "unscorable": 10,
                        "unscorable_by_reason": {"no_candle": 8, "out_of_reach": 2}, "via": {"feed": 1100, "history": 80},
                        "other_feeds": 0, "other_rules": 0, "other_versions": 0},
                since=1797800000, until=1798900000,
                horizons=[{"horizon": "15m", "horizon_s": 900, "records": [record_row("ridge_m15", False, with_p=False),
                                                                           record_row("climatology", True)]},
                          {"horizon": "1h", "horizon_s": 3600, "records": [record_row("ridge_m15", False),
                                                                           record_row("climatology", True)]}])
    body.update(changes)
    return body


def level_body(**changes) -> dict:
    record = {"settled": 412, "hits": 150, "brier": 0.2123, "scored": 400, "pending": 6, "excluded": 2, "since": 1797000000,
              "model_trained_at": 1796000000, "other_models": 0, "brier_reference": 0.2301, "skill": 0.077, "skill_lo": None,
              "skill_hi": None, "weeks": 3, "min_weeks": 8, "min_scored": 2000, "verdict": None}
    body = {"status": "ready", "window": "1h", "updated_at": NOW_S - 20, "source": {"source": "binance", "symbol": "XAUUSDT"},
            "timeframes": [{"tf": "M15", "supported": True}], "targets": None,
            "live_record": {"30m": record, "1h": dict(record, verdict="not_confirmed", skill_lo=-0.01, skill_hi=0.03, weeks=9,
                                                      scored=2100),
                            "4h": dict(record, settled=0, scored=0, brier=None, brier_reference=None, skill=None)}}
    body.update(changes)
    return body


STUB = r"""
FakeNode.prototype.querySelectorAll = function (selector) {
  const m = /^\[([a-z-]+)\]$/.exec(selector);
  return this.all(function (c) { return Boolean(m) && c.getAttribute(m[1]) !== null; });
};
(function () {
  const node = $('ledger-horizon');
  for (const v of ['15m', '1h', '4h', '24h']) { const b = new FakeNode('button'); b.setAttribute('data-horizon', v); b.setAttribute('aria-pressed', 'false'); node.appendChild(b); }
})();
class AuthError extends Error {}
const state = { offset: 8, leaving: false, source: { name: 'binance', symbol: 'XAUUSDT' } };
const NOW_S = __NOW__;
function estimatedNow() { return NOW_S; }
function nowSeconds() { return NOW_S; }
const STORE = { ledgerHorizon: 'tradepilot.ledger.horizon' };
const stored = {};
function readStore(key) { return Object.prototype.hasOwnProperty.call(stored, key) ? stored[key] : null; }
function writeStore(key, value) { stored[key] = String(value); }
function sourceFull() { return 'Binance ' + state.source.symbol; }
function job(name) { return { name: name, data: null, at: 0, busy: false, fail: 0, seq: 0, error: null, retryAt: 0, okServer: null, viewKey: '' }; }
const panels = { candleWall: 0, ledgerNow: job('ledgerNow'), ledger: job('ledger'), levelrec: job('levelrec') };
const retried = [];
function retryPanel(j) { retried.push(j.name); }
const asked = [];
let answers = [];
function getJSON(url) { asked.push(url); const next = answers.shift(); return next instanceof Error ? Promise.reject(next) : Promise.resolve(next); }
function fail(status, code) { const e = new Error('HTTP ' + status); e.status = status; e.code = code; e.retryAfter = 5; return e; }
function texts(node, tag) { return node.all(function (n) { return n.tagName === tag; }).map(function (n) { return n.textContent; }); }
function view(id) {
  const box = $(id);
  return {
    text: box.textContent, stale: box.classList.contains('is-stale'), buttons: texts(box, 'BUTTON'),
    errors: box.all(function (n) { return n.className.split(' ').indexOf('panel-error') !== -1; }).length,
    empties: box.all(function (n) { return n.className === 'empty'; }).map(function (n) { return n.textContent; }),
    cells: box.all(function (n) { return n.className === 'predict-cell'; }).map(function (c) {
      return { head: texts(c, 'P')[0], lines: texts(c, 'P'), probs: c.all(function (n) { return n.className === 'predict-prob'; }).map(function (r) {
        const rects = r.all(function (n) { return n.tagName === 'RECT'; });
        return [r.children[0].textContent, r.children[0].className, r.children[1].textContent, rects.length ? rects[rects.length - 1].getAttribute('width') : null];
      }) };
    }),
    rows: box.all(function (n) { return n.tagName === 'TABLE'; }).map(function (t) {
      return t.all(function (n) { return n.tagName === 'TR'; }).map(function (r) { return r.children.map(function (c) { return c.textContent; }); });
    }),
    notes: texts(box, 'P'),
  };
}
async function load(name, url, take, render) { const ok = await runPanelJob(panels[name], url, take); render(); return ok; }
"""


def script(body: str) -> str:
    return (
        FAKE_DOM
        + STUB.replace("__NOW__", str(NOW_S))
        + js_parts("MINUS", "DASH", "REQUEST_TIMEOUT_MS", "SVG_NS", "CIRCLE", "ICONS", "PANEL_FAIL_PAUSE_MS",
                   "PANEL_RETRY_MIN_MS", "PANEL_RETRY_MAX_MS", "COLOR", "ANALYSIS_STATUSES")
        + js_parts("pad2", "shifted", "fmtClock", "fmtDay", "dayIndex", "fmtStamp", "fmtStampSec", "fmtDateTime", "fmtDate",
                   "fmtSigned", "fmtPct", "fmtCount", "countOf", "fmtPrice", "zoneName", "el", "icon", "cell", "setText",
                   "storedChoice", "panelFailure", "panelErrorText", "panelErrorNode", "staleWords", "staleNode", "runPanelJob",
                   "gradeHeadCell", "analysisAnswer")
        + js_parts(*LEDGER_PARTS)
        + "(async function () {\n  const out = {};\n" + body + "  process.stdout.write(JSON.stringify(out));\n})();\n"
    )


def run(tmp_path, name: str, body: str):
    return run_node(tmp_path, name, script(body))


def markup(ident: str) -> str:
    start = PAGE.index(f'<section id="{ident}"')
    return PAGE[start:PAGE.index("</section>", start)]


def test_the_panel_sits_first_under_the_chart_on_the_live_screen():
    card = TREE.by_id("predict")
    assert card["tag"] == "section" and TREE.screen_of("predict") == "live"
    assert {"card", "panel", "predict-card"} <= set(card["attrs"]["class"].split())
    assert card["attrs"]["aria-labelledby"] == "predict-title" and TREE.by_id("predict-title")["text"].strip() == "Таамаг"
    lower = card["parents"][-1]
    assert lower["attrs"].get("class") == "live-lower"
    children = [n for n in TREE.nodes if n["parents"] and n["parents"][-1] is lower]
    assert [n["attrs"].get("id") for n in children] == ["predict", "news-tile", "recent", "volcone", "volcone-now", "volcone-daily"]
    for ident in ("predict-chip", "predict-meta", "predict-body"):
        assert card in TREE.by_id(ident)["parents"], ident
    assert "Ачаалж байна" in TREE.by_id("predict-body")["text"]
    links = [n for n in TREE.nodes if n["tag"] == "a" and card in n["parents"]]
    assert [(a["attrs"]["href"], a["text"].strip(), a["attrs"]["class"]) for a in links] == [("#research", "Таамгийн бүртгэл →", "card-link")]
    css = CSS.replace("\r\n", "\n")
    assert ".predict-card {\n  grid-column: 1 / -1;" in css
    assert "grid-template-columns: repeat(auto-fit, minmax(min(250px, 100%), 1fr));" in css[css.index(".predict-body {"):]


def test_the_research_card_is_full_width_after_signal_quality():
    card = TREE.by_id("research-ledger")
    assert TREE.screen_of("research-ledger") == "research" and card["parents"][-1]["attrs"].get("id") == "screen-research"
    assert PAGE.index('id="research-quality"') < PAGE.index('id="research-ledger"')
    assert TREE.by_id("research-ledger-title")["text"].strip() == "Таамгийн бүртгэл"
    group = TREE.by_id("ledger-horizon")
    assert group["attrs"]["role"] == "group" and group["attrs"]["aria-labelledby"] == "ledger-horizon-label"
    assert TREE.by_id("ledger-horizon-label")["text"].strip() == "Таамгийн хугацаа"
    buttons = [n for n in TREE.nodes if group in n["parents"] and n["tag"] == "button"]
    assert [(b["attrs"]["data-horizon"], b["text"].strip(), b["attrs"]["aria-pressed"]) for b in buttons] == [
        ("15m", "15 минут", "false"), ("1h", "1 цаг", "true"), ("4h", "4 цаг", "false"), ("24h", "24 цаг", "false")]
    for ident in ("ledger-body", "ledger-level"):
        assert card in TREE.by_id(ident)["parents"] and "Ачаалж байна" in TREE.by_id(ident)["text"], ident
    assert "<h3 class=\"analysis-sub\">Түвшинд хүрэх магадлалын бүртгэл</h3>" in markup("research-ledger")
    rules = CSS[CSS.index("/* ---------- «Таамаг»"):]
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", rules) and "rgba(" not in rules
    assert ".ledger-body.is-stale .table-wrap" in rules and ".predict-body.is-stale .predict-cell" in rules


def test_the_words_are_mongolian_and_the_term_is_дохио():
    live, research = markup("predict"), markup("research-ledger")
    for words in ("Дохио биш, зөвлөгөө биш.", "«Энгийн давтамж» бол таамаг биш, харьцуулах суурь.", "Хүрээ нь зорилт биш",
                  "60 секундийн дотор нэг удаа бичээд дараа нь өөрчлөхгүй", "AI-ийн итгэл биш"):
        assert words in live, words
    for words in ("Шууд бүртгэл · түүхэн шалгалт биш", "өөр эх үүсвэрийн мөрийг хэзээ ч нийлүүлэхгүй",
                  "Шалгуурыг нэг удаа давах нь нотолгоо биш", "дээрх хүснэгттэй нийлүүлэхгүй",
                  "Дүгнэлтийн дүрмийг эхний мөр бичигдэхээс өмнө тогтоосон."):
        assert words in research, words
    code = js_parts(*LEDGER_PARTS)
    assert not re.search(r"[сС]игнал", live + research + code)
    assert "тайлбар төдий, дохио биш" in code and "'Өсөх'" in code and "'Саармаг'" in code and "'Буурах'" in code


def test_answers_are_shape_checked_and_another_feed_is_refused_in_node(tmp_path):
    good, record = latest(), ledger()
    broken_latest = {
        "feed": latest(feed=dict(FEED, symbol="XAUUSD")), "tf": latest(feed=dict(FEED, timeframe="H1")),
        "status": latest(status="fine"), "writer": latest(writer={"state": "busy", "reason": None}),
        "prereg": latest(prereg={"file": None, "sha256": None}),
    }
    for name, change in (
        ("sum", lambda b: b["horizons"][1]["models"][0]["p"].__setitem__("up", 0.31)),
        ("order", lambda b: b["horizons"][1]["models"][0]["range"].__setitem__("q16", 3560.0)),
        ("share", lambda b: b["horizons"][1]["models"][0]["record"]["coverage"][0].__setitem__("share", 0.7)),
        ("inside", lambda b: b["horizons"][1]["models"][0]["record"]["coverage"][0].__setitem__("inside", 1181)),
        ("largest", lambda b: b["horizons"][1]["models"][0].__setitem__("largest", "up")),
        ("band", lambda b: b["horizons"][1]["models"][1]["band"].__setitem__("low", 3600.0)),
        ("neutral", lambda b: b["horizons"][1].__setitem__("neutral_low", 3592.0)),
        ("target", lambda b: b["horizons"][1].__setitem__("target_time", ORIGIN + 900)),
        ("seconds", lambda b: b["horizons"][1].__setitem__("horizon_s", 1800)),
        ("twice", lambda b: b["horizons"].append(copy.deepcopy(b["horizons"][1]))),
        ("measured", lambda b: b["horizons"][1]["models"][0]["measured"].__setitem__("observed", None)),
        ("record", lambda b: b["horizons"][0]["models"][0].pop("record")),
        ("baseline_verdict", lambda b: b["horizons"][0]["models"][0]["record"].update(verdict="not_passed", gate_met=True, verdict_at=1.0)),
    ):
        body = copy.deepcopy(good)
        change(body)
        broken_latest[name] = body
    broken_record = {"feed": ledger(feed=dict(FEED, source="twelvedata")), "status": ledger(status="ready!"),
                     "rule": ledger(reading_rule={"min_weeks": 0})}
    for name, change in (
        ("hits", lambda b: b["horizons"][1]["records"][0]["probability"]["calls"]["up"].__setitem__("hits", 421)),
        ("hit_rate", lambda b: b["horizons"][1]["records"][0]["probability"].__setitem__("hit_rate", 0.4)),
        ("base_rates", lambda b: b["horizons"][1]["records"][0]["probability"]["base_rates"].__setitem__("up", 0.5)),
        ("cover", lambda b: b["horizons"][1]["records"][1]["range"]["coverage"][1].__setitem__("share", 0.9)),
        ("bin", lambda b: b["horizons"][1]["records"][0]["probability"]["reliability"]["up"][0].__setitem__("count", 0)),
        ("counts", lambda b: b["counts"].__setitem__("pending", -1)),
        ("verdict_alone", lambda b: b["horizons"][1]["records"][0].update(verdict="not_passed", gate_met=True)),
        ("evaluation_alone", lambda b: b["horizons"][1]["records"][0].update(evaluation=evaluation(), gate_met=True)),
    ):
        body = copy.deepcopy(record)
        change(body)
        broken_record[name] = body
    got = run(tmp_path, "ledger_read.js", (
        f"  const good = {json.dumps(good)}; const record = {json.dumps(record)};\n"
        f"  const bl = {json.dumps(broken_latest)}; const br = {json.dumps(broken_record)};\n"
        f"  const off = {json.dumps(unavailable_latest())};\n"
        "  out.good = ledgerLatestAnswer(good) === good && ledgerRecordAnswer(record) === record && ledgerLatestAnswer(off) === off;\n"
        "  const refused = function (fn, body) { try { fn(body); return false; } catch (e) { return /not the expected answer/.test(e.message); } };\n"
        "  out.latest = {}; for (const k of Object.keys(bl)) { out.latest[k] = refused(ledgerLatestAnswer, bl[k]); }\n"
        "  out.record = {}; for (const k of Object.keys(br)) { out.record[k] = refused(ledgerRecordAnswer, br[k]); }\n"
        "  state.source.name = 'twelvedata'; out.moved = [refused(ledgerLatestAnswer, good), refused(ledgerRecordAnswer, record)];\n"
    ))
    assert got["good"] is True and got["moved"] == [True, True]
    assert got["latest"] == {k: True for k in broken_latest}, [k for k, v in got["latest"].items() if not v]
    assert got["record"] == {k: True for k in broken_record}, [k for k, v in got["record"].items() if not v]


def test_a_claimed_pass_without_its_numbers_is_refused_in_node(tmp_path):
    def with_record(**changes):
        body = ledger()
        body["horizons"][1]["records"][0].update(changes)
        return body

    cases = {
        "passed": with_record(verdict="passed", gate_met=True, evaluation=PASSED),
        "not_passed": with_record(verdict="not_passed", gate_met=True, evaluation=evaluation()),
        "mae": with_record(verdict="passed", gate_met=True, evaluation=evaluation(test="mae_gain", mae_gain_lo=0.01, verdict="passed")),
        "no_evaluation": with_record(verdict="passed", gate_met=True, evaluation=None),
        "low_bound": with_record(verdict="passed", gate_met=True, evaluation=dict(PASSED, skill_lo=-0.001)),
        "thirds_bound": with_record(verdict="passed", gate_met=True, evaluation=dict(PASSED, skill_thirds_lo=-0.0001)),
        "said_not_passed": with_record(verdict="not_passed", gate_met=True, evaluation=dict(PASSED, verdict="not_passed")),
        "no_gate": with_record(verdict="passed", gate_met=False, evaluation=PASSED),
        "mismatch": with_record(verdict="not_passed", gate_met=True, evaluation=PASSED),
        "unknown_test": with_record(verdict="passed", gate_met=True, evaluation=dict(PASSED, test="vibes")),
        "rounded_zero": with_record(verdict="passed", gate_met=True, evaluation=dict(PASSED, skill_lo=0.0)),
    }
    live_pass = latest()
    live_pass["horizons"][1]["models"][1]["record"].update(verdict="passed", gate_met=True, verdict_at=1801000000.0)
    live_nogate = copy.deepcopy(live_pass)
    live_nogate["horizons"][1]["models"][1]["record"]["gate_met"] = False
    live_nowhen = copy.deepcopy(live_pass)
    live_nowhen["horizons"][1]["models"][1]["record"]["verdict_at"] = None
    got = run(tmp_path, "ledger_pass.js", (
        f"  const cases = {json.dumps(cases)};\n"
        "  out.ok = {}; for (const k of Object.keys(cases)) { try { ledgerRecordAnswer(cases[k]); out.ok[k] = true; } catch (e) { out.ok[k] = false; } }\n"
        f"  const live = [{json.dumps(live_pass)}, {json.dumps(live_nogate)}, {json.dumps(live_nowhen)}];\n"
        "  out.live = live.map(function (b) { try { ledgerLatestAnswer(b); return true; } catch (e) { return false; } });\n"
    ))
    assert got["ok"] == {"passed": True, "not_passed": True, "mae": True, "no_evaluation": False, "low_bound": False,
                         "thirds_bound": False, "said_not_passed": False, "no_gate": False, "mismatch": False,
                         "unknown_test": False, "rounded_zero": True}
    assert got["live"] == [True, False, False]


def test_probabilities_carry_words_and_shapes_not_colour_alone_in_node(tmp_path):
    got = run(tmp_path, "ledger_probs.js", (
        f"  answers = [{json.dumps(latest())}];\n"
        "  await load('ledgerNow', LEDGER_LATEST_URL, takeLedgerLatest, renderPredict); out.view = view('predict-body');\n"
        "  out.meta = $('predict-meta').textContent; out.chip = [$('predict-chip').className, $('predict-chip').textContent];\n"
        "  out.colors = [COLOR.up, COLOR.muted, COLOR.down];\n"
        "  const bars = $('predict-body').all(function (n) { return n.tagName === 'RECT'; });\n"
        "  out.fills = bars.filter(function (b, i) { return i % 2 === 1; }).slice(0, 3).map(function (b) { return b.getAttribute('fill'); });\n"
    ))
    cells = got["view"]["cells"]
    assert [c["head"] for c in cells] == ["15 минут · 20:00-д дуусна", "1 цаг · 20:45-д дуусна", "4 цаг · 23:45-д дуусна",
                                          "24 цаг · 11.21 19:45-д дуусна"]
    one_hour = cells[1]
    assert one_hour["probs"][:3] == [["▲ Өсөх", "tone-up", "30.5%", "30.5"], ["■ Саармаг", "tone-muted", "33.3%", "33.3"],
                                     ["▼ Буурах", "tone-down", "36.2%", "36.2"]]
    assert one_hour["probs"][3:] == [["▲ Өсөх", "tone-up", "34.1%", "34.1"], ["■ Саармаг", "tone-muted", "33.3%", "33.3"],
                                     ["▼ Буурах", "tone-down", "32.5%", "32.5"]]
    assert got["fills"] == got["colors"]  # the colour repeats the word; it is never the only carrier
    assert "Саармаг: 3584.73 – 3591.35 дотор хаагдвал" in one_hour["lines"]
    assert "Загваруудын зөрүү 0.04 (0 = ижил, 1 = эсрэг) · тайлбар төдий, дохио биш" in one_hour["lines"]
    assert "Загваруудын зөрүү: энэ хугацаанд магадлал өгдөг загвар ганц тул тооцохгүй" in cells[0]["lines"]
    assert cells[3]["lines"][1:] == ["Төгсгөл нь зах зээл хаалттай цагт таарах тул энэ хугацаанд таамаг бичээгүй."]
    assert got["meta"] == "M15 хаалт 19:45 · эх үүсвэр Binance XAUUSDT · жишиг үнэ 3588.04 · бичсэн 19:45:04"
    assert got["chip"] == ["tag tag-warn", "давуу тал батлагдаагүй"]


def test_no_percentage_is_drawn_without_its_measured_record_in_node(tmp_path):
    body = latest()
    body["horizons"][1]["models"][0]["measured"] = None
    got = run(tmp_path, "ledger_measured.js", (
        f"  answers = [{json.dumps(latest())}, {json.dumps(body)}];\n"
        "  await load('ledgerNow', LEDGER_LATEST_URL, takeLedgerLatest, renderPredict); out.with = view('predict-body');\n"
        "  await load('ledgerNow', LEDGER_LATEST_URL, takeLedgerLatest, renderPredict); out.without = view('predict-body');\n"
    ))
    with_lines = got["with"]["cells"][1]["lines"]
    assert "Ийм магадлалыг урьд хэлэхэд бодитоор биелсэн нь: 34.1% (n = 812)" in with_lines
    assert "Ийм магадлалын хэмжилт хүрэлцэхгүй: n = 37 (100-аас эхэлж харуулна)" in with_lines
    without = got["without"]["cells"][1]
    assert [p[0] for p in without["probs"]] == ["▲ Өсөх", "■ Саармаг", "▼ Буурах"]  # the ridge's three, with its line
    assert "Энэ магадлалын хэмжсэн давтамж ирээгүй тул хувийг харуулахгүй." in without["lines"]
    hour_text = " ".join(without["lines"]) + " ".join(p[2] for p in without["probs"])
    assert "30.5%" not in hour_text and "36.2%" not in hour_text and [p[2] for p in without["probs"]] == ["34.1%", "33.3%", "32.5%"]
    # Every model's record line stands under it.
    assert sum(1 for line in with_lines if line.startswith("Шууд бүртгэл: оноосон n = 1,180")) == 2


def test_the_baseline_says_it_is_no_forecast_and_a_mapped_model_shows_its_own_number_in_node(tmp_path):
    got = run(tmp_path, "ledger_native.js", (
        f"  answers = [{json.dumps(latest())}];\n"
        "  await load('ledgerNow', LEDGER_LATEST_URL, takeLedgerLatest, renderPredict); out.view = view('predict-body');\n"
    ))
    lines = got["view"]["cells"][1]["lines"]
    assert "Энгийн давтамж (сүүлийн 90 хоног) · харьцуулах суурь, таамаг биш" in lines
    assert ("Энэ загвар өөрөө ганц тоо өгдөг: 60 минутын дараах хаалт одоогийнхоос өндөр байх магадлал 51.2%. Гурван ангиллын "
            "хувь нь түүнийг суурийн «саармаг» хувьтай хослуулсан тооцоо; загварын өөрийн үг: тодорхойгүй.") in lines
    assert "68% хүрээ 3579.69 – 3595.52 · 95% хүрээ 3568.08 – 3606.22 · төв 3587.40" in lines
    assert "80% зурвас (нэрлэсэн) 3577.90 – 3598.20 · төв шугам 3588.61" in lines
    assert ("Шууд бүртгэл: оноосон n = 1,180 · 68% хүрээнд 69.1%, 95% хүрээнд 95.6% багтсан · энэ бол харьцуулах суурь · "
            "хүлээгдэж буй 60 · оноох боломжгүй 10") in lines
    assert ("Шууд бүртгэл: оноосон n = 1,180 · Brier 0.6669 (энгийн давтамж 0.6671; бага нь сайн) · давуу тал батлагдаагүй · "
            "хүлээгдэж буй 60 · оноох боломжгүй 10") in lines
    # 15 min: the ridge gives no probability there; its central value and nominal band only.
    quarter = got["view"]["cells"][0]["lines"]
    assert "Энэ загвар энэ хугацаанд магадлал өгдөггүй." in quarter
    assert any(line.startswith("Шууд бүртгэл: оноосон n = 1,180 · 80% зурвасанд 80.2% багтсан · давуу тал батлагдаагүй") for line in quarter)


def test_a_thin_tail_is_labelled_with_its_slot_count_in_node(tmp_path):
    got = run(tmp_path, "ledger_thin.js", (
        f"  answers = [{json.dumps(latest())}];\n"
        "  await load('ledgerNow', LEDGER_LATEST_URL, takeLedgerLatest, renderPredict); out.view = view('predict-body');\n"
    ))
    four = got["view"]["cells"][2]["lines"]
    assert "68% хүрээ 3579.69 – 3595.52 · 95% хүрээ (ойролцоо: 90 хоногт давхцаагүй 65 үе л бий) 3568.08 – 3606.22 · төв 3587.40" in four
    assert not any("ойролцоо" in line for line in got["view"]["cells"][1]["lines"])


def test_before_the_gate_the_page_says_no_edge_shown_with_n_in_node(tmp_path):
    got = run(tmp_path, "ledger_gate.js", (
        f"  answers = [{json.dumps(ledger())}];\n"
        "  await load('ledger', LEDGER_URL, takeLedger, renderLedger); out.view = view('ledger-body');\n"
    ))
    v = got["view"]
    assert v["notes"][0] == ("Дүгнэлт хийхэд: 8 долоо хоног, 2,000 оноосон таамаг, 100 давхцаагүй үе хэрэгтэй. "
                             "Одоогоор: 3 долоо хоног, 1,180 таамаг, 290 үе.")
    table = v["rows"][0]
    assert table[0] == ["Загвар", "Оноосон (n)", "Brier (бага нь сайн)", "Суурийн Brier", "Давуу байдал",
                        "Хамгийн их хувьтай ангилал таарсан", "Өсөх хамгийн их байхад таарсан", "Буурах хамгийн их байхад таарсан",
                        "68% хүрээнд", "95% хүрээнд", "Төвийн алдаа", "Ханш байрандаа гэвэл", "Зөрүү", "Дүгнэлт"]
    ridge_row, base_row = table[1], table[2]
    assert ridge_row[0] == "M15 таамаг (60 минутын загвар) · хувилбар 1.1795369609" and ridge_row[1] == "1,180"
    assert ridge_row[2:6] == ["0.6669", "0.6671 · гуравны нэг 0.6667",
                              "+0.0003 · интервал тооцоогүй · n = 1,180 · гуравны нэгээс −0.0003 · интервал тооцоогүй · n = 1,180",
                              "34.5% (407/1,180)"]
    assert ridge_row[6] == "33.3% (140/420) · бүгдэд «өсөх» гэвэл 31.1%" and ridge_row[7] == "35.0% (245/700) · бүгдэд «буурах» гэвэл 34.4%"
    assert ridge_row[8:10] == ["өгдөггүй", "өгдөггүй"] and ridge_row[12] == "дундаж 0.012 · их 0.050"
    assert ridge_row[13] == "давуу тал батлагдаагүй · n = 1,180"
    assert base_row[3] == "гуравны нэг 0.6667" and base_row[8:10] == ["69.1% (815/1,180)", "95.6% (1,128/1,180)"]
    assert base_row[13] == "харьцуулах суурь" and base_row[12] == "—"
    assert "M15 таамаг (60 минутын загвар): нэрлэсэн 80% зурвасанд 80.2% (946/1,180)" in v["notes"]
    assert ("Бичсэн 2,500 · оноосон 1,180 · хүлээгдэж буй 60 · оноох боломжгүй 10 (лаа байхгүй 8 · хүрэх боломжгүй 2) · "
            "өмнөх хувилбарын 0 · өөр эх үүсвэрийн 0 · 2026.12.21–2027.01.02 · эх үүсвэр Binance XAUUSDT") in v["notes"]
    assert "Урьдчилсан бүртгэл: docs/prereg/2026-12-20-prediction-ledger.md · SHA-256 0123456789ab… · дүрэм ledger-1" in v["notes"]
    for word in ("давсан", "даваагүй", "батлагдсан", "confirmed"):
        assert word not in v["text"], word


def test_a_pass_is_never_called_confirmed_in_node(tmp_path):
    record = ledger()
    record["horizons"][1]["records"][0].update(verdict="passed", gate_met=True, evaluation=PASSED)
    failed = ledger()
    failed["horizons"][1]["records"][0].update(verdict="not_passed", gate_met=True, evaluation=evaluation())
    live = latest()
    live["horizons"][1]["models"][1]["record"].update(verdict="passed", gate_met=True, verdict_at=1801000000.0)
    got = run(tmp_path, "ledger_passed.js", (
        f"  answers = [{json.dumps(record)}, {json.dumps(failed)}, {json.dumps(live)}];\n"
        "  await load('ledger', LEDGER_URL, takeLedger, renderLedger); out.passed = view('ledger-body');\n"
        "  await load('ledger', LEDGER_URL, takeLedger, renderLedger); out.failed = view('ledger-body');\n"
        "  await load('ledgerNow', LEDGER_LATEST_URL, takeLedgerLatest, renderPredict); out.live = view('predict-body');\n"
        "  out.chip = [$('predict-chip').className, $('predict-chip').textContent];\n"
    ))
    passed_cell = got["passed"]["rows"][0][1][13]
    assert passed_cell == ("урьдчилан тогтоосон шалгуурыг давсан (нэг удаа, 2027.01.27-нд тогтоосон) · нотолгоо биш: шинэ "
                           "бүртгэлээр дахин шалгана · n = 2,104, 9 долоо хоног, 520 үе")
    assert got["failed"]["rows"][0][1][13] == "шалгуурыг даваагүй (нэг удаа, 2027.01.27-нд тогтоосон) · n = 2,104, 9 долоо хоног, 520 үе"
    assert got["chip"] == ["tag tag-neutral", "шалгуур давсан · баталгаа биш"]
    assert any("урьдчилан тогтоосон шалгуурыг давсан (нэг удаа, 2027.01.27-нд тогтоосон) · нотолгоо биш" in line
               for line in got["live"]["cells"][1]["lines"])
    for text in (got["passed"]["text"], got["failed"]["text"], got["live"]["text"]):
        assert "батлагдсан" not in text and "баталгаатай" not in text and "confirmed" not in text


def test_loading_error_stale_and_unavailable_states_in_node(tmp_path):
    empty = latest()
    for h in empty["horizons"]:
        h["models"] = []
    got = run(tmp_path, "ledger_states.js", (
        "  renderPredict(); renderLedger(); out.loading = [view('predict-body'), view('ledger-body')];\n"
        "  answers = [fail(503, 'ledger_unavailable'), new TypeError('fetch failed')];\n"
        "  await load('ledgerNow', LEDGER_LATEST_URL, takeLedgerLatest, renderPredict);\n"
        "  await load('ledger', LEDGER_URL, takeLedger, renderLedger); out.failed = [view('predict-body'), view('ledger-body')];\n"
        "  $('predict-body').all(function (n) { return n.tagName === 'BUTTON'; })[0].listeners.click[0](); out.retried = retried.slice();\n"
        f"  answers = [{json.dumps(latest())}, fail(500)];\n"
        "  await load('ledgerNow', LEDGER_LATEST_URL, takeLedgerLatest, renderPredict);\n"
        "  await load('ledgerNow', LEDGER_LATEST_URL, takeLedgerLatest, renderPredict); out.stale = view('predict-body');\n"
        f"  answers = [{json.dumps(latest(status='stale', updated_at=ORIGIN - 300))}];\n"
        "  await load('ledgerNow', LEDGER_LATEST_URL, takeLedgerLatest, renderPredict); out.server = view('predict-body');\n"
        f"  answers = [{json.dumps(unavailable_latest('no_prereg'))}];\n"
        "  await load('ledgerNow', LEDGER_LATEST_URL, takeLedgerLatest, renderPredict); out.off = view('predict-body');\n"
        "  out.offMeta = $('predict-meta').textContent;\n"
        f"  answers = [{json.dumps(empty)}, {json.dumps(ledger(status='empty', horizons=[]))}];\n"
        "  await load('ledgerNow', LEDGER_LATEST_URL, takeLedgerLatest, renderPredict);\n"
        "  await load('ledger', LEDGER_URL, takeLedger, renderLedger); out.empty = [view('predict-body'), view('ledger-body')];\n"
        "  state.source.symbol = 'XAUUSD'; renderPredict(); out.feed = view('predict-body');\n"
    ))
    for v in got["loading"]:
        assert v["empties"] == ["Ачаалж байна"] and v["buttons"] == []
    predict, record = got["failed"]
    assert predict["text"].startswith("Таамгийг авч чадсангүй. Сервер таамгийн бүртгэлийг одоогоор уншиж чадахгүй байна (503).")
    assert record["text"].startswith("Таамгийн бүртгэлийг авч чадсангүй. Сервертэй холбогдож чадсангүй.")
    assert predict["buttons"] == record["buttons"] == ["Дахин оролдох"] and "Хоосон" not in predict["text"] + record["text"]
    assert got["retried"] == ["ledgerNow"]
    stale = got["stale"]
    assert stale["stale"] is True and stale["text"].startswith("Хуучирсан · сүүлд амжилттай 19:45. Таамгийг шинэчилж чадсангүй.")
    assert len(stale["cells"]) == 4 and stale["buttons"] == ["Дахин оролдох"]
    server = got["server"]
    assert server["stale"] is True and server["errors"] == 0 and "Сервер таамгийг шинэчлээгүй байна (сүүлд 19:40)." in server["notes"]
    off = got["off"]
    assert "Бүртгэлийн дүрэм (урьдчилсан бүртгэл) хараахан батлагдаагүй тул таамаг бичихгүй." in off["notes"]
    assert not re.search(r"\d+\.\d%", "".join(c["head"] for c in off["cells"]))
    assert all(c["probs"] == [] for c in off["cells"]) and "Саармаг:" not in off["text"]
    assert sum(1 for c in off["cells"] for line in c["lines"] if line.startswith("Шууд бүртгэл: оноосон n = 1,180")) == 5
    assert got["offMeta"] == "эх үүсвэр Binance XAUUSDT · шалгасан 19:45:05"
    assert got["empty"][0]["empties"] == ["Хоосон: бичсэн таамаг хараахан алга."]
    assert got["empty"][1]["empties"] == ["Хоосон: оноосон таамаг хараахан алга."]
    assert got["feed"]["empties"] == ["Эх үүсвэр солигдсон: шинэ эх үүсвэрийн таамгийг хүлээж байна."]


def test_a_stale_answer_over_an_unavailable_one_is_read_and_keeps_its_reason_in_node(tmp_path):
    """Built by the real service: rows at T, then the pre-registration is not frozen (unavailable, no_prereg), then a
    check fails, so the answer is "stale" over the unavailable one (origin_time null, every eligible null). The page
    reads it, shows the stale line and the writer's reason, and no cell claims a case that was skipped."""
    from backend.tests.test_ledger_service import World

    world = World()
    service = world.service(tmp_path / "ledger.db")
    service.refresh()  # rows at T: the models are listed with their records
    world.prereg = {"ok": False, "reason": "no_prereg", "file": "2026-12-20-prediction-ledger.md", "sha256": None}
    world.now += 900
    service.refresh()
    off = json.loads(service.payload("latest"))
    world.broken = RuntimeError("the feed's frame failed")
    service.refresh()
    stale = json.loads(service.payload("latest"))
    service.close()
    assert off["status"] == "unavailable" and stale["status"] == "stale" and stale["origin_time"] is None
    assert {h["eligible"] for h in stale["horizons"]} == {None} and all(h["models"] for h in stale["horizons"])
    # the same with nothing written yet: no model is listed
    bare_world = World()
    bare_world.prereg = dict(world.prereg)
    bare_service = bare_world.service(tmp_path / "bare.db")
    bare_service.refresh()
    bare_world.broken = RuntimeError("the feed's frame failed")
    bare_service.refresh()
    bare_stale = json.loads(bare_service.payload("latest"))
    bare_service.close()
    assert bare_stale["status"] == "stale" and all(h["models"] == [] for h in bare_stale["horizons"])
    got = run(tmp_path, "ledger_stale_off.js", (
        "  out.read = [];\n"
        f"  for (const body of [{json.dumps(off)}, {json.dumps(stale)}, {json.dumps(bare_stale)}]) {{\n"
        "    try { ledgerLatestAnswer(JSON.parse(JSON.stringify(body))); out.read.push(true); } catch (e) { out.read.push(String(e.message)); }\n"
        "  }\n"
        f"  answers = [{json.dumps(stale)}];\n"
        "  await load('ledgerNow', LEDGER_LATEST_URL, takeLedgerLatest, renderPredict); out.first = view('predict-body');\n"
        f"  answers = [{json.dumps(off)}, {json.dumps(stale)}];\n"
        "  await load('ledgerNow', LEDGER_LATEST_URL, takeLedgerLatest, renderPredict); out.off = view('predict-body');\n"
        "  await load('ledgerNow', LEDGER_LATEST_URL, takeLedgerLatest, renderPredict); out.again = view('predict-body');\n"
        f"  answers = [{json.dumps(bare_stale)}];\n"
        "  await load('ledgerNow', LEDGER_LATEST_URL, takeLedgerLatest, renderPredict); out.bare = view('predict-body');\n"
    ))
    assert got["read"] == [True, True, True]
    reason = "Бүртгэлийн дүрэм (урьдчилсан бүртгэл) хараахан батлагдаагүй тул таамаг бичихгүй."
    assert reason in got["off"]["notes"] and got["off"]["stale"] is False
    for name in ("first", "again", "bare"):
        view = got[name]
        assert view["errors"] == 0 and "Серверийн хариуг уншиж чадсангүй" not in view["text"], name
        assert view["stale"] is True and reason in view["notes"], name
        assert any(note.startswith("Сервер таамгийг шинэчлээгүй байна (сүүлд ") for note in view["notes"]), name
        assert not any("Энэ хугацаанд таамаг бичээгүй." in line for c in view["cells"] for line in c["lines"]), name
        assert all(c["probs"] == [] for c in view["cells"]) and "Саармаг:" not in view["text"], name
    assert len(got["first"]["cells"]) == len(got["again"]["cells"]) == 4
    assert got["bare"]["empties"] == ["Хоосон: бичсэн таамаг хараахан алга."]
    # a "ready" answer without its case contradicts itself and is refused
    broken = run(tmp_path, "ledger_ready_no_case.js", (
        f"  try {{ ledgerLatestAnswer({json.dumps(latest(origin_time=None))}); out.ok = true; }} catch (e) {{ out.ok = false; }}\n"
    ))
    assert broken["ok"] is False


def test_the_render_functions_read_no_backtest_or_grade_job():
    for name in LEDGER_PARTS:
        body = js_part(name)
        for banned in ("panels.bt", "panels.grades", "state.snap.prediction.skill", "state.snap", "state.tick", "notify",
                       "document.title", "createSeriesMarkers", "chart."):
            assert banned not in body, (name, banned)
    # Each job is read by its take, its render and its request in panelTick only.
    assert APP.count("panels.ledgerNow") == 3 and len(re.findall(r"panels\.ledger(?![A-Za-z])", APP)) == 3
    assert APP.count("panels.levelrec") == 3


def test_the_plot_is_svg_with_a_table_beside_it_and_no_inner_html_or_style(tmp_path):
    for name in LEDGER_PARTS:
        body = js_part(name)
        for banned in ("innerHTML", "insertAdjacentHTML", "outerHTML", ".style", "setAttribute('style'"):
            assert banned not in body, (name, banned)
    got = run(tmp_path, "ledger_plot.js", (
        f"  answers = [{json.dumps(ledger())}];\n"
        "  await load('ledger', LEDGER_URL, takeLedger, renderLedger);\n"
        "  const plot = $('ledger-body').all(function (n) { return n.className === 'ledger-plot'; })[0];\n"
        "  const svg = plot.all(function (n) { return n.tagName === 'SVG'; })[0];\n"
        "  out.svg = [svg.getAttribute('role'), svg.getAttribute('aria-label'), svg.getAttribute('viewBox')];\n"
        "  out.points = svg.all(function (n) { return n.tagName === 'TITLE'; }).map(function (t) { return t.textContent; });\n"
        "  out.shapes = svg.all(function (n) { return n.tagName === 'PATH' || n.tagName === 'RECT'; }).map(function (n) { return n.tagName; });\n"
        "  out.diagonal = svg.all(function (n) { return n.tagName === 'LINE' && n.getAttribute('stroke-dasharray'); }).length;\n"
        "  const fold = plot.all(function (n) { return n.tagName === 'DETAILS'; })[0];\n"
        "  out.summary = texts(fold, 'SUMMARY'); out.table = fold.all(function (n) { return n.tagName === 'TR'; }).map(function (r) { return r.children.map(function (c) { return c.textContent; }); });\n"
        "  out.caption = texts(plot, 'P');\n"
        f"  const empty = {json.dumps(ledger())}; empty.horizons[1].records[0].probability.reliability = {{ up: [], neutral: [], down: [] }};\n"
        "  answers = [empty]; await load('ledger', LEDGER_URL, takeLedger, renderLedger);\n"
        "  out.empty = view('ledger-body').empties;\n"
    ))
    assert got["svg"] == ["img", "Магадлалын нийцэл: M15 таамаг (60 минутын загвар), 3 бүлэг", "0 0 320 244"]
    assert got["points"] == ["Өсөх: хэлсэн 33.1%, бодит 31.2%, n = 900", "Саармаг: хэлсэн 33.3%, бодит 34.5%, n = 1,180",
                             "Буурах: хэлсэн 36.2%, бодит 34.4%, n = 280"]
    assert got["shapes"] == ["PATH", "RECT", "PATH"] and got["diagonal"] == 1  # triangle up, square, triangle down
    assert got["summary"] == ["Хүснэгтээр харах"]
    assert got["table"] == [["Ангилал", "Хэлсэн магадлал", "Бодит давтамж", "n"],
                            ["▲ Өсөх · 30%–35%", "33.1%", "31.2%", "900"], ["■ Саармаг · 30%–35%", "33.3%", "34.5%", "1,180"],
                            ["▼ Буурах · 35%–40%", "36.2%", "34.4%", "280"]]
    assert got["caption"][0].startswith("Магадлалын нийцэл (шууд бүртгэл): хэлсэн магадлал ба бодит давтамж; цэг диагональ дээр")
    assert got["empty"] == ["Оноосон таамаг хүрэлцэхгүй тул зураг алга (n = 1,180)."]


def test_the_level_hit_record_is_drawn_from_api_analysis_as_served_in_node(tmp_path):
    got = run(tmp_path, "ledger_level.js", (
        f"  answers = [{json.dumps(level_body())}];\n"
        "  await load('levelrec', LEVELREC_URL, takeLevelRecord, renderLedgerLevel); out.view = view('ledger-level');\n"
        "  out.asked = asked.slice(); out.kept = Object.keys(panels.levelrec.data).sort();\n"
        f"  answers = [{json.dumps(level_body(source={'source': 'twelvedata', 'symbol': 'XAU/USD'}))}];\n"
        "  out.other = await load('levelrec', LEVELREC_URL, takeLevelRecord, renderLedgerLevel); out.otherView = view('ledger-level');\n"
        f"  answers = [{json.dumps(level_body(window='4h'))}];\n"
        "  out.window = await load('levelrec', LEVELREC_URL, takeLevelRecord, renderLedgerLevel);\n"
    ))
    rows = got["view"]["rows"][0]
    assert rows[0] == ["Цонх", "Шийдэгдсэн", "Магадлалтай (n)", "Brier", "Суурийн Brier", "Давуу байдал", "Долоо хоног", "Дүгнэлт"]
    assert rows[1] == ["30 минут", "412 · хүлээгдэж буй 6 · хассан 2", "400", "0.2123", "0.2301", "+0.077", "3",
                       "Дүгнэлт хараахан хийхгүй (8 долоо хоног, 2,000 зорилт хэрэгтэй)"]
    assert rows[2] == ["1 цаг", "412 · хүлээгдэж буй 6 · хассан 2", "2,100", "0.2123", "0.2301", "+0.077 · 95% (ойролцоо): −0.010…+0.030",
                       "9", "батлагдаагүй"]
    assert rows[3] == ["4 цаг", "0 · хүлээгдэж буй 6 · хассан 2", "0", "—", "—", "—", "3",
                       "Дүгнэлт хараахан хийхгүй (8 долоо хоног, 2,000 зорилт хэрэгтэй)"]
    assert got["asked"] == ["/api/analysis?window=1h"] and got["kept"] == ["live_record", "source", "updated_at"]
    note = got["view"]["notes"][-1]
    assert "өөр дүрэм" in note and "Хоёр хүснэгтийг нэмэхгүй, дундажлахгүй." in note and "Binance XAUUSDT" in note
    # Another feed's record is refused (the earlier one stays, marked stale); so is an answer of another window.
    assert got["other"] is False and got["otherView"]["stale"] is True and "Хуучирсан" in got["otherView"]["text"]
    assert got["window"] is False


def test_the_horizon_switch_redraws_the_answer_held_and_asks_nothing_in_node(tmp_path):
    got = run(tmp_path, "ledger_switch.js", (
        f"  answers = [{json.dumps(ledger())}];\n"
        "  await load('ledger', LEDGER_URL, takeLedger, renderLedger); renderLedgerHorizon();\n"
        "  out.before = [$('ledger-horizon').children.map(function (b) { return b.getAttribute('aria-pressed'); }), view('ledger-body').rows[0].length];\n"
        "  chooseLedgerHorizon('15m'); out.quarter = view('ledger-body'); out.stored = stored['tradepilot.ledger.horizon'];\n"
        "  out.pressed = $('ledger-horizon').children.map(function (b) { return b.getAttribute('aria-pressed'); });\n"
        "  chooseLedgerHorizon('4h'); out.four = view('ledger-body').empties; chooseLedgerHorizon('2h'); out.kept = ledgerView.horizon;\n"
        "  out.asked = asked.length;\n"
    ))
    assert got["before"] == [["false", "true", "false", "false"], 3]
    ridge_row = got["quarter"]["rows"][0][1]
    assert ridge_row[2] == "өгдөггүй" and ridge_row[4] == "төвийн алдааны ялгаа +0.001 · интервал тооцоогүй · n = 1,180"
    assert ridge_row[10] == "9.46" and ridge_row[11] == "9.46 · ялгаа +0.001 · интервал тооцоогүй · n = 1,180"
    assert got["stored"] == "15m" and got["pressed"] == ["true", "false", "false", "false"]
    assert got["four"] == ["Хоосон: энэ хугацаанд оноосон таамаг хараахан алга."] and got["kept"] == "4h" and got["asked"] == 1


def test_the_jobs_are_asked_on_their_screens_and_the_control_is_wired_through_on():
    tick = js_part("panelTick")
    assert "if (screenShown('live') && state.source.name && panelDue(ledgerNow, PANEL_EVERY_MS.ledgerNow)) {" in tick
    assert "runPanelJob(ledgerNow, LEDGER_LATEST_URL, takeLedgerLatest).then(function () {" in tick
    assert "if (wantsGrades() && state.source.name && panelDue(ledger, PANEL_EVERY_MS.ledger)) {" in tick
    assert "if (wantsGrades() && state.source.name && panelDue(levelrec, PANEL_EVERY_MS.levelrec)) {" in tick
    assert "runPanelJob(levelrec, LEVELREC_URL, takeLevelRecord).then(function () {" in tick
    assert tick.index("LEDGER_LATEST_URL") < tick.index("safe(tickAnalysis);")
    assert "ledgerNow: 60000, ledger: 120000, levelrec: 300000," in js_part("PANEL_EVERY_MS")
    assert "ledgerHorizon: 'tradepilot.ledger.horizon'," in js_part("STORE")
    assert "const ledgerView = { horizon: storedChoice(STORE.ledgerHorizon, LEDGER_HORIZONS, '1h') };" in APP
    assert "on('ledger-horizon', 'click', function (event) {" in js_part("wirePanels")
    assert "if (error.code === 'ledger_unavailable') {" in js_part("panelErrorText")
    for part in ("renderPredict", "renderLedger", "renderLedgerLevel"):
        assert f"safe({part});" in js_part("renderZoneParts") and f"safe({part});" in js_part("initPanels"), part
    assert "safe(renderLedgerHorizon);" in js_part("initPanels")
    assert "const LEVELREC_URL = '/api/analysis?window=1h';" in APP and "analysisAnswer(body, '1h');" in js_part("takeLevelRecord")
    # Reuse of the shared failure lines: no new «Дахин оролдох» button in the ledger's code.
    assert not any("'Дахин оролдох'" in js_part(name) for name in LEDGER_PARTS)


def test_the_servers_starting_answers_and_a_case_without_its_baseline_row_in_node(tmp_path):
    # Before the first check: no time, no counts; the record says «Хоосон», the live panel the writer's reason.
    starting_head = {"updated_at": None, "prereg": {"file": "2026-12-20-prediction-ledger.md", "sha256": None, "ok": False},
                     "writer": {"state": "waiting", "reason": "history_loading",
                                "history": {"loaded": False, "candles": 0, "from": None}, "skipped": {}}}
    starting_latest = head(**starting_head, status="unavailable", reason="history_loading", origin_time=None, last_close=None,
                           written_at=None, horizons=[])
    starting_record = head(**starting_head, status="empty", reading_rule=ledger()["reading_rule"], counts=None, since=None,
                           until=None, horizons=[])
    # An eligible case whose baseline row was not written (too little history at 24 h): its reason, nothing else.
    short = latest()
    short["horizons"][3] = {"horizon": "24h", "horizon_s": 86400, "target_time": ORIGIN + 86400, "eligible": True,
                            "skip_reason": "insufficient_history", "ref_price": None, "dead_zone": None,
                            "neutral_low": None, "neutral_high": None, "disagreement": None,
                            "models": [bare(climatology(86400)) | {"p": None, "largest": None, "native": None, "range": None,
                                                                   "band": None, "measured": None, "thin_tail": None}]}
    # A model listed from its record but without a row at this close.
    missing = latest()
    missing["horizons"][1]["models"][1].update(p=None, largest=None, native=None, range=None, band=None, measured=None)
    got = run(tmp_path, "ledger_starting.js", (
        f"  answers = [{json.dumps(starting_latest)}, {json.dumps(starting_record)}, {json.dumps(short)}, {json.dumps(missing)}];\n"
        "  await load('ledgerNow', LEDGER_LATEST_URL, takeLedgerLatest, renderPredict); out.live = view('predict-body');\n"
        "  out.meta = $('predict-meta').textContent;\n"
        "  await load('ledger', LEDGER_URL, takeLedger, renderLedger); out.record = view('ledger-body');\n"
        "  await load('ledgerNow', LEDGER_LATEST_URL, takeLedgerLatest, renderPredict); out.short = view('predict-body');\n"
        "  await load('ledgerNow', LEDGER_LATEST_URL, takeLedgerLatest, renderPredict); out.missing = view('predict-body');\n"
    ))
    live, record = got["live"], got["record"]
    assert live["errors"] == 0 and "Сүүлийн 90 хоногийн лааг эх үүсвэрээс татаж байна." in live["notes"]
    assert live["empties"] == ["Хоосон: бичсэн таамаг хараахан алга."] and got["meta"] == "эх үүсвэр Binance XAUUSDT · шалгасан —"
    assert record["errors"] == 0 and record["empties"] == ["Хоосон: оноосон таамаг хараахан алга."]
    assert "Бүртгэлийн файлыг хараахан уншаагүй · эх үүсвэр Binance XAUUSDT" in record["notes"]
    assert "Урьдчилсан бүртгэл: docs/prereg/2026-12-20-prediction-ledger.md · хараахан батлагдаагүй · дүрэм ledger-1" in record["notes"]
    assert "Сүүлийн 90 хоногийн лааг эх үүсвэрээс татаж байна." in record["notes"]
    day = got["short"]["cells"][3]
    assert day["lines"][1] == "Түүх хүрэлцэхгүй тул таамаг бичээгүй." and day["probs"] == [] and "Саармаг:" not in " ".join(day["lines"])
    assert got["short"]["errors"] == 0 and len(got["short"]["cells"]) == 4
    hour = got["missing"]["cells"][1]
    assert "Энэ M15 хаалтад энэ загвар таамаг бичээгүй." in hour["lines"] and len(hour["probs"]) == 3  # the baseline's


def test_a_record_with_nothing_scored_shows_dashes_not_a_missing_ability_in_node(tmp_path):
    body = ledger()
    fresh = record_row("climatology", True, with_p=False, rows={"scored": 0, "pending": 12, "unscorable": 0}, weeks=0, slots=0,
                       range=None, since=None, until=None)
    body["horizons"].append({"horizon": "4h", "horizon_s": 14400, "records": [fresh]})
    got = run(tmp_path, "ledger_fresh.js", (
        f"  answers = [{json.dumps(body)}];\n"
        "  await load('ledger', LEDGER_URL, takeLedger, renderLedger); chooseLedgerHorizon('4h'); out.view = view('ledger-body');\n"
    ))
    row = got["view"]["rows"][0][1]
    assert row[1] == "0" and set(row[2:13]) == {"—"} and row[13] == "харьцуулах суурь"
    assert "өгдөггүй" not in " ".join(row)
