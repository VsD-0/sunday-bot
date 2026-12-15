from unittest.mock import AsyncMock

import main
from conftest import FakeCallback, FakeInlineQuery, FakeMessage, FakeState, run
from core import runtime


def test_dictation_round_and_correct(settings, tg):
    settings.fetch_result = []
    st = FakeState()
    m = FakeMessage("✍️ Диктант")
    run(main.start_dictation(m, st))
    word = st._data["word"]
    m2 = FakeMessage(word)
    run(main.dictation_answer(m2, st))
    assert "Верно" in m2.answers[0]


def test_dictation_wrong_then_stop(settings, tg):
    settings.fetch_result = []
    st = FakeState()
    run(main.start_dictation(FakeMessage("✍️ Диктант"), st))
    bad = FakeMessage("zzz")
    run(main.dictation_answer(bad, st))
    assert "Не совпало" in bad.answers[0]
    stop = FakeMessage("📚 Мои слова")
    run(main.dictation_answer(stop, st))
    assert "остановлен" in stop.answers[0]


def test_particles_flow(settings, tg):
    settings.fetch_result = []
    st = FakeState()
    m = FakeMessage("📝 Частицы")
    run(main.particles_menu(m, st))
    items = st._data["items"]
    correct = items[0]["correct"]
    idx = items[0]["options"].index(correct)
    cb = FakeCallback(f"particle:ans:{idx}")
    run(main.particle_answer(cb, st))
    assert "Верно" in cb.message.answers[0]


def test_particle_answer_stale(tg):
    cb = FakeCallback("particle:ans:0")
    run(main.particle_answer(cb, FakeState()))
    assert "Сессия завершена" in cb.message.answers[0]


def test_listening_flow(settings, tg):
    settings.fetch_result = []
    st = FakeState()
    m = FakeMessage("👂 Аудирование")
    run(main.listening_menu(m, st))
    q = st._data["question"]
    cb = FakeCallback(f"listen:ans:{q['correct']}")
    run(main.listening_callback(cb, st))
    assert "Верно" in cb.message.answers[0]


def test_listening_stop(settings, tg):
    cb = FakeCallback("listen:stop")
    run(main.listening_callback(cb, FakeState({"score": 2, "idx": 3})))
    assert "остановлено" in cb.message.answers[0]


def test_listening_repeat(settings, tg):
    cb = FakeCallback("listen:repeat")
    run(main.listening_callback(cb, FakeState({"question": {"kr": "물", "ru": "вода", "correct": 0}})))
    assert cb.answers == ["Повторяю…"]


def test_dialog_start_and_answer(settings, tg, llm):
    llm.response = "네, 좋아요.\n🇷🇺 Да, хорошо."
    st = FakeState()
    cb = FakeCallback("dialog:start:cafe")
    run(main.dialog_start(cb, st))
    assert st._state == main.BotStates.waiting_for_dialog
    m = FakeMessage("커피 주세요")
    run(main.dialog_answer(m, st))
    assert m.answers and "네" in m.answers[0]


def test_dialog_answer_lost_scene(tg):
    m = FakeMessage("привет")
    run(main.dialog_answer(m, FakeState()))
    assert "Сцена потеряна" in m.answers[0]


def test_mistakes_review_flow(settings, tg):
    settings.fetchrow_result = {"interval": 1, "ef": 2.5, "reps": 0, "mistakes": 2}
    st = FakeState({"pool": [{"id": 1, "word": "물", "translation": "вода"}], "idx": 0, "score": 0})
    m = FakeMessage("вода")
    run(main.mistakes_review_answer(m, st))
    assert "Верно" in m.answers[0] and "Готово" in m.answers[-1]


def test_exam_flow(settings, tg):
    settings.fetchval_result = 0
    settings.fetch_result = []
    st = FakeState({"pool": [{"word": "물", "translation": "вода"}], "idx": 0,
                   "score": 0.0, "correct": 0, "almost": 0, "wrong": 0})
    m = FakeMessage("вода")
    run(main.exam_answer_handler(m, st))
    assert any("Экзамен завершён" in a for a in m.answers)


def test_exam_abort(settings, tg):
    st = FakeState({"pool": [{"word": "물", "translation": "вода"}], "idx": 0})
    m = FakeMessage("📚 Мои слова")
    run(main.exam_answer_handler(m, st))
    assert "прерван" in m.answers[0]


def test_group_quiz_full(settings, tg):
    settings.fetchval_result = None
    cid = -999
    runtime.GROUP_QUIZ.pop(cid, None)
    start = FakeMessage("/kviz", chat_id=cid, chat_type="group")
    run(main.group_quiz_start(start))
    g = runtime.GROUP_QUIZ[cid]
    answer = FakeMessage(g["pool"][0]["translation"], chat_id=cid, chat_type="group")
    run(main.group_quiz_answer(answer))
    assert "+1" in answer.answers[0]
    run(main.group_quiz_stop(FakeMessage("/stopquiz", chat_id=cid, chat_type="group")))
    runtime.GROUP_QUIZ.pop(cid, None)


def test_sense_callback_custom(tg):
    cb = FakeCallback("sense:custom")
    st = FakeState({"word": "눈", "senses": main.HOMONYMS["눈"]})
    run(main.sense_callback(cb, st))
    assert st._state == main.BotStates.waiting_for_translation


def test_sense_callback_pick(settings, tg):
    settings.fetchrow_result = {"id": 5}
    cb = FakeCallback("sense:pick:0")
    st = FakeState({"word": "눈", "senses": main.HOMONYMS["눈"]})
    run(main.sense_callback(cb, st))
    assert "Сохранено" in cb.message.answers[0]


def test_translate_homonym_asks(settings, tg):
    st = FakeState()
    m = FakeMessage("눈")
    run(main.translate_word_handler(m, st))
    assert st._state == main.BotStates.waiting_for_sense


def test_translate_plain(settings, tg, llm, monkeypatch):
    settings.route("insert into vocabulary", {"id": 1})
    for name in ("ensure_examples", "ensure_relations", "ensure_level"):
        monkeypatch.setattr(main, name, AsyncMock())
    llm.response = "물 — вода"
    m = FakeMessage("вода")
    run(main.translate_word_handler(m, FakeState()))
    assert m.answers and "물" in m.answers[0]


def test_inline_handler_seed(tg):
    q = FakeInlineQuery("물")
    run(main.inline_handler(q))
    assert q.results and len(q.results) >= 1


def test_inline_handler_empty(tg):
    q = FakeInlineQuery("")
    run(main.inline_handler(q))
    assert len(q.results) == 6


def test_voice_command_translate(settings, tg, monkeypatch):
    monkeypatch.setattr(main, "transcribe_bytes", AsyncMock(return_value="переведи вода"))
    monkeypatch.setattr(main, "process_and_reply", AsyncMock())
    m = FakeMessage()
    m.bot = tg
    run(main.voice_command_handler(m, FakeState()))
    main.process_and_reply.assert_awaited()


def test_voice_command_stop(settings, tg, monkeypatch):
    monkeypatch.setattr(main, "transcribe_bytes", AsyncMock(return_value="стоп"))
    m = FakeMessage()
    m.bot = tg
    st = FakeState({"x": 1})
    run(main.voice_command_handler(m, st))
    assert "Остановил" in m.answers[0] and st._data == {}


def test_voice_command_empty_transcript(settings, tg, monkeypatch):
    monkeypatch.setattr(main, "transcribe_bytes", AsyncMock(return_value=""))
    m = FakeMessage()
    m.bot = tg
    run(main.voice_command_handler(m, FakeState()))
    assert "Не расслышал" in m.answers[0]
