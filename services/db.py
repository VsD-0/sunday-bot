"""Сервисный слой (фича 68, фаза 3)."""
from fastapi import (
    Depends,
)

from core import runtime
from core.api_app import api  # noqa: F401
from core.auth import is_admin, require_user  # noqa: F401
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


@api.get("/api/session/stats")
async def session_stats(user_id: int = Depends(require_user)):
    async with runtime.db_pool.acquire() as conn:
        today = await conn.fetchval(
            "SELECT COALESCE(SUM(seconds),0) FROM sessions WHERE user_id=$1 AND started_at >= date_trunc('day', now() AT TIME ZONE 'UTC')",
            user_id)
        week = await conn.fetchval(
            "SELECT COALESCE(SUM(seconds),0) FROM sessions WHERE user_id=$1 AND started_at >= date_trunc('day', now() AT TIME ZONE 'UTC') - interval '6 days'",
            user_id)
        total = await conn.fetchval(
            "SELECT COALESCE(SUM(seconds),0) FROM sessions WHERE user_id=$1", user_id)
        cnt = await conn.fetchval("SELECT COUNT(*) FROM sessions WHERE user_id=$1", user_id)
    return {
        "today": int(today or 0), "week": int(week or 0), "total": int(total or 0),
        "sessions": int(cnt or 0), "avg": int(round((total or 0) / cnt)) if cnt else 0,
    }
