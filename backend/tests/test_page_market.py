"""The page while gold's market is closed: the chart stands still and goes on by itself (2026-12-23).

The feed trades 24/7; the server leaves the candles of closed hours out, joins the first candle after a closure to the
last one before it (``joined``) and names the closure in every tick (``market``). These tests run app.js' own functions
in node over a small stand-in server that follows the documented answer shapes (docs/WEB.md), on its own clock: no
network, no server code, no real time. The hours come from core.sessions, the calendar the server uses.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import pytest

from backend.app.core import sessions
from backend.tests.test_page_text import APP, CSS, FAKE_DOM, MARKET_PARTS, PAGE, js_part, js_parts, run_node


def utc(text: str) -> int:
    return int(datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc).timestamp())


def closures(start: str, end: str, kinds: dict[int, str] | None = None) -> list[dict[str, Any]]:
    """The closures between two moments as the tick names them, from the calendar's quarter hours."""
    out: list[dict[str, Any]] = []
    t, stop = utc(start), utc(end)
    while t < stop:
        if sessions.calendar_closed(t):
            begin = t
            while sessions.calendar_closed(t):
                t += 900
            kind = "break" if t - begin == 3600 else "weekend" if sessions.holiday_closure(begin) is None else "holiday"
            before = {key: out[-1][key] for key in ("closes_at", "reopens_at")} if out else None
            out.append({"closes_at": begin, "reopens_at": t, "kind": kind, "previous": before})
        t += 900
    return out


# The weeks used below: a plain December weekend with the daily breaks around it, Christmas 2026 (a closure of 76 h)
# and a week of US summer time.
WINTER = closures("2026-12-16 00:00", "2026-12-23 12:00")
CHRISTMAS = closures("2026-12-22 00:00", "2026-12-30 00:00")
SUMMER = closures("2026-07-08 00:00", "2026-07-15 00:00")

TIME = js_parts("STEP", "MONTHS", "WEEK_OFFSET", "MINUS", "DASH", "EN_DASH", "candleOpen", "nextOpen", "pad2", "shifted",
                "fmtClock", "fmtDay", "dayIndex", "fmtStamp", "fmtStampSec", "fmtDate", "fmtDateTime", "fmtPrice", "tzText",
                "fmtSigned")
CLOCK = r"""
const assert = require('node:assert/strict');
const utc = text => Date.parse(text.replace(' ', 'T') + ':00Z') / 1000;
let CLOCK = 0;
Date.now = () => Math.round(CLOCK * 1000);
const performance = { now: () => Date.now() };
"""


def test_the_calendar_of_these_tests_is_the_specifications():
    def spans(rows):
        return [(datetime.fromtimestamp(r["closes_at"], timezone.utc).strftime("%m-%d %H:%M"),
                 datetime.fromtimestamp(r["reopens_at"], timezone.utc).strftime("%m-%d %H:%M"), r["kind"]) for r in rows]

    assert ("12-18 22:00", "12-20 23:00", "weekend") in spans(WINTER) and ("12-21 22:00", "12-21 23:00", "break") in spans(WINTER)
    assert ("12-24 18:45", "12-27 23:00", "holiday") in spans(CHRISTMAS)
    assert ("07-10 21:00", "07-12 22:00", "weekend") in spans(SUMMER) and ("07-13 21:00", "07-13 22:00", "break") in spans(SUMMER)


# ---------------------------------------------------------------- the helpers

HELPERS = CLOCK + FAKE_DOM + TIME + js_parts("estimatedNow", *MARKET_PARTS) + r"""
const state = { tick: null, tickWall: 0, offset: 8 };
const chart = { bars: [], index: new Map(), tf: 'M15', loadedTf: 'M15', shift: 28800 };
function at(text) { CLOCK = utc(text); }
function tickAt(text, market) { at(text); state.tick = { now: CLOCK, market: market }; state.tickWall = Date.now(); }
function load(tf, opens, joined) {
  chart.tf = chart.loadedTf = tf;
  chart.bars = opens.map(t => (joined || []).includes(t) ? { time: utc(t), joined: true, closed: true } : { time: utc(t), closed: true });
  chart.index = new Map(chart.bars.map((b, i) => [b.time, i]));
}
"""


def test_the_market_turns_by_the_pages_own_clock_and_is_open_without_a_block(tmp_path):
    script = HELPERS + f"const WEEKEND = {json.dumps(WINTER[2])};\n" + r"""
    // The last tick is from Friday 21:59; nothing comes after it.
    tickAt('2026-12-18 21:59', { open: true, last_price: null, last_time: null, ...WEEKEND });
    assert.deepEqual(marketState(), { open: true });
    assert.equal(reopenWords(), '');
    CLOCK += 59; assert.equal(marketState().open, true);
    CLOCK += 1; // 22:00:00
    assert.deepEqual(marketState(), { open: false, closesAt: utc('2026-12-18 22:00'), reopensAt: utc('2026-12-20 23:00'),
      kind: 'weekend', lastPrice: null, lastTime: null });
    assert.equal(reopenWords(), '12.21 07:00-д нээгдэнэ'); // another day in the display zone: with the date
    at('2026-12-20 22:59'); assert.equal(marketState().open, false);
    assert.equal(reopenWords(), '07:00-д нээгдэнэ'); // the same day by then
    state.offset = 0; assert.equal(reopenWords(), '23:00-д нээгдэнэ'); state.offset = 8;
    at('2026-12-20 23:00'); assert.equal(marketState().open, true);
    // A closed block names the last market price; no block, or a broken one, is an open market.
    tickAt('2026-12-19 12:00', { open: false, last_price: 4200.5, last_time: utc('2026-12-18 22:00'), ...WEEKEND });
    assert.equal(marketState().lastPrice, 4200.5);
    for (const bad of [undefined, null, 'closed', {}, { closes_at: 5, reopens_at: 5 }, { closes_at: '1', reopens_at: 9e9 },
                       { closes_at: 1 }, { open: false, last_price: 1 }]) {
      tickAt('2026-12-19 12:00', bad);
      assert.deepEqual(marketState(), { open: true });
      assert.deepEqual(knownClosures(), []);
      assert.equal(marketSeconds(100, 1000), 900);
    }
    // The block names the closure before it as well; a missing or broken one costs only that.
    tickAt('2026-12-19 12:00', WEEKEND);
    assert.deepEqual(knownClosures().map(c => c.closes_at), [utc('2026-12-17 22:00'), utc('2026-12-18 22:00')]);
    for (const bad of [undefined, null, {}, 'x', { closes_at: 5, reopens_at: 5 }]) {
      tickAt('2026-12-19 12:00', { ...WEEKEND, previous: bad });
      assert.deepEqual(knownClosures().map(c => c.closes_at), [WEEKEND.closes_at]); assert.equal(marketState().open, false);
    }
    state.tick = null; assert.deepEqual(marketState(), { open: true });
    console.log(true);
    """
    assert run_node(tmp_path, "market-state.cjs", script) is True


def test_a_candle_ends_at_the_close_only_when_the_closure_takes_the_rest_of_it(tmp_path):
    script = HELPERS + f"const WEEKEND = {json.dumps(WINTER[2])}, BREAK = {json.dumps(WINTER[3])}, XMAS = {json.dumps(CHRISTMAS[2])};\n" + r"""
    const end = (tf, open) => new Date(candleEnd(utc(open), tf) * 1000).toISOString().slice(5, 16);
    tickAt('2026-12-18 20:30', WEEKEND);
    assert.equal(end('M15', '2026-12-18 21:45'), '12-18T22:00');
    assert.equal(end('H1', '2026-12-18 21:00'), '12-18T22:00');
    assert.equal(end('H4', '2026-12-18 20:00'), '12-18T22:00');
    assert.equal(end('D1', '2026-12-18 00:00'), '12-18T22:00');
    assert.equal(end('W1', '2026-12-14 00:00'), '12-21T00:00'); // Sunday 23:00 still belongs to it
    assert.equal(end('H4', '2026-12-18 16:00'), '12-18T20:00');
    tickAt('2026-12-21 20:30', BREAK); // the daily hour lies inside these: they go on after it
    assert.equal(end('H4', '2026-12-21 20:00'), '12-22T00:00');
    assert.equal(end('D1', '2026-12-21 00:00'), '12-22T00:00');
    assert.equal(end('H1', '2026-12-21 21:00'), '12-21T22:00');
    tickAt('2026-12-24 18:40', XMAS); // the early close at 18:45 UTC, inside all of these
    for (const [tf, open] of [['M2', '18:44'], ['M10', '18:40'], ['M30', '18:30'], ['H1', '18:00'], ['H2', '18:00'], ['H4', '16:00']]) {
      assert.equal(end(tf, '2026-12-24 ' + open), '12-24T18:45', tf);
    }
    assert.equal(end('M15', '2026-12-24 18:15'), '12-24T18:30');
    console.log(true);
    """
    assert run_node(tmp_path, "candle-end.cjs", script) is True


def test_closed_hours_take_no_room_after_the_newest_candle_in_every_place_on_the_time_axis(tmp_path):
    script = HELPERS + js_parts("toChartTime", "logicalX", "positionEdge", "positionSpan", "zoneLogical", "smcEdge") + (
        f"const WEEKEND = {json.dumps(WINTER[2])}, NEXT = {json.dumps(WINTER[3])}, XMAS = {json.dumps(CHRISTMAS[2])};\n") + r"""
    const scale = { timeToIndex: t => chart.index.get(t - chart.shift) ?? null, logicalToCoordinate: i => i * 20 };
    const places = t => [positionEdge(t, scale), zoneLogical(t), smcEdge(t)];
    load('M15', ['2026-12-18 21:15', '2026-12-18 21:30', '2026-12-18 21:45']);
    // Before the close, and without a block: by the clock, as ever.
    const open = ['2026-12-18 21:50', '2026-12-18 22:15', '2026-12-18 23:00'].map(t => { state.tick = null; return places(utc(t)); });
    assert.deepEqual(open, [[1.5 + 1 / 3, 2 + 1 / 3, 1.5 + 1 / 3], [3.5, 4, 3.5], [6.5, 7, 6.5]]);
    tickAt('2026-12-18 21:50', WEEKEND);
    assert.deepEqual(places(utc('2026-12-18 21:50')), open[0]);
    // Closed: every moment of it on the right edge of the last candle, and it never grows.
    for (const now of ['2026-12-18 22:00', '2026-12-18 22:15', '2026-12-19 12:00', '2026-12-20 22:59']) {
      at(now);
      assert.deepEqual(places(CLOCK), [2.5, 2.5, 2.5], now);
    }
    // A plan that expires after the reopening reaches only its market time past the candle.
    assert.deepEqual(places(utc('2026-12-20 23:15')), [3.5, 4, 3.5]);
    // Reopened: the tick names the next closure, and the one before.
    tickAt('2026-12-20 23:03', NEXT);
    assert.deepEqual(places(CLOCK), [2.7, 3.2, 2.7]);
    assert.deepEqual(places(utc('2026-12-19 12:00')), [2.5, 2.5, 2.5]);
    // The first candle is there: closed hours lie between the two, whatever is known of the closure.
    load('M15', ['2026-12-18 21:15', '2026-12-18 21:30', '2026-12-18 21:45', '2026-12-20 23:00'], ['2026-12-20 23:00']);
    for (const known of [WEEKEND, null]) {
      tickAt('2026-12-20 23:03', { ...NEXT, previous: known });
      for (const t of ['2026-12-18 22:00', '2026-12-19 12:00', '2026-12-20 22:45']) {
        assert.deepEqual(places(utc(t)), [2.5, 2.5, 2.5], t);
      }
      assert.deepEqual(places(utc('2026-12-20 23:00')), [2.5, 3, 2.5]);
    }
    // An early close inside a candle: its closed rest is its right edge at once.
    load('M30', ['2026-12-24 18:00', '2026-12-24 18:30']);
    tickAt('2026-12-24 18:44', XMAS); assert.ok(positionEdge(CLOCK, scale) < 1);
    for (const now of ['2026-12-24 18:45', '2026-12-24 18:59', '2026-12-25 12:00', '2026-12-27 22:59']) {
      at(now); assert.deepEqual(places(CLOCK), [1.5, 1.5, 1.5], now);
    }
    // A box still open, and its zone's end past the close, stop there; one that began after the close is not drawn.
    load('M15', ['2026-12-18 21:15', '2026-12-18 21:30', '2026-12-18 21:45']);
    tickAt('2026-12-19 12:00', WEEKEND);
    assert.deepEqual(positionSpan(utc('2026-12-18 21:30'), CLOCK, scale, 900), { left: 10, right: 50 });
    assert.equal(positionSpan(utc('2026-12-18 22:30'), CLOCK, scale, 900), null);
    assert.equal(positionSpan(utc('2026-12-20 23:15'), utc('2026-12-20 23:30'), scale, 900), null);
    // A kill zone that lies wholly in closed hours has no width; one that began before the close stops at the edge.
    assert.equal(smcEdge(utc('2026-12-19 07:00')), smcEdge(utc('2026-12-19 10:00')));
    assert.ok(smcEdge(utc('2026-12-18 21:30')) < 2.5 && smcEdge(utc('2026-12-19 01:00')) === 2.5);
    console.log(true);
    """
    assert run_node(tmp_path, "market-places.cjs", script) is True


# ---------------------------------------------------------------- a page over a whole closure

WORLD_PARTS = (
    "LOST_AFTER_MS", "NOTIFY_LOST_AFTER_MS", "SILENT_STREAM_MS", "CANDLE_LIMIT", "CANDLE_PAUSE_MS", "TAIL_BARS", "TAIL_EVERY_MS",
    "TAIL_FAILS_SHOWN", "NARROW_CHART_PX", "HIDDEN_CLOSE_MS", "LIVE_SILENT_MS", "LIVE_LATE_S", "LIVE_DOWN_S", "FALLBACK_FRESH_MS",
    "FIGURE_SPACE", "COLOR", "LIVE_WORDS", "LIVE_HINTS", "SOURCE_NAMES", "SVG_NS", "CIRCLE", "ICONS", "live", "sourceName", "sourceFull",
    "estimatedNow", "nowSeconds", "idleMs", "lostAfterMs", "fmtLeft", "el", "icon", "setText", "show", "noteNode", "validBar",
    "barOf", "updateBar", "barDiffers", "rememberBar", "chartBar", "toChartTime", "chartMessage", "emptyChartWords", "loadCandles", "requestCandles", "setBars",
    "applyBars", "requestTail", "finishLastCandle", "applyList", "liveDrawing", "liveState", "newestAt", "renderLiveState", "onChartEvent", "awayLong",
    "updatePriceLabel", "shownPrice", "renderPrice", "chartStaleWords", "renderChartNote", "renderLive", "noteMarketTurn", "takeTick", "watchdog",
    "chartTurns", "selectiveMode", "renderSelectiveBanner",
)

WORLD = CLOCK + FAKE_DOM.replace("const document = {", "const document = { hidden: false,") + TIME + js_parts(*WORLD_PARTS, *MARKET_PARTS) + r"""
class AuthError extends Error {}
const noop = () => {};
const turned = { boxes: 0, forecast: 0, markers: 0 }; // how often each of these was asked for
const requestPositionRedraw = () => { turned.boxes += 1; }, syncForecast = () => { turned.forecast += 1; }, updateMarkers = () => { turned.markers += 1; };
const [renderStatus, renderCard, renderClock, paintTitle, syncPriceLines, refreshSnapshot,
  captureView, restoreView, startView, updateFollowButton, renderViewRange, renderLegend, syncEma, syncAnalysisZones, focusAfterLoad, syncRangeCone,
  checkStream, restartStream, pushNotice, beep, checkChartStream, panelTick, renderSwing, renderDirectionSelection, renderNewsClock,
  renderDataStatus, retryChart] = Array(27).fill(noop);
const panelFailure = e => ({ kind: 'http' }), panelErrorText = () => 'Алдаа.';
const window = { EventSource: Object.assign(function () {}, { OPEN: 1, CLOSED: 2 }) }, notif = { lostSaid: false }, stream = { source: { readyState: 1 }, restartedAt: 0 };
const state = { snap: null, tick: null, tickWall: 0, tickMono: 0, bootWall: 0, bootMono: 0, offset: 8, symbol: 'XAUUSD', timeframe: 'M15',
  source: { name: 'binance', symbol: 'XAUUSDT' }, lost: false, lostSince: 0, reconnecting: false, leaving: false };
const view = { marketOpen: true, flagKey: null, chartNoteKey: null };
let drawn = []; // what the chart library holds: like it, update() takes the newest or a later time only
const chart = { tf: 'M15', loadedTf: null, bars: [], index: new Map(), last: {}, shift: 0, request: 0, loading: false, startedAt: 0, retryAt: 0,
  tailAt: 0, tailBusy: false, tailFails: 0, stale: false, okAt: null, loadError: null, unavailable: null, info: null, rev: null, hover: null, volume: null,
  label: { text: '', back: '', color: '', price: null, key: '', redraw: null },
  series: { setData(rows) { drawn = rows.slice(); }, update(bar, old) {
    const i = drawn.findIndex(b => b.time === bar.time);
    if (i >= 0 && (old || i === drawn.length - 1)) { drawn[i] = bar; } else if (!old && bar.time > drawn.at(-1).time) { drawn.push(bar); } else { throw new Error('Cannot update'); }
  } } };
nodes['chart-el'] = { clientWidth: 1200 };

// The stand-in server: one price path for every second of the week, the closed hours of its trading left out of the candles.
const price = t => Math.round((4200 + 6 * Math.sin(t / 2900) + 2 * Math.sin(t / 310)) * 100) / 100;
const closureAt = t => CLOSURES.find(c => c.closes_at <= t && t < c.reopens_at);
const trades = t => !closureAt(t);
const closureFrom = t => CLOSURES.find(c => t < c.reopens_at); // the present one, or the next
let START = 0, asked = [], down = false, held = 0; // held: candles that still hold trades of closed hours
function serverBars(tf, now) { // whole minutes: enough for every interval
  const out = [];
  for (let o = candleOpen(START, tf); o <= now; o = nextOpen(o, tf)) {
    const n = nextOpen(o, tf); let bar = null, left = false;
    for (let m = o; m < n; m += 60) {
      if (!trades(m)) continue;
      if (m > now) { left = true; break; }
      const close = price(Math.min(now, m + 60)); if (now < m + 60) left = true;
      bar = bar || { time: o, open: price(m), high: -1, low: 1e9 };
      bar.high = Math.max(bar.high, price(m), close); bar.low = Math.min(bar.low, price(m), close); bar.close = close;
    }
    if (!bar) continue;
    bar.closed = !left; bar.volume = 1;
    if (out.length && nextOpen(out.at(-1).time, tf) !== o) bar.joined = true; // only closed hours were left out
    out.push(bar);
  }
  return out;
}
async function getJSON(url) {
  asked.push(url);
  if (down) throw new Error('down');
  const query = new URLSearchParams(url.split('?')[1]);
  return { source: 'binance', symbol: 'XAUUSDT', history: 'full', gaps: 0, mixed: held, rev: 1, bars: serverBars(query.get('timeframe'), CLOCK).slice(-Number(query.get('limit'))) };
}
function tick() {
  const c = closureFrom(CLOCK), open = trades(CLOCK), last = serverBars('M15', CLOCK).filter(b => b.closed).at(-1);
  const now15 = candleOpen(CLOCK, 'M15');
  const rows = [now15 - 900, now15].filter(trades).map(o => ({ time: o, open: price(o), high: price(o) + 3, low: price(o) - 3, close: price(Math.min(CLOCK, o + 900)), closed: o !== now15 }));
  return { now: CLOCK, feed: 'ok', age: 1, price: price(CLOCK), bid: price(CLOCK) - 0.05, ask: price(CLOCK) + 0.05, poll_seconds: 2, market_closed: !open,
    market: { open: open, closes_at: c.closes_at, reopens_at: c.reopens_at, kind: c.kind, previous: c.previous, last_price: open ? null : last.close, last_time: open ? null : last.time + 900 },
    bars: open ? { M15: rows, H1: rows } : {}, card: { kind: 'hold' } };
}
function candleEvent() {
  const c = closureAt(CLOCK);
  return JSON.stringify({ timeframe: live.tf, mode: c ? 'closed' : 'stream', at: c ? c.closes_at : CLOCK, age: c ? 0 : 0.2, error: null, gaps: 0, rev: 1, bars: serverBars(live.tf, CLOCK).slice(-3) });
}
const line = { tick: true, chart: true }; // which of the two streams is alive
const settle = async () => { for (let i = 0; i < 6; i++) await null; };
async function step(seconds) {
  CLOCK += seconds;
  if (line.chart) onChartEvent(live.source, candleEvent()); // first: a step may be longer than the stream may be silent
  if (line.tick) takeTick(tick(), true);
  watchdog();
  await settle();
}
async function until(text, seconds) { const end = utc(text); while (CLOCK < end) await step(Math.min(seconds, end - CLOCK)); }
async function openPage(tf, text) {
  CLOCK = utc(text); chart.tf = live.tf = tf; live.started = true; live.source = line.chart ? { readyState: 1 } : null;
  state.bootWall = Date.now(); const first = loadCandles(true); takeTick(tick(), false); await first; await step(1);
}
const times = () => drawn.map(b => b.time - chart.shift);
const screen = () => ({ chip: $('chart-live').className.split(' ')[1], chipText: $('chart-live-text').textContent, label: chart.label.text, back: chart.label.back,
  left: $('chart-left').textContent, leftHidden: $('chart-left').hidden, price: $('price-value').textContent, flag: $('price-flag').hidden ? '' : $('price-flag').textContent,
  flagClass: $('price-flag').className, quote: !$('price-quote').hidden, notes: $('chart-notes').children.map(n => n.textContent), noteClass: $('chart-notes').children.map(n => n.className) });
/* The chart holds exactly the market's candles, each once, in order: none of a closed hour, none missing. */
function whole(tf) {
  const all = serverBars(tf, CLOCK), want = all.slice(-chart.bars.length);
  assert.ok(chart.bars.length >= Math.min(all.length, CANDLE_LIMIT));
  assert.deepEqual(times(), want.map(b => b.time));
  assert.deepEqual(chart.bars.map(b => [b.time, b.close, b.closed, b.joined === true]), want.map(b => [b.time, b.close, b.closed, b.joined === true]));
}
"""


def world(rows: list[dict[str, Any]], start: str, body: str) -> str:
    return WORLD + f"const CLOSURES = {json.dumps(rows)};\nSTART = {utc(start)};\n(async () => {{\n{body}\nconsole.log(true);\n}})();\n"


@pytest.mark.parametrize("tf", ["M1", "M2", "M10", "M15", "M30", "H1", "H4", "D1"])
def test_a_page_left_open_over_a_weekend_stands_still_and_goes_on_without_a_reload(tmp_path, tf):
    script = world(WINTER, "2026-12-17 00:00" if tf in ("H1", "H4", "D1") else "2026-12-18 12:00", f"const TF = '{tf}';" + r"""
    await openPage(TF, '2026-12-18 21:50');
    whole(TF);
    assert.equal(screen().chip, 'is-live');
    assert.match(screen().left, new RegExp('^' + TF + ' хаагдах хүртэл '));
    await until('2026-12-18 21:59', 20); await until('2026-12-18 22:00', 1);
    const frozen = JSON.stringify([drawn, chart.bars]), last = chart.bars.at(-1);
    assert.equal(last.closed, true);
    whole(TF);
    for (const [when, by] of [['2026-12-18 22:10', 5], ['2026-12-19 12:00', 600], ['2026-12-20 22:50', 600], ['2026-12-20 22:59', 5]]) {
      await until(when, by);
      const s = screen();
      assert.equal(JSON.stringify([drawn, chart.bars]), frozen, when); // same bars, same last price
      assert.equal(s.chip, 'is-closed'); assert.equal(s.chipText, 'Binance XAUUSDT · зах зээл хаалттай');
      assert.equal(s.label, last.close.toFixed(2) + ' · хаалттай'); assert.equal(s.back, COLOR.raised);
      assert.equal(s.left, when < '2026-12-20 16' ? '12.21 07:00-д нээгдэнэ' : '07:00-д нээгдэнэ');
      assert.equal(s.price, price(utc('2026-12-18 22:00')).toFixed(2)); assert.equal(s.quote, false);
      assert.match(s.flag, /^Зах зээл хаалттай · сүүлийн ханш (12\.19 )?06:00$/); assert.equal(s.flagClass, 'flag flag-closed');
      assert.equal(s.notes.length, 1); assert.equal(s.noteClass[0], 'note note-warn');
      assert.match(s.notes[0], /^Зах зээл хаалттай \(амралтын өдөр\)\. График (12\.19 )?06:00-д зогссон, (12\.21 )?07:00-д нээгдэхэд үргэлжилнэ\. Хаалттай үеийн Binance XAUUSDT-ийн арилжааг графикт зурахгүй\. Цагийн хуваарь брокерынхоос өөр байж болно\.$/);
    }
    assert.equal(asked.length, 1); // the first load: nothing was asked for over the weekend
    await until('2026-12-20 23:01', 1);
    whole(TF);
    assert.deepEqual(knownClosures().map(c => c.closes_at), [utc('2026-12-18 22:00'), utc('2026-12-21 22:00')]); // the ticks name Monday's break now
    const next = chart.bars.at(-1);
    assert.equal(chart.bars.length, JSON.parse(frozen)[1].length + (TF === 'M1' ? 2 : 1));
    assert.equal(chart.bars.find(b => b.time > last.time).joined, true); // right beside the last one before
    assert.equal(next.closed, false);
    const s = screen();
    assert.equal(s.chip, 'is-live'); assert.deepEqual(s.notes, []); assert.equal(s.flag, ''); assert.equal(s.quote, true);
    assert.equal(s.price, price(CLOCK).toFixed(2));
    await until('2026-12-20 23:20', 5);
    whole(TF);
    assert.equal(asked.length, 1); // no reload of the history, no reload of the page
    assert.equal(chart.stale, false);
    """)
    assert run_node(tmp_path, "weekend.cjs", script) is True


@pytest.mark.parametrize("tf", ["M1", "M15", "H1"])
def test_with_a_dead_chart_stream_the_last_candle_is_finished_and_the_reopening_comes_by_the_fallback(tmp_path, tf):
    script = world(WINTER, "2026-12-18 12:00", f"const TF = '{tf}';" + r"""
    line.chart = false;
    await openPage(TF, '2026-12-18 21:50');
    await until('2026-12-18 21:59', 2); await step(58);
    // The market closes by the page's own clock, between two ticks: the markers, the boxes and the forecast follow at once.
    line.tick = false; const seen = { ...turned }; await step(1); assert.deepEqual(turned, seen); await step(1);
    assert.deepEqual(turned, { boxes: seen.boxes + 1, forecast: seen.forecast + 1, markers: seen.markers + 1 });
    line.tick = true; assert.equal(screen().chip, 'is-closed'); // not «late», not «down»
    // Its final values are not there yet: asked for every 15 s, not on every look of the watchdog.
    const real = serverBars, early = asked.length;
    serverBars = (tf, now) => real(tf, Math.min(now, utc('2026-12-18 21:59')));
    await until('2026-12-18 22:01', 1);
    assert.equal(chart.bars.at(-1).closed, false); assert.ok(asked.length - early >= 3 && asked.length - early <= 4, String(asked.length - early));
    serverBars = real; await until('2026-12-18 22:02', 2);
    assert.equal(chart.bars.at(-1).closed, true); // its final values were asked for: the ticks carry no candles now
    whole(TF);
    const before = asked.length, frozen = JSON.stringify(drawn);
    await until('2026-12-20 22:59', 300);
    assert.equal(asked.length, before); assert.equal(JSON.stringify(drawn), frozen);
    await until('2026-12-20 23:20', 2);
    whole(TF);
    assert.equal(chart.bars.filter(b => b.joined).length, 1);
    const full = asked.slice(before).filter(url => url.endsWith('limit=1500')).length;
    assert.equal(full, TF === 'M15' ? 1 : 0); // a tick's rows do not say `joined`: M15 loads its history once
    assert.equal(screen().chip, 'is-poll');
    """)
    assert run_node(tmp_path, "fallback.cjs", script) is True


def test_the_daily_break_the_christmas_closure_and_a_summer_weekend_in_node(tmp_path):
    daily = world(WINTER, "2026-12-21 12:00", r"""
    await openPage('M5', '2026-12-21 21:50'); await until('2026-12-21 22:30', 10);
    whole('M5');
    assert.match(screen().notes[0], /^Зах зээл хаалттай \(өдөр тутмын завсарлага\)\. График 06:00-д зогссон, 07:00-д нээгдэхэд/);
    assert.equal(screen().left, '07:00-д нээгдэнэ');
    await until('2026-12-21 23:10', 10); whole('M5'); assert.equal(asked.length, 1);
    """)
    assert run_node(tmp_path, "daily.cjs", daily) is True
    christmas = world(CHRISTMAS, "2026-12-24 08:00", r"""
    await openPage('H1', '2026-12-24 18:40');
    assert.equal(screen().left, 'H1 хаагдах хүртэл 04:59'); // the early close ends the candle at 18:45, not at 19:00
    await until('2026-12-24 18:50', 5);
    whole('H1');
    assert.equal(chart.bars.at(-1).closed, true);
    assert.match(screen().notes[0], /^Зах зээл хаалттай \(баяр\)\. График 02:45-д зогссон, 12\.28 07:00-д нээгдэхэд/);
    await until('2026-12-27 22:59', 900); whole('H1'); await until('2026-12-27 23:10', 5); whole('H1');
    assert.equal(asked.length, 1); assert.equal(chart.bars.at(-1).joined, true);
    """)
    assert run_node(tmp_path, "christmas.cjs", christmas) is True
    summer = world(SUMMER, "2026-07-10 08:00", r"""
    await openPage('M15', '2026-07-10 20:55'); await until('2026-07-10 21:05', 5);
    whole('M15'); assert.equal(screen().chip, 'is-closed'); assert.equal(screen().left, '07.13 06:00-д нээгдэнэ');
    await until('2026-07-12 21:59', 900); await until('2026-07-12 22:20', 5); whole('M15'); assert.equal(asked.length, 1);
    """)
    assert run_node(tmp_path, "summer.cjs", summer) is True


def test_a_page_opened_on_a_saturday_and_the_intervals_changed_while_closed(tmp_path):
    script = world(WINTER, "2026-12-17 00:00", r"""
    await openPage('M15', '2026-12-19 12:00');
    whole('M15'); assert.equal(screen().chip, 'is-closed'); assert.equal(screen().notes.length, 1);
    // Another interval (what pickTimeframe does to these fields), W1 included: its candle stays a forming one.
    for (const tf of ['M1', 'H4', 'D1', 'W1']) {
      Object.assign(chart, { tf: tf, loadedTf: null, bars: [], index: new Map(), info: null }); live.tf = tf; live.data = null; live.gaps = null;
      const load = loadCandles(true);
      renderLiveState(); assert.equal(screen().chip, 'is-closed'); // no «холбогдож байна», no «тасарсан»
      await load; await step(1);
      whole(tf); assert.equal(chart.bars.at(-1).closed, tf !== 'W1');
      assert.equal(chart.label.text, chart.bars.at(-1).close.toFixed(2) + ' · хаалттай');
      const n = asked.length; await until(new Date((CLOCK + 120) * 1000).toISOString().slice(0, 16).replace('T', ' '), 5); assert.equal(asked.length, n);
    }
    // Hidden for a while (its chart stream given back), then shown on Monday: loaded once, at once whole.
    chart.tf = 'M5'; live.tf = 'M5'; Object.assign(chart, { loadedTf: null, bars: [], index: new Map() }); await loadCandles(true);
    line.chart = line.tick = false; live.source = null; document.hidden = true; live.hiddenSince = Date.now();
    await step(200000); // a sleeping tab: one step of more than two days, no tick
    assert.equal(marketState().open, true); assert.equal(state.lost, true); assert.equal(screen().chip, 'is-down');
    document.hidden = false; live.hiddenSince = null; line.chart = line.tick = true; live.source = { readyState: 1 };
    requestCandles(); await settle(); await step(1);
    whole('M5'); assert.equal(screen().chip, 'is-live');
    """)
    assert run_node(tmp_path, "saturday.cjs", script) is True


def test_the_closed_words_give_way_to_a_lost_server_and_a_feed_that_is_down(tmp_path):
    script = world(WINTER, "2026-12-18 12:00", r"""
    await openPage('M15', '2026-12-19 12:00');
    const held = price(utc('2026-12-18 22:00')).toFixed(2);
    const down = tick; const feedDown = { ...down(), feed: 'down', age: 700 };
    takeTick(feedDown, true); watchdog();
    assert.equal(screen().flag, 'Одоогийн ханш биш · сүүлд 06:00'); assert.equal(screen().price, held); // the price and its own time
    assert.equal(screen().chip, 'is-closed'); // the chart misses nothing by it
    assert.equal(screen().notes.length, 1); assert.match(screen().notes[0], /^Зах зээл хаалттай/);
    line.tick = line.chart = false; await step(60);
    assert.equal(screen().flag, 'Одоогийн ханш биш · сүүлд 06:00'); assert.equal(screen().chip, 'is-down');
    assert.match(screen().notes[0], /^Сервертэй холбоо тасарсан/); assert.match(screen().notes[1], /^Зах зээл хаалттай/);
    // Late means nothing while closed; open again, it is said as before.
    line.tick = line.chart = true; await step(1);
    takeTick({ ...tick(), feed: 'late', age: 40 }, true); assert.match(screen().flag, /^Зах зээл хаалттай/);
    await until('2026-12-20 23:01', 600); takeTick({ ...tick(), feed: 'late', age: 40 }, true);
    assert.equal(screen().flag, '40 сек өмнөх ханш'); assert.equal(screen().quote, true);
    // The narrow chart of a phone: the axis has the price only, the words are in the O H L C row.
    await until('2026-12-21 22:01', 600); nodes['chart-el'].clientWidth = 360; await step(1);
    assert.equal(chart.label.text, chart.bars.at(-1).close.toFixed(2)); assert.equal(screen().leftHidden, true);
    assert.equal($('ohlc-left').textContent, '07:00-д нээгдэнэ'); assert.equal($('ohlc-left').hidden, false);
    assert.match($('ohlc-left').title, /нээгдэх цаг/);
    await until('2026-12-21 23:01', 30); assert.match($('ohlc-left').textContent, /^хаагдах хүртэл \d\d:\d\d$/);
    assert.match($('ohlc-left').title, /хаагдах хүртэл/);
    // Full screen hides the header, the O H L C row and the note: the line over the chart says it, on any width.
    nodes['chart-el'].clientWidth = 1200; chart.cleanView = true; await step(1); assert.equal($('chart-closed').hidden, true);
    await until('2026-12-22 22:01', 600); assert.equal($('ohlc-left').hidden, true);
    assert.equal($('chart-closed').textContent, 'Зах зээл хаалттай · 07:00-д нээгдэнэ'); assert.equal($('chart-closed').hidden, false);
    nodes['chart-el'].clientWidth = 360; await step(1); assert.equal($('chart-closed').hidden, false);
    chart.cleanView = false; await step(1); assert.equal($('chart-closed').hidden, true); assert.equal($('chart-closed').textContent, '');
    nodes['chart-el'].clientWidth = 1200; await step(1);
    // Another display zone: every time follows it.
    await until('2026-12-22 22:30', 600); state.offset = 0; await step(1);
    assert.equal(screen().left, '23:00-д нээгдэнэ'); assert.match(screen().notes[0], /22:00-д зогссон, 23:00-д нээгдэхэд/);
    """)
    assert run_node(tmp_path, "words.cjs", script) is True


def test_an_empty_chart_a_failed_load_and_candles_with_closed_trades_say_so(tmp_path):
    script = world(WINTER, "2026-12-18 12:00", r"""
    const real = serverBars; const none = { bars: [] };
    CLOCK = utc('2026-12-19 12:00'); chart.tf = live.tf = 'M1'; live.source = { readyState: 1 }; takeTick(tick(), true);
    down = true; await loadCandles(true);
    assert.equal($('chart-msg').textContent, 'Лааны түүхийг татаж чадсангүй. Дахин оролдож байна. Зах зээл хаалттай: 12.21 07:00-д нээгдэнэ.');
    down = false; setBars('M1', [], true);
    assert.equal($('chart-msg').textContent, 'Зах зээл хаалттай, харуулах лаа алга. 12.21 07:00-д нээгдэнэ.');
    line.tick = line.chart = false; live.source = null;
    // Without a tick of the reopening the message turns by the clock too.
    await until('2026-12-20 23:00', 600); assert.equal($('chart-msg').textContent, 'M1 хугацааны бүтэн лаа хараахан алга: түүх хүрэлцэхгүй байна.');
    line.tick = line.chart = true; live.source = { readyState: 1 }; await until('2026-12-20 23:05', 2);
    whole('M1'); assert.equal($('chart-msg').hidden, true);
    held = 3; await loadCandles(true); renderChartNote();
    assert.deepEqual(screen().notes, ['3 лаанд хаалттай цагийн арилжаа орсон байж болно: түүх дутуу.']);
    held = 0; await loadCandles(true);
    // A tick without the block: as the page was before (a server that leaves nothing out draws the source's trades).
    const plain = tick(); delete plain.market; plain.market_closed = true; takeTick(plain, true); watchdog();
    assert.equal(screen().chip, 'is-live'); assert.equal(screen().flag, ''); assert.equal(screen().price, price(CLOCK).toFixed(2));
    assert.match(screen().notes[0], /^Брокерын зах зээл хаалттай байж магадгүй\. Энэ үеийн лаа нь Binance XAUUSDT-ийн бодит арилжааны ханш/);
    """)
    assert run_node(tmp_path, "empty.cjs", script) is True


def test_a_real_hole_still_reloads_and_a_joined_candle_keeps_its_mark(tmp_path):
    script = world(WINTER, "2026-12-18 12:00", r"""
    await openPage('M15', '2026-12-18 21:50');
    const row = (t, extra) => ({ time: utc(t), open: 1, high: 2, low: 1, close: 2, closed: false, ...extra });
    CLOCK += 10; applyList('M15', [chart.bars.at(-1), row('2026-12-20 23:00')], 'stream'); // no `joined`: missing data
    assert.equal(chart.stale, true); assert.equal(asked.length, 2); await settle(); assert.equal(chart.stale, false);
    applyList('M15', [chart.bars.at(-1), row('2026-12-20 23:00', { joined: true })], 'stream');
    assert.equal(chart.stale, false); assert.equal(chart.bars.at(-1).joined, true);
    applyList('M15', [row('2026-12-20 23:00', { close: 1.5 })], 'tick'); // a tick's row does not say it: kept
    assert.equal(chart.bars.at(-1).joined, true); assert.equal(chart.bars.at(-1).close, 1.5); assert.equal(chart.bars.at(-1).volume, null);
    assert.equal('joined' in barOf(row('2026-12-20 23:15')), false);
    // A list that starts after the candle on screen is a missed close, joined or not.
    CLOCK += 10; applyList('M15', [row('2026-12-21 23:00', { joined: true })], 'stream'); assert.equal(chart.stale, true);
    """)
    assert run_node(tmp_path, "holes.cjs", script) is True


# ---------------------------------------------------------------- turns, ranges, markers, the focus, the forecast


def test_a_turn_runs_on_over_a_joined_candle_but_not_over_missing_data(tmp_path):
    script = HELPERS + js_parts("validBar", "chartTurns") + r"""
    const flat = [100, 101, 99, 100], shape = [...Array(15).fill(flat), [100, 101, 94, 95], [95, 97, 94.5, 96], [96, 100, 95, 99]];
    const friday = utc('2026-12-18 22:00'), sunday = utc('2026-12-20 23:00');
    for (const cut of [5, 14, 15, 16, 17]) { // where in the pattern the weekend falls
      const rows = shape.map(([open, high, low, close], i) => ({ time: i < cut ? friday - (cut - i) * 900 : sunday + (i - cut) * 900, open, high, low, close, closed: true }));
      assert.deepEqual(chartTurns(rows, 'M15'), [], 'a hole ' + cut);
      rows[cut].joined = true;
      assert.deepEqual(chartTurns(rows, 'M15').map(t => [t.side, t.time]), [['BUY', rows[17].time]], 'joined ' + cut);
    }
    console.log(true);
    """
    assert run_node(tmp_path, "joined-turn.cjs", script) is True


def test_the_viewing_ranges_count_candles_not_the_clock(tmp_path):
    script = HELPERS + "const STORE = { range: 'r' }, readStore = () => null;\n" + js_parts(
        "RANGES", "RANGE_MIN_CANDLES", "RANGE_RIGHT_GAP", "rangeRow", "tfSeconds", "rangeReach", "spanWords", "rangeLimit", "rangeShown",
        "rangeLogical", "toChartTime", "nowSeconds", "renderHistoryWindow") + r"""
    const scale = { timeToIndex: t => chart.index.get(t - chart.shift) };
    const setText = (n, s) => { n.textContent = s; };
    // Monday 2026-12-21 08:00 UTC on M15: nine hours since the reopening, then Friday's candles.
    const rows = []; for (let t = utc('2026-12-21 08:00'); rows.length < 300; t -= 900) { if (!(t >= utc('2026-12-18 22:00') && t < utc('2026-12-20 23:00'))) rows.unshift({ time: t, closed: true }); }
    chart.bars = rows; chart.index = new Map(rows.map((b, i) => [b.time, i]));
    const count = id => { const r = rangeLogical(id, scale); return r.to - 4 - (r.from + 0.5) + 1; };
    assert.deepEqual(['30m', '1h', '6h', '1d', '2d', 'all'].map(count), [2, 4, 24, 96, 192, 300]); // «1 өдөр»: a day of trading
    assert.equal(rangeReach().span, 300 * 900); assert.equal(spanWords(rangeReach().span), '3.1 өдөр'); // 5.1 days by the clock
    assert.equal(rangeLimit('2d', rangeReach()), ''); assert.equal(rangeLimit('5d', rangeReach()), 'long'); assert.equal(rangeShown('5d', rangeReach()), 'all');
    // The window in words ends at the market's close, not at the candle's end by the clock.
    chart.tf = chart.loadedTf = 'H4'; chart.bars = [{ time: utc('2026-12-18 16:00') }, { time: utc('2026-12-18 20:00') }]; chart.shift = 0;
    chart.api = { timeScale: () => ({ getVisibleRange: () => ({ from: utc('2026-12-18 16:00'), to: utc('2026-12-18 20:00') }) }) };
    tickAt('2026-12-19 12:00', """ + json.dumps(WINTER[2]) + r"""); renderHistoryWindow();
    assert.equal($('range-window').textContent, '00:00–06:00 UTC+8');
    console.log(true);
    """
    assert run_node(tmp_path, "market-ranges.cjs", script) is True


def test_a_server_lost_past_the_opening_keeps_the_last_market_price(tmp_path):
    # Found in the last review (2026-12-23): the page's clock passed the opening while the server was away, and the tile
    # changed by itself to the source's closed-hours price of the last tick, with Bid and Ask.
    script = world(CHRISTMAS, "2026-12-24 12:00", r"""
    await openPage('M15', '2026-12-25 10:00');
    const held = screen().price; assert.equal(held, price(utc('2026-12-24 18:45')).toFixed(2));
    assert.notEqual(held, price(CLOCK).toFixed(2));
    line.tick = line.chart = false; await step(60);
    const lost = screen(); assert.equal(lost.price, held); assert.equal(lost.flag, 'Одоогийн ханш биш · сүүлд 02:45');
    await until('2026-12-27 23:01', 3600);
    assert.equal(screen().price, held); assert.equal(screen().quote, false); assert.equal(screen().flag, 'Одоогийн ханш биш · сүүлд 12.25 02:45');
    line.tick = line.chart = true; await step(1);
    assert.equal(screen().price, price(CLOCK).toFixed(2)); assert.equal(screen().quote, true); assert.equal(screen().flag, '');
    // The moment between the opening and the first tick after it: the held price is not passed off as the new one.
    await until('2026-12-28 22:30', 3600); const shut = screen().price; line.tick = line.chart = false;
    CLOCK = utc('2026-12-28 23:00') + 1; state.tickWall = Date.now() - 2000; state.tick.now = CLOCK - 2; renderPrice();
    assert.equal(screen().price, shut); assert.equal(screen().quote, false); assert.match(screen().flag, /^сүүлийн ханш /);
    """)
    assert run_node(tmp_path, "lost-over-opening.cjs", script) is True


def test_a_source_away_over_the_opening_keeps_the_last_market_price(tmp_path):
    # Found in the last review (2026-12-23): the server was there, its source was not. The tick then goes on naming the
    # last market price (marketchart.market_tick), and the page shows that one, without Bid and Ask, until it stops.
    script = world(CHRISTMAS, "2026-12-24 12:00", r"""
    await openPage('M15', '2026-12-27 22:58');
    const held = screen().price; assert.equal(held, price(utc('2026-12-24 18:45')).toFixed(2));
    const kept = state.tick.market;
    const away = (text, feed, age) => { CLOCK = utc(text); takeTick({ ...tick(), feed, age, price: 3555.54, bid: 3555.49, ask: 3555.59, bars: {},
      market: { ...tick().market, last_price: kept.last_price, last_time: kept.last_time } }, true); return screen(); };
    let seen = away('2026-12-27 23:00', 'late', 50);
    assert.equal(marketState().open, true); assert.deepEqual([seen.price, seen.quote, seen.flag], [held, false, 'сүүлийн ханш 12.25 02:45']);
    seen = away('2026-12-27 23:01', 'down', 110); assert.deepEqual([seen.price, seen.quote, seen.flag], [held, false, 'Одоогийн ханш биш · сүүлд 12.25 02:45']);
    CLOCK += 60; takeTick(tick(), true); seen = screen(); assert.deepEqual([seen.price, seen.quote, seen.flag], [price(CLOCK).toFixed(2), true, '']);
    """)
    assert run_node(tmp_path, "source-over-opening.cjs", script) is True


def test_the_feed_down_card_names_the_market_price_not_one_of_closed_hours(tmp_path):
    script = HELPERS + js_parts("shownPrice", "buildFeedDown", "setText") + f"const WEEKEND = {json.dumps(WINTER[2])};\n" + r"""
    Object.assign(state, { lost: false, snap: null });
    const made = [], el = (tag, name, text) => { const node = new FakeNode(tag); node.textContent = text || ''; made.push(node); return node; };
    const icon = () => el('i'), sideRow = (...x) => x, boxNode = x => x, footNode = x => x, chipNode = (...x) => x, metaRow = (name, node) => node;
    const card = buildFeedDown();
    const look = (text, block, age) => { tickAt(text, { ...WEEKEND, ...block }); Object.assign(state.tick, { feed: 'down', age, price: 3555.43, card: { kind: 'feed_down', last_price: 3555.43, last_time: utc(text) - age, age } });
      card.update(state.tick); return made.filter(n => !n.children.length).map(n => n.textContent).filter(t => /\d/.test(t)); };
    const held = { last_price: 3685.3, last_time: utc('2026-12-18 22:00') };
    for (const [text, open, at] of [['2026-12-19 12:00', false, '06:00'], ['2026-12-20 23:01', true, '12.19 06:00']]) {
      assert.deepEqual(look(text, { open, ...held }, 130), ['Эх үүсвэрээс 2 минут ханш ирээгүй', '3685.30 · ' + at]);
    }
    assert.deepEqual(look('2026-12-18 12:00', { open: true, last_price: null, last_time: null }, 130), ['Сүүлийн ханш 2 минутын өмнө ирсэн', '3555.43 · 19:57']);
    console.log(true);
    """
    assert run_node(tmp_path, "feed-down-card.cjs", script) is True


def test_the_status_pill_says_closed_not_that_the_price_is_live(tmp_path):
    script = HELPERS + js_parts("FEED_SHORT", "STATUS_WORDS", "renderStatus", "feedStatusWords", "setText") + (
        f"const WEEKEND = {json.dumps(WINTER[2])};\n") + r"""
    const idleMs = () => 5000, agoText = s => s + ' сек', snapshotFailing = () => false;
    const said = [], announce = words => said.push(words);
    Object.assign(state, { lost: false, reconnecting: false, statusKind: null });
    const look = () => { renderStatus(); return [$('status-pill').className, $('status-text').textContent, $('chart-feed').className, $('chart-feed-text').textContent, feedStatusWords()]; };
    const feed = (text, name) => { tickAt(text, WEEKEND); Object.assign(state.tick, { feed: name, age: 0.4 }); };
    const closed = ['status-pill is-closed', 'Зах зээл хаалттай', 'feed-chip is-closed', 'Зах зээл хаалттай'];
    feed('2026-12-18 21:59', 'ok'); assert.deepEqual(look(), ['status-pill is-ok', 'Хэвийн · ханш 0 сек өмнө', 'feed-chip is-ok', 'Ханш хэвийн', 'Хэвийн · ханш 0 сек өмнө']);
    feed('2026-12-19 10:00', 'ok'); assert.deepEqual(look(), [...closed, 'Хэвийн · зах зээл хаалттай']);
    assert.deepEqual(said, ['Зах зээл хаалттай.']);
    feed('2026-12-19 10:01', 'late'); assert.deepEqual(look(), [...closed, 'Хоцорч байна · зах зээл хаалттай']);
    // What is wrong with the feed or the server is never hidden by a closed market.
    feed('2026-12-19 10:02', 'down'); state.tick.age = 180; assert.deepEqual(look().slice(0, 2), ['status-pill is-down', 'Зогссон · ханш 3 мин өмнө']);
    feed('2026-12-19 10:03', 'starting'); assert.equal(look()[0], 'status-pill is-starting');
    feed('2026-12-19 10:04', 'ok'); state.reconnecting = true; assert.equal(look()[0], 'status-pill is-wait');
    state.lost = true; assert.equal(look()[0], 'status-pill is-lost'); state.lost = state.reconnecting = false;
    feed('2026-12-20 23:00', 'ok'); assert.equal(look()[0], 'status-pill is-ok');
    console.log(true);
    """
    assert run_node(tmp_path, "pill.cjs", script) is True
    for rule in (".status-pill.is-closed .shape,", ".feed-chip.is-closed .shape {"):
        assert rule in CSS, rule


LAYER_WORLD = HELPERS + js_parts(
    "ZONE_SIDE_WORDS", "ZONE_STATE_WORDS", "zoneOk", "offChart", "offPrice", "zoneClosed", "SMC_MAX", "SMC_NOT_SENT", "CLOSED_LAYER", "KILL_ZONE_MAX_STEP",
    "SMC_BREAK_WORDS", "SMC_FVG_STATES", "SMC_POOL_SIDES", "SMC_POOL_WORDS", "SMC_SWING_POOLS", "smcList", "smcKnown", "smcClosed", "smcCount", "smcObject", "smcNewest",
    "smcOrderBlocks", "smcGaps", "smcBreaks", "smcPools", "smcSweeps", "smcLayerPart") + r"""
const analysisChart = { zones: [] };
const T = utc, part = (id, row) => { const items = {}; return [smcLayerPart(id, row, '', {}, items), items]; };
"""


def test_the_layers_draw_nothing_made_by_a_holiday_closures_trading(tmp_path):
    # Found in the last review (2026-12-23): the server leaves weekend objects out, not a holiday's (core.sessions knows
    # those only in calendar_closed); on 25 December the layers lay where the chart has no candle.
    script = LAYER_WORLD + f"const HOLIDAY = {json.dumps(next(c for c in CHRISTMAS if c['kind'] == 'holiday'))};\n" + r"""
    load('M15', ['17:15', '17:30', '17:45', '18:00', '18:15', '18:30'].map(t => '2026-12-24 ' + t)); tickAt('2026-12-25 12:00', HOLIDAY);
    const block = (candle, known) => ({ direction: 'bullish', state: 'untouched', low: 1, high: 2, candle_time: T(candle), known_at: T(known) });
    const gap = (time, known) => ({ direction: 'bearish', state: 'open', low: 1, high: 2, time: T(time), known_at: T(known) });
    const broken = (swing, time, known) => ({ kind: 'bos', direction: 'bullish', level: 1, swing_time: T(swing), time: T(time), known_at: T(known) });
    const pool = (kind, start, known) => ({ side: 'buy', kind, price: 1, start_time: start && T(start), known_at: T(known), swept_at: null });
    const sweep = (time, known) => ({ side: 'buy', level: 1, extreme: 2, time: T(time), known_at: T(known) });
    const known = list => list.map(x => new Date(x.known * 1000).toISOString().slice(5, 16));
    const smc = {
      order_blocks: [block('2026-12-24 17:30', '2026-12-24 18:00'), block('2026-12-24 18:15', '2026-12-24 18:45'), block('2026-12-24 18:30', '2026-12-24 19:15'), block('2026-12-25 02:00', '2026-12-25 02:45')],
      fvgs: [gap('2026-12-24 18:15', '2026-12-24 18:45'), gap('2026-12-24 18:30', '2026-12-24 19:00'), gap('2026-12-25 03:00', '2026-12-25 03:30')],
      breaks: [broken('2026-12-24 17:15', '2026-12-24 18:30', '2026-12-24 18:45'), broken('2026-12-24 18:00', '2026-12-24 20:00', '2026-12-24 20:15'), broken('2026-12-25 01:00', '2026-12-25 02:00', '2026-12-25 02:15')],
      liquidity: [pool('equal_highs', '2026-12-24 17:15', '2026-12-24 18:30'), pool('equal_highs', '2026-12-24 17:15', '2026-12-24 21:00'),
        pool('pdh', '2026-12-24 17:45', '2026-12-24 22:00'), // the day's high, made in market hours: known only as the day ends, in the closure
        pool('pdl', '2026-12-24 19:30', '2026-12-24 22:00'), // its low, made by closed-hours trading
        pool('asian_high', '2026-12-25 03:00', '2026-12-25 05:00'), pool('pdh', null, '2026-12-24 22:00')],
      sweeps: [sweep('2026-12-24 18:15', '2026-12-24 18:30'), sweep('2026-12-24 19:00', '2026-12-24 19:15')],
    };
    const row = { supported: true, as_of: T('2026-12-25 12:00'), smc };
    const drawn = () => { const [a, b, c, d] = ['ob', 'fvg', 'structure', 'liquidity'].map(id => part(id, row)[1]);
      return [known(a.ob), known(b.fvg), known(c.breaks), d.pools.map(p => p.kind + ' ' + known([p])[0]), known(d.sweeps)]; };
    const want = [['12-24T18:00', '12-24T18:45'], ['12-24T18:45'], ['12-24T18:45'], ['equal_highs 12-24T18:30', 'pdh 12-24T22:00'], ['12-24T18:30']];
    assert.deepEqual(drawn(), want); // on Christmas Day
    load('M15', [...['17:15', '17:30', '17:45', '18:00', '18:15', '18:30'].map(t => '2026-12-24 ' + t), '2026-12-27 23:00', '2026-12-27 23:15'], ['2026-12-27 23:00']);
    tickAt('2026-12-27 23:16', null); row.as_of = T('2026-12-27 23:15'); assert.deepEqual(drawn(), want); // and after the opening
    // Made in the closure and confirmed after it: the candle that confirms is on the chart, the one that made it is not.
    // A gap's first candle counts too, and the mark of a sweep goes with its level (the last sweep has none in the answer).
    load('M15', [...['17:15', '17:30', '17:45', '18:00', '18:15', '18:30'].map(t => '2026-12-24 ' + t), ...['23:00', '23:15', '23:30', '23:45'].map(t => '2026-12-27 ' + t)], ['2026-12-27 23:00']);
    tickAt('2026-12-28 00:01', null); const night = '2026-12-27 22:30', later = '2026-12-27 23:45';
    const mixed = { supported: true, as_of: T('2026-12-28 00:00'), smc: {
      order_blocks: [block(night, later), block('2026-12-27 23:00', later)],
      fvgs: [gap('2026-12-27 22:45', '2026-12-27 23:15'), gap('2026-12-27 23:00', '2026-12-27 23:30'), gap('2026-12-27 23:15', later)],
      breaks: [broken(night, '2026-12-27 23:30', later), broken('2026-12-24 18:00', '2026-12-27 23:30', later)],
      liquidity: [{ ...pool('pdh', '2026-12-24 23:00', '2026-12-25 22:00'), price: 7 }, { ...pool('pdl', '2026-12-24 17:45', '2026-12-24 22:00'), side: 'sell', price: 5 },
        { ...pool('equal_highs', '2026-12-25 23:00', '2026-12-27 23:30'), price: 9 }, { ...pool('equal_highs', '2026-12-24 17:30', '2026-12-27 23:30'), price: 9 }],
      sweeps: [{ ...sweep(night, later) }, { ...sweep('2026-12-27 23:15', later), level: 7, extreme: 8 }, { ...sweep('2026-12-27 23:15', '2026-12-27 23:30'), side: 'sell', level: 5, extreme: 4 },
        { ...sweep('2026-12-27 23:30', later), level: 9, extreme: 10 }, { ...sweep('2026-12-27 23:45', '2026-12-28 00:00'), level: 11, extreme: 12 }] } };
    const items = id => part(id, mixed)[1], swept = items('liquidity');
    assert.deepEqual(items('ob').ob.map(o => o.start), [T('2026-12-27 23:00')]); assert.deepEqual(items('fvg').fvg.map(f => f.start), [T('2026-12-27 23:15')]);
    assert.deepEqual(items('structure').breaks.map(b => b.from), [T('2026-12-24 18:00')]);
    assert.deepEqual(swept.pools.map(p => p.price), [5, 9]); assert.deepEqual(swept.sweeps.map(s => s.level), [5, 9, 11]);
    // The note: a layer whose every object was left out says why, never a bare 0. An empty list stays 0.
    const why = { why: 'зах зээл хаалттай цагт үүссэн тул зурахгүй' };
    const only = (key, list) => ({ ...row, smc: { ...smc, [key]: list } });
    assert.deepEqual(part('ob', only('order_blocks', smc.order_blocks.slice(2)))[0], why); assert.deepEqual(part('fvg', only('fvgs', smc.fvgs.slice(1)))[0], why);
    assert.deepEqual(part('structure', only('breaks', smc.breaks.slice(1)))[0], why); assert.deepEqual(part('structure', only('breaks', []))[0], { n: '0' });
    assert.deepEqual(part('liquidity', { ...row, smc: { liquidity: smc.liquidity.slice(3), sweeps: smc.sweeps.slice(1) } })[0], why);
    assert.deepEqual(part('liquidity', { ...row, smc: { liquidity: [], sweeps: [] } })[0], { n: '0, давж буцсан лаа 0' });
    const zone = (pivot, at) => ({ tf: 'M15', side: 'bullish', state: 'untouched', low: 1, high: 2, swing_time: T(pivot), known_at: T(at) });
    assert.deepEqual(part('zones', { ...row, zones: [zone('2026-12-25 02:00', '2026-12-25 02:45')] })[0], why);
    assert.deepEqual(part('zones', { ...row, zones: [] })[0], { n: '0' });
    analysisChart.zones = [{}]; assert.deepEqual(part('zones', { ...row, zones: [zone('2026-12-25 02:00', '2026-12-25 02:45')] })[0], { n: '1' });
    // Missing data is no closure: nothing is left out for a hole.
    load('M15', ['2026-12-24 17:15', '2026-12-24 18:30', '2026-12-27 23:00']); analysisChart.zones = [];
    assert.equal(part('ob', { ...row, smc: { order_blocks: [block('2026-12-24 17:45', '2026-12-24 18:15')] } })[0].n, '1');
    console.log(true);
    """
    assert run_node(tmp_path, "holiday-layers.cjs", script) is True


def test_a_price_that_only_closed_hours_traded_draws_nothing_on_a_candle_over_a_closure(tmp_path):
    # Found in the last review (2026-12-23): H4's Sunday 20:00 candle is on the chart with its one market hour; a zone and
    # a CHoCH lay fifteen dollars under it, at the low of the three hours before.
    script = LAYER_WORLD + r"""
    const opens = ['2026-12-18 12:00', '2026-12-18 16:00', '2026-12-18 20:00', '2026-12-20 20:00', '2026-12-21 00:00', '2026-12-21 04:00'];
    load('H4', opens, ['2026-12-20 20:00']); chart.bars.forEach((b, i) => Object.assign(b, { low: 100 + i, high: 110 + i })); // Sunday: 103 to 113
    tickAt('2026-12-21 08:01', null); const sunday = '2026-12-20 20:00', known = '2026-12-21 08:00';
    const zone = (side, low, high) => ({ tf: 'H4', side, state: 'untouched', low, high, swing_time: T(sunday), known_at: T(known) });
    const shut = (list, was) => assert.deepEqual(list.map(x => was(x)), list.map((x, i) => i % 2 === 1)); // in pairs: on the candle, off it
    shut([zone('bullish', 103, 106), zone('bullish', 88, 106), zone('bearish', 109, 113.01), zone('bearish', 109, 113.02)], z => zoneClosed(z, 'H4'));
    const block = (low, high) => ({ direction: 'bullish', state: 'untouched', low, high, candle_time: T(sunday), known_at: T(known) });
    shut([block(103, 113), block(88, 113), block(103, 113), block(103, 128)], smcClosed);
    const broken = level => ({ kind: 'choch', direction: 'bearish', level, swing_time: T(sunday), time: T('2026-12-21 04:00'), known_at: T(known) });
    shut([broken(103), broken(88)], smcClosed);
    // A gap lies between its first candle (Sunday's, 103 to 113) and its third (Monday 04:00, 105 to 115).
    const gap = (direction, low, high) => ({ direction, state: 'open', low, high, time: T('2026-12-21 00:00'), known_at: T(known) });
    shut([gap('bullish', 113, 105), gap('bullish', 114, 105), gap('bearish', 115, 103), gap('bearish', 115, 102)], smcClosed);
    const level = (kind, price) => ({ side: 'buy', kind, price, start_time: T('2026-12-20 23:00'), known_at: T('2026-12-21 04:00'), swept_at: null });
    shut([level('pdh', 113), level('pdh', 115), level('equal_highs', 115), level('equal_highs', 116)], smcClosed); // equal highs: a later swing may have it
    const sweep = extreme => ({ side: 'buy', level: 110, extreme, time: T(sunday), known_at: T('2026-12-21 04:00') });
    shut([sweep(114), sweep(114.5)], smcClosed);
    // A shorter interval has no such candle, and one the chart does not hold is judged by nothing.
    const early = { ...zone('bullish', 1, 2), swing_time: T('2026-12-10 20:00') }; assert.equal(zoneClosed(early, 'H4'), false);
    load('M15', ['2026-12-20 23:00', '2026-12-21 07:45']); chart.bars.forEach(b => Object.assign(b, { low: 100, high: 110 }));
    assert.equal(zoneClosed({ ...zone('bullish', 1, 2), swing_time: T('2026-12-20 23:00') }, 'M15'), false);
    console.log(true);
    """
    assert run_node(tmp_path, "closed-prices.cjs", script) is True


FOCUS_WORLD = HELPERS + js_parts(
    "ENTRY_INTERVALS", "SIGNAL_INTERVALS", "CANDLE_LIMIT", "EXIT_WORDS", "OUT_STATE", "updateMarkers", "againMarker", "markerOf",
    "toChartTime", "focusRowOf", "focusMarkers", "focusReach", "focusAfterLoad", "renderFocusBar", "fmtCount", "setText", "show") + r"""
const COLOR = { up: 'up', down: 'down', muted: 'grey', history: 'blue' };
Object.assign(state, { source: { name: 'binance', symbol: 'XAUUSDT' }, timeframe: 'M15', snap: { log: [] } });
let markers = [], positionsOn = false, moved = [], picked = [], study = null;
const chartPositionData = () => study, currentPositionData = () => null, addTurnMarkers = () => {}, renderTurnDetail = () => {}, legOf = () => null;
const tfSupported = () => true, viewRange = { width: 80 }, fmtR = String;
const pickTimeframe = tf => { picked.push(tf); };
const focus = { row: null, original: null, switchedFrom: null, autoTarget: null, autoFirst: null, autoTf: false, pendingMove: false, suggest: null, serialMissing: false };
Object.assign(chart, { markers: { setMarkers: m => { markers = m; } }, info: null, openGroups: new Set(),
  api: { timeScale: () => ({ timeToIndex: t => chart.index.get(t - chart.shift) ?? null, getVisibleLogicalRange: () => ({ from: 0, to: 80 }), setVisibleLogicalRange: r => { moved.push(r); } }) } });
const spots = () => { updateMarkers(); return markers.map(m => [new Date((m.time - chart.shift) * 1000).toISOString().slice(5, 16), m.text]); };
function look(row, autoTf) {
  focus.original = row; focus.row = focusRowOf(row); Object.assign(focus, { pendingMove: true, autoTf: Boolean(autoTf), autoTarget: null, autoFirst: null, switchedFrom: null });
  moved = []; picked = []; focusAfterLoad(); return $('focus-text').textContent;
}
const levels = { zone_low: 4199, zone_high: 4201, sl: 4190, tp: 4215, entry: 4200, email: { status: 'sent' } };
"""


def test_an_announced_signal_of_closed_hours_is_marked_on_the_last_candle_before(tmp_path):
    script = FOCUS_WORLD + f"const WEEKEND = {json.dumps(WINTER[2])}, NEXT = {json.dumps(WINTER[3])};\n" + r"""
    const friday = ['2026-12-18 21:15', '2026-12-18 21:30', '2026-12-18 21:45'];
    const row = (t, side) => ({ side: side || 'BUY', time: utc(t), ...levels });
    // Decided at the very close, and in the middle of the weekend; the third in its own candle; the fourth before the chart's first.
    state.snap.log = [row('2026-12-19 12:00', 'SELL'), row('2026-12-18 22:00'), row('2026-12-18 21:30'), row('2026-12-18 20:00')];
    const want = [['12-18T21:30', ''], ['12-18T21:45', 'SELL'], ['12-18T21:45', '']];
    load('M15', friday); tickAt('2026-12-19 13:00', WEEKEND);
    assert.deepEqual(spots(), want); // while it is closed
    // «5/5» on: no study arrow of either side on the candle that carries them.
    positionsOn = true; study = { signals: [['SELL', '2026-12-18 21:45', '2026-12-18 22:00'], ['BUY', '2026-12-18 21:15', '2026-12-18 21:30']].map(
      ([side, candle, at]) => ({ side, candle_time: utc(candle), signal_time: utc(at) })) };
    state.snap.log = state.snap.log.filter(r => r.time !== utc('2026-12-18 21:30'));
    assert.deepEqual(spots(), [['12-18T21:15', '5/5 BUY'], ['12-18T21:45', 'SELL'], ['12-18T21:45', '']]);
    positionsOn = false; study = null; state.snap.log.splice(2, 0, row('2026-12-18 21:30'));
    load('M15', [...friday, '2026-12-20 23:00'], ['2026-12-20 23:00']);
    tickAt('2026-12-21 08:00', { ...NEXT, previous: null });
    assert.deepEqual(spots(), want); // on Monday, with nothing but the joined candle to tell of the weekend
    // Missing data is no closure: a signal in a real hole has no candle and none is made up for it.
    load('M15', [...friday, '2026-12-20 23:00']);
    assert.deepEqual(spots(), [['12-18T21:30', '']]);
    console.log(true);
    """
    assert run_node(tmp_path, "closed-signal.cjs", script) is True


def test_a_zone_from_closed_hours_is_not_on_the_chart_and_a_row_click_says_so(tmp_path):
    script = HELPERS + js_parts(
        "ZONE_SIDE_WORDS", "ZONE_STATE_WORDS", "ANALYSIS_NO_PRICE", "zoneOk", "zoneKey", "offChart", "offPrice", "zoneClosed", "syncAnalysisZones", "zoneRank",
        "analysisHighlight", "analysisRowWhat") + f"const WEEKEND = {json.dumps(WINTER[2])}, NEXT = {json.dumps(WINTER[3])};\n" + r"""
    const analysisJob = { data: {} }, analysisChart = { zonesOn: true, highlight: null, zones: [], key: '' };
    const analysisRowOf = (data, tf) => data[tf], analysisRowMessage = () => {}, updateAnalysisLevels = () => {}, analysisStale = () => false;
    chart.series = {};
    const zone = (tf, pivot, known, side) => ({ tf, side: side || 'bullish', state: 'untouched', low: 1, high: 2, swing_time: utc(pivot), known_at: utc(known) });
    const row = (tf, zones, support, resistance) => { analysisJob.data = { price: 4200, [tf]: { supported: true, zones, support, resistance } }; };
    const drawn = () => { syncAnalysisZones(); return analysisChart.zones.map(z => new Date(z.known * 1000).toISOString().slice(5, 16)).sort(); };
    const friday = ['20:00', '20:15', '20:30', '20:45', '21:00', '21:15', '21:30', '21:45'].map(t => '2026-12-18 ' + t);
    const before = zone('M15', '2026-12-18 20:15', '2026-12-18 21:00', 'bearish'), saturday = zone('M15', '2026-12-19 12:00', '2026-12-19 12:45');
    const zones = [
      zone('M15', '2026-12-18 17:00', '2026-12-18 17:45'), before, // older than the chart's first candle, and an ordinary one
      zone('M15', '2026-12-18 21:15', '2026-12-18 22:00'), // confirmed by the last candle before the close
      zone('M15', '2026-12-18 21:45', '2026-12-18 22:30'), saturday, // confirmed by, and made of, the source's weekend trading
      zone('M15', '2026-12-20 22:45', '2026-12-20 23:30'), // its pivot lies in the last quarter hour of the weekend
      zone('M15', '2026-12-20 23:00', '2026-12-20 23:45'),
    ];
    const kept = ['12-18T17:45', '12-18T21:00', '12-18T22:00'];
    load('M15', friday); tickAt('2026-12-19 13:00', WEEKEND); row('M15', zones.slice(0, 5));
    assert.deepEqual(drawn(), kept); // on Saturday
    load('M15', [...friday, ...['23:00', '23:15', '23:30', '23:45'].map(t => '2026-12-20 ' + t)], ['2026-12-20 23:00']); row('M15', zones);
    for (const previous of [WEEKEND, null]) {
      tickAt('2026-12-21 00:01', { ...NEXT, previous }); assert.deepEqual(drawn(), [...kept, '12-20T23:45']); // and after the opening
    }
    // Friday's D1 ends in closed hours by the clock, but it is a candle of the chart; Saturday's is not.
    load('D1', ['2026-12-16 00:00', '2026-12-17 00:00', '2026-12-18 00:00', '2026-12-20 00:00'], ['2026-12-20 00:00']);
    row('D1', [zone('D1', '2026-12-16 00:00', '2026-12-19 00:00'), zone('D1', '2026-12-17 00:00', '2026-12-20 00:00')]);
    for (const previous of [WEEKEND, null]) { tickAt('2026-12-21 00:01', { ...NEXT, previous }); assert.deepEqual(drawn(), ['12-19T00:00']); }
    // The row's nearest zones: only one that is drawn is highlighted, and the message says why there is none.
    load('M15', friday); tickAt('2026-12-19 13:00', WEEKEND);
    const what = () => analysisRowWhat(analysisJob.data.M15, analysisHighlight('M15'), analysisJob.data);
    row('M15', zones.slice(0, 5), saturday, before); assert.deepEqual(analysisHighlight('M15').sides, ['bearish']); assert.equal(what(), 'ойрын эсэргүүцлийг тодруулав.');
    row('M15', zones.slice(0, 5), saturday, null); assert.equal(what(), 'ойрын бүс зах зээл хаалттай цагт үүссэн тул графикт зурагдаагүй.');
    row('M15', [], null, null); assert.equal(what(), 'энэ интервалд ойрын бүс алга.');
    console.log(true);
    """
    assert run_node(tmp_path, "closed-zones.cjs", script) is True


def test_an_old_signal_of_closed_hours_is_shown_where_the_chart_is_and_the_bar_says_why(tmp_path):
    script = FOCUS_WORLD + f"const NEXT = {json.dumps(WINTER[3])};\n" + r"""
    load('M15', ['2026-12-18 21:15', '2026-12-18 21:30', '2026-12-18 21:45', '2026-12-20 23:00', '2026-12-20 23:15'], ['2026-12-20 23:00']);
    tickAt('2026-12-21 08:00', NEXT);
    const sim = (t, fill, exit) => ({ id: 'x', side: 'BUY', signal_time: utc(t), ...levels, outcome: { state: 'win', fill_price: 4200, fill_time: utc(fill),
      stop_loss: 4190, take_profit: 4215, exit_price: 4215, exit_time: utc(exit), exit_reason: 'tp', net_r: 1.4 } });
    const points = () => focusMarkers([]).map(m => [m.id, new Date((m.time - chart.shift) * 1000).toISOString().slice(5, 16)]);
    let words = look(sim('2026-12-19 12:00', '2026-12-19 12:05', '2026-12-20 23:16'), true);
    assert.deepEqual(points(), [['focus:signal', '12-18T21:45'], ['focus:fill', '12-18T21:45'], ['focus:exit', '12-20T23:15']]);
    assert.match(words, /\. Энэ үед зах зээл хаалттай байсан$/);
    assert.deepEqual(picked, []); // it does not jump to a longer interval for it
    assert.equal(moved.length, 1); assert.equal(moved[0].from + 80 * 0.6, 2); // the view moves to that candle
    words = look(sim('2026-12-18 21:30', '2026-12-18 21:31', '2026-12-19 03:00'), true);
    assert.deepEqual(points(), [['focus:signal', '12-18T21:30'], ['focus:fill', '12-18T21:30'], ['focus:exit', '12-18T21:45']]);
    assert.match(words, /\. Орсон эсвэл гарсан үед зах зээл хаалттай байсан$/);
    words = look(sim('2026-12-18 21:30', '2026-12-18 21:31', '2026-12-20 23:16'), true);
    assert.doesNotMatch(words, /хаалттай/);
    // Older than the loaded candles: a longer interval, as before.
    words = look(sim('2026-12-17 12:00', '2026-12-17 12:05', '2026-12-17 13:00'), true);
    assert.deepEqual(picked, ['H1']);
    assert.equal(focusReach().before, true);
    console.log(true);
    """
    assert run_node(tmp_path, "closed-focus.cjs", script) is True


def test_the_forecast_the_cone_and_the_week_panel_rest_while_closed_and_come_back(tmp_path):
    script = HELPERS + js_parts(
        "CONE_REASONS", "CONE_STEPS", "coneDuration", "weekOnly", "syncRangeCone", "pollRangeCone", "syncWeek", "pollWeek", "nowSeconds",
        "setText", "show") + f"const WEEKEND = {json.dumps(WINTER[2])}, NEXT = {json.dumps(WINTER[3])};\n" + r"""
    let plotted, asked = [], weekDrawn = false;
    const plotRangeCone = d => { plotted = d; }, renderOutlook = () => {}, renderZigzagGuide = () => {}, coneCheckpoints = () => [];
    const fmtPct = String, tfSupported = () => true, panelErrorText = () => 'Алдаа', panelDue = () => true, readRangeCone = b => b;
    const runPanelJob = (job, url) => { asked.push(url); return Promise.resolve(); }, renderWeekPlot = () => { weekDrawn = true; };
    Object.assign(state, { source: { name: 'binance', symbol: 'XAUUSDT' }, lost: false });
    const feed = { source: 'binance', symbol: 'XAUUSDT' }; chart.info = feed; chart.stale = false;
    const rangeCone = { on: true, forecastOn: true, job: { data: null, error: null } }, week = { open: true, line: true, bands: true, key: '', job: { data: null, error: null } };
    const cone = (asOf, anchor) => ({ feed, timeframe: 'M15', available: true, samples: 40, as_of: asOf, anchor, horizon_steps: 2, horizon_seconds: 1800, targets: [],
      points: [0, 1, 2].map(i => ({ time: asOf + i * 900 })), projection: { samples: 40, points: [] } });
    const days = asOf => ({ feed, available: true, samples: 40, as_of: asOf, projection: { points: [{ price: 1 }] }, points: Array.from({ length: 8 }, (_, i) => ({ time: asOf + i * 86400, p10: 1, p90: 2 })) });
    const RESTS = 'Зах зээл хаалттай. Нээгдсэний дараах эхний лаа хаагдахад шинэчилнэ.';
    function ask() { asked = []; plotted = undefined; weekDrawn = false; week.key = ''; $('week-plot').replaceChildren(); pollRangeCone(); pollWeek(); return asked.length; }

    load('M15', ['2026-12-18 21:15', '2026-12-18 21:30', '2026-12-18 21:45']); chart.bars[1].close = 100; chart.bars[2].close = 110; chart.bars[2].closed = false;
    // Before the close: drawn from the newest closed candle, and asked for.
    rangeCone.job.data = cone(utc('2026-12-18 21:45'), 100); week.job.data = days(utc('2026-12-18 00:00'));
    tickAt('2026-12-18 21:55', { open: true, ...WEEKEND });
    assert.equal(ask(), 2); assert.equal(plotted, rangeCone.job.data); assert.equal(weekDrawn, true); assert.equal($('zigzag-guide').hidden, false);
    // Closed, by the clock alone, even with an answer that would fit: nothing drawn, nothing asked for.
    chart.bars[2].closed = true; rangeCone.job.data = cone(utc('2026-12-18 22:00'), 110);
    for (const now of ['2026-12-18 22:00', '2026-12-18 22:10', '2026-12-19 12:00', '2026-12-20 22:59']) {
      at(now); week.job.data = days(candleOpen(CLOCK, 'D1'));
      assert.equal(ask(), 0); assert.equal(plotted, null); assert.equal(weekDrawn, false); assert.equal($('week-plot').hidden, true);
      assert.equal($('week-status').textContent, RESTS); assert.equal($('forecast-note').textContent, RESTS);
      assert.equal($('range-cone-status').textContent, 'M15 · 4 цагийн хүрээ · ' + RESTS); assert.equal($('range-cone-ranges').hidden, true);
      // Nothing to explain either; in full screen on a phone its box lay over the line that says when the market opens.
      assert.equal($('zigzag-guide').hidden, true);
    }
    // A lost server keeps its own words.
    state.lost = true; assert.equal(ask(), 0); assert.equal(plotted, null); assert.match($('week-status').textContent, /хоцорсон/); state.lost = false;
    // Reopened: asked for again at once; an answer from closed hours is not drawn before a candle has closed.
    tickAt('2026-12-20 23:05', { open: true, ...NEXT });
    load('D1', ['2026-12-17 00:00', '2026-12-18 00:00', '2026-12-20 00:00'], ['2026-12-20 00:00']); // a page loaded only now, on D1
    week.job.data = days(utc('2026-12-20 00:00')); ask(); assert.equal(weekDrawn, false); assert.equal($('zigzag-guide').hidden, false);
    load('M15', ['2026-12-18 21:30', '2026-12-18 21:45', '2026-12-20 23:00'], ['2026-12-20 23:00']); chart.bars[1].close = 110; chart.bars[2].close = 111; chart.bars[2].closed = false;
    rangeCone.job.data = cone(utc('2026-12-20 23:00'), 109); week.job.data = days(utc('2026-12-20 00:00')); // the source's own close of a Saturday
    assert.equal(ask(), 2); assert.equal(plotted, null); assert.equal(weekDrawn, false); assert.match($('week-status').textContent, /өдрийн хаалтыг хүлээж байна/);
    at('2026-12-20 23:16'); chart.bars[2].closed = true; rangeCone.job.data = cone(utc('2026-12-20 23:15'), 111);
    ask(); assert.equal(plotted, rangeCone.job.data);
    at('2026-12-21 00:01'); week.job.data = days(utc('2026-12-21 00:00')); ask(); assert.equal(weekDrawn, true);
    console.log(true);
    """
    assert run_node(tmp_path, "forecast-rests.cjs", script) is True


# ---------------------------------------------------------------- the wiring, the card and the look


def test_the_wiring_the_card_words_and_the_muted_look():
    watch = js_part("watchdog")
    assert watch.index("safe(noteMarketTurn);") < watch.index("safe(finishLastCandle);") < watch.index("safe(renderLiveState);")
    # The card's price goes through the same helper; the last price of the open hours is never called «дотор».
    card = js_part("buildSignal")
    assert "const shown = shownPrice(tick);" in card and "tick.price" not in card
    assert "const last = shut || shown.held;" in card  # a server lost past the opening still has the old price only
    assert "(last ? 'Сүүлийн ханш: ' : 'Ханш бүс дотор: ')" in card and "'· зах зээл хаалттай'" in card
    assert "(last ? 'сүүлийн ханш ' : 'ханш ') + fmtPrice(shown.price) +" in card and "(shut ? ' (зах зээл хаалттай)' : '')" in card
    assert "tick.price" not in js_part("renderPrice") and "tick.price" in js_part("shownPrice")
    # Every kind of the chip has its words and its hint; the settings row reads the same table.
    assert "LIVE_WORDS[seen.kind]" in js_part("dataStatusRows")
    assert "closed: 'зах зээл хаалттай'," in js_part("LIVE_WORDS")
    assert "closed: 'Зах зээл хаалттай тул график зогссон. Нээгдэхэд өөрөө үргэлжилнэ.'," in js_part("LIVE_HINTS")
    # The candles are never filtered by the page: the server alone decides what a closed hour is.
    for name in MARKET_PARTS[2:]:
        assert "innerHTML" not in js_part(name) and "getUTCDay" not in js_part(name), name
    for rule in (".live-chip.is-closed {", ".live-chip.is-closed .shape {", ".flag-closed {"):
        block = CSS[CSS.index(rule):CSS.index("}", CSS.index(rule))]
        assert not any(tone in block for tone in ("--warn", "--down", "--up", "--accent")), rule
    assert "сигнал" not in APP.casefold()


def test_the_full_screen_words_are_in_the_part_that_full_screen_shows():
    # The O H L C row is inside .chart-heading, which full screen hides: words put there were never seen (found in the
    # browser, 2026-12-23). The chart's own box is always shown.
    hidden = CSS[CSS.index(".chart-card.is-full :is(.chart-heading,"):]
    hidden = hidden[:hidden.index("}")]
    assert "display: none;" in hidden and ".chart-box" not in hidden and "chart-closed" not in hidden
    box = PAGE[PAGE.index('<div class="chart-box">'):]
    assert box.index('id="chart-closed"') < box.index('id="chart-msg"') < box.index("</div>\n</div>")
    # A turn's box opens under the closed line, never over it (z-index 2, the same corner).
    assert box.index('id="chart-closed"') < box.index('id="turn-detail"')
    assert ".chart-closed:not([hidden]) ~ #turn-detail { top: 38px; }" in CSS
    assert ".chart-closed:not([hidden]) ~ #turn-detail { top: 54px; }" in CSS  # on a phone the line can take two rows
    rule = CSS[CSS.index(".chart-closed {"):]
    rule = rule[:rule.index("}")]
    assert "position: absolute;" in rule and "pointer-events: none;" in rule and "display" not in rule


def test_the_data_status_row_names_the_closed_chart(tmp_path):
    script = "const chart = { tf: 'M15' };\n" + js_part("LIVE_WORDS") + (
        "const seen = { kind: 'closed' };\nconsole.log(JSON.stringify(chart.tf + ': ' + LIVE_WORDS[seen.kind]));\n")
    assert run_node(tmp_path, "row.cjs", script) == "M15: зах зээл хаалттай"
