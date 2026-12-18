import os

import certifi

from core import ssl_fix


def test_fix_ssl_env_repairs_missing(monkeypatch):
    monkeypatch.setenv("SSL_CERT_FILE", "Z:/definitely/missing/cacert.pem")
    ssl_fix.fix_ssl_env()
    assert os.environ["SSL_CERT_FILE"] == certifi.where()


def test_fix_ssl_env_keeps_valid(monkeypatch, tmp_path):
    p = tmp_path / "ca.pem"
    p.write_text("x")
    monkeypatch.setenv("SSL_CERT_FILE", str(p))
    ssl_fix.fix_ssl_env()
    assert os.environ["SSL_CERT_FILE"] == str(p)
