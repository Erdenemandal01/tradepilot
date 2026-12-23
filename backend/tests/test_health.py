from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.app import __version__
from backend.app.config import Settings
from backend.app.main import create_app


@pytest.fixture
def client() -> TestClient:
    # An app of its own with the default settings, never main.app: conftest.py had that one built once, before any
    # test, in an empty folder that is gone by now (audit engineering 3). It also made an empty folder this test's
    # working folder, so the default data/... paths point into it.
    return TestClient(create_app(Settings(_env_file=None)))


def test_health_is_public_and_reports_a_feed_that_has_not_started(client):
    # Without the app's lifespan the live feed thread is not running.
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "version": __version__,
        "symbol": "XAUUSD",
        "feed": "not_started",
        "worker": "not_running",
        "source": "binance",
        "last_candle_age": None,
    }


def test_interactive_api_docs_are_not_public(client):
    # Every route except /api/health must require login (from Phase 7),
    # so the auto-generated docs stay switched off.
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404
