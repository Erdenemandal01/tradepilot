"""The weekly preview uses its own D1 axis, regardless of the active chart interval.

Its button, its two inner switches, its one request (GET /api/range-cone?tf=D1) and its words are the page's own code
run in node over a stand-in DOM, with a clock moved by hand and answers given by the test.
"""

import json
import re

import numpy as np
import pandas as pd
import pytest

from backend.app.core import rangecone
from backend.tests.conftest import ROOT
from backend.tests.test_page_text import APP, FAKE_DOM, MARKET_PARTS, PAGE, TREE, js_part, js_parts, run_node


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
    const readStore=()=>null, writeStore=()=>{}, STORE={}, tfSupported=()=>true;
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
    """ + js_parts("week", "pollWeek", "syncWeek", "toggleWeek", "toggleWeekLayer",
                   "readRangeCone", "STEP", "MONTHS", "WEEK_OFFSET", "CONE_REASONS",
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
      const intervals=[...Object.keys(STEP),...Object.keys(MONTHS)];
      assert.deepEqual(['M1','M15','D1','W1','MN1','MN12'].filter(tf=>!intervals.includes(tf)),[]);
      for (const tf of intervals) {
        chart.tf=tf;
        syncWeek();
        assert.deepEqual(plot.drawn,[at,true,true]);
        assert.equal(plot.hidden,false);
        assert.equal($('week-range').text,'86–114');
        assert.equal($('week-target').text,'103');
      }
      chart.tf='W1';
      toggleWeekLayer('line');
      assert.deepEqual(plot.drawn,[at,false,true]);
      assert.equal($('week-line')['aria-pressed'],'false');
      assert.equal($('week-bands')['aria-pressed'],'true');
      toggleWeekLayer('line');
      assert.equal($('week-line')['aria-pressed'],'true');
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


# ---------------------------------------------------------------- the button, the request and the words

WEEK_IDS = ("week-toggle", "week-panel", "week-status", "week-keys", "week-line", "week-target", "week-bands", "week-range", "week-plot")


def panel_script(stored: dict[str, str] | None = None) -> str:
    """The panel as the page runs it: the markup's own first state, app.js' wiring, and a browser that kept ``stored``."""
    markup = {ident: TREE.by_id(ident)["attrs"] for ident in WEEK_IDS}
    wiring = "\n".join(re.findall(r"^ +(on\('week-.*;)\r?$", APP, re.M))
    assert wiring.count("on('week-") == 3, wiring
    return FAKE_DOM + f"const MARKUP = {json.dumps(markup)}, saved = {json.dumps(stored or {})};\n" + r"""
const assert = require('node:assert/strict');
for (const [id, attrs] of Object.entries(MARKUP)) { $(id).hidden = 'hidden' in attrs; Object.assign($(id).attrs, attrs); }
const window = { localStorage: { getItem: k => saved[k] ?? null, setItem: (k, v) => { saved[k] = v; } } };
const utc = text => Date.parse(text.replace(' ', 'T') + ':00Z') / 1000;
let CLOCK = utc('2026-12-22 09:00');
Date.now = () => CLOCK * 1000;
class AuthError extends Error {}
const requests = [], getJSON = url => new Promise((resolve, reject) => requests.push({ url, resolve, reject }));
const settle = () => new Promise(resolve => setImmediate(resolve));
const source = { name: 'binance', symbol: 'XAUUSDT' }, panels = { candleWall: 0 };
const state = { offset: 8, lost: false, leaving: false, source, tick: null, tickWall: 0 };
const chart = { tf: 'M15', loadedTf: 'M15', supported: null, stale: false, bars: [], index: new Map(), info: { source: 'binance', symbol: 'XAUUSDT' } };
""" + js_parts(
        "STEP", "MONTHS", "WEEK_OFFSET", "MINUS", "DASH", "SVG_NS", "COLOR", "CONE_BANDS", "CONE_REASONS", "STORE",
        "REQUEST_TIMEOUT_MS", "PANEL_AFTER_CLOSE_MS", "PANEL_FAIL_PAUSE_MS", "PANEL_RETRY_MIN_MS", "PANEL_RETRY_MAX_MS",
        "readStore", "writeStore", "candleOpen", "nextOpen", "knownTf", "tfSupported", "pad2", "shifted", "fmtDay", "fmtDateTime",
        "fmtPrice", "tzText", "estimatedNow", "nowSeconds", "on", "setText", "show", "panelFailure", "panelErrorText", "panelDue",
        "runPanelJob", "readRangeCone", "week", "syncWeek", "pollWeek", "toggleWeekLayer", "toggleWeek", "renderWeekPlot",
        *MARKET_PARTS) + wiring + r"""
// The tick of a server whose market has its daily hour off from 22:00 to 23:00 UTC.
function tick(text, change) {
  CLOCK = utc(text);
  state.tick = { now: CLOCK, feed: 'ok', market: { closes_at: utc('2026-12-22 22:00'), reopens_at: utc('2026-12-22 23:00'), kind: 'break', previous: null }, ...change };
  state.tickWall = Date.now();
}
function showChart(tf) { // three candles of the interval, the last one forming
  const now = candleOpen(CLOCK, tf), before = candleOpen(now - 1, tf);
  chart.tf = chart.loadedTf = tf;
  chart.bars = [candleOpen(before - 1, tf), before, now].map((time, i) => ({ time, closed: i < 2 }));
  chart.index = new Map(chart.bars.map((b, i) => [b.time, i]));
}
function answer(asOf, change) {
  const at = i => asOf + i * 86400;
  return { feed: { source: 'binance', symbol: 'XAUUSDT', timeframe: 'D1' }, timeframe: 'D1', available: true, reason: null, anchor: 4100, as_of: asOf,
    horizon_steps: 7, horizon_seconds: 604800, samples: 41,
    points: Array.from({ length: 8 }, (_, i) => ({ step: i, time: at(i), p025: 4100 - 30 * i, p10: 4100 - 20 * i, p25: 4100 - 10 * i, p50: 4100,
      p75: 4100 + 10 * i, p90: 4100 + 20 * i, p975: 4100 + 30 * i })),
    targets: [{ side: 'upper', price: 4240, hits: 9, total: 41, probability: 9 / 41 }, { side: 'lower', price: 3960, hits: 0, total: 41, probability: 0 }],
    projection: { samples: 40, recent_change: 12.5, recent_range: 80, fast_change: -3, fast_steps: 1,
      points: [[0, 4100], [4, 4060.5], [7, 4133.25]].map(([step, price]) => ({ step, time: at(step), price })) }, ...change };
}
const press = id => $(id).listeners.click.forEach(fn => fn({}));
const count = tag => $('week-plot').hidden ? 0 : $('week-plot').all(n => n.tagName === tag).length;
const drawn = () => [count('POLYLINE'), count('POLYGON')]; // the pink path, the bands
const pressed = () => ['week-line', 'week-bands'].map(id => $(id).getAttribute('aria-pressed'));
const words = () => $('week-status').textContent;
"""


@pytest.mark.parametrize("tf", ["M15", "W1", "MN1"])
def test_the_week_button_opens_asks_once_and_turns_its_two_layers(tmp_path, tf):
    script = panel_script() + f"const TF = '{tf}';" + r"""
    (async () => {
      tick('2026-12-22 09:00'); showChart(TF);
      const url = '/api/range-cone?tf=D1', today = utc('2026-12-22 00:00');
      syncWeek(); pollWeek(); // closed, as index.html has it: nothing shown, nothing asked for
      assert.equal($('week-panel').hidden, true); assert.equal($('week-toggle').getAttribute('aria-expanded'), 'false'); assert.equal(requests.length, 0);
      press('week-toggle');
      assert.equal($('week-panel').hidden, false); assert.equal($('week-toggle').getAttribute('aria-expanded'), 'true');
      assert.deepEqual(saved, { 'tradepilot.chart.week': '1' });
      assert.equal(words(), 'Өдрийн хаалтаар тооцоолж байна…'); assert.equal($('week-keys').hidden, true); assert.deepEqual(drawn(), [0, 0]);
      for (let i = 0; i < 5; i++) { CLOCK += 2; pollWeek(); } // the page's own looks while the answer is on its way
      assert.deepEqual(requests.map(r => r.url), [url]);
      requests[0].resolve(answer(today)); await settle();
      assert.equal(words(), '12.22 → 12.29 08:00 UTC+8'); assert.equal($('week-keys').hidden, false);
      assert.equal($('week-target').textContent, '4133.25'); assert.equal($('week-range').textContent, '3960.00–4240.00');
      assert.deepEqual(drawn(), [1, 3]); assert.deepEqual(pressed(), ['true', 'true']);
      // The two switches inside turn on their own, and ask for nothing.
      press('week-line'); assert.deepEqual(drawn(), [0, 3]); assert.deepEqual(pressed(), ['false', 'true']);
      press('week-bands'); assert.deepEqual(drawn(), [0, 0]); assert.deepEqual(pressed(), ['false', 'false']); assert.equal($('week-plot').hidden, true);
      press('week-line'); assert.deepEqual(drawn(), [1, 0]); assert.deepEqual(pressed(), ['true', 'false']);
      press('week-bands'); assert.deepEqual(drawn(), [1, 3]);
      assert.equal(requests.length, 1);
      // The same day: asked again after five minutes, not before.
      CLOCK = utc('2026-12-22 09:04'); pollWeek(); assert.equal(requests.length, 1);
      CLOCK = utc('2026-12-22 09:06'); pollWeek(); assert.deepEqual(requests.map(r => r.url), [url, url]);
      requests[1].resolve(answer(today)); await settle(); assert.deepEqual(drawn(), [1, 3]);
      // Closed again: kept in the browser, nothing asked for, and an answer still on its way is dropped.
      CLOCK = utc('2026-12-22 09:12'); pollWeek(); assert.equal(requests.length, 3);
      const held = week.job.data; press('week-line'); press('week-bands'); press('week-toggle');
      assert.deepEqual(saved, { 'tradepilot.chart.week': '0' }); assert.equal($('week-panel').hidden, true); assert.equal($('week-toggle').getAttribute('aria-expanded'), 'false');
      requests[2].resolve(answer(today)); await settle(); assert.equal(week.job.data, held); // the same object, not the new answer
      CLOCK += 3600; pollWeek(); assert.equal(requests.length, 3);
      // Opened with both layers off it would show nothing: both come back, over a new answer.
      press('week-toggle'); assert.equal(requests.length, 4); requests[3].resolve(answer(today)); await settle();
      assert.deepEqual(drawn(), [1, 3]); assert.deepEqual(pressed(), ['true', 'true']);
      console.log(true);
    })();
    """
    assert run_node(tmp_path, "week-button.cjs", script) is True


@pytest.mark.parametrize("tf", ["M15", "W1", "MN1"])
def test_the_week_panel_says_a_lost_feed_a_closed_market_and_a_failure_in_words(tmp_path, tf):
    script = panel_script({"tradepilot.chart.week": "1"}) + f"const TF = '{tf}';" + r"""
    (async () => {
      const today = utc('2026-12-22 00:00'), resting = said => {
        syncWeek(); assert.equal(words(), said); assert.deepEqual(drawn(), [0, 0]); assert.equal($('week-keys').hidden, true); assert.equal($('week-panel').hidden, false);
      };
      const back = () => { syncWeek(); assert.deepEqual(drawn(), [1, 3]); assert.equal($('week-keys').hidden, false); };
      tick('2026-12-22 09:00'); showChart(TF);
      syncWeek(); assert.equal($('week-panel').hidden, false); assert.equal($('week-toggle').getAttribute('aria-expanded'), 'true'); // as the reader left it
      // The first request fails: said in words, asked again after the pause, never left blank.
      pollWeek(); requests[0].reject(Object.assign(new Error('http 503'), { status: 503 })); await settle();
      resting('Сервер энэ хэсгийг одоогоор өгч чадахгүй байна (503).');
      CLOCK += 20; pollWeek(); assert.equal(requests.length, 1);
      CLOCK += 11; pollWeek(); assert.equal(requests.length, 2);
      requests[1].resolve({ ...answer(today), timeframe: 'M15' }); await settle(); // an answer of another interval is refused
      resting('Серверийн хариуг уншиж чадсангүй.');
      CLOCK += 31; pollWeek(); requests[2].resolve(answer(today, { available: false, reason: 'insufficient_history', samples: 29, points: [], targets: [] })); await settle();
      resting('Тооцоонд 30 бүтэн түүхэн цонх хэрэгтэй (29/30).');
      CLOCK += 16; pollWeek(); requests[3].resolve(answer(today)); await settle(); back();
      // The server is lost: nothing asked for, however long; then the source is late or down.
      state.lost = true; resting('Ханшийн мэдээлэл хоцорсон.');
      CLOCK += 900; pollWeek(); assert.equal(requests.length, 4); state.lost = false;
      for (const feed of ['late', 'down']) { tick('2026-12-22 09:30', { feed }); resting('Ханшийн мэдээлэл хоцорсон.'); }
      tick('2026-12-22 09:30'); back();
      chart.stale = true; resting('Хамгийн сүүлийн өдрийн хаалтыг хүлээж байна.'); chart.stale = false; back();
      // The market closes by the page's own clock: said so, nothing asked for; it comes back with the reopening.
      tick('2026-12-22 21:59'); back();
      for (const now of ['2026-12-22 22:00', '2026-12-22 22:59']) {
        CLOCK = utc(now); resting('Зах зээл хаалттай. Нээгдсэний дараах эхний лаа хаагдахад шинэчилнэ.');
        pollWeek(); assert.equal(requests.length, 4);
      }
      CLOCK = utc('2026-12-22 23:00'); back(); pollWeek(); assert.equal(requests.length, 5);
      requests[4].resolve(answer(today)); await settle(); back();
      // The day ends: yesterday's week goes until the new day's answer is there.
      CLOCK = utc('2026-12-23 00:00'); resting('Хамгийн сүүлийн өдрийн хаалтыг хүлээж байна.');
      pollWeek(); requests[5].resolve(answer(utc('2026-12-23 00:00'))); await settle(); back();
      assert.equal(words(), '12.23 → 12.30 08:00 UTC+8');
      // A source without daily candles.
      chart.supported = ['M1', 'M15', 'W1', 'MN1']; resting('Энэ эх үүсвэрт өдрийн лаа алга.'); CLOCK += 900; pollWeek(); assert.equal(requests.length, 6);
      assert.deepEqual([...new Set(requests.map(r => r.url))], ['/api/range-cone?tf=D1']);
      console.log(true);
    })();
    """
    assert run_node(tmp_path, "week-words.cjs", script) is True


def test_another_interval_neither_asks_for_the_week_again_nor_loses_its_answer(tmp_path):
    script = panel_script() + r"""
    const noop = () => {}, live = {}, fs = { held: null }, panelTick = pollWeek;
    const [resetPositionFeed, renderTimeframes, updateTitle, applyTimeScale, renderChartNote, renderLiveState, syncEma, syncPriceLines, refreshFocusedPosition,
      renderPositionStatus, renderChartSignalStatus, analysisIntervalChanged, syncAnalysisZones, renderAnalysis] = Array(14).fill(noop);
    """ + js_part("pickTimeframe") + r"""
    (async () => {
      tick('2026-12-22 09:00'); showChart('M15'); press('week-toggle');
      const loaded = chart.info;
      for (const tf of ['W1', 'MN1', 'M15', 'MN1']) { CLOCK += 1; pickTimeframe(tf); assert.equal(chart.tf, tf); assert.equal($('week-panel').hidden, false); }
      assert.deepEqual(requests.map(r => r.url), ['/api/range-cone?tf=D1']);
      requests[0].resolve(answer(utc('2026-12-22 00:00'))); await settle();
      assert.deepEqual(drawn(), [0, 0]); // the chart has no candles of the interval yet: whose feed they are is not known
      chart.info = loaded; showChart('MN1'); syncWeek(); assert.deepEqual(drawn(), [1, 3]);
      pickTimeframe('W1'); chart.info = loaded; showChart('W1'); pollWeek(); assert.deepEqual(drawn(), [1, 3]);
      assert.equal(requests.length, 1);
      console.log(true);
    })();
    """
    assert run_node(tmp_path, "week-switch.cjs", script) is True


def test_the_week_panel_is_wired_to_every_change_it_depends_on():
    assert "open: readStore(STORE.week) === '1'," in js_part("week") and "week: 'tradepilot.chart.week'," in APP  # closed by default
    assert APP.count("'/api/range-cone?tf=D1'") == APP.count("range-cone") - APP.count("GET /api/range-cone?tf=D1") == 1
    # The market's turn, a new day, a chart that stopped, a snapshot, new candles, another interval, the first view.
    for name in ("noteMarketTurn", "takeTick", "watchdog", "renderSnapshotParts", "setBars", "pickTimeframe", "initPanels"):
        assert "safe(syncWeek);" in js_part(name), name
    assert "    pollWeek();\n" in js_part("panelTick")
    # Open, it counts as one layer that is on («Давхарга»).
    assert """fold.querySelectorAll('button[aria-pressed="true"], #week-toggle[aria-expanded="true"]').length""" in APP


# ---------------------------------------------------------------- the answer


def test_the_week_refuses_an_answer_whose_feed_times_or_numbers_do_not_agree(tmp_path):
    result = run_node(tmp_path, "week-reader.cjs", panel_script() + r"""
      const data = answer(utc('2026-12-22 00:00'));
      assert.equal(readRangeCone(data), data);
      const plain = structuredClone(data); delete plain.projection; assert.equal(readRangeCone(plain), plain); // gaps left no path
      const none = { ...data, available: false, reason: 'stale', anchor: null, points: [], targets: [] }; assert.equal(readRangeCone(none), none);
      const wrong = [
        d => d.feed.source = 'other', d => d.feed.symbol = 'OTHER', d => d.feed.timeframe = 'M15', d => delete d.feed, d => d.timeframe = 'M15',
        d => d.available = 1, d => d.samples = 29, d => d.samples = 40.5, d => d.horizon_steps++, d => d.horizon_seconds++, d => d.as_of += 3600,
        d => d.anchor = 0, d => d.points[2].time++, d => d.points[2].step = 3, d => d.points.pop(), d => d.points[3].p90 = 4090, d => d.points[0].p975++,
        d => d.points[4].p50 = NaN, d => d.points[7].p025 = -1,
        d => d.targets[0].probability = 0.9, d => d.targets[0].price++, d => d.targets[0].total = 40, d => d.targets[0].hits = 42, d => d.targets[0].side = 'up',
        d => d.targets[1] = d.targets[0], d => d.targets = null,
        d => d.projection.samples = 19, d => d.projection.samples = 41, d => d.projection.fast_steps = 0, d => d.projection.recent_range = -1,
        d => d.projection.recent_change = null, d => d.projection.points = [], d => d.projection.points[0].price++, d => d.projection.points[1].time++,
        d => d.projection.points[1].step = 7, d => d.projection.points[1].price = 0, d => d.projection.points.pop(),
      ];
      for (const [i, change] of wrong.entries()) {
        const copy = structuredClone(data);
        change(copy);
        assert.throws(() => readRangeCone(copy), /range cone/, 'change ' + i + ': ' + change);
      }
      for (const body of [null, undefined, 'x', []]) assert.throws(() => readRangeCone(body), /range cone/);
      console.log(true);
    """)
    assert result is True


def test_the_week_draws_the_servers_own_answer(tmp_path):
    # The server's calculation over invented daily candles, as GET /api/range-cone?tf=D1 sends it.
    day, end = 86400, int(pd.Timestamp("2026-12-22T00:00:00Z").timestamp())

    def body(days: int) -> dict:
        rng = np.random.default_rng(7)
        closes = 4000 * np.exp(np.cumsum(rng.normal(0, 0.01, days)))
        opens = np.r_[4000.0, closes[:-1]]
        frame = pd.DataFrame({"time": end - day * np.arange(days, 0, -1), "open": opens, "high": np.maximum(opens, closes) * 1.004,
                              "low": np.minimum(opens, closes) * 0.996, "close": closes, "closed": True})
        return {**rangecone.forecast(frame, now=end + 60), "feed": {"source": "binance", "symbol": "XAUUSDT", "timeframe": "D1"}}

    full, thin = body(7 * 60 + 1), body(7 * 12 + 1)
    assert full["available"] and full["projection"] and full["targets"] and not thin["available"]
    got = run_node(tmp_path, "week-server.cjs", panel_script() + f"const FULL = {json.dumps(full)}, THIN = {json.dumps(thin)};" + r"""
    (async () => {
      const out = [];
      tick('2026-12-22 09:00'); showChart('M15'); press('week-toggle');
      requests[0].resolve(THIN); await settle(); out.push([words(), ...drawn()]);
      CLOCK += 16; pollWeek(); requests[1].resolve(FULL); await settle();
      out.push([words(), ...drawn(), $('week-target').textContent, $('week-range').textContent]);
      console.log(JSON.stringify(out));
    })();
    """)
    last = full["points"][-1]
    assert got == [["Тооцоонд 30 бүтэн түүхэн цонх хэрэгтэй (12/30).", 0, 0],
                   ["12.22 → 12.29 08:00 UTC+8", 1, 3, f"{full['projection']['points'][-1]['price']:.2f}",
                    f"{last['p10']:.2f}–{last['p90']:.2f}"]]


def test_the_week_has_words_for_every_reason_the_server_gives():
    server = "".join((ROOT / "backend" / "app" / name).read_text(encoding="utf-8") for name in ("core/rangecone.py", "timeframe_positions.py"))
    reasons = set(re.findall(r'\bunavailable\("(\w+)"', server))
    assert reasons == {"insufficient_history", "invalid_history", "stale", "unavailable"}
    assert set(re.findall(r"^    (\w+): '", js_part("CONE_REASONS"), re.M)) == reasons
