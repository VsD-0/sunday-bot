import pytest
from fastapi.testclient import TestClient

import main
from conftest import UID
from core import api_app

ADMIN_GET = ["/api/monitor/status", "/api/monitor/ratelimit", "/api/flags", "/api/sentry-probe"]
USER_GET = ["/api/vocabulary", "/api/stats", "/api/skills", "/api/achievements",
            "/api/activity", "/api/report", "/api/forecast", "/api/challenge"]

@pytest.fixture
def strict_client(client):
    """Убирает override, чтобы тестировать настоящую логику require_user."""
    api_app.api.dependency_overrides.clear()
    yield client

@pytest.mark.parametrize("path", ADMIN_GET)
def test_admin_endpoints_reject_non_admin(strict_client, monkeypatch, path):
    monkeypatch.setattr(main, "ADMIN_IDS", set())
    assert strict_client.get(f"{path}?user_id={UID}").status_code == 403

@pytest.mark.parametrize("path", USER_GET)
def test_user_id_mismatch_forbidden(strict_client, path):
    # require_user вернет 403 ДО выполнения тела эндпоинта, поэтому TypeError не будет
    assert strict_client.get(f"{path}?user_id={UID + 1}").status_code == 403

@pytest.mark.parametrize("path", USER_GET)
def test_anonymous_rejected(conn, path):
    api_app.api.dependency_overrides.clear()
    with TestClient(api_app.api) as anon:
        assert anon.get(path).status_code == 401

def test_tampered_init_data_rejected(strict_client):
    # initData проверяется первым и падает с 401, даже если есть валидный Bearer токен
    r = strict_client.get(
        "/api/vocabulary",
        headers={"X-Telegram-Init-Data": "user=%7B%22id%22%3A1%7D&hash=deadbeef"}
    )
    assert r.status_code == 401

def test_valid_session_token_accepted(strict_client, conn):
    conn.fetch_result = []
    assert strict_client.get(f"/api/vocabulary?user_id={UID}").status_code == 200
