import time

import pytest

import main
from core import runtime


@pytest.fixture(autouse=True)
def clean():
    runtime._RATE.clear()
    runtime._SESSION_CACHE.clear()
    yield
    runtime._RATE.clear()
    runtime._SESSION_CACHE.clear()


@pytest.mark.parametrize("path,bucket", [
    ("/api/auth", "auth"), ("/api/tts", "heavy"),
    ("/api/pronunciation/compare", "heavy"), ("/api/vocabulary", "default"),
])
def test_bucket_for(path, bucket):
    assert main.bucket_for(path) == bucket


def test_rate_check_blocks_and_recovers():
    for i in range(3):
        ok, _, left = main.rate_check("k", "default", 3, 60, now=1000 + i)
        assert ok and left == 2 - i
    ok, retry, left = main.rate_check("k", "default", 3, 60, now=1004)
    assert not ok and left == 0 and retry > 0
    assert main.rate_check("k", "default", 3, 60, now=1070)[0]


def test_prune_rate_drops_old():
    old = time.monotonic() - 1000  # гарантированно старше окна prune (120 c) на любом аптайме
    main.rate_check("old", "default", 10, 60, now=old)
    main.prune_rate()
    assert not any(k[0] == "old" for k in runtime._RATE)


def test_session_cache_expiry(monkeypatch):
    main.cache_session("tok", 42)
    assert main.session_uid("tok") == 42
    monkeypatch.setattr(main.time, "monotonic", lambda: 10_000_000)
    assert main.session_uid("tok") is None
    assert main.session_uid("нет") is None


def test_monitor_threshold():
    assert not main.monitor_should_alert(main.MONITOR_FAIL_THRESHOLD - 1)
    assert main.monitor_should_alert(main.MONITOR_FAIL_THRESHOLD)
