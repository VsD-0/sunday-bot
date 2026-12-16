"""Достижения и их compute-функции (фаза 3b)."""
from datetime import UTC, datetime, timedelta


async def _active_streak(conn, uid: int) -> int:
    rows = await conn.fetch(
        "SELECT DISTINCT day FROM activity WHERE user_id=$1 ORDER BY day DESC LIMIT 120", uid
    )
    if not rows:
        return 0
    days = {r["day"] for r in rows}
    today = datetime.now(UTC).date()
    if today in days:
        cur = today
    elif (today - timedelta(days=1)) in days:
        cur = today - timedelta(days=1)
    else:
        return 0
    n = 0
    while cur in days:
        n += 1
        cur -= timedelta(days=1)
    return n


async def _val_words(conn, uid: int) -> int:
    return await conn.fetchval("SELECT COUNT(*) FROM vocabulary WHERE user_id=$1", uid) or 0


async def _val_topik1(conn, uid: int) -> int:
    return await conn.fetchval(
        "SELECT COUNT(*) FROM vocabulary WHERE user_id=$1 AND level=1 AND interval>=4", uid
    ) or 0


async def _val_perfect(conn, uid: int) -> int:
    return await conn.fetchval(
        "SELECT perfect_rounds FROM dictation_stats WHERE user_id=$1", uid
    ) or 0


ACHIEVEMENTS = {
    "first_word": {"emoji": "🌱", "title": "Первое слово", "desc": "Сохраните первое слово в словарь",
                   "target": 1, "compute": _val_words},
    "words_100": {"emoji": "📚", "title": "100 слов", "desc": "Накопите 100 слов в словаре",
                  "target": 100, "compute": _val_words},
    "streak_7": {"emoji": "🔥", "title": "7 дней подряд", "desc": "Занимайтесь 7 дней без пропуска",
                 "target": 7, "compute": _active_streak},
    "streak_30": {"emoji": "🌋", "title": "30 дней подряд", "desc": "Месяц ежедневных занятий",
                  "target": 30, "compute": _active_streak},
    "topik1_first": {"emoji": "🥇", "title": "Первый TOPIK-1", "desc": "Выучите первое слово уровня TOPIK 1",
                     "target": 1, "compute": _val_topik1},
    "dict_perfect_10": {"emoji": "✍️", "title": "10 диктантов без ошибок",
                        "desc": "Пройдите 10 диктантов на отлично", "target": 10, "compute": _val_perfect},
}
