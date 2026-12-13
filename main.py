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
import math
import os
import random
import re
import tempfile
import time
import unicodedata
import uuid
from collections import defaultdict, deque
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from urllib.parse import parse_qsl, quote, urlparse

import asyncpg
import edge_tts
import uvicorn
from aiogram import Bot, Dispatcher, F, types
from aiogram.exceptions import TelegramBadRequest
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
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from dotenv import load_dotenv
from fastapi import (
    Depends,
    FastAPI,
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

load_dotenv()
ADMIN_IDS = {int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().isdigit()}


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS
logging.basicConfig(level=logging.INFO)

def _fix_ssl_env():
    """Anaconda и перенесённые venv оставляют SSL_CERT_FILE на несуществующий файл —
    из-за этого падают и httpx (Groq), и транспорт Sentry. Подставляем рабочий бандл."""
    candidates = []
    try:
        import certifi
        candidates.append(certifi.where())
    except ImportError:
        pass
    prefix = os.environ.get("CONDA_PREFIX") or os.environ.get("VIRTUAL_ENV") or ""
    if prefix:
        candidates.append(os.path.join(prefix, "Library", "ssl", "cacert.pem"))
        candidates.append(os.path.join(prefix, "ssl", "cacert.pem"))
    bundle = next((p for p in candidates if p and os.path.isfile(p)), None)
    if not bundle:
        return
    for var in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"):
        path = os.environ.get(var)
        if path and not os.path.isfile(path):
            os.environ[var] = bundle
            logging.warning(f"{var} указывал на отсутствующий файл — заменён на {bundle}")


_fix_ssl_env()

# ============================================
# SENTRY: централизованный сбор ошибок
# ============================================
SENTRY_DSN = os.getenv("SENTRY_DSN", "").strip()
SENTRY_ENV = os.getenv("SENTRY_ENVIRONMENT", "production").strip() or "production"
SENTRY_RELEASE = (os.getenv("SENTRY_RELEASE") or os.getenv("RENDER_GIT_COMMIT", "")[:7] or "dev").strip()
SENTRY_TRACES = float(os.getenv("SENTRY_TRACES_SAMPLE_RATE", "0.05") or 0.05)
SENTRY_CLIENT_SAMPLE = float(os.getenv("SENTRY_CLIENT_SAMPLE_RATE", "1.0") or 1.0)
SENTRY_ENABLED = False
SENTRY_STATUS = ""

SENTRY_SCRUB_HEADERS = {"authorization", "cookie", "x-telegram-bot-api-secret-token", "x-api-key"}
SENTRY_IGNORE = (
    "message is not modified", "message to edit not found", "query is too old",
    "ClientDisconnect", "CancelledError", "ConnectionResetError",
)

CLIENT_ERR_LIMIT = 20
CLIENT_ERR_WINDOW = 300
_client_err_hits: dict = {}


def _sentry_before_send(event, hint):
    try:
        req = event.get("request") or {}
        headers = req.get("headers") or {}
        for key in list(headers):
            if key.lower() in SENTRY_SCRUB_HEADERS:
                headers[key] = "[Filtered]"
        if req.get("cookies"):
            req["cookies"] = "[Filtered]"
        qs = req.get("query_string")
        if isinstance(qs, str) and ("initData" in qs or "session" in qs):
            req["query_string"] = "[Filtered]"
        for exc in (event.get("exception") or {}).get("values") or []:
            value = str(exc.get("value") or "")
            if any(token in value for token in SENTRY_IGNORE):
                return None
    except Exception:
        pass
    return event

SENTRY_DAILY_CAP = int(os.getenv("SENTRY_DAILY_CAP", "200") or 200)
_sentry_quota = {"day": "", "count": 0}


def sentry_backend_name(dsn: str) -> str:
    try:
        host = (urlparse(dsn or "").hostname or "").lower()
    except Exception:
        host = ""
    if "glitchtip" in host:
        return "glitchtip"
    if "sentry" in host:
        return "sentry"
    return host or "—"


def sentry_quota_take(day: str = None) -> bool:
    today = day or datetime.now(UTC).date().isoformat()
    if _sentry_quota["day"] != today:
        _sentry_quota["day"] = today
        _sentry_quota["count"] = 0
    if _sentry_quota["count"] >= SENTRY_DAILY_CAP:
        return False
    _sentry_quota["count"] += 1
    return True


def sentry_quota_left() -> int:
    today = datetime.now(UTC).date().isoformat()
    if _sentry_quota["day"] != today:
        return SENTRY_DAILY_CAP
    return max(0, SENTRY_DAILY_CAP - _sentry_quota["count"])

def sentry_dsn_problem(dsn: str) -> str:
    dsn = (dsn or "").strip()
    if not dsn:
        return "SENTRY_DSN не задан"
    if "…" in dsn or "..." in dsn:
        return "SENTRY_DSN содержит заглушку «…» — вставь настоящий DSN"
    try:
        parsed = urlparse(dsn)
    except Exception:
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

def init_sentry():
    global SENTRY_ENABLED, SENTRY_STATUS
    SENTRY_STATUS = sentry_dsn_problem(SENTRY_DSN)
    if SENTRY_STATUS:
        logging.warning(f"Sentry отключён: {SENTRY_STATUS}")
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
            send_default_pii=False,
            max_breadcrumbs=50,
            debug=os.getenv("SENTRY_DEBUG", "").lower() in ("1", "true", "yes"),
            before_send=_sentry_before_send,
            integrations=[
                StarletteIntegration(transaction_style="endpoint"),
                FastApiIntegration(transaction_style="endpoint"),
                AsyncPGIntegration(),
                LoggingIntegration(level=logging.INFO, event_level=logging.ERROR),
            ],
        )
        SENTRY_ENABLED = True
        SENTRY_STATUS = "ok"
        logging.info(f"Sentry включён: {sentry_backend_name(SENTRY_DSN)} env={SENTRY_ENV} release={SENTRY_RELEASE}")
    except Exception as e:
        SENTRY_STATUS = f"init failed: {str(e)[:160]}"
        logging.error(f"Sentry init failed: {e}")

@contextmanager
def _sentry_scope():
    """SDK 2.x: new_scope вместо устаревшего push_scope; фолбэк для старых версий."""
    import sentry_sdk
    maker = getattr(sentry_sdk, "new_scope", None) or sentry_sdk.push_scope
    with maker() as scope:
        yield scope

def capture_exception(exc, **tags):
    if not SENTRY_ENABLED or not sentry_quota_take():
        return
    try:
        import sentry_sdk
        with _sentry_scope() as scope:
            for key, value in tags.items():
                if value is not None:
                    scope.set_tag(key, str(value)[:120])
            sentry_sdk.capture_exception(exc)
    except Exception:
        pass


def capture_message(message, level="error", **tags):
    if not SENTRY_ENABLED or not sentry_quota_take():
        return
    try:
        import sentry_sdk
        with _sentry_scope() as scope:
            for key, value in tags.items():
                if value is not None:
                    scope.set_tag(key, str(value)[:120])
            sentry_sdk.capture_message(str(message)[:1000], level=level)
    except Exception:
        pass


def parse_js_stack(stack: str) -> list:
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


def client_error_allowed(key: str, now: float = None) -> bool:
    now = time.time() if now is None else now
    hits = [t for t in _client_err_hits.get(key, []) if now - t < CLIENT_ERR_WINDOW]
    if len(hits) >= CLIENT_ERR_LIMIT:
        _client_err_hits[key] = hits
        return False
    hits.append(now)
    _client_err_hits[key] = hits
    return True


def build_client_event(payload: dict, user_agent: str = "") -> dict:
    name = str(payload.get("name") or "Error")[:120]
    message = str(payload.get("message") or "")[:1000]
    level = payload.get("level")
    if level not in ("fatal", "error", "warning", "info", "debug"):
        level = "error"
    event = {
        "level": level,
        "platform": "javascript",
        "tags": {
            "source": "frontend",
            "app": "miniapp",
            "release": str(payload.get("release") or SENTRY_RELEASE)[:60],
        },
        "contexts": {
            "browser": {"name": user_agent[:200]},
            "client": {"page": str(payload.get("page") or "")[:300], "ts": str(payload.get("ts") or "")[:40]},
        },
        "request": {"url": str(payload.get("page") or "")[:300], "headers": {"User-Agent": user_agent[:200]}},
    }
    uid = payload.get("user_id")
    if uid:
        event["user"] = {"id": str(uid)[:64]}
        event["tags"]["user_id"] = str(uid)[:64]
    frames = parse_js_stack(payload.get("stack") or "")
    if frames:
        event["exception"] = {"values": [{"type": name, "value": message, "stacktrace": {"frames": frames}}]}
    else:
        event["message"] = message
    crumbs = payload.get("breadcrumbs")
    if isinstance(crumbs, list) and crumbs:
        event["breadcrumbs"] = {"values": [
            {"timestamp": c.get("timestamp"), "category": str(c.get("category") or "ui")[:40],
             "message": str(c.get("message") or "")[:200], "level": "info"}
            for c in crumbs[-20:] if isinstance(c, dict)
        ]}
    extra = payload.get("extra")
    if isinstance(extra, dict) and extra:
        event["extra"] = {str(k)[:40]: str(v)[:300] for k, v in list(extra.items())[:10]}
    return event


init_sentry()

# ============================================
# RATE LIMITING (защита от злоупотреблений)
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
_RATE = defaultdict(deque)
_SESSION_CACHE = {}


def cache_session(token: str, uid: int):
    _SESSION_CACHE[token] = (uid, time.monotonic() + 600)


def session_uid(token: str):
    e = _SESSION_CACHE.get(token)
    if not e:
        return None
    uid, exp = e
    if time.monotonic() > exp:
        _SESSION_CACHE.pop(token, None)
        return None
    return uid


def bucket_for(path: str) -> str:
    if path.startswith("/api/auth"):
        return "auth"
    if any(path.startswith(p) for p in HEAVY_PREFIXES):
        return "heavy"
    return "default"


def rate_check(key: str, bucket: str, limit: int, window: int, now=None):
    now = time.monotonic() if now is None else now
    dq = _RATE[(key, bucket)]
    while dq and dq[0] <= now - window:
        dq.popleft()
    if len(dq) >= limit:
        retry = int(dq[0] + window - now) + 1
        return False, retry, 0
    dq.append(now)
    return True, 0, limit - len(dq)


def prune_rate():
    now = time.monotonic()
    for k in list(_RATE):
        dq = _RATE[k]
        while dq and dq[0] <= now - 120:
            dq.popleft()
        if not dq:
            del _RATE[k]
    for t in list(_SESSION_CACHE):
        if _SESSION_CACHE[t][1] < now:
            _SESSION_CACHE.pop(t, None)

# ============================================
# МОНИТОРИНГ (UptimeRobot + внутренний watchdog)
# ============================================
START_TIME = time.time()
MON = {"cons": 0, "incident": False, "db_ok": True, "last_check": None}
MONITOR_FAIL_THRESHOLD = 2  # ~2 минуты при интервале 60 с


def monitor_should_alert(consecutive: int) -> bool:
    return consecutive >= MONITOR_FAIL_THRESHOLD


async def notify_admins(text: str):
    for uid in ADMIN_IDS:
        try:
            await bot.send_message(uid, text)
        except Exception as e:
            logging.error(f"notify admin {uid}: {e}")


async def monitor_watchdog():
    ok = True
    try:
        async with db_pool.acquire() as conn:
            await asyncio.wait_for(conn.fetchval("SELECT 1"), timeout=3)
    except Exception:
        ok = False
    MON["db_ok"] = ok
    MON["last_check"] = datetime.now(UTC).isoformat()
    if ok:
        MON["cons"] = 0
        if MON["incident"]:
            MON["incident"] = False
            await notify_admins("✅ Sunday восстановлен: API/DB снова отвечает.")
    else:
        MON["cons"] += 1
        if monitor_should_alert(MON["cons"]) and not MON["incident"]:
            MON["incident"] = True
            await notify_admins("🚨 Sunday: API/DB не отвечает более 2 минут. Проверь Render и Supabase.")
    prune_rate()

# ============================================
# PROMETHEUS: метрики приложения
# ============================================


METRICS_TOKEN = os.getenv("METRICS_TOKEN", "").strip()
METRICS_TTL = 300
_metrics_cache = {"ts": 0.0}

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

STREAK_BUCKETS = (("00", 0, 0), ("01-03", 1, 3), ("04-07", 4, 7), ("08-14", 8, 14), ("15-30", 15, 30), ("31+", 31, 10**9))


def streak_bucket(n: int) -> str:
    for label, lo, hi in STREAK_BUCKETS:
        if lo <= n <= hi:
            return label
    return "0"


async def refresh_db_metrics(force: bool = False):
    now = time.time()
    if not force and now - _metrics_cache["ts"] < METRICS_TTL:
        return
    _metrics_cache["ts"] = now
    try:
        async with db_pool.acquire() as conn:
            db_size = await conn.fetchval("SELECT pg_database_size(current_database())") or 0
            users = await conn.fetchval("SELECT COUNT(DISTINCT user_id) FROM user_settings") or 0
            words = await conn.fetchval("SELECT COUNT(*) FROM vocabulary") or 0
            learned = await conn.fetchval("SELECT COUNT(*) FROM vocabulary WHERE interval>=4") or 0
            due = await conn.fetchval("SELECT COUNT(*) FROM vocabulary WHERE next_review <= now()") or 0
            uids = [r["user_id"] for r in await conn.fetch("SELECT user_id FROM user_settings")]
        counts = {label: 0 for label, _, _ in STREAK_BUCKETS}
        async with db_pool.acquire() as conn:
            for uid in uids:
                counts[streak_bucket(await _active_streak(conn, uid))] += 1
        DB_SIZE_BYTES.set(db_size)
        USERS_TOTAL.set(users)
        WORDS_TOTAL.set(words)
        LEARNED_TOTAL.set(learned)
        DUE_TOTAL.set(due)
        for label, _, _ in STREAK_BUCKETS:
            STREAK_DIST.labels(bucket=label).set(counts[label])
    except Exception as e:
        logging.error(f"metrics refresh: {e}")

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
# A/B ФЛАГИ: постепенная раскатка фич
# ============================================
FLAGS_TTL = 60
_flags_cache = {"ts": 0.0, "data": {}}


def flag_bucket(user_id: int, key: str) -> int:
    """Стабильный бакет 0..99: один пользователь всегда в одной группе."""
    return int(hashlib.sha256(f"{user_id}:{key}".encode()).hexdigest(), 16) % 100


def flag_decision(enabled: bool, rollout: int, bucket: int) -> bool:
    if not enabled:
        return False
    rollout = max(0, min(100, int(rollout)))
    return bucket < rollout


async def load_flags(force: bool = False) -> dict:
    now = time.time()
    if not force and now - _flags_cache["ts"] < FLAGS_TTL and _flags_cache["data"]:
        return _flags_cache["data"]
    try:
        async with db_pool.acquire() as conn:
            rows = await conn.fetch("SELECT key, description, enabled, rollout FROM feature_flags")
        data = {r["key"]: {"description": r["description"], "enabled": r["enabled"], "rollout": r["rollout"]} for r in rows}
    except Exception as e:
        logging.error(f"load_flags: {e}")
        return _flags_cache["data"] or {}
    _flags_cache["ts"] = now
    _flags_cache["data"] = data
    return data


async def flag_enabled(user_id: int, key: str, default: bool = False) -> bool:
    flags = await load_flags()
    f = flags.get(key)
    variant = default if f is None else flag_decision(f["enabled"], f["rollout"], flag_bucket(user_id, key))
    try:
        FLAG_EVALS.labels(flag=key, variant="on" if variant else "off").inc()
    except Exception:
        pass
    return variant

# ============================================
# 2. FASTAPI (Mini App)
# ============================================
api = FastAPI()

class _NoTelemetry:
    """Заглушка нативной телеметрии FastAPI 0.165.x.
    Поддерживает и новый API (.enabled()), и старый (async-вызов)."""
    def enabled(self):
        return False
    async def __call__(self, *args, **kwargs):
        return None

if hasattr(api, "_native_telemetry"):
    api._native_telemetry = _NoTelemetry()

api.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

api.add_middleware(GZipMiddleware, minimum_size=500)

@api.middleware("http")
async def rate_limit_middleware(request: Request, call_next):
    path = request.url.path
    if request.method == "OPTIONS" or not path.startswith("/api/") or path in ("/api/health",):
        return await call_next(request)
    if path == "/health" or path == "/webhook":
        return await call_next(request)
    ip = (request.headers.get("x-forwarded-for", "").split(",")[0].strip()
          or (request.client.host if request.client else "unknown"))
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
async def metrics_middleware(request: Request, call_next):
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

PUBLIC_URL = os.getenv("PUBLIC_URL", "https://sunday-bot-yg41.onrender.com")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")
USE_WEBHOOK = os.getenv("USE_WEBHOOK", "false").lower() in ("1", "true", "yes")
WEBHOOK_PATH = "/webhook"
WEBHOOK_ALLOWED_UPDATES = ["message", "callback_query", "inline_query"]

@api.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logging.exception("API error on %s", request.url.path)
    resp = JSONResponse(status_code=500, content={"error": "internal", "detail": str(exc)[:300]})
    origin = request.headers.get("origin")
    if origin:
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Access-Control-Allow-Credentials"] = "true"
        resp.headers["Vary"] = "Origin"
    return resp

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
        await conn.execute("ALTER TABLE vocabulary ADD COLUMN IF NOT EXISTS topic TEXT")
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_vocabulary_user_topic ON vocabulary (user_id, topic)"
        )
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS examples (
                id BIGSERIAL PRIMARY KEY,
                word_id INTEGER NOT NULL REFERENCES vocabulary(id) ON DELETE CASCADE,
                kr TEXT NOT NULL,
                ru TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                UNIQUE (word_id, kr)
            )
        """)
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_examples_word ON examples (word_id)"
        )
        await conn.execute("ALTER TABLE vocabulary ADD COLUMN IF NOT EXISTS synonyms TEXT")
        await conn.execute("ALTER TABLE vocabulary ADD COLUMN IF NOT EXISTS antonyms TEXT")
        await conn.execute("ALTER TABLE vocabulary ADD COLUMN IF NOT EXISTS level SMALLINT")
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_vocabulary_user_level ON vocabulary (user_id, level)"
        )
        # Дешёвый бэкфилл слов из встроенного TOPIK-словаря (без LLM)
        null_rows = await conn.fetch("SELECT id, word FROM vocabulary WHERE level IS NULL")
        seed_updates = [(LEVEL_SEED[r["word"]], r["id"]) for r in null_rows if r["word"] in LEVEL_SEED]
        if seed_updates:
            await conn.executemany("UPDATE vocabulary SET level=$1 WHERE id=$2", seed_updates)
            logging.info(f"level seed backfill: {len(seed_updates)} words")
        await conn.execute("ALTER TABLE vocabulary ADD COLUMN IF NOT EXISTS fav BOOLEAN NOT NULL DEFAULT FALSE")
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_vocabulary_user_fav ON vocabulary (user_id, fav) WHERE fav"
        )
        await conn.execute("ALTER TABLE vocabulary ADD COLUMN IF NOT EXISTS senses TEXT")
        await conn.execute("ALTER TABLE vocabulary ADD COLUMN IF NOT EXISTS mistakes INTEGER NOT NULL DEFAULT 0")
        await conn.execute("ALTER TABLE user_settings ADD COLUMN IF NOT EXISTS wordday_enabled BOOLEAN NOT NULL DEFAULT TRUE")
        await conn.execute("ALTER TABLE user_settings ADD COLUMN IF NOT EXISTS wordday_hour INTEGER NOT NULL DEFAULT 9")
        await conn.execute("ALTER TABLE user_settings ADD COLUMN IF NOT EXISTS last_wordday DATE")
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS word_of_day (
                id BIGSERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL,
                day DATE NOT NULL,
                word TEXT NOT NULL,
                translation TEXT NOT NULL,
                etymology TEXT NOT NULL DEFAULT '',
                culture TEXT NOT NULL DEFAULT '',
                example_kr TEXT NOT NULL DEFAULT '',
                example_ru TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                UNIQUE (user_id, day)
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS activity (
                user_id BIGINT NOT NULL,
                day DATE NOT NULL,
                actions INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (user_id, day)
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS achievements (
                user_id BIGINT NOT NULL,
                key TEXT NOT NULL,
                unlocked_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                PRIMARY KEY (user_id, key)
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS dictation_stats (
                user_id BIGINT PRIMARY KEY,
                total_rounds INTEGER NOT NULL DEFAULT 0,
                perfect_rounds INTEGER NOT NULL DEFAULT 0
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS context_words (
                id BIGSERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL,
                word TEXT NOT NULL,
                translation TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
        """)
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_context_user ON context_words (user_id, created_at DESC, id DESC)"
        )
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS exam_results (
                id BIGSERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL,
                day DATE NOT NULL DEFAULT (now() AT TIME ZONE 'UTC')::date,
                score REAL NOT NULL,
                total INTEGER NOT NULL,
                percent INTEGER NOT NULL
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS group_quiz_stats (
                user_id BIGINT PRIMARY KEY,
                rounds INTEGER NOT NULL DEFAULT 0,
                correct INTEGER NOT NULL DEFAULT 0,
                wins INTEGER NOT NULL DEFAULT 0
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS llm_cache (
                key TEXT PRIMARY KEY,
                response TEXT NOT NULL,
                hits INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS culture_notes (
                word TEXT PRIMARY KEY,
                speech TEXT NOT NULL DEFAULT 'mixed',
                note TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS video_pins (
                lesson_id TEXT PRIMARY KEY,
                url TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                added_by BIGINT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS feature_flags (
                key TEXT PRIMARY KEY,
                description TEXT NOT NULL DEFAULT '',
                enabled BOOLEAN NOT NULL DEFAULT TRUE,
                rollout INTEGER NOT NULL DEFAULT 100,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
        """)
        await conn.execute(
            """INSERT INTO feature_flags (key, description, enabled, rollout)
               VALUES ('experiment_hello', 'Демо A/B: текст приветствия', TRUE, 50)
               ON CONFLICT (key) DO NOTHING""")
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS drama_scenes (
                user_id BIGINT NOT NULL,
                word TEXT NOT NULL,
                drama_id TEXT NOT NULL,
                episode TEXT NOT NULL DEFAULT '',
                line_kr TEXT NOT NULL DEFAULT '',
                line_ru TEXT NOT NULL DEFAULT '',
                scene TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (user_id, word)
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS season_push (
                user_id BIGINT NOT NULL,
                holiday_id TEXT NOT NULL,
                year INTEGER NOT NULL,
                PRIMARY KEY (user_id, holiday_id, year)
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS friend_circles (
                id SERIAL PRIMARY KEY,
                code TEXT UNIQUE NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                owner_id BIGINT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS circle_members (
                circle_id INTEGER NOT NULL REFERENCES friend_circles(id) ON DELETE CASCADE,
                user_id BIGINT NOT NULL,
                joined_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                PRIMARY KEY (circle_id, user_id)
            )
        """)
        await conn.execute("ALTER TABLE user_settings ADD COLUMN IF NOT EXISTS display_name TEXT")
        await conn.execute("ALTER TABLE user_settings ADD COLUMN IF NOT EXISTS report_enabled BOOLEAN NOT NULL DEFAULT TRUE")
        await conn.execute("ALTER TABLE user_settings ADD COLUMN IF NOT EXISTS report_hour INTEGER NOT NULL DEFAULT 18")
        await conn.execute("ALTER TABLE user_settings ADD COLUMN IF NOT EXISTS last_report_week TEXT")
        await conn.execute("ALTER TABLE user_settings ADD COLUMN IF NOT EXISTS last_report_month TEXT")
        await conn.execute("ALTER TABLE user_settings ADD COLUMN IF NOT EXISTS goal_words INTEGER NOT NULL DEFAULT 500")
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS goal_snapshot (
                user_id BIGINT NOT NULL,
                day DATE NOT NULL,
                mastered INTEGER NOT NULL DEFAULT 0,
                total INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (user_id, day)
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                id BIGSERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL,
                platform TEXT NOT NULL DEFAULT 'app',
                started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                ended_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                seconds INTEGER NOT NULL DEFAULT 0
            )
        """)
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_sessions_user_started ON sessions (user_id, started_at)"
        )
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS session_state (
                user_id BIGINT NOT NULL,
                platform TEXT NOT NULL,
                session_id BIGINT NOT NULL,
                last_beat TIMESTAMPTZ NOT NULL DEFAULT now(),
                PRIMARY KEY (user_id, platform)
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS skill_points (
                user_id BIGINT NOT NULL,
                skill TEXT NOT NULL,
                points INTEGER NOT NULL DEFAULT 0,
                attempts INTEGER NOT NULL DEFAULT 0,
                correct INTEGER NOT NULL DEFAULT 0,
                best INTEGER NOT NULL DEFAULT 0,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                PRIMARY KEY (user_id, skill)
            )
        """)
        # Чистим возможный артефакт прошлых попыток миграции
        await conn.execute("ALTER TABLE history DROP COLUMN IF EXISTS created_at")
        # Индекс для быстрого поиска по дате активности
        await conn.execute(
            'CREATE INDEX IF NOT EXISTS idx_history_user_timestamp ON history (user_id, "timestamp")'
        )
        # Одноразовый бэкфилл активности из истории (колонка времени — timestamp)
        await conn.execute("""
            INSERT INTO activity (user_id, day, actions)
            SELECT user_id, ("timestamp" AT TIME ZONE 'UTC')::date, COUNT(*)
            FROM history
            WHERE role = 'user' AND "timestamp" >= now() - interval '365 days'
            GROUP BY 1, 2
            ON CONFLICT (user_id, day) DO NOTHING
        """)
        await conn.execute("ALTER TABLE vocabulary ADD COLUMN IF NOT EXISTS ef REAL NOT NULL DEFAULT 2.5")
        await conn.execute("ALTER TABLE vocabulary ADD COLUMN IF NOT EXISTS reps INTEGER NOT NULL DEFAULT 0")

        await conn.execute("ALTER TABLE user_settings ADD COLUMN IF NOT EXISTS audio_enabled BOOLEAN NOT NULL DEFAULT TRUE")
        await conn.execute("ALTER TABLE user_settings ADD COLUMN IF NOT EXISTS audio_morning INTEGER NOT NULL DEFAULT 8")
        await conn.execute("ALTER TABLE user_settings ADD COLUMN IF NOT EXISTS audio_evening INTEGER NOT NULL DEFAULT 20")
        await conn.execute("ALTER TABLE user_settings ADD COLUMN IF NOT EXISTS last_audio_morning DATE")
        await conn.execute("ALTER TABLE user_settings ADD COLUMN IF NOT EXISTS last_audio_evening DATE")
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
            cache_session(token, uid)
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
    cache_session(token, info["user_id"])
    return {"token": token, "user_id": info["user_id"], "expires_at": exp}

# --- Health Check ---
_health_failures = 0

async def _reset_pool_if_needed():
    """Три провала подряд — пересоздаём пул (лечит протухшие соединения после сна Supabase/Render)."""
    global db_pool, _health_failures
    _health_failures += 1
    if _health_failures < 3:
        return
    _health_failures = 0
    logging.warning("health: recreating db pool after repeated failures")
    try:
        if db_pool:
            await db_pool.close()
    except Exception:
        pass
    db_pool = None
    await init_db()

@api.get("/health")
async def health_check(response: Response):
    global _health_failures
    db_ok = False
    err = ""
    try:
        async with asyncio.timeout(10):
            async with db_pool.acquire() as conn:
                await conn.fetchval("SELECT 1")
        db_ok = True
        _health_failures = 0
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


# --- TTS (озвучка) ---
@api.get("/api/tts")
async def text_to_speech(text: str = Query(...), lang: str = Query("ko")):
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


# --- Словарь ---
@api.get("/api/vocabulary")
async def get_vocabulary(user_id: int = Depends(require_user), topic: str | None = Query(None)):
    async with db_pool.acquire() as conn:
        if topic:
            rows = await conn.fetch(
                "SELECT * FROM vocabulary WHERE user_id=$1 AND topic=$2 ORDER BY id DESC LIMIT 500",
                user_id, topic
            )
        else:
            rows = await conn.fetch(
                "SELECT * FROM vocabulary WHERE user_id=$1 ORDER BY id DESC LIMIT 500", user_id
            )
    out = []
    for r in rows:
        d = dict(r)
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


# --- Карточки (для Mini App) ---
@api.get("/api/due-words")
async def get_due_words_api(user_id: int = Depends(require_user)):
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT * FROM vocabulary WHERE user_id=$1 AND next_review <= now() "
            "ORDER BY (CASE WHEN mistakes >= 2 THEN 0 ELSE 1 END), next_review ASC LIMIT 20",
            user_id
        )
    out = []
    for r in rows:
        d = dict(r)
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
async def get_mistakes(user_id: int = Depends(require_user)):
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT * FROM vocabulary WHERE user_id=$1 AND mistakes >= 2 ORDER BY mistakes DESC, next_review ASC",
            user_id
        )
    out = []
    for r in rows:
        d = dict(r)
        out.append({
            "id": d.get("id"), "word": d.get("word"), "translation": d.get("translation"),
            "mistakes": d.get("mistakes"), "level": d.get("level"),
            "next_review": str(d.get("next_review")) if d.get("next_review") else None,
        })
    return out

# --- Сравнение произношения с носителем ---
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

def syllable_accuracy(target: str, spoken: str) -> float:
    t = normalize_hangul(target)
    s = normalize_hangul(spoken)
    if not t or not s:
        return 0.0
    d = levenshtein(t, s)
    return max(0.0, 1 - d / max(len(t), len(s)))


@api.post("/api/pronunciation/compare")
async def pronunciation_compare(
    user_id: int = Depends(require_user),
    target: str = Form(...),
    file: UploadFile = File(...),
):
    data = await file.read()
    transcript = await transcribe_bytes(data, file.filename or "rec.webm")
    return {
        "target": target,
        "transcript": transcript,
        "accuracy": syllable_accuracy(target, transcript),
    }

# --- Тепловая карта активности ---
async def bump_activity(user_id: int, n: int = 1):
    try:
        async with db_pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO activity (user_id, day, actions)
                   VALUES ($1, (now() AT TIME ZONE 'UTC')::date, $2)
                   ON CONFLICT (user_id, day)
                   DO UPDATE SET actions = activity.actions + EXCLUDED.actions""",
                user_id, n
            )
    except Exception as e:
        logging.error(f"activity bump: {e}")


# --- Недельный / месячный отчёт ---
async def compute_report(user_id: int, days: int) -> dict:
    async with db_pool.acquire() as conn:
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
        streak = await _active_streak(conn, user_id)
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


async def send_weekly_reports():
    """Проверяется каждый час; шлёт в воскресенье в личный час пользователя."""
    now_utc = datetime.now(UTC).replace(tzinfo=None)
    async with db_pool.acquire() as conn:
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
                rep = await compute_report(uid, 30)
                await bot.send_message(uid, build_report_text(rep, "Месячный отчёт") + "\n\n" + await forecast_line(uid), parse_mode="HTML")
                async with db_pool.acquire() as conn:
                    await conn.execute(
                        "UPDATE user_settings SET last_report_month=$1 WHERE user_id=$2", prev_month, uid)
            if s["last_report_week"] != week_key:
                rep = await compute_report(uid, 7)
                await bot.send_message(uid, build_report_text(rep, "Недельный отчёт") + "\n\n" + await forecast_line(uid), parse_mode="HTML")
                async with db_pool.acquire() as conn:
                    await conn.execute(
                        "UPDATE user_settings SET last_report_week=$1 WHERE user_id=$2", week_key, uid)
                logging.info(f"weekly report sent to {uid}")
        except Exception as e:
            logging.error(f"report for {uid}: {e}")

# --- Прогноз достижения цели ---
async def snapshot_today(user_id: int) -> tuple[int, int]:
    async with db_pool.acquire() as conn:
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
    async with db_pool.acquire() as conn:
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
    async with db_pool.acquire() as conn:
        added = await conn.fetchval(
            "SELECT COUNT(*) FROM vocabulary WHERE user_id=$1 AND created_at >= now() - interval '28 days'",
            user_id)
    return added / 28.0, 28, "estimate"


def forecast_days(mastered: int, goal: int, pace: float):
    if mastered >= goal:
        return 0
    if pace <= 0:
        return None
    return math.ceil((goal - mastered) / pace)


async def forecast_line(user_id: int) -> str:
    mastered, _ = await snapshot_today(user_id)
    pace, _w, _s = await mastered_pace(user_id)
    async with db_pool.acquire() as conn:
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

# --- Трекинг времени обучения ---
SESSION_GAP = timedelta(minutes=10)


def fmt_duration(seconds: int) -> str:
    seconds = int(seconds or 0)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h} ч {m} мин"
    if m:
        return f"{m} мин"
    return f"{s} с"


async def session_beat(user_id: int, platform: str):
    now = datetime.now(UTC)
    async with db_pool.acquire() as conn:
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
async def session_middleware(handler, event, data):
    uid = None
    if isinstance(event, types.Message) and event.from_user:
        uid = event.from_user.id
    elif isinstance(event, types.CallbackQuery) and event.from_user:
        uid = event.from_user.id
    if uid:
        try:
            await session_beat(uid, "bot")
        except Exception:
            pass
    return await handler(event, data)


@api.post("/api/session/beat")
async def session_beat_api(user_id: int = Depends(require_user), platform: str = Query("app")):
    await session_beat(user_id, platform if platform in ("app", "bot") else "app")
    return {"ok": True}


@api.get("/api/session/stats")
async def session_stats(user_id: int = Depends(require_user)):
    async with db_pool.acquire() as conn:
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

# --- Радар навыков ---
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


async def bump_skill(user_id: int, skill: str, correct: bool | None = None, score: int | None = None):
    async with db_pool.acquire() as conn:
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


@api.post("/api/grammar/particles/answer")
async def particles_answer_api(data: dict, user_id: int = Depends(require_user)):
    await bump_skill(user_id, "grammar", correct=bool(data.get("correct")))
    return {"ok": True}


@api.post("/api/pronunciation/score")
async def pronunciation_score_api(data: dict, user_id: int = Depends(require_user)):
    score = max(0, min(100, int(data.get("score") or 0)))
    await bump_skill(user_id, "pronunciation", score=score)
    return {"ok": True}


@api.get("/api/skills")
async def get_skills(user_id: int = Depends(require_user)):
    async with db_pool.acquire() as conn:
        mastered = await conn.fetchval(
            "SELECT COUNT(*) FROM vocabulary WHERE user_id=$1 AND interval>=4", user_id)
        rows = {r["skill"]: r for r in await conn.fetch(
            "SELECT * FROM skill_points WHERE user_id=$1", user_id)}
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


async def record_dictation_round(user_id: int, perfect: bool):
    async with db_pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO dictation_stats (user_id, total_rounds, perfect_rounds)
               VALUES ($1, 1, $2)
               ON CONFLICT (user_id) DO UPDATE SET
                 total_rounds = dictation_stats.total_rounds + 1,
                 perfect_rounds = dictation_stats.perfect_rounds + EXCLUDED.perfect_rounds""",
            user_id, 1 if perfect else 0
        )


async def evaluate_achievements(user_id: int) -> list[dict]:
    async with db_pool.acquire() as conn:
        owned = {r["key"]: r["unlocked_at"] for r in await conn.fetch(
            "SELECT key, unlocked_at FROM achievements WHERE user_id=$1", user_id)}
        results, newly = [], []
        for key, meta in ACHIEVEMENTS.items():
            value = await meta["compute"](conn, user_id)
            unlocked = value >= meta["target"]
            if unlocked and key not in owned:
                await conn.execute(
                    "INSERT INTO achievements (user_id, key) VALUES ($1,$2) ON CONFLICT DO NOTHING",
                    user_id, key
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
        try:
            m = ACHIEVEMENTS[key]
            await bot.send_message(
                user_id,
                f"{m['emoji']} <b>Достижение открыто: {m['title']}!</b>\n{m['desc']}.",
                parse_mode="HTML"
            )
        except Exception as e:
            logging.error(f"achievement notify: {e}")
    return results

# --- Рейтинг среди друзей ---
CIRCLE_CODE_CHARS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def make_circle_code() -> str:
    return "".join(random.choices(CIRCLE_CODE_CHARS, k=6))


def compute_xp(learned: int, total_actions: int, ach: int, perfect: int) -> int:
    return learned * 5 + total_actions + ach * 10 + perfect * 5


@api.post("/api/circles/create")
async def circles_create(data: dict, user_id: int = Depends(require_user)):
    title = (data.get("title") or "").strip()[:40] or "Мой круг"
    cid = None
    for _ in range(10):
        code = make_circle_code()
        try:
            async with db_pool.acquire() as conn:
                cid = await conn.fetchval(
                    "INSERT INTO friend_circles (code, title, owner_id) VALUES ($1,$2,$3) RETURNING id",
                    code, title, user_id
                )
            break
        except Exception:
            continue
    if cid is None:
        raise HTTPException(status_code=500, detail="could not create code")
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO circle_members (circle_id, user_id) VALUES ($1,$2) ON CONFLICT DO NOTHING",
            cid, user_id
        )
    return {"circle_id": cid, "code": code, "title": title}


@api.post("/api/circles/join")
async def circles_join(data: dict, user_id: int = Depends(require_user)):
    code = (data.get("code") or "").strip().upper()
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow("SELECT id, title FROM friend_circles WHERE code=$1", code)
        if not row:
            raise HTTPException(status_code=404, detail="circle not found")
        await conn.execute(
            "INSERT INTO circle_members (circle_id, user_id) VALUES ($1,$2) ON CONFLICT DO NOTHING",
            row["id"], user_id
        )
    return {"circle_id": row["id"], "title": row["title"], "code": code}


@api.post("/api/circles/name")
async def circles_name(data: dict, user_id: int = Depends(require_user)):
    name = (data.get("name") or "").strip()[:30]
    if not name:
        raise HTTPException(status_code=400, detail="empty name")
    async with db_pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO user_settings (user_id, display_name) VALUES ($1,$2)
               ON CONFLICT (user_id) DO UPDATE SET display_name=EXCLUDED.display_name""",
            user_id, name
        )
    return {"name": name}


@api.get("/api/circles/mine")
async def circles_mine(user_id: int = Depends(require_user)):
    async with db_pool.acquire() as conn:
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
):
    async with db_pool.acquire() as conn:
        member = await conn.fetchval(
            "SELECT 1 FROM circle_members WHERE circle_id=$1 AND user_id=$2", circle_id, user_id
        )
        if not member:
            raise HTTPException(status_code=403, detail="not a member")
        ids = [r["user_id"] for r in await conn.fetch(
            "SELECT user_id FROM circle_members WHERE circle_id=$1", circle_id)]
    out = []
    for uid in ids:
        async with db_pool.acquire() as conn:
            name = await conn.fetchval("SELECT display_name FROM user_settings WHERE user_id=$1", uid)
            vr = await conn.fetchrow(
                "SELECT COUNT(*) w, COUNT(*) FILTER (WHERE interval>=4) l FROM vocabulary WHERE user_id=$1", uid)
            week = await conn.fetchval(
                "SELECT COALESCE(SUM(actions),0) FROM activity WHERE user_id=$1 AND day >= (now() AT TIME ZONE 'UTC')::date - 6", uid)
            total = await conn.fetchval(
                "SELECT COALESCE(SUM(actions),0) FROM activity WHERE user_id=$1", uid)
            ach = await conn.fetchval("SELECT COUNT(*) FROM achievements WHERE user_id=$1", uid)
            perf = await conn.fetchval(
                "SELECT COALESCE(perfect_rounds,0) FROM dictation_stats WHERE user_id=$1", uid)
        out.append({
            "user_id": uid,
            "name": name or f"Игрок {uid % 1000}",
            "words": vr["w"], "learned": vr["l"],
            "week": week or 0, "total": total or 0,
            "ach": ach or 0, "perfect": perf or 0,
            "xp": compute_xp(vr["l"], total or 0, ach or 0, perf or 0),
        })
    out.sort(key=lambda e: e["week"] if period == "week" else e["xp"], reverse=True)
    for i, e in enumerate(out, 1):
        e["rank"] = i
    return out

@api.get("/api/report")
async def api_report(user_id: int = Depends(require_user), period: str = Query("week")):
    days = 30 if period == "month" else 7
    rep = await compute_report(user_id, days)
    rep["label"] = "Месячный отчёт" if days == 30 else "Недельный отчёт"
    return rep

@api.get("/api/forecast")
async def api_forecast(user_id: int = Depends(require_user)):
    mastered, total = await snapshot_today(user_id)
    pace, window, source = await mastered_pace(user_id)
    async with db_pool.acquire() as conn:
        goal = await conn.fetchval("SELECT goal_words FROM user_settings WHERE user_id=$1", user_id) or 500
    days = forecast_days(mastered, goal, pace)
    eta = (datetime.now(UTC).date() + timedelta(days=days)) if days else None
    too_far = days is not None and days > 1825
    return {
        "goal": goal, "mastered": mastered, "total": total,
        "pace": round(pace, 2), "window_days": window, "pace_source": source,
        "days_left": days, "eta_date": eta.isoformat() if eta else None,
        "achieved": mastered >= goal,
        "too_far": too_far,
        "required_365": round((goal - mastered) / 365, 2),
        "required_180": round((goal - mastered) / 180, 2),
    }


@api.post("/api/forecast/goal")
async def api_forecast_goal(data: dict, user_id: int = Depends(require_user)):
    goal = int(data.get("goal") or 0)
    if goal < 1 or goal > 100000:
        raise HTTPException(status_code=400, detail="bad goal")
    async with db_pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO user_settings (user_id, goal_words) VALUES ($1,$2)
               ON CONFLICT (user_id) DO UPDATE SET goal_words=EXCLUDED.goal_words""",
            user_id, goal
        )
    return {"goal": goal}

@api.get("/api/achievements")
async def get_achievements(user_id: int = Depends(require_user)):
    return await evaluate_achievements(user_id)

@api.get("/api/activity")
async def get_activity(user_id: int = Depends(require_user), days: int = Query(365)):
    days = max(7, min(366, days))
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT day, actions FROM activity "
            "WHERE user_id=$1 AND day >= (now() AT TIME ZONE 'UTC')::date - $2::int ORDER BY day",
            user_id, days
        )
    return [{"day": r["day"].isoformat(), "actions": r["actions"]} for r in rows]

@api.get("/api/widget")
async def api_widget(user_id: int = Depends(require_user)):
    async with db_pool.acquire() as conn:
        day = await user_local_day(conn, user_id)
    wd = await get_or_create_wordday(user_id, day)
    mastered, total = await snapshot_today(user_id)
    async with db_pool.acquire() as conn:
        streak = await _active_streak(conn, user_id)
        due = await conn.fetchval(
            "SELECT COUNT(*) FROM vocabulary WHERE user_id=$1 AND next_review <= now()", user_id)
        goal = await conn.fetchval(
            "SELECT goal_words FROM user_settings WHERE user_id=$1", user_id) or 500
    return {
        "word": wd.get("word"), "translation": wd.get("translation"),
        "etymology": wd.get("etymology"), "example_kr": wd.get("example_kr"),
        "example_ru": wd.get("example_ru"),
        "streak": streak, "due": due or 0,
        "mastered": mastered, "total": total, "goal": goal,
        "day": day.isoformat(),
    }

@api.post(WEBHOOK_PATH)
async def telegram_webhook(request: Request):
    if not verify_webhook_secret(request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")):
        raise HTTPException(status_code=403, detail="bad secret")
    try:
        data = await request.json()
        WEBHOOK_UPDATES.inc()
        update = types.Update.model_validate(data)
    except Exception:
        raise HTTPException(status_code=400, detail="bad update")
    asyncio.create_task(_safe_feed(update))
    return {"ok": True}

# ============================================
# КУЛЬТУРНЫЕ ЗАМЕТКИ (этикет, уровни вежливости)
# ============================================
SPEECH_LABELS = {
    "formal": "формальный (합쇼체)",
    "polite": "вежливый (해요체)",
    "casual": "неформальный (반말/해체)",
    "mixed": "зависит от контекста",
}
CULTURE_SEED = {
    "안녕하세요": ("polite", "Универсальное вежливое приветствие: к старшим, незнакомым, коллегам, в любое время суток. В официальной обстановке (новости, презентации) формальнее 안녕하십니까."),
    "감사합니다": ("polite", "Вежливая благодарность старшим и незнакомым. Другу или младшему можно 고마워 (неформально). В письменной официальной речи 감사합니다 уместно всегда."),
    "사랑해": ("casual", "Признание на 반말 — только партнёру, близким, детям. Вежливо 사랑해요, формально 사랑합니다. Незнакомому или старшему так не говорят."),
    "미안해": ("casual", "Извинение между друзьями/младшими. Старшим и в сервисе 미안합니다 или 죄송합니다 (формальнее и уважительнее)."),
    "주세요": ("polite", "Вежливая просьба «дайте/сделайте»: к персоналу, старшим, незнакомым. Другу можно 줘. очень вежливо 주십시오."),
    "오빠": ("mixed", "Девушка зовёт старшего брата/близкого старшего парня. В дорамах — романтический оттенок. К незнакомому старшему мужчине официально не используют."),
    "언니": ("mixed", "Девушка зовёт старшую сестру/близкую старшую подругу. Мужчина в той же роли скажет 누나."),
    "누나": ("mixed", "Парень зовёт старшую сестру/близкую старшую подругу. Женщина в той же роли скажет 언니."),
    "형": ("mixed", "Парень зовёт старшего брата/близкого старшего друга. Женщина в той же роли скажет 오빠."),
    "선배": ("polite", "Обращение к старшему по учёбе/работе (сонбэ). Уважительно, нейтрально-вежливо; к нему добавляют 님 (선배님) для большей почтительности."),
    "입니다": ("formal", "Формальный стиль 합쇼체: бизнес, новости, презентации, официальные объявления. К друзьям звучит сухо и дистанцированно."),
    "이에요": ("polite", "Вежливый 해요체 после согласного (예요 после гласного): повседневное общение с незнакомыми и старшими без излишней официальности."),
    "이야": ("casual", "Неформальная связка после согласного (야 после гласного): только друзья, младшие, близкие. К старшим — табу."),
    "반말": ("casual", "Неформальная речь без 요: друзья-ровесники, младшие, или по взаимной договорённости. Переход на 반말 со старшим без разрешения — грубость."),
    "존댓말": ("polite", "Вежливая речь с 요/습니다: старшие, незнакомые, работа, сервис. Безопасный выбор по умолчанию для новичка."),
    "어서 오세요": ("polite", "Приветствие гостей в магазине/кафе/дома («добро пожаловать»). От клиента не требуется; персонал говорит её первым."),
    "수고하셨습니다": ("polite", "«Вы потрудились» — благодарность коллегам/старшим в конце работы или встречи. Младшему можно 수고했어."),
    "잘 먹겠습니다": ("polite", "Говорят перед едой, чтобы поблагодарить того, кто приготовил/угощает. Вежливо и уместно в гостях и с семьёй."),
    "잘 먹었습니다": ("polite", "Говорят после еды как благодарность за угощение. Вежливый вариант 잘 먹었습니다; другу 잘 먹었어."),
}


async def get_culture(word: str) -> dict:
    w = (word or "").strip()
    if w in CULTURE_SEED:
        speech, note = CULTURE_SEED[w]
        return {"word": w, "speech": speech, "note": note, "source": "seed"}
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow("SELECT speech, note FROM culture_notes WHERE word=$1", w)
    if row:
        return {"word": w, "speech": row["speech"], "note": row["note"], "source": "cache"}
    prompt = (
        f"Корейское слово/фраза: {w}. Дай краткую культурную справку об этикете для русскоязычного новичка: "
        f"1) уровень вежливости речи (formal=합쇼체, polite=해요체, casual=해체/반말, mixed); "
        f"2) когда и с кем уместно (старшие, незнакомые, друзья, бизнес), нюансы и табу. "
        f'Верни ТОЛЬКО JSON {{"speech": "formal|polite|casual|mixed", "note": "2-4 предложения"}} без markdown.'
    )
    raw = await cached_chat(
        [{"role": "user", "content": prompt}],
        cache_parts=(w, "culture"), temperature=0.4, max_tokens=300)
    speech, note = "mixed", ""
    m = re.search(r"\{.*\}", raw, re.S)
    if m:
        try:
            d = json.loads(m.group(0))
            speech = d.get("speech", "mixed")
            note = d.get("note", "")
        except Exception:
            pass
    if note:
        async with db_pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO culture_notes (word, speech, note) VALUES ($1,$2,$3)
                   ON CONFLICT (word) DO UPDATE SET speech=EXCLUDED.speech, note=EXCLUDED.note""",
                w, speech, note)
    return {"word": w, "speech": speech, "note": note or "Справка недоступна.", "source": "llm"}

@api.get("/api/videos")
async def api_videos(user_id: int = Depends(require_user), level: int = Query(0)):
    async with db_pool.acquire() as conn:
        pins = {r["lesson_id"]: r for r in await conn.fetch("SELECT lesson_id, url, title FROM video_pins")}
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
async def api_video_pin(data: dict, user_id: int = Depends(require_user)):
    if not is_admin(user_id):
        raise HTTPException(status_code=403, detail="admin only")
    lid = (data.get("lesson_id") or "").strip()
    url = (data.get("url") or "").strip()
    title = (data.get("title") or "").strip()
    if lid not in {lsn["id"] for lsn in VIDEO_LESSONS}:
        raise HTTPException(status_code=404, detail="lesson not found")
    if not (url.startswith("https://") and is_youtube_url(url)):
        raise HTTPException(status_code=400, detail="bad url")
    async with db_pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO video_pins (lesson_id, url, title, added_by) VALUES ($1,$2,$3,$4)
               ON CONFLICT (lesson_id) DO UPDATE SET url=EXCLUDED.url, title=EXCLUDED.title, added_by=EXCLUDED.added_by""",
            lid, url, title, user_id)
    return {"ok": True}

@api.get("/api/dramas")
async def list_dramas(user_id: int = Depends(require_user)):
    async with db_pool.acquire() as conn:
        rows = await conn.fetch("SELECT word, interval FROM vocabulary WHERE user_id=$1", user_id)
    have = {r["word"]: r["interval"] for r in rows}
    out = []
    for did, d in DRAMA_PACKS.items():
        words = [w[0] for w in d["words"]]
        out.append({"id": did, "title": d["title"], "emoji": d["emoji"], "desc": d["desc"],
                    "total": len(words),
                    "added": sum(1 for w in words if w in have),
                    "learned": sum(1 for w in words if have.get(w, 0) >= 4)})
    return out


@api.get("/api/drama")
async def drama_detail(drama_id: str = Query(...), user_id: int = Depends(require_user)):
    d = DRAMA_PACKS.get(drama_id)
    if not d:
        raise HTTPException(status_code=404, detail="drama not found")
    async with db_pool.acquire() as conn:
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
async def learn_drama(data: dict, user_id: int = Depends(require_user)):
    did = data.get("drama_id")
    limit = int(data.get("limit") or 0)
    d = DRAMA_PACKS.get(did)
    if not d:
        raise HTTPException(status_code=404, detail="drama not found")
    words = d["words"][:limit] if limit else d["words"]
    added = 0
    async with db_pool.acquire() as conn:
        for kr, ru, lv, ep, lkr, lru, sc in words:
            if not await conn.fetchval("SELECT 1 FROM vocabulary WHERE user_id=$1 AND word=$2", user_id, kr):
                await conn.execute(
                    "INSERT INTO vocabulary (user_id, word, translation, topic, level, next_review) "
                    "VALUES ($1,$2,$3,$4,$5, now())",
                    user_id, kr, ru, guess_topic(kr, ru), lv)
                added += 1
            await conn.execute(
                """INSERT INTO drama_scenes (user_id, word, drama_id, episode, line_kr, line_ru, scene)
                   VALUES ($1,$2,$3,$4,$5,$6,$7)
                   ON CONFLICT (user_id, word) DO UPDATE SET
                     drama_id=EXCLUDED.drama_id, episode=EXCLUDED.episode,
                     line_kr=EXCLUDED.line_kr, line_ru=EXCLUDED.line_ru, scene=EXCLUDED.scene""",
                user_id, kr, did, ep, lkr, lru, sc)
    await bump_activity(user_id, added)
    return {"added": added, "skipped": len(words) - added, "total": len(d["words"])}


@api.get("/api/drama/scene")
async def drama_scene(word: str = Query(...), user_id: int = Depends(require_user)):
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM drama_scenes WHERE user_id=$1 AND word=$2", user_id, word.strip())
    if row:
        d = DRAMA_PACKS.get(row["drama_id"], {})
        return {"drama_id": row["drama_id"], "drama_title": d.get("title", row["drama_id"]),
                "word": row["word"], "episode": row["episode"], "line_kr": row["line_kr"],
                "line_ru": row["line_ru"], "scene": row["scene"]}
    return drama_scene_lookup(word) or {}

@api.get("/api/season")
async def api_season(user_id: int = Depends(require_user)):
    async with db_pool.acquire() as conn:
        rows = await conn.fetch("SELECT word, interval FROM vocabulary WHERE user_id=$1", user_id)
        day = await user_local_day(conn, user_id)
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
        })
    return {"today": day.isoformat(), "active": holiday_today(day),
            "next": next_holiday(day), "holidays": holidays}


@api.get("/api/season/holiday")
async def api_season_holiday(holiday_id: str = Query(...), user_id: int = Depends(require_user)):
    h = HOLIDAYS.get(holiday_id)
    if not h:
        raise HTTPException(status_code=404, detail="holiday not found")
    async with db_pool.acquire() as conn:
        rows = await conn.fetch("SELECT word FROM vocabulary WHERE user_id=$1", user_id)
    have = {r["word"] for r in rows}
    return {"id": holiday_id, **{k: h[k] for k in ("title", "emoji", "date_desc", "desc", "greeting", "traditions")},
            "words": [{"word": kr, "translation": ru, "level": lv, "added": kr in have} for kr, ru, lv in h["words"]]}


@api.post("/api/season/learn")
async def learn_season(data: dict, user_id: int = Depends(require_user)):
    hid = data.get("holiday_id")
    limit = int(data.get("limit") or 0)
    h = HOLIDAYS.get(hid)
    if not h:
        raise HTTPException(status_code=404, detail="holiday not found")
    words = h["words"][:limit] if limit else h["words"]
    added = 0
    async with db_pool.acquire() as conn:
        for kr, ru, lv in words:
            if await conn.fetchval("SELECT 1 FROM vocabulary WHERE user_id=$1 AND word=$2", user_id, kr):
                continue
            await conn.execute(
                "INSERT INTO vocabulary (user_id, word, translation, topic, level, next_review) "
                "VALUES ($1,$2,$3,$4,$5, now())",
                user_id, kr, ru, guess_topic(kr, ru), lv)
            added += 1
    await bump_activity(user_id, added)
    return {"added": added, "skipped": len(words) - added, "total": len(h["words"])}

@api.get("/api/culture")
async def api_culture(word: str = Query(...), user_id: int = Depends(require_user)):
    d = await get_culture(word)
    d["speech_label"] = SPEECH_LABELS.get(d["speech"], d["speech"])
    return d

# ============================================
# ВИДЕО-РАЗБОРЫ (курируемая подборка YouTube)
# ============================================
VIDEO_CHANNELS = {
    "ttmik": {"name": "Talk To Me In Korean", "url": "https://www.youtube.com/@talktomeinkorean", "lang": "en"},
    "koreanclass101": {"name": "KoreanClass101", "url": "https://www.youtube.com/@KoreanClass101", "lang": "en"},
    "gobilly": {"name": "Go Billy Korean", "url": "https://www.youtube.com/@GoBillyKorean", "lang": "en"},
    "ru": {"name": "Русскоязычные разборы", "url": "https://www.youtube.com/results?search_query=%D0%BA%D0%BE%D1%80%D0%B5%D0%B9%D1%81%D0%BA%D0%B8%D0%B9+%D1%8F%D0%B7%D1%8B%D0%BA+%D0%B3%D1%80%D0%B0%D0%BC%D0%BC%D0%B0%D1%82%D0%B8%D0%BA%D0%B0+%D1%80%D0%B0%D0%B7%D0%B1%D0%BE%D1%80", "lang": "ru"},
}
VIDEO_LESSONS = [
    {"id": "topic-subject", "title": "은/는 vs 이/가 — тема и подлежащее", "level": 1, "channel": "ttmik",
     "desc": "Главная путаница новичков: когда тема, когда подлежащее.", "query": "Korean 은 는 vs 이 가 topic subject particle explained"},
    {"id": "object", "title": "을/를 — объектные частицы", "level": 1, "channel": "gobilly",
     "desc": "Как маркировать объект действия и когда частицу опускают.", "query": "Korean 을 를 object particle explained"},
    {"id": "place", "title": "에 vs 에서 — место и место действия", "level": 1, "channel": "ttmik",
     "desc": "Статичное местоположение против места, где что-то происходит.", "query": "Korean 에 vs 에서 difference explained"},
    {"id": "direction", "title": "(으)로 — направление и способ", "level": 2, "channel": "gobilly",
     "desc": "«В/к/через» и «с помощью»: направление, инструмент, выбор.", "query": "Korean (으)로 particle direction means explained"},
    {"id": "connect", "title": "-고 / -아서/어서 — соединение и причина", "level": 2, "channel": "ttmik",
     "desc": "«И» против «потому что/и затем»: как не перепутать связки.", "query": "Korean 고 아서 어서 connective reason explained"},
    {"id": "past", "title": "-았/었- — прошедшее время", "level": 1, "channel": "koreanclass101",
     "desc": "Как строится прошедшее время и почему 았/었/였 меняются.", "query": "Korean past tense 았 었 explained"},
    {"id": "future", "title": "-(으)ㄹ 거예요 — будущее и предположение", "level": 2, "channel": "gobilly",
     "desc": "Планы и догадки: одна форма, два смысла.", "query": "Korean (으)ㄹ 거예요 future conjecture explained"},
    {"id": "polite", "title": "-(으)세요 и вежливые окончания", "level": 1, "channel": "ttmik",
     "desc": "Вежливые просьбы и уважение к собеседнику.", "query": "Korean (으)세요 honorific polite endings explained"},
    {"id": "negation", "title": "안 / 못 — отрицание", "level": 2, "channel": "gobilly",
     "desc": "«Не хочу/не делаю» против «не могу»: два отрицания.", "query": "Korean 안 못 negation explained"},
    {"id": "want", "title": "-고 싶다 — желание", "level": 2, "channel": "koreanclass101",
     "desc": "Как сказать «хочу сделать» и про третье лицо.", "query": "Korean 고 싶다 want explained"},
    {"id": "suggest", "title": "-(으)ㄹ까요? — предложение и мнение", "level": 2, "channel": "ttmik",
     "desc": "«Сделаем?» и «как думаешь?»: мягкие предложения.", "query": "Korean (으)ㄹ까요 suggestion explained"},
    {"id": "prohibit", "title": "-지 마세요 — запрет", "level": 2, "channel": "gobilly",
     "desc": "«Не делай»: вежливый и неформальный запрет.", "query": "Korean 지 마세요 prohibition explained"},
    {"id": "but-because", "title": "-지만 / -(으)니까 — но и потому что", "level": 3, "channel": "ttmik",
     "desc": "Противопоставление и причина с нюансом субъективности.", "query": "Korean 지만 니까 but because explained"},
    {"id": "condition", "title": "-(으)면 — если", "level": 2, "channel": "koreanclass101",
     "desc": "Условные предложения и «если бы».", "query": "Korean (으)면 conditional explained"},
    {"id": "ability", "title": "-(으)ㄹ 수 있다/없다 — могу/не могу", "level": 2, "channel": "gobilly",
     "desc": "Возможность и умение:.can / can't по-корейски.", "query": "Korean (으)ㄹ 수 있다 없다 can cannot explained"},
    {"id": "obligation", "title": "-아/어야 하다 — должен", "level": 3, "channel": "ttmik",
     "desc": "Обязанность и необходимость: «надо сделать».", "query": "Korean 아야 어야 하다 have to explained"},
    {"id": "speech-levels", "title": "반말 vs 존댓말 — уровни речи", "level": 1, "channel": "ru",
     "desc": "Когда можно на 반말 и почему 존댓말 — безопасный дефолт.", "query": "корейский 반말 존댓말 уровни вежливости разбор"},
]


def youtube_search_url(query: str) -> str:
    return "https://www.youtube.com/results?search_query=" + quote(query)

def is_youtube_url(url: str) -> bool:
    try:
        host = urlparse(url).netloc.lower()
    except Exception:
        return False
    return host in ("youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "www.youtu.be")

def lesson_url(lesson: dict, pin: str | None) -> str:
    return pin or youtube_search_url(lesson["query"])

# ============================================
# ПОДБОРКИ ПО ДОРАМАМ (словарь + контекст сцен)
# ============================================
# Реплики — учебные реконструкции по мотивам сцен (не дословные субтитры).
DRAMA_PACKS = {
    "crash": {
        "title": "사랑의 불시착 · Crash Landing on You", "emoji": "🪂",
        "desc": "Военный быт, граница, чеболи и швейцарские флешбэки.",
        "words": [
            ("불시착", "аварийная посадка", 3, "1 сер.", "비행기가 불시착했어요.", "Самолёт совершил аварийную посадку.", "Параплан Юн Се Ри садится в КНДР"),
            ("장교", "офицер", 3, "1 сер.", "장교님, 도와주세요.", "Офицер, помогите.", "Ли Джон Хёк встречает Се Ри на границе"),
            ("국경", "граница", 3, "2 сер.", "국경을 넘으면 안 돼요.", "Нельзя пересекать границу.", "Патруль у демилитаризованной зоны"),
            ("소대", "взвод", 4, "3 сер.", "소대원들이 기다려요.", "Солдаты взвода ждут.", "Казарма, подчинённые Джон Хёка"),
            ("밀수", "контрабанда", 4, "4 сер.", "밀수 물건을 숨겼어요.", "Спрятали контрабанду.", "Деревенский рынок и обыск"),
            ("약혼", "помолвка", 3, "5 сер.", "약혼자가 있어요.", "У меня есть жених/невеста.", "Сеул, семья Се Ри говорит о свадьбе"),
            ("재벌", "чеболь (богатый наследник)", 3, "6 сер.", "재벌 집안 이야기예요.", "Это история семьи чеболей.", "Совет директоров компании Се Ри"),
            ("퇴원", "выписка из больницы", 3, "7 сер.", "내일 퇴원해요.", "Завтра выписываюсь.", "Больница, Джон Хёк после ранения"),
            ("낙하산", "парашют", 3, "1 сер.", "낙하산이 안 펴져요.", "Парашют не раскрывается.", "Открывающая сцена полёта"),
            ("스위스", "Швейцария", 2, "8 сер.", "스위스에서 처음 만났어요.", "Мы впервые встретились в Швейцарии.", "Флешбэк у озера"),
        ],
    },
    "goblin": {
        "title": "도깨비 · Guardian (Goblin)", "emoji": "🗡",
        "desc": "Бессмертие, жнец смерти, судьба и первый снег.",
        "words": [
            ("도깨비", "доккэби (гоблин)", 3, "1 сер.", "도깨비가 돌아왔어요.", "Гоблин вернулся.", "Ким Син встречает Ын Тхак на мосту"),
            ("저승사자", "жнец смерти", 3, "2 сер.", "저승사자가 왔어요.", "Пришёл жнец смерти.", "Чайная, где собираются умершие"),
            ("불멸", "бессмертие", 4, "3 сер.", "불멸은 저주예요.", "Бессмертие — это проклятие.", "Син о своей награде-наказании"),
            ("검", "меч", 3, "4 сер.", "검을 뽑을 사람이 필요해요.", "Нужен тот, кто вытащит меч.", "Легенда о мече в груди гоблина"),
            ("신부", "невеста", 3, "5 сер.", "도깨비 신부예요.", "Я невеста гоблина.", "Ын Тхак видит меч"),
            ("환생", "перерождение", 4, "6 сер.", "환생해서 다시 만나요.", "Переродимся и встретимся снова.", "Прошлая жизнь Сан и Ын Тхак"),
            ("운명", "судьба", 2, "7 сер.", "운명을 바꿀 수 없어요.", "Судьбу не изменить.", "Жнец смерти о списках умерших"),
            ("기억", "память", 2, "8 сер.", "기억을 지웠어요.", "Память стёрли.", "Прощание на крыше"),
            ("소원", "желание", 3, "9 сер.", "소원을 말해 봐요.", "Скажи своё желание.", "Свечи и день рождения"),
            ("첫눈", "первый снег", 2, "10 сер.", "첫눈이 와요.", "Идёт первый снег.", "Финальная встреча под снегом"),
        ],
    },
    "secretary": {
        "title": "김비서가 왜 그럴까 · Secretary Kim", "emoji": "💼",
        "desc": "Офис, командировки, признание и корпоративные ужины.",
        "words": [
            ("비서", "секретарь", 2, "1 сер.", "비서가 왜 그럴까?", "Почему секретарь так поступает?", "Вице-президент о Ким Ми Со"),
            ("부회장", "вице-президент", 4, "1 сер.", "부회장님, 회의예요.", "Вице-президент, совещание.", "Утренний брифинг в офисе"),
            ("사표", "заявление об уходе", 4, "2 сер.", "사표를 낼게요.", "Я подам заявление об уходе.", "Ми Со решает уволиться"),
            ("일정", "расписание", 3, "3 сер.", "오늘 일정이에요.", "Это расписание на сегодня.", "Планёрка с ассистентами"),
            ("출장", "командировка", 3, "4 сер.", "출장 같이 가요.", "Поедем в командировку вместе.", "Поездка на курорт"),
            ("보고", "доклад", 3, "5 сер.", "보고서 올렸어요.", "Доклад отправил.", "Отчёт о проекте"),
            ("연애", "любовные отношения", 3, "6 сер.", "연애 하고 싶어요.", "Хочу отношений.", "Разговор о личном"),
            ("고백", "признание", 2, "7 сер.", "고백할게요.", "Я признаюсь.", "Признание на крыше"),
            ("오해", "недоразумение", 3, "8 сер.", "오해하지 마세요.", "Не поймите неправильно.", "Ссора из-за слухов"),
            ("회식", "корпоративный ужин", 3, "9 сер.", "회식 가요.", "Идём на корпоратив.", "Ужин отдела после проекта"),
        ],
    },
}


def drama_scene_lookup(word: str):
    w = (word or "").strip()
    for did, d in DRAMA_PACKS.items():
        for kr, ru, lv, ep, lkr, lru, sc in d["words"]:
            if kr == w:
                return {"drama_id": did, "drama_title": d["title"], "word": kr, "translation": ru,
                        "level": lv, "episode": ep, "line_kr": lkr, "line_ru": lru, "scene": sc}
    return None

# ============================================
# СЕЗОННЫЕ ТЕМЫ (Чусок, Соллаль, День детей)
# ============================================
HOLIDAYS = {
    "chuseok": {
        "title": "Чусок (추석)", "emoji": "🎑",
        "date_desc": "15-й день 8-го лунного месяца (сент–окт)",
        "desc": "Праздник урожая и полнолуния: семья, благодарение предкам и сонпхён.",
        "greeting": {"kr": "추석 잘 보내세요!", "ru": "Хорошего Чусока!"},
        "traditions": [
            "Готовят 송편 — рисовые пирожки в форме полумесяца с кунжутом и бобами.",
            "Проводят 차례 — поминальный обряд с едой для предков.",
            "Ездят на 성묘 — убирают и посещают могилы предков.",
            "Загадывают желание под 보름달 (полнолуние).",
            "Водят хоровод 강강술래 и играют в народные игры.",
        ],
        "words": [
            ("추석", "Чусок (праздник урожая)", 2), ("송편", "сонпхён (рисовые пирожки)", 3),
            ("한복", "ханбок (традиционная одежда)", 2), ("차례", "чайле (поминальный обряд)", 4),
            ("성묘", "сонмё (посещение могил предков)", 4), ("보름달", "полнолуние", 3),
            ("소원", "желание", 3), ("수확", "урожай", 3), ("감사", "благодарность", 2),
            ("강강술래", "кангансуллэ (хоровод)", 4), ("토끼", "кролик (лунный)", 2),
            ("햅쌀", "рис нового урожая", 4),
        ],
    },
    "seollal": {
        "title": "Соллаль (설날)", "emoji": "🧧",
        "date_desc": "1-й день 1-го лунного месяца (янв–фев)",
        "desc": "Лунный Новый год: 떡국, поклоны 세배 и новогодние деньги.",
        "greeting": {"kr": "새해 복 많이 받으세요!", "ru": "Много счастья в новом году!"},
        "traditions": [
            "Едят 떡국 — суп с рисовыми клёцками; считается, что с ним прибавляется год.",
            "Младшие делают 세배 — глубокий поклон старшим.",
            "Старшие дарят 세뱃돈 — новогодние деньги в конверте.",
            "Говорят 덕담 — пожелания добра на год.",
            "Играют в 윷놀이 и запускают воздушных змеев 연날리기.",
        ],
        "words": [
            ("설날", "Соллаль (лунный Новый год)", 2), ("떡국", "ттоккук (суп с клёцками)", 3),
            ("세배", "сэбэ (новогодний поклон)", 4), ("세뱃돈", "сэбэттон (новогодние деньги)", 4),
            ("덕담", "токдам (пожелания)", 4), ("윷놀이", "ютнори (настольная игра)", 4),
            ("연날리기", "ённаллиги (запуск змея)", 4), ("복", "счастье/удача", 2),
            ("조상", "предки", 3), ("설빔", "новая одежда на Соллаль", 4),
            ("까치", "сорока (вестник удачи)", 3), ("한복", "ханбок", 2),
        ],
    },
    "children": {
        "title": "День детей (어린이날)", "emoji": "🎈",
        "date_desc": "5 мая (фиксированная дата)",
        "desc": "День ребёнка: подарки, парки и время с семьёй.",
        "greeting": {"kr": "어린이날 축하해요!", "ru": "С Днём детей!"},
        "traditions": [
            "Дарят 선물 и 장난감 — подарки и игрушки.",
            "Водят детей в 놀이공원 и 동물원 — парки и зоопарки.",
            "Устраивают 나들이 — семейные прогулки и пикники.",
            "Пекут 케이크 и украшают 풍선 — торт и шары.",
        ],
        "words": [
            ("어린이날", "День детей", 2), ("어린이", "ребёнок", 1), ("선물", "подарок", 1),
            ("장난감", "игрушка", 2), ("놀이공원", "парк аттракционов", 3), ("나들이", "прогулка/пикник", 3),
            ("풍선", "воздушный шар", 2), ("케이크", "торт", 2), ("부모님", "родители", 2),
            ("동물원", "зоопарк", 2), ("축하", "поздравление", 2), ("가족", "семья", 1),
        ],
    },
}
HOLIDAY_CALENDAR = {
    2026: {"seollal": "2026-02-17", "chuseok": "2026-09-25"},
    2027: {"seollal": "2027-02-06", "chuseok": "2027-09-15"},
}
HOLIDAY_FIXED = {"children": (5, 5)}


def holiday_date(hid: str, year: int):
    if hid in HOLIDAY_FIXED:
        m, d = HOLIDAY_FIXED[hid]
        return date(year, m, d)
    s = HOLIDAY_CALENDAR.get(year, {}).get(hid)
    return date.fromisoformat(s) if s else None


def holiday_today(day: date):
    for hid in HOLIDAYS:
        d = holiday_date(hid, day.year)
        if d and d == day:
            return hid
    return None


def next_holiday(day: date):
    best = None
    for hid in HOLIDAYS:
        for year in (day.year, day.year + 1):
            d = holiday_date(hid, year)
            if d and d >= day:
                if best is None or d < best[1]:
                    best = (hid, d)
                break
    if not best:
        return None
    hid, d = best
    return {"id": hid, "title": HOLIDAYS[hid]["title"], "emoji": HOLIDAYS[hid]["emoji"],
            "date": d.isoformat(), "days_left": (d - day).days}

@api.get("/api/packs")
async def list_packs(user_id: int = Depends(require_user)):
    async with db_pool.acquire() as conn:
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
        })
    return out


@api.post("/api/packs/learn")
async def learn_pack(data: dict, user_id: int = Depends(require_user)):
    pid = data.get("pack_id")
    limit = int(data.get("limit") or 0)
    p = WORD_PACKS.get(pid)
    if not p:
        raise HTTPException(status_code=404, detail="pack not found")
    words = p["words"][:limit] if limit else p["words"]
    added = 0
    async with db_pool.acquire() as conn:
        for kr, ru, lvl in words:
            if await conn.fetchval("SELECT 1 FROM vocabulary WHERE user_id=$1 AND word=$2", user_id, kr):
                continue
            await conn.execute(
                "INSERT INTO vocabulary (user_id, word, translation, topic, level, next_review) "
                "VALUES ($1,$2,$3,$4,$5, now())",
                user_id, kr, ru, guess_topic(kr, ru), lvl)
            added += 1
    await bump_activity(user_id, added)
    return {"added": added, "skipped": len(words) - added, "total": len(p["words"])}

@api.get("/health")
async def health():
    db_ok = True
    try:
        async with db_pool.acquire() as conn:
            await asyncio.wait_for(conn.fetchval("SELECT 1"), timeout=3)
    except Exception:
        db_ok = False
    payload = {
        "status": "ok" if db_ok else "degraded",
        "db": db_ok,
        "uptime_s": int(time.time() - START_TIME),
        "ts": datetime.now(UTC).isoformat(),
    }
    return JSONResponse(payload, status_code=200 if db_ok else 503)


@api.get("/api/monitor/status")
async def monitor_status(user_id: int = Depends(require_user)):
    if not is_admin(user_id):
        raise HTTPException(status_code=403, detail="admin only")
    return {
        **MON,
        "uptime_s": int(time.time() - START_TIME),
        "webhook": USE_WEBHOOK,
        "threshold": MONITOR_FAIL_THRESHOLD,
        "scheduler_running": scheduler.running,
    }

@dp.message(Command("flags"))
async def flags_list_cmd(message: types.Message):
    if not is_admin(message.from_user.id):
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
async def flag_set_cmd(message: types.Message):
    if not is_admin(message.from_user.id):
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
    async with db_pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO feature_flags (key, description, enabled, rollout) VALUES ($1,$2,$3,$4)
               ON CONFLICT (key) DO UPDATE SET
                 enabled = EXCLUDED.enabled, rollout = EXCLUDED.rollout,
                 description = COALESCE(NULLIF(EXCLUDED.description, ''), feature_flags.description),
                 updated_at = now()""",
            key, desc, enabled, rollout)
    await load_flags(force=True)
    await message.answer(f"✅ Флаг <b>{key}</b>: {'вкл' if enabled else 'выкл'}, раскатка {rollout}%.", parse_mode="HTML")


@dp.message(Command("hello"))
async def hello_ab_cmd(message: types.Message):
    uid = message.from_user.id
    if await flag_enabled(uid, "experiment_hello"):
        await message.answer("안녕하세요! 🌞 Рад тебя видеть — вариант B.")
    else:
        await message.answer("Привет! 👋 Рад тебя видеть — вариант A.")

@dp.message(Command("sentry_test"))
async def sentry_test_command(message: types.Message):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещён.")
        return
    if not SENTRY_ENABLED:
        await message.answer("Sentry выключен: SENTRY_DSN не задан в Render → Environment.")
        return
    parts = (message.text or "").split(maxsplit=1)
    mode = parts[1].strip().lower() if len(parts) > 1 else "message"
    if mode == "raise":
        raise RuntimeError("Sentry probe: unhandled aiogram handler exception")
    try:
        raise ValueError("Sentry probe: captured bot exception")
    except ValueError as e:
        capture_exception(e, source="probe", user_id=message.from_user.id)
    capture_message("Sentry probe: bot message", level="info", source="probe", user_id=message.from_user.id)
    import sentry_sdk
    sentry_sdk.flush(10)
    await message.answer("✅ Отправлено в Sentry: message + exception (source=probe).")

@api.get("/metrics")
async def metrics_endpoint(request: Request):
    auth = request.headers.get("Authorization", "")
    token = request.query_params.get("token", "")
    if METRICS_TOKEN and auth != f"Bearer {METRICS_TOKEN}" and token != METRICS_TOKEN:
        raise HTTPException(status_code=403, detail="metrics forbidden")
    await refresh_db_metrics()
    UPTIME.set(time.time() - START_TIME)
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

@api.get("/api/flags/me")
async def api_flags_me(user_id: int = Depends(require_user)):
    flags = await load_flags()
    return {k: flag_decision(f["enabled"], f["rollout"], flag_bucket(user_id, k)) for k, f in flags.items()}


@api.get("/api/flags")
async def api_flags_list(user_id: int = Depends(require_user)):
    if not is_admin(user_id):
        raise HTTPException(status_code=403, detail="admin only")
    flags = await load_flags(force=True)
    return [{"key": k, **v} for k, v in flags.items()]


@api.post("/api/flags")
async def api_flags_set(data: dict, user_id: int = Depends(require_user)):
    if not is_admin(user_id):
        raise HTTPException(status_code=403, detail="admin only")
    key = (data.get("key") or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9_]{1,40}", key):
        raise HTTPException(status_code=400, detail="bad key")
    enabled = bool(data.get("enabled", True))
    rollout = max(0, min(100, int(data.get("rollout", 100))))
    desc = (data.get("description") or "").strip()[:200]
    async with db_pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO feature_flags (key, description, enabled, rollout) VALUES ($1,$2,$3,$4)
               ON CONFLICT (key) DO UPDATE SET
                 description = COALESCE(NULLIF(EXCLUDED.description, ''), feature_flags.description),
                 enabled = EXCLUDED.enabled, rollout = EXCLUDED.rollout, updated_at = now()""",
            key, desc, enabled, rollout)
    await load_flags(force=True)
    return {"ok": True, "key": key, "enabled": enabled, "rollout": rollout}

@api.get("/api/monitor/ratelimit")
async def monitor_ratelimit(user_id: int = Depends(require_user)):
    if not is_admin(user_id):
        raise HTTPException(status_code=403, detail="admin only")
    top = sorted(((k, len(v)) for k, v in _RATE.items()), key=lambda x: -x[1])[:20]
    return {"limits": RATE_LIMITS, "active_keys": len(_RATE), "top": [{"key": k, "count": c} for k, c in top]}

@api.get("/api/wordday")
async def api_wordday(user_id: int = Depends(require_user)):
    async with db_pool.acquire() as conn:
        day = await user_local_day(conn, user_id)
    wd = await get_or_create_wordday(user_id, day)
    return {k: wd.get(k) for k in ("word", "translation", "etymology", "culture", "example_kr", "example_ru")}


@api.post("/api/wordday/learn")
async def api_wordday_learn(user_id: int = Depends(require_user)):
    async with db_pool.acquire() as conn:
        day = await user_local_day(conn, user_id)
    wd = await get_or_create_wordday(user_id, day)
    topic = guess_topic(wd["word"], wd["translation"])
    seed_level = LEVEL_SEED.get(wd["word"])
    wid = await save_word(user_id, wd["word"], wd["translation"], topic, seed_level)
    if wid:
        asyncio.create_task(ensure_examples(wid, wd["word"], wd["translation"]))
        asyncio.create_task(ensure_relations(wid, wd["word"], wd["translation"]))
        if seed_level is None:
            asyncio.create_task(ensure_level(wid, wd["word"], wd["translation"]))
    return {"success": True, "word": wd["word"]}

@api.post("/api/update-srs")
async def update_srs_api(data: dict, identity: int = Depends(require_user)):
    user_id = identity
    word_id = data.get("word_id")
    is_correct = data.get("is_correct")
    almost = bool(data.get("almost"))
    response_ms = data.get("response_ms")
    if not all([user_id, word_id, is_correct is not None]):
        raise HTTPException(status_code=400, detail="Missing parameters")
    kind = "almost" if almost else ("correct" if is_correct else "wrong")
    quality = compute_quality(kind, response_ms if isinstance(response_ms, int | float) else None)
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT interval, ef, reps, mistakes FROM vocabulary WHERE id=$1 AND user_id=$2", word_id, user_id
        )
    if not row:
        raise HTTPException(status_code=404, detail="Word not found")
    ef, reps, interval = sm2_next(row["ef"] or 2.5, row["reps"] or 0, row["interval"] or 1, quality)
    mistakes = (row["mistakes"] or 0) + (1 if is_mistake(quality) else 0)
    next_review = datetime.now() + timedelta(days=interval)
    async with db_pool.acquire() as conn:
        await conn.execute(
            "UPDATE vocabulary SET interval=$1, next_review=$2, ef=$3, reps=$4, mistakes=$5 WHERE id=$6 AND user_id=$7",
            interval, next_review, ef, reps, mistakes, word_id, user_id
        )
    return {"success": True, "quality": quality, "ef": ef, "reps": reps, "interval": interval, "mistakes": mistakes}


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
EXPORT_COLUMNS = ["word", "translation", "interval", "next_review", "created_at", "topic", "synonyms", "antonyms", "level", "fav", "ef", "reps"]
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
    topic = item.get("topic")
    if topic not in TOPICS:
        syn = parse_relations(item.get("synonyms")) if item.get("synonyms") is not None else None
        ant = parse_relations(item.get("antonyms")) if item.get("antonyms") is not None else None
        try:
            ef = max(EF_MIN, min(EF_MAX, float(item.get("ef") or 2.5)))
        except (TypeError, ValueError):
            ef = 2.5
        try:
            reps = max(0, int(item.get("reps") or 0))
        except (TypeError, ValueError):
            reps = 0
        return {
            "word": word[:200],
            "translation": translation[:200],
            "interval": interval,
            "next_review": next_review,
            "topic": topic,
            "synonyms": format_relations(syn) if syn is not None else None,
            "antonyms": format_relations(ant) if ant is not None else None,
            "level": clamp_level(item.get("level")),
            "fav": None if item.get("fav") is None else str(item.get("fav")).lower() in ("1", "true", "да", "yes"),
            "ef": ef, "reps": reps,
        }

@api.get("/api/export")
async def export_vocabulary(user_id: int = Depends(require_user), format: str = Query("json")):
    """Полная выгрузка словаря пользователя файлом (CSV или JSON)."""
    if format not in ("csv", "json"):
        raise HTTPException(status_code=400, detail="format must be csv or json")
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT word, translation, interval, next_review, created_at, topic, synonyms, antonyms, level "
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
                """INSERT INTO vocabulary (user_id, word, translation, interval, next_review, topic, synonyms, antonyms, level, fav, ef, reps)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
                   ON CONFLICT (user_id, word)
                   DO UPDATE SET translation = EXCLUDED.translation,
                                 interval = EXCLUDED.interval,
                                 next_review = EXCLUDED.next_review,
                                 topic = EXCLUDED.topic,
                                 synonyms = COALESCE(EXCLUDED.synonyms, vocabulary.synonyms),
                                 antonyms = COALESCE(EXCLUDED.antonyms, vocabulary.antonyms),
                                 level = COALESCE(EXCLUDED.level, vocabulary.level)
                                 fav = COALESCE(EXCLUDED.fav, vocabulary.fav)
                                 ef = COALESCE(EXCLUDED.ef, vocabulary.ef), reps = COALESCE(EXCLUDED.reps, vocabulary.reps""",
                [(user_id, p["word"], p["translation"], p["interval"], p["next_review"],
                  p["topic"], p["synonyms"], p["antonyms"], p["level"], p["fav"], p["ef"], p["reps"]) for p in parsed]
            )
    return {"imported": len(parsed), "skipped": skipped, "mode": mode}

# --- Диктант (Mini App) ---
@api.get("/api/dictation/next")
async def dictation_next(user_id: int = Depends(require_user)):
    _prune_rounds()
    word, translation = await pick_dictation_word(user_id)
    rid = uuid.uuid4().hex
    DICTATION_ROUNDS[rid] = {"user_id": user_id, "word": word, "translation": translation, "ts": time.time(), "mistakes": 0, "pos": 0}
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
    round_id = data.get("round_id")
    answer = normalize_hangul(data.get("answer", ""))
    rnd = DICTATION_ROUNDS.get(round_id)
    if not rnd:
        raise HTTPException(status_code=404, detail="round not found")
    words = rnd.get("words") or []
    if not words:
        raise HTTPException(status_code=400, detail="empty round")
    idx = data.get("index")
    idx = int(idx) if idx is not None else int(rnd.get("pos", 0))
    idx = max(0, min(len(words) - 1, idx))
    target = normalize_hangul(words[idx].get("kr", ""))
    correct = bool(answer) and answer == target
    if not correct:
        rnd["mistakes"] = int(rnd.get("mistakes", 0)) + 1
    rnd["pos"] = idx + 1
    done = rnd["pos"] >= len(words)
    if done and not rnd.get("finished"):
        rnd["finished"] = True
        await record_dictation_round(user_id, rnd.get("mistakes", 0) == 0)
        await bump_activity(user_id)
    return {
        "correct": correct,
        "target": words[idx].get("kr", ""),
        "translation": words[idx].get("ru", ""),
        "done": done,
        "mistakes": rnd.get("mistakes", 0),
    }

# --- Темы словаря ---
@api.get("/api/topics")
async def get_topics(user_id: int = Depends(require_user)):
    async with db_pool.acquire() as conn:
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
async def learn_topic_api(data: dict, user_id: int = Depends(require_user)):
    return await learn_topic(user_id, data.get("topic"))


@api.post("/api/vocabulary/topic")
async def set_word_topic(data: dict, user_id: int = Depends(require_user)):
    word_id = data.get("word_id")
    topic = data.get("topic")
    if topic is not None and topic not in TOPICS:
        raise HTTPException(status_code=400, detail="unknown topic")
    if not word_id:
        raise HTTPException(status_code=400, detail="missing word_id")
    async with db_pool.acquire() as conn:
        res = await conn.execute(
            "UPDATE vocabulary SET topic=$1 WHERE id=$2 AND user_id=$3", topic, word_id, user_id
        )
    if res == "UPDATE 0":
        raise HTTPException(status_code=404, detail="word not found")
    return {"success": True, "topic": topic}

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
    "📖 Перевод слова", "🗣 Объясни грамматику", "💬 Диалоги",
    "🎲 Случайное слово", "📚 Мои слова", "🔄 Повторить слова",
    "🔔 Напоминания", "📱 Приложение", "🗂 Темы", "🎧 Аудио-повторы",
    "👂 Аудирование", "📕 Ошибки", "🌅 Слово дня", "🏅 Рейтинг", "📊 Отчёт",
    "🎓 Экзамен",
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
# 4c. ТЕМЫ СЛОВАРЯ
# ============================================
TOPICS = {
    "food": {"label": "Еда", "emoji": "🍚", "words": [
        ("밥", "рис/еда"), ("물", "вода"), ("빵", "хлеб"), ("우유", "молоко"),
        ("사과", "яблоко"), ("고기", "мясо"), ("생선", "рыба"), ("채소", "овощи"),
        ("과일", "фрукты"), ("커피", "кофе"), ("차", "чай"), ("계란", "яйцо"),
        ("소금", "соль"), ("설탕", "сахар"), ("식당", "ресторан"),
    ]},
    "family": {"label": "Семья", "emoji": "👪", "words": [
        ("가족", "семья"), ("아버지", "отец"), ("어머니", "мать"), ("부모님", "родители"),
        ("형", "старший брат (у м.)"), ("누나", "старшая сестра (у м.)"),
        ("오빠", "старший брат (у ж.)"), ("언니", "старшая сестра (у ж.)"),
        ("동생", "младший брат/сестра"), ("아들", "сын"), ("딸", "дочь"),
        ("남편", "муж"), ("아내", "жена"), ("할머니", "бабушка"), ("할아버지", "дедушка"),
    ]},
    "transport": {"label": "Транспорт", "emoji": "🚌", "words": [
        ("버스", "автобус"), ("지하철", "метро"), ("택시", "такси"), ("기차", "поезд"),
        ("비행기", "самолёт"), ("자전거", "велосипед"), ("자동차", "автомобиль"),
        ("역", "станция"), ("정류장", "остановка"), ("표", "билет"), ("길", "дорога"),
    ]},
    "work": {"label": "Работа", "emoji": "💼", "words": [
        ("회사", "компания"), ("일", "работа/дело"), ("직장", "место работы"),
        ("사무실", "офис"), ("회의", "собрание"), ("월급", "зарплата"),
        ("사장님", "начальник"), ("동료", "коллега"), ("출근", "приход на работу"),
        ("퇴근", "уход с работы"), ("휴가", "отпуск"), ("컴퓨터", "компьютер"),
        ("책상", "стол"), ("의자", "стул"),
    ]},
}
TOPIC_KEYWORDS = {
    "food": ["밥", "먹", "물", "차", "커피", "빵", "사과", "우유", "맛", "식당", "고기", "생선", "채소", "과일", "계란", "소금", "설탕", "음식", "요리"],
    "family": ["가족", "아버지", "어머니", "부모", "형", "누나", "오빠", "언니", "동생", "아들", "딸", "남편", "아내", "할머니", "할아버지"],
    "transport": ["버스", "지하철", "택시", "기차", "비행기", "자전거", "자동차", "역", "정류장", "표", "길", "교통", "운전"],
    "work": ["회사", "일", "직장", "사무실", "회의", "월급", "사장", "동료", "출근", "퇴근", "휴가", "컴퓨터", "책상", "의자", "업무"],
}
_TOPIC_SEED_LOOKUP = {}
for _k, _t in TOPICS.items():
    for _kr, _ru in _t["words"]:
        _TOPIC_SEED_LOOKUP[_kr] = _k
        _TOPIC_SEED_LOOKUP[_ru.lower()] = _k


def guess_topic(word: str, translation: str) -> str | None:
    w = (word or "").strip()
    t = (translation or "").strip().lower()
    if w in _TOPIC_SEED_LOOKUP:
        return _TOPIC_SEED_LOOKUP[w]
    if t in _TOPIC_SEED_LOOKUP:
        return _TOPIC_SEED_LOOKUP[t]
    for key, kws in TOPIC_KEYWORDS.items():
        if any(k in w for k in kws) or any(k in t for k in kws):
            return key
    return None


async def learn_topic(user_id: int, topic: str) -> dict:
    if topic not in TOPICS:
        raise HTTPException(status_code=400, detail="unknown topic")
    words = TOPICS[topic]["words"]
    async with db_pool.acquire() as conn:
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
        asyncio.create_task(ensure_examples(r["id"], r["word"], r["translation"]))
        asyncio.create_task(ensure_relations(r["id"], r["word"], r["translation"]))
        asyncio.create_task(ensure_level(r["id"], r["word"], r["translation"]))
    return {"added": after - before, "total": after, "topic": topic}

# ============================================
# 4d. УРОВНИ СЛОЖНОСТИ (TOPIK 1-6)
# ============================================
_LEVEL_PACKS = {
    1: ["물", "밥", "빵", "집", "개", "고양이", "사과", "우유", "차", "커피", "가족", "아버지", "어머니",
        "학교", "책", "사람", "이름", "오늘", "내일", "지금", "아침", "저녁", "크다", "작다", "좋다",
        "가다", "오다", "먹다", "마시다", "보다", "하다", "있다", "없다", "사랑", "친구", "선생님", "학생",
        "하나", "둘", "셋", "고기", "생선", "채소", "과일", "계란", "소금", "설탕", "식당",
        "형", "누나", "동생", "아들", "딸", "남편", "아내", "할머니", "할아버지", "부모님",
        "불", "딸기", "수박", "아이스크림", "바나나", "포도", "복숭아", "오렌지", "김치", "국",
        "찌개", "라면", "김밥", "떡", "물고기", "새우", "게", "닭", "돼지", "소"],
    2: ["버스", "지하철", "택시", "기차", "비행기", "자전거", "자동차", "역", "정류장", "표", "길", "교통",
        "운전", "날씨", "비", "눈", "바다", "산", "문", "창문", "손", "발", "머리", "마음", "행복", "감사",
        "영화", "음악", "노래", "춤", "그림", "사진", "전화", "텔레비전"],
    3: ["회사", "일", "직장", "사무실", "회의", "월급", "사장님", "동료", "출근", "퇴근", "휴가", "컴퓨터",
        "책상", "의자", "업무", "경제", "시장", "가격", "돈", "은행", "카드", "영수증", "계약", "서류",
        "보고서", "발표", "준비", "계획", "목표", "성공", "실패"],
    4: ["환경", "오염", "쓰레기", "재활용", "에너지", "자원", "기후", "온난화", "인구", "출산", "고령화",
        "복지", "보험", "세금", "투자", "주식", "부동산", "대출", "이자", "환율", "무역", "수출", "수입",
        "경쟁", "독점", "규제", "정책", "법률", "판결", "변호사", "검사"],
    5: ["철학", "윤리", "도덕", "양심", "정의", "평등", "자유", "민주주의", "독재", "혁명", "이념", "사상",
        "종교", "신념", "미신", "전통", "풍습", "유산", "문명", "제국", "왕조", "귀족", "평민", "노예",
        "해방", "식민", "침략", "저항", "동맹", "조약"],
    6: ["형이상학", "존재론", "인식론", "변증법", "유물론", "관념론", "실증주의", "해석학", "기호학", "담론",
        "패러다임", "알레고리", "은유", "환유", "역설", "아이러니", "카타르시스", "미메시스", "아포리아", "헤게모니"],
}
LEVEL_SEED = {}
for _lv, _ws in _LEVEL_PACKS.items():
    for _w in _ws:
        LEVEL_SEED.setdefault(_w, _lv)
for _key, _lv in (("food", 1), ("family", 1), ("transport", 2), ("work", 3)):
    for _kr, _ru in TOPICS[_key]["words"]:
        LEVEL_SEED.setdefault(_kr, _lv)
for _kr, _ru in DICTATION_POOL:
    LEVEL_SEED.setdefault(_kr, 1)


def clamp_level(v) -> int | None:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if 1 <= n <= 6 else None


async def guess_level(word: str, translation: str) -> int | None:
    w = (word or "").strip()
    if w in LEVEL_SEED:
        return LEVEL_SEED[w]
    prompt = (
        f"Оцени сложность корейского слова '{w}' (перевод: {translation}) по шкале TOPIK 1-6: "
        f"1-2 базовые бытовые слова, 3-4 средние, 5-6 продвинутые/редкие. "
        f"Ответь ОДНИМ числом от 1 до 6, без слов и знаков."
    )
    for extra in ({"reasoning_effort": "low"}, {}):
        try:
            text = await cached_chat(
                [{"role": "user", "content": prompt}],
                cache_parts=(word, "level"),
                temperature=0.1,
                max_tokens=64,
                extra_body=extra,
            )
            m = re.search(r"[1-6]", text)
            if m:
                return int(m.group(0))
        except Exception as e:
            logging.error(f"level guess: {e}")
    return None


async def ensure_level(word_id: int, word: str, translation: str) -> int | None:
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow("SELECT level FROM vocabulary WHERE id=$1", word_id)
    if not row:
        return None
    if row["level"] is not None:
        return row["level"]
    lv = await guess_level(word, translation)
    if lv is not None:
        async with db_pool.acquire() as conn:
            await conn.execute("UPDATE vocabulary SET level=$1 WHERE id=$2", lv, word_id)
    return lv

# ============================================
# ПАКЕТЫ СЛОВ «ПОД КЛЮЧ»
# ============================================
WORD_PACKS = {
    "seoul": {
        "title": "Топ-100 для поездки в Сеул", "emoji": "🧳",
        "desc": "Транспорт, отель, еда, шопинг и emergencies — всё для первой поездки.",
        "words": [
            ("안녕하세요", "здравствуйте", 1), ("감사합니다", "спасибо", 1), ("죄송합니다", "извините", 1),
            ("네", "да", 1), ("아니요", "нет", 1), ("주세요", "дайте, пожалуйста", 1), ("얼마예요", "сколько стоит?", 1),
            ("화장실", "туалет", 1), ("어디", "где", 1), ("역", "станция", 1), ("지하철", "метро", 1), ("버스", "автобус", 1),
            ("택시", "такси", 1), ("공항", "аэропорт", 1), ("비행기", "самолёт", 1), ("표", "билет", 1), ("환승", "пересадка", 2),
            ("출구", "выход", 2), ("입구", "вход", 2), ("길", "улица/дорога", 1), ("지도", "карта", 1), ("호텔", "отель", 1),
            ("방", "комната", 1), ("예약", "бронь", 2), ("체크인", "заселение", 2), ("체크아웃", "выселение", 2),
            ("열쇠", "ключ", 1), ("와이파이", "вайфай", 1), ("물", "вода", 1), ("밥", "рис/еда", 1), ("김치", "кимчи", 1),
            ("불고기", "пульгоги", 2), ("비빔밥", "пибимпаб", 2), ("라면", "рамён", 1), ("치킨", "курица", 1), ("맥주", "пиво", 1),
            ("소주", "соджу", 2), ("커피", "кофе", 1), ("차", "чай", 1), ("맛있어요", "вкусно", 1), ("맵어요", "остро", 1),
            ("안 매워요", "не остро", 2), ("계산서", "счёт", 2), ("카드", "карта", 1), ("현금", "наличные", 1),
            ("영수증", "чек", 2), ("시장", "рынок", 1), ("편의점", "круглосуточный магазин", 1), ("약국", "аптека", 1),
            ("병원", "больница", 1), ("아파요", "болит", 1), ("도와주세요", "помогите", 1), ("경찰", "полиция", 1),
            ("여권", "паспорт", 2), ("가방", "сумка", 1), ("옷", "одежда", 1), ("신발", "обувь", 1), ("사이즈", "размер", 1),
            ("커요", "большой", 1), ("작아요", "маленький", 1), ("비싸요", "дорого", 1), ("싸요", "дёшево", 1),
            ("깎아 주세요", "скиньте цену", 2), ("면세", "дьюти-фри", 2), ("사진", "фото", 1), ("찍어 주세요", "сфотографируйте", 2),
            ("경복궁", "Кёнбоккун", 3), ("명동", "Мёндон", 3), ("홍대", "Хондэ", 3), ("남산타워", "Намсанская башня", 3),
            ("한강", "река Хан", 3), ("궁", "дворец", 2), ("박물관", "музей", 2), ("입장료", "плата за вход", 2),
            ("운영 시간", "часы работы", 2), ("오늘", "сегодня", 1), ("내일", "завтра", 1), ("지금", "сейчас", 1),
            ("몇 시", "который час", 1), ("오전", "до полудня", 2), ("오후", "после полудня", 2), ("날씨", "погода", 1),
            ("비", "дождь", 1), ("우산", "зонт", 1), ("더워요", "жарко", 1), ("추워요", "холодно", 1), ("충전", "зарядка", 2),
            ("보조배터리", "пауэрбанк", 2), ("심카드", "сим-карта", 2), ("번역", "перевод", 2), ("영어", "английский", 1),
            ("러시아어", "русский", 2), ("한국어", "корейский", 1), ("못 알아들었어요", "не понял", 2),
            ("다시 말해 주세요", "повторите пожалуйста", 2), ("천천히", "медленно", 1), ("여기", "здесь", 1),
            ("저기", "там", 1), ("오른쪽", "направо", 1), ("왼쪽", "налево", 1), ("직진", "прямо", 1),
            ("가까워요", "близко", 1), ("멀어요", "далеко", 1),
        ],
    },
    "topik1": {
        "title": "TOPIK I обязательный минимум", "emoji": "🎯",
        "desc": "Базовая лексика 1-2 уровня: люди, дом, еда, время, качества.",
        "words": [
            ("사람", "человек", 1), ("가족", "семья", 1), ("아버지", "отец", 1), ("어머니", "мать", 1),
            ("형제", "братья", 2), ("자매", "сёстры", 2), ("친구", "друг", 1), ("선생님", "учитель", 1),
            ("학생", "студент", 1), ("학교", "школа", 1), ("회사", "компания", 1), ("일", "работа", 1),
            ("공부", "учёба", 1), ("책", "книга", 1), ("연필", "карандаш", 1), ("가방", "сумка", 1),
            ("집", "дом", 1), ("방", "комната", 1), ("문", "дверь", 1), ("창문", "окно", 1), ("의자", "стул", 1),
            ("책상", "стол", 1), ("침대", "кровать", 1), ("음식", "еда", 1), ("밥", "рис", 1), ("국", "суп", 1),
            ("고기", "мясо", 1), ("생선", "рыба", 1), ("야채", "овощи", 1), ("과일", "фрукты", 1), ("사과", "яблоко", 1),
            ("빵", "хлеб", 1), ("우유", "молоко", 1), ("물", "вода", 1), ("시간", "время", 1), ("날", "день", 1),
            ("주", "неделя", 1), ("달", "месяц", 1), ("년", "год", 1), ("아침", "утро", 1), ("점심", "обед", 1),
            ("저녁", "вечер", 1), ("오늘", "сегодня", 1), ("내일", "завтра", 1), ("어제", "вчера", 1),
            ("지금", "сейчас", 1), ("나중", "потом", 2), ("항상", "всегда", 2), ("가끔", "иногда", 2),
            ("자주", "часто", 2), ("많이", "много", 1), ("조금", "немного", 1), ("크다", "большой", 1),
            ("작다", "маленький", 1), ("좋다", "хороший", 1), ("나쁘다", "плохой", 1), ("빠르다", "быстрый", 1),
            ("느리다", "медленный", 1), ("덥다", "жаркий", 1), ("춥다", "холодный", 1),
        ],
    },
    "kdrama": {
        "title": "K-drama словарь", "emoji": "📺",
        "desc": "Любовь, обращения, эмоции и штампы дорам — чтобы смотреть без субтитров-костылей.",
        "words": [
            ("사랑", "любовь", 1), ("사랑해", "люблю тебя", 1), ("보고 싶어", "скучаю по тебе", 2),
            ("첫사랑", "первая любовь", 2), ("고백", "признание", 2), ("키스", "поцелуй", 2), ("결혼", "свадьба", 2),
            ("이별", "расставание", 2), ("헤어지자", "давай расстанемся", 2), ("미안해", "прости", 1),
            ("괜찮아", "ничего/в порядке", 1), ("힘내", "держись", 2), ("화이팅", "борись/удачи", 2),
            ("대박", "вот это да", 2), ("헐", "ого/ничего себе", 2), ("진짜", "правда/серьёзно", 1),
            ("설마", "неужели", 2), ("왜", "почему", 1), ("뭐", "что", 1), ("어떻게", "как", 1),
            ("오빠", "оппа (старший парень)", 2), ("언니", "онни (старшая девушка)", 2), ("누나", "нуна", 2),
            ("형", "хён", 2), ("선배", "сонбэ (старший)", 2), ("후배", "хубэ (младший)", 2),
            ("재벌", "чеболь (богатый наследник)", 3), ("사장님", "директор/босс", 2), ("비서", "секретарь", 2),
            ("계약", "контракт", 2), ("운명", "судьба", 2), ("기억", "память", 2), ("잊어", "забудь", 2),
            ("기다려", "подожди", 2), ("가지 마", "не уходи", 2), ("안 돼", "нельзя", 2), ("빨리", "быстрее", 1),
            ("조심해", "берегись", 2), ("믿어", "верь", 2), ("약속", "обещание", 2),
        ],
    },
}

# ============================================
# 4e. АДАПТИВНЫЙ SRS (SM-2)
# ============================================
EF_MIN, EF_MAX = 1.3, 2.8
INTERVAL_CAP = 365
FAST_MS, MID_MS = 5000, 12000


def compute_quality(kind: str, response_ms=None) -> int:
    """0-5: wrong=1; almost=3/4 по скорости; correct=5/4/3 по скорости."""
    if kind == "wrong":
        return 1
    if kind == "almost":
        return 4 if (response_ms is not None and response_ms <= MID_MS) else 3
    if response_ms is None:
        return 4
    if response_ms <= FAST_MS:
        return 5
    if response_ms <= MID_MS:
        return 4
    return 3

def is_mistake(quality: int) -> bool:
    """Ошибка = качество ответа ниже 3 (wrong). «Почти» (3-4) ошибкой не считаем."""
    return int(quality) < 3

def sm2_next(ef: float, reps: int, interval: int, quality: int) -> tuple[float, int, int]:
    ef = ef or 2.5
    q = max(0, min(5, int(quality)))
    ef = ef + (0.1 - (5 - q) * (0.08 + (5 - q) * 0.02))
    ef = max(EF_MIN, min(EF_MAX, ef))
    if q >= 3:
        reps += 1
        if reps == 1:
            new_interval = 1
        elif reps == 2:
            new_interval = 6
        else:
            new_interval = max(1, round((interval or 1) * ef))
    else:
        reps = 0
        new_interval = 1
    return round(ef, 3), reps, min(new_interval, INTERVAL_CAP)


def levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def match_quality(answer: str, target: str) -> str:
    a = normalize_hangul(answer)
    t = normalize_hangul(target)
    if not a:
        return "wrong"
    if a == t or t in a or a in t:
        return "correct"
    if levenshtein(a, t) <= max(1, len(t) // 4):
        return "almost"
    return "wrong"

# ============================================
# 4f. МИНИ-ДИАЛОГИ (ролевые сцены)
# ============================================
DIALOG_SCENARIOS = {
    "cafe": {
        "title": "В кафе", "emoji": "☕",
        "bot_role": "официант в кафе в Сеуле",
        "user_role": "посетитель, который заказывает еду и напитки",
        "setting": "Небольшое кафе в Сеуле, ученик только что сел за столик.",
        "opening_kr": "안녕하세요! 뭐 드시겠어요?",
        "opening_ru": "🇷🇺 Здравствуйте! Что будете заказывать?",
        "hints": [
            ("커피 주세요", "커피 주세요 — кофе, пожалуйста"),
            ("메뉴판 주세요", "메뉴판 주세요 — меню, пожалуйста"),
            ("계산서 주세요", "계산서 주세요 — счёт, пожалуйста"),
        ],
    },
    "airport": {
        "title": "В аэропорту", "emoji": "✈️",
        "bot_role": "сотрудник стойки регистрации в аэропорту Инчхон",
        "user_role": "пассажир, который регистрируется на рейс",
        "setting": "Стойка регистрации в аэропорту Инчхон, ученик подходит с паспортом.",
        "opening_kr": "안녕하세요! 여권 주세요.",
        "opening_ru": "🇷🇺 Здравствуйте! Паспорт, пожалуйста.",
        "hints": [
            ("여기 있어요", "여기 있어요 — вот он"),
            ("창가 자리 주세요", "창가 자리 주세요 — место у окна, пожалуйста"),
            ("짐이 두 개예요", "짐이 두 개예요 — у меня два места багажа"),
        ],
    },
    "intro": {
        "title": "Знакомство", "emoji": "👋",
        "bot_role": "новый корейский знакомый того же возраста",
        "user_role": "человек, который знакомится и рассказывает о себе",
        "setting": "Языковой обмен в Сеуле, нужно познакомиться и поболтать.",
        "opening_kr": "안녕하세요! 만나서 반가워요. 이름이 뭐예요?",
        "opening_ru": "🇷🇺 Здравствуйте! Приятно познакомиться. Как вас зовут?",
        "hints": [
            ("제 이름은 ...예요", "제 이름은 ...예요 — меня зовут ..."),
            ("러시아에서 왔어요", "러시아에서 왔어요 — я из России"),
            ("한국어를 공부해요", "한국어를 공부해요 — я изучаю корейский"),
        ],
    },
}


def dialog_system_prompt(sc: dict) -> str:
    return (
        "Ты — актёр в ролевой игре для изучающего корейский (уровень новичок). "
        f"Ситуация: {sc['setting']} "
        f"Твоя роль: {sc['bot_role']}. Роль ученика: {sc['user_role']}. "
        "Правила: всегда оставайся в роли; отвечай КОРОТКО (1-2 предложения) на простом корейском; "
        "первая строка ответа — ТОЛЬКО корейский текст; "
        "вторая строка — перевод на русский, начинающийся с '🇷🇺 '; "
        "если ученик ошибся, добавь третью строку с мягким исправлением, начинающуюся с '💡 '; "
        "завершай ход вопросом или репликой, продолжающей сцену; никаких пояснений вне этих строк."
    )


def parse_dialog_reply(raw: str) -> tuple[str, str, str]:
    lines = [line.strip() for line in (raw or "").split("\n") if line.strip()]
    kr = lines[0] if lines else ""
    ru = next((line for line in lines[1:] if line.startswith("🇷🇺")), "")
    corr = next((line for line in lines[1:] if line.startswith("💡")), "")
    return kr, ru, corr


def get_dialog_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="💡 Подсказка"), KeyboardButton(text="🛑 Завершить диалог")]],
        resize_keyboard=True
    )

# ============================================
# 4g. ГРАММАТИЧЕСКИЕ УПРАЖНЕНИЯ (частицы)
# ============================================
PARTICLE_PAIRS = {
    "topic": ("은", "는"),
    "subject": ("이", "가"),
    "object": ("을", "를"),
}
PARTICLE_ROLE_RU = {
    "topic": "тема (о чём говорим)",
    "subject": "подлежащее (кто/что делает)",
    "object": "дополнение (кого/что)",
}
PARTICLE_TEMPLATES = {
    "topic": [
        ("___ 제 친구예요.", "___ мой друг."),
        ("___ 정말 재미있어요.", "___ очень интересное."),
        ("___ 오늘 아주 신선해요.", "___ сегодня очень свежее."),
    ],
    "subject": [
        ("___ 필요해요.", "Нужен/нужна ___."),
        ("___ 여기서 멈춰요.", "___ останавливается здесь."),
        ("___ 맛있게 보여요.", "___ выглядит вкусно."),
    ],
    "object": [
        ("___ 주문할게요.", "Закажу ___."),
        ("___ 좋아해요.", "Люблю ___."),
        ("___ 매일 마셔요.", "Пью ___ каждый день."),
    ],
}
PARTICLE_SEED_NOUNS = [
    ("학생", "студент"), ("선생님", "учитель"), ("커피", "кофе"), ("물", "вода"),
    ("빵", "хлеб"), ("사과", "яблоко"), ("책", "книга"), ("영화", "фильм"),
    ("친구", "друг"), ("가족", "семья"), ("학교", "школа"), ("회사", "компания"),
    ("우유", "молоко"), ("차", "чай"), ("집", "дом"), ("사람", "человек"),
]

# ============================================
# 4h. АУДИРОВАНИЕ (listening)
# ============================================
LISTENING_QUESTIONS = 6
LISTENING_PHRASES = [
    ("안녕하세요", "Здравствуйте"),
    ("감사합니다", "Спасибо"),
    ("죄송합니다", "Извините"),
    ("괜찮아요", "Всё в порядке"),
    ("물 주세요", "Дайте воды, пожалуйста"),
    ("커피 주세요", "Кофе, пожалуйста"),
    ("얼마예요?", "Сколько стоит?"),
    ("이름이 뭐예요?", "Как вас зовут?"),
    ("만나서 반가워요", "Приятно познакомиться"),
    ("오늘 날씨가 좋아요", "Сегодня хорошая погода"),
    ("지금 몇 시예요?", "Который сейчас час?"),
    ("저는 학생이에요", "Я студент"),
    ("한국어를 공부해요", "Я изучаю корейский"),
    ("러시아에서 왔어요", "Я из России"),
    ("배가 고파요", "Я голоден"),
    ("집에 가고 싶어요", "Хочу пойти домой"),
    ("친구를 기다려요", "Жду друга"),
    ("책을 읽어요", "Читаю книгу"),
    ("음악을 들어요", "Слушаю музыку"),
    ("영화를 봐요", "Смотрю фильм"),
    ("물을 마셔요", "Пью воду"),
    ("밥을 먹어요", "Ем"),
    ("학교에 가요", "Иду в школу"),
    ("회사에서 일해요", "Работаю в компании"),
    ("주말에 쉬어요", "Отдыхаю на выходных"),
]


def make_listening_options(target_ru: str, candidates: list[str]) -> tuple[list[str], int]:
    pool = [c for c in candidates if c and c != target_ru]
    uniq = list(dict.fromkeys(pool))
    random.shuffle(uniq)
    distractors = uniq[:3]
    filler = ["Да", "Нет", "Не знаю"]
    i = 0
    while len(distractors) < 3 and i < len(filler):
        if filler[i] != target_ru and filler[i] not in distractors:
            distractors.append(filler[i])
        i += 1
    options = distractors + [target_ru]
    random.shuffle(options)
    return options, options.index(target_ru)


async def build_listening_question(user_id: int) -> dict:
    async with db_pool.acquire() as conn:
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


def get_listening_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="🛑 Завершить аудирование")]],
        resize_keyboard=True
    )

def word_has_final(word: str) -> bool:
    clean = normalize_hangul(word)
    ch = clean[-1:] if clean else ""
    if not ch:
        return False
    code = ord(ch)
    if code < 0xAC00 or code > 0xD7A3:
        return False
    return (code - 0xAC00) % 28 != 0


def particle_correct_form(word: str, role: str) -> str:
    pair = PARTICLE_PAIRS[role]
    return pair[0] if word_has_final(word) else pair[1]


def particle_explanation(word: str, role: str, chosen: str | None = None) -> str:
    pair = PARTICLE_PAIRS[role]
    ending = "согласный (пакчим)" if word_has_final(word) else "гласный"
    base = (
        f"Слово «{word}» заканчивается на {ending}, а в роли «{PARTICLE_ROLE_RU[role]}» "
        f"пара {pair[0]}/{pair[1]} даёт форму «{particle_correct_form(word, role)}» "
        f"({pair[0]} после согласных, {pair[1]} после гласных)."
    )
    if chosen and chosen != particle_correct_form(word, role):
        base += (
            f" Форма «{chosen}» ставится после {'согласных' if chosen in ('은', '이', '을') else 'гласных'}, "
            f"поэтому здесь она не подходит."
        )
    return base


def build_particle_item(noun: str, translation: str) -> dict:
    role = random.choice(list(PARTICLE_PAIRS.keys()))
    suffix_kr, suffix_ru = random.choice(PARTICLE_TEMPLATES[role])
    correct = particle_correct_form(noun, role)
    pair = PARTICLE_PAIRS[role]
    wrong_same = pair[1] if correct == pair[0] else pair[0]
    other_role = random.choice([r for r in PARTICLE_PAIRS if r != role])
    wrong_other = particle_correct_form(noun, other_role)
    options = list(dict.fromkeys([correct, wrong_same, wrong_other]))
    random.shuffle(options)
    return {
        "noun": noun,
        "translation": translation,
        "role": role,
        "role_ru": PARTICLE_ROLE_RU[role],
        "sentence_kr": noun + "___" + suffix_kr,
        "sentence_ru": suffix_ru,
        "options": options,
        "correct": correct,
        "explanation": particle_explanation(noun, role),
    }


async def particle_quiz_items(user_id: int, count: int = 8) -> list[dict]:
    async with db_pool.acquire() as conn:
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
async def grammar_particles(user_id: int = Depends(require_user), count: int = Query(8)):
    return await particle_quiz_items(user_id, max(1, min(20, count)))

# ============================================
# 4i. ОМОНИМЫ И МНОГОЗНАЧНЫЕ СЛОВА
# ============================================
HOMONYMS = {
    "눈": [{"ru": "снег", "ctx": "осадки"}, {"ru": "глаз", "ctx": "часть тела"}],
    "배": [{"ru": "живот", "ctx": "часть тела"}, {"ru": "груша", "ctx": "фрукт"}, {"ru": "корабль", "ctx": "транспорт"}],
    "차": [{"ru": "чай", "ctx": "напиток"}, {"ru": "машина", "ctx": "транспорт"}],
    "말": [{"ru": "слово/речь", "ctx": "язык"}, {"ru": "лошадь", "ctx": "животное"}, {"ru": "конец", "ctx": "время"}],
    "다리": [{"ru": "нога", "ctx": "часть тела"}, {"ru": "мост", "ctx": "сооружение"}],
    "밤": [{"ru": "ночь", "ctx": "время суток"}, {"ru": "каштан", "ctx": "еда"}],
    "사과": [{"ru": "яблоко", "ctx": "фрукт"}, {"ru": "извинение", "ctx": "поступок"}],
    "머리": [{"ru": "голова", "ctx": "часть тела"}, {"ru": "волосы", "ctx": "причёска"}],
    "약": [{"ru": "лекарство", "ctx": "медицина"}, {"ru": "примерно/около", "ctx": "число"}],
    "일": [{"ru": "работа/дело", "ctx": "занятие"}, {"ru": "один (1)", "ctx": "число"}],
    "쓰다": [{"ru": "писать", "ctx": "действие"}, {"ru": "использовать", "ctx": "действие"},
            {"ru": "горький", "ctx": "вкус"}, {"ru": "надевать (головной убор)", "ctx": "одежда"}],
    "들다": [{"ru": "держать/поднимать", "ctx": "действие"}, {"ru": "входить", "ctx": "движение"},
            {"ru": "стоить (о деньгах)", "ctx": "цена"}],
}


def needs_sense_clarification(word: str, text: str) -> bool:
    """Слово многозначное и пользователь ещё не указал перевод кириллицей."""
    return bool(word) and word in HOMONYMS and not re.search(r"[а-яё]", (text or "").lower())


def parse_senses(value) -> list[dict]:
    if not value:
        return []
    try:
        data = json.loads(value) if isinstance(value, str) else value
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    return [
        {"ru": str(i["ru"]), "ctx": str(i.get("ctx") or "")}
        for i in data if isinstance(i, dict) and i.get("ru")
    ]


async def save_sense_word(message, user_id: int, word: str, sense: dict, senses: list):
    topic = guess_topic(word, sense["ru"])
    seed_level = LEVEL_SEED.get(word)
    wid = await save_word(user_id, word, sense["ru"], topic, seed_level)
    if wid:
        async with db_pool.acquire() as conn:
            await conn.execute(
                "UPDATE vocabulary SET senses=$1 WHERE id=$2",
                json.dumps(senses, ensure_ascii=False), wid
            )
        asyncio.create_task(ensure_examples(wid, word, sense["ru"]))
        asyncio.create_task(ensure_relations(wid, word, sense["ru"]))
        if seed_level is None:
            asyncio.create_task(ensure_level(wid, word, sense["ru"]))
    lines = [f"✅ Сохранено: <b>{word}</b> — {sense['ru']} ({sense['ctx']})"]
    if topic:
        lines.append(f"🏷 Тема: {TOPICS[topic]['emoji']} {TOPICS[topic]['label']}")
    others = ", ".join(s["ru"] for s in senses if s["ru"] != sense["ru"])
    if others:
        lines.append(f"🔀 Другие значения: {others}")
    await message.answer("\n".join(lines), parse_mode="HTML")
    try:
        path = await generate_voice(word)
        await message.answer_voice(voice=FSInputFile(path))
        os.remove(path)
    except Exception as e:
        logging.error(f"sense voice: {e}")

# ============================================
# 4j. СЛОВО ДНЯ
# ============================================
WORD_OF_DAY_POOL = [
    ("정", "привязанность/душевная связь"),
    ("눈치", "социальная интуиция, умение читать атмосферу"),
    ("한", "хан: глубокая печаль и стойкость"),
    ("멋", "стиль, шарм"),
    ("흥", "радость, азарт"),
    ("수고", "усилие, труд (수고했어요)"),
    ("파이팅", "поддержка, «давай!»"),
    ("온돌", "ондоль: традиционный тёплый пол"),
    ("막걸리", "макколли: рисовое вино"),
    ("김장", "кимджан: заготовка кимчи на зиму"),
    ("추석", "чхусок: праздник урожая"),
    ("설날", "соллаль: лунный Новый год"),
    ("한류", "халлю: корейская волна"),
    ("선배", "сонбэ: старший по опыту"),
    ("후배", "хубэ: младший по опыту"),
    ("정들다", "привязаться душой"),
    ("마음", "сердце, душа"),
    ("정성", "искренность, усердие"),
    ("배려", "забота, внимание к другим"),
]


def parse_wordday_payload(text: str) -> dict:
    empty = {"etymology": "", "culture": "", "example_kr": "", "example_ru": ""}
    if not text:
        return empty
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    m = re.search(r"\{.*\}", t, re.S)
    if not m:
        return empty
    try:
        data = json.loads(m.group(0))
    except Exception:
        return empty
    if not isinstance(data, dict):
        return empty
    return {k: str(data.get(k) or "")[:600] for k in empty}


async def generate_wordday(word: str, translation: str) -> dict:
    prompt = (
        f"Корейское слово: {word} (перевод: {translation}). "
        f"Дай для русскоязычного новичка: "
        f"1) этимологию/происхождение и буквальный смысл (2-3 предложения); "
        f"2) культурный контекст: как и когда корейцы используют слово, нюансы (2-3 предложения); "
        f"3) один короткий пример предложения на корейском с русским переводом. "
        f'Верни ТОЛЬКО JSON {{"etymology": "...", "culture": "...", "example_kr": "...", "example_ru": "..."}} '
        f"без пояснений и без markdown."
    )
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
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM word_of_day WHERE user_id=$1 AND day=$2", user_id, day
        )
    if row:
        return dict(row)
    async with db_pool.acquire() as conn:
        known = await conn.fetch("SELECT word FROM vocabulary WHERE user_id=$1", user_id)
    known_set = {r["word"] for r in known}
    candidates = [p for p in WORD_OF_DAY_POOL if p[0] not in known_set] or WORD_OF_DAY_POOL
    word, translation = random.choice(candidates)
    gen = await generate_wordday(word, translation)
    async with db_pool.acquire() as conn:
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


async def save_word(user_id: int, word: str, translation: str, topic: str | None = None,
                    level: int | None = None) -> int | None:
    """Сохраняет слово (upsert) и возвращает его id."""
    next_review = datetime.now() + timedelta(days=1)
    async with db_pool.acquire() as conn:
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
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, word, translation, interval FROM vocabulary WHERE user_id = $1 AND next_review <= $2",
            user_id, now
        )
        return [(r["id"], r["word"], r["translation"], r["interval"]) for r in rows]


async def update_srs(user_id: int, word_id: int, quality: int):
    """SM-2 + счётчик ошибок."""
    async with db_pool.acquire() as conn:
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


# ============================================
# 6. ГЕНЕРАЦИЯ ГОЛОСА
# ============================================
async def generate_voice(text: str) -> str:
    """Генерирует аудиофайл через edge_tts."""
    voice = "ko-KR-SunHiNeural"
    filename = f"voice_{uuid.uuid4().hex}.mp3"
    communicate = edge_tts.Communicate(text, voice, rate="-20%")
    await communicate.save(filename)
    TTS_GENERATED.inc()
    return filename

# --- Примеры предложений ---
_examples_sem = asyncio.Semaphore(2)


def parse_examples_payload(text: str) -> list[dict]:
    """Достаёт JSON-массив примеров из ответа LLM (терпит markdown-обёртки и мусор)."""
    if not text:
        return []
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    m = re.search(r"\[.*\]", t, re.S)
    if not m:
        return []
    try:
        data = json.loads(m.group(0))
    except Exception:
        return []
    out = []
    if isinstance(data, list):
        for item in data[:3]:
            if not isinstance(item, dict):
                continue
            kr = str(item.get("kr") or "").strip()
            ru = str(item.get("ru") or "").strip()
            if kr and ru and HANGUL_RE.search(kr):
                out.append({"kr": kr[:200], "ru": ru[:200]})
    return out


async def generate_examples(word: str, translation: str) -> list[dict]:
    prompt = (
        f"Корейское слово: {word} (перевод: {translation}). "
        f"Придумай 2-3 простых примера предложения с этим словом для новичка. "
        f'Верни ТОЛЬКО JSON-массив вида [{{"kr": "...", "ru": "..."}}] '
        f"без пояснений и без markdown."
    )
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


async def ensure_examples(word_id: int, word: str, translation: str) -> list[dict]:
    """Возвращает примеры слова; если их нет — генерирует и сохраняет (идемпотентно)."""
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT kr, ru FROM examples WHERE word_id=$1 ORDER BY id", word_id
        )
    if rows:
        return [{"kr": r["kr"], "ru": r["ru"]} for r in rows]
    async with _examples_sem:
        async with db_pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT kr, ru FROM examples WHERE word_id=$1 ORDER BY id", word_id
            )
        if rows:
            return [{"kr": r["kr"], "ru": r["ru"]} for r in rows]
        items = await generate_examples(word, translation)
        if items:
            async with db_pool.acquire() as conn:
                await conn.executemany(
                    "INSERT INTO examples (word_id, kr, ru) VALUES ($1,$2,$3) "
                    "ON CONFLICT (word_id, kr) DO NOTHING",
                    [(word_id, i["kr"], i["ru"]) for i in items]
                )
        return items

# --- Синонимы и антонимы ---
_relations_sem = asyncio.Semaphore(2)

def parse_senses_safe(value) -> list[dict]:
    return parse_senses(value)

def parse_relations(value) -> list[dict]:
    """Принимает JSON-список, legacy 'kr, kr', список dict/строк/'kr — ru'. Возвращает [{kr, ru}]."""
    if value is None:
        return []
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return []
        if s.startswith("["):
            try:
                value = json.loads(s)
            except Exception:
                value = re.split(r"[,;\n]+", s)
        else:
            value = re.split(r"[,;\n]+", s)
    if not isinstance(value, list | tuple):
        return []
    out, seen = [], set()
    for item in value:
        if isinstance(item, dict):
            kr = str(
                item.get("kr") or item.get("korean") or item.get("word") or item.get("term") or ""
            ).strip()
            ru = str(
                item.get("ru") or item.get("russian") or item.get("translation") or item.get("meaning") or ""
            ).strip()
        else:
            text = str(item or "").strip()
            if not text:
                continue
            parts = re.split(r"\s*(?:—|–|-|:|=)\s*", text, maxsplit=1)
            kr = parts[0].strip()
            ru = parts[1].strip() if len(parts) > 1 else ""
        if not kr or not HANGUL_RE.search(kr):
            continue
        kr, ru = kr[:60], ru[:80]
        if kr in seen:
            continue
        seen.add(kr)
        out.append({"kr": kr, "ru": ru})
    return out[:6]


def parse_word_list(value) -> list[str]:
    return [i["kr"] for i in parse_relations(value)]


def format_relations(items) -> str:
    return json.dumps(items or [], ensure_ascii=False)


def format_word_list(lst) -> str:
    return ", ".join(lst or [])


def relations_to_text(items) -> str:
    return ", ".join(i["kr"] + (" — " + i["ru"] if i["ru"] else "") for i in (items or []))


def parse_relations_payload(text: str) -> dict | None:
    """None = ответ нечитаем (не кэшируем как «нет»); dict = валидный JSON, даже с пустыми массивами."""
    if not text:
        return None
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    m = re.search(r"\{.*\}", t, re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    if "synonyms" not in data and "antonyms" not in data:
        for v in data.values():
            if isinstance(v, dict) and ("synonyms" in v or "antonyms" in v):
                data = v
                break
    return {
        "synonyms": parse_relations(data.get("synonyms")),
        "antonyms": parse_relations(data.get("antonyms")),
    }


async def resolve_relation_translations(user_id: int, items: list[dict]) -> list[dict]:
    """Подставляет русские переводы: свой словарь → встроенные пакеты → один batch-запрос к LLM."""
    missing = [i["kr"] for i in items if not i["ru"]]
    if not missing:
        return items
    lookup = {}
    async with db_pool.acquire() as conn:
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
            m = re.search(r"\{.*\}", raw, re.S)
            if m:
                mapping = json.loads(m.group(0))
                for i in items:
                    if not i["ru"] and isinstance(mapping.get(i["kr"]), str):
                        i["ru"] = mapping[i["kr"]][:80]
        except Exception as e:
            logging.error(f"relation translation: {e}")
    return items


async def generate_relations(word: str, translation: str) -> dict | None:
    prompt = (
        f"Корейское слово: {word} (перевод: {translation}). "
        f"Подбери для начинающего ученика:\n"
        f"1) до 3 синонимов или близких по смыслу слов "
        f"(для огонь/불 это 화염 — пламя, 불꽃 — огонёк);\n"
        f"2) до 3 антонимов или противоположностей, включая смысловые пары "
        f"(для огонь/불 противоположность 물 — вода; для 크다 — 작다).\n"
        f"Каждое слово — хангылем с коротким русским переводом. "
        f'Верни ТОЛЬКО JSON: {{"synonyms": [{{"kr": "...", "ru": "..."}}], '
        f'"antonyms": [{{"kr": "...", "ru": "..."}}]}}. '
        f"Не оставляй массив пустым, если есть хотя бы одно близкое слово или противоположность. "
        f"Без пояснений и без markdown."
    )
    fallback = None
    for extra in ({"reasoning_effort": "low"}, {}):
        try:
            raw = await cached_chat(
                [{"role": "user", "content": prompt}],
                cache_parts=(word, "relations"),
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


async def ensure_relations(word_id: int, word: str, translation: str, force: bool = False) -> dict:
    async with db_pool.acquire() as conn:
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
            async with db_pool.acquire() as conn:
                await conn.execute(
                    "UPDATE vocabulary SET synonyms=$1, antonyms=$2 WHERE id=$3",
                    format_relations(syn), format_relations(ant), word_id
                )
        return {"synonyms": syn, "antonyms": ant, "status": "ok" if (syn or ant) else "empty"}
    async with _relations_sem:
        if not force:
            async with db_pool.acquire() as conn:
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
        async with db_pool.acquire() as conn:
            await conn.execute(
                "UPDATE vocabulary SET synonyms=$1, antonyms=$2 WHERE id=$3",
                format_relations(syn), format_relations(ant), word_id
            )
        return {"synonyms": syn, "antonyms": ant, "status": "ok" if (syn or ant) else "empty"}

@api.post("/api/vocabulary/level")
async def set_word_level(data: dict, user_id: int = Depends(require_user)):
    word_id = data.get("word_id")
    if not word_id:
        raise HTTPException(status_code=400, detail="missing word_id")
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT word, translation FROM vocabulary WHERE id=$1 AND user_id=$2", word_id, user_id
        )
    if not row:
        raise HTTPException(status_code=404, detail="word not found")
    if data.get("auto"):
        async with db_pool.acquire() as conn:
            await conn.execute("UPDATE vocabulary SET level=NULL WHERE id=$1", word_id)
        lv = await ensure_level(word_id, row["word"], row["translation"])
    else:
        lv = clamp_level(data.get("level"))
        async with db_pool.acquire() as conn:
            await conn.execute(
                "UPDATE vocabulary SET level=$1 WHERE id=$2 AND user_id=$3", lv, word_id, user_id
            )
    return {"level": lv}

@api.post("/api/vocabulary/fav")
async def set_word_fav(data: dict, user_id: int = Depends(require_user)):
    word_id = data.get("word_id")
    if not word_id:
        raise HTTPException(status_code=400, detail="missing word_id")
    fav = bool(data.get("fav"))
    async with db_pool.acquire() as conn:
        res = await conn.execute(
            "UPDATE vocabulary SET fav=$1 WHERE id=$2 AND user_id=$3", fav, word_id, user_id
        )
    if res == "UPDATE 0":
        raise HTTPException(status_code=404, detail="word not found")
    return {"fav": fav}

@api.post("/api/levels/backfill")
async def backfill_levels(user_id: int = Depends(require_user)):
    """Присваивает уровни всем словам пользователя без уровня (seed → LLM)."""
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, word, translation FROM vocabulary WHERE user_id=$1 AND level IS NULL",
            user_id
        )
    assigned = 0
    sem = asyncio.Semaphore(3)

    async def one(r):
        nonlocal assigned
        async with sem:
            lv = await guess_level(r["word"], r["translation"])
        if lv is not None:
            async with db_pool.acquire() as conn:
                await conn.execute("UPDATE vocabulary SET level=$1 WHERE id=$2", lv, r["id"])
            assigned += 1

    await asyncio.gather(*(one(r) for r in rows))
    return {"assigned": assigned, "remaining": len(rows) - assigned}

@api.get("/api/relations")
async def get_relations(
    word_id: int = Query(...),
    user_id: int = Depends(require_user),
    force: bool = Query(False),
):
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, word, translation FROM vocabulary WHERE id=$1 AND user_id=$2", word_id, user_id
        )
    if not row:
        raise HTTPException(status_code=404, detail="word not found")
    return await ensure_relations(row["id"], row["word"], row["translation"], force=force)


@api.post("/api/vocabulary/relations")
async def set_relations(data: dict, user_id: int = Depends(require_user)):
    word_id = data.get("word_id")
    if not word_id:
        raise HTTPException(status_code=400, detail="missing word_id")
    syn = await resolve_relation_translations(user_id, parse_relations(data.get("synonyms")))
    ant = await resolve_relation_translations(user_id, parse_relations(data.get("antonyms")))
    async with db_pool.acquire() as conn:
        res = await conn.execute(
            "UPDATE vocabulary SET synonyms=$1, antonyms=$2 WHERE id=$3 AND user_id=$4",
            format_relations(syn), format_relations(ant), word_id, user_id
        )
    if res == "UPDATE 0":
        raise HTTPException(status_code=404, detail="word not found")
    return {"synonyms": syn, "antonyms": ant}

@api.get("/api/examples")
async def get_examples(word_id: int = Query(...), user_id: int = Depends(require_user)):
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, word, translation FROM vocabulary WHERE id=$1 AND user_id=$2",
            word_id, user_id
        )
    if not row:
        raise HTTPException(status_code=404, detail="word not found")
    return await ensure_examples(row["id"], row["word"], row["translation"])

# ============================================
# КЭШ LLM-ОТВЕТОВ (одинаковые запросы не тратят токены)
# ============================================
LLM_CACHE_TTL_DAYS = 30
LLM_CACHE_MAX_ROWS = 2000


def llm_cache_key(*parts) -> str:
    norm = " ".join(" ".join(str(p).split()).lower() for p in parts)
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


async def llm_cache_get(key: str):
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT response FROM llm_cache WHERE key=$1 AND created_at >= now() - make_interval(days => $2)",
            key, LLM_CACHE_TTL_DAYS)
        if row:
            await conn.execute("UPDATE llm_cache SET hits = hits + 1 WHERE key=$1", key)
            return row["response"]
    return None


async def llm_cache_set(key: str, response: str):
    async with db_pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO llm_cache (key, response) VALUES ($1,$2)
               ON CONFLICT (key) DO UPDATE SET response=EXCLUDED.response, created_at=now()""",
            key, response)
        await conn.execute(
            "DELETE FROM llm_cache WHERE key NOT IN (SELECT key FROM llm_cache ORDER BY created_at DESC LIMIT $1)",
            LLM_CACHE_MAX_ROWS)


async def cached_chat(messages, cache_parts=None, **kwargs):
    """Обёртка над Groq: при попадании в кэш возвращает ответ без запроса к API."""
    key = llm_cache_key(*cache_parts) if cache_parts is not None else None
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

            response_text = await cached_chat(
                messages,
                cache_parts=(prompt_text, "translate" if is_translation else "chat"),
                temperature=0.6,
                max_tokens=800,
                presence_penalty=0.3,
                frequency_penalty=0.3,
            )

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
            wid = await save_word(user_id, korean, translation[:100], topic, seed_level)
            await push_context_word(user_id, korean, translation)
            if wid:
                asyncio.create_task(ensure_examples(wid, korean, translation[:100]))
                asyncio.create_task(ensure_relations(wid, korean, translation[:100]))
                if seed_level is None:
                    asyncio.create_task(ensure_level(wid, korean, translation[:100]))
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
            await message.answer(cleaned, reply_markup=kb)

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
    waiting_for_dialog = State()
    waiting_for_particle = State()
    waiting_for_listening = State()
    waiting_for_sense = State()
    waiting_for_mistakes_review = State()
    waiting_for_circle_code = State()
    waiting_for_exam_answer = State()


# ============================================
# 9. КЛАВИАТУРА
# ============================================
def get_main_keyboard():
    rows = [
        [KeyboardButton(text="📖 Перевод слова"), KeyboardButton(text="🗣 Объясни грамматику")],
        [KeyboardButton(text="💬 Диалоги"), KeyboardButton(text="🎲 Случайное слово")],
        [KeyboardButton(text="📚 Мои слова"), KeyboardButton(text="🔄 Повторить слова")],
        [KeyboardButton(text="✍️ Диктант"), KeyboardButton(text="🔔 Напоминания")],
        [KeyboardButton(text="🗂 Темы"), KeyboardButton(text="🎧 Аудио-повторы")],
        [KeyboardButton(text="📝 Частицы"), KeyboardButton(text="👂 Аудирование")],
        [KeyboardButton(text="📕 Ошибки"), KeyboardButton(text="🌅 Слово дня")],
        [KeyboardButton(text="🏅 Рейтинг")], [KeyboardButton(text="📊 Отчёт")],
        [KeyboardButton(text="🎓 Экзамен")],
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

# ============================================
# КОНТЕКСТНЫЙ ПЕРЕВОД (последние 5 слов, «а как будет второе?»)
# ============================================
ORDINAL_WORDS = {
    "первое": 1, "первая": 1, "первый": 1, "первую": 1,
    "второе": 2, "вторая": 2, "второй": 2, "вторую": 2,
    "третье": 3, "третья": 3, "третий": 3, "третью": 3,
    "четвертое": 4, "четвёртое": 4, "четвертая": 4, "четвёртая": 4, "четвертый": 4, "четвёртый": 4,
    "пятое": 5, "пятая": 5, "пятый": 5, "пятую": 5,
    "последнее": -1, "последняя": -1, "последний": -1,
    "предпоследнее": -2, "предпоследняя": -2, "предпоследний": -2,
}
CONTEXT_CUES = ("как будет", "слово", "повтори", "напомни", "ещё раз", "еще раз", "напиши", "скажи", "переведи")
CONTEXT_DIGITS = "1️⃣2️⃣3️⃣4️⃣5️⃣"


def ordinal_of_token(tok: str):
    tok = (tok or "").strip("?!.,;: ")
    if tok in ORDINAL_WORDS:
        return ORDINAL_WORDS[tok]
    if tok.startswith("№") and tok[1:].isdigit():
        return int(tok[1:])
    m = re.fullmatch(r"(\d)-?(?:е|я|й|ое|ая|ый|ую)", tok)
    if m:
        return int(m.group(1))
    return None


def match_context(text: str):
    tokens = (text or "").lower().strip().strip("?!.,;:").split()
    if not tokens:
        return None
    ords = [ordinal_of_token(t) for t in tokens]
    found = [o for o in ords if o is not None]
    if not found:
        return None
    if len(tokens) == 1:
        return found[0]
    if ords[-1] is not None:
        return ords[-1]
    if any(c in " ".join(tokens) for c in CONTEXT_CUES):
        return found[0]
    return None


async def push_context_word(user_id: int, word: str, translation: str):
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO context_words (user_id, word, translation) VALUES ($1,$2,$3)",
            user_id, word, translation)
        await conn.execute(
            "DELETE FROM context_words WHERE user_id=$1 AND id NOT IN ("
            "SELECT id FROM context_words WHERE user_id=$1 ORDER BY created_at DESC, id DESC LIMIT 5)",
            user_id)


async def get_context_words(user_id: int) -> list[dict]:
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT word, translation FROM context_words WHERE user_id=$1 ORDER BY created_at ASC, id ASC",
            user_id)
    return [dict(r) for r in rows]


# ============================================
# РЕЖИМ «ЭКЗАМЕН» (20 слов, балл, сертификат)
# ============================================
EXAM_SIZE = 20
EXAM_MIN_LEARNED = 10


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


def _cert_font(size: int, bold: bool = False):
    from PIL import ImageFont
    paths = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf" if bold else "/System/Library/Fonts/Supplemental/Arial.ttf",
        "C:/Windows/Fonts/arialbd.ttf" if bold else "C:/Windows/Fonts/arial.ttf",
    ]
    for p in paths:
        try:
            return ImageFont.truetype(p, size)
        except Exception:
            continue
    return ImageFont.load_default()


def render_certificate_png(name, score, total, percent, grade, date_str, learned, streak) -> str:
    from PIL import Image, ImageDraw
    W, H = 1200, 850
    BG, GOLD, JADE, VERM, TEXT, HINT = (13, 18, 32), (245, 196, 81), (79, 209, 165), (232, 84, 75), (244, 237, 224), (147, 160, 192)
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.rectangle([30, 30, W - 30, H - 30], outline=GOLD, width=6)
    d.rectangle([48, 48, W - 48, H - 48], outline=JADE, width=2)

    def center(y, text, font, fill):
        w = d.textlength(text, font=font)
        d.text(((W - w) / 2, y), text, font=font, fill=fill)

    center(80, "SUNDAY · КОРЕЙСКИЙ ЯЗЫК", _cert_font(26, True), GOLD)
    center(130, "СЕРТИФИКАТ", _cert_font(72, True), TEXT)
    center(215, "о прохождении итогового экзамена", _cert_font(28), HINT)
    center(290, f"Выдан: {name}", _cert_font(40, True), TEXT)
    center(360, f"{score:g} / {total}", _cert_font(96, True), GOLD)
    center(480, f"{percent}%  ·  {grade}", _cert_font(44, True), JADE)
    center(560, f"Выучено слов: {learned}   ·   Стрик: {streak} дн.", _cert_font(30), HINT)
    center(615, date_str, _cert_font(28), HINT)
    cx, cy, r = W - 190, H - 190, 92
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=VERM, width=6)
    d.ellipse([cx - r + 14, cy - r + 14, cx + r - 14, cy + r - 14], outline=VERM, width=2)
    pw = d.textlength(f"{percent}%", font=_cert_font(44, True))
    d.text((cx - pw / 2, cy - 30), f"{percent}%", font=_cert_font(44, True), fill=GOLD)
    sw = d.textlength("EXAM", font=_cert_font(22, True))
    d.text((cx - sw / 2, cy + 22), "EXAM", font=_cert_font(22, True), fill=VERM)
    center(H - 90, "@sunday_vsd_bot", _cert_font(22), HINT)
    path = tempfile.NamedTemporaryFile(delete=False, suffix=".png").name
    img.save(path, "PNG")
    return path


async def send_exam_question(message: types.Message, pool: list, idx: int):
    it = pool[idx]
    await message.answer(
        f"🎓 Вопрос {idx + 1}/{len(pool)}: <b>{it['word']}</b>\nПереведи на русский.",
        parse_mode="HTML"
    )


async def start_exam(message: types.Message, state: FSMContext):
    await state.clear()
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT word, translation FROM vocabulary WHERE user_id=$1 AND interval>=4 ORDER BY random() LIMIT $2",
            message.from_user.id, EXAM_SIZE)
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
async def exam_command(message: types.Message, state: FSMContext):
    await start_exam(message, state)


@dp.message(lambda msg: msg.text == "🎓 Экзамен")
async def exam_button(message: types.Message, state: FSMContext):
    await start_exam(message, state)


@dp.message(StateFilter(BotStates.waiting_for_exam_answer), F.text)
async def exam_answer_handler(message: types.Message, state: FSMContext):
    text = (message.text or "").strip()
    if text in MENU_LABELS:
        await state.clear()
        await message.answer("🎓 Экзамен прерван.", reply_markup=get_main_keyboard())
        return
    data = await state.get_data()
    pool = data.get("pool") or []
    idx = data.get("idx", 0)
    if not pool or idx >= len(pool):
        await state.clear()
        await message.answer("Экзамен уже завершён.", reply_markup=get_main_keyboard())
        return
    it = pool[idx]
    kind = match_quality(text, it["translation"])
    score = data.get("score", 0.0)
    correct, almost, wrong = data.get("correct", 0), data.get("almost", 0), data.get("wrong", 0)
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
    uid = message.from_user.id
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO exam_results (user_id, score, total, percent) VALUES ($1,$2,$3,$4)",
            uid, score, total, percent)
        name = await conn.fetchval("SELECT display_name FROM user_settings WHERE user_id=$1", uid)
        learned = await conn.fetchval("SELECT COUNT(*) FROM vocabulary WHERE user_id=$1 AND interval>=4", uid)
        streak = await _active_streak(conn, uid)
    name = name or message.from_user.first_name or "Ученик"
    date_str = datetime.now(UTC).strftime("%d.%m.%Y")
    await message.answer(
        f"🎓 <b>Экзамен завершён!</b>\n"
        f"Балл: <b>{score:g} / {total}</b> ({percent}%)\n"
        f"✅ {correct} · 🤔 {almost} · ❌ {wrong}\n"
        f"Оценка: <b>{grade}</b>",
        parse_mode="HTML"
    )
    try:
        path = render_certificate_png(name, score, total, percent, grade, date_str, learned or 0, streak)
        await message.answer_photo(photo=FSInputFile(path), caption=f"🎓 Сертификат Sunday · {percent}% · {date_str}")
        os.remove(path)
    except Exception as e:
        logging.error(f"certificate: {e}")
    await bump_activity(uid)
    await message.answer("Главное меню.", reply_markup=get_main_keyboard())

# ============================================
# ГРУППОВОЙ РЕЖИМ (викторина в общем чате)
# ============================================
GROUP_QUIZ = {}


def group_pool(count: int = 10):
    seen, out = set(), []
    for meta in TOPICS.values():
        for kr, ru in meta["words"]:
            if kr not in seen:
                seen.add(kr)
                out.append({"word": kr, "translation": ru})
    random.shuffle(out)
    return out[:count]


def group_leaderboard_lines(scores: dict) -> list:
    items = sorted(scores.items(), key=lambda kv: kv[1]["pts"], reverse=True)
    medals = ["🥇", "🥈", "🥉"]
    return [
        f"{medals[i] if i < 3 else f'{i + 1}.'} {s['name']} — {s['pts']:g}"
        for i, (_, s) in enumerate(items)
    ]


async def send_group_question(message: types.Message, cid: int):
    g = GROUP_QUIZ[cid]
    it = g["pool"][g["idx"]]
    sent = await message.answer(
        f"❓ {g['idx'] + 1}/{len(g['pool'])}: <b>{it['word']}</b>\n<i>отвечайте текстом в чат</i>",
        parse_mode="HTML"
    )
    g["question_msg"] = sent.message_id
    try:
        path = await generate_voice(it["word"])
        await message.answer_voice(voice=FSInputFile(path))
        os.remove(path)
    except Exception as e:
        logging.error(f"group voice: {e}")


async def finish_group_quiz(message: types.Message, cid: int):
    g = GROUP_QUIZ.pop(cid, None)
    if not g:
        return
    await message.answer(
        "🏁 <b>Викторина завершена!</b>\n" + "\n".join(group_leaderboard_lines(g["scores"])),
        parse_mode="HTML"
    )
    top_uid = max(g["scores"], key=lambda u: g["scores"][u]["pts"]) if g["scores"] else None
    async with db_pool.acquire() as conn:
        for uid, s in g["scores"].items():
            await conn.execute(
                """INSERT INTO group_quiz_stats (user_id, rounds, correct, wins) VALUES ($1,1,$2,$3)
                   ON CONFLICT (user_id) DO UPDATE SET
                     rounds = group_quiz_stats.rounds + 1,
                     correct = group_quiz_stats.correct + EXCLUDED.correct,
                     wins = group_quiz_stats.wins + EXCLUDED.wins""",
                uid, int(s["pts"]), 1 if uid == top_uid else 0
            )
            await bump_activity(uid)


@dp.message(Command("kviz"))
async def group_quiz_start(message: types.Message):
    if message.chat.type not in ("group", "supergroup"):
        await message.answer("👥 Групповой режим работает в групповых чатах: добавь бота в группу и запусти /kviz там.")
        return
    cid = message.chat.id
    if cid in GROUP_QUIZ:
        await message.answer("⏳ Викторина уже идёт. Дождись конца или отправь /stopquiz.")
        return
    pool = group_pool(10)
    GROUP_QUIZ[cid] = {"pool": pool, "idx": 0, "scores": {}}
    await message.answer(
        f"👥 <b>Групповая викторина стартует!</b> {len(pool)} вопросов.\n"
        "Кто первый верно ответит текстом — тот и получает балл.",
        parse_mode="HTML"
    )
    await send_group_question(message, cid)


@dp.message(Command("stopquiz"))
async def group_quiz_stop(message: types.Message):
    cid = message.chat.id
    if GROUP_QUIZ.pop(cid, None):
        await message.answer("⏹ Викторина остановлена.")
    else:
        await message.answer("Викторина не идёт.")


@dp.message(lambda m: m.chat.type in ("group", "supergroup") and m.chat.id in GROUP_QUIZ, F.text)
async def group_quiz_answer(message: types.Message):
    cid = message.chat.id
    g = GROUP_QUIZ.get(cid)
    if not g:
        return
    text = (message.text or "").strip()
    if text.startswith("/"):
        return
    it = g["pool"][g["idx"]]
    kind = match_quality(text, it["translation"])
    uid = message.from_user.id
    name = message.from_user.first_name or "Игрок"
    rec = g["scores"].setdefault(uid, {"name": name, "pts": 0.0})
    if kind == "correct":
        rec["pts"] += 1
        await message.answer(f"✅ {name} +1! {it['word']} — {it['translation']}")
        g["idx"] += 1
        if g["idx"] < len(g["pool"]):
            await send_group_question(message, cid)
        else:
            await finish_group_quiz(message, cid)
    elif kind == "almost":
        await message.answer(f"🤔 {name}: почти, продолжайте.")
    else:
        await message.answer(f"❌ {name}: мимо.")

@dp.message(F.text, lambda msg: match_context(msg.text or "") is not None)
async def context_word_handler(message: types.Message, state: FSMContext):
    idx = match_context(message.text or "")
    words = await get_context_words(message.from_user.id)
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
        path = await generate_voice(w["word"])
        await message.answer_voice(voice=FSInputFile(path))
        os.remove(path)
    except Exception as e:
        logging.error(f"context voice: {e}")


@dp.message(Command("context"))
async def context_list(message: types.Message):
    words = await get_context_words(message.from_user.id)
    if not words:
        await message.answer("🧠 Память контекста пуста.")
        return
    lines = [f"{CONTEXT_DIGITS[i]} <b>{w['word']}</b> — {w['translation']}" for i, w in enumerate(words)]
    await message.answer("🧠 Последние слова:\n" + "\n".join(lines), parse_mode="HTML")

@dp.message(StateFilter(BotStates.waiting_for_translation), F.text)
async def translate_word_handler(message: types.Message, state: FSMContext):
    data = await state.get_data()
    skip_homonym = bool(data.get("skip_homonym"))
    await state.clear()
    user_text = message.text.strip()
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
    await process_and_reply(message, message.from_user.id, user_text, is_translation=True, word_to_save=user_text)


@dp.callback_query(F.data.startswith("sense:"))
async def sense_callback(cb: types.CallbackQuery, state: FSMContext):
    parts = cb.data.split(":")
    action = parts[1]
    data = await state.get_data()
    word = data.get("word")
    senses = data.get("senses") or []
    if action == "custom":
        await state.set_state(BotStates.waiting_for_translation)
        await state.update_data(skip_homonym=True)
        await cb.message.answer(f"✏️ Напиши перевод для <b>{word}</b> своими словами.", parse_mode="HTML")
        await cb.answer()
        return
    idx = int(parts[2])
    if not word or idx >= len(senses):
        await cb.answer("Сессия потеряна — начни перевод заново.")
        return
    await state.clear()
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
    except TelegramBadRequest:
        pass
    await save_sense_word(cb.message, cb.from_user.id, word, senses[idx], senses)
    await cb.answer()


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
                                 data={'word_id': word_id, 'translation': translation, 'interval': interval,
                                       'asked_at': time.time()})


@dp.message(StateFilter(BotStates.waiting_for_quiz_answer))
async def quiz_answer_handler(message: types.Message, state: FSMContext):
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
    res = await update_srs(message.from_user.id, data['word_id'], quality)
    await state.clear()
    if res:
        await message.answer(f"⏭ Интервал: {res['interval']} дн · EF {res['ef']}")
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

@dp.message(lambda msg: msg.text == "🗂 Темы")
async def topics_menu(message: types.Message, state: FSMContext):
    await state.clear()
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT topic, COUNT(*) c FROM vocabulary WHERE user_id=$1 GROUP BY topic",
            message.from_user.id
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
async def topics_callback(cb: types.CallbackQuery):
    parts = cb.data.split(":")
    action, key = parts[1], parts[2]
    uid = cb.from_user.id
    if action == "learn":
        r = await learn_topic(uid, key)
        note = f"Добавлено {r['added']} слов темы «{TOPICS[key]['label']}»"
        await cb.message.answer(f"➕ Тема «{TOPICS[key]['label']}»: добавлено {r['added']} новых слов, всего {r['total']}.")
    else:
        topic = None if key == "none" else key
        async with db_pool.acquire() as conn:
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
            await cb.message.answer(f"{title}: пока пусто. Нажми «➕ Выучить».")
        else:
            text = f"<b>{title}</b>\n\n" + "\n".join(f"• <b>{r['word']}</b> — {r['translation'][:30]}" for r in rows)
            await cb.message.answer(text, parse_mode="HTML")
        note = "Готово"
    await cb.answer(note)

@dp.message(lambda msg: msg.text == "🎧 Аудио-повторы")
async def audio_menu(message: types.Message, state: FSMContext):
    await state.clear()
    s = await get_settings(message.from_user.id)
    await message.answer(audio_text(s), parse_mode="HTML", reply_markup=audio_keyboard(s))


@dp.message(Command("audio_now"))
async def audio_now(message: types.Message):
    """Ручной тест: прислать подборку прямо сейчас."""
    n = await send_audio_repeats_for(message.from_user.id, "morning")
    await message.answer(f"🎧 Отправлено слов: {n}")

async def send_dialog_line(message, sc, kr, ru, corr=""):
    text = f"<b>{kr}</b>"
    if ru:
        text += f"\n{ru}"
    if corr:
        text += f"\n{corr}"
    await message.answer(text, parse_mode="HTML")
    try:
        path = await generate_voice(kr)
        await message.answer_voice(voice=FSInputFile(path))
        os.remove(path)
    except Exception as e:
        logging.error(f"dialog voice: {e}")


@dp.message(lambda msg: msg.text == "💬 Диалоги")
async def dialogs_menu(message: types.Message, state: FSMContext):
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
async def dialog_start(cb: types.CallbackQuery, state: FSMContext):
    key = cb.data.split(":")[2]
    sc = DIALOG_SCENARIOS.get(key)
    if not sc:
        await cb.answer("Сцена не найдена")
        return
    await state.set_state(BotStates.waiting_for_dialog)
    await state.update_data(scenario=key, turns=0, history=[])
    await cb.message.answer(
        f"{sc['emoji']} <b>{sc['title']}</b>\n"
        f"Ты: {sc['user_role']}.\nБот: {sc['bot_role']}.\n"
        f"Отвечай на корейском. «💡 Подсказка» даст фразу, «🛑 Завершить диалог» выйдет.",
        parse_mode="HTML", reply_markup=get_dialog_keyboard()
    )
    await send_dialog_line(cb.message, sc, sc["opening_kr"], sc["opening_ru"])
    await cb.answer()


@dp.message(StateFilter(BotStates.waiting_for_dialog), lambda msg: msg.text == "💡 Подсказка")
async def dialog_hint(message: types.Message, state: FSMContext):
    data = await state.get_data()
    sc = DIALOG_SCENARIOS.get(data.get("scenario"), {})
    hints = sc.get("hints", [])
    if not hints:
        await message.answer("Подсказок нет.")
        return
    kr, ru = random.choice(hints)
    await message.answer(f"💡 Попробуй: <b>{kr}</b>\n{ru}", parse_mode="HTML")
    try:
        path = await generate_voice(kr)
        await message.answer_voice(voice=FSInputFile(path))
        os.remove(path)
    except Exception:
        pass


@dp.message(StateFilter(BotStates.waiting_for_dialog), lambda msg: msg.text == "🛑 Завершить диалог")
async def dialog_stop(message: types.Message, state: FSMContext):
    data = await state.get_data()
    turns = data.get("turns", 0)
    await state.clear()
    await message.answer(
        f"🛑 Диалог завершён. Реплик: {turns}. Отличная практика — возвращайся ещё!",
        reply_markup=get_main_keyboard()
    )


@dp.message(StateFilter(BotStates.waiting_for_dialog), F.text)
async def dialog_answer(message: types.Message, state: FSMContext):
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
    await message.bot.send_chat_action(chat_id=message.chat.id, action="typing")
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
    await send_dialog_line(message, sc, kr, ru, corr)
    if turns >= 10:
        await state.clear()
        await message.answer(
            "🎬 Сцена завершена — 10 реплик! Отличная работа.", reply_markup=get_main_keyboard()
        )

@dp.message(lambda msg: msg.text == "📝 Частицы")
async def particles_menu(message: types.Message, state: FSMContext):
    await state.clear()
    items = await particle_quiz_items(message.from_user.id, 6)
    await state.set_state(BotStates.waiting_for_particle)
    await state.update_data(items=items, idx=0, score=0)
    await send_particle_question(message, items, 0)


async def send_particle_question(message: types.Message, items: list, idx: int):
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
async def particle_answer(cb: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    items = data.get("items") or []
    idx = data.get("idx", 0)
    score = data.get("score", 0)
    if not items or idx >= len(items):
        await state.clear()
        await cb.answer()
        await cb.message.answer("Сессия завершена.", reply_markup=get_main_keyboard())
        return
    it = items[idx]
    chosen = it["options"][int(cb.data.split(":")[2])]
    ok = chosen == it["correct"]
    if ok:
        score += 1
    await bump_skill(cb.from_user.id, "grammar", correct=ok)
    idx += 1
    await state.update_data(idx=idx, score=score)
    head = "✅ Верно!" if ok else f"❌ Неверно. Правильно: {it['correct']}."
    await cb.message.answer(
        f"{head}\n{particle_explanation(it['noun'], it['role'], chosen)}", parse_mode="HTML"
    )
    await cb.answer()
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
    except TelegramBadRequest:
        pass
    if idx < len(items):
        await send_particle_question(cb.message, items, idx)
    else:
        await state.clear()
        await cb.message.answer(f"🏁 Готово! Счёт: {score}/{len(items)}.", reply_markup=get_main_keyboard())

@dp.message(lambda msg: msg.text == "👂 Аудирование")
async def listening_menu(message: types.Message, state: FSMContext):
    await state.clear()
    q = await build_listening_question(message.from_user.id)
    await state.set_state(BotStates.waiting_for_listening)
    await state.update_data(question=q, idx=1, score=0)
    await send_listening_question(message, q, 1)


async def send_listening_question(message: types.Message, q: dict, idx: int):
    try:
        path = await generate_voice(q["kr"])
        await message.answer_voice(
            voice=FSInputFile(path),
            caption=f"👂 Вопрос {idx}/{LISTENING_QUESTIONS}: прослушай и выбери перевод",
            reply_markup=get_listening_keyboard()
        )
        os.remove(path)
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
async def listening_callback(cb: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    q = data.get("question")
    action = cb.data.split(":")[1]
    if action == "stop":
        await state.clear()
        try:
            await cb.message.edit_reply_markup(reply_markup=None)
        except TelegramBadRequest:
            pass
        await cb.message.answer(
            f"🛑 Аудирование остановлено. Счёт: {data.get('score', 0)}/{max(1, data.get('idx', 1) - 1)}.",
            reply_markup=get_main_keyboard()
        )
        await cb.answer()
        return
    if not q:
        await cb.answer("Сессия потеряна — начни заново кнопкой «👂 Аудирование».")
        return
    if action == "repeat":
        try:
            path = await generate_voice(q["kr"])
            await cb.message.answer_voice(voice=FSInputFile(path))
            os.remove(path)
        except Exception as e:
            logging.error(f"listening repeat tts: {e}")
        await cb.answer("Повторяю…")
        return
    choice = int(cb.data.split(":")[2])
    idx = data.get("idx", 1)
    score = data.get("score", 0)
    ok = choice == q["correct"]
    if ok:
        score += 1
    await bump_skill(cb.from_user.id, "listening", correct=ok)
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
    except TelegramBadRequest:
        pass
    head = "✅ Верно!" if ok else f"❌ Неверно. Правильно: {q['ru']}."
    await cb.message.answer(f"{head}\nФраза: <b>{q['kr']}</b> — {q['ru']}", parse_mode="HTML")
    await cb.answer()
    if idx >= LISTENING_QUESTIONS:
        await state.clear()
        await cb.message.answer(
            f"🏁 Аудирование завершено! Счёт: {score}/{LISTENING_QUESTIONS}.",
            reply_markup=get_main_keyboard()
        )
        return
    new_q = await build_listening_question(cb.from_user.id)
    await state.update_data(question=new_q, idx=idx + 1, score=score)
    await send_listening_question(cb.message, new_q, idx + 1)


@dp.message(StateFilter(BotStates.waiting_for_listening), F.text)
async def listening_text_guard(message: types.Message, state: FSMContext):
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
async def mistakes_menu(message: types.Message, state: FSMContext):
    await state.clear()
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT word, translation, mistakes FROM vocabulary WHERE user_id=$1 AND mistakes>=2 ORDER BY mistakes DESC",
            message.from_user.id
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
async def mistakes_start(cb: types.CallbackQuery, state: FSMContext):
    async with db_pool.acquire() as conn:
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
    await cb.message.answer(f"🔁 Повторяем {len(pool)} слов с ошибками. Переведи на русский:")
    await send_mistake_question(cb.message, pool, 0)
    await cb.answer()


async def send_mistake_question(message: types.Message, pool: list, idx: int):
    it = pool[idx]
    await message.answer(f"📕 {idx + 1}/{len(pool)}: <b>{it['word']}</b>", parse_mode="HTML")


@dp.message(StateFilter(BotStates.waiting_for_mistakes_review), F.text)
async def mistakes_review_answer(message: types.Message, state: FSMContext):
    text = (message.text or "").strip()
    if text in MENU_LABELS:
        await state.clear()
        await message.answer("Повторение остановлено.", reply_markup=get_main_keyboard())
        return
    data = await state.get_data()
    pool = data.get("pool") or []
    idx = data.get("idx", 0)
    score = data.get("score", 0)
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
    await update_srs(message.from_user.id, it["id"], quality)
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
    sign = '+' if s['tz_offset'] >= 0 else ''
    return (
        "🌅 <b>Слово дня</b>\n\n"
        f"Статус: {'включено ✅' if s['wordday_enabled'] else 'выключено 🔕'}\n"
        f"Время: {s['wordday_hour']}:00 (UTC{sign}{s['tz_offset']})\n\n"
        "Каждый день в это время бот пришлёт новое слово с этимологией, "
        "культурным контекстом и озвучкой."
    )


def wordday_keyboard(s: dict) -> InlineKeyboardMarkup:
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
async def wordday_menu(message: types.Message, state: FSMContext):
    await state.clear()
    s = await get_settings(message.from_user.id)
    await message.answer(wordday_text(s), parse_mode="HTML", reply_markup=wordday_keyboard(s))


@dp.callback_query(F.data.startswith("wordday:"))
async def wordday_callback(cb: types.CallbackQuery, state: FSMContext):
    uid = cb.from_user.id
    parts = cb.data.split(":")
    action = parts[1]
    if action == "show":
        async with db_pool.acquire() as conn:
            day = await user_local_day(conn, uid)
        wd = await get_or_create_wordday(uid, day)
        await send_wordday_message(uid, wd)
        await cb.answer()
        return
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO user_settings (user_id) VALUES ($1) ON CONFLICT (user_id) DO NOTHING", uid
        )
        if action == "toggle":
            await conn.execute(
                "UPDATE user_settings SET wordday_enabled = NOT wordday_enabled WHERE user_id=$1", uid
            )
        elif action == "hour":
            await conn.execute(
                "UPDATE user_settings SET wordday_hour=$1, last_wordday=NULL WHERE user_id=$2",
                int(parts[2]), uid
            )
    s = await get_settings(uid)
    await cb.answer("Сохранено")
    try:
        await cb.message.edit_text(wordday_text(s), parse_mode="HTML", reply_markup=wordday_keyboard(s))
    except TelegramBadRequest:
        pass

async def build_leaderboard_text(circle_id: int, uid: int, period: str = "week") -> str:
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow("SELECT title FROM friend_circles WHERE id=$1", circle_id)
        ids = [r["user_id"] for r in await conn.fetch(
            "SELECT user_id FROM circle_members WHERE circle_id=$1", circle_id)]
    entries = []
    for m in ids:
        async with db_pool.acquire() as conn:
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


@dp.message(lambda msg: msg.text == "🏅 Рейтинг")
async def circles_menu(message: types.Message, state: FSMContext):
    await state.clear()
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT c.id, c.title, c.code FROM circle_members m JOIN friend_circles c ON c.id=m.circle_id WHERE m.user_id=$1",
            message.from_user.id)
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
async def circle_callback(cb: types.CallbackQuery, state: FSMContext):
    parts = cb.data.split(":")
    action = parts[1]
    uid = cb.from_user.id
    if action == "create":
        async with db_pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO user_settings (user_id, display_name) VALUES ($1,$2)
                   ON CONFLICT (user_id) DO UPDATE SET display_name=COALESCE(NULLIF(user_settings.display_name,''), EXCLUDED.display_name)""",
                uid, cb.from_user.first_name or "")
            code = make_circle_code()
            cid = await conn.fetchval(
                "INSERT INTO friend_circles (code, title, owner_id) VALUES ($1,$2,$3) RETURNING id",
                code, f"Круг {cb.from_user.first_name or uid}", uid)
            await conn.execute(
                "INSERT INTO circle_members (circle_id, user_id) VALUES ($1,$2) ON CONFLICT DO NOTHING", cid, uid)
        await cb.message.answer(
            f"🆕 Круг создан! Код для друзей: <b>{code}</b>\nПоделись им — друзья введут код и попадут в рейтинг.",
            parse_mode="HTML")
    elif action == "join":
        await state.set_state(BotStates.waiting_for_circle_code)
        await cb.message.answer("✉️ Пришли код круга (6 символов):")
    elif action == "top":
        await cb.message.answer(await build_leaderboard_text(int(parts[2]), uid, "week"), parse_mode="HTML")
    await cb.answer()


@dp.message(StateFilter(BotStates.waiting_for_circle_code), F.text)
async def circle_code_handler(message: types.Message, state: FSMContext):
    code = (message.text or "").strip().upper()
    await state.clear()
    async with db_pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO user_settings (user_id, display_name) VALUES ($1,$2)
               ON CONFLICT (user_id) DO UPDATE SET display_name=COALESCE(NULLIF(user_settings.display_name,''), EXCLUDED.display_name)""",
            message.from_user.id, message.from_user.first_name or "")
        row = await conn.fetchrow("SELECT id, title FROM friend_circles WHERE code=$1", code)
        if not row:
            await message.answer("❌ Круг с таким кодом не найден.")
            return
        await conn.execute(
            "INSERT INTO circle_members (circle_id, user_id) VALUES ($1,$2) ON CONFLICT DO NOTHING",
            row["id"], message.from_user.id)
    await message.answer(f"✅ Ты в круге «{row['title']}»!")
    await message.answer(
        await build_leaderboard_text(row["id"], message.from_user.id, "week"), parse_mode="HTML")

@dp.message(Command("forecast"))
async def forecast_command(message: types.Message):
    await message.answer(await forecast_line(message.from_user.id), parse_mode="HTML")

@dp.message(Command("report"))
async def report_command(message: types.Message):
    parts = (message.text or "").split()
    days = 30 if (len(parts) > 1 and parts[1].lower().startswith("month")) else 7
    rep = await compute_report(message.from_user.id, days)
    await message.answer(
        build_report_text(rep, "Месячный отчёт" if days == 30 else "Недельный отчёт") + "\n\n" + await forecast_line(message.from_user.id),
        parse_mode="HTML"
    )


def report_settings_text(s: dict) -> str:
    sign = '+' if s['tz_offset'] >= 0 else ''
    return (
        "📊 <b>Недельный/месячный отчёт</b>\n\n"
        f"Статус: {'включён ✅' if s['report_enabled'] else 'выключен 🔕'}\n"
        f"Приходит по воскресеньям в {s['report_hour']}:00 (UTC{sign}{s['tz_offset']}).\n"
        "Месячный — в первое воскресенье месяца за прошлый месяц.\n\n"
        "Кнопки ниже покажут отчёт сразу."
    )


def report_settings_keyboard(s: dict) -> InlineKeyboardMarkup:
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
async def report_menu(message: types.Message, state: FSMContext):
    await state.clear()
    s = await get_settings(message.from_user.id)
    await message.answer(
        report_settings_text(s), parse_mode="HTML", reply_markup=report_settings_keyboard(s))


@dp.callback_query(F.data.startswith("report:"))
async def report_callback(cb: types.CallbackQuery, state: FSMContext):
    uid = cb.from_user.id
    parts = cb.data.split(":")
    action = parts[1]
    if action in ("week", "month"):
        days = 30 if action == "month" else 7
        rep = await compute_report(uid, days)
        await cb.message.answer(
            build_report_text(rep, "Месячный отчёт" if days == 30 else "Недельный отчёт") + "\n\n" + await forecast_line(uid),
            parse_mode="HTML"
        )
        await cb.answer()
        return
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO user_settings (user_id) VALUES ($1) ON CONFLICT (user_id) DO NOTHING", uid)
        if action == "toggle":
            await conn.execute(
                "UPDATE user_settings SET report_enabled = NOT report_enabled WHERE user_id=$1", uid)
        elif action == "hour":
            await conn.execute(
                "UPDATE user_settings SET report_hour=$1 WHERE user_id=$2", int(parts[2]), uid)
    s = await get_settings(uid)
    await cb.answer("Сохранено")
    try:
        await cb.message.edit_text(
            report_settings_text(s), parse_mode="HTML", reply_markup=report_settings_keyboard(s))
    except TelegramBadRequest:
        pass

# ============================================
# INLINE-РЕЖИМ (@sunday_vsd_bot слово в любом чате)
# ============================================



def verify_webhook_secret(header: str) -> bool:
    if not WEBHOOK_SECRET:
        return True
    return hmac.compare_digest(header or "", WEBHOOK_SECRET)


async def _safe_feed(update: types.Update):
    try:
        await dp.feed_update(bot, update)
    except Exception as e:
        logging.error(f"webhook update error: {e}")
        capture_exception(e, source="webhook")
INLINE_CACHE = {}
INLINE_SEED = {
    "안녕하세요": "здравствуйте", "감사합니다": "спасибо", "사랑해요": "я тебя люблю",
    "물": "вода", "커피": "кофе", "학생": "студент", "선생님": "учитель",
    "спасибо": "감사합니다", "здравствуйте": "안녕하세요", "вода": "물",
    "кофе": "커피", "студент": "학생", "учитель": "선생님", "я тебя люблю": "사랑해요",
}


async def llm_inline(text: str, direction: str) -> str:
    prompt = (
        f"Переведи корейское слово/фразу на русский: {text}. Ответь строго одной строкой: русский перевод."
        if direction == "ko" else
        f"Переведи русское слово/фразу на корейский: {text}. Ответь строго одной строкой: корейское слово/фраза (хангыль)."
    )
    try:
        return await cached_chat(
            [{"role": "user", "content": prompt}],
            cache_parts=(text, direction, "inline"),
            temperature=0.2, max_tokens=60,
        )
    except Exception as e:
        logging.error(f"inline llm: {e}")
        return ""


async def inline_translate(query: str):
    q = query.strip()
    if not q:
        return None
    if q in INLINE_CACHE:
        return INLINE_CACHE[q]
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
        INLINE_CACHE[q] = result
    return result

@dp.inline_query()
async def inline_handler(inline_query: types.InlineQuery):
    q = (inline_query.query or "").strip()
    results = []
    if q:
        tr = await inline_translate(q)
        if tr and tr[0] and tr[1]:
            ko, ru = tr
            tts_url = f"{PUBLIC_URL}/api/tts?text={quote(ko)}&lang=ko"
            results.append(types.InlineQueryResultArticle(
                id="tr", title=f"{ko} — {ru}",
                description="Нажми, чтобы отправить перевод в чат",
                input_message_content=types.InputTextMessageContent(
                    message_text=f"🇰🇷 <b>{ko}</b> — 🇷🇺 {ru}\n<i>через @sunday_vsd_bot</i>",
                    parse_mode="HTML"),
            ))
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
    await inline_query.answer(
        results, cache_time=300, is_personal=False,
        switch_pm_text="Открыть Sunday", switch_pm_parameter="inline",
    )



# ============================================
# /random С ФИЛЬТРОМ (тема=еда уровень=1)
# ============================================
TOPIC_ALIASES = {}
for _k, _meta in TOPICS.items():
    TOPIC_ALIASES[_k] = _k
    TOPIC_ALIASES[_meta["label"].lower()] = _k
TOPIC_ALIASES.update({"еда": "food", "семья": "family", "транспорт": "transport", "работа": "work"})


def parse_random_filters(text: str):
    topic, level = None, None
    for tok in (text or "").split()[1:]:
        if "=" not in tok:
            continue
        k, v = tok.split("=", 1)
        k, v = k.strip().lower(), v.strip().lower()
        if k in ("тема", "topic"):
            topic = TOPIC_ALIASES.get(v) or (v if v in TOPICS else None)
        elif k in ("уровень", "level"):
            try:
                level = int(v)
            except ValueError:
                level = None
    return topic, level


async def send_random_word(message: types.Message, topic=None, level=None):
    async with db_pool.acquire() as conn:
        q = "SELECT word, translation, topic, level FROM vocabulary WHERE user_id=$1"
        args = [message.from_user.id]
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
    if row["level"]:
        lines.append(f"🎚 TOPIK {row['level']}")
    await message.answer("\n".join(lines), parse_mode="HTML")
    try:
        path = await generate_voice(kr)
        await message.answer_voice(voice=FSInputFile(path))
        os.remove(path)
    except Exception as e:
        logging.error(f"random voice: {e}")


@dp.message(Command("random"))
async def random_command(message: types.Message):
    topic, level = parse_random_filters(message.text)
    await send_random_word(message, topic, level)

@dp.message(F.text.startswith("🎲"))
async def random_button(message: types.Message, state: FSMContext):
    await state.clear()
    await send_random_word(message)

# ============================================
# АДМИН-КОМАНДЫ
# ============================================
@dp.message(Command("stats"))
async def admin_stats(message: types.Message):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещён.")
        return
    parts = (message.text or "").split()
    if len(parts) < 2:
        await message.answer("Использование: /stats <user_id>")
        return
    try:
        uid = int(parts[1])
    except ValueError:
        await message.answer("⚠️ Неверный user_id.")
        return
    async with db_pool.acquire() as conn:
        user = await conn.fetchrow("SELECT * FROM user_settings WHERE user_id=$1", uid)
        if not user:
            await message.answer(f"Пользователь {uid} не найден.")
            return
        words = await conn.fetchval("SELECT COUNT(*) FROM vocabulary WHERE user_id=$1", uid)
        learned = await conn.fetchval("SELECT COUNT(*) FROM vocabulary WHERE user_id=$1 AND interval>=4", uid)
        streak = await _active_streak(conn, uid)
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
async def admin_reset_srs(message: types.Message):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещён.")
        return
    parts = (message.text or "").split()
    if len(parts) < 2:
        await message.answer("Использование: /reset_srs <user_id>")
        return
    try:
        uid = int(parts[1])
    except ValueError:
        await message.answer("⚠️ Неверный user_id.")
        return
    async with db_pool.acquire() as conn:
        user = await conn.fetchrow("SELECT user_id FROM user_settings WHERE user_id=$1", uid)
        if not user:
            await message.answer(f"Пользователь {uid} не найден.")
            return
        await conn.execute(
            """UPDATE vocabulary SET
                 interval=0, ef=2.5, reps=0, next_review=now(),
                 updated_at=now()
               WHERE user_id=$1""",
            uid)
    await message.answer(f"✅ SRS сброшен для пользователя {uid}.")
    logging.info(f"admin {message.from_user.id} reset SRS for {uid}")

@dp.message(Command("monitor"))
async def monitor_command(message: types.Message):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещён.")
        return
    db = "✅" if MON["db_ok"] else "❌"
    inc = "🚨 инцидент" if MON["incident"] else "спокойно"
    await message.answer(
        f"📡 <b>Мониторинг Sunday</b>\n"
        f"DB: {db} · подряд ошибок: {MON['cons']} · {inc}\n"
        f"uptime: {int(time.time() - START_TIME)} с · webhook: {USE_WEBHOOK}\n"
        f"последняя проверка: {MON['last_check'] or '—'}\n"
        f"Порог алерта: {MONITOR_FAIL_THRESHOLD} мин.",
        parse_mode="HTML")

@dp.message(Command("broadcast"))
async def admin_broadcast(message: types.Message):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещён.")
        return
    text = (message.text or "").split(maxsplit=1)
    if len(text) < 2 or not text[1].strip():
        await message.answer("Использование: /broadcast <сообщение>")
        return
    msg_text = text[1].strip()
    async with db_pool.acquire() as conn:
        users = await conn.fetch("SELECT user_id FROM user_settings")
    sent, failed = 0, 0
    progress = await message.answer(f"📢 Рассылаю {len(users)} пользователям…")
    for u in users:
        try:
            await bot.send_message(u["user_id"], msg_text, parse_mode="HTML")
            sent += 1
        except Exception as e:
            failed += 1
            logging.error(f"broadcast to {u['user_id']}: {e}")
        if sent % 50 == 0:
            try:
                await progress.edit_text(f"📢 Отправлено: {sent}/{len(users)} (ошибок: {failed})")
            except Exception:
                pass
    await progress.edit_text(f"✅ Рассылка завершена: {sent} отправлено, {failed} ошибок.")
    logging.info(f"admin {message.from_user.id} broadcast to {sent}/{len(users)} users")

@dp.message(Command("packs"))
async def packs_command(message: types.Message):
    kb = [
        [InlineKeyboardButton(text=f"{p['emoji']} {p['title']} ({len(p['words'])})", callback_data=f"pack:learn:{pid}")]
        for pid, p in WORD_PACKS.items()
    ]
    await message.answer(
        "📦 <b>Пакеты слов «под ключ»</b>\nВыбери пакет — добавлю все слова в словарь сразу.",
        parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))


@dp.callback_query(F.data.startswith("pack:learn:"))
async def pack_learn_cb(cb: types.CallbackQuery):
    pid = cb.data.split(":")[2]
    p = WORD_PACKS.get(pid)
    if not p:
        await cb.answer("Нет такого пакета")
        return
    added = 0
    async with db_pool.acquire() as conn:
        for kr, ru, lvl in p["words"]:
            if await conn.fetchval("SELECT 1 FROM vocabulary WHERE user_id=$1 AND word=$2", cb.from_user.id, kr):
                continue
            await conn.execute(
                "INSERT INTO vocabulary (user_id, word, translation, topic, level, next_review) "
                "VALUES ($1,$2,$3,$4,$5, now())",
                cb.from_user.id, kr, ru, guess_topic(kr, ru), lvl)
            added += 1
    await bump_activity(cb.from_user.id, added)
    await cb.message.answer(
        f"{p['emoji']} Пакет «{p['title']}»: добавлено {added} слов, пропущено уже существующих: {len(p['words']) - added}.")
    await cb.answer()

@dp.callback_query(F.data.startswith("culture:"))
async def culture_cb(cb: types.CallbackQuery):
    word = cb.data.split(":", 1)[1]
    d = await get_culture(word)
    label = SPEECH_LABELS.get(d["speech"], d["speech"])
    await cb.message.answer(f"🎎 <b>{word}</b> · {label}\n{d['note']}", parse_mode="HTML")
    await cb.answer()


@dp.message(Command("culture"))
async def culture_command(message: types.Message):
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await message.answer("Использование: /culture <слово или фраза>")
        return
    d = await get_culture(parts[1].strip())
    label = SPEECH_LABELS.get(d["speech"], d["speech"])
    await message.answer(f"🎎 <b>{d['word']}</b> · {label}\n{d['note']}", parse_mode="HTML")

@dp.message(Command("videos"))
async def videos_command(message: types.Message):
    parts = (message.text or "").split()
    lvl = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
    async with db_pool.acquire() as conn:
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
async def videos_channels_cb(cb: types.CallbackQuery):
    kb = [[InlineKeyboardButton(text=f"{'🇷🇺' if c['lang'] == 'ru' else '🇺🇸'} {c['name']}", url=c["url"])]
          for c in VIDEO_CHANNELS.values()]
    await cb.message.answer("📺 Проверенные каналы:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    await cb.answer()


@dp.message(Command("addvideo"))
async def addvideo_command(message: types.Message):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещён.")
        return
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 3:
        await message.answer("Использование: /addvideo <lesson_id> <https://youtube…>")
        return
    lid, url = parts[1], parts[2]
    lesson = next((lsn for lsn in VIDEO_LESSONS if lsn["id"] == lid), None)
    if not lesson or not (url.startswith("https://") and is_youtube_url(url)):
        await message.answer("⚠️ Неверный lesson_id или URL.")
        return
    async with db_pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO video_pins (lesson_id, url, title, added_by) VALUES ($1,$2,$3,$4)
               ON CONFLICT (lesson_id) DO UPDATE SET url=EXCLUDED.url, title=EXCLUDED.title, added_by=EXCLUDED.added_by""",
            lid, url, lesson["title"], message.from_user.id)
    await message.answer(f"✅ Закреплено видео для «{lesson['title']}».")

@dp.message(Command("drama"))
async def drama_command(message: types.Message):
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
async def drama_callback(cb: types.CallbackQuery):
    parts = cb.data.split(":")
    action, did = parts[1], parts[2]
    d = DRAMA_PACKS.get(did)
    if not d:
        await cb.answer("Дорама не найдена")
        return
    if action == "learn":
        added = 0
        async with db_pool.acquire() as conn:
            for kr, ru, lv, ep, lkr, lru, sc in d["words"]:
                if not await conn.fetchval("SELECT 1 FROM vocabulary WHERE user_id=$1 AND word=$2", cb.from_user.id, kr):
                    await conn.execute(
                        "INSERT INTO vocabulary (user_id, word, translation, topic, level, next_review) "
                        "VALUES ($1,$2,$3,$4,$5, now())",
                        cb.from_user.id, kr, ru, guess_topic(kr, ru), lv)
                    added += 1
                await conn.execute(
                    """INSERT INTO drama_scenes (user_id, word, drama_id, episode, line_kr, line_ru, scene)
                       VALUES ($1,$2,$3,$4,$5,$6,$7)
                       ON CONFLICT (user_id, word) DO UPDATE SET
                         drama_id=EXCLUDED.drama_id, episode=EXCLUDED.episode,
                         line_kr=EXCLUDED.line_kr, line_ru=EXCLUDED.line_ru, scene=EXCLUDED.scene""",
                    cb.from_user.id, kr, did, ep, lkr, lru, sc)
        await bump_activity(cb.from_user.id, added)
        await cb.message.answer(f"{d['emoji']} «{d['title']}»: добавлено {added} слов, пропущено {len(d['words']) - added}.")
        await cb.answer()
        return
    lines = [f"{d['emoji']} <b>{d['title']}</b>\n"]
    for kr, ru, lv, ep, lkr, lru, sc in d["words"][:5]:
        lines.append(f"• <b>{kr}</b> — {ru} (TOPIK {lv})\n  🎬 {ep}: {sc}\n  💬 {lkr}\n  🇷🇺 {lru}")
    await cb.message.answer("\n".join(lines), parse_mode="HTML")
    await cb.answer()

@dp.message(Command("season"))
async def season_command(message: types.Message):
    async with db_pool.acquire() as conn:
        day = await user_local_day(conn, message.from_user.id)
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
async def season_learn_cb(cb: types.CallbackQuery):
    hid = cb.data.split(":")[2]
    h = HOLIDAYS.get(hid)
    if not h:
        await cb.answer("Праздник не найден")
        return
    added = 0
    async with db_pool.acquire() as conn:
        for kr, ru, lv in h["words"]:
            if await conn.fetchval("SELECT 1 FROM vocabulary WHERE user_id=$1 AND word=$2", cb.from_user.id, kr):
                continue
            await conn.execute(
                "INSERT INTO vocabulary (user_id, word, translation, topic, level, next_review) "
                "VALUES ($1,$2,$3,$4,$5, now())",
                cb.from_user.id, kr, ru, guess_topic(kr, ru), lv)
            added += 1
    await bump_activity(cb.from_user.id, added)
    await cb.message.answer(
        f"{h['emoji']} «{h['title']}»: добавлено {added} слов.\n"
        f"{h['greeting']['kr']} — {h['greeting']['ru']}\n" + "\n".join("• " + t for t in h["traditions"][:3]))
    await cb.answer()


@dp.message(F.text)
async def chat_handler(message: types.Message, state: FSMContext) -> None:
    """Обработчик обычных сообщений."""
    user_id = message.from_user.id
    user_text = message.text
    if not user_text:
        return
    if user_text.startswith("/"):
        await message.answer("Неизвестная команда — используй кнопки меню.")
        return

    if user_text == "🔔 Напоминания":
        s = await get_settings(user_id)
        await message.answer(settings_text(s), parse_mode="HTML", reply_markup=settings_keyboard(s))
        return

    if user_text == "🗣 Объясни грамматику":
        user_text = "Ученик хочет разобрать грамматику. Предложи популярную тему для начинающих и объясни ее."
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

def audio_text(s: dict) -> str:
    sign = '+' if s['tz_offset'] >= 0 else ''
    return (
        "🎧 <b>Аудио-повторы</b>\n\n"
        f"Статус: {'включены ✅' if s['audio_enabled'] else 'выключены 🔕'}\n"
        f"☀️ Утро: {s['audio_morning']}:00 · 🌙 Вечер: {s['audio_evening']}:00 (UTC{sign}{s['tz_offset']})\n\n"
        "Бот пришлёт 5 слов голосом: сначала те, что пора повторить, затем случайные."
    )


def audio_keyboard(s: dict) -> InlineKeyboardMarkup:
    morn = [7, 8, 9, 10]
    even = [18, 20, 21, 22]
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
async def audio_callback(cb: types.CallbackQuery):
    uid = cb.from_user.id
    parts = cb.data.split(":")
    action = parts[1]
    async with db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO user_settings (user_id) VALUES ($1) ON CONFLICT (user_id) DO NOTHING", uid
        )
        if action == "toggle":
            await conn.execute(
                "UPDATE user_settings SET audio_enabled = NOT audio_enabled WHERE user_id=$1", uid
            )
        elif action == "morn":
            await conn.execute(
                "UPDATE user_settings SET audio_morning=$1, last_audio_morning=NULL WHERE user_id=$2",
                int(parts[2]), uid
            )
        elif action == "even":
            await conn.execute(
                "UPDATE user_settings SET audio_evening=$1, last_audio_evening=NULL WHERE user_id=$2",
                int(parts[2]), uid
            )
    s = await get_settings(uid)
    await cb.answer("Сохранено")
    try:
        await cb.message.edit_text(audio_text(s), parse_mode="HTML", reply_markup=audio_keyboard(s))
    except TelegramBadRequest:
        pass

# ============================================
# 11. ГОЛОСОВЫЕ СООБЩЕНИЯ
# ============================================
# ============================================
# ГОЛОСОВЫЕ КОМАНДЫ («повтори», «следующее», «переведи»)
# ============================================
LAST_VOICE = {}
VOICE_STOP = ("стоп", "хватит", "останов", "stop", "выйти")
VOICE_REPEAT = ("повтори", "повторить", "ещё раз", "repeat")
VOICE_NEXT = ("следующ", "дальше", "далее", "next")
VOICE_TRANSLATE = ("переведи", "перевед", "перевод", "translate")


def match_voice_command(text: str):
    t = re.sub(r"\s+", " ", (text or "").lower().strip().strip(".!?,;:"))
    if any(k in t for k in VOICE_STOP):
        return "stop", ""
    if any(t.startswith(k) for k in VOICE_TRANSLATE):
        kw = next(k for k in VOICE_TRANSLATE if t.startswith(k))
        return "translate", t[len(kw):].strip()
    if any(k in t for k in VOICE_REPEAT):
        return "repeat", ""
    if any(k in t for k in VOICE_NEXT):
        return "next", ""
    if any(k in t for k in VOICE_TRANSLATE):
        kw = next(k for k in VOICE_TRANSLATE if k in t)
        return "translate", t.split(kw, 1)[1].strip()
    return None, t


async def send_voice_of(message: types.Message, korean: str):
    LAST_VOICE[message.from_user.id] = korean
    path = await generate_voice(korean)
    await message.answer_voice(voice=FSInputFile(path))
    os.remove(path)


async def voice_repeat(message: types.Message, state: FSMContext):
    data = await state.get_data()
    korean = data.get("korean") or data.get("word") or LAST_VOICE.get(message.from_user.id)
    if not korean:
        await message.answer("🔁 Пока нечего повторять — переведи слово или скажи «следующее».")
        return
    await send_voice_of(message, korean)


async def voice_next(message: types.Message, state: FSMContext):
    await send_next_quiz(message, message.from_user.id)

@dp.message(F.voice)
async def voice_command_handler(message: types.Message, state: FSMContext):
    await bot.send_chat_action(message.chat.id, "typing")
    try:
        file = await bot.get_file(message.voice.file_id)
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
        target = phrase or transcript
        await process_and_reply(message, message.from_user.id, target, is_translation=True, word_to_save=target)
        return
    await process_and_reply(message, message.from_user.id, transcript, is_translation=True, word_to_save=transcript)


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
# 12b. ИНТЕРВАЛЬНЫЕ АУДИО-ПОВТОРЫ
# ============================================
AUDIO_WORDS_COUNT = 5


def select_audio_words(due: list, others: list, limit: int = AUDIO_WORDS_COUNT) -> list:
    """Сначала слова, которые пора повторить, затем случайные; без дублей."""
    out, seen = [], set()
    for r in list(due) + list(others):
        w = r.get("word")
        if w and w not in seen:
            seen.add(w)
            out.append(r)
        if len(out) >= limit:
            break
    return out


async def pick_audio_words(user_id: int) -> list:
    async with db_pool.acquire() as conn:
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


async def send_audio_repeats_for(user_id: int, slot: str) -> int:
    words = await pick_audio_words(user_id)
    if not words:
        return 0
    title = "🎧 Утренние аудио-повторы" if slot == "morning" else "🎧 Вечерние аудио-повторы"
    await bot.send_message(
        user_id,
        f"{title}: слушай и повторяй вслух.\nСлов в подборке: {len(words)}"
    )
    for w in words:
        try:
            path = await generate_voice(w["word"])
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
        path = await generate_voice(wd["word"])
        await bot.send_voice(chat_id=uid, voice=FSInputFile(path))
        os.remove(path)
    except Exception as e:
        logging.error(f"wordday voice: {e}")


async def send_word_of_day():
    now_utc = datetime.now(UTC).replace(tzinfo=None)
    async with db_pool.acquire() as conn:
        rows = await conn.fetch("SELECT * FROM user_settings WHERE wordday_enabled = TRUE")
    for s in rows:
        uid = s["user_id"]
        try:
            local = now_utc + timedelta(hours=s["tz_offset"])
            today = local.date()
            if local.hour != s["wordday_hour"] or s["last_wordday"] == today:
                continue
            wd = await get_or_create_wordday(uid, today)
            await send_wordday_message(uid, wd)
            async with db_pool.acquire() as conn:
                await conn.execute(
                    "UPDATE user_settings SET last_wordday=$1 WHERE user_id=$2", today, uid
                )
            logging.info(f"wordday sent to {uid}: {wd['word']}")
        except Exception as e:
            logging.error(f"wordday for {uid}: {e}")

async def send_audio_repeats():
    """Проверяется каждый час; шлёт подборку в личный утренний/вечерний час пользователя."""
    now_utc = datetime.now(UTC).replace(tzinfo=None)
    async with db_pool.acquire() as conn:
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
            async with db_pool.acquire() as conn:
                await conn.execute(
                    f"UPDATE user_settings SET {col}=$1 WHERE user_id=$2", today, uid
                )
            if sent:
                logging.info(f"audio repeats {slot} -> {uid}: {sent} words")
        except Exception as e:
            logging.error(f"audio repeats for {uid}: {e}")

async def send_seasonal_push():
    async with db_pool.acquire() as conn:
        users = await conn.fetch("SELECT user_id, tz_offset FROM user_settings WHERE wordday_enabled=TRUE")
    for u in users:
        uid = u["user_id"]
        tz = u["tz_offset"] or 3
        day = (datetime.now(UTC) + timedelta(hours=tz)).date()
        hid = holiday_today(day)
        if not hid:
            continue
        h = HOLIDAYS[hid]
        async with db_pool.acquire() as conn:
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
            path = await generate_voice(kr)
            await bot.send_voice(uid, voice=FSInputFile(path))
            os.remove(path)
        except Exception as e:
            logging.error(f"season push {uid}: {e}")

# ============================================
# SENTRY: интеграции приложения
# ============================================
@api.middleware("http")
async def sentry_request_context(request: Request, call_next):
    if not SENTRY_ENABLED:
        return await call_next(request)
    import sentry_sdk
    with sentry_sdk.isolation_scope() as scope:
        uid = request.query_params.get("user_id")
        if uid:
            scope.set_tag("user_id", uid[:64])
        scope.set_tag("endpoint", request.url.path[:120])
        return await call_next(request)


@dp.errors()
async def sentry_tg_error(event: types.ErrorEvent):
    uid = None
    try:
        upd = event.update
        if getattr(upd, "message", None):
            uid = upd.message.from_user.id
        elif getattr(upd, "callback_query", None):
            uid = upd.callback_query.from_user.id
        elif getattr(upd, "inline_query", None):
            uid = upd.inline_query.from_user.id
    except Exception:
        pass
    logging.error(f"aiogram error: {event.exception}")
    capture_exception(event.exception, source="aiogram", user_id=uid)
    return True


def _sentry_job_error(event):
    if getattr(event, "exception", None):
        capture_exception(event.exception, source="scheduler", job=getattr(event, "job_id", None))


try:
    from apscheduler.events import EVENT_JOB_ERROR
    scheduler.add_listener(_sentry_job_error, EVENT_JOB_ERROR)
except Exception as e:
    logging.error(f"sentry scheduler listener: {e}")


@api.get("/api/config")
async def api_config():
    return {
        "error_reporting": SENTRY_ENABLED,
        "release": SENTRY_RELEASE,
        "environment": SENTRY_ENV,
        "client_sample_rate": SENTRY_CLIENT_SAMPLE,
        "sentry_status": SENTRY_STATUS or ("ok" if SENTRY_ENABLED else "unknown"),
        "sentry_backend": sentry_backend_name(SENTRY_DSN),
        "sentry_quota_left": sentry_quota_left(),
    }



@api.post("/api/client-error")
async def api_client_error(data: dict, request: Request):
    ua = request.headers.get("user-agent", "")
    key = str(data.get("user_id") or (request.client.host if request.client else "anon"))
    if not client_error_allowed(key):
        return {"ok": True, "forwarded": False, "reason": "rate_limited"}
    if not SENTRY_ENABLED:
        return {"ok": True, "forwarded": False, "logged": True}
    if not sentry_quota_take():
        return {"ok": True, "forwarded": False, "logged": True, "reason": "daily_cap"}
    try:
        import sentry_sdk
        sentry_sdk.capture_event(build_client_event(data, ua))
        return {"ok": True, "forwarded": True}
    except Exception as e:
        logging.error(f"client-error relay: {e}")
        return {"ok": True, "forwarded": False}

@api.get("/api/sentry-probe")
async def api_sentry_probe(user_id: int = Depends(require_user), mode: str = Query("message")):
    if not is_admin(user_id):
        raise HTTPException(status_code=403, detail="admin only")
    if not SENTRY_ENABLED:
        return {"sentry": False, "hint": "SENTRY_DSN пуст или init упал"}
    import sentry_sdk
    if mode == "raise":
        raise RuntimeError("Sentry probe: unhandled backend exception")
    if mode == "exception":
        try:
            1 / 0
        except ZeroDivisionError as e:
            capture_exception(e, source="probe", user_id=user_id)
    else:
        capture_message("Sentry probe: backend message", level="info", source="probe", user_id=user_id)
    sentry_sdk.flush(10)
    return {"sentry": True, "mode": mode, "release": SENTRY_RELEASE}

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
    scheduler.add_job(send_audio_repeats, trigger='cron', minute=0)
    scheduler.add_job(send_word_of_day, trigger='cron', minute=0)
    scheduler.add_job(send_weekly_reports, trigger='cron', minute=0)
    scheduler.add_job(send_seasonal_push, trigger='cron', minute=0)
    scheduler.add_job(monitor_watchdog, trigger="interval", seconds=60)
    scheduler.add_job(refresh_db_metrics, trigger="interval", minutes=5)
    scheduler.start()

    if USE_WEBHOOK:
        webhook_url = f"{PUBLIC_URL}{WEBHOOK_PATH}"
        await bot.set_webhook(
            url=webhook_url,
            secret_token=WEBHOOK_SECRET or None,
            allowed_updates=WEBHOOK_ALLOWED_UPDATES,
            drop_pending_updates=True,
        )
        logging.info(f"WEBHOOK mode: {webhook_url}")
        # Только uvicorn. Апдейты Telegram сам пришлёт на POST /webhook.
        await run_api()
    else:
        # На всякий случай снимаем webhook, если он был установлен ранее.
        await bot.delete_webhook(drop_pending_updates=False)
        logging.info("POLLING mode")
        await asyncio.gather(dp.start_polling(bot), run_api())


if __name__ == "__main__":
    asyncio.run(main())
