"""Checks on the real page files for the dashboard fixes of 2026-11-24 (the outside audit, stage 1).

The behaviour itself was checked in a browser on a scratch copy of the server (503, timeouts and late
answers simulated per panel); these tests keep the wiring and the words from slipping back.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from backend.tests import conftest

ROOT = Path(__file__).resolve().parents[2]
APP = (ROOT / "frontend" / "static" / "app.js").read_text(encoding="utf-8")
PAGE = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")


def find_node() -> str:
    """The node program. Without it the test skips, or fails when TRADEPILOT_REQUIRE_NODE=1 was set for the run."""
    node = shutil.which("node")
    if node is None:
        if conftest.NODE_REQUIRED:
            pytest.fail(
                "node is not installed, and TRADEPILOT_REQUIRE_NODE=1 says the node tests must run", pytrace=False
            )
        pytest.skip("node is not installed")
    return node


def test_app_js_parses():
    node = find_node()
    result = subprocess.run([node, "--check", str(ROOT / "frontend" / "static" / "app.js")], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_panel_requests_carry_sequence_numbers_and_an_error_line_with_a_retry_button():
    assert "const seq = job.seq + 1;" in APP and "if (seq !== job.seq) {" in APP  # a late answer is dropped
    assert "'Дахин оролдох'" in APP and "panelErrorNode(out," in APP and "panelErrorNode(swing," in APP
    assert "panelErrorNode(bt," in APP and "'Сүүлийн уншилтуудыг авч чадсангүй.'" in APP  # the MT5 list too
    # Loading and error are different words.
    assert "el('div', 'empty', 'Ачаалж байна')" in APP and "'Дохионы үр дүнг авч чадсангүй.'" in APP


def test_the_outcomes_panel_has_the_origin_filter_and_badges_defaulting_to_announced():
    assert 'id="out-origin"' in PAGE and 'data-origin="announced" aria-pressed="true"' in PAGE
    assert "storedChoice(STORE.outOrigin, ORIGINS, 'announced')" in APP
    for word in ("'Зарласан'", "'Хоцорсон'", "'Дахин тооцсон'"):
        assert word in APP


def test_the_tabs_follow_the_aria_keyboard_pattern():
    for key in ("'ArrowRight'", "'ArrowLeft'", "'Home'", "'End'"):
        assert key in APP
    assert "next = 0;" in APP and "next = count - 1;" in APP


def test_the_swing_view_can_say_it_is_stale():
    assert "'Хуучирсан'" in APP and "SWING_STALE_AFTER = 2 * 900" in APP


def test_the_mt5_check_shows_the_servers_reason_in_mongolian():
    for code in ("'no_bid_ask'", "'quote_too_old'", "'no_quote'"):
        assert code in APP


def test_no_text_says_the_backtest_was_not_done():
    for path in [*(ROOT / "backend" / "app").rglob("*.py"), ROOT / "frontend" / "index.html", ROOT / "frontend" / "static" / "app.js"]:
        text = path.read_text(encoding="utf-8")
        assert "backtest хийгдээгүй" not in text, path


def test_server_strings_never_reach_inner_html():
    assert not re.search(r"\.(innerHTML|outerHTML)\s*=|insertAdjacentHTML", APP)


def test_the_page_shows_the_servers_grade_and_never_makes_one():
    # Phase 8: every grade on the page is the server's stored value; no "B" is assumed anywhere.
    assert "grade === 'B'" not in APP and "rules.digest === 'none'" not in APP
    assert "function gradeChip(card)" in APP and "gradeCell(row)" in APP
    assert APP.count("gradeCell(row)") >= 2  # the signal log and the outcomes table
    for word in ("'Алтанд эерэг'", "'Алтанд сөрөг'", "'Алтанд саармаг'", "'Эх сурвалж'", "'Эрсдэл'",
                 "'AI оролтод байгаагүй эх сурвалж нэрлэсэн тул нэгтгэлийг хүлээж аваагүй'",
                 "'AI зөвхөн зэрэглэл өгнө: дохионы чиглэл, түвшинг өөрчлөхгүй.'", "no_key: 'түлхүүр тохируулаагүй'",
                 "'AI нэгтгэл унтраалттай'", "no_digest: 'AI нэгтгэл байхгүй'", "expired: 'хугацаа нь дууссан'",
                 "agrees: 'мэдээ дохиотой нэг чиглэлтэй'", "against: 'мэдээ дохионы эсрэг'",
                 # 2026-12-04 review: no internal phase names in visible text; a legacy grade says it in words.
                 "'зэрэглэл эхлэхээс өмнөх'"):
        assert word in APP, word
    assert "Phase 8-аас өмнөх" not in APP
    # The tooltip is «<stored letter>: <stored reason in words>».
    assert "return letter + ': ' + (words || 'шалтгаан тодорхойгүй');" in APP
    # The digest's source links: https on its own short allow-list, opened without the opener.
    assert "const DIGEST_LINK_HOSTS = ['federalreserve.gov', 'bls.gov', 'bea.gov', 'tradingeconomics.com'];" in APP
    start = APP.index("function digestSources(")
    part = APP[start:APP.index("function digestNode(", start)]
    assert "newsLink(s.link, DIGEST_LINK_HOSTS)" in part and "a.rel = 'noopener noreferrer'" in part
    # The browser notification carries the stored grade and its reason.
    notice = APP[APP.index("function signalNotice("):]
    notice = notice[:notice.index("\n  }\n")]
    assert "gradeLetter(row)" in notice and "'Зэрэглэл ' + (grade || DASH)" in notice


def test_the_outcomes_panel_shows_the_servers_split_by_grade():
    # /api/outcomes has no grade filter: the panel shows /api/stats "by_grade", measured from Phase 8 on.
    assert "runPanelJob(grades, '/api/stats', takeGrades)" in APP and "panelErrorNode(job, 'Зэрэглэлийн статистикийг авч чадсангүй.')" in APP
    assert "'Зэрэглэлийг зөвхөн одооноос хэмжинэ'" in APP and 'id="out-grades"' in PAGE


def test_the_news_panels_are_fed_by_api_news_and_name_the_mode():
    # One answer of /api/news feeds the tile, the calendar card, the banner and the digest card.
    assert "runPanelJob(news, '/api/news', takeNews)" in APP and "NEWS_EVERY_MS = 60000" in APP
    # 2026-12-04: one term on the page, «дохио» as in the owner's UI map (never «сигнал»).
    for word in ("'Ажиглалтын горим: дохиог хаахгүй, зөвхөн тэмдэглэнэ.'", "'Шинэ дохио түр хаагдсан'",
                 "'Мэдээний цонх эхэлтэл '", "'Мэдээний цонх идэвхтэй ('", "'AI загварын API түлхүүр тохируулаагүй тул хүсэлт илгээхгүй.'",
                 "'CSV туршилтын өгөгдөл'", "'Trading Economics'", "panelErrorNode(news,"):
        assert word in APP, word
    for node in ('id="news-banner"', 'id="news-tile"', 'id="news-list"', 'id="digest-body"', 'data-currency="usd" aria-pressed="true"'):
        assert node in PAGE, node
    # The old hard-coded placeholders are gone.
    assert "Календарь хараахан холбогдоогүй" not in PAGE and "AI нэгтгэл хараахан байхгүй (8-р шат)" not in PAGE


def test_the_banner_falls_back_to_the_snapshot_summary_while_api_news_has_no_answer():
    assert "function snapNewsBanner(now)" in APP and "const fallback = snapNewsBanner(now);" in APP
    assert "state.snap && state.snap.news" in APP
    # The fallback has no per-event windows; the banner's key holds them, so the answer redraws it.
    assert "e.window ? [e.window.start, e.window.end] : null" in APP


def test_the_chart_attribution_is_the_pages_own_plain_link():
    # The library's logo put the page's host name into its link; the page draws the notice itself.
    assert "attributionLogo: false" in APP and "attributionLogo: true" not in APP
    assert re.search(
        r'<p class="chart-attr"><a href="https://www\.tradingview\.com/" target="_blank" rel="noopener noreferrer"[^>]*>'
        r"График: TradingView Lightweight Charts™</a></p>",
        PAGE,
    )


def test_news_source_links_are_https_on_an_allow_list_and_open_without_opener():
    assert "parsed.protocol !== 'https:'" in APP and "NEWS_LINK_HOSTS" in APP
    assert "a.rel = 'noopener noreferrer';" in APP


def test_the_swing_tab_speaks_plain_words_and_warns_on_a_conflict():
    # 2026-11-25: the owner did not understand «Хүчингүй болох»; the tab now says it in sentences.
    for word in ("'Том зураг (1 цагийн график):'", "'Ойрын хөдөлгөөн (15 минутын график): '", "'⚠ Хоёр нь зөрж байна: итгэл бага.'",
                 "'Хоёр нь нэг чиглэлтэй.'", "'-аас доош хаагдвал уналт батлагдана.'", "'-аас дээш хаагдвал өсөлт батлагдана.'",
                 "'-аас дээш гарвал «буурна» гэсэн таамаг хүчингүй (буруу) болно.'",
                 "'-аас доош орвол «өснө» гэсэн таамаг хүчингүй (буруу) болно.'",
                 "el('details', 'swing-details')", "el('summary', null, 'Дэлгэрэнгүй')", "SWING_EVENTS_SHOWN = 3"):
        assert word in APP, word
    # Each M15 level and kind once, newest first.
    assert "const key = e.kind + '|' + e.dir + '|' + e.level.toFixed(2);" in APP
    # The M15 heading states only as many events as it lists (none, one or up to three).
    assert "const shown = Math.min(events.length, SWING_EVENTS_SHOWN);" in APP
    assert "for (const e of events.slice(0, shown))" in APP and "if (raw > shown)" in APP
    assert "'15 минутын график: сүүлийн ' + SWING_EVENTS_SHOWN" not in APP
    assert "'Туршилтын'" in PAGE or ">Туршилтын<" in PAGE
    assert "Энэ харагдац дохиог үүсгэхгүй, өөрчлөхгүй, хаахгүй." in PAGE  # «дохио», as on the whole page
    assert 'id="swing-lines"' in PAGE and "Батлах / хүчингүй болох түвшинг" not in PAGE + APP


def test_the_outcomes_panel_explains_its_words_and_shows_the_e1_block():
    assert '<details id="out-help" class="help-details">' in PAGE and "<summary>Энэ юу гэсэн үг вэ?</summary>" in PAGE
    for word in ("<strong>Симуляц</strong>", "<strong>R</strong>: SL-д хүрвэл алдах хэмжээ = 1R; +0.10 R гэдэг нь тэр алдагдлын 10%-тай тэнцэх ашиг",
                 "<strong>Win rate</strong>", "<strong>Жишиг түвшний хүрэлт</strong>",
                 # 2026-12-04: a replay row may have been announced by an earlier run (journal.py, docs/WEB.md), so the
                 # help and the column title say what the badge says, not «never sent» (the inspection's finding).
                 "«Дахин тооцсон» = сервер асахад түүхээс дахин тооцсон: энэ удаа зарлаагүй, өмнөх ажиллалтад зарлагдсан байж магадгүй"):
        assert word in PAGE, word
    assert "хэзээ ч илгээгдээгүй" not in PAGE and "танд илгээгдээгүй" not in PAGE
    # «Тодорхойгүй»: a re-check is promised only for the reasons the journal tries again.
    from backend.app import journal
    from backend.app.core import simulate as sim

    help_item = PAGE[PAGE.index("<li><strong>Тодорхойгүй</strong>"):]
    help_item = help_item[:help_item.index("</li>")]
    assert "дараа дахин шалгана" in help_item and "тодорхойгүй хэвээр үлдэнэ" in help_item
    assert set(journal.RETRY_REASONS) == {sim.NO_FINE_DATA, sim.FINE_INCOMPLETE, sim.MISSING_CANDLES}
    table = APP[APP.index("const UNCERTAIN_WHY = {"):]
    table = table[:table.index("};")]
    for reason in (sim.NO_FINE_DATA, sim.FINE_INCOMPLETE, sim.MISSING_CANDLES, sim.FINE_TIE, sim.FINE_MISMATCH):
        line = next(x for x in table.splitlines() if x.strip().startswith(reason + ":"))
        if reason in journal.RETRY_REASONS:
            assert "Дараа дахин шалгана." in line and "хэвээр үлдэнэ" not in line, reason
        else:
            assert "Тодорхойгүй хэвээр үлдэнэ." in line and "дахин шалгана" not in line, reason
    assert "tag.title = pick(UNCERTAIN_WHY, outcome.uncertain_reason)" in APP
    head = PAGE[PAGE.index('<table class="table out-table'):PAGE.index('<tbody id="out-rows">')]
    assert head.count("<th ") == head.count(' title="') == 11  # every column header has a tooltip (11th: the grade)
    assert 'id="out-shadow"' in PAGE
    for word in ("' ATR) · зарлагдахгүй'", "'Ажиглалт: '", "SHADOW_ENOUGH = 100",
                 "'Энэ нь баталгаа биш: шинэ өгөгдөл цуглуулж байна. Хангалттай (100-аас дээш хаагдсан) болохоос өмнө дүгнэлт хийхгүй.'",
                 "e1.announced !== false", "'Түүхэн шалгалтаар ашиг нотлогдоогүй (интервал 0-ийг агуулж байна). '"):
        assert word in APP, word
    # 2026-12-21: the E1 decision rule's own line (shadow.e1.prereg; docs/prereg/2026-12-21-e1-decision.md), counts only.
    for word in ("const pl = shadowPreregLine(e1.prereg);", "function shadowPreregLine(p) {",
                 # evaluated (once), passed or not
                 "'Урьдчилан бүртгэсэн шалгалт хийгдсэн (нэг удаа; өгөгдлийн ихэнхийг харсны дараа тогтоосон дүрмээр): '",
                 "'ТЭНЦСЭН — зөвхөн энэ түүврийн нотолгоо, шууд дүрэм өөрчлөгдөхгүй.'",
                 "'ТЭНЦЭЭГҮЙ — давуу тал харагдсангүй; E1 муу гэсэн нотолгоо биш.'",
                 "' Дэлгэрэнгүй: docs/reports доторх «e1-decision» тайлан.'",
                 # running, changed, draft
                 "'Нэг удаагийн шалгалт эхэлсэн боловч дүн бичигдээгүй: эзэмшигч шалгана.'",
                 "'Урьдчилан бүртгэсэн дүрэм эсвэл түүний код өөрчлөгдсөн байна: энэ байдлаар шалгалт хийхгүй (эзэмшигч шалгана).'",
                 "'Шалгах дүрэм: эзэмшигч хараахан баталгаажуулаагүй (төсөл).'",
                 # frozen, before the gate
                 "' хаагдсан (зөвхөн цагтаа шийдсэн дохио; 60 секундээс хойш шийдсэн '",
                 "' дохиог тусад нь тоолно, холихгүй). '",
                 "' хүрсний дараа эзэмшигч нэг удаа шалгана; түүнээс өмнө дүгнэлт хийхгүй.'",
                 # frozen, at the gate
                 "' хаагдсан — хэмжээнд хүрсэн. Эзэмшигч нэг удаагийн шалгалтыг ажиллуулна; дүн гартал дүгнэлт хийхгүй.'",
                 # both frozen lines: the frozen document's caveat (fixed after most of the data was seen; section 11)
                 "' Дүрмийг өгөгдлийн ихэнхийг харсны дараа тогтоосон: сохор шалгалт биш, харсан өгөгдлөөр ТЭНЦЭХ боломжгүй ' +",
                 "'(docs/prereg/2026-12-21-e1-decision.md, 11-р хэсэг).'",
                 "дүн гартал дүгнэлт хийхгүй.') + seenFirst",
                 # the frozen lines' title
                 "'Лаа хаагдсанаас хойш 60 секундээс илүү хоцорч шийдсэн дохиог энэ шалгалтад тоолохгүй: E1-ийн симуляц ийм дохиог "
                 "зарлагдахаас өмнө биелсэн гэж тооцож болох байсан.'"):
        assert word in APP, word
    assert APP.count("'Урьдчилан бүртгэсэн шалгалт: ' + fmtCount(closed) + ' / ' + fmtCount(gate) +") == 2


def test_the_e1_rule_line_says_each_state_in_words_and_drops_a_wrong_shape_in_node(tmp_path):
    script = FAKE_DOM + js_parts("fmtCount", "el", "shadowPreregLine") + r"""
const base = { name: '2026-12-21-e1-decision', gate: 101, closed: 86,
  excluded: { other_rules: 0, sl_mismatch: 0, tp_mismatch: 0, entry_cut: 0, late_decided: 8 }, state: 'frozen', evaluated: null };
const cases = [
  base, Object.assign({}, base, { closed: 101 }), Object.assign({}, base, { state: 'draft' }),
  Object.assign({}, base, { state: 'changed' }),
  Object.assign({}, base, { evaluated: { state: 'running', passed: null, cut: null } }),
  Object.assign({}, base, { evaluated: { state: 'evaluated', passed: false, cut: 1797000000 } }),
  Object.assign({}, base, { evaluated: { state: 'evaluated', passed: true, cut: 1797000000 } }),
  null, Object.assign({}, base, { state: 'evaluated' }), Object.assign({}, base, { closed: 8.5 }),
  Object.assign({}, base, { excluded: {} }), Object.assign({}, base, { evaluated: 'x' }),
  Object.assign({}, base, { evaluated: undefined }), Object.assign({}, base, { evaluated: { state: 'evaluated', passed: 'no' } }),
  // another feed (journal.e1_block): closed and excluded null, also once evaluated
  Object.assign({}, base, { closed: null, excluded: null }),
  Object.assign({}, base, { closed: null, excluded: null, evaluated: { state: 'evaluated', passed: false, cut: 1797000000 } }),
];
console.log(JSON.stringify(cases.map(function (c) {
  const line = shadowPreregLine(c);
  return line === null ? null : [line.className, line.textContent, line.title];
})));
"""
    got = run_node(tmp_path, "e1_rule_line.js", script)
    title = ("Лаа хаагдсанаас хойш 60 секундээс илүү хоцорч шийдсэн дохиог энэ шалгалтад тоолохгүй: E1-ийн симуляц ийм "
             "дохиог зарлагдахаас өмнө биелсэн гэж тооцож болох байсан.")
    seen_first = (" Дүрмийг өгөгдлийн ихэнхийг харсны дараа тогтоосон: сохор шалгалт биш, харсан өгөгдлөөр ТЭНЦЭХ боломжгүй "
                  "(docs/prereg/2026-12-21-e1-decision.md, 11-р хэсэг).")
    assert got[0] == ["shadow-note", "Урьдчилан бүртгэсэн шалгалт: 86 / 101 хаагдсан (зөвхөн цагтаа шийдсэн дохио; 60 секундээс "
                      "хойш шийдсэн 8 дохиог тусад нь тоолно, холихгүй). 101 хүрсний дараа эзэмшигч нэг удаа шалгана; түүнээс "
                      "өмнө дүгнэлт хийхгүй." + seen_first, title]
    assert got[1] == ["shadow-note", "Урьдчилан бүртгэсэн шалгалт: 101 / 101 хаагдсан — хэмжээнд хүрсэн. Эзэмшигч нэг удаагийн "
                      "шалгалтыг ажиллуулна; дүн гартал дүгнэлт хийхгүй." + seen_first, title]
    assert got[2][1] == "Шалгах дүрэм: эзэмшигч хараахан баталгаажуулаагүй (төсөл)." and got[2][2] == ""
    assert got[3][1].startswith("Урьдчилан бүртгэсэн дүрэм эсвэл түүний код өөрчлөгдсөн байна") and got[3][2] == ""
    assert got[4][1] == "Нэг удаагийн шалгалт эхэлсэн боловч дүн бичигдээгүй: эзэмшигч шалгана."
    lead = "Урьдчилан бүртгэсэн шалгалт хийгдсэн (нэг удаа; өгөгдлийн ихэнхийг харсны дараа тогтоосон дүрмээр): "
    assert got[5][1] == (lead + "ТЭНЦЭЭГҮЙ — давуу тал харагдсангүй; E1 муу гэсэн "
                         "нотолгоо биш. Дэлгэрэнгүй: docs/reports доторх «e1-decision» тайлан.")
    assert got[6][1].startswith(lead + "ТЭНЦСЭН — зөвхөн энэ түүврийн нотолгоо")
    assert got[7:14] == [None] * 7  # a wrong shape says nothing rather than something made up
    assert got[14:] == [None, None]  # another feed's rows never enter the rule: no line
    assert not any("сигнал" in line[1] for line in got[:7])


def test_the_calendar_card_names_the_official_provider_and_lists_its_sources_as_text():
    # 2026-12-03: the free official calendar; its four sources on one line beside the provider tag.
    assert "official: 'Албан ёсны хуваарь (BEA, Fed, NY Fed) + Forex Factory'" in APP
    assert '<span id="news-provider" class="tag tag-neutral" hidden></span>\n<span id="news-sources" class="news-sources" hidden></span>' in PAGE
    assert "setText(sourcesNode, sources ? sources.text : '');" in APP and "show(sourcesNode, Boolean(sources));" in APP
    from backend.app.news.official import provider

    names = APP[APP.index("const NEWS_SOURCE_NAMES = {"):]
    names = names[:names.index("};")]
    for name, label in provider.LABELS.items():
        assert f"{name}: '{label}'" in names, name
    table = APP[APP.index("const NEWS_SOURCE_ERRORS = {"):]
    table = table[:table.index("};")]
    for kind in ("network", "timeout", "throttled", "blocked", "http_404", "bad_payload", "too_large", "redirected",
                 "not_published", "skipped", "internal"):
        assert f"  {kind}: '" in table, kind
    assert "network: 'холбогдсонгүй'" in table  # a plain phrase for a beginner, not the bare noun


def test_the_sources_line_reads_as_designed_in_node(tmp_path):
    node = find_node()
    constants = APP[APP.index("  const NEWS_SOURCE_NAMES = {"):]
    constants = constants[:constants.index("\n", constants.index("const NEWS_SOURCE_WAITING"))]
    start = APP.index("  /* One source's error kind in a plain word")
    end = APP.index("\n  }\n", APP.index("function newsSourcesLine(")) + 4
    script = (
        "function pick(table, key) { return Object.prototype.hasOwnProperty.call(table, key) ? table[key] : undefined; }\n"
        + constants + "\n" + APP[start:end] + "\n"
        + "const out = [newsSourcesLine({ sources: [\n"
        "  { name: 'bea', ok: true, published: true, events: 2 },\n"
        "  { name: 'fed', ok: true, published: true, events: 1 },\n"
        "  { name: 'nyfed', ok: true, published: false, events: 6 },\n"
        "  { name: 'ff', ok: false, published: true, events: 0, error_kind: 'network' },\n"
        "] }), newsSourcesLine({ sources: [{ name: 'ff', ok: false, error_kind: 'http_502' }] }),\n"
        "  newsSourcesLine({ sources: null }), newsSourcesLine({ provider: 'csv' })];\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    path = tmp_path / "sources_line.js"  # a file, not "node -e": a long argument does not reach node intact on Windows
    path.write_text(script, encoding="utf-8")
    result = subprocess.run([node, str(path)], capture_output=True, text=True, encoding="utf-8")
    assert result.returncode == 0, result.stderr
    import json

    first, second, none, absent = json.loads(result.stdout)
    assert first["text"] == "BEA ✓ · Fed ✓ · NY Fed ✓ (нэг сарын хуваарь хараахан гараагүй) · Forex Factory ✗ (холбогдсонгүй)"
    assert first["title"] == "Хамрах хугацаанд эх сурвалж бүрээс уншсан мөр: BEA 2, Fed 1, NY Fed 6, Forex Factory 0"
    assert second["text"] == "Forex Factory ✗ (HTTP 502)" and none is None and absent is None


DIGEST_WORDS_START = "  // The AI service the server uses (digest.provider)"


def digest_text_script() -> str:
    """The page's real digest text functions (DIGEST_PROVIDERS .. digestErrorWords) with a stand-in pick()."""
    start = APP.index(DIGEST_WORDS_START)
    end = APP.index("\n  }\n", APP.index("function digestErrorWords(")) + 4
    return (
        "function pick(table, key) { return Object.prototype.hasOwnProperty.call(table, key) ? table[key] : undefined; }\n"
        + APP[start:end] + "\n"
    )


def run_node(tmp_path, name: str, script: str) -> Any:
    node = find_node()
    path = tmp_path / name
    path.write_text(script, encoding="utf-8")
    result = subprocess.run([node, str(path)], capture_output=True, text=True, encoding="utf-8")
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_digest_texts_name_the_service_in_use_and_never_hard_code_gemini(tmp_path):
    # 2026-12-04: a second AI service (OpenAI). The page names the service the server reports for the slot shown:
    # digest.error_provider for the failure text, digest.provider for the model line.
    assert APP.count("'Gemini'") == 1 and "Gemini " not in APP.replace("«Gemini»", "")
    assert "const DIGEST_PROVIDERS = { openai: 'OpenAI', gemini: 'Gemini' };" in APP
    assert APP.count("digestErrorWords(d.error_reason, d.error_provider)") == 4 and "digestErrorWords(d.error_reason)" not in APP
    assert "digestErrorWords(d.error_reason, d.provider)" not in APP
    assert APP.count("d.provider") == 1 and "pick(DIGEST_PROVIDERS, d.provider)" in APP  # only in digestModelLine
    assert "const modelLine = digestModelLine(d);" in APP
    cases = [
        ["timeout", "openai"], ["timeout", "gemini"], ["timeout", "fake"], ["timeout", None],
        ["quota", "openai"], ["throttled", "openai"], ["unauthorized", "openai"], ["forbidden", "openai"],
        ["bad_request", "openai"], ["refusal", "openai"], ["http_503", "openai"], ["http_404", "gemini"],
        ["incomplete_max_output_tokens", "openai"], ["incomplete", "openai"], ["finish_max_tokens", "gemini"],
        ["failed_server_error", "openai"], ["failed", "openai"], ["not_completed", "openai"], ["no_key", "openai"],
        ["no_key", "gemini"], ["daily_cap", "openai"], ["bad_schema", "openai"], ["something_new", "openai"],
        ["__proto__", "openai"], ["timeout", "__proto__"],
        ["incomplete_content_filter", "openai"], ["finish_safety", "gemini"], ["incomplete_content_filter", None],
    ]
    script = (
        digest_text_script()
        + "const cases = " + json.dumps(cases) + ";\n"
        + "process.stdout.write(JSON.stringify(cases.map(function (c) { return digestErrorWords(c[0], c[1]); })));\n"
    )
    words = dict(zip([f"{r}|{p}" for r, p in cases], run_node(tmp_path, "digest_words.js", script)))
    # A filter stop is not called a cut-off for length or time.
    assert words["incomplete_content_filter|openai"] == "OpenAI хариуг агуулгын шүүлтүүрээр зогсоосон."
    assert words["finish_safety|gemini"] == "Gemini хариуг агуулгын шүүлтүүрээр зогсоосон."
    assert words["incomplete_content_filter|None"] == "AI загвар хариуг агуулгын шүүлтүүрээр зогсоосон."
    assert words["timeout|openai"] == "OpenAI хугацаандаа хариулаагүй."
    assert words["timeout|gemini"] == "Gemini хугацаандаа хариулаагүй."
    assert words["timeout|fake"] == words["timeout|None"] == words["timeout|__proto__"] == "AI загвар хугацаандаа хариулаагүй."
    assert words["quota|openai"].startswith("OpenAI дансны кредит эсвэл зарцуулалтын хязгаар дууссан (429)")
    assert words["throttled|openai"].startswith("OpenAI хэт олон хүсэлт гэж түр татгалзсан (429)")
    assert words["unauthorized|openai"] == "OpenAI API түлхүүрийг хүлээж аваагүй (401). Түлхүүрээ шалгана уу."
    assert words["forbidden|openai"] == "OpenAI хандалтыг хориглосон (403)."
    assert words["bad_request|openai"] == "OpenAI хүсэлтийг буруу гэж үзсэн (400)."
    assert words["refusal|openai"] == "OpenAI хариулахаас татгалзсан."
    assert words["http_503|openai"] == "OpenAI үйлчилгээний алдаа (503)."
    assert words["http_404|gemini"] == "Gemini хүсэлтийг хүлээж аваагүй (404)."
    for key in ("incomplete_max_output_tokens|openai", "incomplete|openai"):
        assert words[key] == "OpenAI хариугаа дуусгаж амжаагүй (дутуу тасарсан).", key
    assert words["finish_max_tokens|gemini"] == "Gemini хариугаа дуусгаж амжаагүй (дутуу тасарсан)."
    assert words["failed_server_error|openai"] == words["failed|openai"] == "OpenAI хариу үүсгэж чадсангүй."
    assert words["not_completed|openai"] == "OpenAI хариугаа дуусгаагүй."
    assert words["no_key|openai"] == words["no_key|gemini"] == "AI загварын API түлхүүр тохируулаагүй тул хүсэлт илгээхгүй."
    assert words["daily_cap|openai"] == "Өдрийн хүсэлтийн дээд хязгаарт хүрсэн."
    assert words["something_new|openai"] == words["__proto__|openai"] == "Тодорхойгүй алдаа."
    assert all(re.search("[А-Яа-яӨөҮүЁё]", w) for w in words.values())  # every text is Mongolian


def test_the_model_line_names_the_service_that_made_the_slot_shown(tmp_path):
    # README / DEPLOY tell the owner to read «Загвар: gpt-6-luna (OpenAI)»: the real digestModelLine, run in node.
    cases = [
        {"status": "ready", "model": "gpt-6-luna", "provider": "openai"},
        {"status": "error", "model": "gemini-3.5-flash-lite", "provider": "gemini"},
        {"status": "stale", "model": "my-custom-model", "provider": None},  # the server could not tell the service
        {"status": "error", "model": "gpt-6-luna", "provider": "fake"},
        {"status": "error", "model": "gpt-6-luna", "provider": "__proto__"},
        {"status": "no_evidence", "model": "gpt-6-luna"},
        {"status": "disabled", "model": "gpt-6-luna", "provider": "openai"},  # off: no model line
        {"status": "error", "model": "", "provider": "openai"},
        {"status": "error", "model": None, "provider": "openai"},
    ]
    script = (
        digest_text_script()
        + "const cases = " + json.dumps(cases) + ";\n"
        + "process.stdout.write(JSON.stringify(cases.map(digestModelLine)));\n"
    )
    lines = run_node(tmp_path, "digest_model_line.js", script)
    assert lines[:3] == ["Загвар: gpt-6-luna (OpenAI)", "Загвар: gemini-3.5-flash-lite (Gemini)", "Загвар: my-custom-model"]
    assert lines[3] == lines[4] == lines[5] == "Загвар: gpt-6-luna"  # an unknown service is never named
    assert lines[6:] == [None, None, None]


# ---------------------------------------------------------------- five screens, the router, the theme
# Five hash-routed screens with a left rail, one chart, the gold glass palette («Алтан шил»)
# and one build for the page, its script and its stylesheet.

ROUTES = ["live", "history", "research", "calendar", "settings"]
ROUTE_WORDS = {"live": "Шууд самбар", "history": "Дохионы түүх", "research": "Судалгаа", "calendar": "Календарь",
               "settings": "Тохиргоо"}
CSS = (ROOT / "frontend" / "static" / "styles.css").read_text(encoding="utf-8")
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}


class PageTree:
    """The page's elements with their attributes and ancestors (enough of a DOM for these checks)."""

    def __init__(self, text: str) -> None:
        from html.parser import HTMLParser

        self.nodes: list[dict[str, Any]] = []
        stack: list[dict[str, Any]] = []
        nodes = self.nodes

        class Parser(HTMLParser):
            def handle_starttag(self, tag, attrs):
                node = {"tag": tag, "attrs": dict(attrs), "parents": list(stack), "text": ""}
                nodes.append(node)
                if tag not in VOID:
                    stack.append(node)

            def handle_startendtag(self, tag, attrs):
                nodes.append({"tag": tag, "attrs": dict(attrs), "parents": list(stack), "text": ""})

            def handle_endtag(self, tag):
                for i in range(len(stack) - 1, -1, -1):
                    if stack[i]["tag"] == tag:
                        del stack[i:]
                        break

            def handle_data(self, data):
                for node in stack:
                    node["text"] += data

        Parser().feed(text)

    def by_id(self, ident: str) -> dict[str, Any]:
        found = [n for n in self.nodes if n["attrs"].get("id") == ident]
        assert len(found) == 1, (ident, len(found))
        return found[0]

    def screen_of(self, ident: str) -> str | None:
        node = self.by_id(ident)
        for parent in reversed([*node["parents"], node]):
            if "data-screen" in parent["attrs"]:
                return parent["attrs"]["data-screen"]
        return None


TREE = PageTree(PAGE)


def test_the_page_has_five_hash_routed_screens_with_a_title_each():
    screens = [n for n in TREE.nodes if "data-screen" in n["attrs"]]
    assert [n["attrs"]["data-screen"] for n in screens] == ROUTES
    for node in screens:
        name = node["attrs"]["data-screen"]
        assert node["tag"] == "section" and "screen" in node["attrs"]["class"].split()
        # A section id never equals its hash: the browser would jump to it instead of the router showing it.
        assert node["attrs"]["id"] != name and node["attrs"]["id"] == f"screen-{name}"
        title = TREE.by_id(node["attrs"]["aria-labelledby"])
        assert title["tag"] == "h1" and title["attrs"].get("tabindex") == "-1" and "screen-title" in title["attrs"]["class"]
        assert node in title["parents"] and title["text"].strip() == ROUTE_WORDS[name]
        # «Шууд самбар» shows before the script runs; the others wait for the router.
        assert ("hidden" in node["attrs"]) == (name != "live"), name
    assert len([n for n in TREE.nodes if n["tag"] == "h1"]) == len(ROUTES)  # the brand is no heading
    assert not any(n["attrs"].get("id") in ROUTES for n in TREE.nodes)


def test_the_rail_links_the_five_screens_with_icons_and_words():
    nav = next(n for n in TREE.nodes if n["tag"] == "nav")
    assert nav["attrs"]["aria-label"] == "Үндсэн цэс"
    links = [n for n in TREE.nodes if n["tag"] == "a" and "data-route" in n["attrs"]]
    assert [n["attrs"]["data-route"] for n in links] == ROUTES
    for link in links:
        route = link["attrs"]["data-route"]
        assert nav in link["parents"] and link["attrs"]["href"] == "#" + route
        assert link["text"].strip() == ROUTE_WORDS[route]  # a visible word beside the icon
        assert ("aria-current" in link["attrs"]) == (route == "live")
    svgs = [n for n in TREE.nodes if n["tag"] == "svg" and any(p in links for p in n["parents"])]
    assert len(svgs) == len(ROUTES) and all(s["attrs"].get("aria-hidden") == "true" for s in svgs)
    assert "const ROUTES = ['live', 'history', 'research', 'calendar', 'settings'];" in APP
    assert "link.setAttribute('aria-current', 'page');" in APP and "link.removeAttribute('aria-current');" in APP
    assert "data-spy" not in PAGE + APP and "function initRail(" not in APP  # the scroll-spy rail is gone
    # Under 860 px the rail is a row that scrolls sideways above the content.
    narrow = CSS[CSS.index("@media (max-width: 860px)"):]
    narrow = narrow[:narrow.index("\n}\n")]
    assert '"rail"\n      "main"' in narrow and "overflow-x: auto" in narrow and "flex-direction: row" in narrow


def test_every_section_sits_on_its_screen_with_its_ids_kept():
    where = {
        "live": ["chart", "chart-el", "tf-quick", "tf-button", "tf-menu", "fs-btn", "chart-follow", "focus-bar", "zigzag-guide",
                 "side", "swing", "signal", "signal-body", "reasons-body", "swing-lines", "price-tile", "today-total", "news-tile",
                 "rules-status", "mt5-btn"],
        "history": ["outcomes", "out-period", "out-side", "out-origin", "out-stats", "out-help", "out-rows", "out-empty",
                    "out-status", "out-pager", "out-count", "out-more", "out-reset", "out-dialog", "out-dialog-chart",
                    "out-real-box", "out-real", "out-real-help",
                    "log", "log-body", "log-empty", "log-count", "log-status", "log-retry"],
        # The E1 block left the history (2026-12-04, stage 3): its own request on «Судалгаа», all time, announced only.
        "research": ["out-shadow", "research-e1", "out-grades", "bt", "bt-body"],
        "calendar": ["news", "news-mode", "news-list", "news-currency", "news-log", "digest", "digest-body"],
        "settings": ["notify-btn", "sound-btn", "mt5-pop", "mt5-form", "mt5-bid", "mt5-ask", "mt5-list", "mt5-progress",
                     "alerts", "alerts-list", "email-note", "email-test", "email-result"],
    }
    for screen, ids in where.items():
        for ident in ids:
            assert TREE.screen_of(ident) == screen, ident
    # On every screen: the top bar, the news window banner, the build banner and the screen reader's line.
    for ident in ("status-pill", "clock", "logout-btn", "news-banner", "build-banner", "sr-live"):
        assert TREE.screen_of(ident) is None, ident
    # The MT5 check is a form on «Тохиргоо» now; the chart keeps a link there.
    assert TREE.by_id("mt5-btn")["tag"] == "a" and TREE.by_id("mt5-btn")["attrs"]["href"] == "#settings"
    assert "mt5-close" not in PAGE + APP and "function setMt5Open(" not in APP and "mt5.open" not in APP
    # The outcomes panel has no fold of its own any more: its screen is the fold.
    assert "out-toggle" not in PAGE + APP and "function setOutOpen(" not in APP and "panels.open" not in APP
    # The in-memory reference log sits on «Дохионы түүх» in a closed fold, named as no P&L, its origin mix stated.
    fold = TREE.by_id("log-fold")
    assert fold["tag"] == "details" and "open" not in fold["attrs"] and TREE.by_id("log-body") in [
        n for n in TREE.nodes if fold in n["parents"]]
    assert "Жишиг түвшний бүртгэл (P&amp;L биш)" in PAGE
    assert "сервер асахад түүхээс дахин тооцсон болон түүнээс хойш шууд зарласан дохио холилдсон" in PAGE


def test_every_node_the_script_reaches_exists_once_and_one_missing_node_cannot_stop_the_boot():
    used = set(re.findall(r"\$\('([A-Za-z0-9_-]+)'\)", APP)) | set(re.findall(r"\bon\('([A-Za-z0-9_-]+)'", APP))
    ids = re.findall(r'\bid="([^"]+)"', PAGE)
    assert sorted(set(ids)) == sorted(ids), "an id is used twice in the page"
    assert sorted(used - set(ids)) == []
    # Wiring by id goes through on(), which skips a missing node; each part of wire() runs on its own.
    assert not re.search(r"\$\('[^']+'\)\.addEventListener\(", APP)
    assert "function on(id, type, handler) {" in APP and "safe(wire);" in APP and "safe(wirePanels);" in APP
    assert "safe(initScreens);" in APP and APP.index("safe(initScreens);") < APP.index("safe(initChart);")


def test_the_panels_asked_for_follow_the_screen_on_show():
    assert "function wantsOutcomes() {\n    return screenShown('history');\n  }" in APP
    assert "function wantsGrades() {\n    return screenShown('research');\n  }" in APP
    tick = APP[APP.index("  function panelTick() {"):]
    tick = tick[:tick.index("\n  }\n")]
    assert "const outShown = wantsOutcomes();" in tick and "if (outShown && (out.key !== key" in tick
    assert "if (wantsGrades() && panelDue(grades, PANEL_EVERY_MS.grades))" in tick
    # The swing view, the news, the marker legs and the backtest (the rules tile) are asked for on every screen.
    for always in ("runPanelJob(swing, '/api/swing'", "runPanelJob(news, '/api/news', takeNews)",
                   "runPanelJob(legs, outcomesUrl('7d', 'all', 'all') + NO_REALISTIC, takeLegs)", "runPanelJob(bt, '/api/backtest'"):
        assert always in tick, always
    # Only «Дохионы түүх» asks with the extra measures; the legs, recent, today and E1 jobs leave them out (review P2).
    assert "const NO_REALISTIC = '&realistic=false';" in APP and tick.count("+ NO_REALISTIC") == 4
    assert "outcomesUrl(period, side, origin) + '&limit=' + OUT_PAGE, function" in tick  # the history keeps the block
    show_screen = APP[APP.index("  function showScreen(name, moveFocus) {"):]
    show_screen = show_screen[:show_screen.index("\n  }\n")]
    assert "safe(loadMt5List);" in show_screen and "safe(panelTick);" in show_screen  # the MT5 list loads on «Тохиргоо»
    # A history row moves the chart on «Шууд самбар», once that screen shows with its size.
    assert "showOnChart(row);" in APP and "whenChartShown(function () {\n      focusSignal(row, autoTf);\n    });" in APP


def screen_script() -> str:
    start = APP.index("  const ROUTES = [")
    end = APP.index("\n  }\n", APP.index("  function routeOf(hash) {")) + 4
    return APP[start:end]


def test_the_router_reads_the_hash_in_node(tmp_path):
    cases = ["#live", "#history", "#research", "#calendar", "#settings", "", "#", "#chart", "#outcomes", "#LIVE",
             "#__proto__", "#main", "#live/x", None]
    script = (
        screen_script()
        + "const cases = " + json.dumps(cases) + ";\n"
        + "process.stdout.write(JSON.stringify(cases.map(routeOf)));\n"
    )
    got = dict(zip([str(c) for c in cases], run_node(tmp_path, "routes.js", script)))
    for route in ROUTES:
        assert got["#" + route] == route
    # An empty, old or unknown address is «Шууд самбар»; the skip link's #main keeps the screen on show.
    for other in ("", "#", "#chart", "#outcomes", "#LIVE", "#__proto__", "#live/x", "None"):
        assert got[other] == "live", other
    assert got["#main"] is None


def test_the_chart_view_comes_back_after_its_screen_was_hidden_in_node(tmp_path):
    # restoreScreenView and restoreView of app.js over a stand-in time scale: the zoom and the distance
    # from the newest candle are kept, measured from that candle (the time axis reaches past it).
    parts = []
    for name in ("function toChartTime(", "function restoreView(", "function restoreScreenView("):
        start = APP.rindex("\n", 0, APP.index(name)) + 1
        parts.append(APP[start:APP.index("\n  }\n", start) + 4])
    script = (
        "function isNum(v) { return typeof v === 'number' && Number.isFinite(v); }\n"
        "const calls = [];\n"
        "const scale = {\n"
        "  timeToIndex: function (t) { return (t - 1000) / 900; },\n"
        "  setVisibleLogicalRange: function (r) { calls.push(['range', r.from, r.to]); },\n"
        "  scrollToPosition: function (p) { calls.push(['position', p]); },\n"
        "  scrollToRealTime: function () { calls.push(['realtime']); },\n"
        "  resetTimeScale: function () { calls.push(['reset']); },\n"
        "};\n"
        # Nothing kept: the view a fresh load starts with (the chosen «Харах хүрээ», else the default zoom).
        "function startView() { calls.push(['start']); }\n"
        "const chart = { api: { timeScale: function () { return scale; } }, shift: 0, loadedTf: 'M15', bars: [] };\n"
        "for (let i = 0; i < 1300; i += 1) { chart.bars.push({ time: 1000 + i * 900 }); }\n"
        + "".join(parts)
        + "const views = [\n"
        "  { following: true, position: -2, gap: 1, span: 50, tf: 'M15' },\n"
        "  { following: false, time: 1000 + 900 * 900, offset: 0.5, width: 60, span: 60, gap: -339, tf: 'M15' },\n"
        "  { following: true, position: 4, gap: 7, span: 101, tf: 'H1' },\n"
        "  null,\n"
        "];\n"
        "const out = views.map(function (v) { calls.length = 0; restoreScreenView(v); return calls.slice(); });\n"
        "chart.bars = []; calls.length = 0; restoreScreenView(views[0]); out.push(calls.slice());\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    following, scrolled, other_tf, nothing, no_bars = run_node(tmp_path, "restore_view.js", script)
    assert following == [["range", 1299 + 1 - 50, 1299 + 1]]  # 50 candles, the right edge 1 past the newest
    assert scrolled == [["range", 900.5, 960.5]]  # the same candles at the same zoom
    assert other_tf == nothing == [["start"]]  # another timeframe, or nothing kept: startView (range or default zoom)
    assert no_bars == []


def root_values() -> dict[str, str]:
    """The first :root block's plain values (`  --name: value;`), by name."""
    root = CSS[CSS.index(":root {"):CSS.index("\n}\n", CSS.index(":root {"))]
    return dict(re.findall(r"^  (--[a-z0-9-]+): ([^;\n]+);", root, re.M))


def color_values() -> dict[str, str]:
    """app.js COLOR's plain string values, by key."""
    color = APP[APP.index("  const COLOR = {"):APP.index("  };", APP.index("  const COLOR = {"))]
    return dict(re.findall(r"^    (\w+): '([^']+)',", color, re.M))


def test_the_palette_is_gold_glass_in_the_stylesheet_and_on_the_chart():
    # The owner's choice of 2026-12-17, «Алтан шил» from the design canvas (navy and blue from 2026-12-14, dark green
    # and lime from 2026-12-04 before).
    root = CSS[CSS.index(":root {"):CSS.index("\n}\n", CSS.index(":root {"))]
    for name, value in (("--bg", "#100b06"), ("--panel", "#1c140b"), ("--muted", "#d2bd9f"), ("--line", "#3a2d1e"),
                        ("--gold", "#f0d4a4"), ("--blue", "#8fb0ff"), ("--purple", "#a68aff"), ("--red", "#ff9b9d"),
                        ("--white", "#f7f0e4")):
        assert f"  {name}: {value};" in root, name
    assert "--accent: var(--gold);" in root and "--forecast: #ffa0dd;" in root and "--history: var(--blue);" in root
    assert "lime" not in root and "186, 249, 26" not in CSS and "baf91a" not in CSS.lower()
    # The canvas repeats the CSS colours, each the same as its variable (its greys a step darker, apart from the
    # liquidity sand: test_page_smc). Teal and rose candles, a pink projection and blue history focus lines (apart
    # from the gold, test below).
    color = APP[APP.index("  const COLOR = {"):APP.index("  };", APP.index("  const COLOR = {"))]
    for key, value in (("card", "#1c140b"), ("page", "#100b06"), ("accent", "#f0d4a4"), ("up", "#32c8ac"),
                       ("down", "#f47787"), ("history", "#8fb0ff"), ("border", "#3a2d1e"), ("muted", "#b9aa92"),
                       ("dim", "#ae9e85")):
        assert f"    {key}: '{value}'," in color, key
    css, canvas = root_values(), color_values()
    for key, name in (("card", "--panel"), ("page", "--bg"), ("accent", "--gold"), ("border", "--line"),
                      ("raised", "--chip"), ("grid", "--grid"), ("zone", "--white"), ("history", "--blue")):
        assert canvas[key] == css[name], (key, name)
    forecast = APP[APP.index("  const FORECAST_COLOR = {"):APP.index("  };", APP.index("  const FORECAST_COLOR = {"))]
    assert "line: '#ffa0dd'," in forecast and "FORECAST_COLOR.line" in js_part("drawZigzag")
    assert "a68aff" not in color.lower() and "166, 138, 255" not in color
    assert "ffa0dd" not in color.lower() and "255, 160, 221" not in color
    # The current entry zone is not blue either (blue is the focus lines): its own colour on the chart and the swatch.
    # Changed on purpose (2026-12-16): a card this run did not announce draws its zone grey (COLOR.muted).
    assert "add(card.zone_high, live ? COLOR.zone : COLOR.muted," in APP and "border-top: 2px dotted var(--zone);" in CSS
    # The old navy, sky, pink and violet are gone from the page, its script, its stylesheet and the login page; so are
    # the navy and blue of 2026-12-14 (the blue stays for the focus lines only: #8fb0ff, 143, 176, 255).
    login = (ROOT / "frontend" / "login.html").read_text(encoding="utf-8")
    icon = (ROOT / "frontend" / "static" / "favicon.svg").read_text(encoding="utf-8")
    for old in ("#0B1220", "#111A2E", "#38BDF8", "#F472B6", "#A78BFA", "#7DD3FC", "56, 189, 248", "244, 114, 182",
                "167, 139, 250", "#070b14", "#0d1422", "#18223a", "#1a2540", "#26324a", "#9aa7bd", "#8b98ae", "#071022",
                "#b0c8ff", "#f1f5fb", "#34414b", "(13, 19, 33", "(8, 12, 21", "(18, 26, 44", "(2, 5, 12", "(3, 6, 13",
                "(72, 112, 224", "(64, 120, 232", "(60, 96, 200", "(3, 10, 10"):
        for text in (PAGE, APP, CSS, login, icon):
            assert old.lower() not in text.lower(), old
    assert "#8fb0ff" not in icon.lower()  # the tab's icon is gold
    assert "rgba(255, 255, 255" not in CSS  # every tint and edge is warm
    blue_lines = [line.strip().split(":")[0] for line in CSS.splitlines() if "8fb0ff" in line or "143, 176, 255" in line]
    assert sorted(blue_lines) == ["--blue", "--history-fill", "--history-line"], blue_lines
    cone = CSS[CSS.index("\n.swatch-cone {"):CSS.index("}", CSS.index("\n.swatch-cone {"))]
    assert "#739dbe" in cone and "#79d9c1" in cone and "#739dbe" in js_part("CONE_BANDS") and "#79d9c1" in js_part("CONE_BANDS")
    assert '<meta name="theme-color" content="#100b06">' in PAGE and '<meta name="theme-color" content="#100b06">' in login


def hex_of(value: str) -> tuple[int, int, int]:
    value = value.strip().lstrip("#")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


def laid(top: tuple[float, ...], alpha: float, under: tuple[float, ...]) -> tuple[float, ...]:
    return tuple(t * alpha + u * (1 - alpha) for t, u in zip(top, under))


def as_hex(rgb: tuple[float, ...]) -> str:
    return "#" + "".join(f"{round(c):02x}" for c in rgb)


def rgba_of(value: str) -> tuple[tuple[int, int, int], float]:
    found = re.search(r"rgba\((\d+), (\d+), (\d+), ([\d.]+)\)", value)
    assert found, value
    return (int(found[1]), int(found[2]), int(found[3])), float(found[4])


def test_the_gold_accent_stays_apart_from_the_amber_warnings_and_the_blue_focus_lines():
    # The gold is pale on purpose: a deeper gold sat 3 to 9 apart from the warnings' amber (CIEDE2000), which the page
    # uses about 70 times. The old signals' focus lines keep their blue, apart from the gold and the swing lines' amber.
    from backend.tests.test_page_smc import delta_e

    canvas = color_values()
    gold, warn, history = hex_of(canvas["accent"]), hex_of(canvas["warn"]), hex_of(canvas["history"])
    assert delta_e(gold, warn) >= 15, delta_e(gold, warn)
    assert delta_e(gold, history) >= 15 and delta_e(history, warn) >= 15
    assert delta_e(history, hex_of(canvas["invalidate"])) >= 15


def css_rules(css: str) -> list[tuple[str, str]]:
    """Every innermost rule of a stylesheet as (selector, body); selectors may span lines. Comments dropped."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return [(m[1].strip(), m[2]) for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css)]


def selector_list(selector: str) -> list[str]:
    """A selector list split on its top-level commas (not those inside :not(), :where(), :is())."""
    out, depth, part = [], 0, ""
    for ch in selector:
        depth += ch == "("
        depth -= ch == ")"
        if ch == "," and depth == 0:
            out.append(part.strip())
            part = ""
        else:
            part += ch
    return out + [part.strip()]


def coin_opacities() -> dict[int, float]:
    """Each coin's opacity (1 when its rule sets none), by its place, from every .gold-coins i:nth-child rule."""
    found = {int(m[1]): m[2] for m in re.finditer(r"\.gold-coins i:nth-child\((\d)\)\s*\{([^}]*)\}", CSS)}
    return {n: float(re.search(r"opacity: ([\d.]+);", body)[1]) if "opacity:" in body else 1.0
            for n, body in found.items()}


def test_the_gold_glass_keeps_its_words_readable():
    # Measured from the stylesheet's own values (alpha composited). The ground under a card: the top glow, the
    # brightest near coin at its bright stop (#f2c46b: the window's and the card's blur spread its small highlight),
    # the window and its sheen at their brightest. There the words on a card read: white 7:1, the greys 4.5:1 and the
    # dimmest grey 3.5:1, amber 4.5:1, the candles' teal and rose 4:1. Over the glow alone every word reads 4.5:1.
    from backend.tests.test_page_ema import contrast

    css = root_values()
    bg = hex_of(css["--bg"])
    field = CSS[CSS.index("body::before {"):CSS.index("}", CSS.index("body::before {"))]
    glows = [rgba_of(found) for found in re.findall(r"rgba\([^)]*\)", field)]
    glow, glow_a = max(glows, key=lambda g: sum(laid(g[0], g[1], bg)))
    lit = laid(glow, glow_a, bg)
    coin_rule = CSS[CSS.index("\n.gold-coins i {"):CSS.index("}", CSS.index("\n.gold-coins i {"))]
    assert "#fff1c4 0%, #f2c46b 22%" in coin_rule and "url(" not in coin_rule
    opacities = coin_opacities()
    assert sorted(opacities) == [1, 2, 3, 4, 5, 6]
    near = laid(hex_of("#f2c46b"), max(opacities.values()), lit)
    glass, glass_a = rgba_of(css["--glass"])
    sheen, sheen_a = rgba_of(css["--glass-sheen"])  # its first stop: the brightest
    tile, tile_a = rgba_of(css["--tile"])
    tint, tint_a = rgba_of(css["--tile-tint"])

    def window_over(ground):
        return laid(sheen, sheen_a, laid(glass, glass_a, ground))

    def card_over(ground):
        return laid(tint, tint_a, laid(tile, tile_a, window_over(ground)))

    words = {"white": css["--white"], "muted": css["--muted"], "dim": css["--dim"], "gold": css["--gold"],
             "amber": "#FBBF24", "teal": "#32c8ac", "rose": "#ff9b9d"}
    plain, coin = card_over(lit), card_over(near)
    for name, colour in words.items():
        for ground in (plain, hex_of(css["--panel"]), hex_of(css["--chip"])):
            assert contrast(colour, as_hex(ground)) >= 4.5, (name, as_hex(ground))
    floors = {"white": 7.0, "muted": 4.5, "dim": 3.5, "gold": 4.5, "amber": 4.5, "teal": 4.0, "rose": 4.0}
    for name, floor in floors.items():
        assert contrast(words[name], as_hex(coin)) >= floor, (name, round(contrast(words[name], as_hex(coin)), 2))
    # The top bar's status, clock and button lie on a capsule of dark glass over the coin behind them.
    capsule_tint, capsule_tint_a = rgba_of(css["--capsule"].split("), ")[0] + ")")
    capsule, capsule_a = rgba_of("rgba(" + css["--capsule"].rsplit("rgba(", 1)[1])
    on_capsule = laid(capsule_tint, capsule_tint_a, laid(capsule, capsule_a, window_over(near)))
    for name in ("white", "muted", "dim", "amber", "teal", "rose"):
        assert contrast(words[name], as_hex(on_capsule)) >= 4.5, (name, as_hex(on_capsule))
    bar = CSS[CSS.index("\n.topbar-right {"):CSS.index("}", CSS.index("\n.topbar-right {"))]
    assert "background: var(--capsule);" in bar
    for end in ("#ffd27a", css["--gold-deep"]):
        assert contrast(css["--accent-ink"], end) >= 4.5, end
    assert "#ffd27a" in css["--chosen"] and "var(--gold-deep)" in css["--chosen"]
    # Other words on the window itself get a soft dark edge (a coin, a particle or its glow can pass behind them).
    shadow = CSS[CSS.index(".brand-name,\n.brand-sub,"):CSS.index("}", CSS.index(".brand-name,\n.brand-sub,"))]
    for name in (".screen-title,", ".screen-lead,", ".footer {"):
        assert name in shadow, name
    assert "text-shadow: 0 0 2px var(--bg)" in shadow


def test_the_chosen_screen_segment_and_tab_take_the_gold_fill_and_the_coins_are_no_pictures():
    for selector in ('\n.rail-link[aria-current="page"] {', '\n.segmented button[aria-pressed="true"] {',
                     '\n.tab[aria-selected="true"] {'):
        rule = CSS[CSS.index(selector):CSS.index("}", CSS.index(selector))]
        assert "background: var(--chosen);" in rule and "color: var(--accent-ink);" in rule, selector
    # High contrast drops the gold (an image): the chosen items take the system's highlight there.
    forced = CSS[CSS.index("@media (forced-colors: active)"):]
    forced = forced[:forced.index("\n}\n")]
    for selector in ('.rail-link[aria-current="page"]', '.segmented button[aria-pressed="true"]',
                     '.tab[aria-selected="true"]'):
        assert selector in forced, selector
    assert "background: Highlight;" in forced and "color: HighlightText;" in forced
    assert '.rail-link[aria-current="page"] svg' not in CSS  # the icon takes the link's colour, the forced one too
    # A disabled pressed segment stays quiet, and the amber dot keeps a dark ring on the chosen tab.
    rule = CSS[CSS.index('.segmented button[aria-disabled="true"][aria-pressed="true"] {'):]
    assert "background: var(--raised);" in rule[:rule.index("}")] and "box-shadow: none;" in rule[:rule.index("}")]
    assert '.tab[aria-selected="true"] .tab-dot {' in CSS
    # The words' colour is not faded: the gold fill (a gradient) switches at once, so a fade would leave dark words
    # on the dark well, or grey words on the gold, for a moment.
    for selector in ("\n.rail-link {", "\n.segmented button {"):
        rule = CSS[CSS.index(selector):CSS.index("}", CSS.index(selector))]
        assert "transition: background-color 0.15s ease;" in rule and ", color 0.15s" not in rule, selector
    # The rail: icons in a column of glass, as on the design board. Each word stays in its link (the name screen
    # readers read) and is its tooltip; on a phone the words show under the icons; no bar (the gold fill marks it).
    word = CSS[CSS.index("\n.rail-word {"):CSS.index("}", CSS.index("\n.rail-word {"))]
    assert "clip-path: inset(50%);" in word and "display: none" not in word
    for route, words in ROUTE_WORDS.items():
        assert f'data-route="{route}" title="{words}"' in PAGE, route
    assert '.rail-link[aria-current="page"]::after' not in CSS
    narrow = CSS[CSS.index("@media (max-width: 860px)"):]
    narrow = narrow[:narrow.index("\n}\n")]
    chosen = narrow[narrow.index('  .rail-link[aria-current="page"] {'):]
    assert "box-shadow: none;" in chosen[:chosen.index("}")]  # the scrolling row gets no glow to cut
    shown = narrow[narrow.index("  .rail-word {"):]
    assert "clip-path: none;" in shown[:shown.index("}")] and "position: static;" in shown[:shown.index("}")]
    # The light field and the coins: gradients, no pictures, never purple; the coins are decoration in both pages.
    field = CSS[CSS.index("body::before {"):CSS.index("}", CSS.index("body::before {"))]
    assert "url(" not in field and "166, 138, 255" not in field
    coins = CSS[CSS.index("\n.gold-coins {"):CSS.index("}", CSS.index("\n.gold-coins {"))]
    assert "position: fixed;" in coins and "z-index: -2;" in coins and "pointer-events: none;" in coins
    login = (ROOT / "frontend" / "login.html").read_text(encoding="utf-8")
    for page in (PAGE, login):
        assert page.count('<div class="gold-coins" aria-hidden="true">') == 1 and page.count("<i></i>") == 6
    # Every card is frosted glass of its own, at a card's own weight (a card's own tint, as the news banner's, wins);
    # the chart card blurs through its own layer (::before) with its lit edge on it, isolated and lifted over the cards
    # after it (its timeframe menu).
    card = CSS[CSS.index("\n.card {"):CSS.index("}", CSS.index("\n.card {"))]
    assert "box-shadow: var(--tile-shine), var(--tile-drop);" in card and "background: var(--tile-dense);" in card
    frosted = CSS[CSS.index(".card:where(:not(.chart-card, .topbar, .footer, .login-card)) {"):]
    assert "backdrop-filter: var(--tile-blur);" in frosted[:frosted.index("}")]
    layer = CSS[CSS.index("  .chart-card::before {"):]
    layer = layer[:layer.index("}")]
    assert "backdrop-filter: var(--tile-blur);" in layer and "z-index: -1;" in layer and "var(--tile-shine)" in layer
    lifted = CSS[CSS.index("\n.chart-card {\n  isolation"):]
    assert "isolation: isolate;" in lifted[:lifted.index("}")] and "z-index: 1;" in lifted[:lifted.index("}")]
    # The hard rule: no filter, blur, transform, opacity or containment on .page, the shell around the cards or the
    # chart card itself (each would become the containing block of the full-screen chart or of the phone menu
    # sheet); their own ::before layers are not their ancestors.
    banned = re.compile(r"(^|;)\s*(-webkit-)?(backdrop-filter|filter|transform|perspective|will-change|contain)\s*:"
                        r"|(^|;)\s*opacity\s*:\s*0")
    for selector, body in css_rules(CSS):
        if not banned.search(body):
            continue
        for one in selector_list(selector):
            subject = re.split(r"[\s>+~]+", re.sub(r":(not|where|is)\([^)]*\)", "", one).strip())[-1]
            if "::" in subject:
                continue
            for name in ("page", "shell", "main", "screen", "workspace", "chart-card"):
                assert not re.search(rf"\.{name}(?![\w-])", subject), (one, body.strip()[:80])
    # Less transparency asked for: the cards are dense and unblurred too.
    calm = CSS[CSS.index("@media (prefers-reduced-transparency: reduce)"):]
    calm = calm[:calm.index("\n}\n")]
    assert "--tile: var(--tile-dense);" in calm and "--tile-blur: none;" in calm


def test_the_page_says_when_the_server_runs_another_build_and_never_reloads_by_itself(tmp_path):
    banner = TREE.by_id("build-banner")
    assert "hidden" in banner["attrs"] and banner["attrs"].get("role") == "alert"
    assert "Шинэ хувилбар гарсан · хуудсыг дахин ачаална уу" in banner["text"]
    assert TREE.by_id("build-reload")["tag"] == "button" and "Дахин ачаалах" in TREE.by_id("build-reload")["text"]
    assert "document.querySelector('meta[name=\"tp-build\"]')" in APP
    assert "show($('build-banner'), Boolean(snap) && buildDiffers(PAGE_BUILD, snap.build));" in APP
    assert "safe(renderBuild);" in APP
    # The only reload is the button's.
    assert APP.count("location.reload(") == 1
    assert "on('build-reload', 'click', function () {\n        window.location.reload();" in APP
    start = APP.rindex("\n", 0, APP.index("function buildDiffers(")) + 1
    script = (
        APP[start:APP.index("\n  }\n", start) + 4]
        + "const cases = [['abc123', 'abc123'], ['abc123', 'def456'], ['', 'def456'], ['abc123', undefined],\n"
        "  ['abc123', ''], ['abc123', null], ['abc123', 42], ['', '']];\n"
        + "process.stdout.write(JSON.stringify(cases.map(function (c) { return buildDiffers(c[0], c[1]); })));\n"
    )
    # Only two known, different builds call the page out of date: a page or a server without one never does.
    assert run_node(tmp_path, "build.js", script) == [False, True, False, False, False, False, False, False]


def test_the_email_test_button_says_it_sends_a_real_email():
    button = TREE.by_id("email-test")
    assert "Бодит" in button["text"] and "бодит и-мэйл" in button["attrs"]["title"]
    assert "on('email-test', 'click', onEmailTest);" in APP  # only the reader's own click sends it


# ---------------------------------------------------------------- «Шууд самбар» (stage 2 of the UI map)
# The chart's tools (the interval apart from the viewing range, the M15 note, the experimental forecast
# behind its toggle), the chart's stale note with «Дахин оролдох», the signal card's order with the closed
# «Үндэслэл», and the lower cards («Дараагийн мэдээ», «Сүүлийн дохио», today's count from the journal).


def js_part(name: str) -> str:
    """One top-level piece of app.js by its name: a function (plain or async) or a const."""
    for head in (f"\n  function {name}(", f"\n  async function {name}("):
        if head in APP:
            start = APP.index(head) + 1
            return APP[start:APP.index("\n  }\n", start) + 5]
    start = APP.index(f"\n  const {name} = ") + 1
    line_end = APP.index("\n", start)
    opener = APP[start:line_end].split("//")[0].rstrip()[-1]
    if opener in "{[":
        close = "\n  }" if opener == "{" else "\n  ]"
        return APP[start:APP.index("\n", APP.index(close, start) + len(close)) + 1]
    return APP[start:line_end + 1]


def js_parts(*names: str) -> str:
    return "".join(js_part(name) for name in names)


# Gold's market hours on the page (2026-12-23, the closed-market chart): the helpers that the markers, the boxes, the
# layers, the cone and the week panel now ask. A script that runs one of those takes them along; without a `market`
# block in its tick the market is open and nothing else changes (test_page_market.py tests the closed hours).
MARKET_PARTS = ("CLOSURE_WORDS", "CLOSED_FORECAST", "closureOf", "knownClosures", "marketState", "reopenWords", "marketSeconds",
                "candleEnd", "slotsTo", "barsUpTo", "closedAt", "candlePlace")


# Just enough of a DOM for the page's builders (el, icon, replaceChildren, textContent, attributes, classes).
FAKE_DOM = r"""
class FakeText { constructor(text) { this.textContent = String(text); } }
class FakeNode {
  constructor(tag) {
    this.tagName = String(tag).toUpperCase(); this.children = []; this.attrs = {}; this.className = '';
    this.ownText = ''; this.hidden = false; this.title = ''; this.listeners = {}; this.style = { setProperty() {} };
    const node = this;
    this.classList = {
      toggle(name, on) {
        const set = new Set(node.className.split(' ').filter(Boolean));
        if (on === undefined ? !set.has(name) : on) { set.add(name); } else { set.delete(name); }
        node.className = Array.from(set).join(' ');
      },
      contains(name) { return node.className.split(' ').indexOf(name) !== -1; },
    };
  }
  appendChild(child) { this.children.push(child); return child; }
  append(...list) { for (const c of list) { this.children.push(typeof c === 'string' ? new FakeText(c) : c); } }
  replaceChildren(...list) { this.children = []; this.ownText = ''; this.append(...list); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
  addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); }
  get textContent() { return this.ownText + this.children.map(function (c) { return c.textContent; }).join(''); }
  set textContent(v) { this.ownText = String(v); this.children = []; }
  all(test) {
    const out = [];
    const walk = function (n) { for (const c of n.children || []) { if (c instanceof FakeNode) { if (test(c)) { out.push(c); } walk(c); } } };
    walk(this);
    return out;
  }
  querySelectorAll(selector) { return this.all(function (c) { return selector === '[data-i]' && c.getAttribute('data-i') !== null; }); }
}
const document = { createElement: function (t) { return new FakeNode(t); }, createElementNS: function (ns, t) { return new FakeNode(t); } };
const nodes = {};
function $(id) { return nodes[id] || (nodes[id] = new FakeNode('div')); }
function isNum(value) { return typeof value === 'number' && Number.isFinite(value); }
function pick(table, key) { return Object.prototype.hasOwnProperty.call(table, key) ? table[key] : undefined; }
function safe(fn) { fn(); }
"""


def test_the_live_screen_has_its_chart_tools_card_order_and_lower_cards():
    # The interval («Интервал (лааны хэмжээ)») and the viewing range («Харах хүрээ») are two named controls.
    assert TREE.by_id("tf-label")["text"].strip() == "Интервал (лааны хэмжээ)"
    assert TREE.by_id("tf-quick")["attrs"]["aria-labelledby"] == "tf-label"
    assert TREE.by_id("range-label")["text"].strip() == "Өмнөх лаанууд"
    group = TREE.by_id("range-pick")
    assert group["attrs"]["aria-labelledby"] == "range-label" and group["attrs"]["role"] == "group"
    options = [n for n in TREE.nodes if group in n["parents"] and "data-range" in n["attrs"]]
    assert [(n["attrs"]["data-range"], n["text"].strip()) for n in options] == [
        ("30m", "30 мин"), ("1h", "1 цаг"), ("6h", "6 цаг"), ("1d", "1 өдөр"),
        ("2d", "2 өдөр"), ("5d", "5 өдөр"), ("all", "Бүгд")]
    assert all(n["tag"] == "button" and n["attrs"]["aria-pressed"] == "false" for n in options)
    manual = TREE.by_id("range-state")
    assert manual["text"].strip() == "Гараар" and "hidden" in manual["attrs"]
    # The note that the chart's interval is a view only sits beside the title, hidden on the signal interval.
    note = TREE.by_id("tf-note")
    assert "hidden" in note["attrs"] and TREE.by_id("chart-title")["parents"][-1] in note["parents"]
    # «Туршилтын таамаг»: a toggle, off before the script says otherwise, with a line saying what it shows.
    toggle = TREE.by_id("forecast-toggle")
    assert toggle["tag"] == "button" and toggle["attrs"]["aria-pressed"] == "false" and "Туршилтын таамаг" in toggle["text"]
    assert toggle["attrs"]["aria-describedby"] == "forecast-note" and "нуугдсан" in TREE.by_id("forecast-note")["text"]
    # The signal card: «Одоогийн дохио» is the first tab; the reasons are one closed fold under the card.
    tabs = [n for n in TREE.nodes if n["attrs"].get("role") == "tab"]
    assert [t["attrs"]["id"] for t in tabs] == ["tab-signal", "tab-swing"] and tabs[0]["attrs"]["aria-selected"] == "true"
    fold = TREE.by_id("reasons-fold")
    assert fold["tag"] == "details" and "open" not in fold["attrs"] and fold in TREE.by_id("reasons-body")["parents"]
    assert TREE.by_id("signal") in fold["parents"] and "Үндэслэл" in TREE.by_id("reasons-title")["text"]
    # Under the chart: the next news and the newest announced signals, with links to their screens.
    for ident in ("news-tile", "news-tile-stale", "news-tile-retry", "news-next-span", "recent", "recent-body",
                  "recent-msg", "today-tile", "today-source", "today-stale", "today-retry", "range-pick",
                  "forecast-toggle", "tf-note", "chart-notes", "reasons-fold"):
        assert TREE.screen_of(ident) == "live", ident
    links = {n["attrs"]["href"]: n["text"].strip() for n in TREE.nodes if n["tag"] == "a" and "card-link" in n["attrs"].get("class", "")}
    assert links == {"#calendar": "Календарь нээх →", "#history": "Бүх дохионы түүх →", "#research": "Таамгийн бүртгэл →"}
    assert "Симуляц" in TREE.by_id("recent")["text"] and "бодит арилжаа биш" in TREE.by_id("recent")["text"]
    assert "Зөвхөн зарласан" in TREE.by_id("today-source")["text"] and "журналаас" in TREE.by_id("today-source")["text"]
    assert "Өнөөдрийн дохио" in TREE.by_id("today-tile")["text"]
    # Each new control is wired through on() (a missing node never stops the boot).
    for wiring in ("on('range-pick', 'click',", "on('forecast-toggle', 'click', toggleForecast);",
                   # A row's time is a real button now (2026-12-04 review): a click, also from Enter / Space on it.
                   "on('reasons-fold', 'toggle',", "on('recent-body', 'click', onRecentPick);",
                   "on('news-tile-retry', 'click',", "on('today-retry', 'click',"):
        assert wiring in APP, wiring


def range_script() -> str:
    """The real «Харах хүрээ» code of app.js over a stand-in chart whose time scale applies a range a frame later."""
    return (
        FAKE_DOM
        + js_parts("STEP", "MONTHS", "RANGES", "RANGE_MIN_CANDLES", "RANGE_RIGHT_GAP", "RANGE_SETTLE_MS")
        + "function readStore() { return null; }\nconst STORE = { range: 'tradepilot.chart.range' };\n"
        + js_parts("storedRange", "rangeRow", "viewRange", "tfSeconds", "rangeReach", "spanWords", "rangeLimit",
                   "rangeShown", "rangeLogical", "noteViewWidth", "applyViewRange", "onViewRangeChange", "toChartTime")
        + "function renderViewRange() {}\n"
        "function screenShown() { return true; }\n"
        "const screens = { restoring: false };\n"
        "const fs = { held: null, heldUntil: 0 };\n"
        "let NOW = 1e12; Date.now = function () { return NOW; };\n"
        "const T0 = 1800000000;\n"
        "const chart = { api: null, bars: [], tf: 'M15', loadedTf: 'M15', shift: 8 * 3600 };\n"
        "function barsOf(tf, count) { const out = []; for (let i = 0; i < count; i += 1) { out.push({ time: T0 + i * tfSeconds(tf) }); } return out; }\n"
        "let px = 800; let applied = { from: 1200, to: 1304 }; let pending = null;\n"
        "const scale = {\n"
        "  width: function () { return px; },\n"
        "  getVisibleLogicalRange: function () { return { from: applied.from, to: applied.to }; },\n"
        "  setVisibleLogicalRange: function (r) { pending = { from: r.from, to: r.to }; },\n"
        "  resetTimeScale: function () { pending = { from: applied.to - 90, to: applied.to }; },\n"
        "  timeToIndex: function (t) { return (t - chart.shift - T0) / tfSeconds(chart.tf); },\n"
        "};\n"
        "chart.api = { timeScale: function () { return scale; } };\n"
        # The chart draws the range it was given in its next frame, and only then says that the range changed.
        "function frame() { if (pending) { applied = pending; pending = null; onViewRangeChange(); } }\n"
    )


def test_the_viewing_range_only_sets_the_visible_range_and_can_say_why_an_option_is_off_in_node(tmp_path):
    # Never a request, never another interval: the range code has no fetch, no candle load, no chart.tf write.
    for name in ("pickViewRange", "applyViewRange", "startView", "onViewRangeChange", "onChartSize", "renderViewRange",
                 "rangeLogical", "noteViewWidth"):
        body = js_part(name)
        for banned in ("loadCandles", "requestCandles", "getJSON", "fetch(", "chart.tf =", "pickTimeframe"):
            assert banned not in body, (name, banned)
    assert "startView(); // the chosen «Харах хүрээ» over these candles" in js_part("setBars")
    assert "viewRange.choice" not in js_part("pickTimeframe")  # the choice survives an interval change
    script = range_script() + (
        "const out = {};\n"
        "function limits(tf, count) { chart.tf = tf; chart.loadedTf = tf; chart.bars = barsOf(tf, count); const reach = rangeReach();\n"
        "  return RANGES.map(function (row) { return [row[0], rangeLimit(row[0], reach), rangeShown(row[0], reach)]; }); }\n"
        "out.m15 = limits('M15', 1300);\n"
        "out.m1 = limits('M1', 1500);\n"
        "out.h4 = limits('H4', 1500);\n"
        "out.d1 = limits('D1', 13);\n"
        "out.words = [spanWords(25 * 3600), spanWords(5.26 * 86400), spanWords(1800)];\n"
        "chart.tf = 'M15'; chart.loadedTf = 'M15'; chart.bars = barsOf('M15', 1300);\n"
        "out.six = rangeLogical('6h', scale); out.all = rangeLogical('all', scale);\n"
        "chart.tf = chart.loadedTf = 'M1'; chart.bars = barsOf('M1',1500); chart.bars[1499].closed=false;\n"
        "chart.coneSteps=30; out.cone = rangeLogical('30m',scale);\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "range_limits.js", script)
    assert got["m15"] == [["30m", "short", None]] + [[r, "", r] for r in ("1h", "6h", "1d", "2d", "5d", "all")]
    # 1500 M1 candles are 25 hours: 2 and 5 days do not fit (shown as all there is), with that reason.
    assert got["m1"] == [[r, "", r] for r in ("30m", "1h", "6h", "1d")] + [
        ["2d", "long", "all"], ["5d", "long", "all"], ["all", "", "all"]]
    assert got["cone"] == {"from": 1469.5, "to": 1531}
    # On H4 six hours are under three candles; on 13 D1 candles so are 6 h, 1 and 2 days.
    assert got["h4"][2] == ["6h", "short", None] and got["h4"][3] == ["1d", "", "1d"]
    assert [row[1] for row in got["d1"]] == ["short"] * 5 + ["", ""]
    assert got["words"] == ["25 цаг", "5.2 өдөр", "30 мин"]
    # 6 hours of M15 = the newest 24 candles, plus the chart's right gap; «Бүгд» starts at the first loaded candle.
    assert got["six"] == {"from": 1299 - 23 - 0.5, "to": 1299 + 4} and got["all"] == {"from": -0.5, "to": 1299 + 4}


def test_a_picked_range_is_not_taken_for_a_zoom_by_hand_in_node(tmp_path):
    # The chart applies a range in its next frame: read back at once it is still the old one. The page must
    # measure a later zoom against the range it asked for, or every pick would show «Гараар» at once.
    script = range_script() + (
        "chart.bars = barsOf('M15', 1300);\n"
        "const steps = [];\n"
        "function note(label) { steps.push([label, viewRange.manual, Math.round(viewRange.width * 100) / 100]); }\n"
        "viewRange.choice = '1d'; applyViewRange(); frame(); note('pick 1d');\n"
        "NOW += 2000; applied = { from: applied.from + 12, to: applied.to }; onViewRangeChange(); note('wheel zoom');\n"
        "viewRange.choice = '5d'; applyViewRange(); frame(); note('pick 5d');\n"
        "NOW += 2000; px = 1200; applied = { from: applied.to - 600, to: applied.to }; onViewRangeChange(); frame(); note('wider window');\n"
        "NOW += 2000; applied = { from: applied.from + 3, to: applied.to + 3 }; onViewRangeChange(); note('scroll');\n"
        "viewRange.choice = null; applyViewRange(); frame(); note('default zoom');\n"
        "NOW += 2000; applied = { from: applied.from - 40, to: applied.to }; onViewRangeChange(); note('zoom out');\n"
        "process.stdout.write(JSON.stringify(steps));\n"
    )
    steps = run_node(tmp_path, "range_manual.js", script)
    assert steps == [
        ["pick 1d", False, 99.5],  # 96 candles + half a candle + the right gap of 4
        ["wheel zoom", True, 99.5],  # «Гараар»
        ["pick 5d", False, 483.5],  # 480 candles + half a candle + the right gap
        ["wider window", False, 483.5],  # a resize keeps the span in view (put back), not a zoom
        ["scroll", False, 483.5],  # moving sideways keeps the width: still the choice
        ["default zoom", False, 90],
        ["zoom out", True, 90],
    ]


def test_the_interval_note_and_the_forecast_words_in_node(tmp_path):
    script = (
        FAKE_DOM
        + "function setText(node, text) { if (node && node.textContent !== text) { node.textContent = text; } }\n"
        + "function show(node, on) { if (node && node.hidden === on) { node.hidden = !on; } }\n"
        + "const chart = { tf: 'H1' }; const state = { timeframe: 'M15' }; let positionsOn = true;\n"
        + js_parts("ENTRY_INTERVALS", "SIGNAL_INTERVALS", "selectiveMode", "renderTfNote")
        + "const out = [];\n"
        "renderTfNote(); out.push([$('tf-note').textContent, $('tf-note').hidden]);\n"
        "positionsOn = false; renderTfNote(); out.push([$('tf-note').textContent, $('tf-note').hidden]);\n"
        "chart.tf = 'M15'; renderTfNote(); out.push([$('tf-note').textContent, $('tf-note').hidden]);\n"
        "chart.tf = 'M30'; renderTfNote(); out.push([$('tf-note').textContent, $('tf-note').hidden]);\n"
        "chart.tf = 'D1'; renderTfNote(); out.push([$('tf-note').textContent, $('tf-note').hidden]);\n"
        "state.tick = { selective_only: true }; chart.tf = 'M5'; renderTfNote(); out.push([$('tf-note').textContent, $('tf-note').hidden]);\n"
        "chart.tf = 'H1'; renderTfNote(); out.push([$('tf-note').textContent, $('tf-note').hidden]);\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    h1_positions, h1_signals, m15, m30, daily, strict_m5, strict_h1 = run_node(tmp_path, "tf_note.js", script)
    # Changed on purpose (2026-12-16): the announced signals are drawn on M15 only, so every other interval says so,
    # whatever «5/5 ба симуляц» is set to. In selective mode they are the admitted plans of M1, M5, M15 and M30.
    assert m15 == ["", True]
    assert h1_positions == h1_signals == m30 == daily == ["Дохионы интервал M15", False]
    assert strict_m5 == ["", True] and strict_h1 == ["Дохионы интервал M1, M5, M15, M30", False]
    assert 'id="zigzag-toggle"' not in PAGE and 'id="week-zigzag"' not in PAGE
    assert "writeStore(STORE.forecast, forecastPref.on ? '1' : '0');" in js_part("toggleForecast")
    assert "forecastPref.on" in js_part("syncForecast")
    assert "projection.points" in js_part("drawRangeCone")
    assert "snapshot.prediction" not in js_part("syncForecast") and "drawForecastSeries" not in APP
    assert "visible: false" in js_part("initRangeCone")


def test_the_signal_card_says_what_why_and_when_and_folds_the_reasons_once():
    # What (the title), why in one line (the score against ±3, or the filter), when it is checked again.
    hold = js_part("buildHold")
    assert "nodes: [sideRow('pause', 'muted', 'Дохио алга', false, sub), el('div', 'card-why', holdWhy(card)), next.node]," in hold
    blocked = js_part("buildBlocked")
    assert blocked.index("sideRow('stop', 'warn', title") < blocked.index("el('div', 'card-why', detail)") < blocked.index("next.node")
    signal = js_part("buildSignal")
    assert signal.index("signalWhy(card)") < signal.index("nodes.push(validity") < signal.index("levelBox('SL'")
    assert "BUY-д +3, SELL-д ' + MINUS + '3 хэрэгтэй, босгонд хүрээгүй." in js_part("holdWhy")
    # The score, the five conditions, the H1 score, RSI / ATR and the filter: only in «Үндэслэл», never twice.
    for name in ("buildHold", "buildBlocked", "buildExpired", "buildSignal"):
        assert "condNode(" not in js_part(name) and "metaText(" not in js_part(name), name
    reasons = js_part("renderReasons")
    assert "condNode(condition, false)" in reasons and "metaText(reasons)" in reasons and "'Шүүлтүүр: '" in reasons
    # Closed by default, open or closed as the reader left it.
    assert "fold.open = readStore(STORE.reasons) === '1';" in APP
    assert "writeStore(STORE.reasons, fold && fold.open ? '1' : '0');" in APP


def test_the_chart_keeps_its_candles_after_a_failed_load_and_offers_a_retry():
    load = js_part("loadCandles")
    # An answer of the wrong shape is a failure (the candles on screen stay), never an empty chart.
    assert "if (!body || typeof body !== 'object' || !Array.isArray(body.bars)) {" in load
    assert "chart.loadError = panelFailure(error);" in load
    bars = js_part("setBars")
    assert "chart.loadError = null;" in bars and "chart.okAt = nowSeconds();" in bars
    assert "chart.okAt = via === 'stream'" in js_part("applyList")  # the stream, a tick or a tail answer counts too
    stale = js_part("chartStaleWords")
    assert "' Хуучирсан · сүүлд амжилттай ' + fmtStampSec(chart.okAt, estimatedNow())" in stale
    note = js_part("renderChartNote")
    assert "} else if (chart.loadError) {" in note and "note[3] === 'retry' ? retryChart : null" in note
    assert note.count("chart.loadError ? 'retry' : null,") == 2  # lost or feed down: a failed load can still be asked again
    retry = js_part("retryChart")
    assert "chart.loading" in retry and "Date.now() - chart.startedAt < 1000" in retry  # one click, one request
    # .retry-btn: the keyboard stays near it when its note is drawn again (keepRetryFocus, 2026-12-04 review).
    assert "const button = el('button', 'btn btn-small note-action retry-btn', 'Дахин оролдох');" in js_part("noteNode")


def recent_script() -> str:
    return (
        FAKE_DOM
        + js_parts("MINUS", "DASH", "REQUEST_TIMEOUT_MS", "SVG_NS", "CIRCLE", "ICONS", "OUT_STATE", "UNCERTAIN_WHY",
                   "RECENT_ROWS")
        + "const state = { offset: 8, tick: null };\n"
        + "const NOW_S = 1795189800;\n"  # 2026-11-20 15:50 UTC: 23:50 in the display zone (UTC+8), the rows' day
        + "function estimatedNow() { return NOW_S; }\n"
        + "function markFocusedRows() {}\n"
        + "const retried = []; function retryPanel(job) { retried.push(job.name); }\n"
        + "function setText(node, text) { if (node && node.textContent !== text) { node.textContent = text; } }\n"
        + "function show(node, on) { if (node && node.hidden === on) { node.hidden = !on; } }\n"
        + js_parts("pad2", "shifted", "fmtClock", "fmtDay", "dayIndex", "fmtStamp", "fmtDateTime", "fmtSigned", "toneOf",
                   "fmtR", "fmtCount", "countOf", "zoneName", "el", "icon", "cell", "rowChartButton", "sideWord",
                   "outStateNode", "panelErrorText", "panelErrorNode", "staleWords", "staleNode", "outcomesAnswer",
                   "renderRecent", "renderToday")
    )


def test_the_recent_signals_and_todays_count_never_show_a_failure_as_empty_in_node(tmp_path):
    # «Сүүлийн дохио»: GET /api/outcomes, announced only, three rows (the backend's limit); today's tile from the
    # journal too (today + announced), never from the in-memory log with its replay.
    tick = js_part("panelTick")
    assert "outcomesUrl('all', 'all', 'announced') + '&limit=' + RECENT_ROWS + NO_REALISTIC" in tick and "const RECENT_ROWS = 3;" in APP
    assert "outcomesUrl('today', 'all', 'announced') + '&limit=' + TODAY_LIMIT + NO_REALISTIC" in tick
    assert "recent.data = outcomesAnswer(body, 'recent');" in tick and "today.data = outcomesAnswer(body, 'today');" in tick
    assert "state.snap.today" not in APP
    # A failed first /api/state no longer leaves every panel on «Ачаалж байна»: they are asked for after it failed.
    assert "if (!state.snap && snapshotJob.fails === 0) {" in tick
    rows = [
        {"side": "BUY", "signal_time": 1795189500, "outcome": {"state": "pending_entry"}},
        {"side": "SELL", "signal_time": 1795187700, "outcome": {"state": "loss", "net_r": -1.08}},
        {"side": "BUY", "signal_time": 1795180500, "outcome": {"state": "win", "net_r": 1.2, "resolved_by": "M1"}},
        {"side": "BUY", "signal_time": 1795170000, "outcome": {"state": "win", "net_r": 0.9}},
    ]
    good = {"stats": {"total": 4}, "rows": rows, "rows_total": 4, "feed": {"source": "binance", "symbol": "XAUUSDT"}}
    failure = {"kind": "http", "status": 503, "code": None}
    script = recent_script() + (
        "const out = {};\n"
        "function job(data, error) { return { name: 'recent', data: data, error: error, okServer: data ? NOW_S - 600 : null, viewKey: '', rows: null }; }\n"
        "const panels = {};\n"
        "function recent(data, error) { panels.recent = job(data, error); renderRecent(); const host = $('recent-body');\n"
        "  const all = host.all(function (n) { return n.tagName === 'BUTTON'; });\n"
        "  const rowButtons = all.filter(function (b) { return b.className === 'row-open'; });\n"
        "  return { text: host.textContent, rows: host.querySelectorAll('[data-i]').length,\n"
        "    rowTabindex: host.all(function (n) { return n.tagName === 'TR' && n.getAttribute('tabindex') !== null; }).length,\n"
        "    rowButtons: rowButtons.map(function (b) { return [b.textContent, b.type, b.getAttribute('aria-label')]; }),\n"
        "    buttons: all.filter(function (b) { return b.className !== 'row-open'; }).map(function (b) { return b.textContent; }) }; }\n"
        f"const good = {json.dumps(good)};\n"
        f"const failure = {json.dumps(failure)};\n"
        "out.loading = recent(null, null);\n"
        "out.failed = recent(null, failure);\n"
        "out.empty = recent({ stats: { total: 0 }, rows: [] }, null);\n"
        "out.rows = recent(good, null);\n"
        "out.stale = recent(good, failure);\n"
        "out.shapes = [null, {}, { stats: {} }, { stats: {}, rows: null }, { rows: [] }, { stats: {}, rows: [] }].map(function (b) {\n"
        "  try { outcomesAnswer(b, 'recent'); return 'ok'; } catch (e) { return 'thrown'; } });\n"
        "function today(data, error) { panels.today = { name: 'today', data: data, error: error, okServer: data ? NOW_S - 600 : null };\n"
        "  renderToday(); return [$('today-total').textContent, $('today-split').textContent, $('today-stale').hidden,\n"
        "    $('today-stale-text').textContent, $('today-tile').classList.contains('is-stale')]; }\n"
        "out.todayFailed = today(null, failure);\n"
        "out.todayRows = today({ stats: { total: 5 }, rows: good.rows.slice(0, 3), rows_total: 5 }, null);\n"
        "out.todayStale = today({ stats: { total: 0 }, rows: [], rows_total: 0 }, failure);\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "recent.js", script)
    assert got["loading"] == {"text": "Ачаалж байна", "rows": 0, "rowTabindex": 0, "rowButtons": [], "buttons": []}
    # No answer yet and a failure: the error with «Дахин оролдох», never «empty».
    assert got["failed"]["text"].startswith("Сүүлийн дохиог авч чадсангүй. Сервер энэ хэсгийг одоогоор өгч чадахгүй байна (503).")
    assert got["failed"]["buttons"] == ["Дахин оролдох"] and "Хоосон" not in got["failed"]["text"]
    # «Хоосон» only after a successful answer with 0 rows.
    assert got["empty"]["text"] == "Хоосон: сервер зарласан дохио хараахан алга." and got["empty"]["buttons"] == []
    assert got["rows"]["rows"] == 3 and "Хуучирсан" not in got["rows"]["text"]  # three rows of four
    # Each row's time is a real button (2026-12-04 review), named for a screen reader; the rows take no tab stop.
    assert got["rows"]["rowTabindex"] == 0 and got["rows"]["rowButtons"] == [
        ["23:45", "button", "2026.11.20 23:45 BUY дохиог график дээр харах"],
        ["23:15", "button", "2026.11.20 23:15 SELL дохиог график дээр харах"],
        ["21:15", "button", "2026.11.20 21:15 BUY дохиог график дээр харах"],
    ]
    assert "−1.08 R" in got["rows"]["text"] and "Ашигтай · M1" in got["rows"]["text"]
    # A failure with an earlier answer: the rows stay, marked «Хуучирсан» with the last success, and a retry.
    assert got["stale"]["text"].startswith("Хуучирсан · сүүлд амжилттай 23:40. Сүүлийн дохиог шинэчилж чадсангүй.")
    assert got["stale"]["rows"] == 3 and got["stale"]["buttons"] == ["Дахин оролдох"]
    assert got["shapes"] == ["thrown", "thrown", "thrown", "thrown", "thrown", "ok"]  # drawn only from a real answer
    # Today's tile: a failure is never a 0; the journal's total with the split of the rows read; stale with its time.
    assert got["todayFailed"] == ["—", "Өнөөдрийн тоог авч чадсангүй.", False,
                                  "Сервер энэ хэсгийг одоогоор өгч чадахгүй байна (503).", False]
    assert got["todayRows"] == ["5", "2 BUY · 1 SELL (эхний 3 мөрөөр)", True, "", False]
    assert got["todayStale"][0] == "0" and got["todayStale"][2] is False and got["todayStale"][4] is True
    assert got["todayStale"][3].startswith("Хуучирсан · сүүлд амжилттай 23:40. ")


# ---------------------------------------------------------------- «Дохионы түүх» (stage 3 of the UI map)
# Labelled filters; the counts from the server's stats over every row of the filter, «Зарласан» and «Дахин тооцсон»
# apart (stats_by_origin); rows 50 at a time with «1–50 / нийт N» and «Цааш»; a refresh reloads page 1 only and
# joins the rows loaded before (joinPages); the 0-row state with «Шүүлтүүр цэвэрлэх»; the row dialog with
# «График дээр харах» (feed check, fill / TP / SL / exit drawn); failure and stale states; answer shapes checked.


def test_the_history_screen_has_labelled_filters_a_pager_an_empty_state_and_a_row_dialog():
    for group, label, word in (("out-period", "out-period-label", "Хугацаа"), ("out-side", "out-side-label", "Чиглэл"),
                               ("out-origin", "out-origin-label", "Дохионы гарал")):
        assert TREE.by_id(label)["text"].strip() == word  # a visible name, not only an aria-label
        assert TREE.by_id(group)["attrs"]["aria-labelledby"] == label and "aria-label" not in TREE.by_id(group)["attrs"]
    origin_all = next(n for n in TREE.nodes if n["attrs"].get("data-origin") == "all")
    assert origin_all["text"].strip() == "Бүх гарал"
    pager = TREE.by_id("out-pager")
    assert "hidden" in pager["attrs"] and TREE.by_id("out-count") in [n for n in TREE.nodes if pager in n["parents"]]
    assert TREE.by_id("out-more")["tag"] == "button" and TREE.by_id("out-more")["text"].strip() == "Цааш"
    empty = TREE.by_id("out-empty")
    assert "hidden" in empty["attrs"] and TREE.by_id("out-reset")["text"].strip() == "Шүүлтүүр цэвэрлэх"
    assert empty in TREE.by_id("out-reset")["parents"]
    # The row dialog: a native <dialog> named by its title, which takes the focus (tabindex -1).
    dialog = TREE.by_id("out-dialog")
    assert dialog["tag"] == "dialog" and dialog["attrs"]["aria-labelledby"] == "out-dialog-title" and "open" not in dialog["attrs"]
    title = TREE.by_id("out-dialog-title")
    assert title["tag"] == "h2" and title["attrs"]["tabindex"] == "-1" and dialog in title["parents"]
    assert TREE.by_id("out-dialog-chart")["text"].strip() == "График дээр харах" and TREE.by_id("out-dialog-close")["text"].strip() == "Хаах"
    assert TREE.by_id("out-dialog-msg")["attrs"]["role"] == "status"
    # The reference log's own failure line; the E1 block on «Судалгаа» with its scope said.
    assert "hidden" in TREE.by_id("log-status")["attrs"] and TREE.by_id("log-retry")["text"].strip() == "Дахин оролдох"
    assert "Бүх хугацаа · зөвхөн зарласан дохио" in TREE.by_id("research-e1")["text"]
    assert "Зарласан дохио ба симуляц · бодит арилжааны түүх биш" in TREE.by_id("screen-history")["text"]
    # Wiring (through on(): a missing node never stops the boot) and the requests.
    for wiring in ("on('out-rows', 'click', onOutRowPick);", "on('out-more', 'click', loadMore);",
                   "chooseOutFilter('all', 'all', 'all');", "on('out-dialog', 'close', onOutDialogClose);",
                   "on('out-dialog-chart', 'click', onOutDialogChart);", "on('log-retry', 'click',"):
        assert wiring in APP, wiring
    tick = js_part("panelTick")
    assert "outcomesUrl(period, side, origin) + '&limit=' + OUT_PAGE" in tick and "outcomesPage(body, OUT_PAGE, true);" in tick
    assert "takeOutPage(page);" in tick and "markersFromOut" not in tick
    assert "if (wantsGrades() && panelDue(e1, PANEL_EVERY_MS.e1))" in tick and "outcomesUrl('all', 'all', 'announced') + '&limit=1' + NO_REALISTIC" in tick
    more = js_part("loadMore")
    assert "'&before=' + encodeURIComponent(cursor)" in more and "CURSOR_RE.test(out.cursor)" in more
    assert "if (key !== outKey() || cursor !== out.cursor || !out.rows || !out.data) {" in more  # a moved-on list drops it
    assert "const OUT_PAGE = 50;" in APP and "OUT_ROWS_SHOWN" not in APP
    # The dialog belongs to «Дохионы түүх»: it closes when another screen shows.
    show_screen = js_part("showScreen")
    assert "if (before === 'history') {" in show_screen and "closeOutDialog(true);" in show_screen
    # «График дээр харах»: the feed check first, then the dialog closes and the chart moves (the interval may change).
    chart = js_part("onOutDialogChart")
    assert chart.index("rowFeedProblem(row, outDialog.feed)") < chart.index("closeOutDialog(true);") < chart.index(
        "showOnChart(row, { autoTf: true });")
    after = js_part("focusAfterLoad")
    assert "if (!reach.ok && !reach.loading && focus.autoTf && reach.suggest) {" in after and "pickTimeframe(reach.suggest);" in after
    # Each automatic step is to a longer interval (focusReach suggests only longer ones); a reader's own pick stops it.
    assert "if (focus.autoTf && focus.autoTarget !== null && chart.tf !== focus.autoTarget) {" in after
    assert "if (!(step > (STEP[chart.tf] || 0)) || !tfSupported(tf)) {" in js_part("focusReach")
    # A filter change starts from its own page 1 and drops an older «Цааш».
    choose = js_part("chooseOutFilter")
    for line in ("out.rows = null;", "out.cursor = null;", "out.extra = false;", "more.seq += 1;", "more.busy = false;"):
        assert line in choose, line


def paging_script() -> str:
    return (
        "function isNum(value) { return typeof value === 'number' && Number.isFinite(value); }\n"
        + js_parts("OUT_PAGE", "CURSOR_RE", "STAT_ORIGINS", "statsShape", "outcomesAnswer", "outcomesPage", "olderRow",
                   "joinPages", "appendPage")
        + "function rowAt(i) { return { id: 'r1-BUY-' + (2000000000 - i * 900), signal_time: 2000000000 - i * 900 }; }\n"
        + "function rows(from, to) { const out = []; for (let i = from; i < to; i += 1) { out.push(rowAt(i)); } return out; }\n"
        + "function cursorOf(row) { return row.signal_time + ':' + row.id; }\n"
        + "function ids(list) { return list.map(function (r) { return r.id; }); }\n"
    )


def test_a_refresh_reloads_page_one_and_keeps_the_loaded_pages_consistent_in_node(tmp_path):
    script = paging_script() + r"""
const out = {};
function page(list, total, next, start) {
  return { rows: list, rows_total: total, next_before: next, period: { name: 'all', start: start === undefined ? null : start } };
}
function view(j) { return { n: j.rows.length, unique: new Set(ids(j.rows)).size, first: j.rows.length ? j.rows[0].id : null,
  last: j.rows.length ? j.rows[j.rows.length - 1].id : null, cursor: j.cursor, extra: j.extra, restarted: j.restarted }; }
const loaded = rows(0, 100); // page 1 and one «Цааш» of a 150-row filter
const cursor = cursorOf(loaded[99]);
// Nothing past page 1 was loaded: the new page 1 is the list.
out.first = view(joinPages(null, null, null, page(rows(0, 50), 150, cursorOf(rowAt(49)))));
// Nothing changed: the same 100 rows, «Цааш» goes on from row 99.
out.same = view(joinPages(loaded, cursor, 150, page(rows(0, 50), 150, cursorOf(rowAt(49)))));
// A new signal on top: page 1 is it plus rows 0..48; row 49 is kept under it, once.
const fresh = { id: 'r1-SELL-2000000900', signal_time: 2000000900 };
out.newer = view(joinPages(loaded, cursor, 150, page([fresh].concat(rows(0, 49)), 151, cursorOf(rowAt(48)))));
// An outcome changed on page 1: the new copy is drawn (the row on both is taken from the new page 1).
const changed = rows(0, 50); changed[3] = Object.assign({}, changed[3], { state: 'win' });
const j = joinPages(loaded, cursor, 150, page(changed, 150, cursorOf(rowAt(49))));
out.changed = [j.rows[3].state || null, j.rows.length];
// The 30-day window moved past rows 95..149: those loaded go, and nothing is left for «Цааш».
out.window = view(joinPages(loaded, cursor, 150, page(rows(0, 50), 95, cursorOf(rowAt(49)), rowAt(94).signal_time)));
// The total grew by more than page 1 shows (a replay row written into an older stretch): start again from page 1.
out.unexplained = view(joinPages(loaded, cursor, 150, page(rows(0, 50), 151, cursorOf(rowAt(49)))));
// The end had been reached (cursor null) and a row is now missing from the list: start again.
const all = rows(0, 150); all.splice(120, 1);
out.missing = view(joinPages(all, null, 150, page(rows(0, 50), 150, cursorOf(rowAt(49)))));
out.complete = view(joinPages(rows(0, 150), null, 150, page(rows(0, 50), 150, cursorOf(rowAt(49)))));
// Page 1 now holds every row (next_before null): the list is page 1 alone.
out.fits = view(joinPages(loaded, cursor, 150, page(rows(0, 40), 40, null)));
// «Цааш»: only rows older than the last one drawn, each once.
out.append = view({ rows: appendPage(rows(0, 50), { rows: [rowAt(10), rowAt(49)].concat(rows(50, 99)) }), cursor: null });
// Ties on the signal time are broken by the id, descending (as the server orders them).
out.tie = [olderRow({ id: 'r1-BUY-5', signal_time: 5 }, { id: 'r1-SELL-5', signal_time: 5 }),
  olderRow({ id: 'r1-SELL-5', signal_time: 5 }, { id: 'r1-BUY-5', signal_time: 5 }), olderRow(rowAt(1), rowAt(0))];
process.stdout.write(JSON.stringify(out));
"""
    got = run_node(tmp_path, "paging.js", script)
    row = lambda i: f"r1-BUY-{2000000000 - i * 900}"  # noqa: E731
    cursor = f"{2000000000 - 99 * 900}:{row(99)}"
    assert got["first"] == {"n": 50, "unique": 50, "first": row(0), "last": row(49), "cursor": f"{2000000000 - 49 * 900}:{row(49)}",
                            "extra": False, "restarted": False}
    assert got["same"] == {"n": 100, "unique": 100, "first": row(0), "last": row(99), "cursor": cursor, "extra": True, "restarted": False}
    assert got["newer"] == {"n": 101, "unique": 101, "first": "r1-SELL-2000000900", "last": row(99), "cursor": cursor,
                            "extra": True, "restarted": False}
    assert got["changed"] == ["win", 100]
    assert got["window"] == {"n": 95, "unique": 95, "first": row(0), "last": row(94), "cursor": None, "extra": True, "restarted": False}
    assert got["unexplained"]["restarted"] is True and got["unexplained"]["n"] == 50 and got["unexplained"]["extra"] is False
    assert got["missing"]["restarted"] is True and got["missing"]["n"] == 50
    assert got["complete"] == {"n": 150, "unique": 150, "first": row(0), "last": row(149), "cursor": None, "extra": True,
                               "restarted": False}
    assert got["fits"] == {"n": 40, "unique": 40, "first": row(0), "last": row(39), "cursor": None, "extra": False, "restarted": False}
    assert got["append"]["n"] == 99 and got["append"]["unique"] == 99 and got["append"]["last"] == row(98)
    assert got["tie"] == [True, False, True]


def test_an_outcomes_page_is_drawn_only_from_the_expected_shape_in_node(tmp_path):
    stats = {"total": 2, "n_closed": 1, "pending_entry": 0, "no_entry": 0, "open": 1, "win": 1, "loss": 0, "breakeven": 0,
             "uncertain": 0, "win_rate": 1.0, "avg_net_r": 1.2, "no_entry_share": 0.0}
    zero = {**stats, "total": 0, "n_closed": 0, "open": 0, "win": 0, "win_rate": None, "avg_net_r": None, "no_entry_share": None}
    good = {"stats": stats, "stats_by_origin": {"live": stats, "late": zero, "replay": zero}, "rows_total": 2,
            "next_before": None, "rows": [{"id": "r1-BUY-2", "signal_time": 2}, {"id": "r1-BUY-1", "signal_time": 1}]}
    cases = {
        "good": good,
        "cursor": {**good, "next_before": "1:r1-BUY-1"},
        "no_by_origin": {k: v for k, v in good.items() if k != "stats_by_origin"},
        "no_replay": {**good, "stats_by_origin": {"live": stats, "late": zero}},
        "total_mismatch": {**good, "rows_total": 3},
        "bad_cursor": {**good, "next_before": "1:r1 BUY"},
        "text_count": {**good, "stats": {**stats, "win": "1"}},
        "rate_text": {**good, "stats": {**stats, "win_rate": "100%"}},
        "row_no_id": {**good, "rows": [{"signal_time": 2}, {"id": "r1-BUY-1", "signal_time": 1}]},
        "row_no_time": {**good, "rows": [{"id": "r1-BUY-2"}, {"id": "r1-BUY-1", "signal_time": 1}]},
        "short_first": {**good, "rows": good["rows"][:1]},  # page 1 must hold min(limit, rows_total) rows
        "rows_null": {**good, "rows": None},
        "null": None,
    }
    script = paging_script() + (
        f"const cases = {json.dumps(cases)};\n"
        "const out = {};\n"
        "for (const name of Object.keys(cases)) {\n"
        "  try { outcomesPage(cases[name], 50, true); out[name] = 'ok'; } catch (e) { out[name] = 'thrown'; }\n"
        "}\n"
        "try { outcomesPage(cases.short_first, 50, false); out.later_page = 'ok'; } catch (e) { out.later_page = 'thrown'; }\n"
        "try { outcomesPage(cases.good, 1, false); out.over_limit = 'ok'; } catch (e) { out.over_limit = 'thrown'; }\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "page_shape.js", script)
    assert got.pop("good") == got.pop("cursor") == got.pop("later_page") == "ok"
    assert got.pop("over_limit") == "thrown"
    assert set(got.values()) == {"thrown"}, got  # every other shape is a failure (shown as one), never «empty» or 0


def history_script() -> str:
    return (
        FAKE_DOM
        + js_parts("MINUS", "DASH", "EN_DASH", "REQUEST_TIMEOUT_MS", "SVG_NS", "CIRCLE", "ICONS", "SOURCE_NAMES", "OUT_COUNTS",
                   "OUT_STATE", "EXIT_WORDS", "ORIGIN_BADGES", "ORIGIN_NAMES", "PERIOD_WORDS", "UNCERTAIN_WHY", "OUT_PAGE",
                   "GRADE_LETTERS", "GRADE_REASONS", "GRADE_LEGACY", "REAL_MEASURES", "REAL_WORDS", "REAL_UNPAIRED_WORDS",
                   "REAL_UNCERTAIN_WHY")
        + "const state = { offset: 8, tick: null, source: { name: 'binance', symbol: 'XAUUSDT' }, timeframe: 'M15' };\n"
        + "const NOW_S = 1795189800;\n"  # 2026-11-20 15:50 UTC: 23:50 in the display zone (UTC+8)
        + "function estimatedNow() { return NOW_S; }\n"
        + "function markFocusedRows() {}\n"
        + "const retried = []; function retryPanel(job) { retried.push(job.name); }\n"
        + "function setText(node, text) { if (node && node.textContent !== text) { node.textContent = text; } }\n"
        + "function show(node, on) { if (node && node.hidden === on) { node.hidden = !on; } }\n"
        + js_parts("pad2", "shifted", "fmtClock", "fmtDay", "dayIndex", "fmtStamp", "fmtDateTime", "fmtPrice", "fmtSigned",
                   "toneOf", "fmtR", "fmtPct", "fmtCount", "countOf", "zoneName", "sourceName", "sourceFull", "el", "icon",
                   "cell", "sideWord", "outStateNode", "exitText", "referenceNode", "swingFlagsText", "originNode", "originsText",
                   "gradeLetter", "isLegacyGrade", "gradeTitle", "gradeCell", "panelErrorText", "panelErrorNode", "staleWords",
                   "staleNode", "STAT_ORIGINS", "statsShape", "SIDE_KEYS", "SIDE_REST", "OUT_COUNTS_WORDS", "sideStats",
                   "sidePair", "sideLine", "originCard", "outStatsNodes",
                   "outRowNode", "outDividerNode", "renderOutcomes", "outDialog",
                   "signedFrom", "costWords", "fillWords", "exitWords", "settleWords", "feedWords", "detailItem",
                   "outDetailNodes", "feedMismatch", "rowFeedProblem",
                   # «Илүү бодит нөхцөлөөр тооцвол» (2026-12-21): drawn by renderOutcomes, listed in the row dialog.
                   "realisticCheck", "realPairLine", "realCard", "realisticNodes", "renderRealistic", "realOrderStart",
                   "realStateNode", "realDetailItems")
    )


def outcome_stats(total, closed, win, rate, avg, **counts):
    base = {"total": total, "n_closed": closed, "pending_entry": 0, "no_entry": 0, "open": 0, "win": win,
            "loss": closed - win, "breakeven": 0, "uncertain": 0, "win_rate": rate, "avg_net_r": avg, "no_entry_share": 0.0}
    return {**base, **counts}


def test_each_origin_card_says_how_many_buy_and_sell_won_and_lost_in_node(tmp_path):
    # 2026-12-16, the owner's request: per origin, BUY and SELL apart (stats_by_origin_side), never one blended rate.
    # live: BUY 10 = 6 won, 2 lost, 1 even, 1 still open; SELL 7 = 2 won, 4 lost, 1 waiting to enter.
    live_buy = outcome_stats(10, 9, 6, 0.6667, 0.5, breakeven=1, loss=2, open=1)
    live_sell = outcome_stats(7, 6, 2, 0.3333, -0.2, pending_entry=1)
    live = outcome_stats(17, 15, 8, 0.5333, 0.224, open=1, pending_entry=1, breakeven=1, loss=6)
    replay_buy, replay_sell = outcome_stats(90, 88, 40, 0.4545, 0.1, no_entry=2), outcome_stats(70, 69, 37, 0.5362, 0.2, no_entry=1)
    replay = outcome_stats(160, 157, 77, 0.4904, 0.141, no_entry=3)
    zero = outcome_stats(0, 0, 0, None, None, no_entry_share=None)
    page = {"label": "simulation", "cost": {"usd": 0.3, "label": "тооцоолсон зардал"}, "origin": "all",
            "origins": ["live", "late", "replay"], "side": "all", "period": {"name": "all", "start": None, "end": None},
            "feed": {"source": "binance", "symbol": "XAUUSDT", "timeframe": "M15"}, "stats": replay,
            "stats_by_origin": {"live": live, "late": zero, "replay": replay},
            "stats_by_origin_side": {"live": {"BUY": live_buy, "SELL": live_sell}, "late": {"BUY": zero, "SELL": zero},
                                     "replay": {"BUY": replay_buy, "SELL": replay_sell}},
            "rows_total": 160, "next_before": None, "rows": []}
    no_sell = {**page, "stats_by_origin_side": {**page["stats_by_origin_side"], "live": {"BUY": live, "SELL": zero}}}
    buy_only = {**page, "side": "BUY", "stats_by_origin": {"live": live_buy, "late": zero, "replay": replay_buy},
                "stats_by_origin_side": {"live": {"BUY": live_buy, "SELL": zero}, "late": {"BUY": zero, "SELL": zero},
                                         "replay": {"BUY": replay_buy, "SELL": zero}}}
    not_adding_up = {**page, "stats_by_origin_side": {**page["stats_by_origin_side"],
                                                      "live": {"BUY": live_buy, "SELL": live_buy}}}
    pages = {"all": page, "buy": buy_only, "noSell": no_sell, "wrongSum": not_adding_up,
             "old": {k: v for k, v in page.items() if k != "stats_by_origin_side"},
             "bad": {**page, "stats_by_origin_side": {"live": {"BUY": live_buy}}}}
    script = history_script() + (
        f"const pages = {json.dumps(pages)};\n"
        "const panels = {};\n"
        "function lines(name) {\n"
        "  const data = pages[name];\n"
        "  panels.out = { name: 'out', data: data, rows: [], cursor: null, extra: false, loadedAt: null, note: '', error: null,\n"
        "    okServer: NOW_S - 600, viewKey: '' };\n"
        "  panels.outMore = { busy: false, error: null };\n"
        "  renderOutcomes();\n"
        "  const lines = $('out-stats').all(function (n) { return n.className === 'origin-card-side'; }).map(function (n) { return n.textContent; });\n"
        "  return lines.concat($('out-stats').textContent.includes('BUY / SELL задаргааг серверийн хариунаас уншиж чадсангүй') ? ['BAD'] : []);\n"
        "}\n"
        "process.stdout.write(JSON.stringify({ all: lines('all'), buy: lines('buy'), noSell: lines('noSell'), old: lines('old'),\n"
        "  bad: lines('bad'), wrongSum: lines('wrongSum') }));\n"
    )
    got = run_node(tmp_path, "sides.js", script)
    # The parts add up to the total («бусад» names the rest), and the rate carries its n.
    assert got["all"] == [
        "BUY 10 дохио: ашигтай 6 · алдагдалтай 2 · тэнцсэн 1 · бусад 1 (нээлттэй 1) · win rate 66.7% (n = 9)",
        "SELL 7 дохио: ашигтай 2 · алдагдалтай 4 · бусад 1 (орохыг хүлээж буй 1) · win rate 33.3% (n = 6)",
        "BUY 90 дохио: ашигтай 40 · алдагдалтай 48 · бусад 2 (оролтгүй дууссан 2) · win rate 45.5% (n = 88)",
        "SELL 70 дохио: ашигтай 37 · алдагдалтай 32 · бусад 1 (оролтгүй дууссан 1) · win rate 53.6% (n = 69)",
    ]  # «Зарласан» then «Дахин тооцсон»; «Хоцорсон» has no rows and no card
    assert got["buy"] == [got["all"][0], got["all"][2]]  # a side filter: that side only
    assert got["noSell"][1] == "SELL: дохио алга" and "BAD" not in got["noSell"]  # no zeros dressed up as counts
    assert got["old"] == []  # an older server: no side lines, the cards as before
    assert got["bad"] == got["wrongSum"] == ["BAD"]  # there but of another shape, or not adding up: said in words


def test_the_history_counts_come_from_the_server_never_blend_origins_and_failures_are_never_empty_in_node(tmp_path):
    live = outcome_stats(17, 15, 8, 0.5333, 0.224)
    replay = outcome_stats(160, 157, 77, 0.4904, 0.141)
    late = outcome_stats(1, 1, 0, 0.0, -1.08)
    blended = outcome_stats(178, 173, 85, 0.4913, 0.152)  # what one blended win rate would say: never shown
    rows = [
        {"id": "r1-BUY-1795189500", "side": "BUY", "signal_time": 1795189500, "origin": "live", "zone_low": 4200.1,
         "zone_high": 4201.0, "outcome": {"state": "pending_entry"}},
        {"id": "r1-SELL-1795187700", "side": "SELL", "signal_time": 1795187700, "origin": "replay", "zone_low": 4210.0,
         "zone_high": 4211.0, "outcome": {"state": "loss", "net_r": -1.08, "fill_price": 4210.5, "exit_reason": "sl",
                                          "exit_price": 4214.0, "exit_time": 1795189000}},
        {"id": "r1-BUY-1795180500", "side": "BUY", "signal_time": 1795180500, "origin": "late", "zone_low": 4190.0,
         "zone_high": 4191.0, "outcome": {"state": "win", "net_r": 1.2, "resolved_by": "M1"}},
    ]
    page_all = {"label": "simulation", "cost": {"usd": 0.3, "label": "тооцоолсон зардал"}, "origin": "all",
                "origins": ["live", "late", "replay"], "side": "all", "period": {"name": "all", "start": None, "end": None},
                "feed": {"source": "binance", "symbol": "XAUUSDT", "timeframe": "M15"}, "stats": blended,
                "stats_by_origin": {"live": live, "late": late, "replay": replay}, "rows_total": 178,
                "next_before": "1795180500:r1-BUY-1795180500", "rows": rows}
    page_announced = {**page_all, "origin": "announced", "origins": ["live"], "stats": live, "rows_total": 17, "rows": rows[:1]}
    zero = outcome_stats(0, 0, 0, None, None, no_entry_share=None)
    page_empty = {**page_all, "origin": "announced", "origins": ["live"], "period": {"name": "7d", "start": 1794585000,
                  "end": 1795189800}, "stats": zero, "stats_by_origin": {"live": zero, "late": zero, "replay": zero},
                  "rows_total": 0, "next_before": None, "rows": []}
    page_widest_empty = {**page_empty, "origin": "all", "period": {"name": "all", "start": None, "end": None}}
    failure = {"kind": "http", "status": 503, "code": None}
    script = history_script() + (
        f"const pages = {json.dumps({'all': page_all, 'announced': page_announced, 'empty': page_empty, 'widest': page_widest_empty})};\n"
        f"const failure = {json.dumps(failure)};\n"
        "const panels = {};\n"
        "function draw(o) {\n"
        "  const data = o.data ? pages[o.data] : null;\n"
        "  panels.out = { name: 'out', data: data, rows: o.rows ? o.rows : (data ? data.rows : null), cursor: data ? data.next_before : null,\n"
        "    extra: Boolean(o.extra), loadedAt: o.extra ? NOW_S - 120 : null, note: o.note || '', error: o.error || null,\n"
        "    okServer: data ? NOW_S - 600 : null, viewKey: '' };\n"
        "  panels.outMore = { busy: false, error: o.moreError || null };\n"
        "  renderOutcomes();\n"
        "  const b = function (id) { return $(id).all(function (n) { return n.tagName === 'BUTTON'; }).map(function (x) { return x.textContent; }); };\n"
        "  return { stats: $('out-stats').textContent, status: $('out-status').textContent, statusHidden: $('out-status').hidden,\n"
        "    statusButtons: b('out-status'), statsButtons: b('out-stats'), cards: $('out-stats').all(function (n) { return n.getAttribute('data-origin') !== null; }).map(function (n) { return n.getAttribute('data-origin'); }),\n"
        "    rows: $('out-rows').querySelectorAll('[data-i]').length, divider: $('out-rows').children.map(function (n) { return n.className; }).indexOf('out-divider'),\n"
        "    dividerText: ($('out-rows').children.find(function (n) { return n.className === 'out-divider'; }) || { textContent: '' }).textContent,\n"
        "    wrap: !$('out-wrap').hidden, pager: !$('out-pager').hidden, count: $('out-count').textContent, more: $('out-more').textContent,\n"
        "    moreShown: !$('out-more').hidden, moreMsg: $('out-more-msg').textContent, empty: !$('out-empty').hidden,\n"
        "    emptyText: $('out-empty-text').textContent, reset: !$('out-reset').hidden, stale: $('outcomes').classList.contains('is-stale') };\n"
        "}\n"
        "const out = {};\n"
        "out.loading = draw({});\n"
        "out.failed = draw({ error: failure });\n"
        "out.all = draw({ data: 'all' });\n"
        "out.announced = draw({ data: 'announced' });\n"
        "out.stale = draw({ data: 'all', error: failure });\n"
        "out.empty = draw({ data: 'empty' });\n"
        "out.widest = draw({ data: 'widest' });\n"
        "out.moreFailed = draw({ data: 'all', moreError: failure });\n"
        "out.extra = draw({ data: 'announced', extra: true, rows: pages.all.rows.slice(0, 1).concat(pages.all.rows.slice(1)) });\n"
        "out.note = draw({ data: 'all', note: 'Жагсаалтыг эхнээс нь ачааллаа.' });\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "history.js", script)
    # Loading and a failure without an earlier answer: different words, never «Хоосон», nothing drawn.
    assert got["loading"]["stats"] == "Ачаалж байна" and not got["loading"]["wrap"] and not got["loading"]["pager"]
    assert got["failed"]["stats"].startswith("Дохионы үр дүнг авч чадсангүй. Сервер энэ хэсгийг одоогоор өгч чадахгүй байна (503).")
    assert got["failed"]["statsButtons"] == ["Дахин оролдох"] and not got["failed"]["empty"] and not got["failed"]["wrap"]
    # The counts are the server's over all 178 rows (three rows drawn), each origin apart; no blended win rate.
    a = got["all"]
    assert a["stats"].startswith("178 дохио энэ шүүлтүүрт") and a["cards"] == ["live", "replay", "late"]
    assert "53.3%" in a["stats"] and "49.0%" in a["stats"] and "0.0%" in a["stats"] and "49.1%" not in a["stats"]
    assert "(n = 15 хаагдсан)" in a["stats"] and "(n = 157 хаагдсан)" in a["stats"] and "нэг нийлбэр win rate гаргахгүй" in a["stats"]
    assert a["rows"] == 3 and a["count"] == "1–3 / нийт 178" and a["moreShown"] and a["more"] == "Цааш" and not a["empty"]
    assert a["statusHidden"] and not a["stale"] and a["divider"] == -1
    # «Зөвхөн зарласан»: the filter's own counts (the announced signals), and what was left out, in words.
    n = got["announced"]
    assert n["cards"] == ["live"] and "Энд тоологдоогүй: дахин тооцсон 160, хоцорсон 1 дохио" in n["stats"]
    assert "53.3%" in n["stats"] and "(n = 15 хаагдсан)" in n["stats"] and "49.0%" not in n["stats"]  # the announced numbers only
    # A failed refresh keeps the answer, marked «Хуучирсан» with the last success, and offers a retry.
    s = got["stale"]
    assert s["status"].startswith("Хуучирсан · сүүлд амжилттай 23:40. Дохионы үр дүнг шинэчилж чадсангүй")
    assert s["statusButtons"] == ["Дахин оролдох"] and s["rows"] == 3 and s["stale"] and s["cards"] == ["live", "replay", "late"]
    # «Хоосон» only after a successful answer with no rows, with a way out of the filter (none when nothing filters).
    e = got["empty"]
    assert e["empty"] and e["emptyText"].startswith("Хоосон: энэ шүүлтүүрт зарласан дохио алга.") and e["reset"]
    assert not e["pager"] and not e["wrap"] and e["stats"].startswith("0 дохио энэ шүүлтүүрт")
    assert got["widest"]["emptyText"] == "Хоосон: журналд дохио хараахан алга." and not got["widest"]["reset"]
    # A failed «Цааш»: the rows stay, the button asks again, the reason in words.
    m = got["moreFailed"]
    assert m["more"] == "Дахин оролдох" and m["moreMsg"] == "Дараагийн 50 мөрийг авч чадсангүй. Сервер энэ хэсгийг одоогоор өгч чадахгүй байна (503)."
    assert m["rows"] == 3
    # Rows loaded with «Цааш» sit under a line that says they are not refreshed; the count covers all drawn.
    x = got["extra"]
    assert x["rows"] == 3 and x["divider"] == 1 and "«Цааш»-аар 23:48-д ачаалсан" in x["dividerText"] and x["count"] == "1–3 / нийт 17"
    assert "Жагсаалтыг эхнээс нь ачааллаа." in got["note"]["status"] and not got["note"]["statusHidden"]


def test_the_row_dialog_lists_every_field_and_the_chart_refuses_another_feed_in_node(tmp_path):
    row = {
        "id": "r1-BUY-1795180500", "side": "BUY", "signal_time": 1795180500, "expires_at": 1795182300, "origin": "replay",
        "source": "binance", "entry": 4200.0, "zone_low": 4199.5, "zone_high": 4200.5, "sl": 4195.0, "tp": 4210.0,
        "sl_distance": 5.0, "tp_distance": 10.0, "grade": "B", "grade_reason": "before_phase8",
        "outcome": {"state": "win", "fill_price": 4199.8, "fill_time": 1795181400, "stop_loss": 4194.8, "take_profit": 4209.8,
                    "exit_price": 4209.8, "exit_time": 1795187700, "exit_reason": "tp", "gross_r": 2.0, "net_r": 1.94,
                    "costs": 0.3, "resolved_by": "M1"},
        "reference": {"label": "reference", "kind": "tp", "time": 1795186800, "counted_in_pnl": False},
    }
    uncertain = {**row, "outcome": {"state": "uncertain", "uncertain_reason": "fine_tie", "uncertain_time": 1795183200}}
    no_entry = {**row, "origin": "live", "outcome": {"state": "no_entry"}, "reference": {"kind": None}}
    feed = {"source": "binance", "symbol": "XAUUSDT", "timeframe": "M15"}
    script = history_script() + (
        f"const row = {json.dumps(row)}; const uncertain = {json.dumps(uncertain)}; const noEntry = {json.dumps(no_entry)};\n"
        f"const feed = {json.dumps(feed)};\n"
        "function text(list) { const box = new FakeNode('div'); box.append(...list); return box; }\n"
        "function terms(box) { return box.all(function (n) { return n.tagName === 'DT'; }).map(function (n) { return n.textContent; }); }\n"
        "const full = text(outDetailNodes(row, feed, NOW_S));\n"
        "const out = { terms: terms(full), text: full.textContent, uncertain: text(outDetailNodes(uncertain, feed, NOW_S)).textContent,\n"
        "  noEntry: text(outDetailNodes(noEntry, feed, NOW_S)) };\n"
        "out.noEntryTerms = terms(out.noEntry); out.noEntry = out.noEntry.textContent;\n"
        "out.refuse = [rowFeedProblem(row, feed), rowFeedProblem(Object.assign({}, row, { source: 'twelvedata' }), feed),\n"
        "  rowFeedProblem(row, Object.assign({}, feed, { symbol: 'PAXGUSDT' })), rowFeedProblem(row, Object.assign({}, feed, { timeframe: 'H1' })),\n"
        "  rowFeedProblem(Object.assign({}, row, { source: '' }), Object.assign({}, feed, { source: 'csv' }))];\n"
        "state.source = { name: '', symbol: '' }; out.unknown = rowFeedProblem(Object.assign({}, row, { source: '' }), Object.assign({}, feed, { source: 'csv' }));\n"
        # The row's own symbol (source_symbol, 2026-12-04) against its answer's feed, even with the chart's feed unknown.
        "out.rowSymbol = [rowFeedProblem(Object.assign({}, row, { source_symbol: 'PAXGUSDT' }), feed),\n"
        "  rowFeedProblem(Object.assign({}, row, { source_symbol: 'XAUUSDT' }), feed)];\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "dialog.js", script)
    assert got["terms"] == ["Цаг", "Гарал", "Орох бүс", "TP / SL (симуляц, орсон үнээс)", "TP / SL (жишиг үнээс)", "Орсон", "Гарсан",
                            "Үр дүн", "Шийдсэн", "Жишиг түвшний хүрэлт", "Зэрэглэл", "Эх үүсвэр"]
    t = got["text"]
    for part in ("Симуляц · бодит арилжаа биш", "2026.11.20 21:15 (Улаанбаатар) · хүчинтэй 21:45 хүртэл",
                 "Дахин тооцсон Сервер асах үед түүхээс дахин тооцсон: энэ удаа зарлаагүй, өмнөх ажиллалтад зарлагдсан байж магадгүй.",
                 "4199.50–4200.50 · жишиг үнэ 4200.00", "TP 4209.80 (+10.00) · SL 4194.80 (−5.00)",
                 "TP 4210.00 (+10.00) · SL 4195.00 (−5.00)", "4199.80 · 2026.11.20 21:30", "TP · 4209.80 · 2026.11.20 23:15",
                 "цэвэр +1.94 R · бохир +2.00 R · зардал 0.30 USD/oz (≈ 0.06 R)",
                 "M1 лаагаар: нэг M15 лаанд хоёр үйл явдал давхцсаныг 1 минутын лаагаар шийдсэн",
                 "TP-д хүрсэн · 23:00 · ашиг, алдагдлын тоонд орохгүй", "B: зэрэглэл эхлэхээс өмнөх", "Binance · XAUUSDT · M15"):
        assert part in t, part
    assert "Тодорхойгүй: Нэг M1 лаанд ч хоёр үйл явдал давхцсан тул аль нь түрүүлснийг мэдэх боломжгүй." in got["uncertain"]
    # Not filled: no simulation levels, the reason in words.
    assert "TP / SL (симуляц, орсон үнээс)" not in got["noEntryTerms"] and "Ороогүй: хүчинтэй хугацаанд үнэ орох бүсэд хүрээгүй" in got["noEntry"]
    same, other_source, other_symbol, other_tf, other_answer = got["refuse"]
    assert same == ""
    assert other_source == "Энэ дохио өөр эх үүсвэрийнх (twelvedata): график дээр зурахгүй."  # plain words (2026-12-04)
    assert other_symbol.startswith("Энэ дохио өөр эх үүсвэрийнх (binance PAXGUSDT), график Binance XAUUSDT ханшийг харуулж байна")
    assert other_tf == "Энэ дохио H1 дүрмийнх, одоогийн дохионы дүрэм M15: график дээр зурахгүй."
    assert other_answer.startswith("Энэ дохио өөр эх үүсвэрийнх (csv XAUUSDT)")
    assert got["unknown"] == ""  # the chart's feed not known yet: no difference is assumed
    assert got["rowSymbol"] == ["Энэ дохио өөр эх үүсвэрийнх (binance PAXGUSDT): график дээр зурахгүй.", ""]


def test_show_on_chart_draws_the_fill_tp_sl_and_exit_of_a_journal_row_in_node(tmp_path):
    focus = js_part("focusSignal")
    for line in ("'TP (симуляц)'", "'SL (симуляц)'", "'Орсон'", "'TP (жишиг)'", "'SL (жишиг)'", "safe(updateMarkers);"):
        assert line in focus, line
    assert "for (const marker of focusMarkers(log)) {" in js_part("updateMarkers") and "safe(updateMarkers);" in js_part("clearFocus")
    row = {"id": "r1-BUY-1795180500", "side": "BUY", "signal_time": 1795180500, "entry": 4200.0, "zone_low": 4199.5,
           "zone_high": 4200.5, "sl": 4195.0, "tp": 4210.0,
           "outcome": {"state": "win", "fill_price": 4199.8, "fill_time": 1795181400, "stop_loss": 4194.8,
                       "take_profit": 4209.8, "exit_price": 4209.8, "exit_time": 1795187700, "exit_reason": "tp", "net_r": 1.94}}
    log_row = {"side": "BUY", "time": 1795180500, "zone_low": 4199.5, "zone_high": 4200.5, "sl": 4195.0, "tp": 4210.0,
               "outcome": {"kind": "tp", "time": 1795186800}}
    script = (
        "function isNum(value) { return typeof value === 'number' && Number.isFinite(value); }\n"
        "function pick(table, key) { return Object.prototype.hasOwnProperty.call(table, key) ? table[key] : undefined; }\n"
        + js_parts("STEP", "MONTHS", "WEEK_OFFSET", "EXIT_WORDS")
        + "const COLOR = { history: 'lime', up: 'teal', down: 'rose', muted: 'grey' };\n"
        + "const chart = { loadedTf: 'M15', shift: 0, index: new Map() };\n"
        + "for (let t = 1795176000; t < 1795190000; t += 900) { chart.index.set(t, 0); }\n"
        + js_parts("candleOpen", "nextOpen", "toChartTime", "markerOf", "focusRowOf", "focusMarkers", *MARKET_PARTS)
        + "const focus = { row: null }; const state = {}; chart.bars = Array.from(chart.index.keys(), function (time) { return { time: time }; });\n"
        + f"const row = {json.dumps(row)}; const logRow = {json.dumps(log_row)};\n"
        + "const out = {};\n"
        "focus.row = focusRowOf(row); out.sim = focus.row.sim; out.markers = focusMarkers([]);\n"
        "out.inLog = focusMarkers([logRow]).map(function (m) { return m.id; });\n"
        "out.logSim = focusRowOf(logRow).sim;\n"
        "chart.index.delete(1795187700); out.noExitCandle = focusMarkers([logRow]).map(function (m) { return m.id; });\n"
        "out.openRow = focusRowOf(Object.assign({}, row, { outcome: { state: 'open', fill_price: 4199.8, fill_time: 1795181400, stop_loss: 4194.8, take_profit: 4209.8 } })).sim;\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "focus.js", script)
    assert got["sim"] == {"fill": 4199.8, "fillTime": 1795181400, "tp": 4209.8, "sl": 4194.8, "exit": 4209.8,
                          "exitTime": 1795187700, "reason": "tp"}
    signal, fill, exit_ = got["markers"]
    assert signal["id"] == "focus:signal" and signal["shape"] == "arrowUp" and signal["time"] == 1795180500
    assert fill == {"time": 1795181400, "position": "atPriceMiddle", "price": 4199.8, "shape": "circle", "color": "lime",
                    "text": "Орсон", "id": "focus:fill", "size": 1}
    assert exit_["position"] == "atPriceMiddle" and exit_["price"] == 4209.8 and exit_["shape"] == "square"
    assert exit_["color"] == "teal" and exit_["text"] == "Гарсан · TP" and exit_["time"] == 1795187700
    assert got["inLog"] == ["focus:fill", "focus:exit"]  # the log already draws its arrow: not twice
    assert got["logSim"] is None  # a reference-log row has no simulation: its reference levels are drawn
    assert got["noExitCandle"] == ["focus:fill"]  # a point is drawn only on a loaded candle
    assert got["openRow"]["exit"] is None and got["openRow"]["fill"] == 4199.8


# ---------------------------------------------------------------- stage 4 of the UI map: «Судалгаа», «Календарь», «Тохиргоо»
# The research records with only the server's numbers; the calendar with the release time, the watch window and the
# mode apart, an event dialog and the digest as a fold; the settings with the data status and the real e-mail button
# (never pressed here: only its words are run); the shared failure states (a failed fetch is never empty or 0, a stale
# answer says «Хуучирсан · сүүлд амжилттай HH:MM»), answer shapes, the MT5 list race and the display-zone fix.


def test_the_research_calendar_and_settings_screens_have_their_parts():
    # «Судалгаа»: the backtest first, then E1, the grades and the forecast's record, under the lead line; «Дохионы чанар»
    # (S1 beside C0, 2026-12-10) full width under them.
    research = [n["attrs"]["id"] for n in TREE.nodes if n["tag"] == "section" and n["attrs"].get("id", "").startswith("research-")]
    assert research == ["research-bt", "research-e1", "research-grades", "research-forecast", "research-quality", "research-ledger"]
    for ident in ("research-forecast", "forecast-eval", "bt", "out-shadow", "out-grades"):
        assert TREE.screen_of(ident) == "research", ident
    assert "Давуу тал батлагдаагүй · симуляц, бодит арилжаа биш" in PAGE
    assert "Таамгийн үнэлгээ" in TREE.by_id("research-forecast")["text"]
    # «Календарь»: the mode on its own badge beside the provider; the event dialog; the AI digest folded, closed.
    for ident in ("news-mode-badge", "digest-fold", "digest-state"):
        assert TREE.screen_of(ident) == "calendar", ident
    # The event dialog opens from «Календарь» and from the «Дараагийн мэдээ» tile's «Дэлгэрэнгүй» (2026-12-04 review):
    # it sits outside every screen, since a dialog inside a hidden screen would not show.
    for ident in ("news-dialog", "news-dialog-title", "news-dialog-body", "news-dialog-close"):
        assert TREE.screen_of(ident) is None, ident
    more = TREE.by_id("news-tile-more")
    assert TREE.screen_of("news-tile-more") == "live" and more["tag"] == "button" and "hidden" in more["attrs"]
    assert more["text"].strip() == "Дэлгэрэнгүй" and TREE.by_id("news-tile") in more["parents"]
    assert "openNewsDialog(panels.news.tileEvent, event.currentTarget);" in APP
    assert "show($('news-tile-more'), shownEvent !== null);" in js_part("renderNewsTile")
    assert "hidden" in TREE.by_id("news-mode-badge")["attrs"]
    dialog = TREE.by_id("news-dialog")
    assert dialog["tag"] == "dialog" and dialog["attrs"]["aria-labelledby"] == "news-dialog-title"
    assert TREE.by_id("news-dialog-title")["attrs"]["tabindex"] == "-1" and TREE.by_id("news-dialog-close")["text"].strip() == "Хаах"
    fold = TREE.by_id("digest-fold")
    assert fold["tag"] == "details" and "open" not in fold["attrs"] and fold in TREE.by_id("digest-body")["parents"]
    # The section headings stay out of <summary> (2026-12-04 review: a summary is a button to assistive technology,
    # whose children some browsers flatten, so a heading inside it drops out of heading navigation).
    for heading, section, fold_id in (("digest-title", "digest", "digest-fold"), ("log-title", "log", "log-fold")):
        node = TREE.by_id(heading)
        assert node["tag"] == "h2" and TREE.by_id(section) in node["parents"], heading
        assert TREE.by_id(fold_id) not in node["parents"] and not any(n["tag"] == "summary" for n in node["parents"]), heading
    assert not re.search(r"<summary[^>]*>(?:(?!</summary>).)*<h[1-6]", PAGE, re.S)
    # «Тохиргоо»: the data status card and the parts drawn from /api/state with «Дахин оролдох».
    for ident in ("data-status", "data-status-list", "data-status-snap", "data-status-retry", "alerts-status", "alerts-retry",
                  "email-test-note"):
        assert TREE.screen_of(ident) == "settings", ident
    assert TREE.by_id("data-status-list")["tag"] == "dl" and "Өгөгдлийн төлөв" in TREE.by_id("data-status")["text"]
    for box, retry in (("data-status-snap", "data-status-retry"), ("alerts-status", "alerts-retry"),
                       ("reasons-status", "reasons-retry"), ("rules-stale", "rules-retry")):
        assert "hidden" in TREE.by_id(box)["attrs"] and TREE.by_id(retry)["text"].strip() == "Дахин оролдох", box
    assert TREE.screen_of("reasons-status") == "live" and TREE.by_id("reasons-fold") in TREE.by_id("reasons-status")["parents"]
    assert TREE.screen_of("rules-stale") == "live" and TREE.by_id("rules-tile") in TREE.by_id("rules-stale")["parents"]
    # The real e-mail button says so on the button, in its title and in a line it is described by.
    button = TREE.by_id("email-test")
    assert button["attrs"]["aria-describedby"] == "email-test-note" and "бодит и-мэйл" in TREE.by_id("email-test-note")["text"]
    # Wiring through on(); leaving «Календарь» closes the event dialog; «Тохиргоо» draws its data status at once.
    for wiring in ("on('news-list', 'click', onNewsRowPick);", "on('news-dialog', 'close', onNewsDialogClose);",
                   "on('news-dialog-close', 'click',", "on('digest-fold', 'toggle',",
                   "for (const id of ['alerts-retry', 'reasons-retry', 'rules-retry', 'data-status-retry']) {"):
        assert wiring in APP, wiring
    show_screen = js_part("showScreen")
    assert "closeNewsDialog(true);" in show_screen and "safe(renderDataStatus);" in show_screen
    assert "safe(renderDataStatus); // «Өгөгдлийн төлөв» while «Тохиргоо» shows" in js_part("watchdog")
    # Nothing from the map's demo.
    for word in ("Демо", "демо", "scenario", "selftest", "Deposit", "NFT"):
        assert word not in PAGE and word not in APP, word


def test_the_email_test_goes_through_the_shared_post_helper_and_says_when_the_result_is_unknown_in_node(tmp_path):
    handler = js_part("onEmailTest")
    # The shared POST helper with its time limit; no direct request() or fetch; only the reader's click calls it.
    assert "await postJSON('/api/notify/test');" in handler and "request(" not in handler and "fetch(" not in handler
    assert APP.count("onEmailTest") == 2  # its definition and on('email-test', 'click', onEmailTest)
    post = js_part("postJSON")
    assert "REQUEST_TIMEOUT_MS" in post and "if (body !== undefined) {" in post
    # The words of each answer, run in node (nothing is sent: the function only reads an answer).
    script = (
        "function isNum(value) { return typeof value === 'number' && Number.isFinite(value); }\n"
        + js_parts("REQUEST_TIMEOUT_MS", "emailTestWords")
        + "const cases = [\n"
        "  [{ status: 200, data: { ok: true } }, null], [{ status: 200, data: { ok: false } }, null],\n"
        "  [{ status: 200, data: null }, null], [{ status: 200, data: {} }, null], [{ status: 409, data: null }, null],\n"
        "  [{ status: 500, data: null }, null], [null, new Error('timeout')], [null, new TypeError('Failed to fetch')],\n"
        "  [{ status: 429, data: null, retryAfter: 42 }, null], [{ status: 429, data: null }, null],\n"
        "];\n"
        "process.stdout.write(JSON.stringify(cases.map(function (c) { return emailTestWords(c[0], c[1]); })));\n"
    )
    got = run_node(tmp_path, "email.js", script)
    assert got[0] == ["Туршилтын бодит и-мэйл илгээгдлээ.", "ok"]
    assert got[1] == ["И-мэйл илгээж чадсангүй. SMTP тохиргоог шалгана уу.", "bad"]
    # A 200 that cannot be read, a time-out or a lost connection: it is not known whether the e-mail went out.
    for words in (got[2], got[3], got[6], got[7]):
        assert words[1] == "bad" and "и-мэйл илгээгдсэн эсэх тодорхойгүй" in words[0], words
    assert got[6][0].startswith("Сервер 15 секундэд хариу өгсөнгүй")
    assert got[4] == ["И-мэйл тохируулаагүй байна.", "bad"] and got[5] == ["Илгээж чадсангүй (алдааны код 500).", "bad"]
    # One test e-mail a minute (2026-12-17): a 429 says to wait, never that the sending failed.
    assert got[8] == ["Туршилтын и-мэйл саяхан илгээсэн. 42 секундийн дараа дахин оролдоно уу.", "bad"]
    assert got[9][0].startswith("Туршилтын и-мэйл саяхан илгээсэн. 60 секундийн")


def mt5_script() -> str:
    return (
        FAKE_DOM
        + js_parts("MINUS", "DASH", "REQUEST_TIMEOUT_MS", "SVG_NS", "CIRCLE", "ICONS", "MT5_FLAGS", "mt5")
        + "class AuthError extends Error {}\n"
        + "const state = { offset: 8, leaving: false };\n"
        + "const NOW_S = 1795189800;\n"
        + "function estimatedNow() { return NOW_S; }\n"
        + "function nowSeconds() { return NOW_S; }\n"
        + "function setText(node, text) { if (node && node.textContent !== text) { node.textContent = text; } }\n"
        + "function show(node, on) { if (node && node.hidden === on) { node.hidden = !on; } }\n"
        + "function retryPanel() { throw new Error('the MT5 list has its own retry'); }\n"
        + js_parts("pad2", "shifted", "fmtClock", "fmtDay", "dayIndex", "fmtStamp", "fmtStampSec", "fmtPrice", "fmtSigned",
                   "fmtCount", "countOf", "el", "icon", "cell", "panelFailure", "panelErrorText", "panelErrorNode", "staleWords",
                   "staleNode", "mt5ListShape", "loadMt5List", "retryMt5List", "renderMt5List")
        + "let NOW_MS = 1e12; Date.now = function () { return NOW_MS; };\n"
        "const pending = [];\n"
        "function getJSON(path) { return new Promise(function (resolve, reject) { pending.push({ path, resolve, reject }); }); }\n"
        "function flush() { return new Promise(function (r) { setTimeout(r, 0); }); }\n"
        "function reading(time, bid) { return { time: time, mt5_bid: bid, mt5_ask: bid + 0.13, source_bid: bid - 0.5, source_ask: bid - 0.37,\n"
        "  bid_diff: 0.5, ask_diff: 0.5, mid_diff: 0.5, flag: null, origin: 'web' }; }\n"
        "function rows() { return $('mt5-list').all(function (n) { return n.tagName === 'TR'; }).length - 1; }\n"
        "function buttons() { return $('mt5-progress').all(function (n) { return n.tagName === 'BUTTON'; }); }\n"
        "const progress = { readings: 1, left_out: 0, target: 20, hours: 1, min_hours: 6, done: false };\n"
    )


def test_the_mt5_list_draws_only_the_newest_answer_so_a_saved_check_appears_in_node(tmp_path):
    save = js_part("sendMt5")
    # After a check (saved, perhaps saved, or an answer that cannot be read) the list is asked for again, forced.
    assert save.count("loadMt5List(true);") == 3 and "mt5.listAt = 0;" not in save
    assert "'Хариуг уншиж чадсангүй: хадгалагдсан эсэхийг доорх жагсаалтаас шалгана уу.'" in save
    assert "safe(loadMt5List);" in js_part("showScreen")  # «Тохиргоо» opening: not forced (at most every 10 s)
    script = mt5_script() + (
        "(async function () {\n"
        "  const out = {};\n"
        "  loadMt5List(); loadMt5List();\n"  # «Тохиргоо» opens, twice at once: one request
        "  out.loading = $('mt5-progress').textContent;\n"
        "  out.afterOpen = pending.length;\n"
        "  loadMt5List(true);\n"  # a check was saved meanwhile: a second request, the first still on its way
        "  out.afterSave = pending.length;\n"
        "  pending[1].resolve({ readings: [reading(NOW_S - 5, 4062.08), reading(NOW_S - 600, 4060.5)], progress: progress });\n"
        "  await flush();\n"
        "  pending[0].resolve({ readings: [reading(NOW_S - 600, 4060.5)], progress: progress });\n"  # the older answer, late
        "  await flush();\n"
        "  out.rows = rows(); out.newest = $('mt5-list').textContent.indexOf('4062.08') !== -1;\n"
        "  const failure = new Error('HTTP 503'); failure.status = 503;\n"
        "  loadMt5List(true); pending[2].reject(failure); await flush();\n"
        "  out.stale = $('mt5-progress').textContent; out.staleRows = rows(); out.dimmed = $('mt5-list').classList.contains('is-stale');\n"
        "  const retry = buttons(); out.retryButtons = retry.map(function (b) { return b.textContent; });\n"
        "  retry[0].listeners.click[0](); out.afterRetry = pending.length;\n"
        "  pending[3].resolve({}); await flush();\n"  # an answer of the wrong shape: a failure, the list stays
        "  out.badShape = $('mt5-progress').textContent; out.badShapeRows = rows();\n"
        "  mt5.list = { data: null, busy: false, seq: 0, error: null, okServer: null }; mt5.listKey = ''; NOW_MS += 20000;\n"
        "  loadMt5List(); pending[4].resolve({ progress: progress }); await flush();\n"  # no list yet and no readings field
        "  out.noData = $('mt5-progress').textContent; out.noDataShown = !$('mt5-list').hidden;\n"
        "  loadMt5List(true); pending[5].resolve({ readings: [], progress: null }); await flush();\n"
        "  out.empty = $('mt5-progress').textContent;\n"
        "  process.stdout.write(JSON.stringify(out));\n"
        "})();\n"
    )
    got = run_node(tmp_path, "mt5_list.js", script)
    assert got["loading"] == "Ачаалж байна" and got["afterOpen"] == 1 and got["afterSave"] == 2
    # The late older answer never overwrites the newer list: the saved reading stays on screen.
    assert got["rows"] == 2 and got["newest"] is True
    # A failed refresh keeps the list, marked «Хуучирсан» with the last success, and its own «Дахин оролдох».
    assert got["stale"].startswith("Хуучирсан · сүүлд амжилттай 23:50. Сүүлийн уншилтуудыг шинэчилж чадсангүй")
    assert "(503)" in got["stale"] and got["staleRows"] == 2 and got["dimmed"] is True
    assert got["retryButtons"] == ["Дахин оролдох"] and got["afterRetry"] == 4
    assert got["badShape"].startswith("Хуучирсан") and "Серверийн хариуг уншиж чадсангүй." in got["badShape"] and got["badShapeRows"] == 2
    # Without a list: the error line, never an empty list; «Хоосон» only after a real answer with no reading.
    assert got["noData"].startswith("Сүүлийн уншилтуудыг авч чадсангүй. Серверийн хариуг уншиж чадсангүй.") and got["noDataShown"] is False
    assert "Хоосон" not in got["noData"]
    assert got["empty"] == "Хоосон: энэ эх үүсвэрийн уншилт хараахан алга."


def research_script() -> str:
    return (
        FAKE_DOM
        + js_parts("MINUS", "DASH", "EN_DASH", "REQUEST_TIMEOUT_MS", "SVG_NS", "CIRCLE", "ICONS", "GRADE_LETTERS",
                   "GRADE_REASONS", "PANEL_FAIL_PAUSE_MS", "PANEL_RETRY_MIN_MS", "PANEL_RETRY_MAX_MS", "VARIANTS",
                   "COST_WORDS", "BACKTEST_REPORT")
        + "class AuthError extends Error {}\n"
        + "const state = { offset: 8, leaving: false };\n"
        + "const NOW_S = 1795189800;\n"
        + "function estimatedNow() { return NOW_S; }\n"
        + "let SERVER_NOW = NOW_S - 600; function nowSeconds() { return SERVER_NOW; }\n"
        + "function setText(node, text) { if (node && node.textContent !== text) { node.textContent = text; } }\n"
        + "function show(node, on) { if (node && node.hidden === on) { node.hidden = !on; } }\n"
        + "const retried = []; function retryPanel(job) { retried.push(job.name); }\n"
        + js_parts("pad2", "shifted", "fmtClock", "fmtDay", "dayIndex", "fmtStamp", "fmtDateTime", "fmtSigned", "toneOf",
                   "fmtR", "fmtPct", "fmtCount", "countOf", "zoneName", "fmtInterval", "el", "icon", "cell", "panelFailure",
                   "panelErrorText", "panelErrorNode", "staleWords", "staleNode", "runPanelJob", "takeGrades",
                   "gradeReasonsText", "gradeHeadCell", "renderGrades", "costKey", "gateRows", "btHours", "renderBacktest")
        + "let answers = [];\n"
        "function getJSON() { const next = answers.shift(); return next instanceof Error ? Promise.reject(next) : Promise.resolve(next); }\n"
        "function job(name) { return { name: name, data: null, at: 0, busy: false, fail: 0, seq: 0, error: null, retryAt: 0, okServer: null, viewKey: '' }; }\n"
        "const panels = { grades: job('grades'), bt: job('bt') };\n"
        "function texts(id) { const box = $(id); return { text: box.textContent, rows: box.all(function (n) { return n.tagName === 'TR'; }).length,\n"
        "  buttons: box.all(function (n) { return n.tagName === 'BUTTON'; }).map(function (b) { return b.textContent; }),\n"
        "  stale: box.classList.contains('is-stale') }; }\n"
    )


def test_the_grades_keep_their_last_table_when_the_journal_cannot_be_read_and_the_backtest_says_stale_in_node(tmp_path):
    grades_ok = {"available": True, "by_grade": {
        "available": True, "grades_started_at": 1795100000, "graded_signals": 3, "legacy_signals": 9,
        "grades": {"A": {"stats": {"total": 2, "n_closed": 2, "win_rate": 0.5, "avg_net_r": 0.4}, "reasons": {"agrees": 2}},
                   "B": {"stats": {"total": 1, "n_closed": 0, "win_rate": None, "avg_net_r": None}, "reasons": {"neutral": 1}},
                   "C": {"stats": {"total": 0, "n_closed": 0}, "reasons": {}}}}}
    grades_off = {"available": True, "by_grade": {"available": False, "reason": "journal_unavailable"}}
    backtest = {"available": True, "status": {"current": "experimental", "F1": "experimental", "F2": "experimental"},
                "gate": {"current": {"0.30": {"met": True, "interval": "includes 0"}}},
                "results": {"current": {"0.30": {"last_30": {"n_closed": 615, "win_rate": 0.457, "win_rate_ci": [0.418, 0.496],
                                                             "avg_net_r": 0.039, "avg_net_r_ci": [-0.051, 0.13],
                                                             "max_drawdown_r": 37.7}}}},
                "costs": [{"usd_per_oz": 0.3}]}
    script = research_script() + (
        "(async function () {\n"
        "  const out = {};\n"
        f"  answers = [{json.dumps(grades_ok)}, {json.dumps(grades_off)}];\n"
        "  await runPanelJob(panels.grades, '/api/stats', takeGrades); renderGrades(); out.first = texts('out-grades');\n"
        "  SERVER_NOW = NOW_S;\n"
        "  await runPanelJob(panels.grades, '/api/stats', takeGrades); renderGrades(); out.off = texts('out-grades');\n"
        "  out.code = panels.grades.error && panels.grades.error.code;\n"
        "  panels.grades = job('grades');\n"
        f"  answers = [{json.dumps(grades_off)}, {{ available: true }}];\n"
        "  await runPanelJob(panels.grades, '/api/stats', takeGrades); renderGrades(); out.offFirst = texts('out-grades');\n"
        "  await runPanelJob(panels.grades, '/api/stats', takeGrades); out.shape = panels.grades.error && panels.grades.error.kind;\n"
        "  const failure = new Error('HTTP 503'); failure.status = 503;\n"
        f"  answers = [{json.dumps(backtest)}, failure];\n"
        "  SERVER_NOW = NOW_S - 600;\n"
        "  await runPanelJob(panels.bt, '/api/backtest', function (b) { panels.bt.data = b; }); renderBacktest(); out.bt = texts('bt-body');\n"
        "  await runPanelJob(panels.bt, '/api/backtest', function (b) { panels.bt.data = b; }); renderBacktest(); out.btStale = texts('bt-body');\n"
        "  process.stdout.write(JSON.stringify(out));\n"
        "})();\n"
    )
    got = run_node(tmp_path, "research.js", script)
    # The table, with n per grade and no interval made up.
    assert got["first"]["rows"] == 4 and "Хуучирсан" not in got["first"]["text"] and got["first"]["stale"] is False
    assert "Интервал тооцоогүй · хаагдсан A n = 2, B n = 0, C n = 0." in got["first"]["text"]
    # by_grade available:false is a failure of that request: the last good table stays, marked «Хуучирсан».
    off = got["off"]
    assert off["text"].startswith("Зэрэглэлээр: зарласан дохионы симуляцБүх хугацааХуучирсан · сүүлд амжилттай 23:40. ")
    assert "Дохионы журналын файлыг (data/signals.db) уншиж чадсангүй" in off["text"] and off["rows"] == 4
    assert off["buttons"] == ["Дахин оролдох"] and off["stale"] is True and got["code"] == "journal_unavailable"
    # Without a good table: the error line with «Дахин оролдох», never «no grades»; a body without by_grade: a shape failure.
    assert got["offFirst"]["rows"] == 0 and got["offFirst"]["buttons"] == ["Дахин оролдох"]
    assert "Зэрэглэлийн статистикийг авч чадсангүй. Дохионы журналын файлыг" in got["offFirst"]["text"]
    assert got["shape"] == "shape"
    # The backtest: its table with the server's 95% intervals; a failed refresh keeps it under «Хуучирсан».
    assert got["bt"]["rows"] == 2 and "45.7% [41.8% … 49.6%]" in got["bt"]["text"] and "Хуучирсан" not in got["bt"]["text"]
    assert got["btStale"]["text"].startswith("Хуучирсан · сүүлд амжилттай 23:40. Backtest-ийн дүнг шинэчилж чадсангүй")
    assert got["btStale"]["rows"] == 2 and got["btStale"]["stale"] is True and got["btStale"]["buttons"] == ["Дахин оролдох"]


def forecast_eval_script() -> str:
    return (
        FAKE_DOM
        + js_parts("MINUS", "DASH", "EN_DASH", "SVG_NS", "CIRCLE", "ICONS", "FORECAST_POINTS", "FORECAST_SCOPE", "MAX_TIME",
                   "FORECAST_MIN_CALLS", "FORECAST_Z95", "SNAPSHOT_FAILS_SHOWN")
        + "const state = { offset: 8, snap: null };\n"
        + "const NOW_S = 1795189800;\n"
        + "function estimatedNow() { return NOW_S; }\n"
        + "const snapshotJob = { fails: 0, okServer: null };\n"
        + "const forecastPref = { on: false };\n"
        + "const view = { forecastEvalKey: null };\n"
        + "function refreshSnapshot() {}\n"
        + js_parts("pad2", "shifted", "fmtClock", "fmtDay", "dayIndex", "fmtStamp", "fmtDate", "fmtPercent", "fmtCount", "el",
                   "icon", "detailItem", "hitRateFloor", "forecastSkill", "forecastRecordText", "snapshotFailing",
                   "snapshotStatusText", "snapStatusNode", "renderForecastEval")
        + "function shown() { view.forecastEvalKey = null; renderForecastEval(); const box = $('forecast-eval');\n"
        "  return { text: box.textContent, buttons: box.all(function (n) { return n.tagName === 'BUTTON'; }).map(function (b) { return b.textContent; }),\n"
        "    terms: box.all(function (n) { return n.tagName === 'DT'; }).map(function (n) { return n.textContent; }) }; }\n"
    )


def test_the_forecast_record_on_research_shows_only_the_servers_numbers_in_node(tmp_path):
    skill = {"better_than_baseline": False, "scope": "open_market", "samples": 1234, "calls": 120, "calls_up": 70,
             "calls_down": 50, "train_rows": 9000, "hit_rate": 0.525, "coverage": 0.79, "hit_rate_baseline": 0.55,
             "hit_rate_baseline_call": "up", "mae": 4.31, "baseline_mae": 4.12, "from": 1790000000, "to": 1795000000}
    script = forecast_eval_script() + (
        "const out = {};\n"
        "out.loading = shown();\n"
        "snapshotJob.fails = 1; out.failedFirst = shown();\n"
        f"snapshotJob.fails = 0; state.snap = {{ prediction: {{ available: true, reason: null, skill: {json.dumps(skill)} }} }};\n"
        "out.record = shown();\n"
        "forecastPref.on = true; out.on = shown();\n"
        "state.snap = { prediction: { available: false, reason: 'no_model', skill: null } }; out.noModel = shown();\n"
        f"const broken = Object.assign({{}}, {json.dumps(skill)}, {{ better_than_baseline: true }});\n"
        "state.snap = { prediction: { available: true, reason: null, skill: broken } }; out.claims = shown();\n"
        f"state.snap = {{ prediction: {{ available: true, reason: null, skill: {json.dumps(skill)} }} }};\n"
        "snapshotJob.fails = 3; snapshotJob.okServer = NOW_S - 600; out.stale = shown();\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "forecast_eval.js", script)
    assert got["loading"]["text"] == "Ачаалж байна"
    # /api/state failed before any snapshot: the error with «Дахин оролдох», never a loading word that stays.
    assert got["failedFirst"]["text"].startswith("Серверийн төлөвийг (/api/state) авч чадсангүй.")
    assert got["failedFirst"]["buttons"] == ["Дахин оролдох"]
    record = got["record"]
    assert record["terms"] == ["Хэмжсэн хугацаа", "Хэмжсэн таамаг", "Чиглэл хэлсэн", "Зөв чиглэл",
                               "60 минутын дараах дундаж алдаа", "Зурваст багтсан", "Интервал"]
    for words in ("давуу тал батлагдаагүй", "n = 1,234", "n = 120 (өсөх 70, буурах 50)", "52.5% · үргэлж «өсөх» гэвэл 55.0%",
                  "4.31 · «ханш байрандаа үлдэнэ» гэвэл 4.12", "79.0%", "интервал тооцоогүй · n = 1,234",
                  "M15-ийн 60 минутын загварыг үнэлсэн", "Тооцооллын арга ба хязгаарлалт"):
        assert words in record["text"], words
    assert got["on"]["text"] == record["text"]  # chart toggle is independent of the M15 research record
    assert "Таамгийн загварын файл алга" in got["noModel"]["text"] and got["noModel"]["terms"] == []
    # A record that claims an edge its own numbers do not show is not shown at all.
    assert "бүтэн биш эсвэл өөртэйгөө зөрчилдсөн" in got["claims"]["text"] and got["claims"]["terms"] == []
    assert got["stale"]["text"].startswith("Хуучирсан · сүүлд амжилттай 23:40. Серверийн төлөвийг (/api/state) 3 удаа дараалан")
    assert got["stale"]["buttons"] == ["Дахин оролдох"] and len(got["stale"]["terms"]) == 7


def snapshot_script() -> str:
    return (
        FAKE_DOM
        + js_parts("MINUS", "DASH", "SNAPSHOT_FAILS_SHOWN", "SNAPSHOT_PAUSE_MS", "SVG_NS", "CIRCLE", "ICONS", "LEVEL_WORDS")
        + "class AuthError extends Error {}\n"
        + "const state = { offset: 8, snap: null, tick: null, snapV: null, leaving: false };\n"
        + "const NOW_S = 1795189800;\n"
        + "function estimatedNow() { return NOW_S; }\n"
        + "function nowSeconds() { return NOW_S - 600; }\n"
        + "const snapshotJob = { busy: false, queued: false, retryAt: 0, fails: 0, timer: null, okServer: null };\n"
        + "const view = { reasonsKey: null, alertsKey: null, logKey: null };\n"
        + "const window = { setTimeout: function () { return 1; }, clearTimeout: function () {} };\n"
        + "const console = { warn: function () {} };\n"
        + "function setText(node, text) { if (node && node.textContent !== text) { node.textContent = text; } }\n"
        + "function show(node, on) { if (node && node.hidden === on) { node.hidden = !on; } }\n"
        + "function checkTickSignal() {} function renderCardNotes() {} function renderForecastEval() {} function renderDataStatus() {}\n"
        + "function renderUptimeLine() {}\n"
        + "function backtestNote() { return 'bt'; } function metaText() { return ''; } function condNode() { return el('span'); }\n"
        + "function markFocusedRows() {} function gradeCell() { return el('td'); } function sideWord() { return el('span'); }\n"
        + "function outcomeNode() { return el('span'); } function fmtPrice(v) { return String(v); } function setResult() {}\n"
        + "let applied = 0; function applySnapshot(snap) { applied += 1; state.snap = snap; }\n"
        + js_parts("pad2", "shifted", "fmtClock", "fmtDay", "dayIndex", "fmtStamp", "fmtScore", "toneOf", "el", "icon", "cell",
                   "snapshotShape", "snapshotFailing", "snapshotStatusText", "renderSnapBox", "renderSnapStatus",
                   "renderLogStatus", "renderAlerts", "renderReasons", "renderRules", "renderEmail", "refreshSnapshot")
        + "let answers = [];\n"
        "function getJSON() { const next = answers.shift(); return next instanceof Error ? Promise.reject(next) : Promise.resolve(next); }\n"
        "function parts() { return { alertsEmpty: $('alerts-empty').textContent, alertsBox: $('alerts-status').hidden,\n"
        "  alertsText: $('alerts-status-text').textContent, reasons: $('reasons-body').textContent, reasonsBox: $('reasons-status').hidden,\n"
        "  rulesNote: $('rules-note').textContent, rulesStale: $('rules-stale').hidden, rulesText: $('rules-stale-text').textContent,\n"
        "  log: $('log-empty').textContent, logBox: $('log-status').hidden, email: $('email-note').textContent,\n"
        "  staleClass: $('alerts').classList.contains('is-stale') }; }\n"
    )


def test_the_snapshot_parts_say_when_api_state_fails_and_a_wrong_shape_is_a_failure_in_node(tmp_path):
    refresh = js_part("refreshSnapshot")
    assert "if (!snapshotShape(snap)) {" in refresh and "safe(renderSnapStatus);" in refresh
    # The panels go on after a failed first /api/state (stage 2); the snapshot's own parts say it failed (here).
    assert "if (!state.snap && snapshotJob.fails === 0) {" in js_part("panelTick")
    script = snapshot_script() + (
        "(async function () {\n"
        "  const out = {};\n"
        "  out.shapes = [null, {}, { v: 1 }, { v: 1, log: [] }, { v: 1, log: [], alerts: null }, { v: '1', log: [], alerts: [] },\n"
        "    { v: 1, log: [], alerts: [] }].map(snapshotShape);\n"
        "  renderSnapStatus(); out.start = parts();\n"
        "  const failure = new Error('HTTP 503'); failure.status = 503;\n"
        "  answers = [failure]; await refreshSnapshot(); out.firstFail = parts(); out.fails1 = snapshotJob.fails;\n"
        "  answers = [{ v: 2 }]; await refreshSnapshot(); out.shapeFail = snapshotJob.fails; out.applied = applied;\n"
        "  answers = [{ v: 3, log: [], alerts: [{ time: NOW_S - 60, level: 'ok', text: 'Систем аслаа.' }], reasons: null, rules: null, email: false }];\n"
        "  await refreshSnapshot(); renderSnapStatus(); out.ok = parts(); out.okFails = snapshotJob.fails;\n"
        "  snapshotJob.okServer = NOW_S - 600;\n"
        "  answers = [failure, failure]; await refreshSnapshot(); await refreshSnapshot(); out.twice = parts();\n"
        "  answers = [failure]; await refreshSnapshot(); out.thrice = parts();\n"
        "  process.stdout.write(JSON.stringify(out));\n"
        "})();\n"
    )
    got = run_node(tmp_path, "snapshot.js", script)
    assert got["shapes"] == [False, False, False, False, False, False, True]
    # The first snapshot on its way: «Ачаалж байна», nothing failed.
    assert got["start"]["alertsEmpty"] == "Ачаалж байна" and got["start"]["alertsBox"] is True and got["start"]["reasons"] == "Ачаалж байна"
    # It failed: every part says so with «Дахин оролдох» (the boxes), never a loading word that stays for good.
    first = got["firstFail"]
    assert got["fails1"] == 1 and first["alertsBox"] is False and first["reasonsBox"] is False and first["logBox"] is False
    assert first["alertsText"] == "Серверийн төлөвийг (/api/state) авч чадсангүй. Автоматаар дахин оролдоно."
    assert first["alertsEmpty"] == "Серверээс мэдэгдлийг авч чадсангүй." and first["reasons"] == "Серверээс үндэслэлийг авч чадсангүй."
    assert first["log"] == "Серверээс бүртгэлийг авч чадсангүй." and first["email"] == "И-мэйлийн тохиргоог серверээс авч чадсангүй."
    assert first["rulesStale"] is False and first["rulesText"] == "Серверээс авч чадсангүй." and first["rulesNote"] == "—"
    # A 200 that is not a snapshot is a failure too: nothing is drawn from it.
    assert got["shapeFail"] == 2 and got["applied"] == 0
    # A snapshot came: the boxes go; its alerts are listed.
    assert got["okFails"] == 0 and got["ok"]["alertsBox"] is True and got["ok"]["reasonsBox"] is True and got["ok"]["logBox"] is True
    assert got["ok"]["alertsEmpty"] == "Мэдэгдэл алга." and got["ok"]["rulesStale"] is True
    # With a snapshot on screen a short blip (two failures) says nothing; the third marks it «Хуучирсан» with its time.
    assert got["twice"]["alertsBox"] is True and got["twice"]["staleClass"] is False
    third = got["thrice"]
    assert third["alertsBox"] is False and third["staleClass"] is True
    assert third["alertsText"].startswith("Хуучирсан · сүүлд амжилттай 23:40. Серверийн төлөвийг (/api/state) 3 удаа дараалан авч чадсангүй")
    assert third["rulesText"] == "Хуучирсан · сүүлд амжилттай 23:40"


def calendar_script() -> str:
    return (
        FAKE_DOM
        + js_parts("MINUS", "DASH", "EN_DASH", "REQUEST_TIMEOUT_MS", "SVG_NS", "CIRCLE", "ICONS", "NEWS_ROWS_SHOWN",
                   "NEWS_LOG_SHOWN", "NEWS_PROVIDERS", "NEWS_SOURCE_NAMES", "NEWS_SOURCE_ERRORS", "NEWS_SOURCE_WAITING",
                   "NEWS_IMPACT", "NEWS_STATUS_TAGS", "NEWS_PRECISION", "NEWS_STATUS_WORDS", "NEWS_PRECISION_WORDS",
                   "NEWS_MODE_BADGES", "NEWS_HEADS", "NEWS_ERRORS", "NEWS_MODES", "NEWS_POLICIES", "NEWS_ACTIONS",
                   "WEEKDAYS", "NEWS_LINK_HOSTS", "ORIGIN_NAMES")
        + "const state = { offset: 8 };\n"
        + "const NOW_S = 1795189800;\n"  # 2026-11-20 15:50 UTC: 23:50 in the display zone (UTC+8)
        + "function estimatedNow() { return NOW_S; }\n"
        + "function setText(node, text) { if (node && node.textContent !== text) { node.textContent = text; } }\n"
        + "function show(node, on) { if (node && node.hidden === on) { node.hidden = !on; } }\n"
        + "const retried = []; function retryPanel(job) { retried.push('news'); }\n"
        + js_parts("pad2", "shifted", "fmtClock", "fmtDay", "dayIndex", "fmtStamp", "fmtDateTime", "fmtSigned", "fmtCount",
                   "el", "icon", "cell", "panelErrorText", "panelErrorNode", "staleWords", "staleNode", "detailItem", "newsNow",
                   "newsEvents", "opensWindow", "tzText", "newsAgeText", "fmtNewsValue", "newsLink", "dayTitle", "impactDot",
                   "newsErrorText", "newsSourceError", "newsSourcesLine", "newsStatusNodes", "noWindowWhy", "newsRowNode",
                   "newsTableNode", "newsDetailNodes", "newsDialog", "renderNewsDialog", "decisionNode", "newsDecisions",
                   "zoneName", "renderNews")
        + "const panels = { news: { data: null, error: null, okServer: null, version: 0, viewKey: '', all: false, rows: null } };\n"
        "function card() { panels.news.version += 1; renderNews(); const list = $('news-list');\n"
        "  const heads = list.all(function (n) { return n.tagName === 'TH' && n.scope === 'col'; }).map(function (n) { return n.textContent; });\n"
        "  const rows = list.all(function (n) { return n.tagName === 'TR' && n.getAttribute('data-i') !== null; }).map(function (tr) {\n"
        "    return tr.children.map(function (td) { return td.textContent; }); });\n"
        "  return { heads: heads, rows: rows, status: $('news-status').textContent, list: list.textContent, listShown: !list.hidden,\n"
        "    badge: $('news-mode-badge').textContent, badgeShown: !$('news-mode-badge').hidden,\n"
        "    buttons: $('news-status').all(function (n) { return n.tagName === 'BUTTON'; }).map(function (b) { return b.textContent; }) }; }\n"
    )


def test_the_calendar_keeps_release_time_window_and_mode_apart_and_an_error_is_never_no_news_in_node(tmp_path):
    t0 = 1795197600  # 2026-11-20 18:00 UTC: 02:00 the next day in the display zone
    events = [
        {"id": "NFP:2026-11-20", "name": "Ажлын байр (NFP)", "currency": "USD", "impact": "high", "scheduled_at": t0,
         "time_precision": "exact", "status": "scheduled", "actual": None, "forecast": 150, "previous": 142.5,
         "source_url": "https://www.bls.gov/schedule/", "observed_at": t0 - 86400, "revision": 2,
         "previous_scheduled_at": t0 - 3600, "provider_revision": "NY Fed, Forex Factory", "opens_window": True,
         "window": {"start": t0 - 1800, "end": t0 + 900}},
        {"id": "CLAIMS:2026-11-20", "name": "Ажилгүйдлийн тэтгэмж", "currency": "USD", "impact": "medium",
         "scheduled_at": t0 + 3600, "time_precision": "exact", "status": "scheduled", "source_url": "https://evil.example.com/x",
         "revision": 1, "opens_window": False, "window": None},
        {"id": "ECB:2026-11-20", "name": "ECB", "currency": "EUR", "impact": "high", "scheduled_at": t0 + 7200,
         "time_precision": "exact", "status": "scheduled", "revision": 1, "opens_window": False, "window": None},
    ]
    cal = {"status": "ready", "empty": False, "provider": "official", "filter_mode": "shadow", "unavailable_policy": "allow",
           "last_success_at": 1795189680, "age_seconds": 120, "events": events, "sources": None, "bad_rows": []}
    script = calendar_script() + (
        f"const data = {{ calendar: {json.dumps(cal)}, decisions: [] }};\n"
        "const out = {};\n"
        "out.loading = card();\n"
        "panels.news.error = { kind: 'http', status: 503, code: null }; out.failed = card();\n"
        "panels.news.error = null; panels.news.data = data; panels.news.okServer = NOW_S - 600; out.ready = card();\n"
        "panels.news.error = { kind: 'timeout', status: null, code: null }; out.stale = card();\n"
        "panels.news.error = null;\n"
        "data.calendar.filter_mode = 'enforce'; out.enforce = card().badge;\n"
        "data.calendar.filter_mode = 'shadow';\n"
        "const dialogOf = function (e) { return newsDetailNodes(e, data.calendar, NOW_S); };\n"
        "const terms = function (nodes) { return nodes[1].all(function (n) { return n.tagName === 'DT'; }).map(function (n) { return n.textContent; }); };\n"
        "const values = function (nodes) { return nodes[1].all(function (n) { return n.tagName === 'DD'; }).map(function (n) { return n.textContent; }); };\n"
        "const first = dialogOf(data.calendar.events[0]); out.terms = terms(first); out.values = values(first);\n"
        "out.chips = first[0].textContent;\n"
        "out.links = first[1].all(function (n) { return n.tagName === 'A'; }).map(function (a) { return [a.href, a.rel, a.target]; });\n"
        "const second = dialogOf(data.calendar.events[1]); out.secondValues = values(second);\n"
        "out.secondLinks = second[1].all(function (n) { return n.tagName === 'A'; }).length;\n"
        "data.calendar.events = []; out.empty = card();\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "calendar.js", script)
    assert got["loading"]["status"] == "Ачаалж байна" and got["loading"]["listShown"] is False
    # No answer and a failure: the error line with «Дахин оролдох», never «no news» and never «Хоосон».
    failed = got["failed"]
    assert failed["status"].startswith("Мэдээний календарийг авч чадсангүй. Сервер энэ хэсгийг одоогоор өгч чадахгүй байна (503).")
    assert failed["buttons"] == ["Дахин оролдох"] and failed["listShown"] is False
    assert "алга" not in failed["status"] and "Хоосон" not in failed["status"]
    # The table: the release time, the event, the impact and the window each in a column; USD only by default.
    ready = got["ready"]
    assert ready["heads"] == ["Мэдээний цаг", "Үйл явдал", "Нөлөө", "Ажиглах цонх"]
    assert ready["rows"][0][0] == "02:00" and ready["rows"][0][1].startswith("Ажлын байр (NFP)")
    assert "Таамаг: 150 · Өмнөх: 142.5" in ready["rows"][0][1] and "Цаг өөрчлөгдсөн: 11.21 01:00 → 11.21 02:00 (засвар 2)" in ready["rows"][0][1]
    assert ready["rows"][0][2] == "Өндөр нөлөөUSD" and ready["rows"][0][3] == "01:30–02:15"
    assert ready["rows"][1][0] == "03:00" and ready["rows"][1][3] == "Цонх нээхгүй" and len(ready["rows"]) == 2
    # The mode is a badge of its own, from the API.
    assert ready["badge"] == "Ажиглалтын горим · дохиог хаахгүй" and ready["badgeShown"] is True
    assert got["enforce"] == "Хэрэгжүүлэх горим · цонхонд шинэ дохио гарахгүй"
    # A failed refresh keeps the table under «Хуучирсан · сүүлд амжилттай HH:MM».
    stale = got["stale"]
    assert stale["status"].startswith("Хуучирсан · сүүлд амжилттай 23:40. Мэдээний календарийг шинэчилж чадсангүй")
    assert len(stale["rows"]) == 2 and stale["buttons"] == ["Дахин оролдох"]
    # The event dialog: the real fields, each apart.
    assert got["terms"] == ["Мэдээ гарах цаг", "Ажиглах цонх", "Шүүлтүүрийн горим", "Нөлөө", "Валют", "Төлөв", "Засвар", "Тоо",
                            "Цагийг өгсөн эх сурвалж", "Эх сурвалж"]
    values = got["values"]
    assert values[0] == "2026.11.21 02:00 (UTC+8) · цаг тодорхой" and values[1] == "2026.11.21 01:30 – 02:15 (UTC+8)"
    assert values[2] == "Ажиглалтын горим: дохиог хаахгүй, зөвхөн тэмдэглэнэ." and values[5] == "Товлогдсон"
    assert values[6] == "засвар 2 · цаг өөрчлөгдсөн: 11.21 01:00 → 11.21 02:00 · энэ засварыг 02:00-д анх харсан"
    assert values[7] == "Таамаг: 150 · Өмнөх: 142.5" and values[8] == "NY Fed, Forex Factory" and values[9] == "bls.gov"
    assert got["links"] == [["https://www.bls.gov/schedule/", "noopener noreferrer", "_blank"]]
    assert "Өндөр нөлөө" in got["chips"] and "Ажиглалтын горим · дохиог хаахгүй" in got["chips"]
    # No window: why, by the documented rule; a link off the allow-list is never made.
    assert got["secondValues"][1] == "Цонх нээхгүй (нөлөө өндөр биш)" and got["secondValues"][-1] == "Холбоос алга"
    assert len(got["secondValues"]) == 9  # no sources named by the server: no such line
    assert got["secondValues"][7] == "Сервер өгөөгүй" and got["secondLinks"] == 0
    # «Хоосон» only after a successful answer without events.
    assert got["empty"]["list"] == "Хоосон: өнөөдрөөс хойш USD үйл явдал алга." and got["empty"]["rows"] == []


def data_status_script() -> str:
    return (
        FAKE_DOM
        + js_parts("MINUS", "DASH", "REQUEST_TIMEOUT_MS", "SNAPSHOT_FAILS_SHOWN", "SOURCE_NAMES", "LIVE_WORDS",
                   "NEWS_PROVIDERS", "NEWS_SOURCE_NAMES", "NEWS_SOURCE_ERRORS", "NEWS_SOURCE_WAITING", "NEWS_MODE_BADGES",
                   "DIGEST_STATUS_WORDS", "DIGEST_PROVIDERS", "CALENDAR_STATUS_WORDS", "BACKUP_ERRORS")
        + "const state = { offset: 8, snap: null, tick: null, lost: false, reconnecting: false, symbol: 'XAUUSD', timeframe: 'M15',\n"
        "  source: { name: '', symbol: '' } };\n"
        + "const NOW_S = 1795189800;\n"
        + "function estimatedNow() { return NOW_S; }\n"
        + "function idleMs() { return 0; }\n"
        + "const snapshotJob = { fails: 0, okServer: null };\n"
        + "const chart = { tf: 'H1' };\n"
        + "let seen = { kind: 'live', at: null }; function liveState() { return seen; }\n"
        + "let PAGE_BUILD = 'abc123def456';\n"
        + "const panels = { news: { data: null, error: null, okServer: null } };\n"
        + js_parts("pad2", "shifted", "fmtClock", "fmtDay", "fmtDateTime", "dayIndex", "fmtStamp", "agoText", "sourceName",
                   "sourceFull", "panelErrorText", "staleWords", "newsSourceError", "newsSourcesLine", "snapshotFailing",
                   "buildDiffers", "closureOf", "marketState", "feedStatusWords", "uptimeShare", "fmtHours", "uptimeWords", "backupWords", "dataStatusRows")
    )


def test_the_data_status_card_says_only_what_the_server_sent_in_node(tmp_path):
    snap = {"email": False, "build": "abc123def456", "chart": {"stream": {"available": True}},
            "news": {"mode": "shadow", "calendar": "ready", "provider": "official"},
            "digest": {"status": "disabled"}}
    news = {"calendar": {"status": "stale", "provider": "official", "filter_mode": "enforce",
                         "sources": [{"name": "bea", "ok": True, "published": True, "events": 2},
                                     {"name": "ff", "ok": False, "error_kind": "network"}]},
            "digest": {"status": "ready", "provider": "openai", "model": "gpt-6-luna"}}
    script = data_status_script() + (
        "const out = {};\n"
        "out.none = dataStatusRows();\n"
        "snapshotJob.fails = 1; out.failed = dataStatusRows();\n"
        "snapshotJob.fails = 0;\n"
        f"state.snap = {json.dumps(snap)}; state.source = {{ name: 'binance', symbol: 'XAUUSDT' }};\n"
        "state.tick = { feed: 'ok', age: 3.4 }; out.snap = dataStatusRows();\n"
        f"panels.news.data = {json.dumps(news)}; state.snap.build = 'fff000fff000'; seen = {{ kind: 'poll', at: null }};\n"
        "out.news = dataStatusRows();\n"
        "panels.news.error = { kind: 'network', status: null, code: null }; panels.news.okServer = NOW_S - 600; out.newsStale = dataStatusRows();\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "data_status.js", script)
    # Changed on purpose (2026-12-16): the row «Нөөц хуулбар» (the data backups) before «Хувилбар».
    # Changed on purpose (2026-12-16): «Ажилласан хугацаа» (backend/app/runlog.py) before «Нөөц хуулбар».
    labels = ["Эх үүсвэр", "Ханшийн урсгал", "Графикийн урсгал", "И-мэйл", "Календарь", "Мэдээний шүүлтүүр", "AI нэгтгэл",
              "Ажилласан хугацаа", "Нөөц хуулбар", "Хувилбар"]
    assert [row[0] for row in got["snap"]] == labels
    assert dict(got["snap"])["Нөөц хуулбар"] == "—"  # a server without the field: nothing is guessed
    assert dict(got["none"])["Нөөц хуулбар"] == "Ачаалж байна" and dict(got["failed"])["Нөөц хуулбар"] == "Серверээс авч чадсангүй"
    assert dict(got["none"])["Эх үүсвэр"] == "Ачаалж байна" and dict(got["failed"])["Эх үүсвэр"] == "Серверээс авч чадсангүй"
    assert dict(got["failed"])["И-мэйл"] == "Серверээс авч чадсангүй"
    first = dict(got["snap"])
    assert first["Эх үүсвэр"] == "Binance XAUUSDT · XAUUSD (дохио M15 дүрмээр, шүүлтүүр H1)"
    assert first["Ханшийн урсгал"] == "Хэвийн · ханш 3 сек өмнө"
    assert first["Графикийн урсгал"] == "Шууд урсгалтай эх үүсвэр · H1: шууд урсгал"
    assert first["И-мэйл"] == "Тохируулаагүй: мэдэгдэл зөвхөн энэ хуудсанд"
    assert first["Календарь"] == "Албан ёсны хуваарь (BEA, Fed, NY Fed) + Forex Factory · бэлэн"  # the snapshot's summary
    assert first["Мэдээний шүүлтүүр"] == "Ажиглалтын горим · дохиог хаахгүй" and first["AI нэгтгэл"] == "AI нэгтгэл унтраалттай"
    assert first["Хувилбар"] == "хуудас abc123def456 · сервер abc123def456"
    second = dict(got["news"])  # /api/news answered: its calendar, sources, mode and digest win over the summary
    assert second["Календарь"] == "Албан ёсны хуваарь (BEA, Fed, NY Fed) + Forex Factory · хуучирсан · BEA ✓ · Forex Factory ✗ (холбогдсонгүй)"
    assert second["Мэдээний шүүлтүүр"] == "Хэрэгжүүлэх горим · цонхонд шинэ дохио гарахгүй"
    assert second["AI нэгтгэл"] == "AI нэгтгэл бэлэн · OpenAI · загвар gpt-6-luna"
    assert second["Графикийн урсгал"] == "Шууд урсгалтай эх үүсвэр · H1: асуулгаар шинэчилж байна"
    assert second["Хувилбар"] == "хуудас abc123def456 · сервер fff000fff000 · өөр: хуудсыг дахин ачаална уу"
    assert dict(got["newsStale"])["Календарь"].startswith("Хуучирсан · сүүлд амжилттай 23:40 · Албан ёсны хуваарь")


def test_the_backup_row_says_only_what_the_server_reports_in_node(tmp_path):
    # 2026-12-16: GET /api/state "backup" (backend/app/backup.py). NOW_S is 2026-11-20 15:50 UTC = 23:50 at UTC+8.
    cases = [
        {"enabled": False, "folder": None, "every_hours": 24, "last_ok": None, "last_attempt": None, "error": None, "kept": 0},
        {"enabled": True, "folder": "C:\\copies", "every_hours": 24, "last_ok": None, "last_attempt": None, "error": None, "kept": 0},
        {"enabled": True, "folder": "C:\\copies", "every_hours": 24, "last_ok": 1795189800 - 3600, "last_attempt": 1795189800 - 3600,
         "error": None, "kept": 5},
        {"enabled": True, "folder": "C:\\copies", "every_hours": 24, "last_ok": 1795189800 - 86400, "last_attempt": 1795189800,
         "error": "disk_full", "kept": 5},
        {"enabled": True, "folder": "C:\\copies", "every_hours": 24, "last_ok": None, "last_attempt": 1795189800,
         "error": "__proto__", "kept": 0},
        {"enabled": "yes"},
        {"enabled": True, "folder": "C:\\" + "d" * 150 + "\\backups", "last_ok": None, "error": None, "kept": 0},
    ]
    script = data_status_script() + (
        f"const cases = {json.dumps(cases)};\n"
        "process.stdout.write(JSON.stringify(cases.map(function (b) { return backupWords({ backup: b }); })));\n"
    )
    off, waiting, ok, failed, odd, bad, long_path = run_node(tmp_path, "backup_words.js", script)
    assert long_path.endswith("d\\backups") and "…" in long_path and len(long_path.split(" · ")[-1]) == 120
    assert off == "Унтраалттай: хадгалах хавтас (TRADEPILOT_BACKUP_DIR) тохируулаагүй"
    assert waiting == "Эхний хуулбарыг хүлээж байна · 0 хуулбар хадгалсан · C:\\copies"
    assert ok == "Сүүлийн хуулбар 2026.11.20 22:50 · 5 хуулбар хадгалсан · C:\\copies"
    assert failed == ("Сүүлийн оролдлого амжилтгүй: дискэнд зай хүрэлцэхгүй · сүүлийн бүтэн хуулбар 2026.11.19 23:50"
                      " · 5 хуулбар хадгалсан · C:\\copies")
    assert odd == "Сүүлийн оролдлого амжилтгүй: __proto__ · бүтэн хуулбар хараахан алга · 0 хуулбар хадгалсан · C:\\copies"
    assert bad == "\u2014"
    assert "backupWords(snap)" in js_part("dataStatusRows") and "innerHTML" not in js_part("backupWords")


def test_the_display_zone_change_during_an_interval_load_starts_the_view_afresh_and_redraws_the_panels():
    apply = js_part("applySnapshot")
    # A reset-view load still on its way is replaced by one that also starts afresh (the inspection's fix).
    assert "loadCandles(chart.loadedTf !== chart.tf || chart.resetPending);" in apply
    assert "loadCandles(false); // the display zone changed" not in APP
    load = js_part("loadCandles")
    assert "chart.resetPending = true;" in load and "setBars(tf, bars, Boolean(resetView) || chart.resetPending);" in load
    assert "chart.resetPending = false;" in js_part("setBars")
    # The panels with times are drawn again when the zone changes, not with their next answer.
    assert "safe(renderZoneParts);" in apply
    zone = js_part("renderZoneParts")
    for part in ("renderRecent", "renderToday", "renderOutcomes", "renderShadow", "renderGrades", "renderMt5List",
                 "renderNewsAll", "renderForecastEval", "renderDataStatus"):
        assert f"safe({part});" in zone, part


def test_every_panel_checks_its_answer_before_drawing():
    tick = js_part("panelTick")
    assert "typeof body.available !== 'boolean'" in tick and tick.count("typeof body.available !== 'boolean'") == 2  # swing, backtest
    assert "throw new Error('legs: not the expected answer');" in js_part("takeLegs")
    assert "throw new Error('stats: not the expected answer');" in js_part("takeGrades")
    assert "throw new Error('news: not the expected answer');" in js_part("takeNews")
    assert "throw new Error('mt5-checks: not the expected answer');" in js_part("loadMt5List")
    assert "throw new Error('snapshot: not the expected answer');" in js_part("refreshSnapshot")
    # The old wording without a time is gone: a stale answer always says «Хуучирсан · сүүлд амжилттай HH:MM».
    assert "Сүүлийн шинэчлэл амжилтгүй, доорх нь өмнөх хариу." not in APP


# ---------------------------------------------------------------- the 2026-12-04 review's findings
# A refresh from another feed, dialogs that are not rebuilt for nothing, «Харах хүрээ» as candles stream in, one term
# («дохио»), neutral reference touches, the keyboard kept near a button that goes away, headings out of <summary>,
# row buttons, the page made inert around the full-screen chart, reduced motion, and the plain-word notes.


def test_a_refresh_from_another_feed_drops_the_rows_loaded_with_more_in_node(tmp_path):
    # The server restarted with another source or symbol while the tab stayed open with «Цааш» rows loaded: the
    # rows_total arithmetic alone cannot see it (the reviewer's worked example), so takeOutPage compares the feeds.
    assert "feedKey(page.feed) !== feedKey(out.data.feed)" in js_part("takeOutPage")
    assert "feedKey(outDialog.feed) === feedKey(data.feed)" in js_part("renderOutcomes")  # no other feed's row by id
    script = (
        "function isNum(v) { return typeof v === 'number' && Number.isFinite(v); }\n"
        + js_parts("OUT_PAGE", "olderRow", "joinPages", "feedKey", "takeOutPage")
        + "const OUT_RESTARTED = 'restarted'; const OUT_FEED_CHANGED = 'feed changed';\n"
        "function rows(prefix, from, count) { const out = []; for (let i = from; i < from + count; i += 1) {\n"
        "  out.push({ id: prefix + '-' + String(i).padStart(3, '0'), signal_time: 10000 - i * 10 }); } return out; }\n"
        "const oldFeed = { source: 'binance', symbol: 'XAUUSDT', timeframe: 'M15' };\n"
        "function state(feed) { const loaded = rows('o', 0, 100);\n"
        "  return { out: { data: { feed: oldFeed, rows: loaded.slice(0, 50), rows_total: 300, next_before: 'x' }, rows: loaded,\n"
        "    cursor: '9010:o-099', extra: true, listTotal: 300, loadedAt: 5, note: '' }, outMore: { error: { kind: 'network' } } }; }\n"
        "function take(feed) { panels = state(feed); const fresh = rows('n', 0, 50);\n"
        "  takeOutPage({ feed: feed, rows: fresh, rows_total: 280, next_before: '9510:n-049', period: { start: null } });\n"
        "  const o = panels.out; return { n: o.rows.length, old: o.rows.filter(function (r) { return r.id[0] === 'o'; }).length,\n"
        "    extra: o.extra, cursor: o.cursor, note: o.note, moreError: panels.outMore.error }; }\n"
        "let panels = null;\n"
        "const out = { same: take(oldFeed), symbol: take({ source: 'binance', symbol: 'PAXGUSDT', timeframe: 'M15' }),\n"
        "  source: take({ source: 'twelvedata', symbol: 'XAUUSDT', timeframe: 'M15' }) };\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "feed_change.js", script)
    # The same feed: the loaded rows stay under the new page 1 (joinPages as before).
    assert got["same"]["n"] == 100 and got["same"]["extra"] is True and got["same"]["note"] == ""
    # Another symbol or source: only the new page 1, no old row, «Цааш» from the new cursor, and the reason said.
    for case in ("symbol", "source"):
        assert got[case] == {"n": 50, "old": 0, "extra": False, "cursor": "9510:n-049", "note": "feed changed",
                             "moreError": None}, case


def test_the_dialogs_are_rebuilt_only_when_what_they_say_changes_in_node(tmp_path):
    # A rebuild moves a screen reader back to the start and drops the keyboard from the source link: the history
    # dialog is not rebuilt for a new copy of the same row, the event dialog not every minute.
    script = (
        FAKE_DOM
        + "let builds = 0; function outDetailNodes() { builds += 1; return []; }\n"
        "function newsDetailNodes() { builds += 1; return []; }\n"
        "function setText(node, text) { if (node && node.textContent !== text) { node.textContent = text; } }\n"
        "function dayIndex(t) { return Math.floor((t + 8 * 3600) / 86400); }\n"
        "const state = { offset: 8 }; let NOW = 1795189800;\n"
        "function estimatedNow() { return NOW; } function newsNow() { return NOW; }\n"
        "const panels = { news: { data: { calendar: { filter_mode: 'shadow', provider: 'official' } } } };\n"
        + js_parts("outDialog", "renderOutDialog", "newsDialog", "renderNewsDialog")
        + "const out = { history: [], news: [] };\n"
        "function h(label) { renderOutDialog(); out.history.push([label, builds]); }\n"
        "outDialog.row = { id: 'r1', outcome: { state: 'open' } }; outDialog.feed = { source: 'binance' };\n"
        "h('open'); h('again');\n"
        "outDialog.row = JSON.parse(JSON.stringify(outDialog.row)); h('same data, new object');\n"
        "NOW += 60; h('a minute later');\n"
        "outDialog.row = { id: 'r1', outcome: { state: 'win', net_r: 1.2 } }; h('closed meanwhile');\n"
        "state.offset = 9; h('another zone'); state.offset = 8;\n"
        "outDialog.viewKey = null; h('opened afresh');\n"
        "builds = 0;\n"
        "function n(label) { renderNewsDialog(); out.news.push([label, builds]); }\n"
        "NOW = 1795189800;\n"
        "newsDialog.event = { id: 'e1', name: 'CPI', revision: 1, window: { start: NOW + 120, end: NOW + 1020 } };\n"
        "n('open'); NOW += 60; n('next minute'); NOW += 60; n('window opens'); NOW += 60; n('still open');\n"
        "newsDialog.event = Object.assign({}, newsDialog.event, { revision: 2 }); n('new revision');\n"
        "panels.news.data.calendar.filter_mode = 'enforce'; n('another mode');\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "dialog_keys.js", script)
    assert got["history"] == [["open", 1], ["again", 1], ["same data, new object", 1], ["a minute later", 1],
                              ["closed meanwhile", 2], ["another zone", 3], ["opened afresh", 4]]
    assert got["news"] == [["open", 1], ["next minute", 1], ["window opens", 2], ["still open", 2], ["new revision", 3],
                           ["another mode", 4]]
    assert "outDialog.viewKey = null; // drawn afresh for the row picked" in js_part("openOutDialog")
    assert "newsDialog.viewKey = null; // drawn afresh for the event picked" in js_part("openNewsDialog")


def test_the_viewing_range_options_follow_the_candles_that_stream_in():
    # Live candles make the loaded span grow: an option that was too long may fit now, with its reason gone.
    apply = js_part("applyList")
    added = apply[apply.index("    if (added) {"):apply.index("    }\n", apply.index("    if (added) {"))]
    assert "safe(renderViewRange);" in added


def test_the_page_says_dohio_never_signal():
    # The owner's UI map uses «Дохио» throughout (the inspection's finding): one term on every page and in the script.
    login = (ROOT / "frontend" / "login.html").read_text(encoding="utf-8")
    for name, text in (("index.html", PAGE), ("login.html", login), ("app.js", APP)):
        assert "сигнал" not in text.casefold(), name
    assert "<title>TradePilot AI · XAUUSD дохионы самбар</title>" in PAGE
    assert "XAUUSD · дохионы самбар" in PAGE and "XAUUSD · дохионы самбар" in login
    assert "Дохио нь санхүүгийн зөвлөгөө биш." in PAGE and "Дохио нь санхүүгийн зөвлөгөө биш." in login


def test_a_reference_touch_is_neutral_wherever_it_is_shown():
    # «TP-д хүрсэн» in green read as a win: a reference touch is no result of the simulation (as referenceNode).
    node = js_part("outcomeNode")
    assert "'tag tag-neutral', 'TP-д хүрсэн · '" in node and "'tag tag-neutral', 'SL-д хүрсэн · '" in node
    assert "tag-up', 'TP-д хүрсэн" not in APP and "tag-down', 'SL-д хүрсэн" not in APP
    assert '<span class="tag tag-neutral">TP-д хүрсэн</span>' in PAGE and '<span class="tag tag-neutral">SL-д хүрсэн</span>' in PAGE
    assert "tag-up\">TP-д хүрсэн" not in PAGE and "tag-down\">SL-д хүрсэн" not in PAGE


def keep_focus_script() -> str:
    """keepFocusAfter / keepRetryFocus of app.js over a tiny DOM whose MutationObserver reports every change at once."""
    return (
        "const root = { children: [] };\n"
        "let observers = [];\n"
        "function changed() { for (const o of observers.slice()) { o.cb([]); } }\n"
        "function matchOne(n, sel) {\n"
        "  if (sel === '[hidden]') { return 'hidden' in n.attrs; }\n"
        "  if (sel === '.retry-btn') { return n.className.split(' ').indexOf('retry-btn') !== -1; }\n"
        "  if (sel === '[tabindex]') { return 'tabindex' in n.attrs; }\n"
        "  if (sel === 'a[href]') { return n.tagName === 'A' && 'href' in n.attrs; }\n"
        "  return n.tagName === sel.toUpperCase();\n"
        "}\n"
        "class N {\n"
        "  constructor(tag, id, cls) { this.tagName = tag.toUpperCase(); this.id = id || ''; this.className = cls || '';\n"
        "    this.children = []; this.parentElement = null; this.attrs = {}; }\n"
        "  get isConnected() { let n = this; while (n.parentElement) { n = n.parentElement; } return n === body; }\n"
        "  add(child) { child.parentElement = this; this.children.push(child); changed(); return child; }\n"
        "  remove() { const p = this.parentElement; p.children = p.children.filter((c) => c !== this); this.parentElement = null; changed(); }\n"
        # replaceChildren: one change, reported once it is whole (as a MutationObserver reports after the task).
        "  replace(list) { for (const c of this.children) { c.parentElement = null; } this.children = [];\n"
        "    for (const c of list) { c.parentElement = this; this.children.push(c); } changed(); }\n"
        "  hasAttribute(k) { return k in this.attrs; }\n"
        "  setAttribute(k, v) { this.attrs[k] = String(v); changed(); }\n"
        "  removeAttribute(k) { delete this.attrs[k]; changed(); }\n"
        "  matches(sel) { return sel.split(',').some((s) => matchOne(this, s.trim())); }\n"
        "  closest(sel) { let n = this; while (n) { if (n.matches(sel)) { return n; } n = n.parentElement; } return null; }\n"
        "  querySelector(sel) { for (const c of this.children) { if (c.matches(sel)) { return c; } const d = c.querySelector(sel);\n"
        "    if (d) { return d; } } return null; }\n"
        "  focus() { document.activeElement = this; }\n"
        "  get label() { return this.id || this.className || this.tagName; }\n"
        "}\n"
        "const body = new N('body');\n"
        "const document = { body: body, activeElement: body };\n"
        "const window = { MutationObserver: class { constructor(cb) { this.cb = cb; } observe() { observers.push(this); }\n"
        "  disconnect() { observers = observers.filter((o) => o !== this); } } };\n"
        + js_parts("FOCUS_KEEP_MS", "FOCUSABLE", "focusNode", "goneNode", "keepFocusAfter", "keepRetryFocus")
    )


def test_the_keyboard_stays_near_a_button_that_goes_away_in_node(tmp_path):
    # «Дахин оролдох» is drawn again with its panel or hidden, «Шүүлтүүр цэвэрлэх» and the focus bar's buttons hide:
    # the focus would fall back to <body>. After a click it goes to the new «Дахин оролдох», else to a stable node.
    script = keep_focus_script() + (
        "const out = {};\n"
        "function panel() { const host = body.add(new N('div', 'out-stats')); const box = host.add(new N('div', '', 'panel-error'));\n"
        "  const button = box.add(new N('button', '', 'btn btn-small retry-btn')); button.focus(); return { host, box, button }; }\n"
        # 1. Failed again: the panel's new «Дахин оролдох».
        "let p = panel(); keepRetryFocus(p.button); const again = new N('button', '', 'btn retry-btn again'); p.host.replace([again]);\n"
        "out.failedAgain = document.activeElement === again; p.host.remove();\n"
        # 2. Answered: no retry any more, so the panel itself, made focusable.
        "p = panel(); keepRetryFocus(p.button); p.host.replace([new N('table')]);\n"
        "out.answered = [document.activeElement === p.host, p.host.attrs.tabindex]; p.host.remove();\n"
        # 3. A static retry in a box that is hidden on success: the nearest shown node with an id.
        "const tile = body.add(new N('section', 'news-tile')); const stale = tile.add(new N('div', 'news-tile-stale'));\n"
        "const retry = stale.add(new N('button', 'news-tile-retry', 'btn retry-btn')); retry.focus(); keepRetryFocus(retry);\n"
        "stale.setAttribute('hidden', ''); out.hidden = document.activeElement.label; tile.remove();\n"
        # 4. The reader moved on before the panel was drawn again: the focus is left alone.
        "p = panel(); keepRetryFocus(p.button); const elsewhere = body.add(new N('a', 'elsewhere')); elsewhere.attrs.href = '#';\n"
        "elsewhere.focus(); p.box.remove(); out.movedOn = document.activeElement.label; p.host.remove();\n"
        # 5. Any button with its own target (the reset, the focus bar).
        "const bar = body.add(new N('div', 'focus-bar')); const clear = bar.add(new N('button', 'focus-clear'));\n"
        "const title = body.add(new N('h2', 'chart-title')); title.attrs.tabindex = '-1'; clear.focus();\n"
        "keepFocusAfter(clear, function () { return title; }); bar.setAttribute('hidden', ''); out.bar = document.activeElement.label;\n"
        "out.watching = observers.length;\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "keep_focus.js", script)
    assert got == {"failedAgain": True, "answered": [True, "-1"], "hidden": "news-tile", "movedOn": "elsewhere",
                   "bar": "chart-title", "watching": 0}
    # Every «Дахин оролдох» is a .retry-btn (in the page and in the script) and one capture listener watches them.
    tree_retries = [n for n in TREE.nodes if n["tag"] == "button" and n["text"].strip() == "Дахин оролдох"]
    assert tree_retries and all("retry-btn" in n["attrs"].get("class", "").split() for n in tree_retries)
    built = re.findall(r"el\('button', '([^']*)', 'Дахин оролдох'\)", APP)
    assert len(built) == 5 and all("retry-btn" in c.split() for c in built)  # 5: «Зах зээлийн шинжилгээ» (analysisBox)
    assert "document.addEventListener('click', onRetryClick, true);" in APP
    # «Цааш» is never disabled (that drops the focus): aria-disabled while it loads; the first new row takes the focus.
    render = js_part("renderOutcomes")
    assert "moreButton.setAttribute('aria-disabled', more.busy ? 'true' : 'false');" in render
    assert "moreButton.disabled" not in APP
    more = js_part("loadMore")
    assert "tr[data-i=\"' + firstNew + '\"] .row-open" in more and "announce($('out-count').textContent);" in more
    assert ".btn[aria-disabled=\"true\"]" in CSS
    # The reset and the focus bar's buttons hand the focus on.
    assert "keepFocusAfter(reset, function () {" in APP and "#out-period [aria-pressed=\"true\"]" in APP
    assert "keepFocusAfter(clear, toChartTitle);" in APP and "keepFocusAfter(switcher, toChartTitle);" in APP
    assert TREE.by_id("chart-title")["attrs"].get("tabindex") == "-1"


def test_the_rows_that_move_the_chart_have_a_real_button_and_the_tab_panels_keep_their_ring():
    # A <tr tabindex=0> with key handlers is not announced as actionable: the time cell is a button, as on History.
    for name in ("renderLog", "renderRecent"):
        body = js_part(name)
        assert "rowChartButton(" in body and "setAttribute('tabindex', '0')" not in body, name
    helper = js_part("rowChartButton")
    assert "el('button', 'row-open'," in helper and "button.type = 'button';" in helper and "'дохиог график дээр харах'" in helper
    assert "on('log-body', 'click'," in APP and "'keydown'" not in js_part("onRecentPick") + js_part("onRowPick")
    # The tab panels can be reached with Tab: a mouse click hides the ring, the keyboard keeps it.
    assert ".side-pane:focus:not(:focus-visible) {" in CSS and ".side-pane:focus {" not in CSS


def inert_script() -> str:
    return (
        "class N {\n"
        "  constructor(tag, id) { this.tagName = tag.toUpperCase(); this.id = id || ''; this.children = []; this.parentElement = null;\n"
        "    this.attrs = {}; }\n"
        "  add(c) { c.parentElement = this; this.children.push(c); return c; }\n"
        "  hasAttribute(k) { return k in this.attrs; } setAttribute(k, v) { this.attrs[k] = String(v); }\n"
        "  removeAttribute(k) { delete this.attrs[k]; }\n"
        "}\n"
        "const body = new N('body'); const document = { body: body };\n"
        "const skip = body.add(new N('a', 'skip')); const page = body.add(new N('div', 'page')); const live = body.add(new N('div', 'sr-live'));\n"
        "const header = page.add(new N('header', 'top')); const shell = page.add(new N('div', 'shell')); const footer = page.add(new N('footer', 'foot'));\n"
        "const rail = shell.add(new N('nav', 'rail')); const main = shell.add(new N('main', 'main'));\n"
        "const banner = main.add(new N('section', 'news-banner')); const screen = main.add(new N('section', 'screen-live'));\n"
        "const other = main.add(new N('section', 'screen-history')); other.attrs.inert = '';\n"
        "const work = screen.add(new N('div', 'workspace')); const lower = screen.add(new N('div', 'live-lower'));\n"
        "const chartCard = work.add(new N('section', 'chart')); const side = work.add(new N('aside', 'side'));\n"
        "const tools = chartCard.add(new N('div', 'tools'));\n"
        "function $(id) { return id === 'chart' ? chartCard : null; }\n"
        "function all() { const out = []; const walk = function (n) { for (const c of n.children) { if (c.hasAttribute('inert')) { out.push(c.id); } walk(c); } };\n"
        "  walk(body); return out.sort(); }\n"
        + js_parts("fsInert", "setPageInert")
    )


def test_full_screen_makes_the_rest_of_the_page_inert_and_frees_it_again_in_node(tmp_path):
    # The window-fill block covers the page: Tab must not walk into the rail and the cards behind it.
    assert "setPageInert(mode !== null);" in js_part("setFullMode")
    script = inert_script() + (
        "const out = {};\n"
        "setPageInert(true); out.on = all(); out.again = (setPageInert(true), all());\n"
        "setPageInert(false); out.off = all();\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    got = run_node(tmp_path, "inert.js", script)
    around = sorted(["skip", "top", "foot", "rail", "news-banner", "screen-history", "live-lower", "side"])
    assert got["on"] == around and got["again"] == around  # never the chart, its ancestors or the live region
    assert got["off"] == ["screen-history"]  # only what full screen marked is freed; a node inert before stays so


def test_the_jump_to_the_newest_candle_honours_reduced_motion_in_node(tmp_path):
    # Lightweight Charts' scrollToRealTime always animates (400 ms); with reduced motion the same position at once.
    assert "toRealTime(chart.api.timeScale());" in js_part("onFollowClick")
    assert "toRealTime(scale);" in js_part("restoreScreenView") and "scrollToRealTime()" not in js_part("restoreScreenView")
    script = (
        "function isNum(v) { return typeof v === 'number' && Number.isFinite(v); }\n"
        "let reduce = false;\n"
        "const window = { matchMedia: function (q) { return { matches: q === '(prefers-reduced-motion: reduce)' && reduce }; } };\n"
        + js_parts("reducedMotion", "toRealTime")
        + "const calls = [];\n"
        "const scale = { scrollToRealTime: function () { calls.push(['animated']); },\n"
        "  scrollToPosition: function (p, animated) { calls.push(['position', p, animated]); },\n"
        "  options: function () { return { rightOffset: 4 }; } };\n"
        "toRealTime(scale); reduce = true; toRealTime(scale);\n"
        "process.stdout.write(JSON.stringify(calls));\n"
    )
    assert run_node(tmp_path, "motion.js", script) == [["animated"], ["position", 4, False]]


def test_the_notes_name_the_screen_they_mean_and_speak_plainly():
    # The e-mail note shows only with its button (no sentence about a button that is not there).
    assert "show($('email-test-note'), on);" in js_part("renderEmail") and "hidden" in TREE.by_id("email-test-note")["attrs"]
    # Blocks moved to «Судалгаа»: their notes name «Дохионы түүх» instead of pointing «above».
    assert "Дээрх хугацаа" not in APP and "Дээрх «Симуляц»" not in APP
    assert "«Дохионы түүх» дэлгэцийн хугацаа, BUY / SELL, гарлын шүүлтүүр энд хамаарахгүй" in js_part("renderGrades")
    assert "«Дохионы түүх»-ийн симуляцаас өөр арга." in APP
    # No plan or phase names in what the reader sees; no developer word for the answer.
    assert "Phase 4 backtest" not in PAGE and "(PLAN 6)" not in APP and "PLAN 6):" not in APP
    assert TREE.by_id("research-bt-title")["text"].strip() == "Түүхэн шалгалт (backtest)"
    assert "хариуны" not in APP
    # The paging help is one line; the divider row says only what the reader needs.
    assert "<li><strong>Хуудас</strong>: мөрийг 50-иар харуулна («Цааш»); дээрх тоо шүүлтүүрийн бүх мөрийг хамарна.</li>" in PAGE
    assert "тайлбарлагдахгүй" not in PAGE + APP
    # A row whose own symbol differs from its answer's feed is refused in words too.
    problem = js_part("rowFeedProblem")
    assert "row.source_symbol" in problem and "ownSymbol !== f.symbol" in problem


def test_the_layer_toggles_sit_in_one_closed_fold_and_the_key_numbers_stand_above_the_chart():
    # 2026-12-14 (the owner's reference pictures): «Давхарга» folds the chart's layer toggles, closed by default and
    # remembered; the notes of the toggles that are on, the legends and the strip stay outside, so a failure or a key
    # is never hidden behind it. The three key numbers stand above the chart.
    fold = TREE.by_id("layers-fold")
    assert fold["tag"] == "details" and "open" not in fold["attrs"]
    assert TREE.by_id("chart") in fold["parents"]
    summary = TREE.by_id("layers-summary")
    assert summary["tag"] == "summary" and fold in summary["parents"]
    for ident in ("positions-toggle", "forecast-toggle", "range-cone-toggle", "week-toggle", "ema-toggle",
                  "turns-toggle", "chart-layers"):
        assert fold in TREE.by_id(ident)["parents"], ident
    for ident in ("forecast-note", "ema-note", "layer-note", "ema-legend", "layer-legend", "chart-signal-strip",
                  "chart-outlook", "zigzag-guide", "range-cone-summary", "week-panel", "positions-status"):
        assert fold not in TREE.by_id(ident)["parents"], ident
    assert "layersFold: 'tradepilot.chart.layersFold'," in APP and "readStore(STORE.layersFold) === '1'" in APP
    assert PAGE.index('<section class="tiles"') < PAGE.index('<div class="workspace">')


def test_the_moving_background_sits_under_the_cards_and_can_be_switched_off():
    # «Хөдөлгөөнт дэвсгэр» (2026-12-14, the owner's reference video): one canvas over the glass window and under the
    # cards, hidden from screen readers, never part of a screen; off on «Тохиргоо»; one still frame for reduced motion.
    canvas = TREE.by_id("bg-net")
    assert canvas["tag"] == "canvas" and canvas["attrs"].get("aria-hidden") == "true"
    assert TREE.screen_of("bg-net") is None and PAGE.index('id="bg-net"') > PAGE.index("<footer")
    assert TREE.screen_of("bgnet-btn") == "settings"
    rule = CSS[CSS.index(".bg-net {"):CSS.index("}", CSS.index(".bg-net {"))]
    assert "position: fixed;" in rule and "z-index: -1;" in rule and "pointer-events: none;" in rule
    sync = APP[APP.index("function syncBackgroundNet"):APP.index("function onBgNetClick")]
    assert "reducedMotion()" in sync and "bgNet: 'tradepilot.page.bgNet'," in APP
    # Gold since 2026-12-17 («Алтан шил»): a richer gold than the pale accent, never the pink projection or the blue
    # focus lines.
    assert "const BG_NET_RGB = '242, 193, 92';" in APP
    particles = js_parts("BG_NET_RGB", "BG_NET_SHADES", "bgNetHalo", "bgNetDraw")
    for other in ("143, 176, 255", "255, 160, 221", "166, 138, 255"):
        assert other not in particles, other


def test_the_gold_particles_twinkle_rise_and_stay_still_for_reduced_motion_in_node(tmp_path):
    # The points twinkle between 0.1 and 1, the dust rises and comes back from below, a still frame (reduced motion)
    # moves nothing, and the glow is drawn for the glowing points only, with the drawing mode put back afterwards.
    script = r"""
const calls = { arc: 0, image: 0, fills: [], strokes: [], ops: [] };
const ctx = {
  clearRect() {}, beginPath() {}, moveTo() {}, lineTo() {}, stroke() {}, fill() {},
  arc() { calls.arc += 1; },
  drawImage() { calls.image += 1; },
  set fillStyle(v) { calls.fills.push(v); }, get fillStyle() { return ''; },
  set strokeStyle(v) { calls.strokes.push(v); }, get strokeStyle() { return ''; },
  set globalCompositeOperation(v) { calls.ops.push(v); this.op = v; }, get globalCompositeOperation() { return this.op; },
  globalAlpha: 1, lineWidth: 1,
};
const BG_NET = { w: 400, h: 300, points: [], dust: [], halo: null, pointer: null, ctx: ctx };
""" + js_parts("BG_NET_LINK", "BG_NET_REACH", "BG_NET_RGB", "BG_NET_SHADES", "bgNetMote", "bgNetTwinkle", "bgNetMove",
               "bgNetRise", "bgNetDraw", "BG_NET_GROW", "bgNetSpread", "bgNetSize") + r"""
let low = 1, high = 0;
const probe = { phase: 0.3, pace: 0.002 };
for (let t = 0; t < 20000; t += 7) { const v = bgNetTwinkle(probe, t); low = Math.min(low, v); high = Math.max(high, v); }
for (let i = 0; i < 6; i += 1) {
  BG_NET.points.push({ x: 50 + i * 40, y: 100, vx: 0.2, vy: -0.1, r: 2, glows: i % 2 === 0, shade: BG_NET_SHADES[i % 3],
    phase: i, pace: 0.001 });
}
for (let i = 0; i < 5; i += 1) { BG_NET.dust.push(bgNetMote(400, 300, true)); }
const before = JSON.stringify([BG_NET.points, BG_NET.dust]);
bgNetDraw(false, 5000);
const still = JSON.stringify([BG_NET.points, BG_NET.dust]) === before;
const arcsStill = calls.arc;
const dustY = BG_NET.dust.map(function (m) { return m.y; });
bgNetDraw(true, 5033);
const rose = BG_NET.dust.every(function (m, i) { return m.y < dustY[i] || m.y > 300; });
const grain = bgNetMote(400, 300, false);
grain.y = -5;
grain.rise = 0.2;
bgNetRise(grain, 0);
const back = grain.y === 304 && grain.x >= 0 && grain.x <= 400;
BG_NET.halo = {};
calls.image = 0;
calls.ops = [];
bgNetDraw(false, 0);
const colours = calls.fills.concat(calls.strokes);
const grains = [];
for (let i = 0; i < 400; i += 1) { grains.push(bgNetMote(800, 300, true)); }
grains.forEach(function (m) { bgNetSpread(m, 400, 300, 800, 300, 4); });
const atEdge = grains.filter(function (m) { return m.x > 396; }).length;
const inside = grains.every(function (m) { return m.x >= 0 && m.x <= 400 && m.y <= 304; });
const wide = [];
for (let i = 0; i < 400; i += 1) { wide.push(bgNetMote(400, 300, true)); }
wide.forEach(function (m) { bgNetSpread(m, 800, 300, 400, 300, 4); });
const newStrip = wide.filter(function (m) { return m.x > 400; }).length;
// Through bgNetSize's own order: after the window doubles, the new half is as dense as the old one (the new points
// and grains are not spread twice), and a small growth (an address bar) moves none of those there before.
const window = { innerWidth: 800, innerHeight: 600, devicePixelRatio: 1 };
let oldHalf = 0, newHalf = 0, moved = 0;
for (let run = 0; run < 200; run += 1) {
  BG_NET.points = []; BG_NET.dust = []; BG_NET.w = 0; BG_NET.h = 0;
  BG_NET.canvas = {}; BG_NET.ctx = { setTransform() {} };
  window.innerWidth = 800; window.innerHeight = 600;
  bgNetSize();
  window.innerHeight = 660;
  const where = function (p) { return [p.x, p.y]; };
  const keptPoints = BG_NET.points.map(where);
  const keptDust = BG_NET.dust.map(where);
  bgNetSize();
  const changed = function (list, kept) {
    return list.slice(0, kept.length).filter(function (p, i) { return p.x !== kept[i][0] || p.y !== kept[i][1]; }).length;
  };
  moved += changed(BG_NET.points, keptPoints) + changed(BG_NET.dust, keptDust);
  window.innerWidth = 1600;
  bgNetSize();
  BG_NET.points.concat(BG_NET.dust).forEach(function (p) { if (p.x > 800) { newHalf += 1; } else { oldHalf += 1; } });
}
console.log(JSON.stringify({
  low: low, high: high, still: still, arcsStill: arcsStill, rose: rose, back: back,
  images: calls.image, ops: calls.ops, alpha: ctx.globalAlpha,
  foreign: colours.filter(function (c) { return /143, 176, 255|255, 160, 221|166, 138, 255/.test(c); }).length,
  gold: colours.filter(function (c) { return /242, 193, 92|255, 228, 168|222, 148, 52/.test(c); }).length,
  atEdge: atEdge, inside: inside, newStrip: newStrip, density: newHalf / oldHalf, moved: moved,
}));
"""
    got = run_node(tmp_path, "particles.js", script)
    assert 0.1 - 1e-9 <= got["low"] < 0.2 and 0.9 < got["high"] <= 1 + 1e-9
    assert got["still"] is True and got["arcsStill"] == 6 + 5  # every point and grain drawn, none moved
    assert got["rose"] is True and got["back"] is True
    assert got["images"] == 3 and got["ops"] == ["lighter", "source-over"] and got["alpha"] == 1
    assert got["foreign"] == 0 and got["gold"] > 0
    # After a resize the field stays even: no column of grains on the new right edge (about 1% of 400 would be 4 by
    # chance) and about half of them in the strip a doubled window adds.
    assert got["inside"] is True and got["atEdge"] <= 15 and 140 <= got["newStrip"] <= 260
    assert 0.9 <= got["density"] <= 1.1 and got["moved"] == 0  # spreading twice gave 1.68


def test_the_card_names_the_holiday_the_market_is_closed_for_in_node(tmp_path):
    script = (
        "function isNum(v) { return typeof v === 'number' && Number.isFinite(v); }\n"
        "function estimatedNow() { return 0; }\n"
        "function fmtStamp(t) { return 'T' + t; }\n"
        + js_parts("HOLIDAY_WORDS", "holidayWords")
        + "console.log(JSON.stringify({\n"
        "  closed: holidayWords({code: 'christmas', kind: 'closed', date: '2026-12-25', reopens_at: 5}),\n"
        "  early: holidayWords({code: 'christmas_eve', kind: 'early_close', date: '2026-12-24', reopens_at: null}),\n"
        "  unknown: holidayWords({code: 'boxing_day', kind: 'closed'}),\n"
        "  none: holidayWords(null),\n"
        "}));\n"
    )
    got = run_node(tmp_path, "holiday.js", script)
    assert got["closed"] == (
        "Баяр: Христийн мэндэлсний баяр. Алтны зах өдөржин хаалттай байж магадгүй (CME-ийн хуваариар; брокерын "
        "хуваарь өөр байж болно), T5-д нээгдэх төлөвтэй. Энэ үед дохио гарахгүй."
    )
    assert got["early"].startswith("Баяр: Христийн мэндэлсний баярын өмнөх өдөр. Алтны зах эрт хаагдсан")
    assert "нээгдэх" not in got["early"]
    assert got["unknown"] == "" and got["none"] == ""
    # Every holiday the server's calendar knows has words on the page.
    from backend.app.core import sessions

    codes = {c.code for year in range(2022, 2031) for c in sessions.holidays(year)}
    for code in codes:
        assert f"    {code}: '" in js_part("HOLIDAY_WORDS"), code
    assert "const holiday = closed ? holidayWords(tick.market_holiday) : '';" in APP
    # The analysis panel says its percentages do not know holidays, while the market is closed for one.
    assert "analysisMetaText(data, now) + analysisHolidayText(state.tick)" in APP
    caveat = run_node(tmp_path, "caveat.js", js_part("analysisHolidayText") + (
        "console.log(JSON.stringify([analysisHolidayText({market_holiday: {code: 'christmas'}}), "
        "analysisHolidayText({market_holiday: null}), analysisHolidayText(null)]));\n"))
    assert caveat[0].startswith(" · Баярын хуваарь") and caveat[1:] == ["", ""]
