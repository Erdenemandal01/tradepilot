"""«Дохионы чанар» on «Судалгаа» (2026-12-10): S1 «Swing-ийн эхний дохио» beside the live rule C0, observed only.

The card draws GET /api/quality (journal.quality_body; the fixed contract of the S1 experiment's shared spec) as the
server gives it. These tests run the real app.js functions in node over a stand-in DOM: loading, a failure without data
(the error line and «Дахин оролдох», never «Хоосон»), a later failure that keeps the table under «Хуучирсан», a wrong
shape as a failure, an answer that does not say announced === false refused, «Хоосон» only after a successful 0-row
answer, the win rate as «num/den (x.x%)», the TP-first line while the server has no rate, the pre-start block, the
evaluation only as stored, and the table's sideways scroll wrapper for a 375 px phone. S1 is never announced: nothing
here touches a card, a notification, a marker or the tab title.
"""

from __future__ import annotations

import copy
import json
import re

from backend.tests.test_page_text import APP, CSS, FAKE_DOM, PAGE, TREE, js_part, js_parts, run_node

QUALITY_PARTS = (
    "QUALITY_URL", "QUALITY_COSTS", "QUALITY_COUNTS", "QUALITY_OTHERS", "QUALITY_EXCLUDED", "qualityObject", "qualityCount",
    "qualityNumber", "qualityShare", "qualityStatsShape", "qualityBlockShape", "qualityIntervalShape",
    "qualityEvaluationShape", "qualityAnswer", "takeQuality", "qualityWin", "qualityR", "qualityDrawdown", "qualityOthers",
    "qualityOthersSum", "qualityTable", "qualityPerDay", "qualityCallout", "qualityCallouts", "qualityProbabilities",
    "qualityProgress", "qualityInterval", "qualityHash", "qualityEvaluation", "renderQuality",
)
SHA = "0123456789abcdef" * 4


def stats(opportunities=0, selected=0, entered=0, tp=0, sl=0, expired=0, no_entry=0, open_=0, ambiguous=0,
          r30=None, r60=None, dd=None, per_opp=None):
    closed = tp + sl + expired
    return {
        "opportunities": opportunities, "selected": selected, "entered": entered, "tp": tp, "sl": sl, "expired": expired,
        "no_entry": no_entry, "open": open_, "ambiguous": ambiguous, "closed": closed,
        "win": {"num": tp, "den": closed, "rate": (tp / closed) if closed else None},
        "avg_net_r": {"0.30": r30, "0.60": r60},
        "r_per_opportunity": {"0.30": per_opp, "0.60": per_opp},
        "max_drawdown_r": {"0.30": dd, "0.60": dd},
    }


def interval(mean, lo, hi):
    return {"mean": mean, "lo": lo, "hi": hi}


def evaluation(passed: bool):
    return {
        "computed_at": 1797000000.0, "prereg_sha256": SHA, "cost": 0.3, "days": 41, "n_closed": {"c0": 290, "s1": 100},
        "c0": interval(0.04, -0.06, 0.13), "s1": interval(0.21, 0.02, 0.4), "s1_per_opportunity": interval(0.07, 0.01, 0.14),
        "diff": interval(0.17, -0.03, 0.37),
        "stress_0.60": {"c0": interval(-0.05, -0.15, 0.04), "s1": interval(0.12, -0.07, 0.31), "diff": interval(0.17, -0.03, 0.37)},
        "passed": passed, "rule": "s1.lo > 0 and diff.lo > 0 at cost 0.30",
    }


def answer(**changes):
    """A full /api/quality body in the fixed contract (the shared spec of 2026-12-10)."""
    body = {
        "label": "simulation", "announced": False, "period": "all", "side": "all", "started_at": 1795100000.0,
        "definition": {"name": "S1", "swing": "A", "k": 2,
                       "reset": {"BUY": "new confirmed M15 swing low", "SELL": "new confirmed M15 swing high"},
                       "levels": "identical to C0 (entry zone, TP, SL, validity, cost)"},
        "prereg": {"file": "2026-12-10-s1-swing-first.md", "sha256": SHA, "min_closed_s1": 100},
        "costs": [0.3, 0.6],
        "forward": {
            "c0": stats(40, 40, 30, tp=12, sl=6, expired=2, no_entry=8, open_=1, ambiguous=1, r30=0.123, r60=0.051, dd=3.4),
            "s1": stats(40, 14, 11, tp=6, sl=3, expired=1, no_entry=2, open_=1, ambiguous=0, r30=0.31, r60=0.22, dd=1.25),
            "skipped": stats(40, 26, 19, tp=6, sl=3, expired=1, no_entry=6, open_=0, ambiguous=1, r30=-0.02, r60=-0.09, dd=2.0),
            "days": 15, "per_day": {"c0": 2.6667, "s1": 0.9333},
            "progress": {"n_closed_s1": 37, "needed": 100},
            "tp_first": {"n": 9, "needed": 100, "rate": None},
            "evaluation": None,
        },
        "pre_start": None,
        "excluded": {"late": 3, "replay": 180, "no_diag": 0, "index_incomplete": 2, "pre_fix_late_fill": 1},
        "breakdown": {"rep_index": {"1": 14, "2": 11, "3+": 15}, "ny_session": {}, "atr_regime": {}, "news_window": {},
                      "grade": {}, "h1_structure": {}, "swing_formed_closed": {"0": 38, "1": 2}},
    }
    for path, value in changes.items():
        node = body
        keys = path.split("__")
        for key in keys[:-1]:
            node = node[key]
        node[keys[-1]] = value
    return body


def quality_script() -> str:
    return (
        FAKE_DOM
        + js_parts("MINUS", "DASH", "REQUEST_TIMEOUT_MS", "SVG_NS", "CIRCLE", "ICONS", "PANEL_FAIL_PAUSE_MS",
                   "PANEL_RETRY_MIN_MS", "PANEL_RETRY_MAX_MS")
        + "class AuthError extends Error {}\n"
        + "const state = { offset: 8, leaving: false };\n"
        + "const NOW_S = 1795189800;\n"
        + "function estimatedNow() { return NOW_S; }\n"
        + "let SERVER_NOW = NOW_S - 600; function nowSeconds() { return SERVER_NOW; }\n"
        + "const retried = []; function retryPanel(job) { retried.push(job.name); }\n"
        + js_parts("pad2", "shifted", "fmtClock", "fmtDay", "dayIndex", "fmtStamp", "fmtDateTime", "fmtSigned", "toneOf",
                   "fmtR", "fmtPct", "fmtCount", "countOf", "zoneName", "fmtInterval", "el", "icon", "cell", "panelFailure",
                   "panelErrorText", "panelErrorNode", "staleWords", "staleNode", "runPanelJob", "gradeHeadCell")
        + js_parts(*QUALITY_PARTS)
        + "let answers = [];\n"
        "function getJSON(url) { asked.push(url); const next = answers.shift(); return next instanceof Error ? Promise.reject(next) : Promise.resolve(next); }\n"
        "const asked = [];\n"
        "function job(name) { return { name: name, data: null, at: 0, busy: false, fail: 0, seq: 0, error: null, retryAt: 0, okServer: null, viewKey: '' }; }\n"
        "const panels = { quality: job('quality') };\n"
        "function fail(status, code) { const e = new Error('HTTP ' + status); e.status = status; e.code = code; e.retryAfter = 5; return e; }\n"
        "function view() { const box = $('quality-body');\n"
        "  const tables = box.all(function (n) { return n.tagName === 'TABLE'; });\n"
        "  const wraps = box.all(function (n) { return n.className.split(' ').indexOf('table-wrap') !== -1; });\n"
        "  const bars = box.all(function (n) { return n.tagName === 'PROGRESS'; });\n"
        "  return { text: box.textContent, stale: box.classList.contains('is-stale'), tables: tables.length,\n"
        "    rows: box.all(function (n) { return n.tagName === 'TR'; }).length,\n"
        "    rowNames: box.all(function (n) { return n.tagName === 'TH' && n.scope === 'row'; }).map(function (n) { return n.textContent; }),\n"
        "    heads: tables.length ? tables[0].all(function (n) { return n.tagName === 'TH' && n.scope === 'col'; }).map(function (n) { return n.textContent; }) : [],\n"
        "    firstRow: tables.length ? tables[0].all(function (n) { return n.tagName === 'TR'; })[1].children.map(function (c) { return c.textContent; }) : [],\n"
        "    wraps: wraps.map(function (w) { return { cls: w.className, role: w.getAttribute('role'), label: w.getAttribute('aria-label'), tab: w.tabIndex,\n"
        "      child: w.children[0] && w.children[0].tagName }; }),\n"
        "    bars: bars.map(function (b) { return [b.value, b.max, b.getAttribute('aria-label')]; }),\n"
        "    buttons: box.all(function (n) { return n.tagName === 'BUTTON'; }).map(function (b) { return b.textContent; }),\n"
        "    errors: box.all(function (n) { return n.className.split(' ').indexOf('panel-error') !== -1; }).length,\n"
        "    empties: box.all(function (n) { return n.className === 'empty'; }).map(function (n) { return n.textContent; }) }; }\n"
        "async function load() { const ok = await runPanelJob(panels.quality, QUALITY_URL, takeQuality); renderQuality(); return ok; }\n"
    )


def run(tmp_path, name: str, body: str):
    script = quality_script() + "(async function () {\n  const out = {};\n" + body + "  process.stdout.write(JSON.stringify(out));\n})();\n"
    return run_node(tmp_path, name, script)


def test_loading_then_a_failure_without_data_is_an_error_line_with_retry_never_empty_in_node(tmp_path):
    got = run(tmp_path, "quality_fail.js", (
        "  renderQuality(); out.loading = view();\n"
        "  answers = [fail(503, 'journal_unavailable')];\n"
        "  out.ok = await load(); out.failed = view(); out.retryAt = panels.quality.retryAt > 0;\n"
        "  out.asked = asked.slice();\n"
        "  const button = $('quality-body').all(function (n) { return n.tagName === 'BUTTON'; })[0];\n"
        "  button.listeners.click[0](); out.retried = retried.slice();\n"
        "  answers = [new TypeError('fetch failed')];\n"
        "  await load(); out.network = view();\n"
    ))
    loading = got["loading"]
    assert loading["text"] == "Ачаалж байна" and loading["buttons"] == [] and loading["tables"] == 0
    assert "Хоосон" not in loading["text"]
    failed = got["failed"]
    assert got["ok"] is False and got["retryAt"] is True and got["asked"] == ["/api/quality?period=all&side=all"]
    assert failed["text"].startswith("Дохионы чанарыг авч чадсангүй. Дохионы журналын файлыг (data/signals.db) уншиж чадсангүй")
    assert failed["buttons"] == ["Дахин оролдох"] and failed["errors"] == 1 and failed["tables"] == 0
    assert "Хоосон" not in failed["text"] and "Хуучирсан" not in failed["text"] and failed["stale"] is False
    assert got["retried"] == ["quality"]  # «Дахин оролдох» makes the job due at once
    assert "Сервертэй холбогдож чадсангүй." in got["network"]["text"] and "Хоосон" not in got["network"]["text"]


def test_a_full_answer_draws_the_comparison_callouts_probabilities_progress_and_honesty_lines_in_node(tmp_path):
    got = run(tmp_path, "quality_ok.js", (
        f"  answers = [{json.dumps(answer())}];\n"
        "  out.ok = await load(); out.view = view();\n"
        "  const first = $('quality-body').children[0]; renderQuality();\n"
        "  out.same = $('quality-body').children[0] === first; // the same answer is not drawn again\n"
    ))
    v = got["view"]
    text = v["text"]
    assert got["ok"] is True and v["stale"] is False and v["buttons"] == [] and v["errors"] == 0
    assert text.startswith("Ажиглалт: S1 — Swing-ийн эхний дохио · зарлагдахгүйСимуляц")
    # The plain definition says «first signal after the swing is confirmed», with k from the answer.
    assert "зөвхөн swing батлагдсаны дараах эхний дохиог авна" in text and "BUY-д шинэ батлагдсан M15 swing low" in text
    assert "SELL-д шинэ батлагдсан M15 swing high" in text and "хоёр талынхаа 2 лаанаас" in text
    assert "Оролтын бүс, TP, SL, хүчинтэй хугацаа, зардал C0-той яг адил" in text
    assert "Эхэлсэн: 2026.11.19 22:53 (Улаанбаатар)" in text and "(Улаанбаатар)" in text
    # The table: two rows, the spec's columns in order, numbers as the server gave them.
    assert v["tables"] == 1 and v["rows"] == 3
    assert v["rowNames"] == ["Одоогийн дүрэм (C0)", "Swing-ийн эхний дохио (S1)"]
    assert v["heads"] == ["Дүрэм", "Нийт боломж", "Сонгосон дохио", "Оролт үүссэн", "TP", "SL",
                          "Бусад төлөворолтгүй / нээлттэй / хугацаа дууссан / дараалал тодорхойгүй", "Win rate",
                          "Дундаж цэвэр R ($0.30)", "Дундаж цэвэр R ($0.60)", "Хамгийн их уналт ($0.30)"]
    assert v["firstRow"] == ["Одоогийн дүрэм (C0)", "40", "40", "30", "12", "6", "8 / 1 / 2 / 1", "12/20 (60.0%)",
                             "+0.12 R", "+0.05 R", "3.40 R"]
    assert "6/10 (60.0%)" in text and "+0.31 R" in text and "1.25 R" in text
    # The table sits in a sideways scroll wrapper a keyboard can reach.
    assert v["wraps"] == [{"cls": "table-wrap quality-wrap", "role": "region", "tab": 0, "child": "TABLE",
                           "label": "C0 ба S1-ийн харьцуулалт, ажиглалт эхэлснээс хойш"}]
    # The callouts.
    assert "Нэг өдөрт хэдэн дохио үлдэв?C0 2.67 / өдөр · S1 0.93 / өдөр15 өдрийн дунджаар." in text
    assert ("Алгассан дохионоос хэд нь TP, хэд нь SL хүрэв?TP 6, SL 3, бусад 8 (оролтгүй 6 / нээлттэй 0 / хугацаа дууссан 1 / "
            "дараалал тодорхойгүй 1)") in text
    # Two probabilities, apart: the level-touch model is only pointed at; TP-first waits for the server's rate.
    assert "Бүсэд хүрэх магадлал: «Шууд самбар» дэлгэцийн «Зах зээлийн шинжилгээ» картын «Зорилт ба хүрэх магадлал» хэсэгт" in text
    assert "Оролт үүссэний дараа TP түрүүлж хүрэх магадлал: Өгөгдөл цуглуулж байна (9 / 100)" in text
    # Progress, excluded, evaluation not yet, the prereg's first 12 hex, the closing line.
    assert "37 / 100 хаагдсан S1" in text and v["bars"] == [[37, 100, "37 / 100 хаагдсан S1"]]
    assert ("Тооцоонд ороогүй: хоцорсон 3, дахин тооцсон 180, оношилгооны мөргүй 0, swing-ийн тоолол бүрэн бус 2, "
            "хоцорсон оролтын засвараас өмнөх 1.") in text
    assert "Урьдчилан бүртгэсэн үнэлгээХараахан хийгээгүй. 100 хаагдсан S1 цугласны дараа" in text
    assert "Урьдчилсан бүртгэл: 2026-12-10-s1-swing-first.md (docs/prereg) · SHA-256 0123456789ab… · босго 100 хаагдсан S1." in text
    assert SHA[:13] not in text  # only the first 12 hex
    assert text.endswith("Энэ нь баталгаа биш: симуляц, бодит арилжаа биш. 100 хаагдсан S1 цуглахаас өмнө дүгнэлт хийхгүй. "
                         "Шууд дүрэм (C0) өөрчлөгдөөгүй: S1 зарлагдахгүй, зөвхөн хэмжинэ.")
    # No pre-start block while the server gives null; nothing empty, nothing stale.
    assert "Эхлэхээс өмнөх" not in text and v["empties"] == [] and "Хуучирсан" not in text
    assert not re.search(r"[сС]игнал", text)
    assert got["same"] is True


def test_a_later_failure_or_wrong_shape_keeps_the_table_under_stale_in_node(tmp_path):
    got = run(tmp_path, "quality_stale.js", (
        f"  answers = [{json.dumps(answer())}, fail(503, 'journal_unavailable'), {{ label: 'simulation' }}];\n"
        "  await load(); out.first = view();\n"
        "  SERVER_NOW = NOW_S;\n"
        "  out.ok = await load(); out.stale = view();\n"
        "  out.shapeOk = await load(); out.shape = view(); out.kind = panels.quality.error && panels.quality.error.kind;\n"
    ))
    stale = got["stale"]
    assert got["ok"] is False and stale["stale"] is True and stale["tables"] == 1 and stale["rows"] == 3
    assert stale["text"].startswith("Хуучирсан · сүүлд амжилттай 23:40. Дохионы чанарыг шинэчилж чадсангүй, доорх нь өмнөх хариу. "
                                    "Дохионы журналын файлыг (data/signals.db) уншиж чадсангүй")
    assert stale["buttons"] == ["Дахин оролдох"] and "12/20 (60.0%)" in stale["text"] and "Хоосон" not in stale["text"]
    # A wrong shape later is a failure too: the earlier table stays, marked stale, with its reason.
    shape = got["shape"]
    assert got["shapeOk"] is False and got["kind"] == "shape" and shape["stale"] is True and shape["rows"] == 3
    assert "Серверийн хариуг уншиж чадсангүй." in shape["text"] and "12/20 (60.0%)" in shape["text"]


def wrong_shapes() -> dict[str, object]:
    def bad_win():
        body = answer()
        body["forward"]["c0"]["win"]["num"] = 13
        return body

    def bad_rate():
        body = answer()
        body["forward"]["s1"]["win"]["rate"] = None
        return body

    def bad_closed():
        body = answer()
        body["forward"]["skipped"]["closed"] = 99
        return body

    def no_cost_key():
        body = answer()
        del body["forward"]["c0"]["avg_net_r"]["0.60"]
        return body

    def no_evaluation_key():
        body = answer()
        del body["forward"]["evaluation"]
        return body

    def half_evaluation():
        body = answer()
        body["forward"]["evaluation"] = evaluation(True)
        del body["forward"]["evaluation"]["stress_0.60"]
        return body

    def bad_pre():
        body = answer(pre_start={"c0": stats(), "s1": stats(), "skipped": stats(), "days": 0, "per_day": {"c0": None, "s1": None}})
        return body  # no "rows"

    def no_excluded_key():
        body = answer()
        del body["excluded"]["pre_fix_late_fill"]
        return body

    return {
        "null": None, "list": [], "string": "ok", "label": answer(label="live"), "announced": answer(announced=None),
        "period": answer(period="7d"), "side": answer(side="BUY"), "started": answer(started_at="2026-12-10"),
        "definition": answer(definition__name="S2"), "k": answer(definition__k=None), "prereg_file": answer(prereg__file=""),
        "prereg_sha": answer(prereg__sha256=12), "min_closed": answer(prereg__min_closed_s1=0),
        "costs": answer(costs=[0.3, 0.9]), "forward": answer(forward=None), "negative": answer(forward__c0__tp=-1),
        "float_count": answer(forward__s1__selected=1.5), "win": bad_win(), "rate": bad_rate(), "closed": bad_closed(),
        "cost_key": no_cost_key(), "days": answer(forward__days=None), "per_day": answer(forward__per_day__c0="2.6"),
        "progress": answer(forward__progress__needed=0), "tp_first": answer(forward__tp_first__rate=1.4),
        "no_evaluation": no_evaluation_key(), "half_evaluation": half_evaluation(), "pre_start": bad_pre(),
        "excluded": no_excluded_key(), "breakdown": answer(breakdown=None),
    }


def test_every_wrong_shape_is_a_failure_never_drawn_as_data_in_node(tmp_path):
    cases = wrong_shapes()
    got = run(tmp_path, "quality_shapes.js", (
        f"  const cases = {json.dumps(cases)};\n"
        "  out.cases = {};\n"
        "  for (const name of Object.keys(cases)) {\n"
        "    panels.quality = job('quality'); answers = [cases[name]];\n"
        "    const ok = await load(); const v = view();\n"
        "    out.cases[name] = { ok: ok, data: panels.quality.data, kind: panels.quality.error && panels.quality.error.kind,\n"
        "      tables: v.tables, buttons: v.buttons, empty: v.text.indexOf('Хоосон') !== -1, text: v.text };\n"
        "  }\n"
    ))
    assert set(got["cases"]) == set(cases)
    for name, case in got["cases"].items():
        assert case["ok"] is False and case["data"] is None and case["kind"] == "shape", name
        assert case["tables"] == 0 and case["buttons"] == ["Дахин оролдох"] and case["empty"] is False, name
        assert case["text"].startswith("Дохионы чанарыг авч чадсангүй. Серверийн хариуг уншиж чадсангүй."), name


def test_an_answer_that_does_not_say_unannounced_is_refused_in_node(tmp_path):
    got = run(tmp_path, "quality_refused.js", (
        f"  answers = [{json.dumps(answer(announced=True))}, {json.dumps(answer())}, {json.dumps(answer(announced=True))}];\n"
        "  out.ok = await load(); out.refused = view();\n"
        "  await load(); out.drawn = view();\n"
        "  await load(); out.again = view();\n"
    ))
    refused = got["refused"]
    assert got["ok"] is True  # a readable answer: nothing to retry, but nothing of it is drawn
    assert refused["text"] == "Серверийн хариу S1-ийг «зарлагдахгүй» гэж заагаагүй тул харуулахгүй."
    assert refused["tables"] == 0 and "12/20" not in refused["text"] and "S1 —" not in refused["text"]
    assert got["drawn"]["tables"] == 1
    # A later answer that says announced: true replaces the drawn numbers with the refusal (never kept as stale data).
    assert got["again"]["text"] == refused["text"] and got["again"]["tables"] == 0 and got["again"]["stale"] is False


def test_empty_only_after_a_successful_zero_row_answer_and_the_pre_start_block_in_node(tmp_path):
    zero = answer(started_at=None)
    zero["forward"].update({"c0": stats(), "s1": stats(), "skipped": stats(), "days": 0, "per_day": {"c0": None, "s1": None},
                            "progress": {"n_closed_s1": 0, "needed": 100}, "tp_first": {"n": 0, "needed": 100, "rate": None}})
    zero["excluded"] = {"late": 0, "replay": 0, "no_diag": 0, "index_incomplete": 0, "pre_fix_late_fill": 0}
    with_pre = copy.deepcopy(zero)
    with_pre["pre_start"] = {"c0": stats(34, 34, 25, tp=9, sl=8, expired=1, no_entry=7, open_=0, ambiguous=1, r30=0.02, r60=-0.04, dd=4.1),
                             "s1": stats(34, 12, 9, tp=4, sl=3, expired=0, no_entry=3, open_=0, ambiguous=0, r30=0.18, r60=0.11, dd=1.5),
                             "skipped": stats(34, 22, 16, tp=5, sl=5, expired=1, no_entry=4, open_=0, ambiguous=1),
                             "days": 13, "per_day": {"c0": 2.615, "s1": 0.923}, "rows": 34}
    pre_empty = copy.deepcopy(zero)
    pre_empty["pre_start"] = {"c0": stats(), "s1": stats(), "skipped": stats(), "days": 0, "per_day": {"c0": None, "s1": None}, "rows": 0}
    got = run(tmp_path, "quality_empty.js", (
        f"  answers = [{json.dumps(zero)}, {json.dumps(with_pre)}, {json.dumps(pre_empty)}];\n"
        "  await load(); out.zero = view();\n"
        "  await load(); out.pre = view();\n"
        "  await load(); out.preEmpty = view();\n"
    ))
    z = got["zero"]
    assert z["empties"] == ["Хоосон: ажиглалт эхэлснээс хойш тоологдох зарласан дохио хараахан алга."]
    assert z["tables"] == 0 and "Нэг өдөрт хэдэн дохио үлдэв?" not in z["text"] and z["buttons"] == []
    assert "Ажиглалт хараахан эхлээгүй" in z["text"] and "0 / 100 хаагдсан S1" in z["text"]
    assert "Өгөгдөл цуглуулж байна (0 / 100)" in z["text"]
    pre = got["pre"]
    assert pre["tables"] == 1 and pre["rowNames"] == ["Одоогийн дүрэм (C0)", "Swing-ийн эхний дохио (S1)"]
    assert "Эхлэхээс өмнөх амьд дохио (тайлбар, баталгаа биш)" in pre["text"] and "9/18 (50.0%)" in pre["text"]
    # pre_start.rows is a subset of the announced rows (journal.split_samples sends live rows without diagnostics,
    # with s1 NULL or filled before the late-fill fix to «excluded»): the note says so and never reads as "all of them".
    assert ("Ажиглалт эхлэхээс өмнө танд зарласан дохионы зөвхөн нэг хэсэг: оношилгооны мөртэй, swing-ийн тоолол бүрэн, "
            "хоцорсон оролтын засвараас өмнөх биш 34 дохио, 13 өдөр (C0 2.62 / өдөр · S1 0.92 / өдөр).") in pre["text"]
    assert ("Бусад зарласан дохио дээрх «Тооцоонд ороогүй» мөрөнд (оношилгооны мөргүй, swing-ийн тоолол бүрэн бус, "
            "хоцорсон оролтын засвараас өмнөх) тоологдоно") in pre["text"]
    assert "Ажиглалт эхлэхээс өмнө танд зарласан 34 дохио" not in pre["text"]
    assert "үнэлгээнд орохгүй" in pre["text"] and pre["wraps"][0]["label"] == "C0 ба S1, ажиглалт эхлэхээс өмнөх амьд дохио"
    assert pre["empties"] == ["Хоосон: ажиглалт эхэлснээс хойш тоологдох зарласан дохио хараахан алга."]
    assert got["preEmpty"]["empties"][-1] == "Хоосон: эхлэхээс өмнөх, оношилгооны мөртэй ба swing-ийн тоолол бүрэн зарласан дохио алга."
    assert got["preEmpty"]["tables"] == 0


def test_under_one_day_the_per_day_callout_says_so_instead_of_a_dash_in_node(tmp_path):
    # The server gives per_day null while less than one day has elapsed since the start; the callout must not read
    # «— / өдөр … 0 өдрийн дунджаар».
    early = answer()
    early["forward"].update({"c0": stats(3, 3, 3, tp=1, sl=1, expired=0, no_entry=0, open_=1, ambiguous=0),
                             "s1": stats(3, 1, 1, tp=1, sl=0, expired=0, no_entry=0, open_=0, ambiguous=0),
                             "skipped": stats(3, 2, 2, tp=0, sl=1, expired=0, no_entry=0, open_=1, ambiguous=0),
                             "days": 0, "per_day": {"c0": None, "s1": None}})
    got = run(tmp_path, "quality_early.js", f"  answers = [{json.dumps(early)}];\n  await load(); out.early = view();\n")
    text = got["early"]["text"]
    assert "Нэг өдөрт хэдэн дохио үлдэв?" in text and "Нэг өдөр хараахан болоогүй" in text
    assert "C0 3, S1 1 дохио одоогоор." in text
    assert "/ өдөр" not in text.split("Нэг өдөрт хэдэн дохио үлдэв?")[1].split("Алгассан")[0]


def test_the_tp_first_rate_and_the_evaluation_are_shown_only_as_the_server_gives_them_in_node(tmp_path):
    rated = answer(forward__tp_first={"n": 104, "needed": 100, "rate": 0.62})
    passed = answer(forward__evaluation=evaluation(True), forward__progress={"n_closed_s1": 100, "needed": 100})
    failed = answer(forward__evaluation=evaluation(False))
    other_sha = answer(forward__evaluation=evaluation(False), prereg__sha256="f" * 64)
    no_sha = answer(prereg__sha256=None)
    got = run(tmp_path, "quality_eval.js", (
        f"  answers = [{json.dumps(rated)}, {json.dumps(passed)}, {json.dumps(failed)}, {json.dumps(other_sha)}, {json.dumps(no_sha)}];\n"
        "  for (const name of ['rated', 'passed', 'failed', 'otherSha', 'noSha']) { await load(); out[name] = view(); }\n"
    ))
    rated_text = got["rated"]["text"]
    assert "Оролт үүссэний дараа TP түрүүлж хүрэх магадлал: 62.0% (S1, TP / (TP + SL), n = 104; интервал тооцоогүй)" in rated_text
    assert "Өгөгдөл цуглуулж байна" not in rated_text
    text = got["passed"]["text"]
    assert "Нэг удаа тооцож хадгалсан: 2026.12.11 22:40 (Улаанбаатар)" in text and "зардал $0.30 · 41 өдөр · хаагдсан C0 290, S1 100." in text
    assert "C0, нэг арилжаанд: +0.04 R [−0.06 … +0.13]" in text and "S1, нэг арилжаанд: +0.21 R [+0.02 … +0.40]" in text
    assert "S1, C0-ийн нэг боломжид: +0.07 R [+0.01 … +0.14]" in text and "Ялгаа S1 − C0: +0.17 R [−0.03 … +0.37]" in text
    assert "Стресс ($0.60): C0 −0.05 R [−0.15 … +0.04] · S1 +0.12 R [−0.07 … +0.31]" in text
    assert "Дүн: урьдчилан бүртгэсэн дүрмээр тэнцсэн. Шууд дүрэм үүгээр өөрчлөгдөхгүй" in text and "100 / 100 хаагдсан S1" in text
    assert "s1.lo > 0" not in text  # the server's rule string is not English on the page; the rule is said in words
    assert "Дүн: урьдчилан бүртгэсэн дүрмээр тэнцээгүй." in got["failed"]["text"] and "Анхаар" not in got["failed"]["text"]
    assert "Анхаар: үнэлгээний үеийн бүртгэлийн SHA-256 (0123456789ab…) одоогийнхоос (ffffffffffff…) өөр." in got["otherSha"]["text"]
    assert "SHA-256 файл олдсонгүй" in got["noSha"]["text"]


def test_the_card_sits_full_width_on_research_and_is_fetched_only_while_that_screen_shows():
    section = TREE.by_id("research-quality")
    assert section["tag"] == "section" and TREE.screen_of("research-quality") == "research"
    assert TREE.screen_of("quality-body") == "research" and section in TREE.by_id("quality-body")["parents"]
    assert TREE.by_id("research-quality-title")["text"].strip() == "Дохионы чанар"
    assert section["attrs"]["aria-labelledby"] == "research-quality-title" and "card" in section["attrs"]["class"].split()
    # After .research-grid, not inside it: a direct child of the screen, so the card is full width.
    assert section["parents"][-1]["attrs"].get("id") == "screen-research"
    assert PAGE.index('class="research-grid"') < PAGE.index('id="research-quality"')
    assert "Ачаалж байна" in TREE.by_id("quality-body")["text"]
    block = PAGE[PAGE.index('<section id="research-quality"'):PAGE.index("</section>", PAGE.index('<section id="research-quality"'))]
    assert " style=" not in block and "<script" not in block
    # Fetched like E1: only while «Судалгаа» shows, on the panel schedule, through the shared job (sequence, 503 Retry-After).
    tick = js_part("panelTick")
    assert "if (wantsGrades() && panelDue(quality, PANEL_EVERY_MS.quality)) {" in tick
    assert "runPanelJob(quality, QUALITY_URL, takeQuality).then(function () {\n        safe(renderQuality);" in tick
    assert "const QUALITY_URL = '/api/quality?period=all&side=all';" in APP
    assert "quality: 120000" in js_part("PANEL_EVERY_MS")
    assert "safe(renderQuality);" in js_part("renderZoneParts") and "safe(renderQuality);" in js_part("initPanels")
    assert "throw new Error('quality: not the expected answer');" in js_part("qualityAnswer")


def test_s1_is_never_announced_and_the_card_writes_no_html_style_or_signal_word():
    for name in QUALITY_PARTS:
        body = js_part(name)
        for banned in ("innerHTML", "insertAdjacentHTML", ".style", "setAttribute('style'", "notify", "pushNotice", "beep(",
                       "document.title", "setTitle", "createSeriesMarkers", "setMarkers", "marker", "state.snap", "state.tick",
                       "card.side", "fetch(", "getJSON(", "EventSource", "localStorage", "writeStore"):
            assert banned not in body, (name, banned)
    assert not re.search(r"[сС]игнал", "".join(js_part(name) for name in QUALITY_PARTS))
    assert not re.search(r"[сС]игнал", PAGE[PAGE.index('<section id="research-quality"'):])
    # Nothing outside the card reads the quality answer: no card, notification, marker or title code mentions S1.
    for name in ("signalNotice", "renderSignal", "renderTitle"):
        if f"\n  function {name}(" in APP:
            body = js_part(name)
            assert "quality" not in body and "S1" not in body, name
    assert APP.count("panels.quality") == 3  # takeQuality, renderQuality and the request in panelTick only
    assert APP.count("QUALITY_URL") == 2  # its definition and the one request


def test_the_table_scrolls_sideways_inside_its_wrapper_on_a_375_px_phone():
    # The wrapper scrolls (.table-wrap: overflow auto, max-width 100%); the table keeps a readable width instead of
    # squeezing to 375 px, and the row names stay in view while the numbers scroll.
    wrap = CSS[CSS.index(".table-wrap {"):]
    wrap = wrap[:wrap.index("}")]
    assert "overflow: auto;" in wrap and "max-width: 100%;" in wrap
    table = CSS[CSS.index(".quality-table {"):]
    assert re.match(r"\.quality-table \{\n  min-width: \d+px;\n\}", table)
    sticky = CSS[CSS.index(".quality-table tbody th,\n.quality-table thead th:first-child {"):]
    sticky = sticky[:sticky.index("}")]
    assert "position: sticky;" in sticky and "left: 0;" in sticky and "background: var(--card);" in sticky
    # The card's text wraps: the body may shrink below its content, and the callouts fall to one column.
    body = CSS[CSS.index(".quality-body {"):]
    assert "min-width: 0;" in body[:body.index("}")]
    callouts = CSS[CSS.index(".quality-callouts {"):]
    assert "minmax(min(280px, 100%), 1fr)" in callouts[:callouts.index("}")]
    assert ".quality-body.is-stale .table-wrap" in CSS
    assert "wrap.setAttribute('role', 'region');" in js_part("qualityTable") and "wrap.tabIndex = 0;" in js_part("qualityTable")
