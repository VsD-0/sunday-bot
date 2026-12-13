import main


def test_bucket_for():
    assert main.bucket_for("/api/auth") == "auth"
    assert main.bucket_for("/api/tts") == "heavy"
    assert main.bucket_for("/api/vocabulary") == "default"


def test_rate_check_allows_then_blocks():
    key = "test-user"
    for i in range(5):
        ok, retry, rem = main.rate_check(key, "default", 5, 60, now=1000 + i)
        assert ok
    ok, retry, rem = main.rate_check(key, "default", 5, 60, now=1005)
    assert not ok and retry > 0 and rem == 0


def test_rate_check_window_expires():
    key = "test-expire"
    for i in range(5):
        main.rate_check(key, "default", 5, 60, now=2000 + i)
    ok, _, _ = main.rate_check(key, "default", 5, 60, now=2000 + 61)
    assert ok
