from unittest.mock import AsyncMock

import main


class FakeComm:
    def __init__(self, text, voice, rate=None):
        self.text = text

    async def save(self, path):
        with open(path, "wb") as f:
            f.write(b"ID3fake")


def test_tts_endpoint(client, monkeypatch):
    monkeypatch.setattr(main.edge_tts, "Communicate", FakeComm)
    r = client.get("/api/tts?text=물")
    assert r.status_code == 200 and r.headers["content-type"].startswith("audio/mpeg")


def test_tts_error(client, monkeypatch):
    class Bad(FakeComm):
        async def save(self, path):
            raise RuntimeError("edge down")

    monkeypatch.setattr(main.edge_tts, "Communicate", Bad)
    assert client.get("/api/tts?text=물").status_code == 500


def test_pronunciation_compare(client, monkeypatch):
    monkeypatch.setattr(main, "transcribe_bytes", AsyncMock(return_value="물"))
    r = client.post(
        "/api/pronunciation/compare",
        data={"target": "물"},
        files={"file": ("a.webm", b"x", "audio/webm")},
    )
    assert r.status_code == 200 and r.json()["accuracy"] == 1.0


def test_webhook_secret_and_payload(client, monkeypatch):
    monkeypatch.setattr(main, "WEBHOOK_SECRET", "sec")
    monkeypatch.setattr(main, "_safe_feed", AsyncMock())
    good = {"X-Telegram-Bot-Api-Secret-Token": "sec"}
    assert client.post("/webhook", json={}, headers={"X-Telegram-Bot-Api-Secret-Token": "bad"}).status_code == 403
    assert client.post("/webhook", content=b"{", headers=good).status_code == 400
    assert client.post("/webhook", json={"update_id": 1}, headers=good).status_code == 200
