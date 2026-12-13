import main


def test_streak_bucket():
    assert main.streak_bucket(0) == "00"
    assert main.streak_bucket(2) == "01-03"
    assert main.streak_bucket(7) == "04-07"
    assert main.streak_bucket(14) == "08-14"
    assert main.streak_bucket(30) == "15-30"
    assert main.streak_bucket(120) == "31+"


def test_buckets_unique_and_covered():
    labels = [label for label, _, _ in main.STREAK_BUCKETS]
    assert len(labels) == len(set(labels))
    for n in (0, 1, 3, 4, 7, 8, 14, 15, 30, 31, 999):
        assert main.streak_bucket(n) in labels
