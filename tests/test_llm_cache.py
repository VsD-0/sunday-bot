from types import SimpleNamespace
from unittest.mock import AsyncMock

import main
from conftest import run
from services import llm


def fake_client(text="ответ"):
    resp = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])
    return SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock(return_value=resp)))
    )


def test_cache_key_stable_and_normalized():
    assert main.llm_cache_key(" A ", "b") == main.llm_cache_key("a", "B")
    assert main.llm_cache_key("a") != main.llm_cache_key("b")


def test_cache_get_hit_bumps_counter(conn):
    conn.fetchrow_result = {"response": "кэш"}
    assert run(main.llm_cache_get("k")) == "кэш"
    assert any("UPDATE llm_cache SET hits" in q for _, q, _ in conn.queries)


def test_cache_get_miss(conn):
    conn.fetchrow_result = None
    assert run(main.llm_cache_get("k")) is None


def test_cache_set_writes_and_prunes(conn):
    run(main.llm_cache_set("k", "v"))
    assert any("INSERT INTO llm_cache" in q for _, q, _ in conn.queries)
    assert any("DELETE FROM llm_cache" in q for _, q, _ in conn.queries)


def test_cached_chat_uses_cache_without_api(conn, monkeypatch):
    client = fake_client()
    monkeypatch.setattr(main, "client", client)
    conn.fetchrow_result = {"response": "из кэша"}
    out = run(main.cached_chat([{"role": "user", "content": "x"}], cache_parts=("x",)))
    assert out == "из кэша"
    client.chat.completions.create.assert_not_awaited()


def test_cached_chat_miss_calls_api_and_stores(conn, monkeypatch):
    client = fake_client("свежий ответ")
    monkeypatch.setattr(main, "client", client)
    conn.fetchrow_result = None
    out = run(main.cached_chat([{"role": "user", "content": "x"}], cache_parts=("x",)))
    assert out == "свежий ответ"
    client.chat.completions.create.assert_awaited_once()
    assert any("INSERT INTO llm_cache" in q for _, q, _ in conn.queries)


def test_cached_chat_without_cache_parts(conn, monkeypatch):
    client = fake_client("без кэша")
    monkeypatch.setattr(main, "client", client)
    assert run(main.cached_chat([{"role": "user", "content": "x"}])) == "без кэша"
    assert not any("llm_cache" in q for _, q, _ in conn.queries)


def test_transcribe_bytes_returns_text(monkeypatch):
    tr = SimpleNamespace(text=" 안녕하세요 ")
    client = SimpleNamespace(
        audio=SimpleNamespace(transcriptions=SimpleNamespace(create=AsyncMock(return_value=tr)))
    )
    monkeypatch.setattr(main, "client", client)
    assert run(llm.transcribe_bytes(b"123", "v.ogg")) == "안녕하세요"


def test_transcribe_bytes_swallows_errors(monkeypatch):
    client = SimpleNamespace(
        audio=SimpleNamespace(
            transcriptions=SimpleNamespace(create=AsyncMock(side_effect=RuntimeError("api down")))
        )
    )
    monkeypatch.setattr(main, "client", client)
    assert run(llm.transcribe_bytes(b"123", "v.ogg")) == ""
