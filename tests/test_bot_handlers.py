
import main
from conftest import UID, FakeCallback, FakeMessage, FakeState, run


def msg(text="", **kw):
    return FakeMessage(text, **kw)


def test_start_greets(settings, tg):
    m = msg("/start")
    run(main.command_start_handler(m, FakeState()))
    assert m.answers and "Привет" in m.answers[0]


def test_start_translation_sets_state(tg):
    m, st = msg("📖 Перевод слова"), FakeState()
    run(main.start_translation(m, st))
    assert st._state == main.BotStates.waiting_for_translation


def test_my_words_empty(settings, tg):
    settings.fetch_result = []
    m = msg("📚 Мои слова")
    run(main.my_words_handler(m, FakeState({})))
    assert "пуст" in m.answers[0]


def test_my_words_lists(settings, tg):
    settings.fetch_result = [{"word": "물", "translation": "вода", "next_review": "2026-12-15"}]
    m = msg()
    run(main.my_words_handler(m, FakeState({})))
    assert "물" in m.answers[0]


def test_start_quiz_no_due(settings, tg):
    settings.fetch_result = []
    m = msg("🔄 Повторить слова")
    run(main.start_quiz(m, FakeState()))
    assert any("На сегодня всё" in a for a in m.answers)


def test_quiz_answer_correct(settings, tg):
    settings.fetchrow_result = {"interval": 1, "ef": 2.5, "reps": 0, "mistakes": 0}
    settings.fetch_result = []
    st = FakeState({"word_id": 1, "translation": "вода", "interval": 1})
    m = msg("вода")
    run(main.quiz_answer_handler(m, st))
    assert "Правильно" in m.answers[0]


def test_quiz_answer_stale_session(tg):
    m = msg("вода")
    run(main.quiz_answer_handler(m, FakeState()))
    assert "устарела" in m.answers[0]


def test_topics_menu(settings, tg):
    settings.fetch_result = []
    m = msg("🗂 Темы")
    run(main.topics_menu(m, FakeState()))
    assert "Темы словаря" in m.answers[0]


def test_topics_callback_learn(settings, tg):
    settings.fetchval_queue = [0, 15]
    settings.fetch_result = []
    cb = FakeCallback("topic:learn:food")
    run(main.topics_callback(cb))
    assert "добавлено" in cb.message.answers[0]


def test_topics_callback_show_empty(settings, tg):
    settings.fetch_result = []
    cb = FakeCallback("topic:show:food")
    run(main.topics_callback(cb))
    assert "пока пусто" in cb.message.answers[0]


def test_audio_menu(settings, tg):
    m = msg("🎧 Аудио-повторы")
    run(main.audio_menu(m, FakeState()))
    assert "Аудио-повторы" in m.answers[0]


def test_wordday_menu(settings, tg):
    m = msg("🌅 Слово дня")
    run(main.wordday_menu(m, FakeState()))
    assert "Слово дня" in m.answers[0]


def test_report_menu(settings, tg):
    m = msg("📊 Отчёт")
    run(main.report_menu(m, FakeState()))
    assert "отчёт" in m.answers[0].lower()


def test_reminders_toggle(settings, tg):
    cb = FakeCallback("rem:toggle")
    run(main.reminders_callback(cb))
    assert any("UPDATE user_settings SET reminders_enabled" in q for _, q, _ in settings.queries)


def test_reminders_hour_and_tz(settings, tg):
    run(main.reminders_callback(FakeCallback("rem:hour:21")))
    run(main.reminders_callback(FakeCallback("rem:tz:1")))
    joined = " ".join(q for _, q, _ in settings.queries)
    assert "reminder_hour" in joined and "tz_offset" in joined


def test_audio_callback_toggle(settings, tg):
    run(main.audio_callback(FakeCallback("audio:toggle")))
    assert any("audio_enabled" in q for _, q, _ in settings.queries)


def test_wordday_callback_hour(settings, tg):
    run(main.wordday_callback(FakeCallback("wordday:hour:8"), FakeState()))
    assert any("wordday_hour" in q for _, q, _ in settings.queries)


def test_report_callback_toggle(settings, tg):
    run(main.report_callback(FakeCallback("report:toggle"), FakeState()))
    assert any("report_enabled" in q for _, q, _ in settings.queries)


def test_circles_menu_empty(settings, tg):
    settings.fetch_result = []
    m = msg("🏅 Рейтинг")
    run(main.circles_menu(m, FakeState()))
    assert "нет кругов" in m.answers[0]


def test_circle_create(settings, tg):
    settings.fetchval_result = 7
    cb = FakeCallback("circle:create")
    run(main.circle_callback(cb, FakeState()))
    assert "Круг создан" in cb.message.answers[0]


def test_circle_join_sets_state(tg):
    cb = FakeCallback("circle:join")
    st = FakeState()
    run(main.circle_callback(cb, st))
    assert st._state == main.BotStates.waiting_for_circle_code


def test_circle_code_not_found(settings, tg):
    settings.fetchrow_result = None
    m = msg("ZZZZZZ")
    run(main.circle_code_handler(m, FakeState()))
    assert "не найден" in m.answers[0]


def test_mistakes_menu_empty(settings, tg):
    settings.fetch_result = []
    m = msg("📕 Ошибки")
    run(main.mistakes_menu(m, FakeState()))
    assert "пуст" in m.answers[0]


def test_mistakes_start_no_rows(settings, tg):
    settings.fetch_result = []
    cb = FakeCallback("mist:start")
    run(main.mistakes_start(cb, FakeState()))
    assert cb.answers == ["Ошибок нет"]


def test_packs_command(tg):
    m = msg("/packs")
    run(main.packs_command(m))
    assert "Пакеты слов" in m.answers[0]


def test_pack_learn_cb(settings, tg):
    settings.fetchval_result = None
    cb = FakeCallback("pack:learn:kdrama")
    run(main.pack_learn_cb(cb))
    assert "добавлено" in cb.message.answers[0]


def test_culture_command_seed(tg):
    m = msg("/culture 안녕하세요")
    run(main.culture_command(m))
    assert "вежливый" in m.answers[0]


def test_culture_command_usage(tg):
    m = msg("/culture")
    run(main.culture_command(m))
    assert "Использование" in m.answers[0]


def test_videos_command(settings, tg):
    settings.fetch_result = []
    m = msg("/videos")
    run(main.videos_command(m))
    assert "Видео-разборы" in m.answers[0]


def test_addvideo_denied(tg, monkeypatch):
    monkeypatch.setattr(main, "ADMIN_IDS", set())
    m = msg("/addvideo topic-subject https://youtu.be/x")
    run(main.addvideo_command(m, FakeState()))
    assert "запрещён" in m.answers[0]


def test_drama_command(tg):
    m = msg("/drama")
    run(main.drama_command(m))
    assert "дорамам" in m.answers[0]


def test_drama_callback_show(tg):
    cb = FakeCallback("drama:show:crash")
    run(main.drama_callback(cb))
    assert "불시착" in cb.message.answers[0]


def test_season_command(settings, tg):
    m = msg("/season")
    run(main.season_command(m))
    assert "Сезонные темы" in m.answers[0]


def test_season_learn_cb(settings, tg):
    settings.fetchval_result = None
    cb = FakeCallback("season:learn:children")
    run(main.season_learn_cb(cb))
    assert "добавлено" in cb.message.answers[0]


def test_random_command_no_words(settings, tg):
    settings.fetchrow_result = None
    m = msg("/random")
    run(main.random_command(m))
    assert "Попробуй" in m.answers[0]


def test_random_command_with_word(settings, tg):
    settings.fetchrow_result = {"word": "물", "translation": "вода", "topic": "food", "level": 1}
    m = msg("/random тема=еда")
    run(main.random_command(m))
    assert "물" in m.answers[0]


def test_context_list_empty(settings, tg):
    settings.fetch_result = []
    m = msg("/context")
    run(main.context_list(m))
    assert "пуста" in m.answers[0]


def test_context_word_handler_empty(settings, tg):
    settings.fetch_result = []
    m = msg("как будет второе?")
    run(main.context_word_handler(m, FakeState()))
    assert "нечего вспоминать" in m.answers[0]


def test_forecast_command(settings, tg):
    settings.fetchval_result = 0
    settings.fetch_result = []
    m = msg("/forecast")
    run(main.forecast_command(m))
    assert "Цель" in m.answers[0] or "цель" in m.answers[0]


def test_report_command(settings, tg):
    settings.fetchval_result = 0
    settings.fetch_result = []
    m = msg("/report")
    run(main.report_command(m))
    assert "отчёт" in m.answers[0].lower()


def test_exam_needs_words(settings, tg):
    settings.fetch_result = []
    m = msg("/exam")
    run(main.exam_command(m, FakeState()))
    assert "минимум" in m.answers[0]


def test_group_quiz_private_chat(tg):
    m = msg("/kviz")
    run(main.group_quiz_start(m))
    assert "групповых чатах" in m.answers[0]


def test_group_quiz_stop_idle(tg):
    m = msg("/stopquiz", chat_id=-100, chat_type="group")
    run(main.group_quiz_stop(m))
    assert "не идёт" in m.answers[0]


def test_chat_handler_unknown_command(tg):
    m = msg("/nope")
    run(main.chat_handler(m, FakeState()))
    assert "Неизвестная команда" in m.answers[0]


def test_chat_handler_reminders(settings, tg):
    m = msg("🔔 Напоминания")
    run(main.chat_handler(m, FakeState()))
    assert "Напоминания" in m.answers[0]


def test_admin_stats_denied(tg, monkeypatch):
    monkeypatch.setattr(main, "ADMIN_IDS", set())
    m = msg("/stats 1")
    run(main.admin_stats(m))
    assert "запрещён" in m.answers[0]


def test_admin_stats_usage(tg, monkeypatch):
    monkeypatch.setattr(main, "ADMIN_IDS", {UID})
    m = msg("/stats")
    run(main.admin_stats(m))
    assert "Использование" in m.answers[0]


def test_monitor_command(tg, monkeypatch):
    monkeypatch.setattr(main, "ADMIN_IDS", {UID})
    m = msg("/monitor")
    run(main.monitor_command(m))
    assert "Мониторинг" in m.answers[0]


def test_broadcast_denied(tg, monkeypatch):
    monkeypatch.setattr(main, "ADMIN_IDS", set())
    m = msg("/broadcast hi")
    run(main.admin_broadcast(m))
    assert "запрещён" in m.answers[0]


def test_sentry_test_denied(tg, monkeypatch):
    monkeypatch.setattr(main, "ADMIN_IDS", set())
    m = msg("/sentry_test")
    run(main.sentry_test_command(m))
    assert "запрещён" in m.answers[0]


def test_listening_text_guard(tg):
    m = msg("что-то")
    run(main.listening_text_guard(m, FakeState({"score": 1, "idx": 2})))
    assert "аудирования" in m.answers[0]


def test_dialog_stop(tg):
    m = msg("🛑 Завершить диалог")
    run(main.dialog_stop(m, FakeState({"turns": 3})))
    assert "Реплик: 3" in m.answers[0]


def test_dialog_hint(settings, tg):
    m = msg("💡 Подсказка")
    run(main.dialog_hint(m, FakeState({"scenario": "cafe"})))
    assert "Попробуй" in m.answers[0]


def test_dialogs_menu(tg):
    m = msg("💬 Диалоги")
    run(main.dialogs_menu(m, FakeState()))
    assert "Мини-диалоги" in m.answers[0]


def test_menu_labels_match_keyboard():
    """MENU_LABELS не расходится с подписями главного меню."""
    kb = main.get_main_keyboard()
    labels = {b.text for row in kb.keyboard for b in row if getattr(b, "text", None)}
    assert main.MENU_LABELS == labels
