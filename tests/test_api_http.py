import main
from core import runtime


def vocab_row(**kw):
    base = {"id": 1, "word": "물", "translation": "вода", "next_review": None,
            "topic": None, "synonyms": None, "antonyms": None, "level": 1,
            "fav": False, "senses": None, "mistakes": 0, "interval": 1}
    base.update(kw)
    return base


def test_version_and_config(client):
    assert client.get("/api/version").status_code == 200
    cfg = client.get("/api/config").json()
    assert "error_reporting" in cfg and "sentry_status" in cfg


def test_health_ok_and_degraded(client, conn):
    conn.fetchval_result = 1
    assert client.get("/health").json()["db"] is True
    conn.fetchval_result = None
    conn.fetchval_queue = []

    async def boom(*a, **k):
        raise RuntimeError("db down")

    conn.fetchval = boom
    r = client.get("/health")
    assert r.status_code == 503 and r.json()["db"] is False


def test_vocabulary_shape(client, conn):
    conn.fetch_result = [vocab_row(synonyms='[{"kr":"불","ru":"огонь"}]')]
    data = client.get("/api/vocabulary?user_id=952190739").json()
    assert data[0]["word"] == "물" and data[0]["synonyms"] == [{"kr": "불", "ru": "огонь"}]


def test_vocabulary_topic_filter(client, conn):
    conn.fetch_result = [vocab_row(topic="food")]
    client.get("/api/vocabulary?user_id=952190739&topic=food")
    assert any("topic=$2" in q for _, q, _ in conn.queries)


def test_due_and_mistakes(client, conn):
    conn.fetch_result = [vocab_row()]
    assert len(client.get("/api/due-words?user_id=952190739").json()) == 1
    assert len(client.get("/api/mistakes?user_id=952190739").json()) == 1


def test_stats_empty(client, conn):
    conn.fetch_result = []
    conn.fetchval_result = 0
    d = client.get("/api/stats?user_id=952190739").json()
    assert d["total"] == 0 and d["streak"] == 0 and len(d["weekly"]) == 7


def test_update_srs_endpoint(client, conn):
    conn.fetchrow_result = {"interval": 1, "ef": 2.5, "reps": 0, "mistakes": 0}
    r = client.post("/api/update-srs", json={"word_id": 1, "is_correct": True, "response_ms": 1000})
    assert r.status_code == 200 and r.json()["quality"] == 5


def test_update_srs_404(client, conn):
    conn.fetchrow_result = None
    assert client.post("/api/update-srs", json={"word_id": 9, "is_correct": True}).status_code == 404


def test_fav_and_level(client, conn):
    conn.fetchrow_result = {"word": "물", "translation": "вода"}
    assert client.post("/api/vocabulary/fav", json={"word_id": 1, "fav": True}).json()["fav"] is True
    assert client.post("/api/vocabulary/level", json={"word_id": 1, "level": 3}).json()["level"] == 3
    assert client.post("/api/vocabulary/fav", json={}).status_code == 422


def test_challenge_progress(client, conn):
    conn.fetchrow_queue = [{"completed": 1}, {"completed": 2}]
    assert client.get("/api/challenge?user_id=952190739").json()["completed"] == 1
    assert client.post("/api/challenge/complete", json={}).json()["completed"] == 2


def test_client_error_relay_disabled(client, monkeypatch):
    monkeypatch.setattr(runtime, "SENTRY_ENABLED", False)
    r = client.post("/api/client-error", json={"message": "boom", "user_id": 1}).json()
    assert r["ok"] is True and r["forwarded"] is False


def test_admin_endpoints_forbidden(client, monkeypatch):
    monkeypatch.setattr(main, "ADMIN_IDS", set())
    assert client.get("/api/monitor/status?user_id=952190739").status_code == 403
