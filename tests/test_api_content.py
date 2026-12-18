import json
import time
from datetime import datetime
from unittest.mock import AsyncMock

import main
from core import runtime

UID = 952190739


def full_row(**kw):
    base = {
        "id": 1, "word": "물", "translation": "вода", "interval": 2,
        "next_review": datetime(2026, 12, 14), "created_at": datetime(2026, 12, 1),
        "topic": "food", "synonyms": None, "antonyms": None, "level": 1,
        "fav": False, "ef": 2.5, "reps": 1, "mistakes": 0, "senses": None,
    }
    base.update(kw)
    return base


def test_culture_seed_hit(client):
    d = client.get(f"/api/culture?word=안녕하세요&user_id={UID}").json()
    assert d["source"] == "seed" and d["speech"] == "polite" and d["speech_label"]


def test_videos_list_and_search_fallback(client, conn):
    conn.fetch_result = []
    data = client.get(f"/api/videos?user_id={UID}").json()
    assert len(data) == len(main.VIDEO_LESSONS)
    assert "search_query=" in data[0]["url"] and data[0]["channel_name"]


def test_video_pin_admin_only(client, monkeypatch):
    monkeypatch.setattr(main, "ADMIN_IDS", set())
    r = client.post("/api/videos/pin", json={"lesson_id": "topic-subject", "url": "https://youtu.be/x"})
    assert r.status_code == 403


def test_video_pin_validates(client, conn, monkeypatch):
    monkeypatch.setattr(main, "ADMIN_IDS", {UID})
    assert client.post("/api/videos/pin", json={"lesson_id": "nope", "url": "https://youtu.be/x"}).status_code == 404
    assert client.post("/api/videos/pin", json={"lesson_id": "topic-subject", "url": "https://evil.com/x"}).status_code == 400
    assert client.post("/api/videos/pin", json={"lesson_id": "topic-subject", "url": "https://youtu.be/x"}).json()["ok"]


def test_dramas_and_detail(client, conn):
    conn.fetch_result = []
    packs = client.get(f"/api/dramas?user_id={UID}").json()
    assert len(packs) == len(main.DRAMA_PACKS) and packs[0]["added"] == 0
    detail = client.get(f"/api/drama?drama_id=crash&user_id={UID}").json()
    assert detail["words"] and detail["words"][0]["line_kr"]
    assert client.get(f"/api/drama?drama_id=nope&user_id={UID}").status_code == 404


def test_dramas_learn_counts_added(client, conn):
    conn.fetchval_result = None
    r = client.post("/api/dramas/learn", json={"drama_id": "crash", "limit": 3}).json()
    assert r["added"] == 3 and r["skipped"] == 0


def test_season_overview_and_holiday(client, conn):
    conn.fetch_result = []
    s = client.get(f"/api/season?user_id={UID}").json()
    assert len(s["holidays"]) == len(main.HOLIDAYS) and "next" in s
    h = client.get(f"/api/season/holiday?holiday_id=children&user_id={UID}").json()
    assert h["words"] and h["greeting"]["kr"]
    assert client.get(f"/api/season/holiday?holiday_id=nope&user_id={UID}").status_code == 404


def test_season_learn(client, conn):
    conn.fetchval_result = None
    assert client.post("/api/season/learn", json={"holiday_id": "children", "limit": 2}).json()["added"] == 2


def test_packs_list_and_learn(client, conn):
    conn.fetch_result = []
    packs = client.get(f"/api/packs?user_id={UID}").json()
    assert len(packs) == len(main.WORD_PACKS)
    conn.fetchval_result = None
    r = client.post("/api/packs/learn", json={"pack_id": "kdrama", "limit": 4}).json()
    assert r["added"] == 4
    assert client.post("/api/packs/learn", json={"pack_id": "nope"}).status_code == 404


def test_topics_list(client, conn):
    conn.fetch_result = []
    data = client.get(f"/api/topics?user_id={UID}").json()
    assert len(data) == len(main.TOPICS) + 1
    assert data[-1]["key"] is None


def test_topics_learn(client, conn):
    conn.fetchval_queue = [0, 15]
    conn.fetch_result = []
    r = client.post("/api/topics/learn", json={"topic": "food"}).json()
    assert r["added"] == 15 and r["topic"] == "food"
    assert client.post("/api/topics/learn", json={"topic": "nope"}).status_code == 400


def test_set_word_topic(client, conn):
    assert client.post("/api/vocabulary/topic", json={"word_id": 1, "topic": "food"}).json()["topic"] == "food"
    assert client.post("/api/vocabulary/topic", json={"word_id": 1, "topic": "nope"}).status_code == 400
    conn.execute_result = "UPDATE 0"
    assert client.post("/api/vocabulary/topic", json={"word_id": 1, "topic": None}).status_code == 404


def test_export_json_and_csv(client, conn):
    conn.fetch_result = [full_row()]
    r = client.get(f"/api/export?user_id={UID}&format=json")
    assert "attachment" in r.headers["content-disposition"]
    assert json.loads(r.text)[0]["word"] == "물"
    r = client.get(f"/api/export?user_id={UID}&format=csv")
    assert r.text.splitlines()[0].startswith("word,translation")
    assert client.get(f"/api/export?user_id={UID}&format=xml").status_code == 400


def test_import_merge_and_replace(client, conn):
    words = [{"word": "물", "translation": "вода"}, {"word": "불", "translation": "огонь"}]
    r = client.post("/api/import", json={"words": words, "mode": "merge"}).json()
    assert r["imported"] == 2 and r["skipped"] == 0
    assert any(k == "executemany" for k, _, _ in conn.queries)
    conn.queries.clear()
    client.post("/api/import", json={"words": words, "mode": "replace"})
    assert any("DELETE FROM vocabulary" in q for _, q, _ in conn.queries)


def test_import_validation(client):
    assert client.post("/api/import", json={"mode": "merge"}).status_code == 422
    assert client.post("/api/import", json={"words": [], "mode": "nope"}).status_code == 422
    big = [{"word": f"w{i}", "translation": "t"} for i in range(main.IMPORT_MAX_WORDS + 1)]
    assert client.post("/api/import", json={"words": big, "mode": "merge"}).status_code == 400


def test_dictation_next_and_check(client, conn):
    conn.fetch_result = []
    nxt = client.get(f"/api/dictation/next?user_id={UID}").json()
    assert nxt["round_id"] and nxt["syllables"] >= 1
    assert client.post("/api/dictation/check", json={"round_id": "nope", "answer": "물"}).status_code == 404
    runtime.DICTATION_ROUNDS["r1"] = {
        "user_id": UID, "words": [{"kr": "물", "ru": "вода"}],
        "pos": 0, "mistakes": 0, "ts": time.time(),
    }
    ok = client.post("/api/dictation/check", json={"round_id": "r1", "answer": "물"}).json()
    assert ok["correct"] and ok["done"] and ok["mistakes"] == 0
    runtime.DICTATION_ROUNDS.pop("r1", None)


def test_dictation_audio_404(client):
    assert client.get(f"/api/dictation/audio?round_id=nope&user_id={UID}").status_code == 404


def test_circles_create_join_name(client, conn):
    conn.fetchval_result = 5
    created = client.post("/api/circles/create", json={"title": "Друзья"}).json()
    assert created["circle_id"] == 5 and len(created["code"]) == 6
    conn.fetchrow_result = {"id": 5, "title": "Друзья"}
    assert client.post("/api/circles/join", json={"code": created["code"]}).json()["circle_id"] == 5
    conn.fetchrow_result = None
    assert client.post("/api/circles/join", json={"code": "ZZZZZZ"}).status_code == 404
    assert client.post("/api/circles/name", json={"name": "Дима"}).json()["name"] == "Дима"
    assert client.post("/api/circles/name", json={"name": " "}).status_code == 400


def test_circles_leaderboard(client, conn):
    conn.fetchval_result = 1  # проверка членства
    conn.fetch_result = [{
        "user_id": UID,
        "display_name": "Dima",
        "words": 10, "learned": 5,
        "week": 100, "total": 500,
        "ach": 3, "perfect": 2,
    }]
    board = client.get(f"/api/circles/leaderboard?circle_id=5&user_id={UID}").json()
    assert len(board) == 1
    assert board[0]["user_id"] == UID
    assert board[0]["name"] == "Dima"
    assert board[0]["rank"] == 1


def test_report_and_forecast(client, conn):
    conn.fetch_result = []
    conn.fetchval_result = 0
    rep = client.get(f"/api/report?user_id={UID}&period=month").json()
    assert rep["days"] == 30 and rep["label"] == "Месячный отчёт"
    fc = client.get(f"/api/forecast?user_id={UID}").json()
    assert fc["days_left"] is None and fc["achieved"] is False
    assert client.post("/api/forecast/goal", json={"goal": 500}).json()["goal"] == 500
    assert client.post("/api/forecast/goal", json={"goal": 0}).status_code == 400


def test_skills_and_achievements_and_activity(client, conn):
    conn.fetch_result = []
    conn.fetchval_result = 0
    sk = client.get(f"/api/skills?user_id={UID}").json()
    assert sk["vocab"]["score"] == 0 and sk["grammar"]["score"] == 0
    assert len(client.get(f"/api/achievements?user_id={UID}").json()) == len(main.ACHIEVEMENTS)
    assert client.get(f"/api/activity?user_id={UID}").json() == []


def test_widget_and_wordday(client, conn):
    conn.fetchval_result = 0
    conn.fetch_result = []
    conn.fetchrow_result = {
        "word": "정", "translation": "привязанность", "etymology": "и",
        "culture": "к", "example_kr": "예", "example_ru": "п",
    }
    w = client.get(f"/api/widget?user_id={UID}").json()
    assert w["word"] == "정" and w["goal"] == 500
    assert client.get(f"/api/wordday?user_id={UID}").json()["word"] == "정"


def test_particles_quiz_and_answers(client, conn):
    conn.fetch_result = []
    items = client.get(f"/api/grammar/particles?user_id={UID}&count=5").json()
    assert len(items) == 5
    assert all(it["correct"] in it["options"] for it in items)
    conn.fetchrow_result = None
    assert client.post("/api/grammar/particles/answer", json={"correct": True}).json()["ok"]
    assert client.post("/api/pronunciation/score", json={"score": 80}).json()["ok"]


def test_session_endpoints(client, conn):
    conn.fetchrow_result = None
    conn.fetchval_result = 1
    assert client.post(f"/api/session/beat?user_id={UID}&platform=app").json()["ok"]
    conn.fetchval_result = 0
    st = client.get(f"/api/session/stats?user_id={UID}").json()
    assert st["total"] == 0 and st["avg"] == 0


def test_examples_endpoint(client, conn):
    # Настраиваем маршруты для разных SQL-запросов (они не "съедаются")
    conn.route("select id, word, translation", {"id": 1, "word": "물", "translation": "вода"}, kind="fetchrow")
    conn.route("select user_id, synonyms, antonyms", {"user_id": UID, "synonyms": None, "antonyms": None},
               kind="fetchrow")

    conn.fetch_result = [{"kr": "물 주세요", "ru": "дайте воды"}]

    # Первый запрос
    data = client.get(f"/api/relations?word_id=1&user_id={UID}")
    assert data.status_code == 200

    # Второй запрос (теперь не упадёт, так как route никуда не делся)
    ex = client.get(f"/api/examples?word_id=1&user_id={UID}").json()
    assert ex[0]["kr"] == "물 주세요"

    # Проверяем 404, если слова нет
    conn.routes.clear()
    conn.fetchrow_result = None
    assert client.get(f"/api/examples?word_id=99&user_id={UID}").status_code == 404


def test_relations_uses_generated_payload(client, conn, monkeypatch):
    conn.fetchrow_queue = [
        {"id": 1, "word": "물", "translation": "вода"},
        {"user_id": UID, "synonyms": None, "antonyms": None},
    ]
    monkeypatch.setattr(main, "generate_relations", AsyncMock(
        return_value={"synonyms": [{"kr": "불", "ru": "огонь"}], "antonyms": []}))
    monkeypatch.setattr(main, "resolve_relation_translations",
                        AsyncMock(side_effect=lambda uid, items: items))
    r = client.get(f"/api/relations?word_id=1&user_id={UID}").json()
    assert r["status"] == "ok" and r["synonyms"][0]["kr"] == "불"


def test_levels_backfill_empty(client, conn):
    conn.fetch_result = []
    assert client.post(f"/api/levels/backfill?user_id={UID}").json() == {"assigned": 0, "remaining": 0}
