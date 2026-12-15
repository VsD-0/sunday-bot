import main
from core import runtime


def test_parse_js_stack():
    stack = (
        "TypeError: x is not a function\n"
        "    at renderVocabTable (https://x/index.html:120:15)\n"
        "    at https://x/index.html:300:9"
    )
    frames = main.parse_js_stack(stack)
    assert len(frames) == 2
    assert frames[-1]["function"] == "renderVocabTable"
    assert frames[-1]["lineno"] == 120
    assert frames[-1]["colno"] == 15
    assert frames[0]["function"] == "<anonymous>"


def test_before_send_filters_noise():
    event = {"exception": {"values": [{"value": "Bad Request: message is not modified"}]}}
    assert main._sentry_before_send(event, {}) is None


def test_before_send_scrubs_secrets():
    event = {"request": {
        "headers": {"Authorization": "Bearer secret", "Accept": "application/json"},
        "cookies": "a=b",
        "query_string": "user_id=1&initData=abc",
    }}
    out = main._sentry_before_send(event, {})
    assert out["request"]["headers"]["Authorization"] == "[Filtered]"
    assert out["request"]["headers"]["Accept"] == "application/json"
    assert out["request"]["cookies"] == "[Filtered]"
    assert out["request"]["query_string"] == "[Filtered]"


def test_client_error_rate_limit():
    runtime._client_err_hits.clear()
    for i in range(main.CLIENT_ERR_LIMIT):
        assert main.client_error_allowed("u1", now=1000.0 + i) is True
    assert main.client_error_allowed("u1", now=1000.0 + main.CLIENT_ERR_LIMIT) is False
    assert main.client_error_allowed("u1", now=1000.0 + main.CLIENT_ERR_WINDOW + 10) is True


def test_build_client_event():
    ev = main.build_client_event({
        "name": "ReferenceError", "message": "r is not defined",
        "stack": "    at loadVocabulary (https://x/index.html:5219:21)",
        "user_id": 42, "release": "abc1234", "page": "https://x/index.html",
        "breadcrumbs": [{"timestamp": 1, "category": "ui", "message": "tab:vocab"}],
    }, "UA")
    assert ev["platform"] == "javascript"
    assert ev["tags"]["source"] == "frontend"
    assert ev["user"]["id"] == "42"
    assert ev["exception"]["values"][0]["type"] == "ReferenceError"
    assert ev["breadcrumbs"]["values"][0]["message"] == "tab:vocab"


def test_capture_noop_when_disabled():
    runtime.SENTRY_ENABLED = False
    main.capture_exception(ValueError("x"), source="test")
    main.capture_message("x", source="test")
