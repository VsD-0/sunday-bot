"""Сервисный слой (фича 68, фаза 3)."""
import logging
import os
from datetime import UTC, datetime, timedelta

from aiogram.types import (
    FSInputFile,
)

from core import runtime
from core.api_app import api  # noqa: F401
from core.auth import is_admin, require_user  # noqa: F401
from core.bot_app import bot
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
from services import jobs, tts


async def send_audio_repeats_for(user_id: int, slot: str) -> int:
    words = await jobs.pick_audio_words(user_id)
    if not words:
        return 0
    title = "🎧 Утренние аудио-повторы" if slot == "morning" else "🎧 Вечерние аудио-повторы"
    await bot.send_message(
        user_id,
        f"{title}: слушай и повторяй вслух.\nСлов в подборке: {len(words)}"
    )
    for w in words:
        try:
            path = await tts.generate_voice(w["word"])
            await bot.send_voice(
                chat_id=user_id,
                voice=FSInputFile(path),
                caption=f"<b>{w['word']}</b> — {w['translation']}",
                parse_mode="HTML"
            )
            os.remove(path)
        except Exception as e:
            logging.error(f"audio repeat send: {e}")
    return len(words)


async def send_wordday_message(uid: int, wd: dict):
    text = (
        f"🌅 <b>Слово дня: {wd['word']}</b> — {wd['translation']}\n\n"
        f"📜 <b>Этимология:</b> {wd['etymology'] or '—'}\n\n"
        f"🏮 <b>Культурный контекст:</b> {wd['culture'] or '—'}"
    )
    if wd.get("example_kr"):
        text += f"\n\n💬 <b>Пример:</b> {wd['example_kr']}\n{wd['example_ru']}"
    await bot.send_message(uid, text, parse_mode="HTML")
    try:
        path = await tts.generate_voice(wd["word"])
        await bot.send_voice(chat_id=uid, voice=FSInputFile(path))
        os.remove(path)
    except Exception as e:
        logging.error(f"wordday voice: {e}")


async def send_audio_repeats():
    """Проверяется каждый час; шлёт подборку в личный утренний/вечерний час пользователя."""
    now_utc = datetime.now(UTC).replace(tzinfo=None)
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch("SELECT * FROM user_settings WHERE audio_enabled = TRUE")
    for s in rows:
        uid = s["user_id"]
        try:
            local = now_utc + timedelta(hours=s["tz_offset"])
            today = local.date()
            slot = None
            if local.hour == s["audio_morning"] and s["last_audio_morning"] != today:
                slot = "morning"
            elif local.hour == s["audio_evening"] and s["last_audio_evening"] != today:
                slot = "evening"
            if not slot:
                continue
            sent = await send_audio_repeats_for(uid, slot)
            col = "last_audio_morning" if slot == "morning" else "last_audio_evening"
            async with runtime.db_pool.acquire() as conn:
                await conn.execute(
                    f"UPDATE user_settings SET {col}=$1 WHERE user_id=$2", today, uid
                )
            if sent:
                logging.info(f"audio repeats {slot} -> {uid}: {sent} words")
        except Exception as e:
            logging.error(f"audio repeats for {uid}: {e}")


async def send_seasonal_push():
    async with runtime.db_pool.acquire() as conn:
        users = await conn.fetch("SELECT user_id, tz_offset FROM user_settings WHERE wordday_enabled=TRUE")
    for u in users:
        uid = u["user_id"]
        tz = u["tz_offset"] or 3
        day = (datetime.now(UTC) + timedelta(hours=tz)).date()
        hid = holiday_today(day)
        if not hid:
            continue
        h = HOLIDAYS[hid]
        async with runtime.db_pool.acquire() as conn:
            if await conn.fetchval(
                "SELECT 1 FROM season_push WHERE user_id=$1 AND holiday_id=$2 AND year=$3", uid, hid, day.year
            ):
                continue
            await conn.execute(
                "INSERT INTO season_push (user_id, holiday_id, year) VALUES ($1,$2,$3)", uid, hid, day.year)
        kr, ru, lv = h["words"][0]
        try:
            await bot.send_message(
                uid,
                f"{h['emoji']} <b>{h['title']}</b>\n{h['greeting']['kr']} — {h['greeting']['ru']}\n\n"
                f"Слово праздника: <b>{kr}</b> — {ru}\n{h['traditions'][0]}",
                parse_mode="HTML")
            path = await tts.generate_voice(kr)
            await bot.send_voice(uid, voice=FSInputFile(path))
            os.remove(path)
        except Exception as e:
            logging.error(f"season push {uid}: {e}")
