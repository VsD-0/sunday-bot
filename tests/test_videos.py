import main


def test_lessons_integrity():
    ids = [lsn["id"] for lsn in main.VIDEO_LESSONS]
    assert len(ids) == len(set(ids))
    for lsn in main.VIDEO_LESSONS:
        assert lsn["channel"] in main.VIDEO_CHANNELS
        assert 1 <= lsn["level"] <= 6
        assert lsn["query"] and lsn["desc"]


def test_lesson_url_pin_precedence():
    lsn = main.VIDEO_LESSONS[0]
    assert main.lesson_url(lsn, "https://youtu.be/x") == "https://youtu.be/x"
    assert main.lesson_url(lsn, None).startswith("https://www.youtube.com/results?search_query=")


def test_search_url_encoded():
    assert " " not in main.youtube_search_url("a b")
