import main


def test_is_mistake():
    assert main.is_mistake(1) is True
    assert main.is_mistake(2) is True
    assert main.is_mistake(3) is False
    assert main.is_mistake(4) is False
    assert main.is_mistake(5) is False
