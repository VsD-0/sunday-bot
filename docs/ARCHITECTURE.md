# Архитектура Sunday Bot

## Слои

- `core/` — чистые утилиты (text, srs, parsers, particles, calendar, scoring, misc, media),
  состояние (`runtime`), точки входа (`api_app`, `bot_app`, `scheduler_app`).
- `data/` — контентные константы (темы, паки, дорамы, праздники, частицы).
- `services/` — БД (`db`), отчёты (`reports`), фоновые задачи (`jobs`).
- `main.py` — middleware, auth, эндпоинты, хендлеры, wiring.

## Правила

1. Изменяемое состояние живёт только в `core/runtime.py`; читать как `runtime.X` в момент вызова.
2. Объекты, подменяемые в тестах (`bot`, `dp`, `api`), читать через атрибут модуля-владельца,
   а не через `from ... import` — иначе monkeypatch не долетает.
3. Тихий `except` обязан нести маркер `# намеренно глушим: <причина>`;
   неожиданные отказы — `logging.debug` (не `error`, чтобы не плодить события Sentry).
4. Каждая функция в `main.py` — с docstring (проверяется pre-commit).
5. Временные окна и лимиты — именованные константы, не литералы.
6. Переносы кода — только аддитивные и идемпотентные; авто-сплиттер в `tools/_deprecated/`.

## Проверки

- `python tools/audit_main.py` — все счётчики должны быть нулями.
- pre-commit: ruff, whitespace/EOF, secret scan, `pytest --collect-only`, docstrings в `main.py`.
- CI: полный pytest + coverage-гейт 80%.
- Модуль с 0% в coverage-отчёте — сигнал сироты: либо подключить, либо удалить.
