import json
import sys
from datetime import date
from unittest.mock import AsyncMock

import pytest

import main
from conftest import UID, FakeConn, FakeMessage, FakePool, run
from core import bot_app, runtime
from services import jobs, llm, reports


@pytest.mark.skipif(sys.platform == 'win32', reason="IPv6 issues on Windows")
def test_init_db_applies_migrations_and_seed(monkeypatch):
    conn = FakeConn()
    conn.fetch_result = []
    had_migrations = hasattr(main, "run_migrations")
    migrated = AsyncMock()
    if had_migrations:
        monkeypatch.setattr(main, "run_migrations", migrated)

    async def fake_pool(*a, **kw):
        return FakePool(conn)

    monkeypatch.setattr(main.asyncpg, "create_pool", fake_pool)
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@h:5432/d")
    run(main.init_db())
    assert runtime.db_pool is not None
    assert any("feature_flags" in q for _, q, _ in conn.queries)
    if had_migrations:
        migrated.assert_awaited()


def test_get_or_create_wordday_cached(settings):
    settings.fetchrow_result = {"word": "정", "translation": "привязанность"}
    wd = run(main.get_or_create_wordday(UID, date(2026, 12, 14)))
    assert wd["word"] == "정"


def test_get_or_create_wordday_generates(settings, llm):
    settings.fetchrow_queue = [None, {"word": "정", "translation": "x", "etymology": "",
                                      "culture": "", "example_kr": "", "example_ru": ""}]
    settings.fetch_result = []
    llm.response = json.dumps({"etymology": "и", "culture": "к",
                               "example_kr": "예", "example_ru": "п"})
    wd = run(main.get_or_create_wordday(UID, date(2026, 12, 14)))
    assert wd["word"] == "정"


def test_send_wordday_message(settings, tg):
    run(jobs.send_wordday_message(UID, {"word": "정", "translation": "связь",
                                        "etymology": "и", "culture": "к",
                                        "example_kr": "예", "example_ru": "п"}))
    assert tg.sent and tg.voices


def test_pick_audio_words(settings):
    settings.fetch_queue = [[{"word": "물", "translation": "вода"}],
                            [{"word": "밥", "translation": "рис"}]]
    words = run(jobs.pick_audio_words(UID))
    assert [w["word"] for w in words] == ["물", "밥"]


def test_send_audio_repeats_for(settings, tg):
    settings.fetch_queue = [[{"word": "물", "translation": "вода"}], []]
    n = run(jobs.send_audio_repeats_for(UID, "morning"))
    assert n == 1 and tg.voices


def test_build_leaderboard_text(settings):
    settings.fetchrow_queue = [{"title": "Круг"}, {"w": 10, "l": 5}]
    settings.fetch_result = [{"user_id": UID}]
    settings.fetchval_result = 1
    txt = run(reports.build_leaderboard_text(1, UID, "week"))
    assert "Круг" in txt and "← ты" in txt


def test_forecast_line_achieved(settings):
    settings.fetchval_queue = [600, 600, 500]
    settings.fetch_result = []
    txt = run(reports.forecast_line(UID))
    assert "достигнута" in txt


def test_compute_report(settings):
    settings.fetchval_result = 0
    settings.fetch_result = []
    rep = run(reports.compute_report(UID, 7))
    assert rep["days"] == 7 and rep["weak"] == []


def test_get_culture_llm_path(settings, llm):
    settings.fetchrow_result = None
    llm.response = '{"speech":"formal","note":"Официальный стиль."}'
    d = run(main.get_culture("입니다x"))
    assert d["source"] == "llm" and d["speech"] == "formal"


def test_ensure_examples_generates(settings, llm):
    settings.fetch_result = []
    llm.response = '[{"kr":"물 주세요","ru":"дайте воды"}]'
    items = run(main.ensure_examples(1, "물", "вода"))
    assert items and items[0]["kr"] == "물 주세요"


def test_ensure_relations_error(settings):
    settings.fetchrow_result = None
    res = run(main.ensure_relations(1, "물", "вода"))
    assert res["status"] == "error"


def test_learn_topic_unknown(settings):
    with pytest.raises(Exception):
        run(main.learn_topic(UID, "nope"))


def test_inline_translate_seed():
    ko, ru = run(main.inline_translate("물"))
    assert ko == "물" and ru == "вода"


def test_transcribe_bytes_ok(monkeypatch):
    from types import SimpleNamespace

    tr = SimpleNamespace(text=" 안녕하세요 ")
    client = SimpleNamespace(audio=SimpleNamespace(
        transcriptions=SimpleNamespace(create=AsyncMock(return_value=tr))))
    monkeypatch.setattr(main, "client", client)
    assert run(llm.transcribe_bytes(b"x", "v.ogg")) == "안녕하세요"


def test_session_middleware(settings):
    settings.fetchrow_result = None
    settings.fetchval_result = 1

    async def handler(event, data):
        return "ok"

    m = FakeMessage()
    assert run(main.session_middleware(handler, m, {})) == "ok"


def test_safe_feed_swallows(monkeypatch):
    async def boom(*a, **kw):
        raise RuntimeError("x")

    monkeypatch.setattr(bot_app.dp, "feed_update", boom)
    run(main._safe_feed(None))


def test_run_api_uses_port(monkeypatch):
    captured = {}

    class _Server:
        def __init__(self, config):
            captured["port"] = config.port

        async def serve(self):
            return None

    monkeypatch.setattr(main.uvicorn, "Server", _Server)
    monkeypatch.setattr(main, "PORT", 8123)
    run(main.run_api())
    assert captured["port"] == 8123
