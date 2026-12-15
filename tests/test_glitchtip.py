import main
from core import runtime

GT_DSN = "https://a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6@app.glitchtip.com/1234"


def test_glitchtip_dsn_valid():
    assert main.sentry_dsn_problem(GT_DSN) == ""


def test_dashed_key_accepted():
    assert main.sentry_dsn_problem(
        "https://a1b2c3d4-e5f6-a7b8-c9d0-e1f2a3b4c5d6@app.glitchtip.com/7") == ""


def test_backend_name():
    assert main.sentry_backend_name(GT_DSN) == "glitchtip"
    assert main.sentry_backend_name(
        "https://a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6@o1.ingest.sentry.io/1") == "sentry"
    assert main.sentry_backend_name("") == "—"


def test_quota_cap_and_daily_reset():
    runtime._sentry_quota.update({"day": "", "count": 0})
    for _ in range(main.SENTRY_DAILY_CAP):
        assert main.sentry_quota_take(day="2026-12-13") is True
    assert main.sentry_quota_take(day="2026-12-13") is False
    assert main.sentry_quota_take(day="2026-12-14") is True
