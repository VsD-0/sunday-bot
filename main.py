"""
Корейский репетитор — Telegram бот с Mini App
Архитектура:
- Бэкенд: FastAPI + aiogram
- База данных: Supabase PostgreSQL (asyncpg)
- LLM: Groq API (openai/gpt-oss-120b)
- TTS: edge_tts (ko-KR-SunHiNeural)
- Распознавание речи: Groq Whisper API
- Хостинг: Render.com
- Фронтенд: GitHub Pages (Mini App)
"""

import asyncio
import csv
import hashlib
import hmac
import io
import json
import logging
import os
import random
import re
import tempfile
import time
import unicodedata
import uuid
from datetime import UTC, date, datetime, timedelta
from urllib.parse import parse_qsl

import asyncpg
import edge_tts
import uvicorn
from aiogram import Bot, Dispatcher, F, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    WebAppInfo,
)
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse
from openai import AsyncOpenAI
from starlette.background import BackgroundTask

load_dotenv()
logging.basicConfig(level=logging.INFO)

# ============================================
# 1. КОНФИГУРАЦИЯ
# ============================================
BOT_TOKEN = os.getenv("BOT_TOKEN")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
MODEL_NAME = "openai/gpt-oss-120b"
MINI_APP_URL = os.getenv("MINI_APP_URL", "")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
scheduler = AsyncIOScheduler()

# ============================================
# 2. FASTAPI (Mini App)
# ============================================
api = FastAPI()
api.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

api.add_middleware(GZipMiddleware, minimum_size=500)

APP_VERSION = os.getenv("APP_VERSION", "1.0.0")
RENDER_COMMIT = os.getenv("RENDER_GIT_COMMIT", "local")
STARTED_AT = datetime.now().isoformat()

@api.get("/api/version")
async def get_version():
    """Показывает, какой коммит реально задеплоен (Render подставляет RENDER_GIT_COMMIT сам)."""
    return {
        "version": APP_VERSION,
        "commit": RENDER_COMMIT[:7],
        "started_at": STARTED_AT,
    }

# Глобальный пул подключений к Supabase
db_pool = None

CHALLENGE_GOAL = 3
CHALLENGE_POINTS_PER_TASK = 10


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


async def user_local_day(conn, user_id: int) -> date:
    """Локальная дата пользователя по его tz_offset — одна и та же для API и напоминаний."""
    row = await conn.fetchrow(
        "SELECT tz_offset FROM user_settings WHERE user_id = $1", user_id
    )
    offset = row["tz_offset"] if row else 3
    return (datetime.now(UTC) + timedelta(hours=offset)).date()

async def init_db():
    """Пул подключений к Supabase + миграция user_id в BIGINT + настройки.

    statement_cache_size=0 обязателен: Supabase pooler в transaction-режиме
    (порт 6543) не поддерживает prepared statements, иначе
    DuplicatePreparedStatementError при старте.
    """
    global db_pool
    database_url = os.getenv("DATABASE_URL")
    sep = "&" if "?" in database_url else "?"
    db_pool = await asyncpg.create_pool(
        database_url + sep + "sslmode=require",
        min_size=2,
        max_size=10,
        timeout=30,
        command_timeout=60,
        statement_cache_size=0,
        server_settings={'jit': 'off'}
    )
    async with db_pool.acquire() as conn:
        # Telegram ID больше int32: переводим все user_id в BIGINT (идемпотентно)
        legacy = await conn.fetch("""
            SELECT table_name FROM information_schema.columns
            WHERE table_schema = 'public'
              AND column_name = 'user_id'
              AND table_name IN ('vocabulary', 'history', 'user_settings')
              AND data_type <> 'bigint'
        """)
        for r in legacy:
            await conn.execute(
                f'ALTER TABLE {r["table_name"]} ALTER COLUMN user_id TYPE BIGINT'
            )
            logging.info(f'user_id → BIGINT в {r["table_name"]}')

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS user_settings (
                user_id BIGINT PRIMARY KEY,
                reminders_enabled BOOLEAN NOT NULL DEFAULT TRUE,
                reminder_hour INTEGER NOT NULL DEFAULT 19,
                tz_offset INTEGER NOT NULL DEFAULT 3,
                last_notified DATE
            )
        """)
        await conn.execute("""
                INSERT INTO user_settings (user_id)
                SELECT DISTINCT user_id FROM vocabulary
                ON CONFLICT (user_id) DO NOTHING
            """)
        await conn.execute("""
                CREATE TABLE IF NOT EXISTS user_challenge (
                    user_id BIGINT NOT NULL,
                    day DATE NOT NULL,
                    completed INTEGER NOT NULL DEFAULT 0,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (user_id, day)
                )
            """)
    logging.info("Подключение к Supabase установлено.")

# --- Авторизация Mini App (initData HMAC + сессионные токены) ---
INIT_DATA_TTL = 86400          # initData живёт сутки
SESSION_TTL = 30 * 86400       # сессия браузера/PWA — 30 дней


def _init_data_secret() -> bytes:
    return hmac.new(b"WebAppData", (BOT_TOKEN or "").encode(), hashlib.sha256).digest()


def _session_secret() -> bytes:
    return hmac.new(b"SundaySession", (BOT_TOKEN or "").encode(), hashlib.sha256).digest()


def validate_init_data(init_data: str) -> dict:
    """Официальная проверка подписи Telegram WebApp initData."""
    if not init_data:
        raise ValueError("empty initData")
    params = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = params.pop("hash", None)
    if not received_hash:
        raise ValueError("no hash")
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
    computed = hmac.new(_init_data_secret(), data_check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(computed, received_hash):
        raise ValueError("bad signature")
    auth_date = int(params.get("auth_date", 0))
    if abs(time.time() - auth_date) > INIT_DATA_TTL:
        raise ValueError("expired")
    user = json.loads(params.get("user", "{}"))
    uid = int(user.get("id", 0))
    if not uid:
        raise ValueError("no user")
    return {"user_id": uid, "auth_date": auth_date}


def make_session_token(user_id: int) -> tuple[str, int]:
    exp = int(time.time()) + SESSION_TTL
    payload = f"{user_id}.{exp}"
    sig = hmac.new(_session_secret(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}", exp


def verify_session_token(token: str) -> int | None:
    try:
        uid_s, exp_s, sig = token.split(".")
        payload = f"{uid_s}.{exp_s}"
        good = hmac.new(_session_secret(), payload.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(good, sig):
            return None
        if int(exp_s) < time.time():
            return None
        return int(uid_s)
    except Exception:
        return None


async def require_user(request: Request, user_id: int | None = Query(None)) -> int:
    """Личность только из initData или сессии; query user_id лишь сверяется."""
    uid = None
    init_data = request.headers.get("X-Telegram-Init-Data")
    if init_data:
        try:
            uid = validate_init_data(init_data)["user_id"]
        except ValueError as e:
            raise HTTPException(status_code=401, detail=f"invalid initData: {e}")
    if uid is None:
        auth = request.headers.get("Authorization", "")
        token = auth[7:] if auth.startswith("Bearer ") else request.headers.get("X-Session-Token")
        if token:
            uid = verify_session_token(token)
            if uid is None:
                raise HTTPException(status_code=401, detail="invalid or expired session")
    if uid is None:
        raise HTTPException(status_code=401, detail="auth_required")
    if user_id is not None and user_id != uid:
        raise HTTPException(status_code=403, detail="user_id mismatch")
    return uid


@api.post("/api/auth")
async def auth_telegram(data: dict):
    """Обмен проверенного initData на сессионный токен для браузера/PWA."""
    try:
        info = validate_init_data(data.get("init_data") or "")
    except ValueError as e:
        raise HTTPException(status_code=401, detail=f"invalid initData: {e}")
    token, exp = make_session_token(info["user_id"])
    return {"token": token, "user_id": info["user_id"], "expires_at": exp}

# --- Health Check ---
@api.get("/health")
async def health_check(response: Response):
    db_ok = False
    try:
        async with db_pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
        db_ok = True
    except Exception:
        db_ok = False
    if not db_ok:
        response.status_code = 503
    return {"status": "ok" if db_ok else "degraded", "db": db_ok, "time": datetime.now().isoformat()}


# --- TTS (озвучка) ---
@api.get("/api/tts")
async def text_to_speech(text: str = Query(...)):
    """Генерирует аудио для корейского текста."""
    with tempfile.NamedTemporaryFile(delete=False, suffix='.mp3') as tmp:
        tmp_path = tmp.name
    try:
        communicate = edge_tts.Communicate(text, "ko-KR-SunHiNeural", rate="-20%")
        await communicate.save(tmp_path)
    except Exception as e:
        logging.error(f"TTS error: {e}")
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise HTTPException(status_code=500, detail="Ошибка генерации аудио") from e
    return FileResponse(
        tmp_path,
        media_type="audio/mpeg",
        filename="tts.mp3",
        background=BackgroundTask(os.remove, tmp_path),
    )


# --- Словарь ---
@api.get("/api/vocabulary")
async def get_vocabulary(user_id: int = Depends(require_user)):
    """Возвращает последние 20 слов пользователя."""
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT word, translation, next_review FROM vocabulary WHERE user_id = $1 ORDER BY id DESC LIMIT 20",
            user_id
        )
        return [
            {"word": r["word"], "translation": r["translation"], "next_review": str(r["next_review"])}
            for r in rows
        ]


# --- Карточки (для Mini App) ---
@api.get("/api/due-words")
async def get_due_words_api(user_id: int = Depends(require_user)):
    """Возвращает слова для повторения (next_review <= now())."""
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, word, translation, interval, next_review FROM vocabulary WHERE user_id = $1 AND next_review <= now() ORDER BY next_review ASC LIMIT 20",
            user_id
        )
        return [
            {
                "id": r["id"],
                "word": r["word"],
                "translation": r["translation"],
                "interval": r["interval"],
                "next_review": str(r["next_review"])
            }
            for r in rows
        ]


@api.post("/api/update-srs")
async def update_srs_api(data: dict, identity: int = Depends(require_user)):
    """Обновляет интервал повторения после ответа на карточке."""
    user_id = identity
    word_id = data.get("word_id")
    is_correct = data.get("is_correct")

    if not all([user_id, word_id, is_correct is not None]):
        raise HTTPException(status_code=400, detail="Missing parameters")

    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT interval FROM vocabulary WHERE id = $1 AND user_id = $2",
            word_id, user_id
        )
        if not row:
            raise HTTPException(status_code=404, detail="Word not found")

        current_interval = row["interval"] or 1
        new_interval = min(current_interval * 2, 30) if is_correct else 1
        next_review = datetime.now() + timedelta(days=new_interval)

        await conn.execute(
            "UPDATE vocabulary SET interval = $1, next_review = $2 WHERE id = $3 AND user_id = $4",
            new_interval, next_review, word_id, user_id
        )

        return {"success": True, "new_interval": new_interval}


# --- Статистика ---
@api.get("/api/stats")
async def get_stats(user_id: int = Depends(require_user)):
    """Возвращает статистику обучения."""
    async with db_pool.acquire() as conn:
        total = await conn.fetchval("SELECT COUNT(*) FROM vocabulary WHERE user_id = $1", user_id) or 0
        due = await conn.fetchval("SELECT COUNT(*) FROM vocabulary WHERE user_id = $1 AND next_review <= now()",
                                  user_id) or 0

        # Streak
        activity = await conn.fetch(
            "SELECT DISTINCT DATE(created_at) as day FROM vocabulary WHERE user_id = $1 ORDER BY day DESC LIMIT 60",
            user_id
        )
        today = date.today()
        streak = 0
        if activity:
            last_day = activity[0]['day']
            if last_day == today or last_day == today - timedelta(days=1):
                streak = 1
                for i in range(1, len(activity)):
                    expected = last_day - timedelta(days=i)
                    if activity[i]['day'] == expected:
                        streak += 1
                    else:
                        break

        # Прогресс за неделю
        week_data = await conn.fetch(
            "SELECT DATE(created_at) as day, COUNT(*) as count FROM vocabulary WHERE user_id = $1 AND created_at >= now() - INTERVAL '7 days' GROUP BY DATE(created_at) ORDER BY day",
            user_id
        )
        weekly = []
        for i in range(6, -1, -1):
            day = today - timedelta(days=i)
            count = next((r['count'] for r in week_data if r['day'] == day), 0)
            weekly.append({'day': day.strftime('%d.%m'), 'count': count})

        return {"total": total, "due_today": due, "streak": streak, "weekly": weekly}


# --- Челлендж (серверный прогресс) ---
@api.get("/api/challenge")
async def get_challenge(user_id: int = Depends(require_user)):
    """Текущий прогресс челленджа за локальный день пользователя."""
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO user_settings (user_id) VALUES ($1) ON CONFLICT (user_id) DO NOTHING",
            user_id
        )
        day = await user_local_day(conn, user_id)
        row = await conn.fetchrow(
            "SELECT completed FROM user_challenge WHERE user_id = $1 AND day = $2",
            user_id, day
        )
        return challenge_payload(row["completed"] if row else 0, day)


@api.post("/api/challenge/complete")
async def complete_challenge(data: dict, identity: int = Depends(require_user)):
    """+1 задание за сегодня; счётчик ограничен целью, повторные клики не ломают прогресс."""
    user_id = identity
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO user_settings (user_id) VALUES ($1) ON CONFLICT (user_id) DO NOTHING",
            user_id
        )
        day = await user_local_day(conn, user_id)
        row = await conn.fetchrow(
            """INSERT INTO user_challenge (user_id, day, completed)
               VALUES ($1, $2, 1)
               ON CONFLICT (user_id, day)
               DO UPDATE SET completed = LEAST(user_challenge.completed + 1, $3),
                             updated_at = now()
               RETURNING completed""",
            user_id, day, CHALLENGE_GOAL
        )
        return challenge_payload(row["completed"], day)

# --- Экспорт / импорт словаря ---
EXPORT_COLUMNS = ["word", "translation", "interval", "next_review", "created_at"]
IMPORT_MAX_WORDS = 2000


def _parse_import_word(item: dict) -> dict | None:
    """Нормализует одну запись импорта; None = брак (пустое слово/перевод)."""
    word = str(item.get("word") or "").strip()
    translation = str(item.get("translation") or "").strip()
    if not word or not translation:
        return None
    try:
        interval = max(1, min(30, int(item.get("interval") or 1)))
    except (TypeError, ValueError):
        interval = 1
    next_review = datetime.now() + timedelta(days=interval)
    raw_nr = item.get("next_review")
    if raw_nr:
        try:
            next_review = datetime.fromisoformat(str(raw_nr).replace("Z", "+00:00")).replace(tzinfo=None)
        except ValueError:
            pass
    return {
        "word": word[:200],
        "translation": translation[:200],
        "interval": interval,
        "next_review": next_review,
    }


@api.get("/api/export")
async def export_vocabulary(user_id: int = Depends(require_user), format: str = Query("json")):
    """Полная выгрузка словаря пользователя файлом (CSV или JSON)."""
    if format not in ("csv", "json"):
        raise HTTPException(status_code=400, detail="format must be csv or json")
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT word, translation, interval, next_review, created_at "
            "FROM vocabulary WHERE user_id = $1 ORDER BY id",
            user_id
        )
    stamp = date.today().isoformat()
    if format == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(EXPORT_COLUMNS)
        for r in rows:
            writer.writerow([
                r["word"], r["translation"], r["interval"],
                r["next_review"].isoformat() if r["next_review"] else "",
                r["created_at"].isoformat() if r["created_at"] else "",
            ])
        content, media, ext = buf.getvalue(), "text/csv; charset=utf-8", "csv"
    else:
        content = json.dumps([
            {
                "word": r["word"],
                "translation": r["translation"],
                "interval": r["interval"],
                "next_review": r["next_review"].isoformat() if r["next_review"] else None,
                "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            }
            for r in rows
        ], ensure_ascii=False, indent=2)
        media, ext = "application/json; charset=utf-8", "json"
    return Response(
        content=content,
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="sunday_vocab_{user_id}_{stamp}.{ext}"'},
    )


@api.post("/api/import")
async def import_vocabulary(data: dict, identity: int = Depends(require_user)):
    """Пакетный импорт: merge = upsert по слову, replace = полная замена словаря пользователя."""
    user_id = identity
    words = data.get("words")
    mode = data.get("mode", "merge")
    if not isinstance(words, list):
        raise HTTPException(status_code=400, detail="Missing words")
    if mode not in ("merge", "replace"):
        raise HTTPException(status_code=400, detail="mode must be merge or replace")
    if len(words) > IMPORT_MAX_WORDS:
        raise HTTPException(status_code=400, detail=f"Too many words (max {IMPORT_MAX_WORDS})")

    parsed, seen, skipped = [], set(), 0
    for item in words:
        if not isinstance(item, dict):
            skipped += 1
            continue
        p = _parse_import_word(item)
        if not p or p["word"] in seen:
            skipped += 1
            continue
        seen.add(p["word"])
        parsed.append(p)

    async with db_pool.acquire() as conn:
        async with conn.transaction():
            if mode == "replace":
                await conn.execute("DELETE FROM vocabulary WHERE user_id = $1", user_id)
            await conn.executemany(
                """INSERT INTO vocabulary (user_id, word, translation, interval, next_review)
                   VALUES ($1, $2, $3, $4, $5)
                   ON CONFLICT (user_id, word)
                   DO UPDATE SET translation = EXCLUDED.translation,
                                 interval = EXCLUDED.interval,
                                 next_review = EXCLUDED.next_review""",
                [(user_id, p["word"], p["translation"], p["interval"], p["next_review"]) for p in parsed]
            )
    return {"imported": len(parsed), "skipped": skipped, "mode": mode}

# --- Диктант (Mini App) ---
@api.get("/api/dictation/next")
async def dictation_next(user_id: int = Depends(require_user)):
    _prune_rounds()
    word, translation = await pick_dictation_word(user_id)
    rid = uuid.uuid4().hex
    DICTATION_ROUNDS[rid] = {"user_id": user_id, "word": word, "translation": translation, "ts": time.time()}
    return {"round_id": rid, "syllables": len(normalize_hangul(word)), "translation": translation}


@api.get("/api/dictation/audio")
async def dictation_audio(round_id: str = Query(...), user_id: int = Depends(require_user)):
    r = DICTATION_ROUNDS.get(round_id)
    if not r or r["user_id"] != user_id:
        raise HTTPException(status_code=404, detail="round not found")
    path = await generate_voice(r["word"])
    return FileResponse(path, media_type="audio/mpeg", filename="dictation.mp3",
                        background=BackgroundTask(os.remove, path))


@api.post("/api/dictation/check")
async def dictation_check(data: dict, user_id: int = Depends(require_user)):
    r = DICTATION_ROUNDS.get(data.get("round_id"))
    if not r or r["user_id"] != user_id:
        raise HTTPException(status_code=404, detail="round not found")
    given = normalize_hangul(data.get("answer") or "")
    target = normalize_hangul(r["word"])
    return {"correct": bool(given) and given == target, "target": r["word"], "translation": r["translation"]}

# ============================================
# 3. GROQ API (LLM)
# ============================================
client = AsyncOpenAI(
    base_url='https://api.groq.com/openai/v1',
    api_key=GROQ_API_KEY
)

SYSTEM_PROMPT = (
    "Ты — ИИ-репетитор корейского для русскоязычного новичка. Пиши объяснения ТОЛЬКО НА РУССКОМ. "
    "Корейские слова пиши хангылем (слоги 가-힣 и буквы алфавита ㄱ, ㄴ, ㄷ...), "
    "в скобках давай произношение кириллицей и перевод. "
    "Если ученик ошибся — мягко исправь. Будь краток. "
    "НИКОГДА не используй теги и разметку вроде [TTS] — пиши обычным текстом, оформление бот добавит сам. "
    "Если просят алфавит хангыль — перечисли согласные: ㄱ ㄴ ㄷ ㄹ ㅁ ㅂ ㅅ ㅇ ㅈ ㅊ ㅋ ㅌ ㅍ ㅎ "
    "и гласные: ㅏ ㅑ ㅓ ㅕ ㅗ ㅛ ㅜ ㅠ ㅡ ㅣ. "
    "КРИТИЧЕСКОЕ ПРАВИЛО: если система сообщает, что распознанный текст СОВПАДАЕТ с целевым словом, "
    "ты НЕ ИМЕЕШЬ ПРАВА писать 'почти' — хвали ученика и давай следующее слово."
)

# ============================================
# 4. УТИЛИТЫ ДЛЯ ОБРАБОТКИ ТЕКСТА
# ============================================
HANGUL = '가-힣㄰-㆏'
HANGUL_RE = re.compile(f'[{HANGUL}]+')


def strip_tts_garbage(text: str) -> str:
    """Вырезаем теги [TTS] и мусор вида [TT5a]."""
    text = re.sub(r'\[/?TTS\]', '', text, flags=re.I)
    text = re.sub(r'\[[A-Za-z0-9/]{1,12}\]', '', text)
    text = re.sub(r'\bttss?\b', '', text, flags=re.I)
    text = re.sub(r'\s*/\s*(?=\s|$)', '', text)
    return text


def extract_voice(text: str) -> str:
    """Извлекает слово для озвучки."""
    m = re.findall(r'\[TTS\](.*?)\[/TTS\]', text, flags=re.I)
    if m:
        return m[-1].strip()
    cleaned = strip_tts_garbage(text)
    m = re.search(rf'(?:слово|повтори)[^{HANGUL}]*?([{HANGUL}]+)', cleaned, re.I)
    if m:
        return m.group(1)
    runs = HANGUL_RE.findall(cleaned)
    if len(runs) > 4:
        return ''
    return runs[-1] if runs else ''


def strip_model_tags(text: str) -> str:
    """Удаляет HTML-теги, которые модель вставила сама."""
    return re.sub(r'</?[a-zA-Z][^>]*>', '', text)


def to_html(text: str) -> str:
    """Форматирует текст для Telegram (выделяет хангыль жирным)."""
    text = strip_model_tags(text)
    text = text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
    text = HANGUL_RE.sub(lambda m: f'<b>{m.group(0)}</b>', text)
    text = re.sub(r'[ \t]+\n', '\n', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()

# ============================================
# 4b. ДИКТАНТ
# ============================================
DICTATION_POOL = [
    ("가족", "семья"), ("물", "вода"), ("밥", "рис/еда"), ("집", "дом"),
    ("사랑", "любовь"), ("친구", "друг"), ("학교", "школа"), ("사과", "яблоко"),
    ("우유", "молоко"), ("빵", "хлеб"), ("차", "чай"), ("커피", "кофе"),
    ("고양이", "кошка"), ("개", "собака"), ("책", "книга"), ("영화", "фильм"),
    ("음악", "музыка"), ("날씨", "погода"), ("비", "дождь"), ("눈", "снег"),
    ("바다", "море"), ("산", "гора"), ("길", "дорога"), ("문", "дверь"),
    ("손", "рука"), ("발", "нога"), ("머리", "голова"), ("마음", "сердце/душа"),
    ("행복", "счастье"), ("감사", "благодарность"),
]
MENU_LABELS = {
    "📖 Перевод слова", "🗣 Объясни грамматику", "💬 Режим диалога",
    "🎲 Случайное слово", "📚 Мои слова", "🔄 Повторить слова",
    "🔔 Напоминания", "📱 Приложение",
}
DICTATION_ROUNDS: dict = {}


def normalize_hangul(s: str) -> str:
    """NFC (собирает jamo в слоги) + удаление пробелов и пунктуации для точного сравнения."""
    s = unicodedata.normalize("NFC", s or "")
    return "".join(ch for ch in s if not ch.isspace() and ch not in ".,;:!?-—–_'\"()[]{}")


def _prune_rounds():
    cutoff = time.time() - 3600
    for k in [k for k, v in DICTATION_ROUNDS.items() if v["ts"] < cutoff]:
        DICTATION_ROUNDS.pop(k, None)


async def pick_dictation_word(user_id: int):
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT word, translation FROM vocabulary WHERE user_id = $1", user_id
        )
    pool = [(r["word"], r["translation"]) for r in rows if HANGUL_RE.search(r["word"] or "")]
    if not pool:
        pool = DICTATION_POOL
    return random.choice(pool)

# ============================================
# 5. РАБОТА С БАЗОЙ ДАННЫХ (Supabase)
# ============================================
async def save_message(user_id: int, role: str, content: str):
    """Сохраняет сообщение в историю."""
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO history (user_id, role, content) VALUES ($1, $2, $3)",
            user_id, role, content
        )


async def get_history_messages(user_id: int, limit: int = 10) -> list:
    """Получает последние сообщения из истории."""
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT role, content FROM history WHERE user_id = $1 ORDER BY id DESC LIMIT $2",
            user_id, limit
        )
        rows.reverse()
        return [{"role": r["role"], "content": r["content"]} for r in rows]


async def save_word(user_id: int, word: str, translation: str):
    """Сохраняет новое слово в словарь."""
    next_review = datetime.now() + timedelta(days=1)
    async with db_pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO vocabulary (user_id, word, translation, interval, next_review)
               VALUES ($1, $2, $3, $4, $5)
               ON CONFLICT (user_id, word) DO NOTHING""",
            user_id, word.strip(), translation.strip(), 1, next_review
        )


async def get_due_words(user_id: int):
    """Получает слова для повторения (для бота)."""
    now = datetime.now()
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, word, translation, interval FROM vocabulary WHERE user_id = $1 AND next_review <= $2",
            user_id, now
        )
        return [(r["id"], r["word"], r["translation"], r["interval"]) for r in rows]


async def update_srs(user_id: int, word_id: int, current_interval: int, is_correct: bool):
    """Обновляет интервал повторения (для бота)."""
    new_interval = current_interval * 2 if is_correct else 1
    next_review = datetime.now() + timedelta(days=new_interval)
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE vocabulary SET interval = $1, next_review = $2 WHERE id = $3 AND user_id = $4",
            new_interval, next_review, word_id, user_id
        )


# ============================================
# 6. ГЕНЕРАЦИЯ ГОЛОСА
# ============================================
async def generate_voice(text: str) -> str:
    """Генерирует аудиофайл через edge_tts."""
    voice = "ko-KR-SunHiNeural"
    filename = f"voice_{uuid.uuid4().hex}.mp3"
    communicate = edge_tts.Communicate(text, voice, rate="-20%")
    await communicate.save(filename)
    return filename


# ============================================
# 7. ОБРАБОТКА СООБЩЕНИЙ (LLM)
# ============================================
async def process_and_reply(message: types.Message, user_id: int, prompt_text: str, is_translation: bool = False,
                            word_to_save: str | None = None):
    """Отправляет запрос к LLM и обрабатывает ответ."""
    await message.bot.send_chat_action(chat_id=message.chat.id, action="typing")
    try:
        history = await get_history_messages(user_id, limit=6)

        for attempt in range(2):
            messages = [{"role": "system", "content": SYSTEM_PROMPT}]
            messages.extend(history)
            messages.append({"role": "user", "content": prompt_text})

            response = await client.chat.completions.create(
                model=MODEL_NAME,
                messages=messages,
                temperature=0.6,
                max_tokens=800,
                presence_penalty=0.3,
                frequency_penalty=0.3
            )
            response_text = response.choices[0].message.content or ""

            if re.search(r'скажи слово|повтори', response_text, re.I) and not HANGUL_RE.search(response_text):
                logging.warning(f"Попытка {attempt + 1}: нет хангыля. Перегенерация...")
                prompt_text = ("ОШИБКА. Ты не написал корейское слово хангылем! "
                               "Дай новое слово хангылем, произношение кириллицей и перевод.")
                continue
            break

        voice_text = extract_voice(response_text)
        cleaned = strip_tts_garbage(response_text)
        cleaned = strip_model_tags(cleaned)
        cleaned = cleaned.replace("*", "").replace("`", "")

        await save_message(user_id, "user", prompt_text)
        await save_message(user_id, "assistant", cleaned)

        if is_translation and word_to_save:
            first = cleaned.split('\n')[0].strip().rstrip('.,;:!?-')
            m = re.search(r'[가-힣]+', first)
            korean = m.group(0) if m else word_to_save
            parts = re.split(r'\s*[—–-]\s*', first, maxsplit=1)
            translation = parts[1].strip() if len(parts) > 1 else first
            await save_word(user_id, korean, translation[:100])

        try:
            await message.answer(to_html(cleaned), parse_mode="HTML")
        except TelegramBadRequest:
            await message.answer(cleaned)

        if voice_text:
            await message.bot.send_chat_action(chat_id=message.chat.id, action="record_voice")
            audio_file = await generate_voice(voice_text)
            await message.answer_voice(voice=FSInputFile(audio_file))
            os.remove(audio_file)

    except Exception as e:
        logging.error(f"Ошибка LLM: {e}")
        await message.answer("Извини, что-то пошло не так. Попробуй ещё раз через пару секунд.")


# ============================================
# 8. FSM STATES
# ============================================
class BotStates(StatesGroup):
    waiting_for_translation = State()
    waiting_for_quiz_answer = State()
    waiting_for_dictation = State()


# ============================================
# 9. КЛАВИАТУРА
# ============================================
def get_main_keyboard():
    rows = [
        [KeyboardButton(text="📖 Перевод слова"), KeyboardButton(text="🗣 Объясни грамматику")],
        [KeyboardButton(text="💬 Режим диалога"), KeyboardButton(text="🎲 Случайное слово")],
        [KeyboardButton(text="📚 Мои слова"), KeyboardButton(text="🔄 Повторить слова")],
        [KeyboardButton(text="✍️ Диктант"), KeyboardButton(text="🔔 Напоминания")],
    ]
    if MINI_APP_URL:
        rows.append([KeyboardButton(text="📱 Приложение", web_app=WebAppInfo(url=MINI_APP_URL))])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


# ============================================
# 10. ОБРАБОТЧИКИ КОМАНД И КНОПОК
# ============================================
@dp.message(CommandStart())
async def command_start_handler(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await get_settings(message.from_user.id)
    await message.answer(
        f"Привет, {message.from_user.full_name}! 👋\n"
        "Я понимаю твою речь 🎤, веду словарь 📚 и напоминаю о повторении 🔔\n"
        "Настрой время напоминаний кнопкой «🔔 Напоминания».",
        parse_mode="HTML",
        reply_markup=get_main_keyboard()
    )


@dp.message(lambda msg: msg.text == "📖 Перевод слова")
async def start_translation(message: types.Message, state: FSMContext):
    await state.set_state(BotStates.waiting_for_translation)
    await message.answer("Напишите слово (на русском или корейском), которое хотите перевести.")


@dp.message(StateFilter(BotStates.waiting_for_translation))
async def translate_word_handler(message: types.Message, state: FSMContext) -> None:
    user_text = message.text
    await state.clear()

    prompt = (
        f"Ученик попросил перевести слово: '{user_text}'. "
        f"В ПЕРВОЙ СТРОКЕ напиши ТОЛЬКО формат: корейское_слово — перевод. "
        f"Например: 가족 — семья. Никаких транскрипций в первой строке. "
        f"Со второй строки дай развёрнутое объяснение и пример."
    )

    await process_and_reply(message, message.from_user.id, prompt, is_translation=True, word_to_save=user_text)


@dp.message(lambda msg: msg.text == "📚 Мои слова")
async def my_words_handler(message: types.Message):
    user_id = message.from_user.id
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT word, translation, next_review FROM vocabulary WHERE user_id = $1 ORDER BY id DESC LIMIT 15",
            user_id
        )
    if not rows:
        await message.answer("Твой словарь пока пуст.")
    else:
        text = "📚 <b>Твои слова:</b>\n\n"
        for r in rows:
            text += f"• <b>{r['word']}</b> — {r['translation'][:30]}... (след. повтор: {str(r['next_review'])[:10]})\n"
        await message.answer(text, parse_mode="HTML")


@dp.message(lambda msg: msg.text == "🔄 Повторить слова")
async def start_quiz(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer("Запускаю карточки...")
    await send_next_quiz(message, message.from_user.id)


async def send_next_quiz(message: types.Message, user_id: int):
    due_words = await get_due_words(user_id)
    if not due_words:
        await message.answer("🎉 На сегодня всё! Все слова повторены.", reply_markup=get_main_keyboard())
        return
    word_id, word, translation, interval = due_words[0]
    await message.answer(f"Переведи на русский:\n\n👉 <b>{word}</b>", parse_mode="HTML")
    await dp.storage.set_state(chat_id=message.chat.id, user_id=user_id, state=BotStates.waiting_for_quiz_answer)
    await dp.storage.update_data(chat_id=message.chat.id, user_id=user_id,
                                 data={'word_id': word_id, 'translation': translation, 'interval': interval})


@dp.message(StateFilter(BotStates.waiting_for_quiz_answer))
async def quiz_answer_handler(message: types.Message, state: FSMContext):
    user_answer = message.text.lower().strip()
    data = await state.get_data()

    if not data or 'translation' not in data:
        await state.clear()
        await message.answer("Сессия карточек устарела. Нажми «🔄 Повторить слова» заново.")
        return
    if user_answer in data['translation'].lower() or data['translation'].lower() in user_answer:
        await message.answer("✅ <b>Правильно!</b> Молодец!")
        await update_srs(message.from_user.id, data['word_id'], data['interval'], is_correct=True)
    else:
        await message.answer(f"❌ <b>Ошибка.</b> Правильный ответ:\n{data['translation']}")
        await update_srs(message.from_user.id, data['word_id'], data['interval'], is_correct=False)

    await state.clear()
    await send_next_quiz(message, message.from_user.id)

@dp.message(lambda msg: msg.text == "✍️ Диктант")
async def start_dictation(message: types.Message, state: FSMContext):
    await state.clear()
    await send_dictation_round(message, message.from_user.id, state, fresh=True)


async def send_dictation_round(message: types.Message, user_id: int, state: FSMContext, fresh: bool = False):
    word, translation = await pick_dictation_word(user_id)
    data = await state.get_data()
    score = 0 if fresh else data.get("score", 0)
    streak = 0 if fresh else data.get("streak", 0)
    await state.set_state(BotStates.waiting_for_dictation)
    await state.update_data(word=word, translation=translation, score=score, streak=streak)
    audio = await generate_voice(word)
    await message.answer_voice(voice=FSInputFile(audio))
    os.remove(audio)
    await message.answer(
        f"✍️ <b>Диктант</b> · слогов: {len(normalize_hangul(word))}\n"
        f"Прослушай слово и напиши его хангылем.\n"
        f"Счёт: {score} · серия: {streak}\n"
        f"Любая кнопка меню — остановить.",
        parse_mode="HTML", reply_markup=get_main_keyboard()
    )


@dp.message(StateFilter(BotStates.waiting_for_dictation), F.text)
async def dictation_answer(message: types.Message, state: FSMContext):
    text = (message.text or "").strip()
    data = await state.get_data()
    if text in MENU_LABELS:
        await state.clear()
        await message.answer(
            f"✍️ Диктант остановлен. Счёт: {data.get('score', 0)} · серия: {data.get('streak', 0)}",
            reply_markup=get_main_keyboard()
        )
        return
    given = normalize_hangul(text)
    target = normalize_hangul(data.get("word", ""))
    if given and given == target:
        score = data.get("score", 0) + 1
        streak = data.get("streak", 0) + 1
        await message.answer(
            f"✅ <b>Верно!</b> {data['word']} — {data['translation']}\nСчёт: {score} · серия: {streak}",
            parse_mode="HTML"
        )
    else:
        score = data.get("score", 0)
        streak = 0
        await message.answer(
            f"❌ <b>Не совпало.</b> Правильно: <b>{data['word']}</b> — {data['translation']}\n"
            f"Ты написал: {text or '—'}\nСчёт: {score} · серия сброшена",
            parse_mode="HTML"
        )
    await state.update_data(score=score, streak=streak)
    await send_dictation_round(message, message.from_user.id, state)

@dp.message(F.text)
async def chat_handler(message: types.Message, state: FSMContext) -> None:
    """Обработчик обычных сообщений."""
    user_id = message.from_user.id
    user_text = message.text
    if not user_text:
        return

    if user_text == "🔔 Напоминания":
        s = await get_settings(user_id)
        await message.answer(settings_text(s), parse_mode="HTML", reply_markup=settings_keyboard(s))
        return

    if user_text == "🗣 Объясни грамматику":
        user_text = "Ученик хочет разобрать грамматику. Предложи популярную тему для начинающих и объясни ее."
    elif user_text == "💬 Режим диалога":
        user_text = "Давай устроим диалог на корейском! Начни с простой фразы на корейском, напиши перевод и жди моего ответа."
    elif user_text == "🎲 Случайное слово":
        user_text = "Дай мне одно полезное случайное корейское слово на сегодня. Напиши его на корейском, транскрипцию, перевод и пример."

    await process_and_reply(message, user_id, user_text)

# ============================================
# 10b. НАСТРОЙКИ УВЕДОМЛЕНИЙ
# ============================================
async def get_settings(user_id: int) -> dict:
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO user_settings (user_id) VALUES ($1) ON CONFLICT (user_id) DO NOTHING",
            user_id
        )
        row = await conn.fetchrow("SELECT * FROM user_settings WHERE user_id = $1", user_id)
        return dict(row)


def settings_text(s: dict) -> str:
    sign = '+' if s['tz_offset'] >= 0 else ''
    return (
        "🔔 <b>Напоминания</b>\n\n"
        f"Статус: {'включены ✅' if s['reminders_enabled'] else 'выключены 🔕'}\n"
        f"Время: {s['reminder_hour']}:00 (UTC{sign}{s['tz_offset']})\n\n"
        "Бот напишет, если есть слова для повторения или не пройден челлендж."
    )


def settings_keyboard(s: dict) -> InlineKeyboardMarkup:
    hours = [9, 12, 15, 19, 21]
    sign = '+' if s['tz_offset'] >= 0 else ''
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="🔔 Включены" if s['reminders_enabled'] else "🔕 Выключены",
            callback_data="rem:toggle"
        )],
        [InlineKeyboardButton(
            text=(f"• {h}:00 •" if h == s['reminder_hour'] else f"{h}:00"),
            callback_data=f"rem:hour:{h}"
        ) for h in hours],
        [InlineKeyboardButton(text="◀", callback_data="rem:tz:-1"),
         InlineKeyboardButton(text=f"UTC{sign}{s['tz_offset']}", callback_data="rem:noop"),
         InlineKeyboardButton(text="▶", callback_data="rem:tz:1")],
    ])

@dp.callback_query(F.data.startswith("rem:"))
async def reminders_callback(cb: types.CallbackQuery):
    user_id = cb.from_user.id
    parts = cb.data.split(":")
    action = parts[1]

    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO user_settings (user_id) VALUES ($1) ON CONFLICT (user_id) DO NOTHING",
            user_id
        )
        if action == "toggle":
            await conn.execute(
                "UPDATE user_settings SET reminders_enabled = NOT reminders_enabled WHERE user_id = $1",
                user_id
            )
        elif action == "hour":
            await conn.execute(
                "UPDATE user_settings SET reminder_hour = $1, last_notified = NULL WHERE user_id = $2",
                int(parts[2]), user_id
            )
        elif action == "tz":
            await conn.execute(
                "UPDATE user_settings SET tz_offset = GREATEST(-12, LEAST(14, tz_offset + $1)) WHERE user_id = $2",
                int(parts[2]), user_id
            )

    s = await get_settings(user_id)
    await cb.answer("Сохранено")
    try:
        await cb.message.edit_text(settings_text(s), parse_mode="HTML", reply_markup=settings_keyboard(s))
    except TelegramBadRequest:
        pass

# ============================================
# 11. ГОЛОСОВЫЕ СООБЩЕНИЯ
# ============================================
@dp.message(F.voice)
async def voice_message_handler(message: types.Message, state: FSMContext):
    user_id = message.from_user.id
    await message.bot.send_chat_action(chat_id=message.chat.id, action="typing")

    file_id = message.voice.file_id
    file = await bot.get_file(file_id)
    file_path = f"voice_{uuid.uuid4().hex}.ogg"
    await bot.download_file(file.file_path, file_path)

    try:
        # Получаем последнюю фразу бота
        async with db_pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT content FROM history WHERE user_id = $1 AND role = 'assistant' ORDER BY id DESC LIMIT 1",
                user_id
            )
            last_bot_text = row['content'][:250] if row else ""

        logging.info("Распознавание речи через Groq Whisper API...")

        with open(file_path, "rb") as audio_file:
            transcript = await client.audio.transcriptions.create(
                model="whisper-large-v3-turbo",
                file=audio_file,
                language="ko",
                prompt="안녕하세요. 집, 사과, 가족, 친구, 물, 사랑, 행복."
            )

        recognized_text = transcript.text.strip()

        if not recognized_text or len(recognized_text) < 1:
            await message.answer("Я не разобрал, что ты сказал. Попробуй ещё раз.")
            return

        await message.answer(f"🎤 <i>Я услышал:</i> {recognized_text}", parse_mode="HTML")

        # Логика проверки
        target_word = ""
        word_match = re.search(r'(?:слово|повтори)[^가-힣ㄱ-ㅎㅏ-ㅣ]*?([가-힣ㄱ-ㅎㅏ-ㅣ]+)', last_bot_text)
        if word_match:
            target_word = word_match.group(1).strip()
        else:
            runs = re.findall(r'[가-힣ㄱ-ㅎㅏ-ㅣ]+', last_bot_text)
            target_word = runs[-1] if runs else ""

        clean_recognized = re.sub(r'[^\w\s]', '', recognized_text).strip()
        clean_target = re.sub(r'[^\w\s]', '', target_word).strip() if target_word else ""

        if clean_target and (clean_recognized == clean_target or clean_target in clean_recognized):
            prompt = (
                f"Твое предыдущее сообщение: '{last_bot_text}'. "
                f"Ученик сказал в микрофон: '{recognized_text}'. "
                f"ВНИМАНИЕ: Распознанный текст ИДЕАЛЬНО СОВПАДАЕТ с целевым словом! "
                f"ОБЯЗАТЕЛЬНО похвали ученика и сразу дай НОВОЕ корейское слово. "
                f"Никаких 'почти' или исправлений!"
            )
        else:
            prompt = (
                f"Твое предыдущее сообщение: '{last_bot_text}'. "
                f"Система распознавания услышала: '{recognized_text}'. "
                f"Сравни эти тексты. Если ученик правильно повторил корейское слово, похвали его и дай новое. "
                f"Если он ошибся, мягко попроси повторить правильное корейское слово. Все объяснения только на РУССКОМ."
            )

        await process_and_reply(message, user_id, prompt)

    except Exception as e:
        logging.error(f"Ошибка Whisper API: {e}")
        await message.answer("Произошла ошибка при распознавании твоего голоса.")
    finally:
        if os.path.exists(file_path):
            os.remove(file_path)


# ============================================
# 12. НАПОМИНАНИЯ
# ============================================
async def send_daily_reminders():
    """Проверяется каждый час; отправляет в личный час пользователя."""
    now_utc = datetime.now(UTC).replace(tzinfo=None)
    async with db_pool.acquire() as conn:
        rows = await conn.fetch("SELECT * FROM user_settings WHERE reminders_enabled = TRUE")

    for s in rows:
        user_id = s['user_id']
        try:
            local = now_utc + timedelta(hours=s['tz_offset'])
            if local.hour != s['reminder_hour']:
                continue
            if s['last_notified'] == local.date():
                continue

            async with db_pool.acquire() as conn:
                due = await conn.fetchval(
                    "SELECT COUNT(*) FROM vocabulary WHERE user_id = $1 AND next_review <= now()",
                    user_id
                ) or 0
                ch = await conn.fetchrow(
                    "SELECT completed FROM user_challenge WHERE user_id = $1 AND day = $2",
                    user_id, local.date()
                )
            challenge_done = bool(ch and ch["completed"] >= CHALLENGE_GOAL)

            if due and not challenge_done:
                text = (
                    f"🔔 <b>Пора повторить корейский!</b>\n"
                    f"Ждут {due} слов(а) и ежедневный челлендж 🏆\n"
                    f"Нажми «🔄 Повторить слова» или открой приложение."
                )
            elif due and challenge_done:
                text = (
                    f"🔔 <b>Пора повторить корейский!</b>\n"
                    f"Ждут {due} слов(а). Челлендж на сегодня уже пройден ✅"
                )
            elif not challenge_done:
                text = (
                    "🌱 <b>Слов на повторение нет!</b>\n"
                    "Но ежедневный челлендж ещё ждёт — загляни в приложение 🏆"
                )
            else:
                text = (
                    "🎉 <b>На сегодня всё сделано!</b>\n"
                    "Слова повторены, челлендж пройден. Отдыхай или добавь новые слова 📚"
                )

            kb = None
            if MINI_APP_URL:
                kb = InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="📱 Открыть Sunday", web_app=WebAppInfo(url=MINI_APP_URL))
                ]])

            await bot.send_message(user_id, text, parse_mode="HTML", reply_markup=kb)

            async with db_pool.acquire() as conn:
                await conn.execute(
                    "UPDATE user_settings SET last_notified = $1 WHERE user_id = $2",
                    local.date(), user_id
                )
        except Exception as e:
            logging.error(f"Ошибка напоминания для {user_id}: {e}")


# ============================================
# 13. ЗАПУСК
# ============================================
async def run_api():
    """Запускает FastAPI сервер."""
    port = int(os.environ.get("PORT", "8000"))
    config = uvicorn.Config(api, host="0.0.0.0", port=port, log_level="info")
    server = uvicorn.Server(config)
    await server.serve()


async def main() -> None:
    """Главная функция запуска."""
    await init_db()
    scheduler.add_job(send_daily_reminders, trigger='cron', minute=0)
    scheduler.start()
    logging.info("Бот и API запущены.")

    await asyncio.gather(dp.start_polling(bot), run_api())


if __name__ == "__main__":
    asyncio.run(main())
