"""Вынесено из main.py (фича 68, фаза 1)."""
from datetime import date

from data.content import HOLIDAY_CALENDAR, HOLIDAY_FIXED, HOLIDAYS


def holiday_date(hid: str, year: int):
    if hid in HOLIDAY_FIXED:
        m, d = HOLIDAY_FIXED[hid]
        return date(year, m, d)
    s = HOLIDAY_CALENDAR.get(year, {}).get(hid)
    return date.fromisoformat(s) if s else None


def holiday_today(day: date):
    for hid in HOLIDAYS:
        d = holiday_date(hid, day.year)
        if d and d == day:
            return hid
    return None


def next_holiday(day: date):
    best = None
    for hid in HOLIDAYS:
        for year in (day.year, day.year + 1):
            d = holiday_date(hid, year)
            if d and d >= day:
                if best is None or d < best[1]:
                    best = (hid, d)
                break
    if not best:
        return None
    hid, d = best
    return {"id": hid, "title": HOLIDAYS[hid]["title"], "emoji": HOLIDAYS[hid]["emoji"],
            "date": d.isoformat(), "days_left": (d - day).days}
