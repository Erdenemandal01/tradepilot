"""What the owner had taken off «Шууд самбар» (2026-12-25) is gone from the page files, down to the code.

The chart's buttons «Туршилтын таамаг» (the zigzag path) and «Дараагийн 4 цагийн хүрээ» (the bands), with everything they
drew into the future, and the three cards «Хэлбэлзлийн хүрээ». «7 хоног» stays with its own answer
(test_page_week_plot.py), so do «Таамаг», «Таамгийн бүртгэл» and «Таамгийн үнэлгээ». The chart's history presets and the
button back to the newest candle work on candles alone.
"""

from __future__ import annotations

import re

import pytest

from backend.tests.test_page_text import APP, CSS, PAGE, TREE, js_part, js_parts, range_script, run_node

FILES = {"index.html": PAGE, "app.js": APP, "styles.css": CSS}


@pytest.mark.parametrize("name", FILES)
def test_the_removed_ids_classes_and_code_are_gone(name):
    text = FILES[name]
    for part in ("zigzag", "outlook", "volcone", "vol-cone", "daycone", "nowcone", "forecast-toggle", "forecast-note", "forecast-tf",
                 "forecast-name", "forecast-prefix", "chart-main", "cone-until", "cone-median", "cone-details", "cone-band"):
        assert part not in text.lower(), part
    for word in ("forecastPref", "toggleForecast", "syncForecast", "refreshProjection", "FORECAST_COLOR", "coneSteps", "CONE_STEPS",
                 "coneDuration", "coneCheckpoints", "coneScale", "keepConeAnchor", "weekOnly", "CONE_COVERED", "drawForecastSeries",
                 "--forecast", "--purple"):
        assert word not in text, word
    # Of the range cone the week panel's reader and its request are left, nothing else.
    assert set(re.findall(r"\w*rangecone\w*", text, re.I)) == ({"readRangeCone"} if name == "app.js" else set())
    assert set(re.findall(r"[\w/.-]*range-cone[^\s,'\"]*", text)) == ({"/api/range-cone?tf=D1"} if name == "app.js" else set())


def test_no_visible_text_names_a_removed_thing():
    # «туршилтын таамаг» in small letters stays: the week's own words for its path.
    for words in ("Туршилтын таамаг", "цагийн хүрээ", "Хэлбэлзлийн хүрээ", "Одоогийн хэлбэлзэл", "Урт хугацаа (", "Нуугдсан таамаг"):
        assert words not in PAGE and words not in APP, words
    for stem in ("зигзаг", "хэлбэлзлийн", "хэлбэлзэл"):  # a win rate «их хэлбэлздэг» in the help is another thing
        assert stem not in (PAGE + APP).casefold(), stem
    note = js_part("renderForecastEval")
    assert "'Энд зөвхөн M15-ийн 60 минутын загварыг үнэлсэн.'" in note


def test_nothing_reads_or_writes_the_old_choices():
    keys = re.findall(r"'(tradepilot\.[\w.]+)'", APP)
    assert len(keys) == len(set(keys)) and "tradepilot.chart.week" in keys
    for old in ("forecast", "rangeCone", "zigzag", "volcone", "volconeDaily"):
        assert not [key for key in keys if old in key.split(".")], old
    store = js_part("STORE")
    names = re.findall(r"^    (\w+): '", store, re.M)
    assert len(names) == len(re.findall(r"'tradepilot\.", store))
    used = set(re.findall(r"\bSTORE\.(\w+)", APP))
    assert used == set(names)  # no key without a reader, no reader without a key


def test_every_reference_inside_the_page_and_the_stylesheet_has_its_element():
    ids = {n["attrs"]["id"] for n in TREE.nodes if "id" in n["attrs"]}
    for node in TREE.nodes:
        for name in ("aria-controls", "aria-describedby", "aria-labelledby", "for"):
            missing = set(node["attrs"].get(name, "").split()) - ids
            assert not missing, (node["tag"], node["attrs"].get("id"), name, missing)
    rules = " ".join(re.findall(r"([^{}]*)\{", re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)))
    styled = set(re.findall(r"#([a-zA-Z][\w-]*)", rules))
    assert "week-line" in styled and styled <= ids, styled - ids
    # The ids the script builds from a name (layer-ob, ...) are the page's own too; plain ones: test_page_text.py.
    layers = re.findall(r"^    \['(\w+)', ", js_part("LAYERS"), re.M)
    assert len(layers) == 6 and {f"{head}{name}" for head in ("layer-", "layer-legend-") for name in layers} <= ids


@pytest.mark.parametrize("tf", ["M1", "M15", "H1", "D1", "W1", "MN1"])
def test_the_presets_and_the_follow_button_work_on_candles_alone(tmp_path, tf):
    # Each preset ends at the newest candle and its right gap, with exactly its own candles in view; scrolled into the
    # history the button appears, and one press brings the newest candle back at the same width. No name here belongs to a
    # removed drawing and nothing is asked of the server: the script would stop on either.
    script = range_script() + js_parts("show", "pickViewRange", "startView", "reducedMotion", "toRealTime", "updateFollowButton", "onFollowClick") + (
        f"const TF = '{tf}';\n") + r"""
const assert = require('node:assert/strict');
const saved = {}, said = [], window = {};
function writeStore(key, value) { saved[key] = value; }
function announce(text) { said.push(text); }
chart.tf = chart.loadedTf = TF; chart.bars = barsOf(TF, 1500); chart.bars.at(-1).closed = false;
chart.api.priceScale = () => ({ width: () => 56 });
const last = 1499, follow = $('chart-follow'), wide = () => applied.to - applied.from;
follow.parentElement = $('chart-box');
scale.applyOptions = options => { scale.pinned = options.rightBarStaysOnScroll; };
scale.scrollToRealTime = () => { pending = { from: last + 4 - wide(), to: last + 4 }; };
function next() { NOW += 2000; frame(); updateFollowButton(); }
function drag(by) { NOW += 2000; applied = { from: applied.from + by, to: applied.to + by }; onViewRangeChange(); updateFollowButton(); }
let shown = 0;
for (const [id, label, seconds] of RANGES) {
  if (rangeLimit(id, rangeReach())) { // off on this interval: its reason is said, the view stays
    const before = { ...applied }, off = { title: label, getAttribute: () => 'true' };
    pickViewRange(id, off); assert.equal(said.pop(), label); assert.equal(pending, null); assert.deepEqual(applied, before);
    continue;
  }
  shown += 1;
  pickViewRange(id); next();
  const candles = seconds === null ? 1500 : Math.floor(seconds / tfSeconds(TF));
  assert.deepEqual(applied, { from: last - candles + 0.5, to: last + 4 }, id);
  assert.deepEqual([saved['tradepilot.chart.range'], viewRange.choice, viewRange.manual, follow.hidden, scale.pinned], [id, id, false, true, true], id);
  drag(-200);
  assert.deepEqual([follow.hidden, viewRange.manual, scale.pinned], [false, false, false], id);
  const width = wide();
  onFollowClick(); next();
  assert.equal(applied.to, last + 4); assert.ok(Math.abs(wide() - width) < 1e-6);
  assert.deepEqual([follow.hidden, viewRange.manual], [true, false], id);
}
// Candles come in and a fresh load of the interval: the choice made last is put back over them.
applied = { from: 0, to: 90 }; startView(); next();
assert.deepEqual(applied, { from: -0.5, to: last + 4 }); assert.equal(viewRange.choice, 'all');
console.log(shown);
"""
    assert run_node(tmp_path, "presets.cjs", script) == {"M1": 5, "M15": 6, "H1": 5, "D1": 2, "W1": 1, "MN1": 1}[tf]
    for name in ("onFollowClick", "updateFollowButton", "rangeLogical", "renderHistoryWindow"):
        assert "cone" not in js_part(name).lower() and "forecast" not in js_part(name).lower(), name
    assert "on('chart-follow', 'click', onFollowClick);" in APP
