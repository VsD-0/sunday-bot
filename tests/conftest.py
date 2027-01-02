import asyncio
import copy
import io
import os
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import certifi
import pytest
from dotenv import load_dotenv

# Корень репозитория в sys.path, чтобы тесты могли `import main`
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

load_dotenv()  # локально подхватит настоящий .env, в CI — no-op
os.environ.setdefault("BOT_TOKEN", "123456789:CIdummytoken0123456789")
os.environ.setdefault("GROQ_API_KEY", "gsk_CIdummy0123456789abcdefghijklmnop")

import main  # noqa: E402
from core import (  # noqa: E402
    bot_app,
    runtime,
)

# httpx2/openai читают SSL_CERT_FILE из окружения; если он указывает на
# несуществующий файл (conda/VPN), импорт main падает. Подменяем на certifi.
os.environ["SSL_CERT_FILE"] = certifi.where()
os.environ.pop("SSL_CERT_DIR", None)

# Фиктивные секреты до импорта main
os.environ.setdefault("BOT_TOKEN", "123456:TEST-TOKEN-abcdefghijklmnopqrstuvwxy")
os.environ.setdefault("GROQ_API_KEY", "gsk_test_dummy_key")
os.environ.setdefault("DATABASE_URL", "postgresql://user:pass@localhost:5432/db")

_MAIN_GLOBALS = ("ADMIN_IDS", "USE_WEBHOOK", "WEBHOOK_SECRET", "METRICS_TOKEN",
                 "MODEL_NAME", "MINI_APP_URL", "PUBLIC_URL", "PORT")
_RUNTIME_GLOBALS = ("db_pool", "SENTRY_ENABLED", "SENTRY_STATUS", "MON",
                    "_RATE", "_SESSION_CACHE", "_client_err_hits", "_sentry_quota",
                    "_flags_cache", "_metrics_cache", "_health_failures",
                    "DICTATION_ROUNDS", "GROUP_QUIZ", "LAST_VOICE", "INLINE_CACHE")

def _snap(mod, names):
    out = {}
    for n in names:
        v = getattr(mod, n)
        out[n] = copy.copy(v) if isinstance(v, set | dict | list) else v
    return out

class FakeTx:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class FakeConn:
    """Поддельное соединение asyncpg: маршруты по SQL + очереди + журнал запросов."""

    def __init__(self):
        self.fetch_result = []
        self.fetchrow_result = None
        self.fetchval_result = None
        self.execute_result = "UPDATE 1"
        self.fetch_queue = []
        self.fetchrow_queue = []
        self.fetchval_queue = []
        self.routes = []
        self.queries = []

    def route(self, sql_part: str, result, kind: str = "fetchrow"):
        """Upsert: повторный вызов с тем же SQL заменяет ответ, а не добавляет второй."""
        part = sql_part.lower()
        self.routes = [(p, k, r) for p, k, r in self.routes if not (p == part and k == kind)]
        self.routes.append((part, kind, result))
        return self

    def _rec(self, kind, q, args):
        self.queries.append((kind, " ".join(q.split()), args))

    def _routed(self, kind, q):
        low = q.lower()
        for part, k, res in self.routes:
            if k == kind and part in low:
                return True, res
        return False, None

    async def fetch(self, q, *a):
        self._rec("fetch", q, a)
        hit, res = self._routed("fetch", q)
        if hit:
            return res
        return self.fetch_queue.pop(0) if self.fetch_queue else self.fetch_result

    async def fetchrow(self, q, *a):
        self._rec("fetchrow", q, a)
        hit, res = self._routed("fetchrow", q)
        if hit:
            return res
        return self.fetchrow_queue.pop(0) if self.fetchrow_queue else self.fetchrow_result

    async def fetchval(self, q, *a):
        self._rec("fetchval", q, a)
        hit, res = self._routed("fetchval", q)
        if hit:
            return res
        return self.fetchval_queue.pop(0) if self.fetchval_queue else self.fetchval_result

    async def execute(self, q, *a):
        self._rec("execute", q, a)
        return self.execute_result

    async def executemany(self, q, rows):
        self._rec("executemany", q, tuple(rows))
        return None

    def transaction(self):
        return FakeTx()

class FakePool:
    def __init__(self, conn):
        self.conn = conn

    def acquire(self):
        conn = self.conn

        class _Ctx:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, *a):
                return False

        return _Ctx()

    async def close(self):
        return None


UID = 952190739


@pytest.fixture(autouse=True)
def _clean_global_state():
    """Очищает глобальные словари rate-limit и сессий между тестами, чтобы не было 429."""
    runtime._RATE.clear()
    runtime._SESSION_CACHE.clear()
    if hasattr(main, "_client_err_hits"):
        runtime._client_err_hits.clear()
    if hasattr(main, "_sentry_quota"):
        runtime._sentry_quota.update({"day": "", "count": 0})
    yield
    runtime._RATE.clear()
    runtime._SESSION_CACHE.clear()


@pytest.fixture
def conn(monkeypatch):
    c = FakeConn()
    # user_local_day() вызывается почти в каждом «дневном» эндпоинте (challenge, reminder и т.д.)
    c.route("select tz_offset", {"tz_offset": 3})
    monkeypatch.setattr(runtime, "db_pool", FakePool(c))
    return c


@pytest.fixture
def client(conn, monkeypatch, _clean_global_state):
    from fastapi.testclient import TestClient

    token, _ = main.make_session_token(UID)

    monkeypatch.setattr(main, "ADMIN_IDS", {UID})
    main.api.dependency_overrides[main.require_user] = lambda: UID
    main.cache_session(token, UID)  # <-- используем token

    with TestClient(main.api, headers={"Authorization": f"Bearer {token}"}) as c:  # <-- используем token
        yield c

    main.api.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def _restore_globals():
    saved_m = _snap(main, _MAIN_GLOBALS)
    saved_r = _snap(runtime, _RUNTIME_GLOBALS)
    import sentry_sdk
    # глобальный клиент без транспорта: тесты не доставляют события в сеть,
    # даже если DSN пришёл из окружения машины или из init в соседнем тесте
    sentry_sdk.init(dsn="")
    yield
    for n, v in saved_m.items():
        setattr(main, n, v)
    for n, v in saved_r.items():
        setattr(runtime, n, v)

SETTINGS_ROW = {
    "user_id": UID, "tz_offset": 3, "reminders_enabled": True, "reminder_hour": 19,
    "last_notified": None, "audio_enabled": True, "audio_morning": 8, "audio_evening": 20,
    "last_audio_morning": None, "last_audio_evening": None,
    "wordday_enabled": True, "wordday_hour": 9, "last_wordday": None,
    "report_enabled": True, "report_hour": 18, "last_report_week": None,
    "last_report_month": None, "display_name": "Dima", "goal_words": 500,
}


class FakeBot:
    def __init__(self):
        self.sent = []
        self.voices = []
        self.photos = []
        self.actions = []
        self.edited = []
        self.get_file = AsyncMock(return_value=SimpleNamespace(file_path="x.ogg"))
        self.send_message = AsyncMock(side_effect=self._send)

    async def _send(self, chat_id, text, **kwargs):
        self.sent.append((chat_id, text))
        outer = self

        class _M:
            message_id = len(outer.sent)

            async def edit_text(self, t, **k):
                outer.edited.append(t)

        return _M()

    async def send_voice(self, chat_id, voice, **kw):
        self.voices.append((chat_id, kw.get("caption")))

    async def send_photo(self, chat_id, photo, **kw):
        self.photos.append((chat_id, kw.get("caption")))

    async def send_chat_action(self, chat_id, action):
        self.actions.append(action)

    async def get_file(self, file_id):
        return SimpleNamespace(file_path="voice.ogg")

    async def download_file(self, path, destination=None):
        return io.BytesIO(b"ogg")

    async def set_webhook(self, **kw):
        return True

    async def delete_webhook(self, **kw):
        return True


class FakeMessage:
    _seq = 0

    def __init__(self, text="", uid=UID, chat_id=None, chat_type="private", bot=None):
        FakeMessage._seq += 1
        self.message_id = FakeMessage._seq
        self.text = text
        self.from_user = SimpleNamespace(id=uid, first_name="Dima", full_name="Dima")
        self.chat = SimpleNamespace(id=chat_id if chat_id is not None else uid, type=chat_type)
        if bot is None:
            from core import bot_app
            bot = bot_app.bot
        self.bot = bot
        self.voice = SimpleNamespace(file_id="v1")
        self.answers, self.voices, self.photos, self.markups, self.edits = [], [], [], [], []

    async def answer(self, text, **kw):
        self.answers.append(text)
        self.markups.append(kw.get("reply_markup"))
        return self

    async def answer_voice(self, voice, **kw):
        self.voices.append(kw.get("caption"))
        return self

    async def answer_photo(self, photo, **kw):
        self.photos.append(kw.get("caption"))
        return self

    async def edit_text(self, text, **kw):
        self.edits.append(text)
        return self

    async def edit_reply_markup(self, **kw):
        return None

    async def delete(self):
        return None


class FakeState:
    def __init__(self, data=None):
        self._data = dict(data or {})
        self._state = None

    async def clear(self):
        self._data, self._state = {}, None

    async def set_state(self, s):
        self._state = s

    async def get_state(self):
        return self._state

    async def update_data(self, **kw):
        self._data.update(kw)

    async def get_data(self):
        return dict(self._data)


class FakeCallback:
    def __init__(self, data, uid=UID, message=None):
        self.data = data
        self.from_user = SimpleNamespace(id=uid, first_name="Dima")
        self.message = message or FakeMessage()
        self.answers = []

    async def answer(self, text=None, **kw):
        self.answers.append(text)


class FakeInlineQuery:
    def __init__(self, query="", uid=UID):
        self.query = query
        self.from_user = SimpleNamespace(id=uid)
        self.results, self.kwargs = None, None

    async def answer(self, results, **kw):
        self.results, self.kwargs = results, kw


@pytest.fixture
def tg(monkeypatch):
    fake = FakeBot()
    # Патчим оба места: и оригинал в core.bot_app, и ре-экспорт в main.
    # Иначе хендлеры, использующие `bot` напрямую из globals main.py,
    # пойдут в настоящий Bot → aiohttp → "Event loop is closed".
    monkeypatch.setattr(bot_app, "bot", fake)
    monkeypatch.setattr(main, "bot", fake)
    return fake


@pytest.fixture
def llm(monkeypatch):
    async def fake_chat(messages, **kw):
        fake_chat.calls.append((messages, kw))
        return fake_chat.response

    fake_chat.calls, fake_chat.response = [], "물 — вода"
    monkeypatch.setattr(main, "cached_chat", fake_chat)
    return fake_chat


@pytest.fixture
def settings(conn):
    conn.fetchrow_result = dict(SETTINGS_ROW)
    return conn

def run(coro):
    return asyncio.run(coro)
