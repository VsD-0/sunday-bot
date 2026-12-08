import main


def test_fmt_duration():
    assert main.fmt_duration(0) == "0 с"
    assert main.fmt_duration(65) == "1 мин"
    assert main.fmt_duration(3665) == "1 ч 1 мин"
    assert main.fmt_duration(7200) == "2 ч 0 мин"


def test_session_gap():
    assert main.SESSION_GAP == main.timedelta(minutes=10)
