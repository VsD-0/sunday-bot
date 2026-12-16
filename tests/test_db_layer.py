from datetime import UTC, datetime, timedelta

import main
from conftest import run
from core import bot_app
from services import achievements, db


def test_save_message_writes_history(conn):
    run(db.save_message(1, "user", "привет"))
    assert any(k == "execute" and "INSERT INTO history" in q for k, q, _ in conn.queries)


def test_history_is_reversed_to_chronological(conn):
    conn.fetch_result = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}]
    assert [m["content"] for m in run(db.get_history_messages(1))] == ["b", "a"]


def test_save_word_returns_id(conn):
    conn.fetchrow_result = {"id": 7}
    assert run(db.save_word(1, "물", "вода", "food", 1)) == 7


def test_save_word_none_when_no_row(conn):
    conn.fetchrow_result = None
    assert run(db.save_word(1, "물", "вода")) is None


def test_get_due_words_tuples(conn):
    conn.fetch_result = [{"id": 1, "word": "물", "translation": "вода", "interval": 2}]
    assert run(db.get_due_words(1)) == [(1, "물", "вода", 2)]


def test_update_srs_success(conn):
    conn.fetchrow_result = {"interval": 1, "ef": 2.5, "reps": 0, "mistakes": 0}
    res = run(db.update_srs(1, 5, 5))
    assert res["reps"] == 1 and res["interval"] == 1 and res["mistakes"] == 0


def test_update_srs_failure_increments_mistakes(conn):
    conn.fetchrow_result = {"interval": 6, "ef": 2.5, "reps": 2, "mistakes": 1}
    res = run(db.update_srs(1, 5, 1))
    assert res["reps"] == 0 and res["interval"] == 1 and res["mistakes"] == 2


def test_update_srs_missing_word(conn):
    conn.fetchrow_result = None
    assert run(db.update_srs(1, 999, 5)) is None


def test_bump_activity_upserts(conn):
    run(db.bump_activity(1, 3))
    assert any("INSERT INTO activity" in q for _, q, _ in conn.queries)


def test_active_streak_counts_consecutive(conn):
    today = datetime.now(UTC).date()
    conn.fetch_result = [{"day": today}, {"day": today - timedelta(days=1)}]
    assert run(db._active_streak(conn, 1)) == 2


def test_active_streak_zero_when_gap(conn):
    old = datetime.now(UTC).date() - timedelta(days=5)
    conn.fetch_result = [{"day": old}]
    assert run(db._active_streak(conn, 1)) == 0


def test_active_streak_empty(conn):
    conn.fetch_result = []
    assert run(db._active_streak(conn, 1)) == 0


def test_context_words_roundtrip(conn):
    run(db.push_context_word(1, "물", "вода"))
    assert sum(1 for _, q, _ in conn.queries if "context_words" in q) == 2
    conn.fetch_result = [{"word": "물", "translation": "вода"}]
    assert run(db.get_context_words(1)) == [{"word": "물", "translation": "вода"}]


def test_snapshot_today(conn):
    conn.fetchval_queue = [5, 10]
    assert run(db.snapshot_today(1)) == (5, 10)


def test_mastered_pace_estimate_without_snapshots(conn):
    conn.fetch_result = []
    conn.fetchval_result = 28
    pace, window, source = run(db.mastered_pace(1))
    assert pace == 1.0 and window == 28 and source == "estimate"


def test_session_beat_starts_new_session(conn):
    conn.fetchrow_result = None
    conn.fetchval_result = 42
    run(main.session_beat(1, "app"))
    assert any("INSERT INTO sessions" in q for _, q, _ in conn.queries)


def test_session_beat_extends_existing(conn):
    conn.fetchrow_result = {"session_id": 42, "last_beat": datetime.now(UTC)}
    run(main.session_beat(1, "app"))
    assert any("UPDATE sessions" in q for _, q, _ in conn.queries)


def test_bump_skill_insert_then_update(conn):
    conn.fetchrow_result = None
    run(db.bump_skill(1, "grammar", correct=True))
    assert any("INSERT INTO skill_points" in q for _, q, _ in conn.queries)
    conn.queries.clear()
    conn.fetchrow_result = {"attempts": 3, "correct": 2, "points": 0, "best": 0}
    run(db.bump_skill(1, "grammar", correct=False))
    assert any("UPDATE skill_points" in q for _, q, _ in conn.queries)


def test_record_dictation_round(conn):
    run(db.record_dictation_round(1, True))
    assert any("dictation_stats" in q for _, q, _ in conn.queries)


def test_achievements_all_locked(conn):
    conn.fetch_result = []
    conn.fetchval_result = 0
    res = run(achievements.evaluate_achievements(1))
    assert len(res) == len(main.ACHIEVEMENTS)
    assert all(not a["unlocked"] for a in res)


def test_achievements_unlock_notifies(conn, monkeypatch):
    from unittest.mock import AsyncMock

    sent = AsyncMock()
    monkeypatch.setattr(bot_app.bot, "send_message", sent)
    conn.fetch_result = []
    conn.fetchval_result = 100
    res = run(achievements.evaluate_achievements(1))
    assert any(a["unlocked"] for a in res)
    assert sent.await_count >= 1
