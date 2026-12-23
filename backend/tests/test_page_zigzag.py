"""The projected vertices, selected times and chart all agree on one forecast."""

from backend.tests.test_page_range_cone import FIXTURE, TIME_HELPERS
from backend.tests.test_page_text import FAKE_DOM, MARKET_PARTS, js_parts, run_node


MODEL = """
data.projection = {samples:39, fast_steps:6, recent_change:3, recent_range:7, fast_change:-1,
  points: [[0,100],[6,110],[12,96],[18,114],[24,90]].map(([step, price]) =>
    ({step, price, time:data.points[step].time}))};
"""


def test_model_checks_inputs_and_projects_only_to_supported_candle_slots(tmp_path):
    script = FIXTURE + TIME_HELPERS + MODEL + js_parts("readRangeCone", "coneCheckpoints", "coneScale") + """
    assert.equal(readRangeCone(data, 'H1'),data);
    for (const invalidate of [
        z => z.samples++, z => z.fast_steps=0, z => z.recent_range=-1, z => z.fast_change=NaN, z => z.points.pop(),
        z => z.points[0].price++, z => z.points[1].time++, z => z.points[2].price=NaN,
        z => z.points[2]=z.points[1], z => z.points[2].step=25
    ]) {
      const copy=structuredClone(data);
      invalidate(copy.projection);
      assert.throws(()=>readRangeCone(copy,'H1'), /projection/);
    }
    assert.deepEqual(coneScale(data,0,24,false,true).priceRange,{minValue:90,maxValue:114});
    assert.deepEqual(coneScale(data,20,22,false,true).priceRange,{minValue:98,maxValue:106});
    assert.equal(coneScale(data,0,24,false,false),null);
    assert.equal(coneScale(data,25,27,false,true),null);
    console.log(true);
    """
    assert run_node(tmp_path, "zigzag-source.cjs", script)


def test_selected_price_lies_on_the_only_drawn_path_in_chart_coordinates(tmp_path):
    script = FIXTURE + MODEL + js_parts("rangeCone", "drawRangeCone", "drawZigzag", "coneCheckpoints", "FORECAST_COLOR", "outlook") + """
    const scale = {timeToCoordinate:t => 50 + (t-anchorTime)/180};
    const chart = {api:{timeScale:()=>scale}, series:{priceToCoordinate:p=>600-4*p}};
    const toChartTime=t=>t, fmtPrice=String;
    const letters=[], strokes=[];
    let path; const markers=[];
    const ctx={save(){},restore(){},beginPath(){path=[];},moveTo(x,y){path.push([x,y]);},
      lineTo(x,y){path.push([x,y]);},setLineDash(){},stroke(){strokes.push(path);},arc(x,y,r){if (r===5) markers.push([x,y]);},fill(){},
      measureText:s=>({width:s.length*8}),strokeText(){},fillText:t=>letters.push(t)};
    const draw=()=>drawRangeCone({useMediaCoordinateSpace:f=>f({context:ctx,mediaSize:{width:600,height:400}})},true);
    rangeCone.drawn=data; rangeCone.forecastOn=true;
    draw();
    assert.deepEqual(strokes[0].slice(0,5), [[50,200],[170,160],[290,216],[410,144],[530,240]]);
    assert.equal(strokes[0].length,9);  // two arrow wings
    assert.deepEqual(letters,['A  110','B  96','C  114']);
    outlook.data={rows:coneCheckpoints(data)};
    outlook.selected=1;
    draw();
    assert.deepEqual(outlook.data.rows.map(p=>p.price), [100,105,110,96,90]);
    assert.deepEqual(markers,[[110,180]]);
    rangeCone.forecastOn=false;
    draw();
    assert.equal(markers.length,1);
    assert.equal(letters.length,6);
    console.log(true);
    """
    assert run_node(tmp_path, "zigzag-draw.cjs", script)


def test_old_zigzag_preference_migrates_to_one_switch(tmp_path):
    script = FIXTURE + TIME_HELPERS + js_parts(
        "rangeCone", "forecastPref", "toggleForecast", "refreshProjection", "pollRangeCone", "resetRangeConeRequest",
        *MARKET_PARTS
    )
    setup = """
    const chart={tf:'M15'}, tfSupported=()=>true, panelDue=()=>true, syncRangeCone=()=>{};
    const STORE={zigzag:'z',forecast:'f'}, values={z:'1',f:'0'}, requests=[];
    const readStore=k=>values[k], writeStore=(k,v)=>{values[k]=v;};
    const syncForecast=()=>{rangeCone.forecastOn=forecastPref.on;};
    const runPanelJob=async(job,path)=>{requests.push(path);};
    """
    assert run_node(tmp_path, "merged-toggle.cjs", setup + script + """
    assert.equal(forecastPref.on,true);
    toggleForecast();
    assert.deepEqual(values,{z:'0',f:'0'});
    toggleForecast();
    assert.deepEqual(values,{z:'0',f:'1'});
    assert.deepEqual(requests,['/api/range-cone?tf=M15&horizon=4h']);
    rangeCone.job.data=data;
    toggleForecast();
    pollRangeCone();
    assert.equal(requests.length,1);
    assert.equal(rangeCone.job.data,null);
    console.log(true);
    """)


def test_guide_shows_recent_inputs_and_future_turns_then_discards_stale_prices(tmp_path):
    script = FAKE_DOM + "{\n" + FIXTURE + MODEL + js_parts(
        "rangeCone", "el", "setText", "outlookDuration", "renderZigzagGuide"
    ) + """
    const coneDuration=()=> '24 цагийн', fmtSigned=String, fmtPrice=String, fmtDateTime=String, fmtStamp=String, tzText=()=>'UTC';
    renderZigzagGuide(data, 'ready');
    assert.match($('zigzag-caption').textContent, /1 өдөр/);
    assert.match($('zigzag-source').textContent, /H1.*360000.*100/);
    assert.match($('zigzag-inputs').textContent, /24 цагийн.*3.*7.*6.*-1/);
    const list=$('zigzag-prices');
    assert.equal(list.children.length,4);
    assert.match(list.children[0].textContent,/A.*381600.*110/);
    assert.match(list.children[3].textContent,/Төгсгөл.*446400.*90/);
    assert.equal($('zigzag-check').hidden,true);
    const m1={...data,timeframe:'M1',horizon_seconds:14400,feed:{source:'binance',symbol:'XAUUSDT'}};
    renderZigzagGuide(m1, 'ready');
    assert.equal($('zigzag-check').hidden,false);
    renderZigzagGuide({...m1,feed:{source:'mt5',symbol:'XAUUSD'}}, 'ready');
    assert.equal($('zigzag-check').hidden,true);
    renderZigzagGuide(null, 'stale');
    assert.equal($('zigzag-source').textContent,'stale');
    assert.equal($('zigzag-inputs').textContent,'');
    assert.equal(list.children.length,0);
    console.log(true);
    }
    """
    assert run_node(tmp_path, "zigzag-guide.cjs", script)
