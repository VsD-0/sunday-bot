import main


def test_parse_valid():
    p = main._parse_import_word({"word": " 가족 ", "translation": " семья ", "interval": 5})
    assert p["word"] == "가족"
    assert p["translation"] == "семья"
    assert p["interval"] == 5


def test_parse_clamps_interval():
    assert main._parse_import_word({"word": "가", "translation": "а", "interval": 99})["interval"] == 30
    assert main._parse_import_word({"word": "가", "translation": "а", "interval": -2})["interval"] == 1


def test_parse_bad_interval_defaults():
    assert main._parse_import_word({"word": "가", "translation": "а", "interval": "abc"})["interval"] == 1


def test_parse_rejects_empty():
    assert main._parse_import_word({"word": "", "translation": "x"}) is None
    assert main._parse_import_word({"word": "가", "translation": "  "}) is None
