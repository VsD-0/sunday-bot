import main


def test_sm2_first_correct():
    ef, reps, iv = main.sm2_next(2.5, 0, 1, 5)
    assert reps == 1 and iv == 1


def test_sm2_second_correct():
    ef, reps, iv = main.sm2_next(2.5, 1, 1, 5)
    assert reps == 2 and iv == 6


def test_sm2_third_uses_ef():
    ef, reps, iv = main.sm2_next(2.5, 2, 6, 5)
    assert reps == 3 and iv == round(6 * ef)


def test_sm2_fail_resets():
    ef, reps, iv = main.sm2_next(2.5, 4, 30, 1)
    assert reps == 0 and iv == 1


def test_ef_clamped():
    ef, _, _ = main.sm2_next(1.3, 0, 1, 0)
    assert ef >= main.EF_MIN


def test_quality_mapping():
    assert main.compute_quality("wrong") == 1
    assert main.compute_quality("almost", 3000) == 4
    assert main.compute_quality("almost", 15000) == 3
    assert main.compute_quality("correct", 2000) == 5
    assert main.compute_quality("correct", 30000) == 3


def test_match_quality():
    assert main.match_quality("семья", "семья") == "correct"
    assert main.match_quality("семйя", "семья") == "almost"
    assert main.match_quality("вода", "семья") == "wrong"
