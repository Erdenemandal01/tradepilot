"""The historical path is only a chart primitive, independent of the closing estimates."""

from backend.tests.test_page_range_cone import FIXTURE, TIME_HELPERS
from backend.tests.test_page_text import FAKE_DOM, js_parts, run_node


EXAMPLE = """
data.zigzag = {source_start: anchorTime - 86400, source_end: anchorTime,
  points: [[0,100],[6,110],[12,96],[18,114],[24,90]].map(([step, price]) =>
    ({step, price, time:data.points[step].time}))};
"""


def test_example_checks_source_and_projects_only_to_supported_candle_slots(tmp_path):
    script = FIXTURE + TIME_HELPERS + EXAMPLE + js_parts("readRangeCone", "coneCheckpoints", "coneScale") + """
    assert.equal(readRangeCone(data, 'H1'),data);
    for (const invalidate of [
        z => z.source_end++, z => z.source_start = z.source_end, z => z.points.pop(),
        z => z.points[0].price++, z => z.points[1].time++, z => z.points[2].price=NaN,
        z => z.points[2]=z.points[1], z => z.points[2].step=25
    ]) {
      const copy=structuredClone(data);
      invalidate(copy.zigzag);
      assert.throws(()=>readRangeCone(copy,'H1'), /zigzag/);
    }
    assert.deepEqual(coneScale(data,0,24,false,false,true).priceRange,{minValue:90,maxValue:114});
    assert.deepEqual(coneScale(data,20,22,false,false,true).priceRange,{minValue:98,maxValue:106});
    assert.deepEqual(coneScale(data,0,24,false,true,false).priceRange,{minValue:100,maxValue:100});
    assert.equal(coneScale(data,25,27,false,false,true),null);
    console.log(true);
    """
    assert run_node(tmp_path, "zigzag-source.cjs", script)


def test_projected_vertices_are_distinct_from_forecast_dots_and_use_chart_axes(tmp_path):
    script = FIXTURE + EXAMPLE + js_parts("rangeCone", "drawRangeCone", "drawZigzag", "coneCheckpoints") + """
    const scale = {timeToCoordinate:t => 50 + (t-anchorTime)/180};
    const chart = {api:{timeScale:()=>scale}, series:{priceToCoordinate:p=>600-4*p}};
    const toChartTime=t=>t, fmtPrice=String;
    const letters=[], strokes=[];
    let path, dots;
    const ctx={save(){},restore(){},beginPath(){path=[];},moveTo(x,y){path.push([x,y]);},
      lineTo(x,y){path.push([x,y]);},setLineDash(){},stroke(){strokes.push(path);},arc(){},fill(){},
      measureText:s=>({width:s.length*8}),strokeText(){},fillText:t=>letters.push(t)};
    const drawOutlookDots=(_,size,points,xs,ys,label)=>{dots={ys,label};};
    const draw=()=>drawRangeCone({useMediaCoordinateSpace:f=>f({context:ctx,mediaSize:{width:600,height:400}})});
    rangeCone.drawn=data; rangeCone.zigzag=true;
    draw();
    assert.deepEqual(strokes[0].slice(0,5), [[50,200],[170,160],[290,216],[410,144],[530,240]]);
    assert.equal(strokes[0].length,9);  // two arrow wings
    assert.deepEqual(letters,['A  110','B  96','C  114']);
    assert.equal(dots,undefined);
    rangeCone.forecastOn=true;
    draw();
    assert.deepEqual(dots,{ys:[200,200,200,200,200],label:false});
    rangeCone.zigzag=false;
    draw();
    assert.equal(dots.label,true);
    assert.equal(letters.length,6);
    console.log(true);
    """
    assert run_node(tmp_path, "zigzag-draw.cjs", script)


def test_zigzag_only_m15_requests_four_hours_and_can_be_switched_off(tmp_path):
    script = FIXTURE + TIME_HELPERS + js_parts(
        "rangeCone", "toggleZigzag", "refreshProjection", "pollRangeCone", "resetRangeConeRequest"
    ) + """
    const chart={tf:'M15'}, tfSupported=()=>true, panelDue=()=>true, syncRangeCone=()=>{};
    let saved, requests=[];
    const STORE={zigzag:'z'}, writeStore=(k,v)=>{saved=[k,v];};
    const runPanelJob=async(job,path)=>{requests.push(path);};
    toggleZigzag();
    assert.equal(rangeCone.focusNext,true);
    assert.deepEqual(requests,['/api/range-cone?tf=M15&horizon=4h']);
    assert.deepEqual(saved,['z','1']);
    rangeCone.job.data=data;
    toggleZigzag();
    pollRangeCone();
    assert.equal(requests.length,1);
    assert.equal(rangeCone.job.data,null);
    assert.deepEqual(saved,['z','0']);
    console.log(true);
    """
    assert run_node(tmp_path, "zigzag-switch.cjs", script)


def test_guide_shows_observed_source_and_future_turns_then_discards_stale_prices(tmp_path):
    script = FAKE_DOM + "{\n" + FIXTURE + EXAMPLE + js_parts(
        "rangeCone", "el", "setText", "outlookDuration", "renderZigzagGuide"
    ) + """
    const fmtPrice=String, fmtDateTime=String, fmtStamp=String, tzText=()=>'UTC';
    renderZigzagGuide(data, 'ready');
    assert.match($('zigzag-caption').textContent, /1 өдөр/);
    assert.match($('zigzag-source').textContent, /273600.*360000/);
    const list=$('zigzag-prices');
    assert.equal(list.children.length,4);
    assert.match(list.children[0].textContent,/A.*381600.*110/);
    assert.match(list.children[3].textContent,/Төгсгөл.*446400.*90/);
    renderZigzagGuide(null, 'stale');
    assert.equal($('zigzag-caption').textContent,'stale');
    assert.equal(list.children.length,0);
    console.log(true);
    }
    """
    assert run_node(tmp_path, "zigzag-guide.cjs", script)
