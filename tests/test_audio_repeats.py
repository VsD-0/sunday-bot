import main


def test_select_prefers_due():
    due = [{"word": "가", "translation": "a"}, {"word": "나", "translation": "b"}]
    others = [
        {"word": "다", "translation": "c"}, {"word": "라", "translation": "d"},
        {"word": "마", "translation": "e"}, {"word": "바", "translation": "f"},
    ]
    out = main.select_audio_words(due, others, 5)
    assert [w["word"] for w in out] == ["가", "나", "다", "라", "마"]


def test_select_dedupes_and_caps():
    due = [{"word": "가", "translation": "a"}, {"word": "가", "translation": "a"}]
    out = main.select_audio_words(due, [], 5)
    assert len(out) == 1


def test_select_empty():
    assert main.select_audio_words([], [], 5) == []
