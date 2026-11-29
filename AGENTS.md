# AGENTS.md — инструкции для ИИ-ассистентов

## Проект
Sunday — репетитор корейского: Telegram-бот (aiogram 3) + Mini App (однофайловый PWA) + FastAPI API в одном процессе.
- Backend: `main.py` (polling бота + uvicorn API + APScheduler), Render: https://sunday-bot-yg41.onrender.com
- Frontend: `frontend/` → GitHub Pages: https://vsd-0.github.io/sunday-bot/ (workflow `pages.yml`)
- БД: Supabase PostgreSQL, asyncpg через Session-pooler (IPv4), `statement_cache_size=0`
- LLM/STT: Groq (`openai/gpt-oss-120b`, `whisper-large-v3-turbo`); TTS: edge-tts `ko-KR-SunHiNeural`
- Владелец правит код через веб-редактор GitHub и локально (PyCharm + pre-commit); учитывать расхождения копий.

## Карта репозитория
- `main.py` — весь бэкенд: хендлеры, FSM, SRS, напоминания, API-эндпоинты (`/health`, `/api/tts`, `/api/vocabulary`, `/api/due-words`, `/api/update-srs`, `/api/stats`, `/api/version`)
- `frontend/index.html` — весь фронтенд (разметка+стили+JS), 9 вкладок; `frontend/sw.js` — Service Worker v6; `manifest.json`, `icon.svg`, `reset.html`
- `.github/workflows/`: `ci.yml` (ruff+compile+pytest), `pages.yml`, `keepalive.yml` (пинг /health каждые 10 мин), `backup-db.yml` (pg_dump по понедельникам), `dependabot-automerge.yml`, `codeql.yml`
- `tests/` — pytest-тесты текстовых утилит; `ruff.toml` — select E4,E7,E9,F,I,UP

## Инварианты (не ломать)
1. `DATABASE_URL` хранится БЕЗ `?sslmode=require` (код добавляет сам); хост — pooler `aws-0-…:5432`, прямой `db.*.supabase.co` недоступен (IPv6-only).
2. Пул asyncpg создаётся только со `statement_cache_size=0` (transaction-pooler не терпит prepared statements).
3. `user_id` во всех таблицах BIGINT (Telegram ID вне int32).
4. Service Worker: при любом изменении логики кэшей повышать `VER` в `sw.js`; навигация никогда не отдаёт голый текст, только оболочку или брендированный офлайн-шелл.
5. userId во фронте: Telegram initData → `?user_id` → localStorage → 952190739; id бота 9235360161 не использовать никогда.
6. Напоминания: cron `minute=0` каждый час, личный час пользователя = UTC + `tz_offset`, дедупликация через `last_notified`.
7. CI обязан быть зелёным (ruff + pytest); тесты импортируют `main` благодаря `sys.path` в `tests/conftest.py`.
8. Перед локальной правкой всегда `git pull --rebase`; коммиты только через pre-commit.

## Текущее состояние
Релиз v1.0.0; все workflow зелёные; деплой проверен через `/api/version` (commit = HEAD main).

## Бэклог (следующие фичи, по приоритету)
1. Челлендж на сервере: таблица `user_challenge(date, points, completed)` + `GET/POST /api/challenge` + синхронизация во фронте вместо чистого localStorage.
2. Экспорт словаря: `GET /api/export?user_id=…` (CSV) + кнопка «⬇ Экспорт» в Mini App.
3. Валидация initData: HMAC-проверка подписи Telegram на `/api/*` (фронт шлёт `tg.initData` заголовком).

## Стиль ответов владельцу
Русский; правки выдавать полными заменяемыми блоками с точными якорями; владелец часто правит с телефона через веб-редактор GitHub.
