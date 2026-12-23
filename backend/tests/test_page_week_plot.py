"""The weekly preview uses its own D1 axis, regardless of the active chart interval."""

from backend.tests.test_page_text import FAKE_DOM, MARKET_PARTS, PAGE, js_parts, run_node


def test_week_plot_has_one_forward_path_and_independent_bands(tmp_path):
    assert 'id="week-line"' in PAGE and 'id="week-target"' in PAGE
    assert 'id="week-zigzag"' not in PAGE and 'id="week-median"' not in PAGE
    script = FAKE_DOM + js_parts(
        "SVG_NS", "COLOR", "CONE_BANDS", "MINUS", "DASH", "pad2", "shifted",
        "fmtDay", "fmtDateTime", "fmtPrice", "tzText", "renderWeekPlot",
    ) + r"""
    const assert = require('node:assert/strict');
    const host = $('week-plot'), state = {offset: 8};
    const data = {points: Array.from({length: 8}, (_, i) => ({
      time: Date.UTC(2026, 11, 28+i)/1000, p025:100-3*i, p10:100-2*i, p25:100-i, p50:100+i/2,
      p75:100+i, p90:100+2*i, p975:100+3*i
    }))};
    const tags = tag => host.all(n => n.tagName === tag);
    const coords = node => node.attrs.points.split(' ').map(pair => pair.split(',').map(Number));
    data.projection = {points:[{step:0,price:100},{step:2,price:102},{step:5,price:96},{step:7,price:106}]};
    renderWeekPlot(host, data, true, true);
    assert.equal(tags('SVG')[0].attrs.role, 'img');
    assert.match(tags('SVG')[0].attrs['aria-label'], /2027.01.04 08:00 UTC\+8.*таамаг 106.00.*86.00–114.00/);
    assert.deepEqual(tags('TEXT').filter(n => n.attrs['text-anchor'] === 'middle').map(n => n.textContent),
      ['12.28','12.29','12.30','12.31','01.01','01.02','01.03','01.04']);
    assert.equal(tags('POLYLINE').length,1);
    assert.equal(tags('PATH').length,1);
    const line = tags('POLYLINE')[0], turns = coords(line);
    assert.equal(line.attrs.stroke, '#ffa0dd');
    assert.equal(line.attrs['stroke-dasharray'], undefined);
    assert.deepEqual(turns.map(p => p[0]), [80,188,350,458]);
    assert.equal(tags('TEXT').at(-1).textContent,'106.00');
    assert.equal(tags('POLYGON').length, 3);
    for (const band of tags('POLYGON').map(coords)) {
      assert.equal(band.length, 16);
      for (let i=0; i<=7; i++) {
        assert.equal(band[i][0], 80+i*54);
        assert.equal(band[15-i][0], band[i][0]);
        assert.ok(band[i][1] <= band[15-i][1]);
      }
    }
    renderWeekPlot(host, data, false, true);
    assert.equal(tags('SVG').length, 1);
    assert.equal(tags('POLYLINE').length, 0);
    assert.equal(tags('POLYGON').length, 3);
    assert.doesNotMatch(tags('SVG')[0].attrs['aria-label'], /таамаг/);
    renderWeekPlot(host, data, true, false);
    assert.equal(tags('POLYGON').length, 0);
    assert.deepEqual(coords(tags('POLYLINE')[0]).map(p => p[0]), turns.map(p => p[0]));
    assert.deepEqual(coords(tags('POLYLINE')[0]).slice(2).map(p => p[1]), [98,12]);
    assert.doesNotMatch(tags('SVG')[0].attrs['aria-label'], /80%/);
    renderWeekPlot(host, data, false, false);
    assert.equal(host.children.length, 0);
    for (const p of data.points) for (const key of Object.keys(p)) if (key !== 'time') p[key] = 100;
    data.projection.points = [{step:0,price:100},{step:7,price:100}];
    renderWeekPlot(host, data, true, true);
    assert.doesNotMatch(JSON.stringify(host.children), /NaN|Infinity/);
    assert.equal(new Set(coords(tags('POLYLINE')[0]).map(p => p[1])).size, 1);
    delete data.projection;
    renderWeekPlot(host, data, true, false);
    assert.equal(host.children.length,0);
    renderWeekPlot(host, data, true, true);
    assert.equal(tags('POLYLINE').length,0);
    assert.equal(tags('POLYGON').length,3);
    console.log(true);
    """
    assert run_node(tmp_path, "week-plot.cjs", script) is True


def test_week_uses_daily_closes_on_every_chart_and_expires_at_the_day_boundary(tmp_path):
    script = """
    const assert = require('node:assert/strict');
    const readStore=()=>null, writeStore=()=>{}, STORE={}, tfSupported=()=>true, syncForecast=()=>{};
    const nodes={}, $=id=>nodes[id] ||= {
      setAttribute(k,v){this[k]=v;}, replaceChildren(){this.drawn=false;}
    };
    const setText=(node,value)=>node.text=value, show=(node,on)=>node.hidden=!on;
    const fmtPrice=String, fmtDateTime=String, fmtDay=String, tzText=()=>'UTC';
    const source={name:'binance',symbol:'XAUUSDT'}, state={source,offset:0};
    const chart={tf:'M1',bars:[],info:{source:source.name,symbol:source.symbol}};
    const at=86400*100, isNum=Number.isFinite;
    let now=at+60;
    const nowSeconds=()=>now, requests=[];
    const getJSON=url=>new Promise(resolve=>requests.push({url,resolve}));
    const renderWeekPlot=(node,body,line,bands)=>node.drawn=[body.as_of,line,bands];
    const response={
      feed:{...chart.info,timeframe:'D1'},timeframe:'D1',available:true,anchor:100,as_of:at,
      horizon_steps:7,horizon_seconds:604800,samples:41,targets:[],
      projection:{samples:40,recent_change:0.01,recent_range:0.02,fast_change:-0.003,fast_steps:2,
        points:[{step:0,time:at,price:100},{step:4,time:at+4*86400,price:99},{step:7,time:at+7*86400,price:103}]},
      points:Array.from({length:8},(_,i)=>({step:i,time:at+86400*i,
        p025:100-3*i,p10:100-2*i,p25:100-i,p50:100,p75:100+i,p90:100+2*i,p975:100+3*i}))
    };
    """ + js_parts("week", "weekOnly", "pollWeek", "syncWeek", "toggleWeek", "toggleWeekLayer",
                   "readRangeCone", "STEP", "MONTHS", "WEEK_OFFSET", "CONE_STEPS", "CONE_REASONS",
                   "candleOpen", "nextOpen", "pick", "panelDue", "runPanelJob", *MARKET_PARTS) + """
    (async()=>{
      const plot=$('week-plot');
      toggleWeek();
      toggleWeek();
      week.open=true;
      const active=pollWeek();
      assert.deepEqual(requests.map(r=>r.url),Array(2).fill('/api/range-cone?tf=D1'));
      requests[1].resolve(response);
      await active;
      requests[0].resolve({...response,available:false});
      await new Promise(resolve=>setImmediate(resolve));
      for (const tf of Object.keys(CONE_STEPS)) {
        chart.tf=tf;
        syncWeek();
        assert.equal(weekOnly(),tf==='W1'||tf.startsWith('MN'));
        assert.deepEqual(plot.drawn,[at,true,true]);
        assert.equal(plot.hidden,false);
        assert.equal($('week-range').text,'86–114');
        assert.equal($('week-target').text,'103');
      }
      chart.tf='W1';
      toggleWeekLayer('line');
      assert.deepEqual(plot.drawn,[at,false,true]);
      assert.equal($('forecast-toggle')['aria-pressed'],'false');
      assert.equal($('range-cone-toggle')['aria-pressed'],'true');
      toggleWeekLayer('line');
      assert.equal($('forecast-toggle')['aria-pressed'],'true');
      week.job.data={...response,projection:null};
      syncWeek();
      assert.equal($('week-target').text,'—');
      assert.match($('week-status').text,/өгөгдөл дутуу/);
      assert.deepEqual(plot.drawn,[at,false,true]);
      toggleWeekLayer('bands');
      assert.equal(plot.hidden,true);
      week.job.data=response;
      syncWeek();
      assert.deepEqual(plot.drawn,[at,true,false]);
      assert.equal(plot.hidden,false);
      for (const change of [
        ()=>state.lost=true, ()=>source.symbol='OTHER', ()=>chart.stale=true,
        ()=>now=at+86400, ()=>now=at-1
      ]) {
        change(); syncWeek();
        assert.equal(plot.hidden,true);
        assert.equal(plot.drawn,false);
        state.lost=chart.stale=false; source.symbol='XAUUSDT'; now=at+60;
        syncWeek();
        assert.equal(plot.hidden,false);
      }
      week.job.data={...response,available:false,samples:29,reason:'insufficient_history'};
      syncWeek();
      assert.equal(plot.hidden,true);
      assert.match($('week-status').text,/29.30/);
      console.log(true);
    })();
    """
    assert run_node(tmp_path, "week-state.cjs", script) is True
