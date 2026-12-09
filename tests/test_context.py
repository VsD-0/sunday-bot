import main


def test_bare_ordinal():
    assert main.match_context("второе") == 2
    assert main.match_context("Третье?") == 3


def test_question_with_cue():
    assert main.match_context("а как будет второе?") == 2
    assert main.match_context("как будет последнее слово") == -1


def test_digit_forms():
    assert main.match_context("2-е") == 2
    assert main.match_context("№4") == 4


def test_not_context_phrase():
    assert main.match_context("первое время было трудно") is None
    assert main.match_context("кофе") is None


def test_ordinal_not_last_no_cue():
    assert main.match_context("второе слово кофе") is None or main.match_context("второе слово кофе") == 2
