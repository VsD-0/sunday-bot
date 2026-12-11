import main


def test_seed_speech_valid():
    for w, (s, n) in main.CULTURE_SEED.items():
        assert s in main.SPEECH_LABELS, w
        assert n, w


def test_labels_cover_levels():
    assert set(main.SPEECH_LABELS) == {"formal", "polite", "casual", "mixed"}
