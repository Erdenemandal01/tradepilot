"""Exercise the simulation fill history separately from the hypothetical signal journal."""

from backend.tests.test_page_text import FAKE_DOM, TREE, js_part, js_parts, run_node


def test_paper_history_is_separate_and_only_polls_on_the_visible_history_screen():
    card = TREE.by_id("paper-history")
    assert TREE.by_id("screen-history") in card["parents"]
    assert TREE.by_id("outcomes") not in card["parents"]
    assert "TP ÷ (TP + SL)" in card["text"]
    assert "hidden" in TREE.by_id("paper-body")["attrs"]
    assert TREE.by_id("paper-wrap")["attrs"]["tabindex"] == "0"
    tick = js_part("panelTick")
    assert tick.index("document.visibilityState === 'hidden'") < tick.index("loadPaperHistory()")
    assert "outShown && panelDue(panels.paper, PANEL_EVERY_MS.paper)" in tick
    assert "safe(renderPaperHistory)" in js_part("renderZoneParts")
    for button in ("paper-newer", "paper-older"):
        assert f"on('{button}', 'click'" in js_part("wirePanels")


def test_paper_history_tracks_only_scored_fills_across_paging_refresh_and_failure(tmp_path):
    script = FAKE_DOM + js_parts(
        "MINUS", "DASH", "REQUEST_TIMEOUT_MS", "PANEL_FAIL_PAUSE_MS", "PANEL_RETRY_MIN_MS", "PANEL_RETRY_MAX_MS",
        "CURSOR_RE", "SVG_NS", "CIRCLE", "ICONS", "SOURCE_NAMES", "PAPER_RESULTS", "ENTRY_INTERVALS",
        "el", "icon", "setText", "show", "cell", "sideWord", "fmtPrice", "fmtPct", "fmtCount", "fmtClock", "fmtDay",
        "pad2", "shifted", "dayIndex", "fmtStamp", "fmtDateTime", "tzText", "feedWords", "panelFailure", "panelErrorText",
        "panelErrorNode", "staleWords", "staleNode", "runPanelJob", "paperAnswer", "paperRow", "loadPaperHistory",
        "renderPaperHistory",
    ) + r"""
    const assert = require('node:assert/strict');
    const state = {offset: 8}, panels = {paper: {seq: 0, cursors: []}};
    class AuthError extends Error {}
    const nowSeconds = () => 1704067200, estimatedNow = nowSeconds;
    const requests = [];
    let answer;
    async function getJSON(url) {
      requests.push(url);
      if (answer instanceof Error) throw answer;
      return answer;
    }
    const text = id => $('paper-' + id).textContent;
    const empty = {source: 'binance', symbol: 'XAUUSDT', rows: [], next_before: null,
      stats: {total: 0, tp: 0, sl: 0, scored: 0, open: 0, uncertain: 0, other: 0, accuracy: null}};
    const open = {side: 'SELL', timeframe: 'M5', fill_time: 1704067200, fill_price: 3200,
      stop_loss: 3210, take_profit: 3180, exit_time: null, exit_price: null, result: 'open'};
    (async () => {
      $('paper-body').hidden = true;
      answer = new TypeError('offline');
      await loadPaperHistory();
      assert.equal($('paper-body').hidden, true);
      assert.match(text('status'), /Дахин оролдох/);
      answer = empty;
      await loadPaperHistory();
      assert.equal($('paper-empty').hidden, false);
      assert.equal($('paper-wrap').hidden, true);
      assert.equal(text('rate'), DASH);
      assert.equal(text('total'), '0');

      answer = {...empty, rows: [open], stats: {...empty.stats, open: 1, total: 1}};
      await loadPaperHistory();
      assert.equal(text('rate'), DASH);
      assert.equal(text('open'), '1');
      assert.equal($('paper-empty').hidden, true);
      assert.match(text('feed'), /Binance.*XAUUSDT.*UTC\+8/);
      assert.deepEqual($('paper-rows').children[0].children.map(c => c.textContent),
        ['2024.01.01 08:00', 'M5', 'SELL', 'Нээлттэй', '3200.00', '3180.00', '3210.00', DASH, DASH]);

      const stats = {total: 6, tp: 2, sl: 1, scored: 3, open: 1, uncertain: 1, other: 1, accuracy: 2/3};
      const closed = {...open, result: 'tp', exit_time: 1704067500, exit_price: 3180};
      const first = {...empty, stats, rows: [closed, open], next_before: '123:older'};
      answer = first;
      await loadPaperHistory();
      assert.equal(text('rate'), '66.7%');
      assert.equal(text('sample'), 'TP 2 / 3');
      assert.equal(text('unscored'), '2');
      assert.equal($('paper-pager').hidden, false);
      assert.match(text('rows'), /TP-д хүрсэн.*2024.01.01 08:05/);
      answer = {...empty, stats, rows: [{...closed, result: 'sl', exit_price: 3210}]};
      await loadPaperHistory(1);
      await loadPaperHistory();
      assert.deepEqual(requests.slice(-2), Array(2).fill('/api/paper-history?limit=20&before=123%3Aolder'));
      assert.equal(text('rate'), '66.7%');
      assert.equal($('paper-older').disabled, true);
      assert.match(text('rows'), /SL-д хүрсэн/);

      answer = {...first, stats: {...stats, accuracy: 1}};
      await loadPaperHistory(-1);
      assert.match(text('status'), /Хуучирсан/);
      assert.equal(text('rate'), '66.7%');
      assert.match(text('rows'), /SL-д хүрсэн/);
      assert.equal(text('page'), 'Хуудас 2');
      answer = first;
      await loadPaperHistory(-1);
      assert.equal(requests.at(-1), '/api/paper-history?limit=20');
      assert.equal($('paper-status').hidden, true);
      state.offset = 0;
      renderPaperHistory();
      assert.match(text('rows'), /2024.01.01 00:00/);
      answer = {...empty, rows: [{...closed, result: 'sl', exit_price: 3210}],
        stats: {...empty.stats, total: 1, sl: 1, scored: 1, accuracy: 0}};
      await loadPaperHistory();
      assert.equal(text('rate'), '0.0%');
      process.stdout.write('true');
    })();
    """
    assert run_node(tmp_path, "paper-history.cjs", script)
