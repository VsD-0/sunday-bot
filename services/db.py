"""Сервисный слой (фича 68, фаза 3)."""
import asyncio
import logging
import os
import sys
from datetime import UTC, date, datetime, timedelta

from core import runtime
from core.calendar import holiday_date, holiday_today, next_holiday  # noqa: F401
from core.media import (  # noqa: F401
    drama_scene_lookup,
    is_youtube_url,
    lesson_url,
    youtube_search_url,
)
from core.misc import (  # noqa: F401
    clamp_level,
    flag_bucket,
    flag_decision,
    group_pool,
    guess_topic,
    llm_cache_key,
    make_circle_code,
    match_context,
    match_voice_command,
    ordinal_of_token,
    select_audio_words,
)
from core.parsers import (  # noqa: F401
    _parse_import_word,
    format_relations,
    format_word_list,
    parse_dialog_reply,
    parse_examples_payload,
    parse_random_filters,
    parse_relations,
    parse_relations_payload,
    parse_senses,
    parse_word_list,
    parse_wordday_payload,
    relations_to_text,
)
from core.particles import (  # noqa: F401
    build_particle_item,
    make_listening_options,
    particle_correct_form,
    particle_explanation,
)
from core.scoring import (  # noqa: F401
    accuracy_score,
    challenge_payload,
    compute_xp,
    exam_grade,
    exam_percent,
    fmt_duration,
    forecast_days,
    pron_skill_score,
)
from core.srs import (  # noqa: F401
    EF_MAX,
    EF_MIN,
    FAST_MS,
    INTERVAL_CAP,
    MID_MS,
    compute_quality,
    is_mistake,
    match_quality,
    sm2_next,
)
from core.text import (  # noqa: F401
    HANGUL,
    HANGUL_RE,
    extract_voice,
    levenshtein,
    normalize_hangul,
    strip_model_tags,
    strip_tts_garbage,
    syllable_accuracy,
    to_html,
    word_has_final,
)
from data.content import (  # noqa: F401
    _TOPIC_SEED_LOOKUP,
    AUDIO_WORDS_COUNT,
    CHALLENGE_GOAL,
    CHALLENGE_POINTS_PER_TASK,
    CIRCLE_CODE_CHARS,
    CONTEXT_CUES,
    CULTURE_SEED,
    DIALOG_SCENARIOS,
    DICTATION_POOL,
    DRAMA_PACKS,
    HOLIDAY_CALENDAR,
    HOLIDAY_FIXED,
    HOLIDAYS,
    HOMONYMS,
    IMPORT_MAX_WORDS,
    INLINE_SEED,
    LEVEL_SEED,
    LISTENING_PHRASES,
    ORDINAL_WORDS,
    PARTICLE_PAIRS,
    PARTICLE_ROLE_RU,
    PARTICLE_SEED_NOUNS,
    PARTICLE_TEMPLATES,
    SPEECH_LABELS,
    TOPIC_ALIASES,
    TOPIC_KEYWORDS,
    TOPICS,
    VIDEO_CHANNELS,
    VIDEO_LESSONS,
    VOICE_NEXT,
    VOICE_REPEAT,
    VOICE_STOP,
    VOICE_TRANSLATE,
    WORD_PACKS,
)


async def user_local_day(conn, user_id: int) -> date:
    """Локальная дата пользователя по его tz_offset — одна и та же для API и напоминаний."""
    row = await conn.fetchrow(
        "SELECT tz_offset FROM user_settings WHERE user_id = $1", user_id
    )
    offset = row["tz_offset"] if row else 3
    return (datetime.now(UTC) + timedelta(hours=offset)).date()


async def run_migrations() -> None:
    """Запускает alembic upgrade head синхронно в отдельном процессе.
    Если alembic_version отсутствует, но таблицы есть — stamp baseline 0001.
    """
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "alembic", "upgrade", "head",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        cwd=os.getcwd(),
    )
    stdout, _ = await proc.communicate()
    output = (stdout or b"").decode("utf-8", errors="replace")
    for line in output.splitlines():
        logging.info(f"[alembic] {line}")
    if proc.returncode != 0:
        raise RuntimeError(f"alembic upgrade failed (exit {proc.returncode})")


async def bump_activity(user_id: int, n: int = 1):
    try:
        async with runtime.db_pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO activity (user_id, day, actions)
                   VALUES ($1, (now() AT TIME ZONE 'UTC')::date, $2)
                   ON CONFLICT (user_id, day)
                   DO UPDATE SET actions = activity.actions + EXCLUDED.actions""",
                user_id, n
            )
    except Exception as e:
        logging.error(f"activity bump: {e}")


async def snapshot_today(user_id: int) -> tuple[int, int]:
    async with runtime.db_pool.acquire() as conn:
        mastered = await conn.fetchval(
            "SELECT COUNT(*) FROM vocabulary WHERE user_id=$1 AND interval>=4", user_id)
        total = await conn.fetchval("SELECT COUNT(*) FROM vocabulary WHERE user_id=$1", user_id)
        await conn.execute(
            """INSERT INTO goal_snapshot (user_id, day, mastered, total)
               VALUES ($1, (now() AT TIME ZONE 'UTC')::date, $2, $3)
               ON CONFLICT (user_id, day) DO UPDATE SET mastered=EXCLUDED.mastered, total=EXCLUDED.total""",
            user_id, mastered, total
        )
    return mastered, total


async def mastered_pace(user_id: int) -> tuple[float, int, str]:
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT day, mastered FROM goal_snapshot WHERE user_id=$1 "
            "AND day >= (now() AT TIME ZONE 'UTC')::date - 28 ORDER BY day",
            user_id)
    if len(rows) >= 2:
        first, last = rows[0], rows[-1]
        span = (last["day"] - first["day"]).days
        if span >= 3:
            delta = last["mastered"] - first["mastered"]
            return max(0.0, delta / span), span, "snapshot"
    async with runtime.db_pool.acquire() as conn:
        added = await conn.fetchval(
            "SELECT COUNT(*) FROM vocabulary WHERE user_id=$1 AND created_at >= now() - interval '28 days'",
            user_id) or 0
        return added / 28.0, 28, "estimate"


async def bump_skill(user_id: int, skill: str, correct: bool | None = None, score: int | None = None):
    async with runtime.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT attempts, correct, points, best FROM skill_points WHERE user_id=$1 AND skill=$2",
            user_id, skill)
        if not row:
            await conn.execute(
                "INSERT INTO skill_points (user_id, skill, points, attempts, correct, best) VALUES ($1,$2,$3,1,$4,$5)",
                user_id, skill, score or 0, 1 if correct else 0, score or 0)
            return
        await conn.execute(
            """UPDATE skill_points SET
                 attempts = attempts + 1,
                 correct = correct + $1,
                 points = points + $2,
                 best = GREATEST(best, $2),
                 updated_at = now()
               WHERE user_id=$3 AND skill=$4""",
            1 if correct else 0, score or 0, user_id, skill)

async def active_streak(conn, user_id: int) -> int:
    """Считает текущую серию дней занятий подряд (не прерванную пропусками)."""
    rows = await conn.fetch(
        "SELECT DISTINCT day FROM activity WHERE user_id=$1 ORDER BY day DESC LIMIT 120", user_id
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


async def record_dictation_round(user_id: int, perfect: bool):
    async with runtime.db_pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO dictation_stats (user_id, total_rounds, perfect_rounds)
               VALUES ($1, 1, $2)
               ON CONFLICT (user_id) DO UPDATE SET
                 total_rounds = dictation_stats.total_rounds + 1,
                 perfect_rounds = dictation_stats.perfect_rounds + EXCLUDED.perfect_rounds""",
            user_id, 1 if perfect else 0
        )


async def save_message(user_id: int, role: str, content: str):
    """Сохраняет сообщение в историю."""
    async with runtime.db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO history (user_id, role, content) VALUES ($1, $2, $3)",
            user_id, role, content
        )


async def get_history_messages(user_id: int, limit: int = 10) -> list:
    """Получает последние сообщения из истории."""
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT role, content FROM history WHERE user_id = $1 ORDER BY id DESC LIMIT $2",
            user_id, limit
        )
        rows.reverse()
        return [{"role": r["role"], "content": r["content"]} for r in rows]


async def save_word(user_id: int, word: str, translation: str, topic: str | None = None,
                    level: int | None = None) -> int | None:
    """Сохраняет слово (upsert) и возвращает его id."""
    next_review = datetime.now() + timedelta(days=1)
    async with runtime.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            """INSERT INTO vocabulary (user_id, word, translation, interval, next_review, topic, level)
               VALUES ($1, $2, $3, $4, $5, $6, $7)
               ON CONFLICT (user_id, word)
               DO UPDATE SET translation = EXCLUDED.translation,
                             topic = COALESCE(EXCLUDED.topic, vocabulary.topic),
                             level = COALESCE(EXCLUDED.level, vocabulary.level)
               RETURNING id""",
            user_id, word.strip(), translation.strip(), 1, next_review, topic, level
        )
        return row["id"] if row else None


async def get_due_words(user_id: int):
    """Получает слова для повторения (для бота)."""
    now = datetime.now()
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, word, translation, interval FROM vocabulary WHERE user_id = $1 AND next_review <= $2",
            user_id, now
        )
        return [(r["id"], r["word"], r["translation"], r["interval"]) for r in rows]


async def update_srs(user_id: int, word_id: int, quality: int):
    """SM-2 + счётчик ошибок."""
    async with runtime.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT interval, ef, reps, mistakes FROM vocabulary WHERE id=$1 AND user_id=$2",
            word_id, user_id
        )
        if not row:
            return None
        ef, reps, interval = sm2_next(row["ef"] or 2.5, row["reps"] or 0, row["interval"] or 1, quality)
        mistakes = (row["mistakes"] or 0) + (1 if is_mistake(quality) else 0)
        next_review = datetime.now() + timedelta(days=interval)
        await conn.execute(
            "UPDATE vocabulary SET interval=$1, next_review=$2, ef=$3, reps=$4, mistakes=$5 WHERE id=$6 AND user_id=$7",
            interval, next_review, ef, reps, mistakes, word_id, user_id
        )
        return {"ef": ef, "reps": reps, "interval": interval, "mistakes": mistakes}


async def push_context_word(user_id: int, word: str, translation: str):
    async with runtime.db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO context_words (user_id, word, translation) VALUES ($1,$2,$3)",
            user_id, word, translation)
        await conn.execute(
            "DELETE FROM context_words WHERE user_id=$1 AND id NOT IN ("
            "SELECT id FROM context_words WHERE user_id=$1 ORDER BY created_at DESC, id DESC LIMIT 5)",
            user_id)


async def get_context_words(user_id: int) -> list[dict]:
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT word, translation FROM context_words WHERE user_id=$1 ORDER BY created_at ASC, id ASC",
            user_id)
    return [dict(r) for r in rows]


async def get_settings(user_id: int) -> dict:
    async with runtime.db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO user_settings (user_id) VALUES ($1) ON CONFLICT (user_id) DO NOTHING",
            user_id
        )
        row = await conn.fetchrow("SELECT * FROM user_settings WHERE user_id = $1", user_id)
        return dict(row)


async def set_flag(key: str, description: str, enabled: bool, rollout: int) -> None:
    """Создаёт или обновляет feature-флаг (единый UPSERT для бота и API)."""
    async with runtime.db_pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO feature_flags (key, description, enabled, rollout) VALUES ($1,$2,$3,$4)
               ON CONFLICT (key) DO UPDATE SET
                 enabled = EXCLUDED.enabled, rollout = EXCLUDED.rollout,
                 description = COALESCE(NULLIF(EXCLUDED.description, ''), feature_flags.description),
                 updated_at = now()""",
            key, description, enabled, rollout)


async def pin_video(lesson_id: str, url: str, title: str, user_id: int) -> None:
    """Закрепляет ссылку на видео за уроком (единый UPSERT для бота и API)."""
    async with runtime.db_pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO video_pins (lesson_id, url, title, added_by) VALUES ($1,$2,$3,$4)
               ON CONFLICT (lesson_id) DO UPDATE SET
                 url = EXCLUDED.url, title = EXCLUDED.title, added_by = EXCLUDED.added_by""",
            lesson_id, url, title, user_id)


ENSURE_USER_SQL = (
    "INSERT INTO user_settings (user_id) VALUES ($1) ON CONFLICT (user_id) DO NOTHING"
)


async def ensure_user(user_id: int) -> None:
    """Создаёт строку настроек пользователя, если её ещё нет (идемпотентно)."""
    async with runtime.db_pool.acquire() as conn:
        await conn.execute(ENSURE_USER_SQL, user_id)


async def ensure_display_name(user_id: int, name: str) -> None:
    """Создаёт настройки и проставляет имя, не затирая уже заданное пользователем."""
    async with runtime.db_pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO user_settings (user_id, display_name) VALUES ($1,$2)
               ON CONFLICT (user_id) DO UPDATE SET
                 display_name = COALESCE(NULLIF(user_settings.display_name, ''), EXCLUDED.display_name)""",
            user_id, name,
        )


async def create_circle(owner_id: int, title: str, attempts: int = 10) -> tuple[int, str]:
    """Создаёт круг с уникальным кодом и добавляет владельца; возвращает (circle_id, code)."""
    for _ in range(attempts):
        code = make_circle_code()
        try:
            async with runtime.db_pool.acquire() as conn:
                cid = await conn.fetchval(
                    "INSERT INTO friend_circles (code, title, owner_id) VALUES ($1,$2,$3) RETURNING id",
                    code, title, owner_id,
                )
                await conn.execute(
                    "INSERT INTO circle_members (circle_id, user_id) VALUES ($1,$2) ON CONFLICT DO NOTHING",
                    cid, owner_id,
                )
            return cid, code
        except Exception:
            # намеренно: коллизия кода приглашения — пробуем следующий
            continue
    raise RuntimeError("could not create circle code")
