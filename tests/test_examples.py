import json

import main


def test_parse_plain():
    txt = '[{"kr":"저는 사과를 먹어요.","ru":"Я ем яблоко."},{"kr":"사과가 좋아요.","ru":"Мне нравятся яблоки."}]'
    out = main.parse_examples_payload(txt)
    assert len(out) == 2
    assert out[0]["kr"].startswith("저는")


def test_parse_fenced():
    txt = '```json\n[{"kr":"물 주세요.","ru":"Дайте воды."}]\n```'
    assert len(main.parse_examples_payload(txt)) == 1


def test_parse_garbage_and_non_hangul():
    assert main.parse_examples_payload("нет json") == []
    assert main.parse_examples_payload('[{"kr":"hello","ru":"привет"}]') == []


def test_parse_caps_three():
    items = [{"kr": f"가{i}", "ru": f"r{i}"} for i in range(5)]
    assert len(main.parse_examples_payload(json.dumps(items))) == 3
