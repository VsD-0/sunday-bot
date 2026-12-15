"""Pydantic-схемы тел запросов (фича 67).

Правило: эндпоинты принимают типизированные модели, а не data: dict.
Ошибки типов и пропущенные обязательные поля -> 422 автоматически (FastAPI).
Бизнес-правила (400/403/404) остаются в эндпоинтах.
"""
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class UpdateSRSRequest(BaseModel):
    word_id: int
    is_correct: bool
    almost: bool = False
    response_ms: float | None = None


class ImportWord(BaseModel):
    model_config = ConfigDict(extra="ignore")

    word: str
    translation: str
    # legacy-импорт (CSV/старые JSON) шлёт числа строками ("1", "2.5", "да") —
    # нормализацию делает _parse_import_word, поэтому типы мягкие
    interval: int | str | None = None
    next_review: str | None = None
    topic: str | None = None
    synonyms: Any = None
    antonyms: Any = None
    level: int | str | None = None
    fav: bool | str | int | None = None
    ef: float | str | None = None
    reps: int | str | None = None


class ImportRequest(BaseModel):
    words: list[ImportWord]
    mode: Literal["merge", "replace"] = "merge"


class DictationCheckRequest(BaseModel):
    round_id: str
    answer: str = ""
    index: int | None = None


class CircleCreateRequest(BaseModel):
    title: str = ""


class CircleJoinRequest(BaseModel):
    code: str = ""


class CircleNameRequest(BaseModel):
    name: str = ""


class SetFavRequest(BaseModel):
    word_id: int
    fav: bool = False


class SetLevelRequest(BaseModel):
    word_id: int
    auto: bool = False
    level: int | str | None = None


class SetTopicRequest(BaseModel):
    word_id: int
    topic: str | None = None


class SetRelationsRequest(BaseModel):
    word_id: int
    synonyms: Any = None
    antonyms: Any = None


class ParticleAnswerRequest(BaseModel):
    correct: bool = False


class PronunciationScoreRequest(BaseModel):
    score: int = 0


class ForecastGoalRequest(BaseModel):
    goal: int = 0


class DramaLearnRequest(BaseModel):
    drama_id: str
    limit: int = Field(default=0, ge=0)


class SeasonLearnRequest(BaseModel):
    holiday_id: str
    limit: int = Field(default=0, ge=0)


class PackLearnRequest(BaseModel):
    pack_id: str
    limit: int = Field(default=0, ge=0)


class FlagSetRequest(BaseModel):
    key: str
    description: str = ""
    enabled: bool = True
    rollout: int = Field(default=100, ge=0, le=100)

    @field_validator("key")
    @classmethod
    def _key_slug(cls, v: str) -> str:
        v = (v or "").strip().lower()
        if not re.fullmatch(r"[a-z0-9_]{1,40}", v):
            raise ValueError("key: латиница/цифры/_, до 40 символов")
        return v

    @field_validator("description")
    @classmethod
    def _desc_strip(cls, v: str) -> str:
        return (v or "").strip()[:200]


class ClientErrorRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    message: str = ""
    name: str | None = None
    level: str | None = None
    user_id: int | str | None = None
    release: str | None = None
    environment: str | None = None
    stack: str | None = None
    breadcrumbs: list[dict[str, Any]] | None = None
    extra: dict[str, Any] | None = None
    page: str | None = None
    ts: str | None = None


class VideoPinRequest(BaseModel):
    lesson_id: str
    url: str
    title: str = ""


class AuthRequest(BaseModel):
    init_data: str = ""

class LearnTopicRequest(BaseModel):
    topic: str | None = None
