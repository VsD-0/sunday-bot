from db_models import Base


def test_all_tables_present():
    expected = {
        "user_settings", "vocabulary", "history", "examples", "word_of_day",
        "activity", "achievements", "dictation_stats", "context_words",
        "exam_results", "group_quiz_stats", "llm_cache", "culture_notes",
        "video_pins", "feature_flags", "drama_scenes", "season_push",
        "friend_circles", "circle_members", "goal_snapshot", "sessions",
        "session_state", "skill_points", "user_challenge",
    }
    assert expected.issubset(set(Base.metadata.tables.keys()))


def test_user_id_is_bigint_everywhere():
    for name, tbl in Base.metadata.tables.items():
        if "user_id" in tbl.c:
            assert str(tbl.c["user_id"].type) in ("BIGINT", "BigInteger"), name
