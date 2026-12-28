"""Единый владелец изменяемого состояния (фича 68, фаза 2a).

Все модули читают состояние как runtime.<name> в момент вызова,
поэтому monkeypatch.setattr(runtime, ...) долетает до всех потребителей.
Инициализаторы остаются в main.py — скрипт переписывает их в runtime.<name> = ...
"""
from __future__ import annotations

from collections import defaultdict, deque
from typing import Any

db_pool: Any = None

_RATE: dict = defaultdict(deque)
_SESSION_CACHE: dict[str, tuple[int, float]] = {}  # token -> (user_id, monotonic expiry)
_client_err_hits: dict[str, list[float]] = {}  # key -> timestamps последних клиентских ошибок
_sentry_quota: dict = {"day": "", "count": 0}
_flags_cache: dict = {"ts": 0.0, "data": {}}
_metrics_cache: dict = {"ts": 0.0}
_health_failures: int = 0

DICTATION_ROUNDS: dict = {}
GROUP_QUIZ: dict = {}
LAST_VOICE: dict = {}
INLINE_CACHE: dict = {}

MON: dict = {"cons": 0, "incident": False, "db_ok": True, "last_check": None}
SENTRY_ENABLED: bool = False
SENTRY_STATUS: str = ""

BG_TASKS: set = set()

GROUP_LOCKS: dict = {}
