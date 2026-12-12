from datetime import date

import main


def test_holiday_today_fixed():
    assert main.holiday_today(date(2026, 5, 5)) == "children"
    assert main.holiday_today(date(2027, 5, 5)) == "children"


def test_holiday_today_lunar():
    assert main.holiday_today(date(2026, 9, 25)) == "chuseok"
    assert main.holiday_today(date(2026, 2, 17)) == "seollal"
    assert main.holiday_today(date(2026, 1, 1)) is None


def test_next_holiday():
    n = main.next_holiday(date(2026, 5, 6))
    assert n and n["id"] == "chuseok" and n["days_left"] > 0


def test_holidays_integrity():
    for hid, h in main.HOLIDAYS.items():
        krs = [w[0] for w in h["words"]]
        assert len(krs) == len(set(krs)), hid
        assert h["greeting"]["kr"] and h["greeting"]["ru"]
        assert h["traditions"]
        assert all(1 <= w[2] <= 6 for w in h["words"])
