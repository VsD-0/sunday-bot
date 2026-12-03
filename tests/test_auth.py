import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import main

TOKEN = "123456:TEST-TOKEN-abcdefghijklmnopqrstuvwxy"


def make_init_data(uid=952190739, auth_date=None):
    params = {
        "user": json.dumps({"id": uid}),
        "auth_date": str(int(auth_date or time.time())),
        "query_id": "test",
    }
    dcs = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
    secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    params["hash"] = hmac.new(secret, dcs.encode(), hashlib.sha256).hexdigest()
    return urlencode(params)


def test_validate_ok(monkeypatch):
    monkeypatch.setattr(main, "BOT_TOKEN", TOKEN)
    assert main.validate_init_data(make_init_data())["user_id"] == 952190739


def test_validate_tampered(monkeypatch):
    monkeypatch.setattr(main, "BOT_TOKEN", TOKEN)
    bad = make_init_data().replace("952190739", "111111111")
    try:
        main.validate_init_data(bad)
        assert False, "expected ValueError"
    except ValueError:
        pass


def test_validate_expired(monkeypatch):
    monkeypatch.setattr(main, "BOT_TOKEN", TOKEN)
    try:
        main.validate_init_data(make_init_data(auth_date=time.time() - 100000))
        assert False, "expected ValueError"
    except ValueError:
        pass


def test_session_roundtrip(monkeypatch):
    monkeypatch.setattr(main, "BOT_TOKEN", TOKEN)
    tok, exp = main.make_session_token(42)
    assert main.verify_session_token(tok) == 42
    assert main.verify_session_token(tok + "x") is None
    assert exp > time.time()
