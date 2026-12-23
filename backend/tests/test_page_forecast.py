"""M15 shares the chart's four-hour projected path, independently of the archived one-hour model."""

from backend.tests.test_page_text import FAKE_DOM, MARKET_PARTS, js_parts, run_node


FIXTURE = FAKE_DOM + """
const assert = require('node:assert/strict');
const at = Date.UTC(2026, 11, 14, 15, 30) / 1000; // 23:30 in Ulaanbaatar
const state = {source:{name:'binance',symbol:'XAUUSDT'},offset:8, tick:{feed:'ok'},
  snap:{prediction:{available:true,made_at:at,base_price:100,
    points:[0,1,2,3].map(i=>({time:at+i*900,close:999}))}}};
const feed = {source:state.source.name,symbol:state.source.symbol,timeframe:'M15'};
const data = {feed,available:true,timeframe:'M15',as_of:at,horizon_steps:16,horizon_seconds:14400,
  samples:60,anchor:100,targets:[],
  points:Array.from({length:17},(_,step)=>({step,time:at+step*900,p025:100-2*step,p975:100+2*step,
    p10:100-step,p90:100+step,p25:100-step/2,p75:100+step/2,p50:100})),
  projection:{samples:58,fast_steps:4,fast_change:1,recent_range:8,recent_change:-2,
    points:[[0,100],[3,103],[9,97],[16,104]].map(([step,price])=>({step,time:at+step*900,price}))}};
const closed={time:at-900,close:100,closed:true}, live={time:at,close:110,closed:false};
const chart={tf:'M15',loadedTf:'M15',bars:[closed,live],info:{...feed},shift:8*3600,
  api:{timeScale:()=>({getVisibleLogicalRange:()=>null,timeToIndex:t=>(t-chart.shift-at)/900})}};
let now=at, slots=[];
const nowSeconds=()=>now, syncWeek=()=>{}, tfSupported=()=>true;
const STORE={forecast:'forecast',zigzag:'zigzag'}, saved={zigzag:'1'};
const readStore=k=>saved[k]??null, writeStore=(k,v)=>{saved[k]=v;};
""" + js_parts(
    "STEP", "MONTHS", "WEEK_OFFSET", "candleOpen", "nextOpen", "weekOnly", "CONE_STEPS", "CONE_REASONS",
    "coneDuration", "rangeCone", "forecastPref", "syncForecast", "syncRangeCone", "readRangeCone",
    "coneCheckpoints", "outlook", "outlookDuration", "selectOutlook", "renderOutlook", "renderZigzagGuide",
    "plotRangeCone", "toChartTime", "el", "show", "setText", "fmtPrice", "fmtSigned", "fmtDateTime", "fmtStamp",
    "fmtClock", "tzText", "fmtDay", "dayIndex", "shifted", "pad2", "MINUS", "DASH", "fmtPct",
    *MARKET_PARTS,
) + """
rangeCone.slots={setData:rows=>{slots=rows;}};
"""


def test_m15_checkpoints_and_turns_share_one_four_hour_timeline_across_midnight(tmp_path):
    script = FIXTURE + r"""
    const oldCandles=structuredClone(chart.bars);
    rangeCone.job.data=readRangeCone(data,'M15');
    syncForecast();
    assert.equal($('forecast-toggle').getAttribute('aria-pressed'),'true');
    assert.deepEqual(slots.map(p=>p.time-chart.shift),data.points.map(p=>p.time));
    assert.equal(chart.coneSteps,16);
    assert.deepEqual(chart.bars,oldCandles);
    assert.equal(rangeCone.drawn,data);
    // The summary interpolates the plotted segments even between forecast vertices.
    assert.deepEqual(outlook.data.rows.map(p=>p.step),[0,2,4,8,16]);
    assert.deepEqual(outlook.data.rows.map(p=>p.price),[100,102,102,98,104]);
    const buttons=$('outlook-steps').children;
    assert.deepEqual(buttons.map(b=>b.children[0].textContent),['+30 мин','+1 цаг','+2 цаг','+4 цаг']);
    assert.deepEqual(buttons.map(b=>b.children[1].textContent),['102.00','102.00','98.00','104.00']);
    assert.match(buttons[0].title,/2026.12.15 00:00 UTC\+8 .*98.00–102.00/);
    assert.match(buttons[3].title,/2026.12.15 03:30 UTC\+8 .*84.00–116.00/);
    assert.match($('zigzag-caption').textContent,/\+4 цаг.*104.00/);
    assert.match($('zigzag-prices').textContent,/A.*00:15.*103.00.*B.*01:45.*97.00.*03:30.*104.00/);
    buttons[2].listeners.click[0]();
    assert.match($('outlook-at').textContent,/12.15 01:30/);
    // Neither a missing one-hour research record nor a live wick can replace the projection.
    state.snap.prediction=null;
    live.close=120;
    syncForecast();
    assert.equal(outlook.data.rows[outlook.selected].price,98);
    assert.equal($('outlook-counts').hidden,true);
    console.log(true);
    """
    assert run_node(tmp_path, "m15-timeline.cjs", script)


def test_stale_feed_or_wrong_candle_clears_chart_and_predictions_together(tmp_path):
    script = FIXTURE + """
    rangeCone.job.data=readRangeCone(data,'M15');
    for (const change of [
      ()=>now=at-1, ()=>now=at+900, ()=>closed.close++, ()=>closed.time-=900,
      ()=>live.time+=900, ()=>chart.stale=true, ()=>state.lost=true, ()=>state.tick.feed='late',
      ()=>state.tick.feed='down', ()=>chart.info.source='other', ()=>chart.loadedTf='M30'
    ]) {
      syncForecast();
      assert.equal(slots.length,17);
      assert.equal($('chart-outlook').hidden,false);
      change();
      syncForecast();
      assert.equal(rangeCone.drawn,null);
      assert.deepEqual(slots,[]);
      assert.equal($('chart-outlook').hidden,true);
      assert.equal(outlook.data,null);
      assert.equal($('zigzag-prices').children.length,0);
      assert.doesNotMatch($('zigzag-caption').textContent,/104.00/);
      now=at; closed.close=100; closed.time=at-900; live.time=at; chart.stale=state.lost=false;
      state.tick.feed='ok'; chart.info={...feed}; chart.loadedTf='M15';
    }
    chart.bars.pop();
    syncForecast();
    assert.equal(slots.length,17); // The latest closed candle alone suffices.
    console.log(true);
    """
    assert run_node(tmp_path, "m15-freshness.cjs", script)


def test_legacy_zigzag_preference_migrates_to_one_toggle_and_late_responses_stay_hidden(tmp_path):
    script = FIXTURE + js_parts(
        "toggleForecast", "refreshProjection", "resetRangeConeRequest", "pollRangeCone", "panelDue", "runPanelJob"
    ) + """
    const requests=[];
    const getJSON=url=>new Promise(resolve=>requests.push({url,resolve}));
    (async()=>{
      rangeCone.job.data=data;
      syncForecast();
      assert.equal(forecastPref.on,true); // Only the old standalone path was enabled.
      assert.equal($('zigzag-guide').hidden,false);
      assert.equal($('chart-outlook').hidden,false);
      toggleForecast();
      assert.deepEqual(saved,{forecast:'0',zigzag:'0'});
      assert.equal($('forecast-toggle').getAttribute('aria-pressed'),'false');
      assert.equal($('zigzag-guide').hidden,true);
      assert.equal($('chart-outlook').hidden,true);
      assert.deepEqual(slots,[]);
      toggleForecast();
      assert.deepEqual(saved,{forecast:'1',zigzag:'0'});
      assert.equal(rangeCone.on,false);
      assert.deepEqual(requests.map(r=>r.url),['/api/range-cone?tf=M15&horizon=4h']);
      toggleForecast();
      requests[0].resolve(data);
      await new Promise(resolve=>setImmediate(resolve));
      assert.equal(rangeCone.job.data,null);
      assert.equal(rangeCone.drawn,null);
      assert.equal(outlook.data,null);
      assert.deepEqual(slots,[]);
      console.log(true);
    })();
    """
    assert run_node(tmp_path, "m15-toggle.cjs", script)
