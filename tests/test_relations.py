import main


def test_parse_word_list_string():
    assert main.parse_word_list("아버지, 아빠 ; 아버지") == ["아버지", "아빠"]


def test_parse_word_list_filters_non_hangul():
    assert main.parse_word_list("hello, 가족") == ["가족"]


def test_parse_word_list_none():
    assert main.parse_word_list(None) == []


def test_parse_relations_fenced():
    txt = '```json\n{"synonyms":["아버지","아빠"],"antonyms":[]}\n```'
    r = main.parse_relations_payload(txt)
    assert r["synonyms"] == ["아버지", "아빠"]
    assert r["antonyms"] == []


def test_parse_relations_garbage():
    assert main.parse_relations_payload("нет") == {"synonyms": [], "antonyms": []}
