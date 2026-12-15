"""Единая типизированная конфигурация (фича 69).

Все переменные окружения читаются здесь один раз через pydantic-settings.
main.py выставляет модульные алиасы (BOT_TOKEN, ADMIN_IDS, ...), чтобы
существующие monkeypatch-тесты продолжали работать без изменений.
Имена env совпадают с прежними (BOT_TOKEN, USE_WEBHOOK, ...), регистр не важен.
"""
from typing import Annotated

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Telegram / LLM
    bot_token: str = ""
    groq_api_key: str = ""
    model_name: str = "openai/gpt-oss-120b"

    # БД
    database_url: str = ""
    migration_database_url: str | None = None
    db_sslmode: str = "require"

    # Доступ / URL / вебхук
    admin_ids: Annotated[set[int], NoDecode] = Field(default_factory=set)
    public_url: str = ""
    mini_app_url: str = ""
    use_webhook: bool = False
    webhook_secret: str = ""
    metrics_token: str = ""

    # Sentry
    sentry_dsn: str = ""
    sentry_environment: str = "production"
    sentry_daily_cap: int = Field(default=200, ge=1)

    # Runtime
    port: int = Field(default=8000, ge=1, le=65535)
    render_git_commit: str = ""

    # Sentry (дополнительно)
    sentry_release: str = ""
    sentry_traces_sample_rate: float = Field(default=0.05, ge=0.0, le=1.0)
    sentry_client_sample_rate: float = Field(default=1.0, ge=0.0, le=1.0)
    sentry_debug: bool = False

    # Прочее
    app_version: str = "1.0.0"
    direct_db_host: str = ""
    log_format: str = "json"
    log_level: str = "INFO"

    @field_validator("admin_ids", mode="before")
    @classmethod
    def _split_ids(cls, v):
        if isinstance(v, str):
            return {int(x.strip()) for x in v.split(",") if x.strip().isdigit()}
        return v

    @field_validator("public_url", "mini_app_url", "webhook_secret", "metrics_token", mode="before")
    @classmethod
    def _strip(cls, v):
        return v.strip() if isinstance(v, str) else v

    @field_validator("sentry_traces_sample_rate", "sentry_client_sample_rate", "sentry_debug", mode="before")
    @classmethod
    def _blank_defaults(cls, v, info):
        if isinstance(v, str) and not v.strip():
            return {"sentry_traces_sample_rate": 0.05,
                    "sentry_client_sample_rate": 1.0,
                    "sentry_debug": False}[info.field_name]
        return v

    @field_validator("db_sslmode", mode="before")
    @classmethod
    def _sslmode(cls, v):
        v = v.strip() if isinstance(v, str) else v
        return v or "require"

    @field_validator("log_format")
    @classmethod
    def _fmt(cls, v: str) -> str:
        v = (v or "json").strip().lower()
        if v not in ("json", "text"):
            raise ValueError("log_format: json | text")
        return v


settings = Settings()
