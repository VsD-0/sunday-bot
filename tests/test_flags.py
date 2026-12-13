import main


def test_bucket_range_and_stability():
    for uid in (1, 2, 952190739):
        for key in ("a", "experiment_hello"):
            b = main.flag_bucket(uid, key)
            assert 0 <= b < 100
            assert b == main.flag_bucket(uid, key)


def test_decision_boundaries():
    assert main.flag_decision(True, 0, 0) is False
    assert main.flag_decision(True, 100, 99) is True
    assert main.flag_decision(True, 50, 49) is True
    assert main.flag_decision(True, 50, 50) is False
    assert main.flag_decision(False, 100, 0) is False


def test_decision_clamps_rollout():
    assert main.flag_decision(True, 150, 99) is True
    assert main.flag_decision(True, -5, 0) is False
