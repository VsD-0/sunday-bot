"""Структурированное логирование (фича 70).

JSON-строки для продакшена (Render / любой log-агрегатор),
человекочитаемый текст локально (LOG_FORMAT=text).
Контекст запроса пробрасывается через contextvars.
"""
import json
import logging
import sys
from contextvars import ContextVar
from datetime import UTC, datetime

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
user_id_var: ContextVar[int | None] = ContextVar("user_id", default=None)

_RESERVED = set(logging.LogRecord("", 0, "", 0, "", None, None).__dict__) | {
    "message", "asctime", "taskName",
}
_REDACT = ("token", "secret", "password", "authorization", "dsn", "api_key")


class JsonFormatter(logging.Formatter):
    def __init__(self, service: str = "sunday-bot", release: str = "dev", environment: str = "local"):
        super().__init__()
        self.service = service
        self.release = release
        self.environment = environment

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "event": getattr(record, "event", "log"),
            "message": record.getMessage(),
            "service": self.service,
            "release": self.release,
            "environment": self.environment,
        }
        rid = request_id_var.get()
        uid = user_id_var.get()
        if rid:
            payload["request_id"] = rid
        if uid is not None:
            payload["user_id"] = uid
        for key, value in record.__dict__.items():
            if key in _RESERVED or key.startswith("_"):
                continue
            if any(s in key.lower() for s in _REDACT):
                value = "[REDACTED]"
            payload[key] = value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


def setup_logging(settings) -> None:
    root = logging.getLogger()
    root.setLevel(settings.log_level.upper())
    for h in list(root.handlers):
        root.removeHandler(h)
    handler = logging.StreamHandler(sys.stdout)
    if settings.log_format == "json":
        handler.setFormatter(JsonFormatter(
            release=(settings.sentry_release or settings.render_git_commit[:7] or "dev"),
            environment=settings.sentry_environment,
        ))
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(handler)
    for noisy in ("uvicorn.access", "httpx", "httpcore", "asyncio"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
