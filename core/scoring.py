"""Вынесено из main.py (фича 68, фаза 1)."""
import math
from datetime import date

from data.content import CHALLENGE_GOAL, CHALLENGE_POINTS_PER_TASK


def challenge_payload(completed, day: date) -> dict:
    """Единый формат ответа челленджа для API и напоминаний."""
    completed = max(0, min(int(completed or 0), CHALLENGE_GOAL))
    return {
        "day": day.isoformat(),
        "completed": completed,
        "points": completed * CHALLENGE_POINTS_PER_TASK,
        "goal": CHALLENGE_GOAL,
        "done": completed >= CHALLENGE_GOAL,
    }


def forecast_days(mastered: int, goal: int, pace: float):
    if mastered >= goal:
        return 0
    if pace <= 0:
        return None
    return math.ceil((goal - mastered) / pace)


def fmt_duration(seconds: int) -> str:
    seconds = int(seconds or 0)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h} ч {m} мин"
    if m:
        return f"{m} мин"
    return f"{s} с"


def accuracy_score(correct: int, attempts: int, vol_cap: int) -> int:
    if not attempts:
        return 0
    acc = correct / attempts * 100
    vol = min(attempts, vol_cap) / vol_cap * 100
    return round(acc * 0.7 + vol * 0.3)


def pron_skill_score(points: int, attempts: int) -> int:
    if not attempts:
        return 0
    avg = points / attempts
    vol = min(attempts, 10) / 10 * 100
    return round(avg * 0.8 + vol * 0.2)


def compute_xp(learned: int, total_actions: int, ach: int, perfect: int) -> int:
    return learned * 5 + total_actions + ach * 10 + perfect * 5


def exam_grade(percent: int) -> str:
    if percent >= 90:
        return "Отлично 🏆"
    if percent >= 75:
        return "Хорошо 🎉"
    if percent >= 60:
        return "Удовлетворительно 👍"
    return "Стоит повторить 📚"


def exam_percent(score: float, total: int) -> int:
    return round(score / total * 100) if total else 0
