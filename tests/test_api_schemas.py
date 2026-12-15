import pytest
from pydantic import ValidationError

import main
from api_schemas import (
    FlagSetRequest,
    ImportRequest,
    ImportWord,
    UpdateSRSRequest,
)


def test_update_srs_requires_is_correct():
    with pytest.raises(ValidationError):
        UpdateSRSRequest(word_id=1)
    req = UpdateSRSRequest(word_id=1, is_correct=True)
    assert req.almost is False and req.response_ms is None


def test_import_word_legacy_strings():
    w = ImportWord(word="물", translation="вода", interval="3", ef="2.7", fav="1", level="2")
    p = main._parse_import_word(w.model_dump())
    assert p["interval"] == 3 and p["ef"] == 2.7 and p["fav"] is True and p["level"] == 2


def test_import_mode_literal():
    ImportRequest(words=[], mode="replace")
    with pytest.raises(ValidationError):
        ImportRequest(words=[], mode="nope")


def test_flag_key_validator():
    assert FlagSetRequest(key="  Hello_Flag ").key == "hello_flag"
    with pytest.raises(ValidationError):
        FlagSetRequest(key="bad key!")
    with pytest.raises(ValidationError):
        FlagSetRequest(key="a" * 41)
    with pytest.raises(ValidationError):
        FlagSetRequest(key="ok", rollout=101)


def test_http_422_on_bad_types(client):
    assert client.post("/api/update-srs", json={"word_id": "x", "is_correct": True}).status_code == 422
    assert client.post("/api/import", json={"words": [], "mode": "nope"}).status_code == 422
    assert client.post("/api/forecast/goal", json={"goal": "abc"}).status_code == 422


def test_business_errors_unchanged(client, conn):
    assert client.post("/api/forecast/goal", json={"goal": 0}).status_code == 400
    assert client.post("/api/circles/name", json={"name": "   "}).status_code == 400
    conn.fetchrow_result = None
    assert client.post("/api/update-srs", json={"word_id": 9, "is_correct": True}).status_code == 404

def test_topics_learn_schema(client, conn):
    conn.fetchval_result = 0
    conn.fetch_result = []
    assert client.post("/api/topics/learn", json={"topic": "food"}).status_code == 200
    assert client.post("/api/topics/learn", json={"topic": "nope"}).status_code == 400
    assert client.post("/api/topics/learn", json={}).status_code == 400

def test_flag_description_normalized():
    req = FlagSetRequest(key="ok", description="  привет  ")
    assert req.description == "привет"
