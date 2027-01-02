"""Корейский репетитор — Telegram-бот с Mini App.

Архитектура:
- Бэкенд: FastAPI + aiogram
- База данных: Supabase - PostgreSQL (asyncpg)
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
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal, TypedDict, cast

if TYPE_CHECKING:
    from sentry_sdk import Scope
    from sentry_sdk.types import Event, Hint
from urllib.parse import parse_qsl, quote, urlparse

import asyncpg
import edge_tts
import uvicorn
from aiogram import F, types
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, CommandStart, StateFilter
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
from fastapi import (
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from openai import AsyncOpenAI
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest
from starlette.background import BackgroundTask

from api_schemas import (
    AuthRequest,
    CircleCreateRequest,
    CircleJoinRequest,
    CircleNameRequest,
    ClientErrorRequest,
    DictationCheckRequest,
    DramaLearnRequest,
    FlagSetRequest,
    ForecastGoalRequest,
    ImportRequest,
    LearnTopicRequest,
    PackLearnRequest,
    ParticleAnswerRequest,
    PronunciationScoreRequest,
    SeasonLearnRequest,
    SetFavRequest,
    SetLevelRequest,
    SetRelationsRequest,
    SetTopicRequest,
    UpdateSRSRequest,
    VideoPinRequest,
)
from config import settings
from core import runtime, ssl_fix  # noqa: F401
from core.api_app import api  # <-- экземпляр FastAPI приходит из core
from core.bot_app import bot, dp
from core.calendar import holiday_date, holiday_today, next_holiday  # noqa: F401
from core.certificate import render_certificate_png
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
    format_relations,
    format_word_list,
    parse_dialog_reply,
    parse_examples_payload,
    parse_import_word,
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
from core.scheduler_app import scheduler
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
    INTERVAL_CAP,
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
    AUDIO_WORDS_COUNT,
    CHALLENGE_GOAL,
    CHALLENGE_POINTS_PER_TASK,
    CIRCLE_CODE_CHARS,
    CULTURE_SEED,
    DIALOG_SCENARIOS,
    DICTATION_POOL,
    DRAMA_PACKS,
    HOLIDAYS,
    HOMONYMS,
    IMPORT_MAX_WORDS,
    INLINE_SEED,
    LEVEL_SEED,
    LISTENING_PHRASES,
    PARTICLE_SEED_NOUNS,
    SPEECH_LABELS,
    TOPIC_ALIASES,
    TOPIC_SEED_LOOKUP,
    TOPICS,
    VIDEO_CHANNELS,
    VIDEO_LESSONS,
    WORD_OF_DAY_POOL,
    WORD_PACKS,
)
from llm_prompts import (
    REGEN_NO_HANGUL_PROMPT,
    SYSTEM_PROMPT,
    culture_prompt,
    dialog_system_prompt,
    examples_prompt,
    inline_prompt,
    level_prompt,
    relations_prompt,
    wordday_prompt,
)
from logging_setup import request_id_var, setup_logging, user_id_var
from services import db, jobs, reports

setup_logging(settings)

# ============================================
# АЛИАСЫ ИЗ SETTINGS
# Код и тесты работают с модульными globals, значения приходят из Settings.
# ============================================
BOT_TOKEN = settings.bot_token
GROQ_API_KEY = settings.groq_api_key
DATABASE_URL = settings.database_url
ADMIN_IDS = set(settings.admin_ids)
PUBLIC_URL = settings.public_url
MINI_APP_URL = settings.mini_app_url
USE_WEBHOOK = settings.use_webhook
WEBHOOK_SECRET = settings.webhook_secret
SENTRY_DSN = settings.sentry_dsn
SENTRY_ENV = settings.sentry_environment
SENTRY_DAILY_CAP = settings.sentry_daily_cap
METRICS_TOKEN = settings.metrics_token
MODEL_NAME = settings.model_name
PORT = settings.port
RENDER_COMMIT = settings.render_git_commit

# --- Временные окна и лимиты ---
SESSION_CACHE_TTL = 600  # кэш сессий LLM, секунд
RATE_PRUNE_WINDOW = 120  # окно для rate-limit, секунд
DICTATION_ROUND_TTL = 3600  # время жизни раунда диктанта, секунд
SENTRY_TAG_MAX_LEN = 120  # макс. длина тега в Sentry
FLAGS_TTL = 60  # кэш feature-флагов, секунд
INIT_DATA_TTL = 86400  # кэш initData Telegram WebApp, секунд
SESSION_TTL = 30 * 86400  # время жизни сессии пользователя, секунд
SESSION_GAP = timedelta(minutes=10)  # порог разрыва сессии
HEALTH_DB_TIMEOUT = 10  # тайм-аут проверки БД, секунд
INLINE_CACHE_MAX = 500  # макс. записей в кэше inline-перевода

# Часовые окна для напоминаний и джоб
REMINDER_HOURS = (9, 12, 15, 19, 21)
AUDIO_MORNING_HOURS = (7, 8, 9, 10)
AUDIO_EVENING_HOURS = (18, 20, 21, 22)
WORDDAY_HOURS = (7, 8, 9, 10, 12, 18, 20, 21)
REPORT_HOURS = (9, 12, 18, 20)
REMINDER_CATCHUP_HOURS = 3  # окно досылки напоминания, если тик пропущен

# --- Лимиты API ---
VOCABULARY_LIMIT = 500  # макс. слов в словаре пользователя
DUE_WORDS_LIMIT = 20  # макс. карточек за раз
CIRCLE_TITLE_MAX = 40  # макс. длина названия круга
CIRCLE_CODE_ATTEMPTS = 10  # попыток генерации уникального кода круга
DISPLAY_NAME_MAX = 30  # макс. длина отображаемого имени
FORECAST_CALC_DAYS = (365, 180)  # горизонты прогноза, дней
FORECAST_TOO_FAR_DAYS = 1825  # порог "слишком далеко" для прогноза, дней

# --- Пороги и настройки ---
POOL_RECREATE_THRESHOLD = 3  # порог ошибок БД для пересоздания пула
MONITOR_FAIL_THRESHOLD = 2  # порог ошибок мониторинга для алерта
GOAL_WORDS_DEFAULT = 500  # цель по умолчанию, слов
GOAL_WORDS_MAX = 100000  # макс. цель, слов
SENTRY_MESSAGE_MAX_LEN = 1000  # макс. длина сообщения в Sentry

# --- Webhook ---
WEBHOOK_PATH = "/webhook"
WEBHOOK_ALLOWED_UPDATES = ["message", "callback_query", "inline_query"]

# --- Контент и тексты ---
CONTEXT_DIGITS = "1️⃣2️⃣3️⃣4️⃣5️⃣"  # эмодзи для нумерации контекста
WELCOME_TEXT = (
    "Привет, {name}! 👋\n"
    "Я понимаю твою речь 🎤, веду словарь 📚 и напоминаю о повторении 🔔\n"
    "Настрой время напоминаний кнопкой «🔔 Напоминания»."
)

# --- Специфичные параметры ---
BROADCAST_DELAY = 0.05  # пауза между отправками в рассылке, ~20 msg/сек


# --- Вебхук ---
def verify_webhook_secret(header: str) -> bool:
    """Сверяет секрет вебхука; при пустом секрете пропускает."""
    if USE_WEBHOOK and not WEBHOOK_SECRET:
        logging.warning("webhook: WEBHOOK_SECRET не задан — эндпоинт принимает любые апдейты")
    if not WEBHOOK_SECRET:
        return True
    return hmac.compare_digest(header or "", WEBHOOK_SECRET)


async def _safe_feed(update: types.Update) -> None:
    """Передаёт апдейт диспетчеру, не роняя вебхук при ошибке."""
    try:
        await dp.feed_update(bot, update)
    except Exception as e:
        logging.error(f"webhook update error: {e}")
        capture_exception(e, source="webhook")


@api.post(WEBHOOK_PATH)
async def telegram_webhook(request: Request) -> dict:
    """Принимает апдейты Telegram по вебхуку с проверкой секрета."""
    if not verify_webhook_secret(request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")):
        raise HTTPException(status_code=403, detail="bad secret")
    try:
        data = await request.json()
        WEBHOOK_UPDATES.inc()
        update = types.Update.model_validate(data)
    except Exception:
        raise HTTPException(status_code=400, detail="bad update")
    _spawn(_safe_feed(update))
    return {"ok": True}


def is_admin(user_id: int) -> bool:
    """Проверяет, входит ли user_id в ADMIN_IDS."""
    return user_id in ADMIN_IDS


def _spawn(coro) -> None:
    """Запускает фоновую задачу, удерживая ссылку до её завершения."""
    task = asyncio.create_task(coro)
    runtime.BG_TASKS.add(task)
    task.add_done_callback(runtime.BG_TASKS.discard)


# ============================================
# 1. SENTRY: централизованный сбор ошибок
# ============================================
SENTRY_RELEASE = (settings.sentry_release or settings.render_git_commit[:7] or "dev").strip()
SENTRY_TRACES = settings.sentry_traces_sample_rate
SENTRY_CLIENT_SAMPLE = settings.sentry_client_sample_rate
SENTRY_SCRUB_HEADERS = {"authorization", "cookie", "x-telegram-bot-api-secret-token", "x-api-key"}
SENTRY_IGNORE = (
    "message is not modified", "message to edit not found", "query is too old",
    "ClientDisconnect", "CancelledError", "ConnectionResetError",
)

CLIENT_ERR_LIMIT = 20
CLIENT_ERR_WINDOW = 300

api.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_origin_regex=r"https://[a-z0-9-]+\.(pages\.dev|workers\.dev)",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

api.add_middleware(GZipMiddleware, minimum_size=500)


def _client_ip(request: Request, default: str = "unknown") -> str:
    """Реальный IP клиента: первый адрес x-forwarded-for, иначе сокет, иначе default."""
    fwd = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    if fwd:
        return fwd
    client_addr = request.client
    return client_addr.host if client_addr else default


@api.middleware("http")
async def rate_limit_middleware(request: Request, call_next) -> Response:
    """Ограничивает частоту запросов по бакетам путей; админов пропускает, при превышении отдаёт 429."""
    path = request.url.path
    if request.method == "OPTIONS" or not path.startswith("/api/") or path in ("/api/health",):
        return await call_next(request)
    if path == "/health" or path == "/webhook":
        return await call_next(request)
    ip = _client_ip(request)
    token = request.headers.get("Authorization", "")
    if token.startswith("Bearer "):
        token = token[7:]
    uid = session_uid(token) if token else None
    bucket = bucket_for(path)
    if bucket == "auth":
        key = f"ip:{ip}"
    elif uid:
        key = f"u:{uid}"
        if is_admin(uid):
            return await call_next(request)
    else:
        key = f"ip:{ip}"
        bucket = "public"
    limit, window = RATE_LIMITS[bucket]
    ok, retry, remaining = rate_check(key, bucket, limit, window)
    if not ok:
        return JSONResponse(
            {"error": "rate_limited", "retry_after": retry},
            status_code=429,
            headers={"Retry-After": str(retry), "X-RateLimit-Limit": str(limit),
                     "X-RateLimit-Remaining": "0"},
        )
    response = await call_next(request)
    response.headers["X-RateLimit-Limit"] = str(limit)
    response.headers["X-RateLimit-Remaining"] = str(remaining)
    return response


@api.middleware("http")
async def metrics_middleware(request: Request, call_next) -> Response:
    """Считает Prometheus-метрики запросов: количество и латентность по методу и пути."""
    path = request.url.path
    if path == "/metrics":
        return await call_next(request)
    start = time.perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    finally:
        HTTP_REQUESTS.labels(method=request.method, endpoint=path, status=str(status)).inc()
        HTTP_LATENCY.labels(method=request.method, endpoint=path).observe(time.perf_counter() - start)


@api.middleware("http")
async def structured_request_log(request: Request, call_next) -> Response:
    """Пишет JSON-лог запроса с request_id/user_id и возвращает клиенту X-Request-ID."""
    rid = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:16]
    rid_tok = request_id_var.set(rid)
    auth = request.headers.get("Authorization", "")
    token = auth[7:] if auth.startswith("Bearer ") else request.headers.get("X-Session-Token", "")
    uid = session_uid(token) if token else None
    uid_tok = user_id_var.set(uid)
    start = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        logging.exception("request failed", extra={
            "event": "http.error", "method": request.method, "path": request.url.path})
        raise
    finally:
        user_id_var.reset(uid_tok)
        request_id_var.reset(rid_tok)
    logging.info("request", extra={
        "event": "http.request", "method": request.method, "path": request.url.path,
        "status": response.status_code,
        "duration_ms": round((time.perf_counter() - start) * 1000, 1),
        "request_id": rid, "user_id": uid,
    })
    response.headers["X-Request-ID"] = rid
    return response


@api.middleware("http")
async def sentry_request_context(request: Request, call_next) -> Response:
    """Привязывает к Sentry-скоупу теги текущего запроса."""
    if not runtime.SENTRY_ENABLED:
        return await call_next(request)
    import sentry_sdk
    with sentry_sdk.isolation_scope() as scope:
        uid = request.query_params.get("user_id")
        if uid:
            scope.set_tag("user_id", uid[:64])
        scope.set_tag("endpoint", request.url.path[:SENTRY_TAG_MAX_LEN])
        return await call_next(request)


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
            user_id_var.set(uid)
            cache_session(token, uid)
    if uid is None:
        raise HTTPException(status_code=401, detail="auth_required")
    if user_id is not None and user_id != uid:
        raise HTTPException(status_code=403, detail="user_id mismatch")
    return uid


def _sentry_before_send(event: "Event", _hint: "Hint") -> "Event | None":
    """Вычищает PII из события и отбрасывает шумные ошибки «message is not modified»."""
    try:
        req = event.get("request")
        if isinstance(req, dict):
            headers = req.get("headers")
            if isinstance(headers, dict):
                for key in list(headers):
                    if key.lower() in SENTRY_SCRUB_HEADERS:
                        headers[key] = "[Filtered]"
            if req.get("cookies"):
                req["cookies"] = "[Filtered]"
            qs = req.get("query_string")
            if isinstance(qs, str) and ("initData" in qs or "session" in qs):
                req["query_string"] = "[Filtered]"
        exc_block = event.get("exception")
        values = exc_block.get("values") if isinstance(exc_block, dict) else None
        if isinstance(values, list):
            for exc in values:
                try:
                    value = str(exc.get("value") or "")
                except AttributeError:
                    continue  # элемент не словарь: пропускаем, не прерывая проверку остальных
                if any(token in value for token in SENTRY_IGNORE):
                    return None
    except (KeyError, TypeError, AttributeError, ValueError):
        # намеренно глушим типичные ошибки разбора: сбой очистки не блокирует событие
        pass
    return event


def sentry_backend_name(dsn: str) -> str:
    """Определяет бэкенд по DSN: glitchtip, sentry или прочерк."""
    # noinspection PyBroadException
    try:
        host = (urlparse(dsn or "").hostname or "").lower()
    except Exception:
        # неразбираемый DSN — бэкенд неизвестен
        host = ""
    if "glitchtip" in host:
        return "glitchtip"
    if "sentry" in host:
        return "sentry"
    return host or "—"


def sentry_quota_take(day: str | None = None) -> bool:
    """Списывает единицу дневной квоты событий; False при исчерпании."""
    today = day or datetime.now(UTC).date().isoformat()
    if runtime.SENTRY_QUOTA["day"] != today:
        runtime.SENTRY_QUOTA["day"] = today
        runtime.SENTRY_QUOTA["count"] = 0
    if runtime.SENTRY_QUOTA["count"] >= SENTRY_DAILY_CAP:
        return False
    runtime.SENTRY_QUOTA["count"] += 1
    return True


def sentry_quota_left() -> int:
    """Возвращает остаток дневной квоты событий."""
    today = datetime.now(UTC).date().isoformat()
    if runtime.SENTRY_QUOTA["day"] != today:
        return SENTRY_DAILY_CAP
    return max(0, SENTRY_DAILY_CAP - runtime.SENTRY_QUOTA["count"])


def sentry_dsn_problem(dsn: str) -> str:
    """Валидирует DSN и возвращает описание проблемы либо пустую строку."""
    dsn = (dsn or "").strip()
    if not dsn:
        return "SENTRY_DSN не задан"
    if "…" in dsn or "..." in dsn:
        return "SENTRY_DSN содержит заглушку «…» — вставь настоящий DSN"
    # noinspection PyBroadException
    try:
        parsed = urlparse(dsn)
    except Exception:
        # - любая ошибка парсинга означает невалидный DSN
        return "SENTRY_DSN не разбирается как URL"
    if parsed.scheme not in ("http", "https"):
        return "SENTRY_DSN должен начинаться с https://"
    netloc = parsed.netloc or ""
    if "@" not in netloc:
        return "В SENTRY_DSN нет публичного ключа (часть до @)"
    key = netloc.rsplit("@", 1)[0].strip()
    if not re.fullmatch(r"[0-9a-fA-F-]{16,64}", key) or len(re.sub(r"[^0-9a-fA-F]", "", key)) < 8:
        return "Публичный ключ в SENTRY_DSN выглядит неверно"
    project = (parsed.path or "").strip("/").split("/")[-1]
    if not project.isdigit():
        return "В SENTRY_DSN нет числового project id в конце (…/1234)"
    return ""


def init_sentry() -> None:
    """Инициализирует SDK с интеграциями и выставляет runtime.SENTRY_ENABLED/STATUS."""
    runtime.SENTRY_STATUS = sentry_dsn_problem(SENTRY_DSN)
    if runtime.SENTRY_STATUS:
        # ~359
        logging.warning(f"Sentry отключён: {runtime.SENTRY_STATUS}")
        runtime.SENTRY_ENABLED = False
        return
    try:
        import sentry_sdk
        from sentry_sdk.integrations.asyncpg import AsyncPGIntegration
        from sentry_sdk.integrations.fastapi import FastApiIntegration
        from sentry_sdk.integrations.logging import LoggingIntegration
        from sentry_sdk.integrations.starlette import StarletteIntegration
        sentry_sdk.init(
            dsn=SENTRY_DSN,
            environment=SENTRY_ENV,
            release=SENTRY_RELEASE,
            traces_sample_rate=SENTRY_TRACES,
            max_breadcrumbs=50,
            debug=settings.sentry_debug,
            before_send=_sentry_before_send,
            integrations=[
                StarletteIntegration(),
                FastApiIntegration(),
                AsyncPGIntegration(),
                LoggingIntegration(level=logging.INFO, event_level=logging.ERROR),
            ],
        )
        runtime.SENTRY_ENABLED = True
        runtime.SENTRY_STATUS = "ok"
        logging.info(f"Sentry включён: {sentry_backend_name(SENTRY_DSN)} env={SENTRY_ENV} release={SENTRY_RELEASE}")
    except Exception as e:  # pragma: no cover
        runtime.SENTRY_STATUS = f"init failed: {str(e)[:160]}"
        logging.error(f"Sentry init failed: {e}")


@contextmanager
def _sentry_scope() -> Iterator["Scope"]:
    """Изолированный scope SDK 2.x для тегов и пользователя."""
    import sentry_sdk
    with sentry_sdk.new_scope() as scope:
        if scope is None:
            raise RuntimeError("Sentry new_scope вернул None")
        yield scope


def _push_tags(scope: "Scope", tags: dict[str, Any]) -> None:
    """Ставит теги на scope, приводя значения к строке и обрезая по лимиту."""
    for k, v in tags.items():
        scope.set_tag(k, str(v)[:SENTRY_TAG_MAX_LEN])


def capture_exception(exc, **tags) -> None:
    """Отправляет исключение в Sentry, если он включён."""
    if not runtime.SENTRY_ENABLED or not sentry_quota_take():
        return
    # noinspection PyBroadException
    try:
        import sentry_sdk
        with _sentry_scope() as scope:
            _push_tags(scope, tags)
            sentry_sdk.capture_exception(exc)
    except Exception:
        # сбой Sentry не должен ронять запрос (без лога — иначе рекурсия)
        pass


SentryLevel = Literal["fatal", "critical", "error", "warning", "info", "debug"]
SENTRY_LEVELS: tuple[SentryLevel, ...] = ("fatal", "critical", "error", "warning", "info", "debug")


def capture_message(message: Any, level: str = "error", **tags: Any) -> None:
    """Отправляет сообщение в Sentry, если он включён."""
    if not runtime.SENTRY_ENABLED or not sentry_quota_take():
        return
    safe_level = cast(SentryLevel, level if level in SENTRY_LEVELS else "error")
    # noinspection PyBroadException
    try:
        import sentry_sdk
        with _sentry_scope() as scope:
            _push_tags(scope, tags)
            sentry_sdk.capture_message(str(message)[:SENTRY_MESSAGE_MAX_LEN], level=safe_level)
    except Exception:
        # noinspection PyBroadException - сбой Sentry не должен ронять запрос (без лога — иначе рекурсия)
        pass


def parse_js_stack(stack: str) -> list:
    """Разбирает JS-стек в список кадров Sentry."""
    frames = []
    for raw in (stack or "").splitlines():
        line = raw.strip()
        m = re.match(r"^at\s+(?:(.*?)\s+\()?(.+?):(\d+):(\d+)\)?$", line)
        if not m:
            continue
        fn, filename, lineno, colno = m.groups()
        frames.append({
            "filename": filename, "function": fn or "<anonymous>",
            "lineno": int(lineno), "colno": int(colno), "in_app": True,
        })
    frames.reverse()
    return frames


def client_error_allowed(key: str, now: float | None = None) -> bool:
    """Ограничивает частоту клиентских ошибок по пользователю или IP."""
    now = time.time() if now is None else now
    hits = [t for t in runtime.CLIENT_ERR_HITS.get(key, []) if now - t < CLIENT_ERR_WINDOW]
    if len(hits) >= CLIENT_ERR_LIMIT:
        runtime.CLIENT_ERR_HITS[key] = hits
        return False
    hits.append(now)
    runtime.CLIENT_ERR_HITS[key] = hits
    return True


def build_client_event(payload: dict, user_agent: str = "") -> "Event":
    """Собирает событие Sentry из клиентского payload и User-Agent."""
    name = str(payload.get("name") or "Error")[:SENTRY_TAG_MAX_LEN]
    message = str(payload.get("message") or "")[:1000]
    level = payload.get("level")
    if level not in ("fatal", "error", "warning", "info", "debug"):
        level = "error"
    event: dict = {
        "level": level,
        "platform": "javascript",
        "tags": {
            "source": "frontend",
            "app": "miniapp",
            "release": str(payload.get("release") or SENTRY_RELEASE)[:60],
        },
        "contexts": {
            "browser": {"name": user_agent[:200]},
            "client": {
                "page": str(payload.get("page") or "")[:300],
                "ts": str(payload.get("ts") or "")[:40],
            },
        },
        "request": {
            "url": str(payload.get("page") or "")[:300],
            "headers": {"User-Agent": user_agent[:200]},
        },
    }
    uid = payload.get("user_id")
    if uid:
        event["user"] = {"id": str(uid)[:64]}
        event["tags"]["user_id"] = str(uid)[:64]
    frames = parse_js_stack(payload.get("stack") or "")
    if frames:
        event["exception"] = {
            "values": [{"type": name, "value": message, "stacktrace": {"frames": frames}}]
        }
    else:
        event["message"] = message
    crumbs = payload.get("breadcrumbs")
    if isinstance(crumbs, list) and crumbs:
        event["breadcrumbs"] = {
            "values": [
                {
                    "timestamp": c.get("timestamp"),
                    "category": str(c.get("category") or "ui")[:40],
                    "message": str(c.get("message") or "")[:200],
                    "level": "info",
                }
                for c in crumbs[-20:]
                if isinstance(c, dict)
            ]
        }
    extra = payload.get("extra")
    if isinstance(extra, dict) and extra:
        event["extra"] = {str(k)[:40]: str(v)[:300] for k, v in list(extra.items())[:10]}
    return cast("Event", event)


init_sentry()

# ============================================
# 2. RATE LIMITING (защита от злоупотреблений)
# ============================================
RATE_LIMITS = {
    "auth": (10, 60),      # /api/auth: на IP, против брутфорса
    "heavy": (20, 60),     # дорогие LLM/TTS: на пользователя
    "default": (120, 60),  # остальной API: на пользователя
    "public": (60, 60),    # неаутентифицированные: на IP
}
HEAVY_PREFIXES = (
    "/api/tts", "/api/pronunciation", "/api/wordday", "/api/examples",
    "/api/relations", "/api/senses", "/api/dialog",
)


def cache_session(token: str, uid: int) -> None:
    """Кэширует сессию в памяти, чтобы не проверять подпись на каждом запросе."""
    runtime.SESSION_CACHE[token] = (uid, time.monotonic() + SESSION_CACHE_TTL)


def session_uid(token: str) -> int | None:
    """Возвращает user_id из кэша сессий либо None, если записи нет или она истекла."""
    e = runtime.SESSION_CACHE.get(token)
    if e is None:
        return None
    uid, exp = e
    if time.monotonic() > exp:
        runtime.SESSION_CACHE.pop(token, None)
        return None
    return uid


def bucket_for(path: str) -> str:
    """Сопоставляет путь запроса бакету лимитов."""
    if path.startswith("/api/auth"):
        return "auth"
    if any(path.startswith(p) for p in HEAVY_PREFIXES):
        return "heavy"
    return "default"


def rate_check(key: str, bucket: str, limit: int, window: int,
               now: float | None = None) -> tuple[bool, int, int]:
    """Проверяет скользящее окно лимита и возвращает (ok, retry_after, remaining)."""
    now = time.monotonic() if now is None else now
    dq = runtime.RATE[(key, bucket)]
    while dq and dq[0] <= now - window:
        dq.popleft()
    if len(dq) >= limit:
        retry = int(dq[0] + window - now) + 1 # округление вверх до целых секунд
        return False, retry, 0
    dq.append(now)
    return True, 0, limit - len(dq)


def prune_rate() -> None:
    """Удаляет устаревшие ключи лимитов, чтобы словарь не рос."""
    now = time.monotonic()
    for k in list(runtime.RATE):
        dq = runtime.RATE[k]
        while dq and dq[0] <= now - RATE_PRUNE_WINDOW:
            dq.popleft()
        if not dq:
            del runtime.RATE[k]
    for t in list(runtime.SESSION_CACHE):
        if runtime.SESSION_CACHE[t][1] < now:
            runtime.SESSION_CACHE.pop(t, None)


# ============================================
# 3. МОНИТОРИНГ (UptimeRobot + внутренний watchdog)
# ============================================
START_TIME = time.time()
MONITOR_FAIL_THRESHOLD = 2  # порог алерта: 2 подряд провала при интервале watchdog 60 с
WATCHDOG_DB_TIMEOUT = 3  # тайм-аут проверки БД в watchdog, секунд


def monitor_should_alert(consecutive: int) -> bool:
    """Решает, пора ли слать алерт по числу подряд идущих ошибок."""
    return consecutive >= MONITOR_FAIL_THRESHOLD


async def notify_admins(text: str) -> None:
    """Рассылает сообщение всем из ADMIN_IDS, глуша ошибки отправки."""
    for uid in ADMIN_IDS:
        try:
            await bot.send_message(uid, text)
        except Exception as e:  # намеренно: сбой отправки одному админу не блокирует остальных
            logging.error(f"notify admin {uid}: {e}")


async def monitor_watchdog() -> None:
    """Периодически проверяет БД и шлёт админам алерт при деградации."""
    ok = True
    try:
        async with runtime.db_pool.acquire() as conn:
            await asyncio.wait_for(conn.fetchval("SELECT 1"), timeout=3)
    except Exception as e:
        logging.debug(f"watchdog: проверка БД не удалась: {e}")
        ok = False
    runtime.MON["db_ok"] = ok
    runtime.MON["last_check"] = datetime.now(UTC).isoformat()
    if ok:
        runtime.MON["cons"] = 0
        if runtime.MON["incident"]:
            runtime.MON["incident"] = False
            await notify_admins("✅ Sunday восстановлен: API/DB снова отвечает.")
    else:
        runtime.MON["cons"] += 1
        if monitor_should_alert(runtime.MON["cons"]) and not runtime.MON["incident"]:
            runtime.MON["incident"] = True
            await notify_admins("🚨 Sunday: API/DB не отвечает более 2 минут. Проверь Render и Supabase.")
    # Попутно чистим устаревшие кэши (rate-limit и сессии), чтобы не плодить отдельный job
    prune_rate()
    _prune_rounds()


# ============================================
# 4. PROMETHEUS: метрики приложения
# ============================================
METRICS_TTL = 300

HTTP_REQUESTS = Counter("sunday_http_requests_total", "HTTP requests", ["method", "endpoint", "status"])
HTTP_LATENCY = Histogram(
    "sunday_http_request_duration_seconds", "HTTP latency", ["method", "endpoint"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
)
LLM_CACHE_HITS = Counter("sunday_llm_cache_hits_total", "LLM cache hits")
LLM_CACHE_MISSES = Counter("sunday_llm_cache_misses_total", "LLM cache misses")
TTS_GENERATED = Counter("sunday_tts_generated_total", "TTS files generated")
WEBHOOK_UPDATES = Counter("sunday_webhook_updates_total", "Telegram updates via webhook")
DB_SIZE_BYTES = Gauge("sunday_db_size_bytes", "Supabase database size")
USERS_TOTAL = Gauge("sunday_users_total", "Distinct users")
WORDS_TOTAL = Gauge("sunday_words_total", "Vocabulary rows")
LEARNED_TOTAL = Gauge("sunday_words_learned_total", "Words with interval>=4")
DUE_TOTAL = Gauge("sunday_words_due_total", "Words due now")
STREAK_DIST = Gauge("sunday_streak_users", "Users per streak bucket", ["bucket"])
UPTIME = Gauge("sunday_uptime_seconds", "Process uptime")
FLAG_EVALS = Counter("sunday_flag_evaluations_total", "Feature flag evaluations", ["flag", "variant"])

STREAK_BUCKETS = (
    ("00", 0, 0), ("01-03", 1, 3), ("04-07", 4, 7),
    ("08-14", 8, 14), ("15-30", 15, 30), ("31+", 31, 10**9)  # 10**9 = "31 и больше"
)


def streak_bucket(n: int) -> str:
    """Сопоставляет длину стрика подписи бакета для метрики."""
    for label, lo, hi in STREAK_BUCKETS:
        if lo <= n <= hi:
            return label
    return "0"


async def refresh_db_metrics(force: bool = False) -> None:
    """Обновляет gauge-метрики по БД не чаще заданного интервала."""
    now = time.time()
    if not force and now - runtime.METRICS_CACHE["ts"] < METRICS_TTL:
        return
    runtime.METRICS_CACHE["ts"] = now
    try:
        async with runtime.db_pool.acquire() as conn:
            db_size = await conn.fetchval("SELECT pg_database_size(current_database())") or 0
            users = await conn.fetchval("SELECT COUNT(DISTINCT user_id) FROM user_settings") or 0
            words = await conn.fetchval("SELECT COUNT(*) FROM vocabulary") or 0
            learned = await conn.fetchval("SELECT COUNT(*) FROM vocabulary WHERE interval>=4") or 0
            due = await conn.fetchval("SELECT COUNT(*) FROM vocabulary WHERE next_review <= now()") or 0
            uids = [r["user_id"] for r in await conn.fetch("SELECT user_id FROM user_settings")]

            counts = {label: 0 for label, _, _ in STREAK_BUCKETS}
            for uid in uids:
                counts[streak_bucket(await db.active_streak(conn, uid))] += 1

        DB_SIZE_BYTES.set(db_size)
        USERS_TOTAL.set(users)
        WORDS_TOTAL.set(words)
        LEARNED_TOTAL.set(learned)
        DUE_TOTAL.set(due)
        for label, _, _ in STREAK_BUCKETS:
            STREAK_DIST.labels(bucket=label).set(counts[label])
    except Exception as e:  # намеренно: сбой метрик не должен ронять приложение
        logging.error(f"metrics refresh: {e}")


# ============================================
# 5. API ENDPOINTS
# ============================================
def row_dict(row: Any) -> dict[str, Any]:
    """Граница типизации asyncpg: Record → словарь со строковыми ключами.

    PyCharm выводит у dict(Record) bytes-ключи; явная аннотация возврата
    фиксирует реальную форму данных (ключи — имена колонок).
    """
    return dict(row)  # type: ignore[return-value]


# --- Feature Flags ---
async def load_flags(force: bool = False) -> dict[str, dict[str, Any]]:
    """Загружает feature-флаги из БД с кэшем; force обновляет немедленно."""
    now = time.time()
    if not force and now - runtime.FLAGS_CACHE["ts"] < FLAGS_TTL and runtime.FLAGS_CACHE["data"]:
        return runtime.FLAGS_CACHE["data"]
    try:
        async with runtime.db_pool.acquire() as conn:
            rows = await conn.fetch("SELECT key, description, enabled, rollout FROM feature_flags")
        data = {r["key"]: {"description": r["description"], "enabled": r["enabled"], "rollout": r["rollout"]} for r in rows}
    except Exception as e: # сбой кэша флагов не дοлжен ронять приложение
        logging.error(f"load_flags: {e}")
        return runtime.FLAGS_CACHE["data"] or {}
    runtime.FLAGS_CACHE["ts"] = now
    runtime.FLAGS_CACHE["data"] = data
    return data


async def flag_enabled(user_id: int, key: str, default: bool = False) -> bool:
    """Решает, включён ли флаг для пользователя по rollout и бакету."""
    flags = await load_flags()
    f = flags.get(key)
    if f is None:
        variant = default
    else:
        variant = flag_decision(f["enabled"], f["rollout"], flag_bucket(user_id, key))
    try:
        FLAG_EVALS.labels(flag=key, variant="on" if variant else "off").inc()
    except Exception as e:
        logging.debug(f"flag_enabled: сбой чтения флага, считаем выключенным: {e}")
    return variant


# --- Инфраструктура API ---
# Отключаем встроенную телеметрию FastAPI (собирает данные о запросах)
# в пользу наших Prometheus-метрик
class _NoTelemetry:
    """Заглушка для встроенной телеметрии FastAPI."""
    @staticmethod
    def enabled() -> bool:
        return False

    async def __call__(self, *args, **kwargs) -> None:
        return None


if hasattr(api, "_native_telemetry"):
    api._native_telemetry = _NoTelemetry()


@api.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Логирует необработанное исключение и отдаёт 500 в JSON."""
    logging.exception("API error on %s", request.url.path)
    resp = JSONResponse(status_code=500, content={"error": "internal", "detail": str(exc)[:300]})
    origin = request.headers.get("origin")
    if origin:
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Access-Control-Allow-Credentials"] = "true"
        resp.headers["Vary"] = "Origin"
    return resp


APP_VERSION = settings.app_version
STARTED_AT = datetime.now().isoformat()


@api.get("/api/version")
async def get_version() -> dict:
    """Показывает, какой коммит реально задеплоен (Render подставляет RENDER_GIT_COMMIT сам)."""
    return {
        "version": APP_VERSION,
        "commit": RENDER_COMMIT[:7],
        "started_at": STARTED_AT,
    }


# --- Инициализация и здоровье ---
async def init_db() -> None:
    """Пул asyncpg + alembic-миграции + seed."""
    # 1) Миграции — синхронно, до создания пула
    await db.run_migrations()

    # 2) Async-пул для приложения (pooler 6543, без prepared statements)
    database_url = DATABASE_URL
    sslmode = settings.db_sslmode
    sep = "&" if "?" in database_url else "?"
    runtime.db_pool = await asyncpg.create_pool(  # type: ignore[misc]
        database_url + sep + f"sslmode={sslmode}",
        min_size=2, max_size=10, timeout=30, command_timeout=60,
        statement_cache_size=0,
        server_settings={'jit': 'off'},
    )

    # 3) Идемпотентный seed (feature_flags, бэкфиллы)
    from db_seed import run_seed
    await run_seed(runtime.db_pool)

    # 4) Бэкфилл level из LEVEL_SEED для слов без уровня (без LLM)
    async with runtime.db_pool.acquire() as conn:
        null_rows = await conn.fetch("SELECT id, word FROM vocabulary WHERE level IS NULL")
        seed_updates = [(LEVEL_SEED[r["word"]], r["id"]) for r in null_rows if r["word"] in LEVEL_SEED]
        if seed_updates:
            await conn.executemany("UPDATE vocabulary SET level=$1 WHERE id=$2", seed_updates)
            logging.info(f"level seed backfill: {len(seed_updates)} words")

    logging.info("Подключение к Supabase установлено (migrations applied).")


async def _reset_pool_if_needed() -> None:
    """Три провала подряд — пересоздаём пул (лечит протухшие соединения после сна Supabase/Render)."""
    runtime.HEALTH_FAILURES += 1
    if runtime.HEALTH_FAILURES < POOL_RECREATE_THRESHOLD:
        return
    runtime.HEALTH_FAILURES = 0
    logging.warning("health: recreating db pool after repeated failures")
    try:
        if runtime.db_pool:
            await runtime.db_pool.close()
    except Exception as e:
        logging.debug(f"не удалось закрыть старый пул: {e}")
    runtime.db_pool = None
    await init_db()


@api.api_route("/health", methods=["GET", "HEAD"])
async def health_check(response: Response) -> dict:
    """Проверяет доступность БД и отдаёт статус сервиса; при деградации пересоздаёт пул."""
    db_ok = False
    err = ""
    try:
        async with asyncio.timeout(HEALTH_DB_TIMEOUT):
            async with runtime.db_pool.acquire() as conn:
                await conn.fetchval("SELECT 1")
        db_ok = True
        runtime.HEALTH_FAILURES = 0
    except Exception as e:
        err = f"{type(e).__name__}: {e}"[:200]
        logging.error(f"health db error: {err}")
        await _reset_pool_if_needed()
    if not db_ok:
        response.status_code = 503
    return {
        "status": "ok" if db_ok else "degraded",
        "db": db_ok,
        "error": err,
        "time": datetime.now().isoformat(),
    }


def _init_data_secret() -> bytes:
    """Выводит HMAC-ключ для проверки initData из токена бота."""
    return hmac.new(b"WebAppData", (BOT_TOKEN or "").encode(), hashlib.sha256).digest()


def _session_secret() -> bytes:
    """Выводит HMAC-ключ для подписи сессионных токенов."""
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
    """Подписывает сессионный токен и возвращает его вместе с временем истечения."""
    exp = int(time.time()) + SESSION_TTL
    payload = f"{user_id}.{exp}"
    sig = hmac.new(_session_secret(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}", exp


def verify_session_token(token: str) -> int | None:
    """Проверяет подпись и срок токена; возвращает user_id либо None."""
    # noinspection PyBroadException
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
        # битый или просроченный токен = невалидная сессия
        return None


@api.post("/api/auth")
async def auth_telegram(req: AuthRequest) -> dict:
    """Обмен проверенного initData на сессионный токен для браузера/PWA."""
    try:
        info = validate_init_data(req.init_data)
    except ValueError as e:
        raise HTTPException(status_code=401, detail=f"invalid initData: {e}")
    token, exp = make_session_token(info["user_id"])
    cache_session(token, info["user_id"])
    return {"token": token, "user_id": info["user_id"], "expires_at": exp}


# --- TTS (озвучка) ---
@api.post("/api/vocabulary/level")
async def set_word_level(req: SetLevelRequest, user_id: int = Depends(require_user)) -> dict:
    """Ставит уровень слова вручную или сбрасывает на авто."""
    async with runtime.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT word, translation FROM vocabulary WHERE id=$1 AND user_id=$2", req.word_id, user_id
        )
    if not row:
        raise HTTPException(status_code=404, detail="word not found")
    if req.auto:
        async with runtime.db_pool.acquire() as conn:
            await conn.execute("UPDATE vocabulary SET level=NULL WHERE id=$1", req.word_id)
        lv = await ensure_level(req.word_id, row["word"], row["translation"])
    else:
        lv = clamp_level(req.level)
        async with runtime.db_pool.acquire() as conn:
            await conn.execute(
                "UPDATE vocabulary SET level=$1 WHERE id=$2 AND user_id=$3", lv, req.word_id, user_id
            )
    return {"level": lv}


@api.post("/api/vocabulary/fav")
async def set_word_fav(req: SetFavRequest, user_id: int = Depends(require_user)) -> dict:
    """Переключает избранное у слова."""
    async with runtime.db_pool.acquire() as conn:
        res = await conn.execute(
            "UPDATE vocabulary SET fav=$1 WHERE id=$2 AND user_id=$3", req.fav, req.word_id, user_id
        )
    if res == "UPDATE 0":
        raise HTTPException(status_code=404, detail="word not found")
    return {"fav": req.fav}


@api.post("/api/levels/backfill")
async def backfill_levels(user_id: int = Depends(require_user)) -> dict:
    """Присваивает уровни всем словам пользователя без уровня (seed → LLM)."""
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, word, translation FROM vocabulary WHERE user_id=$1 AND level IS NULL",
            user_id
        )
    assigned = 0
    sem = asyncio.Semaphore(3)

    async def one(r) -> None:
        nonlocal assigned
        async with sem:
            lv = await guess_level(r["word"], r["translation"])
        if lv is not None:
            async with runtime.db_pool.acquire() as inner_conn:
                await inner_conn.execute("UPDATE vocabulary SET level=$1 WHERE id=$2", lv, r["id"])
            assigned += 1

    await asyncio.gather(*(one(r) for r in rows))
    return {"assigned": assigned, "remaining": len(rows) - assigned}


@api.get("/api/relations")
async def get_relations(
    word_id: int = Query(...),
    user_id: int = Depends(require_user),
    force: bool = Query(False),
) -> dict:
    """Возвращает синонимы и антонимы, при force перегенерирует."""
    async with runtime.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, word, translation FROM vocabulary WHERE id=$1 AND user_id=$2", word_id, user_id
        )
    if not row:
        raise HTTPException(status_code=404, detail="word not found")
    return await ensure_relations(row["id"], row["word"], row["translation"], force=force)


@api.post("/api/vocabulary/relations")
async def set_relations(req: SetRelationsRequest, user_id: int = Depends(require_user)) -> dict:
    """Сохраняет синонимы и антонимы слова."""
    syn = await resolve_relation_translations(user_id, parse_relations(req.synonyms))
    ant = await resolve_relation_translations(user_id, parse_relations(req.antonyms))
    async with runtime.db_pool.acquire() as conn:
        res = await conn.execute(
            "UPDATE vocabulary SET synonyms=$1, antonyms=$2 WHERE id=$3 AND user_id=$4",
            format_relations(syn), format_relations(ant), req.word_id, user_id,
        )
    if res == "UPDATE 0":
        raise HTTPException(status_code=404, detail="word not found")
    return {"synonyms": syn, "antonyms": ant}


@api.get("/api/examples")
async def get_examples(word_id: int = Query(...), user_id: int = Depends(require_user)) -> list[dict]:
    """Возвращает примеры употребления слова."""
    async with runtime.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, word, translation FROM vocabulary WHERE id=$1 AND user_id=$2",
            word_id, user_id
        )
    if not row:
        raise HTTPException(status_code=404, detail="word not found")
    return await ensure_examples(row["id"], row["word"], row["translation"])


async def generate_voice(text: str) -> str:
    """Генерирует аудиофайл через edge_tts."""
    voice = "ko-KR-SunHiNeural"
    filename = f"voice_{uuid.uuid4().hex}.mp3"
    communicate = edge_tts.Communicate(text, voice, rate="-20%")
    await communicate.save(filename)
    TTS_GENERATED.inc()
    return filename


@asynccontextmanager
async def _voice_file(text: str) -> AsyncIterator[str]:
    """Генерирует mp3 и гарантированно удаляет его после использования."""
    path = await generate_voice(text)
    try:
        yield path
    finally:
        if os.path.exists(path):
            os.remove(path)


async def _send_voice(message: types.Message, text: str, **kwargs) -> None:
    """Озвучивает текст в ответ на сообщение."""
    async with _voice_file(text) as path:
        await message.answer_voice(voice=FSInputFile(path), **kwargs)


async def transcribe_bytes(data: bytes, filename: str, language: str | None = "ko") -> str:
    """Распознаёт речь через Groq Whisper; при ошибке возвращает пустую строку."""
    try:
        kwargs = {"model": STT_MODEL, "file": (filename, data, "audio/webm")}
        if language:
            kwargs["language"] = language
        resp = await client.audio.transcriptions.create(**kwargs)
        return (resp.text or "").strip()
    except Exception as e: # cбoй ЅTT нe дoлжен рοнять сравнение
        logging.error(f"stt: {e}")
        return ""


@api.get("/api/tts")
async def text_to_speech(text: str = Query(...), lang: str = Query("ko")) -> FileResponse:
    """Генерирует аудио: ko — корейский голос, ru — русский (для перевода в аудио-режиме)."""
    voice = "ru-RU-SvetlanaNeural" if lang == "ru" else "ko-KR-SunHiNeural"
    rate = "+0%" if lang == "ru" else "-20%"
    with tempfile.NamedTemporaryFile(delete=False, suffix='.mp3') as tmp:
        tmp_path = tmp.name
    try:
        communicate = edge_tts.Communicate(text, voice, rate=rate)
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


# --- Словарь и карточки ---
@api.get("/api/vocabulary")
async def get_vocabulary(user_id: int = Depends(require_user), topic: str | None = Query(None)) -> list[dict]:
    """Возвращает словарь пользователя, опционально по теме."""
    async with runtime.db_pool.acquire() as conn:
        if topic:
            rows = await conn.fetch(
                f"SELECT * FROM vocabulary WHERE user_id=$1 AND topic=$2 ORDER BY id DESC LIMIT {VOCABULARY_LIMIT}",
                user_id, topic
            )
        else:
            rows = await conn.fetch(
                f"SELECT * FROM vocabulary WHERE user_id=$1 ORDER BY id DESC LIMIT {VOCABULARY_LIMIT}", user_id
            )
    out = []
    for r in rows:
        d = row_dict(r)
        out.append({
            "id": d.get("id"),
            "word": d.get("word"),
            "translation": d.get("translation"),
            "next_review": str(d.get("next_review")) if d.get("next_review") else None,
            "topic": d.get("topic"),
            "synonyms": parse_relations(d.get("synonyms")),
            "antonyms": parse_relations(d.get("antonyms")),
            "level": d.get("level"),
            "fav": bool(d.get("fav")),
            "senses": parse_senses(d.get("senses")),
            "mistakes": d.get("mistakes") or 0,
        })
    return out


@api.get("/api/due-words")
async def get_due_words_api(user_id: int = Depends(require_user)) -> list[dict]:
    """Отдаёт карточки, подлежащие повторению сейчас."""
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT * FROM vocabulary WHERE user_id=$1 AND next_review <= now() "
            f"ORDER BY (CASE WHEN mistakes >= 2 THEN 0 ELSE 1 END), next_review ASC LIMIT {DUE_WORDS_LIMIT}",
            user_id
        )
    out = []
    for r in rows:
        d = row_dict(r)
        out.append({
            "id": d.get("id"),
            "word": d.get("word"),
            "translation": d.get("translation"),
            "interval": d.get("interval"),
            "next_review": str(d.get("next_review")) if d.get("next_review") else None,
            "level": d.get("level"),
        })
    return out


@api.get("/api/mistakes")
async def get_mistakes(user_id: int = Depends(require_user)) -> list[dict]:
    """Отдаёт слова с ошибками для разбора."""
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT * FROM vocabulary WHERE user_id=$1 AND mistakes >= 2 ORDER BY mistakes DESC, next_review ASC",
            user_id
        )
    out = []
    for r in rows:
        d = row_dict(r)
        out.append({
            "id": d.get("id"), "word": d.get("word"), "translation": d.get("translation"),
            "mistakes": d.get("mistakes"), "level": d.get("level"),
            "next_review": str(d.get("next_review")) if d.get("next_review") else None,
        })
    return out


@api.post("/api/pronunciation/compare")
async def pronunciation_compare(
    _user_id: int = Depends(require_user),
    target: str = Form(...),
    file: UploadFile = File(...),
) -> dict:
    """Сравнивает произношение с эталонным TTS и возвращает оценку."""
    data = await file.read()
    transcript = await transcribe_bytes(data, file.filename or "rec.webm")
    return {
        "target": target,
        "transcript": transcript,
        "accuracy": syllable_accuracy(target, transcript),
    }


async def session_beat(user_id: int, platform: str) -> None:
    """Создаёт или продлевает сессию обучения по heartbeat."""
    now = datetime.now(UTC)
    async with runtime.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT session_id, last_beat FROM session_state WHERE user_id=$1 AND platform=$2",
            user_id, platform)
        if not row or (now - row["last_beat"]) > SESSION_GAP:
            sid = await conn.fetchval(
                "INSERT INTO sessions (user_id, platform, started_at, ended_at, seconds) "
                "VALUES ($1,$2,$3,$3,0) RETURNING id",
                user_id, platform, now)
            await conn.execute(
                """INSERT INTO session_state (user_id, platform, session_id, last_beat)
                   VALUES ($1,$2,$3,$4)
                   ON CONFLICT (user_id, platform) DO UPDATE SET
                     session_id=EXCLUDED.session_id, last_beat=EXCLUDED.last_beat""",
                user_id, platform, sid, now)
            return
        await conn.execute(
            "UPDATE session_state SET last_beat=$1 WHERE user_id=$2 AND platform=$3",
            now, user_id, platform)
        await conn.execute(
            "UPDATE sessions SET ended_at=$1, "
            "seconds=GREATEST(0, EXTRACT(EPOCH FROM ($1 - started_at))::int) WHERE id=$2",
            now, row["session_id"])


@dp.update.outer_middleware()
async def session_middleware(handler, event, data) -> Any:
    """Прокидывает user_id в контекст логов для каждого апдейта бота."""
    uid = getattr(getattr(event, "from_user", None), "id", None)
    if uid:
        user_id_var.set(uid)
    if isinstance(event, types.Message) and event.from_user:
        uid = event.from_user.id
    elif isinstance(event, types.CallbackQuery) and event.from_user:
        uid = event.from_user.id
    if uid:
        try:
            await session_beat(uid, "bot")
        except Exception as e:
            logging.debug(f"session_middleware: не удалось обновить активность: {e}")
    return await handler(event, data)


@api.post("/api/session/beat")
async def session_beat_api(user_id: int = Depends(require_user), platform: str = Query("app")) -> dict:
    """Принимает heartbeat активности из Mini App или бота."""
    await session_beat(user_id, platform if platform in ("app", "bot") else "app")
    return {"ok": True}


@api.get("/api/session/stats")
async def session_stats(user_id: int = Depends(require_user)) -> dict:
    """Возвращает статистику времени обучения за сегодня и всего."""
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


# --- Упражнения и навыки ---
@api.post("/api/grammar/particles/answer")
async def particles_answer_api(req: ParticleAnswerRequest, user_id: int = Depends(require_user)) -> dict:
    """Засчитывает ответ в упражнении на частицы."""
    await db.bump_skill(user_id, "grammar", correct=req.correct)
    return {"ok": True}


@api.post("/api/pronunciation/score")
async def pronunciation_score_api(req: PronunciationScoreRequest, user_id: int = Depends(require_user)) -> dict:
    """Засчитывает оценку произношения в диапазоне 0–100."""
    score = max(0, min(100, req.score))  # кламп сохранён как в старой версии
    await db.bump_skill(user_id, "pronunciation", score=score)
    return {"ok": True}


@api.get("/api/skills")
async def get_skills(user_id: int = Depends(require_user)) -> dict:
    """Возвращает радар навыков с прогрессом по каждому."""
    async with runtime.db_pool.acquire() as conn:
        mastered = await conn.fetchval(
            "SELECT COUNT(*) FROM vocabulary WHERE user_id=$1 AND interval>=4", user_id) or 0
        recs = [row_dict(r) for r in await conn.fetch(
            "SELECT * FROM skill_points WHERE user_id=$1", user_id)]
    rows = {r["skill"]: r for r in recs}
    g, lst, p = rows.get("grammar"), rows.get("listening"), rows.get("pronunciation")
    g_score = accuracy_score(g["correct"], g["attempts"], 50) if g else 0
    l_score = accuracy_score(lst["correct"], lst["attempts"], 30) if lst else 0
    p_score = pron_skill_score(p["points"], p["attempts"]) if p else 0
    return {
        "vocab": {"score": min(100, mastered * 2), "detail": f"{mastered} слов выучено"},
        "grammar": {"score": g_score, "detail": (f"{g['correct']}/{g['attempts']} верно" if g and g["attempts"] else "нет попыток")},
        "listening": {"score": l_score, "detail": (f"{lst['correct']}/{lst['attempts']} верно" if lst and lst["attempts"] else "нет попыток")},
        "pronunciation": {"score": p_score, "detail": (f"средний балл {round(p['points']/p['attempts'])}" if p and p["attempts"] else "нет замеров")},
    }


# --- Достижения ---
async def _val_words(conn, uid: int) -> int:
    """Считает число слов в словаре пользователя."""
    return await conn.fetchval("SELECT COUNT(*) FROM vocabulary WHERE user_id=$1", uid) or 0


async def _val_topik1(conn, uid: int) -> int:
    """Считает выученные слова уровня TOPIK 1."""
    return await conn.fetchval(
        "SELECT COUNT(*) FROM vocabulary WHERE user_id=$1 AND level=1 AND interval>=4", uid
    ) or 0


async def _val_perfect(conn, uid: int) -> int:
    """Считает диктанты, пройденные без ошибок."""
    return await conn.fetchval(
        "SELECT perfect_rounds FROM dictation_stats WHERE user_id=$1", uid
    ) or 0


class AchievementMeta(TypedDict):
    """Метадостижение: тексты, порог и корутина подсчёта прогресса."""
    emoji: str
    title: str
    desc: str
    target: int
    compute: Callable[[Any, int], Awaitable[int]]


ACHIEVEMENTS: dict[str, AchievementMeta] = {
    "first_word": {"emoji": "🌱", "title": "Первое слово", "desc": "Сохраните первое слово в словарь",
                   "target": 1, "compute": _val_words},
    "words_100": {"emoji": "📚", "title": "100 слов", "desc": "Накопите 100 слов в словаре",
                  "target": 100, "compute": _val_words},
    "streak_7": {"emoji": "🔥", "title": "7 дней подряд", "desc": "Занимайтесь 7 дней без пропуска",
                 "target": 7, "compute": db.active_streak},
    "streak_30": {"emoji": "🌋", "title": "30 дней подряд", "desc": "Месяц ежедневных занятий",
                  "target": 30, "compute": db.active_streak},
    "topik1_first": {"emoji": "🥇", "title": "Первый TOPIK-1", "desc": "Выучите первое слово уровня TOPIK 1",
                     "target": 1, "compute": _val_topik1},
    "dict_perfect_10": {"emoji": "✍️", "title": "10 диктантов без ошибок",
                        "desc": "Пройдите 10 диктантов на отлично", "target": 10, "compute": _val_perfect},
}


async def _notify_achievement(user_id: int, key: str) -> None:
    """Отправляет уведомление об одном новом достижении; глушит сбои отправки."""
    try:
        m = ACHIEVEMENTS[key]
        await bot.send_message(
            user_id,
            f"{m['emoji']} <b>Достижение открыто: {m['title']}!</b>\n{m['desc']}.",
            parse_mode="HTML",
        )
    except Exception as e:  # намеренно: сбой уведомления не должен ронять оценку
        logging.error(f"achievement notify: {e}")


async def evaluate_achievements(user_id: int) -> list[dict]:
    """Считает прогресс достижений, открывает новые и уведомляет о них."""
    async with runtime.db_pool.acquire() as conn:
        owned = {r["key"]: r["unlocked_at"] for r in await conn.fetch(
            "SELECT key, unlocked_at FROM achievements WHERE user_id=$1", user_id)}
        results: list[dict] = []
        newly: list[str] = []
        for key, meta in ACHIEVEMENTS.items():
            value = await meta["compute"](conn, user_id)
            unlocked = value >= meta["target"]
            if unlocked and key not in owned:
                await conn.execute(
                    "INSERT INTO achievements (user_id, key) VALUES ($1,$2) ON CONFLICT DO NOTHING",
                    user_id, key,
                )
                owned[key] = datetime.now(UTC)
                newly.append(key)
            results.append({
                "key": key, "emoji": meta["emoji"], "title": meta["title"], "desc": meta["desc"],
                "target": meta["target"], "value": min(value, meta["target"]),
                "unlocked": key in owned,
                "unlocked_at": owned[key].isoformat() if owned.get(key) else None,
            })
    for key in newly:
        await _notify_achievement(user_id, key)
    return results


# --- Круги ---
@api.post("/api/circles/create")
async def circles_create(req: CircleCreateRequest, user_id: int = Depends(require_user)) -> dict:
    """Создаёт круг друзей и возвращает код приглашения."""
    title = (req.title or "").strip()[:CIRCLE_TITLE_MAX] or "Мой круг"
    try:
        cid, code = await db.create_circle(user_id, title, attempts=CIRCLE_CODE_ATTEMPTS)
    except RuntimeError:
        raise HTTPException(status_code=500, detail="could not create code")
    return {"circle_id": cid, "code": code, "title": title}


@api.post("/api/circles/join")
async def circles_join(req: CircleJoinRequest, user_id: int = Depends(require_user)) -> dict:
    """Присоединяет пользователя к кругу по коду."""
    code = (req.code or "").strip().upper()
    async with runtime.db_pool.acquire() as conn:
        row = await conn.fetchrow("SELECT id, title FROM friend_circles WHERE code=$1", code)
        if not row:
            raise HTTPException(status_code=404, detail="circle not found")
        await conn.execute(
            "INSERT INTO circle_members (circle_id, user_id) VALUES ($1,$2) ON CONFLICT DO NOTHING",
            row["id"], user_id,
        )
    return {"circle_id": row["id"], "title": row["title"], "code": code}


@api.post("/api/circles/name")
async def circles_name(req: CircleNameRequest, user_id: int = Depends(require_user)) -> dict:
    """Обновляет отображаемое имя пользователя в кругах."""
    name = (req.name or "").strip()[:DISPLAY_NAME_MAX]
    if not name:
        raise HTTPException(status_code=400, detail="empty name")
    async with runtime.db_pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO user_settings (user_id, display_name) VALUES ($1,$2)
               ON CONFLICT (user_id) DO UPDATE SET display_name=EXCLUDED.display_name""",
            user_id, name,
        )
    return {"name": name}


@api.get("/api/circles/mine")
async def circles_mine(user_id: int = Depends(require_user)) -> list:
    """Возвращает круги, в которых состоит пользователь."""
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT c.id, c.code, c.title, c.owner_id,
                      (SELECT COUNT(*) FROM circle_members m WHERE m.circle_id = c.id) AS members
               FROM circle_members m JOIN friend_circles c ON c.id = m.circle_id
               WHERE m.user_id=$1 ORDER BY c.id""",
            user_id
        )
    return [dict(r) for r in rows]


@api.get("/api/circles/leaderboard")
async def circles_leaderboard(
    circle_id: int = Query(...),
    user_id: int = Depends(require_user),
    period: str = Query("week"),
) -> list[dict]:
    """Строит таблицу лидеров круга за период."""
    async with runtime.db_pool.acquire() as conn:
        member = await conn.fetchval(
            "SELECT 1 FROM circle_members WHERE circle_id=$1 AND user_id=$2", circle_id, user_id
        )
        if not member:
            raise HTTPException(status_code=403, detail="not a member")
        rows = await conn.fetch("""
            SELECT
                u.user_id,
                u.display_name,
                COALESCE(v.w, 0) as words,
                COALESCE(v.l, 0) as learned,
                COALESCE(a_week.week_actions, 0) as week,
                COALESCE(a_total.total_actions, 0) as total,
                COALESCE(ach.count, 0) as ach,
                COALESCE(ds.perfect_rounds, 0) as perfect
            FROM circle_members m
            LEFT JOIN user_settings u ON u.user_id = m.user_id
            LEFT JOIN (
                SELECT user_id,
                       COUNT(*) as w,
                       COUNT(*) FILTER (WHERE interval >= 4) as l
                FROM vocabulary
                GROUP BY user_id
            ) v ON v.user_id = m.user_id
            LEFT JOIN (
                SELECT user_id, SUM(actions) as week_actions
                FROM activity
                WHERE day >= (now() AT TIME ZONE 'UTC')::date - 6
                GROUP BY user_id
            ) a_week ON a_week.user_id = m.user_id
            LEFT JOIN (
                SELECT user_id, SUM(actions) as total_actions
                FROM activity
                GROUP BY user_id
            ) a_total ON a_total.user_id = m.user_id
            LEFT JOIN (
                SELECT user_id, COUNT(*) as count
                FROM achievements
                GROUP BY user_id
            ) ach ON ach.user_id = m.user_id
            LEFT JOIN dictation_stats ds ON ds.user_id = m.user_id
            WHERE m.circle_id = $1
        """, circle_id)
    out = []
    for r in rows:
        uid = r["user_id"]
        out.append({
            "user_id": uid,
            "name": r["display_name"] or f"Игрок {uid % 1000}",
            "words": r["words"], "learned": r["learned"],
            "week": r["week"], "total": r["total"],
            "ach": r["ach"], "perfect": r["perfect"],
            "xp": compute_xp(r["learned"], r["total"], r["ach"], r["perfect"]),
        })
    sort_field = "week" if period == "week" else "xp"
    out.sort(key=lambda item: item[sort_field], reverse=True)
    for rank, entry in enumerate(out, 1):
        entry["rank"] = rank
    return out


# --- Отчёты и аналитика ---
@api.get("/api/report")
async def api_report(user_id: int = Depends(require_user), period: str = Query("week")) -> dict:
    """Отдаёт отчёт за неделю или месяц."""
    days = 30 if period == "month" else 7
    rep = await reports.compute_report(user_id, days)
    rep["label"] = "Месячный отчёт" if days == 30 else "Недельный отчёт"
    return rep


@api.get("/api/forecast")
async def api_forecast(user_id: int = Depends(require_user)) -> dict:
    """Считает прогноз достижения цели по текущему темпу."""
    mastered, total = await db.snapshot_today(user_id)
    pace, window, source = await db.mastered_pace(user_id)
    async with runtime.db_pool.acquire() as conn:
        goal = await conn.fetchval("SELECT goal_words FROM user_settings WHERE user_id=$1", user_id) or GOAL_WORDS_DEFAULT
    days = forecast_days(mastered, goal, pace)
    eta = (datetime.now(UTC).date() + timedelta(days=days)) if days else None
    too_far = days is not None and days > FORECAST_TOO_FAR_DAYS
    return {
        "goal": goal, "mastered": mastered, "total": total,
        "pace": round(pace, 2), "window_days": window, "pace_source": source,
        "days_left": days, "eta_date": eta.isoformat() if eta else None,
        "achieved": mastered >= goal,
        "too_far": too_far,
        "required_365": round((goal - mastered) / FORECAST_CALC_DAYS[0], 2),
        "required_180": round((goal - mastered) / FORECAST_CALC_DAYS[1], 2),
    }


@api.post("/api/forecast/goal")
async def api_forecast_goal(req: ForecastGoalRequest, user_id: int = Depends(require_user)) -> dict:
    """Сохраняет цель по числу слов."""
    goal = req.goal
    if goal < 1 or goal > GOAL_WORDS_MAX:
        raise HTTPException(status_code=400, detail="bad goal")
    async with runtime.db_pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO user_settings (user_id, goal_words) VALUES ($1,$2)
               ON CONFLICT (user_id) DO UPDATE SET goal_words=EXCLUDED.goal_words""",
            user_id, goal,
        )
    return {"goal": goal}


@api.get("/api/achievements")
async def get_achievements(user_id: int = Depends(require_user)) -> list[dict]:
    """Возвращает достижения с прогрессом."""
    return await evaluate_achievements(user_id)


@api.get("/api/activity")
async def get_activity(user_id: int = Depends(require_user), days: int = Query(365)) -> list:
    """Отдаёт активность по дням для heatmap."""
    days = max(7, min(366, days))
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT day, actions FROM activity "
            "WHERE user_id=$1 AND day >= (now() AT TIME ZONE 'UTC')::date - $2::int ORDER BY day",
            user_id, days
        )
    return [{"day": r["day"].isoformat(), "actions": r["actions"]} for r in rows]


@api.get("/api/widget")
async def api_widget(user_id: int = Depends(require_user)) -> dict:
    """Отдаёт компактную сводку для виджета."""
    async with runtime.db_pool.acquire() as conn:
        day = await db.user_local_day(conn, user_id)
    wd = await get_or_create_wordday(user_id, day)
    mastered, total = await db.snapshot_today(user_id)
    async with runtime.db_pool.acquire() as conn:
        streak = await db.active_streak(conn, user_id)
        due = await conn.fetchval(
            "SELECT COUNT(*) FROM vocabulary WHERE user_id=$1 AND next_review <= now()", user_id)
        goal = await conn.fetchval(
            "SELECT goal_words FROM user_settings WHERE user_id=$1", user_id) or GOAL_WORDS_DEFAULT
    return {
        "word": wd.get("word"), "translation": wd.get("translation"),
        "etymology": wd.get("etymology"), "example_kr": wd.get("example_kr"),
        "example_ru": wd.get("example_ru"),
        "streak": streak, "due": due or 0,
        "mastered": mastered, "total": total, "goal": goal,
        "day": day.isoformat(),
    }


# ============================================
# 6. КОНТЕНТ, ОБУЧЕНИЕ И АДМИН-API
# ============================================
# --- Хелперы пакетов ---
def _pack_progress(words: list[str], have: dict) -> dict:
    """Считает total/added/learned для набора слов по словарю пользователя."""
    return {
        "total": len(words),
        "added": sum(1 for w in words if w in have),
        "learned": sum(1 for w in words if have.get(w, 0) >= 4),
    }


async def _add_pack_words(conn, user_id: int, words: list[tuple]) -> int:
    """Добавляет отсутствующие слова (kr, ru, level); возвращает число добавленных."""
    if not words:
        return 0
    existing = {r.get("word") for r in await conn.fetch(
        "SELECT word FROM vocabulary WHERE user_id=$1 AND word = ANY($2::text[])",
        user_id, [w[0] for w in words])}
    fresh, seen = [], set()
    for kr, ru, lv in words:
        if kr not in existing and kr not in seen:
            seen.add(kr)
            fresh.append((user_id, kr, ru, guess_topic(kr, ru), lv))
    if fresh:
        await conn.executemany(
            "INSERT INTO vocabulary (user_id, word, translation, topic, level, next_review) "
            "VALUES ($1,$2,$3,$4,$5, now())", fresh)
    return len(fresh)


# --- Видео-разборы ---
@api.get("/api/videos")
async def api_videos(_user_id: int = Depends(require_user), level: int = Query(0)) -> list[dict]:
    """Отдаёт видео-разборы с закреплёнными ссылками."""
    async with runtime.db_pool.acquire() as conn:
        pin_rows = [row_dict(r) for r in await conn.fetch(
            "SELECT lesson_id, url, title FROM video_pins")]
    pins = {r["lesson_id"]: r for r in pin_rows}
    out = []
    for lsn in VIDEO_LESSONS:
        if level and lsn["level"] != level:
            continue
        pin = pins.get(lsn["id"])
        ch = VIDEO_CHANNELS[lsn["channel"]]
        out.append({
            **lsn,
            "url": lesson_url(lsn, pin["url"] if pin else None),
            "pinned": bool(pin),
            "pin_title": pin["title"] if pin else None,
            "channel_name": ch["name"], "channel_url": ch["url"], "channel_lang": ch["lang"],
        })
    return out


@api.post("/api/videos/pin")
async def api_video_pin(req: VideoPinRequest, user_id: int = Depends(require_user)) -> dict:
    """Закрепляет ссылку на видео за уроком (админ)."""
    if not is_admin(user_id):
        raise HTTPException(status_code=403, detail="admin only")
    lid, url, title = req.lesson_id.strip(), req.url.strip(), req.title.strip()
    if lid not in {lsn["id"] for lsn in VIDEO_LESSONS}:
        raise HTTPException(status_code=404, detail="lesson not found")
    if not (url.startswith("https://") and is_youtube_url(url)):
        raise HTTPException(status_code=400, detail="bad url")
    await db.pin_video(lid, url, title, user_id)
    return {"ok": True}


# --- Дорамы ---
@api.get("/api/dramas")
async def list_dramas(user_id: int = Depends(require_user)) -> list[dict]:
    """Отдаёт дорамы-паки с прогрессом."""
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch("SELECT word, interval FROM vocabulary WHERE user_id=$1", user_id)
    have = {r["word"]: r["interval"] for r in rows}
    out = []
    for did, d in DRAMA_PACKS.items():
        words = [w[0] for w in d["words"]]
        out.append({"id": did, "title": d["title"], "emoji": d["emoji"], "desc": d["desc"],
                    "total": len(words),
                    "added": sum(1 for w in words if w in have),
                    "learned": sum(1 for w in words if have.get(w, 0) >= 4),
                    **_pack_progress(words, have)})
    return out


@api.get("/api/drama")
async def drama_detail(drama_id: str = Query(...), user_id: int = Depends(require_user)) -> dict:
    """Отдаёт слова и сцены выбранной дорамы."""
    d = DRAMA_PACKS.get(drama_id)
    if not d:
        raise HTTPException(status_code=404, detail="drama not found")
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch("SELECT word FROM vocabulary WHERE user_id=$1", user_id)
    have = {r["word"] for r in rows}
    return {
        "id": drama_id, "title": d["title"], "emoji": d["emoji"], "desc": d["desc"],
        "words": [
            {"word": kr, "translation": ru, "level": lv, "episode": ep,
             "line_kr": lkr, "line_ru": lru, "scene": sc, "added": kr in have}
            for kr, ru, lv, ep, lkr, lru, sc in d["words"]
        ],
    }


@api.post("/api/dramas/learn")
async def learn_drama(req: DramaLearnRequest, user_id: int = Depends(require_user)) -> dict:
    """Добавляет слова дорамы в словарь и сохраняет сцены."""
    d = DRAMA_PACKS.get(req.drama_id)
    if not d:
        raise HTTPException(status_code=404, detail="drama not found")
    words = d["words"][:req.limit] if req.limit else d["words"]
    added = 0
    async with runtime.db_pool.acquire() as conn:
        added = await _add_pack_words(conn, user_id, [(w[0], w[1], w[2]) for w in words])
        await conn.executemany(
            """INSERT INTO drama_scenes (user_id, word, drama_id, episode, line_kr, line_ru, scene)
               VALUES ($1,$2,$3,$4,$5,$6,$7)
               ON CONFLICT (user_id, word) DO UPDATE SET
                 drama_id=EXCLUDED.drama_id, episode=EXCLUDED.episode,
                 line_kr=EXCLUDED.line_kr, line_ru=EXCLUDED.line_ru, scene=EXCLUDED.scene""",
            [(user_id, kr, req.drama_id, ep, lkr, lru, sc) for kr, ru, lv, ep, lkr, lru, sc in words],
        )
    await db.bump_activity(user_id, added)
    return {"added": added, "skipped": len(words) - added, "total": len(d["words"])}


@api.get("/api/drama/scene")
async def drama_scene(word: str = Query(...), user_id: int = Depends(require_user)) -> dict:
    """Возвращает сцену, в которой встречалось слово."""
    async with runtime.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM drama_scenes WHERE user_id=$1 AND word=$2", user_id, word.strip())
    if row:
        d = DRAMA_PACKS.get(row["drama_id"], {})
        return {"drama_id": row["drama_id"], "drama_title": d.get("title", row["drama_id"]),
                "word": row["word"], "episode": row["episode"], "line_kr": row["line_kr"],
                "line_ru": row["line_ru"], "scene": row["scene"]}
    return drama_scene_lookup(word) or {}


# --- Сезонные темы ---
@api.get("/api/season")
async def api_season(user_id: int = Depends(require_user)) -> dict:
    """Отдаёт сезонные темы с прогрессом."""
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch("SELECT word, interval FROM vocabulary WHERE user_id=$1", user_id)
        day = await db.user_local_day(conn, user_id)
    have = {r["word"]: r["interval"] for r in rows}
    holidays = []
    for hid, h in HOLIDAYS.items():
        words = [w[0] for w in h["words"]]
        holidays.append({
            "id": hid, "title": h["title"], "emoji": h["emoji"], "date_desc": h["date_desc"],
            "desc": h["desc"], "greeting": h["greeting"], "traditions": h["traditions"],
            "total": len(words),
            "added": sum(1 for w in words if w in have),
            "learned": sum(1 for w in words if have.get(w, 0) >= 4),
            **_pack_progress(words, have)
        })
    return {"today": day.isoformat(), "active": holiday_today(day),
            "next": next_holiday(day), "holidays": holidays}


@api.get("/api/season/holiday")
async def api_season_holiday(holiday_id: str = Query(...), user_id: int = Depends(require_user)) -> dict:
    """Отдаёт детали праздника и его слова."""
    h = HOLIDAYS.get(holiday_id)
    if not h:
        raise HTTPException(status_code=404, detail="holiday not found")
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch("SELECT word FROM vocabulary WHERE user_id=$1", user_id)
    have = {r["word"] for r in rows}
    return {"id": holiday_id, **{k: h[k] for k in ("title", "emoji", "date_desc", "desc", "greeting", "traditions")},
            "words": [{"word": kr, "translation": ru, "level": lv, "added": kr in have} for kr, ru, lv in h["words"]]}


@api.post("/api/season/learn")
async def learn_season(req: SeasonLearnRequest, user_id: int = Depends(require_user)) -> dict:
    """Добавляет слова праздника в словарь."""
    h = HOLIDAYS.get(req.holiday_id)
    if not h:
        raise HTTPException(status_code=404, detail="holiday not found")
    words = h["words"][:req.limit] if req.limit else h["words"]
    async with runtime.db_pool.acquire() as conn:
        added = await _add_pack_words(conn, user_id, words)
    await db.bump_activity(user_id, added)
    return {"added": added, "skipped": len(words) - added, "total": len(h["words"])}


# --- Культурные справки (api, этикет, уровни вежливости) ---
@api.get("/api/culture")
async def api_culture(word: str = Query(...), _user_id: int = Depends(require_user)) -> dict:
    """Отдаёт культурную справку о слове и уровне речи."""
    d = await get_culture(word)
    d["speech_label"] = _speech_label(d)
    return d


async def get_culture(word: str) -> dict:
    """Возвращает культурную справку: seed, кэш или LLM."""
    w = (word or "").strip()
    if w in CULTURE_SEED:
        speech, note = CULTURE_SEED[w]
        return {"word": w, "speech": speech, "note": note, "source": "seed"}
    async with runtime.db_pool.acquire() as conn:
        row = await conn.fetchrow("SELECT speech, note FROM culture_notes WHERE word=$1", w)
    if row:
        return {"word": w, "speech": row["speech"], "note": row["note"], "source": "cache"}
    prompt = culture_prompt(w)
    raw = await cached_chat(
        [{"role": "user", "content": prompt}],
        cache_parts=(w, "culture"), temperature=0.4, max_tokens=300)
    speech, note = "mixed", ""
    m = re.search(r"{.*}", raw, re.S)
    if m:
        try:
            d = json.loads(m.group(0))
            speech = d.get("speech", "mixed")
            note = d.get("note", "")
        except Exception as e:
            logging.debug(f"get_culture: не разобрали ответ LLM, отдаём заглушку: {e}")
    if note:
        async with runtime.db_pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO culture_notes (word, speech, note) VALUES ($1,$2,$3)
                   ON CONFLICT (word) DO UPDATE SET speech=EXCLUDED.speech, note=EXCLUDED.note""",
                w, speech, note)
    return {"word": w, "speech": speech, "note": note or "Справка недоступна.", "source": "llm"}


# --- Пакеты слов ---
@api.get("/api/packs")
async def list_packs(user_id: int = Depends(require_user)) -> list[dict]:
    """Отдаёт тематические пакеты слов с прогрессом."""
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch("SELECT word, interval FROM vocabulary WHERE user_id=$1", user_id)
    have = {r["word"]: r["interval"] for r in rows}
    out = []
    for pid, p in WORD_PACKS.items():
        words = [w[0] for w in p["words"]]
        out.append({
            "id": pid, "title": p["title"], "emoji": p["emoji"], "desc": p["desc"],
            "total": len(words),
            "added": sum(1 for w in words if w in have),
            "learned": sum(1 for w in words if have.get(w, 0) >= 4),
            **_pack_progress(words, have)
        })
    return out


@api.post("/api/packs/learn")
async def learn_pack(req: PackLearnRequest, user_id: int = Depends(require_user)) -> dict:
    """Добавляет слова пакета в словарь."""
    p = WORD_PACKS.get(req.pack_id)
    if not p:
        raise HTTPException(status_code=404, detail="pack not found")
    words = p["words"][:req.limit] if req.limit else p["words"]
    async with runtime.db_pool.acquire() as conn:
        added = await _add_pack_words(conn, user_id, words)
    await db.bump_activity(user_id, added)
    return {"added": added, "skipped": len(words) - added, "total": len(p["words"])}


# --- Админ: мониторинг, флаги, метрики, Sentry ---
@api.get("/api/monitor/status")
async def monitor_status(user_id: int = Depends(require_user)) -> dict:
    """Отдаёт состояние мониторинга (админ)."""
    if not is_admin(user_id):
        raise HTTPException(status_code=403, detail="admin only")
    return {
        **runtime.MON,
        "uptime_s": int(time.time() - START_TIME),
        "webhook": USE_WEBHOOK,
        "threshold": MONITOR_FAIL_THRESHOLD,
        "scheduler_running": scheduler.running,
    }


@dp.message(Command("flags"))
async def flags_list_cmd(message: types.Message) -> None:
    """Показывает список feature-флагов (админ)."""
    user = message.from_user
    if user is None:
        return
    if not is_admin(user.id):
        await message.answer("⛔ Доступ запрещён.")
        return
    flags = await load_flags(force=True)
    if not flags:
        await message.answer("🚩 Флагов пока нет. Создай: /flag <key> <on|off|0-100> [описание]")
        return
    lines = [
        f"🚩 <b>{k}</b>: {'вкл' if v['enabled'] else 'выкл'} · раскатка {v['rollout']}% · {v['description'] or '—'}"
        for k, v in flags.items()
    ]
    await message.answer("\n".join(lines), parse_mode="HTML")


@dp.message(Command("flag"))
async def flag_set_cmd(message: types.Message) -> None:
    """Создаёт или обновляет feature-флаг (админ)."""
    user = message.from_user
    if user is None:
        return
    if not is_admin(user.id):
        await message.answer("⛔ Доступ запрещён.")
        return
    parts = (message.text or "").split()
    if len(parts) < 3:
        await message.answer("Использование: /flag <key> <on|off|0-100> [описание]")
        return
    key, val = parts[1].lower(), parts[2].lower()
    desc = " ".join(parts[3:])[:200]
    if not re.fullmatch(r"[a-z0-9_]{1,40}", key):
        await message.answer("⚠️ key: латиница/цифры/_, до 40 символов.")
        return
    if val in ("on", "off"):
        enabled, rollout = val == "on", 100
    elif val.isdigit():
        enabled, rollout = True, max(0, min(100, int(val)))
    else:
        await message.answer("⚠️ value: on | off | число 0-100.")
        return
    await db.set_flag(key, desc, enabled, rollout)
    await load_flags(force=True)
    await message.answer(f"✅ Флаг <b>{key}</b>: {'вкл' if enabled else 'выкл'}, раскатка {rollout}%.", parse_mode="HTML")


@dp.message(Command("hello"))
async def hello_ab_cmd(message: types.Message) -> None:
    """Отдаёт вариант A/B-эксперимента приветствия."""
    user = message.from_user
    if user is None:
        return
    uid = user.id
    if await flag_enabled(uid, "experiment_hello"):
        await message.answer("안녕하세요! 🌞 Рад тебя видеть — вариант B.")
    else:
        await message.answer("Привет! 👋 Рад тебя видеть — вариант A.")


@dp.message(Command("sentry_test"))
async def sentry_test_command(message: types.Message) -> None:
    """Отправляет тестовое событие в Sentry (админ)."""
    user = message.from_user
    if user is None:
        return
    if not is_admin(user.id):
        await message.answer("⛔ Доступ запрещён.")
        return
    if not runtime.SENTRY_ENABLED:
        await message.answer("Sentry выключен: SENTRY_DSN не задан в Render → Environment.")
        return
    parts = (message.text or "").split(maxsplit=1)
    mode = parts[1].strip().lower() if len(parts) > 1 else "message"
    if mode == "raise":
        raise RuntimeError("Sentry probe: unhandled aiogram handler exception")
    try:
        raise ValueError("Sentry probe: captured bot exception")
    except ValueError as e:
        # намеренно: ошибка аргумента уходит в Sentry как probe
        capture_exception(e, source="probe", user_id=user.id)
    capture_message("Sentry probe: bot message", level="info", source="probe", user_id=user.id)
    import sentry_sdk
    sentry_sdk.flush(10)
    await message.answer("✅ Отправлено в Sentry: message + exception (source=probe).")


@api.get("/metrics")
async def metrics_endpoint(request: Request) -> Response:
    """Отдаёт Prometheus-метрики по токену."""
    auth = request.headers.get("Authorization", "")
    token = request.query_params.get("token", "")
    if METRICS_TOKEN and auth != f"Bearer {METRICS_TOKEN}" and token != METRICS_TOKEN:
        raise HTTPException(status_code=403, detail="metrics forbidden")
    await refresh_db_metrics()
    UPTIME.set(time.time() - START_TIME)
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


@api.get("/api/flags/me")
async def api_flags_me(user_id: int = Depends(require_user)) -> dict:
    """Возвращает решения по флагам для текущего пользователя."""
    flags = await load_flags()
    return {k: flag_decision(f["enabled"], f["rollout"], flag_bucket(user_id, k)) for k, f in flags.items()}


@api.get("/api/flags")
async def api_flags_list(user_id: int = Depends(require_user)) -> list:
    """Отдаёт все feature-флаги (админ)."""
    if not is_admin(user_id):
        raise HTTPException(status_code=403, detail="admin only")
    flags = await load_flags(force=True)
    return [{"key": k, **v} for k, v in flags.items()]


@api.post("/api/flags")
async def api_flags_set(req: FlagSetRequest, user_id: int = Depends(require_user)) -> dict:
    """Создаёт или обновляет feature-флаг (админ)."""
    if not is_admin(user_id):
        raise HTTPException(status_code=403, detail="admin only")
    await db.set_flag(req.key, req.description, req.enabled, req.rollout)
    await load_flags(force=True)
    return {"ok": True, "key": req.key, "enabled": req.enabled, "rollout": req.rollout}


@api.get("/api/monitor/ratelimit")
async def monitor_ratelimit(user_id: int = Depends(require_user)) -> dict:
    """Отдаёт срез активных лимитов (админ)."""
    if not is_admin(user_id):
        raise HTTPException(status_code=403, detail="admin only")
    top = sorted(((k, len(v)) for k, v in runtime.RATE.items()), key=lambda x: -x[1])[:20]
    return {"limits": RATE_LIMITS, "active_keys": len(runtime.RATE), "top": [{"key": k, "count": c} for k, c in top]}


# --- Слово дня ---
@api.get("/api/wordday")
async def api_wordday(user_id: int = Depends(require_user)) -> dict:
    """Возвращает слово дня пользователя."""
    async with runtime.db_pool.acquire() as conn:
        day = await db.user_local_day(conn, user_id)
    wd = await get_or_create_wordday(user_id, day)
    return {k: wd.get(k) for k in ("word", "translation", "etymology", "culture", "example_kr", "example_ru")}


@api.post("/api/wordday/learn")
async def api_wordday_learn(user_id: int = Depends(require_user)) -> dict:
    """Добавляет слово дня в словарь."""
    async with runtime.db_pool.acquire() as conn:
        day = await db.user_local_day(conn, user_id)
    wd = await get_or_create_wordday(user_id, day)
    topic = guess_topic(wd["word"], wd["translation"])
    seed_level = LEVEL_SEED.get(wd["word"])
    wid = await db.save_word(user_id, wd["word"], wd["translation"], topic, seed_level)
    if wid:
        _enrich_word(wid, wd["word"], wd["translation"], seed_level)
    return {"success": True, "word": wd["word"]}


# --- SRS ---
@api.post("/api/update-srs")
async def update_srs_api(req: UpdateSRSRequest, identity: int = Depends(require_user)) -> dict:
    """Применяет SM-2 к слову по результату ответа."""
    user_id = identity
    kind = "almost" if req.almost else ("correct" if req.is_correct else "wrong")
    quality = compute_quality(kind, req.response_ms)
    async with runtime.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT interval, ef, reps, mistakes FROM vocabulary WHERE id=$1 AND user_id=$2",
            req.word_id, user_id,
        )
        if not row:
            raise HTTPException(status_code=404, detail="Word not found")
        ef, reps, interval = sm2_next(row["ef"] or 2.5, row["reps"] or 0, row["interval"] or 1, quality)
        mistakes = (row["mistakes"] or 0) + (1 if is_mistake(quality) else 0)
        next_review = datetime.now(UTC) + timedelta(days=interval)
        await conn.execute(
            "UPDATE vocabulary SET interval=$1, next_review=$2, ef=$3, reps=$4, mistakes=$5 WHERE id=$6 AND user_id=$7",
            interval, next_review, ef, reps, mistakes, req.word_id, user_id,
        )
    return {"success": True, "quality": quality, "ef": ef, "reps": reps,
            "interval": interval, "mistakes": mistakes}


# --- Статистика ---
@api.get("/api/stats")
async def get_stats(user_id: int = Depends(require_user)) -> dict:
    """Возвращает статистику обучения."""
    async with runtime.db_pool.acquire() as conn:
        total = await conn.fetchval("SELECT COUNT(*) FROM vocabulary WHERE user_id = $1", user_id) or 0
        due = await conn.fetchval("SELECT COUNT(*) FROM vocabulary WHERE user_id = $1 AND next_review <= now()",
                                  user_id) or 0
        # Streak
        streak = await db.active_streak(conn, user_id)
        today = datetime.now(UTC).date()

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

        try:
            lvl_rows = await conn.fetch(
                "SELECT level, COUNT(*) AS total, "
                "COUNT(*) FILTER (WHERE interval >= 4) AS learned, "
                "COUNT(*) FILTER (WHERE next_review <= now()) AS due "
                "FROM vocabulary WHERE user_id = $1 GROUP BY level ORDER BY level",
                user_id
            )
            levels = [
                {"level": r["level"], "total": r["total"], "learned": r["learned"], "due": r["due"]}
                for r in lvl_rows
            ]
        except Exception as e:
            logging.error(f"stats levels: {e}")
            levels = []
        return {"total": total, "due_today": due, "streak": streak, "weekly": weekly, "levels": levels}


# --- Челлендж (серверный прогресс) ---
@api.get("/api/challenge")
async def get_challenge(user_id: int = Depends(require_user)) -> dict:
    """Текущий прогресс челленджа за локальный день пользователя."""
    async with runtime.db_pool.acquire() as conn:
        await conn.execute(db.ENSURE_USER_SQL, user_id)
        day = await db.user_local_day(conn, user_id)
        row = await conn.fetchrow(
            "SELECT completed FROM user_challenge WHERE user_id = $1 AND day = $2",
            user_id, day
        )
        return challenge_payload(row["completed"] if row else 0, day)


@api.post("/api/challenge/complete")
async def complete_challenge(identity: int = Depends(require_user)) -> dict:
    """+1 задание за сегодня; тело не нужно — прогресс считается на сервере."""
    user_id = identity
    async with runtime.db_pool.acquire() as conn:
        await conn.execute(db.ENSURE_USER_SQL, user_id)
        day = await db.user_local_day(conn, user_id)
        row = await conn.fetchrow(
            """INSERT INTO user_challenge (user_id, day, completed)
               VALUES ($1, $2, 1)
               ON CONFLICT (user_id, day)
               DO UPDATE SET completed = LEAST(user_challenge.completed + 1, $3),
                             updated_at = now()
               RETURNING completed""",
            user_id, day, CHALLENGE_GOAL,
        )
        return challenge_payload(row["completed"], day)


# --- Экспорт / импорт словаря ---
EXPORT_COLUMNS = ["word", "translation", "interval", "next_review", "created_at", "topic", "synonyms", "antonyms", "level", "fav", "ef", "reps"]


@api.get("/api/export")
async def export_vocabulary(user_id: int = Depends(require_user), fmt: str = Query("json", alias="format")) -> Response:
    """Полная выгрузка словаря пользователя файлом (CSV или JSON)."""
    if fmt not in ("csv", "json"):
        raise HTTPException(status_code=400, detail="format must be csv or json")
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch(
            f"SELECT {', '.join(EXPORT_COLUMNS)} FROM vocabulary WHERE user_id = $1 ORDER BY id",
            user_id
        )
    stamp = datetime.now(UTC).date().isoformat()
    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(EXPORT_COLUMNS)
        for r in rows:
            writer.writerow([
                r["word"], r["translation"], r["interval"],
                r["next_review"].isoformat() if r["next_review"] else "",
                r["created_at"].isoformat() if r["created_at"] else "",
                r["topic"] or "",
                relations_to_text(parse_relations(r["synonyms"])),
                relations_to_text(parse_relations(r["antonyms"])),
                r["level"] if r["level"] is not None else "",
                1 if r["fav"] else 0,
                r["ef"], r["reps"],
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
                "topic": r["topic"],
                "synonyms": parse_relations(r["synonyms"]),
                "antonyms": parse_relations(r["antonyms"]),
                "level": r["level"],
                "fav": bool(r["fav"]),
                "ef": r["ef"], "reps": r["reps"],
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
async def import_vocabulary(req: ImportRequest, identity: int = Depends(require_user)) -> dict:
    """Пакетный импорт: merge = upsert по слову, replace = полная замена словаря пользователя."""
    user_id = identity
    if len(req.words) > IMPORT_MAX_WORDS:
        raise HTTPException(status_code=400, detail=f"Too many words (max {IMPORT_MAX_WORDS})")

    parsed, seen, skipped = [], set(), 0
    for item in req.words:
        p = parse_import_word(item.model_dump())
        if not p or p["word"] in seen:
            skipped += 1
            continue
        seen.add(p["word"])
        parsed.append(p)

    async with runtime.db_pool.acquire() as conn:
        async with conn.transaction():
            if req.mode == "replace":
                await conn.execute("DELETE FROM vocabulary WHERE user_id = $1", user_id)
            await conn.executemany(
                """INSERT INTO vocabulary (user_id, word, translation, interval, next_review, topic, synonyms, antonyms, level, fav, ef, reps)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
                   ON CONFLICT (user_id, word)
                   DO UPDATE SET translation = EXCLUDED.translation,
                                 interval = EXCLUDED.interval,
                                 next_review = EXCLUDED.next_review,
                                 topic = EXCLUDED.topic,
                                 synonyms = COALESCE(EXCLUDED.synonyms, vocabulary.synonyms),
                                 antonyms = COALESCE(EXCLUDED.antonyms, vocabulary.antonyms),
                                 level = COALESCE(EXCLUDED.level, vocabulary.level),
                                 fav = COALESCE(EXCLUDED.fav, vocabulary.fav),
                                 ef = COALESCE(EXCLUDED.ef, vocabulary.ef),
                                 reps = COALESCE(EXCLUDED.reps, vocabulary.reps)""",
                [(user_id, p["word"], p["translation"], p["interval"], p["next_review"],
                  p["topic"], p["synonyms"], p["antonyms"], p["level"], p["fav"], p["ef"], p["reps"])
                 for p in parsed],
            )
    return {"imported": len(parsed), "skipped": skipped, "mode": req.mode}


# --- Диктант (Mini App) ---
def _prune_rounds() -> None:
    """Удаляет раунды диктанта старше DICTATION_ROUND_TTL."""
    cutoff = time.time() - DICTATION_ROUND_TTL
    for k in [k for k, v in runtime.DICTATION_ROUNDS.items() if v["ts"] < cutoff]:
        runtime.DICTATION_ROUNDS.pop(k, None)


@api.get("/api/dictation/next")
async def dictation_next(user_id: int = Depends(require_user)) -> dict:
    """Выдаёт следующее слово диктанта и создаёт раунд."""
    _prune_rounds()
    word, translation = await jobs.pick_dictation_word(user_id)
    rid = uuid.uuid4().hex
    runtime.DICTATION_ROUNDS[rid] = {"user_id": user_id, "word": word, "translation": translation, "ts": time.time(), "mistakes": 0, "pos": 0}
    return {"round_id": rid, "syllables": len(normalize_hangul(word)), "translation": translation}


@api.get("/api/dictation/audio")
async def dictation_audio(round_id: str = Query(...), user_id: int = Depends(require_user)) -> FileResponse:
    """Отдаёт аудио слова текущего раунда диктанта."""
    r = runtime.DICTATION_ROUNDS.get(round_id)
    if r is None or r["user_id"] != user_id:
        raise HTTPException(status_code=404, detail="round not found")
    path = await generate_voice(r["word"])
    return FileResponse(path, media_type="audio/mpeg", filename="dictation.mp3",
                        background=BackgroundTask(os.remove, path))


@api.post("/api/dictation/check")
async def dictation_check(req: DictationCheckRequest, user_id: int = Depends(require_user)) -> dict:
    """Проверяет ответ диктанта и продвигает раунд."""
    answer = normalize_hangul(req.answer)
    rnd = runtime.DICTATION_ROUNDS.get(req.round_id)
    if rnd is None or rnd["user_id"] != user_id:
        raise HTTPException(status_code=404, detail="round not found")
    words = rnd.get("words") or [{"kr": rnd.get("word", ""), "ru": rnd.get("translation", "")}]
    if not any(w.get("kr") for w in words):
        raise HTTPException(status_code=400, detail="empty round")
    idx = req.index if req.index is not None else int(rnd.get("pos", 0))
    idx = max(0, min(len(words) - 1, idx))
    target = normalize_hangul(words[idx].get("kr", ""))
    correct = bool(answer) and answer == target
    if not correct:
        rnd["mistakes"] = int(rnd.get("mistakes", 0)) + 1
    rnd["pos"] = idx + 1
    done = rnd["pos"] >= len(words)
    if done and not rnd.get("finished"):
        rnd["finished"] = True
        await db.record_dictation_round(user_id, rnd.get("mistakes", 0) == 0)
        await db.bump_activity(user_id)
    return {
        "correct": correct,
        "target": words[idx].get("kr", ""),
        "translation": words[idx].get("ru", ""),
        "done": done,
        "mistakes": rnd.get("mistakes", 0),
    }


# --- Темы словаря ---
@api.get("/api/topics")
async def get_topics(user_id: int = Depends(require_user)) -> list[dict]:
    """Отдаёт темы словаря с числом слов."""
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT topic, COUNT(*) AS c FROM vocabulary WHERE user_id=$1 GROUP BY topic", user_id
        )
    counts = {r["topic"]: r["c"] for r in rows}
    out = [
        {"key": k, "label": t["label"], "emoji": t["emoji"],
         "count": counts.get(k, 0), "pack": len(t["words"])}
        for k, t in TOPICS.items()
    ]
    out.append({"key": None, "label": "Без темы", "emoji": "🏷", "count": counts.get(None, 0), "pack": 0})
    return out


@api.post("/api/topics/learn")
async def learn_topic_api(req: LearnTopicRequest, user_id: int = Depends(require_user)) -> dict:
    """Добавляет слова темы в словарь."""
    return await learn_topic(user_id, req.topic or "")


@api.post("/api/vocabulary/topic")
async def set_word_topic(req: SetTopicRequest, user_id: int = Depends(require_user)) -> dict:
    """Меняет тему слова."""
    if req.topic is not None and req.topic not in TOPICS:
        raise HTTPException(status_code=400, detail="unknown topic")
    async with runtime.db_pool.acquire() as conn:
        res = await conn.execute(
            "UPDATE vocabulary SET topic=$1 WHERE id=$2 AND user_id=$3", req.topic, req.word_id, user_id
        )
    if res == "UPDATE 0":
        raise HTTPException(status_code=404, detail="word not found")
    return {"success": True, "topic": req.topic}


# ============================================
# 7. LLM: КЛИЕНТ И КЭШ GROQ
# ============================================
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
LLM_TIMEOUT = 60.0     # секунд на запрос; дефолт SDK 600 с — слишком долго для бота
LLM_MAX_RETRIES = 2    # повторы при 429/5xx; SDK сам уважает Retry-After
STT_MODEL = "whisper-large-v3"  # распознавание речи идёт через тот же клиент
LLM_CACHE_TTL_DAYS = 30    # ответ живёт месяц
LLM_CACHE_MAX_ROWS = 2000  # сверх лимита вытесняется по created_at


# Модель чата задаётся MODEL_NAME (Settings), ключ — GROQ_API_KEY.
client = AsyncOpenAI(
    base_url=GROQ_BASE_URL,
    api_key=GROQ_API_KEY,
    timeout=LLM_TIMEOUT,
    max_retries=LLM_MAX_RETRIES,
)


async def llm_cache_get(key: str) -> str | None:
    """Достаёт ответ из кэша LLM и увеличивает счётчик обращений."""
    async with runtime.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT response FROM llm_cache WHERE key=$1 AND created_at >= now() - make_interval(days => $2)",
            key, LLM_CACHE_TTL_DAYS)
        if row:
            await conn.execute("UPDATE llm_cache SET hits = hits + 1 WHERE key=$1", key)
            return row["response"]
    return None


async def llm_cache_set(key: str, response: str) -> None:
    """Кладёт ответ в кэш LLM и подчищает устаревшие записи."""
    async with runtime.db_pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO llm_cache (key, response) VALUES ($1,$2)
               ON CONFLICT (key) DO UPDATE SET response=EXCLUDED.response, created_at=now()""",
            key, response)
        await conn.execute(
            "DELETE FROM llm_cache WHERE key NOT IN (SELECT key FROM llm_cache ORDER BY created_at DESC LIMIT $1)",
            LLM_CACHE_MAX_ROWS)


async def cached_chat(messages: list[dict], cache_parts: tuple | None = None, **kwargs) -> str:
    """Обёртка над Groq: при попадании в кэш возвращает ответ без запроса к API."""
    key = llm_cache_key(MODEL_NAME, *cache_parts) if cache_parts is not None else None
    if key:
        hit = await llm_cache_get(key)
        if hit is not None:
            logging.info(f"llm cache hit: {key[:8]}")
            LLM_CACHE_HITS.inc()
            return hit
    if key:
        LLM_CACHE_MISSES.inc()
    resp = await client.chat.completions.create(model=MODEL_NAME, messages=messages, **kwargs)
    text = (resp.choices[0].message.content or "").strip()
    if key and text:
        await llm_cache_set(key, text)
    return text


# ============================================
# 8. ТЕМЫ СЛОВАРЯ
# ============================================
for _k, _t in TOPICS.items():
    for _kr, _ru in _t["words"]:
        TOPIC_SEED_LOOKUP[_kr] = _k
        TOPIC_SEED_LOOKUP[_ru.lower()] = _k


async def learn_topic(user_id: int, topic: str) -> dict:
    """Добавляет слова темы в словарь пользователя."""
    if topic not in TOPICS:
        raise HTTPException(status_code=400, detail="unknown topic")
    words = TOPICS[topic]["words"]
    async with runtime.db_pool.acquire() as conn:
        before = await conn.fetchval("SELECT COUNT(*) FROM vocabulary WHERE user_id=$1", user_id) or 0
        await conn.executemany(
            """INSERT INTO vocabulary (user_id, word, translation, interval, next_review, topic)
               VALUES ($1,$2,$3,1,$4,$5)
               ON CONFLICT (user_id, word) DO UPDATE SET topic = EXCLUDED.topic""",
            [(user_id, kr, ru, datetime.now() + timedelta(days=1), topic) for kr, ru in words]
        )
        after = await conn.fetchval("SELECT COUNT(*) FROM vocabulary WHERE user_id=$1", user_id) or 0
        rows = await conn.fetch(
            "SELECT id, word, translation FROM vocabulary WHERE user_id=$1 AND word = ANY($2::text[])",
            user_id, [kr for kr, _ in words]
        )
    for r in rows:
        _enrich_word(r["id"], r["word"], r["translation"], True)
    return {"added": after - before, "total": after, "topic": topic}


# ============================================
# 9. УРОВНИ СЛОЖНОСТИ (TOPIK 1-6)
# ============================================
async def guess_level(word: str, translation: str) -> int | None:
    """Определяет уровень TOPIK по seed или LLM."""
    w = (word or "").strip()
    if w in LEVEL_SEED:
        return LEVEL_SEED[w]
    prompt = level_prompt(w, translation)
    for extra in ({"reasoning_effort": "low"}, {}):
        try:
            text = await cached_chat(
                [{"role": "user", "content": prompt}],
                cache_parts=(word, "level"),
                temperature=0.1,
                max_tokens=64,
                extra_body=extra,
            )
            m = re.search(r"\b[1-6]\b", text)
            if m:
                return int(m.group(0))
        except Exception as e:
            logging.error(f"level guess: {e}")
    return None


async def ensure_level(word_id: int, word: str, translation: str) -> int | None:
    """Гарантирует уровень слова: из БД, seed или LLM."""
    async with runtime.db_pool.acquire() as conn:
        row = await conn.fetchrow("SELECT level FROM vocabulary WHERE id=$1", word_id)
    if not row:
        return None
    if row["level"] is not None:
        return row["level"]
    lv = await guess_level(word, translation)  # вне пула: LLM-вызов не держит соединение
    if lv is not None:
        async with runtime.db_pool.acquire() as conn:
            await conn.execute("UPDATE vocabulary SET level=$1 WHERE id=$2", lv, word_id)
    return lv


# ============================================
# 10. АУДИРОВАНИЕ (listening)
# ============================================
LISTENING_QUESTIONS = 6


async def build_listening_question(user_id: int) -> dict:
    """Собирает вопрос аудирования с вариантами ответа."""
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT word, translation FROM vocabulary WHERE user_id=$1 ORDER BY random() LIMIT 30",
            user_id
        )
    vocab = [(r["word"], r["translation"]) for r in rows if r["translation"]]
    pool = LISTENING_PHRASES + vocab
    target = random.choice(pool)
    candidates = [p[1] for p in pool if p[1] != target[1]]
    options, correct = make_listening_options(target[1], candidates)
    return {"kr": target[0], "ru": target[1], "options": options, "correct": correct}


def get_listening_keyboard() -> ReplyKeyboardMarkup:
    """Собирает клавиатуру аудирования: завершение."""
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="🛑 Завершить аудирование")]],
        resize_keyboard=True
    )


async def particle_quiz_items(user_id: int, count: int = 8) -> list[dict]:
    """Готовит набор вопросов на частицы."""
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT word, translation FROM vocabulary WHERE user_id=$1 ORDER BY random() LIMIT $2",
            user_id, count
        )
    pool = [(r["word"], r["translation"]) for r in rows if HANGUL_RE.search(r["word"] or "")]
    if len(pool) < count:
        pool += [n for n in PARTICLE_SEED_NOUNS if n not in pool]
    random.shuffle(pool)
    return [build_particle_item(w, t) for w, t in pool[:count]]


@api.get("/api/grammar/particles")
async def grammar_particles(user_id: int = Depends(require_user), count: int = Query(8)) -> list[dict]:
    """Отдаёт набор вопросов на частицы."""
    return await particle_quiz_items(user_id, max(1, min(20, count)))


# ============================================
# 11. ОМОНИМЫ И МНОГОЗНАЧНЫЕ СЛОВА
# ============================================
def _enrich_word(wid: int, word: str, ru: str, seed_level: int | None) -> None:
    """Запускает фоновое обогащение слова: примеры, связи и уровень при необходимости."""
    _spawn(ensure_examples(wid, word, ru))
    _spawn(ensure_relations(wid, word, ru))
    if seed_level is None:
        _spawn(ensure_level(wid, word, ru))



def needs_sense_clarification(word: str, text: str) -> bool:
    """Слово многозначное и пользователь ещё не указал перевод кириллицей."""
    return bool(word) and word in HOMONYMS and not re.search(r"[а-яё]", (text or "").lower())


async def save_sense_word(message, user_id: int, word: str, sense: dict, senses: list) -> None:
    """Сохраняет слово с выбранным значением омонима."""
    topic = guess_topic(word, sense["ru"])
    seed_level = LEVEL_SEED.get(word)
    wid = await db.save_word(user_id, word, sense["ru"], topic, seed_level)
    if wid:
        async with runtime.db_pool.acquire() as conn:
            await conn.execute(
                "UPDATE vocabulary SET senses=$1 WHERE id=$2",
                json.dumps(senses, ensure_ascii=False), wid
            )
        _enrich_word(wid, word, sense["ru"], seed_level)
    lines = [f"✅ Сохранено: <b>{word}</b> — {sense['ru']} ({sense['ctx']})"]
    if topic:
        lines.append(f"🏷 Тема: {TOPICS[topic]['emoji']} {TOPICS[topic]['label']}")
    others = ", ".join(s["ru"] for s in senses if s["ru"] != sense["ru"])
    if others:
        lines.append(f"🔀 Другие значения: {others}")
    await message.answer("\n".join(lines), parse_mode="HTML")
    try:
        await _send_voice(message, word)
    except Exception as e:
        logging.debug(f"sense voice: {e}")


# ============================================
# 12. СЛОВО ДНЯ
# ============================================
async def generate_wordday(word: str, translation: str) -> dict:
    """Генерирует карточку слова дня через LLM."""
    prompt = wordday_prompt(word, translation)
    try:
        raw = await cached_chat(
            [{"role": "user", "content": prompt}],
            cache_parts=(word, "wordday"),
            temperature=0.6,
            max_tokens=700,
        )
        return parse_wordday_payload(raw)
    except Exception as e:
        logging.error(f"wordday generation: {e}")
        return parse_wordday_payload("")


async def get_or_create_wordday(user_id: int, day: date) -> dict:
    """Возвращает слово дня за дату, создавая при отсутствии."""
    async with runtime.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM word_of_day WHERE user_id=$1 AND day=$2", user_id, day
        )
    if row:
        return dict(row)
    async with runtime.db_pool.acquire() as conn:
        known = await conn.fetch("SELECT word FROM vocabulary WHERE user_id=$1", user_id)
    known_set = {r["word"] for r in known}
    candidates = [p for p in WORD_OF_DAY_POOL if p[0] not in known_set] or WORD_OF_DAY_POOL
    word, translation = random.choice(candidates)
    gen = await generate_wordday(word, translation)
    async with runtime.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            """INSERT INTO word_of_day
               (user_id, day, word, translation, etymology, culture, example_kr, example_ru)
               VALUES ($1,$2,$3,$4,$5,$6,$7,$8)
               ON CONFLICT (user_id, day) DO UPDATE SET word=EXCLUDED.word
               RETURNING *""",
            user_id, day, word, translation,
            gen["etymology"], gen["culture"], gen["example_kr"], gen["example_ru"]
        )
    return dict(row)


# ============================================
# 13. ОБРАБОТКА СООБЩЕНИЙ (LLM)
# ============================================
# --- Примеры предложений ---
_examples_sem = asyncio.Semaphore(2)


_relations_sem = asyncio.Semaphore(2)


async def ensure_relations(word_id: int, word: str, translation: str, force: bool = False) -> dict:
    """Гарантирует связи слова: кэш, БД или генерация."""
    async with runtime.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT user_id, synonyms, antonyms FROM vocabulary WHERE id=$1", word_id
        )
    if not row:
        return {"synonyms": [], "antonyms": [], "status": "error"}
    uid = row["user_id"]
    if not force and (row["synonyms"] is not None or row["antonyms"] is not None):
        syn = await resolve_relation_translations(uid, parse_relations(row["synonyms"]))
        ant = await resolve_relation_translations(uid, parse_relations(row["antonyms"]))
        if format_relations(syn) != (row["synonyms"] or "") or format_relations(ant) != (row["antonyms"] or ""):
            async with runtime.db_pool.acquire() as conn:
                await conn.execute(
                    "UPDATE vocabulary SET synonyms=$1, antonyms=$2 WHERE id=$3",
                    format_relations(syn), format_relations(ant), word_id
                )
        return {"synonyms": syn, "antonyms": ant, "status": "ok" if (syn or ant) else "empty"}
    async with _relations_sem:
        if not force:
            async with runtime.db_pool.acquire() as conn:
                row = await conn.fetchrow(
                    "SELECT synonyms, antonyms FROM vocabulary WHERE id=$1", word_id
                )
            if row and (row["synonyms"] is not None or row["antonyms"] is not None):
                syn = parse_relations(row["synonyms"])
                ant = parse_relations(row["antonyms"])
                return {"synonyms": syn, "antonyms": ant, "status": "ok" if (syn or ant) else "empty"}
        rel = await generate_relations(word, translation)
        if rel is None:
            return {"synonyms": [], "antonyms": [], "status": "error"}
        syn = await resolve_relation_translations(uid, rel["synonyms"])
        ant = await resolve_relation_translations(uid, rel["antonyms"])
        async with runtime.db_pool.acquire() as conn:
            await conn.execute(
                "UPDATE vocabulary SET synonyms=$1, antonyms=$2 WHERE id=$3",
                format_relations(syn), format_relations(ant), word_id
            )
        return {"synonyms": syn, "antonyms": ant, "status": "ok" if (syn or ant) else "empty"}


async def generate_relations(word: str, translation: str) -> dict | None:
    """Генерирует синонимы и антонимы через LLM."""
    prompt = relations_prompt(word, translation)
    fallback = None
    for extra in ({"reasoning_effort": "low"}, {}):
        try:
            raw = await cached_chat(
                [{"role": "user", "content": prompt}],  # <-- было batch_translate_prompt(still)
                cache_parts=(word, "relations"),         # <-- было ("batch-rel", ...)
                temperature=0.4,
                max_tokens=1200,
                extra_body=extra,
            )
            parsed = parse_relations_payload(raw)
        except Exception as e:
            logging.error(f"relations generation: {e}")
            continue
        if parsed is None:
            continue
        if parsed["synonyms"] or parsed["antonyms"]:
            return parsed
        fallback = parsed
    return fallback


async def resolve_relation_translations(user_id: int, items: list[dict]) -> list[dict]:
    """Подставляет русские переводы: свой словарь → встроенные пакеты → один batch-запрос к LLM."""
    missing = [i["kr"] for i in items if not i["ru"]]
    if not missing:
        return items
    lookup = {}
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT word, translation FROM vocabulary WHERE user_id=$1 AND word = ANY($2::text[])",
            user_id, missing
        )
    for r in rows:
        lookup[r["word"]] = r["translation"]
    for pack in TOPICS.values():
        for kr, ru in pack["words"]:
            lookup.setdefault(kr, ru)
    for kr, ru in DICTATION_POOL:
        lookup.setdefault(kr, ru)
    for i in items:
        if not i["ru"] and i["kr"] in lookup:
            i["ru"] = lookup[i["kr"]][:80]
    still = [i["kr"] for i in items if not i["ru"]]
    if still:
        try:
            raw = await cached_chat(
                [{"role": "user", "content": (
                    "Переведи на русский короткие корейские слова одним JSON-объектом "
                    'вида {"слово": "перевод"}: ' + ", ".join(still) + ". Только JSON, без пояснений."
                )}],
                cache_parts=("batch-rel", ",".join(sorted(still))),
                temperature=0.2,
                max_tokens=200,
            )
            m = re.search(r"{.*}", raw, re.S)
            if m:
                mapping = json.loads(m.group(0))
                for i in items:
                    if not i["ru"] and isinstance(mapping.get(i["kr"]), str):
                        i["ru"] = mapping[i["kr"]][:80]
        except Exception as e:
            logging.error(f"relation translation: {e}")
    return items


async def ensure_examples(word_id: int, word: str, translation: str) -> list[dict]:
    """Возвращает примеры слова; если их нет — генерирует и сохраняет (идемпотентно)."""
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT kr, ru FROM examples WHERE word_id=$1 ORDER BY id", word_id
        )
    if rows:
        return [{"kr": r["kr"], "ru": r["ru"]} for r in rows]
    async with _examples_sem:
        async with runtime.db_pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT kr, ru FROM examples WHERE word_id=$1 ORDER BY id", word_id
            )
        if rows:
            return [{"kr": r["kr"], "ru": r["ru"]} for r in rows]
        items = await generate_examples(word, translation)
        if items:
            async with runtime.db_pool.acquire() as conn:
                await conn.executemany(
                    "INSERT INTO examples (word_id, kr, ru) VALUES ($1,$2,$3) "
                    "ON CONFLICT (word_id, kr) DO NOTHING",
                    [(word_id, i["kr"], i["ru"]) for i in items]
                )
        return items


# --- Синонимы и антонимы ---
async def generate_examples(word: str, translation: str) -> list[dict]:
    """Генерирует примеры употребления через LLM."""
    prompt = examples_prompt(word, translation)
    try:
        raw = await cached_chat(
            [{"role": "user", "content": prompt}],
            cache_parts=(word, "examples"),
            temperature=0.7,
            max_tokens=400,
        )
        return parse_examples_payload(raw)
    except Exception as e:
        logging.error(f"examples generation: {e}")
        return []


async def process_and_reply(message: types.Message, user_id: int, prompt_text: str, is_translation: bool = False,
                            word_to_save: str | None = None) -> None:
    """Отправляет запрос к LLM и обрабатывает ответ."""
    await _chat_action(message, "typing")
    original_prompt = prompt_text
    response_text = ""
    try:
        history = await db.get_history_messages(user_id, limit=6)

        for attempt in range(2):
            messages = [{"role": "system", "content": SYSTEM_PROMPT}]
            messages.extend(history)
            messages.append({"role": "user", "content": prompt_text})

            response_text = await cached_chat(
                messages,
                cache_parts=(prompt_text, "translate" if is_translation else "chat"),
                temperature=0.6,
                max_tokens=800,
                presence_penalty=0.3,
                frequency_penalty=0.3,
            )
            if not response_text:
                logging.error(f"LLM вернул пустой ответ (попытка {attempt + 1})")
                if attempt == 0:
                    continue
                await message.answer("Не получилось сгенерировать ответ. Попробуй ещё раз.")
                return

            if re.search(r'скажи слово|повтори', response_text, re.I) and not HANGUL_RE.search(response_text):
                logging.warning(f"Попытка {attempt + 1}: нет хангыля. Перегенерация...")
                prompt_text = REGEN_NO_HANGUL_PROMPT
                continue
            break

        voice_text = extract_voice(response_text)
        cleaned = strip_tts_garbage(response_text)
        cleaned = strip_model_tags(cleaned)
        cleaned = cleaned.replace("*", "").replace("`", "")

        await db.save_message(user_id, "user", original_prompt)
        await db.save_message(user_id, "assistant", cleaned)

        culture_word = None
        if is_translation and word_to_save:
            first = cleaned.split('\n')[0].strip().rstrip('.,;:!?-')
            m = re.search(r'[가-힣]+', first)
            korean = m.group(0) if m else word_to_save
            culture_word = korean
            parts = re.split(r'\s*[—–-]\s*', first, maxsplit=1)
            translation = parts[1].strip() if len(parts) > 1 else first
            topic = guess_topic(korean, translation)
            seed_level = LEVEL_SEED.get(korean)
            wid = await db.save_word(user_id, korean, translation[:100], topic, seed_level)
            await db.push_context_word(user_id, korean, translation)
            if wid:
                _enrich_word(wid, korean, translation[:100], seed_level)
            if seed_level:
                cleaned += f"\n🎚 Уровень: TOPIK {seed_level}"
            if topic:
                cleaned += f"\n🏷 Тема: {TOPICS[topic]['emoji']} {TOPICS[topic]['label']}"

        kb = None
        if culture_word:
            kb = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="🎎 Этикет", callback_data=f"culture:{culture_word}")
            ]])
        try:
            await message.answer(to_html(cleaned), parse_mode="HTML", reply_markup=kb)
        except TelegramBadRequest:
            # намеренно: HTML-разметка отвергнута — отправляем plain text
            await message.answer(cleaned, reply_markup=kb)

        if voice_text:
            await _chat_action(message, "record_voice")
            await _send_voice(message, voice_text)
    except Exception as e:
        logging.error(f"Ошибка LLM: {e}")
        await message.answer("Извини, что-то пошло не так. Попробуй ещё раз через пару секунд.")


# ============================================
# 14. FSM STATES
# ============================================
class BotStates(StatesGroup):
    """FSM-состояния для различных режимов обучения."""

    # Базовые режимы
    waiting_for_translation = State()
    waiting_for_dialog = State()

    # Упражнения
    waiting_for_dictation = State()
    waiting_for_particle = State()
    waiting_for_listening = State()
    waiting_for_quiz_answer = State()
    waiting_for_exam_answer = State()

    # Специальные режимы
    waiting_for_sense = State()
    waiting_for_mistakes_review = State()
    waiting_for_circle_code = State()


# ============================================
# 15. КЛАВИАТУРА
# ============================================
def get_main_keyboard() -> ReplyKeyboardMarkup:
    """Собирает главную клавиатуру меню."""
    rows = [
        [KeyboardButton(text="📖 Перевод слова"), KeyboardButton(text="🗣 Объясни грамматику")],
        [KeyboardButton(text="💬 Диалоги"), KeyboardButton(text="🎲 Случайное слово")],
        [KeyboardButton(text="📚 Мои слова"), KeyboardButton(text="🔄 Повторить слова")],
        [KeyboardButton(text="✍️ Диктант"), KeyboardButton(text="🔔 Напоминания")],
        [KeyboardButton(text="🗂 Темы"), KeyboardButton(text="🎧 Аудио-повторы")],
        [KeyboardButton(text="📝 Частицы"), KeyboardButton(text="👂 Аудирование")],
        [KeyboardButton(text="📕 Ошибки"), KeyboardButton(text="🌅 Слово дня")],
        [KeyboardButton(text="🏅 Рейтинг"), KeyboardButton(text="📊 Отчёт")],
        [KeyboardButton(text="🎓 Экзамен")],
    ]
    if MINI_APP_URL:
        rows.append([KeyboardButton(text="📱 Приложение", web_app=WebAppInfo(url=MINI_APP_URL))])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def get_dialog_keyboard() -> ReplyKeyboardMarkup:
    """Собирает клавиатуру диалога: подсказка и завершение."""
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="💡 Подсказка"), KeyboardButton(text="🛑 Завершить диалог")]],
        resize_keyboard=True
    )


# Подписи главного меню: единый источник — сама клавиатура.
MENU_LABELS = {b.text for row in get_main_keyboard().keyboard for b in row if getattr(b, "text", None)}


async def _menu_escape(message: types.Message, state: FSMContext, farewell: str = "Режим завершён.") -> bool:
    """Кнопка меню или команда прерывают текущий режим; True, если режим завершён."""
    text = (message.text or "").strip()
    if text in MENU_LABELS:
        await state.clear()
        await message.answer(farewell, reply_markup=get_main_keyboard())
        return True
    if text.startswith("/"):
        await state.clear()
        await message.answer("Режим завершён. Повтори команду.", reply_markup=get_main_keyboard())
        return True
    return False


def _cb_message(cb: types.CallbackQuery) -> types.Message | None:
    """Сообщение коллбэка, пригодное для ответа, либо None (устарело/удалено).

    Проверяем наличие answer, а не isinstance: тестовые двойники не наследуют
    types.Message, а InaccessibleMessage методов ответа не имеет.
    """
    msg = cb.message
    if msg is None or not hasattr(msg, "answer"):
        return None
    return cast(types.Message, msg)


def _cb_data(cb: types.CallbackQuery) -> str:
    """Данные кнопки строкой: фильтры диспетчера (F.data…) гарантируют наличие.

    Фолбэк нужен только тип-чекеру; если data всё же None (вне фильтров),
    parts будет [''] и IndexError поймает dp.errors — как раньше AttributeError.
    """
    return cb.data if cb.data is not None else ""


async def _chat_action(message: types.Message, action: str) -> None:
    """Показывает статус typing/record_voice; вне диспетчера bot может быть None."""
    bot_instance = message.bot
    if bot_instance is None:
        return
    await bot_instance.send_chat_action(chat_id=message.chat.id, action=action)


# ============================================
# 16. ОБРАБОТЧИКИ КОМАНД И КНОПОК
# ============================================
@dp.message(CommandStart())
async def command_start_handler(message: types.Message, state: FSMContext) -> None:
    """Обрабатывает /start: сбрасывает состояние и показывает главное меню."""
    user = message.from_user
    if user is None:
        return  # каналы не стартуют бота
    await state.clear()
    await db.get_settings(user.id)
    await message.answer(
        WELCOME_TEXT.format(name=user.full_name),
        parse_mode="HTML",
        reply_markup=get_main_keyboard()
    )


@dp.message(lambda msg: msg.text == "📖 Перевод слова")
async def start_translation(message: types.Message, state: FSMContext) -> None:
    """Переводит пользователя в режим ввода слова для перевода."""
    await state.set_state(BotStates.waiting_for_translation)
    await message.answer("Напишите слово (на русском или корейском), которое хотите перевести.")


# ============================================
# РЕЖИМ «ЭКЗАМЕН» (20 слов, балл, сертификат)
# ============================================
EXAM_SIZE = 20
EXAM_MIN_LEARNED = 10


async def send_exam_question(message: types.Message, pool: list, idx: int) -> None:
    """Отправляет очередной вопрос экзамена."""
    it = pool[idx]
    await message.answer(
        f"🎓 Вопрос {idx + 1}/{len(pool)}: <b>{it['word']}</b>\nПереведи на русский.",
        parse_mode="HTML"
    )


async def start_exam(message: types.Message, state: FSMContext) -> None:
    """Запускает экзамен: собирает пул слов и сбрасывает состояние."""
    user = message.from_user
    if user is None:
        return
    await state.clear()
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT word, translation FROM vocabulary WHERE user_id=$1 AND interval>=4 ORDER BY random() LIMIT $2",
            user.id, EXAM_SIZE)
    if len(rows) < EXAM_MIN_LEARNED:
        await message.answer(
            f"🎓 Для экзамена нужно минимум {EXAM_MIN_LEARNED} выученных слов (interval≥4). Сейчас: {len(rows)}. Поднакопи и возвращайся!")
        return
    pool = [dict(r) for r in rows]
    await state.set_state(BotStates.waiting_for_exam_answer)
    await state.update_data(pool=pool, idx=0, score=0.0, correct=0, almost=0, wrong=0)
    await message.answer(f"🎓 <b>Экзамен начался!</b> {len(pool)} слов, без подсказок. Поехали.")
    await send_exam_question(message, pool, 0)


@dp.message(Command("exam"))
async def exam_command(message: types.Message, state: FSMContext) -> None:
    """Обрабатывает /exam: запускает экзамен."""
    await start_exam(message, state)


@dp.message(lambda msg: msg.text == "🎓 Экзамен")
async def exam_button(message: types.Message, state: FSMContext) -> None:
    """Запускает экзамен по кнопке меню."""
    await start_exam(message, state)


@dp.message(StateFilter(BotStates.waiting_for_exam_answer), F.text)
async def exam_answer_handler(message: types.Message, state: FSMContext) -> None:
    """Проверяет ответ экзамена и ведёт счёт."""
    text = (message.text or "").strip()
    if text in MENU_LABELS:
        await state.clear()
        await message.answer("🎓 Экзамен прерван.", reply_markup=get_main_keyboard())
        return
    data = await state.get_data()
    pool: list[dict] = data.get("pool") or []
    idx = int(data.get("idx") or 0)
    if not pool or idx >= len(pool):
        await state.clear()
        await message.answer("Экзамен уже завершён.", reply_markup=get_main_keyboard())
        return
    it = pool[idx]
    kind = match_quality(text, it["translation"])
    score = float(data.get("score") or 0.0)
    correct = int(data.get("correct") or 0)
    almost = int(data.get("almost") or 0)
    wrong = int(data.get("wrong") or 0)
    if kind == "correct":
        score += 1
        correct += 1
        await message.answer(f"✅ Верно: {it['word']} — {it['translation']}")
    elif kind == "almost":
        score += 0.5
        almost += 1
        await message.answer(f"🤔 Почти. Точно: {it['translation']}")
    else:
        wrong += 1
        await message.answer(f"❌ Неверно. Правильно: {it['translation']}")
    idx += 1
    await state.update_data(idx=idx, score=score, correct=correct, almost=almost, wrong=wrong)
    if idx < len(pool):
        await send_exam_question(message, pool, idx)
        return
    await state.clear()
    total = len(pool)
    percent = exam_percent(score, total)
    grade = exam_grade(percent)
    user = message.from_user
    if user is None:
        await message.answer("Не удалось определить пользователя.")
        return
    uid = user.id
    async with runtime.db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO exam_results (user_id, score, total, percent) VALUES ($1,$2,$3,$4)",
            uid, score, total, percent)
        name = await conn.fetchval("SELECT display_name FROM user_settings WHERE user_id=$1", uid)
        learned = await conn.fetchval("SELECT COUNT(*) FROM vocabulary WHERE user_id=$1 AND interval>=4", uid)
        streak = await db.active_streak(conn, uid)
    name = name or user.first_name or "Ученик"
    date_str = datetime.now(UTC).strftime("%d.%m.%Y")
    await message.answer(
        f"🎓 <b>Экзамен завершён!</b>\n"
        f"Балл: <b>{score:g} / {total}</b> ({percent}%)\n"
        f"✅ {correct} · 🤔 {almost} · ❌ {wrong}\n"
        f"Оценка: <b>{grade}</b>",
        parse_mode="HTML"
    )
    path = None
    try:
        path = render_certificate_png(name, score, total, percent, grade, date_str, learned or 0, streak)
        await message.answer_photo(photo=FSInputFile(path), caption=f"🎓 Сертификат Sunday · {percent}% · {date_str}")
    except Exception as e:
        logging.error(f"certificate: {e}")
    finally:
        if path and os.path.exists(path):
            os.remove(path)
    await db.bump_activity(uid)
    await message.answer("Главное меню.", reply_markup=get_main_keyboard())


# ============================================
# ГРУППОВОЙ РЕЖИМ (викторина в общем чате)
# ============================================
def group_leaderboard_lines(scores: dict) -> list:
    """Формирует строки таблицы лидеров групповой викторины."""
    items = sorted(scores.items(), key=lambda kv: kv[1]["pts"], reverse=True)
    medals = ["🥇", "🥈", "🥉"]
    return [
        f"{medals[i] if i < 3 else f'{i + 1}.'} {s['name']} — {s['pts']:g}"
        for i, (_, s) in enumerate(items)
    ]


async def send_group_question(message: types.Message, cid: int) -> None:
    """Отправляет очередной вопрос групповой викторины."""
    g = runtime.GROUP_QUIZ[cid]
    it = g["pool"][g["idx"]]
    sent = await message.answer(
        f"❓ {g['idx'] + 1}/{len(g['pool'])}: <b>{it['word']}</b>\n<i>отвечайте текстом в чат</i>",
        parse_mode="HTML"
    )
    g["question_msg"] = sent.message_id
    try:
        await _send_voice(message, it["word"])
    except Exception as e:
        logging.error(f"group voice: {e}")


async def finish_group_quiz(message: types.Message, cid: int) -> None:
    """Завершает групповую викторину и публикует итоги."""
    g = runtime.GROUP_QUIZ.pop(cid, None)
    if not g:
        return
    await message.answer(
        "🏁 <b>Викторина завершена!</b>\n" + "\n".join(group_leaderboard_lines(g["scores"])),
        parse_mode="HTML"
    )
    scores = g["scores"]
    if not scores:
        return
    top_uid = max(scores, key=lambda u: scores[u]["pts"])
    rows = [(uid, int(s["pts"]), 1 if uid == top_uid else 0) for uid, s in scores.items()]
    async with runtime.db_pool.acquire() as conn:
        await conn.executemany(
            """INSERT INTO group_quiz_stats (user_id, rounds, correct, wins) VALUES ($1,1,$2,$3)
               ON CONFLICT (user_id) DO UPDATE SET
                 rounds = group_quiz_stats.rounds + 1,
                 correct = group_quiz_stats.correct + EXCLUDED.correct,
                 wins = group_quiz_stats.wins + EXCLUDED.wins""",
            rows,
        )
    for uid, _, _ in rows:
        await db.bump_activity(uid)


@dp.message(Command("kviz"))
async def group_quiz_start(message: types.Message) -> None:
    """Запускает викторину в групповом чате по /kviz."""
    if message.chat.type not in ("group", "supergroup"):
        await message.answer("👥 Групповой режим работает в групповых чатах: добавь бота в группу и запусти /kviz там.")
        return
    cid = message.chat.id
    if cid in runtime.GROUP_QUIZ:
        await message.answer("⏳ Викторина уже идёт. Дождись конца или отправь /stopquiz.")
        return
    pool = group_pool(10)
    runtime.GROUP_QUIZ[cid] = {"pool": pool, "idx": 0, "scores": {}}
    await message.answer(
        f"👥 <b>Групповая викторина стартует!</b> {len(pool)} вопросов.\n"
        "Кто первый верно ответит текстом — тот и получает балл.",
        parse_mode="HTML"
    )
    await send_group_question(message, cid)


@dp.message(Command("stopquiz"))
async def group_quiz_stop(message: types.Message) -> None:
    """Останавливает групповую викторину по /stopquiz."""
    cid = message.chat.id
    async with runtime.GROUP_LOCKS.setdefault(cid, asyncio.Lock()):
        if runtime.GROUP_QUIZ.pop(cid, None):
            await message.answer("⏹ Викторина остановлена.")
        else:
            await message.answer("Викторина не идёт.")


@dp.message(lambda m: m.chat.type in ("group", "supergroup") and m.chat.id in runtime.GROUP_QUIZ, F.text)
async def group_quiz_answer(message: types.Message) -> None:
    """Засчитывает ответ участника групповой викторины."""
    user = message.from_user
    if user is None:
        return
    cid = message.chat.id
    async with runtime.GROUP_LOCKS.setdefault(cid, asyncio.Lock()):
        g = runtime.GROUP_QUIZ.get(cid)
        if g is None:
            return
        text = (message.text or "").strip()
        if text.startswith("/"):
            return
        it = g["pool"][g["idx"]]
        kind = match_quality(text, it["translation"])
        uid = user.id
        name = user.first_name or "Игрок"
        rec = g["scores"].setdefault(uid, {"name": name, "pts": 0.0})
        if kind == "correct":
            rec["pts"] += 1
            await message.answer(f"✅ {name} +1! {it['word']} — {it['translation']}")
            g["idx"] += 1
            if g["idx"] < len(g["pool"]):
                if cid not in runtime.GROUP_QUIZ:
                    return
                await send_group_question(message, cid)
            else:
                await finish_group_quiz(message, cid)
        elif kind == "almost":
            await message.answer(f"🤔 {name}: почти, продолжайте.")
        else:
            await message.answer(f"❌ {name}: мимо.")


@dp.message(F.text, lambda msg: match_context(msg.text or "") is not None, StateFilter(None))
async def context_word_handler(message: types.Message, _state: FSMContext) -> None:
    """Повторяет слово из недавнего контекста по запросу."""
    user = message.from_user
    if user is None:
        return
    idx = match_context(message.text or "")
    words = await db.get_context_words(user.id)
    if not words:
        await message.answer("🧠 Пока нечего вспоминать — сначала переведи пару слов.")
        return
    pos = idx if idx > 0 else len(words) + idx + 1
    if pos < 1 or pos > len(words):
        await message.answer(f"🧠 В памяти сейчас {len(words)} слов(а): номера от 1 до {len(words)}.")
        return
    w = words[pos - 1]
    emoji = CONTEXT_DIGITS[pos - 1] if pos <= 5 else "🔹"
    await message.answer(f"{emoji} <b>{w['word']}</b> — {w['translation']}", parse_mode="HTML")
    try:
        await _send_voice(message, w["word"])
    except Exception as e:
        logging.error(f"context voice: {e}")


@dp.message(Command("context"))
async def context_list(message: types.Message) -> None:
    """Показывает последние слова из контекста по /context."""
    user = message.from_user
    if user is None:
        return
    words = await db.get_context_words(user.id)
    if not words:
        await message.answer("🧠 Память контекста пуста.")
        return
    lines = [f"{CONTEXT_DIGITS[i]} <b>{w['word']}</b> — {w['translation']}" for i, w in enumerate(words)]
    await message.answer("🧠 Последние слова:\n" + "\n".join(lines), parse_mode="HTML")


@dp.message(StateFilter(BotStates.waiting_for_translation), F.text)
async def translate_word_handler(message: types.Message, state: FSMContext) -> None:
    """Переводит введённое слово и сохраняет его в словарь."""
    user = message.from_user
    if user is None:
        return
    if await _menu_escape(message, state):
        return
    data = await state.get_data()
    skip_homonym = bool(data.get("skip_homonym"))
    await state.clear()
    user_text = (message.text or "").strip()
    m = HANGUL_RE.search(user_text)
    korean = m.group(0) if m else ""
    if not skip_homonym and needs_sense_clarification(korean, user_text):
        senses = HOMONYMS[korean]
        await state.set_state(BotStates.waiting_for_sense)
        await state.update_data(word=korean, senses=senses)
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=f"{s['ru']} ({s['ctx']})", callback_data=f"sense:pick:{i}")]
            for i, s in enumerate(senses)
        ] + [[InlineKeyboardButton(text="✏️ Другое значение", callback_data="sense:custom")]])
        await message.answer(
            f"🔀 Слово <b>{korean}</b> многозначное. Какое значение ты имеешь в виду?",
            parse_mode="HTML", reply_markup=kb
        )
        return
    await process_and_reply(message, user.id, user_text, is_translation=True, word_to_save=user_text)


@dp.callback_query(F.data.startswith("sense:"))
async def sense_callback(cb: types.CallbackQuery, state: FSMContext) -> None:
    """Обрабатывает выбор значения омонима."""
    msg = _cb_message(cb)
    if msg is None:
        await cb.answer("Сообщение устарело — открой режим заново из меню.")
        return
    parts = _cb_data(cb).split(":")
    action = parts[1]
    data = await state.get_data()
    word = data.get("word")
    senses = data.get("senses") or []
    if action == "custom":
        await state.set_state(BotStates.waiting_for_translation)
        await state.update_data(skip_homonym=True)
        await msg.answer(f"✏️ Напиши перевод для <b>{word}</b> своими словами.", parse_mode="HTML")
        await cb.answer()
        return
    idx = int(parts[2])
    if not word or idx >= len(senses):
        await cb.answer("Сессия потеряна — начни перевод заново.")
        return
    await state.clear()
    try:
        await msg.edit_reply_markup(reply_markup=None)
    except TelegramBadRequest:
        # намеренно глушим: сообщение уже изменено или удалено (Telegram 400)
        pass
    await save_sense_word(msg, cb.from_user.id, word, senses[idx], senses)
    await cb.answer()


@dp.message(lambda msg: msg.text == "📚 Мои слова")
async def my_words_handler(message: types.Message, state: FSMContext) -> None:
    """Показывает сводку словаря пользователя."""
    user = message.from_user
    if user is None:
        return
    await state.clear()
    user_id = user.id
    async with runtime.db_pool.acquire() as conn:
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
async def start_quiz(message: types.Message, state: FSMContext) -> None:
    """Запускает повторение карточек."""
    user = message.from_user
    if user is None:
        return
    await state.clear()
    await message.answer("Запускаю карточки...")
    await send_next_quiz(message, user.id)


async def send_next_quiz(message: types.Message, user_id: int) -> None:
    """Отправляет следующую карточку повторения."""
    due_words = await db.get_due_words(user_id)
    if not due_words:
        await message.answer("🎉 На сегодня всё! Все слова повторены.", reply_markup=get_main_keyboard())
        return
    word_id, word, translation, interval = due_words[0]
    await message.answer(f"Переведи на русский:\n\n👉 <b>{word}</b>", parse_mode="HTML")
    await dp.storage.set_state(chat_id=message.chat.id, user_id=user_id, state=BotStates.waiting_for_quiz_answer)
    await dp.storage.update_data(chat_id=message.chat.id, user_id=user_id,
                                 data={'word_id': word_id, 'word': word, 'translation': translation,
                                       'interval': interval, 'asked_at': time.time()})


@dp.message(StateFilter(BotStates.waiting_for_quiz_answer), F.text)
async def quiz_answer_handler(message: types.Message, state: FSMContext) -> None:
    """Проверяет ответ карточки и обновляет SRS."""
    user = message.from_user
    if user is None:
        return
    if await _menu_escape(message, state):
        return
    user_answer = (message.text or "").strip()
    data = await state.get_data()
    if not data or 'translation' not in data:
        await state.clear()
        await message.answer("Сессия карточек устарела. Нажми «🔄 Повторить слова» заново.")
        return
    asked_at = data.get('asked_at')
    response_ms = int((time.time() - asked_at) * 1000) if asked_at else None
    kind = match_quality(user_answer, data['translation'])
    quality = compute_quality(kind, response_ms)
    if kind == "correct":
        await message.answer(f"✅ <b>Правильно!</b> Молодец! (q={quality})", parse_mode="HTML")
    elif kind == "almost":
        await message.answer(
            f"🤔 <b>Почти!</b> Точный ответ: {data['translation']} (q={quality})", parse_mode="HTML"
        )
    else:
        await message.answer(f"❌ <b>Ошибка.</b> Правильный ответ:\n{data['translation']}", parse_mode="HTML")
    res = await db.update_srs(user.id, data['word_id'], quality)
    await state.clear()
    if res:
        await message.answer(f"⏭ Интервал: {res['interval']} дн · EF {res['ef']}")
    await send_next_quiz(message, user.id)


@dp.message(lambda msg: msg.text == "✍️ Диктант")
async def start_dictation(message: types.Message, state: FSMContext) -> None:
    """Запускает диктант с нового раунда."""
    user = message.from_user
    if user is None:
        return
    await state.clear()
    await send_dictation_round(message, user.id, state, fresh=True)


async def send_dictation_round(message: types.Message, user_id: int, state: FSMContext, fresh: bool = False) -> None:
    """Отправляет раунд диктанта с аудио и подсказкой."""
    word, translation = await jobs.pick_dictation_word(user_id)
    data = await state.get_data()
    score = 0 if fresh else int(data.get("score") or 0)
    streak = 0 if fresh else int(data.get("streak") or 0)
    await state.set_state(BotStates.waiting_for_dictation)
    await state.update_data(word=word, translation=translation, score=score, streak=streak)
    try:
        await _send_voice(message, word)
    except Exception as e:
        logging.error(f"dictation tts: {e}")
        await message.answer("⚠️ Озвучка не удалась — напиши слово по переводу.")
    await message.answer(
        f"✍️ <b>Диктант</b> · слогов: {len(normalize_hangul(word))}\n"
        f"Прослушай слово и напиши его хангылем.\n"
        f"Счёт: {score} · серия: {streak}\n"
        f"Любая кнопка меню — остановить.",
        parse_mode="HTML", reply_markup=get_main_keyboard()
    )


@dp.message(StateFilter(BotStates.waiting_for_dictation), F.text)
async def dictation_answer(message: types.Message, state: FSMContext) -> None:
    """Проверяет ответ диктанта и продолжает раунд."""
    user = message.from_user
    if user is None:
        return
    text = (message.text or "").strip()
    data = await state.get_data()
    if await _menu_escape(
        message, state,
        f"✍️ Диктант остановлен. Счёт: {data.get('score', 0)} · серия: {data.get('streak', 0)}",
    ):
        return
    given = normalize_hangul(text)
    target = normalize_hangul(data.get("word", ""))
    if given and given == target:
        score = int(data.get("score") or 0) + 1
        streak = int(data.get("streak") or 0) + 1
        await message.answer(
            f"✅ <b>Верно!</b> {data['word']} — {data['translation']}\nСчёт: {score} · серия: {streak}",
            parse_mode="HTML"
        )
    else:
        score = int(data.get("score") or 0)
        streak = 0
        await message.answer(
            f"❌ <b>Не совпало.</b> Правильно: <b>{data['word']}</b> — {data['translation']}\n"
            f"Ты написал: {text or '—'}\nСчёт: {score} · серия сброшена",
            parse_mode="HTML"
        )
    await state.update_data(score=score, streak=streak)
    await send_dictation_round(message, user.id, state)


@dp.message(lambda msg: msg.text == "🗂 Темы")
async def topics_menu(message: types.Message, state: FSMContext) -> None:
    """Открывает меню тем словаря."""
    user = message.from_user
    if user is None:
        return
    await state.clear()
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT topic, COUNT(*) c FROM vocabulary WHERE user_id=$1 GROUP BY topic",
            user.id
        )
    counts = {r["topic"]: r["c"] for r in rows}
    lines = ["🗂 <b>Темы словаря</b>\n"]
    kb = []
    for k, t in TOPICS.items():
        lines.append(f"{t['emoji']} <b>{t['label']}</b> — {counts.get(k, 0)} слов (пакет {len(t['words'])})")
        kb.append([
            InlineKeyboardButton(text=f"{t['emoji']} {t['label']} · {counts.get(k, 0)}", callback_data=f"topic:show:{k}"),
            InlineKeyboardButton(text="➕ Выучить", callback_data=f"topic:learn:{k}"),
        ])
    lines.append(f"🏷 Без темы — {counts.get(None, 0)}")
    kb.append([InlineKeyboardButton(text=f"🏷 Без темы · {counts.get(None, 0)}", callback_data="topic:show:none")])
    await message.answer("\n".join(lines), parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))


@dp.callback_query(F.data.startswith("topic:"))
async def topics_callback(cb: types.CallbackQuery) -> None:
    """Обрабатывает показ и добавление слов темы."""
    msg = _cb_message(cb)
    if msg is None:
        await cb.answer("Сообщение устарело — открой темы заново из меню.")
        return
    parts = _cb_data(cb).split(":")
    action, key = parts[1], parts[2]
    uid = cb.from_user.id
    if action == "learn":
        r = await learn_topic(uid, key)
        note = f"Добавлено {r['added']} слов темы «{TOPICS[key]['label']}»"
        await msg.answer(f"➕ Тема «{TOPICS[key]['label']}»: добавлено {r['added']} новых слов, всего {r['total']}.")
    else:
        topic = None if key == "none" else key
        async with runtime.db_pool.acquire() as conn:
            if topic is None:
                rows = await conn.fetch(
                    "SELECT word, translation FROM vocabulary WHERE user_id=$1 AND topic IS NULL ORDER BY id DESC LIMIT 15", uid
                )
            else:
                rows = await conn.fetch(
                    "SELECT word, translation FROM vocabulary WHERE user_id=$1 AND topic=$2 ORDER BY id DESC LIMIT 15", uid, topic
                )
        title = "🏷 Без темы" if topic is None else f"{TOPICS[topic]['emoji']} {TOPICS[topic]['label']}"
        if not rows:
            await msg.answer(f"{title}: пока пусто. Нажми «➕ Выучить».")
        else:
            text = f"<b>{title}</b>\n\n" + "\n".join(f"• <b>{r['word']}</b> — {r['translation'][:30]}" for r in rows)
            await msg.answer(text, parse_mode="HTML")
        note = "Готово"
    await cb.answer(note)


@dp.message(lambda msg: msg.text == "🎧 Аудио-повторы")
async def audio_menu(message: types.Message, state: FSMContext) -> None:
    """Открывает настройки аудио-повторов и отправляет пробную подборку."""
    user = message.from_user
    if user is None:
        return
    await state.clear()
    s = await db.get_settings(user.id)
    await message.answer(audio_text(s), parse_mode="HTML", reply_markup=audio_keyboard(s))


@dp.message(Command("audio_now"))
async def audio_now(message: types.Message) -> None:
    """Ручной тест: прислать подборку прямо сейчас."""
    user = message.from_user
    if user is None:
        return
    n = await send_audio_repeats_for(user.id, "morning")
    await message.answer(f"🎧 Отправлено слов: {n}")


async def send_dialog_line(message, kr, ru, corr="") -> None:
    """Отправляет реплику диалога с переводом и правкой."""
    text = f"<b>{kr}</b>"
    if ru:
        text += f"\n{ru}"
    if corr:
        text += f"\n{corr}"
    await message.answer(text, parse_mode="HTML")
    try:
        await _send_voice(message, kr)
    except Exception as e:
        logging.error(f"dialog voice: {e}")


@dp.message(lambda msg: msg.text == "💬 Диалоги")
async def dialogs_menu(message: types.Message, state: FSMContext) -> None:
    """Открывает выбор сценария мини-диалога."""
    await state.clear()
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"{sc['emoji']} {sc['title']}", callback_data=f"dialog:start:{key}")]
        for key, sc in DIALOG_SCENARIOS.items()
    ])
    await message.answer(
        "💬 <b>Мини-диалоги</b>\nВыбери сцену: бот сыграет роль, а ты отвечай на корейском.",
        parse_mode="HTML", reply_markup=kb
    )


@dp.callback_query(F.data.startswith("dialog:start:"))
async def dialog_start(cb: types.CallbackQuery, state: FSMContext) -> None:
    """Начинает диалог по выбранному сценарию."""
    msg = _cb_message(cb)
    if msg is None:
        await cb.answer("Сообщение устарело — открой режим заново из меню.")
        return
    key = _cb_data(cb).split(":")[2]
    sc = DIALOG_SCENARIOS.get(key)
    if not sc:
        await cb.answer("Сцена не найдена")
        return
    await state.set_state(BotStates.waiting_for_dialog)
    await state.update_data(scenario=key, turns=0, history=[])
    await msg.answer(
        f"{sc['emoji']} <b>{sc['title']}</b>\n"
        f"Ты: {sc['user_role']}.\nБот: {sc['bot_role']}.\n"
        f"Отвечай на корейском. «💡 Подсказка» даст фразу, «🛑 Завершить диалог» выйдет.",
        parse_mode="HTML", reply_markup=get_dialog_keyboard()
    )
    await send_dialog_line(msg, sc["opening_kr"], sc["opening_ru"])
    await cb.answer()


@dp.message(StateFilter(BotStates.waiting_for_dialog), lambda msg: msg.text == "💡 Подсказка")
async def dialog_hint(message: types.Message, state: FSMContext) -> None:
    """Показывает подсказку к текущей реплике диалога."""
    data = await state.get_data()
    sc = DIALOG_SCENARIOS.get(data.get("scenario"), {})
    hints = sc.get("hints", [])
    if not hints:
        await message.answer("Подсказок нет.")
        return
    kr, ru = random.choice(hints)
    await message.answer(f"💡 Попробуй: <b>{kr}</b>\n{ru}", parse_mode="HTML")
    try:
        await _send_voice(message, kr)
    except Exception as e:
        logging.debug(f"dialog_hint: нет данных сценария: {e}")


@dp.message(StateFilter(BotStates.waiting_for_dialog), lambda msg: msg.text == "🛑 Завершить диалог")
async def dialog_stop(message: types.Message, state: FSMContext) -> None:
    """Завершает диалог и подводит итог."""
    data = await state.get_data()
    turns = data.get("turns", 0)
    await state.clear()
    await message.answer(
        f"🛑 Диалог завершён. Реплик: {turns}. Отличная практика — возвращайся ещё!",
        reply_markup=get_main_keyboard()
    )


@dp.message(StateFilter(BotStates.waiting_for_dialog), F.text)
async def dialog_answer(message: types.Message, state: FSMContext) -> None:
    """Обрабатывает реплику пользователя в диалоге."""
    text = (message.text or "").strip()
    if text in MENU_LABELS:
        await state.clear()
        await message.answer("Диалог завершён.", reply_markup=get_main_keyboard())
        return
    data = await state.get_data()
    sc = DIALOG_SCENARIOS.get(data.get("scenario"))
    if not sc:
        await state.clear()
        await message.answer("Сцена потеряна — начни диалог заново.", reply_markup=get_main_keyboard())
        return
    history = data.get("history", [])
    turns = data.get("turns", 0)
    messages = [{"role": "system", "content": dialog_system_prompt(sc)}]
    messages += history[-8:]
    messages.append({"role": "user", "content": text})
    await _chat_action(message, "typing")
    try:
        raw = await cached_chat(messages, cache_parts=None, temperature=0.7, max_tokens=300)
    except Exception as e:
        logging.error(f"dialog llm: {e}")
        await message.answer("Не получилось ответить, попробуй ещё раз.")
        return
    kr, ru, corr = parse_dialog_reply(raw)
    history += [{"role": "user", "content": text}, {"role": "assistant", "content": raw}]
    turns += 1
    await state.update_data(history=history[-12:], turns=turns)
    await send_dialog_line(message, kr, ru, corr)
    if turns >= 10:
        await state.clear()
        await message.answer(
            "🎬 Сцена завершена — 10 реплик! Отличная работа.", reply_markup=get_main_keyboard()
        )


@dp.message(lambda msg: msg.text == "📝 Частицы")
async def particles_menu(message: types.Message, state: FSMContext) -> None:
    """Запускает упражнение на частицы."""
    user = message.from_user
    if user is None:
        return
    await state.clear()
    items = await particle_quiz_items(user.id, 6)
    await state.set_state(BotStates.waiting_for_particle)
    await state.update_data(items=items, idx=0, score=0)
    await send_particle_question(message, items, 0)


async def send_particle_question(message: types.Message, items: list, idx: int) -> None:
    """Отправляет вопрос на частицы с кнопками выбора."""
    it = items[idx]
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=o, callback_data=f"particle:ans:{i}")]
        for i, o in enumerate(it["options"])
    ])
    await message.answer(
        f"📝 <b>Вставь частицу</b> ({idx + 1}/{len(items)})\n\n{it['sentence_kr']}\n"
        f"<i>{it['sentence_ru']}</i>\nРоль: {it['role_ru']}",
        parse_mode="HTML", reply_markup=kb
    )


@dp.callback_query(F.data.startswith("particle:ans:"))
async def particle_answer(cb: types.CallbackQuery, state: FSMContext) -> None:
    """Проверяет ответ на частицу и ведёт счёт."""
    msg = _cb_message(cb)
    if msg is None:
        await cb.answer("Сообщение устарело — открой режим заново из меню.")
        return
    data = await state.get_data()
    items = data.get("items") or []
    idx = int(data.get("idx") or 0)
    score = int(data.get("score") or 0)
    if not items or idx >= len(items):
        await state.clear()
        await cb.answer()
        await msg.answer("Сессия завершена.", reply_markup=get_main_keyboard())
        return
    it = items[idx]
    chosen = it["options"][int(_cb_data(cb).split(":")[2])]
    ok = chosen == it["correct"]
    if ok:
        score += 1
    await db.bump_skill(cb.from_user.id, "grammar", correct=ok)
    idx += 1
    await state.update_data(idx=idx, score=score)
    head = "✅ Верно!" if ok else f"❌ Неверно. Правильно: {it['correct']}."
    await msg.answer(
        f"{head}\n{particle_explanation(it['noun'], it['role'], chosen)}", parse_mode="HTML"
    )
    await cb.answer()
    try:
        await msg.edit_reply_markup(reply_markup=None)
    except TelegramBadRequest:
        # намеренно глушим: сообщение уже изменено или удалено (Telegram 400)
        pass
    if idx < len(items):
        await send_particle_question(msg, items, idx)
    else:
        await state.clear()
        await msg.answer(f"🏁 Готово! Счёт: {score}/{len(items)}.", reply_markup=get_main_keyboard())


@dp.message(lambda msg: msg.text == "👂 Аудирование")
async def listening_menu(message: types.Message, state: FSMContext) -> None:
    """Запускает аудирование."""
    user = message.from_user
    if user is None:
        return
    await state.clear()
    q = await build_listening_question(user.id)
    await state.set_state(BotStates.waiting_for_listening)
    await state.update_data(question=q, idx=1, score=0)
    await send_listening_question(message, q, 1)


async def send_listening_question(message: types.Message, q: dict, idx: int) -> None:
    """Отправляет вопрос аудирования с аудио."""
    try:
        await _send_voice(
            message, q["kr"],
            caption=f"👂 Вопрос {idx}/{LISTENING_QUESTIONS}: прослушай и выбери перевод",
            reply_markup=get_listening_keyboard(),
        )
    except Exception as e:
        logging.error(f"listening tts: {e}")
        await message.answer(
            "⚠️ Озвучка не удалась — нажми «🔁 Повторить фразу» ниже.",
            reply_markup=get_listening_keyboard()
        )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=o, callback_data=f"listen:ans:{i}")]
        for i, o in enumerate(q["options"])
    ] + [
        [InlineKeyboardButton(text="🔁 Повторить фразу", callback_data="listen:repeat"),
         InlineKeyboardButton(text="🛑 Стоп", callback_data="listen:stop")]
    ])
    await message.answer("Выбери правильный перевод:", reply_markup=kb)


@dp.callback_query(F.data.startswith("listen:"))
async def listening_callback(cb: types.CallbackQuery, state: FSMContext) -> None:
    """Проверяет ответ аудирования и продолжает сессию."""
    msg = _cb_message(cb)
    if msg is None:
        await cb.answer("Сообщение устарело — открой режим заново из меню.")
        return
    data = await state.get_data()
    q = data.get("question")
    payload = _cb_data(cb)
    action = payload.split(":")[1]
    if action == "stop":
        await state.clear()
        try:
            await msg.edit_reply_markup(reply_markup=None)
        except TelegramBadRequest:
            # намеренно глушим: сообщение уже изменено или удалено (Telegram 400)
            pass
        await msg.answer(
            f"🛑 Аудирование остановлено. Счёт: {int(data.get('score') or 0)}/{max(1, int(data.get('idx') or 1) - 1)}.",
            reply_markup=get_main_keyboard()
        )
        await cb.answer()
        return
    if not q:
        await cb.answer("Сессия потеряна — начни заново кнопкой «👂 Аудирование».")
        return
    if action == "repeat":
        try:
            await _send_voice(msg, q["kr"])
        except Exception as e:
            logging.error(f"listening repeat tts: {e}")
        await cb.answer("Повторяю…")
        return
    choice = int(payload.split(":")[2])
    idx = int(data.get("idx") or 1)
    score = int(data.get("score") or 0)
    ok = choice == q["correct"]
    if ok:
        score += 1
    await db.bump_skill(cb.from_user.id, "listening", correct=ok)
    try:
        await msg.edit_reply_markup(reply_markup=None)
    except TelegramBadRequest:
        # намеренно глушим: сообщение уже изменено или удалено (Telegram 400)
        pass
    head = "✅ Верно!" if ok else f"❌ Неверно. Правильно: {q['ru']}."
    await msg.answer(f"{head}\nФраза: <b>{q['kr']}</b> — {q['ru']}", parse_mode="HTML")
    await cb.answer()
    if idx >= LISTENING_QUESTIONS:
        await state.clear()
        await msg.answer(
            f"🏁 Аудирование завершено! Счёт: {score}/{LISTENING_QUESTIONS}.",
            reply_markup=get_main_keyboard()
        )
        return
    new_q = await build_listening_question(cb.from_user.id)
    await state.update_data(question=new_q, idx=idx + 1, score=score)
    await send_listening_question(msg, new_q, idx + 1)


@dp.message(StateFilter(BotStates.waiting_for_listening), F.text)
async def listening_text_guard(message: types.Message, state: FSMContext) -> None:
    """Подсказывает отвечать кнопками во время аудирования."""
    if await _menu_escape(message, state):
        return
    text = (message.text or "").strip()
    data = await state.get_data()
    if text == "🛑 Завершить аудирование":
        await state.clear()
        await message.answer(
            f"🛑 Аудирование завершено. Счёт: {data.get('score', 0)}/{max(1, data.get('idx', 1) - 1)}.",
            reply_markup=get_main_keyboard()
        )
        return
    await message.answer(
        "👂 Сейчас режим аудирования: прослушай фразу и нажми один из четырёх вариантов "
        "под сообщением с вариантами. «🔁 Повторить» — прослушать ещё раз."
    )


@dp.message(lambda msg: msg.text == "📕 Ошибки")
async def mistakes_menu(message: types.Message, state: FSMContext) -> None:
    """Открывает разбор ошибок."""
    user = message.from_user
    if user is None:
        return
    await state.clear()
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT word, translation, mistakes FROM vocabulary WHERE user_id=$1 AND mistakes>=2 ORDER BY mistakes DESC",
            user.id
        )
    if not rows:
        await message.answer("📕 Словарь ошибок пуст — отличная работа! Слово попадает сюда после двух ошибок.")
        return
    lines = ["📕 <b>Словарь ошибок</b> (≥2 ошибок):\n"]
    for r in rows[:15]:
        lines.append(f"• <b>{r['word']}</b> — {r['translation']} · ошибок: {r['mistakes']}")
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔁 Повторить ошибки", callback_data="mist:start")]
    ])
    await message.answer("\n".join(lines), parse_mode="HTML", reply_markup=kb)


@dp.callback_query(F.data == "mist:start")
async def mistakes_start(cb: types.CallbackQuery, state: FSMContext) -> None:
    """Запускает разбор ошибок по кнопке."""
    msg = _cb_message(cb)
    if msg is None:
        await cb.answer("Сообщение устарело — открой режим заново из меню.")
        return
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, word, translation FROM vocabulary WHERE user_id=$1 AND mistakes>=2 ORDER BY mistakes DESC",
            cb.from_user.id
        )
    if not rows:
        await cb.answer("Ошибок нет")
        return
    pool = [{"id": r["id"], "word": r["word"], "translation": r["translation"]} for r in rows]
    await state.set_state(BotStates.waiting_for_mistakes_review)
    await state.update_data(pool=pool, idx=0, score=0)
    await msg.answer(f"🔁 Повторяем {len(pool)} слов с ошибками. Переведи на русский:")
    await send_mistake_question(msg, pool, 0)
    await cb.answer()


async def send_mistake_question(message: types.Message, pool: list, idx: int) -> None:
    """Отправляет очередной вопрос разбора ошибок."""
    it = pool[idx]
    await message.answer(f"📕 {idx + 1}/{len(pool)}: <b>{it['word']}</b>", parse_mode="HTML")


@dp.message(StateFilter(BotStates.waiting_for_mistakes_review), F.text)
async def mistakes_review_answer(message: types.Message, state: FSMContext) -> None:
    """Проверяет ответ в разборе ошибок."""
    user = message.from_user
    if user is None:
        return
    text = (message.text or "").strip()
    if text in MENU_LABELS:
        await state.clear()
        await message.answer("Повторение остановлено.", reply_markup=get_main_keyboard())
        return
    data = await state.get_data()
    pool = data.get("pool") or []
    idx = int(data.get("idx") or 0)
    score = int(data.get("score") or 0)
    if not pool or idx >= len(pool):
        await state.clear()
        await message.answer("Сессия завершена.", reply_markup=get_main_keyboard())
        return
    it = pool[idx]
    kind = match_quality(text, it["translation"])
    quality = compute_quality(kind, None)
    if kind == "correct":
        score += 1
        await message.answer(f"✅ Верно! {it['word']} — {it['translation']}")
    elif kind == "almost":
        await message.answer(f"🤔 Почти. Точно: {it['translation']}")
    else:
        await message.answer(f"❌ Неверно. Правильно: {it['translation']}")
    await db.update_srs(user.id, it["id"], quality)
    idx += 1
    await state.update_data(idx=idx, score=score)
    if idx < len(pool):
        await send_mistake_question(message, pool, idx)
    else:
        await state.clear()
        await message.answer(
            f"🏁 Готово! Счёт: {score}/{len(pool)}. Эти слова получили приоритет в повторении.",
            reply_markup=get_main_keyboard()
        )


def wordday_text(s: dict) -> str:
    """Формирует текст настроек слова дня."""
    return (
        "🌅 <b>Слово дня</b>\n\n"
        f"Статус: {'включено ✅' if s['wordday_enabled'] else 'выключено 🔕'}\n"
        f"Время: {s['wordday_hour']}:00 ({_utc_label(s['tz_offset'])})\n\n"
        "Каждый день в это время бот пришлёт новое слово с этимологией, "
        "культурным контекстом и озвучкой."
    )


def wordday_keyboard(s: dict) -> InlineKeyboardMarkup:
    """Собирает клавиатуру выбора часа слова дня."""
    hours = [7, 8, 9, 10, 12, 18, 20, 21]
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="🌅 Включено" if s['wordday_enabled'] else "🔕 Выключено",
            callback_data="wordday:toggle"
        )],
        [InlineKeyboardButton(
            text=(f"•{h}•" if h == s['wordday_hour'] else str(h)),
            callback_data=f"wordday:hour:{h}"
        ) for h in hours],
        [InlineKeyboardButton(text="📖 Показать слово дня сейчас", callback_data="wordday:show")],
    ])


@dp.message(lambda msg: msg.text == "🌅 Слово дня")
async def wordday_menu(message: types.Message, state: FSMContext) -> None:
    """Открывает настройки слова дня."""
    user = message.from_user
    if user is None:
        return
    await state.clear()
    s = await db.get_settings(user.id)
    await message.answer(wordday_text(s), parse_mode="HTML", reply_markup=wordday_keyboard(s))


@dp.callback_query(F.data.startswith("wordday:"))
async def wordday_callback(cb: types.CallbackQuery, _state: FSMContext) -> None:
    """Обрабатывает настройки и показ слова дня."""
    uid = cb.from_user.id
    parts = _cb_data(cb).split(":")
    action = parts[1]
    if action == "show":
        async with runtime.db_pool.acquire() as conn:
            day = await db.user_local_day(conn, uid)
        wd = await get_or_create_wordday(uid, day)
        await send_wordday_message(uid, wd)
        await cb.answer()
        return
    hour = _parse_hour(parts, WORDDAY_HOURS) if action == "hour" else None
    if action == "hour" and hour is None:
        await cb.answer("Недопустимое время")
        return
    async with runtime.db_pool.acquire() as conn:
        await conn.execute(db.ENSURE_USER_SQL, uid)
        if action == "toggle":
            await conn.execute(
                "UPDATE user_settings SET wordday_enabled = NOT wordday_enabled WHERE user_id=$1", uid
            )
        elif action == "hour":
            await conn.execute(
                "UPDATE user_settings SET wordday_hour=$1, last_wordday=NULL WHERE user_id=$2",
                hour, uid
            )
    await _refresh_settings_message(cb, uid, wordday_text, wordday_keyboard)


@dp.message(lambda msg: msg.text == "🏅 Рейтинг")
async def circles_menu(message: types.Message, state: FSMContext) -> None:
    """Открывает меню кругов друзей."""
    user = message.from_user
    if user is None:
        return
    await state.clear()
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT c.id, c.title, c.code FROM circle_members m JOIN friend_circles c ON c.id=m.circle_id WHERE m.user_id=$1",
            user.id)
    kb = [[InlineKeyboardButton(text=f"📊 {r['title']}", callback_data=f"circle:top:{r['id']}")] for r in rows]
    kb.append([
        InlineKeyboardButton(text="🆕 Создать круг", callback_data="circle:create"),
        InlineKeyboardButton(text="✉️ Ввести код", callback_data="circle:join"),
    ])
    head = "🏅 <b>Рейтинг среди друзей</b>\n"
    head += ("\n".join(f"• {r['title']} (код {r['code']})" for r in rows) + "\n") if rows else "У тебя пока нет кругов.\n"
    await message.answer(
        head + "Создай круг и поделись кодом или введи код друга.",
        parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb)
    )


@dp.callback_query(F.data.startswith("circle:"))
async def circle_callback(cb: types.CallbackQuery, state: FSMContext) -> None:
    """Обрабатывает действия в кругах: создание, вход, топ."""
    msg = _cb_message(cb)
    if msg is None:
        await cb.answer("Сообщение устарело — открой круги заново из меню.")
        return
    parts = _cb_data(cb).split(":")
    action = parts[1]
    uid = cb.from_user.id
    if action == "create":
        await db.ensure_display_name(uid, cb.from_user.first_name or "")
        try:
            _, code = await db.create_circle(uid, f"Круг {cb.from_user.first_name or uid}")
        except RuntimeError:
            await msg.answer("⚠️ Не удалось создать круг — попробуй ещё раз.")
            await cb.answer()
            return
        await msg.answer(
            f"🆕 Круг создан! Код для друзей: <b>{code}</b>\nПоделись им — друзья введут код и попадут в рейтинг.",
            parse_mode="HTML")
    elif action == "join":
        await state.set_state(BotStates.waiting_for_circle_code)
        await msg.answer("✉️ Пришли код круга (6 символов):")
    elif action == "top":
        await msg.answer(await reports.build_leaderboard_text(int(parts[2]), uid, "week"), parse_mode="HTML")
    await cb.answer()


@dp.message(StateFilter(BotStates.waiting_for_circle_code), F.text)
async def circle_code_handler(message: types.Message, state: FSMContext) -> None:
    """Присоединяет к кругу по введённому коду."""
    user = message.from_user
    if user is None:
        await state.clear()
        await message.answer("Не удалось определить пользователя.")
        return
    code = (message.text or "").strip().upper()
    await state.clear()
    await db.ensure_display_name(user.id, user.first_name or "")
    async with runtime.db_pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO user_settings (user_id, display_name) VALUES ($1,$2)
               ON CONFLICT (user_id) DO UPDATE SET display_name=COALESCE(NULLIF(user_settings.display_name,''), EXCLUDED.display_name)""",
            user.id, user.first_name or "")
        row = await conn.fetchrow("SELECT id, title FROM friend_circles WHERE code=$1", code)
        if not row:
            await message.answer("❌ Круг с таким кодом не найден.")
            return
        await conn.execute(
            "INSERT INTO circle_members (circle_id, user_id) VALUES ($1,$2) ON CONFLICT DO NOTHING",
            row["id"], user.id)
    await message.answer(f"✅ Ты в круге «{row['title']}»!")
    await message.answer(
        await reports.build_leaderboard_text(row["id"], user.id, "week"), parse_mode="HTML")


@dp.message(Command("forecast"))
async def forecast_command(message: types.Message) -> None:
    """Показывает прогноз достижения цели по /forecast."""
    user = message.from_user
    if user is None:
        return
    await message.answer(await reports.forecast_line(user.id), parse_mode="HTML")


@dp.message(Command("report"))
async def report_command(message: types.Message) -> None:
    """Показывает отчёт за неделю или месяц по /report."""
    user = message.from_user
    if user is None:
        return
    parts = (message.text or "").split()
    days = 30 if (len(parts) > 1 and parts[1].lower().startswith("month")) else 7
    rep = await reports.compute_report(user.id, days)
    await message.answer(
        reports.build_report_text(rep, "Месячный отчёт" if days == 30 else "Недельный отчёт") + "\n\n" + await reports.forecast_line(user.id),
        parse_mode="HTML"
    )


def report_settings_text(s: dict) -> str:
    """Формирует текст настроек отчётов."""
    return (
        "📊 <b>Недельный/месячный отчёт</b>\n\n"
        f"Статус: {'включён ✅' if s['report_enabled'] else 'выключен 🔕'}\n"
        f"Приходит по воскресеньям в {s['report_hour']}:00 ({_utc_label(s['tz_offset'])}).\n"
        "Месячный — в первое воскресенье месяца за прошлый месяц.\n\n"
        "Кнопки ниже покажут отчёт сразу."
    )


def report_settings_keyboard(s: dict) -> InlineKeyboardMarkup:
    """Собирает клавиатуру настроек отчётов."""
    hours = [9, 12, 18, 20]
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="📊 Включён" if s['report_enabled'] else "🔕 Выключен", callback_data="report:toggle")],
        [InlineKeyboardButton(
            text=(f"•{h}•" if h == s['report_hour'] else str(h)), callback_data=f"report:hour:{h}"
        ) for h in hours],
        [InlineKeyboardButton(text="📨 Недельный сейчас", callback_data="report:week"),
         InlineKeyboardButton(text="📨 Месячный сейчас", callback_data="report:month")],
    ])


@dp.message(lambda msg: msg.text == "📊 Отчёт")
async def report_menu(message: types.Message, state: FSMContext) -> None:
    """Открывает настройки отчётов."""
    user = message.from_user
    if user is None:
        return
    await state.clear()
    s = await db.get_settings(user.id)
    await message.answer(
        report_settings_text(s), parse_mode="HTML", reply_markup=report_settings_keyboard(s))


@dp.callback_query(F.data.startswith("report:"))
async def report_callback(cb: types.CallbackQuery, _state: FSMContext) -> None:
    """Обрабатывает показ отчёта и настройки расписания."""
    msg = _cb_message(cb)
    if msg is None:
        await cb.answer("Сообщение устарело — открой отчёты заново из меню.")
        return
    uid = cb.from_user.id
    parts = _cb_data(cb).split(":")
    action = parts[1]
    if action in ("week", "month"):
        days = 30 if action == "month" else 7
        rep = await reports.compute_report(uid, days)
        await msg.answer(
            reports.build_report_text(rep, "Месячный отчёт" if days == 30 else "Недельный отчёт")
            + "\n\n" + await reports.forecast_line(uid),
            parse_mode="HTML"
        )
        await cb.answer()
        return
    hour = _parse_hour(parts, REPORT_HOURS) if action == "hour" else None
    if action == "hour" and hour is None:
        await cb.answer("Недопустимое время")
        return
    async with runtime.db_pool.acquire() as conn:
        await conn.execute(db.ENSURE_USER_SQL, uid)
        if action == "toggle":
            await conn.execute(
                "UPDATE user_settings SET report_enabled = NOT report_enabled WHERE user_id=$1", uid)
        elif action == "hour":
            await conn.execute(
                "UPDATE user_settings SET report_hour=$1 WHERE user_id=$2", hour, uid)
    await _refresh_settings_message(cb, uid, report_settings_text, report_settings_keyboard)


# ============================================
# INLINE-РЕЖИМ (@sunday_vsd_bot слово в любом чате)
# ============================================
async def llm_inline(text: str, direction: str) -> str:
    """Переводит текст для inline-режима через LLM."""
    prompt = inline_prompt(text, direction)
    try:
        return await cached_chat(
            [{"role": "user", "content": prompt}],
            cache_parts=(text, direction, "inline"),
            temperature=0.2, max_tokens=60,
        )
    except Exception as e:
        logging.error(f"inline llm: {e}")
        return ""


async def inline_translate(query: str) -> tuple[str, str] | None:
    """Переводит inline-запрос: seed, кэш или LLM."""
    q = query.strip()
    if not q:
        return None
    if q in runtime.INLINE_CACHE:
        return runtime.INLINE_CACHE[q]
    m = HANGUL_RE.search(q)
    if m:
        ko = m.group(0)
        ru = INLINE_SEED.get(ko) or await llm_inline(ko, "ko")
        result = (ko, ru)
    else:
        ru = q.lower()
        ko = INLINE_SEED.get(ru) or await llm_inline(ru, "ru")
        result = (ko, ru)
    if result[0] and result[1]:
        while len(runtime.INLINE_CACHE) >= INLINE_CACHE_MAX:
            runtime.INLINE_CACHE.pop(next(iter(runtime.INLINE_CACHE)))
        runtime.INLINE_CACHE[q] = result
    return result


@dp.inline_query()
async def inline_handler(inline_query: types.InlineQuery) -> None:
    """Отвечает на inline-запрос переводом в любом чате."""
    q = (inline_query.query or "").strip()
    results = []
    if q:
        tr = await inline_translate(q)
        if tr and tr[0] and tr[1]:
            ko, ru = tr
            results.append(types.InlineQueryResultArticle(
                id="tr", title=f"{ko} — {ru}",
                description="Нажми, чтобы отправить перевод в чат",
                input_message_content=types.InputTextMessageContent(
                    message_text=f"🇰🇷 <b>{ko}</b> — 🇷🇺 {ru}\n<i>через @sunday_vsd_bot</i>",
                    parse_mode="HTML"),
            ))
            if PUBLIC_URL.startswith("https://"):
                tts_url = f"{PUBLIC_URL}/api/tts?text={quote(ko)}&lang=ko"
                results.append(types.InlineQueryResultAudio(
                    id="vo", audio_url=tts_url, title=f"🔊 {ko}",
                    performer="Sunday", caption=f"{ko} — {ru}",
                ))
    if not results:
        for i, (k, r) in enumerate(list(INLINE_SEED.items())[:6]):
            results.append(types.InlineQueryResultArticle(
                id=f"s{i}", title=f"{k} — {r}",
                description="Подсказка: введи своё слово",
                input_message_content=types.InputTextMessageContent(
                    message_text=f"🇰🇷 <b>{k}</b> — 🇷🇺 {r}", parse_mode="HTML"),
            ))
    try:
        await inline_query.answer(
            results, cache_time=300, is_personal=False,
            switch_pm_text="Открыть Sunday", switch_pm_parameter="inline",
        )
    except TelegramBadRequest as e:
        logging.warning(f"inline answer: {e}")


# ============================================
# /random С ФИЛЬТРОМ (тема=еда уровень=1)
# ============================================
async def send_random_word(message: types.Message, topic: str | None = None, level: int | None = None) -> None:
    """Отправляет случайное слово с учётом фильтров темы и уровня."""
    user = message.from_user
    if user is None:
        return
    async with runtime.db_pool.acquire() as conn:
        q = "SELECT word, translation, topic, level FROM vocabulary WHERE user_id=$1"
        args: list[int | str] = [user.id]
        i = 2
        if topic:
            q += f" AND topic=${i}"
            args.append(topic)
            i += 1
        if level is not None:
            q += f" AND level=${i}"
            args.append(level)
            i += 1
        q += " ORDER BY random() LIMIT 1"
        row = await conn.fetchrow(q, *args)
    if not row:
        hint = "Попробуй /random без фильтров или добавь слова в словарь."
        if topic:
            hint = f"В теме «{TOPICS[topic]['label']}» нет слов" + (f" уровня {level}" if level is not None else "") + ". " + hint
        elif level is not None:
            hint = f"Нет слов уровня {level}. " + hint
        await message.answer("🎲 " + hint)
        return
    kr, ru = row["word"], row["translation"]
    lines = [f"🎲 <b>{kr}</b> — {ru}"]
    if row["topic"] and row["topic"] in TOPICS:
        lines.append(f"🏷 {TOPICS[row['topic']]['emoji']} {TOPICS[row['topic']]['label']}")
    if row["level"] is not None:
        lines.append(f"🎚 TOPIK {row['level']}")
    await message.answer("\n".join(lines), parse_mode="HTML")
    try:
        await _send_voice(message, kr)
    except Exception as e:
        logging.error(f"random voice: {e}")


@dp.message(Command("random"))
async def random_command(message: types.Message) -> None:
    """Отправляет случайное слово с фильтрами из /random."""
    topic, level = parse_random_filters(message.text or "")
    await send_random_word(message, topic, level)


@dp.message(F.text.startswith("🎲")) # намеренно префикс: ловим и «🎲», и «🎲 Случайное слово»
async def random_button(message: types.Message, state: FSMContext) -> None:
    """Отправляет случайное слово по кнопке."""
    await state.clear()
    await send_random_word(message)


# ============================================
# АДМИН-КОМАНДЫ
# ============================================
def _speech_label(d: dict) -> str:
    """Человекочитаемая метка уровня речи."""
    return SPEECH_LABELS.get(d["speech"], d["speech"])


def _culture_text(d: dict) -> str:
    """Формирует HTML-текст культурной справки."""
    return f"🎎 <b>{d['word']}</b> · {_speech_label(d)}\n{d['note']}"


@dp.message(Command("stats"))
async def admin_stats(message: types.Message) -> None:
    """Показывает сводную статистику бота (админ)."""
    user = message.from_user
    if user is None:
        return
    if not is_admin(user.id):
        await message.answer("⛔ Доступ запрещён.")
        return
    parts = (message.text or "").split()
    if len(parts) < 2:
        await message.answer("Использование: /stats <user_id>")
        return
    try:
        uid = int(parts[1])
    except ValueError:
        # намеренно: невалидный user_id — отвечаем админу, лог не нужен
        await message.answer("⚠️ Неверный user_id.")
        return
    async with runtime.db_pool.acquire() as conn:
        user = await conn.fetchrow("SELECT * FROM user_settings WHERE user_id=$1", uid)
        if not user:
            await message.answer(f"Пользователь {uid} не найден.")
            return
        words = await conn.fetchval("SELECT COUNT(*) FROM vocabulary WHERE user_id=$1", uid)
        learned = await conn.fetchval("SELECT COUNT(*) FROM vocabulary WHERE user_id=$1 AND interval>=4", uid)
        streak = await db.active_streak(conn, uid)
        actions = await conn.fetchval(
            "SELECT COALESCE(SUM(actions),0) FROM activity WHERE user_id=$1", uid)
        last_activity = await conn.fetchval(
            "SELECT MAX(created_at) FROM history WHERE user_id=$1", uid)
    lines = [
        f"📊 <b>Статистика пользователя {uid}</b>",
        f"👤 Имя: {user.get('display_name') or '—'}",
        f"📚 Слов в словаре: <b>{words}</b>",
        f"✅ Выучено (interval≥4): <b>{learned}</b>",
        f"🔥 Стрик: <b>{streak}</b> дн.",
        f"🔁 Всего действий: <b>{actions}</b>",
        f"⏱ Последняя активность: {last_activity:%d.%m.%Y %H:%M}" if last_activity else "⏱ Последняя активность: —",
        f"🎯 Цель: {user.get('goal_words', 500)} слов",
        f"🌅 Слово дня: {'вкл' if user.get('wordday_enabled') else 'выкл'} в {user.get('wordday_hour', 9)}:00",
        f"📊 Отчёты: {'вкл' if user.get('report_enabled') else 'выкл'}",
    ]
    await message.answer("\n".join(lines), parse_mode="HTML")


@dp.message(Command("reset_srs"))
async def admin_reset_srs(message: types.Message) -> None:
    """Сбрасывает SRS: /reset_srs <id> — предупреждение, <id> confirm — необратимый сброс."""
    user = message.from_user
    if user is None:
        return
    if not is_admin(user.id):
        await message.answer("⛔ Доступ запрещён.")
        return
    parts = (message.text or "").split()
    if len(parts) < 2:
        await message.answer("Использование: /reset_srs <user_id> [confirm]")
        return
    try:
        uid = int(parts[1])
    except ValueError:
        await message.answer("⚠️ Неверный user_id.")
        return
    confirmed = len(parts) > 2 and parts[2].lower() == "confirm"
    async with runtime.db_pool.acquire() as conn:
        db_user = await conn.fetchrow(                       # ← было user
            "SELECT user_id FROM user_settings WHERE user_id=$1", uid
        )
        if not db_user:                                      # ← было user
            await message.answer(f"Пользователь {uid} не найден.")
            return
        total = await conn.fetchval(
            "SELECT COUNT(*) FROM vocabulary WHERE user_id=$1", uid
        ) or 0
        if not confirmed:
            await message.answer(
                f"⚠️ Сброс SRS для <b>{uid}</b>: {total} слов потеряют интервалы, EF и прогресс повторений.\n"
                f"Действие необратимо. Подтверждение: <code>/reset_srs {uid} confirm</code>",
                parse_mode="HTML")
            return
        await conn.execute(
            """UPDATE vocabulary SET
                   interval=0, ef=2.5, reps=0, next_review=now()
               WHERE user_id=$1""",
            uid)
    await message.answer(f"✅ SRS сброшен для пользователя {uid} ({total} слов).")
    logging.info(f"admin {user.id} reset SRS for {uid} ({total} words)")


@dp.message(Command("monitor"))
async def monitor_command(message: types.Message) -> None:
    """Показывает состояние мониторинга (админ)."""
    user = message.from_user
    if user is None:
        return
    if not is_admin(user.id):
        await message.answer("⛔ Доступ запрещён.")
        return
    db_state = "✅" if runtime.MON["db_ok"] else "❌"
    inc = "🚨 инцидент" if runtime.MON["incident"] else "спокойно"
    await message.answer(
        f"📡 <b>Мониторинг Sunday</b>\n"
        f"DB: {db_state} · подряд ошибок: {runtime.MON['cons']} · {inc}\n"
        f"uptime: {int(time.time() - START_TIME)} с · webhook: {USE_WEBHOOK}\n"
        f"последняя проверка: {runtime.MON['last_check'] or '—'}\n"
        f"Порог алерта: {MONITOR_FAIL_THRESHOLD} мин.",
        parse_mode="HTML")


@dp.message(Command("broadcast"))
async def admin_broadcast(message: types.Message) -> None:
    """Рассылает сообщение всем пользователям (админ)."""
    user = message.from_user
    if user is None:
        return
    if not is_admin(user.id):
        await message.answer("⛔ Доступ запрещён.")
        return
    text = (message.text or "").split(maxsplit=1)
    if len(text) < 2 or not text[1].strip():
        await message.answer("Использование: /broadcast <сообщение>")
        return
    msg_text = text[1].strip()
    async with runtime.db_pool.acquire() as conn:
        users = await conn.fetch("SELECT user_id FROM user_settings")
    sent, failed, blocked = 0, 0, 0
    progress = await message.answer(f"📢 Рассылаю {len(users)} пользователям…")
    for i, u in enumerate(users, 1):
        try:
            await bot.send_message(u["user_id"], msg_text, parse_mode="HTML")
            sent += 1
        except TelegramForbiddenError:
            # намеренно: пользователь заблокировал бота — ожидаемый отказ
            blocked += 1
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after + 1)
            failed += 1
        except Exception as e:
            failed += 1
            logging.error(f"broadcast to {u['user_id']}: {e}")
        await asyncio.sleep(BROADCAST_DELAY)
        if i % 50 == 0:
            try:
                await progress.edit_text(
                    f"📢 {i}/{len(users)}: отправлено {sent}, ошибок {failed}, заблокировали {blocked}")
            except TelegramBadRequest as e:
                logging.debug(f"broadcast: не удалось обновить прогресс: {e}")
    try:
        await progress.edit_text(
            f"✅ Рассылка завершена: {sent} отправлено, {failed} ошибок, {blocked} заблокировали бота.")
    except TelegramBadRequest as e:
        logging.debug(f"broadcast: итог не отредактирован: {e}")
    logging.info(f"admin {user.id} broadcast to {sent}/{len(users)} users")


@dp.message(Command("packs"))
async def packs_command(message: types.Message) -> None:
    """Показывает тематические пакеты слов."""
    kb = [
        [InlineKeyboardButton(text=f"{p['emoji']} {p['title']} ({len(p['words'])})", callback_data=f"pack:learn:{pid}")]
        for pid, p in WORD_PACKS.items()
    ]
    await message.answer(
        "📦 <b>Пакеты слов «под ключ»</b>\nВыбери пакет — добавлю все слова в словарь сразу.",
        parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))


@dp.callback_query(F.data.startswith("pack:learn:"))
async def pack_learn_cb(cb: types.CallbackQuery) -> None:
    """Добавляет слова выбранного пакета."""
    msg = _cb_message(cb)
    if msg is None:
        await cb.answer("Сообщение устарело — открой пакеты заново из меню.")
        return
    pid = _cb_data(cb).split(":")[2]
    p = WORD_PACKS.get(pid)
    if not p:
        await cb.answer("Нет такого пакета")
        return
    async with runtime.db_pool.acquire() as conn:
        added = await _add_pack_words(conn, cb.from_user.id, p["words"])
    await db.bump_activity(cb.from_user.id, added)
    await msg.answer(
        f"{p['emoji']} Пакет «{p['title']}»: добавлено {added} слов, пропущено уже существующих: {len(p['words']) - added}.")
    await cb.answer()


@dp.callback_query(F.data.startswith("culture:"))
async def culture_cb(cb: types.CallbackQuery) -> None:
    """Показывает культурную справку по кнопке."""
    msg = _cb_message(cb)
    if msg is None:
        await cb.answer("Сообщение устарело — запроси справку заново.")
        return
    word = _cb_data(cb).split(":", 1)[1]
    d = await get_culture(word)
    await msg.answer(_culture_text(d), parse_mode="HTML")
    await cb.answer()


@dp.message(Command("culture"))
async def culture_command(message: types.Message) -> None:
    """Показывает культурную справку по /culture."""
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await message.answer("Использование: /culture <слово или фраза>")
        return
    d = await get_culture(parts[1].strip())
    await message.answer(_culture_text(d), parse_mode="HTML")


@dp.message(Command("videos"))
async def videos_command(message: types.Message) -> None:
    """Показывает видео-разборы по /videos."""
    parts = (message.text or "").split()
    lvl = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
    async with runtime.db_pool.acquire() as conn:
        pins = {r["lesson_id"]: r["url"] for r in await conn.fetch("SELECT lesson_id, url FROM video_pins")}
    kb = []
    for lsn in VIDEO_LESSONS:
        if lvl and lsn["level"] != lvl:
            continue
        kb.append([InlineKeyboardButton(text=f"▶ {lsn['title']} (ур.{lsn['level']})", url=lesson_url(lsn, pins.get(lsn["id"])))])
    kb.append([InlineKeyboardButton(text="📺 Каналы", callback_data="videos:channels")])
    await message.answer(
        "🎬 <b>Видео-разборы грамматики</b>\nКурируемая подборка ссылок на официальные каналы авторов. /videos 1 — фильтр по уровню.\n<i>Sunday не связан с каналами; права на видео принадлежат авторам.</i>",
        parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))


@dp.callback_query(F.data == "videos:channels")
async def videos_channels_cb(cb: types.CallbackQuery) -> None:
    """Показывает проверенные каналы."""
    msg = _cb_message(cb)
    if msg is None:
        await cb.answer("Сообщение устарело — открой видео заново из меню.")
        return
    kb = [[InlineKeyboardButton(text=f"{'🇷🇺' if c['lang'] == 'ru' else '🇺🇸'} {c['name']}", url=c["url"])]
          for c in VIDEO_CHANNELS.values()]
    await msg.answer("📺 Проверенные каналы:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    await cb.answer()


@dp.message(Command("addvideo"))
async def addvideo_command(message: types.Message, _state: FSMContext) -> None:
    """Закрепляет видео за уроком (админ)."""
    user = message.from_user
    if user is None:
        return
    if not is_admin(user.id):
        await message.answer("⛔ Доступ запрещён.")
        return
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 3:
        await message.answer("Использование: /addvideo <lesson_id> <https://youtube…>")
        return
    lid, url = parts[1], parts[2]
    lesson: dict[str, Any] | None = next((lsn for lsn in VIDEO_LESSONS if lsn["id"] == lid), None)
    if lesson is None:
        await message.answer("⚠️ Неверный lesson_id или URL.")
        return
    if not (url.startswith("https://") and is_youtube_url(url)):
        await message.answer("⚠️ Неверный lesson_id или URL.")
        return
    title = lesson["title"]
    await db.pin_video(lid, url, title, user.id)
    await message.answer(f"✅ Закреплено видео для «{title}».")


@dp.message(Command("drama"))
async def drama_command(message: types.Message) -> None:
    """Показывает список дорам-паков."""
    kb = []
    for did, d in DRAMA_PACKS.items():
        kb.append([
            InlineKeyboardButton(text=f"{d['emoji']} {d['title']}", callback_data=f"drama:show:{did}"),
            InlineKeyboardButton(text="➕ Выучить", callback_data=f"drama:learn:{did}"),
        ])
    await message.answer(
        "🎬 <b>Подборки по дорамам</b>\nСловарь конкретных сериалов с контекстом сцен. "
        "Реплики — учебные реконструкции по мотивам сцен.",
        parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))


@dp.callback_query(F.data.startswith("drama:"))
async def drama_callback(cb: types.CallbackQuery) -> None:
    """Обрабатывает показ и добавление слов дорамы."""
    msg = _cb_message(cb)
    if msg is None:
        await cb.answer("Сообщение устарело — открой дорамы заново из меню.")
        return
    parts = _cb_data(cb).split(":")
    action, did = parts[1], parts[2]
    d = DRAMA_PACKS.get(did)
    if not d:
        await cb.answer("Дорама не найдена")
        return
    if action == "learn":
        words = d["words"]
        async with runtime.db_pool.acquire() as conn:
            added = await _add_pack_words(conn, cb.from_user.id, [(w[0], w[1], w[2]) for w in words])
            await conn.executemany(
                """INSERT INTO drama_scenes (user_id, word, drama_id, episode, line_kr, line_ru, scene)
                   VALUES ($1,$2,$3,$4,$5,$6,$7)
                   ON CONFLICT (user_id, word) DO UPDATE SET
                     drama_id=EXCLUDED.drama_id, episode=EXCLUDED.episode,
                     line_kr=EXCLUDED.line_kr, line_ru=EXCLUDED.line_ru, scene=EXCLUDED.scene""",
                [(cb.from_user.id, kr, did, ep, lkr, lru, sc) for kr, ru, lv, ep, lkr, lru, sc in words],
            )
        await db.bump_activity(cb.from_user.id, added)
        await msg.answer(f"{d['emoji']} «{d['title']}»: добавлено {added} слов, пропущено {len(words) - added}.")
        await cb.answer()
        return
    lines = [f"{d['emoji']} <b>{d['title']}</b>\n"]
    for kr, ru, lv, ep, lkr, lru, sc in d["words"][:5]:
        lines.append(f"• <b>{kr}</b> — {ru} (TOPIK {lv})\n  🎬 {ep}: {sc}\n  💬 {lkr}\n  🇷🇺 {lru}")
    await msg.answer("\n".join(lines), parse_mode="HTML")
    await cb.answer()


@dp.message(Command("season"))
async def season_command(message: types.Message) -> None:
    """Показывает сезонные темы по /season."""
    user = message.from_user
    if user is None:
        return
    async with runtime.db_pool.acquire() as conn:
        day = await db.user_local_day(conn, user.id)
    active = holiday_today(day)
    nxt = next_holiday(day)
    kb = [[InlineKeyboardButton(text=f"{h['emoji']} {h['title']}", callback_data=f"season:learn:{hid}")]
          for hid, h in HOLIDAYS.items()]
    head = ""
    if active:
        h = HOLIDAYS[active]
        head = f"{h['emoji']} <b>Сегодня {h['title']}!</b>\n{h['greeting']['kr']} — {h['greeting']['ru']}\n\n"
    elif nxt:
        head = f"Ближайший праздник: {nxt['emoji']} {nxt['title']} через {nxt['days_left']} дн.\n\n"
    await message.answer(
        head + "🎑 <b>Сезонные темы</b>\nСлова и традиции к праздникам. Выбери — добавлю слова в словарь.",
        parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))


@dp.callback_query(F.data.startswith("season:learn:"))
async def season_learn_cb(cb: types.CallbackQuery) -> None:
    """Добавляет слова праздника."""
    msg = _cb_message(cb)
    if msg is None:
        await cb.answer("Сообщение устарело — открой праздники заново.")
        return
    hid = _cb_data(cb).split(":")[2]
    h = HOLIDAYS.get(hid)
    if not h:
        await cb.answer("Праздник не найден")
        return
    async with runtime.db_pool.acquire() as conn:
        added = await _add_pack_words(conn, cb.from_user.id, h["words"])
    await db.bump_activity(cb.from_user.id, added)
    await msg.answer(
        f"{h['emoji']} «{h['title']}»: добавлено {added} слов.\n"
        f"{h['greeting']['kr']} — {h['greeting']['ru']}\n" + "\n".join("• " + t for t in h["traditions"][:3]))
    await cb.answer()


@dp.message(F.text)
async def chat_handler(message: types.Message, _state: FSMContext) -> None:
    """Обработчик обычных сообщений."""
    user = message.from_user
    if user is None:
        return
    user_id = user.id
    user_text = message.text
    if not user_text:
        return
    if user_text.startswith("/"):
        await message.answer("Неизвестная команда — используй кнопки меню.")
        return

    if user_text == "🔔 Напоминания":
        s = await db.get_settings(user_id)
        await message.answer(settings_text(s), parse_mode="HTML", reply_markup=settings_keyboard(s))
        return

    if user_text == "🗣 Объясни грамматику":
        user_text = "Ученик хочет разобрать грамматику. Предложи популярную тему для начинающих и объясни ее."

    await process_and_reply(message, user_id, user_text)


# ============================================
# 17. НАСТРОЙКИ УВЕДОМЛЕНИЙ
# ============================================
def _utc_label(tz_offset: int) -> str:
    """Метка часового пояса вида UTC+3."""
    sign = "+" if tz_offset >= 0 else ""
    return f"UTC{sign}{tz_offset}"


def _parse_hour(parts: list[str], allowed: tuple[int, ...]) -> int | None:
    """Достаёт час из callback_data и проверяет, что он разрешён."""
    if len(parts) < 3 or not parts[2].isdigit():
        return None
    h = int(parts[2])
    return h if h in allowed else None


async def _refresh_settings_message(cb: types.CallbackQuery, user_id: int, text_fn, kb_fn) -> None:
    """Перерисовывает сообщение настроек после изменения."""
    msg = _cb_message(cb)
    if msg is None:
        await cb.answer("Сообщение устарело — открой настройки заново.")
        return
    s = await db.get_settings(user_id)
    await cb.answer("Сохранено")
    try:
        await msg.edit_text(text_fn(s), parse_mode="HTML", reply_markup=kb_fn(s))
    except TelegramBadRequest:
        # намеренно глушим: сообщение уже изменено или удалено (Telegram 400)
        pass


def settings_text(s: dict) -> str:
    """Формирует текст настроек напоминаний."""
    return (
        "🔔 <b>Напоминания</b>\n\n"
        f"Статус: {'включены ✅' if s['reminders_enabled'] else 'выключены 🔕'}\n"
        f"Время: {s['reminder_hour']}:00 ({_utc_label(s['tz_offset'])})\n\n"
        "Бот напишет, если есть слова для повторения или не пройден челлендж."
    )


def settings_keyboard(s: dict) -> InlineKeyboardMarkup:
    """Собирает клавиатуру настроек напоминаний."""
    hours = REMINDER_HOURS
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
         InlineKeyboardButton(text=f"{_utc_label(s['tz_offset'])}", callback_data="rem:noop"),
         InlineKeyboardButton(text="▶", callback_data="rem:tz:1")],
    ])


@dp.callback_query(F.data.startswith("rem:"))
async def reminders_callback(cb: types.CallbackQuery) -> None:
    """Обрабатывает настройки напоминаний."""
    user_id = cb.from_user.id
    parts = _cb_data(cb).split(":")
    action = parts[1]
    if action == "noop":
        await cb.answer()
        return
    hour = _parse_hour(parts, REMINDER_HOURS) if action == "hour" else None
    if action == "hour" and hour is None:
        await cb.answer("Недопустимое время")
        return
    async with runtime.db_pool.acquire() as conn:
        await conn.execute(db.ENSURE_USER_SQL, user_id)
        if action == "toggle":
            await conn.execute(
                "UPDATE user_settings SET reminders_enabled = NOT reminders_enabled WHERE user_id = $1",
                user_id
            )
        elif action == "hour":
            await conn.execute(
                "UPDATE user_settings SET reminder_hour = $1, last_notified = NULL WHERE user_id = $2",
                hour, user_id
            )
        elif action == "tz" and len(parts) > 2 and parts[2] in ("-1", "1"):
            await conn.execute(
                "UPDATE user_settings SET tz_offset = GREATEST(-12, LEAST(14, tz_offset + $1)) WHERE user_id = $2",
                int(parts[2]), user_id
            )
    await _refresh_settings_message(cb, user_id, settings_text, settings_keyboard)


def audio_text(s: dict) -> str:
    """Формирует текст настроек аудио-повторов."""
    return (
        "🎧 <b>Аудио-повторы</b>\n\n"
        f"Статус: {'включены ✅' if s['audio_enabled'] else 'выключены 🔕'}\n"
        f"☀️ Утро: {s['audio_morning']}:00 · 🌙 Вечер: {s['audio_evening']}:00 ({_utc_label(s['tz_offset'])})\n\n"
        f"Бот пришлёт {AUDIO_WORDS_COUNT} слов голосом: сначала те, что пора повторить, затем случайные."
    )


def audio_keyboard(s: dict) -> InlineKeyboardMarkup:
    """Собирает клавиатуру настроек аудио-повторов."""
    morn = AUDIO_MORNING_HOURS
    even = AUDIO_EVENING_HOURS
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="🎧 Включены" if s['audio_enabled'] else "🔕 Выключены",
            callback_data="audio:toggle"
        )],
        [InlineKeyboardButton(text="☀️", callback_data="audio:noop")] + [
            InlineKeyboardButton(
                text=(f"•{h}•" if h == s['audio_morning'] else str(h)),
                callback_data=f"audio:morn:{h}"
            ) for h in morn
        ],
        [InlineKeyboardButton(text="🌙", callback_data="audio:noop")] + [
            InlineKeyboardButton(
                text=(f"•{h}•" if h == s['audio_evening'] else str(h)),
                callback_data=f"audio:even:{h}"
            ) for h in even
        ],
    ])


@dp.callback_query(F.data.startswith("audio:"))
async def audio_callback(cb: types.CallbackQuery) -> None:
    """Обрабатывает настройки аудио-повторов."""
    user_id = cb.from_user.id
    parts = _cb_data(cb).split(":")
    action = parts[1]
    if action == "noop":
        await cb.answer()
        return
    allowed = AUDIO_MORNING_HOURS if action == "morn" else AUDIO_EVENING_HOURS
    hour = _parse_hour(parts, allowed) if action in ("morn", "even") else None
    if action in ("morn", "even") and hour is None:
        await cb.answer("Недопустимое время")
        return
    async with runtime.db_pool.acquire() as conn:
        await conn.execute(db.ENSURE_USER_SQL, user_id)
        if action == "toggle":
            await conn.execute(
                "UPDATE user_settings SET audio_enabled = NOT audio_enabled WHERE user_id=$1", user_id
            )
        elif action == "morn":
            await conn.execute(
                "UPDATE user_settings SET audio_morning=$1, last_audio_morning=NULL WHERE user_id=$2",
                hour, user_id
            )
        elif action == "even":
            await conn.execute(
                "UPDATE user_settings SET audio_evening=$1, last_audio_evening=NULL WHERE user_id=$2",
                hour, user_id
            )
    await _refresh_settings_message(cb, user_id, audio_text, audio_keyboard)


# ============================================
# ГОЛОСОВЫЕ КОМАНДЫ («повтори», «следующее», «переведи»)
# ============================================
async def send_voice_of(message: types.Message, korean: str) -> None:
    """Озвучивает слово и запоминает его для команды «повтори»."""
    user = message.from_user
    if user is None:
        return
    runtime.LAST_VOICE[user.id] = korean
    await _send_voice(message, korean)


async def voice_repeat(message: types.Message, state: FSMContext) -> None:
    """Повторяет последнее озвученное слово."""
    user = message.from_user
    if user is None:
        return
    data = await state.get_data()
    korean = data.get("korean") or data.get("word") or runtime.LAST_VOICE.get(user.id)
    if not korean:
        await message.answer("🔁 Пока нечего повторять — переведи слово или скажи «следующее».")
        return
    await send_voice_of(message, korean)


async def voice_next(message: types.Message, state: FSMContext) -> None:
    """Переключает на следующую карточку по голосовой команде."""
    user = message.from_user
    if user is None:
        return
    await state.clear()
    await send_next_quiz(message, user.id)


@dp.message(F.voice)
async def voice_command_handler(message: types.Message, state: FSMContext) -> None:
    """Распознаёт голос: команды или проверка произношения."""
    user = message.from_user
    voice = message.voice
    if user is None or voice is None:
        return
    await bot.send_chat_action(message.chat.id, "typing")
    try:
        file = await bot.get_file(voice.file_id)
        blob = await bot.download_file(file.file_path)
        raw = blob.read() if hasattr(blob, "read") else blob
        transcript = await transcribe_bytes(raw, "voice.ogg", language=None)
    except Exception as e:
        logging.error(f"voice stt: {e}")
        await message.answer("⚠️ Не удалось распознать голосовое.")
        return
    if not transcript:
        await message.answer("🤔 Не расслышал. Повтори голосом или напиши текстом.")
        return
    cmd, phrase = match_voice_command(transcript)
    if cmd == "stop":
        await state.clear()
        await message.answer("⏹ Остановил. Главное меню.", reply_markup=get_main_keyboard())
        return
    if cmd == "repeat":
        await voice_repeat(message, state)
        return
    if cmd == "next":
        await voice_next(message, state)
        return
    if cmd == "translate":
        target = (phrase or transcript) if cmd == "translate" else transcript
        await process_and_reply(message, user.id, target, is_translation=True, word_to_save=target)
        return
    await process_and_reply(message, user.id, transcript, is_translation=True, word_to_save=transcript)


# ============================================
# 18. НАПОМИНАНИЯ
# ============================================
def _reminder_text(due: int, challenge_done: bool) -> str:
    """Формирует текст напоминания по состоянию дел пользователя."""
    if due and not challenge_done:
        return (
            f"🔔 <b>Пора повторить корейский!</b>\n"
            f"Ждут {due} слов(а) и ежедневный челлендж 🏆\n"
            f"Нажми «🔄 Повторить слова» или открой приложение."
        )
    if due:
        return (
            f"🔔 <b>Пора повторить корейский!</b>\n"
            f"Ждут {due} слов(а). Челлендж на сегодня уже пройден ✅"
        )
    if not challenge_done:
        return (
            "🌱 <b>Слов на повторение нет!</b>\n"
            "Но ежедневный челлендж ещё ждёт — загляни в приложение 🏆"
        )
    return (
        "🎉 <b>На сегодня всё сделано!</b>\n"
        "Слова повторены, челлендж пройден. Отдыхай или добавь новые слова 📚"
    )


def _is_time_to_send(user_settings: dict, hour_field: str, last_field: str, now_utc: datetime) -> tuple[bool, datetime]:
    """Проверяет, наступило ли окно отправки и не отправляли ли уже сегодня.

    Бросает TypeError при tz_offset=None — вызывающая джоба ловит это
    построчно и логирует, а не угадывает пояс.
    """
    local = now_utc + timedelta(hours=user_settings['tz_offset'])
    hour = user_settings[hour_field]
    if not (hour <= local.hour < hour + REMINDER_CATCHUP_HOURS):
        return False, local
    if user_settings.get(last_field) == local.date():
        return False, local
    return True, local


async def send_daily_reminders() -> None:
    """Проверяется каждый час; отправляет в личный час пользователя."""
    now_utc = datetime.now(UTC).replace(tzinfo=None)
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch("SELECT * FROM user_settings WHERE reminders_enabled = TRUE")

    for s in rows:
        user_id = s['user_id']
        try:
            should_send, local = _is_time_to_send(s, 'reminder_hour', 'last_notified', now_utc)
            if not should_send:
                continue

            async with runtime.db_pool.acquire() as conn:
                due = await conn.fetchval(
                    "SELECT COUNT(*) FROM vocabulary WHERE user_id = $1 AND next_review <= now()",
                    user_id
                ) or 0
                ch = await conn.fetchrow(
                    "SELECT completed FROM user_challenge WHERE user_id = $1 AND day = $2",
                    user_id, local.date()
                )
            challenge_done = bool(ch and ch["completed"] >= CHALLENGE_GOAL)
            text = _reminder_text(due, challenge_done)

            kb = None
            if MINI_APP_URL:
                kb = InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="📱 Открыть Sunday", web_app=WebAppInfo(url=MINI_APP_URL))
                ]])

            try:
                await bot.send_message(user_id, text, parse_mode="HTML", reply_markup=kb)
            except TelegramForbiddenError:
                # намеренно: пользователь заблокировал бота — напоминания бессмысленны
                logging.debug(f"reminders: user {user_id} blocked bot")
                continue

            async with runtime.db_pool.acquire() as conn:
                await conn.execute(
                    "UPDATE user_settings SET last_notified = $1 WHERE user_id = $2",
                    local.date(), user_id
                )
        except Exception as e:
            logging.error(f"Ошибка напоминания для {user_id}: {e}")


# ============================================
# 19. ИНТЕРВАЛЬНЫЕ АУДИО-ПОВТОРЫ
# ============================================
async def send_audio_repeats_for(user_id: int, slot: str) -> int:
    """Отправляет подборку аудио-повторов за слот (утро/вечер)."""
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
            async with _voice_file(w["word"]) as path:
                await bot.send_voice(chat_id=user_id, voice=FSInputFile(path), caption=f"<b>{w['word']}</b> — {w['translation']}", parse_mode="HTML")
        except Exception as e:
            logging.error(f"audio repeat send: {e}")
    return len(words)


async def send_wordday_message(uid: int, wd: dict) -> None:
    """Отправляет карточку слова дня с озвучкой."""
    text = (
        f"🌅 <b>Слово дня: {wd['word']}</b> — {wd['translation']}\n\n"
        f"📜 <b>Этимология:</b> {wd['etymology'] or '—'}\n\n"
        f"🏮 <b>Культурный контекст:</b> {wd['culture'] or '—'}"
    )
    if wd.get("example_kr"):
        text += f"\n\n💬 <b>Пример:</b> {wd['example_kr']}\n{wd['example_ru']}"
    await bot.send_message(uid, text, parse_mode="HTML")
    try:
        async with _voice_file(wd["word"]) as path:
            await bot.send_voice(chat_id=uid, voice=FSInputFile(path))
    except Exception as e:
        logging.error(f"wordday voice: {e}")


async def send_word_of_day() -> None:
    """Рассылает слово дня пользователям в их локальный час."""
    now_utc = datetime.now(UTC).replace(tzinfo=None)
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch("SELECT * FROM user_settings WHERE wordday_enabled = TRUE")
    for s in rows:
        uid = s["user_id"]
        try:
            should_send, local = _is_time_to_send(s, 'wordday_hour', 'last_wordday', now_utc)
            if not should_send:
                continue
            today = local.date()
            wd = await get_or_create_wordday(uid, today)
            await send_wordday_message(uid, wd)
            async with runtime.db_pool.acquire() as conn:
                await conn.execute(
                    "UPDATE user_settings SET last_wordday=$1 WHERE user_id=$2", today, uid
                )
            logging.info(f"wordday sent to {uid}: {wd['word']}")
        except TelegramForbiddenError:
            logging.debug(f"wordday: user {uid} blocked bot")
        except Exception as e:
            logging.error(f"wordday for {uid}: {e}")


async def send_audio_repeats() -> None:
    """Проверяется каждый час; шлёт подборку в личный утренний/вечерний час пользователя."""
    now_utc = datetime.now(UTC).replace(tzinfo=None)
    async with runtime.db_pool.acquire() as conn:
        rows = await conn.fetch("SELECT * FROM user_settings WHERE audio_enabled = TRUE")
    for s in rows:
        uid = s["user_id"]
        try:
            # Утро
            should_send_morning, local_morning = _is_time_to_send(
                s, 'audio_morning', 'last_audio_morning', now_utc)
            if should_send_morning:
                slot = "morning"
                slot_local = local_morning
            else:
                # Вечер
                should_send_evening, local_evening = _is_time_to_send(
                    s, 'audio_evening', 'last_audio_evening', now_utc)
                if should_send_evening:
                    slot = "evening"
                    slot_local = local_evening
                else:
                    continue

            sent = await send_audio_repeats_for(uid, slot)
            col = "last_audio_morning" if slot == "morning" else "last_audio_evening"
            async with runtime.db_pool.acquire() as conn:
                await conn.execute(
                    f"UPDATE user_settings SET {col}=$1 WHERE user_id=$2",
                    slot_local.date(), uid
                )
            if sent:
                logging.info(f"audio repeats {slot} -> {uid}: {sent} words")
        except TelegramForbiddenError:
            logging.debug(f"audio repeats: user {uid} blocked bot")
        except Exception as e:
            logging.error(f"audio repeats for {uid}: {e}")


async def send_seasonal_push() -> None:
    """Рассылает сезонное поздравление в праздник."""
    async with runtime.db_pool.acquire() as conn:
        users = await conn.fetch("SELECT user_id, tz_offset FROM user_settings")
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
                "SELECT 1 FROM season_push WHERE user_id=$1 AND holiday_id=$2 AND year=$3",
                uid, hid, day.year
            ):
                continue
            await conn.execute(
                "INSERT INTO season_push (user_id, holiday_id, year) VALUES ($1,$2,$3)",
                uid, hid, day.year
            )
        kr, ru, lv = h["words"][0]
        try:
            await bot.send_message(
                uid,
                f"{h['emoji']} <b>{h['title']}</b>\n{h['greeting']['kr']} — {h['greeting']['ru']}\n\n"
                f"Слово праздника: <b>{kr}</b> — {ru}\n{h['traditions'][0]}",
                parse_mode="HTML")
            async with _voice_file(kr) as path:
                await bot.send_voice(uid, voice=FSInputFile(path))
        except TelegramForbiddenError:
            logging.debug(f"season push: user {uid} blocked bot")
        except Exception as e:
            logging.error(f"season push {uid}: {e}")


# ============================================
# 20. SENTRY: интеграции приложения
# ============================================
@dp.errors()
async def sentry_tg_error(event: types.ErrorEvent) -> bool:
    """Логирует ошибку хендлера и отправляет её в Sentry."""
    uid = None
    # noinspection PyBroadException
    try:
        upd = event.update
        msg = upd.message
        cb = upd.callback_query
        inline = upd.inline_query
        if msg is not None and msg.from_user is not None:
            uid = msg.from_user.id
        elif cb is not None:
            uid = cb.from_user.id
        elif inline is not None:
            uid = inline.from_user.id
    except Exception:
        # обработчик ошибок не должен сам падать (без лога — иначе рекурсия)
        pass
    logging.error(f"aiogram error: {event.exception} (user_id={uid})")
    capture_exception(event.exception, source="aiogram", user_id=uid)
    return True


def _sentry_job_error(event) -> None:
    """Отправляет ошибку фоновой задачи в Sentry с тегом job."""
    if getattr(event, "exception", None):
        capture_exception(event.exception, source="scheduler", job=getattr(event, "job_id", None))


def init_sentry_scheduler_listener() -> None:
    """Подписывает Sentry на ошибки фоновых задач APScheduler."""
    try:
        from apscheduler.events import EVENT_JOB_ERROR
        scheduler.add_listener(_sentry_job_error, EVENT_JOB_ERROR)
    except Exception as e:
        logging.error(f"sentry scheduler listener: {e}")


@api.get("/api/config")
async def api_config() -> dict:
    """Отдаёт клиенту публичную конфигурацию, включая сбор ошибок."""
    return {
        "error_reporting": runtime.SENTRY_ENABLED,
        "release": SENTRY_RELEASE,
        "environment": SENTRY_ENV,
        "client_sample_rate": SENTRY_CLIENT_SAMPLE,
        "sentry_status": runtime.SENTRY_STATUS or ("ok" if runtime.SENTRY_ENABLED else "unknown"),
    }


@api.post("/api/client-error")
async def api_client_error(req: ClientErrorRequest, request: Request) -> dict:
    """Принимает клиентские ошибки и пересылает в Sentry с лимитами."""
    ua = request.headers.get("user-agent", "")
    key = str(req.user_id or _client_ip(request, "anon"))
    if not client_error_allowed(key):
        return {"ok": True, "forwarded": False, "reason": "rate_limited"}
    if not runtime.SENTRY_ENABLED:
        logging.warning(f"client-error dropped (sentry disabled): key={key}")
        return {"ok": True, "forwarded": False, "logged": True}
    if not sentry_quota_take():
        logging.warning(f"client-error dropped (daily cap): key={key}")
        return {"ok": True, "forwarded": False, "logged": True, "reason": "daily_cap"}
    try:
        import sentry_sdk
        sentry_sdk.capture_event(build_client_event(req.model_dump(), ua))
        return {"ok": True, "forwarded": True}
    except Exception as e:
        logging.error(f"client-error relay: {e}")
        return {"ok": True, "forwarded": False}


@api.get("/api/sentry-probe")
async def api_sentry_probe(user_id: int = Depends(require_user), mode: str = Query("message")) -> dict:
    """Отправляет тестовое событие в Sentry (админ)."""
    if not is_admin(user_id):
        raise HTTPException(status_code=403, detail="admin only")
    if not runtime.SENTRY_ENABLED:
        return {"sentry": False, "hint": "SENTRY_DSN пуст или init упал"}
    import sentry_sdk
    if mode == "raise":
        raise RuntimeError("Sentry probe: unhandled backend exception")
    if mode == "exception":
        try:
            raise ZeroDivisionError("Sentry probe: synthetic zero division")
        except ZeroDivisionError as e:
            # намеренно: тестовое исключение уходит в Sentry как probe
            capture_exception(e, source="probe", user_id=user_id)
    else:
        capture_message("Sentry probe: backend message", level="info", source="probe", user_id=user_id)
    sentry_sdk.flush(10)
    return {"sentry": True, "mode": mode, "release": SENTRY_RELEASE}


# ============================================
# 21. ЗАПУСК
# ============================================
async def run_api() -> None:
    """Запускает FastAPI сервер."""
    config = uvicorn.Config(api, host="0.0.0.0", port=PORT, log_config=None, access_log=False)
    server = uvicorn.Server(config)
    await server.serve()


async def main() -> None:
    """Главная функция запуска."""
    await init_db()
    scheduler.add_job(send_daily_reminders, trigger='cron', minute=0)
    scheduler.add_job(send_audio_repeats, trigger='cron', minute=0)
    scheduler.add_job(send_word_of_day, trigger='cron', minute=0)
    scheduler.add_job(jobs.send_weekly_reports, trigger='cron', minute=0)
    scheduler.add_job(send_seasonal_push, trigger='cron', minute=0)
    scheduler.add_job(monitor_watchdog, trigger="interval", seconds=60)
    scheduler.add_job(refresh_db_metrics, trigger="interval", minutes=5)
    init_sentry_scheduler_listener()
    scheduler.start()

    if USE_WEBHOOK:
        if not PUBLIC_URL:
            raise RuntimeError("USE_WEBHOOK=True but PUBLIC_URL is empty")
        webhook_url = f"{PUBLIC_URL}{WEBHOOK_PATH}"
        for attempt in range(3):
            try:
                await bot.set_webhook(
                    url=webhook_url,
                    secret_token=WEBHOOK_SECRET or None,
                    allowed_updates=WEBHOOK_ALLOWED_UPDATES,
                    drop_pending_updates=True,
                )
                break
            except Exception as e:
                if attempt == 2:
                    raise
                logging.warning(f"set_webhook failed (attempt {attempt + 1}): {e}")
                await asyncio.sleep(2)
        logging.info(f"WEBHOOK mode: {webhook_url}")
        # uvicorn сам завершится по SIGTERM — graceful shutdown встроен
        await run_api()
    else:
        await bot.delete_webhook(drop_pending_updates=True)
        logging.info("POLLING mode")
        # aiogram и uvicorn оба обрабатывают сигналы; gather вернётся после обоих
        await asyncio.gather(dp.start_polling(bot), run_api())


if __name__ == "__main__":
    asyncio.run(main())
