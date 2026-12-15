import re

from hypothesis import given, settings
from hypothesis import strategies as st

import main


@given(st.floats(1.0, 3.0), st.integers(0, 20), st.integers(0, 400), st.integers(0, 5))
@settings(max_examples=300)
def test_sm2_invariants(ef, reps, interval, q):
    new_ef, new_reps, new_iv = main.sm2_next(ef, reps, interval, q)
    assert main.EF_MIN <= new_ef <= main.EF_MAX
    assert 1 <= new_iv <= main.INTERVAL_CAP
    assert new_reps == (reps + 1 if q >= 3 else 0)


@given(st.text(max_size=30), st.text(max_size=30))
def test_levenshtein_symmetric_and_bounded(a, b):
    d = main.levenshtein(a, b)
    assert d == main.levenshtein(b, a)
    assert 0 <= d <= max(len(a), len(b))


@given(st.text(max_size=40))
def test_normalize_hangul_idempotent(s):
    once = main.normalize_hangul(s)
    assert main.normalize_hangul(once) == once


@given(st.integers(1, 10**12), st.text(min_size=1, max_size=20))
def test_flag_bucket_stable_and_in_range(uid, key):
    b = main.flag_bucket(uid, key)
    assert 0 <= b < 100 and b == main.flag_bucket(uid, key)


@given(st.lists(st.text(min_size=1, max_size=8), max_size=12))
def test_relations_roundtrip(words):
    # format_relations очищает не-хангыль символы, поэтому нормализуем вход
    # тем же способом, что и продакшен-код, перед дедупликацией.
    def normalize(w):
        return re.sub(r'[^\uac00-\ud7af\u3131-\u318e]', '', w)

    normalized = [normalize(w) for w in words]
    unique_words = list(dict.fromkeys(w for w in normalized if main.HANGUL_RE.search(w)))
    items = [{"kr": w, "ru": ""} for w in unique_words]
    assert main.parse_relations(main.format_relations(items)) == items[:6]
