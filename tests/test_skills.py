import main


def test_accuracy_score_empty():
    assert main.accuracy_score(0, 0, 50) == 0


def test_accuracy_score_perfect_with_volume():
    assert main.accuracy_score(50, 50, 50) == 100


def test_accuracy_score_half():
    assert main.accuracy_score(5, 10, 50) == round(50 * 0.7 + (10 / 50 * 100) * 0.3)


def test_pron_skill_score():
    assert main.pron_skill_score(0, 0) == 0
    assert main.pron_skill_score(800, 10) == round(80 * 0.8 + 100 * 0.2)
