"""«Илүү бодит нөхцөлөөр тооцвол» on «Дохионы түүх» (2026-12-21, the realistic simulation measures).

Under the outcomes help, from the same GET /api/outcomes answer ("realistic"): the order working only from the first
whole minute 120 s after the decision, broker-hours settlement, and both, each paired with the stored outcome on the
same rows, each origin apart, never pooled and never in place of the figures above. The row dialog lists each measure
only when the server sends them. These tests run the real app.js functions in node over the history's stand-ins
(test_page_text.history_script) and check the page files.
"""

from __future__ import annotations

import copy
import json

from backend.tests.test_page_text import APP, CSS, PAGE, TREE, history_script, js_part, js_parts, outcome_stats, run_node

REAL_PARTS = (
    "REAL_MEASURES", "REAL_WORDS", "REAL_UNPAIRED_WORDS", "REAL_UNCERTAIN_WHY", "realisticCheck", "realPairLine", "realCard",
    "realisticNodes", "renderRealistic", "realOrderStart", "realStateNode", "realDetailItems",
)  # fmt: skip
CANDLES_FROM = 1795819500  # the journal's first archived M15 candle: Fri 2026-11-27 22:45 UTC (06:45 in the display zone)
MEASURES = ("react120", "hours", "react120_hours")


def unpaired(main_uncertain=0, main_unsettled=0, measure_uncertain=0, measure_unsettled=0):
    return {"main_uncertain": main_uncertain, "main_unsettled": main_unsettled, "measure_uncertain": measure_uncertain,
            "measure_unsettled": measure_unsettled}


def measure(stats, rows, main, other, left):
    return {"stats": stats, "paired": {"rows": rows, "main": main, "measure": other, "unpaired": left}}


# The spec's figures of 2026-12-21 (journal copy, cost 0.30, after the M1 back-fill for the 120 s measure).
REACT_LIVE = measure(outcome_stats(91, 60, 28, 28 / 60, 0.07, no_entry=8, uncertain=23), 65,
                     outcome_stats(65, 65, 34, 34 / 65, 0.196), outcome_stats(65, 57, 27, 27 / 57, 0.081, no_entry=8),
                     unpaired(main_unsettled=2, measure_uncertain=24))
HOURS_LIVE = measure(outcome_stats(91, 89, 36, 36 / 89, -0.080, open=1, pending_entry=1), 89,
                     outcome_stats(89, 89, 36, 36 / 89, -0.080), outcome_stats(89, 89, 36, 36 / 89, -0.080), unpaired(main_unsettled=2))
LIVE = {"rows": 91, "excluded": {"no_candles": 8, "pre_fix_late_fill": 3},
        "main": outcome_stats(91, 89, 36, 36 / 89, -0.080, open=1, pending_entry=1),
        "react120": REACT_LIVE, "hours": HOURS_LIVE, "react120_hours": copy.deepcopy(REACT_LIVE)}
REPLAY = {"rows": 318, "excluded": {"no_candles": 73, "pre_fix_late_fill": 0},
          "main": outcome_stats(318, 318, 144, 144 / 318, 0.025),
          "react120": measure(outcome_stats(318, 163, 70, 70 / 163, -0.036, no_entry=10, uncertain=145), 173,
                              outcome_stats(173, 173, 75, 75 / 173, -0.026), outcome_stats(173, 163, 70, 70 / 163, -0.036, no_entry=10),
                              unpaired(measure_uncertain=145)),
          "hours": measure(outcome_stats(318, 318, 144, 144 / 318, 0.032), 318, outcome_stats(318, 318, 144, 144 / 318, 0.025),
                           outcome_stats(318, 318, 144, 144 / 318, 0.032), unpaired()),
          "react120_hours": measure(outcome_stats(318, 163, 70, 70 / 163, -0.023, no_entry=10, uncertain=145), 173,
                                    outcome_stats(173, 173, 75, 75 / 173, -0.026),
                                    outcome_stats(173, 163, 70, 70 / 163, -0.023, no_entry=10), unpaired(measure_uncertain=145))}
NO_ENTRY_6 = outcome_stats(6, 0, 0, None, None, no_entry=6, no_entry_share=1.0)
LATE = {"rows": 6, "excluded": {"no_candles": 0, "pre_fix_late_fill": 6}, "main": NO_ENTRY_6,
        **{m: measure(NO_ENTRY_6, 6, NO_ENTRY_6, NO_ENTRY_6, unpaired()) for m in MEASURES}}
REAL = {"label": "simulation", "announced": False, "measure_version": 1,
        "note": "additional measures beside the stored outcome (fill from the close); never replace it, never announced; each"
                " origin apart; descriptive, not a test",
        "available": True, "reaction_seconds": 120, "calendar": "CME gold", "candles_from": CANDLES_FROM,
        "measures": list(MEASURES), "by_origin": {"live": LIVE, "late": LATE, "replay": REPLAY}}
STATS_BY_ORIGIN = {"live": outcome_stats(102, 98, 40, 40 / 98, -0.05, open=1, pending_entry=1, no_entry=2),
                   "late": outcome_stats(12, 6, 1, 1 / 6, -0.632, no_entry=6),
                   "replay": outcome_stats(391, 391, 178, 178 / 391, 0.0329)}
PAGE_ALL = {"label": "simulation", "cost": {"usd": 0.3, "label": "тооцоолсон зардал"}, "origin": "all",
            "origins": ["live", "late", "replay"], "side": "all", "period": {"name": "all", "start": None, "end": None},
            "feed": {"source": "binance", "symbol": "XAUUSDT", "timeframe": "M15"}, "stats": STATS_BY_ORIGIN["replay"],
            "stats_by_origin": STATS_BY_ORIGIN, "rows_total": 391, "next_before": None, "rows": [], "realistic": REAL}
PAGE_ANNOUNCED = {**PAGE_ALL, "origin": "announced", "origins": ["live"], "stats": STATS_BY_ORIGIN["live"], "rows_total": 102}


def realistic_script() -> str:
    return history_script() + (
        "const panels = {};\n"
        "function cardsOf() { return $('out-real').all(function (n) { return n.getAttribute('data-real-origin') !== null; }); }\n"
        "function draw(data, o) { o = o || {};\n"
        "  panels.out = { name: 'out', data: data, rows: data ? data.rows : null, cursor: null, extra: false, loadedAt: null, note: '',\n"
        "    error: o.error || null, okServer: data ? NOW_S - 600 : null, viewKey: '' };\n"
        "  panels.outMore = { busy: false, error: null };\n"
        "  renderOutcomes();\n"
        "  return { hidden: $('out-real-box').hidden, text: $('out-real').textContent,\n"
        "    origins: cardsOf().map(function (c) { return c.getAttribute('data-real-origin'); }),\n"
        "    lines: cardsOf().map(function (c) { return c.children.slice(1).map(function (l) {\n"
        "      return [l.className, l.getAttribute('data-measure'), l.textContent]; }); }),\n"
        "    strong: $('out-real').all(function (n) { return n.tagName === 'STRONG'; }).length,\n"
        "    buttons: $('out-real').all(function (n) { return n.tagName === 'BUTTON'; }).length,\n"
        "    stale: $('outcomes').classList.contains('is-stale'), cards: $('out-stats').all(function (n) {\n"
        "      return n.getAttribute('data-origin') !== null; }).length }; }\n"
    )


def test_the_history_screen_has_the_realistic_block_after_the_help_with_its_words():
    box = TREE.by_id("out-real-box")
    assert box["tag"] == "section" and "hidden" in box["attrs"] and box["attrs"]["aria-labelledby"] == "out-real-title"
    assert TREE.screen_of("out-real-box") == "history" and TREE.by_id("outcomes") in box["parents"]
    # Under the main figures' own help, before the table: the figures above keep their help next to them.
    assert PAGE.index('<div id="out-record"') < PAGE.index('<details id="out-help"') < PAGE.index('<section id="out-real-box"')
    assert PAGE.index('<section id="out-real-box"') < PAGE.index('<div id="out-wrap"')
    between = PAGE[PAGE.index('<details id="out-help"'):PAGE.index('<section id="out-real-box"')]
    assert between.rstrip().endswith("</details>") and between.count("<details") == 1
    title = TREE.by_id("out-real-title")
    assert title["tag"] == "h3" and title["text"].strip() == "Илүү бодит нөхцөлөөр тооцвол" and box in title["parents"]
    assert '<span class="tag tag-warn">Симуляц · нэмэлт хэмжүүр</span>' in PAGE
    host = TREE.by_id("out-real")
    assert host["attrs"]["class"] == "origin-cards" and host["attrs"]["aria-live"] == "off" and box in host["parents"]
    assert ("Дээрх тоо өөрчлөгдөхгүй: тэнд захиалгыг дохионы 15 минутын лаа хаагдсан мөчид тавьсан гэж тооцдог. Энд ижил дохион дээр"
            " хоёр нөхцөлийг тус тусад нь, дараа нь хамтад нь тооцож, хаалтын мөчийн тооцоотой зэрэгцүүлнэ. Энэ нь мөн л симуляц:"
            " бодит арилжаа биш, баталгаа биш.") in box["text"]
    help_box = TREE.by_id("out-real-help")
    assert help_box["tag"] == "details" and box in help_box["parents"] and "open" not in help_box["attrs"]
    items = [n["text"] for n in TREE.nodes if n["tag"] == "li" and help_box in n["parents"]]
    assert len(items) == 6
    for item, start in zip(items, ("Хаалтын мөчид: дээрх тооцоо.", "2 минутын дараа захиалсан бол: сервер дохиог шийдэж зарласнаас хойш 120",
                                   "Брокерын цагаар тооцвол: зах зээл хаалттай 15 минутын лаанд", "Ижил дохион дээр: хоёр тооцоо",
                                   "Тооцоонд ороогүй: 15 минутын лаа хадгалагдаж", "Энэ нэмэлт хэмжүүр дээрх тоо, дохио, мэдэгдэл")):
        assert item.startswith(start), item
    assert "SL-ийн хувьд −1 R-ээс их алдагдал, TP-ийн хувьд TP-ээс их ашиг гарч болно" in items[2]
    assert "MOT Capital-ийн өөрийн хуваарь баталгаажаагүй" in items[2] and "Тэд дээрх тоонд хэвээр орсон." in items[4]
    assert "95% интервал тооцоогүй; n цөөн бол ялгаа азаар гарч болно." in items[5]
    source = [n for n in TREE.nodes if n["attrs"].get("data-source") == "name" and help_box in n["parents"]]
    assert len(source) == 1  # the source's name, filled in like every other one on the page
    # Dimmed with the panel when its answer is stale; a flex column under the help.
    rule = CSS[CSS.index(".outcomes.is-stale .out-stats,"):]
    assert ".outcomes.is-stale .out-real-box," in rule[:rule.index("{")]
    assert ".out-real-box {\n  display: flex;\n  flex-direction: column;\n  gap: 8px;\n  margin-top: 12px;\n}" in CSS


def test_the_measures_are_drawn_paired_per_origin_never_blended_in_node(tmp_path):
    empty_late = copy.deepcopy(PAGE_ALL)
    empty_late["realistic"]["by_origin"]["late"] = {
        "rows": 0, "excluded": {"no_candles": 0, "pre_fix_late_fill": 12}, "main": outcome_stats(0, 0, 0, None, None, no_entry_share=None),
        **{m: measure(outcome_stats(0, 0, 0, None, None, no_entry_share=None), 0, outcome_stats(0, 0, 0, None, None, no_entry_share=None),
                      outcome_stats(0, 0, 0, None, None, no_entry_share=None), unpaired()) for m in MEASURES}}
    no_late = copy.deepcopy(empty_late)
    no_late["realistic"]["by_origin"]["late"]["excluded"]["pre_fix_late_fill"] = 0
    no_late["stats_by_origin"]["late"] = outcome_stats(0, 0, 0, None, None, no_entry_share=None)
    script = realistic_script() + (
        f"const pages = {json.dumps({'all': PAGE_ALL, 'announced': PAGE_ANNOUNCED, 'emptyLate': empty_late, 'noLate': no_late})};\n"
        "process.stdout.write(JSON.stringify({ all: draw(pages.all), announced: draw(pages.announced),\n"
        "  emptyLate: draw(pages.emptyLate), noLate: draw(pages.noLate) }));\n"
    )
    got = run_node(tmp_path, "realistic_cards.js", script)
    a = got["all"]
    assert not a["hidden"] and a["origins"] == ["live", "replay", "late"] and a["cards"] == 3  # the cards above stay as they are
    react = ("2 минутын дараа захиалсан бол: ижил 65 дохион дээр дундаж цэвэр R +0.20 R → +0.08 R · win rate 52.3% → 47.4% (n = 65 →"
             " 57 хаагдсан) · оролтгүй дууссан 0 → 8")
    assert a["lines"][0] == [
        ["origin-card-line", "react120", react],
        ["origin-card-counts", "react120", "Харьцуулалтад ороогүй 26: тодорхойгүй 24, хаалтын мөчийн тооцоо дуусаагүй 2"],
        ["origin-card-line", "hours", "Брокерын цагаар тооцвол: ижил 89 дохион дээр дундаж цэвэр R −0.08 R → −0.08 R · win rate 40.4%"
                                      " → 40.4% (n = 89 → 89 хаагдсан) · оролтгүй дууссан 0 → 0"],
        ["origin-card-counts", "hours", "Харьцуулалтад ороогүй 2: хаалтын мөчийн тооцоо дуусаагүй 2"],
        ["origin-card-line", "react120_hours", react.replace("2 минутын дараа захиалсан бол", "Хоёуланг нь тооцвол")],
        ["origin-card-counts", "react120_hours", "Харьцуулалтад ороогүй 26: тодорхойгүй 24, хаалтын мөчийн тооцоо дуусаагүй 2"],
        ["origin-card-counts", None, "Тооцоонд ороогүй: лаа хадгалагдаагүй 8 · хоцорсон дүүргэлтийн засвараас өмнөх 3 · хадгалсан лаа"
                                     " эхэлсэн: 2026.11.28 06:45"],
    ]
    replay = a["lines"][1]
    assert replay[0][2] == ("2 минутын дараа захиалсан бол: ижил 173 дохион дээр дундаж цэвэр R −0.03 R → −0.04 R · win rate 43.4% →"
                            " 42.9% (n = 173 → 163 хаагдсан) · оролтгүй дууссан 0 → 10")
    assert replay[1][2] == "Харьцуулалтад ороогүй 145: тодорхойгүй 145"
    assert replay[2][2] == ("Брокерын цагаар тооцвол: ижил 318 дохион дээр дундаж цэвэр R +0.03 R → +0.03 R · win rate 45.3% → 45.3%"
                            " (n = 318 → 318 хаагдсан) · оролтгүй дууссан 0 → 0")
    assert replay[3][1] == "react120_hours"  # nothing left out of the hours comparison: no line for it
    assert replay[-1][2] == "Тооцоонд ороогүй: лаа хадгалагдаагүй 73 · хадгалсан лаа эхэлсэн: 2026.11.28 06:45"
    late = a["lines"][2]
    assert late[0][2] == ("2 минутын дараа захиалсан бол: ижил 6 дохион дээр дундаж цэвэр R — → — · win rate — → — (n = 0 → 0"
                          " хаагдсан) · оролтгүй дууссан 6 → 6")
    assert late[-1][2] == "Тооцоонд ороогүй: хоцорсон дүүргэлтийн засвараас өмнөх 6"
    assert a["strong"] == 2 * 3 * 3 and a["buttons"] == 0  # the two R figures of each pair line; no new retry button
    # «Зөвхөн зарласан»: the announced signals only.
    assert got["announced"]["origins"] == ["live"] and got["announced"]["lines"][0] == a["lines"][0]
    e = got["emptyLate"]["lines"][2]
    assert e == [["origin-card-line", None, "Энэ шүүлтүүрт тооцох дохио алга."],
                 ["origin-card-counts", None, "Тооцоонд ороогүй: хоцорсон дүүргэлтийн засвараас өмнөх 12"]]
    assert got["noLate"]["origins"] == ["live", "replay"]  # no late row in the filter: no late card


def test_an_old_server_hides_the_block_and_a_bad_shape_or_no_archive_says_so_in_node(tmp_path):
    def changed(edit):
        page = copy.deepcopy(PAGE_ALL)
        edit(page["realistic"])
        return page

    zero = outcome_stats(0, 0, 0, None, None, no_entry_share=None)

    def no_archive(real):
        real.update(available=False, candles_from=None)
        for origin, whole in STATS_BY_ORIGIN.items():
            real["by_origin"][origin] = {"rows": 0, "excluded": {"no_candles": whole["total"], "pre_fix_late_fill": 0}, "main": zero,
                                         **{m: measure(zero, 0, zero, zero, unpaired()) for m in MEASURES}}

    def drop_replay(real):
        del real["by_origin"]["replay"]

    bad = {
        "unpaired_not_adding_up": changed(lambda r: r["by_origin"]["live"]["react120"]["paired"]["unpaired"].update(measure_uncertain=25)),
        "missing_measure": changed(lambda r: r.update(measures=["react120", "react120_hours"])),
        "other_reaction": changed(lambda r: r.update(reaction_seconds=60)),
        "announced": changed(lambda r: r.update(announced=True)),
        "excluded_not_adding_up": changed(lambda r: r["by_origin"]["replay"]["excluded"].update(no_candles=72)),
        "missing_origin": changed(drop_replay),
        "paired_totals": changed(lambda r: r["by_origin"]["live"]["hours"]["paired"]["measure"].update(total=88)),
        "measure_total": changed(lambda r: r["by_origin"]["live"]["hours"]["stats"].update(total=90)),
        "count_text": changed(lambda r: r["by_origin"]["late"]["main"].update(win="0")),
        "available_without_archive": changed(lambda r: r.update(candles_from=None)),
        "null": {**PAGE_ALL, "realistic": None},
    }
    old = {k: v for k, v in PAGE_ALL.items() if k != "realistic"}
    extra = changed(lambda r: r.update(measures=[*MEASURES, "react300"]))
    script = realistic_script() + (
        f"const bad = {json.dumps(bad)};\nconst old = {json.dumps(old)};\nconst extra = {json.dumps(extra)};\n"
        f"const none = {json.dumps(changed(no_archive))};\n"
        "const out = { old: draw(old), extra: draw(extra), none: draw(none), bad: {} };\n"
        "for (const name of Object.keys(bad)) { out.bad[name] = draw(bad[name]); }\n"
        "out.again = draw(old);\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "realistic_shape.js", script)
    assert got["old"]["hidden"] and got["old"]["text"] == "" and got["old"]["cards"] == 3  # an older server: as before
    assert not got["extra"]["hidden"] and got["extra"]["origins"] == ["live", "replay", "late"]  # an unknown measure is ignored
    assert not got["none"]["hidden"] and got["none"]["origins"] == []
    assert got["none"]["text"] == "Нэмэлт хэмжүүрийн тооцоо хараахан алга: журналд хадгалсан 15 минутын лаа алга."
    for name, view in got["bad"].items():
        assert not view["hidden"] and view["origins"] == [], name
        assert view["text"] == "Нэмэлт хэмжүүрийн тооцоог серверийн хариунаас уншиж чадсангүй: хэлбэр нь таарахгүй байна.", name
    assert got["again"]["hidden"] and got["again"]["text"] == ""


def test_the_block_follows_loading_error_and_stale_in_node(tmp_path):
    failure = {"kind": "http", "status": 503, "code": None}
    script = realistic_script() + (
        f"const page = {json.dumps(PAGE_ALL)};\nconst failure = {json.dumps(failure)};\n"
        "const out = { shown: draw(page), loading: draw(null), failed: draw(null, { error: failure }),\n"
        "  stale: draw(page, { error: failure }) };\n"
        "out.staleStatus = $('out-status').textContent;\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "realistic_states.js", script)
    assert not got["shown"]["hidden"] and not got["shown"]["stale"]
    # Loading or failed without an answer: the panel says so above; the block is not shown with nothing in it.
    assert got["loading"]["hidden"] and got["failed"]["hidden"]
    # A failed refresh: the panel's own «Хуучирсан» line, the block still drawn from the last answer and dimmed with it.
    s = got["stale"]
    assert not s["hidden"] and s["stale"] and s["origins"] == ["live", "replay", "late"] and s["buttons"] == 0
    assert got["staleStatus"].startswith("Хуучирсан · сүүлд амжилттай 23:40.")
    render = js_part("renderOutcomes")
    loading = render[render.index("if (!data) {"):render.index("return;", render.index("if (!data) {"))]
    assert "show($('out-real-box'), false);" in loading
    assert render.index("host.replaceChildren.apply(host, outStatsNodes(data, now));") < render.index("renderRealistic(data);")


def test_the_row_dialog_shows_the_measures_only_when_sent_in_node(tmp_path):
    st = 1795180500  # 2026-11-20 13:15 UTC, 21:15 in the display zone
    row = {"id": f"r1-BUY-{st}", "side": "BUY", "signal_time": st, "expires_at": st + 1800, "origin": "live", "source": "binance",
           "entry": 4200.0, "zone_low": 4199.5, "zone_high": 4200.5, "sl": 4195.0, "tp": 4210.0, "sl_distance": 5.0,
           "grade": "B", "grade_reason": "before_phase8", "decided_at": st + 4.9,
           "outcome": {"state": "win", "fill_price": 4199.8, "fill_time": st, "stop_loss": 4194.8, "take_profit": 4209.8,
                       "exit_price": 4209.8, "exit_time": st + 6300, "exit_reason": "tp", "gross_r": 2.0, "net_r": 1.94, "costs": 0.3,
                       "resolved_by": "M15"},
           "reference": {"kind": None}}
    blank = {"state": None, "entry_from": None, "fill_price": None, "fill_time": None, "exit_price": None, "exit_time": None,
             "exit_reason": None, "net_r": None, "resolved_by": None, "uncertain_reason": None, "uncertain_time": None,
             "closed_candles_held": None}
    waiting = {**blank, "state": "uncertain", "entry_from": st + 125, "uncertain_reason": "no_fine_data", "uncertain_time": st}
    held = {**blank, "state": "win", "fill_price": 4199.8, "fill_time": st + 900, "exit_price": 4212.0, "exit_time": st + 900 * 300,
            "exit_reason": "tp", "net_r": 2.41, "resolved_by": "M15", "closed_candles_held": 196}
    tie = {**blank, "state": "uncertain", "entry_from": st + 125, "fill_price": 4199.8, "fill_time": st + 180,
           "uncertain_reason": "fine_tie", "uncertain_time": st + 900, "closed_candles_held": 5}
    rows = {"none": row, "null": {**row, "realistic": None},
            "sent": {**row, "realistic": {"react120": waiting, "hours": held, "react120_hours": None}},
            "tie": {**row, "realistic": {"react120": tie, "hours": {**held, "closed_candles_held": 2}}}}
    feed = {"source": "binance", "symbol": "XAUUSDT", "timeframe": "M15"}
    script = history_script() + (
        f"const rows = {json.dumps(rows)};\nconst feed = {json.dumps(feed)};\n"
        "function items(row) { const box = new FakeNode('div'); box.append(...outDetailNodes(row, feed, NOW_S));\n"
        "  const terms = box.all(function (n) { return n.tagName === 'DT'; }).map(function (n) { return n.textContent; });\n"
        "  const values = box.all(function (n) { return n.tagName === 'DD'; }).map(function (n) { return n.textContent; });\n"
        "  return terms.map(function (t, i) { return [t, values[i]]; }); }\n"
        "const out = {};\n"
        "for (const name of Object.keys(rows)) { out[name] = items(rows[name]); }\n"
        "out.titles = [realStateNode(rows.sent.realistic.react120, rows.sent).title, realStateNode(rows.tie.realistic.react120, rows.tie).title];\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "realistic_dialog.js", script)
    plain = [t for t, _ in got["none"]]
    assert plain[-1] == "Эх үүсвэр" and not any(t.startswith("Нэмэлт хэмжүүр") for t in plain)  # an older server: as before
    assert got["null"][len(plain):] == [
        ["Нэмэлт хэмжүүр", "Тооцоогүй: энэ дохионы 15 минутын лаа хадгалагдаагүй эсвэл хараахан тооцоогүй."]]
    sent = got["sent"][len(plain):]
    assert [t for t, _ in sent] == ["Нэмэлт хэмжүүр: 2 минутын дараа захиалсан бол", "Нэмэлт хэмжүүр: Брокерын цагаар тооцвол",
                                    "Нэмэлт хэмжүүр: Хоёуланг нь тооцвол"]
    # At the candle the order starts in: the minutes after the order are missing; the minute it works from is 21:18
    # (decided at +4.9 s, +120 s, the first whole minute), never the truncated 21:17.
    assert sent[0][1] == ("Тодорхойгүй · — · цэвэр — · Захиалга ажиллаж эхэлсэн минутаас хойших 1 минутын лаа хараахан алга. Дараа"
                          " дахин шалгана. · захиалга ажиллаж эхэлсэн минут 2026.11.20 21:18")
    assert sent[1][1].startswith("Ашигтай · TP · 4212.00 · ") and sent[1][1].endswith(
        " · цэвэр +2.41 R · зах зээл хаалттай үед 49 цаг хүлээсэн")
    assert sent[2][1] == "Хараахан тооцоогүй."
    tie_items = got["tie"][len(plain):]
    assert tie_items[0][1].startswith("Тодорхойгүй · 4199.80 · 2026.11.20 21:18 · цэвэр — · Нэг M1 лаанд ч хоёр үйл явдал давхцсан")
    assert tie_items[0][1].endswith(" · зах зээл хаалттай үед 1 цаг 15 минут хүлээсэн · захиалга ажиллаж эхэлсэн минут 2026.11.20 21:18")
    assert tie_items[1][1].endswith(" · зах зээл хаалттай үед 30 минут хүлээсэн")
    assert len(tie_items) == 2  # only the measures sent
    assert got["titles"] == ["Захиалга ажиллаж эхэлсэн минутаас хойших 1 минутын лаа хараахан алга. Дараа дахин шалгана.",
                             "Нэг M1 лаанд ч хоёр үйл явдал давхцсан тул аль нь түрүүлснийг мэдэх боломжгүй. Тодорхойгүй хэвээр үлдэнэ."]
    assert "if (row.realistic !== undefined) {" in js_part("outDetailNodes")


def test_the_realistic_code_uses_textcontent_and_says_dohio():
    code = js_parts(*REAL_PARTS)
    assert "innerHTML" not in code and "outerHTML" not in code and "insertAdjacentHTML" not in code
    assert "сигнал" not in code.casefold() and "'Дахин оролдох'" not in code  # the panel's own retry, no new button
    assert "Брокерийн" not in PAGE + APP and "Бодит нөхцөлөөр тооцвол" not in PAGE + APP  # «Брокерын», «Илүү бодит …»
    assert "react120: '2 минутын дараа захиалсан бол'," in code and "hours: 'Брокерын цагаар тооцвол'," in code
    assert "react120_hours: 'Хоёуланг нь тооцвол'," in code
    # The cards above are counted by data-origin; the measures' cards never carry it.
    assert "data-real-origin" in code and "'data-origin'" not in code
