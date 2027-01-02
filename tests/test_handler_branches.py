import time
from unittest.mock import AsyncMock

import main
from conftest import UID, FakeCallback, FakeInlineQuery, FakeMessage, FakeState, run
from core import runtime
from services import db as db_service
from services import reports

REPORT = {"days": 7, "new_words": 1, "mastered": 2, "actions": 3, "active_days": 4,
          "avg_per_day": 1.0, "streak": 5, "weak": [], "time_seconds": 60}


def test_quiz_almost_and_wrong(conn, tg):
    conn.fetchrow_result = {"interval": 1, "ef": 2.5, "reps": 0, "mistakes": 0}
    conn.fetch_result = []
    m = FakeMessage("воды")
    run(main.quiz_answer_handler(m, FakeState(
        {"word_id": 1, "translation": "вода", "interval": 1, "asked_at": time.time()})))
    assert "Почти" in m.answers[0]
    m2 = FakeMessage("xyz")
    run(main.quiz_answer_handler(m2, FakeState(
        {"word_id": 1, "translation": "вода", "interval": 1, "asked_at": time.time()})))
    assert "Ошибка" in m2.answers[0]


def test_dictation_stop_by_menu(conn, tg):
    m = FakeMessage("📚 Мои слова")
    run(main.dictation_answer(m, FakeState({"word": "물", "score": 2, "streak": 1})))
    assert "остановлен" in m.answers[0]


def test_topics_show_with_rows(conn, tg):
    conn.fetch_result = [{"word": "물", "translation": "вода"}]
    cb = FakeCallback("topic:show:food")
    run(main.topics_callback(cb))
    assert "물" in cb.message.answers[0]


def test_circle_top(conn, tg):
    conn.fetchrow_queue = [{"title": "Круг"}, {"w": 1, "l": 1}]
    conn.fetch_result = [{"user_id": UID}]
    conn.fetchval_result = 0
    cb = FakeCallback("circle:top:1")
    run(main.circle_callback(cb, FakeState()))
    assert "Круг" in cb.message.answers[0]


def test_wordday_show(conn, tg, monkeypatch):
    wd = {"word": "정", "translation": "связь", "etymology": "", "culture": "",
          "example_kr": "", "example_ru": ""}
    monkeypatch.setattr(main, "get_or_create_wordday", AsyncMock(return_value=wd))
    cb = FakeCallback("wordday:show")
    run(main.wordday_callback(cb, FakeState()))
    assert any("정" in t for _, t in tg.sent)


def test_report_callback_week(conn, tg, monkeypatch):
    monkeypatch.setattr(reports, "compute_report", AsyncMock(return_value=REPORT))
    monkeypatch.setattr(reports, "forecast_line", AsyncMock(return_value="прогноз"))
    cb = FakeCallback("report:week")
    run(main.report_callback(cb, FakeState()))
    assert "Недельный отчёт" in cb.message.answers[0]


def test_audio_callback_hours(conn, tg, settings):
    run(main.audio_callback(FakeCallback("audio:morn:9")))
    run(main.audio_callback(FakeCallback("audio:even:21")))
    joined = " ".join(q for _, q, _ in conn.queries)
    assert "audio_morning" in joined and "audio_evening" in joined


def test_reminders_tz_and_noop(conn, tg, settings):
    run(main.reminders_callback(FakeCallback("rem:tz:1")))
    run(main.reminders_callback(FakeCallback("rem:noop")))
    assert any("tz_offset" in q for _, q, _ in conn.queries)


def test_voice_stop(conn, tg, monkeypatch):
    monkeypatch.setattr(main, "transcribe_bytes", AsyncMock(return_value="стоп"))
    m = FakeMessage()
    m.bot = tg
    st = FakeState({"korean": "물"})
    run(main.voice_command_handler(m, st))
    assert "Остановил" in m.answers[0] and st._data == {}


def test_group_quiz_already_running(conn, tg):
    cid = -888
    runtime.GROUP_QUIZ[cid] = {"pool": [], "idx": 0, "scores": {}}
    m = FakeMessage("/kviz", chat_id=cid, chat_type="group")
    run(main.group_quiz_start(m))
    assert "уже идёт" in m.answers[0]
    runtime.GROUP_QUIZ.pop(cid, None)


def test_exam_interrupt(conn, tg):
    m = FakeMessage("📚 Мои слова")
    run(main.exam_answer_handler(m, FakeState({"pool": [{"word": "물"}], "idx": 0})))
    assert "прерван" in m.answers[0]


def test_particle_session_lost(conn, tg):
    cb = FakeCallback("particle:ans:0")
    run(main.particle_answer(cb, FakeState()))
    assert "Сессия завершена" in cb.message.answers[0]


def test_listening_session_lost(conn, tg):
    cb = FakeCallback("listen:ans:0")
    run(main.listening_callback(cb, FakeState()))
    assert "Сессия потеряна" in cb.answers[0]


def test_mistakes_interrupt(conn, tg):
    m = FakeMessage("📚 Мои слова")
    run(main.mistakes_review_answer(m, FakeState({"pool": [{"id": 1}], "idx": 0})))
    assert "остановлено" in m.answers[0]


def test_dialog_menu_stop(conn, tg):
    m = FakeMessage("📚 Мои слова")
    run(main.dialog_answer(m, FakeState({"scenario": "cafe"})))
    assert "Диалог завершён." in m.answers[0]


def test_inline_fallback_seed(conn, tg, monkeypatch):
    monkeypatch.setattr(main, "llm_inline", AsyncMock(return_value=""))
    runtime.INLINE_CACHE.clear()
    q = FakeInlineQuery("쯩")
    run(main.inline_handler(q))
    assert len(q.results) == 6


def test_random_level_empty_hint(conn, tg):
    conn.fetchrow_result = None
    m = FakeMessage("/random уровень=5")
    run(main.random_command(m))
    assert "Нет слов уровня 5" in m.answers[0]


def test_videos_level_filter_and_channels(conn, tg):
    conn.fetch_result = []
    m = FakeMessage("/videos 2")
    run(main.videos_command(m))
    assert m.markups[0] is not None
    cb = FakeCallback("videos:channels")
    run(main.videos_channels_cb(cb))
    assert "Проверенные каналы" in cb.message.answers[0]


def test_addvideo_flow(conn, tg, monkeypatch):
    monkeypatch.setattr(main, "ADMIN_IDS", {UID})
    bad = FakeMessage("/addvideo topic-subject ftp://x")
    run(main.addvideo_command(bad, FakeState()))
    assert "Неверный" in bad.answers[0]
    ok = FakeMessage("/addvideo topic-subject https://youtu.be/abc")
    run(main.addvideo_command(ok, FakeState()))
    assert "Закреплено" in ok.answers[0]


def test_drama_callback_learn_and_unknown(conn, tg):
    conn.fetchval_result = None
    cb = FakeCallback("drama:learn:crash")
    run(main.drama_callback(cb))
    assert "добавлено" in cb.message.answers[0]
    cb2 = FakeCallback("drama:show:nope")
    run(main.drama_callback(cb2))
    assert cb2.answers == ["Дорама не найдена"]


def test_season_and_pack_unknown(conn, tg):
    cb = FakeCallback("season:learn:nope")
    run(main.season_learn_cb(cb))
    assert cb.answers == ["Праздник не найден"]
    cb2 = FakeCallback("pack:learn:nope")
    run(main.pack_learn_cb(cb2))
    assert cb2.answers == ["Нет такого пакета"]


def test_culture_cb_seed(conn, tg):
    cb = FakeCallback("culture:안녕하세요")
    run(main.culture_cb(cb))
    assert "вежливый" in cb.message.answers[0]


def test_sentry_probe_message_mode(client, monkeypatch):
    import sentry_sdk
    monkeypatch.setattr(runtime, "SENTRY_ENABLED", True)
    monkeypatch.setattr(sentry_sdk, "flush", lambda *a, **k: True)
    r = client.get(f"/api/sentry-probe?user_id={UID}&mode=message").json()
    assert r["mode"] == "message"


def test_refresh_db_metrics(conn, monkeypatch):
    conn.fetchval_result = 1
    conn.fetch_result = [{"user_id": 1}]
    monkeypatch.setattr(db_service, "active_streak", AsyncMock(return_value=5))
    run(main.refresh_db_metrics(force=True))
    assert main.USERS_TOTAL._value.get() == 1
    assert main.STREAK_DIST.labels(bucket="04-07")._value.get() == 1
