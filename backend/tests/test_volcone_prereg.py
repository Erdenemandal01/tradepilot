"""The cone's pre-registration (docs/prereg/2026-12-20-volcone-v1.*): its constants are the code's, its text states
the model, the gate and what was seen, and once frozen its hash file matches both files.

The .sha256 file is written by hand at the owner's freeze; until then the hash test is skipped and the server writes
no forward row.
"""

from __future__ import annotations

import json

import pytest

from backend.app import volcone_log as vl
from backend.app.core import sessions
from backend.app.core import volcone as vc

MD = vl.PREREG_DIR / f"{vl.PREREG_NAME}.md"
JSON = vl.PREREG_DIR / f"{vl.PREREG_NAME}.json"
SHA = vl.PREREG_DIR / f"{vl.PREREG_NAME}.sha256"
CONSTANTS = (
    "MODEL_VERSION", "BASE_TF", "BASE_SECONDS", "DAY", "WEEK", "MONDAY", "QUANTILES", "BANDS", "NOMINAL", "HORIZONS",
    "LOOKBACK_DAYS", "LONG_MIN_DAYS", "STATES", "CLASS_AHEAD", "MIN_INDEPENDENT", "WEAK_TAIL_INDEPENDENT",
    "MIN_SAMPLES", "MAX_MISSING_SHARE", "ORIGINS", "MAX_LATE", "GATE_MIN_SCORED", "GATE_MIN_WEEKS", "BOOT_DRAWS",
    "BOOT_SEED",
)  # fmt: skip


def test_constants_equal_the_preregistration_json():
    body = json.loads(JSON.read_text(encoding="utf-8"))
    assert body["name"] == vl.PREREG_NAME == "2026-12-20-volcone-v1"
    assert body["model_version"] == vc.MODEL_VERSION
    assert set(body["constants"]) == set(CONSTANTS)
    for name in CONSTANTS:
        code = json.loads(json.dumps(getattr(vc, name)))  # tuples as lists, as JSON holds them
        assert body["constants"][name] == code, name
    assert body["calendar"] == sessions.CALENDAR_LABEL
    assert body["settlement"]["unscorable"] == list(vl.GIVE_UP_REASONS)
    assert body["explored_period"]["from"] == 1780272000 and body["explored_period"]["to"] == 1797120000


def test_the_md_states_the_model_gate_and_what_was_seen():
    text = MD.read_text(encoding="utf-8")
    for phrase in (
        "MODEL_VERSION = 1", "BOOT_DRAWS, BOOT_SEED = 2000, 20261221", "### 6.4 One model", "### 6.6 Settlement verdict",
        "## 3. What was seen before freezing", "## 7. Reading rule", "at least 300 scored rows from at least 12 UTC weeks",
        "same-state samples", "the one-hour rule for \"closed\"", "every back-test figure on Binance data before the "
        "freeze is exploratory", "no forward row", "No pooling across lookbacks, horizons, feeds or market states",
        "`no_candles`", "`no_history_call`", "`source_silent`", "«дохио»", "CME's, not MOT Capital's",
    ):
        assert phrase in text, phrase
    assert "сигнал" not in text.casefold()
    assert "2026-12-21-volcone" not in text and "2026-12-21-volcone" not in JSON.read_text(encoding="utf-8")


def test_the_hash_file_when_present_matches_both_files():
    if not SHA.exists():
        pytest.skip("not frozen yet: the owner writes the .sha256 file by hand")
    md_hash, reason = vl.prereg_sha256()
    assert reason is None and md_hash == vl.lf_sha256(MD)
