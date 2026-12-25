from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import main
from conftest import run
from core import bot_app, runtime


def local_hour(offset=3):
    return (datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=offset)).hour


def test_run_api_reads_port(monkeypatch):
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


def test_main_webhook_and_polling_branches(monkeypatch):
    monkeypatch.setattr(main, "init_db", AsyncMock())
    monkeypatch.setattr(main, "run_api", AsyncMock())
    monkeypatch.setattr(main, "scheduler", SimpleNamespace(
        add_job=lambda *a, **kw: None, start=lambda: None, running=False))
    monkeypatch.setattr(bot_app.bot, "set_webhook", AsyncMock())
    monkeypatch.setattr(bot_app.bot, "delete_webhook", AsyncMock())
    monkeypatch.setattr(bot_app.dp, "start_polling", AsyncMock())

    monkeypatch.setattr(main, "USE_WEBHOOK", True)
    monkeypatch.setattr(main, "PUBLIC_URL", "https://example.org")
    run(main.main())
    bot_app.bot.set_webhook.assert_awaited()

    monkeypatch.setattr(main, "USE_WEBHOOK", False)
    run(main.main())
    bot_app.bot.delete_webhook.assert_awaited()
    bot_app.dp.start_polling.assert_awaited()


def test_watchdog_incident_and_recovery(conn, tg, monkeypatch):
    monkeypatch.setattr(main, "ADMIN_IDS", {952190739})
    monkeypatch.setattr(runtime, "MON", {"cons": 0, "incident": False, "db_ok": True, "last_check": None})

    async def boom(*a, **kw):
        raise RuntimeError("db down")

    conn.fetchval = boom
    run(main.monitor_watchdog())
    assert runtime.MON["cons"] == 1 and not runtime.MON["incident"]
    run(main.monitor_watchdog())
    assert runtime.MON["incident"] and any("🚨" in t for _, t in tg.sent)

    async def ok(*a, **kw):
        return 1

    conn.fetchval = ok
    run(main.monitor_watchdog())
    assert runtime.MON["db_ok"] and not runtime.MON["incident"]
    assert any("восстановлен" in t for _, t in tg.sent)


def test_reminder_texts_all_branches(conn, tg, monkeypatch):
    monkeypatch.setattr(main, "MINI_APP_URL", "https://app")
    hour = local_hour()
    conn.fetch_result = [{"user_id": i, "tz_offset": 3, "reminder_hour": hour,
                          "reminders_enabled": True, "last_notified": None} for i in (1, 2, 3, 4)]
    conn.fetchval_queue = [5, 5, 0, 0]
    conn.fetchrow_queue = [None, {"completed": 3}, None, {"completed": 3}]
    run(main.send_daily_reminders())
    texts = [t for _, t in tg.sent]
    assert len(texts) == 4
    assert "челлендж 🏆" in texts[0]
    assert "уже пройден" in texts[1]
    assert "Слов на повторение нет" in texts[2]
    assert "всё сделано" in texts[3]
