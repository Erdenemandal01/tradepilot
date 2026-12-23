"""The tests' isolation from this PC (conftest.py; the outside audit of 2026-12-16, engineering 3).

Inside every test: no TRADEPILOT_* variable, no .env, an empty working folder of its own, and settings at their
defaults. Shown in this run, and in a fresh pytest started from a folder that holds a fake .env, with TRADEPILOT_*
variables exported and no node on PATH. The .env and the variables hold a value each that stops an app built from
them: a test file that imports backend.app.main is still collected and passes. That run also shows
TRADEPILOT_REQUIRE_NODE=1 turning a missing node into a failure instead of a skip.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from backend.app.config import Settings, get_settings
from backend.app.datasource import make_source
from backend.tests import conftest, test_page_text

THIS = Path(__file__).resolve()
DEFAULTS = {name: field.default for name, field in Settings.model_fields.items()}

FAKE_ENV = (
    "TRADEPILOT_SYMBOL=FAKEUSD\nTRADEPILOT_JOURNAL_PATH=fake/signals.db\nTRADEPILOT_PASSWORD_HASH=fake-hash\n"
    "TRADEPILOT_PRICE_SOURCE=nonsense\n"  # make_source refuses it: main.app could not be built from this file
)
EXPORTED = {
    "TRADEPILOT_BINANCE_SYMBOL": "EXPORTEDUSDT",
    "TRADEPILOT_SELECTIVE_MODEL_PATH": "exported/model.json",
    "tradepilot_session_hours": "99",  # written in lower case: settings and Windows ignore the case
}
REFUSED = "H1"  # exported as TRADEPILOT_SIGNAL_TIMEFRAME for the fresh run only: Settings itself refuses it


def test_settings_inside_a_test_see_no_env_file_and_no_exported_variable():
    assert conftest.exported_settings() == []
    here = Path.cwd().resolve()
    assert here != conftest.ROOT and list(here.iterdir()) == []  # an empty folder of its own: no .env, no data/
    assert Settings().model_dump() == DEFAULTS
    assert get_settings().model_dump() == DEFAULTS


def test_a_fresh_run_from_a_folder_with_a_fake_env_and_exported_settings_sees_neither(tmp_path, monkeypatch):
    launch = tmp_path / "launch"
    launch.mkdir()
    (launch / ".env").write_text(FAKE_ENV, encoding="utf-8")
    # Not vacuous: read on purpose, the fake .env and the variables do reach Settings, and each would stop main.app.
    planted = Settings(_env_file=launch / ".env")
    assert planted.symbol == "FAKEUSD"
    with pytest.raises(ValueError, match="unknown price source 'nonsense'"):
        make_source(planted)
    for name, value in EXPORTED.items():
        monkeypatch.setenv(name, value)
    exported = Settings(_env_file=None)
    assert (exported.binance_symbol, exported.selective_model_path, exported.session_hours) == (
        "EXPORTEDUSDT", "exported/model.json", 99)
    with pytest.raises(ValueError, match="TRADEPILOT_SIGNAL_TIMEFRAME must be M15"):
        Settings(_env_file=None, signal_timeframe=REFUSED)

    env = {name: value for name, value in os.environ.items() if not name.upper().startswith(("TRADEPILOT_", "PYTEST_"))}
    env.update(EXPORTED, TRADEPILOT_SIGNAL_TIMEFRAME=REFUSED, TRADEPILOT_REQUIRE_NODE="1",
               PATH=str(Path(sys.executable).parent))  # no node on PATH
    page_text = Path(test_page_text.__file__).resolve()
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-rA", "-p", "no:cacheprovider", f"--basetemp={tmp_path / 'basetemp'}",
         f"{THIS}::test_settings_inside_a_test_see_no_env_file_and_no_exported_variable",
         f"{THIS.with_name('test_health.py')}::test_health_is_public_and_reports_a_feed_that_has_not_started",
         f"{page_text}::test_app_js_parses"],
        cwd=launch, env=env, capture_output=True, text=True, encoding="utf-8", timeout=300,
    )
    out = result.stdout + result.stderr
    lines = out.splitlines()
    assert result.returncode == 1 and "1 failed, 2 passed" in out, out
    passed = [line for line in lines if line.startswith("PASSED")]
    assert len(passed) == 2, out
    for name in ("test_settings_inside_a_test_see_no_env_file_and_no", "test_health_is_public_and_reports_a_feed"):
        assert len([line for line in passed if f"::{name}" in line]) == 1, out  # test_health imports main
    failed = [line for line in lines if line.startswith("FAILED")]
    assert len(failed) == 1 and "::test_app_js_parses" in failed[0], out
    assert "node is not installed, and TRADEPILOT_REQUIRE_NODE=1 says the node tests must run" in lines, out
    assert [path.name for path in launch.iterdir()] == [".env"]  # nothing written into the folder it started from


def test_a_missing_node_skips_and_with_the_switch_fails(monkeypatch):
    monkeypatch.setattr(test_page_text.shutil, "which", lambda name: None)
    monkeypatch.setattr(conftest, "NODE_REQUIRED", False)
    with pytest.raises(pytest.skip.Exception, match="node is not installed"):
        test_page_text.find_node()
    monkeypatch.setattr(conftest, "NODE_REQUIRED", True)
    with pytest.raises(pytest.fail.Exception, match="TRADEPILOT_REQUIRE_NODE=1"):
        test_page_text.find_node()
    monkeypatch.setattr(test_page_text.shutil, "which", lambda name: "node-found" if name == "node" else None)
    assert test_page_text.find_node() == "node-found"
