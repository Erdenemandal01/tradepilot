"""The chart must keep projected prices, candles and historical touch counts distinct."""

from backend.tests.test_page_text import js_parts, run_node


FIXTURE = """
const assert = require('node:assert/strict');
const isNum = Number.isFinite;
const anchorTime = 360000, state = {source: {name:'binance', symbol:'XAUUSDT'}};
const data = {
  feed:{source:'binance', symbol:'XAUUSDT', timeframe:'H1'}, available:true, samples:40,
  as_of:anchorTime, horizon_hours:24, anchor:100,
  points:Array.from({length:25}, (_, h) => ({hour:h, time:anchorTime+h*3600,
    p025:100-h, p10:100-h/2, p25:100-h/4, p50:100, p75:100+h/4, p90:100+h/2, p975:100+h})),
  targets:[{side:'upper', price:112, hits:9, total:40, probability:0.225}]
};
"""


def test_cone_rejects_mismatched_evidence(tmp_path):
    result = run_node(tmp_path, "cone-input.cjs", FIXTURE + js_parts("readRangeCone") + """
      assert.equal(readRangeCone(data), data);
      for (const invalidate of [
        d => d.feed.symbol = 'OTHER', d => d.points[2].time++, d => d.points[3].p90 = 90,
        d => d.points[0].p975++, d => d.targets[0].probability = 0.9, d => d.targets[0].price++,
      ]) {
        const copy = structuredClone(data);
        invalidate(copy);
        assert.throws(() => readRangeCone(copy));
      }
      console.log(true);
    """)
    assert result is True


def test_draws_nested_price_bands_and_median_and_restores_view(tmp_path):
    result = run_node(tmp_path, "cone-plot.cjs", FIXTURE +
                      js_parts("rangeCone", "CONE_BANDS", "drawRangeCone", "plotRangeCone", "toChartTime") + """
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
      assert.deepEqual(strokes[3][24],[124,100]);
      assert.deepEqual(dashes,[[4,3]]);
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
    result = run_node(tmp_path, "cone-status.cjs", FIXTURE + js_parts("rangeCone", "CONE_REASONS", "syncRangeCone") + r"""
      let plotted, now = anchorTime;
      const plotRangeCone = d => {plotted=d;};
      const nodes={}, $=id=>nodes[id] ||= {setAttribute(){}};
      const show=(n,b)=>{n.shown=b;}, setText=(n,t)=>{n.text=t;};
      const nowSeconds=()=>now, fmtPrice=String, fmtPct=p=>(p*100)+'%', fmtDateTime=String;
      const tfSupported=()=>true, tzText=()=>'UTC';
      const closed={time:anchorTime-3600,close:100,closed:true};
      const chart={tf:'H1',loadedTf:'H1',bars:[closed,{time:anchorTime,close:140,closed:false}],info:data.feed};
      rangeCone.on=true; rangeCone.job.data=data;
      syncRangeCone();
      assert.equal(plotted,data);
      assert.equal($('cone-range-80').text,'88–112');
      assert.match($('range-cone-targets').text,/22.5% \(9\/40\)/);
      assert.equal($('range-cone-check').shown,true);
      for (const change of [
        () => state.source.symbol='OTHER', () => closed.close++, () => now+=3600, () => chart.tf='M30'
      ]) {
        change();
        syncRangeCone();
        assert.equal(plotted,null);
        assert.equal($('range-cone-ranges').shown,false);
        assert.equal($('range-cone-check').shown,false);
        state.source.symbol=data.feed.symbol; closed.close=100; now=anchorTime; chart.tf='H1';
      }
      rangeCone.job.data={...data,available:false,samples:2,reason:'insufficient_history'};
      syncRangeCone();
      assert.equal(plotted,null);
      assert.match($('range-cone-status').text,/2\/30/);
      rangeCone.on=false; syncRangeCone();
      assert.equal($('range-cone-summary').shown,false);
      console.log(true);
    """)
    assert result is True
