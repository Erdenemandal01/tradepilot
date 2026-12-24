"""The chart layers on «Шууд самбар» (2026-12-08, the owner's "9 Smart Money Concepts" roadmap): view-only drawings.

One row of on / off buttons in «Туршилтын давхарга»: «Бүс» (the analysis zones), «Захиалгын
блок (OB)», «Үнийн цоорхой (FVG)», «Бүтэц (BOS / CHoCH)», «Хөрвөх чадвар (Liquidity)» and «Идэвхтэй цаг (Kill zone)»
(off by default; Mongolian words, the SMC term in brackets), each remembered in this browser, with a legend line per
layer that is on and a note that says what is drawn. The new layers draw from the same GET
/api/analysis answer as the panel (the interval's row "smc" and the answer's "kill_zones"), never a request of their
own, and show nothing until the server sends them. These tests run the real app.js functions in node over the
stand-in chart of the analysis tests, and check the page files. The live rule, SL / TP, notifications and the journal
are not touched by any of it.
"""

from __future__ import annotations

import json
import math
import re

from backend.app.core import smc as core_smc
from backend.tests.test_page_analysis import ANALYSIS_PARTS, STEP, T0, answer, chart_script, zone
from backend.tests.test_page_ema import contrast
from backend.tests.test_page_text import APP, CSS, PAGE, TREE, js_part, js_parts, run_node

SMC_PARTS = (
    "LAYERS", "SMC_MAX", "SMC_NOT_SENT", "KILL_ZONE_MAX_STEP", "KILL_ZONE_MAX", "SMC_BREAK_WORDS", "SMC_FVG_STATES", "SMC_POOL_SIDES",
    "SMC_POOL_WORDS", "KILL_ZONE_WORDS", "SMC_COLOR", "layerPref", "smcChart", "storedLayers", "toggleLayer",
    "syncLayers", "smcList", "smcKnown", "SMC_SWING_POOLS", "CLOSED_LAYER", "smcClosed", "smcCount", "smcObject", "smcNewest", "smcOrderBlocks", "smcGaps", "smcBreaks", "smcPools",
    "smcSweeps", "smcKillZones", "smcLayerPart", "smcPartsText", "smcView", "syncSmcLayers", "initSmcLayers", "smcEdge",
    "logicalX", "smcX", "paintKillZone", "paintHatch", "paintSmcBox", "paintBreak", "paintPool", "paintSweep",
    "drawSmcLayers",
)  # fmt: skip
LAYER_IDS = ["zones", "ob", "fvg", "structure", "liquidity", "killzones"]
VIEW_ONLY = "Зөвхөн харах, дохио биш."
# The buttons' words (and the note's names): Mongolian, the SMC term kept in brackets.
NAMES = {"zones": "Бүс", "ob": "Захиалгын блок (OB)", "fvg": "Үнийн цоорхой (FVG)", "structure": "Бүтэц (BOS / CHoCH)",
         "liquidity": "Хөрвөх чадвар (Liquidity)", "killzones": "Идэвхтэй цаг (Kill zone)"}
BG = "#100b06"  # --bg, the page and the chart's background (warm brown-black since 2026-12-17, «Алтан шил»)


def lab(rgb: tuple[float, float, float]) -> tuple[float, float, float]:
    """CIE L*a*b* (D65) of an sRGB colour given as 0-255 channels."""

    def linear(c: float) -> float:
        c /= 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (linear(c) for c in rgb)
    xyz = ((0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / 0.95047, 0.2126729 * r + 0.7151522 * g + 0.0721750 * b,
           (0.0193339 * r + 0.1191920 * g + 0.9503041 * b) / 1.08883)
    fx, fy, fz = (v ** (1 / 3) if v > 216 / 24389 else (24389 / 27 * v + 16) / 116 for v in xyz)
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def delta_e(c1: tuple[float, float, float], c2: tuple[float, float, float]) -> float:
    """CIEDE2000 colour difference of two sRGB colours (0-255 channels)."""
    return delta_e_lab(lab(c1), lab(c2))


def delta_e_lab(lab1: tuple[float, float, float], lab2: tuple[float, float, float]) -> float:
    """CIEDE2000 colour difference (Sharma, Wu and Dalal 2005) of two L*a*b* colours."""
    (l1, a1, b1), (l2, a2, b2) = lab1, lab2
    c_bar = (math.hypot(a1, b1) + math.hypot(a2, b2)) / 2
    g = 0.5 * (1 - math.sqrt(c_bar ** 7 / (c_bar ** 7 + 25 ** 7)))
    a1, a2 = (1 + g) * a1, (1 + g) * a2
    c1p, c2p = math.hypot(a1, b1), math.hypot(a2, b2)
    h1 = math.degrees(math.atan2(b1, a1)) % 360 if c1p else 0.0
    h2 = math.degrees(math.atan2(b2, a2)) % 360 if c2p else 0.0
    dh = 0.0 if c1p * c2p == 0 else (h2 - h1 if abs(h2 - h1) <= 180 else h2 - h1 - 360 if h2 > h1 else h2 - h1 + 360)
    d_l, d_c = l2 - l1, c2p - c1p
    d_h = 2 * math.sqrt(c1p * c2p) * math.sin(math.radians(dh / 2))
    l_bar, cp_bar = (l1 + l2) / 2, (c1p + c2p) / 2
    if c1p * c2p == 0:
        h_bar = h1 + h2
    elif abs(h1 - h2) <= 180:
        h_bar = (h1 + h2) / 2
    else:
        h_bar = (h1 + h2 + 360) / 2 if h1 + h2 < 360 else (h1 + h2 - 360) / 2
    tt = (1 - 0.17 * math.cos(math.radians(h_bar - 30)) + 0.24 * math.cos(math.radians(2 * h_bar))
          + 0.32 * math.cos(math.radians(3 * h_bar + 6)) - 0.20 * math.cos(math.radians(4 * h_bar - 63)))
    rc = 2 * math.sqrt(cp_bar ** 7 / (cp_bar ** 7 + 25 ** 7))
    rt = -math.sin(math.radians(60 * math.exp(-(((h_bar - 275) / 25) ** 2)))) * rc
    sl = 1 + 0.015 * (l_bar - 50) ** 2 / math.sqrt(20 + (l_bar - 50) ** 2)
    sc, sh = 1 + 0.045 * cp_bar, 1 + 0.015 * cp_bar * tt
    return math.sqrt((d_l / sl) ** 2 + (d_c / sc) ** 2 + (d_h / sh) ** 2 + rt * (d_c / sc) * (d_h / sh))


def drawn(colour: str, under: str = BG) -> tuple[float, float, float]:
    """A canvas colour (#rrggbb or rgba(r, g, b, a)) as it shows over the background: alpha-composited."""
    bg = [int(under[i:i + 2], 16) for i in (1, 3, 5)]
    if colour.startswith("#"):
        return tuple(float(int(colour[i:i + 2], 16)) for i in (1, 3, 5))  # type: ignore[return-value]
    r, g, b, a = (float(v) for v in re.fullmatch(r"rgba\((\d+), (\d+), (\d+), ([\d.]+)\)", colour).groups())  # type: ignore[union-attr]
    return tuple(k + a * (c - k) for c, k in zip((r, g, b), bg))  # type: ignore[return-value]


def hatch(left: int, right: int, top: int, bottom: int, gap: int = 7) -> list[list]:
    """The hatch path of an order block, worked out apart: lines x + y = k (k a multiple of gap) clipped to the box."""
    path: list[list] = []
    for k in range(-(-(left + top) // gap) * gap, right + bottom + 1, gap):
        x0, x1 = max(left, k - bottom), min(right, k - top)
        if x1 > x0:
            path += [["M", x0, k - x0], ["L", x1, k - x1]]
    return path


def t(i: int) -> int:
    """The open time of M15 candle i of the stand-in chart (its as_of is the open of candle 100, the forming one)."""
    return T0 + i * STEP


BREAKS = [
    {"kind": "choch", "direction": "bearish", "level": 4190.0, "swing_time": t(20), "time": t(35), "known_at": t(36)},
    {"kind": "choch", "direction": "bullish", "level": 4210.0, "swing_time": t(30), "time": t(45), "known_at": t(46)},
    {"kind": "bos", "direction": "bullish", "level": 4220.0, "swing_time": t(60), "time": t(75), "known_at": t(76), "tf": "M15"},
    # Not knowable by the row's as_of (t(100)), an unknown kind, another interval: never drawn.
    {"kind": "bos", "direction": "bullish", "level": 4250.0, "swing_time": t(80), "time": t(100), "known_at": t(101)},
    {"kind": "mss", "direction": "bullish", "level": 4205.0, "swing_time": t(10), "time": t(15), "known_at": t(16)},
    {"kind": "bos", "direction": "bearish", "level": 4150.0, "swing_time": t(1), "time": t(5), "known_at": t(6), "tf": "H1"},
]
ORDER_BLOCKS = [
    {"direction": "bullish", "low": 4195.0, "high": 4199.0, "candle_time": t(40), "known_at": t(46), "state": "untouched",
     "state_at": None, "reason_mn": "Өсөх order block: эвдрэлийн өмнөх сүүлийн буурсан лаа."},
    {"direction": "bearish", "low": 4225.0, "high": 4228.0, "candle_time": t(50), "known_at": t(55), "state": "broken",
     "state_at": t(80), "reason_mn": "Буурах order block."},
    # Broken without the close that broke it: not drawn.
    {"direction": "bearish", "low": 4260.0, "high": 4262.0, "candle_time": t(5), "known_at": t(8), "state": "broken",
     "state_at": None, "reason_mn": "Буурах order block."},
]
FVGS = [
    {"direction": "bearish", "low": 4230.0, "high": 4232.0, "time": t(20), "known_at": t(22), "state": "filled", "state_at": t(30)},
    {"direction": "bullish", "low": 4200.5, "high": 4202.0, "time": t(70), "known_at": t(72), "state": "open", "state_at": None,
     "tf": ""},  # an empty tf: the row's own
    {"direction": "bullish", "low": 4203.0, "high": 4201.0, "time": t(60), "known_at": t(62), "state": "open", "state_at": None},
]
LIQUIDITY = [
    {"side": "buy", "price": 4240.0, "kind": "equal_highs", "known_at": t(66), "swept_at": None},
    {"side": "sell", "price": 4180.0, "kind": "pdl", "known_at": t(10), "swept_at": t(90)},
    # Swept after the row's as_of: not swept yet for this answer.
    {"side": "buy", "price": 4235.0, "kind": "asian_high", "known_at": t(20), "swept_at": t(120)},
]
SWEEPS = [{"side": "sell", "pool_kind": "pdl", "level": 4180.0, "extreme": 4178.5, "time": t(89), "known_at": t(90)}]
KILL_ZONES = [
    {"name": "london", "start": t(10), "end": t(22)},
    {"name": "new_york", "start": t(30), "end": t(42)},
    {"name": "asian", "start": t(99), "end": t(115)},  # into the next hours: drawn past the newest candle
    {"name": "sydney", "start": t(50), "end": t(60)},  # not an ICT kill zone the page knows
]
SMC = {"breaks": BREAKS, "order_blocks": ORDER_BLOCKS, "fvgs": FVGS, "liquidity": LIQUIDITY, "sweeps": SWEEPS}


def smc_answer(smc=SMC, kill_zones=KILL_ZONES, **extra) -> dict:
    """An /api/analysis answer with the SMC fields of the shared spec: "smc" on the M15 row, "kill_zones" at the top."""
    body = answer(**extra)
    m15 = next(r for r in body["timeframes"] if r["tf"] == "M15")
    if smc is not None:
        m15["smc"] = smc
    if kill_zones is not None:
        body["kill_zones"] = kill_zones
    return body


SMC_CANVAS = r"""
function smcCanvas(throwing) {
  const log = [];
  let path = [];
  let depth = 0;
  const ctx = { fillStyle: '', strokeStyle: '', lineWidth: 1, globalAlpha: 1, font: '', textAlign: '', textBaseline: '', dash: [],
    save: function () { depth += 1; }, restore: function () { depth -= 1; },
    beginPath: function () { path = []; }, moveTo: function (x, y) { path.push(['M', x, y]); },
    lineTo: function (x, y) { path.push(['L', x, y]); }, closePath: function () { path.push(['Z']); },
    setLineDash: function (d) { this.dash = d; },
    stroke: function () { if (throwing) { throw new Error('canvas lost'); } log.push(['stroke', this.strokeStyle, this.dash.slice(), this.lineWidth, path.slice()]); },
    fill: function () { log.push(['shape', this.fillStyle, path.slice(), this.globalAlpha]); },
    fillRect: function (x, y, w, h) { if (throwing) { throw new Error('canvas lost'); } log.push(['fill', this.fillStyle, x, y, w, h, this.globalAlpha]); },
    strokeRect: function (x, y, w, h) { log.push(['outline', this.strokeStyle, x, y, w, h, this.dash.slice()]); },
    measureText: function (text) { return { width: text.length * 6 }; },
    fillText: function (text, x, y) { log.push(['text', text, this.fillStyle, x, y, this.textAlign, this.textBaseline, this.globalAlpha]); } };
  return { log: log, depth: function () { return depth; }, target: { useBitmapCoordinateSpace: function (fn) {
    fn({ context: ctx, bitmapSize: { width: 800, height: 400 }, horizontalPixelRatio: 1, verticalPixelRatio: 1 }); } } };
}
// view 0: under the candles (kill zones, gaps, order blocks); view 1: over them (BOS / CHoCH, liquidity, sweeps)
function drawSmc(view, throwing) {
  const c = smcCanvas(throwing);
  smcChart.primitive.paneViews()[view].renderer().draw(c.target);
  return { log: c.log, depth: c.depth() };
}
function drawZones() { return draw().filter(function (e) { return e[0] === 'fill'; }).length; }
function buttons() { const out = {}; for (const item of LAYERS) { out[item[0]] = $('layer-' + item[0]).getAttribute('aria-pressed'); } return out; }
function legend() { const out = { all: !$('layer-legend').hidden, smc: !$('layer-legend-smc').hidden };
  for (const item of LAYERS) { out[item[0]] = !$('layer-legend-' + item[0]).hidden; } return out; }
function layerStore() { const out = {}; for (const key of Object.keys(stored)) { if (key.indexOf(STORE.layer) === 0) { out[key.slice(STORE.layer.length)] = stored[key]; } } return out; }
function note() { return $('layer-note').textContent; }
function turnOn(names) { for (const name of names) { if (!layerPref[name]) { toggleLayer(name); } } }
"""


def smc_script(stored: dict | None = None) -> str:
    """The analysis panel's stand-in chart (chart_script) plus the real chart-layer code, a scale of 7 px per candle."""
    presets = "".join(f"stored[{json.dumps('tradepilot.chart.layer.' + k)}] = {json.dumps(v)};\n" for k, v in (stored or {}).items())
    return (
        chart_script()
        + "STORE.layer = 'tradepilot.chart.layer.';\n"
        + presets
        + js_parts("ablative", *SMC_PARTS)
        + "chart.api = { timeScale: function () { return { logicalToCoordinate: function (l) { return l * 7; } }; } };\n"
        "let smcRedraws = 0;\n"
        "initAnalysisZones();\n"
        "chart.series.attachPrimitive = function (p) { p.attached({ series: fakeSeries, requestUpdate: function () { smcRedraws += 1; } }); };\n"
        "initSmcLayers();\n"
        + SMC_CANVAS
    )


def test_full_screen_expands_controls_and_restores_the_previous_fold_on_exit(tmp_path):
    script = js_parts("fs", "setFullMode") + """
    const assert=require('node:assert/strict');
    const chart={}, studies={open:false}, classes=new Set();
    const card={querySelector:selector=>{assert.equal(selector,'#layers-fold'); return studies;}, classList:{
      contains:key=>classes.has(key), toggle:(key,on)=>on?classes.add(key):classes.delete(key)
    }};
    const $=id=>id==='chart'?card:{setAttribute(){}};
    const safe=fn=>fn(), holdView=()=>{}, setPageInert=()=>{}, setText=()=>{}, show=()=>{};
    const document={}, window={requestAnimationFrame(){}};
    for (const initial of [false,true]) {
      studies.open=initial;
      setFullMode('window');
      assert.equal(studies.open,true);
      studies.open=false;
      fs.mode=null; // The delayed native request succeeded while in window mode.
      setFullMode('api');
      assert.equal(studies.open,false);
      setFullMode(null);
      assert.equal(studies.open,initial);
      setFullMode('api');
      assert.equal(studies.open,true);
      setFullMode(null);
      assert.equal(studies.open,initial);
    }
    console.log(true);
    """
    assert run_node(tmp_path, "full-studies.cjs", script) is True


def test_the_toggle_row_sits_in_the_collapsible_studies_with_a_note_and_a_legend():
    row = TREE.by_id("chart-layers")
    assert row["tag"] == "div" and "layer-row" in row["attrs"]["class"].split() and row["attrs"]["role"] == "group"
    assert "зөвхөн харах" in row["attrs"]["aria-label"]
    # The six analysis toggles share the fold of EMA and «7 хоног». There is no second
    # disclosure to keep closed when entering fullscreen.
    group = row["parents"][-1]
    assert group["tag"] == "div" and "study-tools" in group["attrs"]["class"]
    fold = TREE.by_id("layers-fold")
    assert [p for p in row["parents"] if p["tag"] == "details"] == [fold]
    assert fold in TREE.by_id("ema-toggle")["parents"] and fold in TREE.by_id("week-toggle")["parents"]
    assert group not in TREE.by_id("ema-toggle")["parents"]
    buttons = [n for n in TREE.nodes if n["tag"] == "button" and row in n["parents"]]
    assert [(b["attrs"]["id"], b["attrs"]["data-layer"], " ".join(b["text"].split()), b["attrs"]["aria-pressed"]) for b in buttons] == [
        (f"layer-{i}", i, NAMES[i], "false") for i in LAYER_IDS]
    for b in buttons:
        assert b["attrs"]["type"] == "button" and "tool-btn" in b["attrs"]["class"].split() and "style" not in b["attrs"]
        assert b["attrs"]["aria-describedby"] == "layer-note"
        assert b["attrs"]["title"].endswith("Зөвхөн харах зориулалттай: дохионы дүрэмд нөлөөлөхгүй."), b["attrs"]["id"]
        # Mongolian first (CLAUDE.md: the web UI is Cyrillic); an SMC term or code only in brackets, in the title too.
        words = " ".join(b["text"].split())
        assert re.match(r"[А-ЯӨҮЁ][а-яөүё]", words) and not re.search(r"[A-Za-z]", re.sub(r"\([^)]*\)", "", words)), words
        if b["attrs"]["data-layer"] != "zones":
            assert b["attrs"]["title"].startswith(words.split(" (")[0] + " ("), b["attrs"]["id"]
        keys = [n for n in TREE.nodes if b in n["parents"] and "swatch" in n["attrs"].get("class", "").split()]
        assert len(keys) == 1 and keys[0]["attrs"]["aria-hidden"] == "true"
        assert f".{keys[0]['attrs']['class'].split()[1]} {{" in CSS or f".{keys[0]['attrs']['class'].split()[1]}," in CSS
    # The page's buttons are the script's LAYERS, in order, with the same names and defaults.
    layers = re.findall(r"\['(\w+)', '([^']+)', (true|false)\]", js_part("LAYERS"))
    assert [(f"layer-{i}", name, "true" if on == "true" else "false") for i, name, on in layers] == [
        (b["attrs"]["id"], " ".join(b["text"].split()), b["attrs"]["aria-pressed"]) for b in buttons]
    # Legends start hidden and can be shown independently by choosing a layer.
    note = TREE.by_id("layer-note")
    assert note["tag"] == "p" and "tool-note" in note["attrs"]["class"] and "hidden" not in note["attrs"]
    assert "hidden" in TREE.by_id("layer-legend")["attrs"]
    for ident in LAYER_IDS:
        line = TREE.by_id(f"layer-legend-{ident}")
        assert "hidden" in line["attrs"], ident
        words = " ".join(line["text"].split())
        assert words.endswith(VIEW_ONLY), ident
        assert any("layer-legend-text" in n["attrs"].get("class", "") for n in TREE.nodes if line in n["parents"]), ident
    texts = {i: " ".join(TREE.by_id(f"layer-legend-{i}")["text"].split()) for i in LAYER_IDS}
    # Each line starts with its button's words (the key), then says what it means.
    for ident in LAYER_IDS:
        assert texts[ident].startswith(NAMES[ident] + ": "), ident
    assert "зураасласан хайрцаг (цэнхэр ↑, ягаан ↓)" in texts["ob"] and "эвдэрсэн нь бүдэг" in texts["ob"]
    assert "гурван лааны дунд" in texts["fvg"] and "нөхөгдсөн нь бүдэг" in texts["fvg"]
    assert "BOS: чиг үргэлжилсэн" in texts["structure"] and "CHoCH (тасархай)" in texts["structure"]
    for word in ("BSL / SSL", "PDH / PDL", "Азийн оргил / ёроол", "✕", "▼ ▲: давж буцсан лаа", "sweep", "stop hunt"):
        assert word in texts["liquidity"], word
    assert "Asian" not in texts["liquidity"]
    # The note counts the ▼ ▲ marks in the legend's own words (never a bare English word the legend does not explain);
    # the Liquidity button's title says it the same way.
    assert "', давж буцсан лаа '" in js_part("smcLayerPart") and "', sweep '" not in js_part("smcLayerPart")
    assert "давж буцсан лааг" in TREE.by_id("layer-liquidity")["attrs"]["title"]
    # The kill zones in the canvas labels' own words (KILL_ZONE_WORDS).
    assert "Нью-Йоркийн цагаар Ази 20:00–00:00, Лондон 02:00–05:00, Нью-Йорк 07:00–10:00" in texts["killzones"]
    assert "{ asian: 'Ази', london: 'Лондон', new_york: 'Нью-Йорк' }" in js_part("KILL_ZONE_WORDS")
    assert "H1 ба түүнээс богино интервал дээр" in texts["killzones"]
    smc = TREE.by_id("layer-legend-smc")
    smc_words = " ".join(smc["text"].split())
    assert "hidden" in smc["attrs"] and "layer-legend-text" in smc["attrs"]["class"]
    assert smc_words.startswith("Захиалгын блок, үнийн цоорхой, бүтэц, хөрвөх чадвар, идэвхтэй цаг нь")
    assert "Smart Money Concepts (SMC)" in smc_words and "ашиг өгдөг нь нотлогдоогүй" in smc_words
    assert "Дохиог үүсгэхгүй, өөрчлөхгүй." in smc_words
    # On «Шууд самбар», grouped in an optional study panel outside the full-screen plot.
    chart_card = TREE.by_id("chart")
    for ident in ("chart-layers", "layer-note", "layer-legend", *(f"layer-{i}" for i in LAYER_IDS)):
        node = TREE.by_id(ident)
        assert TREE.screen_of(ident) == "live" and chart_card in node["parents"], ident
        assert not any("chart-extra" in p["attrs"].get("class", "") for p in node["parents"]), ident
    # The longer Mongolian labels stay readable on a phone: two toggles a row there, a label wraps inside its button
    # (never past the card), the bracketed term kept whole (no-break spaces).
    assert "@media (max-width: 560px) {\n  .layer-toggles {\n    display: grid;\n    grid-template-columns: repeat(2, minmax(0, 1fr));" in CSS
    toggle = CSS[CSS.index("\n.tool-btn.layer-toggle {"):CSS.index("\n}\n", CSS.index("\n.tool-btn.layer-toggle {"))]
    assert "height: auto;" in toggle and "min-height: 40px;" in toggle and "max-width: 100%;" in toggle
    assert 'Бүтэц<span class="layer-detail"> (BOS&nbsp;/&nbsp;CHoCH)</span>' in PAGE
    assert 'Идэвхтэй цаг<span class="layer-detail"> (Kill&nbsp;zone)</span>' in PAGE
    # Notes and legends stay available with the fold closed. Fullscreen hides the long legend.
    assert fold not in TREE.by_id("layer-legend")["parents"] and fold not in note["parents"]
    hidden = CSS.split(".chart-card.is-full :is(.chart-heading,", 1)[1].split("}", 1)[0]
    assert "#layer-legend" in hidden and ".study-tools" not in hidden
    assert "cleanView" not in js_parts("drawAnalysisZones", "drawSmcLayers")
    block = PAGE[PAGE.index('<div id="chart-layers"'):PAGE.index("</div>", PAGE.index('<div id="layer-legend"'))]
    assert " style=" not in block and "сигнал" not in block.lower()


def test_each_toggle_has_its_default_is_remembered_and_says_so_in_aria_pressed_in_node(tmp_path):
    script = smc_script() + (
        "const out = {};\n"
        "function snap() { return { pressed: buttons(), legend: legend(), store: layerStore(), zonesOn: analysisChart.zonesOn,\n"
        "  pref: Object.assign({}, layerPref), note: note() }; }\n"
        "syncLayers(); out.boot = snap();\n"
        "toggleLayer('zones'); toggleLayer('ob'); out.ob = snap();\n"
        "toggleLayer('zones'); out.zonesOff = snap();\n"
        "toggleLayer('ob'); out.allOff = snap();\n"
        "toggleLayer('toString'); toggleLayer('__proto__'); toggleLayer('nothing'); out.unknown = snap();\n"
        "toggleLayer('zones'); turnOn(['fvg', 'structure', 'liquidity', 'killzones']); out.many = snap();\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "smc_toggles.js", script)
    off = {i: "false" for i in LAYER_IDS}
    # A fresh chart shows just the position overlay until the reader selects extra layers.
    boot = got["boot"]
    assert boot["pressed"] == off and boot["store"] == {} and boot["zonesOn"] is False
    assert boot["legend"] == {"all": False, "smc": False, **{i: False for i in LAYER_IDS}}
    assert boot["note"] == "Шинжилгээний давхарга бүгд унтраалттай"
    # On: remembered as '1', pressed, its legend line and the SMC line shown.
    ob = got["ob"]
    assert ob["pressed"] == {**off, "zones": "true", "ob": "true"} and ob["store"] == {"ob": "1", "zones": "1"}
    assert ob["legend"] == {"all": True, "smc": True, **{i: i in ("zones", "ob") for i in LAYER_IDS}}
    # «Бүс» off: remembered as '0', the zones primitive told so.
    zones_off = got["zonesOff"]
    assert zones_off["pressed"] == {**off, "ob": "true"} and zones_off["store"] == {"ob": "1", "zones": "0"}
    assert zones_off["zonesOn"] is False and zones_off["legend"]["zones"] is False
    # All off: no legend at all, the note says so.
    all_off = got["allOff"]
    assert all_off["pressed"] == off and all_off["store"] == {"ob": "0", "zones": "0"}
    assert all_off["legend"] == {"all": False, "smc": False, **{i: False for i in LAYER_IDS}}
    assert all_off["note"] == "Шинжилгээний давхарга бүгд унтраалттай"
    # A name that is not a layer changes nothing and writes nothing (own keys only).
    assert got["unknown"]["store"] == all_off["store"] and got["unknown"]["pref"] == all_off["pref"]
    many = got["many"]
    assert many["pressed"] == {**{i: "true" for i in LAYER_IDS}, "ob": "false"}
    assert many["store"] == {"ob": "0", "zones": "1", "fvg": "1", "structure": "1", "liquidity": "1", "killzones": "1"}


def test_the_choices_come_back_after_a_reload_in_node(tmp_path):
    script = smc_script({"zones": "0", "ob": "1", "killzones": "1", "fvg": "yes", "structure": "0"}) + (
        "syncLayers();\n"
        "process.stdout.write(JSON.stringify({ pref: layerPref, pressed: buttons(), legend: legend(), zonesOn: analysisChart.zonesOn }));\n"
    )
    got = run_node(tmp_path, "smc_reload.js", script)
    # '1' / '0' as kept; anything else is the layer's default (off for the new ones).
    assert got["pref"] == {"zones": False, "ob": True, "fvg": False, "structure": False, "liquidity": False, "killzones": True}
    assert got["pressed"] == {"zones": "false", "ob": "true", "fvg": "false", "structure": "false", "liquidity": "false",
                              "killzones": "true"}
    assert got["zonesOn"] is False and got["legend"]["smc"] is True and got["legend"]["killzones"] is True


def test_every_layer_draws_from_a_sample_answer_in_node(tmp_path):
    script = smc_script({"zones": "1"}) + (
        "const out = {};\n"
        "syncLayers();\n"
        f"analysisJob.data = analysisAnswer({json.dumps(smc_answer())}, '1h');\n"
        "syncAnalysisZones(); out.offBelow = drawSmc(0).log; out.offAbove = drawSmc(1).log; out.offNote = note();\n"
        "out.zorder = smcChart.primitive.paneViews().map(function (v) { return v.zOrder(); });\n"
        "const before = smcRedraws;\n"
        "turnOn(['ob', 'fvg', 'structure', 'liquidity', 'killzones']);\n"
        "out.redraws = smcRedraws - before; out.note = note();\n"
        "out.below = drawSmc(0); out.above = drawSmc(1);\n"
        "const again = smcRedraws; syncAnalysisZones(); out.noChange = smcRedraws - again;\n"
        "analysisJob.error = { kind: 'timeout' }; syncAnalysisZones(); out.staleNote = note();\n"
        "out.stale = drawSmc(0).log.filter(function (e) { return e[0] === 'fill'; }).map(function (e) { return e[6]; });\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "smc_draw.js", script)
    # Only «Бүс» was enabled: the answer's other SMC layers stay hidden.
    assert got["offBelow"] == [] and got["offAbove"] == [] and got["offNote"] == "Давхарга (M15): Бүс 3"
    assert got["zorder"] == ["bottom", "normal"]  # boxes and bands under the candles, lines and marks over them
    assert got["redraws"] >= 1 and got["noChange"] == 0
    # The note counts what each layer draws (only what was knowable by the row's as_of, of this interval).
    assert got["note"] == (
        "Давхарга (M15): Бүс 3 · Захиалгын блок (OB) 2 · Үнийн цоорхой (FVG) 2 · Бүтэц (BOS / CHoCH) 3 · "
        "Хөрвөх чадвар (Liquidity) 3, давж буцсан лаа 1 · Идэвхтэй цаг (Kill zone) 3")
    below = got["below"]["log"]
    # Kill zones: faint bands over the whole height, from the left edge of the window's first candle (logical
    # 9.5 -> 66.5 px) to the left edge of its end; the Asian one reaches past the newest candle into the next hours.
    kill = [e for e in below if e[0] == "fill" and e[1] == "rgba(207, 216, 220, 0.06)"]
    assert [e[2:6] for e in kill] == [[67, 0, 84, 400], [207, 0, 84, 400], [690, 0, 110, 400]]
    # Their names in Mongolian (never «London», «NY», «Asian» on the canvas).
    assert [(e[1], e[3], e[4], e[5], e[6]) for e in below if e[0] == "text" and e[2] == "#9fb3ad"] == [
        ("Лондон", 71, 4, "left", "top"), ("Нью-Йорк", 211, 4, "left", "top"), ("Ази", 694, 4, "left", "top")]
    # FVGs (thin, grey tints): filled from the third candle's close; the filled one faint, ending at its fill, no words.
    fvg = [e for e in below if e[0] == "fill" and e[1].startswith(("rgba(144, 164, 174", "rgba(188, 170, 164"))]
    assert fvg == [["fill", "rgba(188, 170, 164, 0.05)", 154, 136, 56, 4, 1], ["fill", "rgba(144, 164, 174, 0.14)", 504, 196, 296, 3, 1]]
    # Order blocks: never a flat fill (that is the zones' look), but hatched inside a closed outline: sky blue bullish,
    # magenta bearish; the broken one faint (hatch and outline), ending at the close that broke it, no words.
    assert [e for e in below if e[0] == "fill" and e[1].startswith(("rgba(51, 204, 255", "rgba(240, 64, 208"))] == []
    obs = [e for e in below if e[0] == "stroke" and e[1].startswith(("rgba(51, 204, 255", "rgba(240, 64, 208"))]
    assert obs == [
        # Bullish, untouched (x 322 .. the right edge 800, y 202 .. 210): the hatch, then solid edges and its left side
        # at known_at (no right side: it holds on past the chart's edge).
        ["stroke", "rgba(51, 204, 255, 0.45)", [], 1, hatch(322, 800, 202, 210)],
        ["stroke", "rgba(51, 204, 255, 0.85)", [], 1, [["M", 322, 202.5], ["L", 800, 202.5], ["M", 322, 209.5], ["L", 800, 209.5],
                                                       ["M", 322.5, 202], ["L", 322.5, 210]]],
        # Bearish, broken at candle 80 (x 385 .. 560, y 144 .. 150): faint hatch, faint dashed outline closed at the break.
        ["stroke", "rgba(240, 64, 208, 0.2)", [], 1, hatch(385, 560, 144, 150)],
        ["stroke", "rgba(240, 64, 208, 0.2)", [4, 3], 1, [["M", 385, 144.5], ["L", 560, 144.5], ["M", 385, 149.5], ["L", 560, 149.5],
                                                          ["M", 385.5, 144], ["L", 385.5, 150], ["M", 559.5, 144], ["L", 559.5, 150]]],
    ]
    assert len(obs[0][4]) == 2 * 70  # a line every 7 px across 478 + 8 px of box
    # Before they could be known: a thin dotted outline back to the candle (FVG: the middle one; OB: the last opposite one).
    assert [e[2:6] for e in below if e[0] == "outline"] == [[140.5, 136.5, 14, 3], [490.5, 196.5, 14, 2], [280.5, 202.5, 42, 7],
                                                             [350.5, 144.5, 35, 5]]
    # Open / untouched: solid edges; filled / broken: dashed.
    edges = [(e[1], e[2]) for e in below if e[0] == "stroke" and e not in (obs[0], obs[2])]
    assert edges == [("rgba(188, 170, 164, 0.55)", [4, 3]), ("rgba(144, 164, 174, 0.55)", []), ("rgba(51, 204, 255, 0.85)", []),
                     ("rgba(240, 64, 208, 0.2)", [4, 3])]
    assert [(e[1], e[2], e[3], e[4], e[5]) for e in below if e[0] == "text" and e[2] != "#9fb3ad"] == [
        ("FVG ↑", "#90a4ae", 796, 190, "right"), ("OB ↑", "#33ccff", 796, 196, "right")]
    assert got["below"]["depth"] == 0
    above = got["above"]["log"]
    strokes = [e for e in above if e[0] == "stroke"]
    # BOS / CHoCH: a short line at the broken level from the swing to the breaking candle; CHoCH dashed, BOS solid.
    assert strokes[:3] == [
        ["stroke", "#f040d0", [4, 3], 1, [["M", 140, 220.5], ["L", 245, 220.5]]],
        ["stroke", "#33ccff", [4, 3], 1, [["M", 210, 180.5], ["L", 315, 180.5]]],
        ["stroke", "#33ccff", [], 1, [["M", 420, 160.5], ["L", 525, 160.5]]],
    ]
    texts = [(e[1], e[2], e[3], e[4], e[5], e[6]) for e in above if e[0] == "text"]
    assert texts[:3] == [("CHoCH", "#f040d0", 192.5, 222.5, "center", "top"), ("CHoCH", "#33ccff", 262.5, 178.5, "center", "bottom"),
                         ("BOS", "#33ccff", 472.5, 158.5, "center", "bottom")]
    # Liquidity: dotted sand lines from known_at; the swept PDL ends at the candle that swept it (its close is
    # swept_at) with a ✕; the Asian high swept only after this answer's as_of runs on to the right edge.
    assert strokes[3:] == [
        ["stroke", "#e2c07d", [2, 3], 1, [["M", 70, 240.5], ["L", 623, 240.5]]],
        ["stroke", "#e2c07d", [], 1, [["M", 620, 237.5], ["L", 626, 243.5], ["M", 620, 243.5], ["L", 626, 237.5]]],
        ["stroke", "#e2c07d", [2, 3], 1, [["M", 140, 130.5], ["L", 800, 130.5]]],
        ["stroke", "#e2c07d", [2, 3], 1, [["M", 462, 120.5], ["L", 800, 120.5]]],
    ]
    assert texts[3:] == [("PDL", "#e2c07d", 74, 242.5, "left", "top"), ("Азийн оргил", "#e2c07d", 144, 128.5, "left", "bottom"),
                         ("BSL", "#e2c07d", 466, 118.5, "left", "bottom")]
    # The sweep (a stop hunt under the PDL that closed back above it): a small ▲ under the wick's low.
    assert [e for e in above if e[0] == "shape"] == [["shape", "#e2c07d", [["M", 619, 252], ["L", 627, 252], ["L", 623, 246], ["Z"]], 1]]
    assert got["above"]["depth"] == 0
    # An older answer (the latest request failed): drawn dimmer, and the note says so.
    assert got["staleNote"].endswith(" · хуучирсан хариу") and got["stale"] and set(got["stale"]) == {0.5}


def test_each_layer_draws_only_its_own_part_and_nothing_when_off_in_node(tmp_path):
    script = smc_script({"zones": "1"}) + (
        "const out = {};\n"
        "syncLayers();\n"
        f"analysisJob.data = analysisAnswer({json.dumps(smc_answer())}, '1h');\n"
        "syncAnalysisZones(); out.zonesOn = drawZones();\n"
        "function kinds() { const below = drawSmc(0).log; const above = drawSmc(1).log;\n"
        "  return { kill: below.filter(function (e) { return e[0] === 'fill' && e[1].indexOf('207, 216, 220') !== -1; }).length,\n"
        "    fvg: below.filter(function (e) { return e[0] === 'fill' && (e[1].indexOf('144, 164') !== -1 || e[1].indexOf('188, 170') !== -1); }).length,\n"
        "    ob: below.filter(function (e) { return e[0] === 'stroke' && e[2].length === 0 && [SMC_COLOR.bullish.hatch, SMC_COLOR.bearish.hatch,\n"
        "      SMC_COLOR.bullish.faint, SMC_COLOR.bearish.faint].indexOf(e[1]) !== -1; }).length,\n"
        "    lines: above.filter(function (e) { return e[0] === 'text' && (e[1] === 'BOS' || e[1] === 'CHoCH'); }).length,\n"
        "    pools: above.filter(function (e) { return e[0] === 'text' && ['BSL', 'SSL', 'PDH', 'PDL', 'Азийн оргил', 'Азийн ёроол'].indexOf(e[1]) !== -1; }).length,\n"
        "    sweeps: above.filter(function (e) { return e[0] === 'shape'; }).length }; }\n"
        "for (const name of ['ob', 'fvg', 'structure', 'liquidity', 'killzones']) { toggleLayer(name); out[name] = kinds(); toggleLayer(name); }\n"
        "out.none = kinds();\n"
        "toggleLayer('zones'); out.zonesOff = drawZones(); out.zonesOffNote = note(); out.zonesList = analysisChart.zones.length;\n"
        "toggleLayer('zones'); out.zonesBack = drawZones();\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "smc_each.js", script)
    nothing = {"kill": 0, "fvg": 0, "ob": 0, "lines": 0, "pools": 0, "sweeps": 0}
    assert got["ob"] == {**nothing, "ob": 2} and got["fvg"] == {**nothing, "fvg": 2}
    assert got["structure"] == {**nothing, "lines": 3} and got["liquidity"] == {**nothing, "pools": 3, "sweeps": 1}
    assert got["killzones"] == {**nothing, "kill": 3} and got["none"] == nothing
    # «Бүс»: the analysis zones as before while on (3 here); off, the zones primitive draws none, and back on again.
    assert got["zonesOn"] == 3 and got["zonesOff"] == 0 and got["zonesList"] == 0 and got["zonesBack"] == 3
    assert got["zonesOffNote"] == "Шинжилгээний давхарга бүгд унтраалттай"


def test_nothing_is_drawn_until_the_server_sends_the_layers_and_a_failure_is_never_none_in_node(tmp_path):
    script = smc_script({"zones": "1"}) + (
        "const out = {};\n"
        "syncLayers(); turnOn(['ob', 'fvg', 'structure', 'liquidity', 'killzones']);\n"
        "out.loading = note();\n"
        "analysisJob.error = { kind: 'timeout' }; syncAnalysisZones(); out.failed = note(); analysisJob.error = null;\n"
        f"analysisJob.data = analysisAnswer({json.dumps(answer())}, '1h');\n"  # today's server: no SMC fields
        "syncAnalysisZones(); out.notSent = note(); out.notSentDraw = [drawSmc(0).log, drawSmc(1).log];\n"
        f"analysisJob.data = analysisAnswer({json.dumps(smc_answer())}, '1h');\n"
        "chart.loadedTf = null; syncAnalysisZones(); out.candles = note(); out.candlesDraw = [drawSmc(0).log, drawSmc(1).log];\n"
        "chart.tf = 'M10'; chart.loadedTf = 'M10'; syncAnalysisZones(); out.m10 = note(); out.m10Kill = drawSmc(0).log.filter(function (e) { return e[0] === 'fill'; }).length;\n"
        "out.m10Above = drawSmc(1).log;\n"
        "chart.tf = 'H4'; chart.loadedTf = 'H4'; syncAnalysisZones(); out.h4 = note(); out.h4Draw = [drawSmc(0).log, drawSmc(1).log];\n"
        "chart.tf = 'D1'; chart.loadedTf = 'D1'; syncAnalysisZones(); out.d1 = note();\n"
        "chart.tf = 'M15'; chart.loadedTf = 'M15';\n"
        "const series = chart.series; chart.series = null; syncAnalysisZones(); out.noChart = note(); chart.series = series;\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "smc_states.js", script)
    assert got["loading"] == "Давхарга: шинжилгээ ачаалж байна"
    assert got["failed"] == "Давхарга: шинжилгээг авч чадсангүй"  # never «0» or «алга» after a failure
    # The server does not send the SMC fields yet: nothing drawn, said once for every such layer.
    assert got["notSent"] == ("Давхарга (M15): Бүс 3 · Захиалгын блок (OB), Үнийн цоорхой (FVG), Бүтэц (BOS / CHoCH), "
                              "Хөрвөх чадвар (Liquidity), Идэвхтэй цаг (Kill zone): серверээс ирээгүй")
    assert got["notSentDraw"] == [[], []]
    assert got["candles"] == "Давхарга: лаа ачаалж байна" and got["candlesDraw"] == [[], []]
    # An interval the server does not analyse: no row layer; the kill zones (a timetable) still on an interval up to H1.
    assert got["m10"] == ("Давхарга (M10): Бүс, Захиалгын блок (OB), Үнийн цоорхой (FVG), Бүтэц (BOS / CHoCH), "
                          "Хөрвөх чадвар (Liquidity): M10 интервалд шинжилгээ алга (M1, M5, M15, M30, H1, H4, D1 дээр л) · "
                          "Идэвхтэй цаг (Kill zone) 3")
    assert got["m10Kill"] == 3 and got["m10Above"] == []
    # Longer than H1: no kill zone (a 3-hour window is less than a candle); this row has no SMC fields yet.
    assert got["h4"] == ("Давхарга (H4): Бүс 0 · Захиалгын блок (OB), Үнийн цоорхой (FVG), Бүтэц (BOS / CHoCH), "
                         "Хөрвөх чадвар (Liquidity): серверээс ирээгүй · Идэвхтэй цаг (Kill zone): H1-ээс урт интервалд зурахгүй")
    assert got["h4Draw"] == [[], []]
    assert got["d1"] == ("Давхарга (D1): Бүс, Захиалгын блок (OB), Үнийн цоорхой (FVG), Бүтэц (BOS / CHoCH), "
                         "Хөрвөх чадвар (Liquidity): D1 дээр шинжилгээ тооцоогүй · "
                         "Идэвхтэй цаг (Kill zone): H1-ээс урт интервалд зурахгүй")
    assert got["noChart"] == "Давхарга: график ачаалагдсангүй"


def test_a_wrong_shape_costs_only_that_part_and_a_canvas_failure_never_reaches_the_chart_in_node(tmp_path):
    bad = {"order_blocks": "x", "fvgs": None,
           "breaks": [None, 3, "a", {}, {"kind": "bos", "direction": "up", "level": 1, "time": t(5), "known_at": t(6)}],
           "liquidity": [{"side": "buy"}, {"side": "buy", "price": 4240.0, "kind": "round_number", "known_at": t(5)}],
           "sweeps": [{"side": "sell", "level": 4180.0, "extreme": 4180.0, "time": t(5), "known_at": t(6)}]}
    script = smc_script({"zones": "1"}) + (
        "const out = {};\n"
        "syncLayers(); turnOn(['ob', 'fvg', 'structure', 'liquidity', 'killzones']);\n"
        f"analysisJob.data = analysisAnswer({json.dumps(smc_answer(smc=bad, kill_zones='soon'))}, '1h');\n"
        "syncAnalysisZones(); out.bad = note(); out.badDraw = [drawSmc(0).log, drawSmc(1).log];\n"
        f"analysisJob.data = analysisAnswer({json.dumps(smc_answer(smc=[], kill_zones=[None, {'name': 'london'}]))}, '1h');\n"
        "syncAnalysisZones(); out.list = note();\n"
        f"analysisJob.data = analysisAnswer({json.dumps(smc_answer())}, '1h');\n"
        "syncAnalysisZones();\n"
        "const lost = [drawSmc(0, true), drawSmc(1, true)]; out.lost = lost.map(function (d) { return [d.log.length, d.depth]; });\n"
        "out.after = drawSmc(0).log.length > 0;\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "smc_bad.js", script)
    assert got["bad"] == ("Давхарга (M15): Бүс 3 · Захиалгын блок (OB), Үнийн цоорхой (FVG), Идэвхтэй цаг (Kill zone): "
                          "серверээс ирээгүй · Бүтэц (BOS / CHoCH) 0 · Хөрвөх чадвар (Liquidity) 0, давж буцсан лаа 0")
    assert got["badDraw"] == [[], []]
    assert got["list"] == ("Давхарга (M15): Бүс 3 · Захиалгын блок (OB), Үнийн цоорхой (FVG), Бүтэц (BOS / CHoCH), "
                           "Хөрвөх чадвар (Liquidity): серверээс ирээгүй · Идэвхтэй цаг (Kill zone) 0")
    # A canvas that fails mid-frame: no exception reaches the chart and the canvas state is restored.
    assert all(depth == 0 for _, depth in got["lost"]) and got["after"] is True


def test_moments_in_a_closed_market_hole_are_placed_between_candles_as_the_library_allows_in_node(tmp_path):
    # Lightweight Charts v5 places whole logical indexes only: logicalToCoordinate(10.5) is 0 (seen in the real
    # library, 2026-12-08). The stand-in scale does the same here, so a slot's edge or a moment in a hole (the
    # weekend) must be put between two whole places by the page itself: kill zones, order blocks and the zones.
    hole = smc_answer(
        smc={**SMC, "order_blocks": [{"direction": "bullish", "low": 4180.0, "high": 4183.0, "candle_time": t(8),
                                      "known_at": t(12), "state": "untouched", "state_at": None, "reason_mn": ""}]},
        kill_zones=[{"name": "london", "start": t(12), "end": t(18)}, {"name": "new_york", "start": t(5), "end": t(25)}])
    m15 = next(r for r in hole["timeframes"] if r["tf"] == "M15")
    m15["zones"] = [zone("bullish", 4195.0, 4199.0, 9), zone("bearish", 4225.0, 4228.0, 2, "broken", 15)]
    script = smc_script({"zones": "1"}) + (
        "chart.api = { timeScale: function () { return { logicalToCoordinate: function (l) { return Number.isInteger(l) ? l * 7 : 0; } }; } };\n"
        "chart.bars = []; chart.index = new Map();\n"
        "[0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30].forEach(function (i, at) {\n"
        "  chart.bars.push({ time: T0 + i * 900, closed: true }); chart.index.set(T0 + i * 900, at); });\n"
        "syncLayers(); toggleLayer('ob'); toggleLayer('killzones');\n"
        f"analysisJob.data = analysisAnswer({json.dumps(hole)}, '1h');\n"
        "syncAnalysisZones();\n"
        "function fills(log) { return log.filter(function (e) { return e[0] === 'fill'; }); }\n"
        "const below = drawSmc(0).log;\n"
        "process.stdout.write(JSON.stringify({ note: note(), smc: fills(below), zones: fills(draw()),\n"
        "  ob: below.filter(function (e) { return e[0] === 'stroke'; }) }));\n"
    )
    got = run_node(tmp_path, "smc_hole.js", script)
    assert got["note"] == "Давхарга (M15): Бүс 2 · Захиалгын блок (OB) 1 · Идэвхтэй цаг (Kill zone) 2"
    # The London window falls in the hole (no candle): no band. New York spans it: from candle 5's left edge (4.5 ->
    # 31.5 px) to the left edge of t(25), the 17th candle loaded (15.5 -> 108.5 px). The order block known at t(12)
    # (in the hole) is hatched and outlined from the hole's edge (10.5 -> 73.5 px), never from the chart's left edge.
    assert got["smc"] == [["fill", "rgba(207, 216, 220, 0.06)", 32, 0, 77, 400, 1]]
    assert got["ob"] == [
        ["stroke", "rgba(51, 204, 255, 0.45)", [], 1, hatch(74, 800, 234, 240)],
        ["stroke", "rgba(51, 204, 255, 0.85)", [], 1, [["M", 74, 234.5], ["L", 800, 234.5], ["M", 74, 239.5], ["L", 800, 239.5],
                                                       ["M", 74.5, 234], ["L", 74.5, 240]]],
    ]
    # The analysis zones alike: one known in the hole starts at its edge; one broken in the hole ends there (before
    # the fix it started at x 0, or was not drawn at all).
    assert got["zones"] == [["fill", "rgba(244, 119, 135, 0.06)", 35, 144, 39, 6, 1],
                            ["fill", "rgba(50, 200, 172, 0.14)", 74, 202, 726, 8, 1]]


def test_kill_zone_edges_inside_a_candle_are_placed_by_their_share_of_the_slot_on_m45_in_node(tmp_path):
    # M45 is the one interval up to H1 whose step does not divide the hour, so a kill zone's whole-hour edge can fall
    # inside a candle (01:00 in the 00:45 candle). Before the fix the band snapped to the next candle's left edge: up
    # to 30 min late at the start and 15 min late at the end. The windows are core.smc's own for that day (New York
    # winter time): Asian 01:00-05:00, London 07:00-10:00, New York 12:00-15:00 UTC.
    day = T0 - 8 * 3600  # 2026-11-20 00:00 UTC
    kill = [k.to_dict() for k in core_smc.kill_zones(day, day + 86400)]
    assert [((k["start"] - day) / 3600, (k["end"] - day) / 3600) for k in kill] == [(1, 5), (7, 10), (12, 15)]
    m45 = 2700
    script = smc_script({"zones": "1"}) + (
        # The library's integer-only scale (a fraction gives 0), 20 px a slot; 32 M45 candles from 00:00 UTC.
        "chart.api = { timeScale: function () { return { logicalToCoordinate: function (l) { return Number.isInteger(l) ? l * 20 : 0; } }; } };\n"
        "chart.bars = []; chart.index = new Map();\n"
        f"for (let i = 0; i < 32; i += 1) {{ chart.bars.push({{ time: {day} + i * {m45}, closed: true }}); chart.index.set({day} + i * {m45}, i); }}\n"
        "chart.tf = 'M45'; chart.loadedTf = 'M45';\n"
        "syncLayers(); toggleLayer('zones'); toggleLayer('killzones');\n"
        f"analysisJob.data = analysisAnswer({json.dumps(smc_answer(kill_zones=kill))}, '1h');\n"
        "syncAnalysisZones();\n"
        "const log = drawSmc(0).log;\n"
        "process.stdout.write(JSON.stringify({ note: note(), bands: log.filter(function (e) { return e[0] === 'fill'; }),\n"
        "  words: log.filter(function (e) { return e[0] === 'text'; }).map(function (e) { return [e[1], e[3]]; }) }));\n"
    )
    got = run_node(tmp_path, "smc_m45.js", script)
    assert got["note"] == "Давхарга (M45): Идэвхтэй цаг (Kill zone) 3"

    def x(at: int) -> float:
        """Candle i's slot is logical i - 0.5 .. i + 0.5 for [open, open + step): a moment by its share of the slot."""
        return ((at - day) / m45 - 0.5) * 20

    want = [[round(x(k["start"])), round(x(k["end"])) - round(x(k["start"]))] for k in kill]
    assert want == [[17, 106], [177, 80], [310, 80]]  # Asian 16.7-123.3 px, London 176.7-256.7, NY 310-390 (on the grid)
    assert [[e[2], e[4]] for e in got["bands"]] == want
    assert all(e[1] == "rgba(207, 216, 220, 0.06)" and e[3] == 0 and e[5] == 400 for e in got["bands"])
    assert got["words"] == [["Ази", 21], ["Лондон", 181], ["Нью-Йорк", 314]]


def test_the_page_keeps_the_whole_kill_zone_timetable_the_answer_sends_in_node(tmp_path):
    # The service sends 63 days back to 2 days ahead (the H1 chart's 1,500 candles): about 141 zones. The page keeps
    # them all (an earlier cap of 60 dropped everything older than about 26 days on H1 and M30).
    day = T0 - 8 * 3600
    kill = [k.to_dict() for k in core_smc.kill_zones(day - 63 * 86400, day + 2 * 86400)]
    assert 120 < len(kill) <= 240
    script = smc_script({"zones": "1"}) + (
        "chart.tf = 'H1'; chart.loadedTf = 'H1';\n"
        "syncLayers(); toggleLayer('zones'); toggleLayer('killzones');\n"
        f"analysisJob.data = analysisAnswer({json.dumps(smc_answer(kill_zones=kill))}, '1h');\n"
        "syncAnalysisZones();\n"
        "process.stdout.write(JSON.stringify({ note: note(), kept: smcChart.items.kill.length }));\n"
    )
    got = run_node(tmp_path, "smc_kill_all.js", script)
    assert got["kept"] == len(kill)
    assert got["note"] == f"Давхарга (H1): Идэвхтэй цаг (Kill zone) {len(kill)}"


def test_a_row_click_says_when_the_zones_layer_is_off_and_follows_the_toggle_in_node(tmp_path):
    script = smc_script({"zones": "1"}) + (
        "const out = {};\n"
        "syncLayers();\n"
        f"analysisJob.data = analysisAnswer({json.dumps(answer())}, '1h');\n"
        "renderAnalysis(); toggleLayer('zones');\n"
        "pickAnalysisRow('M15'); out.off = [analysisJob.message, $('analysis-msg').textContent, analysisChart.levels, drawZones()];\n"
        "toggleLayer('zones'); out.on = [analysisJob.message, $('analysis-msg').textContent, analysisChart.levels, drawZones()];\n"
        "toggleLayer('zones'); out.offAgain = [analysisJob.message, analysisChart.levels];\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "smc_row.js", script)
    off_text = "График M15 дээр: ойрын бүс байгаа ч «Бүс» давхарга унтраалттай тул зурагдаагүй."
    # Off: the row's message never claims a highlight that is not drawn, and hidden zones do not stretch the price range.
    assert got["off"] == [off_text, off_text, None, 0]
    on_text = "График M15 дээр: ойрын дэмжлэг, эсэргүүцлийг тодруулав."
    assert got["on"][0] == on_text and got["on"][1] == on_text
    assert got["on"][2] == {"min": 4190.2, "max": 4218.9} and got["on"][3] == 3
    assert got["offAgain"] == [off_text, None]


def test_a_failing_step_of_the_zones_sync_never_leaves_the_old_intervals_layers_in_node(tmp_path):
    # The layers follow syncAnalysisZones (afterSync). Before the fix a throw earlier in it (the row highlight, its
    # message, the levels) skipped them, and the old interval's items were drawn at the new interval's places.
    script = smc_script({"zones": "1"}) + (
        "const out = {};\n"
        "const caught = [];\n"
        "syncLayers(); turnOn(['ob', 'structure']);\n"
        f"analysisJob.data = analysisAnswer({json.dumps(smc_answer())}, '1h');\n"
        "renderAnalysis(); pickAnalysisRow('M15');\n"
        "out.before = [note(), smcChart.items.ob.length, smcChart.items.breaks.length, Boolean(analysisChart.highlight)];\n"
        # 1. The page's own safe() (it catches): a throwing highlight costs the highlight only; the zones and the
        #    layers both follow the switch to H4 (this answer's H4 row has no zones and no SMC fields).
        "safe = function (fn) { try { fn(); } catch (error) { caught.push(error.message); } };\n"
        "analysisHighlight = function () { throw new Error('highlight lost'); };\n"
        "chart.tf = 'H4'; chart.loadedTf = 'H4';\n"
        "safe(syncAnalysisZones);\n"
        "out.h4 = [note(), analysisChart.zones.length, smcChart.items.ob.length, smcChart.items.breaks.length, drawSmc(0).log, drawSmc(1).log,\n"
        "  drawZones(), caught.slice()];\n"
        # 2. A throw in the zones' own part (here a zone check): the error still reaches the caller, and the layers
        #    follow the switch back to M15 all the same.
        "zoneOk = function () { throw new Error('zones lost'); };\n"
        "chart.tf = 'M15'; chart.loadedTf = 'M15';\n"
        "safe(syncAnalysisZones);\n"
        "out.m15 = [note(), smcChart.items.ob.length, smcChart.items.breaks.length, caught.slice(1)];\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "smc_sync_fail.js", script)
    assert got["before"] == ["Давхарга (M15): Бүс 3 · Захиалгын блок (OB) 2 · Бүтэц (BOS / CHoCH) 3", 2, 3, True]
    assert got["h4"] == ["Давхарга (H4): Бүс 0 · Захиалгын блок (OB), Бүтэц (BOS / CHoCH): серверээс ирээгүй", 0, 0, 0, [], [], 0,
                         ["highlight lost"]]
    assert got["m15"][1:] == [2, 3, ["highlight lost", "zones lost"]]  # the highlight still fails (caught), then the zones
    assert got["m15"][0].startswith("Давхарга (M15): ") and "Захиалгын блок (OB) 2 · Бүтэц (BOS / CHoCH) 3" in got["m15"][0]


def test_the_wiring_follows_the_panels_answer_and_never_asks_or_touches_the_signal():
    init = js_part("initChart")
    assert "safe(initSmcLayers);" in init and init.index("safe(initAnalysisZones);") < init.index("safe(initSmcLayers);")
    # The volume bars and the EMA lines keep their places, before the zones (the overlays' order is unchanged).
    assert init.index("initVolume(LWC);") < init.index("initEmaSeries(LWC);") < init.index("safe(initAnalysisZones);")
    assert "safe(syncLayers);" in js_part("initPanels") and "safe(syncEma);" in js_part("initPanels")
    assert "on('chart-layers', 'click', function (event) {" in APP and "toggleLayer(button.getAttribute('data-layer'));" in APP
    assert "on('ema-toggle', 'click', toggleEma);" in APP and "on('week-toggle', 'click', toggleWeek);" in APP
    assert "layer: 'tradepilot.chart.layer.'," in APP
    assert "writeStore(STORE.layer + name, layerPref[name] ? '1' : '0');" in js_part("toggleLayer")
    # The layers follow every zones sync (a new answer, a load, an interval switch, a row click): one hook, no new request.
    sync = js_part("syncAnalysisZones")
    assert "Array.isArray(row.zones) && analysisChart.zonesOn" in sync
    # In a finally: a step that fails above never leaves the old interval's layers at the new interval's places.
    assert sync.index("    try {\n") < sync.index("    } finally {\n") < sync.index(
        "      if (analysisChart.afterSync) {\n        safe(analysisChart.afterSync);")
    assert "analysisChart.afterSync = syncSmcLayers;" in js_part("syncLayers")
    assert "zonesOn: false," in js_part("analysisChart") and "afterSync: null," in js_part("analysisChart")
    assert "analysisChart.zonesOn ? hot : null" in js_part("updateAnalysisLevels")
    # The primitive draws on the canvas only and never throws into the chart; the canvas state is always restored.
    assert "chart.series.attachPrimitive(smcChart.primitive);" in js_part("initSmcLayers")
    draw = js_part("drawSmcLayers")
    assert "try {" in draw and "} catch (error) {" in draw and "} finally {\n          ctx.restore();" in draw
    # Nothing here asks the server, sends a signal or a notification, sets a style or writes HTML.
    for name in SMC_PARTS:
        body = js_part(name)
        for banned in ("innerHTML", "insertAdjacentHTML", ".style", "notify", "pushNotice", "beep(", "state.snap", "state.tick",
                       "card.side", "fetch(", "getJSON(", "EventSource", "openChartStream", "loadCandles", "pickTimeframe",
                       "chart.tf =", "createPriceLine", "Forecast", "forecast", "syncEma", "emaPref", "journal"):
            assert banned not in body, (name, banned)
    assert not re.search(r"[сС]игнал", "".join(js_part(name) for name in SMC_PARTS))
    # The analysis tests can run their parts independently of the layer controls.
    assert "syncAnalysisZones" in ANALYSIS_PARTS and "analysisChart" in ANALYSIS_PARTS


def test_the_layer_colours_are_their_own_and_readable():
    smc = js_part("SMC_COLOR").lower()
    ours = set(re.findall(r"#[0-9a-f]{6}", smc)) | set(re.findall(r"rgba\((\d+, \d+, \d+)", smc))
    taken = ""
    for name in ("COLOR", "renderWeekPlot", "EMA_COLOR", "ZONE_COLOR"):
        taken += js_part(name).lower()
    others = set(re.findall(r"#[0-9a-f]{6}", taken)) | set(re.findall(r"rgba?\((\d+, \d+, \d+)", taken))
    # Apart from the candles (teal / rose), the zones, the week's pink path, EMA red / blue, the gold accent, the blue
    # focus lines, the entry zone's white and the swing lines' amber and orange (all in COLOR), and the CSS rose (--red).
    assert ours and not ours & others, ours & others
    for value in ("#ff9b9d", "255, 155, 157", "#a68aff", "#ffa0dd", "#e53935", "#4d7cff", "#8fb0ff", "#fbbf24", "#fb923c",
                  "#f0d4a4", "240, 212, 164"):
        assert value not in smc, value
    # The stylesheet's keys use the canvas colours.
    root = CSS[CSS.index(":root {"):CSS.index("\n}\n", CSS.index(":root {"))]
    for var, value in (("--smc-bull", "#33ccff"), ("--smc-bear", "#f040d0"), ("--smc-fvg-bull", "#90a4ae"),
                       ("--smc-fvg-bear", "#bcaaa4"), ("--smc-liquidity", "#e2c07d")):
        assert f"  {var}: {value};" in root and value in smc, var
    # Every word drawn on the canvas stays readable on the page background and the card.
    for text in ("#33ccff", "#f040d0", "#90a4ae", "#bcaaa4", "#e2c07d", "#9fb3ad"):
        assert contrast(text, BG) >= 4.5 and contrast(text, "#1c140b") >= 4.0, text  # --bg and --panel


def test_order_blocks_and_breaks_look_apart_from_the_zones_candles_and_other_lines_not_only_by_their_strings():
    # A different string can still look the same (the first colours were 4.5 apart from the zones in CIEDE2000, as
    # drawn). So: at least 15 apart as drawn over the page background, alpha included. The measure itself first, on
    # published pairs (Sharma, Wu and Dalal 2005).
    for lab1, lab2, want in (((50.0, 2.6772, -79.7751), (50.0, 0.0, -82.7485), 2.0425),
                             ((50.0, 2.49, -0.001), (50.0, -2.49, 0.0011), 7.2195),
                             ((50.0, 2.5, 0.0), (73.0, 25.0, -18.0), 27.1492),
                             ((22.7233, 20.0904, -46.6940), (23.0331, 14.9730, -42.5619), 2.0373)):
        assert abs(delta_e_lab(lab1, lab2) - want) < 1e-3

    def parts(name: str) -> dict:
        """A colour table of app.js: {key: colour} and {group: {key: colour}} for its nested groups."""
        body = js_part(name)
        out: dict = {k: v for k, v in re.findall(r"^    (\w+): '([^']+)'", body, re.M)}
        for group, inner in re.findall(r"^    (\w+): \{\n(.*?)\n    \}", body, re.M | re.S):
            out[group] = dict(re.findall(r"(\w+): '([^']+)'", inner))
        return out

    smc, color, zone, ema = (parts(n) for n in ("SMC_COLOR", "COLOR", "ZONE_COLOR", "EMA_COLOR"))
    week_path = re.search(r"const style = \{stroke: '(#[0-9a-f]{6})'", js_part("renderWeekPlot")).group(1)  # type: ignore[union-attr]
    assert set(smc["bullish"]) == set(smc["bearish"]) == {"hatch", "faint", "line", "text"}
    # Solid colours a bullish / bearish mark (an OB's words, a BOS / CHoCH line and label) could be taken for.
    solid = {"up candle": color["up"], "down candle": color["down"], "zone words ↑": zone["bullish"]["text"],
             "zone words ↓": zone["bearish"]["text"], "EMA 50": ema["fast"], "EMA 100": ema["slow"],
             "week path": week_path, "accent": color["accent"], "history": color["history"],
             "amber": color["warn"].lower(), "orange": color["invalidate"].lower(),
             "entry zone": color["zone"], "CSS rose": "#ff9b9d", "FVG ↑": smc["fvgBullish"]["text"], "FVG ↓": smc["fvgBearish"]["text"],
             "liquidity": smc["liquidity"]}
    # What an order block's outline could be taken for: the zones' edges, the history TP / SL lines, the candles.
    edges = {"zone edge ↑": zone["bullish"]["line"], "zone edge ↓": zone["bearish"]["line"], "history TP": color["historyTp"],
             "history SL": color["historySl"], "up candle": color["up"], "down candle": color["down"],
             "history focus line": color["history"]}
    # ... and its hatch: the zones' fills (plain, picked, broken) and the forming candles' bodies.
    fills = {f"zone {side} {kind}": zone[side][kind] for side in ("bullish", "bearish") for kind in ("fill", "hot", "faint")}
    fills.update({"forming up": color["upSoft"], "forming down": color["downSoft"]})
    near = []
    for side in ("bullish", "bearish"):
        ours = smc[side]
        for what, mine, theirs in (("text", ours["text"], solid), ("line", ours["line"], edges), ("hatch", ours["hatch"], fills)):
            for name, other in theirs.items():
                d = delta_e(drawn(mine), drawn(other))
                if d < 15:
                    near.append((side, what, name, round(d, 1)))
    assert near == [], near
    assert delta_e(drawn(smc["bullish"]["text"]), drawn(smc["bearish"]["text"])) >= 15
    # The sand of the liquidity lines stays apart from the warm greys of the newest close's price line and the chart's
    # words (closer since the gold glass of 2026-12-17: 12.8 and 14.5).
    for grey in (color["muted"], color["dim"]):
        assert delta_e(drawn(smc["liquidity"]), drawn(grey)) >= 10, grey
    # The page's key for an order block is hatched too (as on the canvas), never the zones' flat fill.
    ob_key = CSS[CSS.index("\n.swatch-layer-ob {"):CSS.index("\n}\n", CSS.index("\n.swatch-layer-ob {"))]
    assert ob_key.count("repeating-linear-gradient(135deg") == 2 and "border: 1px solid var(--smc-bull);" in ob_key
    for swatch in (".swatch-layer-zones", ".swatch-layer-ob", ".swatch-layer-fvg", ".swatch-layer-structure {",
                   ".swatch-layer-liquidity {", ".swatch-layer-killzones {", ".layer-legend {", ".layer-legend-key {"):
        assert swatch in CSS, swatch
