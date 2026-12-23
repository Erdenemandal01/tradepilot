"""«Зах зээлийн шинжилгээ» on «Шууд самбар» (2026-12-07, the owner's request for XAUUSD day trading).

One card under the signal card (also in one column: chart, signal card, this card), drawn from GET /api/analysis: the higher structure
and the nearest zone, a row per timeframe (a row moves the chart and highlights its nearest zones), the window
«30 мин / 1 цаг / 4 цаг» apart from the chart's interval, and the targets with their probabilities (only where the
server shows one), distances and example counts (a row draws a dashed price line). The chart draws the zones of the
interval on screen as translucent ranges (a series primitive). These tests run the real app.js functions in node
over stand-ins for the DOM, the chart and the network, and check the page files.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from backend.tests.test_page_text import APP, CSS, FAKE_DOM, MARKET_PARTS, PAGE, TREE, js_part, js_parts, run_node

ANALYSIS_PARTS = (
    "ANALYSIS_WINDOWS", "ANALYSIS_WINDOW_WORDS", "ANALYSIS_TFS", "ANALYSIS_HIGHER", "ANALYSIS_LEVEL_TF",
    "ANALYSIS_STATUSES", "ANALYSIS_SIDES", "ANALYSIS_EVERY_MS", "ANALYSIS_CATCHUP_MS", "ANALYSIS_CATCHUP_TRIES",
    "ANALYSIS_PROB_NONE", "ANALYSIS_NO_SKILL", "ANALYSIS_WINDOW_ENDED", "ANALYSIS_REACHED", "ANALYSIS_NO_PRICE", "ANALYSIS_FAR_X", "ANALYSIS_FAR_NOTE", "STRUCTURE_WORDS", "STRUCTURE_BRIEF", "UNSUPPORTED_BRIEF", "ZONE_SIDE_WORDS", "ZONE_STATE_WORDS", "ANALYSIS_FEED_WORDS", "ZONE_COLOR",
    "analysisJob", "analysisChart", "wantsAnalysis", "analysisAnswer", "takeAnalysis", "analysisRowOf", "zoneOk",
    "zoneKey", "zoneRangeText", "targetOk", "targetProb", "probText", "analysisStale", "analysisSourceText",
    "analysisFreshAt", "analysisHolidayText", "analysisMetaText", "analysisBox", "analysisStatusNode", "analysisNearTf", "analysisNearNode", "analysisTopNode",
    "zoneCellNode", "structureReason", "structureBrief", "analysisTableNode", "analysisSetEnded", "analysisTargetsNodes", "analysisSkillText", "analysisRecordNodes", "analysisFocusKey",
    "restoreAnalysisFocus", "analysisViewKeys", "renderAnalysis", "renderAnalysisBody", "renderAnalysisWindow", "sameTargetSet", "chooseAnalysisWindow",
    "planAnalysisCatchup", "tickAnalysis", "onAnalysisRowPick", "pickAnalysisRow", "analysisRowWhat", "analysisRowMessage", "analysisHighlight",
    "analysisIntervalChanged", "onAnalysisTargetPick", "pickAnalysisTarget", "analysisLineText", "updateAnalysisLevels",
    "syncAnalysisLines",
    "initAnalysisZones",
    "offChart", "offPrice", "zoneClosed", "syncAnalysisZones", "zoneRank", "zoneLogical", "zoneBox", "paintZone", "drawAnalysisZones",
    "MONTHS", "WEEK_OFFSET", "candleOpen", "nextOpen", *MARKET_PARTS,
)  # fmt: skip
STEP = 900
T0 = 1795161600  # an M15 open (2026-11-20 08:00 UTC)
NOW_S = T0 + 100 * STEP + 125  # two minutes into the forming candle 100
PRICE_NONE = "Магадлал тооцоход өгөгдөл хүрэлцээгүй"


def clock(seconds: int, with_seconds: bool = False) -> str:
    """The page's display clock (UTC+8), as fmtClock / fmtStampSec write it."""
    return datetime.fromtimestamp(seconds + 8 * 3600, tz=timezone.utc).strftime("%H:%M:%S" if with_seconds else "%H:%M")


def zone(side: str, low: float, high: float, pivot: int, state: str = "untouched", broke: int | None = None,
         tf: str = "M15", step: int = STEP) -> dict:
    """A zone as the server sends it: known 3 candles after its pivot (k = 2: the close of the 2nd candle after)."""
    word = "өсөх" if side == "bullish" else "буурах"
    return {"side": side, "tf": tf, "low": low, "high": high, "swing_time": T0 + pivot * step,
            "known_at": T0 + (pivot + 3) * step, "reason_mn": f"{tf} {word} бүс: туршилтын үндэслэл.",
            "invalidation": low if side == "bullish" else high, "state": state,
            "state_at": None if broke is None else T0 + broke * step}


def structure(state: str) -> dict:
    """A structure block as the server sends it (core.structure.structure_at's codes and words)."""
    words = {"up": "Өсөх бүтэц: оргил өндөрссөн (HH), ёроол өндөрссөн (HL).",
             "down": "Буурах бүтэц: оргил намссан (LH), ёроол намссан (LL).",
             "sideways": "Хажуугийн хөдөлгөөн: оргил өндөрссөн (HH), ёроол намссан (LL).",
             "insufficient": "Өгөгдөл хүрэлцээгүй: батлагдсан оргил 1, ёроол 2 байна (тус бүр дор хаяж 2 хэрэгтэй)."}
    codes = {"up": "hh_hl", "down": "lh_ll", "sideways": "hh_ll", "insufficient": "insufficient_swings"}
    swing = {"kind": "high", "time": T0, "price": 4200.0, "confirmed_at": T0 + 3 * STEP}
    highs, lows = ([swing], [swing, swing]) if state == "insufficient" else ([swing, swing], [swing, swing])
    return {"state": state, "reason": codes[state], "reason_mn": words[state], "last_highs": highs, "last_lows": lows}


SUPPORT = zone("bullish", 4190.2, 4193.8, 50, "tested", None)
RESISTANCE = zone("bearish", 4215.3, 4218.9, 40)
BROKEN = zone("bearish", 4230.0, 4233.0, 20, "broken", 70)
H1_SUPPORT = zone("bullish", 4170.0, 4178.0, 10, tf="H1", step=3600)
H1_RESISTANCE = zone("bearish", 4240.0, 4246.0, 12, tf="H1", step=3600)


def row(tf: str, supported: bool, state: str = "insufficient", support=None, resistance=None, zones=None, **extra) -> dict:
    base = {"tf": tf, "supported": supported, "reason": None, "reason_mn": None, "candles": 1500,
            "as_of": T0 + 100 * STEP, "gaps": 0, "stale": False, "structure": structure(state),
            "support": support, "resistance": resistance, "zones": zones or []}
    base.update(extra)
    return base


def answer(window: str = "1h", status: str = "ready", **extra) -> dict:
    computed = NOW_S - 110
    start = T0 + 100 * STEP  # the server's set: the trainer's window, from the M15 close (levels_as_of)
    span = {"30m": 1800, "1h": 3600, "4h": 14400}[window]
    probs = {"30m": 0.71, "1h": 0.62, "4h": 0.88}
    body = {
        "status": status, "window": window, "updated_at": NOW_S - 30, "last_fresh_at": NOW_S - 30,
        "source": {"source": "binance", "symbol": "XAUUSDT"}, "price": 4203.1, "feed": "ok",
        "level_timeframe": "M15", "k": 2,
        "timeframes": [
            row("M1", False, reason="too_few_candles", reason_mn="Хаагдсан лаа 100-аас цөөн тул бүтэц тооцоогүй", candles=42),
            row("M5", True, "down"),
            row("M15", True, "up", SUPPORT, RESISTANCE, [BROKEN, RESISTANCE, SUPPORT]),
            row("M30", True, "insufficient"),
            row("H1", True, "up", H1_SUPPORT, H1_RESISTANCE, [H1_SUPPORT, H1_RESISTANCE]),
            row("H4", True, "sideways", stale=True),
            row("D1", False, reason="not_available", reason_mn="Энэ хугацааны лааг эх сурвалжаас авах боломжгүй", candles=0),
        ],
        "higher": {"H1": "up", "H4": "sideways", "D1": None},
        "conflict_mn": "H1 өсөх бүтэцтэй, M5 дээр богино хугацааны бууралт үргэлжилж байна",
        "targets": {
            "window": window, "computed_at": computed, "candle_time": T0 + 99 * STEP, "levels_as_of": T0 + 100 * STEP,
            "price_at_computation": 4202.9, "price_live": 4203.0, "atr": 4.2, "window_start": start,
            "window_end": start + span, "model_trained_at": NOW_S - 86400, "logged": True, "market_open": True,
            "expired": False,
            "up": {"price": 4215.3, "kind": "zone", "label_mn": "M15 буурах бүсийн доод зах", "known_at": T0 + 43 * STEP,
                   "distance_usd": 12.4, "distance_pct": 0.295, "x": 2.952, "prob": probs[window], "n_examples": 4812,
                   "shown": True, "reason": None, "why": None, "reason_mn": None},
            "down": {"price": 4193.8, "kind": "zone", "label_mn": "M15 өсөх бүсийн дээд зах", "known_at": T0 + 53 * STEP,
                     "distance_usd": 9.1, "distance_pct": 0.217, "x": 2.167, "prob": None, "n_examples": 150,
                     "shown": False, "reason": "insufficient", "why": "few_examples", "reason_mn": PRICE_NONE},
        },
        "model": {"available": True, "reason": None, "trained_at": NOW_S - 86400, "data_range": None,
                  "display_rule": {"min_bin_n": 200, "min_skill": 0.0},
                  "metrics": {w: {"n_test": 65812, "skill": s, "brier": 0.15, "brier_climatology": 0.2}
                              for w, s in (("30m", 0.28), ("1h", 0.259), ("4h", 0.192))},
                  "reliability": {}},
        "live_record": {"30m": {"settled": 0, "hits": 0, "brier": None, "scored": 0, "pending": 2, "excluded": 0, "since": None},
                        "1h": {"settled": 12, "hits": 7, "brier": 0.18, "scored": 12, "pending": 3, "excluded": 1, "since": T0},
                        "4h": {"settled": 4, "hits": 4, "brier": None, "scored": 0, "pending": 9, "excluded": 0, "since": T0}},
    }
    body.update(extra)
    return body


def analysis_script(tf: str = "M15") -> str:
    """The panel's real code with stand-ins for the page around it (the DOM, the chart, the network, the screen)."""
    return (
        FAKE_DOM
        + js_parts("MINUS", "DASH", "EN_DASH", "REQUEST_TIMEOUT_MS", "SVG_NS", "CIRCLE", "ICONS", "STEP", "SOURCE_NAMES",
                   "COLOR", "MONO", "PANEL_AFTER_CLOSE_MS", "PANEL_FAIL_PAUSE_MS", "PANEL_RETRY_MIN_MS", "PANEL_RETRY_MAX_MS")
        + f"const NOW_S = {NOW_S};\nconst T0 = {T0};\n"
        + "const state = { offset: 8, tick: null, leaving: false };\n"
        + "function estimatedNow() { return NOW_S; }\nfunction nowSeconds() { return NOW_S; }\n"
        + "const stored = {};\nfunction readStore(key) { return Object.prototype.hasOwnProperty.call(stored, key) ? stored[key] : null; }\n"
        + "function writeStore(key, value) { stored[key] = String(value); }\n"
        + "const STORE = { analysisWindow: 'tradepilot.analysis.window' };\n"
        + "function setText(node, text) { if (node && node.textContent !== text) { node.textContent = text; } }\n"
        + "function show(node, on) { if (node && node.hidden === on) { node.hidden = !on; } }\n"
        + f"const chart = {{ tf: '{tf}', loadedTf: '{tf}', series: null, api: null, bars: [], index: new Map(), fontScale: 1 }};\n"
        + "const panels = { candle: null, candleWall: 0 };\n"
        + "let screen = 'live';\nfunction screenShown(name) { return name === screen; }\n"
        + "const picked = [];\nfunction pickTimeframe(tf) { picked.push(tf); chart.tf = tf; chart.loadedTf = null; }\n"
        + "function tfSupported(tf) { return tf !== 'M30'; }\n"
        + "const said = [];\nfunction announce(text) { said.push(text); }\n"
        + "function focusNode() {}\n"
        + "const retried = [];\nfunction retryPanel(job) { retried.push(job === analysisJob ? 'analysis' : 'other'); }\n"
        + "function removeLines(list) { for (const line of list) { chart.series.removePriceLine(line); } return []; }\n"
        + "class AuthError extends Error {}\n"
        + "const asked = [];\nlet answerOf = null;\nfunction getJSON(url) { asked.push(url); return answerOf(url); }\n"
        + "function panelTick() { tickAnalysis(); }\n"
        + js_parts("storedChoice", "pad2", "shifted", "fmtClock", "fmtDay", "dayIndex", "fmtStamp", "fmtStampSec", "fmtDate",
                   "fmtPrice", "fmtSigned", "fmtCount", "el", "icon", "cell", "panelFailure", "runPanelJob", "panelDue",
                   "panelErrorText", "panelErrorNode", "staleWords", "staleNode")
        + js_parts(*ANALYSIS_PARTS)
        # What a test reads back: a node's rows as cell texts, its buttons, its classes.
        + "function rowsOf(node) { return node.all(function (n) { return n.tagName === 'TR'; }).map(function (tr) {\n"
        "  return { cls: tr.className, tf: tr.getAttribute('data-tf'), side: tr.getAttribute('data-side'),\n"
        "    cells: tr.children.map(function (c) { return c.textContent; }) }; }); }\n"
        "function buttonsOf(node) { return node.all(function (n) { return n.tagName === 'BUTTON'; }).map(function (b) {\n"
        "  return [b.textContent, b.className, b.getAttribute('aria-pressed'), b.getAttribute('aria-label'), b.getAttribute('data-focus')]; }); }\n"
        "function view() { const body = $('analysis-body'); const targets = $('analysis-targets');\n"
        "  return { meta: $('analysis-meta').textContent, body: body.textContent, targets: targets.textContent,\n"
        "    rows: rowsOf(body), targetRows: rowsOf(targets), buttons: buttonsOf(body), targetButtons: buttonsOf(targets),\n"
        "    stale: $('analysis').classList.contains('is-stale'), msg: $('analysis-msg').textContent, titles: titlesOf(body) }; }\n"
        "function titlesOf(node) { const out = {}; node.all(function (n) { return n.tagName === 'TR' && n.getAttribute('data-tf'); })\n"
        "  .forEach(function (tr) { out[tr.getAttribute('data-tf')] = tr.children[4].title; }); return out; }\n"
    )


def test_the_card_sits_under_the_signal_card_with_its_window_control_and_honest_notes():
    card = TREE.by_id("analysis")
    assert card["tag"] == "section" and TREE.screen_of("analysis") == "live"
    assert card["attrs"]["aria-labelledby"] == "analysis-title" and "analysis-card" in card["attrs"]["class"]
    assert TREE.by_id("analysis-title")["text"].strip() == "Зах зээлийн шинжилгээ"
    # In the workspace beside the chart, right after the signal card in the page order, both in one right-column item
    # (.live-right); the next news and the newest signals (.live-lower) follow it (the left column under the chart on
    # a desktop). Review 2026-12-07 round 2: one item, so the right column's height never opens a gap under the chart.
    workspace = TREE.by_id("chart")["parents"][-1]
    assert "workspace" in workspace["attrs"]["class"]
    children = [n for n in TREE.nodes if n["parents"] and n["parents"][-1] is workspace]
    assert [n["attrs"].get("id") or n["attrs"].get("class") for n in children] == ["chart", "live-right", "live-lower"]
    right = children[1]
    assert card["parents"][-1] is right and TREE.by_id("side")["parents"][-1] is right
    inside = [n["attrs"].get("id") for n in TREE.nodes if n["parents"] and n["parents"][-1] is right]
    assert inside == ["side", "analysis"]
    for ident in ("news-tile", "recent"):
        assert children[2] in TREE.by_id(ident)["parents"], ident
    for ident in ("analysis-meta", "analysis-body", "analysis-msg", "analysis-window", "analysis-targets"):
        assert card in TREE.by_id(ident)["parents"], ident
    assert TREE.by_id("analysis-msg")["attrs"]["role"] == "status"
    # The window: its own labelled group, apart from the chart's interval, 1 цаг before the script says otherwise.
    group = TREE.by_id("analysis-window")
    assert group["attrs"]["role"] == "group" and group["attrs"]["aria-labelledby"] == "analysis-window-label"
    assert "графикийн интервалаас тусдаа" in TREE.by_id("analysis-window-label")["text"]
    buttons = [n for n in TREE.nodes if group in n["parents"] and n["tag"] == "button"]
    assert [(b["attrs"]["data-window"], b["text"].strip(), b["attrs"]["aria-pressed"]) for b in buttons] == [
        ("30m", "30 мин", "false"), ("1h", "1 цаг", "true"), ("4h", "4 цаг", "false")]
    assert all(b["attrs"]["type"] == "button" for b in buttons)
    # The honesty rules in words a reader sees (not in a tooltip, not behind a fold).
    text = " ".join(card["text"].split())
    for words in ("AI-ийн итгэл биш", "Дээд, доод магадлал тус тусдаа: нийлбэр нь 100% байх албагүй.",
                  "walk-forward", "Зөвхөн хаагдсан лаа, батлагдсан оргил, ёроол ашиглана",
                  "M15 лаа хаагдах бүрт шинэ зорилт гарна, гарсан зорилтыг дараа нь өөрчлөхгүй", "Дохио биш, зөвлөгөө биш",
                  # Review round 2: the number is one per distance for every hour of the day, said where it is read;
                  # a target reached inside its window says so instead of a percentage.
                  "Магадлал нь өдрийн бүх цагийн дундаж: Нью-Йоркийн цагаар 08–10 (АНУ-ын өглөө) ба 18–21 цагт",
                  "Цонхны дотор үнэ түвшинд хүрвэл хувийн оронд «Хүрсэн HH:MM» гэж бичнэ.",
                  "дахин дарвал арилгана"):
        assert words in text, words
    assert "тогтоож, дараа нь солихгүй" not in text  # the shown set is replaced at every M15 close (review round 2)
    assert not any(n["tag"] in ("details", "select", "dialog") for n in TREE.nodes if card in n["parents"])  # no nested menus
    # The chart's legend names the zones and the target line.
    legend = " ".join(TREE.by_id("chart")["text"].split())
    assert "Өсөх / буурах бүс (шинжилгээ): Хүрээгүй, Шалгасан, Эвдэрсэн" in legend
    # The target lines: a target row (not a timeframe row) draws them, the upper teal and the lower rose.
    assert "Зорилт ↑ / ↓: шинжилгээний зорилтын мөр дээр дарахад тасархай шугам" in legend
    assert 'class="swatch swatch-target"' in PAGE and 'class="swatch swatch-target-down"' in PAGE
    assert ".swatch-target-down {\n  border-top-color: #f47787;" in CSS.replace("\r\n", "\n")
    assert "сигнал" not in PAGE.lower()


def test_the_layout_puts_it_under_the_signal_card_and_the_lower_cards_under_the_chart():
    # Desktop: the right column (signal card, analysis card under it) is one item spanning both rows, the lower cards
    # in the chart's column right under it: the chart's row is the chart's height, so a tall right column never opens
    # a blank block under the chart (review round 2: 313 px at 1920x1080 with the right column split into rows).
    # One column (up to 1100 px, phones too) in the page order: chart, signal card, analysis, lower cards.
    base = CSS[CSS.index("\n.workspace {"):CSS.index("\n}\n", CSS.index("\n.workspace {"))]
    assert 'grid-template-areas:\n    "chart right"\n    "lower right";' in base
    assert "grid-template-rows: auto 1fr;" in base and "align-items: start;" in base
    assert ".workspace > .live-right {\n  grid-area: right;\n}" in CSS
    assert ".workspace > .live-lower {\n  grid-area: lower;\n}" in CSS
    assert ".live-right {\n  display: flex;\n  flex-direction: column;\n  gap: 16px;\n  min-width: 0;\n}" in CSS
    assert "grid-area: side" not in CSS and "grid-area: analysis" not in CSS
    mid = CSS[CSS.index("@media (max-width: 1100px)"):]
    mid = mid[:mid.index("\n}\n")]
    assert '"chart"\n      "right"\n      "lower";' in mid and "grid-template-rows: none;" in mid
    narrow = CSS[CSS.index("@media (max-width: 860px)"):]
    narrow = narrow[:narrow.index("\n}\n")]
    assert ".workspace" not in narrow  # no reorder: the visual order is the DOM (keyboard, screen reader) order
    # On a phone both analysis tables fit their 320 px box (no sideways scroll bar for a few pixels).
    phone = CSS[CSS.rindex("@media (max-width: 560px)"):]
    assert CSS.index("\n.analysis-table {") < CSS.rindex("@media (max-width: 560px)")  # after the rules it narrows
    assert ".analysis-table {\n    min-width: 0;\n  }" in phone and ".analysis-prob.is-none {\n    min-width: 88px;" in phone
    # The probability and the distance never share a style; the zones' colours are the candles', never the forecast's.
    for rule in (".analysis-prob strong {", ".targets-table td.analysis-distance {", ".analysis-dist {", ".swatch-zone-bull,",
                 ".analysis-card.is-stale .analysis-top,"):
        assert rule in CSS, rule
    colors = js_part("ZONE_COLOR")
    assert "50, 200, 172" in colors and "244, 119, 135" in colors and "166, 138, 255" not in colors and "a68aff" not in colors


def test_the_wiring_polls_with_runpaneljob_and_never_touches_the_signal_or_the_streams():
    assert "safe(tickAnalysis);" in js_part("panelTick")
    tick = js_part("tickAnalysis")
    assert "runPanelJob(job, '/api/analysis?window=' + encodeURIComponent(windowName)," in tick
    assert "panelDue(job, ANALYSIS_EVERY_MS)" in tick and "if (!wantsAnalysis()) {" in tick
    assert "function wantsAnalysis() {\n    return screenShown('live');\n  }" in APP
    assert "const ANALYSIS_EVERY_MS = 60000;" in APP
    for wiring in ("on('analysis-body', 'click', onAnalysisRowPick);", "on('analysis-targets', 'click', onAnalysisTargetPick);",
                   "on('analysis-window', 'click',", "chooseAnalysisWindow(button.getAttribute('data-window'));"):
        assert wiring in APP, wiring
    # The chart: the primitive is made with the chart; zones follow a load and an interval switch; the price range keeps
    # the highlight and the target lines; the panel is drawn again when the display zone changes.
    assert "safe(initAnalysisZones);" in js_part("initChart")
    assert "safe(syncAnalysisZones);" in js_part("setBars") and "safe(syncAnalysisZones);" in js_part("pickTimeframe")
    assert "analysisIntervalChanged(tf);" in js_part("pickTimeframe")
    assert "analysisChart.levels]" in js_part("allLevels")
    assert "safe(renderAnalysis);" in js_part("renderZoneParts") and "safe(renderAnalysisWindow);" in js_part("initPanels")
    assert "analysisAnswer(body, windowName);" in js_part("takeAnalysis")
    assert "throw new Error('analysis: not the expected answer');" in js_part("analysisAnswer")
    assert "if (error.code === 'analysis_unavailable') {" in js_part("panelErrorText")
    # The primitive draws under the candles, on the canvas only, and never throws into the chart.
    init = js_part("initAnalysisZones")
    assert "chart.series.attachPrimitive(analysisChart.primitive);" in init and "return 'bottom';" in init
    draw = js_part("drawAnalysisZones")
    assert "try {" in draw and "} catch (error) {" in draw
    # Nothing here sends a signal, a notification or another request, sets a style or writes HTML.
    for name in ANALYSIS_PARTS:
        body = js_part(name)
        for banned in ("innerHTML", "insertAdjacentHTML", ".style", "notify", "pushNotice", "beep(", "state.snap",
                       "card.side", "fetch(", "getJSON(", "EventSource", "openChartStream", "loadCandles"):
            assert banned not in body, (name, banned)
    assert not re.search(r"[сС]игнал", "".join(js_part(name) for name in ANALYSIS_PARTS))


def test_the_card_shows_structure_zones_conflict_and_targets_in_node(tmp_path):
    script = analysis_script() + (
        "const out = {};\n"
        "renderAnalysis(); out.loading = view();\n"
        f"analysisJob.data = analysisAnswer({json.dumps(answer())}, '1h'); analysisJob.okServer = NOW_S - 30;\n"
        "renderAnalysis(); out.ready = view();\n"
        "out.again = (renderAnalysis(), $('analysis-body').children.length);\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "analysis_render.js", script)
    assert got["loading"]["body"] == "Ачаалж байна" and got["loading"]["targets"] == "Ачаалж байна"
    assert got["loading"]["meta"] == "" and got["loading"]["buttons"] == []
    ready = got["ready"]
    assert ready["meta"] == f"Шинэчилсэн {clock(NOW_S - 30)} · үнэ 4203.10 · Binance XAUUSDT"
    assert ready["stale"] is False and ready["msg"] == ""
    # Top: the higher structure, then the nearest zone of the chart's interval (M15 here), its state and distance.
    assert ready["body"].startswith("Том зурагH1 ӨсөхH4 ХажууD1 —")
    assert "Ойрын бүс (M15)Өсөх бүс 4190.20–4193.80Шалгасан · үнээс 9.30 доорM15 өсөх бүс: туршилтын үндэслэл." in ready["body"]
    # Middle: one row per timeframe, shortest first; unsupported and insufficient rows marked, with the reason.
    rows = {r["tf"]: r for r in ready["rows"] if r["tf"]}
    assert list(rows) == ["M1", "M5", "M15", "M30", "H1", "H4", "D1"]
    header = next(r for r in ready["rows"] if not r["tf"])
    assert header["cells"] == ["Интервал", "Бүтэц", "Ойрын дэмжлэг", "Ойрын эсэргүүцэл", "Товч үндэслэл"]
    assert "Интервал бүрийн бүтэц" in ready["body"] and "Хугацаа" not in ready["body"]
    # «Товч үндэслэл» is short enough for the right column; the server's full sentence is the cell's title.
    assert rows["M1"]["cells"] == ["M1", "Тооцоогүй", "—", "—", "лаа 42/100"]
    assert rows["M1"]["cls"] == "is-off" and rows["D1"]["cls"] == "is-off" and rows["M30"]["cls"] == "is-off"
    assert rows["D1"]["cells"][1] == "Тооцоогүй" and rows["D1"]["cells"][4] == "эх сурвалжид алга"
    assert rows["M30"]["cells"][1] == "Хүрэлцээгүй" and rows["M30"]["cells"][4] == "оргил 1/2, ёроол 2/2"
    assert rows["M5"]["cells"] == ["M5", "Буурах", "—", "—", "оргил ↓, ёроол ↓"] and rows["M5"]["cls"] == ""
    # The chart's interval is marked; a support shows its top edge, a resistance its bottom edge, each with its state.
    assert rows["M15"]["cls"] == "is-current" and rows["M15"]["cells"] == [
        "M15графикт", "Өсөх", "4193.80Шалгасан", "4215.30Хүрээгүй", "оргил ↑, ёроол ↑"]
    assert rows["H4"]["cells"] == ["H4хуучирсан", "Хажуу", "—", "—", "оргил ↑, ёроол ↓"]
    assert ready["titles"] == {
        "M1": "Хаагдсан лаа 100-аас цөөн тул бүтэц тооцоогүй", "M5": "Буурах бүтэц: оргил намссан (LH), ёроол намссан (LL).",
        "M15": "Өсөх бүтэц: оргил өндөрссөн (HH), ёроол өндөрссөн (HL).",
        "M30": "Өгөгдөл хүрэлцээгүй: батлагдсан оргил 1, ёроол 2 байна (тус бүр дор хаяж 2 хэрэгтэй).",
        "H1": "Өсөх бүтэц: оргил өндөрссөн (HH), ёроол өндөрссөн (HL).",
        "H4": "Хажуугийн хөдөлгөөн: оргил өндөрссөн (HH), ёроол намссан (LL).",
        "D1": "Энэ хугацааны лааг эх сурвалжаас авах боломжгүй"}
    # Under the table the full reason of the chart's interval, in the server's words.
    assert "M15: Өсөх бүтэц: оргил өндөрссөн (HH), ёроол өндөрссөн (HL).H1 өсөх бүтэцтэй" in ready["body"]
    # Each interval is a real button (keyboard, screen reader), not a tabindex row.
    assert ready["buttons"][2] == ["M15", "row-open", "false", "M15: график энэ интервалд шилжиж ойрын бүсийг тодруулна",
                                   "tf:M15"]
    assert len(ready["buttons"]) == 7
    # The server's conflict sentence under the table.
    assert ready["body"].endswith("H1 өсөх бүтэцтэй, M5 дээр богино хугацааны бууралт үргэлжилж байна")
    # Bottom: when, the M15 close's price (the feed's price then beside it) and the window from that close; the
    # targets apart from their distance; no forced 100%.
    computed = NOW_S - 110
    start = T0 + 100 * STEP
    assert ready["targets"].startswith(
        f"Тооцсон {clock(computed, True)} · M15 хаалтын үнэ 4202.90 (тэр үеийн ханш 4203.00) · цонх {clock(start)}–{clock(start + 3600)}")
    assert "Цонх дууссан" not in ready["targets"]
    trs = ready["targetRows"]
    assert trs[0]["cells"] == ["Зорилтот үнэ", "Хүрэх магадлал", "Үнэ хүртэлх зай", "Түүхэн жишээний тоо"]
    assert trs[1] == {"cls": "", "tf": None, "side": "up",
                      "cells": ["Дээд4215.30M15 буурах бүсийн доод зах", "62%", "12.40 USDүнийн 0.29%", "4,812"]}
    assert trs[2] == {"cls": "", "tf": None, "side": "down",
                      "cells": ["Доод4193.80M15 өсөх бүсийн дээд зах", PRICE_NONE, "9.10 USDүнийн 0.22%", "150"]}
    assert ready["targetButtons"] == [
        ["4215.30", "row-open analysis-price", "false", "Дээд зорилт 4215.30: график дээр тасархай шугам зурах", "target:up"],
        ["4193.80", "row-open analysis-price", "false", "Доод зорилт 4193.80: график дээр тасархай шугам зурах", "target:down"],
    ]
    # The model's backtest record and this server's live record: two lines, never one number.
    assert ("Загварын түүхэн шалгалт (1 цаг, сар бүрийг өмнөх саруудаар сургаж шалгасан): давуу байдал +0.26 (алдаа энгийн"
            " давтамжийнхаас 26%-иар бага) · шалгасан жишээ 65,812") in ready["targets"]
    assert ready["targets"].endswith(
        "Шууд бүртгэл (энэ сервер, 1 цаг; түүхэн шалгалтаас тусдаа): 12 шийдэгдсэн · 7 хүрсэн"
        " · алдаа (Brier, бага нь сайн) 0.180 (12 магадлалтай) · хүлээгдэж буй 3 · хассан 1")
    assert "Brier skill" not in ready["targets"] and "walk-forward" not in ready["targets"]
    assert got["again"] > 0  # the same answer again: not drawn again (its view key)


def test_the_short_reason_comes_from_the_servers_codes_and_counts_in_node(tmp_path):
    rows = [
        row("M15", True, "up"), row("M15", True, "down"), row("M15", True, "sideways"), row("M15", True, "insufficient"),
        {**row("M15", True), "structure": {**structure("sideways"), "reason": "eh_el"}},
        {**row("M15", True), "structure": {**structure("up"), "reason": "something_new"}},  # unknown: the full sentence
        row("M5", False, reason="too_few_candles", candles=42), row("M5", False, reason="hole", candles=60),
        row("H4", False, reason="not_available"), row("H4", False, reason="unavailable"), row("H4", False, reason="error"),
        row("H4", False, reason="__proto__"),
    ]
    script = analysis_script() + (
        "const rows = " + json.dumps(rows) + ";\n"
        "process.stdout.write(JSON.stringify(rows.map(structureBrief)));\n"
    )
    assert run_node(tmp_path, "analysis_brief.js", script) == [
        "оргил ↑, ёроол ↑", "оргил ↓, ёроол ↓", "оргил ↑, ёроол ↓", "оргил 1/2, ёроол 2/2", "оргил =, ёроол =",
        "Өсөх бүтэц: оргил өндөрссөн (HH), ёроол өндөрссөн (HL).", "лаа 42/100", "тасалдал · лаа 60/100",
        "эх сурвалжид алга", "лаа ирээгүй", "тооцоолох алдаа", "тооцоогүй",
    ]


def test_probabilities_only_where_the_server_shows_one_and_never_as_certainty_in_node(tmp_path):
    cases = [
        {"shown": True, "prob": 0.62}, {"shown": True, "prob": 0.004}, {"shown": True, "prob": 0.996},
        {"shown": False, "prob": 0.62}, {"shown": True, "prob": None}, {"shown": True, "prob": 1.4},
        {"shown": True, "prob": -0.1}, {"shown": True, "prob": "0.6"}, {"shown": "true", "prob": 0.6}, {"prob": 0.5},
    ]
    script = analysis_script() + (
        "const cases = " + json.dumps(cases) + ";\n"
        "process.stdout.write(JSON.stringify(cases.map(function (t) { const p = targetProb(t); return p === null ? null : probText(p); })));\n"
    )
    assert run_node(tmp_path, "analysis_prob.js", script) == ["62%", "<1%", ">99%", None, None, None, None, None, None, None]


def test_the_answer_is_shape_checked_before_anything_is_drawn_in_node(tmp_path):
    good = answer()
    bad = [None, [], {}, {**good, "status": "fine"}, {**good, "window": "4h"}, {**good, "updated_at": "now"},
           {**good, "timeframes": None}, {**good, "timeframes": [{"tf": "M15"}]}, {**good, "targets": []},
           {k: v for k, v in good.items() if k != "targets"}]
    script = analysis_script() + (
        "const bodies = " + json.dumps([good, {**good, "targets": None}, *bad]) + ";\n"
        "process.stdout.write(JSON.stringify(bodies.map(function (b) { try { analysisAnswer(b, '1h'); return 'ok'; }\n"
        "  catch (e) { return 'thrown'; } })));\n"
    )
    assert run_node(tmp_path, "analysis_shape.js", script) == ["ok", "ok"] + ["thrown"] * len(bad)


def test_no_data_error_stale_and_insufficient_states_say_so_with_a_retry_in_node(tmp_path):
    failure = {"kind": "http", "status": 503, "code": "analysis_unavailable"}
    script = analysis_script() + (
        "const out = {};\n"
        f"const failure = {json.dumps(failure)};\n"
        "function state_(data, error, okServer) { analysisJob.data = data; analysisJob.error = error;\n"
        "  analysisJob.okServer = okServer === undefined ? null : okServer; analysisJob.viewKey = ''; renderAnalysis(); return view(); }\n"
        "out.failed = state_(null, failure);\n"
        "$('analysis-body').all(function (n) { return n.tagName === 'BUTTON'; })[0].listeners.click.forEach(function (f) { f(); });\n"
        "out.retry = retried.slice();\n"
        f"const good = {json.dumps(answer())};\n"
        "out.stale = state_(good, failure, NOW_S - 600);\n"
        f"out.serverStale = state_({json.dumps(answer(status='stale', feed='down'))}, null, NOW_S);\n"
        f"out.serverStaleOk = state_({json.dumps(answer(status='stale'))}, null, NOW_S);\n"
        f"out.error = state_({json.dumps(answer(status='error', targets=None, timeframes=[row('M15', False, reason='unavailable', reason_mn='Эх сурвалж одоогоор лаа өгөхгүй байна', candles=0)]))}, null, NOW_S);\n"
        f"out.insufficient = state_({json.dumps(answer(status='insufficient', targets=None, timeframes=[row('M15', False, reason='hole', candles=60)]))}, null, NOW_S);\n"
        f"out.tooFew = state_({json.dumps(answer(status='insufficient', targets=None, timeframes=[row('M15', False, reason='too_few_candles', candles=42)]))}, null, NOW_S);\n"
        f"out.noTargets = state_({json.dumps(answer(targets=None))}, null, NOW_S);\n"
        f"out.noModel = state_({json.dumps(answer(model={'available': False, 'reason': 'no_model'}))}, null, NOW_S);\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "analysis_states.js", script)
    # Never answered and a failure: the error line with «Дахин оролдох», never empty or 0.
    failed = got["failed"]
    assert failed["body"].startswith("Зах зээлийн шинжилгээг авч чадсангүй. Сервер шинжилгээг хараахан гаргаж амжаагүй байна (503).")
    assert [b[0] for b in failed["buttons"]] == ["Дахин оролдох"] and "Хоосон" not in failed["body"]
    assert failed["targets"] == "1 цаг цонхны зорилтыг авч чадсангүй." and failed["stale"] is False
    assert got["retry"] == ["analysis"]  # «Дахин оролдох» asks for the panel again (retryPanel)
    # An earlier answer and a failure: it stays, dimmed, under «Хуучирсан · сүүлд амжилттай HH:MM».
    stale = got["stale"]
    assert stale["body"].startswith(f"Хуучирсан · сүүлд амжилттай {clock(NOW_S - 600)}. Зах зээлийн шинжилгээг шинэчилж чадсангүй")
    assert stale["stale"] is True and "62%" in stale["targets"] and "Дахин оролдох" in stale["body"]
    # The server's own "stale": its time, why (the feed), the older analysis dimmed, a retry.
    server = got["serverStale"]
    assert server["body"].startswith(f"Хуучирсан · сүүлд амжилттай {clock(NOW_S - 30)}. Ханш тасарсан. Доорх нь сүүлийн шинжилгээ")
    assert server["stale"] is True and [b[0] for b in server["buttons"]][0] == "Дахин оролдох"
    assert "Сервер шинжилгээг шинэчилж амжаагүй." in got["serverStaleOk"]["body"]
    # "error": no M15 candles to work on; "insufficient": no targets; each with a retry and a line where targets go.
    error = got["error"]
    assert error["body"].startswith(
        "Шинжилгээ бэлэн биш (M15): Эх сурвалж одоогоор лаа өгөхгүй байна. Зорилт, магадлал тооцоогүй.Дахин оролдох")
    assert error["targets"].startswith("Шинжилгээ бэлэн биш тул зорилт алга.")
    insufficient = got["insufficient"]
    assert insufficient["body"].startswith("M15 дээр тасалдлаас хойш хаагдсан лаа 100-аас цөөн (60/100) тул зорилт, магадлал тооцоогүй.Дахин оролдох")
    assert got["tooFew"]["body"].startswith("M15 дээр хаагдсан лаа 100-аас цөөн (42/100) тул зорилт, магадлал тооцоогүй.Дахин оролдох")
    assert insufficient["targets"].startswith("M15 лаа хүрэлцэхгүй тул зорилт тооцоогүй.")
    assert got["noTargets"]["targets"].startswith("Зорилт хараахан тооцоогүй: ханш хэвийн үед M15 лаа хаагдахад тооцно.")
    # No model: no percentage anywhere, and the reason in words.
    no_model = got["noModel"]
    assert "Магадлалын загвар хараахан сургаагүй: хувь харуулахгүй." in no_model["targets"]


def test_a_row_click_switches_the_interval_and_highlights_its_nearest_zones_in_node(tmp_path):
    script = analysis_script() + (
        "analysisChart.zonesOn = true;\n"
        "const out = {};\n"
        f"analysisJob.data = analysisAnswer({json.dumps(answer())}, '1h');\n"
        "renderAnalysis();\n"
        "function rowEvent(tf) { const tr = $('analysis-body').all(function (n) { return n.tagName === 'TR' && n.getAttribute('data-tf') === tf; })[0];\n"
        "  return { target: { closest: function (sel) { return sel === 'tr[data-tf]' ? tr : null; } } }; }\n"
        "function snap() { const v = view(); return { picked: picked.slice(), tf: chart.tf, hot: analysisChart.highlight, msg: v.msg,\n"
        "  said: said[said.length - 1], levels: analysisChart.levels, rows: v.rows.filter(function (r) { return r.tf; }).map(function (r) { return [r.tf, r.cls]; }),\n"
        "  pressed: v.buttons.filter(function (b) { return b[2] === 'true'; }).map(function (b) { return b[0]; }) }; }\n"
        "onAnalysisRowPick(rowEvent('H1')); out.h1 = snap();\n"
        "chart.loadedTf = 'H1'; onAnalysisRowPick(rowEvent('H1')); out.off = snap();\n"
        "onAnalysisRowPick(rowEvent('M30')); out.cannot = snap();\n"
        "onAnalysisRowPick(rowEvent('D1')); out.unsupported = snap();\n"
        "onAnalysisRowPick({ target: { closest: function () { return null; } } }); out.elsewhere = picked.length;\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "analysis_row.js", script)
    h1 = got["h1"]
    assert h1["picked"] == ["H1"] and h1["tf"] == "H1"
    assert h1["hot"]["tf"] == "H1" and h1["hot"]["sides"] == ["bullish", "bearish"] and len(h1["hot"]["keys"]) == 2
    assert h1["msg"] == "График H1 руу шилжлээ: ойрын дэмжлэг, эсэргүүцлийг тодруулав." and h1["said"] == h1["msg"]
    assert h1["pressed"] == ["H1"] and ["H1", "is-current is-picked"] in h1["rows"]
    # The highlighted zones stay inside the chart's price range while that interval shows.
    assert h1["levels"] == {"min": 4170.0, "max": 4246.0}
    # The same row again, on its interval: the highlight goes; the chart stays.
    off = got["off"]
    assert off["hot"] is None and off["picked"] == ["H1"] and off["msg"] == "Тодруулгыг арилгалаа." and off["pressed"] == []
    assert off["levels"] is None
    # An interval the chart cannot show: said in words, nothing switched.
    cannot = got["cannot"]
    assert cannot["picked"] == ["H1"] and cannot["msg"] == "График M30 интервалыг энэ эх үүсвэрээр харуулах боломжгүй."
    # An unsupported timeframe still switches the chart, and says there is no structure for it.
    unsupported = got["unsupported"]
    assert unsupported["picked"] == ["H1", "D1"] and unsupported["msg"] == "График D1 руу шилжлээ: энэ интервалын бүтцийг тооцоогүй."
    assert unsupported["hot"]["keys"] == [] and got["elsewhere"] == 2


def test_the_window_switch_asks_at_once_and_a_late_answer_never_wins_in_node(tmp_path):
    bodies = {w: answer(w) for w in ("30m", "1h", "4h")}
    script = analysis_script() + (
        f"const bodies = {json.dumps(bodies)};\n"
        "const waiting = [];\n"
        "answerOf = function (url) { return new Promise(function (resolve, reject) { waiting.push({ url: url, resolve: resolve, reject: reject }); }); };\n"
        "function settle(i) { const w = waiting[i]; w.resolve(JSON.parse(JSON.stringify(bodies[w.url.split('=')[1]]))); }\n"
        "function flush() { return new Promise(function (r) { setTimeout(r, 0); }); }\n"
        "function shown() { const v = view(); return { window: analysisJob.data ? analysisJob.data.window : null, asked: asked.slice(),\n"
        "  targets: v.targets.slice(0, 40), probs: v.targetRows.filter(function (r) { return r.side; }).map(function (r) { return r.cells[1]; }),\n"
        "  kept: Object.keys(analysisJob.byWindow).sort(), stored: stored['tradepilot.analysis.window'] || null }; }\n"
        "const groupButtons = ['30m', '1h', '4h'].map(function (w) { const b = new FakeNode('button'); b.setAttribute('data-window', w); return b; });\n"
        "nodes['analysis-window'] = { querySelectorAll: function () { return groupButtons; } };\n"
        "function pressed() { return groupButtons.map(function (b) { return b.getAttribute('aria-pressed'); }); }\n"
        "(async function () {\n"
        "  const out = {};\n"
        "  screen = 'history'; tickAnalysis(); out.hidden = asked.length;\n"
        "  screen = 'live'; renderAnalysisWindow(); out.pressedStart = pressed();\n"
        "  tickAnalysis(); out.first = asked.slice();\n"
        "  tickAnalysis(); out.notTwice = asked.length;\n"
        "  chooseAnalysisWindow('4h'); out.pressed4h = pressed(); out.whileBusy = shown();\n"
        "  settle(1); await flush(); out.after4h = shown();\n"
        "  settle(0); await flush(); out.lateOld = shown();\n"
        "  chooseAnalysisWindow('1h'); out.to1h = shown();\n"
        "  settle(2); await flush(); out.after1h = shown();\n"
        "  chooseAnalysisWindow('4h'); out.back4h = shown();\n"
        "  chooseAnalysisWindow('4h'); out.same = asked.length;\n"
        "  chooseAnalysisWindow('15m'); out.unknown = [asked.length, analysisJob.window];\n"
        "  waiting[3].reject(Object.assign(new Error('HTTP 503'), { status: 503, code: 'analysis_unavailable', retryAfter: 10 })); await flush();\n"
        "  out.failed = [analysisJob.error, analysisJob.data.window, view().body, analysisJob.retryAt - Date.now() > 8000];\n"
        "  process.stdout.write(JSON.stringify(out));\n"
        "})();\n"
    )
    got = run_node(tmp_path, "analysis_window.js", script)
    assert got["hidden"] == 0  # asked for only while «Шууд самбар» shows
    assert got["pressedStart"] == ["false", "true", "false"]
    assert got["first"] == ["/api/analysis?window=1h"] and got["notTwice"] == 1
    # Another window: asked for at once, while the older request is still on its way; remembered in this browser.
    assert got["pressed4h"] == ["false", "false", "true"]
    assert got["whileBusy"]["asked"] == ["/api/analysis?window=1h", "/api/analysis?window=4h"]
    assert got["whileBusy"]["stored"] == "4h" and got["whileBusy"]["targets"] == "Ачаалж байна"
    assert got["after4h"]["window"] == "4h" and got["after4h"]["probs"] == ["88%", PRICE_NONE]
    # The 1 h answer comes late: dropped (runPanelJob's sequence), the 4 h targets stay.
    assert got["lateOld"]["window"] == "4h" and got["lateOld"]["probs"] == ["88%", PRICE_NONE] and got["lateOld"]["kept"] == ["4h"]
    # Back to 1 h with nothing kept for it: «Ачаалж байна» for the targets until its answer.
    assert got["to1h"]["targets"] == "Ачаалж байнаЗагварын түүхэн шалгалт (1 ц"  # the record lines stay (every answer has them)
    assert got["to1h"]["probs"] == [] and got["to1h"]["asked"][-1] == "/api/analysis?window=1h"
    assert got["after1h"]["window"] == "1h" and got["after1h"]["probs"] == ["62%", PRICE_NONE]
    # 4 h again: its last answer holds the same target set, so it shows at once while the new one comes.
    assert got["back4h"]["window"] == "4h" and got["back4h"]["probs"] == ["88%", PRICE_NONE]
    assert got["back4h"]["asked"][-1] == "/api/analysis?window=4h" and len(got["back4h"]["asked"]) == 4
    assert got["same"] == 4 and got["unknown"] == [4, "4h"]
    # A failure of the newest request: kept as the error (asked again after the Retry-After), the answer stays.
    error, window, body, later = got["failed"]
    assert error == {"kind": "http", "status": 503, "code": "analysis_unavailable"} and window == "4h"
    assert body.startswith(f"Хуучирсан · сүүлд амжилттай {clock(NOW_S)}. Зах зээлийн шинжилгээг шинэчилж чадсангүй") and later is True


def test_an_answer_without_the_newest_m15_close_is_asked_again_a_few_times_in_node(tmp_path):
    script = analysis_script() + (
        f"const body = {json.dumps(answer())};\n"
        "analysisJob.data = body;\n"
        "const out = [];\n"
        "panels.candle = T0 + 100 * 900;  // the ticks showed candle 100 closed; the answer's M15 as_of is its open\n"
        "for (let i = 0; i < 8; i += 1) { planAnalysisCatchup(); out.push([analysisJob.catchTries, analysisJob.catchAt > 0]); }\n"
        "panels.candle = T0 + 99 * 900; planAnalysisCatchup(); out.push([analysisJob.catchTries, analysisJob.catchAt]);\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "analysis_catchup.js", script)
    assert got[:6] == [[n, True] for n in range(1, 7)] and got[6:8] == [[6, False], [6, False]]
    assert got[8] == [0, 0]  # the answer holds the close: nothing more to ask


def chart_script() -> str:
    """The panel with a stand-in chart: a candle series that takes the primitive and price lines, a time scale."""
    return analysis_script() + (
        "const lines = [];\n"
        "const window = { LightweightCharts: { LineStyle: { Solid: 0, Dashed: 2 } } };\n"
        "let redraws = 0;\n"
        "const fakeSeries = { priceToCoordinate: function (p) { return (4300 - p) * 2; } };\n"
        "chart.series = { attachPrimitive: function (p) { p.attached({ series: fakeSeries, requestUpdate: function () { redraws += 1; } }); },\n"
        "  createPriceLine: function (o) { const line = Object.assign({ removed: false }, o); lines.push(line); return line; },\n"
        "  removePriceLine: function (line) { line.removed = true; } };\n"
        "chart.api = { timeScale: function () { return { logicalToCoordinate: function (l) { return l * 10; } }; } };\n"
        "for (let i = 0; i <= 100; i += 1) { chart.bars.push({ time: T0 + i * 900, closed: i < 100 }); chart.index.set(T0 + i * 900, i); }\n"
        "function canvas(throwing) {\n"
        "  const log = [];\n"
        "  const ctx = { fillStyle: '', strokeStyle: '', lineWidth: 1, globalAlpha: 1, font: '', textAlign: '', textBaseline: '', dash: [],\n"
        "    save: function () {}, restore: function () {}, beginPath: function () {}, moveTo: function () {}, lineTo: function () {},\n"
        "    setLineDash: function (d) { this.dash = d; },\n"
        "    stroke: function () { log.push(['stroke', this.strokeStyle, this.dash.slice(), this.lineWidth]); },\n"
        "    fillRect: function (x, y, w, h) { if (throwing) { throw new Error('canvas lost'); } log.push(['fill', this.fillStyle, x, y, w, h, this.globalAlpha]); },\n"
        "    strokeRect: function (x, y, w, h) { log.push(['outline', x, y, w, h, this.dash.slice()]); },\n"
        "    measureText: function (t) { return { width: t.length * 6 }; },\n"
        "    fillText: function (t, x, y) { log.push(['text', t, this.fillStyle, x, y]); } };\n"
        "  return { log: log, target: { useBitmapCoordinateSpace: function (fn) { fn({ context: ctx, bitmapSize: { width: 800, height: 400 },\n"
        "    horizontalPixelRatio: 1, verticalPixelRatio: 1 }); } } };\n"
        "}\n"
        "function draw(throwing) { const c = canvas(throwing); analysisChart.primitive.paneViews()[0].renderer().draw(c.target); return c.log; }\n"
    )


def test_the_chart_draws_the_intervals_zones_from_when_they_were_known_with_their_state_in_node(tmp_path):
    script = chart_script() + (
        "analysisChart.zonesOn = true;\n"
        "const out = {};\n"
        "initAnalysisZones();\n"
        "out.zorder = analysisChart.primitive.paneViews()[0].zOrder();\n"
        "out.empty = draw(); out.redrawsBefore = redraws;\n"
        f"analysisJob.data = analysisAnswer({json.dumps(answer())}, '1h');\n"
        "syncAnalysisZones(); out.redraws = redraws; out.order = analysisChart.zones.map(function (z) { return [z.side, z.state, z.hot]; });\n"
        "out.plain = draw();\n"
        "syncAnalysisZones(); out.noChange = redraws;\n"
        "pickAnalysisRow('M15'); out.hotMsg = analysisJob.message; out.hot = draw();\n"
        "analysisJob.error = { kind: 'timeout' }; syncAnalysisZones(); out.dim = draw().filter(function (e) { return e[0] === 'fill'; }).map(function (e) { return e[6]; });\n"
        "analysisJob.error = null;\n"
        "out.broken = draw(true);  // a canvas that fails: no exception reaches the chart\n"
        "chart.tf = 'H1'; chart.loadedTf = null; syncAnalysisZones(); out.switching = [analysisChart.zones.length, draw()];\n"
        "chart.loadedTf = 'H1'; syncAnalysisZones(); out.h1 = analysisChart.zones.map(function (z) { return [z.side, z.low, z.high, z.hot]; });\n"
        "chart.tf = 'M10'; chart.loadedTf = 'M10'; syncAnalysisZones(); out.m10 = analysisChart.zones.length;\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "analysis_zones.js", script)
    assert got["zorder"] == "bottom" and got["empty"] == [] and got["redrawsBefore"] == 0
    # The interval's three zones: broken first (faint, in the past), then the holding ones.
    assert got["redraws"] == 1 and got["noChange"] == 1
    assert got["order"] == [["bearish", "broken", False], ["bearish", "untouched", False], ["bullish", "tested", False]]
    fills = [e for e in got["plain"] if e[0] == "fill"]
    # Filled from known_at (3 candles after the pivot: logical 23 / 43 / 53 -> x 230 / 430 / 530), never earlier;
    # the broken one ends at the close that broke it (candle 70 -> x 700), the holding ones at the right edge.
    assert fills == [
        ["fill", "rgba(244, 119, 135, 0.06)", 230, round((4300 - 4233.0) * 2), 470, round((4300 - 4230.0) * 2) - round((4300 - 4233.0) * 2), 1],
        ["fill", "rgba(244, 119, 135, 0.14)", 430, round((4300 - 4218.9) * 2), 370, round((4300 - 4215.3) * 2) - round((4300 - 4218.9) * 2), 1],
        ["fill", "rgba(50, 200, 172, 0.14)", 530, round((4300 - 4193.8) * 2), 270, round((4300 - 4190.2) * 2) - round((4300 - 4193.8) * 2), 1],
    ]
    # Before it was knowable a zone is only a thin dotted outline back to its pivot candle (no fill).
    outlines = [e for e in got["plain"] if e[0] == "outline"]
    assert [(e[1], e[3]) for e in outlines] == [(200.5, 30), (400.5, 30), (500.5, 30)] and all(e[5] == [2, 3] for e in outlines)
    # Untouched: solid edges; tested or broken: dashed.
    strokes = [e for e in got["plain"] if e[0] == "stroke"]
    assert [s[2] for s in strokes] == [[4, 3], [], [4, 3]]
    # The state in Mongolian words on each holding zone, in its colour; a broken zone (faint, dashed) has no words, so
    # up to 12 of them never write over the holding zones' words (review round 2: 8 overlapping pairs in view).
    texts = [(e[1], e[2]) for e in got["plain"] if e[0] == "text"]
    assert texts == [("Буурах бүс · Хүрээгүй", "#f47787"), ("Өсөх бүс · Шалгасан", "#32c8ac")]
    # The row picked: its nearest support and resistance drawn stronger, on top.
    assert got["hotMsg"] == "График M15 дээр: ойрын дэмжлэг, эсэргүүцлийг тодруулав."
    hot_fills = [e[1] for e in got["hot"] if e[0] == "fill"]
    assert hot_fills == ["rgba(244, 119, 135, 0.06)", "rgba(244, 119, 135, 0.28)", "rgba(50, 200, 172, 0.28)"]
    assert [e[3] for e in got["hot"] if e[0] == "stroke"] == [1, 2, 2]
    # An older answer (a failed refresh): the zones are drawn dimmer.
    assert got["dim"] == [0.5, 0.5, 0.5]
    assert got["broken"] == []
    # Another interval loading: no zones of the old one; then that interval's own zones only.
    assert got["switching"] == [0, []]
    assert got["h1"] == [["bullish", 4170.0, 4178.0, False], ["bearish", 4240.0, 4246.0, False]]
    assert got["m10"] == 0  # an interval the server does not analyse gets none


def test_a_target_click_draws_a_dashed_price_line_and_a_second_click_removes_it_in_node(tmp_path):
    script = chart_script() + (
        "const out = {};\n"
        "initAnalysisZones();\n"
        f"analysisJob.data = analysisAnswer({json.dumps(answer())}, '1h');\n"
        "renderAnalysis();\n"
        "function targetEvent(side) { const tr = $('analysis-targets').all(function (n) { return n.tagName === 'TR' && n.getAttribute('data-side') === side; })[0];\n"
        "  return { target: { closest: function (sel) { return sel === 'tr[data-side]' ? tr : null; } } }; }\n"
        "function live() { return lines.filter(function (l) { return !l.removed; }).map(function (l) {\n"
        "  return [l.price, l.color, l.lineStyle, l.lineWidth, l.title, l.axisLabelVisible]; }); }\n"
        "onAnalysisTargetPick(targetEvent('up'));\n"
        "out.up = { lines: live(), msg: analysisJob.message, levels: analysisChart.levels, rows: view().targetRows.map(function (r) { return r.cls; }),\n"
        "  pressed: view().targetButtons.map(function (b) { return b[2]; }) };\n"
        "onAnalysisTargetPick(targetEvent('down')); out.both = live();\n"
        "onAnalysisTargetPick(targetEvent('up')); out.downOnly = { lines: live(), msg: analysisJob.message, levels: analysisChart.levels };\n"
        "pickAnalysisTarget('sideways'); out.unknown = live().length;\n"
        f"const moved = {json.dumps(answer())}; moved.targets.down.price = 4195.5; moved.targets.computed_at += 900;\n"
        "analysisJob.data = analysisAnswer(moved, '1h'); syncAnalysisLines(); out.nextSet = live();\n"
        "moved.targets.down = null; syncAnalysisLines(); out.gone = live();\n"
        "renderAnalysis(); out.goneRow = view().targetRows[2];\n"
        "pickAnalysisTarget('up'); out.upAgain = live();\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "analysis_lines.js", script)
    up = got["up"]
    assert up["lines"] == [[4215.3, "#32c8ac", 2, 1, "Зорилт ↑", True]]  # dashed (LineStyle.Dashed), named
    assert up["msg"] == "Дээд зорилт 4215.30 график дээр тасархай шугамаар зурагдлаа."
    assert up["levels"] == {"min": 4215.3, "max": 4215.3}  # the line stays inside the chart's price range
    assert up["rows"] == ["", "is-picked", ""] and up["pressed"] == ["true", "false"]
    assert got["both"] == [[4215.3, "#32c8ac", 2, 1, "Зорилт ↑", True], [4193.8, "#f47787", 2, 1, "Зорилт ↓", True]]
    assert got["downOnly"]["lines"] == [[4193.8, "#f47787", 2, 1, "Зорилт ↓", True]]
    assert got["downOnly"]["msg"] == "Дээд зорилтын шугамыг арилгалаа." and got["downOnly"]["levels"] == {"min": 4193.8, "max": 4193.8}
    assert got["unknown"] == 1
    # The next M15 close brings the next set: the line follows the same side; a side without a level has no line.
    assert got["nextSet"] == [[4195.5, "#f47787", 2, 1, "Зорилт ↓", True]]
    assert got["gone"] == []
    assert got["goneRow"] == {"cls": "", "tf": None, "side": None, "cells": ["Үнээс доор батлагдсан түвшин алга"]}  # nothing to click
    assert got["upAgain"] == [[4215.3, "#32c8ac", 2, 1, "Зорилт ↑", True]]


def test_a_target_line_shows_only_while_its_row_does_through_a_window_switch_in_node(tmp_path):
    # Review 2026-12-07: after a window switch the targets table says «Ачаалж байна» (or the failure) and has no row
    # to click, so the picked line must not stay on the chart meanwhile; it comes back with the window's answer.
    script = chart_script() + (
        "const out = {};\n"
        "answerOf = function () { return new Promise(function () {}); };  // the new window's answer is on its way\n"
        "initAnalysisZones();\n"
        f"analysisJob.data = analysisAnswer({json.dumps(answer())}, '1h');\n"
        "renderAnalysis();\n"
        "function live() { return lines.filter(function (l) { return !l.removed; }).map(function (l) { return [l.price, l.title]; }); }\n"
        "pickAnalysisTarget('up'); out.picked = live();\n"
        "chooseAnalysisWindow('4h'); out.loading = { lines: live(), targets: view().targets.slice(0, 12), rows: view().targetRows.length,\n"
        "  levels: analysisChart.levels };\n"
        "analysisJob.error = { kind: 'http', status: 503, code: 'analysis_unavailable' }; renderAnalysis(); syncAnalysisLines();\n"
        "out.failed = { lines: live(), targets: view().targets.slice(0, 36) };\n"
        f"analysisJob.error = null; analysisJob.data = analysisAnswer({json.dumps(answer('4h'))}, '4h');\n"
        "syncAnalysisLines(); renderAnalysis();\n"
        "out.answered = { lines: live(), rows: view().targetRows.map(function (r) { return r.cls; }) };\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "analysis_lines_switch.js", script)
    assert got["picked"] == [[4215.3, "Зорилт ↑"]]
    assert got["loading"] == {"lines": [], "targets": "Ачаалж байна", "rows": 0, "levels": None}
    assert got["failed"]["lines"] == [] and got["failed"]["targets"].startswith("4 цаг цонхны зорилтыг авч чадсангүй.")
    assert got["answered"] == {"lines": [[4215.3, "Зорилт ↑"]], "rows": ["", "is-picked", ""]}  # still picked, drawn again


def test_another_interval_from_the_menu_takes_a_rows_highlight_and_its_message_away_in_node(tmp_path):
    # Review 2026-12-07: a row picked (H1), then the chart's own interval menu (M15): the H1 row must not stay
    # pressed with «График H1 руу шилжлээ…» while nothing is highlighted on the chart.
    script = analysis_script() + (
        "const out = {};\n"
        f"analysisJob.data = analysisAnswer({json.dumps(answer())}, '1h');\n"
        "renderAnalysis();\n"
        "function snap() { const v = view(); return { hot: analysisChart.highlight && analysisChart.highlight.tf, msg: v.msg,\n"
        "  picked: v.rows.filter(function (r) { return r.tf && r.cls.indexOf('is-picked') !== -1; }).map(function (r) { return r.tf; }),\n"
        "  pressed: v.buttons.filter(function (b) { return b[2] === 'true'; }).map(function (b) { return b[0]; }), levels: analysisChart.levels }; }\n"
        "pickAnalysisRow('H1'); out.row = snap();\n"
        "analysisIntervalChanged('H1'); renderAnalysis(); out.ownInterval = snap();  // the row's own switch keeps it\n"
        "chart.tf = 'M15'; chart.loadedTf = 'M15'; analysisIntervalChanged('M15'); renderAnalysis(); out.menu = snap();\n"
        "pickAnalysisRow('H1'); pickAnalysisTarget('up'); out.targetMsg = analysisJob.message;\n"
        "chart.tf = 'M5'; analysisIntervalChanged('M5'); renderAnalysis(); out.keepsTarget = snap();\n"
        "analysisChart.highlight = analysisHighlight('H1'); chart.tf = 'M15'; renderAnalysis(); out.stray = snap().picked;\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "analysis_interval.js", script)
    assert got["row"]["hot"] == "H1" and got["row"]["picked"] == ["H1"] and got["row"]["pressed"] == ["H1"]
    assert got["ownInterval"] == got["row"]
    assert got["menu"] == {"hot": None, "msg": "", "picked": [], "pressed": [], "levels": None}
    # A target line's message stays true on another interval (price lines stay); only a row's message goes.
    assert got["targetMsg"].startswith("Дээд зорилт 4215.30")
    assert got["keepsTarget"]["hot"] is None and got["keepsTarget"]["msg"] == got["targetMsg"]
    assert got["stray"] == []  # a highlight of another interval is never shown as pressed


def test_the_timeframe_regions_focus_and_sideways_scroll_survive_a_redraw_in_node(tmp_path):
    # Review 2026-12-07: every answer redraws the card; a keyboard reader scrolling the timeframe table (a focusable
    # region) must keep the focus there, and its sideways scroll, instead of falling back to the top of the page.
    moved = answer()
    moved["updated_at"] += 60
    moved["price"] += 1.0  # a new price: the nearest zone's distance changes, so the body is drawn again
    script = analysis_script() + (
        "const out = {};\n"
        "const focused = [];\n"
        "function focusNode(node) { focused.push(node ? node.getAttribute('data-focus') : null); }\n"
        "function regionOf() { return $('analysis-body').all(function (n) { return n.getAttribute('data-focus') === 'region:tf'; })[0]; }\n"
        "$('analysis').querySelector = function (sel) { const key = sel.split('\"')[1];\n"
        "  return $('analysis-body').all(function (n) { return n.getAttribute('data-focus') === key; })[0] || null; };\n"
        f"analysisJob.data = analysisAnswer({json.dumps(answer())}, '1h');\n"
        "renderAnalysis();\n"
        "const region = regionOf();\n"
        "out.attrs = ['role', 'tabindex', 'aria-label', 'data-focus'].map(function (k) { return region.getAttribute(k); });\n"
        "region.scrollLeft = 37; document.activeElement = region;\n"
        f"analysisJob.data = analysisAnswer({json.dumps(moved)}, '1h'); renderAnalysis();\n"
        "out.redrawn = regionOf() !== region; out.focused = focused; out.scroll = regionOf().scrollLeft;\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "analysis_focus.js", script)
    assert got["attrs"] == ["region", "0", "Интервал бүрийн бүтэц", "region:tf"]
    assert got["redrawn"] is True and got["focused"] == ["region:tf"] and got["scroll"] == 37


def test_the_live_record_line_is_the_current_models_own_in_node(tmp_path):
    record = {"settled": 12, "hits": 7, "brier": 0.18, "scored": 12, "pending": 3, "excluded": 1, "since": T0,
              "model_trained_at": NOW_S - 86400, "other_models": 5}
    body = answer(live_record={"30m": record, "1h": record, "4h": record})
    script = analysis_script() + (
        f"analysisJob.data = analysisAnswer({json.dumps(body)}, '1h'); renderAnalysis();\n"
        "process.stdout.write(JSON.stringify(view().targets));\n"
    )
    text = run_node(tmp_path, "analysis_record.js", script)
    assert text.endswith(
        "Шууд бүртгэл (энэ сервер, одоогийн загвар, 1 цаг; түүхэн шалгалтаас тусдаа): 12 шийдэгдсэн · 7 хүрсэн"
        " · алдаа (Brier, бага нь сайн) 0.180 (12 магадлалтай) · хүлээгдэж буй 3 · хассан 1 · өмнөх загварын 5 зорилтыг энд тооцоогүй")


# --- review 2026-12-07, round 2 -----------------------------------------------------------------------------


def test_a_server_stale_answer_says_when_its_data_were_last_fresh_never_the_check_time_in_node(tmp_path):
    # The feed is down: the server checks every 5 s (updated_at = now), but the analysis stays at its last fresh check.
    old = NOW_S - 2700
    m15 = row("M15", True, "up", SUPPORT, RESISTANCE, [RESISTANCE, SUPPORT], as_of=T0 + 97 * STEP)
    down = answer(status="stale", feed="down", price=None, updated_at=NOW_S, last_fresh_at=old,
                  timeframes=[m15, row("H1", True, "up")])
    never = {**down, "last_fresh_at": None}  # no fresh check since the start: the newest M15 close it holds
    script = analysis_script() + (
        "const out = {};\n"
        f"analysisJob.data = analysisAnswer({json.dumps(down)}, '1h'); renderAnalysis(); out.down = view();\n"
        f"analysisJob.data = analysisAnswer({json.dumps(never)}, '1h'); renderAnalysis(); out.never = view();\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "analysis_fresh.js", script)
    assert got["down"]["body"].startswith(f"Хуучирсан · сүүлд амжилттай {clock(old)}. Ханш тасарсан.")
    assert got["down"]["meta"] == f"Сүүлд амжилттай {clock(old)} · Binance XAUUSDT"
    assert "Шинэчилсэн" not in got["down"]["meta"] and clock(NOW_S) not in got["down"]["body"][:60]
    assert got["down"]["stale"] is True
    assert got["never"]["body"].startswith(f"Хуучирсан · сүүлд амжилттай {clock(T0 + 97 * STEP)}.")
    assert got["never"]["meta"].startswith(f"Сүүлд амжилттай {clock(T0 + 97 * STEP)}")


def test_no_targets_table_or_line_under_insufficient_or_error_even_with_a_set_sent_along_in_node(tmp_path):
    hole = row("M15", False, reason="hole", candles=19)
    script = chart_script() + (
        "const out = {};\n"
        "initAnalysisZones();\n"
        f"analysisJob.data = analysisAnswer({json.dumps(answer())}, '1h'); renderAnalysis();\n"
        "pickAnalysisTarget('up');\n"
        "function live() { return lines.filter(function (l) { return !l.removed; }).map(function (l) { return l.price; }); }\n"
        "out.before = live();\n"
        f"analysisJob.data = analysisAnswer({json.dumps(answer(status='insufficient', timeframes=[hole]))}, '1h');\n"
        "syncAnalysisLines(); renderAnalysis(); out.insufficient = { v: view(), lines: live() };\n"
        f"analysisJob.data = analysisAnswer({json.dumps(answer(status='error', timeframes=[row('M15', False, reason='error', reason_mn='Энэ хугацааг тооцоолоход алдаа гарлаа')]))}, '1h');\n"
        "syncAnalysisLines(); renderAnalysis(); out.error = { v: view(), lines: live() };\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "analysis_no_set.js", script)
    assert got["before"] == [4215.3]
    insufficient = got["insufficient"]
    assert insufficient["v"]["targets"].startswith("M15 лаа хүрэлцэхгүй тул зорилт тооцоогүй.")
    assert insufficient["v"]["targetRows"] == [] and "13%" not in insufficient["v"]["targets"] and "62%" not in insufficient["v"]["targets"]
    assert insufficient["lines"] == [] and insufficient["v"]["msg"] == ""  # the line and its message went with the set
    error = got["error"]
    assert error["v"]["body"].startswith("Шинжилгээ бэлэн биш (M15): Энэ хугацааг тооцоолоход алдаа гарлаа. Зорилт, магадлал тооцоогүй.")
    assert error["v"]["targets"].startswith("Шинжилгээ бэлэн биш тул зорилт алга.") and error["v"]["targetRows"] == []
    assert error["lines"] == []


def test_a_set_whose_window_has_ended_shows_no_percentage_in_node(tmp_path):
    expired = answer()
    expired["targets"]["expired"] = True
    for side in ("up", "down"):
        expired["targets"][side].update(prob=None, shown=False, reason="window_ended", why="window_ended",
                                        reason_mn="Цонх дууссан: энэ магадлал хуучирсан")
    late = answer()  # the server has not said so yet, but the page's clock is past the window's end
    late["targets"]["window_end"] = NOW_S - 1
    script = analysis_script() + (
        "const out = {};\n"
        "function wrapClass() { return $('analysis-targets').all(function (n) { return n.tagName === 'DIV'; }).map(function (n) { return n.className; }); }\n"
        f"analysisJob.data = analysisAnswer({json.dumps(expired)}, '1h'); renderAnalysis(); out.expired = view(); out.expiredWrap = wrapClass();\n"
        f"analysisJob.data = analysisAnswer({json.dumps(late)}, '1h'); renderAnalysis(); out.late = view();\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "analysis_ended.js", script)
    for name in ("expired", "late"):
        view = got[name]
        assert "Цонх дууссан: энэ багцын цонх өнгөрсөн тул магадлал харуулахгүй." in view["targets"], name
        probs = [r["cells"][1] for r in view["targetRows"] if r["side"]]
        assert probs == ["Цонх дууссан", "Цонх дууссан"] and "62%" not in view["targets"], name
        assert [r["cells"][0] for r in view["targetRows"] if r["side"]][0].startswith("Дээд4215.30")  # the levels stay
    assert "table-wrap is-ended" in got["expiredWrap"]


def test_without_a_current_price_the_nearest_zone_says_so_never_that_there_is_none_in_node(tmp_path):
    rows = [row("M15", True, "up", None, None, [BROKEN, RESISTANCE, SUPPORT]), row("H1", True, "up"),
            row("D1", False, reason="not_available", candles=0)]
    body = answer(status="stale", feed="down", price=None, timeframes=rows)
    priced = answer(timeframes=[row("M15", True, "up", None, None, [BROKEN]), row("H1", True, "up")])
    script = analysis_script() + (
        "const out = {};\n"
        f"analysisJob.data = analysisAnswer({json.dumps(body)}, '1h'); renderAnalysis(); out.none = view();\n"
        "pickAnalysisRow('M15'); out.msg = analysisJob.message;\n"
        f"analysisJob.data = analysisAnswer({json.dumps(priced)}, '1h'); analysisChart.highlight = null; renderAnalysis();\n"
        "out.priced = view(); pickAnalysisRow('M15'); out.pricedMsg = analysisJob.message;\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "analysis_no_price.js", script)
    assert "Ойрын бүс (M15)одоогийн ханш алга тул тооцоогүй" in got["none"]["body"]
    rows_ = {r["tf"]: r["cells"] for r in got["none"]["rows"] if r["tf"]}
    assert rows_["M15"][2:4] == ["ханш алга", "ханш алга"] and rows_["H1"][2:4] == ["ханш алга", "ханш алга"]
    assert rows_["D1"][2:4] == ["—", "—"]  # not worked out at all: a dash, as before
    assert got["msg"] == "График M15 дээр: одоогийн ханш алга тул ойрын бүсийг тооцоогүй."
    # With a price and no holding zone on either side: «алга» as before.
    assert "Ойрын бүс (M15)алга" in got["priced"]["body"]
    assert [r["cells"][2:4] for r in got["priced"]["rows"] if r["tf"] == "M15"] == [["—", "—"]]
    assert got["pricedMsg"] == "График M15 дээр: энэ интервалд ойрын бүс алга."


def test_a_target_message_follows_the_next_set_in_node(tmp_path):
    script = chart_script() + (
        "const out = {};\n"
        "initAnalysisZones();\n"
        f"const body = {json.dumps(answer())};\n"
        "analysisJob.data = analysisAnswer(body, '1h'); renderAnalysis();\n"
        "function live() { return lines.filter(function (l) { return !l.removed; }).map(function (l) { return l.price; }); }\n"
        "pickAnalysisTarget('up'); out.picked = [analysisJob.message, live()];\n"
        "const next = JSON.parse(JSON.stringify(body)); next.targets.computed_at += 900; next.targets.up = null;\n"
        "analysisJob.data = analysisAnswer(next, '1h'); syncAnalysisLines();\n"
        "out.noLevel = [analysisJob.message, $('analysis-msg').textContent, live(), analysisChart.sides.slice()];\n"
        "const moved = JSON.parse(JSON.stringify(body)); moved.targets.computed_at += 1800; moved.targets.up.price = 4216.1;\n"
        "analysisJob.data = analysisAnswer(moved, '1h'); syncAnalysisLines(); out.moved = [analysisJob.message, $('analysis-msg').textContent, live()];\n"
        "pickAnalysisTarget('up'); out.off = analysisJob.message;\n"
        "analysisJob.data = analysisAnswer(body, '1h'); syncAnalysisLines(); out.offStays = analysisJob.message;\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "analysis_msg_follows.js", script)
    assert got["picked"] == ["Дээд зорилт 4215.30 график дээр тасархай шугамаар зурагдлаа.", [4215.3]]
    assert got["noLevel"] == ["Дээд зорилт: энэ удаагийн багцад түвшин алга.", "Дээд зорилт: энэ удаагийн багцад түвшин алга.", [], ["up"]]
    assert got["moved"] == ["Дээд зорилт 4216.10 график дээр тасархай шугамаар зурагдлаа."] * 2 + [[4216.1]]
    assert got["off"] == "Дээд зорилтын шугамыг арилгалаа." and got["offStays"] == got["off"]  # still true: no line


def test_a_window_switch_takes_only_the_kept_targets_never_an_older_body_in_node(tmp_path):
    newer = answer("1h", updated_at=NOW_S - 30)
    newer["timeframes"][2] = row("M15", True, "up", SUPPORT, None, [BROKEN, SUPPORT])  # the resistance broke since
    older = answer("30m", updated_at=NOW_S - 630)  # the same set (same computed_at, candle_time), 10 minutes older
    fresher = answer("4h", updated_at=NOW_S - 10)
    script = analysis_script() + (
        "const out = {};\n"
        "answerOf = function () { return new Promise(function () {}); };\n"
        f"analysisJob.byWindow['30m'] = {{ data: {json.dumps(older)}, okServer: NOW_S - 630 }};\n"
        f"analysisJob.byWindow['4h'] = {{ data: {json.dumps(fresher)}, okServer: NOW_S - 10 }};\n"
        f"analysisJob.data = analysisAnswer({json.dumps(newer)}, '1h'); analysisJob.okServer = NOW_S - 30; renderAnalysis();\n"
        "function snap() { const v = view(); return { meta: v.meta, m15: v.rows.filter(function (r) { return r.tf === 'M15'; })[0].cells.slice(2, 4),\n"
        "  probs: v.targetRows.filter(function (r) { return r.side; }).map(function (r) { return r.cells[1]; }), ok: analysisJob.okServer,\n"
        "  window: analysisJob.data.window, updated: analysisJob.data.updated_at }; }\n"
        "out.before = snap();\n"
        "chooseAnalysisWindow('30m'); out.older = snap();\n"
        "chooseAnalysisWindow('4h'); out.fresher = snap();\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "analysis_window_kept.js", script)
    before, older_, fresher_ = got["before"], got["older"], got["fresher"]
    assert before["m15"] == ["4193.80Шалгасан", "—"] and before["probs"] == ["62%", PRICE_NONE]
    # The older kept answer: only its targets; the newer timeframes, meta, price and okServer stay.
    assert older_["window"] == "30m" and older_["probs"] == ["71%", PRICE_NONE]
    assert older_["meta"] == before["meta"] and older_["m15"] == ["4193.80Шалгасан", "—"]
    assert older_["ok"] == NOW_S - 30 and older_["updated"] == NOW_S - 30
    # A kept answer newer than the one on show is taken whole.
    assert fresher_["window"] == "4h" and fresher_["probs"] == ["88%", PRICE_NONE] and fresher_["updated"] == NOW_S - 10
    assert fresher_["ok"] == NOW_S - 10


def test_no_skill_and_the_live_skill_are_said_in_plain_words_in_node(tmp_path):
    body = answer()
    body["targets"]["up"].update(prob=None, shown=False, reason="insufficient", why="no_skill", reason_mn=PRICE_NONE)
    record = {"settled": 1840, "hits": 700, "brier": 0.151, "scored": 1840, "pending": 6, "excluded": 0, "since": T0,
              "model_trained_at": NOW_S - 86400, "other_models": 0, "brier_reference": 0.2, "skill": 0.245,
              "skill_lo": -0.05, "skill_hi": 0.31, "weeks": 3, "verdict": None, "min_weeks": 8, "min_scored": 2000}
    # Eight weeks or more: the server gives the week-block interval (before that it gives none; the page shows none).
    eight = {**record, "settled": 2400, "scored": 2400, "weeks": 9, "verdict": "confirmed", "skill_lo": 0.12}
    body["live_record"] = {"30m": record, "1h": record, "4h": eight}
    body["model"]["metrics"]["4h"]["skill"] = -0.012
    script = analysis_script() + (
        "const out = {};\n"
        f"const body = {json.dumps(body)};\n"
        "analysisJob.data = analysisAnswer(body, '1h'); renderAnalysis(); out.h1 = view();\n"
        "analysisJob.window = '4h'; analysisJob.data = analysisAnswer(Object.assign({}, body, { window: '4h' }), '4h'); renderAnalysis(); out.h4 = view().targets;\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "analysis_words.js", script)
    probs = [r["cells"][1] for r in got["h1"]["targetRows"] if r["side"]]
    assert probs[0] == "Магадлал тооцоход өгөгдөл хүрэлцээгүй (энэ цонхонд загвар энгийн давтамжаас сайн биш)"
    assert probs[1] == PRICE_NONE  # few examples: the plain sentence
    text = got["h1"]["targets"]
    assert ("алдаа (Brier, бага нь сайн) 0.151 (1,840 магадлалтай) · давуу байдал +0.24 (алдаа энгийн давтамжийнхаас"
            " 24%-иар бага), 3 долоо хоног") in text  # the percent of the number shown
    assert "95%" not in text.split("Шууд бүртгэл")[1]  # 3 weeks: no interval (a stray one sent along is not shown)
    # The reading rule's threshold and how far the record is, never «… зорилт хүрээгүй» (read as "targets not hit").
    assert text.endswith("Дүгнэлт хараахан хийхгүй: үүнд 8 долоо хоног, 2,000 магадлалтай зорилт хэрэгтэй; одоогоор 3 долоо"
                         " хоног, 1,840 зорилт. Дараалсан зорилтын цонх давхцдаг тул тоо нь бодит нотолгооноос их мэт харагдана.")
    assert "хүрээгүй" not in text
    h4 = got["h4"]
    assert "давуу байдал −0.01 (энгийн давтамжаас муу): хувь харуулахгүй" in h4
    assert "Дүгнэлт: энэ цонхонд загвар энгийн давтамжаас сайн нь батлагдлаа (95% интервал 0-ээс дээш)." in h4
    assert "давтамжийнхаас 24%-иар бага), 95% (ойролцоо): +0.12…+0.31, 9 долоо хоног" in h4


# --- review 2026-12-07, round 3 (the second outside review) ----------------------------------------------------


def test_a_reached_target_says_when_instead_of_a_percentage_and_a_far_level_says_so_in_node(tmp_path):
    # The server marks a side the price reached inside its window ("reached", reached_at): its outcome is decided, so
    # the page shows «Хүрсэн HH:MM» in place of the percentage, and no distance (the price has traded there since).
    reached_at = T0 + 100 * STEP + 240
    body = answer()
    body["targets"]["up"].update(prob=None, shown=False, reason="reached", why="reached", reached_at=reached_at,
                                 reason_mn="Үнэ энэ түвшинд хүрсэн: үр дүн тодорхой болсон тул магадлал харуулахгүй")
    body["targets"]["down"].update(prob=0.41, shown=True, reason=None, why=None, reason_mn=None, n_examples=4100,
                                   reached_at=None)
    ended = json.loads(json.dumps(body))
    ended["targets"]["expired"] = True
    ended["targets"]["down"].update(prob=None, shown=False, reason="window_ended", why="window_ended",
                                    reason_mn="Цонх дууссан: энэ магадлал хуучирсан")
    stray = json.loads(json.dumps(body))  # a reached side that still carries a percentage: never shown
    stray["targets"]["up"].update(prob=0.7, shown=True)
    far = answer()
    far["targets"]["up"].update(x=6.1, prob=0.138, shown=True, n_examples=4976)
    far["targets"]["down"].update(x=4.9, prob=0.134, shown=True, reason=None, why=None, reason_mn=None)
    script = analysis_script() + (
        "const out = {};\n"
        "function cellsOf() { return view().targetRows.filter(function (r) { return r.side; }).map(function (r) { return r.cells; }); }\n"
        "function probTitle() { return $('analysis-targets').all(function (n) { return n.tagName === 'TD' && n.className.indexOf('is-reached') !== -1; })\n"
        "  .map(function (n) { return [n.className, n.title]; }); }\n"
        f"analysisJob.data = analysisAnswer({json.dumps(body)}, '1h'); renderAnalysis(); out.reached = cellsOf(); out.title = probTitle();\n"
        f"analysisJob.data = analysisAnswer({json.dumps(ended)}, '1h'); renderAnalysis(); out.ended = cellsOf();\n"
        f"analysisJob.data = analysisAnswer({json.dumps(stray)}, '1h'); renderAnalysis(); out.stray = cellsOf();\n"
        f"analysisJob.data = analysisAnswer({json.dumps(far)}, '1h'); renderAnalysis(); out.far = cellsOf();\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "analysis_reached.js", script)
    up, down = got["reached"]
    assert up == ["Дээд4215.30M15 буурах бүсийн доод зах", f"Хүрсэн {clock(reached_at)}", "—", "4,812"]
    assert down == ["Доод4193.80M15 өсөх бүсийн дээд зах", "41%", "9.10 USDүнийн 0.22%", "4,100"]  # still open
    assert got["title"] == [["analysis-prob is-none is-reached",
                             "Үнэ энэ түвшинд хүрсэн: үр дүн тодорхой болсон тул магадлал харуулахгүй"]]
    # The window over: the reached side keeps «Хүрсэн HH:MM», the other one says the window is over.
    assert [c[1] for c in got["ended"]] == [f"Хүрсэн {clock(reached_at)}", "Цонх дууссан"]
    assert got["stray"][0][1:3] == [f"Хүрсэн {clock(reached_at)}", "—"]  # decided: the page never shows its 70%
    # 5 ATR or more away: the open-ended bin's average, with a note that such far levels were reached even less often.
    assert got["far"][0][1] == "14%маш хол түвшин: ийм зайд түүхэнд үүнээс ч цөөн удаа хүрсэн"
    assert got["far"][1][1] == "13%"  # 4.9 ATR: no note


def test_an_ended_window_loses_its_percentage_while_requests_fail_or_the_answer_is_frozen_in_node(tmp_path):
    # The view key holds the window's end: with the page's requests failing (or the server's thread stuck on one
    # cached body), the card is still drawn again once the clock passes window_end, so «62%» never outlives it.
    body = answer()
    body["targets"]["window_end"] = NOW_S + 60
    failure = {"kind": "network"}
    script = analysis_script() + (
        "let clockNow = NOW_S;\n"
        "function estimatedNow() { return clockNow; }\n"
        "const out = {};\n"
        "function probs() { return view().targetRows.filter(function (r) { return r.side; }).map(function (r) { return r.cells[1]; }); }\n"
        f"const body = {json.dumps(body)};\n"
        "analysisJob.data = analysisAnswer(body, '1h'); analysisJob.okServer = NOW_S; renderAnalysis(); out.before = probs();\n"
        f"analysisJob.error = {json.dumps(failure)}; renderAnalysis(); out.failing = probs();\n"
        "clockNow = NOW_S + 3600;\n"
        f"for (let i = 0; i < 5; i += 1) {{ analysisJob.error = {json.dumps(failure)}; renderAnalysis(); }}\n"
        "out.failedLater = probs();\n"
        "clockNow = NOW_S; analysisJob.error = null; analysisJob.data = analysisAnswer(JSON.parse(JSON.stringify(body)), '1h');\n"
        "renderAnalysis(); out.again = probs();\n"
        "clockNow = NOW_S + 61; analysisJob.data = analysisAnswer(JSON.parse(JSON.stringify(body)), '1h'); renderAnalysis();\n"
        "out.frozen = probs();\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "analysis_ended_key.js", script)
    assert got["before"] == ["62%", PRICE_NONE] and got["failing"] == ["62%", PRICE_NONE]
    assert got["failedLater"] == ["Цонх дууссан", "Цонх дууссан"]
    assert got["again"] == ["62%", PRICE_NONE]
    assert got["frozen"] == ["Цонх дууссан", "Цонх дууссан"]  # the same body again, its window over by the clock


def test_a_poll_that_changes_only_the_check_time_keeps_every_row_in_node(tmp_path):
    # updated_at (and last_fresh_at, okServer) move on every check, but only the meta line shows them: the rows and
    # the target buttons stay the same nodes (a reader's selection of «4215.30», a tooltip, a screen reader's place).
    first = answer()
    later = answer(updated_at=NOW_S + 30, last_fresh_at=NOW_S + 30)
    moved = answer(updated_at=NOW_S + 90, last_fresh_at=NOW_S + 90, price=4204.6)
    nextset = answer(updated_at=NOW_S + 150, last_fresh_at=NOW_S + 150, price=4204.6)
    nextset["targets"]["computed_at"] += 900
    nextset["targets"]["up"]["price"] = 4216.1
    script = analysis_script() + (
        "const out = {};\n"
        "function m15Row() { return $('analysis-body').all(function (n) { return n.tagName === 'TR' && n.getAttribute('data-tf') === 'M15'; })[0]; }\n"
        "function upRow() { return $('analysis-targets').all(function (n) { return n.tagName === 'TR' && n.getAttribute('data-side') === 'up'; })[0]; }\n"
        f"analysisJob.data = analysisAnswer({json.dumps(first)}, '1h'); analysisJob.okServer = NOW_S - 30; renderAnalysis();\n"
        "const row = m15Row(); const target = upRow(); const meta = view().meta;\n"
        f"analysisJob.data = analysisAnswer({json.dumps(later)}, '1h'); analysisJob.okServer = NOW_S + 30; renderAnalysis();\n"
        "out.later = { row: m15Row() === row, target: upRow() === target, meta: view().meta !== meta };\n"
        f"analysisJob.data = analysisAnswer({json.dumps(moved)}, '1h'); analysisJob.okServer = NOW_S + 90; renderAnalysis();\n"
        "out.moved = { row: m15Row() === row, target: upRow() === target, body: view().body.indexOf('үнээс 10.70 дээр') !== -1 };\n"
        "const target2 = upRow();\n"
        f"analysisJob.data = analysisAnswer({json.dumps(nextset)}, '1h'); analysisJob.okServer = NOW_S + 150; renderAnalysis();\n"
        "out.nextset = { target: upRow() === target2, price: upRow().children[0].textContent };\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "analysis_keys.js", script)
    assert got["later"] == {"row": True, "target": True, "meta": True}
    # A new price changes the nearest zone's distance (the body is drawn again), never the targets (from the close).
    assert got["moved"] == {"row": False, "target": True, "body": True}
    assert got["nextset"] == {"target": False, "price": "Дээд4216.10M15 буурах бүсийн доод зах"}


def test_a_row_message_follows_the_next_answer_like_a_target_message_in_node(tmp_path):
    # Review round 2: the highlight is worked out again with every answer; the row's message must say what it draws
    # now (the feed went down: no nearest zones, no price), and again once the zones are back.
    down = answer(status="stale", feed="down", price=None)
    down["timeframes"][2] = row("M15", True, "up", None, None, [BROKEN, RESISTANCE, SUPPORT])
    script = analysis_script() + (
        "analysisChart.zonesOn = true;\n"
        "const out = {};\n"
        f"const good = {json.dumps(answer())};\n"
        "analysisJob.data = analysisAnswer(good, '1h'); renderAnalysis();\n"
        "function snap() { const v = view(); return { msg: v.msg, job: analysisJob.message, keys: analysisChart.highlight ? analysisChart.highlight.keys.length : null,\n"
        "  pressed: v.buttons.filter(function (b) { return b[2] === 'true'; }).map(function (b) { return b[0]; }) }; }\n"
        "pickAnalysisRow('M15'); out.picked = snap();\n"
        f"analysisJob.data = analysisAnswer({json.dumps(down)}, '1h'); syncAnalysisZones(); renderAnalysis(); out.down = snap();\n"
        "analysisJob.data = analysisAnswer(JSON.parse(JSON.stringify(good)), '1h'); syncAnalysisZones(); renderAnalysis(); out.back = snap();\n"
        "const shownBefore = analysisJob.message; syncAnalysisZones(); out.same = analysisJob.message === shownBefore;\n"
        "pickAnalysisTarget('up'); out.target = analysisJob.message;\n"
        f"analysisJob.data = analysisAnswer({json.dumps(down)}, '1h'); syncAnalysisZones(); out.targetStays = analysisJob.message;\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "analysis_row_follows.js", script)
    assert got["picked"] == {"msg": "График M15 дээр: ойрын дэмжлэг, эсэргүүцлийг тодруулав.",
                             "job": "График M15 дээр: ойрын дэмжлэг, эсэргүүцлийг тодруулав.", "keys": 2, "pressed": ["M15"]}
    assert got["down"] == {"msg": "График M15 дээр: одоогийн ханш алга тул ойрын бүсийг тооцоогүй.",
                           "job": "График M15 дээр: одоогийн ханш алга тул ойрын бүсийг тооцоогүй.", "keys": 0, "pressed": ["M15"]}
    assert got["back"]["msg"] == "График M15 дээр: ойрын дэмжлэг, эсэргүүцлийг тодруулав." and got["back"]["keys"] == 2
    assert got["same"] is True
    assert got["target"].startswith("Дээд зорилт 4215.30") and got["targetStays"] == got["target"]  # a target's own


def test_the_analysis_zone_state_never_restyles_the_signal_cards_zone_state():
    # Review round 2: an unscoped .zone-state in the panel's rules came later than the signal card's and shrank its
    # in-zone line («Ханш бүс дотор: …») from 13 px to 11 px. The panel's cells use a class of their own.
    css = CSS.replace("\r\n", "\n")
    assert css.count("\n.zone-state {") == 1
    card = css[css.index("\n.zone-state {"):css.index("}", css.index("\n.zone-state {"))]
    assert "font-size: 13px;" in card and "display: flex;" in card
    # Every rule naming .zone-state is one of the signal card's three: none of the panel's.
    assert re.findall(r"(?m)^[^{}\n]*\.zone-state\b[^{}\n]*\{", css) == [".zone-state {", ".zone-state.is-in {", ".zone-state svg {"]
    assert ".analysis-zone-state {\n  font-family: var(--font-text);\n  font-size: 11px;" in css
    assert "el('span', 'analysis-zone-state is-' + z.state, ZONE_STATE_WORDS[z.state])" in js_part("zoneCellNode")
    assert "el('div', 'zone-state is-in')" in APP  # the signal card's own line, unchanged
