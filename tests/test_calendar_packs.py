from datetime import date

import main


def test_holiday_dates():
    assert main.holiday_date("children", 2026) == date(2026, 5, 5)
    assert main.holiday_date("seollal", 2026) == date(2026, 2, 17)
    assert main.holiday_date("seollal", 1999) is None


def test_holiday_today_and_next():
    assert main.holiday_today(date(2026, 5, 5)) == "children"
    assert main.holiday_today(date(2026, 1, 1)) is None
    nxt = main.next_holiday(date(2026, 1, 1))
    assert nxt["id"] == "seollal" and nxt["days_left"] > 0


def test_topic_guessing_and_levels():
    assert main.guess_topic("밥", "рис") == "food"
    assert main.guess_topic("버스", "автобус") == "transport"
    assert main.guess_topic("무언가", "неизвестно") is None
    assert main.clamp_level("3") == 3 and main.clamp_level("9") is None
    assert main.clamp_level(None) is None


def test_packs_and_dramas_consistent():
    for p in main.WORD_PACKS.values():
        assert p["words"] and all(len(w) == 3 for w in p["words"])
    scene = main.drama_scene_lookup("불시착")
    assert scene["drama_id"] == "crash" and scene["line_ru"]
    assert main.drama_scene_lookup("неттакого") is None


def test_youtube_helpers():
    assert main.is_youtube_url("https://youtu.be/abc")
    assert main.is_youtube_url("https://www.youtube.com/watch?v=x")
    assert not main.is_youtube_url("https://evil.com/x")
    lsn = main.VIDEO_LESSONS[0]
    assert main.lesson_url(lsn, "https://youtu.be/pin") == "https://youtu.be/pin"
    assert "search_query=" in main.lesson_url(lsn, None)


def test_xp_and_scores():
    assert main.compute_xp(10, 50, 3, 2) == 10 * 5 + 50 + 30 + 10
    assert main.accuracy_score(0, 0, 50) == 0
    assert main.accuracy_score(50, 50, 50) == 100
    assert main.pron_skill_score(0, 0) == 0
    assert main.pron_skill_score(1000, 10) == 100


def test_exam_and_forecast_math():
    assert main.exam_percent(18, 20) == 90
    assert main.exam_percent(0, 0) == 0
    assert main.exam_grade(90).startswith("Отлично")
    assert main.exam_grade(50).startswith("Стоит")
    assert main.forecast_days(500, 500, 1) == 0
    assert main.forecast_days(0, 500, 0) is None
    assert main.forecast_days(0, 100, 2.5) == 40


def test_fmt_duration():
    assert main.fmt_duration(3700) == "1 ч 1 мин"
    assert main.fmt_duration(120) == "2 мин"
    assert main.fmt_duration(45) == "45 с"


def test_challenge_payload_clamped():
    d = main.challenge_payload(99, date(2026, 12, 14))
    assert d["completed"] == main.CHALLENGE_GOAL and d["done"]
    assert main.challenge_payload(-5, date(2026, 12, 14))["completed"] == 0


def test_circle_code_charset():
    for _ in range(50):
        c = main.make_circle_code()
        assert len(c) == 6 and all(ch in main.CIRCLE_CODE_CHARS for ch in c)
