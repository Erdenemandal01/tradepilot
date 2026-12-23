"""Audit K4 (system audit of 2026-12-16, engineering/1 and signals/7): the example settings no longer switch off every
announced signal, and the page says while selective mode is on.

.env.example set TRADEPILOT_SELECTIVE_ONLY=true while the code's default is false, so a .env rebuilt from it (a new
PC, the second developer's setup) stopped the M15 announcements and their e-mails with nothing on the page to say
why. The example now says false, with a comment that explains the mode, and a banner with fixed words is shown from
the server's own selective_only field, on every tick and with every snapshot. What selective mode does is unchanged
(test_selective_delivery.py), system alert e-mails off included: the comment and the banner both say so. (Take those
words out again if system alerts are one day e-mailed in every mode.)
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from backend.app.config import Settings
from backend.tests.test_live import make_world  # noqa: F401 - the fixture
from backend.tests.test_page_text import CSS, PAGE, TREE, js_part, js_parts, run_node

EXAMPLE = Path(__file__).resolve().parents[2] / ".env.example"
SWITCH = "TRADEPILOT_SELECTIVE_ONLY"


def example_lines() -> list[str]:
    return EXAMPLE.read_text(encoding="utf-8").splitlines()


def test_the_env_example_keeps_selective_mode_off_as_the_code_does(monkeypatch):
    for name in [name for name in os.environ if name.upper().startswith("TRADEPILOT_")]:
        monkeypatch.delenv(name)  # settings exported in the shell that runs the tests stay out
    assert [line for line in example_lines() if line.startswith(SWITCH + "=")] == [SWITCH + "=false"]
    assert Settings(_env_file=str(EXAMPLE)).selective_only is False
    assert Settings(_env_file=None).selective_only is False  # the code's default, which the example repeats


def test_the_comment_above_the_switch_explains_the_mode_and_what_true_stops():
    lines = example_lines()
    at = lines.index(SWITCH + "=false")
    comment: list[str] = []
    for line in reversed(lines[:at]):
        if not line.startswith("#"):
            break
        comment.insert(0, line[1:].strip())
    words = " ".join(comment)
    assert words.startswith("Selective-only mode.")
    assert "false (the default)" in words and "announced on the page and by e-mail" in words
    assert "true: the M15 signals are no longer announced, e-mailed" in words
    assert "TRADEPILOT_SELECTIVE_MODEL_PATH" in words and "nothing is announced at all" in words
    assert "System alert e-mails (feed down, failed backup) and the browser's feed-down notice stop too" in words
    assert "banner" in words
    assert lines[at + 1] == "TRADEPILOT_SELECTIVE_MODEL_PATH=data/selective_direction_model.json"


def test_the_selective_banner_has_fixed_mongolian_words_and_shows_on_every_screen():
    banner = TREE.by_id("selective-banner")
    assert banner["tag"] == "section" and "hidden" in banner["attrs"]
    assert TREE.screen_of("selective-banner") is None  # outside the five screens, like the news window banner
    assert banner["attrs"]["aria-label"] == "Сонгомол горим"
    assert banner["attrs"]["class"] == "card news-banner"  # the news banner's look; no new style
    assert all(f".{name} {{" in CSS for name in ("news-banner", "news-banner-title", "news-banner-text"))
    text = re.sub(r"\s+", " ", banner["text"]).strip()
    assert text.startswith("Сонгомол горим асаалттай: M15 дохио зарлагдахгүй")
    assert "и-мэйлээр явахгүй" in text and "загварын файл байхгүй бол нэг ч дохио зарлагдахгүй" in text
    assert "системийн мэдэгдэл и-мэйлээр явахгүй, зөвхөн хуудсанд бичигдэнэ" in text
    assert "TRADEPILOT_SELECTIVE_ONLY=false" in text
    assert "сигнал" not in text.lower()
    # Drawn on every tick and with the snapshot's other parts; only shown or hidden, never written by the script.
    assert "safe(renderSelectiveBanner);" in js_part("takeTick")
    assert "safe(renderSelectiveBanner);" in js_part("renderSnapshotParts")
    assert js_part("renderSelectiveBanner").count("\n") == 3
    assert "show($('selective-banner'), selectiveMode());" in js_part("renderSelectiveBanner")


def test_the_banner_is_as_high_as_its_words():
    """Seen in a browser on 2026-12-23: .news-banner is a column, and .news-banner-text grows from a basis of 240 px,
    a width inside the row .news-banner-head. Straight inside the column it was a height: a tall empty box."""
    assert "flex: 1 1 240px;" in CSS[CSS.index(".news-banner-text {"):].split("}")[0]
    markup = PAGE[PAGE.index('<section id="selective-banner"'):].split("</section>")[0]
    order = re.findall(r'<(?:section|div)[^>]* class="([^"]+)"', markup)
    assert order == ["card news-banner", "news-banner-head", "news-banner-text"]


def test_the_banner_follows_selective_only_from_the_tick_or_the_snapshot_in_node(tmp_path):
    script = (
        "const node = { hidden: true };\n"
        "function $(id) { return id === 'selective-banner' ? node : null; }\n"
        "const state = { tick: null, snap: null };\n"
        + js_parts("show", "selectiveMode", "renderSelectiveBanner")
        + "const out = [];\n"
        "function step(tick, snap) { state.tick = tick; state.snap = snap; renderSelectiveBanner(); out.push(node.hidden); }\n"
        "step(null, null);\n"  # nothing known yet
        "step(null, { selective_only: true });\n"  # the snapshot says it
        "step({ selective_only: true }, {});\n"  # the tick says it
        "step({}, {});\n"  # the field is absent outside selective mode
        "step({ selective_only: false }, { selective_only: false });\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    assert run_node(tmp_path, "selective_banner.js", script) == [True, False, False, True, True]


def test_the_banner_shows_from_the_ticks_alone_while_the_snapshot_fails_in_node(tmp_path):
    script = (
        "const node = { hidden: true };\n"
        "function $(id) { return id === 'selective-banner' ? node : null; }\n"
        "const state = { tick: null, snap: null, lost: false };\n"  # GET /api/state never answered
        "function renderLive() {} function applyBars() {} function syncPriceLines() {}\n"
        "function requestPositionRedraw() {} function syncForecast() {}\n"
        + js_parts("safe", "show", "selectiveMode", "renderSelectiveBanner", "takeTick")
        + "const out = [];\n"
        "for (const tick of [{}, { selective_only: true }, {}]) { takeTick(tick, true); out.push(node.hidden); }\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    assert run_node(tmp_path, "selective_banner_ticks.js", script) == [True, False, True]


def test_the_server_sends_selective_only_only_in_selective_mode(make_world):
    assert "selective_only" not in make_world().feed.snapshot()
    assert "selective_only" not in make_world().feed.tick()
    strict = make_world(selective_only=True)
    assert strict.feed.snapshot()["selective_only"] is True and strict.feed.tick()["selective_only"] is True
