"""The chart must keep projected prices, candles and historical touch counts distinct."""

from backend.tests.test_page_text import FAKE_DOM, js_parts, run_node


TIME_HELPERS = js_parts("STEP", "MONTHS", "WEEK_OFFSET", "pick", "candleOpen", "nextOpen", "CONE_STEPS", "coneDuration", "weekOnly")
FIXTURE = """
const assert = require('node:assert/strict');
const viewRange = {choice:null, manual:false};
const RANGE_RIGHT_GAP=4, RANGE_SETTLE_MS=600;
const fs = {held:null};
const isNum = Number.isFinite;
const anchorTime = 360000, state = {source: {name:'binance', symbol:'XAUUSDT'}};
const data = {
  feed:{source:'binance', symbol:'XAUUSDT', timeframe:'H1'}, available:true, samples:40,
  as_of:anchorTime, timeframe:'H1', horizon_steps:24, horizon_seconds:86400, anchor:100,
  points:Array.from({length:25}, (_, h) => ({step:h, time:anchorTime+h*3600,
    p025:100-h, p10:100-h/2, p25:100-h/4, p50:100, p75:100+h/4, p90:100+h/2, p975:100+h})),
  targets:[{side:'upper', price:112, hits:9, total:40, probability:0.225}]
};
"""

PROJECTION = """
function project(cone) {
  const n=cone.horizon_steps;
  cone.projection={samples:36,fast_steps:n/4,fast_change:-1,recent_range:8,recent_change:2,
    points:[[0,100],[n/4,103],[n/2,98],[n,106]].map(([step,price]) =>
      ({step,time:cone.points[step].time,price}))};
  return cone;
}
project(data);
"""


def test_cone_rejects_mismatched_evidence(tmp_path):
    result = run_node(tmp_path, "cone-input.cjs", FIXTURE + TIME_HELPERS + js_parts("readRangeCone") + """
      assert.equal(readRangeCone(data,'H1'), data);
      const adjusted = structuredClone(data);
      adjusted.points.forEach((p,i)=>Object.assign(p,{estimate:100,up:i?25:0,down:i?15:0}));
      assert.equal(readRangeCone(adjusted,'H1'),adjusted);
      adjusted.points[2].up=26;
      assert.throws(()=>readRangeCone(adjusted,'H1'));
      for (const invalidate of [
        d => d.feed.symbol = 'OTHER', d => d.points[2].time++, d => d.points[3].p90 = 90,
        d => d.points[0].p975++, d => d.targets[0].probability = 0.9, d => d.targets[0].price++,
        d => d.timeframe = 'M1', d => d.feed.timeframe = 'M1', d => d.horizon_seconds++, d => d.horizon_steps++,
        d => d.points[1].estimate = 101, d => d.points.forEach(p => p.estimate = NaN),
        d => d.points.forEach(p => p.estimate = 102),
      ]) {
        const copy = structuredClone(data);
        invalidate(copy);
        assert.throws(() => readRangeCone(copy,'H1'));
      }
      console.log(true);
    """)
    assert result is True


def test_outlook_uses_actual_checkpoints_and_scales_connectors_when_zoomed(tmp_path):
    script = FIXTURE + js_parts("coneCheckpoints", "coneScale", "outlookDuration") + """
    const cone={horizon_steps:240,points:Array.from({length:241},(_,step)=>({
      step,time:anchorTime+60*step,p50:100+step,estimate:100+step/4,p025:100-step,p975:100+step*2
    }))};
    // Neither historical medians nor older shrunken estimates can substitute for a fitted line.
    assert.deepEqual(coneCheckpoints(cone),[]);
    assert.equal(coneScale(cone,140,160,false,true),null);
    cone.projection={points:[{step:0,price:100},{step:60,price:118},
      {step:120,price:94},{step:240,price:130}]};
    const rows=coneCheckpoints(cone);
    assert.deepEqual(rows.map(p=>p.step),[0,30,60,120,240]);
    assert.deepEqual(rows.map(p=>p.price),[100,109,118,94,130]);
    assert.deepEqual(coneScale(cone,140,160,false,true).priceRange,{minValue:100,maxValue:106});
    assert.equal(coneScale(cone,140,160,false,false),null);
    assert.deepEqual(coneScale(cone,10,20,true,true).priceRange,{minValue:80,maxValue:140});
    assert.equal(coneScale(cone,-10,-1,false,true),null);
    for (const n of [6,7,8,12,16,24,48,80,120,240]) {
      const projection={points:[{step:0,price:100},{step:n,price:103}]};
      const steps=coneCheckpoints({...cone,projection,horizon_steps:n}).map(p=>p.step);
      assert.equal(new Set(steps).size,5); assert.equal(steps.at(-1),n);
    }
    assert.equal(outlookDuration(16200),'+4ц 30м');
    assert.equal(outlookDuration(604800),'+7 өдөр');
    console.log(true);
    """
    assert run_node(tmp_path, "outlook-scale.cjs", script) is True


def test_outlook_selection_matches_future_close_across_midnight_and_survives_rollover(tmp_path):
    script = FAKE_DOM + js_parts(
        "el", "show", "setText", "fmtPrice", "fmtSigned", "fmtDateTime", "fmtStamp", "fmtClock", "tzText",
        "fmtDay", "dayIndex", "shifted", "pad2", "MINUS", "outlook", "outlookDuration", "selectOutlook", "renderOutlook"
    ) + """
    const assert=require('node:assert/strict'), state={offset:8}, rangeCone={};
    const at=Date.UTC(2026,11,14,15,0)/1000;
    const data={tf:'M1',samples:60,pairs:57,adjusted:true,rows:[0,30,60,120,240].map((m,i)=>({
      time:at+m*60,price:100+i,low:100-2*i,high:100+2*i,up:31+i,down:28-i
    }))};
    renderOutlook(data);
    const buttons=$('outlook-steps').children;
    assert.equal(buttons.length,4);
    assert.equal(buttons[3].getAttribute('aria-pressed'),'true');
    assert.match($('outlook-at').textContent,/12.15 03:00/);
    assert.equal($('outlook-change').textContent,'+4.00 (+4.00%)');
    assert.equal($('outlook-range').textContent,'92.00–108.00');
    assert.match($('outlook-method').textContent,/57 хос/);
    buttons[0].listeners.click[0]();
    assert.equal($('outlook-at').textContent,'23:30 · Сууриас');
    assert.equal($('outlook-up').textContent,'↑ 32');
    assert.equal($('outlook-down').textContent,'↓ 27');
    assert.equal($('outlook-range').textContent,'98.00–102.00');
    renderOutlook(null);
    assert.equal($('chart-outlook').hidden,true);
    data.rows.forEach(p=>p.time+=60);
    renderOutlook(data);
    assert.equal($('outlook-at').textContent,'23:31 · Сууриас');
    renderOutlook({...data,tf:'H1',adjusted:false});
    assert.equal(outlook.selected,4);
    assert.equal($('outlook-counts').hidden,true);
    console.log(true);
    """
    assert run_node(tmp_path, "outlook-time.cjs", script) is True


def test_bands_only_use_median_until_unified_projection_is_shown_and_restore_view(tmp_path):
    result = run_node(tmp_path, "cone-plot.cjs", FIXTURE + PROJECTION +
                      js_parts("rangeCone", "CONE_BANDS", "drawRangeCone", "plotRangeCone", "toChartTime", "noteViewWidth") + """
      let view = {from:100, to:148}, slots = [];
      const scale = {getVisibleLogicalRange:() => view, setVisibleLogicalRange:r => {view=r;},
        timeToIndex:t => (t-chart.shift)/3600+48, width:() => 640, timeToCoordinate:t => (t-chart.shift)/3600};
      const chart = {api:{timeScale:() => scale}, series:{priceToCoordinate:n => 200-n}, shift:8*3600};
      rangeCone.slots = {setData:rows => {slots=rows;}};
      rangeCone.on = rangeCone.focusNext = true;
      plotRangeCone(data);
      assert.equal(slots.length,25);
      assert.deepEqual(slots[24],{time:anchorTime+32*3600,value:100});
      assert.deepEqual(view,{from:126,to:174});
      const fills = [], strokes = [], dashes = [];
      let path;
      const ctx = {save(){}, restore(){}, beginPath(){path=[];}, closePath(){}, moveTo(x,y){path.push([x,y]);},
        lineTo(x,y){path.push([x,y]);}, fill(){fills.push(path);}, stroke(){strokes.push(path);}, setLineDash(d){dashes.push(d);}};
      drawRangeCone({useMediaCoordinateSpace:fn=>fn({context:ctx})});
      assert.deepEqual(fills.map(p=>[p[24],p[25]]),[
        [[124,76],[124,124]],[[124,88],[124,112]],[[124,94],[124,106]]
      ]);
      assert.deepEqual(strokes[3],data.points.map(p=>[100+p.step,100]));
      assert.deepEqual(dashes,[[4,3]]);
      // Exactly one fitted path, whether the bands are on or off.
      const paths=[];
      const drawZigzag=(_,size,points,xs)=>paths.push(points.map(p=>[xs[p.step],p.price]));
      rangeCone.on=false; rangeCone.forecastOn=true;
      const paint = () => {
        for (const foreground of [false,true]) drawRangeCone({useMediaCoordinateSpace:fn=>fn({context:ctx})},foreground);
      };
      paint();
      assert.equal(fills.length,3);
      assert.equal(strokes.length,4);
      assert.deepEqual(paths,[[[100,100],[106,103],[112,98],[124,106]]]);
      rangeCone.on=true;
      paint();
      assert.equal(fills.length,6);
      assert.equal(strokes.length,7);
      assert.equal(paths.length,2);
      assert.deepEqual(paths[1],paths[0]);
      rangeCone.on=true; rangeCone.forecastOn=false;
      plotRangeCone(null);
      assert.deepEqual(slots,[]);
      assert.deepEqual(view,{from:100,to:148});
      plotRangeCone(data);
      assert.deepEqual(view,{from:126,to:174});
      view = {from:70,to:120}; // manual pan after opening
      rangeCone.on = false;
      plotRangeCone(null);
      assert.deepEqual(view,{from:70,to:120});
      console.log(true);
    """)
    assert result is True


def test_only_presents_fresh_forecasts_for_the_displayed_close(tmp_path):
    result = run_node(tmp_path, "cone-status.cjs", FIXTURE + PROJECTION + TIME_HELPERS + js_parts(
        "rangeCone", "CONE_REASONS", "CONE_COVERED", "coneCheckpoints", "syncRangeCone"
    ) + r"""
      let plotted, now = anchorTime, preview, guide;
      const renderOutlook=rows=>{preview=rows;}, renderZigzagGuide=d=>{guide=d;};
      const plotRangeCone = d => {plotted=d;};
      const nodes={}, $=id=>nodes[id] ||= {setAttribute(){}};
      const show=(n,b)=>{n.shown=b;}, setText=(n,t)=>{n.text=t;};
      const nowSeconds=()=>now, fmtPrice=String, fmtPct=p=>(p*100)+'%', fmtDateTime=String;
      const tfSupported=()=>true, tzText=()=>'UTC';
      const closed={time:anchorTime-3600,close:100,closed:true};
      const chart={tf:'H1',loadedTf:'H1',bars:[closed,{time:anchorTime,close:140,closed:false}],info:data.feed};
      rangeCone.on=true; rangeCone.forecastOn=true; rangeCone.job.data=data;
      syncRangeCone();
      assert.equal(plotted,data);
      assert.equal(guide,data);
      assert.equal(preview.pairs,36);
      assert.equal(preview.rows.at(-1).price,106);
      assert.equal(preview.rows.at(-1).time,anchorTime+86400);
      assert.equal($('cone-range-80').text,'88–112');
      assert.match($('range-cone-targets').text,/22.5% \(9\/40\)/);
      assert.equal($('range-cone-check').shown,true);
      assert.equal($('range-cone-label').text,'24 цагийн хүрээ');
      for (const change of [
        () => state.source.symbol='OTHER', () => closed.close++, () => now+=3600, () => chart.tf='M30'
      ]) {
        change();
        syncRangeCone();
        assert.equal(plotted,null);
        assert.equal(guide,null);
        assert.equal(preview,null);
        assert.equal($('range-cone-ranges').shown,false);
        assert.equal($('range-cone-check').shown,false);
        state.source.symbol=data.feed.symbol; closed.close=100; now=anchorTime; chart.tf='H1';
      }
      rangeCone.job.data={...data,available:false,samples:2,reason:'insufficient_history'};
      syncRangeCone();
      assert.equal(plotted,null);
      assert.match($('range-cone-status').text,/2\/30/);
      const short = {...data, timeframe:'M30', feed:{...data.feed,timeframe:'M30'}, horizon_steps:8,
        horizon_seconds:14400, points:data.points.slice(0,9).map((p,i)=>({...p,time:anchorTime+i*1800})),targets:[]};
      chart.tf=chart.loadedTf='M30'; chart.info=short.feed; closed.time=anchorTime-1800;
      rangeCone.job.data=project(short); syncRangeCone();
      assert.equal(plotted,short);
      assert.equal($('range-cone-label').text,'4 цагийн хүрээ');
      assert.match($('range-cone-status').text,/M30 · 4 цагийн хүрээ/);
      assert.equal($('range-cone-check').shown,true);
      assert.match($('range-cone-check').text,/M30 .*68 .*66.0%/);
      state.source.name=short.feed.source='other'; syncRangeCone();
      assert.equal($('range-cone-check').shown,false);
      rangeCone.on=false; syncRangeCone();
      assert.equal($('range-cone-summary').shown,false);
      assert.equal(plotted,short);
      // The historical bands can still be valid when gaps prevent a fitted forecast.
      delete short.projection;
      syncRangeCone();
      assert.equal(plotted,null);
      assert.equal(preview,null);
      assert.match($('forecast-note').text,/20/);
      rangeCone.on=true; syncRangeCone();
      assert.equal(plotted,short);
      assert.equal(preview,null);
      assert.equal($('range-cone-ranges').shown,true);
      console.log(true);
    """)
    assert result is True


def test_all_chart_horizons_and_calendar_points(tmp_path):
    from backend.app.core.rangecone import FOUR_HOUR_STEPS, HORIZON_STEPS

    result = run_node(tmp_path, "cone-intervals.cjs", FIXTURE + TIME_HELPERS + js_parts("readRangeCone", "CONE_COVERED") + """
      const start = Date.UTC(2024,0,1)/1000; // Monday and first of the year
      for (const [tf, steps] of Object.entries(CONE_STEPS)) {
        let end = start;
        const points = Array.from({length:steps+1}, (_,step) => {
          if (step) end=nextOpen(end,tf);
          return {...data.points[0], time:end, step};
        });
        const row={...data,as_of:start,timeframe:tf,feed:{...data.feed,timeframe:tf},horizon_steps:steps,
          horizon_seconds:end-start,points,targets:[]};
        assert.equal(readRangeCone(row,tf),row);
        if (tf==='MN1') {
          assert.equal(end,Date.UTC(2024,3,1)/1000);
          points[2].time=Date.UTC(2024,1,1)/1000+30*86400; // leap February contains 29 days
          assert.throws(()=>readRangeCone(row,tf));
        }
        if (tf==='W1') assert.equal(end,Date.UTC(2024,0,29)/1000);
      }
      assert.equal(coneDuration('M1'),'4 цагийн');
      assert.equal(coneDuration('M30'),'4 цагийн');
      assert.equal(coneDuration('M45'),'4 цаг 30 минутын');
      assert.equal(coneDuration('MN1'),'3 сарын');
      assert.equal(CONE_COVERED.D1,undefined);
      assert.equal(CONE_COVERED.W1,undefined);
      assert.equal(CONE_COVERED.MN12,undefined);
      console.log(JSON.stringify(CONE_STEPS));
    """)
    assert result == {**HORIZON_STEPS, **FOUR_HOUR_STEPS}


def test_short_horizon_focus_reserves_history_on_a_narrow_chart(tmp_path):
    result = run_node(tmp_path, "cone-mobile.cjs", FIXTURE +
                      js_parts("rangeCone", "plotRangeCone", "toChartTime", "noteViewWidth") + """
      let view={from:0,to:100};
      const scale={getVisibleLogicalRange:()=>view,setVisibleLogicalRange:r=>{view=r;},width:()=>280,
        timeToIndex:t=>(t-anchorTime)/1800+100};
      const chart={api:{timeScale:()=>scale},shift:0};
      const rows=data.points.slice(0,3).map((p,i)=>({...p,time:anchorTime+i*1800}));
      const cone={...data,timeframe:'M30',horizon_steps:2,points:rows};
      rangeCone.slots={setData(){}};
      rangeCone.on=rangeCone.focusNext=true;
      plotRangeCone(cone);
      assert.ok(100-view.from>=5); // actual price action remains in view
      assert.ok(280*2/(view.to-view.from)>=50); // 2 projected 30-minute candles, drawn to scale
      rangeCone.on=false; plotRangeCone(null);
      assert.deepEqual(view,{from:0,to:100});
      console.log(true);
    """)
    assert result is True


def test_four_hours_fit_beside_history_and_remove_all_future_slots_on_close(tmp_path):
    script = FIXTURE + js_parts("rangeCone", "plotRangeCone", "keepConeAnchor", "toChartTime", "noteViewWidth") + """
      let view = {from:930,to:1000}, slots = [];
      const scale={getVisibleLogicalRange:()=>view, setVisibleLogicalRange:r=>{view=r;}, width:()=>280,
        timeToIndex:t=>1000+(t-anchorTime)/60};
      const chart={tf:'M1',loadedTf:'M1',shift:0,api:{timeScale:()=>scale}};
      const cone={timeframe:'M1',as_of:anchorTime,horizon_steps:240,
        points:Array.from({length:241},(_,i)=>({time:anchorTime+i*60,p50:100}))};
      rangeCone.slots={setData:rows=>{slots=rows;}};
      rangeCone.on=rangeCone.focusNext=true;
      plotRangeCone(cone);
      assert.equal(slots.length,241);
      assert.equal(slots[240].time,anchorTime+14400);
      assert.ok(view.from<=880 && view.to>=1240);
      assert.equal(viewRange.width,view.to-view.from);
      view={from:997.5,to:1026};
      keepConeAnchor(scale,view,1000);
      assert.equal(view.from,997.5); // A valid three-candle history preset.
      view={from:1080,to:1180};
      keepConeAnchor(scale,view,1000);
      assert.ok(view.from<1000 && view.to-view.from===100);
      view={from:970.5,to:1242};
      viewRange.choice='30m';
      const rangeShown=id=>id, rangeReach=()=>({}), rangeLogical=()=>({from:970.5,to:1004});
      rangeCone.on=false;
      plotRangeCone(null);
      assert.deepEqual(slots,[]);
      assert.deepEqual(view,{from:970.5,to:1004});
      console.log(true);
    """
    assert run_node(tmp_path, "four-hour-fit.cjs", script) is True


def test_switch_during_fetch_discards_old_interval_and_keeps_cone_on(tmp_path):
    result = run_node(tmp_path, "cone-switch.cjs", FIXTURE + TIME_HELPERS +
                      js_parts("rangeCone", "pollRangeCone", "resetRangeConeRequest", "pickTimeframe",
                               "runPanelJob", "panelDue", "readRangeCone") + """
      const chart={tf:'M1',loadedTf:'M1'};
      const forecastPref={on:false};
      const requests=[];
      const getJSON=url=>new Promise(resolve=>requests.push({url,resolve}));
      const noop=()=>{}, tfSupported=()=>true, nowSeconds=()=>anchorTime, syncRangeCone=noop, live={}, STORE={};
      const resetPositionFeed=noop,writeStore=noop,renderTimeframes=noop,updateTitle=noop,applyTimeScale=noop;
      const renderChartNote=noop,renderLiveState=noop,syncForecast=noop,syncEma=noop,syncPriceLines=noop;
      const refreshFocusedPosition=noop,renderPositionStatus=noop,renderChartSignalStatus=noop,analysisIntervalChanged=noop;
      const syncAnalysisZones=noop,renderAnalysis=noop, safe=fn=>fn();
      let pending;
      const panelTick=()=>{pending=pollRangeCone();};
      rangeCone.on=true;
      (async()=>{
        const first=pollRangeCone();
        pickTimeframe('M30');
        assert.equal(rangeCone.on,true);
        assert.deepEqual(requests.map(r=>r.url),['/api/range-cone?tf=M1&horizon=4h','/api/range-cone?tf=M30&horizon=4h']);
        const current={...data,timeframe:'M30',feed:{...data.feed,timeframe:'M30'},horizon_steps:8,
          available:false,reason:'insufficient_history',samples:10,points:[],targets:[]};
        requests[1].resolve(current);
        await pending;
        assert.equal(rangeCone.job.data,current);
        requests[0].resolve(data);
        await first;
        assert.equal(rangeCone.job.data,current);
        console.log(true);
      })();
    """)
    assert result is True
