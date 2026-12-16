from services import reports


def test_build_report_text_with_weak():
    rep = {
        "days": 7, "new_words": 3, "mastered": 5, "actions": 40,
        "active_days": 5, "avg_per_day": 8.0, "streak": 4,
        "weak": [{"topic": "food", "words": 10, "learned": 4, "mistakes": 6}],
    }
    t = reports.build_report_text(rep, "Недельный отчёт")
    assert "Недельный отчёт" in t
    assert "Новых слов" in t
    assert "Еда" in t or "food" in t


def test_build_report_text_no_weak():
    rep = {
        "days": 7, "new_words": 0, "mastered": 0, "actions": 0,
        "active_days": 0, "avg_per_day": 0, "streak": 0, "weak": [],
    }
    t = reports.build_report_text(rep, "Недельный отчёт")
    assert "Слабых тем нет" in t
