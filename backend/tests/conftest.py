"""Shared by every test in backend/tests: each test runs cut off from this PC's own settings and data folder.

The outside audit of 2026-12-16 (engineering 3) found tests reading the laptop's own .env and the live server's
data/ folder: the server is started from the development folder so that its real .env and data/ are used, and
pytest runs from that same folder. Before each test the autouse fixture below

- removes every TRADEPILOT_* environment variable (a setting exported in the shell that runs pytest never reaches
  a test; a test that needs one sets it itself with monkeypatch.setenv),
- makes an empty folder of its own the working folder, so Settings() finds no .env there and every relative default
  path (data/signals.db, data/selective_direction_model.json, ...) points into that folder, never into data/,
- empties get_settings()'s cache, so no test is handed settings that an import or an earlier test read.

Monkeypatch puts all three back after the test. A test reads committed files (frontend/, docs/, backend/) from ROOT,
never by a path relative to the working folder. A few tests read the read-only archive
data/binance_XAUUSDT_M15_history.csv on purpose, by absolute path, and skip when it is missing.

backend.app.main builds its module-level app (main.app) when it is imported; this file imports it once, from an empty
folder and without those variables, before any test file is collected. So a setting of this PC that main refuses (an
unknown price source, say) stops no test file. No test uses that app (test_health builds its own).
"""

from __future__ import annotations

import importlib
import os
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from backend.app.config import get_settings

ROOT = Path(__file__).resolve().parents[2]  # the repository root
PREFIX = "TRADEPILOT_"

# TRADEPILOT_REQUIRE_NODE=1: a test that needs node fails when node is missing instead of skipping
# (test_page_text.find_node). Read once here, when pytest loads this file, before any test: the fixture below
# removes the variable inside every test.
NODE_REQUIRED = os.environ.get("TRADEPILOT_REQUIRE_NODE", "").strip() == "1"


def exported_settings() -> list[str]:
    """Every TRADEPILOT_* variable in this process's environment (names on Windows ignore case)."""
    return [name for name in os.environ if name.upper().startswith(PREFIX)]


@pytest.fixture(autouse=True)
def cut_off_from_this_pc(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in exported_settings():
        monkeypatch.delenv(name)
    # An empty folder of its own, not the test's tmp_path: a test that lists its tmp_path sees only its own files.
    monkeypatch.chdir(tmp_path_factory.mktemp("cwd"))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _build_the_module_app_from_defaults() -> None:
    """Import backend.app.main with nothing of this PC in reach. Every later import of it gets this same module."""
    here = os.getcwd()
    saved = {name: os.environ.pop(name) for name in exported_settings()}
    try:
        with tempfile.TemporaryDirectory() as empty:
            os.chdir(empty)
            try:
                importlib.import_module("backend.app.main")
            finally:
                os.chdir(here)  # before the folder goes: Windows does not remove a working folder
    finally:
        os.environ.update(saved)
        get_settings.cache_clear()


_build_the_module_app_from_defaults()  # after NODE_REQUIRED, which reads one of those variables
