import main


def test_parse_import_fav_true():
    p = main._parse_import_word({"word": "가", "translation": "а", "fav": "1"})
    assert p["fav"] is True


def test_parse_import_fav_absent():
    q = main._parse_import_word({"word": "가", "translation": "а"})
    assert q["fav"] is None
