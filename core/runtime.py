"""Единый владелец изменяемого состояния (фича 68, фаза 2a).

Все модули читают состояние как runtime.<name> в момент вызова,
поэтому monkeypatch.setattr(runtime, ...) долетает до всех потребителей.
Инициализаторы остаются в main.py — скрипт переписывает их в runtime.<name> = ...
"""
from __future__ import annotations

from collections import defaultdict, deque
from typing import Any

db_pool: Any = None

RATE: dict = defaultdict(deque)
SESSION_CACHE: dict[str, tuple[int, float]] = {}  # token -> (user_id, monotonic expiry)
CLIENT_ERR_HITS: dict[str, list[float]] = {}  # key -> timestamps последних клиентских ошибок
SENTRY_QUOTA: dict = {"day": "", "count": 0}
FLAGS_CACHE: dict = {"ts": 0.0, "data": {}}
METRICS_CACHE: dict = {"ts": 0.0}
HEALTH_FAILURES: int = 0

DICTATION_ROUNDS: dict[str, dict[str, Any]] = {}
GROUP_QUIZ: dict[int, dict[str, Any]] = {}
LAST_VOICE: dict = {}
INLINE_CACHE: dict = {}

MON: dict = {"cons": 0, "incident": False, "db_ok": True, "last_check": None}
SENTRY_ENABLED: bool = False
SENTRY_STATUS: str = ""

BG_TASKS: set = set()

GROUP_LOCKS: dict = {}
