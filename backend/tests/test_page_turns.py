"""The chart's reversal study can use only completed candles through confirmation."""

from backend.tests.test_page_text import MARKET_PARTS, js_parts, run_node


STUDY = js_parts("pick", "isNum", "STEP", "MONTHS", "nextOpen", "validBar", "chartTurns") + """
const assert = require('node:assert/strict');
const flat = [100, 101, 99, 100];
const bottom = [...Array(15).fill(flat), [100, 101, 94, 95], [95, 97, 94.5, 96], [96, 100, 95, 99]];
const top = bottom.map(([o,h,l,c]) => [200-o, 200-l, 200-h, 200-c]);
function bars(prices, tf = 'M1') {
  return prices.map(([open, high, low, close], i) => ({
    time: i * STEP[tf], open, high, low, close, closed: true,
  }));
}
"""


def test_turn_marks_the_second_closed_neighbour_and_stays_there(tmp_path):
    assert run_node(tmp_path, "turn-time.cjs", STUDY + """
      for (const [prices, side, price] of [[bottom, 'BUY', 94], [top, 'SELL', 106]]) {
        for (const tf of ['M1', 'M5', 'M15', 'M30', 'H1', 'H4']) {
          const rows = bars(prices, tf);
          for (const n of [16, 17]) assert.deepEqual(chartTurns(rows.slice(0,n), tf), []);
          rows[17].closed = false;
          assert.deepEqual(chartTurns(rows, tf), []);
          rows[17].closed = true;
          const expected = {side, price, pivotTime: 15 * STEP[tf], time: 17 * STEP[tf]};
          assert.deepEqual(chartTurns(rows, tf), [expected]);
          const later = bars([...prices, [100, 120, 80, 100], ...top, ...bottom], tf);
          assert.deepEqual(chartTurns(later, tf)[0], expected);
        }
      }
      console.log(true);
    """) is True


def test_turn_requires_contiguous_valid_candles_and_recovers_after_a_gap(tmp_path):
    assert run_node(tmp_path, "turn-window.cjs", STUDY + """
      for (const damage of [
        rows => rows.splice(11, 1),
        rows => rows[11].closed = false,
        rows => rows[11].low = 102,
        rows => rows[11].close = NaN,
      ]) {
        const rows = bars([flat, flat, ...bottom]);
        damage(rows);
        assert.deepEqual(chartTurns(rows, 'M1'), []);
      }
      const rows = bars([...bottom.slice(0, 12), flat, ...bottom]);
      rows.splice(12, 1);
      assert.deepEqual(chartTurns(rows, 'M1').map(t => t.time), [30 * 60]);
      console.log(true);
    """) is True


def test_turn_rejects_noise_ambiguous_extremes_and_weak_closes(tmp_path):
    assert run_node(tmp_path, "turn-filters.cjs", STUDY + """
      // Before the pivot the mean true range is 2.
      for (const tail of [
        [[100, 103, 94, 95], bottom[16], bottom[17]], // both a high and a low
        [[100, 101, 98, 98.5], [98.5, 99, 98.2, 98.7], [98.7, 101, 98.5, 100.5]], // shallow dip
        [[100, 101, 96, 97], [97, 98, 96.5, 97], [97, 100, 96.5, 100]], // under 3 average ranges
        [bottom[15], [95, 95.2, 94.5, 95], [95, 96, 94.9, 95.5]], // weak rebound
        [bottom[15], bottom[16], [96, 100, 95, 97]], // wick only past the first high
        [bottom[15], bottom[16], [100, 100, 95, 99]], // bearish body
        [bottom[15], bottom[16], [96, 100, 93, 99]], // new low before confirmation
      ]) assert.deepEqual(chartTurns(bars([...bottom.slice(0, 15), ...tail]), 'M1'), []);
      console.log(true);
    """) is True


def test_delayed_reversal_requires_a_break_before_expiry_and_holds_the_extreme(tmp_path):
    assert run_node(tmp_path, "turn-delay.cjs", STUDY + """
      const pause = [96, 98, 95, 96.5], rise = [96.5, 100, 95, 99];
      for (const delay of [3, 4, 5]) {
        const prices = [...bottom.slice(0, 17), ...Array(delay-2).fill(pause), rise];
        for (const side of ['BUY','SELL']) {
          const rows = bars(side === 'BUY' ? prices : prices.map(([o,h,l,c])=>[200-o,200-l,200-h,200-c]));
          const turns = chartTurns(rows, 'M1');
          assert.deepEqual(turns.map(t => [t.side,t.time-t.pivotTime]), delay > 4 ? [] : [[side,delay*60]]);
          rows.at(-1).closed = false;
          assert.deepEqual(chartTurns(rows, 'M1'), []);
        }
      }
      for (const invalid of [[96,100,95,96.5],[96,98,93,96.5]]) {
        const rows = bars([...bottom.slice(0,17),pause,invalid,rise]);
        assert.deepEqual(chartTurns(rows,'M1'),[]); // previous wick blocks the close, or the pivot broke
      }
      console.log(true);
    """) is True


def test_same_swing_does_not_repeat_and_opposing_pivot_rearms_it(tmp_path):
    assert run_node(tmp_path, "turn-repeat.cjs", STUDY + """
      const rows = bars([...bottom, [99, 100, 91, 92], [92, 94, 91.5, 93], [93, 98, 92, 97],
                         ...top.slice(15), ...bottom]);
      assert.deepEqual(chartTurns(rows, 'M1').map(t => [t.time / 60, t.side]),
                       [[17, 'BUY'], [23, 'SELL'], [41, 'BUY']]);
      console.log(true);
    """) is True


def test_independent_deeper_extreme_can_replace_an_invalidated_one(tmp_path):
    assert run_node(tmp_path, "turn-independent.cjs", STUDY + """
      const lower = n => bottom.slice(15).map(row => row.map(p => p - n));
      for (const [gap, distance, count] of [[11, 10, 1], [15, 3, 1], [15, 10, 2]]) {
        const prices = [...bottom, ...Array(gap).fill(flat), ...lower(distance)];
        for (const series of [prices, prices.map(([o,h,l,c])=>[200-o,200-l,200-h,200-c])]) {
          assert.equal(chartTurns(bars(series), 'M1').length, count);
        }
      }
      console.log(true);
    """) is True


CHART = STUDY + js_parts(
    "ENTRY_INTERVALS", "SIGNAL_INTERVALS", "toChartTime", "markerOf", "againMarker", "updateMarkers",
    "addTurnMarkers", "renderTurnDetail", "show", "setText", "syncTurnSpacing", "toggleTurns",
    *MARKET_PARTS,
) + """
const state = {source:{name:'binance', symbol:'XAUUSDT'}, tick:{selective_only:true}};
const data = {signals:[], entries:[], selectiveOnly:true};
const chartPositionData = () => data, positionsOn = true, COLOR = {up:'green',down:'red'};
const node = {hidden:true, dataset:{}}, button = {setAttribute(k,v){this[k] = v;}};
const $ = id => id === 'turns-toggle' ? button : id === 'turn-detail' ? node : null;
const fmtDateTime = String, fmtPrice = String, tzText = () => 'UTC';
const safe = fn => fn(), STORE = {turns:'pref'}, storage = {}, writeStore = (k,v) => {storage[k] = v;};
let drawn = [], pixels = 1000;
const chart = {
  bars:bars(bottom), tf:'M1', loadedTf:'M1', shift:28800, info:{source:'binance',symbol:'XAUUSDT'},
  cleanView:true, turnsOn:true, visibleTurns:new Map(), turnLabelsEvery:0, hover:null,
  markers:{setMarkers:m=>{drawn=m;}},
  api:{timeScale:()=>({width:()=>pixels, getVisibleLogicalRange:()=>({from:0,to:60})})}
};
chart.index = new Map(chart.bars.map((bar,i)=>[bar.time,i]));
"""


def test_chart_turns_do_not_admit_signals_or_obscure_trades(tmp_path):
    assert run_node(tmp_path, "turn-overlay.cjs", CHART + """
      const time = chart.bars.at(-1).time;
      data.signals.push({side:'SELL', candle_time:time, signal_time:time+60});
      chart.hover = chart.bars.at(-1);
      updateMarkers();
      assert.deepEqual(drawn.map(m=>[m.id,m.time,m.text,m.position,m.shape]),
        [['turn:M1:'+time,time+chart.shift,'◇ BUY','belowBar','arrowUp']]);
      assert.equal(node.hidden, false);
      assert.match(node.textContent, /BUY.*94.*900.*1080/);
      assert.deepEqual(data.entries, []);
      toggleTurns();
      assert.deepEqual([storage.pref,button['aria-pressed'],drawn,node.hidden],['0','false',[],true]);
      toggleTurns();
      assert.equal(storage.pref,'1');
      data.entries.push({qualified:true,picked:{time:time+60,side:'SELL'}});
      updateMarkers();
      assert.deepEqual(drawn.map(m=>m.id),['signal:M1:'+(time+60)]);
      assert.equal(node.hidden,true);
      data.entries = [];
      chart.tf = 'H4'; updateMarkers(); assert.deepEqual(drawn,[]);
      chart.tf = 'M1'; chart.info.symbol = 'OTHER'; updateMarkers(); assert.deepEqual(drawn,[]);
      chart.info.symbol = 'XAUUSDT'; chart.info.partialFirst = true;
      chart.turns = null; updateMarkers(); assert.deepEqual(drawn,[]);
      console.log(true);
    """) is True


def test_close_in_place_and_data_correction_refresh_turns_before_next_candle(tmp_path):
    script = CHART + js_parts("applyList", "barOf", "barDiffers", "updateBar", "rememberBar") + """
      const live = {data:{at:1000}}, noop = () => {};
      const chartBar = b => b, renderLegend = noop, updatePriceLabel = noop, syncEma = noop, syncRangeCone = noop;
      const updateFollowButton = noop, renderViewRange = noop, renderChartNote = noop;
      const time = chart.bars.at(-1).time, close = {...chart.bars.at(-1)};
      chart.series = {update:noop}; chart.last = {M1:time};
      chart.bars.at(-1).closed = false;
      updateMarkers();
      assert.deepEqual(drawn, []);
      applyList('M1',[close],'stream');
      assert.deepEqual(drawn.map(m=>m.text),['◇ BUY']);
      applyList('M1',[{...close,closed:false}],'stream');
      assert.equal(chart.bars.at(-1).closed,true);
      applyList('M1',[close,{...close,time:time+60,closed:false}],'stream');
      assert.deepEqual(drawn.map(m=>m.text),['◇ BUY']);
      applyList('M1',[{...close,close:96}],'stream');
      assert.deepEqual(drawn, []);
      console.log(true);
    """
    assert run_node(tmp_path, "turn-stream.cjs", script) is True


def test_zoom_preserves_arrows_and_spaces_labels_by_side(tmp_path):
    assert run_node(tmp_path, "turn-zoom.cjs", CHART + """
      chart.bars = bars([...bottom, ...top, ...bottom]);
      chart.index = new Map(chart.bars.map((b,i)=>[b.time,i]));
      updateMarkers();
      pixels = 50; syncTurnSpacing();
      assert.deepEqual(drawn.map(m=>m.text), ['', '◇ SELL', '◇ BUY']);
      assert.equal(drawn[1].position,'aboveBar');
      assert.equal(drawn[1].shape,'arrowDown');
      pixels = 1000; syncTurnSpacing();
      assert.deepEqual(drawn.map(m=>m.text), ['◇ BUY','◇ SELL','◇ BUY']);
      console.log(true);
    """) is True
