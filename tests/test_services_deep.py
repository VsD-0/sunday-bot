from datetime import UTC, date, datetime
from unittest.mock import AsyncMock

import pytest

import main
from api_schemas import SetLevelRequest, SetRelationsRequest
from conftest import UID, FakeInlineQuery, FakeMessage, FakeState, run
from core import runtime
from services import reports


@pytest.mark.parametrize("dsn,frag", [
    ("", "не задан"),
    ("https://…@x.glitchtip.com/1", "заглушку"),
    ("ftp://key@host/1", "https://"),
    ("https://host/1", "публичного ключа"),
    ("https://zz@host/1", "неверно"),
    ("https://abcdef0123456789@host/abc", "project id"),
])
def test_dsn_problem(dsn, frag):
    assert frag in main.sentry_dsn_problem(dsn)


def test_dsn_ok_and_backend():
    assert main.sentry_dsn_problem("https://abcdef0123456789@app.glitchtip.com/30505") == ""
    assert main.sentry_backend_name("https://k@app.glitchtip.com/1") == "glitchtip"
    assert main.sentry_backend_name("https://k@o1.ingest.sentry.io/1") == "sentry"
    assert main.sentry_backend_name("") == "—"


def test_quota_rollover_and_cap():
    runtime._sentry_quota.update({"day": "", "count": 0})
    assert main.sentry_quota_take("2026-01-01")
    for _ in range(main.SENTRY_DAILY_CAP):
        main.sentry_quota_take("2026-01-01")
    assert not main.sentry_quota_take("2026-01-01")
    assert main.sentry_quota_take("2026-01-02")
    runtime._sentry_quota.update({"day": "", "count": 0})


def test_before_send_scrubs_and_ignores():
    ev = {"request": {"headers": {"Authorization": "x"}, "cookies": "c", "query_string": "initData=a"}}
    out = main._sentry_before_send(ev, {})
    assert out["request"]["headers"]["Authorization"] == "[Filtered]"
    assert out["request"]["cookies"] == "[Filtered]"
    assert out["request"]["query_string"] == "[Filtered]"
    assert main._sentry_before_send({"exception": {"values": [{"value": "message is not modified"}]}}, {}) is None


def test_init_sentry_disabled(monkeypatch):
    monkeypatch.setattr(main, "SENTRY_DSN", "")
    main.init_sentry()
    assert runtime.SENTRY_ENABLED is False and "не задан" in runtime.SENTRY_STATUS


def test_init_sentry_enabled_and_failure(monkeypatch):
    import sentry_sdk
    monkeypatch.setattr(main, "SENTRY_DSN", "https://abcdef0123456789@app.glitchtip.com/30505")
    monkeypatch.setattr(sentry_sdk, "init", lambda **kw: None)
    main.init_sentry()
    assert runtime.SENTRY_STATUS == "ok"

    def boom(**kw):
        raise RuntimeError("no jinja2")

    monkeypatch.setattr(sentry_sdk, "init", boom)
    main.init_sentry()
    assert "init failed" in runtime.SENTRY_STATUS


def test_init_sentry_real_sdk_smoke(monkeypatch):
    """Настоящий sentry_sdk.init: ловит удалённые опции после апгрейда SDK."""
    import sentry_sdk
    monkeypatch.setattr(main, "SENTRY_DSN", "https://abcdef0123456789@localhost/30505")
    main.init_sentry()
    assert runtime.SENTRY_STATUS == "ok"
    sentry_sdk.get_client().close(timeout=0)


def test_health_ok(conn):
    from fastapi import Response
    conn.fetchval_result = 1
    runtime._health_failures = 0
    assert run(main.health_check(Response()))["db"] is True


def test_health_degraded_recreates_pool(conn, monkeypatch):
    from fastapi import Response

    async def boom(*a, **k):
        raise RuntimeError("down")

    conn.fetchval = boom
    init = AsyncMock()
    monkeypatch.setattr(main, "init_db", init)
    runtime._health_failures = 0
    for _ in range(3):
        assert run(main.health_check(Response()))["db"] is False
    init.assert_awaited()


def test_forecast_line_achieved(conn):
    conn.fetchval_queue = [600, 600, 500]
    conn.fetch_result = []
    assert "достигнута" in run(reports.forecast_line(UID))


def test_forecast_line_zero_pace(conn):
    conn.fetchval_result = 0
    conn.fetch_result = []
    assert "Темп пока нулевой" in run(reports.forecast_line(UID))


def test_forecast_line_normal(conn):
    conn.fetchval_queue = [10, 100]
    conn.fetch_result = [{"day": date(2026, 1, 1), "mastered": 0}, {"day": date(2026, 1, 11), "mastered": 10}]
    conn.fetchval_result = 500
    assert "При текущем темпе" in run(reports.forecast_line(UID))


def test_forecast_line_too_far(conn):
    conn.fetchval_queue = [0, 100]
    conn.fetch_result = [{"day": date(2026, 1, 1), "mastered": 0}, {"day": date(2026, 1, 11), "mastered": 1}]
    conn.fetchval_result = 100000
    assert "десятилетия" in run(reports.forecast_line(UID))


def test_session_beat_new_and_extend(conn):
    conn.fetchrow_result = None
    conn.fetchval_result = 7
    run(main.session_beat(UID, "app"))
    assert any("INSERT INTO sessions" in q for _, q, _ in conn.queries)
    conn.queries.clear()
    conn.fetchrow_result = {"session_id": 7, "last_beat": datetime.now(UTC)}
    run(main.session_beat(UID, "app"))
    assert any("UPDATE sessions" in q for _, q, _ in conn.queries)


def test_session_stats(conn):
    conn.fetchval_queue = [60, 300, 900, 3]
    assert run(main.session_stats(UID))["avg"] == 300


def test_resolve_relations_vocab_and_llm(conn, monkeypatch):
    conn.fetch_result = [{"word": "불", "translation": "огонь"}]
    monkeypatch.setattr(main, "cached_chat", AsyncMock(return_value='{"화염": "пламя"}'))
    out = run(main.resolve_relation_translations(UID, [{"kr": "불", "ru": ""}, {"kr": "화염", "ru": ""}, {"kr": "물", "ru": ""}]))
    assert [i["ru"] for i in out] == ["огонь", "пламя", "вода"]


def test_generate_relations_fallback_and_none(monkeypatch):
    monkeypatch.setattr(main, "cached_chat", AsyncMock(side_effect=["мусор", '{"synonyms": [], "antonyms": []}']))
    assert run(main.generate_relations("불", "огонь")) == {"synonyms": [], "antonyms": []}
    monkeypatch.setattr(main, "cached_chat", AsyncMock(side_effect=RuntimeError("x")))
    assert run(main.generate_relations("불", "огонь")) is None


def test_ensure_relations_force_and_cached(conn, monkeypatch):
    conn.fetchrow_result = {"user_id": UID, "synonyms": None, "antonyms": None}
    monkeypatch.setattr(main, "generate_relations", AsyncMock(return_value={"synonyms": [{"kr": "불", "ru": "огонь"}], "antonyms": []}))
    assert run(main.ensure_relations(1, "물", "вода", force=True))["status"] == "ok"
    conn.fetchrow_result = {"user_id": UID, "synonyms": '[{"kr": "불", "ru": "огонь"}]', "antonyms": "[]"}
    assert run(main.ensure_relations(1, "물", "вода"))["synonyms"][0]["kr"] == "불"


def test_ensure_examples_generates(conn, monkeypatch):
    conn.fetch_result = []
    monkeypatch.setattr(main, "cached_chat", AsyncMock(return_value='[{"kr":"물 주세요","ru":"дайте воды"}]'))
    assert run(main.ensure_examples(1, "물", "вода"))
    assert any(k == "executemany" for k, _, _ in conn.queries)


def test_guess_level_paths(monkeypatch):
    assert run(main.guess_level("물", "вода")) == 1
    monkeypatch.setattr(main, "cached_chat", AsyncMock(return_value="3"))
    assert run(main.guess_level("무언가", "что-то")) == 3
    monkeypatch.setattr(main, "cached_chat", AsyncMock(side_effect=RuntimeError("x")))
    assert run(main.guess_level("무언가", "что-то")) is None


def test_ensure_level_branches(conn, monkeypatch):
    conn.fetchrow_result = {"level": 3}
    assert run(main.ensure_level(1, "물", "вода")) == 3
    conn.fetchrow_result = {"level": None}
    monkeypatch.setattr(main, "guess_level", AsyncMock(return_value=2))
    assert run(main.ensure_level(1, "버스", "автобус")) == 2
    conn.fetchrow_result = None
    assert run(main.ensure_level(1, "버스", "автобус")) is None


def test_save_sense_word(conn, tg, monkeypatch):
    conn.fetchrow_result = {"id": 5}
    for n in ("ensure_examples", "ensure_relations", "ensure_level"):
        monkeypatch.setattr(main, n, AsyncMock())
    m = FakeMessage()
    senses = main.HOMONYMS["눈"]
    run(main.save_sense_word(m, UID, "눈", senses[0], senses))
    assert "Сохранено" in m.answers[0] and m.voices


def test_wordday_create(conn, monkeypatch):
    conn.fetchrow_queue = [None, {"word": "정", "translation": "связь", "etymology": "и",
                                  "culture": "к", "example_kr": "예", "example_ru": "п"}]
    conn.fetch_result = []
    monkeypatch.setattr(main, "cached_chat", AsyncMock(return_value='{"etymology":"и","culture":"к","example_kr":"예","example_ru":"п"}'))
    assert run(main.get_or_create_wordday(UID, date(2026, 12, 14)))["word"] == "정"


def test_learn_topic(conn):
    conn.fetchval_queue = [0, 15]
    conn.fetch_result = []
    assert run(main.learn_topic(UID, "food"))["added"] == 15


def test_inline_translate_and_handler(tg, monkeypatch):
    runtime.INLINE_CACHE.clear()
    assert run(main.inline_translate("물")) == ("물", "вода")
    monkeypatch.setattr(main, "cached_chat", AsyncMock(return_value="무언가"))
    assert run(main.inline_translate("что-то")) == ("무언가", "что-то")
    runtime.INLINE_CACHE.clear()
    monkeypatch.setattr(main, "PUBLIC_URL", "https://example.com")
    q = FakeInlineQuery("물")
    run(main.inline_handler(q))
    assert len(q.results) == 2
    monkeypatch.setattr(main, "PUBLIC_URL", "")
    q_no_url = FakeInlineQuery("물")
    run(main.inline_handler(q_no_url))
    assert len(q_no_url.results) == 1


def test_admin_broadcast_and_reset(conn, tg, monkeypatch):
    monkeypatch.setattr(main, "ADMIN_IDS", {UID})
    conn.fetch_result = [{"user_id": 1}, {"user_id": 2}]
    m = FakeMessage("/broadcast Привет")
    run(main.admin_broadcast(m))
    assert len(tg.sent) == 2 and "Рассылка завершена" in m.edits[-1]
    conn.fetchrow_result = {"user_id": 5}
    r = FakeMessage("/reset_srs 5 confirm")
    run(main.admin_reset_srs(r))
    assert "SRS сброшен" in r.answers[0]


def test_voice_handler_repeat_and_error(tg, conn, monkeypatch):
    monkeypatch.setattr(main, "transcribe_bytes", AsyncMock(return_value="повтори"))
    m = FakeMessage()
    m.bot = tg
    run(main.voice_command_handler(m, FakeState({"korean": "물"})))
    assert m.voices

    # Мокаем get_file на том же FakeBot, который будет вызван в обработчике
    tg.get_file = AsyncMock(side_effect=RuntimeError("x"))
    bad = FakeMessage()
    bad.bot = tg
    run(main.voice_command_handler(bad, FakeState()))
    assert bad.answers and "Не удалось распознать" in bad.answers[0]


def test_seasonal_push(conn, tg, monkeypatch):
    monkeypatch.setattr(main, "holiday_today", lambda d: "children")
    conn.fetch_result = [{"user_id": UID, "tz_offset": 3}]
    conn.fetchval_result = None
    run(main.send_seasonal_push())
    assert tg.sent and tg.voices


def test_audio_repeats_for(conn, tg):
    conn.fetch_queue = [[{"word": "물", "translation": "вода"}], []]
    assert run(main.send_audio_repeats_for(UID, "morning")) == 1 and tg.voices


def test_backfill_levels(conn, monkeypatch):
    conn.fetch_result = [{"id": 1, "word": "물", "translation": "вода"}]
    monkeypatch.setattr(main, "guess_level", AsyncMock(return_value=1))
    assert run(main.backfill_levels(UID)) == {"assigned": 1, "remaining": 0}


def test_set_level_auto_and_relations(conn, monkeypatch):
    conn.fetchrow_result = {"word": "물", "translation": "вода"}
    monkeypatch.setattr(main, "ensure_level", AsyncMock(return_value=1))
    assert run(main.set_word_level(SetLevelRequest(word_id=1, auto=True), UID))["level"] == 1
    assert run(main.set_relations(
        SetRelationsRequest(word_id=1, synonyms=[{"kr": "물", "ru": "огонь"}]),
        UID,
    ))["synonyms"]


def test_drama_scene_and_wordday_learn(conn, monkeypatch):
    conn.fetchrow_result = None
    assert run(main.drama_scene("불시착", UID))["drama_id"] == "crash"
    monkeypatch.setattr(main, "get_or_create_wordday", AsyncMock(return_value={"word": "정", "translation": "связь"}))
    assert run(main.api_wordday_learn(UID))["success"] is True
