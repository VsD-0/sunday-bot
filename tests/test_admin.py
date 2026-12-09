import main


def test_is_admin():
    main.ADMIN_IDS = {111, 222}
    assert main.is_admin(111) is True
    assert main.is_admin(222) is True
    assert main.is_admin(333) is False


def test_is_admin_empty():
    main.ADMIN_IDS = set()
    assert main.is_admin(111) is False
