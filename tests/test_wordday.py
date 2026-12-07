import main


def test_parse_wordday_full():
    txt = '{"etymology":"от ханча 情","culture":"про тёплые связи","example_kr":"정 들었어요","example_ru":"я привязался"}'
    r = main.parse_wordday_payload(txt)
    assert r["etymology"].startswith("от ханча")
    assert r["example_kr"] == "정 들었어요"


def test_parse_wordday_fenced():
    txt = '```json\n{"etymology":"e","culture":"c","example_kr":"k","example_ru":"r"}\n```'
    assert main.parse_wordday_payload(txt)["culture"] == "c"


def test_parse_wordday_garbage():
    assert main.parse_wordday_payload("нет") == {
        "etymology": "", "culture": "", "example_kr": "", "example_ru": ""
    }
