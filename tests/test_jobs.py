from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import main
from conftest import run
from core import bot_app, runtime
from services import jobs


def local_hour(offset=3):
    return (datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=offset)).hour


def test_watchdog_healthy(conn):
    conn.fetchval_result = 1
    run(main.monitor_watchdog())
    assert runtime.MON["db_ok"] is True and runtime.MON["cons"] == 0


def test_watchdog_counts_failures(conn):
    async def boom(*a, **k):
        raise RuntimeError("db down")

    conn.fetchval = boom
    runtime.MON["cons"] = 0
    run(main.monitor_watchdog())
    assert runtime.MON["db_ok"] is False and runtime.MON["cons"] == 1


def test_daily_reminder_sends_once(conn, monkeypatch):
    sent = AsyncMock()
    monkeypatch.setattr(bot_app.bot, "send_message", sent)
    conn.fetch_result = [{
        "user_id": 1, "tz_offset": 3, "reminder_hour": local_hour(),
        "reminders_enabled": True, "last_notified": None,
    }]
    conn.fetchval_result = 5
    conn.fetchrow_result = None
    run(main.send_daily_reminders())
    sent.assert_awaited_once()
    assert any("last_notified" in q for _, q, _ in conn.queries)


def test_daily_reminder_skips_other_hour(conn, monkeypatch):
    sent = AsyncMock()
    monkeypatch.setattr(bot_app.bot, "send_message", sent)
    conn.fetch_result = [{
        "user_id": 1, "tz_offset": 3, "reminder_hour": (local_hour() + 5) % 24,
        "reminders_enabled": True, "last_notified": None,
    }]
    run(main.send_daily_reminders())
    sent.assert_not_awaited()


def test_wordday_job_marks_sent(conn, monkeypatch):
    monkeypatch.setattr(main, "get_or_create_wordday", AsyncMock(return_value={"word": "정"}))
    monkeypatch.setattr(main, "send_wordday_message", AsyncMock())
    conn.fetch_result = [{
        "user_id": 1, "tz_offset": 3, "wordday_hour": local_hour(),
        "wordday_enabled": True, "last_wordday": None,
    }]
    run(main.send_word_of_day())
    assert any("last_wordday" in q for _, q, _ in conn.queries)


def test_audio_repeats_job(conn, monkeypatch):
    monkeypatch.setattr(main, "send_audio_repeats_for", AsyncMock(return_value=5))
    conn.fetch_result = [{
        "user_id": 1, "tz_offset": 3, "audio_enabled": True,
        "audio_morning": local_hour(), "audio_evening": (local_hour() + 6) % 24,
        "last_audio_morning": None, "last_audio_evening": None,
    }]
    run(jobs.send_audio_repeats())
    assert any("last_audio_morning" in q for _, q, _ in conn.queries)


def test_seasonal_push_silent_on_ordinary_day(conn, monkeypatch):
    sent = AsyncMock()
    monkeypatch.setattr(bot_app.bot, "send_message", sent)
    conn.fetch_result = [{"user_id": 1, "tz_offset": 3}]
    monkeypatch.setattr(main, "holiday_today", lambda day: None)
    run(jobs.send_seasonal_push())
    sent.assert_not_awaited()
