import main
from services import reports

SETTINGS = {
    "tz_offset": 3, "reminders_enabled": True, "reminder_hour": 19,
    "audio_enabled": False, "audio_morning": 8, "audio_evening": 20,
    "wordday_enabled": True, "wordday_hour": 9,
    "report_enabled": True, "report_hour": 18,
}


def test_settings_text_and_keyboard():
    assert "19:00" in main.settings_text(SETTINGS)
    kb = main.settings_keyboard(SETTINGS)
    assert any("rem:toggle" in b.callback_data for row in kb.inline_keyboard for b in row)


def test_audio_wordday_report_texts():
    assert "выключены" in main.audio_text(SETTINGS)
    assert "9:00" in main.wordday_text(SETTINGS)
    assert "воскресеньям" in main.report_settings_text(SETTINGS)
    assert main.audio_keyboard(SETTINGS).inline_keyboard
    assert main.wordday_keyboard(SETTINGS).inline_keyboard
    assert main.report_settings_keyboard(SETTINGS).inline_keyboard


def test_keyboards_have_buttons():
    assert main.get_main_keyboard().keyboard
    assert main.get_dialog_keyboard().keyboard
    assert main.get_listening_keyboard().keyboard


def test_report_text_renders_weak_topics():
    rep = {"days": 7, "new_words": 5, "mastered": 10, "actions": 40, "time_seconds": 600,
           "streak": 3, "active_days": 4, "avg_per_day": 10.0,
           "weak": [{"topic": "food", "words": 10, "learned": 2, "mistakes": 3}]}
    txt = reports.build_report_text(rep, "Недельный отчёт")
    assert "Еда" in txt and "Слабые темы" in txt
    rep["weak"] = []
    assert "ровный прогресс" in reports.build_report_text(rep, "x")


def test_negative_timezone_sign():
    s = dict(SETTINGS, tz_offset=-5)
    assert "UTC-5" in main.settings_text(s)
