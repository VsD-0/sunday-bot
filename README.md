# 🇰🇷 Sunday — корейский репетитор

[![CI](https://github.com/VsD-0/sunday-bot/actions/workflows/ci.yml/badge.svg)](https://github.com/VsD-0/sunday-bot/actions/workflows/ci.yml)
[![Pages](https://github.com/VsD-0/sunday-bot/actions/workflows/pages.yml/badge.svg)](https://github.com/VsD-0/sunday-bot/actions/workflows/pages.yml)
[![Keep-alive](https://github.com/VsD-0/sunday-bot/actions/workflows/keepalive.yml/badge.svg)](https://github.com/VsD-0/sunday-bot/actions/workflows/keepalive.yml)
![Python](https://img.shields.io/badge/python-3.12-blue)
![License](https://img.shields.io/badge/license-MIT-green)

Telegram-бот с ИИ-репетитором корейского языка и Mini App для интерактивного обучения.
Бот объясняет грамматику, проверяет произношение по голосовым сообщениям и ведёт словарь с интервальным повторением. Mini App даёт словарь, карточки, справочники, тесты, челлендж и статистику — и работает офлайн.

- **Бот:** [@sunday_vsd_bot](https://t.me/sunday_vsd_bot)
- **Mini App:** https://vsd-0.github.io/sunday-bot/
- **API:** https://sunday-bot-yg41.onrender.com

---

## ✨ Возможности

### Бот
- 📖 Перевод слов с автоматическим сохранением в словарь (SRS)
- 🗣 Объяснение грамматики и режим диалога на корейском
- 🎤 Проверка произношения: распознавание голосовых (Groq Whisper) и сравнение с целевым словом
- 🔊 Озвучка корейских слов и фраз (edge-tts)
- 🔄 Карточки интервального повторения прямо в чате
- 🔔 Персональные напоминания: статус, час и часовой пояс настраиваются инлайн-клавиатурой
- 📱 Кнопка открытия Mini App (если задан `MINI_APP_URL`)

### Mini App (9 разделов)
| Раздел | Содержание |
|---|---|
| 📚 Мои слова | Словарь с поиском по слову, переводу, транслиту и отдельным буквам хангыля (jamo), озвучка |
| 🔤 Хангыль | Алфавит с озвучкой каждой буквы и подсказкой чтения |
| 🎴 Карточки | Flashcards с переворотом и SRS («Знаю / Не знаю») |
| 📖 Правила | Правила чтения: пакчим, назализация, ассимиляция, придыхание, йотация |
| 📝 Грамматика | 8 тем с паттернами, примерами и озвучкой |
| ✈️ Фразы | 7 категорий дорожных фраз с транскрипцией и озвучкой |
| 🎯 Тесты | Квиз на 10 вопросов с прогрессом и результатом |
| 🏆 Челлендж | Ежедневная цель из 3 заданий с очками (localStorage) |
| 📊 Статистика | Всего слов, к повторению, streak 🔥 и график за неделю |

Плюс: тёмная/светлая тема (следует за Telegram), свайпы между вкладками, pull-to-refresh, PWA с офлайн-режимом (Service Worker + офлайн-пакет озвучки), установка как приложение, страница сброса кэша `reset.html`.

---

## 🏗 Архитектура

```
Telegram ── aiogram (polling) ──┐
                                ├── main.py (один процесс на Render)
Browser / Telegram WebView ─────┤
        │                       │
        ├── FastAPI + uvicorn ──┤
        │        │              │
        │        └── asyncpg ───┴──► Supabase PostgreSQL (pooler, IPv4)
        │
        └── GitHub Pages (frontend/, деплой через Actions)
```

| Компонент | Технология |
|---|---|
| Бот | aiogram 3.x, FSM |
| API | FastAPI + uvicorn (в одном процессе с ботом) |
| БД | Supabase PostgreSQL, asyncpg (`statement_cache_size=0` для pooler) |
| LLM | Groq OpenAI-compatible API, модель `openai/gpt-oss-120b` |
| Speech-to-text | Groq Whisper `whisper-large-v3-turbo` (язык `ko`) |
| TTS | edge-tts, голос `ko-KR-SunHiNeural`, rate `-20%` |
| Планировщик | APScheduler (напоминания каждый час, отправка в личный час пользователя) |
| Хостинг бэкенда | Render (free, spin-down, keep-alive через `/health`) |
| Хостинг фронтенда | GitHub Pages из папки `frontend/` (workflow `pages.yml`) |

---

## 📁 Структура репозитория

```
sunday-bot/
├── .github/
│   └── workflows/
│       └── pages.yml        # Публикация frontend/ на GitHub Pages
├── frontend/
│   ├── index.html           # Весь Mini App: разметка, стили, логика
│   ├── sw.js                # Service Worker v6: оболочка, API, озвучка офлайн
│   ├── manifest.json        # PWA-манифест (standalone, ярлыки вкладок)
│   ├── icon.svg             # Иконка приложения
│   └── reset.html           # Аварийный сброс SW и кэшей
├── main.py                  # Бот + API + планировщик
├── requirements.txt
├── runtime.txt              # Python 3.12
├── Procfile
├── check_models.py          # Проверка доступных моделей Groq
├── .env.example
└── README.md
```

---

## 🚀 Деплой

### 1. Supabase
Создайте проект и таблицы (бот также сам создаёт `user_settings` и мигрирует `user_id` в `BIGINT` при старте):

```sql
CREATE TABLE IF NOT EXISTS vocabulary (
    id SERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    word TEXT NOT NULL,
    translation TEXT NOT NULL,
    interval INTEGER NOT NULL DEFAULT 1,
    next_review TIMESTAMP NOT NULL DEFAULT now(),
    created_at TIMESTAMP NOT NULL DEFAULT now(),
    UNIQUE (user_id, word)
);

CREATE TABLE IF NOT EXISTS history (
    id SERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_settings (
    user_id BIGINT PRIMARY KEY,
    reminders_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    reminder_hour INTEGER NOT NULL DEFAULT 19,
    tz_offset INTEGER NOT NULL DEFAULT 3,
    last_notified DATE
);
```

Возьмите строку **Session pooler** (порт 5432, IPv4) — прямой хост `db.*.supabase.co` резолвится только в IPv6 и недоступен с Render.

### 2. Render
- New → Web Service → этот репозиторий
- Build: `pip install -r requirements.txt`, Run: `python main.py`
- Переменные окружения:

| Переменная | Назначение |
|---|---|
| `BOT_TOKEN` | Токен бота (BotFather) |
| `GROQ_API_KEY` | Ключ Groq (LLM + Whisper) |
| `DATABASE_URL` | `postgresql://postgres.<ref>:<пароль>@aws-0-<регион>.pooler.supabase.com:5432/postgres` (без query — `?sslmode=require` добавится сам) |
| `MINI_APP_URL` | `https://vsd-0.github.io/sunday-bot/` |
| `PORT` | Задаётся Render автоматически |

### 3. GitHub Pages
`Settings → Pages → Source: GitHub Actions`. Workflow `.github/workflows/pages.yml` публикует папку `frontend/` при каждом push, который её затрагивает.

### 4. BotFather
`/mybots → Bot Settings → Menu Button` → `https://vsd-0.github.io/sunday-bot/`

---

## 📡 API

| Метод и путь | Назначение |
|---|---|
| `GET /health` | Живость сервиса (используется keep-alive) |
| `GET /api/tts?text=…` | MP3-озвучка корейского текста |
| `GET /api/vocabulary?user_id=…` | Последние 20 слов пользователя |
| `GET /api/due-words?user_id=…` | Слова,到期ные к повторению (`next_review <= now()`) |
| `POST /api/update-srs` | Обновить интервал после ответа на карточку `{user_id, word_id, is_correct}` |
| `GET /api/stats?user_id=…` | `{total, due_today, streak, weekly[]}` |

---

## ⌨️ Клавиатура бота

`📖 Перевод слова` · `🗣 Объясни грамматику` · `💬 Режим диалога` · `🎲 Случайное слово` · `📚 Мои слова` · `🔄 Повторить слова` · `🔔 Напоминания` · `📱 Приложение`

Голосовое сообщение запускает проверку произношения последнего предложенного слова.

---

## 🧠 Логика повторений и напоминаний

- **SRS:** верный ответ удваивает интервал (в Mini App потолок 30 дней), ошибка сбрасывает его до 1 дня.
- **Напоминания:** job срабатывает каждый час в `:00` и пишет пользователю, если его локальный час (`UTC + tz_offset`) равен `reminder_hour` и за день ещё не отправлялось (`last_notified`). Текст зависит от количества слов к повторению.

---

## 🔧 Локальный запуск

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # заполните BOT_TOKEN, GROQ_API_KEY, DATABASE_URL
python main.py
```

Mini App локально: откройте `frontend/index.html` через любой статический сервер; без Telegram приложение работает в браузерном режиме (ID задаётся панелью над поиском или параметром `?user_id=`).

---

## 📜 Лицензия

Учебный проект. Используется свободно в личных целях.
