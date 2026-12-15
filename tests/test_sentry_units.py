import main
from core import runtime


def test_capture_respects_enabled_flag(monkeypatch):
    monkeypatch.setattr(runtime, "SENTRY_ENABLED", False)
    runtime._sentry_quota.update({"day": "", "count": 0})
    main.capture_exception(ValueError("x"), source="t")
    main.capture_message("x", source="t")
    assert main.sentry_quota_left() == main.SENTRY_DAILY_CAP


def test_capture_consumes_quota(monkeypatch):
    monkeypatch.setattr(runtime, "SENTRY_ENABLED", True)
    runtime._sentry_quota.update({"day": "", "count": 0})
    main.capture_exception(ValueError("x"), source="t")
    main.capture_message("hello", level="info", source="t")
    assert main.sentry_quota_left() == main.SENTRY_DAILY_CAP - 2


def test_parse_js_stack_and_event():
    frames = main.parse_js_stack("    at onClick (https://app/x.js:12:34)")
    assert frames and frames[0]["lineno"] == 12 and frames[0]["function"] == "onClick"
    ev = main.build_client_event({
        "name": "TypeError", "message": "boom", "user_id": 7,
        "stack": "at f (https://a/b.js:1:2)",
        "breadcrumbs": [{"timestamp": 1, "category": "ui", "message": "click"}],
        "extra": {"k": "v"},
    }, "UA")
    assert ev["exception"]["values"][0]["type"] == "TypeError"
    assert ev["user"]["id"] == "7" and ev["breadcrumbs"]["values"]


def test_client_error_window():
    runtime._client_err_hits.clear()
    for _ in range(main.CLIENT_ERR_LIMIT):
        assert main.client_error_allowed("k", now=1000)
    assert not main.client_error_allowed("k", now=1001)
    assert main.client_error_allowed("k", now=1000 + main.CLIENT_ERR_WINDOW + 1)
    runtime._client_err_hits.clear()
