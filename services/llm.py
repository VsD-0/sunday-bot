"""Сервисный слой (фича 68, фаза 3)."""
import asyncio
import logging

from openai import AsyncOpenAI

from config import settings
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

# Клиент OpenAI/Groq
client = AsyncOpenAI(api_key=settings.groq_api_key, base_url="https://api.groq.com/openai/v1")

# Кэш LLM (хранится в runtime.db_pool, но функции живут здесь)
async def llm_cache_get(key: str) -> str | None:
    async with runtime.db_pool.acquire() as conn:
        row = await conn.fetchrow("SELECT response FROM llm_cache WHERE key=$1", key)
        if row:
            await conn.execute("UPDATE llm_cache SET hits=hits+1 WHERE key=$1", key)
            return row["response"]
    return None

async def llm_cache_set(key: str, value: str):
    async with runtime.db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO llm_cache (key, response, created_at) VALUES ($1,$2,now()) "
            "ON CONFLICT (key) DO UPDATE SET response=$2, hits=0", key, value)
        await conn.execute("DELETE FROM llm_cache WHERE created_at < now() - interval '7 days'")

# Семафоры для параллельных LLM-вызовов
_examples_sem = asyncio.Semaphore(3)
_relations_sem = asyncio.Semaphore(3)

async def transcribe_bytes(data: bytes, filename: str, language: str | None = "ko") -> str:
    try:
        kwargs = {"model": "whisper-large-v3", "file": (filename, data, "audio/webm")}
        if language:
            kwargs["language"] = language
        resp = await client.audio.transcriptions.create(**kwargs)
        return (resp.text or "").strip()
    except Exception as e:
        logging.error(f"stt: {e}")
        return ""
