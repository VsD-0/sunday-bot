import main


def test_dramas_integrity():
    for did, d in main.DRAMA_PACKS.items():
        krs = [w[0] for w in d["words"]]
        assert len(krs) == len(set(krs)), did
        for kr, ru, lv, ep, lkr, lru, sc in d["words"]:
            assert ru and ep and lkr and lru and sc, (did, kr)
            assert 1 <= lv <= 6, (did, kr)


def test_scene_lookup():
    s = main.drama_scene_lookup("도깨비")
    assert s and s["drama_id"] == "goblin" and s["line_kr"]
    assert main.drama_scene_lookup("없는단어") is None
