import main


def test_repeat():
    assert main.match_voice_command("повтори")[0] == "repeat"
    assert main.match_voice_command("Повтори, пожалуйста!")[0] == "repeat"
    assert main.match_voice_command("ещё раз")[0] == "repeat"


def test_next():
    assert main.match_voice_command("следующее")[0] == "next"
    assert main.match_voice_command("дальше")[0] == "next"


def test_translate_phrase():
    cmd, phrase = main.match_voice_command("переведи кофе")
    assert cmd == "translate" and phrase == "кофе"


def test_translate_contains():
    cmd, phrase = main.match_voice_command("а переведи вода")
    assert cmd == "translate" and phrase == "вода"


def test_stop():
    assert main.match_voice_command("стоп")[0] == "stop"
    assert main.match_voice_command("хватит")[0] == "stop"


def test_default_korean():
    cmd, phrase = main.match_voice_command("안녕하세요")
    assert cmd is None and phrase == "안녕하세요"
