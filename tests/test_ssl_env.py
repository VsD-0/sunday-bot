import os

import certifi

import main


def test_fix_ssl_env_repairs_missing(monkeypatch):
    monkeypatch.setenv("SSL_CERT_FILE", "Z:/definitely/missing/cacert.pem")
    main._fix_ssl_env()
    assert os.environ["SSL_CERT_FILE"] == certifi.where()


def test_fix_ssl_env_keeps_valid(monkeypatch, tmp_path):
    p = tmp_path / "ca.pem"
    p.write_text("x")
    monkeypatch.setenv("SSL_CERT_FILE", str(p))
    main._fix_ssl_env()
    assert os.environ["SSL_CERT_FILE"] == str(p)
