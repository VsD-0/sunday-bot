import main


def test_needs_clarification():
    assert main.needs_sense_clarification("눈", "눈") is True
    assert main.needs_sense_clarification("눈", "눈 снег") is False
    assert main.needs_sense_clarification("불", "불") is False
    assert main.needs_sense_clarification("", "") is False


def test_parse_senses():
    assert main.parse_senses(None) == []
    assert main.parse_senses("not json") == []
    assert main.parse_senses('[{"ru":"снег","ctx":"осадки"},{"ru":"глаз"}]') == [
        {"ru": "снег", "ctx": "осадки"}, {"ru": "глаз", "ctx": ""}
    ]
