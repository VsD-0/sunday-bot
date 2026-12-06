import main


def test_final_detection():
    assert main.word_has_final("학생") is True
    assert main.word_has_final("커피") is False
    assert main.word_has_final("물") is True
    assert main.word_has_final("사과") is False


def test_correct_form():
    assert main.particle_correct_form("학생", "topic") == "은"
    assert main.particle_correct_form("커피", "topic") == "는"
    assert main.particle_correct_form("물", "object") == "을"
    assert main.particle_correct_form("사과", "object") == "를"


def test_build_item_contains_correct():
    it = main.build_particle_item("학생", "студент")
    assert it["correct"] in it["options"]
    assert len(it["options"]) == 3
    assert it["explanation"]
    assert it["sentence_kr"].startswith("학생___")


def test_explanation_mentions_wrong_choice():
    exp = main.particle_explanation("학생", "topic", "는")
    assert "는" in exp and "гласных" in exp
