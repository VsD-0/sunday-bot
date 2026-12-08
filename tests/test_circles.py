import main


def test_make_circle_code():
    c = main.make_circle_code()
    assert len(c) == 6 and c.isupper()
    assert set(c) <= set(main.CIRCLE_CODE_CHARS)


def test_compute_xp():
    assert main.compute_xp(0, 0, 0, 0) == 0
    assert main.compute_xp(2, 10, 1, 1) == 2 * 5 + 10 + 1 * 10 + 1 * 5
