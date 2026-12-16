"""Авторизация Mini App (фаза 3c): initData HMAC, сессии, require_user.

Живёт в core, чтобы services/* могли использовать Depends(require_user)
без цикла импортов с main. main ре-экспортирует всё для тестов.
"""
import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl

from fastapi import HTTPException, Query, Request

from config import settings
from core import runtime
from logging_setup import user_id_var

INIT_DATA_TTL = 86400
SESSION_TTL = 30 * 86400


def is_admin(user_id: int) -> bool:
    import main  # noqa: PLC0415 — ADMIN_IDS патчится тестами через main

    return user_id in main.ADMIN_IDS


def _init_data_secret() -> bytes:
    return hmac.new(b"WebAppData", (settings.bot_token or "").encode(), hashlib.sha256).digest()


def _session_secret() -> bytes:
    return hmac.new(b"SundaySession", (settings.bot_token or "").encode(), hashlib.sha256).digest()


def validate_init_data(init_data: str) -> dict:
    if not init_data:
        raise ValueError("empty initData")
    params = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = params.pop("hash", None)
    if not received_hash:
        raise ValueError("no hash")
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
    computed = hmac.new(_init_data_secret(), data_check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(computed, received_hash):
        raise ValueError("bad signature")
    auth_date = int(params.get("auth_date", 0))
    if abs(time.time() - auth_date) > INIT_DATA_TTL:
        raise ValueError("expired")
    user = json.loads(params.get("user", "{}"))
    uid = int(user.get("id", 0))
    if not uid:
        raise ValueError("no user")
    return {"user_id": uid, "auth_date": auth_date}


def make_session_token(user_id: int) -> tuple[str, int]:
    exp = int(time.time()) + SESSION_TTL
    payload = f"{user_id}.{exp}"
    sig = hmac.new(_session_secret(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}", exp


def verify_session_token(token: str) -> int | None:
    try:
        uid_s, exp_s, sig = token.split(".")
        payload = f"{uid_s}.{exp_s}"
        good = hmac.new(_session_secret(), payload.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(good, sig):
            return None
        if int(exp_s) < time.time():
            return None
        return int(uid_s)
    except Exception:
        return None


def cache_session(token: str, uid: int):
    runtime._SESSION_CACHE[token] = (uid, time.monotonic() + 600)


def session_uid(token: str):
    e = runtime._SESSION_CACHE.get(token)
    if not e:
        return None
    uid, exp = e
    if time.monotonic() > exp:
        runtime._SESSION_CACHE.pop(token, None)
        return None
    return uid


async def require_user(request: Request, user_id: int | None = Query(None)) -> int:
    """Личность только из initData или сессии; query user_id лишь сверяется."""
    uid = None
    init_data = request.headers.get("X-Telegram-Init-Data")
    if init_data:
        try:
            uid = validate_init_data(init_data)["user_id"]
        except ValueError as e:
            raise HTTPException(status_code=401, detail=f"invalid initData: {e}")
    if uid is None:
        auth = request.headers.get("Authorization", "")
        token = auth[7:] if auth.startswith("Bearer ") else request.headers.get("X-Session-Token")
        if token:
            uid = verify_session_token(token)
            user_id_var.set(uid)
            cache_session(token, uid)
            if uid is None:
                raise HTTPException(status_code=401, detail="invalid or expired session")
    if uid is None:
        raise HTTPException(status_code=401, detail="auth_required")
    if user_id is not None and user_id != uid:
        raise HTTPException(status_code=403, detail="user_id mismatch")
    return uid
