import asyncio
import os
import sys

import certifi
import pytest

# Корень репозитория в sys.path, чтобы тесты могли `import main`
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main  # noqa: E402

# httpx2/openai читают SSL_CERT_FILE из окружения; если он указывает на
# несуществующий файл (conda/VPN), импорт main падает. Подменяем на certifi.
os.environ["SSL_CERT_FILE"] = certifi.where()
os.environ.pop("SSL_CERT_DIR", None)

# Фиктивные секреты до импорта main
os.environ.setdefault("BOT_TOKEN", "123456:TEST-TOKEN-abcdefghijklmnopqrstuvwxy")
os.environ.setdefault("GROQ_API_KEY", "gsk_test_dummy_key")
os.environ.setdefault("DATABASE_URL", "postgresql://user:pass@localhost:5432/db")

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
    """Rate-limit, сессии и квоты — модульные глобалы; изолируем каждый тест."""
    def reset():
        main._RATE.clear()
        main._SESSION_CACHE.clear()
        main._client_err_hits.clear()
        main._sentry_quota.update({"day": "", "count": 0})
    reset()
    yield
    reset()


@pytest.fixture
def conn(monkeypatch):
    c = FakeConn()
    c.route("select tz_offset", {"tz_offset": 3})
    monkeypatch.setattr(main, "db_pool", FakePool(c))
    return c


@pytest.fixture
def client(conn, monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setattr(main, "ADMIN_IDS", {UID})
    main.api.dependency_overrides[main.require_user] = lambda: UID
    main.cache_session("test-token", UID)
    with TestClient(main.api, headers={"Authorization": "Bearer test-token"}) as c:
        yield c
    main.api.dependency_overrides.clear()


def run(coro):
    return asyncio.run(coro)
