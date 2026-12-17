"""«EMA 50 / 100» on the chart (2026-12-07, the owner's idea from his MT5 chart): a view-only overlay.

Two exponential moving averages of the close over the candles of whatever interval is on screen, EMA 50 red and
EMA 100 blue, computed in the page from the candles already loaded. The page's sum must be the engine's
(backend/app/core/indicators.ema: alpha = 2 / (period + 1), seeded with the FIRST close, no value for the first
period - 1 candles), so these tests run the real app.js functions in node and compare them with a plain reference
loop and with the engine itself. The overlay never touches the signal rule: no request, no signal code.
"""

from __future__ import annotations

import json
import math
import re

import pandas as pd

from backend.app.core import indicators
from backend.tests.test_page_text import APP, CSS, FAKE_DOM, PAGE, TREE, js_part, js_parts, run_node

EMA_PARTS = ("EMA_FAST", "EMA_SLOW", "EMA_MIN_BARS", "EMA_COLOR", "emaPref", "toggleEma", "initEmaSeries", "emaValues", "emaPoints",
             "putEmaLine", "emaView", "emaWords", "drawEmaSeries", "clearEmaSeries", "syncEma")
T0 = 1800000000
SHIFT = 8 * 3600


def reference_ema(closes: list[float], period: int) -> list[float | None]:
    """The plain sum, written apart from the page's: seed = the first close, then value += alpha * (close - value)."""
    alpha = 2 / (period + 1)
    out: list[float | None] = []
    value = 0.0
    for i, close in enumerate(closes):
        value = close if i == 0 else value + alpha * (close - value)
        out.append(value if i >= period - 1 else None)
    return out


def contrast(a: str, b: str) -> float:
    """WCAG contrast ratio of two #rrggbb colours."""

    def lum(h: str) -> float:
        c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        c = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]

    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def engine_ema(closes: list[float], period: int) -> list[float | None]:
    return [None if math.isnan(v) else float(v) for v in indicators.ema(pd.Series(closes), period)]


def assert_same(got: list[float | None], want: list[float | None], tol: float = 1e-9) -> None:
    assert len(got) == len(want)
    for i, (a, b) in enumerate(zip(got, want)):
        if b is None:
            assert a is None, (i, a)
        else:
            assert a is not None and abs(a - b) <= tol, (i, a, b)


def fixed_closes(count: int) -> list[float]:
    """A fixed, wavy XAUUSD-like series (rises, falls, crosses): the same on every run."""
    return [round(4200 + 30 * math.sin(i / 9) + 12 * math.cos(i / 23) + 0.15 * i, 2) for i in range(count)]


def test_the_page_ema_matches_a_plain_reference_and_the_engine_in_node(tmp_path):
    closes = fixed_closes(260)
    cases = [[closes, 1], [closes, 3], [closes, 50], [closes, 100], [[1, 2, 3, 4, 5], 3], [closes[:40], 50],
             [closes[:99], 100], [closes[:100], 100], [[], 50], [[7.5] * 30, 10]]
    script = (
        js_part("emaValues")
        + "const cases = " + json.dumps(cases) + ";\n"
        + "process.stdout.write(JSON.stringify(cases.map(function (c) { return emaValues(c[0], c[1]); })));\n"
    )
    got = run_node(tmp_path, "ema_values.js", script)
    for (series, period), page in zip(cases, got):
        assert_same(page, reference_ema(series, period))
        assert_same(page, engine_ema(series, period))  # the page and the engine agree
    # The seed is the first close, as in indicators.ema (1 -> 1.5 -> 2.25 -> 3.125 -> 4.0625), not the SMA of the
    # first N closes (that would start at 2.0): the first value shown is the period-th one.
    assert got[4] == [None, None, 2.25, 3.125, 4.0625]
    assert got[5] == [None] * 40  # fewer closes than the period: no value at all
    assert got[6] == [None] * 99 and got[7][:99] == [None] * 99 and got[7][99] is not None
    assert got[8] == [] and got[9][9:] == [7.5] * 21
    assert got[0] == closes  # period 1 is the series itself


def ema_script(preset: str | None = None) -> str:
    """The real «EMA 50 / 100» code of app.js over a stand-in chart whose two line series log what they are given."""
    memory = {} if preset is None else {"tradepilot.chart.ema": preset}
    return (
        FAKE_DOM
        + "const memory = " + json.dumps(memory) + ";\n"
        "function readStore(key) { return Object.prototype.hasOwnProperty.call(memory, key) ? memory[key] : null; }\n"
        "function writeStore(key, value) { memory[key] = String(value); }\n"
        "const STORE = { ema: 'tradepilot.chart.ema' };\n"
        "function setText(node, text) { if (node && node.textContent !== text) { node.textContent = text; } }\n"
        "function show(node, on) { if (node && node.hidden === on) { node.hidden = !on; } }\n"
        f"const T0 = {T0};\n"
        f"const chart = {{ api: null, series: {{}}, ema: null, tf: 'M15', loadedTf: 'M15', bars: [], shift: {SHIFT} }};\n"
        "function toChartTime(seconds) { return seconds + chart.shift; }\n"
        "function fakeSeries(opts) {\n"
        "  return { opts: opts, data: [], log: [],\n"
        "    setData(points) { this.log.push(['set', points.length]); this.data = points.map(function (p) { return { time: p.time, value: p.value }; }); },\n"
        "    update(p) {\n"
        "      const last = this.data[this.data.length - 1];\n"
        "      if (last && p.time < last.time) { throw new Error('older than the newest point'); }\n"
        "      if (last && p.time === last.time) { this.data[this.data.length - 1] = { time: p.time, value: p.value }; }\n"
        "      else { this.data.push({ time: p.time, value: p.value }); }\n"
        "      this.log.push(['update', p.time]);\n"
        "    } };\n"
        "}\n"
        "const added = [];\n"
        "const LWC = { LineSeries: 'LineSeries', LineStyle: { Solid: 0, Dashed: 2 } };\n"
        "chart.api = { addSeries(kind, opts) { added.push({ kind: kind, color: opts.color, width: opts.lineWidth, style: opts.lineStyle,\n"
        "  priceLine: opts.priceLineVisible, lastValue: opts.lastValueVisible, dot: opts.crosshairMarkerVisible,\n"
        "  scale: opts.autoscaleInfoProvider() }); return fakeSeries(opts); } };\n"
        + js_parts(*EMA_PARTS)
        + "$('ema-legend').hidden = true; // as in the page\n"
    )


def test_the_toggle_draws_follows_the_forming_candle_and_hides_below_101_candles_in_node(tmp_path):
    closes = fixed_closes(151)
    script = ema_script() + (
        "initEmaSeries(LWC);\n"
        "const closes = " + json.dumps(closes) + ";\n"
        "function bar(i, close, closed, step) { return { time: T0 + i * (step || 900), open: close, high: close + 1, low: close - 1,\n"
        "  close: close, volume: 1, closed: closed !== false }; }\n"
        "for (let i = 0; i < 150; i += 1) { chart.bars.push(bar(i, closes[i], i < 149)); }\n"
        "const out = [];\n"
        "function snap(label, values) {\n"
        "  const row = { label: label, on: emaPref.on, pressed: $('ema-toggle').getAttribute('aria-pressed'), note: $('ema-note').textContent,\n"
        "    legend: !$('ema-legend').hidden, store: readStore(STORE.ema) };\n"
        "  for (const name of ['fast', 'slow']) {\n"
        "    const s = chart.ema[name];\n"
        "    row[name] = { n: s.data.length, log: s.log.splice(0), first: s.data.length ? s.data[0].time : null };\n"
        "    if (values) { row[name].values = s.data.map(function (p) { return p.value; }); }\n"
        "  }\n"
        "  if (values) { row.closes = chart.bars.map(function (b) { return b.close; }); }\n"
        "  out.push(row);\n"
        "}\n"
        "syncEma(); snap('boot');\n"
        "toggleEma(); snap('on', true);\n"
        "chart.bars[149].close += 1.5; syncEma(); snap('forming moves', true);\n"
        "chart.bars[149].close += 0.25; chart.bars[149].closed = true; chart.bars.push(bar(150, closes[150], false));\n"
        "syncEma(); snap('closed and the next one opened', true);\n"
        "syncEma(); snap('nothing moved');\n"
        "chart.bars[120].close += 2; syncEma(); snap('older final values', true);\n"
        "chart.tf = 'H4'; chart.loadedTf = null; chart.bars = []; syncEma(); snap('interval switch');\n"
        "chart.loadedTf = 'H4'; for (let i = 0; i < 99; i += 1) { chart.bars.push(bar(i, closes[i], true, 14400)); }\n"
        "syncEma(); snap('99 candles');\n"
        "chart.bars.push(bar(99, closes[99], true, 14400)); syncEma(); snap('100 candles');\n"
        "chart.bars.push(bar(100, closes[100], false, 14400)); syncEma(); snap('101 candles', true);\n"
        "chart.shift = 9 * 3600; syncEma(); snap('another display zone');\n"
        "const kept = chart.ema; chart.ema = null; syncEma(); out.push(['no chart', $('ema-note').textContent, $('ema-legend').hidden]);\n"
        "chart.ema = kept;\n"
        "toggleEma(); snap('off');\n"
        "process.stdout.write(JSON.stringify({ out: out, added: added }));\n"
    )
    got = run_node(tmp_path, "ema_toggle.js", script)
    steps = {row["label"]: row for row in got["out"] if isinstance(row, dict)}

    def check_values(row: dict) -> None:
        for name, period in (("fast", 50), ("slow", 100)):
            want = reference_ema(row["closes"], period)[period - 1:]
            assert_same(row[name]["values"], want)
            assert_same(row[name]["values"], engine_ema(row["closes"], period)[period - 1:])

    # Off by default: nothing drawn, the note says hidden, no legend line.
    boot = steps["boot"]
    assert boot["on"] is False and boot["pressed"] == "false" and boot["store"] is None
    assert boot["note"] == "EMA 50 / 100 нуугдсан" and boot["legend"] is False
    assert boot["fast"] == {"n": 0, "log": [], "first": None} and boot["slow"] == {"n": 0, "log": [], "first": None}
    # On: remembered, both lines drawn once with setData, from the 50th / 100th candle, at the chart's times.
    on = steps["on"]
    assert on["on"] is True and on["pressed"] == "true" and on["store"] == "1" and on["legend"] is True
    assert on["note"] == "EMA 50 / 100 · M15 лааны хаалтаар"
    assert on["fast"]["log"] == [["set", 101]] and on["slow"]["log"] == [["set", 51]]
    assert on["fast"]["first"] == T0 + 49 * 900 + SHIFT and on["slow"]["first"] == T0 + 99 * 900 + SHIFT
    check_values(on)
    # The forming candle moves: only its point is updated, every older point stays.
    t149, t150 = T0 + 149 * 900 + SHIFT, T0 + 150 * 900 + SHIFT
    moved = steps["forming moves"]
    assert moved["fast"]["log"] == [["update", t149]] and moved["slow"]["log"] == [["update", t149]]
    check_values(moved)
    # It closes (its final close differs) and the next one opens: two updates, the second one adds a point.
    nxt = steps["closed and the next one opened"]
    assert nxt["fast"]["log"] == [["update", t149], ["update", t150]] and nxt["slow"]["log"] == nxt["fast"]["log"]
    assert nxt["fast"]["n"] == 102 and nxt["slow"]["n"] == 52
    check_values(nxt)
    assert steps["nothing moved"]["fast"]["log"] == [] and steps["nothing moved"]["slow"]["log"] == []
    # An older candle got final values: every later EMA point changes, so the whole line is drawn again.
    older = steps["older final values"]
    assert older["fast"]["log"] == [["set", 102]] and older["slow"]["log"] == [["set", 52]]
    check_values(older)
    # Another interval: the old lines go at once; the new candles bring their own, from 101 loaded candles on
    # (EMA 100 then has two points: one point alone draws nothing).
    switch = steps["interval switch"]
    assert switch["note"] == "EMA 50 / 100: лаа ачаалж байна" and switch["legend"] is False and switch["pressed"] == "true"
    assert switch["fast"]["log"] == [["set", 0]] and switch["slow"]["log"] == [["set", 0]]
    few = steps["99 candles"]
    assert few["note"] == "EMA 50 / 100 зурагдаагүй: H4 дээр 99 лаа байна, дор хаяж 101 хэрэгтэй"
    assert few["legend"] is False and few["fast"]["n"] == 0 and few["slow"]["n"] == 0 and few["fast"]["log"] == []
    hundred = steps["100 candles"]
    assert hundred["note"] == "EMA 50 / 100 зурагдаагүй: H4 дээр 100 лаа байна, дор хаяж 101 хэрэгтэй"
    assert hundred["legend"] is False and hundred["fast"]["n"] == 0 and hundred["slow"]["log"] == []
    enough = steps["101 candles"]
    assert enough["note"] == "EMA 50 / 100 · H4 лааны хаалтаар" and enough["legend"] is True
    assert enough["fast"]["log"] == [["set", 52]] and enough["slow"]["log"] == [["set", 2]]
    check_values(enough)
    # Another display zone moves every time: drawn again.
    zone = steps["another display zone"]
    assert zone["fast"]["log"] == [["set", 52]] and zone["fast"]["first"] == T0 + 49 * 14400 + 9 * 3600
    no_chart = next(row for row in got["out"] if isinstance(row, list))
    assert no_chart == ["no chart", "EMA 50 / 100: график ачаалагдсангүй", True]
    # Off: forgotten as off, both lines cleared, the note back to hidden.
    off = steps["off"]
    assert off["on"] is False and off["store"] == "0" and off["pressed"] == "false" and off["legend"] is False
    assert off["note"] == "EMA 50 / 100 нуугдсан" and off["fast"]["log"] == [["set", 0]] and off["slow"]["log"] == [["set", 0]]
    # The two series: EMA 100 blue first, EMA 50 red over it; solid, width 2, no axis label or line, no
    # crosshair dot, no part in the price scale (the candles alone set the range in view).
    assert [a["color"] for a in got["added"]] == ["#4d7cff", "#e53935"]
    for series in got["added"]:
        assert series == {"kind": "LineSeries", "color": series["color"], "width": 2, "style": 0, "priceLine": False,
                          "lastValue": False, "dot": False, "scale": None}


def test_the_toggle_is_remembered_across_a_reload_in_node(tmp_path):
    script = ema_script("1") + (
        "initEmaSeries(LWC);\n"
        "for (let i = 0; i < 120; i += 1) { chart.bars.push({ time: T0 + i * 900, close: 4200 + i, closed: true }); }\n"
        "syncEma();\n"
        "process.stdout.write(JSON.stringify([emaPref.on, $('ema-toggle').getAttribute('aria-pressed'), chart.ema.fast.data.length,\n"
        "  chart.ema.slow.data.length]));\n"
    )
    assert run_node(tmp_path, "ema_reload.js", script) == [True, "true", 71, 21]
    script = ema_script("0") + "process.stdout.write(JSON.stringify(emaPref.on));\n"
    assert run_node(tmp_path, "ema_reload_off.js", script) is False


def test_the_toggle_sits_beside_the_forecast_with_its_note_and_a_beginners_legend():
    toggle = TREE.by_id("ema-toggle")
    assert toggle["tag"] == "button" and toggle["attrs"]["type"] == "button" and toggle["attrs"]["aria-pressed"] == "false"
    assert toggle["text"].strip() == "EMA 50 / 100" and toggle["attrs"]["aria-describedby"] == "ema-note"
    assert "дохионы дүрэмд нөлөөлөхгүй" in toggle["attrs"]["title"] and "худалдан авагч, худалдагчийг" in toggle["attrs"]["title"]
    # EMA and the projection share a group in the common chart controls.
    forecast = TREE.by_id("forecast-toggle")
    assert forecast["parents"][-1] is toggle["parents"][-1] and "layer-row" in toggle["parents"][-1]["attrs"]["class"]
    group = toggle["parents"][-2]
    label = TREE.by_id("forecast-label")
    assert "tool-group" in group["attrs"]["class"] and any(p is group for p in label["parents"])
    note = TREE.by_id("ema-note")
    assert note["text"].strip() == "EMA 50 / 100 нуугдсан" and "hidden" not in note["attrs"]
    legend = TREE.by_id("ema-legend")
    assert "hidden" in legend["attrs"]
    text = " ".join(legend["text"].split())
    # The swing panel's words «өсөх» / «буурах», position words «дээгүүр / доогуур».
    assert "Улаан EMA 50 цэнхэр EMA 100-гаас дээгүүр байвал өсөх хандлага, доогуур байвал буурах хандлага." in text
    # Visible, not only in the tooltip (a phone never shows it): the lines do not measure buyers and sellers.
    assert "Хоёр шугам хоёулаа хаалтын ханшийн экспоненциал дундаж (EMA): худалдан авагч, худалдагчийг тусад нь хэмждэггүй." in text
    assert "Огтлолцол ханшаас хоцорч гардаг" in text  # crossings lag the price
    assert "Зөвхөн харах зориулалттай: дохионы дүрэмд нөлөөлөхгүй." in text
    assert "өгсөх" not in text and "уруудах" not in text
    sentence = next(n for n in TREE.nodes if "ema-legend-text" in n["attrs"].get("class", ""))
    assert legend in sentence["parents"] and "дээгүүр байвал өсөх" in sentence["text"]
    # Full screen removes the long legend but keeps the toggle and the user's series settings.
    fold = TREE.by_id("layers-fold")
    assert fold in toggle["parents"] and fold not in legend["parents"] and fold not in note["parents"]
    hidden = CSS.split(".chart-card.is-full :is(.chart-heading,", 1)[1].split("}", 1)[0]
    assert "#ema-legend" in hidden and "#ema-toggle" not in hidden and "#tf-quick" not in hidden
    assert "chart.ema" not in js_part("setFullMode")
    # On «Шууд самбар», inside the chart card but not in .chart-extra (hidden in full screen).
    chart_card = TREE.by_id("chart")
    for ident in ("ema-toggle", "ema-note", "ema-legend"):
        node = TREE.by_id(ident)
        assert TREE.screen_of(ident) == "live" and chart_card in node["parents"], ident
        assert not any("chart-extra" in p["attrs"].get("class", "") for p in node["parents"]), ident
    # Wired through on(), set from storage at start, off by default.
    assert "on('ema-toggle', 'click', toggleEma);" in APP
    assert "const emaPref = { on: readStore(STORE.ema) === '1' };" in APP
    assert "ema: 'tradepilot.chart.ema'," in APP
    assert "writeStore(STORE.ema, emaPref.on ? '1' : '0');" in js_part("toggleEma")


def test_the_overlay_follows_every_candle_change_and_never_asks_or_touches_the_signal():
    # Recomputed when candles load (any interval, a reload), when they move (stream, tick, tail) and on a switch.
    assert "safe(syncEma);" in js_part("setBars") and "safe(syncEma);" in js_part("applyList")
    assert "safe(syncEma);" in js_part("pickTimeframe") and "safe(syncEma);" in js_part("initPanels")
    init = js_part("initChart")
    assert "initEmaSeries(LWC);" in init
    # The volume bars first, then EMA 100 / EMA 50, then the forecast: each overlay draws over what came before.
    assert init.index("initVolume(LWC);") < init.index("initEmaSeries(LWC);") < init.index("safe(initRangeCone);")
    # No request, no candle load, no interval change, no signal or forecast state, no innerHTML.
    for name in EMA_PARTS[4:]:
        body = js_part(name)
        for banned in ("getJSON", "fetch(", "loadCandles", "requestCandles", "pickTimeframe", "chart.tf =", "state.snap",
                       "state.tick", "chart.series.", "chart.markers", "notify", "innerHTML", "forecast"):
            assert banned not in body, (name, banned)
    # The colours: red and blue, the same in the canvas and the stylesheet, apart from the candles and the forecast.
    colors = js_part("EMA_COLOR")
    assert "fast: '#e53935'," in colors and "slow: '#4d7cff'," in colors
    assert re.findall(r"'(#[0-9a-fA-F]{6})'", colors) == ["#e53935", "#4d7cff"]  # nothing of the candles or forecast
    root = CSS[CSS.index(":root {"):CSS.index("\n}\n", CSS.index(":root {"))]
    assert "--ema-fast: #e53935;" in root and "--ema-slow: #4d7cff;" in root
    # The red stays readable where the line crosses a down candle (#f47787) and on the background (--bg #100b06).
    assert contrast("#e53935", "#f47787") >= 1.5 and contrast("#e53935", "#100b06") >= 3.0
    assert contrast("#4d7cff", "#100b06") >= 3.0
    palette = APP[APP.index("  const COLOR = {"):APP.index("  };", APP.index("  const COLOR = {"))].lower()
    forecast = APP[APP.index("  const FORECAST_COLOR = {"):APP.index("  };", APP.index("  const FORECAST_COLOR = {"))].lower()
    for value in ("#e53935", "#4d7cff", "229, 57, 53", "77, 124, 255"):
        assert value not in palette and value not in forecast, value
    for swatch in (".swatch-ema {", ".swatch-ema-fast {", ".swatch-ema-slow {", ".layer-row {", ".ema-legend {"):
        assert swatch in CSS, swatch
    assert "EMA 50 / 100" in PAGE and "сигнал" not in PAGE.lower()
