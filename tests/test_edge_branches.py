from unittest.mock import AsyncMock

import main
from conftest import FakeCallback, FakeMessage, FakeState, run
from core import runtime
from services import jobs

REPORT = {"days": 7, "new_words": 1, "mastered": 2, "actions": 3, "active_days": 4,
          "avg_per_day": 1.0, "streak": 5, "weak": [], "time_seconds": 60}


def test_exam_wrong_answer_still_gets_certificate(conn, tg):
    st = FakeState({"pool": [{"word": "물", "translation": "вода"}], "idx": 0,
                    "score": 0.0, "correct": 0, "almost": 0, "wrong": 0})
    m = FakeMessage("совершенно другое")
    run(main.exam_answer_handler(m, st))
    assert any("Неверно" in a for a in m.answers)
    assert any("Экзамен завершён" in a for a in m.answers)
    assert m.photos  # сертификат рендерится даже при 0%


def test_group_quiz_almost_and_wrong(conn, tg):
    cid = -777
    runtime.GROUP_QUIZ[cid] = {"pool": [{"word": "물", "translation": "вода"}], "idx": 0, "scores": {}}
    m1 = FakeMessage("воды", chat_id=cid, chat_type="group")
    run(main.group_quiz_answer(m1))
    assert "почти" in m1.answers[0]
    m2 = FakeMessage("xyz", chat_id=cid, chat_type="group")
    run(main.group_quiz_answer(m2))
    assert "мимо" in m2.answers[0]
    runtime.GROUP_QUIZ.pop(cid, None)


def test_dialog_lost_scene(conn, tg, llm):
    m = FakeMessage("привет")
    run(main.dialog_answer(m, FakeState({"scenario": "nope"})))
    assert "Сцена потеряна" in m.answers[0]


def test_dialog_finishes_after_10_turns(conn, tg, llm):
    llm.response = "네.\n🇷🇺 Да."
    st = FakeState({"scenario": "cafe", "turns": 9, "history": []})
    m = FakeMessage("커피")
    run(main.dialog_answer(m, st))
    assert any("10 реплик" in a for a in m.answers)
    assert st._state is None


def test_listening_repeat_tts_failure(conn, tg, monkeypatch):
    async def boom(text):
        raise RuntimeError("tts down")

    monkeypatch.setattr(main, "generate_voice", boom)
    cb = FakeCallback("listen:repeat")
    run(main.listening_callback(cb, FakeState(
        {"question": {"kr": "물", "ru": "вода", "correct": 0}, "idx": 1, "score": 0})))
    assert cb.answers == ["Повторяю…"]


def test_listening_guard_stop_label(conn, tg):
    m = FakeMessage("🛑 Завершить аудирование")
    run(main.listening_text_guard(m, FakeState({"idx": 3, "score": 2})))
    assert "Аудирование завершено" in m.answers[0]


def test_mistakes_almost(conn, tg):
    conn.fetchrow_result = {"interval": 1, "ef": 2.5, "reps": 0, "mistakes": 2}
    st = FakeState({"pool": [{"id": 1, "word": "물", "translation": "вода"}], "idx": 0, "score": 0})
    m = FakeMessage("воды")
    run(main.mistakes_review_answer(m, st))
    assert "Почти" in m.answers[0] and "Готово" in m.answers[-1]


def test_particle_wrong_choice(conn, tg):
    items = [main.build_particle_item("학생", "студент")]
    opts = items[0]["options"]
    wrong_idx = next(i for i, o in enumerate(opts) if o != items[0]["correct"])
    cb = FakeCallback(f"particle:ans:{wrong_idx}")
    run(main.particle_answer(cb, FakeState({"items": items, "idx": 0, "score": 0})))
    assert "Неверно" in cb.message.answers[0]
    assert "Готово" in cb.message.answers[-1]


def test_sense_session_lost(conn, tg):
    cb = FakeCallback("sense:pick:5")
    run(main.sense_callback(cb, FakeState({"word": "눈", "senses": main.HOMONYMS["눈"]})))
    assert cb.answers == ["Сессия потеряна — начни перевод заново."]


def test_context_out_of_range(conn, tg):
    conn.fetch_result = [{"word": "물", "translation": "вода"}]
    m = FakeMessage("пятое")
    run(main.context_word_handler(m, FakeState()))
    assert "В памяти сейчас 1 слов" in m.answers[0]


def test_random_topic_empty_hint(conn, tg):
    conn.fetchrow_result = None
    m = FakeMessage("/random тема=еда")
    run(main.random_command(m))
    assert "В теме «Еда» нет слов" in m.answers[0]


def test_voice_unknown_command_falls_to_translate(conn, tg, monkeypatch):
    monkeypatch.setattr(main, "transcribe_bytes", AsyncMock(return_value="안녕하세요"))
    reply = AsyncMock()
    monkeypatch.setattr(main, "process_and_reply", reply)
    m = FakeMessage()
    m.bot = tg
    run(main.voice_command_handler(m, FakeState()))
    reply.assert_awaited()


def test_reminders_row_exception_logged(conn, tg):
    conn.fetch_result = [{"user_id": 1, "tz_offset": None, "reminder_hour": 21,
                          "reminders_enabled": True, "last_notified": None}]
    run(main.send_daily_reminders())  # не должно падать
    assert tg.sent == []


def test_season_push_send_failure(conn, tg, monkeypatch):
    monkeypatch.setattr(main, "holiday_today", lambda d: "children")
    conn.fetch_result = [{"user_id": 1, "tz_offset": 3}]
    conn.fetchval_result = None

    async def boom(*a, **k):
        raise RuntimeError("user blocked bot")

    monkeypatch.setattr(tg, "send_message", boom)
    run(jobs.send_seasonal_push())  # исключение глотается внутри цикла
    assert tg.voices == []
