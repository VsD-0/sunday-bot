"""Сервисный слой (фича 68, фаза 3)."""
import logging
import random
from datetime import UTC, datetime, timedelta

from core import bot_app, runtime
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
from services import reports


async def send_weekly_reports():
    """Проверяется каждый час; шлёт в воскресенье в личный час пользователя."""
    now_utc = datetime.now(UTC).replace(tzinfo=None)
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch("SELECT * FROM user_settings WHERE report_enabled = TRUE")
    for s in rows:
        uid = s["user_id"]
        try:
            local = now_utc + timedelta(hours=s["tz_offset"])
            if local.weekday() != 6 or local.hour != s["report_hour"]:
                continue
            iso = local.isocalendar()
            week_key = f"{iso[0]}-W{iso[1]:02d}"
            prev_month = (local.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
            first_sunday = local.day <= 7
            if first_sunday and s["last_report_month"] != prev_month:
                rep = await reports.compute_report(uid, 30)
                await bot_app.bot.send_message(uid, reports.build_report_text(rep, "Месячный отчёт") + "\n\n" + await reports.forecast_line(uid), parse_mode="HTML")
                async with runtime.db_pool.acquire() as conn:
                    await conn.execute(
                        "UPDATE user_settings SET last_report_month=$1 WHERE user_id=$2", prev_month, uid)
            if s["last_report_week"] != week_key:
                rep = await reports.compute_report(uid, 7)
                await bot_app.bot.send_message(uid, reports.build_report_text(rep, "Недельный отчёт") + "\n\n" + await reports.forecast_line(uid), parse_mode="HTML")
                async with runtime.db_pool.acquire() as conn:
                    await conn.execute(
                        "UPDATE user_settings SET last_report_week=$1 WHERE user_id=$2", week_key, uid)
                logging.info(f"weekly report sent to {uid}")
        except Exception as e:
            logging.error(f"report for {uid}: {e}")


async def pick_dictation_word(user_id: int):
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT word, translation FROM vocabulary WHERE user_id = $1", user_id
        )
    pool = [(r["word"], r["translation"]) for r in rows if HANGUL_RE.search(r["word"] or "")]
    if not pool:
        pool = DICTATION_POOL
    return random.choice(pool)


async def pick_audio_words(user_id: int) -> list[dict]:
    async with runtime.db_pool.acquire() as conn:
        due = await conn.fetch(
            "SELECT word, translation FROM vocabulary WHERE user_id=$1 AND next_review <= now() "
            "ORDER BY next_review ASC LIMIT $2",
            user_id, AUDIO_WORDS_COUNT
        )
        others = await conn.fetch(
            "SELECT word, translation FROM vocabulary WHERE user_id=$1 AND next_review > now() "
            "ORDER BY random() LIMIT $2",
            user_id, AUDIO_WORDS_COUNT
        )
    return select_audio_words([dict(r) for r in due], [dict(r) for r in others], AUDIO_WORDS_COUNT)
