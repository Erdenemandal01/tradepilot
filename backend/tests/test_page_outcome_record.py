"""«Нэмэлт хэмжүүр» on «Дохионы түүх» and the «Нийцэл» line of the analysis card (2026-12-21, the honest live record).

Under the origin cards, GET /api/outcomes/record per origin, apart: the break-even win rate, the mean net R with an
approximate UTC-day block-bootstrap 95% interval (only from 10 UTC days), the runs known at each decision and the
one-position-at-a-time result, each with its n. The analysis card's live record gets one calibration line. These tests
run the real app.js functions in node over the page's stand-ins (test_page_text) with the journal's numbers of
2026-12-21 07:30 UTC as the spec states them, and check the page files.
"""

from __future__ import annotations

import copy
import json

from backend.tests.test_page_analysis import NOW_S, T0, analysis_script, answer
from backend.tests.test_page_text import APP, PAGE, TREE, history_script, js_part, js_parts, outcome_stats, run_node

RECORD_PARTS = (
    "RECORD_URL", "recordUrl", "RECORD_BE_REASONS", "RECORD_MEAN_REASONS", "RECORD_POSITIONS", "RECORD_SIDE_WORDS",
    "RECORD_HELD_WORDS", "recordIntervalOk", "recordBlockOk", "recordAnswer", "recordBreakEvenText", "recordZeroWords",
    "recordIntervalText", "recordShortInterval", "recordRunsText", "recordOneText", "recordSideText", "recordMethodText",
    "recordCard", "outRecordNodes", "renderOutRecord",
)  # fmt: skip


def break_even(n, win, loss, p_star, position, avg_win=1.3, avg_loss=1.0, reason=None):
    return {"n_closed": n, "win": win, "loss": loss, "breakeven": 0, "avg_win_r": avg_win if win else None,
            "avg_loss_r": avg_loss if loss else None, "avg_breakeven_r": None, "win_rate": win / n if n else None,
            "break_even_win_rate": p_star, "position": position, "reason": reason}


def interval(mean, n, days, lo=None, hi=None, reason=None):
    return {"mean": mean, "lo": lo, "hi": hi, "n": n, "days": days, "reason": reason}


def runs(count, closed, largest):
    return {"runs": count, "closed": closed, "largest": largest}


def side_block(stats, be, mean, run):
    return {"stats": stats, "break_even": be, "mean_net_r": mean, "runs": run}


EMPTY = side_block(outcome_stats(0, 0, 0, None, None, no_entry_share=None), break_even(0, 0, 0, None, None, reason="no_closed"),
                   interval(None, 0, 0, reason="no_closed"), runs(0, 0, None))

# Live, all time (spec 6.3): 102 rows, 100 closed (45 won, 55 lost), one open SELL holding the slot, one pending after it.
LIVE_BUY = side_block(outcome_stats(38, 38, 16, 16 / 38, -0.0423), break_even(38, 16, 22, 0.4392, "below"),
                      interval(-0.0423, 38, 8, reason="too_few_days"), runs(11, 38, 8))
LIVE_SELL = side_block(outcome_stats(64, 62, 29, 29 / 62, 0.0688, open=1, pending_entry=1), break_even(62, 29, 33, 0.4382, "above"),
                       interval(0.0688, 62, 11, -0.452, 0.673), runs(16, 62, 10))
LIVE = {
    **side_block(outcome_stats(102, 100, 45, 0.45, 0.0266, open=1, pending_entry=1),
                 break_even(100, 45, 55, 0.4386, "above", 1.3085, 1.0223), interval(0.0266, 100, 14, -0.3649, 0.4520), runs(27, 100, 10)),
    "one_at_a_time": {"taken": 37, "skipped": 64, "not_judged": 1,
                      "held_by": {"id": "r1-SELL-1797836400", "state": "open", "signal_time": 1797836400},
                      "stats": outcome_stats(37, 36, 16, 16 / 36, 0.0148, open=1), "mean_net_r": interval(0.0148, 36, 14, -0.357, 0.437)},
    "by_side": {"BUY": LIVE_BUY, "SELL": LIVE_SELL},
}
# Late: 12 rows, 6 closed, 1 won; its BUY side has no win.
LATE_BUY = side_block(outcome_stats(5, 3, 0, 0.0, -1.05, no_entry=2), break_even(3, 0, 3, None, None, reason="no_win"),
                      interval(-1.05, 3, 2, reason="too_few_days"), runs(2, 3, 2))
LATE_SELL = side_block(outcome_stats(7, 3, 1, 1 / 3, -0.21, no_entry=4), break_even(3, 1, 2, 0.4376, "below"),
                       interval(-0.21, 3, 2, reason="too_few_days"), runs(3, 3, 1))
LATE = {
    **side_block(outcome_stats(12, 6, 1, 1 / 6, -0.632, no_entry=6), break_even(6, 1, 5, 0.4376, "below"),
                 interval(-0.632, 6, 3, reason="too_few_days"), runs(5, 6, 2)),
    "one_at_a_time": {"taken": 11, "skipped": 1, "not_judged": 0, "held_by": None,
                      "stats": outcome_stats(11, 5, 1, 0.2, -0.554, no_entry=6), "mean_net_r": interval(-0.554, 5, 3, reason="too_few_days")},
    "by_side": {"BUY": LATE_BUY, "SELL": LATE_SELL},
}
# Replay: 391 rows, all closed, 178 won.
REPLAY_BUY = side_block(outcome_stats(200, 200, 90, 0.45, 0.02), break_even(200, 90, 110, 0.4405, "above"),
                        interval(0.02, 200, 21, -0.2, 0.25), runs(30, 200, 37))
REPLAY_SELL = side_block(outcome_stats(191, 191, 88, 88 / 191, 0.046), break_even(191, 88, 103, 0.4417, "above"),
                         interval(0.046, 191, 21, -0.19, 0.27), runs(27, 191, 28))
REPLAY = {
    **side_block(outcome_stats(391, 391, 178, 178 / 391, 0.0329), break_even(391, 178, 213, 0.4411, "above"),
                 interval(0.0329, 391, 21, -0.183, 0.240), runs(57, 391, 37)),
    "one_at_a_time": {"taken": 113, "skipped": 278, "not_judged": 0, "held_by": None,
                      "stats": outcome_stats(113, 113, 47, 47 / 113, -0.0624), "mean_net_r": interval(-0.0624, 113, 21, -0.252, 0.113)},
    "by_side": {"BUY": REPLAY_BUY, "SELL": REPLAY_SELL},
}
METHOD = {"interval": "utc_day_block_bootstrap", "confidence": 0.95, "resamples": 10000, "seed": 20261210, "min_days": 10,
          "run_rule": "known_at_decision_v1", "one_at_a_time_rule": "journal_outcomes_v1", "break_even_rule": "net_r_v1"}
BODY = {"label": "simulation", "cost": {"usd": 0.3, "label": "тооцоолсон зардал"},
        "period": {"name": "all", "start": None, "end": None, "utc_offset_hours": 8}, "side": "all",
        "feed": {"source": "binance", "symbol": "XAUUSDT", "timeframe": "M15"}, "computed_at": 1797850000, "method": METHOD,
        "by_origin": {"live": LIVE, "late": LATE, "replay": REPLAY}}


def buy_only(body):
    """The same journal under the BUY filter: each origin is its BUY side, every BUY row taken one at a time."""
    out = copy.deepcopy(body)
    out["side"] = "BUY"
    for origin, block in out["by_origin"].items():
        buy = block["by_side"]["BUY"]
        out["by_origin"][origin] = {**buy, "by_side": {"BUY": buy, "SELL": EMPTY},
                                    "one_at_a_time": {"taken": buy["stats"]["total"], "skipped": 0, "not_judged": 0, "held_by": None,
                                                      "stats": buy["stats"], "mean_net_r": buy["mean_net_r"]}}
    return out


def record_script() -> str:
    return history_script() + js_parts(*RECORD_PARTS) + (
        "const panels = { period: 'all', side: 'all', origin: 'all', outRecord: { name: 'outRecord', data: null, error: null,\n"
        "  okServer: null, viewKey: '' } };\n"
        "function cards() { return $('out-record').all(function (n) { return n.getAttribute('data-record-origin') !== null; }); }\n"
        "function view() { const host = $('out-record');\n"
        "  return { text: host.textContent, stale: host.classList.contains('is-stale'),\n"
        "    origins: cards().map(function (c) { return c.getAttribute('data-record-origin'); }),\n"
        "    lines: cards().map(function (c) { return c.children.slice(1).map(function (l) { return l.textContent; }); }),\n"
        "    sides: cards().map(function (c) { return c.children.filter(function (l) { return l.getAttribute('data-side') !== null; })\n"
        "      .map(function (l) { return [l.getAttribute('data-side'), l.className]; }); }),\n"
        "    buttons: host.all(function (n) { return n.tagName === 'BUTTON'; }).map(function (b) { return b.textContent; }),\n"
        "    heads: host.all(function (n) { return n.tagName === 'H3'; }).map(function (h) { return h.textContent; }) }; }\n"
        "function draw(data, o) { const job = panels.outRecord; o = o || {};\n"
        "  panels.period = o.period || 'all'; panels.side = o.side || 'all'; panels.origin = o.origin || 'all';\n"
        "  job.data = data; job.error = o.error || null; job.okServer = data ? NOW_S - 600 : null; job.viewKey = '';\n"
        "  renderOutRecord(); return view(); }\n"
    )


def test_the_record_block_sits_right_under_the_cards_with_its_help_and_says_dohio():
    assert TREE.screen_of("out-record") == "history"
    lines = PAGE.splitlines()
    at = next(i for i, line in enumerate(lines) if line.startswith('<div id="out-stats"'))
    assert lines[at + 1] == '<div id="out-record" class="out-stats out-record"><div class="empty">Ачаалж байна</div></div>'
    assert lines[at + 2] == '<details id="out-help" class="help-details">'
    help_text = TREE.by_id("out-help")["text"]
    terms = ["Хаагдсан", "Тэнцэх win rate", "95% интервал", "Цуврал", "Нэг удаад нэг позиц", "Оролтгүй дууссан"]
    assert [help_text.index(term + ":") for term in terms] == sorted(help_text.index(term + ":") for term in terms)
    for words in ("нийт дүн тэг гарах win rate", "UTC өдрөөр бүлэглэж", "урьдчилан бүртгэсэн шалгалт биш",
                  "Цувралыг шийдэгдэх үед журналд байсан мөрөөр тогтоох тул дараа нь өөрчлөгдөхгүй",
                  "«Дараалсан N дахь» нь серверийн өөрийн тоолуур", "Шүүлтүүрийн эхлэлээс өмнө нээгдсэн позицыг тооцохгүй"):
        assert words in help_text, words
    # The cards' own note points to the record for an interval (and still says the cards carry none).
    assert ("эдгээр картад 95% интервал тооцоогүй (дундаж цэвэр R-ийнхийг доорх «Нэмэлт хэмжүүр»-ээс харна): n цөөн бол хувь азаар"
            " их хэлбэлзэнэ") in js_part("outStatsNodes")
    record_code = js_parts(*RECORD_PARTS)
    assert "сигнал" not in (record_code + PAGE).casefold() and "innerHTML" not in record_code


def test_the_record_is_asked_for_with_the_filter_on_its_screen_and_redrawn_with_the_filter_and_the_zone(tmp_path):
    tick = js_part("panelTick")
    assert ("if (outShown && state.source.name && (rec.key !== recKey || (!rec.busy && panelDue(rec, PANEL_EVERY_MS.outRecord)))) {"
            in tick)
    assert "const recKey = panels.period + '|' + panels.side;" in tick and "runPanelJob(rec, recordUrl(period, side)," in tick
    assert "const answer = recordAnswer(body, period, side);" in tick and "safe(renderOutRecord);" in tick
    every = js_part("PANEL_EVERY_MS")
    assert "outRecord: 60000," in every and "ledgerNow: 60000, ledger: 120000, levelrec: 300000," in every
    assert "safe(renderOutRecord);" in js_part("renderZoneParts")
    choose = js_part("chooseOutFilter")
    assert choose.index("const recordGone = period !== panels.period || side !== panels.side;") < choose.index("panels.period = period;")
    for line in ("rec.data = null;", "rec.error = null;", "rec.retryAt = 0;", "rec.viewKey = '';"):
        assert line in choose, line
    assert choose.index("safe(renderOutRecord);") < choose.index("safe(panelTick);")
    assert "outRecord: { data: null, at: 0, busy: false, fail: 0, seq: 0, error: null, retryAt: 0, okServer: null, viewKey: '', key: '' }," in APP
    script = js_parts("RECORD_URL", "recordUrl") + "process.stdout.write(JSON.stringify([recordUrl('7d', 'BUY'), recordUrl('all', 'all')]));\n"
    assert run_node(tmp_path, "record_url.js", script) == ["/api/outcomes/record?period=7d&side=BUY", "/api/outcomes/record?period=all&side=all"]


def test_an_answer_is_drawn_only_when_every_block_adds_up_with_its_own_n_in_node(tmp_path):
    def changed(edit):
        body = copy.deepcopy(BODY)
        edit(body)
        return body

    def drop_late(b):
        del b["by_origin"]["late"]

    cases = {
        "good": BODY,
        "buy": buy_only(BODY),
        "other_feed": changed(lambda b: b["feed"].update(symbol="PAXGUSDT")),
        "other_period": changed(lambda b: b["period"].update(name="7d")),
        "other_side": changed(lambda b: b.update(side="SELL")),
        "not_simulation": changed(lambda b: b.update(label="live")),
        "seed_text": changed(lambda b: b["method"].update(seed="20261210")),
        "other_confidence": changed(lambda b: b["method"].update(confidence=0.9)),
        "missing_block": changed(drop_late),
        "total_not_adding_up": changed(lambda b: b["by_origin"]["live"]["one_at_a_time"].update(skipped=65)),
        "sides_not_adding_up": changed(lambda b: b["by_origin"]["replay"]["by_side"]["BUY"]["stats"].update(total=201)),
        "lo_over_hi": changed(lambda b: b["by_origin"]["live"]["mean_net_r"].update(lo=0.5, hi=0.4)),
        "bounds_with_too_few_days": changed(lambda b: b["by_origin"]["late"]["mean_net_r"].update(lo=-1.0, hi=0.2)),
        "interval_other_n": changed(lambda b: b["by_origin"]["live"]["mean_net_r"].update(n=99)),
        "reason_with_a_number": changed(lambda b: b["by_origin"]["late"]["by_side"]["BUY"]["break_even"].update(break_even_win_rate=0.4)),
        "reason_not_the_counts": changed(lambda b: b["by_origin"]["live"]["break_even"].update(reason="no_loss")),
        "break_even_other_n": changed(lambda b: b["by_origin"]["live"]["break_even"].update(n_closed=101)),
        "held_by_null_with_not_judged": changed(lambda b: b["by_origin"]["live"]["one_at_a_time"].update(held_by=None)),
        "runs_over_closed": changed(lambda b: b["by_origin"]["replay"]["runs"].update(runs=392)),
        "largest_without_runs": changed(lambda b: b["by_origin"]["live"]["by_side"]["BUY"]["runs"].update(runs=0)),
        "serial_stats_not_taken": changed(lambda b: b["by_origin"]["replay"]["one_at_a_time"]["stats"].update(total=112)),
        "null": None,
    }
    buy = buy_only(BODY)
    buy["by_origin"]["live"]["by_side"]["SELL"] = LIVE_SELL  # a SELL row under the BUY filter
    script = record_script() + (
        f"const cases = {json.dumps(cases)};\nconst sellUnderBuy = {json.dumps(buy)};\n"
        "const out = {};\n"
        "for (const name of Object.keys(cases)) {\n"
        "  try { recordAnswer(cases[name], 'all', name === 'buy' ? 'BUY' : 'all'); out[name] = 'ok'; }\n"
        "  catch (e) { out[name] = e.message; }\n"
        "}\n"
        "try { recordAnswer(sellUnderBuy, 'all', 'BUY'); out.sellUnderBuy = 'ok'; } catch (e) { out.sellUnderBuy = e.message; }\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "record_shape.js", script)
    assert got.pop("good") == got.pop("buy") == "ok"
    assert got.pop("other_feed") == "record: another feed"
    assert set(got.values()) == {"record: not the expected answer"}, got  # a failure (shown as one), never drawn


def test_the_cards_say_the_servers_numbers_with_their_n_in_words_in_node(tmp_path):
    no_win = copy.deepcopy(BODY)
    no_win["by_origin"]["late"] = {**copy.deepcopy(LATE_BUY), "by_side": {"BUY": LATE_BUY, "SELL": EMPTY},
                                   "one_at_a_time": {"taken": 4, "skipped": 0, "not_judged": 1,
                                                     "held_by": {"id": "r1-BUY-1", "state": "pending_entry", "signal_time": 1},
                                                     "stats": outcome_stats(4, 3, 0, 0.0, -1.05, no_entry=1),
                                                     "mean_net_r": interval(-1.05, 3, 2, reason="too_few_days")}}
    no_win["by_origin"]["late"]["stats"] = {**LATE_BUY["stats"]}
    script = record_script() + (
        f"const body = {json.dumps(BODY)};\nconst buy = {json.dumps(buy_only(BODY))};\nconst noWin = {json.dumps(no_win)};\n"
        "recordAnswer(body, 'all', 'all'); recordAnswer(buy, 'all', 'BUY'); recordAnswer(noWin, 'all', 'all');\n"
        "process.stdout.write(JSON.stringify({ all: draw(body), announced: draw(body, { origin: 'announced' }),\n"
        "  buy: draw(buy, { side: 'BUY' }), noWin: draw(noWin) }));\n"
    )
    got = run_node(tmp_path, "record_cards.js", script)
    live = [
        "Тэнцэх win rate 43.9% (ашигтай арилжаа дунджаар +1.31 R, алдагдалтай нь −1.02 R; n = 100 хаагдсан) · бодит win rate 45.0% нь"
        " үүнээс дээш",
        "Дундаж цэвэр R +0.03 (n = 100), 95% интервал −0.36 … +0.45 R (UTC өдрөөр бүлэглэсэн bootstrap, 14 өдөр): 0-ийг агуулж байна,"
        " ашигтай эсэх нь тодорхойгүй",
        "Цуврал: 100 хаагдсан дохио 27 цувралд (цувралд дунджаар 3.7 дохио, хамгийн урт нь 10)",
        "Нэг удаад нэг позиц: авсан 37 · алгассан 64 · шүүгээгүй 1 · хаагдсан 36 (ашигтай 16 · алдагдалтай 20) · win rate 44.4% · дундаж"
        " цэвэр R +0.01 (n = 36), 95% интервал −0.36 … +0.44 R (14 өдөр) · сүүлд авсан дохио нээлттэй: түүнээс хойших дохиог хараахан"
        " шүүгээгүй",
        "BUY (38 хаагдсан): тэнцэх win rate 43.9%, бодит 42.1% (доош) · дундаж цэвэр R −0.04, 95% интервал тооцоогүй: 8 өдөр, 10"
        " хэрэгтэй · 11 цуврал",
        "SELL (62 хаагдсан): тэнцэх win rate 43.8%, бодит 46.8% (дээш) · дундаж цэвэр R +0.07, 95% интервал −0.45 … +0.67 R (11 өдөр)"
        " · 16 цуврал",
    ]
    a = got["all"]
    assert a["origins"] == ["live", "replay", "late"] and a["lines"][0] == live and a["heads"] == ["Нэмэлт хэмжүүр"]
    assert a["sides"][0] == [["BUY", "origin-card-line record-side"], ["SELL", "origin-card-line record-side"]]
    replay, late = a["lines"][1], a["lines"][2]
    assert replay[1].endswith("95% интервал −0.18 … +0.24 R (UTC өдрөөр бүлэглэсэн bootstrap, 21 өдөр): 0-ийг агуулж байна, ашигтай"
                              " эсэх нь тодорхойгүй")
    assert replay[3] == ("Нэг удаад нэг позиц: авсан 113 · алгассан 278 · хаагдсан 113 (ашигтай 47 · алдагдалтай 66) · win rate 41.6% ·"
                         " дундаж цэвэр R −0.06 (n = 113), 95% интервал −0.25 … +0.11 R (21 өдөр)")  # nothing held: no held words
    assert late[0] == ("Тэнцэх win rate 43.8% (ашигтай арилжаа дунджаар +1.30 R, алдагдалтай нь −1.00 R; n = 6 хаагдсан) · бодит win"
                       " rate 16.7% нь үүнээс доош")
    assert late[1] == "Дундаж цэвэр R −0.63 (n = 6), 95% интервал тооцоогүй: 3 өдөр, 10 хэрэгтэй"
    assert late[4] == ("BUY (3 хаагдсан): тэнцэх win rate тооцох боломжгүй (ашигтай арилжаа алга) · дундаж цэвэр R −1.05, 95% интервал"
                       " тооцоогүй: 2 өдөр, 10 хэрэгтэй · 2 цуврал")
    method = ("Гарал бүрийг тусад нь, дээрх шүүлтүүрээр (хугацаа, чиглэл) тооцсон; нэг нийлбэр гаргахгүй. 95% интервал: хаагдсан"
              " арилжааг UTC өдрөөр бүлэглэж 10,000 удаа дахин сонгосон bootstrap (seed 20261210, S1-ийн үнэлгээтэй ижил арга); өдрийн"
              " тоо 10 хүрэхгүй бол өгөхгүй. Интервал ойролцоо (өдөр цөөн үед нарийн гарах хандлагатай) бөгөөд урьдчилан бүртгэсэн"
              " шалгалт биш: олон шүүлтүүр, гарал, чиглэлийн аль нэгэнд 0-ээс дээш гарах нь санамсаргүй тохиолдож болно. Цуврал, нэг"
              " удаад нэг позицын дүрмийг «Энэ юу гэсэн үг вэ?»-оос үзнэ үү.")
    assert a["text"].endswith(method) and "сигнал" not in a["text"]
    # «Зөвхөн зарласан»: the announced signals only; a side filter: that side's line only.
    assert got["announced"]["origins"] == ["live"] and got["announced"]["lines"][0] == live
    b = got["buy"]
    assert b["sides"] == [[["BUY", "origin-card-line record-side"]]] * 3 and b["lines"][0][4] == live[4]
    assert b["lines"][0][3] == ("Нэг удаад нэг позиц: авсан 38 · алгассан 0 · хаагдсан 38 (ашигтай 16 · алдагдалтай 22) · win rate"
                                " 42.1% · дундаж цэвэр R −0.04 (n = 38), 95% интервал тооцоогүй: 8 өдөр, 10 хэрэгтэй")
    # No win in an origin, and a pending row holding the slot with a row behind it.
    w = got["noWin"]["lines"][2]
    assert w[0] == "Тэнцэх win rate: тооцох боломжгүй, ашигтай арилжаа алга (n = 3 хаагдсан)"
    assert w[3].endswith("· сүүлд авсан дохио орохыг хүлээж буй: түүнээс хойших дохиог хараахан шүүгээгүй")
    assert w[5] == "SELL: дохио алга"


def test_loading_error_stale_and_another_filters_answer_are_never_shown_as_numbers_in_node(tmp_path):
    failure = {"kind": "http", "status": 503, "code": "journal_unavailable"}
    script = record_script() + (
        f"const body = {json.dumps(BODY)};\nconst failure = {json.dumps(failure)};\n"
        "process.stdout.write(JSON.stringify({ loading: draw(null), failed: draw(null, { error: failure }),\n"
        "  stale: draw(body, { error: failure }), otherPeriod: draw(body, { period: '7d' }),\n"
        "  otherSide: draw(body, { side: 'SELL', error: failure }), fresh: draw(body) }));\n"
    )
    got = run_node(tmp_path, "record_states.js", script)
    assert got["loading"]["text"] == "Ачаалж байна" and got["loading"]["origins"] == [] and not got["loading"]["stale"]
    f = got["failed"]
    assert f["text"].startswith("Нэмэлт хэмжүүрийг авч чадсангүй. Дохионы журналын файлыг (data/signals.db) уншиж чадсангүй")
    assert f["buttons"] == ["Дахин оролдох"] and f["origins"] == []
    s = got["stale"]
    assert s["text"].startswith("Хуучирсан · сүүлд амжилттай 23:40. Нэмэлт хэмжүүрийг шинэчилж чадсангүй; доорх нь өмнөх хариу.")
    assert s["stale"] and s["buttons"] == ["Дахин оролдох"] and s["origins"] == ["live", "replay", "late"]
    # Another period's or side's answer is never drawn under these buttons: loading, or the failure in words.
    assert got["otherPeriod"]["text"] == "Ачаалж байна" and got["otherPeriod"]["origins"] == []
    assert got["otherSide"]["text"].startswith("Нэмэлт хэмжүүрийг авч чадсангүй.") and got["otherSide"]["origins"] == []
    assert not got["fresh"]["stale"] and got["fresh"]["buttons"] == []
    # No new retry literal: «Дахин оролдох» comes from panelErrorNode / staleNode.
    assert "'Дахин оролдох'" not in js_parts(*RECORD_PARTS)


CALIBRATION_1H = {"settled": 434, "hits": 158, "brier": 0.1544, "scored": 434, "pending": 3, "excluded": 0, "since": T0,
                  "model_trained_at": NOW_S - 86400, "other_models": 0, "brier_reference": None, "skill": None, "skill_lo": None,
                  "skill_hi": None, "weeks": 3, "verdict": None, "min_weeks": 8, "min_scored": 2000, "scored_hits": 158,
                  "closes": 217, "mean_prob": 0.408, "reached_share": 0.364, "calibration_gap": -0.044, "gap_lo": None,
                  "gap_hi": None}


def test_the_analysis_card_says_how_well_the_shown_percentages_matched_in_node(tmp_path):
    eight = {**CALIBRATION_1H, "weeks": 9, "mean_prob": 0.631, "reached_share": 0.677, "calibration_gap": 0.046, "gap_lo": -0.012,
             "gap_hi": 0.103}
    even = {**CALIBRATION_1H, "calibration_gap": 0.0004, "closes": 0}
    absent = {k: v for k, v in CALIBRATION_1H.items()
              if k not in ("scored_hits", "closes", "mean_prob", "reached_share", "calibration_gap", "gap_lo", "gap_hi")}
    unscored = {**CALIBRATION_1H, "scored": 0}
    script = analysis_script() + js_parts("fmtPct") + (
        "function calibration(record, win) {\n"
        f"  const body = {json.dumps(answer())};\n"
        "  body.live_record = { '30m': record, '1h': record, '4h': record }; body.window = win;\n"
        "  analysisJob.window = win; analysisJob.data = analysisAnswer(body, win);\n"
        "  analysisJob.viewKey = ''; analysisJob.targetsKey = ''; renderAnalysis();\n"
        "  const lines = $('analysis-targets').all(function (n) { return n.className === 'analysis-record analysis-calibration'; });\n"
        "  return { lines: lines.map(function (n) { return n.textContent; }), targets: view().targets }; }\n"
        f"process.stdout.write(JSON.stringify({{ h1: calibration({json.dumps(CALIBRATION_1H)}, '1h'),\n"
        f"  h4: calibration({json.dumps(eight)}, '4h'), even: calibration({json.dumps(even)}, '1h'),\n"
        f"  absent: calibration({json.dumps(absent)}, '1h'), unscored: calibration({json.dumps(unscored)}, '1h') }}));\n"
    )
    got = run_node(tmp_path, "calibration.js", script)
    line = ("Нийцэл: дунджаар 40.8% гэж харуулсан, үүнээс 36.4% нь хүрсэн (4.4 нэгж хувиар бага; n = 434 магадлалтай зорилт, 217 M15"
            " хаалт) · зөрүүгийн интервал тооцоогүй: 8 долоо хоногоос өмнө өгөхгүй.")
    assert got["h1"]["lines"] == [line]
    text = got["h1"]["targets"]
    assert text.index("Шууд бүртгэл (энэ сервер") < text.index(line) < text.index("Дүгнэлт хараахан хийхгүй")  # before the verdict
    assert got["h4"]["lines"] == [
        "Нийцэл: дунджаар 63.1% гэж харуулсан, үүнээс 67.7% нь хүрсэн (4.6 нэгж хувиар их; n = 434 магадлалтай зорилт, 217 M15 хаалт)"
        " · зөрүүгийн 95% (ойролцоо, долоо хоногоор): −1.2…+10.3 нэгж хувь."]
    assert got["even"]["lines"] == [
        "Нийцэл: дунджаар 40.8% гэж харуулсан, үүнээс 36.4% нь хүрсэн (зөрүүгүй; n = 434 магадлалтай зорилт) · зөрүүгийн интервал"
        " тооцоогүй: 8 долоо хоногоос өмнө өгөхгүй."]
    # An older server sends no calibration, and nothing scored gives none: no line, never a made-up one.
    assert got["absent"]["lines"] == [] and got["unscored"]["lines"] == []
    assert "Нийцэл" not in got["absent"]["targets"]
