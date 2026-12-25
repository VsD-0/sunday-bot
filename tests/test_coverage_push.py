from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import main
from conftest import UID, FakeMessage, FakeState, run
from core import bot_app, runtime
from services import db, jobs, reports


class FrozenSunday(datetime):
    """Воскресенье 06.12.2026, 18:00 UTC → локально 21:00 при tz=3."""

    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 6, 18, 0, 0)


REPORT = {"days": 7, "new_words": 1, "mastered": 2, "actions": 3, "active_days": 4,
          "avg_per_day": 1.0, "streak": 5, "weak": [], "time_seconds": 60}


def test_weekly_reports_both_modes(conn, tg, monkeypatch):
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 6, 18, 0, 0)  # воскресенье

    # Патчим datetime в том модуле, где функция реально его использует
    monkeypatch.setattr(jobs, "datetime", Frozen)
    monkeypatch.setattr(reports, "compute_report", AsyncMock(return_value=REPORT))
    monkeypatch.setattr(reports, "forecast_line", AsyncMock(return_value="прогноз"))
    conn.fetch_result = [{"user_id": 7, "tz_offset": 3, "report_hour": 21,
                          "report_enabled": True, "last_report_week": None,
                          "last_report_month": None}]
    run(jobs.send_weekly_reports())
    assert len(tg.sent) == 2  # месячный + недельный
    joined = " ".join(q for _, q, _ in conn.queries)
    assert "last_report_month" in joined and "last_report_week" in joined


def test_weekly_reports_skips_non_sunday(conn, tg, monkeypatch):
    class FrozenMonday(FrozenSunday):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 7, 18, 0, 0)

    monkeypatch.setattr(main, "datetime", FrozenMonday)
    conn.fetch_result = [{"user_id": 1, "tz_offset": 3, "report_hour": 21,
                          "report_enabled": True, "last_report_week": None, "last_report_month": None}]
    run(jobs.send_weekly_reports())
    assert tg.sent == []


def test_circles_create_retries_then_succeeds(client, conn):
    state = {"n": 0}

    async def flaky(*a, **k):
        state["n"] += 1
        if state["n"] == 1:
            raise RuntimeError("duplicate code")
        return 7

    conn.fetchval = flaky
    r = client.post("/api/circles/create", json={"title": "т"}).json()
    assert r["circle_id"] == 7 and state["n"] == 2


def test_circles_create_gives_up_after_retries(client, conn):
    async def boom(*a, **k):
        raise RuntimeError("duplicate code")

    conn.fetchval = boom
    assert client.post("/api/circles/create", json={"title": "т"}).status_code == 500


def test_broadcast_progress_and_failures(conn, tg, monkeypatch):
    monkeypatch.setattr(main, "ADMIN_IDS", {UID})
    conn.fetch_result = [{"user_id": i} for i in range(1, 51)] + [{"user_id": 99}]
    real_send = tg.send_message

    async def flaky_send(chat_id, text, **kw):
        if chat_id == 99:
            raise RuntimeError("user blocked bot")
        return await real_send(chat_id, text, **kw)

    monkeypatch.setattr(tg, "send_message", flaky_send)
    m = FakeMessage("/broadcast привет")
    run(main.admin_broadcast(m))
    assert len(tg.sent) == 50 and "1 ошибок" in m.edits[-1]


def test_tts_russian_voice(client, monkeypatch):
    seen = {}

    class Comm:
        def __init__(self, text, voice, rate=None):
            seen["voice"] = voice

        async def save(self, path):
            with open(path, "wb") as f:
                f.write(b"ID3")

    monkeypatch.setattr(main.edge_tts, "Communicate", Comm)
    assert client.get("/api/tts?text=привет&lang=ru").status_code == 200
    assert seen["voice"] == "ru-RU-SvetlanaNeural"


def test_client_error_daily_cap(client, monkeypatch):
    monkeypatch.setattr(runtime, "SENTRY_ENABLED", True)
    monkeypatch.setattr(main, "sentry_quota_take", lambda: False)
    runtime._client_err_hits.clear()
    r = client.post("/api/client-error", json={"message": "x", "user_id": 1}).json()
    assert r["forwarded"] is False and r["reason"] == "daily_cap"


def test_client_error_per_user_window(client):
    runtime._client_err_hits.clear()
    for _ in range(main.CLIENT_ERR_LIMIT):
        client.post("/api/client-error", json={"message": "x", "user_id": 77})
    r = client.post("/api/client-error", json={"message": "x", "user_id": 77}).json()
    assert r["reason"] == "rate_limited"
    runtime._client_err_hits.clear()


def test_seasonal_push_idempotent(conn, tg, monkeypatch):
    monkeypatch.setattr(main, "holiday_today", lambda d: "children")
    conn.fetch_result = [{"user_id": UID, "tz_offset": 3}]
    conn.fetchval_result = 1  # уже пушили в этом году
    run(main.send_seasonal_push())
    assert tg.sent == []


def test_wordday_job_skips_already_sent(conn, tg):
    local = datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=3)
    conn.fetch_result = [{"user_id": UID, "tz_offset": 3, "wordday_hour": local.hour,
                          "wordday_enabled": True, "last_wordday": local.date()}]
    run(main.send_word_of_day())
    assert tg.sent == []


def test_voice_translate_and_next(conn, tg, monkeypatch):
    reply = AsyncMock()
    monkeypatch.setattr(main, "process_and_reply", reply)
    monkeypatch.setattr(main, "transcribe_bytes", AsyncMock(return_value="переведи вода"))
    m = FakeMessage()
    m.bot = tg
    run(main.voice_command_handler(m, FakeState()))
    reply.assert_awaited()

    monkeypatch.setattr(main, "transcribe_bytes", AsyncMock(return_value="следующее"))
    conn.fetch_result = []
    m2 = FakeMessage()
    m2.bot = tg
    run(main.voice_command_handler(m2, FakeState()))
    assert any("На сегодня всё" in a for a in m2.answers)


def test_run_migrations_ok_and_fail(monkeypatch):
    ok = SimpleNamespace(returncode=0, communicate=AsyncMock(return_value=(b"[alembic] ok\n", None)))
    monkeypatch.setattr(main.asyncio, "create_subprocess_exec", AsyncMock(return_value=ok))
    run(db.run_migrations())

    bad = SimpleNamespace(returncode=1, communicate=AsyncMock(return_value=(b"boom", None)))
    monkeypatch.setattr(main.asyncio, "create_subprocess_exec", AsyncMock(return_value=bad))
    with pytest.raises(RuntimeError):
        run(db.run_migrations())


def test_run_api_port_and_main_branches(monkeypatch):
    captured = {}

    class Srv:
        def __init__(self, config):
            captured["port"] = config.port

        async def serve(self):
            return None

    monkeypatch.setattr(main.uvicorn, "Server", Srv)
    monkeypatch.setattr(main, "PORT", 8123)
    run(main.run_api())
    assert captured["port"] == 8123

    monkeypatch.setattr(main, "init_db", AsyncMock())
    monkeypatch.setattr(main, "run_api", AsyncMock())
    monkeypatch.setattr(main, "scheduler", SimpleNamespace(
        add_job=lambda *a, **k: None, start=lambda: None, running=False))
    monkeypatch.setattr(bot_app.bot, "set_webhook", AsyncMock())
    monkeypatch.setattr(bot_app.bot, "delete_webhook", AsyncMock())
    monkeypatch.setattr(bot_app.dp, "start_polling", AsyncMock())
    monkeypatch.setattr(main, "USE_WEBHOOK", True)
    monkeypatch.setattr(main, "PUBLIC_URL", "https://example.org")
    run(main.main())
    bot_app.bot.set_webhook.assert_awaited()
    monkeypatch.setattr(main, "USE_WEBHOOK", False)
    run(main.main())
    bot_app.dp.start_polling.assert_awaited()
