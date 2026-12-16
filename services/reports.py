"""Сервисный слой (фича 68, фаза 3)."""
from datetime import UTC, datetime, timedelta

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
from services import db


async def compute_report(user_id: int, days: int) -> dict:
    async with runtime.db_pool.acquire() as conn:
        new_words = await conn.fetchval(
            "SELECT COUNT(*) FROM vocabulary WHERE user_id=$1 AND created_at >= now() - make_interval(days => $2)",
            user_id, days)
        mastered = await conn.fetchval(
            "SELECT COUNT(*) FROM vocabulary WHERE user_id=$1 AND interval >= 4", user_id)
        actions = await conn.fetchval(
            "SELECT COALESCE(SUM(actions),0) FROM activity WHERE user_id=$1 AND day >= (now() - make_interval(days => $2))::date",
            user_id, days)
        active_days = await conn.fetchval(
            "SELECT COUNT(*) FROM activity WHERE user_id=$1 AND day >= (now() - make_interval(days => $2))::date AND actions>0",
            user_id, days)
        streak = await db._active_streak(conn, user_id)
        topics = await conn.fetch(
            "SELECT topic, COUNT(*) AS words, COALESCE(SUM(mistakes),0) AS mistakes, "
            "COUNT(*) FILTER (WHERE interval>=4) AS learned "
            "FROM vocabulary WHERE user_id=$1 AND topic IS NOT NULL GROUP BY topic",
            user_id)
        time_seconds = await conn.fetchval(
            "SELECT COALESCE(SUM(seconds),0) FROM sessions WHERE user_id=$1 AND started_at >= now() - make_interval(days => $2)",
            user_id, days)
    weak = sorted(
        topics,
        key=lambda t: (t["mistakes"], t["words"] - t["learned"]),
        reverse=True
    )[:2]
    weak = [w for w in weak if w["mistakes"] > 0 or w["learned"] < w["words"]]
    return {
        "days": days,
        "new_words": new_words or 0,
        "mastered": mastered or 0,
        "actions": actions or 0,
        "active_days": active_days or 0,
        "avg_per_day": round((actions or 0) / active_days, 1) if active_days else 0,
        "streak": streak,
        "weak": [
            {"topic": w["topic"], "words": w["words"], "learned": w["learned"], "mistakes": w["mistakes"]}
            for w in weak
        ],
        "time_seconds": int(time_seconds or 0),
    }


def build_report_text(rep: dict, label: str) -> str:
    end = datetime.now(UTC).replace(tzinfo=None)
    start = end - timedelta(days=rep["days"])
    lines = [
        f"📊 <b>{label}</b> ({start:%d.%m} – {end:%d.%m})",
        f"📚 Новых слов: <b>{rep['new_words']}</b>",
        f"✅ Выучено всего (interval≥4): <b>{rep['mastered']}</b>",
        f"🔁 Действий и повторений: <b>{rep['actions']}</b>",
        f"⏱ Время занятий: <b>{fmt_duration(rep.get('time_seconds', 0))}</b>",
        f"🔥 Стрик: <b>{rep['streak']}</b> дн. · дней активности: {rep['active_days']} · "
        f"в среднем {rep['avg_per_day']} действий/день",
    ]
    if rep["weak"]:
        lines.append("🧱 <b>Слабые темы:</b>")
        for w in rep["weak"]:
            t = TOPICS.get(w["topic"])
            name = f"{t['emoji']} {t['label']}" if t else w["topic"]
            lines.append(f"   • {name} — ошибок: {w['mistakes']}, выучено {w['learned']}/{w['words']}")
    else:
        lines.append("🧱 Слабых тем нет — ровный прогресс!")
    lines.append("💡 Короткие ежедневные сессии дают лучший результат — продолжай!")
    return "\n".join(lines)


async def forecast_line(user_id: int) -> str:
    mastered, _ = await db.snapshot_today(user_id)
    pace, _w, _s = await db.mastered_pace(user_id)
    async with runtime.db_pool.acquire() as conn:
        goal = await conn.fetchval("SELECT goal_words FROM user_settings WHERE user_id=$1", user_id) or 500
    if mastered >= goal:
        return f"🎯 Цель {goal} слов уже достигнута ({mastered})! 🎉"
    days = forecast_days(mastered, goal, pace)
    if days is None:
        return f"🎯 Цель: {goal} слов, сейчас {mastered}. Темп пока нулевой — прогноз появится после занятий."
    if days > 1825:
        return (
            f"🎯 Цель {goal} слов (сейчас {mastered}). При темпе {pace:.2f}/день это десятилетия. "
            f"Чтобы уложиться за год, нужно ~{(goal - mastered) / 365:.1f} слов/день; "
            f"за полгода ~{(goal - mastered) / 180:.1f} слов/день."
        )
    eta = datetime.now(UTC).date() + timedelta(days=days)
    return (
        f"🎯 При текущем темпе ({pace:.2f} слов/день) вы освоите {goal} слов "
        f"через {days} дн. (~{eta:%d.%m.%Y})."
    )


async def build_leaderboard_text(circle_id: int, uid: int, period: str = "week") -> str:
    async with runtime.db_pool.acquire() as conn:
        row = await conn.fetchrow("SELECT title FROM friend_circles WHERE id=$1", circle_id)
        ids = [r["user_id"] for r in await conn.fetch(
            "SELECT user_id FROM circle_members WHERE circle_id=$1", circle_id)]
    entries = []
    for m in ids:
        async with runtime.db_pool.acquire() as conn:
            name = await conn.fetchval("SELECT display_name FROM user_settings WHERE user_id=$1", m)
            vr = await conn.fetchrow(
                "SELECT COUNT(*) w, COUNT(*) FILTER (WHERE interval>=4) l FROM vocabulary WHERE user_id=$1", m)
            week = await conn.fetchval(
                "SELECT COALESCE(SUM(actions),0) FROM activity WHERE user_id=$1 AND day >= (now() AT TIME ZONE 'UTC')::date - 6", m)
            total = await conn.fetchval("SELECT COALESCE(SUM(actions),0) FROM activity WHERE user_id=$1", m)
            ach = await conn.fetchval("SELECT COUNT(*) FROM achievements WHERE user_id=$1", m)
            perf = await conn.fetchval(
                "SELECT COALESCE(perfect_rounds,0) FROM dictation_stats WHERE user_id=$1", m)
        entries.append({
            "uid": m, "name": name or f"Игрок {m % 1000}", "week": week or 0,
            "xp": compute_xp(vr["l"], total or 0, ach or 0, perf or 0),
        })
    entries.sort(key=lambda e: e["week"] if period == "week" else e["xp"], reverse=True)
    lines = [f"🏅 <b>{row['title']}</b> · {'неделя' if period == 'week' else 'всё время'}:"]
    for i, e in enumerate(entries, 1):
        mark = " ← ты" if e["uid"] == uid else ""
        lines.append(f"{i}. {e['name']} — {e['week'] if period == 'week' else e['xp']}{mark}")
    return "\n".join(lines)
