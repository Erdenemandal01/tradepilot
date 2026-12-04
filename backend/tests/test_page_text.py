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

ROOT = Path(__file__).resolve().parents[2]
APP = (ROOT / "frontend" / "static" / "app.js").read_text(encoding="utf-8")
PAGE = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")


def test_app_js_parses():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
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
                 "agrees: 'мэдээ дохиотой нэг чиглэлтэй'", "against: 'мэдээ дохионы эсрэг'", "'Phase 8-аас өмнөх'"):
        assert word in APP, word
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
    for word in ("'Ажиглалтын горим: сигналыг хаахгүй, зөвхөн тэмдэглэнэ.'", "'Шинэ сигнал түр хаагдсан'",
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
    assert "Энэ харагдац сигналыг үүсгэхгүй, өөрчлөхгүй, хаахгүй." in PAGE
    assert 'id="swing-lines"' in PAGE and "Батлах / хүчингүй болох түвшинг" not in PAGE + APP


def test_the_outcomes_panel_explains_its_words_and_shows_the_e1_block():
    assert '<details id="out-help" class="help-details">' in PAGE and "<summary>Энэ юу гэсэн үг вэ?</summary>" in PAGE
    for word in ("<strong>Симуляц</strong>", "<strong>R</strong>: SL-д хүрвэл алдах хэмжээ = 1R; +0.10 R гэдэг нь тэр алдагдлын 10%-тай тэнцэх ашиг",
                 "<strong>Win rate</strong>", "<strong>Жишиг түвшний хүрэлт</strong>", "«Дахин тооцсон» = сервер асахад түүхээс дахин тооцсон, танд хэзээ ч илгээгдээгүй"):
        assert word in PAGE, word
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
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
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
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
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
