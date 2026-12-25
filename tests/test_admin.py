import main
from conftest import UID, FakeMessage, run


def test_is_admin():
    main.ADMIN_IDS = {111, 222}
    assert main.is_admin(111) is True
    assert main.is_admin(222) is True
    assert main.is_admin(333) is False


def test_is_admin_empty():
    main.ADMIN_IDS = set()
    assert main.is_admin(111) is False


def test_reset_srs_requires_confirm(conn, tg, monkeypatch):
    monkeypatch.setattr(main, "ADMIN_IDS", {UID})
    conn.fetchrow_result = {"user_id": 123}
    m = FakeMessage("/reset_srs 123")
    run(main.admin_reset_srs(m))
    assert any("confirm" in t for t in m.answers)


def test_reset_srs_with_confirm(conn, tg, monkeypatch):
    monkeypatch.setattr(main, "ADMIN_IDS", {UID})
    conn.fetchrow_result = {"user_id": 123}
    m = FakeMessage("/reset_srs 123 confirm")
    run(main.admin_reset_srs(m))
    assert any("сброшен" in t for t in m.answers)
