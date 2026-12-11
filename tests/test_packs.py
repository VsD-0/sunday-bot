import main


def test_packs_present():
    assert {"seoul", "topik1", "kdrama"} <= set(main.WORD_PACKS)


def test_pack_words_unique_and_valid():
    for pid, p in main.WORD_PACKS.items():
        krs = [w[0] for w in p["words"]]
        assert len(krs) == len(set(krs)), pid
        assert all(w[1] for w in p["words"]), pid
        assert all(1 <= w[2] <= 6 for w in p["words"]), pid


def test_seoul_at_least_100():
    assert len(main.WORD_PACKS["seoul"]["words"]) >= 100
