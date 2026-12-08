import main


def test_achievement_registry_complete():
    expected = {"first_word", "words_100", "streak_7", "streak_30", "topik1_first", "dict_perfect_10"}
    assert set(main.ACHIEVEMENTS.keys()) == expected
    for key, meta in main.ACHIEVEMENTS.items():
        assert meta["emoji"] and meta["title"] and meta["desc"]
        assert meta["target"] > 0
        assert callable(meta["compute"])
