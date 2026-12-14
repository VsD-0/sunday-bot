import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import pytest

import main

pytestmark = pytest.mark.skipif(not main.BOT_TOKEN, reason="BOT_TOKEN не задан")
UID = 952190739


def build_init_data(uid=UID, age=0):
    params = {
        "auth_date": str(int(time.time()) - age),
        "query_id": "AAEAA",
        "user": json.dumps({"id": uid, "first_name": "Dima"}, ensure_ascii=False),
    }
    dcs = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
    secret = hmac.new(b"WebAppData", main.BOT_TOKEN.encode(), hashlib.sha256).digest()
    params["hash"] = hmac.new(secret, dcs.encode(), hashlib.sha256).hexdigest()
    return urlencode(params)


def test_valid_init_data():
    assert main.validate_init_data(build_init_data())["user_id"] == UID


@pytest.mark.parametrize("payload", ["", "no_hash=1", build_init_data() + "x"])
def test_invalid_init_data(payload):
    with pytest.raises(ValueError):
        main.validate_init_data(payload)


def test_expired_init_data():
    with pytest.raises(ValueError):
        main.validate_init_data(build_init_data(age=main.INIT_DATA_TTL + 10))


def test_session_roundtrip_and_tamper():
    token, exp = main.make_session_token(UID)
    assert main.verify_session_token(token) == UID and exp > time.time()
    assert main.verify_session_token(token[:-2] + "zz") is None
    assert main.verify_session_token("мусор") is None


def test_expired_session():
    payload = f"{UID}.{int(time.time()) - 10}"
    sig = hmac.new(main._session_secret(), payload.encode(), hashlib.sha256).hexdigest()
    assert main.verify_session_token(f"{payload}.{sig}") is None


def test_webhook_secret(monkeypatch):
    monkeypatch.setattr(main, "WEBHOOK_SECRET", "s3cret")
    assert main.verify_webhook_secret("s3cret")
    assert not main.verify_webhook_secret("wrong")
    monkeypatch.setattr(main, "WEBHOOK_SECRET", "")
    assert main.verify_webhook_secret("")
