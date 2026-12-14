
import main


def test_parse_relations_json_and_legacy():
    assert main.parse_relations('[{"kr":"불꽃","ru":"огонёк"}]') == [{"kr": "불꽃", "ru": "огонёк"}]
    assert main.parse_relations("불꽃 — огонёк, 화염") == [
        {"kr": "불꽃", "ru": "огонёк"}, {"kr": "화염", "ru": ""}]
    assert main.parse_relations(None) == [] and main.parse_relations("") == []
    assert main.parse_relations("latin only") == []


def test_relations_helpers_roundtrip():
    items = [{"kr": "물", "ru": "вода"}]
    s = main.format_relations(items)
    assert main.parse_relations(s) == items
    assert main.parse_word_list(s) == ["물"]
    assert main.format_word_list(["물", "불"]) == "물, 불"
    assert main.relations_to_text(items) == "물 — вода"


def test_parse_relations_dedup_and_limit():
    raw = ", ".join(["물"] * 10)
    assert len(main.parse_relations(raw)) == 1
    many = ", ".join(f"단어{i}" for i in range(10))
    assert len(main.parse_relations(many)) <= 6


def test_parse_relations_payload_nested_and_broken():
    assert main.parse_relations_payload("мусор") is None
    ok = main.parse_relations_payload('{"synonyms":[{"kr":"물"}],"antonyms":[]}')
    assert ok["synonyms"] == [{"kr": "물", "ru": ""}]
    nested = main.parse_relations_payload('{"data":{"synonyms":[{"kr":"불"}]}}')
    assert nested["synonyms"][0]["kr"] == "불"


def test_parse_senses():
    assert main.parse_senses('[{"ru":"снег","ctx":"осадки"}]') == [{"ru": "снег", "ctx": "осадки"}]
    assert main.parse_senses("не json") == [] and main.parse_senses(None) == []
    assert main.parse_senses('{"ru":"x"}') == []


def test_parse_examples_payload_filters_non_hangul():
    raw = '```json\n[{"kr":"물 주세요","ru":"дайте воды"},{"kr":"latin","ru":"x"}]\n```'
    out = main.parse_examples_payload(raw)
    assert len(out) == 1 and out[0]["kr"] == "물 주세요"
    assert main.parse_examples_payload("") == []


def test_parse_wordday_payload():
    raw = '```json\n{"etymology":"и","culture":"к","example_kr":"예","example_ru":"п"}\n```'
    d = main.parse_wordday_payload(raw)
    assert d["etymology"] == "и" and d["example_ru"] == "п"
    empty = main.parse_wordday_payload("нет json")
    assert set(empty) == {"etymology", "culture", "example_kr", "example_ru"}


def test_parse_dialog_reply():
    kr, ru, corr = main.parse_dialog_reply("안녕하세요\n🇷🇺 Привет\n💡 Поправка")
    assert kr == "안녕하세요" and ru == "🇷🇺 Привет" and corr == "💡 Поправка"
    assert main.parse_dialog_reply("") == ("", "", "")


def test_llm_cache_key_normalizes():
    assert main.llm_cache_key(" A ", "b") == main.llm_cache_key("a", "B")
    assert main.llm_cache_key("a") != main.llm_cache_key("b")


def test_import_word_parsing():
    p = main._parse_import_word({"word": "물", "translation": "вода", "interval": "99", "level": "2"})
    assert p["interval"] == 30 and p["level"] == 2
    assert main._parse_import_word({"word": "", "translation": "x"}) is None
    bad = main._parse_import_word({"word": "물", "translation": "вода", "interval": "abc", "ef": "xx"})
    assert bad["interval"] == 1 and bad["ef"] == 2.5


def test_strip_and_html():
    assert main.strip_model_tags("<b>네</b>") == "네"
    assert "[TTS]" not in main.strip_tts_garbage("[TTS]물[/TTS] [TT5a]")
    html = main.to_html("<b>물</b> вода")
    assert "<b>물</b>" in html and "&lt;" not in html


def test_extract_voice_skips_alphabet_list():
    assert main.extract_voice("Скажи слово 물") == "물"
    assert main.extract_voice("ㄱ ㄴ ㄷ ㄹ ㅁ ㅂ") == ""
