from datetime import time
from unittest.mock import AsyncMock

import main
from conftest import UID
from core import runtime


def test_metrics_token(client, monkeypatch):
    monkeypatch.setattr(main, "METRICS_TOKEN", "t")
    assert client.get("/metrics").status_code == 403
    assert client.get("/metrics?token=t").status_code == 200


def test_rate_limit_429(client, monkeypatch):
    monkeypatch.setattr(main, "ADMIN_IDS", set())
    monkeypatch.setattr(main, "RATE_LIMITS", {k: (1, 60) for k in main.RATE_LIMITS})
    runtime._RATE.clear()
    assert client.get("/api/version").status_code == 200
    r = client.get("/api/config")
    assert r.status_code == 429 and "Retry-After" in r.headers


def test_webhook_paths(client, monkeypatch):
    monkeypatch.setattr(main, "WEBHOOK_SECRET", "s")
    monkeypatch.setattr(main, "_safe_feed", AsyncMock())
    good = {"X-Telegram-Bot-Api-Secret-Token": "s"}
    assert client.post("/webhook", json={"update_id": 1}, headers=good).status_code == 200
    assert client.post("/webhook", json={}, headers={"X-Telegram-Bot-Api-Secret-Token": "bad"}).status_code == 403
    assert client.post("/webhook", content=b"{", headers=good).status_code == 400


def test_sentry_probe_modes(client, monkeypatch):
    import sentry_sdk
    monkeypatch.setattr(runtime, "SENTRY_ENABLED", False)
    assert client.get(f"/api/sentry-probe?user_id={UID}").json()["sentry"] is False
    monkeypatch.setattr(runtime, "SENTRY_ENABLED", True)
    monkeypatch.setattr(sentry_sdk, "flush", lambda *a, **k: True)
    assert client.get(f"/api/sentry-probe?user_id={UID}&mode=exception").json()["sentry"] is True


def test_client_error_forwarded(client, monkeypatch):
    import sentry_sdk
    monkeypatch.setattr(runtime, "SENTRY_ENABLED", True)
    monkeypatch.setattr(sentry_sdk, "capture_event", lambda ev: "id")
    runtime._client_err_hits.clear()
    assert client.post("/api/client-error", json={"message": "boom", "user_id": UID}).json()["forwarded"] is True


def test_monitor_endpoints(client):
    assert client.get(f"/api/monitor/status?user_id={UID}").json()["threshold"] == main.MONITOR_FAIL_THRESHOLD
    assert "limits" in client.get(f"/api/monitor/ratelimit?user_id={UID}").json()


def test_flags_endpoints(client, conn):
    conn.fetch_result = [{"key": "experiment_hello", "description": "d", "enabled": True, "rollout": 50}]
    runtime._flags_cache.update({"ts": 0.0, "data": {}})
    assert client.get(f"/api/flags?user_id={UID}").json()[0]["key"] == "experiment_hello"
    assert "experiment_hello" in client.get(f"/api/flags/me?user_id={UID}").json()
    assert client.post("/api/flags", json={"key": "new_ui", "rollout": 10}).json()["ok"]
    assert client.post("/api/flags", json={"key": "BAD KEY"}).status_code == 422


def test_export_csv_and_import_replace(client, conn):
    conn.fetch_result = [{"word": "물", "translation": "вода", "interval": 1, "next_review": None,
                          "created_at": None, "topic": None, "synonyms": None, "antonyms": None,
                          "level": 1, "fav": False, "ef": 2.5, "reps": 0}]
    assert client.get(f"/api/export?user_id={UID}&format=csv").text.startswith("word,translation")
    r = client.post("/api/import", json={"words": [{"word": "물", "translation": "вода"}], "mode": "replace"}).json()
    assert r["imported"] == 1
    assert any("DELETE FROM vocabulary" in q for _, q, _ in conn.queries)


def test_dictation_next_then_check(client, monkeypatch):
    async def fake_pick(user_id):
        return ("물", "вода")

    monkeypatch.setattr(main.jobs, "pick_dictation_word", fake_pick)
    nxt = client.get("/api/dictation/next").json()
    res = client.post("/api/dictation/check",
                      json={"round_id": nxt["round_id"], "answer": "물"}).json()
    assert res["correct"] is True
    assert res["done"] is True


def test_dictation_check_rejects_foreign_round(client):
    runtime.DICTATION_ROUNDS["foreign"] = {
        "user_id": UID + 1, "word": "물", "translation": "вода",
        "ts": time.time(), "mistakes": 0, "pos": 0,
    }
    r = client.post("/api/dictation/check", json={"round_id": "foreign", "answer": "물"})
    assert r.status_code == 404
