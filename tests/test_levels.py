import main


def test_clamp_level():
    assert main.clamp_level(3) == 3
    assert main.clamp_level("4") == 4
    assert main.clamp_level(0) is None
    assert main.clamp_level(7) is None
    assert main.clamp_level("abc") is None
    assert main.clamp_level(None) is None


def test_seed_lookup():
    assert main.LEVEL_SEED.get("물") == 1
    assert main.LEVEL_SEED.get("가족") == 1
    assert main.LEVEL_SEED.get("버스") == 2
    assert main.LEVEL_SEED.get("회사") == 3
