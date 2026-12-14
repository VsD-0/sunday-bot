import pytest
from fastapi.testclient import TestClient

import main
from conftest import UID

ADMIN_GET = ["/api/monitor/status", "/api/monitor/ratelimit", "/api/flags", "/api/sentry-probe"]
USER_GET = ["/api/vocabulary", "/api/stats", "/api/skills", "/api/achievements",
            "/api/activity", "/api/report", "/api/forecast", "/api/challenge"]


@pytest.fixture
def strict_client(client):
    """Тот же клиент, но БЕЗ override require_user: авторизация сессионным токеном, как в проде."""
    main.api.dependency_overrides.clear()
    yield client


@pytest.mark.parametrize("path", ADMIN_GET)
def test_admin_endpoints_reject_non_admin(strict_client, monkeypatch, path):
    monkeypatch.setattr(main, "ADMIN_IDS", set())
    assert strict_client.get(f"{path}?user_id={UID}").status_code == 403


@pytest.mark.parametrize("path", USER_GET)
def test_user_id_mismatch_forbidden(strict_client, path):
    assert strict_client.get(f"{path}?user_id={UID + 1}").status_code == 403


@pytest.mark.parametrize("path", USER_GET)
def test_anonymous_rejected(conn, path):
    main.api.dependency_overrides.clear()
    with TestClient(main.api) as anon:
        assert anon.get(path).status_code == 401


def test_tampered_init_data_rejected(conn):
    main.api.dependency_overrides.clear()
    with TestClient(main.api) as c:
        r = c.get("/api/vocabulary",
                  headers={"X-Telegram-Init-Data": "user=%7B%22id%22%3A1%7D&hash=deadbeef"})
    assert r.status_code == 401


def test_valid_session_token_accepted(strict_client):
    assert strict_client.get(f"/api/vocabulary?user_id={UID}").status_code == 200
