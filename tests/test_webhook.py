import main


def test_verify_secret_enabled():
    main.WEBHOOK_SECRET = "abc"
    assert main.verify_webhook_secret("abc") is True
    assert main.verify_webhook_secret("xyz") is False
    assert main.verify_webhook_secret("") is False


def test_verify_secret_disabled():
    main.WEBHOOK_SECRET = ""
    assert main.verify_webhook_secret("") is True
    assert main.verify_webhook_secret("anything") is True
