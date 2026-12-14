import pytest

import main


@pytest.mark.parametrize("token,pos", [("второе", 2), ("2-е", 2), ("№3", 3), ("последнее", -1), ("мусор", None)])
def test_ordinal_of_token(token, pos):
    assert main.ordinal_of_token(token) == pos


@pytest.mark.parametrize("text,pos", [("как будет второе?", 2), ("2-е", 2), ("привет", None)])
def test_match_context(text, pos):
    assert main.match_context(text) == pos


@pytest.mark.parametrize("phrase,cmd,arg", [
    ("стоп", "stop", ""), ("повтори", "repeat", ""),
    ("следующее", "next", ""), ("переведи кофе", "translate", "кофе"),
])
def test_voice_commands(phrase, cmd, arg):
    assert main.match_voice_command(phrase) == (cmd, arg)


def test_voice_unknown_returns_text():
    cmd, phrase = main.match_voice_command("안녕하세요")
    assert cmd is None and phrase == "안녕하세요"


def test_select_audio_words_dedup_and_order():
    due = [{"word": "물"}, {"word": "밥"}]
    other = [{"word": "물"}, {"word": "집"}, {"word": "차"}]
    out = main.select_audio_words(due, other, 3)
    assert [w["word"] for w in out] == ["물", "밥", "집"]


def test_random_filters():
    assert main.parse_random_filters("/random тема=еда уровень=1") == ("food", 1)
    assert main.parse_random_filters("/random") == (None, None)
    assert main.parse_random_filters("/random уровень=abc") == (None, None)


def test_group_pool_unique():
    pool = main.group_pool(10)
    assert len(pool) == 10 and len({p["word"] for p in pool}) == 10
