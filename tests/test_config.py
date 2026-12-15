import os

import pytest
from pydantic import ValidationError

import main
from config import Settings


def make(**env):
    return Settings(_env_file=None, **env)


def test_defaults(monkeypatch):
    monkeypatch.setattr(os, "environ", {})
    s = Settings(_env_file=None)
    assert s.use_webhook is False
    assert s.port == 8000
    assert s.sentry_daily_cap == 200
    assert s.admin_ids == set()
    assert s.model_name == "openai/gpt-oss-120b"


def test_admin_ids_from_csv():
    assert make(admin_ids="1, 2,abc,3").admin_ids == {1, 2, 3}


def test_admin_ids_from_list():
    assert make(admin_ids=[1, 2]).admin_ids == {1, 2}


def test_use_webhook_parsing():
    assert make(use_webhook="true").use_webhook is True
    assert make(use_webhook="FALSE").use_webhook is False


def test_port_bounds():
    assert make(port="9000").port == 9000
    with pytest.raises(ValidationError):
        make(port=0)
    with pytest.raises(ValidationError):
        make(port=70000)


def test_sentry_cap_positive():
    with pytest.raises(ValidationError):
        make(sentry_daily_cap=0)


def test_extra_env_ignored():
    s = make(whatever_unknown="x")
    assert not hasattr(s, "whatever_unknown")


def test_main_aliases_match_settings():
    assert main.BOT_TOKEN == main.settings.bot_token
    assert main.ADMIN_IDS == set(main.settings.admin_ids)
    assert main.PORT == main.settings.port

def test_admin_ids_csv_from_env_string():
    # NoDecode: сырая CSV-строка доходит до валидатора, а не падает на json.loads
    assert make(admin_ids="952190739,123").admin_ids == {952190739, 123}


def test_blank_rates_and_debug_fall_back():
    s = make(sentry_traces_sample_rate="", sentry_client_sample_rate="", sentry_debug="")
    assert s.sentry_traces_sample_rate == 0.05
    assert s.sentry_client_sample_rate == 1.0
    assert s.sentry_debug is False


def test_debug_truthy_strings():
    assert make(sentry_debug="yes").sentry_debug is True
    assert make(sentry_debug="0").sentry_debug is False


def test_rate_bounds():
    with pytest.raises(ValidationError):
        make(sentry_traces_sample_rate=1.5)


def test_sslmode_blank_falls_back():
    assert make(db_sslmode="  ").db_sslmode == "require"
    assert make(db_sslmode="disable").db_sslmode == "disable"


def test_release_fallback_chain():
    s = make(render_git_commit="abcdef1234567890")
    assert (s.sentry_release or s.render_git_commit[:7] or "dev") == "abcdef1"

def test_log_format_rejects_unknown():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, log_format="xml")
