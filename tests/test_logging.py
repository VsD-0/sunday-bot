import json
import logging
import sys

import main
from config import Settings
from logging_setup import JsonFormatter, request_id_var, setup_logging, user_id_var


def rec(msg="hello", **extra):
    r = logging.LogRecord("t", logging.INFO, __file__, 1, msg, None, None)
    for k, v in extra.items():
        setattr(r, k, v)
    return r


def test_json_core_fields():
    d = json.loads(JsonFormatter().format(rec()))
    assert d["message"] == "hello" and d["level"] == "INFO" and d["logger"] == "t"
    assert d["event"] == "log" and "ts" in d and d["service"] == "sunday-bot"


def test_extras_and_contextvars():
    tr = request_id_var.set("rid1")
    tu = user_id_var.set(42)
    try:
        d = json.loads(JsonFormatter().format(rec("x", event="evt", duration_ms=3)))
        assert d["request_id"] == "rid1" and d["user_id"] == 42
        assert d["event"] == "evt" and d["duration_ms"] == 3
    finally:
        request_id_var.reset(tr)
        user_id_var.reset(tu)


def test_secrets_redacted():
    d = json.loads(JsonFormatter().format(rec("x", token="abc", authorization="Bearer z", api_key="k")))
    assert d["token"] == d["authorization"] == d["api_key"] == "[REDACTED]"


def test_exc_info_serialized():
    try:
        raise ValueError("boom")
    except ValueError:
        r = logging.LogRecord("t", logging.ERROR, __file__, 1, "fail", None, sys.exc_info())
    assert "ValueError" in json.loads(JsonFormatter().format(r))["exc"]


def test_setup_logging_switches_format():
    setup_logging(Settings(_env_file=None, log_format="text"))
    assert not isinstance(logging.getLogger().handlers[0].formatter, JsonFormatter)
    setup_logging(Settings(_env_file=None, log_format="json"))
    assert isinstance(logging.getLogger().handlers[0].formatter, JsonFormatter)


def test_request_log_and_header(client, caplog):
    r = client.get("/api/version", headers={"X-Request-ID": "test-rid-1"})
    assert r.headers["X-Request-ID"] == "test-rid-1"
    hit = next(x for x in caplog.records if getattr(x, "event", None) == "http.request")
    assert hit.status == 200 and hit.duration_ms >= 0
    assert hit.request_id == "test-rid-1"

def test_request_log_carries_user(client, caplog):
    token, _ = main.make_session_token(424242)
    main.cache_session(token, 424242)
    client.get("/api/vocabulary", headers={"Authorization": f"Bearer {token}"})
    hit = next(x for x in caplog.records if getattr(x, "event", None) == "http.request")
    assert hit.user_id == 424242
