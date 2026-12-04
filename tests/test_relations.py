import main


def test_parse_word_list_string():
    assert main.parse_word_list("아버지, 아빠 ; 아버지") == ["아버지", "아빠"]


def test_parse_word_list_filters_non_hangul():
    assert main.parse_word_list("hello, 가족") == ["가족"]


def test_parse_word_list_none():
    assert main.parse_word_list(None) == []


def test_parse_relations_legacy_string():
    r = main.parse_relations("아버지, 아빠")
    assert [i["kr"] for i in r] == ["아버지", "아빠"]
    assert all(i["ru"] == "" for i in r)


def test_parse_relations_pairs_string():
    r = main.parse_relations("아버지 — отец, 아빠 — папа")
    assert r[1]["kr"] == "아빠"
    assert r[1]["ru"] == "папа"


def test_parse_relations_fenced():
    txt = '```json\n{"synonyms":[{"kr":"아버지","ru":"отец"}],"antonyms":[]}\n```'
    r = main.parse_relations_payload(txt)
    assert r["synonyms"][0]["kr"] == "아버지"
    assert r["synonyms"][0]["ru"] == "отец"
    assert r["antonyms"] == []


def test_parse_relations_garbage():
    assert main.parse_relations_payload("нет") is None


def test_parse_relations_alt_keys():
    txt = '{"synonyms":[{"korean":"화염","russian":"пламя"}],"antonyms":[{"word":"물","translation":"вода"}]}'
    r = main.parse_relations_payload(txt)
    assert r["synonyms"][0]["kr"] == "화염"
    assert r["synonyms"][0]["ru"] == "пламя"
    assert r["antonyms"][0]["kr"] == "물"
    assert r["antonyms"][0]["ru"] == "вода"


def test_relations_to_text():
    assert main.relations_to_text([{"kr": "크다", "ru": "большой"}]) == "크다 — большой"
