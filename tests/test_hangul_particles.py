import pytest

import main


@pytest.mark.parametrize("raw,clean", [
    ("물 주세요!", "물주세요"), (" 가 나 ", "가나"), ("ㄱㄴ", "ㄱㄴ"), ("", ""),
])
def test_normalize_hangul(raw, clean):
    assert main.normalize_hangul(raw) == clean


@pytest.mark.parametrize("word,final", [("학생", True), ("커피", False), ("물", True), ("", False), ("ㄱ", False)])
def test_word_has_final(word, final):
    assert main.word_has_final(word) is final


@pytest.mark.parametrize("word,role,form", [
    ("학생", "topic", "은"), ("커피", "topic", "는"),
    ("물", "subject", "이"), ("책", "object", "을"),
])
def test_particle_correct_form(word, role, form):
    assert main.particle_correct_form(word, role) == form


def test_particle_explanation_mentions_wrong_choice():
    txt = main.particle_explanation("커피", "topic", "은")
    assert "는" in txt and "не подходит" in txt


def test_build_particle_item_shape():
    it = main.build_particle_item("학생", "студент")
    assert it["correct"] in it["options"]
    assert len(set(it["options"])) == len(it["options"])
    assert "___" in it["sentence_kr"]


def test_listening_options_always_four_with_target():
    opts, idx = main.make_listening_options("вода", ["огонь", "дом", "кот", "вода", "огонь"])
    assert len(opts) == 4 and opts[idx] == "вода" and len(set(opts)) == 4


def test_listening_options_filler_when_few_candidates():
    opts, idx = main.make_listening_options("вода", [])
    assert len(opts) == 4 and opts[idx] == "вода"


def test_syllable_accuracy():
    assert main.syllable_accuracy("물", "물") == 1.0
    assert main.syllable_accuracy("물", "") == 0.0
    assert 0 < main.syllable_accuracy("학생", "학쌩") < 1
