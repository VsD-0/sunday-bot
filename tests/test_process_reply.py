from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramBadRequest

import main
from conftest import FakeMessage, run


@pytest.fixture
def reply_env(monkeypatch, tg, conn):
    chat = AsyncMock(return_value="물 — вода")
    monkeypatch.setattr(main, "cached_chat", chat)
    for name in ("ensure_examples", "ensure_relations", "ensure_level"):
        monkeypatch.setattr(main, name, AsyncMock())
    conn.fetch_result = []
    return chat


def test_chat_sends_text_and_voice(reply_env, tg):
    m = FakeMessage("привет")
    run(main.process_and_reply(m, 1, "привет"))
    assert m.answers and "물" in m.answers[0]
    assert m.voices and tg.actions.count("record_voice") == 1


def test_translation_saves_word_with_topic_and_level(reply_env, conn):
    conn.fetchrow_result = None  # wid=None → фоновые таски не создаются
    m = FakeMessage("вода")
    run(main.process_and_reply(m, 1, "вода", is_translation=True, word_to_save="вода"))
    assert "TOPIK 1" in m.answers[0] and "Тема:" in m.answers[0]
    assert m.markups[0] is not None  # кнопка «🎎 Этикет»


def test_retry_when_no_hangul(reply_env, tg, conn):
    reply_env.side_effect = ["скажи слово повтори", "물 — вода"]
    m = FakeMessage("x")
    run(main.process_and_reply(m, 1, "x"))
    assert reply_env.await_count == 2


def test_html_fallback_on_bad_request(reply_env, tg):
    class Flaky(FakeMessage):
        _flipped = False

        async def answer(self, text, **kw):
            if kw.get("parse_mode") and not self._flipped:
                self._flipped = True
                raise TelegramBadRequest("bad entities")
            return await super().answer(text, **kw)

    m = Flaky("x")
    run(main.process_and_reply(m, 1, "x"))
    assert len(m.answers) == 1  # вторая попытка без parse_mode


def test_llm_error_is_swallowed(monkeypatch, tg, conn):
    async def boom(*a, **kw):
        raise RuntimeError("groq down")

    monkeypatch.setattr(main, "cached_chat", boom)
    m = FakeMessage("x")
    run(main.process_and_reply(m, 1, "x"))
    assert "пошло не так" in m.answers[0]
