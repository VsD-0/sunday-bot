import pytest

import main
from conftest import run
from services import db


@pytest.mark.parametrize("kind,ms,expected", [
    ("wrong", None, 1), ("wrong", 100, 1),
    ("almost", 1000, 4), ("almost", 20000, 3), ("almost", None, 3),
    ("correct", None, 4), ("correct", 1000, 5), ("correct", 8000, 4), ("correct", 30000, 3),
])
def test_compute_quality(kind, ms, expected):
    assert main.compute_quality(kind, ms) == expected


def test_is_mistake():
    assert main.is_mistake(1) and main.is_mistake(2)
    assert not main.is_mistake(3) and not main.is_mistake(5)


def test_sm2_first_two_reps():
    ef, reps, iv = main.sm2_next(2.5, 0, 1, 5)
    assert (reps, iv) == (1, 1) and ef == 2.6
    ef2, reps2, iv2 = main.sm2_next(ef, reps, iv, 5)
    assert (reps2, iv2) == (2, 6)


def test_sm2_growth_and_cap():
    _, reps, iv = main.sm2_next(2.6, 2, 6, 5)
    assert reps == 3 and iv == round(6 * 2.7)
    _, _, capped = main.sm2_next(2.8, 5, 300, 5)
    assert capped == main.INTERVAL_CAP


def test_sm2_reset_on_failure():
    ef, reps, iv = main.sm2_next(2.5, 4, 20, 1)
    assert reps == 0 and iv == 1 and ef == pytest.approx(1.96, abs=0.01)


def test_ef_clamped():
    low, _, _ = main.sm2_next(1.3, 3, 10, 0)
    high, _, _ = main.sm2_next(2.8, 3, 10, 5)
    assert low == main.EF_MIN and high == main.EF_MAX


@pytest.mark.parametrize("a,b,d", [("가나", "가나", 0), ("", "abc", 3), ("abc", "", 3), ("물", "불", 1)])
def test_levenshtein(a, b, d):
    assert main.levenshtein(a, b) == d


@pytest.mark.parametrize("ans,target,kind", [
    ("", "вода", "wrong"), ("вода", "вода", "correct"),
    ("это вода", "вода", "correct"), ("вода!", "вода", "correct"),
    ("воды", "вода", "almost"), ("совершенно другое", "вода", "wrong"),
])
def test_match_quality(ans, target, kind):
    assert main.match_quality(ans, target) == kind


def test_update_srs_writes_db(conn):
    conn.fetchrow_result = {"interval": 6, "ef": 2.5, "reps": 2, "mistakes": 0}
    res = run(db.update_srs(1, 10, 5))
    assert res["reps"] == 3 and res["mistakes"] == 0
    assert any(k == "execute" and "UPDATE vocabulary" in q for k, q, _ in conn.queries)


def test_update_srs_missing_word(conn):
    conn.fetchrow_result = None
    assert run(db.update_srs(1, 999, 5)) is None
