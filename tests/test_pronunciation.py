import main


def test_syllable_accuracy_exact():
    assert main.syllable_accuracy("안녕하세요", "안녕하세요") == 1.0


def test_syllable_accuracy_partial():
    a = main.syllable_accuracy("안녕하세요", "안녕하세")
    assert 0.0 < a < 1.0


def test_syllable_accuracy_empty():
    assert main.syllable_accuracy("안녕", "") == 0.0
    assert main.syllable_accuracy("", "안녕") == 0.0
