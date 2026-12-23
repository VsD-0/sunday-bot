import os

import main
from core import certificate


def test_certificate_png_created():
    path = main.render_certificate_png("Dima", 18, 20, 90, "Отлично 🏆", "14.12.2026", 120, 7)
    try:
        assert os.path.exists(path) and os.path.getsize(path) > 5000
        with open(path, "rb") as f:
            assert f.read(8).startswith(b"\x89PNG")
    finally:
        os.remove(path)


def test_cert_font_fallback():
    assert certificate._cert_font(24) is not None
    assert certificate._cert_font(24, bold=True) is not None
