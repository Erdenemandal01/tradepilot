"""The chart's Long/Short overlay, exercised with the same price and time conversions as the page."""

from __future__ import annotations

from backend.tests.test_page_text import js_parts, run_node


def test_long_and_short_draw_opposite_sides_of_entry_without_adding_candles(tmp_path):
    script = js_parts("pick", "isNum", "STEP", "MONTHS", "WEEK_OFFSET", "MONO", "candleOpen", "nextOpen",
                      "toChartTime", "logicalX", "positionEdge", "positionSpan", "paintPosition",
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
const target = {useMediaCoordinateSpace: f => f({context: ctx, mediaSize: {width: 200, height: 200}})};
const plan = {start: at + step, end: at + 3 * step, zoneStart: at + step, zoneEnd: at + 3 * step,
  zoneLow: 99, zoneHigh: 101, entry: 100, focused: false};
function positionOverlayRows() { return [row]; }
initPositionOverlay();
function draw(side, tp, sl, filled = false) {
  calls.length = 0;
  row = {...plan, side, tp, sl, filled};
  for (const view of primitive.paneViews()) view.renderer().draw(target);
  return calls.slice();
}
const long = draw('BUY', 118, 94), short = draw('SELL', 82, 106), planDash = dash;
const entered = draw('BUY', 118, 94, true), filledDash = dash;
chart.loadedTf = 'H1';
const switching = draw('BUY', 118, 94);
chart.loadedTf = 'M15';
positionsOn = false;
process.stdout.write(JSON.stringify([long, short, entered, bars.length, switching, draw('BUY', 118, 94),
                                     planDash, filledDash, text]));
"""
    long, short, entered, candle_count, switching, hidden, plan_dash, filled_dash, labels = run_node(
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
    assert filled == [True, True, at + 900, at + 3600, 100.5, 88.5, 106.5, at, at + 900, 99, 101]
    assert open_end == at + 7200 and unobserved_end == at + 900
    assert not missed["filled"] and "оролтгүй" in missed["label"]
    assert all(missed[field] is None for field in ("start", "end", "entry", "tp", "sl"))
    assert (missed["zoneStart"], missed["zoneEnd"]) == (at, at + 1800)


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
process.stdout.write(JSON.stringify([span(2, 3), span(1, 4), span(-2, 5), span(4.5, 4.5), span(7, 8)]));
"""
    assert run_node(tmp_path, "position_spans.js", script) == [
        None, {"left": 10, "right": 30}, {"left": 0, "right": 45}, {"left": 40, "right": 41}, None,
    ]


def test_journal_replaces_the_matching_live_plan_and_filters_other_feeds(tmp_path):
    script = js_parts("pick", "isNum", "DASH", "EXIT_WORDS", "focusRowOf", "positionOverlayRow",
                      "positionOverlayRows", "rowFeedProblem", "feedMismatch") + """
const at = 1800000000;
const plan = {side: 'BUY', time: at, expires_at: at + 1800, entry: 100,
              zone_low: 99, zone_high: 101, tp: 112, sl: 94};
const fill = {...plan, signal_time: at, source: 'binance', source_symbol: 'XAUUSDT', outcome: {
  state: 'uncertain', fill_time: at + 300, fill_price: 100.5, take_profit: 112.5, stop_loss: 94.5,
  uncertain_time: at + 2700
}};
const other = {...fill, signal_time: at - 900, source_symbol: 'PAXGUSDT'};
const state = {snap: {log: [plan]}, tick: {card: {...plan, kind: 'signal'}},
               source: {name: 'binance', symbol: 'XAUUSDT'}, timeframe: 'M15'};
const feed = {source: 'binance', symbol: 'XAUUSDT', timeframe: 'M15'};
const chart = {info: feed};
const positionJournal = {rows: [other, fill], feed, observedAt: at + 3600};
const focus = {row: null, observedAt: null};
function sourceFull() { return state.source.name + ' ' + state.source.symbol; }
function getRows() {
  return positionOverlayRows().map(p => [p.filled, p.focused, p.entry, p.end]);
}
const matched = getRows();
positionJournal.feed = {...feed, symbol: 'PAXGUSDT'};
const wrongFeed = getRows();
positionJournal.feed = feed;
focus.row = focusRowOf(fill);
focus.observedAt = positionJournal.observedAt;
const focused = getRows();
chart.info = {...feed, symbol: 'PAXGUSDT'};
process.stdout.write(JSON.stringify([matched, wrongFeed, focused, getRows()]));
"""
    matched, wrong_feed, focused, wrong_chart = run_node(tmp_path, "position_selection.js", script)
    assert matched == [[True, False, 100.5, 1_800_002_700]]
    assert wrong_feed == [[False, False, 100, 1_800_001_800]]
    assert focused == [[True, True, 100.5, 1_800_002_700]]
    assert wrong_chart == []
