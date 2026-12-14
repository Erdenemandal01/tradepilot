"""The four experimental closes belong to the active, matching M15 candle only."""

from backend.tests.test_page_text import FAKE_DOM, js_parts, run_node


FIXTURE = FAKE_DOM + js_parts("STEP", "FORECAST_TF") + """
const assert = require('node:assert/strict');
const at = Date.UTC(2026, 11, 14, 15, 30) / 1000;
const p = {made_at:at, base_price:100, up_probability:0.501, available:true,
    skill:{better_than_baseline:false}, points:[0,1,2,3].map(i => ({
      time:at+i*900, close:101+i, low:98-i, high:108+i
    }))};
const state = {snap:{prediction:p}, timeframe:'M15', offset:8};
"""


def test_preview_uses_closing_times_across_midnight_and_clears_on_other_intervals(tmp_path):
    code = js_parts("el", "fmtPrice", "fmtPercent", "fmtDateTime", "shifted", "pad2", "fmtDay",
                    "fmtClock", "tzText", "renderForecastPreview")
    result = run_node(tmp_path, "preview.cjs", FIXTURE + code + r"""
      let switched, supported=true;
      const pickTimeframe=tf=>{switched=tf;}, tfSupported=()=>supported;
      const note=$('forecast-note');
      renderForecastPreview({kind:'drawn',p,skill:p.skill});
      const steps = note.all(node=>node.className==='forecast-step');
      assert.deepEqual(steps.map(n=>n.children[0].textContent), ['23:45','00:00','00:15','00:30']);
      assert.deepEqual(steps.map(n=>n.children[1].textContent), ['101.00','102.00','103.00','104.00']);
      assert.match(steps[3].title,/2026.12.15 00:30 UTC\+8 .*95.00–111.00/);
      assert.match(note.textContent,/50.1% .*Давуу тал батлагдаагүй/);
      renderForecastPreview({kind:'other_tf'}, 'M15');
      assert.doesNotMatch(note.textContent,/104.00/);
      note.all(n=>n.tagName==='BUTTON')[0].listeners.click[0]();
      assert.equal(switched,'M15');
      supported=false;
      renderForecastPreview({kind:'other_tf'}, 'M15');
      assert.equal(note.textContent,'M15');
      renderForecastPreview({kind:'off'}, 'хүлээж байна');
      assert.equal(note.textContent,'хүлээж байна');
      console.log(true);
    """)
    assert result is True


def test_preview_rejects_mismatched_or_future_anchor_and_avoids_clipped_labels(tmp_path):
    code = js_parts("FORECAST_LATE_S", "forecastView", "forecastWordPlace", "WORD_HALF_WIDTH", "WORD_NEAR",
                    "WORD_FAR", "toChartTime", "levelBoxes")
    result = run_node(tmp_path, "forecast-anchor.cjs", FIXTURE + code + """
      const forecastPref={on:true}, forecastSkill=s=>s, forecastShape=()=>true;
      const closed={time:at-900, close:100, closed:true};
      let now=at, width=150;
      const estimatedNow=()=>now;
      const chart = {tf:'M15',loadedTf:'M15',forecast:{},bars:[closed],shift:0,
        series:{priceToCoordinate:y=>110-y},
        api:{paneSize:()=>({width,height:100}),timeScale:()=>({timeToCoordinate:t=>100+(t-at)/90})}};
      assert.equal(forecastView().kind,'drawn');
      closed.close=99;
      assert.equal(forecastView().kind,'off');
      closed.close=100; now=at-1;
      assert.equal(forecastView().kind,'off');
      assert.deepEqual(forecastWordPlace(p),{time:at+1800,side:'belowBar'});
      width=50;
      assert.equal(forecastWordPlace(p),null);
      console.log(true);
    """)
    assert result is True


def test_forecast_dots_match_the_preview_and_range_cone_through_hour_end(tmp_path):
    code = js_parts("forecastSlots", "FORECAST_POINTS", "FORECAST_COLOR", "drawForecastSeries", "toChartTime")
    result = run_node(tmp_path, "forecast-times.cjs", FIXTURE + code + """
      const placeForecastWord=()=>{};
      const series=()=>({applyOptions(){},setData(rows){this.rows=rows;}});
      const chart={tf:'M15',loadedTf:'M15',bars:[{time:at-900,closed:true}],shift:8*3600,
        forecast:{line:series(),low:series(),high:series()}};
      const closes=[at,at+900,at+1800,at+2700,at+3600];
      assert.deepEqual(forecastSlots(),closes);
      chart.bars.push({time:at,closed:false});
      assert.deepEqual(forecastSlots(),closes);
      drawForecastSeries(p,true);
      for (const series of Object.values(chart.forecast)) {
        assert.deepEqual(series.rows.map(row=>row.time-chart.shift),closes);
      }
      assert.deepEqual(chart.forecast.line.rows.map(row=>row.value),[100,101,102,103,104]);
      console.log(true);
    """)
    assert result is True
