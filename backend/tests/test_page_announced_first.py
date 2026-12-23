"""The announced signals come first on the chart (2026-12-16, the owner's choice after the system audit).

An e-mailed BUY / SELL is always on the M15 chart with its entry zone, TP and SL, whatever the layers say. The
experimental layers (the 5/5 study arrows with the paper account's boxes, «Эргэлт», the range cone) are off until the
reader turns them on, and say in words that they are not announced signals.
"""

from __future__ import annotations

import re

from backend.tests.test_page_positions import SIGNAL_RESPONSE
from backend.tests.test_page_text import APP, MARKET_PARTS, PAGE, js_part, js_parts, run_node


def opening_tag(ident: str) -> str:
    return re.search(r'<[a-z]+ [^>]*id="' + ident + r'"[^>]*>', PAGE).group(0)


def test_the_experimental_layers_are_off_until_the_reader_turns_them_on():
    assert "let positionsOn = readStore(STORE.positions) === '1';" in APP
    assert "turnsOn: readStore(STORE.turns) === '1'," in APP
    assert "rangeCone.on = readStore(STORE.rangeCone) === '1';" in APP
    for ident in ("positions-toggle", "turns-toggle", "range-cone-toggle"):
        assert 'aria-pressed="false"' in opening_tag(ident), ident
    # The stored choice of a reader who turned a layer on is kept ('1'); nothing else turns one on.
    for key in ("positions", "turns", "rangeCone"):
        assert APP.count(f"readStore(STORE.{key})") == 1, key


def test_the_layer_buttons_and_the_strip_say_they_are_not_announced_signals():
    positions = opening_tag("positions-toggle")
    assert "зарласан дохио биш" in positions and "сөрөг" in positions and "2026-12-13" in positions
    assert "Сонгомол горимд" in positions  # there the admitted plans are announced
    # The cone's title is written at start-up (syncRangeCone), not only in the markup.
    cone = js_part("syncRangeCone")
    assert "button.title = 'Туршилт, дохио биш: ' + tf" in cone and "CONE_COVERED" not in APP and "«Хэлбэлзлийн хүрээ» самбараас" in cone
    assert "Long / Short" not in PAGE and ">5/5 ба симуляц<" in PAGE
    assert "зарласан дохио биш" in opening_tag("turns-toggle") and "батлагдаагүй" in opening_tag("turns-toggle")
    assert "дохио биш" in opening_tag("range-cone-toggle")
    assert "5/5 шинжилгээ (дохио биш)" in PAGE
    # The legend of the announced signals is always there; the study's line only with the layer on.
    assert 'id="signal-overlay-legend" class="signal-overlay-legend">' in PAGE
    assert 'id="positions-legend" class="key" hidden>' in PAGE
    sync = js_part("syncPositionToggle")
    assert "show($('signal-overlay-legend'), true);" in sync and "show($('positions-legend'), positionsOn);" in sync
    # The paper boxes speak Mongolian and say «Симуляц».
    assert "'Long'" not in APP and "'Short'" not in APP
    assert "positionSideWords(row, false)" in js_part("positionZoneLabel")
    assert "'Симуляц '" in js_part("positionSideWords") and "'Сим. '" in js_part("positionSideWords")


def price_lines_script() -> str:
    return js_parts("isNum", "selectiveMode", "syncPriceLines") + """
const show = (node, on) => { if (node) node.hidden = !on; }, legends = {};
const $ = id => (legends[id] ??= {hidden: true});
const COLOR = {up: 'green', down: 'red', zone: 'blue', muted: 'grey'};
const window = {LightweightCharts: {LineStyle: {Dashed: 1, Dotted: 2}}};
const made = [];
const chart = {tf: 'M15', cleanView: false, lines: [], linesKey: null, levels: null,
  series: {createPriceLine: options => { made.push(options); return options; }, removePriceLine: () => {}}};
const state = {timeframe: 'M15', source: {name: 'binance', symbol: 'XAUUSDT'}, tick: {card: {kind: 'signal', time: 1800000000, side: 'BUY',
  tp: 2660, sl: 2640, zone_low: 2649, zone_high: 2651, email: {status: 'sent'}}}};
let positionsOn = false;
function titles() { return chart.lines.map(line => line.title); }
const out = {};
syncPriceLines(); out.off = titles(); out.colors = chart.lines.map(line => line.color);
positionsOn = true; syncPriceLines(); out.on = titles();
// After a restart the card is the newest signal decided again from history (email null): grey, «(дахин)».
positionsOn = false; state.tick.card = {...state.tick.card, email: null}; syncPriceLines();
out.again = titles(); out.againColors = chart.lines.map(line => line.color);
out.againLegend = legends['journal-again-legend'].hidden;
// Selective mode: the admitted plans' boxes carry their own TP / SL tags, so the card's say «Дохио».
state.tick.selective_only = true; state.tick.card = {...state.tick.card, email: {status: 'sent'}}; syncPriceLines();
out.selective = titles(); out.legendAfter = legends['journal-again-legend'].hidden; delete state.tick.selective_only;
state.tick.card = {...state.tick.card, email: {status: 'not_configured'}};
chart.tf = 'M1'; syncPriceLines(); out.minute = titles();
chart.tf = 'H1'; syncPriceLines(); out.otherInterval = titles();
chart.info = {source: 'binance', symbol: 'PAXGUSDT'}; syncPriceLines(); out.otherSymbol = titles();
chart.info = {source: 'binance', symbol: 'XAUUSDT'};
chart.tf = 'M15'; state.tick.card = {kind: 'hold'}; syncPriceLines(); out.hold = titles();
process.stdout.write(JSON.stringify(out));
"""


def test_the_announced_signal_keeps_its_zone_tp_and_sl_with_the_study_layer_on(tmp_path):
    got = run_node(tmp_path, "price_lines.js", price_lines_script())
    assert got["off"] == ["TP", "SL", "", ""] and got["colors"] == ["green", "red", "blue", "blue"]
    assert got["on"] == ["Дохио TP", "Дохио SL", "", ""]  # apart from the simulation's own TP / SL tags
    assert got["again"] == ["TP (дахин)", "SL (дахин)", "", ""] and set(got["againColors"]) == {"grey"}
    assert got["againLegend"] is False and got["legendAfter"] is True  # the «(дахин)» legend explains grey lines
    assert got["selective"] == ["Дохио TP", "Дохио SL", "", ""]
    # The owner's request (2026-12-16): the active signal's TP, SL and zone on every interval, M1 included.
    assert got["minute"] == got["otherInterval"] == ["TP", "SL", "", ""]
    assert got["otherSymbol"] == got["hold"] == []
    assert "!positionsOn" not in js_part("syncPriceLines")


MARKERS_SCRIPT = SIGNAL_RESPONSE + js_parts(
    "pick", "isNum", "STEP", "ENTRY_INTERVALS", "SIGNAL_INTERVALS", "readChartSignals", "chartSignalFeedStatus",
    "readSignalOverview", "takePositions", "rowFeedProblem", "feedMismatch", "currentPositionData", "chartPositionData",
    "updateMarkers", "againMarker", "markerOf", "toChartTime", *MARKET_PARTS) + """
const base = 1800000000, step = 900, COLOR = {up: 'green', down: 'red', muted: 'grey'};
const feed = {source: 'binance', symbol: 'XAUUSDT'};
const panels = {positions: {data: null}};
const state = {source: {name: feed.source, symbol: feed.symbol}, timeframe: 'M15', snap: {log: []}};
let positionsOn = true, markers = [];
const legends = {}, $ = id => (legends[id] ??= {hidden: true});
const show = (node, on) => { if (node) node.hidden = !on; };
const chart = {shift: 0, markers: {setMarkers: m => { markers = m; }}, info: feed, tf: 'M15', loadedTf: 'M15'};
chart.bars = [0, 1, 2, 3, 4].map(k => ({time: base + k * step, closed: true}));
chart.index = new Map(chart.bars.map((b, i) => [b.time, i]));
const focus = {row: null}, focusMarkers = () => [];
const legOf = () => null, candleOpen = (t, tf) => Math.floor(t / STEP[tf]) * STEP[tf];
function study(signals) {
  takePositions(withOverview({feed: {...feed, timeframe: 'M15'}, status: 'ready', observed_at: base + 5 * step,
    analysis: {timeframe: 'M15', as_of: base + 4 * step}, signals, rows: []}), 'M15');
}
function read() { updateMarkers(); return markers.map(m => [m.time, m.text, m.size, m.color]); }
"""


def test_an_announced_signal_outranks_a_study_confirmation_on_the_same_candle(tmp_path):
    script = MARKERS_SCRIPT + """
const sent = {status: 'not_configured'};
// The log: a BUY this run announced, decided at the close base + 2 * step (drawn on the candle it falls in).
state.snap.log = [{side: 'BUY', time: base + 2 * step, email: sent}];
const out = {};
// The same BUY as a 5/5 study confirmation (confirming candle base + step), and a study SELL nobody announced.
study([{timeframe: 'M15', side: 'BUY', candle_time: base + step, signal_time: base + 2 * step},
       {timeframe: 'M15', side: 'SELL', candle_time: base, signal_time: base + step}]);
out.on = read();
// A later study episode of the same side whose confirming candle is the announced arrow's candle.
study([{timeframe: 'M15', side: 'BUY', candle_time: base + 2 * step, signal_time: base + 3 * step}]);
out.sameCandle = read();
study([{timeframe: 'M15', side: 'SELL', candle_time: base + 2 * step, signal_time: base + 3 * step}]);
out.otherSide = read();
positionsOn = false; out.off = read();
chart.info = {...feed, symbol: 'PAXGUSDT'}; out.otherSymbol = read();
process.stdout.write(JSON.stringify(out));
"""
    got = run_node(tmp_path, "announced_first.js", script)
    base, step = 1_800_000_000, 900
    announced = [base + 2 * step, "BUY", 1, "green"]
    # Layer on: the unannounced study SELL says «5/5»; the study BUY that was announced is drawn once, as announced.
    assert got["on"] == [[base, "5/5 SELL", 1, "red"], announced]
    assert got["sameCandle"] == got["otherSide"] == [announced]  # no «5/5» arrow, of either side, on that candle
    assert got["off"] == [announced]  # the default: the announced signal only
    assert got["otherSymbol"] == []


def test_a_log_signal_this_run_did_not_announce_is_drawn_apart(tmp_path):
    script = MARKERS_SCRIPT + """
positionsOn = false;
study([]);
// Newest first: a BUY announced by this run, then a SELL decided again from history at start-up (email null).
state.snap.log = [{side: 'BUY', time: base + 3 * step, email: {status: 'sent'}}, {side: 'SELL', time: base + step, email: null}];
const both = read(), legendBoth = legends['journal-again-legend'].hidden;
state.snap.log[1].run = 1; const worded = read();
state.snap.log = [state.snap.log[0]];
const live = read(), legendLive = legends['journal-again-legend'].hidden;
process.stdout.write(JSON.stringify({both, legendBoth, worded, live, legendLive}));
"""
    got = run_node(tmp_path, "again.js", script)
    base, step = 1_800_000_000, 900
    # The SELL is neither the newest nor the first of a run, so it has no word: it is grey, unlike an e-mailed arrow.
    assert got["both"] == [[base + step, "", 0.85, "grey"], [base + 3 * step, "BUY", 1, "green"]]
    assert got["legendBoth"] is False and got["live"] == [[base + 3 * step, "BUY", 1, "green"]] and got["legendLive"] is True
    assert got["worded"][0] == [base + step, "SELL (дахин)", 0.85, "grey"]  # the first of a run carries the word
    assert 'id="journal-again-legend" class="key" hidden>' in PAGE and "Энэ удаа зарлаагүй" in PAGE


def test_selective_mode_keeps_the_admitted_plans_boxes_and_plain_words(tmp_path):
    script = js_parts("isNum", "DASH", "selectiveMode", "positionSideWords", "positionZoneLabel", "drawnPositionRows", "fmtPrice") + """
const state = {tick: {selective_only: false}};
const rows = [{side: 'BUY', qualified: true, filled: false, zoneLow: 99, zoneHigh: 101},
              {side: 'SELL', qualified: false, filled: true, zoneLow: 105, zoneHigh: 106}];
const positionOverlayRows = () => rows;
let positionsOn = false;
const out = {};
out.off = drawnPositionRows().length;
positionsOn = true; out.on = drawnPositionRows().map(r => positionZoneLabel(r));
state.tick.selective_only = true; positionsOn = false;
out.strictOff = drawnPositionRows().map(r => positionZoneLabel(r));
// The detailed box was an older position not admitted: a drawn (admitted) one gets the tags.
rows[0].detail = false; rows[1].detail = true; rows[1].active = true;
out.strictDetail = drawnPositionRows().map(r => [r.side, r.detail]);
positionsOn = true; out.strictOn = drawnPositionRows().map(r => [positionZoneLabel(r), positionSideWords(r, true)]);
process.stdout.write(JSON.stringify(out));
"""
    got = run_node(tmp_path, "selective_boxes.js", script)
    assert got["off"] == 0  # the default outside selective mode: no boxes
    assert got["on"] == ["Симуляц BUY · Орох бүс 99.00–101.00", "Симуляц SELL · Орсон бүс 105.00–106.00"]
    # Selective mode: the admitted (announced) plan is drawn with the toggle off too, in plain words.
    assert got["strictOff"] == ["BUY · Орох бүс 99.00–101.00"]
    assert got["strictDetail"] == [["BUY", True]]
    assert got["strictOn"] == [["BUY · Орох бүс 99.00–101.00", "BUY"],
                               ["Симуляц SELL · Орсон бүс 105.00–106.00", "Сим. SELL"]]


def test_the_age_words_in_node(tmp_path):
    script = js_parts("agoShort", "agoLong") + """
const cases = [20, 35 * 60, 9 * 3600 + 59 * 60, 47 * 3600, 50 * 3600, 3 * 86400];
process.stdout.write(JSON.stringify(cases.map(s => [agoShort(s), agoLong(s)])));
"""
    assert run_node(tmp_path, "ages.js", script) == [
        ["1 мин", "1 минутын өмнө"], ["35 мин", "35 минутын өмнө"], ["9 цаг", "9 цагийн өмнө"],
        ["47 цаг", "47 цагийн өмнө"], ["2 өдөр", "2 өдрийн өмнө"], ["3 өдөр", "3 өдрийн өмнө"],
    ]
    assert "button.dataset.age = view.old ? 'old' : '';" in js_part("renderChartSignalStatus")


def test_the_study_status_lines_say_5_5_and_not_a_signal():
    words = js_part("signalDescription")
    assert "'5/5 ' + latest.side + ' (дохио биш)'" in words and "'Чиглэлийн 5/5 шинжилгээ'" in words
    assert "'5/5 ' + latest.side + (age === null ? '' : ' · ' + agoShort(age))" in words and "дохио хүлээж" not in words
    selection = js_part("renderDirectionSelection")
    assert "selectiveMode() ? 'Шүүсэн дохио' : 'Шүүсэн 5/5 (дохио биш)'" in selection
