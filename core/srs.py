"""Вынесено из main.py (фича 68, фаза 1)."""
from core.text import levenshtein, normalize_hangul

EF_MIN, EF_MAX = 1.3, 2.8


INTERVAL_CAP = 365


FAST_MS, MID_MS = 5000, 12000


def compute_quality(kind: str, response_ms=None) -> int:
    """0-5: wrong=1; almost=3/4 по скорости; correct=5/4/3 по скорости."""
    if kind == "wrong":
        return 1
    if kind == "almost":
        return 4 if (response_ms is not None and response_ms <= MID_MS) else 3
    if response_ms is None:
        return 4
    if response_ms <= FAST_MS:
        return 5
    if response_ms <= MID_MS:
        return 4
    return 3


def is_mistake(quality: int) -> bool:
    """Ошибка = качество ответа ниже 3 (wrong). «Почти» (3-4) ошибкой не считаем."""
    return int(quality) < 3


def sm2_next(ef: float, reps: int, interval: int, quality: int) -> tuple[float, int, int]:
    ef = ef or 2.5
    q = max(0, min(5, int(quality)))
    ef = ef + (0.1 - (5 - q) * (0.08 + (5 - q) * 0.02))
    ef = max(EF_MIN, min(EF_MAX, ef))
    if q >= 3:
        reps += 1
        if reps == 1:
            new_interval = 1
        elif reps == 2:
            new_interval = 6
        else:
            new_interval = max(1, round((interval or 1) * ef))
    else:
        reps = 0
        new_interval = 1
    return round(ef, 3), reps, min(new_interval, INTERVAL_CAP)


def match_quality(answer: str, target: str) -> str:
    a = normalize_hangul(answer)
    t = normalize_hangul(target)
    if not a:
        return "wrong"
    if a == t or t in a or a in t:
        return "correct"
    if levenshtein(a, t) <= max(1, len(t) // 4):
        return "almost"
    return "wrong"
