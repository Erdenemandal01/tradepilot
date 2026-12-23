"""The chart's Long/Short overlay, exercised with the same price and time conversions as the page."""

from __future__ import annotations

import pytest

from backend.tests.test_page_text import MARKET_PARTS, PAGE, js_parts, run_node


SIGNAL_RESPONSE = """
// Position tests isolate trade markers from the chart-only layer tested in test_page_turns.
const addTurnMarkers = () => {}, renderTurnDetail = () => {};
function withOverview(body) {
  const tf = body.feed.timeframe;
  const summary = (timeframe) => ({timeframe, ready:true, reason:null, as_of:1800000000});
  const studies = SIGNAL_INTERVALS.map(summary);
  const selected = Object.assign(studies.find(s=>s.timeframe===tf), body.analysis ?? {});
  const latest = Object.fromEntries(SIGNAL_INTERVALS.map(t=>[t,null]));
  return {...body, overview:studies, analysis:selected, latest_signals:latest};
}
"""


SIGNAL_DOM = """
const renderDirectionSelection=()=>{};
const makeNode = () => ({dataset:{}, attrs:{}, setAttribute(k,v){this.attrs[k]=v;},
  getAttribute(k){return this.attrs[k] ?? null;}, classList:{toggle(){}}});
const buttons = SIGNAL_INTERVALS.map(tf=>{
  const button=makeNode(), word=makeNode();
  button.dataset.signalTf=tf; button.setAttribute('data-signal-tf',tf);
  button.querySelector = selector=>selector==='strong'?word:null;
  return button;
});
const strip=makeNode(), elements={'chart-signal-strip':strip};
strip.querySelectorAll=()=>buttons; strip.contains=button=>buttons.includes(button);
strip.querySelector=selector=>buttons.find(button=>selector==='[data-signal-tf="'+button.dataset.signalTf+'"]');
const $=id=>elements[id] ??= makeNode();
const setText=(n,s)=>{n.textContent=s;}, show=(n,b)=>{n.hidden=!b;}, tfSupported=()=>true;
"""


@pytest.mark.parametrize("timeframe", ["M15", "M30"])
def test_long_and_short_draw_opposite_sides_of_entry_without_adding_candles(tmp_path, timeframe):
    script = js_parts("pick", "isNum", "DASH", "ENTRY_INTERVALS", "STEP", "MONTHS", "WEEK_OFFSET", "MONO", "candleOpen", "nextOpen",
                      "fmtPrice", "selectiveMode", "positionSideWords", "positionZoneLabel", "toChartTime", "logicalX",
                      "positionEdge", "positionSpan", "paintPosition", "drawnPositionRows", "initPositionOverlay",
                      "drawPositionOverlay", *MARKET_PARTS) + f"\nconst tf = '{timeframe}';\n" + """
const at = 1800000000, step = STEP[tf];
const bars = [0, 1, 2].map(i => ({time: at + i * step}));
let primitive = null, positionsOn = true, row = null;
const state = {};
const chart = {bars, tf, loadedTf: tf, shift: 8 * 3600,
  index: new Map(bars.map((bar, i) => [bar.time, i])),
  series: {priceToCoordinate: p => 200 - p, attachPrimitive: p => { primitive = p; }}};
const scale = {
  logicalToCoordinate: i => 20 + i * 18,
  timeToIndex: t => chart.index.get(t - chart.shift) ?? null,
};
chart.api = {timeScale: () => scale};
const calls = [];
let dash = [], text = [], paths = [], path = [];
const ctx = {
  save() {}, restore() {}, fillText(s, x, y) { text.push({s, x, y}); },
  beginPath() { path = []; }, moveTo(x,y) { path.push([x,y]); }, lineTo(x,y) { path.push([x,y]); },
  stroke() { paths.push({points:path, dash}); }, setLineDash(parts) { dash = parts; },
  measureText(s) { return {width: 6 * s.length}; },
  fillRect(x, y, w, h) { calls.push([this.fillStyle, x, y, w, h]); }
};
const target = {useMediaCoordinateSpace: f => f({context: ctx, mediaSize: {width: 500, height: 200}})};
const plan = {start: at + step, end: at + 3 * step, zoneStart: at + step, zoneEnd: at + 3 * step,
  zoneLow: 99, zoneHigh: 101, entry: 100, focused: false};
function positionOverlayRows() { return [row]; }
initPositionOverlay();
function draw(side, tp, sl, filled = false, extra = {}) {
  calls.length = 0;
  row = {...plan, side, tp, sl, filled, ...extra};
  for (const view of primitive.paneViews()) view.renderer().draw(target);
  return calls.slice();
}
const long = draw('BUY', 118, 94), short = draw('SELL', 82, 106);
const entered = draw('BUY', 118, 94, true);
function drawActive(filled, closes, side = 'BUY') {
  text = []; paths = [];
  const end = plan.start + closes * step;
  const shapes = draw(side, side === 'BUY' ? 140 : 60, side === 'BUY' ? 74.5 : 125.5,
                      filled, {active: true, detail:true, end, zoneEnd: end});
  return {shapes, labels: text.slice(), paths: paths.slice(),
          visibleRange:primitive.autoscaleInfo(0, 2), outsideRange:primitive.autoscaleInfo(6, 8)};
}
const pending = drawActive(false, 1);
const firstClose = drawActive(true, 1), nextClose = drawActive(true, 2);
const shortActive = drawActive(true, 2, 'SELL');
const missed = draw('BUY', null, null, false, {start:null, end:null, entry:null});
chart.loadedTf = 'H1';
const switching = draw('BUY', 118, 94);
chart.tf = 'H1';
const higher = draw('BUY', 118, 94);
chart.tf = chart.loadedTf = tf;
positionsOn = false;
process.stdout.write(JSON.stringify([long, short, entered, bars.length, [switching, higher, missed, draw('BUY', 118, 94)],
                                     pending, firstClose, nextClose, shortActive]));
"""
    long, short, entered, candle_count, blank_draws, pending, first, later, active_short = run_node(
        tmp_path, "position_paint.js", script)
    assert candle_count == 3 and blank_draws == [[], [], [], []]
    # Both plans start at the same closed candle and end two intervals later,
    # even though the last edge is in the chart's empty space.
    def rectangle(calls, top, height):
        return next(row for row in calls if row[2] == top and row[4] == height)

    long_reward, short_reward = rectangle(long, 82, 18), rectangle(short, 100, 18)
    long_risk, short_risk = rectangle(long, 100, 6), rectangle(short, 94, 6)
    assert long_reward[0] == short_reward[0] and long_risk[0] == short_risk[0]
    assert long_reward[0] != long_risk[0]
    assert rectangle(entered, 82, 18)[0] != long_reward[0]
    for box in [long_reward, short_reward, long_risk, short_risk]:
        assert box[1] == long_reward[1] and box[3] == 36
    assert rectangle(long, 99, 2)[1:] == rectangle(short, 99, 2)[1:]
    # The trade itself is only 18 pixels wide at first. The active label still
    # reports both prices, and the fill band grows at the same price coordinates.
    for painted, width in [(pending, 18), (first, 18), (later, 36), (active_short, 36)]:
        assert rectangle(painted["shapes"], 99, 2)[3] == width
        # Changed on purpose (2026-12-16): the box says «Симуляц BUY / SELL» (Mongolian, and never mistaken for an
        # announced signal), no longer "Long" / "Short".
        side, stop = ("Симуляц SELL", 125.5) if painted is active_short else ("Симуляц BUY", 74.5)
        label_text = " ".join(label["s"] for label in painted["labels"])
        assert side in label_text and "99.00" in label_text and "101.00" in label_text
        assert "Long" not in label_text and "Short" not in label_text
        stop_label = next(label for label in painted["labels"] if label["s"] == f"SL {stop:.2f}")
        assert stop_label["y"] == 200 - stop
        target = 60 if side == "Симуляц SELL" else 140
        assert painted["visibleRange"] == {"priceRange": {"minValue": min(stop, target), "maxValue": max(stop, target)}}
        assert painted["outsideRange"] is None
        entry_path = next(path for path in painted["paths"]
                          if len(path["points"]) == 2 and all(point[1] == 100 for point in path["points"]))
        assert bool(entry_path["dash"]) == (painted is pending)


def test_a_logged_plan_and_a_filled_journal_trade_use_their_own_times_and_prices(tmp_path):
    script = js_parts("pick", "isNum", "EXIT_WORDS", "focusRowOf", "positionOverlayRow") + """
const at = 1800000000, expiry = at + 1800;
const plan = {
  side: 'SELL', time: at, entry: 100, zone_low: 99, zone_high: 101, sl: 106, tp: 88,
  expires_at: expiry, outcome: { kind: 'tp', time: at + 900 }
};
const filled = { ...plan, signal_time: at, outcome: {
  state: 'win', fill_time: at + 900, fill_price: 100.5,
  stop_loss: 106.5, take_profit: 88.5, exit_reason: 'tp',
  exit_time: at + 3600, exit_price: 88.5
}};
const summary = (row, focused, observedAt = at + 7200) => {
  const pos = positionOverlayRow(focusRowOf(row), focused, observedAt);
  return [pos.filled, pos.focused, pos.start, pos.end, pos.entry, pos.tp, pos.sl,
          pos.zoneStart, pos.zoneEnd, pos.zoneLow, pos.zoneHigh];
};
const open = {...filled, outcome: {...filled.outcome, state: 'open', exit_price: null, exit_time: null, exit_reason: null}};
const missed = {...plan, signal_time: at, outcome: {state: 'no_entry'}};
process.stdout.write(JSON.stringify([summary(plan, false), summary(filled, true), summary(open, true)[3],
  summary(open, true, null)[3], positionOverlayRow(focusRowOf(missed), false, null)]));
"""
    plan, filled, open_end, unobserved_end, missed = run_node(tmp_path, "position_journal.js", script)
    at = 1_800_000_000
    assert plan == [False, False, at, at + 1800, 100, 88, 106, at, at + 1800, 99, 101]
    assert filled == [True, True, at + 900, at + 3600, 100.5, 88.5, 106.5, at, at + 3600, 99, 101]
    assert open_end == at + 7200 and unobserved_end == at + 900
    assert not missed["filled"] and not missed["active"]
    assert all(missed[field] is None for field in ("start", "end", "entry", "tp", "sl"))
    assert (missed["zoneStart"], missed["zoneEnd"]) == (at, at + 1800)


def test_refresh_extends_the_same_filled_entry_band_until_its_exit(tmp_path):
    script = SIGNAL_RESPONSE + js_parts("pick", "isNum", "ENTRY_INTERVALS", "SIGNAL_INTERVALS", "STEP",
                      "readChartSignals", "chartSignalFeedStatus", "readSignalOverview",
                      "EXIT_WORDS", "focusRowOf", "positionOverlayRow", "takePositions",
                      "rowFeedProblem", "feedMismatch") + """
const at = 1800000000, step = 900;
const feed = {source: 'binance', symbol: 'XAUUSDT', timeframe: 'M15'};
const state = {source: {name: feed.source, symbol: feed.symbol}, timeframe: feed.timeframe};
const panels = {positions: {data: null}};
function replay(side, reason) {
  const buy = side === 'BUY';
  const row = {id: side + at, side, timeframe:'M15', score: buy ? 5 : -5, signal_time: at, expires_at: at + 2 * step,
    entry: 100, zone_low: 99, zone_high: 101, sl: buy ? 94 : 106, tp: buy ? 112 : 88};
  const open = {state: 'open', fill_time: at, fill_price: 100, stop_loss: row.sl, take_profit: row.tp};
  const closed = {...open, state: reason === 'tp' ? 'win' : 'loss', exit_reason: reason,
    exit_time: at + 3 * step, exit_price: row[reason]};
  function intervals(close, outcome) {
    takePositions(withOverview({feed, status:'ready', signals:[], observed_at: at + close * step,
      rows: [{...row, outcome}]}), 'M15');
    return panels.positions.data.entries.map(({id, box}) =>
      [id, box.zoneStart - at, box.zoneEnd - at, box.start - at, box.end - at, box.active]);
  }
  return [intervals(1, open), intervals(2, open), intervals(4, closed), intervals(7, closed),
    intervals(7, {...open, state: 'uncertain', uncertain_time: at + step})];
}
process.stdout.write(JSON.stringify([replay('BUY', 'tp'), replay('SELL', 'sl')]));
"""
    timelines = run_node(tmp_path, "entry_band_updates.js", script)
    for side, timeline in zip(("BUY", "SELL"), timelines):
        # An immediate fill still has a full visible band by the first closed candle.
        # Later refreshes replace the same position and stop at the recorded exit or gap.
        assert timeline == [
            [[f"{side}1800000000", 0, end, 0, end, active]]
            for end, active in [(900, True), (1800, True), (2700, False), (2700, False), (900, False)]
        ]


def test_missing_candles_take_no_space_and_an_offscreen_position_is_clipped(tmp_path):
    script = js_parts("pick", "isNum", "STEP", "MONTHS", "WEEK_OFFSET", "candleOpen", "nextOpen",
                      "toChartTime", "logicalX", "positionEdge", "positionSpan", *MARKET_PARTS) + """
const at = 1800000000, step = 900;
const bars = [0, 1, 4, 5].map(i => ({time: at + i * step}));
const index = new Map(bars.map((bar, i) => [bar.time, i]));
const chart = {bars, index, shift: 28800, loadedTf: 'M15'}, state = {};
const scale = {logicalToCoordinate: i => i * 20, timeToIndex: t => index.get(t - chart.shift) ?? null};
function span(first, last) {
  return positionSpan(at + first * step, at + last * step, scale, 45);
}
process.stdout.write(JSON.stringify([span(2, 3), span(1, 4), span(-2, 5), span(4.5, 4.5), span(7, 8),
                                     span(4, 4.025), span(4.025, 4.05)]));
"""
    assert run_node(tmp_path, "position_spans.js", script) == [
        None, {"left": 10, "right": 30}, {"left": 0, "right": 45}, {"left": 40, "right": 41}, None,
        {"left": 30, "right": 30.5}, {"left": 30.5, "right": 31},
    ]


def test_chart_and_focus_only_draw_positions_admitted_by_the_serial_simulation(tmp_path):
    script = SIGNAL_RESPONSE + js_parts("pick", "isNum", "DASH", "EXIT_WORDS", "focusRowOf", "positionOverlayRow",
                      "positionOverlayRows", "rowFeedProblem", "feedMismatch", "takePositions",
                      "ENTRY_INTERVALS", "SIGNAL_INTERVALS", "STEP", "readChartSignals", "chartSignalFeedStatus", "readSignalOverview",
                      "currentPositionData", "chartPositionData", "chartPositionEntries", "focusSignal", "refreshFocusedPosition",
                      "updateMarkers", "againMarker", "focusMarkers", "togglePositions", *MARKET_PARTS) + """
const at = 1800000000;
const plan = {side: 'BUY', timeframe:'M15', time: at, expires_at: at + 1800, entry: 100, score: 5,
              zone_low: 99, zone_high: 101, tp: 112, sl: 94};
const fill = {...plan, id: 'a', signal_time: at, source: 'binance', source_symbol: 'XAUUSDT', outcome: {
  state: 'uncertain', fill_time: at + 300, fill_price: 100.5, take_profit: 112.5, stop_loss: 94.5,
  uncertain_time: at + 2700
}};
const skipped = {...plan, id: 'b', signal_time: at + 900, time: at + 900, side: 'SELL',
                 expires_at: at + 2700, score: -5, tp: 88, sl: 106};
const other = {...fill, signal_time: at - 900, source_symbol: 'PAXGUSDT'};
const state = {snap: {log: [skipped, plan]}, tick: {card: {...skipped, kind: 'signal'}},
               source: {name: 'binance', symbol: 'XAUUSDT'}, timeframe: 'M15'};
const feed = {source: 'binance', symbol: 'XAUUSDT', timeframe: 'M15'};
const chart = {info: feed, tf:'M15', loadedTf: 'M15', series: {}, bars: [{time: at}, {time: at + 900}],
               index: new Map([[at,0], [at + 900,1]]), markers: {setMarkers: list => { markers = list; }}};
const panels = {positions: {data: null}, legs: {recent: null}};
const focus = {lines: [], row: null}, COLOR = {history: 'blue'};
let positionsOn = true, markers = [];
const $ = id => ({id}), show = () => {};
const safe = fn => fn(), removeLines = () => [], legOf = () => null, toChartTime = t => t;
const candleOpen = t => Math.floor(t / 900) * 900;
const markerOf = (t, side) => ({time: t, side});
const requestPositionRedraw = () => {}, focusAfterLoad = () => {}, markFocusedRows = () => {};
const STORE = {positions: 'positions'}, writeStore = () => {}, syncPositionToggle = () => {};
const panelTick = () => {}, renderPositionStatus = () => {}, syncPriceLines = () => {};
const window = {LightweightCharts: {LineStyle: {}}}, addLine = (lines, price) => lines.push(price);
function sourceFull() { return state.source.name + ' ' + state.source.symbol; }
function read() {
  updateMarkers();
  return {boxes: positionOverlayRows().map(p => [p.focused, p.entry, p.end, p.sl, p.detail]),
          sides: markers.map(m => m.side || m.id), lines: focus.lines.length};
}
focusSignal(skipped);
const loading = read();
const response = withOverview({feed, signals:[],status:'ready',observed_at:at + 3600});
takePositions({...response, rows: [other, fill]}, 'M15');
refreshFocusedPosition();
const ignored = read();
focusSignal({...fill, outcome: {state: 'loss'}}); // the single-signal history has a different result
const accepted = read();
focusSignal({...fill, id: 'other-version'}); // same time and side under a different rules version
const otherVersion = read();
focusSignal(skipped);
togglePositions();
const off = read();
takePositions({...response, rows:[fill], signals:[
  {timeframe:'M15', side:'SELL', candle_time:at, signal_time:at+900}
]}, 'M15');
refreshFocusedPosition();
const combined = read();
takePositions({...response, rows:[fill]}, 'M15');
togglePositions();
const on = read();
chart.info = {...feed, symbol: 'PAXGUSDT'};
const wrongChart = read();
chart.info = feed;
takePositions({...response, rows: []}, 'M15');
refreshFocusedPosition();
process.stdout.write(JSON.stringify([loading, ignored, accepted, otherVersion, off, combined, on, wrongChart, read()]));
"""
    loading, ignored, accepted, other_version, off, combined, on, wrong_chart, empty = run_node(tmp_path, "position_selection.js", script)
    # Changed on purpose (2026-12-16): the announced signals (the log's BUY and SELL) stay on the M15 chart with
    # «5/5 ба симуляц» on as well; only a chart of another symbol shows none.
    announced = ["BUY", "SELL"]
    assert loading == empty == {"boxes": [], "sides": announced, "lines": 0}
    assert wrong_chart == {"boxes": [], "sides": [], "lines": 0}
    assert ignored == other_version == on == {"boxes": [[False, 100.5, 1_800_002_700, 94.5, True]], "sides": announced,
                                              "lines": 0}
    assert accepted == {"boxes": [[True, 100.5, 1_800_002_700, 94.5, True]], "sides": announced, "lines": 0}
    assert off["sides"] == ["BUY", "SELL"] and off["lines"] == 4
    assert sorted(combined["sides"]) == ["BUY", "SELL"] and combined["lines"] == off["lines"]


def test_confirmed_markers_follow_their_own_closed_candles_with_or_without_boxes(tmp_path):
    script = SIGNAL_RESPONSE + js_parts("pick", "isNum", "STEP", "ENTRY_INTERVALS", "SIGNAL_INTERVALS", "readChartSignals",
                      "chartSignalFeedStatus", "readSignalOverview", "takePositions",
                      "rowFeedProblem", "feedMismatch", "currentPositionData", "chartPositionData",
                      "updateMarkers", "againMarker", "markerOf", "toChartTime", *MARKET_PARTS) + """
const base = 1800000000, COLOR = {up:'green', down:'red'};
const feed = {source:'binance', symbol:'XAUUSDT'};
const panels = {positions:{data:null}}, state = {source:{name:feed.source,symbol:feed.symbol}, timeframe:'M15',
  snap:{log:[{side:'SELL',time:base,email:{status:'not_configured'}}]}};
let positionsOn = false, markers = [];
const legend = {}, $ = id => id === 'journal-group-legend' ? legend : null;
const show = (node,on) => { if (node) node.hidden=!on; };
const chart = {shift: 28800, markers:{setMarkers:m=>{markers=m;}}, info:feed};
const focus = {row:null}, focusMarkers = () => [];
const legOf = () => null, candleOpen = (t, tf) => Math.floor(t / STEP[tf]) * STEP[tf];
function capture() {
  updateMarkers();
  if (!legend.hidden) throw Error('unfocused native signal chart shows the journal group legend');
  return markers.map(m=>[m.time-chart.shift, m.text, m.shape, m.position, m.color]);
}
function exercise(tf) {
  chart.tf = chart.loadedTf = tf;
  const step = STEP[tf], candle = k => base + step*k;
  chart.bars = [0,1,2,3,4].map(k=>({time:candle(k),closed:k!==4}));
  chart.index = new Map(chart.bars.map((b,i)=>[b.time,i]));
  const trend = ['H1','H4'].includes(tf);
  const record = (k,side) => ({timeframe:tf,side,candle_time:candle(k),signal_time:candle(k+1),...(trend?{origin:'trend'}:{})});
  const buy = record(0,'BUY'), sell = record(2,'SELL');
  const observations = [buy, sell, {...sell}, record(4,'SELL'), record(-2,'BUY'),
    {...record(1,'BUY'),timeframe:'D1'}, {...record(1,'BUY'),source_symbol:'OTHER'},
    {...record(1,'SELL'),signal_time:candle(1)+1},
    {...record(1,'BUY'),candle_time:candle(1)+1,signal_time:candle(2)+1}, record(1,'HOLD')];
  const response = {feed:{...feed,timeframe:tf}, status:'ready', observed_at:candle(trend?1:4),
    analysis:{timeframe:tf,as_of:candle(4)}, signals:observations, rows:[]};
  takePositions(withOverview(response),tf);
  positionsOn=true; const on = capture();
  positionsOn=false; const off = capture();
  chart.loadedTf='D1'; const switching = capture();
  chart.loadedTf=tf; chart.info={...feed,symbol:'OTHER'}; const foreign = capture();
  chart.info=feed;
  const positionData = panels.positions.data;
  positionData.selectiveOnly = true;
  const strictWaiting = capture();
  if (!trend) {
    positionData.entries = [
      {picked:{side:'SELL',time:sell.signal_time},qualified:false},
      {picked:{side:'BUY',time:buy.signal_time},qualified:true},
    ];
  }
  const admitted = capture();
  positionData.selectiveOnly = false;
  positionsOn=true; chart.bars[2].closed=false; const forming = capture();
  return {on,off,switching,foreign,forming,strictWaiting,admitted};
}
const results = ['M1','M5','M15','M30','H1','H4'].map(exercise);
process.stdout.write(JSON.stringify(results));
"""
    base = 1_800_000_000
    results = run_node(tmp_path, "confirmed_markers.js", script)
    # Changed on purpose (2026-12-16): the 5/5 study confirmations are drawn only with «5/5 ба симуляц» on (off by
    # default) and say «5/5» (never announced). The announced signal (the log's SELL, M15 only) is drawn either way.
    # In selective mode the admitted plans are the announced ones: plain words, as before.
    for step, result in zip([60, 300, 900, 1800, 3600, 14400], results, strict=True):
        qualifier = " чиглэл" if step >= 3600 else ""
        buy = [base, "5/5 BUY" + qualifier, "arrowUp", "belowBar", "green"]
        sell = [base + 2*step, "5/5 SELL" + qualifier, "arrowDown", "aboveBar", "red"]
        announced = [[base, "SELL", "arrowDown", "aboveBar", "red"]] if step == 900 else []
        # On M15 the study BUY shares the announced SELL's candle: no study arrow is drawn there, of either side.
        study_buy = [] if announced else [buy]
        assert result["on"] == [*study_buy, *announced, sell]
        assert result["off"] == announced
        assert result["switching"] == result["foreign"] == []
        assert result["forming"] == [*study_buy, *announced]
        assert result["strictWaiting"] == []
        assert result["admitted"] == ([[base, "BUY", "arrowUp", "belowBar", "green"]] if step < 3600 else [])


def test_strict_study_uses_latest_closed_score_and_expires_without_suggesting_an_entry(tmp_path):
    script = js_parts("STEP", "currentStudyDescription") + """
const at=1800000000, nowSeconds=()=>at, fmtDateTime=String, tzText=()=>'UTC';
const state={tick:{feed:'ok',market_closed:false}};
const rows=[[-5,0],[5,0],[-3,0],[-5,60],[5,-1]].map(([score,age]) =>
  currentStudyDescription('M1',{asOf:at-age,score},'ready',{}));
process.stdout.write(JSON.stringify(rows));
"""
    rows = run_node(tmp_path, "strict_study.js", script)
    assert [row["badge"] for row in rows] == ["Буурах", "Өсөх", "—", "—", "—"]
    assert all(row["side"] == "" and "SELL" not in row["words"] and "BUY" not in row["words"] for row in rows)


def test_signal_availability_uses_the_processed_minute_clock_and_required_higher_closes(tmp_path):
    script = js_parts("STEP", "isNum", "ENTRY_INTERVALS", "SIGNAL_INTERVALS", "chartSignalFeedStatus") + """
const at=1800000000;
function status(tf, failures={}, observed=at) {
  const overview=['M1','M5','M15','M30','H1','H4'].map(timeframe=>
    ({timeframe, ready:!failures[timeframe], reason:failures[timeframe] || null}));
  return chartSignalFeedStatus({status:'ready', analysis:{timeframe:tf,as_of:at}, observed_at:observed,overview}, tf);
}
process.stdout.write(JSON.stringify([status('M30',{H1:'stale'}),status('M30',{H4:'unavailable'}),
  status('M30',{},at-60),status('M30',{},null),status('M30',{M1:'insufficient_bars',M5:'stale',M15:'unavailable'}),
  status('M15',{M30:'insufficient_bars'}),status('M5',{M1:'stale'}),status('M30',{M1:'unavailable'}),
  status('H1',{M1:'stale',H4:'stale'},at-60),status('H4',{M30:'unavailable',M1:'unavailable'},null)]));
"""
    assert run_node(tmp_path, "signal_feed_status.js", script) == [
        "stale", "unavailable", "stale", "warming_up", "ready", "warming_up", "stale", "unavailable", "ready", "ready",
    ]


def test_signal_status_keeps_the_last_dated_confirmation_during_waits_and_feed_errors(tmp_path):
    script = js_parts("ENTRY_INTERVALS", "SIGNAL_INTERVALS", "isNum", "STEP", "STRIP_FRESH_CANDLES", "agoShort",
                      "agoLong", "signalDescription", "renderPositionStatus", "renderChartSignalStatus") + SIGNAL_DOM + """
const at=1800000000, chart={tf:'M15'}, panels={positions:{error:null}}, state={source:{name:'binance',symbol:'XAUUSDT'}};
const nowSeconds=()=>at+30;
let data=null, positionsOn=false, zone='UTC';
const currentPositionData=()=>data, chartPositionData=()=>data;
const panelErrorText=()=>'error', staleWords=()=>'stale', fmtDateTime=t=>zone+'@'+t, tzText=()=>zone;
function read() {
  renderChartSignalStatus(); renderPositionStatus();
  const words=id=>{const n=$(id); return n.hidden ? '' : n.textContent;};
  return [words('chart-signal-status'), words('positions-status'), $('chart-signal-status').dataset.side];
}
const loading=read();
panels.positions.error={kind:'timeout'}; const error=read();
panels.positions.error=null; data={entries:[],signals:[],status:'ready',signalStatus:'warming_up'}; const warming=read();
data.signalStatus='ready'; const empty=read();
const signal={side:'BUY',signal_time:at,candle_time:at-900,timeframe:'M15'};
data.signals=[signal]; const off=read();
positionsOn=true; data.entries=[{box:{active:true,filled:true}}]; const active=read();
zone='UTC+8'; const moved=read();
data.signalStatus='stale'; const stale=read();
data.signalStatus='unavailable'; const unavailable=read();
panels.positions.error={kind:'timeout'}; const failed=read();
panels.positions.error=null; data.signalStatus='ready';
data.signals=[{...signal,origin:'legacy_m15'}]; const legacy=read();
data.signals=[{...signal,side:'SELL',signal_time:at+900},signal]; const next=read();
chart.tf='H4'; data.signals=[{...signal,timeframe:'H4',origin:'trend'}]; const higher=read();
chart.tf='D1'; const unsupported=read();
process.stdout.write(JSON.stringify({loading,error,warming,empty,off,active,moved,stale,unavailable,failed,legacy,next,higher,unsupported}));
"""
    got = run_node(tmp_path, "confirmed_signal_status.js", script)
    for key in ("loading", "error", "warming", "empty"):
        assert got[key][0] and got[key][2] == "" and "UTC@" not in got[key][0]
    assert len({got[k][0] for k in ("loading", "error", "warming", "empty")}) == 4
    assert "BUY" in got["off"][0] and "UTC@1800000000" in got["off"][0]
    assert got["active"][0] == got["off"][0] and got["off"][1:] == ["", "BUY"]
    assert "UTC+8@1800000000" in got["moved"][0]
    for k in ("stale", "unavailable", "failed", "legacy"):
        assert "BUY" in got[k][0] and "UTC+8@1800000000" in got[k][0] and got[k][0] != got["moved"][0]
    assert all(got[k][2] == "" for k in ("stale", "unavailable", "failed"))
    assert "M15" in got["legacy"][0] and "өмнөх" in got["legacy"][0]
    assert "SELL" in got["next"][0] and "UTC+8@1800000900" in got["next"][0]
    assert "BUY" in got["higher"][0] and "UTC+8@1800000000" in got["higher"][0]
    assert got["higher"][1:] == ["", "BUY"] and got["unsupported"] == ["", "", ""]


def test_six_signal_buttons_switch_intervals_and_clear_old_feed_directions(tmp_path):
    script = SIGNAL_RESPONSE + js_parts("ENTRY_INTERVALS", "SIGNAL_INTERVALS", "isNum", "STEP", "readChartSignals",
        "chartSignalFeedStatus", "readSignalOverview", "takePositions", "currentPositionData", "resetPositionFeed",
        "STRIP_FRESH_CANDLES", "agoShort", "agoLong", "signalDescription", "renderChartSignalStatus",
        "handleSignalPick") + SIGNAL_DOM + """
const at=1800000000, feed={source:'binance',symbol:'XAUUSDT',timeframe:'M1'};
const nowSeconds=()=>at+9*3600+600; // 9 h 10 min after every confirmation of this test
const state={source:{name:feed.source,symbol:feed.symbol}}, chart={tf:'M1'}, panels={positions:{seq:0}};
const feedMismatch=()=>false, rowFeedProblem=()=>false, fmtDateTime=t=>String(t), tzText=()=>'UTC';
const staleWords=()=>'stale',panelErrorText=()=>'error';
const response=withOverview({feed,status:'ready',observed_at:at,signals:[],rows:[]});
for (const [tf,side] of [['M1','BUY'],['M5','SELL'],['H1','SELL'],['H4','BUY']]) {
  response.latest_signals[tf]={timeframe:tf,side,candle_time:at-STEP[tf],signal_time:at,
    ...(['H1','H4'].includes(tf)?{origin:'trend'}:{})};
}
response.signals=[response.latest_signals.M1];
const m30=response.overview.find(r=>r.timeframe==='M30');
takePositions(response,'M1');
function read() {
  renderChartSignalStatus();
  return buttons.map(button=>({tf:button.dataset.signalTf, word:button.querySelector('strong').textContent,
    side:button.dataset.side || '', title:button.title, pressed:button.getAttribute('aria-pressed'),
    age:button.dataset.age || ''}));
}
const healthy=read();
Object.assign(m30,{ready:false,reason:'stale'}); takePositions(response,'M1');
const initial=read(), picked=[];
function pickTimeframe(tf) { picked.push(tf); chart.tf=tf; resetPositionFeed(); }
handleSignalPick({target:{closest:()=>buttons[4]},currentTarget:strip});
const selected=read(), detail=$('chart-signal-status').textContent;
state.source={...state.source,symbol:'OTHER'};
const foreign=read();
resetPositionFeed(true);
const cleared=read();
process.stdout.write(JSON.stringify({healthy,initial,picked,selected,detail,foreign,cleared}));
"""
    got = run_node(tmp_path, "signal_overview.js", script)
    assert [item["tf"] for item in got["initial"]] == ["M1", "M5", "M15", "M30", "H1", "H4"]
    # Changed on purpose (2026-12-16): outside selective mode a button names a 5/5 study result, «5/5 BUY».
    # Changed on purpose (2026-12-17): with its age, faded once older than 4 candles of its interval (all of
    # them here, 9 h on: H4 is 4 × 4 h = 16 h, so not yet).
    assert [item["word"] for item in got["healthy"]] == ["5/5 BUY · 9 цаг", "5/5 SELL · 9 цаг", "Хүлээж байна",
                                                         "Хүлээж байна", "5/5 SELL · 9 цаг", "5/5 BUY · 9 цаг"]
    assert [item["age"] for item in got["healthy"]] == ["old", "old", "", "", "old", ""]
    assert "(9 цагийн өмнө)" in got["healthy"][0]["title"]
    # The stale M30 blocks lower entries, while H1/H4 retain their own trend observations.
    assert all(item["side"] == "" for item in got["initial"][:4])
    assert all("Хоцорсон" in item["word"] for item in got["initial"][:4])
    assert [item["side"] for item in got["initial"][4:]] == ["SELL", "BUY"]
    assert got["picked"] == ["H1"] and [b["pressed"] for b in got["selected"]].count("true") == 1
    assert got["selected"][4]["pressed"] == "true" and "SELL" in got["detail"] and "1800000000" in got["detail"]
    for group in ("foreign", "cleared"):
        assert all(item["side"] == "" and "1800000000" not in item["title"] for item in got[group])


def test_interval_switch_discards_inflight_results_and_never_requests_unsupported_timeframes(tmp_path):
    script = SIGNAL_RESPONSE + js_parts("ENTRY_INTERVALS", "SIGNAL_INTERVALS", "PANEL_EVERY_MS", "STEP", "readChartSignals",
                      "chartSignalFeedStatus", "readSignalOverview", "isNum", "runPanelJob",
                      "pollPositionStudy", "resetPositionFeed", "takePositions", "currentPositionData",
                      "chartPositionData", "chartPositionEntries") + """
const feed = {source:'binance',symbol:'XAUUSDT'};
const chart = {tf:'M1',loadedTf:'M1',info:feed};
const state = {source:{name:feed.source,symbol:feed.symbol}};
const panels = {positions:{seq:0}}, queue = [], urls = [], delays = [];
const getJSON = url => { urls.push(url); return new Promise(resolve => queue.push(resolve)); };
const panelDue = (_,delay) => {delays.push(delay); return true; };
const positionsOn = false, safe = fn=>fn(), renderPositionStatus=()=>{}, refreshFocusedPosition=()=>{};
const renderChartSignalStatus = ()=>{};
const nowSeconds=()=>0, updateMarkers=()=>{}, requestPositionRedraw=()=>{}, feedMismatch=()=>false, rowFeedProblem=()=>false;
class AuthError extends Error {}
const at = 1800000000;
const answer = tf => withOverview({feed:{...feed,timeframe:tf},status:'ready', observed_at:at, rows:[],
  signals:[{timeframe:tf,side:'BUY',signal_time:at,candle_time:at-STEP[tf],...(['H1','H4'].includes(tf)?{origin:'trend'}:{})}]});
(async () => {
  const first = pollPositionStudy();
  chart.tf = 'M5'; resetPositionFeed();
  const second = pollPositionStudy();
  queue[1](answer('M5')); await second;
  currentPositionData().entries.push({id:'M5-only'});
  const before = chartPositionEntries(); // M5 data arrived but M1 candles are still loaded
  const beforeSignals = chartPositionData();
  chart.loadedTf = 'M5';
  queue[0](answer('M1')); await first;
  const accepted = chartPositionEntries().map(row => row.id);
  chart.tf = chart.loadedTf = 'M15'; resetPositionFeed();
  const third = pollPositionStudy();
  chart.tf = chart.loadedTf = 'M30'; resetPositionFeed();
  const fourth = pollPositionStudy(); queue[3](answer('M30')); await fourth;
  queue[2](answer('M15')); await third;
  const finalTf = currentPositionData().feed.timeframe;
  const finalSignal = chartPositionData().signals[0].timeframe;
  const rows = chartPositionEntries();
  chart.tf=chart.loadedTf='H1'; resetPositionFeed();
  const fifth=pollPositionStudy();
  chart.tf=chart.loadedTf='H4'; resetPositionFeed();
  const sixth=pollPositionStudy(); queue[5](answer('H4')); await sixth;
  queue[4](answer('H1')); await fifth;
  const higher=[chartPositionData().signals[0].timeframe,chartPositionEntries()];
  chart.tf=chart.loadedTf='D1'; resetPositionFeed();
  const daily=pollPositionStudy(); queue[6](answer('M15')); await daily;
  const unsupported=[chartPositionData(),chartPositionEntries()];
  process.stdout.write(JSON.stringify({urls,delays,before,beforeSignals,accepted,rows,finalTf,finalSignal,higher,unsupported}));
})();
"""
    result = run_node(tmp_path, "study_races.js", script)
    assert result["urls"] == [f"/api/timeframe-positions?tf={tf}" for tf in ("M1", "M5", "M15", "M30", "H1", "H4", "M15")]
    assert all(0 < delay < 60_000 for delay in result["delays"])
    assert result["before"] == [] and result["higher"] == ["H4", []] and result["unsupported"] == [None, []]
    assert result["beforeSignals"] is None and result["finalSignal"] == result["finalTf"] == "M30"
    assert result["accepted"] == ["M5-only"] and result["rows"] == []


def test_position_mode_uses_the_normal_chart_timeframe_controls():
    assert 'id="positions-toggle"' in PAGE
    assert 'id="tf-quick"' in PAGE and 'id="tf-menu"' in PAGE
    assert 'id="study-overview"' not in PAGE and 'data-study=' not in PAGE
    assert 'id="study-ema-key"' not in PAGE and 'class="position-rules"' not in PAGE
    assert 'id="chart-signal-status"' in PAGE
    assert 'id="chart-signal-strip"' in PAGE
    # Changed on purpose (2026-12-16): the strip says it is a study, not announced signals.
    assert 'id="chart-selected-direction"' in PAGE and "5/5 шинжилгээ (дохио биш)" in PAGE
    assert all(PAGE.count(f'data-signal-tf="{tf}"') == 1 for tf in ["M1", "M5", "M15", "M30", "H1", "H4"])


@pytest.mark.parametrize("tf", ["M1", "M30"])
def test_selection_shows_hold_for_unverified_or_stale_and_only_shows_the_current_closed_call(tmp_path, tf):
    script = js_parts("STEP", "ENTRY_INTERVALS", "SIGNAL_INTERVALS", "currentPositionData", "chartPositionData",
                      "fmtCount", "selectiveMode", "renderDirectionSelection") + f"\nconst tf='{tf}';\n" + """
const at=1800000000, base={timeframe:tf,signal_time:at,side:'BUY'};
const feed={source:'binance',symbol:'XAUUSDT',timeframe:tf};
const state={source:{name:'binance',symbol:'XAUUSDT'},tick:{feed:'ok',market_closed:false,selective_only:true}};
const chart={tf,loadedTf:tf,info:feed,bars:[{time:at-STEP[tf],closed:true},{time:at,closed:false}]};
const data={feed,signals:[base],entries:[],signalStatus:'ready',asOf:at,selectiveOnly:true};
const panels={positions:{data}}, node={dataset:{}}, $=()=>node;
const show=(n,v)=>{n.hidden=!v;}, setText=(n,v)=>{n.text=v;};
let now=at; const nowSeconds=()=>now, fmtDateTime=String, tzText=()=>'UTC';
function read(){renderDirectionSelection(); return [node.text,node.dataset.side,node.hidden];}
const check=data.selection={status:'unverified',cutoff:.70,selected_signal:null,assessed:1314,selected:0,scored:0,correct:0};
const unverified=read();
Object.assign(check,{status:'selected',selected_signal:base,selected:280,scored:135,correct:115});
const noSlot=read();
data.entries.push({qualified:true,picked:{time:at,side:'BUY'}});
const active=read();
const rejected=[noSlot];
for (const [obj,key,value] of [
  [chart,'loadedTf','H1'],[chart,'stale',true],[chart,'bars',[]],[data,'asOf',at-60],[data,'signalStatus','stale'],
  [check,'cutoff',.69],[check,'selected_signal',{...base,timeframe:'M5'}],[check,'selected_signal',{...base,side:'SELL'}],
  [check,'correct',140],[state.tick,'market_closed',true],[state.tick,'feed','down'],[state,'lost',true],
  [panels.positions,'error',{}],[state.source,'symbol','OTHER'],[data,'selection',null],
]) {
  const saved=obj[key];obj[key]=value; rejected.push(read());obj[key]=saved;
}
now+=60; rejected.push(read());
chart.tf='M3'; const hidden=read();
process.stdout.write(JSON.stringify({unverified,active,rejected,hidden}));
"""
    result = run_node(tmp_path, "selected_direction.js", script)
    text, side, hidden = result["unverified"]
    assert "1,314" in text and "0 нь шалгарсан" in text and "70%" in text and "түр зогссон" in text
    assert not side and not hidden
    assert result["active"][1:] == ["BUY", False] and "1800000000" in result["active"][0]
    assert all(not row[1] and "BUY" not in row[0] and "SELL" not in row[0] for row in result["rejected"])
    assert result["hidden"] == ["", "", True]


def test_only_one_box_shows_detailed_prices_at_a_time(tmp_path):
    script = js_parts("isNum", "positionOverlayRows") + """
const entries = [{picked:{},box:{sl:null,filled:false}}, {picked:{},box:{sl:98,active:true}},
                 {picked:{},box:{sl:108,filled:true}}, {picked:{},box:{sl:95,filled:true}}];
const chartPositionEntries = () => entries, focus = {row:null};
const stops = () => positionOverlayRows().filter(row=>row.detail).map(row=>row.sl);
const active = stops();
focus.row = entries[3].picked;
const focused = stops();
focus.row = entries[0].picked;
entries[1].box.active = false;
process.stdout.write(JSON.stringify([active,focused,stops()]));
"""
    assert run_node(tmp_path, "position_details.js", script) == [[98], [95], [108]]
