import main


def test_strip_tts_garbage_removes_tags_and_noise():
    raw = "Слово [TTS]사과[/TTS] — яблоко [TT5a] ttss"
    out = main.strip_tts_garbage(raw)
    assert "[TTS]" not in out
    assert "[/TTS]" not in out
    assert "[TT5a]" not in out
    assert "ttss" not in out
    assert "사과" in out


def test_extract_voice_from_tag():
    assert main.extract_voice("[TTS]가족[/TTS]") == "가족"


def test_extract_voice_from_prompt():
    assert main.extract_voice("Повтори слово 사과 (сагва)") == "사과"


def test_extract_voice_skips_alphabet_lists():
    assert main.extract_voice("ㄱ ㄴ ㄷ ㄹ ㅁ ㅂ ㅅ ㅇ") == ""


def test_strip_model_tags():
    assert main.strip_model_tags("<b>사과</b>") == "사과"


def test_to_html_escapes_and_bolds_hangul():
    assert main.to_html("a & b <i>사과</i>") == "a &amp; b <b>사과</b>"
