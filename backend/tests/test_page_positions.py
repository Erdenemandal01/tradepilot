"""The chart's Long/Short overlay, exercised with the same price and time conversions as the page."""

from __future__ import annotations

from backend.tests.test_page_text import FAKE_DOM, js_parts, run_node


def test_long_and_short_draw_opposite_sides_of_entry_without_adding_candles(tmp_path):
    script = js_parts("pick", "isNum", "DASH", "STEP", "MONTHS", "WEEK_OFFSET", "MONO", "candleOpen", "nextOpen",
                      "fmtPrice", "positionZoneLabel", "toChartTime", "logicalX", "positionEdge", "positionSpan", "paintPosition",
                      "initPositionOverlay", "drawPositionOverlay") + """
const at = 1800000000, step = 900;
const bars = [0, 1, 2].map(i => ({time: at + i * step}));
let primitive = null, positionsOn = true, row = null;
const chart = {bars, tf: 'M15', loadedTf: 'M15', shift: 8 * 3600,
  index: new Map(bars.map((bar, i) => [bar.time, i])),
  series: {priceToCoordinate: p => 200 - p, attachPrimitive: p => { primitive = p; }}};
const scale = {
  logicalToCoordinate: i => 20 + i * 18,
  timeToIndex: t => chart.index.get(t - chart.shift) ?? null,
};
chart.api = {timeScale: () => scale};
const calls = [];
let dash = [], text = [];
const ctx = {
  save() {}, restore() {}, fillText(s) { text.push(s); },
  beginPath() {}, moveTo() {}, lineTo() {}, stroke() {}, setLineDash(parts) { dash = parts; },
  measureText(s) { return {width: 6 * s.length}; },
  fillRect(x, y, w, h) { calls.push([this.fillStyle, x, y, w, h]); }
};
const target = {useMediaCoordinateSpace: f => f({context: ctx, mediaSize: {width: 500, height: 200}})};
const plan = {start: at + step, end: at + 3 * step, zoneStart: at + step, zoneEnd: at + 3 * step,
  zoneLow: 99, zoneHigh: 101, entry: 100, focused: false};
function positionOverlayRows() { return [row]; }
function drawTimeframeAnalysis() {}
initPositionOverlay();
function draw(side, tp, sl, filled = false, extra = {}) {
  calls.length = 0;
  row = {...plan, side, tp, sl, filled, ...extra};
  for (const view of primitive.paneViews()) view.renderer().draw(target);
  return calls.slice();
}
const long = draw('BUY', 118, 94), short = draw('SELL', 82, 106), planDash = dash;
const entered = draw('BUY', 118, 94, true), filledDash = dash;
const historicalLabels = text.slice();
function drawActive(filled, closes) {
  text = [];
  const end = plan.start + closes * step;
  const shapes = draw('BUY', 118, 94, filled, {active: true, qualified: true, end, zoneEnd: end});
  return {shapes, labels: text.slice()};
}
const pending = drawActive(false, 1);
const firstClose = drawActive(true, 1), nextClose = drawActive(true, 2);
chart.loadedTf = 'H1';
const switching = draw('BUY', 118, 94);
chart.loadedTf = 'M15';
positionsOn = false;
process.stdout.write(JSON.stringify([long, short, entered, bars.length, switching, draw('BUY', 118, 94),
                                     planDash, filledDash, historicalLabels, pending, firstClose, nextClose]));
"""
    long, short, entered, candle_count, switching, hidden, plan_dash, filled_dash, labels, pending, first, later = run_node(
        tmp_path, "position_paint.js", script)
    assert candle_count == 3 and switching == hidden == []
    assert plan_dash and filled_dash == [] and labels == ["Long", "Short", "Long"]
    # Both plans start at the same closed M15 signal and end two intervals later,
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
    for painted, width, wording in [(pending, 18, "Орох бүс"), (first, 18, "Орсон бүс"), (later, 36, "Орсон бүс")]:
        assert rectangle(painted["shapes"], 99, 2)[3] == width
        label_text = " ".join(painted["labels"])
        assert wording in label_text and "99.00" in label_text and "101.00" in label_text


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
    assert not missed["filled"] and "оролтгүй" in missed["label"]
    assert all(missed[field] is None for field in ("start", "end", "entry", "tp", "sl"))
    assert (missed["zoneStart"], missed["zoneEnd"]) == (at, at + 1800)


def test_refresh_extends_the_same_filled_entry_band_until_its_exit(tmp_path):
    script = js_parts("pick", "isNum", "STUDY_INTERVALS", "ENTRY_INTERVALS", "EXIT_WORDS", "focusRowOf", "positionOverlayRow", "takePositions",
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
    takePositions({feed, overview:[], analysis:{timeframe:'M15',ema:[]},status:'ready',
      observed_at: at + close * step, rows: [{...row, outcome}]}, 'M15');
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
                      "toChartTime", "logicalX", "positionEdge", "positionSpan") + """
const at = 1800000000, step = 900;
const bars = [0, 1, 4, 5].map(i => ({time: at + i * step}));
const index = new Map(bars.map((bar, i) => [bar.time, i]));
const chart = {bars, index, shift: 28800, loadedTf: 'M15'};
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
    script = js_parts("pick", "isNum", "DASH", "EXIT_WORDS", "focusRowOf", "positionOverlayRow",
                      "positionOverlayRows", "rowFeedProblem", "feedMismatch", "takePositions",
                      "STUDY_INTERVALS", "ENTRY_INTERVALS", "chartStudyData",
                      "currentPositionData", "chartPositionEntries", "focusSignal", "refreshFocusedPosition",
                      "updateMarkers", "focusMarkers", "togglePositions") + """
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
               index: new Set([at, at + 900]), markers: {setMarkers: list => { markers = list; }}};
const panels = {positions: {data: null}, legs: {recent: null}};
const focus = {lines: [], row: null}, COLOR = {history: 'blue'};
let positionsOn = true, markers = [];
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
  return {boxes: positionOverlayRows().map(p => [p.focused, p.entry, p.end, p.label]),
          sides: markers.map(m => m.side || m.id), lines: focus.lines.length};
}
focusSignal(skipped);
const loading = read();
const response = {feed, overview:[], analysis:{timeframe:'M15',ema:[]},status:'ready',observed_at:at + 3600};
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
togglePositions();
const on = read();
chart.info = {...feed, symbol: 'PAXGUSDT'};
const wrongChart = read();
chart.info = feed;
takePositions({...response, rows: []}, 'M15');
refreshFocusedPosition();
process.stdout.write(JSON.stringify([loading, ignored, accepted, otherVersion, off, on, wrongChart, read()]));
"""
    loading, ignored, accepted, other_version, off, on, wrong_chart, empty = run_node(tmp_path, "position_selection.js", script)
    assert loading == wrong_chart == empty == {"boxes": [], "sides": [], "lines": 0}
    label = "Long · 5/5 · симуляц · тодорхойгүй"
    assert ignored == other_version == on == {"boxes": [[False, 100.5, 1_800_002_700, label]], "sides": ["BUY"], "lines": 0}
    assert accepted == {"boxes": [[True, 100.5, 1_800_002_700, label]], "sides": ["BUY", "focus:fill"], "lines": 0}
    assert off["sides"] == ["BUY", "SELL"] and off["lines"] == 4


def test_position_status_distinguishes_empty_history_from_a_failed_refresh(tmp_path):
    script = js_parts("STUDY_INTERVALS", "ENTRY_INTERVALS", "pick", "isNum", "DASH", "fmtPrice", "positionZoneLabel", "renderPositionStatus") + """
let data = null, words = [];
const chart = {tf:'M15'}, renderStudyOverview=()=>{}, show=()=>{};
const panels = {positions: {error: null}};
const currentPositionData = () => data, $ = () => ({}), setText = (_, text) => words.push(text);
const panelErrorText = () => 'error', staleWords = () => 'stale';
renderPositionStatus();
panels.positions.error = {kind: 'timeout'};
renderPositionStatus();
data = {entries: [], analysis:{ready:false}, overview:['M30','H1','H4'].map(timeframe=>({timeframe,ready:true,side:'HOLD'})), observedAt: null}; panels.positions.error = null;
renderPositionStatus();
data.observedAt = 1800000000;
data.analysis.ready = true;
renderPositionStatus();
data.entries.push({});
renderPositionStatus();
const active = {active: true, qualified: true, side: 'SELL', zoneLow: 99, zoneHigh: 101, entry: 100, sl: 106.1, stopBasis:'atr', stopAtr:1.5};
data.entries = [{box: {...active, filled: false}}];
renderPositionStatus();
data.entries[0].box = {...active, filled:true, sl:105.9, stopBasis:'confirmed_swing'};
renderPositionStatus();
panels.positions.error = {kind: 'timeout'};
renderPositionStatus();
process.stdout.write(JSON.stringify(words));
"""
    loading, error, no_candles, waiting, idle, pending, filled, stale = run_node(tmp_path, "position_status.js", script)
    assert [loading, error, no_candles, waiting, idle, stale] == [
        "M15 · Шинжилгээ ачаалж байна…", "error", "M15 · Шинжилгээнд 300 дараалсан хаалт хэрэгтэй.",
        "M15 · Дараагийн тохирох 5/5 дохиог хүлээж байна.", "M15 · Дараагийн тохирох 5/5 дохиог хүлээж байна.", "stale · error",
    ]
    assert "Орох бүс" in pending and "Орсон бүс" in filled
    assert all("99.00" in status and "101.00" in status for status in (pending, filled))
    assert "100.00" in filled
    assert "Төлөвлөсөн SL 106.10 (1.5 × ATR)" in pending
    assert "Байрлалын SL 105.90 (батлагдсан оргил)" in filled


def test_interval_switch_discards_inflight_results_and_never_requests_unsupported_timeframes(tmp_path):
    script = js_parts("ENTRY_INTERVALS", "STUDY_INTERVALS", "PANEL_EVERY_MS", "isNum", "runPanelJob",
                      "pollPositionStudy", "resetPositionFeed", "takePositions", "currentPositionData",
                      "chartStudyData", "chartPositionEntries") + """
const feed = {source:'binance',symbol:'XAUUSDT'};
const chart = {tf:'M1',loadedTf:'M1',info:feed};
const state = {source:{name:feed.source,symbol:feed.symbol}};
const panels = {positions:{seq:0}}, queue = [], urls = [], delays = [];
const getJSON = url => { urls.push(url); return new Promise(resolve => queue.push(resolve)); };
const panelDue = (_,delay) => {delays.push(delay); return true; };
const positionsOn = true, safe = fn=>fn(), renderPositionStatus=()=>{}, refreshFocusedPosition=()=>{};
const nowSeconds=()=>0, updateMarkers=()=>{}, requestPositionRedraw=()=>{}, feedMismatch=()=>false;
class AuthError extends Error {}
const answer = tf => ({feed:{...feed,timeframe:tf},analysis:{timeframe:tf,ema:[]},
  overview:[],status:'ready',observed_at:900,rows:[{timeframe:'M1',id:'old'}]});
(async () => {
  const first = pollPositionStudy();
  chart.tf = 'H4'; resetPositionFeed();
  const second = pollPositionStudy();
  queue[1](answer('H4')); await second;
  const before = chartStudyData(); // H4 data arrived but M1 candles are still loaded
  chart.loadedTf = 'H4';
  queue[0](answer('M1')); await first;
  const tf = chartStudyData().feed.timeframe;
  const rows = chartPositionEntries();
  chart.tf = 'D1'; resetPositionFeed(); pollPositionStudy();
  process.stdout.write(JSON.stringify({urls,delays,before,tf,rows,unsupported:currentPositionData()}));
})();
"""
    result = run_node(tmp_path, "study_races.js", script)
    assert result["urls"] == ["/api/timeframe-positions?tf=M1", "/api/timeframe-positions?tf=H4"]
    assert all(0 < delay < 60_000 for delay in result["delays"])
    assert result["before"] is result["unsupported"] is None
    assert result["tf"] == "H4" and result["rows"] == []


def test_context_chart_draws_only_its_own_closed_candle_analysis(tmp_path):
    script = js_parts("ENTRY_INTERVALS", "isNum", "STEP", "drawTimeframeAnalysis") + """
const chart = {tf:'H1', bars:[0,3600,10800], index:new Set([0,3600,10800]),
  api:{timeScale:()=>({timeToCoordinate:t=>t/3600})}, series:{priceToCoordinate:v=>200-v}};
const study = {ready:true,side:'BUY',as_of:14400,levels:{zone_low:99,zone_high:101},
  ema:[0,3600,10800].map((time,i)=>({time,ema20:100+i,ema50:90+i}))};
let positionsOn = true, status = 'ready', lines=[], moves=[], fills=[], bounds=[];
const toChartTime=t=>t, chartStudyData=()=>({analysis:study,status});
const positionSpan=(start,end)=>{bounds.push([start,end]);return {left:4,right:6}};
const ctx={save(){},restore(){},beginPath(){},stroke(){},setLineDash(){}, moveTo:x=>moves.push(x),
  lineTo:x=>lines.push(x),fillRect:(x,y,w,h)=>fills.push([x,y,w,h])};
const target={useMediaCoordinateSpace:f=>f({context:ctx,mediaSize:{width:400}})};
drawTimeframeAnalysis(target);
const high = [moves,lines,fills,bounds];
bounds=[]; fills=[];
status='stale'; drawTimeframeAnalysis(target);
chart.tf='M5';status='ready';drawTimeframeAnalysis(target);
process.stdout.write(JSON.stringify({high,unexpected:fills}));
"""
    result = run_node(tmp_path, "study_drawing.js", script)
    moves, lines, fills, bounds = result["high"]
    assert moves[:4] == [0, 3, 0, 3] and lines[:2] == [1, 1]  # the missing H1 candle breaks each EMA
    assert fills[0] == [4, 99, 2, 2] and bounds == [[14400, 21600]]
    assert result["unexpected"] == []  # no context rectangle on a fast trade chart or stale context data


def test_current_candle_readiness_counts_each_named_condition_once(tmp_path):
    script = FAKE_DOM + js_parts("CONDITIONS", "positionVoteText", "renderReasons", "el") + """
const state = {snap: null}, view = {reasonsKey: null};
const renderSnapBox = () => {}, fmtScore = String, toneOf = () => 'muted', metaText = () => '';
const condNode = () => el('span');
const ids = Object.keys(CONDITIONS);
const rows = values => values.map((value, i) => ({id: ids[i], value}));
function reason(conditions) {
  state.snap = {reasons: {conditions, score: 3}};
  renderReasons();
  return $('reasons-body').children.find(node => node.textContent.startsWith('Симуляцын шалгуур')).textContent;
}
const mixed = rows([1, 1, -1, 1, 1]);
const duplicate = [...mixed.slice(0, -1), mixed[0]];
const unknown = [...mixed.slice(0, -1), {id: 'other', value: 1}];
process.stdout.write(JSON.stringify([reason(mixed), reason(rows([-1, -1, -1, -1, -1])),
  reason(rows([0, 1, -1, 0, 0])), reason(mixed.slice(1)), reason(duplicate), reason(unknown),
  reason(rows([1, 1, 1, 1, '1'])), reason(null)]));
"""
    actual = run_node(tmp_path, "vote_counts.js", script)
    prefix = "Симуляцын шалгуур · "
    assert actual[:3] == [prefix + "Long 4/5 · Short 1/5", prefix + "Long 0/5 · Short 5/5",
                          prefix + "Long 1/5 · Short 1/5"]
    assert actual[3:] == [prefix + "Таван нөхцөлийн мэдээлэл бүрэн бус."] * 5
