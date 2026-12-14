import pytest

import main
from conftest import UID

ADMIN_GET = ["/api/monitor/status", "/api/monitor/ratelimit", "/api/flags", "/api/sentry-probe"]
USER_GET = ["/api/vocabulary", "/api/stats", "/api/skills", "/api/achievements",
            "/api/activity", "/api/report", "/api/forecast", "/api/challenge"]


@pytest.mark.parametrize("path", ADMIN_GET)
def test_admin_endpoints_reject_non_admin(client, monkeypatch, path):
    monkeypatch.setattr(main, "ADMIN_IDS", set())
    assert client.get(f"{path}?user_id={UID}").status_code == 403


@pytest.mark.parametrize("path", USER_GET)
def test_user_id_mismatch_forbidden(client, path):
    assert client.get(f"{path}?user_id={UID + 1}").status_code == 403


@pytest.mark.parametrize("path", USER_GET)
def test_anonymous_rejected(path, conn):
    from fastapi.testclient import TestClient
    main.api.dependency_overrides.clear()
    with TestClient(main.api) as anon:
        assert anon.get(path).status_code == 401


def test_tampered_init_data_rejected(client):
    r = client.get("/api/vocabulary", headers={"X-Telegram-Init-Data": "user=%7B%22id%22%3A1%7D&hash=deadbeef"})
    assert r.status_code == 401
