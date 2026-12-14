"""SQLAlchemy-модели — единый источник правды о схеме БД."""
from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    SmallInteger,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


class UserSettings(Base):
    __tablename__ = "user_settings"
    user_id = Column(BigInteger, primary_key=True)
    reminders_enabled = Column(Boolean, nullable=False, default=True)
    reminder_hour = Column(Integer, nullable=False, default=19)
    tz_offset = Column(Integer, nullable=False, default=3)
    last_notified = Column(Date)
    wordday_enabled = Column(Boolean, nullable=False, default=True)
    wordday_hour = Column(Integer, nullable=False, default=9)
    last_wordday = Column(Date)
    display_name = Column(Text)
    report_enabled = Column(Boolean, nullable=False, default=True)
    report_hour = Column(Integer, nullable=False, default=18)
    last_report_week = Column(Text)
    last_report_month = Column(Text)
    goal_words = Column(Integer, nullable=False, default=500)
    audio_enabled = Column(Boolean, nullable=False, default=True)
    audio_morning = Column(Integer, nullable=False, default=8)
    audio_evening = Column(Integer, nullable=False, default=20)
    last_audio_morning = Column(Date)
    last_audio_evening = Column(Date)


class Vocabulary(Base):
    __tablename__ = "vocabulary"
    __table_args__ = (
        UniqueConstraint("user_id", "word"),
        Index("idx_vocabulary_user_topic", "user_id", "topic"),
        Index("idx_vocabulary_user_level", "user_id", "level"),
        Index("idx_vocabulary_user_fav", "user_id", "fav", postgresql_where=text("fav")),
    )
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, nullable=False)
    word = Column(Text, nullable=False)
    translation = Column(Text, nullable=False)
    interval = Column(Integer, default=1)
    next_review = Column(DateTime)
    topic = Column(Text)
    synonyms = Column(Text)
    antonyms = Column(Text)
    level = Column(SmallInteger)
    fav = Column(Boolean, nullable=False, default=False)
    senses = Column(Text)
    mistakes = Column(Integer, nullable=False, default=0)
    ef = Column(Float, nullable=False, default=2.5)
    reps = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

class History(Base):
    __tablename__ = "history"
    __table_args__ = (
        Index("idx_history_user_timestamp", "user_id", "timestamp"),
    )
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, nullable=False)
    role = Column(Text, nullable=False)
    content = Column(Text, nullable=False)
    timestamp = Column(DateTime, server_default=func.now())


class Examples(Base):
    __tablename__ = "examples"
    __table_args__ = (
        UniqueConstraint("word_id", "kr"),
        Index("idx_examples_word", "word_id"),
    )
    id = Column(BigInteger, primary_key=True, autoincrement=True)
    word_id = Column(Integer, ForeignKey("vocabulary.id", ondelete="CASCADE"), nullable=False)
    kr = Column(Text, nullable=False)
    ru = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class WordOfDay(Base):
    __tablename__ = "word_of_day"
    __table_args__ = (UniqueConstraint("user_id", "day"),)
    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, nullable=False)
    day = Column(Date, nullable=False)
    word = Column(Text, nullable=False)
    translation = Column(Text, nullable=False)
    etymology = Column(Text, nullable=False, server_default="")
    culture = Column(Text, nullable=False, server_default="")
    example_kr = Column(Text, nullable=False, server_default="")
    example_ru = Column(Text, nullable=False, server_default="")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class Activity(Base):
    __tablename__ = "activity"
    __table_args__ = (PrimaryKeyConstraint("user_id", "day"),)
    user_id = Column(BigInteger, nullable=False)
    day = Column(Date, nullable=False)
    actions = Column(Integer, nullable=False, default=0)


class Achievements(Base):
    __tablename__ = "achievements"
    __table_args__ = (PrimaryKeyConstraint("user_id", "key"),)
    user_id = Column(BigInteger, nullable=False)
    key = Column(Text, nullable=False)
    unlocked_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class DictationStats(Base):
    __tablename__ = "dictation_stats"
    user_id = Column(BigInteger, primary_key=True)
    total_rounds = Column(Integer, nullable=False, default=0)
    perfect_rounds = Column(Integer, nullable=False, default=0)


class ContextWords(Base):
    __tablename__ = "context_words"
    __table_args__ = (
        Index("idx_context_user", "user_id", "created_at", "id"),
    )
    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, nullable=False)
    word = Column(Text, nullable=False)
    translation = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ExamResults(Base):
    __tablename__ = "exam_results"
    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, nullable=False)
    day = Column(Date, nullable=False, server_default=text("(now() AT TIME ZONE 'UTC')::date"))
    score = Column(Float, nullable=False)
    total = Column(Integer, nullable=False)
    percent = Column(Integer, nullable=False)


class GroupQuizStats(Base):
    __tablename__ = "group_quiz_stats"
    user_id = Column(BigInteger, primary_key=True)
    rounds = Column(Integer, nullable=False, default=0)
    correct = Column(Integer, nullable=False, default=0)
    wins = Column(Integer, nullable=False, default=0)


class LlmCache(Base):
    __tablename__ = "llm_cache"
    key = Column(Text, primary_key=True)
    response = Column(Text, nullable=False)
    hits = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class CultureNotes(Base):
    __tablename__ = "culture_notes"
    word = Column(Text, primary_key=True)
    speech = Column(Text, nullable=False, server_default="mixed")
    note = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class VideoPins(Base):
    __tablename__ = "video_pins"
    lesson_id = Column(Text, primary_key=True)
    url = Column(Text, nullable=False)
    title = Column(Text, nullable=False, server_default="")
    added_by = Column(BigInteger)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class FeatureFlags(Base):
    __tablename__ = "feature_flags"
    key = Column(Text, primary_key=True)
    description = Column(Text, nullable=False, server_default="")
    enabled = Column(Boolean, nullable=False, default=True)
    rollout = Column(Integer, nullable=False, default=100)
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class DramaScenes(Base):
    __tablename__ = "drama_scenes"
    __table_args__ = (PrimaryKeyConstraint("user_id", "word"),)
    user_id = Column(BigInteger, nullable=False)
    word = Column(Text, nullable=False)
    drama_id = Column(Text, nullable=False)
    episode = Column(Text, nullable=False, server_default="")
    line_kr = Column(Text, nullable=False, server_default="")
    line_ru = Column(Text, nullable=False, server_default="")
    scene = Column(Text, nullable=False, server_default="")


class SeasonPush(Base):
    __tablename__ = "season_push"
    __table_args__ = (PrimaryKeyConstraint("user_id", "holiday_id", "year"),)
    user_id = Column(BigInteger, nullable=False)
    holiday_id = Column(Text, nullable=False)
    year = Column(Integer, nullable=False)


class FriendCircles(Base):
    __tablename__ = "friend_circles"
    id = Column(Integer, primary_key=True, autoincrement=True)
    code = Column(Text, unique=True, nullable=False)
    title = Column(Text, nullable=False, server_default="")
    owner_id = Column(BigInteger)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class CircleMembers(Base):
    __tablename__ = "circle_members"
    __table_args__ = (PrimaryKeyConstraint("circle_id", "user_id"),)
    circle_id = Column(Integer, ForeignKey("friend_circles.id", ondelete="CASCADE"), nullable=False)
    user_id = Column(BigInteger, nullable=False)
    joined_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class GoalSnapshot(Base):
    __tablename__ = "goal_snapshot"
    __table_args__ = (PrimaryKeyConstraint("user_id", "day"),)
    user_id = Column(BigInteger, nullable=False)
    day = Column(Date, nullable=False)
    mastered = Column(Integer, nullable=False, default=0)
    total = Column(Integer, nullable=False, default=0)


class Sessions(Base):
    __tablename__ = "sessions"
    __table_args__ = (
        Index("idx_sessions_user_started", "user_id", "started_at"),
    )
    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, nullable=False)
    platform = Column(Text, nullable=False, server_default="app")
    started_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    ended_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    seconds = Column(Integer, nullable=False, default=0)


class SessionState(Base):
    __tablename__ = "session_state"
    __table_args__ = (PrimaryKeyConstraint("user_id", "platform"),)
    user_id = Column(BigInteger, nullable=False)
    platform = Column(Text, nullable=False)
    session_id = Column(BigInteger, nullable=False)
    last_beat = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class SkillPoints(Base):
    __tablename__ = "skill_points"
    __table_args__ = (PrimaryKeyConstraint("user_id", "skill"),)
    user_id = Column(BigInteger, nullable=False)
    skill = Column(Text, nullable=False)
    points = Column(Integer, nullable=False, default=0)
    attempts = Column(Integer, nullable=False, default=0)
    correct = Column(Integer, nullable=False, default=0)
    best = Column(Integer, nullable=False, default=0)
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class UserChallenge(Base):
    __tablename__ = "user_challenge"
    __table_args__ = (PrimaryKeyConstraint("user_id", "day"),)
    user_id = Column(BigInteger, nullable=False)
    day = Column(Date, nullable=False)
    completed = Column(Integer, nullable=False, default=0)
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
