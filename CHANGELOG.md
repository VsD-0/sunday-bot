# Changelog

## v1.0.0 — 2026-11-29
### Added
- Telegram-бот: перевод с сохранением в словарь, грамматика, диалог, случайное слово, SRS-карточки в чате.
- Проверка произношения по голосовым (Groq Whisper) и озвучка (edge-tts).
- Персональные напоминания: инлайн-настройка статуса, часа и UTC-смещения.
- Mini App: 9 разделов (словарь, хангыль, карточки, правила, грамматика, фразы, тесты, челлендж, статистика).
- Поиск по слову, переводу, транслиту и отдельным буквам хангыля (jamo).
- Тёмная/светлая тема, свайпы, pull-to-refresh.
- PWA: Service Worker v6, офлайн-пакет озвучки, установка, reset.html.
- GitHub Pages из `frontend/` через Actions; keep-alive Render через cron.
- CI: ruff + compile + pytest; Dependabot для pip и actions.

### Fixed
- `user_id` мигрирован в BIGINT (Telegram ID вне int32).
- `statement_cache_size=0` для Supabase transaction pooler.
- Маршрутизация кнопки «Напоминания» независима от порядка хендлеров.
- Офлайн-оболочка больше не отдаёт голый текст «Offline».
