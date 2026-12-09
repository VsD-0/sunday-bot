import main


def test_parse_ru_filters():
    t, lv = main.parse_random_filters("/random тема=еда уровень=1")
    assert t == "food" and lv == 1


def test_parse_en_filters():
    t, lv = main.parse_random_filters("/random topic=transport level=2")
    assert t == "transport" and lv == 2


def test_parse_no_filters():
    assert main.parse_random_filters("/random") == (None, None)


def test_parse_bad_level():
    t, lv = main.parse_random_filters("/random тема=семья уровень=abc")
    assert t == "family" and lv is None


def test_parse_unknown_topic():
    t, lv = main.parse_random_filters("/random тема=космос")
    assert t is None
